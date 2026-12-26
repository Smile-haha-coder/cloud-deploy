"""Map the existing API configuration to the relational MySQL model."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import json

ENTITY_SECTIONS = {'users': 1, 'roles': 2, 'user_groups': 4, 'regions': 8}
PUBLIC_STATES = frozenset({'deploys', 'milestones', 'milestone_plans', 'external_api', 'dingtalk_bot', 'ops_alert_settings'})
GRANT_TABLES = {
    (resource, principal): (f'cdp_{principal}_{resource}_rel',
                            ('region_code', 'machine_key', 'ordinal') if resource == 'machine'
                            else ('region_code', 'ordinal'), f'{principal}_id')
    for resource in ('region', 'machine') for principal in ('user', 'group')
}

# (JSON field, SQL column, type, maximum character or byte length)
FIELDS = {
    'cdp_user': [('login', 'login_name', 'text', 255), ('name', 'user_name', 'text', 255),
                 ('enabled', 'enabled', 'bool', 0), ('_scope_enabled', 'scope_enabled', 'bool', 0)],
    'cdp_role': [('name', 'role_name', 'text', 255), ('builtin', 'builtin', 'bool', 0),
                 ('perms', 'permissions', 'json', 0), ('actions', 'actions', 'json', 0)],
    'cdp_user_group': [('name', 'group_name', 'text', 255)],
    'cdp_region': [('name', 'region_name', 'text', 255), ('type', 'region_type', 'text', 64),
                   ('owner_user_id', 'owner_user_id', 'text', 120), ('visibility', 'visibility', 'text', 32),
                   ('timezone', 'timezone', 'text', 64), ('bastion_ocid', 'bastion_ocid', 'text', 255),
                   ('bastion_host', 'bastion_host', 'text', 255), ('oci_region', 'oci_region', 'text', 120),
                   ('ssh_user', 'ssh_user', 'text', 255), ('key_file', 'key_file', 'text', 1024)],
    'cdp_machine': [('role', 'machine_role', 'text', 255), ('ip', 'ip_address', 'text', 255),
                    ('deploy_role', 'deploy_role', 'text', 120), ('conn_type', 'conn_type', 'text', 64),
                    ('owner_user_id', 'owner_user_id', 'text', 120), ('visibility', 'visibility', 'text', 32),
                    ('id', 'machine_id', 'text', 255), ('machine_ocid', 'machine_ocid', 'text', 255),
                    ('swarm_host', 'swarm_host', 'text', 255), ('scp_host', 'scp_host', 'text', 255),
                    ('port', 'ssh_port', 'int', 0), ('user', 'login_user', 'text', 255),
                    ('ssh_user', 'ssh_user', 'text', 255), ('password', 'login_password', 'bytes', 65535),
                    ('auth_mode', 'auth_mode', 'text', 64), ('key_file', 'key_file', 'text', 1024)],
    'cdp_user_profile': [('password', 'login_password', 'bytes', 65535),
                         ('user_ocid', 'user_ocid', 'text', 255), ('tenancy_ocid', 'tenancy_ocid', 'text', 255),
                         ('fingerprint', 'fingerprint', 'text', 255), ('key_file', 'key_file', 'text', 1024)],
    'cdp_user_credential': [('user', 'login_user', 'text', 255), ('ssh_user', 'ssh_user', 'text', 255),
                            ('password', 'login_password', 'bytes', 65535), ('auth_mode', 'auth_mode', 'text', 64),
                            ('key_file', 'key_file', 'text', 1024)],
}


def split_fields(table, value):
    data = deepcopy(value)
    mask, values = 0, []
    for bit, (field, _, kind, limit) in enumerate(FIELDS.get(table, ())):
        item = data.get(field) if isinstance(data, dict) else None
        usable = (kind == 'bool' and isinstance(item, bool)) or (
            kind == 'int' and type(item) is int and -2147483648 <= item <= 2147483647) or (
            kind == 'json' and isinstance(item, (dict, list))) or (
            kind in ('text', 'bytes') and isinstance(item, str) and
            (len(item.encode('utf-8')) <= limit if kind == 'bytes' else len(item) <= limit))
        if usable:
            mask |= 1 << bit
            data.pop(field)
            values.append(int(item) if kind == 'bool' else item)
        else:
            values.append(None)
    return data, mask, values


def restore_fields(table, value, mask, values):
    if mask and not isinstance(value, dict):
        raise ValueError('数据库字段标记与 JSON 内容不一致')
    for bit, ((field, _, kind, _), item) in enumerate(zip(FIELDS.get(table, ()), values)):
        if mask & (1 << bit):
            if kind == 'json' and isinstance(item, (str, bytes, bytearray)):
                item = json.loads(item)
            value[field] = bool(item) if kind == 'bool' else item
    return value


def _strings(value, limit=120):
    return isinstance(value, list) and all(isinstance(item, str) and len(item) <= limit for item in value)


def split_user(value):
    data = deepcopy(value)
    data.pop('last_login_at', None)
    role = data.get('role_id')
    if isinstance(role, str) and len(role) <= 120:
        data['role_id'] = ''
    else:
        role = None
    groups = data.get('group_ids')
    if _strings(groups):
        data['group_ids'] = []
    return data, list(enumerate(groups)) if _strings(groups) else [], role


def split_user_scope(data):
    scope = data.get('resource_scope')
    if not isinstance(scope, dict):
        return []
    regions = scope.get('regions')
    if isinstance(scope.get('enabled'), bool):
        data['_scope_enabled'] = scope.pop('enabled')
    if not isinstance(regions, dict):
        return []
    rows = []
    for code, rules in regions.items():
        if (not code or len(code) > 120 or not isinstance(rules, dict) or
                set(rules) - {'all', 'machines'} or
                ('all' in rules and not isinstance(rules['all'], bool)) or
                ('machines' in rules and not _strings(rules['machines'], 250))):
            return []
        values = ['region']
        if 'all' in rules:
            values.append('all:1' if rules['all'] else 'all:0')
        if 'machines' in rules:
            values.extend(['machines', *('role:' + role for role in rules['machines'])])
        rows.extend((code, i, entry) for i, entry in enumerate(values))
    scope['regions'] = {}
    return rows


def restore_user_scope(data, rows):
    scope = data.get('resource_scope')
    if not isinstance(scope, dict):
        return
    if '_scope_enabled' in data:
        scope['enabled'] = data.pop('_scope_enabled')
    if scope.get('regions') == {}:
        for code, entry in rows:
            rules = scope['regions'].setdefault(code, {})
            if entry.startswith('all:'):
                rules['all'] = entry == 'all:1'
            elif entry == 'machines':
                rules['machines'] = []
            elif entry.startswith('role:'):
                rules['machines'].append(entry[5:])


def grant_link_rows(grants):
    links = {key: [] for key in GRANT_TABLES}
    for code, machine, kind, ordinal, principal in grants:
        resource = 'machine' if machine else 'region'
        links[(resource, kind)].append((code, machine, ordinal, principal) if machine else (code, ordinal, principal))
    return links


def separate_node_monitor(users, preferences, preferred_user=''):
    """Lift the legacy runner's node settings into one shared configuration."""
    active = {str(row['id']): row for row in users if row.get('enabled') is not False}
    candidates = []
    removed = {}
    for uid, value in preferences.items():
        monitor = value.get('ops_monitor')
        node = monitor.pop('node_alerts', None) if isinstance(monitor, dict) else None
        if not isinstance(node, dict):
            continue
        removed[uid] = node
        if uid in active:
            auto = node.get('auto')
            enabled = isinstance(auto, dict) and auto.get('enabled') is True
            candidates.append((bool(node.get('rules')), enabled, active[uid].get('role_id') == 'admin',
                               uid == preferred_user, uid))
    if not candidates:
        return {}, removed
    uid = max(candidates)[-1]
    node = removed[uid]
    return ({'runner_user_id': uid, 'node_alerts': node},
            {owner: other for owner, other in removed.items() if other != node})


