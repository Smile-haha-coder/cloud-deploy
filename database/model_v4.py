"""Map API business codes to the internal numeric keys used by MySQL."""
from __future__ import annotations

import json
from collections import defaultdict

from database.model_mapping import FIELDS
from database.snowflake import Snowflake

SCHEMA_VERSION = 8
UPGRADEABLE_SCHEMA_VERSIONS = (4, 5, 6, 7)
ORG_ID = 1
TABLES = {
    'cdp_org': 'ORGANIZATION', 'cdp_schema_version': 'SCHEMA_VERSION',
    'cdp_config_section': 'CONFIG_ITEM', 'cdp_role': 'ACCESS_ROLE',
    'cdp_user_group': 'USER_GROUP', 'cdp_user': 'USER_ACCOUNT',
    'cdp_region': 'REGION', 'cdp_machine': 'MACHINE',
    'cdp_user_role_rel': 'USER_ROLE', 'cdp_user_group_rel': 'USER_GROUP_MEMBER',
    'cdp_user_region_rel': 'USER_REGION', 'cdp_group_region_rel': 'GROUP_REGION',
    'cdp_user_machine_rel': 'USER_MACHINE', 'cdp_group_machine_rel': 'GROUP_MACHINE',
    'cdp_user_resource_scope': 'USER_RESOURCE_SCOPE',
    'cdp_user_preference': 'USER_PREFERENCE', 'cdp_user_credential': 'USER_CREDENTIAL',
    'cdp_runtime_state': 'USER_STATE', 'cdp_public_state': 'PUBLIC_STATE',
    'cdp_legacy_recovery': 'LEGACY_RECORD',
}
ENTITY_CODES = {'cdp_user': ('user_id', 'user_code'), 'cdp_role': ('role_id', 'role_code'),
                'cdp_user_group': ('group_id', 'group_code'), 'cdp_region': ('region_code', 'region_code')}
