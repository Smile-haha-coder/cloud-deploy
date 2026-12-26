"""Prepare alert summaries and bounded snapshots from already collected data."""
import hashlib
import json
import math
import re


LEVELS = ('critical', 'important', 'normal')
SNAPSHOT_PREFIX = 'ops_alert_snapshot:'
SNAPSHOT_MAX_BYTES = 256 * 1024


def snapshot_key(record_id):
    return SNAPSHOT_PREFIX + hashlib.sha256(str(record_id).encode()).hexdigest()[:40]


def _fields(value, names):
    if not isinstance(value, dict):
        return {}
    out = {}
    for key in names.split():
        item = value.get(key)
        if isinstance(item, str):
            out[key] = item[:320]
        elif type(item) is int or (type(item) is float and math.isfinite(item)) or isinstance(item, bool):
            out[key] = item
    return out


def _rows(value, names, limit):
    if not isinstance(value, list):
        return []
    return [row for item in value[:limit] if (row := _fields(item, names))]


def resource_summary(stats):
    return _fields(stats, 'cpu mem mem_used mem_total disk_pct')


def network_interfaces(value):
    return _rows(value, 'name rx_rate tx_rate speed_mbps speed_source', 8)


def container_running(row):
    if not isinstance(row, dict):
        return False
    state = str(row.get('State') or row.get('state') or '').strip().lower()
    if state:
        return state == 'running'
    status = str(row.get('Status') or row.get('status') or '').strip().lower()
    return bool(re.match(r'^(up|running)\b', status)) and '(paused)' not in status


def container_matches_service(row, service):
    service = str(service or '').strip()
    if not service:
        return False
    name = str(row.get('Names') or row.get('Name') or '').lstrip('/')
    labels = str(row.get('Labels') or '').split(',')
    return (name == service or f'com.docker.compose.service={service}' in labels
            or f'com.docker.swarm.service.name={service}' in labels or name.startswith(service + '.')
            or name.startswith((service + '-', service + '_'))
            or f'-{service}-' in name or f'_{service}_' in name)


def process_rows(value, containers, limit):
    names = 'pid user name workload cpu host_cpu mem rss_kb container_id docker_association'
    rows = _rows(value, names, limit)
    by_id = {str(row.get('ID') or '').lower(): str(row.get('Names') or row.get('Name') or '')
             for row in containers if isinstance(row, dict) and row.get('ID')}
    for row in rows:
        if row.get('name'):
            row['name'] = str(row['name']).split(maxsplit=1)[0] if str(row['name']).strip() else ''
        container_id = str(row.pop('container_id', '')).lower()
        if re.fullmatch(r'(?:[0-9a-f]{64}|[0-9a-f]{12})', container_id):
            row.pop('docker_association', None)
            row['container_id'] = container_id
            name = by_id.get(container_id)
            if not name:
                matches = [name for identifier, name in by_id.items() if name and
                           (identifier.startswith(container_id) or container_id.startswith(identifier))]
                name = matches[0] if len(matches) == 1 else ''
            if name:
                row['container_name'] = name[:320]
    return rows


def _encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())