def _split_grants(data, machine_key):
    grants = []
    for field, kind in (('visibility_user_ids', 'user'), ('visibility_group_ids', 'group')):
        values = data.get(field)
        if _strings(values):
            data[field] = []
            grants.extend((machine_key, kind, ordinal, value)
                          for ordinal, value in enumerate(values))
    return grants


def split_region(value):
    data = deepcopy(value)
    if not isinstance(data, dict):
        return data, 0, [], []
    grants = _split_grants(data, '')
    machines = data.get('machines')
    if not isinstance(machines, list) or not all(isinstance(item, dict) for item in machines):
        return data, 0, [], grants
    data.pop('machines')
    separated = []
    roles = [machine.get('role') for machine in machines]
    counts = Counter(role for role in roles if isinstance(role, str) and role and len(role) <= 250)
    for ordinal, machine in enumerate(machines):
        role = roles[ordinal]
        key = 'role:' + role if isinstance(role, str) and role and len(role) <= 250 and counts[role] == 1 else f'order:{ordinal}'
        grants.extend(_split_grants(machine, key))
        separated.append((key, ordinal, machine))
    return data, 1, separated, grants


def restore_grants(data, grants):
    if not isinstance(data, dict):
        return data
    for field, kind in (('visibility_user_ids', 'user'), ('visibility_group_ids', 'group')):
        if data.get(field) == []:
            data[field] = [value for _, value in sorted(grants.get(kind, []))]
    return data


def split_preferences(value):
    data = deepcopy(value)
    credentials = []
    for field, kind in (('machine_creds', 'machine'), ('region_creds', 'region')):
        values = data.get(field)
        if isinstance(values, dict) and all(isinstance(key, str) and len(key) <= 255 for key in values):
            data[field] = {}
            credentials.extend((kind, ordinal, key, item) for ordinal, (key, item) in enumerate(values.items()))
    return data, credentials


def restore_preferences(value, credentials):
    if not isinstance(value, dict):
        return value
    for field, kind in (('machine_creds', 'machine'), ('region_creds', 'region')):
        if value.get(field) == {}:
            value[field] = {key: item for credential_type, _, key, item in sorted(credentials, key=lambda row: row[1])
                            if credential_type == kind}
    return value
