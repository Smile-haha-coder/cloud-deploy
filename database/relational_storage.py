"""MySQL reads and writes for the numeric-key schema."""
from __future__ import annotations

import os
import copy
import time
from collections import defaultdict
from contextlib import contextmanager

from database.model_mapping import (ENTITY_SECTIONS, FIELDS, GRANT_TABLES, PUBLIC_STATES,
                                    grant_link_rows, restore_fields, restore_grants, restore_preferences,
                                    restore_user_scope, split_fields, split_preferences, split_region,
                                    split_user, split_user_scope)
from database.model_v4 import (ENTITY_CODES, GLOBAL_TABLES, LINKS, NATURAL_KEYS, ORG_ID,
                               SCHEMA_VERSION, TABLES, KeyIndex, decode, encode, logical,
                               physical, profile_columns)
from database.snowflake import runtime_generator
from database.operational_schema import RECORDS
from database import operations
from storage import UPLOAD_USER_PREF_KEYS, USER_PREF_KEYS, USER_PROFILE_KEYS, _safe_user_id


def field_record(table, value):
    data, mask, fields = split_fields(table, value)
    result = {'data_json': encode(data)}
    if table in FIELDS:
        result['field_mask'] = mask
        result.update({column: encode(item) if kind == 'json' and item is not None else item
                       for (_, column, kind, _), item in zip(FIELDS[table], fields)})
    return result


def field_document(table, row):
    data = decode(row['data_json'])
    return restore_fields(table, data, row.get('field_mask', 0),
                          [row.get(field[1]) for field in FIELDS.get(table, ())])


def global_records(document):
    records = {table: [] for table in GLOBAL_TABLES}
    layout = 0
    doc = dict(document or {})
    for key, value in doc.items():
        if key in USER_PREF_KEYS:
            continue
        if key == 'upload' and isinstance(value, dict):
            value = {name: item for name, item in value.items() if name not in UPLOAD_USER_PREF_KEYS}
        if key in ('users', 'roles', 'user_groups'):
            if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
                raise ValueError(f'{key} 必须为对象数组')
            layout |= ENTITY_SECTIONS[key]
            table = {'users': 'cdp_user', 'roles': 'cdp_role', 'user_groups': 'cdp_user_group'}[key]
            identifier = ENTITY_CODES[table][0]
            for ordinal, original in enumerate(value):
                row = dict(original)
                code = str(row.pop('id', '') or '')
                if not code or len(code) > (32 if key == 'users' else 120):
                    raise ValueError(f'{key} 编码为空或过长')
                if key == 'users':
                    for field in USER_PROFILE_KEYS:
                        row.pop(field, None)
                    row, groups, role = split_user(row)
                    if role:
                        records['cdp_user_role_rel'].append({'user_id': code, 'role_id': role})
                    for order, group in groups:
                        records['cdp_user_group_rel'].append({'user_id': code, 'ordinal': order, 'group_id': group})
                    for region, order, scope in split_user_scope(row):
                        records['cdp_user_resource_scope'].append(
                            {'user_id': code, 'region_code': region, 'ordinal': order, 'scope_value': scope})
                records[table].append({identifier: code, 'ordinal': ordinal, **field_record(table, row)})
        elif key == 'regions':
            if not isinstance(value, dict):
                raise ValueError('regions 必须为对象')
            layout |= ENTITY_SECTIONS[key]
            grants = []
            for ordinal, (code, region) in enumerate(value.items()):
                if not code or len(code) > 120:
                    raise ValueError('大区编码为空或过长')
                data, separated, machines, access = split_region(region)
                records['cdp_region'].append({'region_code': code, 'ordinal': ordinal, 'machine_split': separated,
                                               **field_record('cdp_region', data)})
                for machine, order, item in machines:
                    records['cdp_machine'].append({'region_code': code, 'machine_key': machine, 'ordinal': order,
                                                   **field_record('cdp_machine', item)})
                grants.extend((code, *entry) for entry in access)
            for resource, items in grant_link_rows(grants).items():
                table, fields, principal = GRANT_TABLES[resource]
                records[table] = [dict(zip((*fields, principal), item)) for item in items]
        else:
            if not key or len(key) > 120:
                raise ValueError('配置项编码为空或过长')
            records['cdp_config_section'].append({'section_key': key, 'ordinal': len(records['cdp_config_section']),
                                                  'data_json': encode(value)})
    return layout, records