def build_snapshot(hit):
    nodes = []
    rule = hit.get('rule') or {}
    include_top = rule.get('snapshot_top') is not False
    include_docker = rule.get('snapshot_docker') is not False
    for source in (hit.get('_snapshot_nodes') or [])[:30]:
        if not isinstance(source, dict):
            continue
        node = _fields(source, 'id region region_label node role ip sampled_at resources_at containers_at '
                               'swarm_at action_region action_role action_kind alert_event alert_value '
                               'alert_threshold alert_status last_known collection_error')
        node['stats'] = _fields(source.get('stats'), 'hostname os timezone uptime cores cpu load load1 mem '
            'mem_used mem_total swap_used swap_total disk_pct disk_used disk_total net_rx_rate net_tx_rate '
            'mem_avail disk_avail cpu_user cpu_sys cpu_model processes tcp_connections logged_users swap '
            'net_in net_out sample_seconds cpu_iowait cpu_steal mem_psi_some_avg10')
        stats = source.get('stats') or {}
        if isinstance(stats, dict) and (interfaces := network_interfaces(stats.get('interfaces'))):
            node['stats']['interfaces'] = interfaces
        containers = (source.get('containers') or []) if include_docker else []
        if include_top:
            if sample := _fields(source.get('cpu_sample'), 'status seconds exited'):
                node['cpu_sample'] = sample
            processes = source.get('procs')
            if isinstance(processes, dict):
                processes = processes.get('top') or processes.get('rows') or processes.get('items')
            node['cpu_top'] = process_rows(source.get('cpu_top'), containers, 8)
            node['procs'] = process_rows(processes, containers, 12)
        disk = source.get('disk') if isinstance(source.get('disk'), dict) else {}
        disk_top = source.get('disk_top') if isinstance(source.get('disk_top'), dict) else {}
        mounts = disk.get('mounts')
        if isinstance(mounts, list):
            mounts = sorted(mounts, key=lambda row: not isinstance(row, dict) or row.get('mount') != '/')
        node['mounts'] = _rows(mounts, 'mount filesystem type device fs used_pct used_kb total_kb '
                              'avail_kb inode_pct inode_total inode_used', 16)
        node['disk_top'] = _rows(disk_top.get('items'), 'name path used_kb', 10)
        for key, value in _fields(disk_top, 'error sampled_at limited timed_out skipped_count pending pending_at').items():
            node['disk_top_' + key] = value
        if (deleted := _fields(disk_top.get('deleted_open'), 'allocated_kb file_count partial')):
            node['deleted_open'] = deleted
        if include_docker:
            node['containers'] = _rows(containers, 'ID Names Name Image Status State Labels', 40)
            node['container_stats'] = _rows(source.get('container_stats'),
                                           'ID Name Container CPUPerc MemUsage MemPerc NetIO BlockIO PIDs', 40)
        for diagnostic in hit.get('_docker_diagnostics') or []:
            if diagnostic.get('region') == node.get('region') and diagnostic.get('role') == node.get('role'):
                lines = diagnostic.get('lines') or []
                # Keep the exit state and the most recent application errors.
                node['diagnostics'] = {'message': str(diagnostic.get('message') or '')[:240],
                                       'lines': [str(line)[:400] for line in lines[:1] + lines[1:][-30:]]}
                break
        nodes.append(node)

    cluster = hit.get('_swarm_snapshot') if isinstance(hit.get('_swarm_snapshot'), dict) else {}
    current = hit.get('_swarm_current') if isinstance(hit.get('_swarm_current'), dict) else {}
    swarm = _fields(current, 'image replicas_text')
    swarm['nodes'] = _rows(cluster.get('nodes'), 'Hostname hostname Name name ManagerStatus role Availability '
                           'availability Status status', 30)
    swarm['tasks'] = _rows(current.get('tasks'), 'Name name Node node CurrentState current Error error', 40)
    if hit.get('_swarm_diagnostics'):
        swarm['diagnostics'] = [{k: row[k] for k in ('node', 'region', 'role', 'task_id', 'state', 'error', 'message') if k in row} |
                                {'lines': [str(line)[:400] for line in (row.get('lines') or [])[:31]]}
                                for row in hit['_swarm_diagnostics'][:3]]
    if not (nodes or current or swarm['nodes'] or hit.get('_service_evidence')):
        return None
    result = {'nodes': [], 'swarm': swarm if current or swarm['nodes'] else {},
              'sections': {'top': include_top, 'docker': include_docker},
              **_fields(hit, '_swarm_snapshot_at')}
    if isinstance(hit.get('_service_evidence'), dict) and hit['_service_evidence']:
        result['service_evidence'] = hit['_service_evidence']
    # Reserve space for the event text and keep a fair per-machine budget.
    budget = max(2048, (SNAPSHOT_MAX_BYTES - _encoded_size(result) - 8192) // max(1, len(nodes)))
    for node in nodes:
        size = _encoded_size(node)
        for section in ('container_stats', 'containers', 'procs', 'mounts', 'disk_top', 'cpu_top'):
            if size <= budget:
                break
            if section in node:
                size -= _encoded_size(node.pop(section))
                node['details_trimmed'] = True
        if _encoded_size(node) > budget:
            node = {**_fields(node, 'id region region_label node role sampled_at action_kind action_region '
                                    'action_role alert_value alert_status last_known collection_error'),
                    'stats': _fields(node.get('stats'), 'cpu mem_used mem_total disk_pct'),
                    'details_trimmed': True}
        result['nodes'].append(node)
    if _encoded_size(result) > SNAPSHOT_MAX_BYTES - 4096:
        result['swarm'].pop('tasks', None)
    return result


def level_of(row):
    level = str(row.get('alert_level') or '')
    return level if level in LEVELS else 'normal'


def regional_record(row):
    if row.get('dynamic_source') or row.get('group_id') not in (None, '', 'machine_pool'):
        return row
    if row.get('group_id') != 'machine_pool' and row.get('group') not in ('全部机器', '全部大区机器', '采集机器池'):
        return row
    machines = row.get('machines') or []
    regions = {m['region']: m.get('region_label') or m['region'] for m in machines if isinstance(m, dict) and m.get('region')}
    if len(regions) != 1:
        return row  # Historical multi-region sends cannot be split reliably.
    region, label = next(iter(regions.items()))
    return dict(row, region=region, group=label, dynamic_source='采集机器池' if row.get('group_id') else '全部机器')


def group_key(row, aliases):
    if row.get('dynamic_source'):
        return 'region:' + str(row.get('region') or 'unknown')
    name = str(row.get('group') or '全部大区机器')
    return str(row.get('group_id') or aliases.get(name) or name)


def stamp(row):
    try:
        return int(row.get('ts') or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def matches(row, query):
    parts = [row.get(key) for key in ('name', 'event', 'group', 'region', 'service', 'metric', 'value')]
    fields = 'region_label node role'
    for node in row.get('machines') or []:
        parts.extend(_fields(node, fields).values())
    return query in ' '.join(str(part or '') for part in parts).casefold()


def filter_history_list(rows, query='', status='', level='', kind=''):
    """Filter persisted records before pagination, preserving their time order."""
    result = []
    for row in rows:
        if status in ('active', 'recovered'):
            actual = 'recovered' if row.get('status') == 'recovered' else 'active'
            if actual != status:
                continue
        if level and level_of(row) != level:
            continue
        if kind and str(row.get('kind') or '') != kind:
            continue
        if query:
            extra = ' '.join(str(row.get(k) or '') for k in ('rule_id', 'rule_name', 'dynamic_source'))
            nodes = ' '.join(str(v or '') for node in row.get('machines') or [] if isinstance(node, dict)
                             for v in (node.get('ip'), node.get('id')))
            if not matches(row, query) and query not in (extra + ' ' + nodes).casefold():
                continue
        result.append(row)
    return result


def center_incidents(rows):
    """Newest first. Recovery delimits runs; never guess a key for legacy archives."""
    latest = {}
    incidents = []
    for row in rows:
        incident = str(row.get('incident_key') or '')
        key = (incident, str(row.get('incident_generation') or 0)) if incident else None
        if not key or key not in latest or row.get('status') == 'recovered':
            run = [row]
            incidents.append(run)
            if key:
                latest[key] = run
        else:
            latest[key].append(row)
    return incidents


def center_page(rows, query, view, page, size):
    """Aggregate once over archived records, returning summaries only for the requested page."""
    import time
    from backend.alert_controls import disposition
    now = int(time.time() * 1000)
    states = dict(open=0, acknowledged=0, recovered=0, muted=0, suppressed=0, maintenance=0)
    categories = dict(resource=0, docker=0, swarm=0, node=0)
    regions = {}
    items = []
    start = (page - 1) * size
    total = 0
    cutoff = now - {'24h': 1, '7d': 7, '30d': 30}.get(view.get('range'), 0) * 86400000
    for run in center_incidents(rows):
        row = run[0]
        if cutoff < now and stamp(row) < cutoff:
            continue
        kind = str(row.get('kind') or '')
        category = ('swarm' if kind.startswith('swarm') else 'docker' if kind.startswith('docker')
                    else 'node' if kind == 'heartbeat' else 'resource')
        labels = {m['region']: m.get('region_label') or m['region'] for m in row.get('machines') or []
                  if isinstance(m, dict) and m.get('region')}
        if row.get('region'):
            labels.setdefault(row['region'], row['region'])
        regions.update(labels)
        if view.get('region') and view['region'] not in labels:
            continue
        if view.get('level') and level_of(row) != view['level']:
            continue
        if query and not any(query in str(item.get('id')).casefold() for item in run) and not filter_history_list(run, query):
            continue
        state = disposition(row, now).get('state')
        if state not in states:
            state = 'open'
        if row.get('status') == 'recovered':
            state = 'recovered'
        categories[category] += 1
        if view.get('category') and view['category'] != category:
            continue
        states[state] += 1
        if view.get('status') and view['status'] != state:
            continue
        if start <= total < start + size:
            items.append(dict(summary(row), state=state, category=category,
                              first_at=run[-1].get('at') or row.get('at'),
                              archives=[_fields(item, 'id at status') for item in run] if len(run) > 1 else []))
        total += 1
    return dict(ok=True, items=items, total=total, page=page, page_size=size,
                pages=max(1, (total + size - 1) // size), states=states, categories=categories, regions=regions)


def summary(row, *, preview=False):
    fields = ('id kind status alert_level name event at last_at notify_count group region service metric '
              'value threshold duration count has_snapshot note dynamic_source cooldown_sec evidence_id')
    result = _fields(row, fields)
    nodes = []
    for item in (row.get('machines') or [])[:4 if preview else 30]:
        node = _fields(item, 'id region region_label node role action_region action_role action_kind '
                             'alert_value alert_status')
        if node:
            stats = resource_summary(item.get('stats'))
            if stats:
                node['stats'] = stats
            nodes.append(node)
    result['machines'] = nodes
    return result


def active_keys(node):
    runtime = node.get('runtime_state') or {}
    alerts = runtime.get('active_alerts')
    if not isinstance(alerts, dict):
        return None
    if node.get('enabled') is False:
        return set()
    levels = {str(rule['id']): str(rule.get('alert_level') or 'normal')
              for rule in node.get('rules') or [] if rule.get('id') and rule.get('enabled') is not False}
    return {
        (str(row.get('rule_id') or row.get('id')), str(row.get('kind') or ''),
         str(row.get('service') or ''), str(row.get('alert_tier') or levels[str(row.get('rule_id') or row.get('id'))]))
        for row in alerts.values() if isinstance(row, dict) and str(row.get('rule_id') or row.get('id')) in levels
    }


def grouped(rows, query, aliases, active=None):
    groups = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = group_key(row, aliases)
        group = groups.setdefault(key, {})
        level = level_of(row)
        bucket = group.setdefault(level, {'level': level, 'count': 0, 'latest': None, 'active': {}})
        if row.get('record_status') != 'error':
            incident = str(row.get('incident_key') or '') or tuple(
                str(row.get(key) or '') for key in ('rule_id', 'name', 'kind', 'metric', 'service')
                if key != 'name' or not row.get('rule_id'))
            bucket['active'].setdefault(incident, row if row.get('status') != 'recovered' else None)
        if not query or matches(row, query):
            bucket['count'] += 1
            if bucket['latest'] is None:
                bucket['latest'] = row
    items = []
    for key, group in groups.items():
        buckets = [group[level] for level in LEVELS if level in group and group[level]['count']]
        if not buckets:
            continue
        latest = max((bucket['latest'] for bucket in buckets), key=stamp)
        levels = []
        for bucket in buckets:
            live = [row for row in bucket['active'].values() if row and (not query or matches(row, query))
                    and (active is None or (str(row.get('rule_id') or ''), str(row.get('kind') or ''),
                                            str(row.get('service') or ''), level_of(row)) in active)]
            live.sort(key=stamp, reverse=True)
            levels.append({'level': bucket['level'], 'count': bucket['count'],
                           'active_count': len(live), 'latest': summary(bucket['latest'], preview=True),
                           'current': [summary(row, preview=True) for row in live[:3]]})
        items.append({'key': key, 'name': str(latest.get('group') or '全部大区机器'), 'ts': stamp(latest),
                      'count': sum(row['count'] for row in levels), 'levels': levels, 'active_known': active is not None})
    return sorted(items, key=lambda group: group['ts'], reverse=True)


def history_groups(rows, query, aliases):
    groups = {}
    for row in rows:
        if query and not matches(row, query):
            continue
        key = group_key(row, aliases)
        group = groups.setdefault(key, {'key': key, 'name': str(row.get('group') or '全部大区机器'),
                                        **({'dynamic': True} if row.get('dynamic_source') else {}), 'latest_level': level_of(row), 'latest_status': row.get('status'),
                                        'latest_event': str(row.get('event') or row.get('name') or '')[:300],
                                        'latest_at': row.get('at'), 'count': 0})
        group['count'] += 1
    return list(groups.values())


def history_machine_key(node):
    if not isinstance(node, dict) or not node.get('region') or not node.get('role'):
        return ''
    return json.dumps([str(node['region']), str(node['role'])], ensure_ascii=False, separators=(',', ':'))


def history_group_members(cfg, groups, key):
    group = next((item for item in groups if isinstance(item, dict) and str(item.get('id') or '') == key), None)
    if group is None and key not in ('全部大区机器', '全部机器'):
        return None
    ids = {str(value) for value in (group.get('machine_ids') or [])} if group is not None else None
    members = []
    for region, config in (cfg.get('regions') or {}).items():
        if not isinstance(config, dict):
            continue
        for machine in config.get('machines') or []:
            if not isinstance(machine, dict):
                continue
            role = str(machine.get('role') or '')
            if not role:
                continue
            if ids is None or str(machine.get('id') or '') in ids or f'{region}:{role}' in ids:
                members.append({'region': region, 'region_label': config.get('name'),
                                'role': role, 'node': machine.get('name')})
    return members


def history_machine_choices(nodes, can_access):
    machines, seen = [], set()
    for node in nodes:
        key = history_machine_key(node)
        if not key or key in seen:
            continue
        seen.add(key)
        if can_access(node['region'], node['role']):
            region = str(node.get('region_label') or node['region'])
            name = str(node.get('node') or node['role'])
            role = str(node['role'])
            machines.append({'key': key, 'label': f'{region} / {name}' + (f' · {role}' if role != name else '')})
    return sorted(machines, key=lambda machine: machine['label'].casefold())


def nodeboard_preview(rows, machines):
    preview = {}
    for record in sorted((row for row in rows if isinstance(row, dict)
                          and row.get('test_fixture') == 'nodeboard-v1'), key=stamp, reverse=True):
        for node in record.get('machines') or []:
            if not isinstance(node, dict):
                continue
            identity = (str(node.get('region') or ''), str(node.get('role') or ''))
            machine = machines.get(':'.join(identity))
            if not machine or identity in preview:
                continue
            status = record.get('preview_state')
            stats = _fields(node.get('stats'), 'cpu mem_used mem_total disk_used disk_total')
            sampled = node.get('sampled_at')
            ts = int(sampled * 1000) if type(sampled) in (int, float) and math.isfinite(sampled) else stamp(record)
            preview[identity] = {**machine, 'id': str(record.get('id') or ''), 'ts': ts if stats else 0, 'stats': stats,
                                 'state': status if status in ('error', 'stale', 'waiting') else 'ok',
                                 'level': level_of(record) if record.get('status') != 'recovered' else '',
                                 'event': str(record.get('event') or '')[:160]}
    return list(preview.values())[:40]
