"""Row-level storage for operational data and monitoring history."""
from __future__ import annotations

import hashlib
import math
from datetime import datetime, timezone

from app_time import get_tzinfo
from bastion_sessions import utc_datetime
from database.model_v4 import ORG_ID, decode, encode
from database.operational_schema import RECORDS

METRICS = {'cpu': 'cpu_percent', 'mem': 'memory_percent', 'disk': 'disk_percent',
           'swap': 'swap_percent', 'load1': 'load_1'}


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_stamp(value):
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc).replace(tzinfo=None)
        date = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if not date.tzinfo:
            date = date.replace(tzinfo=get_tzinfo())
        return date.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OSError, OverflowError):
        return None


def _text(value, size):
    return str(value or '')[:size]


def digest(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def insert(repo, table, row, *, link=False):
    fields = {'creator': repo.actor, 'modifier': repo.actor, **row}
    if not link:
        fields.setdefault('org_id', ORG_ID)
        fields.setdefault('id', repo.generator.next())
    names = ','.join(f'`{name}`' for name in fields)
    marks = ','.join('%s' for _ in fields)
    repo.cursor.execute(f'INSERT INTO {table} ({names},created,modified) VALUES ({marks},UTC_TIMESTAMP(),UTC_TIMESTAMP())',
                        tuple(fields.values()))
    return fields.get('id') or repo.cursor.lastrowid


def update(repo, table, identifier, data):
    columns = ','.join(f'`{key}`=%s' for key in data)
    repo.cursor.execute(f'UPDATE {table} SET {columns},modifier=%s,modified=UTC_TIMESTAMP() WHERE id=%s',
                        (*data.values(), repo.actor, identifier))


def _known_regions(index):
    return index.ids['cdp_region']


def machine_id(index, key, region=''):
    if not key:
        return None
    if region:
        if key in index.machine_roles[region]:
            return index.machine_roles[region][key]
    _, identifier = index.machine_for_credential(str(key))
    return identifier


def _rollup(repo, table, parent_column, parent_id, desired, identity):
    parent = {parent_column: parent_id}
    repo.cursor.execute(f'SELECT * FROM {table} WHERE {parent_column}=%s', (parent_id,))
    old = {row[identity]: row for row in repo.cursor.fetchall()}
    for key in old.keys() - desired.keys():
        repo.cursor.execute(f'DELETE FROM {table} WHERE id=%s', (old[key]['id'],))
    for key, fields in desired.items():
        if key not in old:
            insert(repo, table, {**parent, **fields}, link=True)
        else:
            changes = {name: value for name, value in fields.items() if old[key][name] != value}
            if changes:
                update(repo, table, old[key]['id'], changes)


def _sync_children(repo, kind, record_id, region, record):
    if kind == 'deploys':
        targets = {}
        for pos, role in enumerate(record.get('machines') or []):
            key = role.get('role') if isinstance(role, dict) else role
            mid = machine_id(repo.index, key, region)
            if mid:
                targets[mid] = {'machine_id': mid, 'ordinal': pos}
        _rollup(repo, 'DEPLOYMENT_TARGET', 'deployment_id', record_id, targets, 'machine_id')
        raw = record.get('services')
        services = {key: {'service_code': key, 'version_name': version}
                    for key, version in raw.items() if isinstance(key, str) and len(key) <= 255 and
                    isinstance(version, str) and len(version) <= 255} if isinstance(raw, dict) else {}
        _rollup(repo, 'DEPLOYMENT_SERVICE', 'deployment_id', record_id, services, 'service_code')
    elif kind == 'node_groups':
        members = {}
        for pos, key in enumerate(record.get('machine_ids') or []):
            mid = machine_id(repo.index, key)
            if mid:
                members[mid] = {'machine_id': mid, 'ordinal': pos}
        _rollup(repo, 'MONITOR_GROUP_MACHINE', 'group_id', record_id, members, 'machine_id')


def _column_value(field, value):
    if field.sql == 'DATETIME(6)':
        return utc_stamp(value)
    if field.sql == 'TINYINT' and isinstance(value, bool):
        return int(value)
    if field.sql in ('INT', 'BIGINT') and type(value) is int:
        bound = 31 if field.sql == 'INT' else 63
        return value if -(1 << bound) <= value < (1 << bound) else None
    if field.sql == 'DOUBLE' and type(value) in (int, float) and math.isfinite(value):
        return float(value)
    if isinstance(value, str):
        if field.sql == 'TEXT' and len(value.encode('utf-8')) <= 65535:
            return value
        if field.sql.startswith('VARCHAR(') and len(value) <= int(field.sql[8:-1]):
            return value
    return None


def record_data(repo, kind, item):
    spec = RECORDS[kind]
    fields, extra = {}, dict(item)
    if spec.target:
        region = str(item.get('region') or item.get('region_code') or '')
        mid = machine_id(repo.index, item.get('role') or item.get('machine_id') or item.get('bastion_config_id'), region)
        fields.update(region_id=_known_regions(repo.index).get(region), machine_id=mid)
        if kind in ('sessions', 'bastion_requests') and mid:
            if region and item.get('role') == repo.index.roles_by_machine.get(mid):
                extra.pop('role', None)
                extra.pop('region', None)
                fields['region_id'] = None  # MACHINE already refers to REGION.
    for field in spec.fields:
        raw = item.get(field.key)
        if kind == 'sessions' and field.key == 'local_applied_by_id':
            raw = repo.index.ids['cdp_user'].get(raw) if isinstance(raw, str) else None
        if kind == 'sessions' and field.sql == 'DATETIME(6)':
            stamp = utc_datetime(raw)
            value = stamp.replace(tzinfo=None) if stamp else None
        else:
            value = _column_value(field, raw)
        fields[field.column] = value
        if value is not None:
            extra.pop(field.key, None)
    if kind == 'sessions':
        sid = fields['session_ocid']
        if sid:
            for alias in ('id', 'bastion_session_id'):
                if extra.get(alias) == sid:
                    extra.pop(alias)
        if fields['ssh_command'] and extra.get('ssh_cmd') == fields['ssh_command']:
            extra.pop('ssh_cmd')
        if fields.get('machine_id') and extra.get('bastion_config_id') == f"{item.get('region')}:{item.get('role')}":
            extra.pop('bastion_config_id')
    fields['extra_json'] = encode(extra)
    return fields


def record_rows(repo, kind, owner_id, rows):
    seen = set()
    for pos, item in enumerate(rows):
        if not isinstance(item, dict):
            raise ValueError(f'{RECORDS[kind].table} 记录必须是对象')
        natural = item.get('id') or item.get('session_ocid') or item.get('deploy_id')
        if kind == 'milestones' and not item.get('id'):
            natural = [item.get(key) for key in ('region', 'svc', 'ver')]
        key = digest([item.get('region'), natural]) if natural else digest([pos, item])
        if key in seen:
            key = digest([key, pos])
        seen.add(key)
        yield item, {'scope_user_id': owner_id, 'record_key': key, 'ordinal': pos, 'del_flag': 0,
                     **record_data(repo, kind, item)}


def save_records(repo, kind, owner, rows):
    spec = RECORDS[kind]
    if kind == 'notify_templates' and owner:
        raise ValueError('通知模板保存在公共库，不按用户保存')
    owner_id = repo.index.ids['cdp_user'].get(owner, 0)
    if owner and not owner_id:
        raise ValueError('操作记录缺少有效用户')
    repo.cursor.execute('SELECT id FROM STATE_COLLECTION WHERE state_key=%s AND scope_user_id=%s', (kind, owner_id))
    if not repo.cursor.fetchone():
        insert(repo, 'STATE_COLLECTION', {'state_key': kind, 'scope_user_id': owner_id})
    repo.cursor.execute(f'SELECT * FROM {spec.table} WHERE scope_user_id=%s FOR UPDATE', (owner_id,))
    existing = {row['record_key']: row for row in repo.cursor.fetchall()}
    seen = set()
    for item, fields in record_rows(repo, kind, owner_id, rows):
        key = fields['record_key']
        seen.add(key)
        old = existing.get(key)
        if old:
            changes = {name: value for name, value in fields.items()
                       if not repo._same(name, old[name], value)}
            if changes:
                update(repo, spec.table, old['id'], changes)
            record_id = old['id']
        else:
            record_id = insert(repo, spec.table, fields)
        if kind in ('deploys', 'node_groups'):
            region = str(item.get('region') or item.get('region_code') or '')
            _sync_children(repo, kind, record_id, region, item)
    for key in existing.keys() - seen:
        if not existing[key]['del_flag']:
            update(repo, spec.table, existing[key]['id'], {'del_flag': 1})
    return {'ok': True, 'backend': 'mysql'}


def unpack_record(kind, row):
    record = decode(row['extra_json']) or {}
    for field in RECORDS[kind].fields:
        value = row.get(field.column)
        if value is None:
            continue
        if kind == 'sessions' and field.key == 'local_applied_by_id':
            value = row.get('applicant_code')
        elif field.sql == 'TINYINT':
            value = bool(value)
        elif field.sql == 'DATETIME(6)':
            value = value.replace(tzinfo=timezone.utc).isoformat()
        if value is not None:
            record[field.key] = value
    if kind in ('sessions', 'bastion_requests') and row.get('target_role'):
        record.setdefault('region', row['target_region'])
        record.setdefault('role', row['target_role'])
    if kind == 'sessions':
        if record.get('session_ocid'):
            record.setdefault('id', record['session_ocid'])
            record.setdefault('bastion_session_id', record['session_ocid'])
        if record.get('ssh_command'):
            record.setdefault('ssh_cmd', record['ssh_command'])
        if record.get('region') and record.get('role'):
            record.setdefault('bastion_config_id', f"{record['region']}:{record['role']}")
    return record


def _bastion_rows(repo, kind, owner_id, *, include_deleted=False):
    table = RECORDS[kind].table
    session = kind == 'sessions'
    applicant_column = ',u.user_code AS applicant_code' if session else ''
    applicant_join = ' LEFT JOIN USER_ACCOUNT u ON u.id=b.applicant_user_id' if session else ''
    active = '' if include_deleted else ' AND b.del_flag=0'
    repo.cursor.execute(f'SELECT b.*,m.machine_role AS target_role,r.region_code AS target_region{applicant_column} '
                        f'FROM {table} b LEFT JOIN MACHINE m ON m.id=b.machine_id '
                        f'LEFT JOIN REGION r ON r.id=COALESCE(b.region_id,m.region_id){applicant_join} '
                        f'WHERE b.org_id=1 AND b.scope_user_id=%s{active} ORDER BY b.ordinal,b.id', (owner_id,))
    return repo.cursor.fetchall()


def purge_sessions(repo, owner_id, should_remove):
    kept, removed, identifiers = [], [], []
    for stored in _bastion_rows(repo, 'sessions', owner_id, include_deleted=True):
        session = unpack_record('sessions', stored)
        if should_remove(session):
            removed.append(session)
            identifiers.append(stored['id'])
        elif not stored['del_flag']:
            kept.append(session)
    for start in range(0, len(identifiers), 250):
        batch = identifiers[start:start + 250]
        marks = ','.join(['%s'] * len(batch))
        repo.cursor.execute(f'DELETE FROM BASTION_SESSION WHERE org_id=1 AND scope_user_id=%s AND id IN ({marks})',
                            (owner_id, *batch))
    return kept, removed


def load_records(repo, kind, owner):
    spec = RECORDS[kind]
    owner_id = repo.index.ids['cdp_user'].get(owner, 0)
    if owner and not owner_id:
        return []
    if kind in ('sessions', 'bastion_requests'):
        stored = _bastion_rows(repo, kind, owner_id)
    else:
        repo.cursor.execute(f'SELECT * FROM {spec.table} WHERE scope_user_id=%s AND del_flag=0 ORDER BY ordinal,id',
                            (owner_id,))
        stored = repo.cursor.fetchall()
    rows = [unpack_record(kind, row) for row in stored]
    if rows:
        return rows
    repo.cursor.execute('SELECT id FROM STATE_COLLECTION WHERE state_key=%s AND scope_user_id=%s', (kind, owner_id))
    return [] if repo.cursor.fetchone() else None


def save_sample(repo, region, role, values, source):
    rid = _known_regions(repo.index).get(region)
    mid = machine_id(repo.index, role, region)
    if not rid or not mid:
        return
    minute = utc_now().replace(second=0, microsecond=0)
    repo.cursor.execute('SELECT id FROM MACHINE_SAMPLE WHERE machine_id=%s AND sampled_at=%s AND source_code=%s',
                        (mid, minute, source))
    if repo.cursor.fetchone():
        return
    metrics = {column: value if isinstance(value, (int, float)) and math.isfinite(value) else None
               for name, column in METRICS.items() for value in [values.get(name)]}
    if any(value is not None for value in metrics.values()):
        insert(repo, 'MACHINE_SAMPLE', {'machine_id': mid, 'region_id': rid, 'sampled_at': minute,
                                        'source_code': source, **metrics})


def _check_key(result):
    return digest([result.get('at'), bool(result.get('ok', True)), result.get('targets') or 0,
                   result.get('checked') or 0, result.get('alerts') or 0,
                   result.get('hits') or [], result.get('errors') or []])


def _insert_check(repo, result, key):
    when = utc_stamp(result.get('at')) or utc_now()
    identifier = insert(repo, 'MONITOR_CHECK', {
        'check_key': key, 'checked_at': when, 'targets': result.get('targets') or 0,
        'checked_label': _text(result.get('at'), 64) or None,
        'checked_count': result.get('checked') or 0, 'alert_count': result.get('alerts') or 0,
        'success': int(result.get('ok') is not False),
    })
    ordinal = 0
    for group in ('hits', 'errors'):
        for row in result.get(group) or []:
            if not isinstance(row, dict):
                continue
            event = insert(repo, 'ALERT_EVENT', {
                'check_id': identifier, 'event_no': ordinal, 'event_type': 'alert' if group == 'hits' else 'error',
                'event_code': _text(row.get('id'), 120) or None, 'metric_code': _text(row.get('metric'), 32) or None,
                'event_text': _text(row.get('event') or row.get('error'), 512) or None,
                'region_label': _text(row.get('region'), 255) or None,
                'target_label': _text(row.get('node'), 255) or None, 'details_json': encode(row),
            })
            refs = row.get('machine_ids') or str(row.get('machine_id') or '').split(',')
            linked = {mid for ref in refs if (mid := machine_id(repo.index, ref, row.get('region') or ''))}
            for mid in linked:
                insert(repo, 'ALERT_EVENT_MACHINE', {'event_id': event, 'machine_id': mid}, link=True)
            ordinal += 1


def _save_checks(repo, reports):
    pending = {}
    for report in reports:
        pending.setdefault(_check_key(report), report)
    keys = list(pending)
    for start in range(0, len(keys), 256):
        chunk = keys[start:start + 256]
        marks = ','.join('%s' for _ in chunk)
        repo.cursor.execute(f'SELECT check_key FROM MONITOR_CHECK WHERE check_key IN ({marks})', tuple(chunk))
        existing = {row['check_key'] for row in repo.cursor.fetchall()}
        for key in chunk:
            if key not in existing:
                _insert_check(repo, pending[key], key)


def load_checks(repo, limit=50):
    repo.cursor.execute('SELECT * FROM MONITOR_CHECK WHERE del_flag=0 ORDER BY checked_at DESC,id DESC LIMIT %s',
                        (limit,))
    reports = {row['id']: {'at': row['checked_label'] or str(row['checked_at']), 'targets': row['targets'],
                           'checked': row['checked_count'], 'alerts': row['alert_count'], 'ok': bool(row['success']),
                           'hits': [], 'errors': []} for row in repo.cursor.fetchall()}
    if reports:
        marks = ','.join('%s' for _ in reports)
        repo.cursor.execute(f'SELECT check_id,event_type,details_json FROM ALERT_EVENT '
                            f'WHERE check_id IN ({marks}) AND del_flag=0 ORDER BY check_id,event_no', tuple(reports))
        for row in repo.cursor.fetchall():
            reports[row['check_id']]['hits' if row['event_type'] == 'alert' else 'errors'].append(decode(row['details_json']))
    return list(reports.values())


def dashboard_alert_summary(reports, machines, rules, *, admin=False):
    """Summarize current hits and count distinct runs of each alert in recent checks."""
    def refs_for(hit):
        refs = hit.get('machine_ids') or hit.get('machine_id') or []
        if isinstance(refs, str):
            refs = refs.split(',')
        elif not isinstance(refs, (list, tuple, set)):
            refs = [refs]
        return {str(ref) for ref in refs if ref and ref != 'group'}

    def visible(hit):
        refs = refs_for(hit)
        return admin or bool(refs and refs <= machines.keys())

    def key_for(hit):
        level = hit.get('alert_level')
        return (str(hit.get('id') or hit.get('rule_name') or ''),
                str(hit.get('group') or ''), str(hit.get('kind') or ''),
                str(hit.get('service') or ''), str(hit.get('metric') or hit.get('event') or ''),
                level if level in ('critical', 'important', 'normal') else 'normal')

    counts, active = {}, set()
    current, latest = {}, {}
    for report in reversed(reports):
        latest = report
        current = {}
        for hit in report.get('hits') or []:
            if isinstance(hit, dict) and visible(hit):
                current.setdefault(key_for(hit), []).append(hit)
        for key in current.keys() - active:
            counts[key] = counts.get(key, 0) + 1
        # A failed or incomplete check cannot establish that a rule recovered.
        if report.get('ok') is not False and (report.get('checked') or 0) >= (report.get('targets') or 0):
            active = set(current)
        else:
            active.update(current)

    summary = []
    for key, hits in current.items():
        rid, group, kind, service, _, level = key
        first = hits[0]
        rule = rules.get(rid) or {}
        tiers = rule.get('alert_levels') or []
        tier = next((row for row in tiers if isinstance(row, dict) and row.get('alert_level') == level), rule)
        affected = {}
        for hit in hits:
            snapshots = {str(row.get('id')): row.get('stats') or {}
                         for row in hit.get('machines') or [] if isinstance(row, dict)}
            targets = [(machines[ref], snapshots.get(ref, {})) for ref in sorted(refs_for(hit)) if ref in machines]
            if not targets:
                targets = [({'region_label': hit.get('region') or '', 'label': hit.get('node') or '未知节点'}, {})]
            per_machine = len(targets) == 1 and hit.get('machine_id') != 'group'
            for machine, stats in targets:
                value = hit.get('value') if per_machine else None
                metric_key = {'cpu': 'cpu', 'mem': 'mem', 'disk': 'disk_pct'}.get(hit.get('metric'))
                if not stats and kind == 'resource' and metric_key and value is not None:
                    stats = {metric_key: value}
                identity = (machine.get('region') or machine.get('region_label'), machine.get('role') or machine['label'])
                affected[identity] = {**machine, 'value': value, 'stats': stats}
        summary.append({
            'rule_name': first.get('rule_name') or rule.get('name') or '节点告警',
            'group': group, 'kind': kind, 'service': service, 'level': level,
            'metric': first.get('metric'), 'event': first.get('event') or '监控告警',
            'op': first.get('op') or tier.get('op'), 'threshold': first.get('threshold'),
            'value': first.get('value') if len(hits) == 1 else None,
            'duration_sec': first.get('duration_sec', tier.get('duration_sec')),
            'at': min((hit['at'] for hit in hits if hit.get('at')), default=latest.get('at')),
            'trigger_count': counts[key], 'machines': list(affected.values()),
        })
    errors = [entry for entry in (latest.get('errors') or []) if isinstance(entry, dict) and visible(entry)]
    return {'alerts': summary, 'errors': errors, 'at': latest.get('at'), 'rounds': len(reports)}


def split_monitor(repo, shared):
    node = shared.get('node_alerts') if isinstance(shared, dict) else None
    if not isinstance(node, dict):
        return
    for key, kind in (('groups', 'node_groups'), ('rules', 'node_rules')):
        if isinstance(node.get(key), list):
            save_records(repo, kind, '', node[key])
            node[key] = []
    hist = node.pop('history', None)
    reports = [result for result in reversed(hist) if isinstance(result, dict)] if isinstance(hist, list) else []
    last = node.pop('last_result', None)
    if isinstance(last, dict) and last:
        reports.append(last)
    _save_checks(repo, reports)


def restore_monitor(repo, shared, *, history=True):
    node = shared.get('node_alerts') if isinstance(shared, dict) else None
    if not isinstance(node, dict):
        return
    for key, kind in (('groups', 'node_groups'), ('rules', 'node_rules')):
        rows = load_records(repo, kind, '')
        if rows is not None:
            node[key] = rows
    if history:
        reports = load_checks(repo)
        node['history'] = reports
        node['last_result'] = reports[0] if reports else {}


TEMPLATE_LIBRARIES = (
    ('templates', 'notice'),
    ('snapshot_templates', 'snapshot'),
    ('resource_image_templates', 'image'),
)
ALERT_CONFIG_KEY = 'ops_alert_settings'
PUBLIC_ALERT_SECTIONS = ('alerts_enabled', 'manual_notify', 'oracle_balance', 'ssl', 'notify')


def load_alert_settings(repo):
    scope = {'state_key': ALERT_CONFIG_KEY}
    rows = repo.rows('cdp_public_state', scope, active=True)
    if rows:
        monitor = decode(rows[0]['data_json']) or {}
        monitor['notify'] = {'accounts': load_records(repo, 'notify_accounts', '') or []}
        return monitor

    # Preserve the current runner's settings while collecting existing rules and
    # account references from other users. The first public write seals the migration.
    monitor = {'notify': {'accounts': []}}
    source = repo.rows('cdp_config_section', {'config_key': 'node_monitor'}, active=True)
    runner = (decode(source[0]['config_value']) or {}).get('runner_user_id') if source else None
    repo.cursor.execute('SELECT u.user_code,u.id,p.data_json FROM USER_PREFERENCE p '
                        'JOIN USER_ACCOUNT u ON u.id=p.user_id WHERE p.del_flag=0 AND u.del_flag=0 '
                        'ORDER BY (u.user_code=%s) DESC,u.id', (runner or '',))
    preferences = repo.cursor.fetchall()

    def extend_unique(target, incoming):
        seen = {str(row['id']) for row in target if isinstance(row, dict) and row.get('id')}
        for row in incoming or []:
            if isinstance(row, dict) and row.get('id') and str(row['id']) not in seen:
                target.append(row)
                seen.add(str(row['id']))

    for row in preferences:
        personal = (decode(row['data_json']) or {}).get('ops_monitor') or {}
        for key in ('alerts_enabled', 'manual_notify'):
            if key in personal:
                monitor.setdefault(key, personal[key])
        for key in ('oracle_balance', 'ssl'):
            current = personal.get(key)
            if not isinstance(current, dict):
                continue
            settings = monitor.setdefault(key, {**current, 'alert_rules': [],
                                                  **({'domains': []} if key == 'ssl' else {})})
            extend_unique(settings['alert_rules'], current.get('alert_rules') or current.get('rules'))
            if key == 'ssl':
                domains = [
                    {'id': 'ssl_' + digest(item)[:18], 'host': item} if isinstance(item, str) else item
                    for item in current.get('domains') or []
                ]
                extend_unique(settings['domains'], domains)
        extend_unique(monitor['notify']['accounts'], (personal.get('notify') or {}).get('accounts'))
    repo.cursor.execute('SELECT a.* FROM NOTIFICATION_ACCOUNT a WHERE a.del_flag=0 '
                        'ORDER BY a.scope_user_id,a.ordinal,a.id')
    extend_unique(monitor['notify']['accounts'],
                  [unpack_record('notify_accounts', row) for row in repo.cursor.fetchall()])
    return monitor


def save_alert_settings(repo, monitor, *, save_accounts=True):
    notify = monitor.get('notify') or {}
    if isinstance(notify.get('accounts'), list) and (save_accounts or not repo.rows(
            'cdp_public_state', {'state_key': ALERT_CONFIG_KEY}, active=True)):
        save_records(repo, 'notify_accounts', '', notify['accounts'])
    settings = {key: monitor[key] for key in (*PUBLIC_ALERT_SECTIONS, 'runtime_updated_ms')
                if key in monitor and key != 'notify'}
    repo.sync('cdp_public_state', [{'state_type': ALERT_CONFIG_KEY, 'data_json': encode(settings)}],
              {'state_key': ALERT_CONFIG_KEY})


def _notify_document(prefs):
    mon = prefs.get('ops_monitor') if isinstance(prefs, dict) else None
    notify = mon.get('notify') if isinstance(mon, dict) else None
    return notify if isinstance(notify, dict) else None


def _shared_template_rows(rows):
    grouped = {'notice': [], 'snapshot': [], 'image': []}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        library = str(row.get('library') or 'notice')
        if library not in grouped:
            library = 'notice'
        grouped[library].append({key: value for key, value in row.items() if key != 'library'})
    return grouped


def release_user_templates(repo):
    """Keep one public template library and drop every account-owned copy."""
    shared = load_records(repo, 'notify_templates', '') or []
    merged = []
    seen = set()

    def add(row, library=''):
        if not isinstance(row, dict) or not row.get('id'):
            return False
        item = dict(row)
        if library:
            item['library'] = library
        key = (str(item.get('library') or 'notice'), str(item['id']))
        if key in seen:
            return False
        seen.add(key)
        merged.append(item)
        return True

    for row in shared:
        add(row)
    folded = 0
    repo.cursor.execute(
        'SELECT * FROM NOTIFICATION_TEMPLATE WHERE del_flag=0 AND scope_user_id<>0 ORDER BY ordinal,id')
    for stored in repo.cursor.fetchall():
        if add(unpack_record('notify_templates', stored)):
            folded += 1
    repo.cursor.execute('SELECT id, data_json FROM USER_PREFERENCE WHERE del_flag=0')
    preference_rows = list(repo.cursor.fetchall())
    image_donors = []
    preference_updates = []
    for stored in preference_rows:
        raw = stored.get('data_json')
        document = decode(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else raw) or {}
        monitor = document.get('ops_monitor') if isinstance(document, dict) else None
        notify = monitor.get('notify') if isinstance(monitor, dict) else None
        if not isinstance(notify, dict):
            continue
        changed = False
        for key, library in TEMPLATE_LIBRARIES:
            rows = notify.get(key)
            if isinstance(rows, list):
                for item in rows:
                    if (library == 'image' and isinstance(item, dict) and item.get('image_minio_code')
                            and item.get('image_bucket')):
                        image_donors.append(item)
            if key in notify:
                notify.pop(key, None)
                changed = True
        if changed:
            preference_updates.append((stored['id'], document))
    target = next((row for row in merged if str(row.get('id') or '') == 'img_server_resource'), None)
    if target is not None and not target.get('image_minio_code'):
        donor = next((item for item in image_donors if item.get('id') == 'img_server_resource'), None)
        donor = donor or (image_donors[0] if image_donors else None)
        if donor:
            target['image_minio_code'] = donor.get('image_minio_code') or ''
            target['image_bucket'] = donor.get('image_bucket') or ''
            if donor.get('image_prefix'):
                target['image_prefix'] = donor.get('image_prefix')
            folded += 1
    if folded:
        save_records(repo, 'notify_templates', '', merged)
    repo.cursor.execute(
        'UPDATE NOTIFICATION_TEMPLATE SET del_flag=1, modifier=%s, modified=UTC_TIMESTAMP() '
        'WHERE scope_user_id<>0 AND del_flag=0',
        (repo.actor,))
    removed = repo.cursor.rowcount
    for identifier, document in preference_updates:
        repo.cursor.execute(
            'UPDATE USER_PREFERENCE SET data_json=%s, modifier=%s, modified=UTC_TIMESTAMP() WHERE id=%s',
            (encode(document), repo.actor, identifier))
    return {'folded': folded, 'removed': removed, 'preferences': len(preference_updates)}


def _migrate_shared_templates(repo, notify):
    """Copy every account's templates into one public library and drop retired copies."""
    from app_scheduler import RETIRED_TEMPLATE_IDS, public_template_rows
    collected = []
    seen = set()

    def add(library, row):
        if not isinstance(row, dict) or not row.get('id'):
            return
        template_id = str(row.get('id'))
        if template_id in RETIRED_TEMPLATE_IDS and not row.get('updated_at'):
            return
        if library == 'snapshot' and not row.get('updated_at') and template_id.startswith('tpl_snapshot_'):
            return
        key = (library, template_id)
        if key in seen:
            return
        seen.add(key)
        collected.append({**row, 'library': library})

    repo.cursor.execute('SELECT * FROM NOTIFICATION_TEMPLATE WHERE del_flag=0 AND scope_user_id<>0 '
                        'ORDER BY scope_user_id, ordinal, id')
    for stored in repo.cursor.fetchall():
        add('notice', unpack_record('notify_templates', stored))
    repo.cursor.execute('SELECT data_json FROM USER_PREFERENCE WHERE del_flag=0')
    for stored in repo.cursor.fetchall():
        document = decode(stored.get('data_json')) or {}
        other = _notify_document(document) or {}
        for row in other.get('templates') or []:
            add('notice', row)
        for row in other.get('snapshot_templates') or []:
            add('snapshot', row)
        for row in other.get('resource_image_templates') or []:
            add('image', row)
    for row in notify.get('templates') or []:
        add('notice', row)
    for row in notify.get('snapshot_templates') or []:
        add('snapshot', row)
    for row in notify.get('resource_image_templates') or []:
        add('image', row)
    for row in public_template_rows():
        add(str(row.get('library') or 'notice'), row)
    configured = next((row for row in collected
                       if row.get('library') == 'image' and row.get('image_minio_code') and row.get('image_bucket')
                       and row.get('id') != 'img_server_resource'), None)
    if configured:
        for row in collected:
            if row.get('library') == 'image' and row.get('id') == 'img_server_resource' and not row.get('image_minio_code'):
                row['image_minio_code'] = configured.get('image_minio_code') or ''
                row['image_bucket'] = configured.get('image_bucket') or ''
                if configured.get('image_prefix'):
                    row['image_prefix'] = configured.get('image_prefix')
    save_records(repo, 'notify_templates', '', collected)
    release_user_templates(repo)
    return collected


def split_notification(repo, owner, prefs, *, authoritative=True, keep_ids=()):
    notify = _notify_document(prefs)
    if not notify:
        return
    if isinstance(notify.get('accounts'), list):
        save_records(repo, 'notify_accounts', owner, notify['accounts'])
        notify['accounts'] = []
    release_user_templates(repo)
    shared = load_records(repo, 'notify_templates', '')
    if shared is None:
        shared = _migrate_shared_templates(repo, notify)
    if not authoritative:
        for key, _library in TEMPLATE_LIBRARIES:
            if isinstance(notify.get(key), list):
                notify[key] = []
        return
    stored = {}
    for row in shared or []:
        if isinstance(row, dict) and row.get('id'):
            stored[(str(row.get('library') or 'notice'), str(row.get('id')))] = row
    changed = False
    for key, library in TEMPLATE_LIBRARIES:
        rows = notify.get(key)
        if not isinstance(rows, list):
            continue
        from app_scheduler import RETIRED_TEMPLATE_IDS, public_template_rows
        stored = {item_key: item for item_key, item in stored.items()
                  if item_key[0] != library or item_key[1] in keep_ids}
        for row in rows:
            template_id = str(row.get('id') or '') if isinstance(row, dict) else ''
            if not template_id or (template_id in RETIRED_TEMPLATE_IDS and not row.get('updated_at')
                                   and template_id not in keep_ids):
                continue
            if library == 'snapshot' and not row.get('updated_at') and template_id.startswith('tpl_snapshot_'):
                continue
            stored[(library, template_id)] = {**row, 'library': library}
        for preset in public_template_rows():
            preset_library = str(preset.get('library') or 'notice')
            preset_id = str(preset.get('id') or '')
            if preset_library == library and preset_id and (library, preset_id) not in stored:
                stored[(library, preset_id)] = preset
        notify[key] = []
        changed = True
    if changed:
        save_records(repo, 'notify_templates', '', list(stored.values()))


def restore_notification(repo, owner, prefs):
    notify = _notify_document(prefs)
    if notify is None:
        return
    accounts = load_records(repo, 'notify_accounts', owner)
    if accounts is not None:
        notify['accounts'] = accounts
    repo.cursor.execute(
        'SELECT 1 FROM NOTIFICATION_TEMPLATE WHERE del_flag=0 AND scope_user_id<>0 LIMIT 1')
    if repo.cursor.fetchone():
        release_user_templates(repo)
    shared = load_records(repo, 'notify_templates', '')
    if shared is None:
        shared = _migrate_shared_templates(repo, notify)
    from app_scheduler import prune_public_template_rows
    grouped = _shared_template_rows(prune_public_template_rows(shared))
    notify['templates'] = grouped['notice']
    notify['snapshot_templates'] = grouped['snapshot']
    notify['resource_image_templates'] = grouped['image']