def load_config(records, layout):
    config = {row['section_key']: decode(row['data_json']) for row in records['cdp_config_section']}
    roles = {row['user_id']: row['role_id'] for row in records['cdp_user_role_rel']}
    groups, scopes, grants, machines = (defaultdict(list) for _ in range(4))
    for row in records['cdp_user_group_rel']:
        groups[row['user_id']].append(row['group_id'])
    for row in records['cdp_user_resource_scope']:
        scopes[row['user_id']].append((row['region_code'], row['scope_value']))
    for (resource, kind), (table, _, principal) in GRANT_TABLES.items():
        for row in records[table]:
            grants[(row['region_code'], row.get('machine_key', ''))].append((kind, row['ordinal'], row[principal]))

    def resource_grants(code, machine):
        grouped = defaultdict(list)
        for kind, ordinal, principal in grants[(code, machine)]:
            grouped[kind].append((ordinal, principal))
        return grouped

    for row in records['cdp_machine']:
        code = row['region_code']
        value = field_document('cdp_machine', row)
        machines[code].append(restore_grants(value, resource_grants(code, row['machine_key'])))
    for section, table in (('users', 'cdp_user'), ('roles', 'cdp_role'), ('user_groups', 'cdp_user_group')):
        if not layout & ENTITY_SECTIONS[section]:
            continue
        key = ENTITY_CODES[table][0]
        values = []
        for row in records[table]:
            code = row[key]
            value = field_document(table, row)
            value['id'] = code
            if section == 'users':
                if value.get('role_id') == '' and code in roles:
                    value['role_id'] = roles[code]
                if value.get('group_ids') == []:
                    value['group_ids'] = groups[code]
                restore_user_scope(value, scopes[code])
            values.append(value)
        config[section] = values
    if layout & ENTITY_SECTIONS['regions']:
        regions = {}
        for row in records['cdp_region']:
            code = row['region_code']
            value = restore_grants(field_document('cdp_region', row), resource_grants(code, ''))
            if row['machine_split'] and isinstance(value, dict):
                value['machines'] = machines[code]
            regions[code] = value
        config['regions'] = regions
    return config


class Repository:
    def __init__(self, cursor, generator, actor):
        self.cursor = cursor
        self.generator = generator
        self.actor = actor
        self.index = KeyIndex()

    def version(self, lock=False):
        self.cursor.execute('SELECT schema_version,entity_sections,operational_ready FROM SCHEMA_VERSION WHERE schema_slot=1 AND del_flag=0'
                            + (' FOR UPDATE' if lock else ''))
        row = self.cursor.fetchone()
        if not row or row['schema_version'] != SCHEMA_VERSION:
            raise RuntimeError('MySQL 尚未初始化或模式版本不匹配')
        return row

    def read_index(self):
        parts = [f"SELECT '{table}' AS entity,id,{column} AS code,NULL AS region_id,"
                 f"NULL AS machine_role,NULL AS ordinal FROM {TABLES[table]}"
                 for table, (_, column) in ENTITY_CODES.items()]
        parts.append("SELECT 'cdp_machine',id,machine_code,region_id,machine_role,ordinal FROM MACHINE")
        self.cursor.execute(' UNION ALL '.join(parts))
        machines = []
        for row in self.cursor.fetchall():
            if row['entity'] == 'cdp_machine':
                machines.append(row)
            else:
                self.index.register(row['entity'], row['code'], row['id'])
        for row in sorted(machines, key=lambda item: (item['ordinal'], item['id'])):
            region = self.index.codes['cdp_region'][row['region_id']]
            self.index.register_machine(region, row['code'], row['machine_role'], row['id'])

    def user_id(self, code):
        self.cursor.execute('SELECT id,user_code FROM USER_ACCOUNT WHERE user_code=%s', (code,))
        row = self.cursor.fetchone()
        return row['id'] if row and row['user_code'] == code else None

    def rows(self, table, where=None, *, active=False, lock=False):
        where = where or {}
        filters = [f'`{key}` <=> %s' for key in where]
        if active and table not in LINKS:
            filters.append('del_flag=0')
        sql = f'SELECT * FROM {TABLES[table]}'
        if filters:
            sql += ' WHERE ' + ' AND '.join(filters)
        self.cursor.execute(sql + (' FOR UPDATE' if lock else ''), tuple(where.values()))
        return list(self.cursor.fetchall())

    def insert(self, table, row, link=False):
        values = {'creator': self.actor, 'modifier': self.actor, **row}
        if not link:
            values.setdefault('org_id', ORG_ID)
        if not link and 'id' not in values:
            values['id'] = self.generator.next()
        columns = ','.join(f'`{key}`' for key in values)
        placeholders = ','.join('%s' for _ in values)
        self.cursor.execute(f'INSERT INTO {TABLES[table]} ({columns},created,modified) '
                            f'VALUES ({placeholders},UTC_TIMESTAMP(),UTC_TIMESTAMP())', tuple(values.values()))
        return values.get('id', self.cursor.lastrowid)

    def update(self, table, identifier, fields):
        assignments = ','.join(f'`{key}`=%s' for key in fields)
        self.cursor.execute(f'UPDATE {TABLES[table]} SET {assignments},modifier=%s,modified=UTC_TIMESTAMP() WHERE id=%s',
                            (*fields.values(), self.actor, identifier))

    def ensure_entity(self, table, code):
        if code and code not in self.index.ids[table]:
            column = ENTITY_CODES[table][1]
            fields = {column: code, 'ordinal': 0, 'extra_json': '{}', 'del_flag': 1}
            identifier = self.insert(table, fields)
            self.index.register(table, code, identifier)

    def _ensure_references(self, table, row):
        fields = {'user_id': 'cdp_user', 'role_id': 'cdp_role', 'group_id': 'cdp_user_group',
                  'region_code': 'cdp_region', 'owner_user_id': 'cdp_user'}
        if table in ENTITY_CODES:
            fields.pop(ENTITY_CODES[table][0], None)
        for key, target in fields.items():
            self.ensure_entity(target, row.get(key))
        if table == 'cdp_user_resource_scope' and row['scope_value'].startswith('role:'):
            code = row['region_code']
            role = row['scope_value'][5:]
            if role not in self.index.machine_roles[code]:
                identifier = self.insert('cdp_machine', {
                    'region_id': self.index.ids['cdp_region'][code], 'machine_code': 'role:' + role,
                    'machine_role': role, 'ordinal': 0, 'extra_json': '{}', 'del_flag': 1,
                })
                self.index.register_machine(code, 'role:' + role, role, identifier)

    @staticmethod
    def _same(key, before, after):
        if key in ('data_json', 'extra_json', 'config_value', 'profile_extra', 'permissions', 'actions'):
            return decode(before) == decode(after)
        return before == after

    def sync(self, table, rows, where=None):
        keys = NATURAL_KEYS[table]
        link = table in LINKS
        previous = {}
        for raw in self.rows(table, where, lock=True):
            old = logical(table, raw, self.index)
            previous[tuple(old[key] for key in keys)] = raw
        seen = set()
        for row in rows:
            natural = tuple(row[key] for key in keys)
            if natural in seen:
                raise ValueError(f'{TABLES[table]} 业务键重复')
            seen.add(natural)
            self._ensure_references(table, row)
            data = physical(table, row, self.index)
            if not link:
                data['del_flag'] = 0
            prior = previous.get(natural)
            if prior:
                changes = {key: value for key, value in data.items()
                           if not self._same(key, prior.get(key), value)}
                if changes:
                    self.update(table, prior['id'], changes)
                identifier = prior['id']
            else:
                identifier = self.insert(table, data, link)
            if table in ENTITY_CODES:
                self.index.register(table, natural[0], identifier)
            elif table == 'cdp_machine':
                self.index.register_machine(*natural, row.get('machine_role'), identifier)
        for natural in previous.keys() - seen:
            row = previous[natural]
            if link:
                self.cursor.execute(f'DELETE FROM {TABLES[table]} WHERE id=%s', (row['id'],))
            elif not row['del_flag']:
                self.update(table, row['id'], {'del_flag': 1})