LINKS = {
    'cdp_user_role_rel': ('user_id',),
    'cdp_user_group_rel': ('user_id', 'ordinal'),
    'cdp_user_region_rel': ('region_code', 'ordinal'),
    'cdp_group_region_rel': ('region_code', 'ordinal'),
    'cdp_user_machine_rel': ('region_code', 'machine_key', 'ordinal'),
    'cdp_group_machine_rel': ('region_code', 'machine_key', 'ordinal'),
    'cdp_user_resource_scope': ('user_id', 'region_code', 'ordinal'),
}
NATURAL_KEYS = {
    **{table: (pair[0],) for table, pair in ENTITY_CODES.items()},
    **LINKS, 'cdp_machine': ('region_code', 'machine_key'),
    'cdp_config_section': ('section_key',), 'cdp_user_preference': ('user_id',),
    'cdp_user_credential': ('user_id', 'credential_type', 'credential_key'),
    'cdp_runtime_state': ('state_type', 'owner_user_id'), 'cdp_public_state': ('state_type',),
}
GLOBAL_TABLES = (
    'cdp_config_section', 'cdp_role', 'cdp_user_group', 'cdp_user', 'cdp_region', 'cdp_machine', *LINKS,
)
COLUMN_NAMES = {
    'cdp_config_section': {'section_key': 'config_key', 'data_json': 'config_value'},
    'cdp_user': {'data_json': 'extra_json'}, 'cdp_role': {'data_json': 'extra_json'},
    'cdp_user_group': {'data_json': 'extra_json'}, 'cdp_region': {'data_json': 'extra_json'},
    'cdp_machine': {'machine_key': 'machine_code', 'machine_id': 'external_code',
                    'login_password': 'password', 'data_json': 'extra_json'},
    'cdp_user_credential': {'login_password': 'password'},
    'cdp_runtime_state': {'state_type': 'state_key', 'owner_user_id': 'user_id'},
    'cdp_public_state': {'state_type': 'state_key'},
}
REFERENCES = {
    'user_id': 'cdp_user', 'group_id': 'cdp_user_group', 'role_id': 'cdp_role',
    'region_code': 'cdp_region', 'owner_user_id': 'cdp_user',
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def decode(value):
    return json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value


def profile_columns(row):
    from account_password import stored_password

    columns = {'profile_mask': row.get('field_mask', 0), 'profile_extra': row['data_json']}
    for _, column, _, _ in FIELDS['cdp_user_profile']:
        columns['password' if column == 'login_password' else column] = row.get(column)
    columns['password'] = stored_password(columns['password'])
    return columns


class KeyIndex:
    def __init__(self):
        self.ids = defaultdict(dict)
        self.codes = defaultdict(dict)
        self.machine_roles = defaultdict(dict)
        self.roles_by_machine = {}

    def register(self, table, key, identifier):
        self.ids[table][key] = identifier
        self.codes[table][identifier] = key

    def register_machine(self, region, code, role, identifier):
        self.register('cdp_machine', (region, code), identifier)
        if role:
            self.machine_roles[region].setdefault(role, identifier)
            self.roles_by_machine[identifier] = role

    def machine_for_credential(self, key):
        for code in sorted(self.ids['cdp_region'], key=len, reverse=True):
            prefix = code + ':'
            if key.startswith(prefix):
                return code, self.machine_roles[code].get(key[len(prefix):])
        return '', None


def physical(table, row, index):
    result = dict(row)
    if table in LINKS:
        result.pop('org_id', None)
    if table == 'cdp_org':
        result['id'] = result.pop('org_id')
        return result
    if table == 'cdp_schema_version':
        result.pop('id', None)
        result['schema_slot'] = 1
        return result
    if table == 'cdp_legacy_recovery':
        result.pop('id', None)
        return result
    if table in ENTITY_CODES:
        logical, name = ENTITY_CODES[table]
        result[name] = result.pop(logical)

    if table in ('cdp_user_machine_rel', 'cdp_group_machine_rel'):
        result['machine_id'] = index.ids['cdp_machine'][(result.pop('region_code'), result.pop('machine_key'))]
    if table == 'cdp_user_resource_scope':
        scope = result.pop('scope_value')
        result['scope_type'] = scope.split(':', 1)[0] if scope.startswith('role:') else scope
        result['machine_id'] = (index.machine_roles[result['region_code']][scope[5:]]
                                if scope.startswith('role:') else None)
    if table == 'cdp_user_credential':
        key = result['credential_key']
        region, machine = (index.machine_for_credential(key) if result['credential_type'] == 'machine'
                           else (key, None))
        result['machine_id'] = machine
        result['region_id'] = index.ids['cdp_region'].get(region)
    for key, target in REFERENCES.items():
        if key not in result or (table == 'cdp_region' and key == 'region_code'):
            continue
        value = result.pop(key)
        name = 'region_id' if key == 'region_code' else key
        result[name] = index.ids[target][value] if value else None
    for source, destination in COLUMN_NAMES.get(table, {}).items():
        if source in result:
            result[destination] = result.pop(source)
    return result


def logical(table, row, index):
    result = dict(row)
    if table in ENTITY_CODES:
        source, name = ENTITY_CODES[table]
        result[source] = result[name]
    if table in ('cdp_user_machine_rel', 'cdp_group_machine_rel'):
        result['region_code'], result['machine_key'] = index.codes['cdp_machine'][result['machine_id']]
    if 'region_id' in result and table != 'cdp_user_credential':
        result['region_code'] = index.codes['cdp_region'][result['region_id']]
    if table == 'cdp_user_resource_scope':
        scope = result['scope_type']
        if scope == 'role':
            scope += ':' + index.roles_by_machine[result['machine_id']]
        result['scope_value'] = scope
    for source, destination in COLUMN_NAMES.get(table, {}).items():
        if destination in result:
            result[source] = result[destination]
    for key, target in REFERENCES.items():
        if key in result and (key, table) not in {
                ('user_id', 'cdp_user'), ('group_id', 'cdp_user_group'),
                ('role_id', 'cdp_role'), ('region_code', 'cdp_region')} and key != 'region_code':
            if key == 'user_id' and table == 'cdp_runtime_state':
                continue
            result[key] = index.codes[target].get(result[key], '')
    return result


def _complete_entities(rows):
    """Give historical documents and references a local ID without enabling an account."""
    known = {table: {row[key] for row in rows[table]} for table, (key, _) in ENTITY_CODES.items()}
    for table, records in list(rows.items()):
        for row in records:
            for field, target in REFERENCES.items():
                value = row.get(field)
                if not value or value in known[target]:
                    continue
                key = ENTITY_CODES[target][0]
                extra = {'machine_split': 0} if target == 'cdp_region' else {}
                rows[target].append({key: value, 'ordinal': len(rows[target]), 'data_json': '{}',
                                     'del_flag': 1, 'org_id': ORG_ID, 'creator': 'migration',
                                     'modifier': 'migration', **extra})
                known[target].add(value)
    machines = {(row['region_code'], row.get('machine_role')) for row in rows['cdp_machine']}

    def archive_machine(region, role):
        if (region, role) in machines:
            return
        rows['cdp_machine'].append({'region_code': region, 'machine_key': 'role:' + role,
                                    'ordinal': 0, 'machine_role': role, 'data_json': '{}',
                                    'del_flag': 1, 'org_id': ORG_ID, 'creator': 'migration',
                                    'modifier': 'migration'})
        machines.add((region, role))

    for scope in rows['cdp_user_resource_scope']:
        if scope['scope_value'].startswith('role:'):
            archive_machine(scope['region_code'], scope['scope_value'][5:])
    for credential in rows['cdp_user_credential']:
        if credential['credential_type'] != 'machine':
            continue
        key = credential['credential_key']
        region = next((code for code in sorted(known['cdp_region'], key=len, reverse=True)
                       if key.startswith(code + ':')), '')
        role = key[len(region) + 1:]
        if region and role and len(role) <= 250:
            archive_machine(region, role)


def make_seed(source):
    rows = {table: [dict(row) for row in values] for table, values in source.items()}
    _complete_entities(rows)
    generator = Snowflake(1023)
    index = KeyIndex()
    for table, (key, _) in ENTITY_CODES.items():
        for row in rows[table]:
            index.register(table, row[key], generator.next())
    for row in rows['cdp_machine']:
        index.register_machine(row['region_code'], row['machine_key'], row.get('machine_role'), generator.next())
    profiles = {row['user_id']: row for row in rows.pop('cdp_user_profile') if not row.get('del_flag')}
    seed = {}
    for table, name in TABLES.items():
        converted = []
        for row in rows.get(table, ()):
            item = physical(table, row, index)
            if table in ENTITY_CODES:
                key = row[ENTITY_CODES[table][0]]
                item['id'] = index.ids[table][key]
                if table == 'cdp_user' and key in profiles:
                    item.update(profile_columns(profiles[key]))
            elif table == 'cdp_machine':
                item['id'] = index.ids[table][(row['region_code'], row['machine_key'])]
            elif table not in LINKS and table != 'cdp_org':
                item['id'] = generator.next()
            converted.append(item)
        seed[name] = converted
    return seed