class RelationalStorage:
    def configure_repository(self, actor):
        self._generator = runtime_generator()
        self._actor = actor
        self._schema_verified = False

    @contextmanager
    def _repository(self, *, write=False, index=True, schema_state=False):
        with self._transaction() as connection:
            with connection.cursor(self._dict_cursor) as cursor:
                repo = Repository(cursor, self._generator, self._actor())
                # Verify the schema on first access. Only config and readiness
                # reads need to fetch the live marker again.
                state = repo.version() if schema_state or not self._schema_verified else None
                if state is not None:
                    self._schema_verified = True
                if index:
                    repo.read_index()
                yield repo, state

    def validate_ready(self):
        try:
            with self._repository(index=False, schema_state=True):
                pass
        except self._driver.MySQLError:
            raise RuntimeError('MySQL 模式不可用，请先执行新版 DDL 和迁移 DML') from None

    def load_global_config(self, *, with_profiles=False, with_monitor_history=True):
        with self._repository(schema_state=True) as (repo, state):
            rows = {}
            profiles = {}
            for table in GLOBAL_TABLES:
                ordered = sorted(repo.rows(table, active=True), key=lambda row: (row.get('ordinal', 0), row['id']))
                rows[table] = [logical(table, row, repo.index) for row in ordered]
                if with_profiles and table == 'cdp_user':
                    for row in ordered:
                        profiles[row['user_code']] = self._profile_fields(row)
            data = load_config(rows, state['entity_sections'])
            last_logins = {row['user_code']: row.get('last_login_at') for row in rows['cdp_user']}
            for user in data.get('users', ()):
                if value := last_logins.get(user['id']):
                    user['last_login_at'] = value.isoformat(timespec='seconds') + 'Z'
            if state['operational_ready']:
                operations.restore_monitor(repo, data.get('node_monitor'), history=with_monitor_history)
            return (data, profiles) if with_profiles else data

    def load_global_with_profiles(self, *, with_monitor_history=True):
        return self.load_global_config(with_profiles=True, with_monitor_history=with_monitor_history)

    def load_session_access(self):
        """Read live account identities and roles for read-only settings requests."""
        required = ENTITY_SECTIONS['users'] | ENTITY_SECTIONS['roles']
        with self._repository(index=False, schema_state=True) as (repo, state):
            if (state['entity_sections'] & required) != required:
                return None
            repo.cursor.execute(
                'SELECT u.user_code,u.login_name,u.user_name,u.enabled,u.scope_enabled,u.field_mask,'
                'u.extra_json AS data_json,r.role_code '
                'FROM USER_ACCOUNT u LEFT JOIN USER_ROLE l ON l.user_id=u.id '
                'LEFT JOIN ACCESS_ROLE r ON r.id=l.role_id WHERE u.del_flag=0')
            users = []
            for row in repo.cursor.fetchall():
                user = field_document('cdp_user', row)
                role_id = user.get('role_id')
                if role_id == '' and row['role_code'] is not None:
                    role_id = row['role_code']
                users.append({'id': row['user_code'], 'enabled': user.get('enabled'), 'role_id': role_id})
            repo.cursor.execute('SELECT role_code,role_name,builtin,permissions,actions,field_mask,'
                                'extra_json AS data_json FROM ACCESS_ROLE WHERE del_flag=0')
            roles = []
            for row in repo.cursor.fetchall():
                role = field_document('cdp_role', row)
                roles.append({'id': row['role_code'], 'perms': role.get('perms'), 'actions': role.get('actions')})
        return {'users': users, 'roles': roles}

    def save_global_config(self, data):
        data = copy.deepcopy(data or {})
        with self._repository(write=True, schema_state=True) as (repo, state):
            # Keep per-check storage authoritative while preserving the API shape.
            shared = data.get('node_monitor')
            if isinstance(shared, dict):
                old = repo.rows('cdp_config_section', {'config_key': 'node_monitor'}, active=True)
                previous = decode(old[0]['config_value']) if old else {}
                if int(shared.get('history_revision') or 0) > int(previous.get('history_revision') or 0):
                    repo.cursor.execute('UPDATE MONITOR_CHECK SET del_flag=1,modifier=%s,modified=UTC_TIMESTAMP() '
                                        'WHERE del_flag=0', (repo.actor,))
                operations.split_monitor(repo, shared)
            layout, records = global_records(data)
            for table, rows in records.items():
                repo.sync(table, rows)
            if state['entity_sections'] != layout:
                repo.cursor.execute('UPDATE SCHEMA_VERSION SET entity_sections=%s,modifier=%s,modified=UTC_TIMESTAMP() '
                                    'WHERE schema_slot=1', (layout, repo.actor))
        return {'ok': True, 'backend': 'mysql'}

    @staticmethod
    def _profile(row):
        if not row or row['profile_extra'] is None:
            return {}
        fields = [row['password' if column == 'login_password' else column]
                  for _, column, _, _ in FIELDS['cdp_user_profile']]
        return restore_fields('cdp_user_profile', decode(row['profile_extra']), row['profile_mask'], fields)

    def load_user_profile(self, user_id):
        if not user_id:
            return {}
        with self._repository(index=False) as (repo, _):
            rows = repo.rows('cdp_user', {'user_code': user_id})
            return self._profile_fields(rows[0]) if rows else {}

    def record_login(self, user_id, verifier):
        with self._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute('UPDATE USER_ACCOUNT SET last_login_at=UTC_TIMESTAMP(6) '
                                'WHERE user_code=%s AND del_flag=0 AND COALESCE(enabled,1)=1 '
                                'AND BINARY password=BINARY %s', (user_id, verifier))
            return repo.cursor.rowcount == 1

    def _profile_fields(self, row):
        return {key: value for key, value in self._profile(row).items() if key in USER_PROFILE_KEYS}

    def list_user_profile_ids(self):
        with self._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT user_code FROM USER_ACCOUNT WHERE profile_extra IS NOT NULL ORDER BY user_code')
            return [row['user_code'] for row in repo.cursor.fetchall()]

    def existing_account_codes(self):
        with self._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT user_code FROM USER_ACCOUNT')
            return {row['user_code'] for row in repo.cursor.fetchall()}

    def save_user_profile(self, user_id, profile):
        with self._repository(write=True) as (repo, _):
            repo.ensure_entity('cdp_user', user_id)
            identifier = repo.index.ids['cdp_user'][user_id]
            old = repo.rows('cdp_user', {'id': identifier}, lock=True)[0]
            value = self._profile(old)
            value.update({key: profile[key] for key in USER_PROFILE_KEYS if key in profile})
            data = profile_columns(field_record('cdp_user_profile', value))
            changes = {key: item for key, item in data.items() if not repo._same(key, old[key], item)}
            if changes:
                repo.update('cdp_user', identifier, changes)
        return {'ok': True, 'backend': 'mysql'}

    def load_user_prefs(self, user_id):
        if not user_id:
            return {}
        with self._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT id FROM USER_ACCOUNT WHERE user_code=%s', (user_id,))
            row = repo.cursor.fetchone()
            if not row:
                return {}
            scope = {'user_id': row['id']}
            repo.index.register('cdp_user', user_id, row['id'])
            rows = repo.rows('cdp_user_preference', scope, active=True)
            credentials = [(row['credential_type'], row['ordinal'], row['credential_key'],
                            field_document('cdp_user_credential', {**row, 'login_password': row['password']}))
                           for row in repo.rows('cdp_user_credential', scope, active=True)]
            return restore_preferences(decode(rows[0]['data_json']), credentials) if rows else {}

    def add_ssh_folder(self, user_id, name):
        from backend.ssh_folders import add_folder
        if not user_id:
            return {'ok': False, 'error': 'user_id required'}
        with self._repository(write=True, index=False) as (repo, _):
            # Lock the user row as well as the preference row, which may not exist yet.
            repo.cursor.execute('SELECT id FROM USER_ACCOUNT WHERE user_code=%s FOR UPDATE', (user_id,))
            user = repo.cursor.fetchone()
            if not user:
                return {'ok': False, 'error': '用户不存在'}
            scope = {'user_id': user['id']}
            repo.index.register('cdp_user', user_id, user['id'])
            rows = repo.rows('cdp_user_preference', scope, active=True, lock=True)
            prefs = decode(rows[0]['data_json']) if rows else {}
            terminal = dict(prefs.get('terminal') or {})
            try:
                folders = add_folder(terminal, name)
            except ValueError as exc:
                return {'ok': False, 'error': str(exc)}
            terminal['ssh_folders'] = folders
            prefs['terminal'] = terminal
            repo.sync('cdp_user_preference', [{'user_id': user_id, 'data_json': encode(prefs)}], scope)
        return {'ok': True, 'ssh_folders': folders}

    def load_shared_alert_settings(self, *, include_templates=True):
        with self._repository(index=False) as (repo, _):
            monitor = operations.load_alert_settings(repo)
            if include_templates:
                operations.restore_notification(repo, '', {'ops_monitor': monitor})
            return monitor

    def save_shared_alert_settings(self, monitor, *, save_templates=False, save_accounts=True, keep_templates=()):
        with self._repository(write=True, index=False) as (repo, _):
            operations.save_alert_settings(repo, monitor, save_accounts=save_accounts)
            if save_templates:
                notify = {key: copy.deepcopy(monitor['notify'][key])
                          for key, _ in operations.TEMPLATE_LIBRARIES if key in monitor.get('notify', {})}
                operations.split_notification(repo, '', {'ops_monitor': {'notify': notify}}, keep_ids=keep_templates)
        return {'ok': True, 'backend': 'mysql'}

    def list_user_preference_ids(self):
        with self._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT u.user_code FROM USER_PREFERENCE p JOIN USER_ACCOUNT u ON p.user_id=u.id '
                                'WHERE p.del_flag=0 ORDER BY u.user_code')
            return [row['user_code'] for row in repo.cursor.fetchall()]

    def save_user_prefs(self, user_id, prefs):
        value = dict(prefs or {})
        if isinstance(value.get('ops_monitor'), dict):
            value['ops_monitor'] = {key: item for key, item in value['ops_monitor'].items() if key != 'node_alerts'}
        with self._repository(write=True) as (repo, _):
            repo.ensure_entity('cdp_user', user_id)
            scope = {'user_id': repo.index.ids['cdp_user'][user_id]}
            old = repo.rows('cdp_user_preference', scope, active=True, lock=True)
            document = decode(old[0]['data_json']) if old else {}
            old_credentials = [
                (row['credential_type'], row['ordinal'], row['credential_key'],
                 field_document('cdp_user_credential', {**row, 'login_password': row['password']}))
                for row in repo.rows('cdp_user_credential', scope, active=True)
            ]
            merged = restore_preferences(document or {}, old_credentials)
            if isinstance(value.get('ops_monitor'), dict):
                current = merged.get('ops_monitor') or {}
                value['ops_monitor'] = {**current, **{
                    key: item for key, item in value['ops_monitor'].items() if key not in operations.PUBLIC_ALERT_SECTIONS
                }}
            monitor = merged.get('ops_monitor') if isinstance(merged.get('ops_monitor'), dict) else None
            if isinstance(value.get('ops_monitor'), dict):
                monitor = value['ops_monitor']
            notify = monitor.get('notify') if isinstance(monitor, dict) else None
            if isinstance(notify, dict):
                for key, _library in operations.TEMPLATE_LIBRARIES:
                    notify.pop(key, None)
            for field in ('machine_creds', 'region_creds'):
                if field not in value:
                    continue
                incoming = value.pop(field)
                current = dict(merged.get(field) or {})
                if not isinstance(incoming, dict):
                    raise ValueError('SSH 凭据需要按机器或大区保存')
                for key, change in incoming.items():
                    if not isinstance(change, dict):
                        raise ValueError('SSH 凭据格式无效')
                    previous = current.get(key) or {}
                    current[key] = {**previous, **{k: v for k, v in change.items()
                                                    if v not in ('', None) or k not in previous}}
                merged[field] = current
            if isinstance(value.get('terminal'), dict):
                terminal = dict(merged.get('terminal') or {})
                incoming = dict(value['terminal'])
                if isinstance(incoming.get('ssh_hosts'), list):
                    previous_hosts = {row.get('id'): row for row in terminal.get('ssh_hosts') or []
                                      if isinstance(row, dict) and row.get('id')}
                    for host in incoming['ssh_hosts']:
                        if not isinstance(host, dict):
                            continue
                        previous = previous_hosts.get(host.get('id')) or {}
                        for field in ('password', 'key_file', 'sudo_password'):
                            if not host.get(field) and previous.get(field):
                                host[field] = previous[field]
                value['terminal'] = {**terminal, **incoming}
            merged.update(value)
            merged['_meta'] = {'user_id': user_id, 'storage': 'mysql', 'schema': 1}
            preferences, credentials = split_preferences(merged)
            repo.sync('cdp_user_preference', [{'user_id': user_id, 'data_json': encode(preferences)}], scope)
            repo.sync('cdp_user_credential', [
                {'user_id': user_id, 'credential_type': kind, 'ordinal': order, 'credential_key': key,
                 **field_record('cdp_user_credential', value)} for kind, order, key, value in credentials
            ], scope)
        return {'ok': True, 'backend': 'mysql'}

    @staticmethod
    def _state_table(state_type, user_id):
        return 'cdp_public_state' if state_type in PUBLIC_STATES and not user_id else 'cdp_runtime_state'

    def load_runtime_state(self, state_type, user_id=''):
        table = self._state_table(state_type, user_id)
        with self._repository(index=False) as (repo, _):
            user = None
            if user_id:
                repo.cursor.execute('SELECT id FROM USER_ACCOUNT WHERE user_code=%s', (user_id,))
                user = repo.cursor.fetchone()
                if user:
                    repo.index.register('cdp_user', user_id, user['id'])
            if state_type in RECORDS:
                rows = operations.load_records(repo, state_type, user_id)
                if rows is not None:
                    return rows
            scope = {'state_key': state_type}
            if table == 'cdp_runtime_state':
                if user_id:
                    if not user:
                        return None
                    scope['user_id'] = user['id']
                else:
                    scope['user_id'] = None
            rows = repo.rows(table, scope, active=True)
            return decode(rows[0]['data_json']) if rows else None

    def save_runtime_state(self, state_type, user_id, data):
        user_id = str(user_id or '')
        table = self._state_table(state_type, user_id)
        with self._repository(write=True) as (repo, _):
            if state_type in RECORDS and isinstance(data, list):
                repo.ensure_entity('cdp_user', user_id)
                return operations.save_records(repo, state_type, user_id, data)
            scope = {'state_key': state_type}
            record = {'state_type': state_type, 'data_json': encode(data)}
            if table == 'cdp_runtime_state':
                repo.ensure_entity('cdp_user', user_id)
                scope['user_id'] = repo.index.ids['cdp_user'].get(user_id)
                record['owner_user_id'] = user_id
            repo.sync(table, [record], scope)
        return {'ok': True, 'backend': 'mysql'}

    def delete_alert_snapshots(self, user_id, keys):
        keys = tuple(key for key in keys if key.startswith('ops_alert_snapshot:'))
        if not keys:
            return
        with self._repository(write=True, index=False) as (repo, _):
            owner = repo.user_id(user_id) if user_id else None
            if user_id and owner is None:
                return
            slots = ','.join(('%s',) * len(keys))
            repo.cursor.execute(f'DELETE FROM USER_STATE WHERE user_id <=> %s AND state_key IN ({slots})',
                                (owner, *keys))

    def append_external_api_call(self, record, retention=1200):
        """Append one trace row without rewriting the app-key state document."""
        item = dict(record or {})
        call_id = str(item.get('id') or '')
        if not call_id:
            raise ValueError('外部接口调用记录缺少 ID')
        item.setdefault('app_id', '')
        item.setdefault('endpoint', '')
        item.setdefault('request_id', '')
        item.setdefault('status', 'failed')
        item.setdefault('started_at', '')
        item.setdefault('completed_at', '')
        item.setdefault('duration_ms', 0)
        item.setdefault('http_status', 500)
        from database.operations import digest, insert, record_data
        limit = max(100, min(10000, int(retention or 1200)))
        with self._repository(write=True, index=False) as (repo, _):
            fields = {'scope_user_id': 0, 'record_key': digest(['external_api_call', call_id]),
                      'ordinal': int(time.time()), **record_data(repo, 'external_api_calls', item)}
            insert(repo, 'EXTERNAL_API_CALL', fields)
            repo.cursor.execute(
                'DELETE FROM EXTERNAL_API_CALL WHERE scope_user_id=0 AND id NOT IN '
                '(SELECT id FROM (SELECT id FROM EXTERNAL_API_CALL WHERE scope_user_id=0 '
                'ORDER BY id DESC LIMIT %s) AS recent_calls)', (limit,))

    def update_external_api_call(self, call_id, changes):
        from database.operations import record_data
        with self._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute('SELECT * FROM EXTERNAL_API_CALL WHERE scope_user_id=0 '
                                'AND external_code=%s AND del_flag=0 FOR UPDATE', (str(call_id),))
            stored = repo.cursor.fetchone()
            if not stored:
                return False
            item = operations.unpack_record('external_api_calls', stored)
            patch = dict(changes or {})
            response = patch.pop('response', None)
            if response is None and any(key in patch for key in ('deployment_status', 'deployment_result')):
                response = dict(item.get('response') or {})
                response.update(status='completed',
                                deployment_status=patch.pop('deployment_status', ''),
                                summary=patch.pop('summary', ''),
                                result=patch.pop('deployment_result', None))
            item.update(patch)
            if response is not None:
                item['response'] = response
            fields = record_data(repo, 'external_api_calls', item)
            update = {key: value for key, value in fields.items() if key != 'external_code'}
            if update:
                operations.update(repo, 'EXTERNAL_API_CALL', stored['id'], update)
            return True

    def query_external_api_calls(self, params, retention=1200):
        query = {str(key): str(value or '').strip() for key, value in (params or {}).items()}
        try:
            limit = max(1, min(200, int(query.get('limit') or 50)))
            offset = max(0, min(int(retention or 1200), int(query.get('offset') or 0)))
        except (TypeError, ValueError):
            limit, offset = 50, 0
        clauses = ['scope_user_id=0', 'del_flag=0']
        values = []
        for key, column in (('app_id', 'app_code'), ('status', 'status_code'), ('endpoint', 'endpoint_code')):
            value = query.get(key)
            if value:
                clauses.append(f'{column}=%s')
                values.append(value[:120])
        search = query.get('q', '')[:200]
        if search:
            pattern = '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            clauses.append('(LOWER(external_code) LIKE LOWER(%s) OR LOWER(display_name) LIKE LOWER(%s) '
                           'OR LOWER(request_code) LIKE LOWER(%s) OR LOWER(endpoint_code) LIKE LOWER(%s) '
                           'OR LOWER(ip_address) LIKE LOWER(%s) OR LOWER(CAST(extra_json AS CHAR)) LIKE LOWER(%s))')
            values.extend([pattern] * 6)
        where = ' AND '.join(clauses)
        with self._repository(index=False) as (repo, _):
            repo.cursor.execute(f'SELECT COUNT(*) AS total FROM EXTERNAL_API_CALL WHERE {where}', tuple(values))
            total = int((repo.cursor.fetchone() or {}).get('total') or 0)
            repo.cursor.execute(f'SELECT * FROM EXTERNAL_API_CALL WHERE {where} ORDER BY id DESC LIMIT %s OFFSET %s',
                                (*values, limit, offset))
            rows = [operations.unpack_record('external_api_calls', row) for row in repo.cursor.fetchall()]
        return {'items': rows, 'total': total, 'limit': limit, 'offset': offset,
                'retention': {'max_records': min(10000, int(retention or 1200))}}

    def prune_bastion_history(self):
        """Physically remove expired sessions and old application records in short transactions."""
        from datetime import datetime, timezone
        from bastion_sessions import session_is_expired
        from bastion_workflow import BASTION_REQUEST_RETENTION_DAYS, bastion_request_is_old

        with self._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute(
                'DELETE FROM BASTION_SESSION WHERE org_id=1 '
                'AND expires_at<=UTC_TIMESTAMP(6) ORDER BY id LIMIT 500'
            )
        with self._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute(
                'DELETE FROM BASTION_REQUEST WHERE org_id=1 '
                'AND COALESCE(requested_at, created)<UTC_TIMESTAMP(6)-INTERVAL %s DAY '
                'ORDER BY id LIMIT 500', (BASTION_REQUEST_RETENTION_DAYS,)
            )
        now = datetime.now(timezone.utc)
        filters = {'sessions': session_is_expired, 'bastion_requests': bastion_request_is_old}
        with self._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute(
                "SELECT id,state_key,data_json FROM USER_STATE WHERE org_id=1 "
                "AND state_key IN ('sessions','bastion_requests') AND del_flag=0 FOR UPDATE"
            )
            for stored in repo.cursor.fetchall():
                rows = decode(stored['data_json'])
                if isinstance(rows, list):
                    is_old = filters[stored['state_key']]
                    kept = [row for row in rows if not isinstance(row, dict) or not is_old(row, now)]
                    if len(kept) != len(rows):
                        repo.update('cdp_runtime_state', stored['id'], {'data_json': encode(kept)})

    def purge_bastion_sessions(self, user_id, should_remove):
        with self._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute('SELECT id FROM USER_ACCOUNT WHERE user_code=%s AND del_flag=0', (user_id,))
            owner = repo.cursor.fetchone()
            if not owner:
                return [], []
            owner_id = owner['id']
            kept, removed = operations.purge_sessions(repo, owner_id, should_remove)
            repo.cursor.execute("SELECT id,data_json FROM USER_STATE WHERE org_id=1 AND user_id=%s AND state_key='sessions'",
                                (owner_id,))
            for legacy in repo.cursor.fetchall():
                payload = decode(legacy['data_json'])
                if not isinstance(payload, list):
                    continue
                remaining = [row for row in payload if not isinstance(row, dict) or not should_remove(row)]
                if len(remaining) != len(payload):
                    repo.update('cdp_runtime_state', legacy['id'], {'data_json': encode(remaining)})
            return kept, removed

    def delete_deployment_records(self, deploy_ids, may_delete):
        """Mark only the authorized deployment rows as deleted."""
        with self._repository(write=True, index=False) as (repo, _):
            marks = ','.join(['%s'] * len(deploy_ids))
            repo.cursor.execute(
                f'SELECT * FROM DEPLOYMENT WHERE org_id=%s AND scope_user_id=0 '
                f'AND del_flag=0 AND external_code IN ({marks}) FOR UPDATE',
                (ORG_ID, *deploy_ids),
            )
            stored = repo.cursor.fetchall()
            selected = []
            storage_ids = []
            for item in stored:
                row = operations.unpack_record('deploys', item)
                if may_delete(row):
                    selected.append(row)
                    storage_ids.append(item['id'])
            if storage_ids:
                marks = ','.join(['%s'] * len(storage_ids))
                count = repo.cursor.execute(
                    f'UPDATE DEPLOYMENT SET del_flag=1,modifier=%s,modified=UTC_TIMESTAMP() '
                    f'WHERE org_id=%s AND del_flag=0 AND id IN ({marks})',
                    (repo.actor, ORG_ID, *storage_ids),
                )
                if count != len(storage_ids):
                    raise RuntimeError('部署记录已变更，请刷新后重试')
                return selected
            if stored:
                return []
            # Older installations may have a public state document before
            # deployment rows have been migrated into their own table.
            repo.cursor.execute("SELECT id FROM STATE_COLLECTION WHERE org_id=%s AND state_key='deploys' AND scope_user_id=0",
                                (ORG_ID,))
            if repo.cursor.fetchone():
                return []
            legacy = repo.rows('cdp_public_state', {'state_key': 'deploys'}, active=True, lock=True)
            rows = decode(legacy[0]['data_json']) if legacy else None
            if not isinstance(rows, list):
                return []
            wanted = set(deploy_ids)
            keep = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if row.get('id') in wanted and may_delete(row):
                    selected.append(row)
                else:
                    keep.append(row)
            if selected:
                repo.read_index()
                operations.save_records(repo, 'deploys', '', keep)
            return selected

    def state_owners(self, state_type):
        with self._repository(index=False) as (repo, _):
            if state_type in RECORDS:
                repo.cursor.execute('SELECT u.user_code FROM STATE_COLLECTION s JOIN USER_ACCOUNT u ON s.scope_user_id=u.id '
                                    'WHERE s.state_key=%s AND s.del_flag=0', (state_type,))
                users = [row['user_code'] for row in repo.cursor.fetchall()]
                if users:
                    return users
            repo.cursor.execute('SELECT u.user_code FROM USER_STATE s JOIN USER_ACCOUNT u ON s.user_id=u.id '
                                'WHERE s.state_key=%s AND s.del_flag=0', (state_type,))
            return [row['user_code'] for row in repo.cursor.fetchall()]

    def load_legacy_unassigned_prefs(self):
        value = self.load_runtime_state('legacy_unassigned_prefs', '')
        return value if isinstance(value, dict) else {}

    def save_legacy_unassigned_prefs(self, prefs):
        if self.load_legacy_unassigned_prefs():
            return {'ok': True, 'existing': True}
        return self.save_runtime_state('legacy_unassigned_prefs', '', dict(prefs or {}))

    def user_cache_dir(self, user_id, base_cache):
        path = os.path.normpath(os.path.join(base_cache, 'users', _safe_user_id(user_id)))
        os.makedirs(path, exist_ok=True)
        return path

    def save_machine_sample(self, region, role, values, source='monitor'):
        with self._repository(write=True) as (repo, _):
            operations.save_sample(repo, region, role, values, source)

    def save_pool_alert_result(self, user_id, mon):
        from task_runtime import apply_monitor_results

        with self._repository(write=True) as (repo, _):
            rows = repo.rows('cdp_config_section', {'config_key': 'node_monitor'}, active=True, lock=True)
            if not rows:
                return
            row = rows[0]
            shared = decode(row['config_value']) or {}
            if shared.get('runner_user_id') != user_id:
                return
            result = dict(mon.get('node_alerts') or {})
            report = result.pop('last_result', None)
            result.pop('history', None)
            if report and not report.get('skipped') and int(shared.get('history_revision') or 0) == mon['_node_history_revision']:
                operations._save_checks(repo, [report])
            merged = apply_monitor_results({'node_alerts': shared.get('node_alerts') or {}},
                                           {'node_alerts': result, '_checked_kinds': ['node_alerts']})
            shared['node_alerts'] = merged['node_alerts']
            repo.update('cdp_config_section', row['id'], {'config_value': encode(shared)})

    def append_ops_event(self, user_id, level, module, message, detail):
        with self._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT id FROM USER_ACCOUNT WHERE user_code=%s', (user_id,))
            user = repo.cursor.fetchone()
            operations.insert(repo, 'OPS_EVENT', {'owner_user_id': user['id'] if user else 0,
                              'event_at': operations.utc_now(), 'level_code': str(level)[:16],
                              'module_name': str(module)[:64], 'message': str(message)[:512],
                              'detail_text': str(detail or '')[:2000]})
