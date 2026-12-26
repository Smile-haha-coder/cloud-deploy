"""Install and populate the operational model under the startup migration lock."""
from __future__ import annotations

from account_password import stored_password
from database.model_v4 import LINKS, SCHEMA_VERSION, UPGRADEABLE_SCHEMA_VERSIONS, TABLES, decode, encode
from database.operational_schema import OPERATION_LINK_TABLES, OPERATIONS_DDL, RECORDS
from database.operations import record_data, save_records, split_monitor, split_notification
from database.relational_storage import Repository


_V5_BASTION_FIELDS = {
    'sessions': {'external_code': 'id', 'machine_role': 'role', 'status_code': 'status',
                 'display_name': 'name', 'session_ocid': 'session_ocid', 'expires_label': 'expire_time',
                 'ip_address': 'ip', 'ssh_user': 'ssh_user', 'preferred': 'preferred_for_machine'},
    'bastion_requests': {'external_code': 'id', 'machine_role': 'role', 'status_code': 'status',
                         'kind_code': 'kind', 'event_label': 'at', 'error_text': 'error',
                         'summary': 'summary', 'session_ocid': 'session_ocid'},
}
_RECORD_COLUMNS = ('id', 'scope_user_id', 'record_key', 'ordinal', 'org_id',
                   'del_flag', 'creator', 'modifier', 'created', 'modified')
LINK_TABLES = frozenset(TABLES[name] for name in LINKS) | OPERATION_LINK_TABLES


def _copy_bastion_v5(repo, kind, table, next_table):
    last_id = 0
    while True:
        repo.cursor.execute(f'SELECT * FROM {table} WHERE id>%s ORDER BY id LIMIT 500', (last_id,))
        source = repo.cursor.fetchall()
        if not source:
            return
        converted = []
        for old in source:
            item = decode(old['extra_json']) or {}
            for column, key in _V5_BASTION_FIELDS[kind].items():
                if old[column] is not None:
                    item[key] = bool(old[column]) if column == 'preferred' else old[column]
            columns = {name: old[name] for name in _RECORD_COLUMNS}
            if columns['org_id'] is None:
                columns['org_id'] = 1
            converted.append({**columns, **record_data(repo, kind, item)})
        names = tuple(converted[0])
        repo.cursor.executemany(
            f"INSERT INTO {next_table} ({','.join(names)}) VALUES ({','.join(['%s'] * len(names))})",
            [tuple(item.values()) for item in converted],
        )
        last_id = source[-1]['id']


def _upgrade_record_tables(store, connection):
    """Replace each v5 table only after its complete copy has been verified."""
    with connection.cursor(store._dict_cursor) as cursor:
        repo = Repository(cursor, store._generator, 'migration')
        repo.read_index()
        for kind, spec in RECORDS.items():
            table = spec.table
            previous, next_table = table + '_V5', table + '_V6'
            cursor.execute(f'SHOW COLUMNS FROM {table}')
            old_columns = {row['Field'] for row in cursor.fetchall()}
            if 'actor_user_id' not in old_columns:
                # A restart may resume after the atomic rename.
                cursor.execute(f'DROP TABLE IF EXISTS {previous}')
                continue
            cursor.execute(f'DROP TABLE IF EXISTS {next_table}')
            cursor.execute(OPERATIONS_DDL[table].replace(f' {table} (', f' {next_table} (', 1))
            if kind in _V5_BASTION_FIELDS:
                _copy_bastion_v5(repo, kind, table, next_table)
            else:
                cursor.execute(f'SHOW COLUMNS FROM {next_table}')
                names = ','.join(f"`{col['Field']}`" for col in cursor.fetchall())
                cursor.execute(f'INSERT INTO {next_table} ({names}) SELECT {names} FROM {table}')
            cursor.execute(f'SELECT (SELECT COUNT(*) FROM {table}) AS old_count, '
                           f'(SELECT COUNT(*) FROM {next_table}) AS new_count')
            counts = cursor.fetchone()
            if counts['old_count'] != counts['new_count']:
                raise RuntimeError(f'{table} 迁移前后记录数不一致')
            connection.commit()
            cursor.execute(f'RENAME TABLE {table} TO {previous}, {next_table} TO {table}')
            cursor.execute(f'DROP TABLE {previous}')


def upgrade_operations(store, connection):
    with connection.cursor() as cursor:
        cursor.execute('SHOW COLUMNS FROM SCHEMA_VERSION LIKE %s', ('operational_ready',))
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE SCHEMA_VERSION ADD operational_ready TINYINT NOT NULL DEFAULT 0 COMMENT '业务数据迁移完成'")
        cursor.execute('SHOW COLUMNS FROM USER_ACCOUNT LIKE %s', ('last_login_at',))
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE USER_ACCOUNT ADD last_login_at DATETIME(6) NULL COMMENT '最近成功登录时间 UTC'")
        cursor.execute('SELECT table_name,constraint_name FROM information_schema.TABLE_CONSTRAINTS '
                       "WHERE table_schema=DATABASE() AND constraint_type='FOREIGN KEY'")
        allowed = set(TABLES.values())
        for table, constraint in cursor.fetchall():
            if table.upper() in allowed:
                # Names come from MySQL metadata. Quote each identifier as a literal name.
                table, constraint = table.replace('`', '``'), constraint.replace('`', '``')
                cursor.execute(f'ALTER TABLE `{table}` DROP FOREIGN KEY `{constraint}`')
        for statement in OPERATIONS_DDL.values():
            cursor.execute(statement)
        cursor.execute('SELECT schema_version FROM SCHEMA_VERSION WHERE schema_slot=1')
        version = cursor.fetchone()
    if version and version[0] in (4, 5):
        _upgrade_record_tables(store, connection)
    if version and version[0] in UPGRADEABLE_SCHEMA_VERSIONS:
        with connection.cursor() as cursor:
            cursor.execute("SELECT TABLE_NAME FROM information_schema.COLUMNS "
                           "WHERE TABLE_SCHEMA=DATABASE() AND COLUMN_NAME='org_id'")
            existing = {row[0].upper() for row in cursor.fetchall()}
            for table in sorted(LINK_TABLES & existing):
                cursor.execute(f'ALTER TABLE `{table}` DROP COLUMN `org_id`')
    connection.begin()
    with connection.cursor(store._dict_cursor) as cursor:
        cursor.execute('SELECT schema_version,operational_ready FROM SCHEMA_VERSION WHERE schema_slot=1 FOR UPDATE')
        state = cursor.fetchone()
        if not state or state['schema_version'] not in (*UPGRADEABLE_SCHEMA_VERSIONS, SCHEMA_VERSION):
            raise RuntimeError('业务数据迁移需要有效的 v4 至 v8 数据库')
        cursor.execute('SELECT id,password,profile_mask,profile_extra,extra_json FROM USER_ACCOUNT FOR UPDATE')
        for account in cursor.fetchall():
            profile = decode(account['profile_extra']) or {}
            extra = decode(account['extra_json']) or {}
            if account['password'] is None and 'password' not in profile and 'password' not in extra:
                continue
            password = account['password'] or profile.get('password') or extra.get('password')
            hashed = stored_password(password)
            if hashed == account['password'] and 'password' not in profile and 'password' not in extra:
                continue
            profile.pop('password', None)
            extra.pop('password', None)
            cursor.execute('UPDATE USER_ACCOUNT SET password=%s,profile_mask=%s,profile_extra=%s,extra_json=%s WHERE id=%s',
                           (hashed, account['profile_mask'] | 1, encode(profile), encode(extra), account['id']))
        cursor.execute('SELECT id,role_code,permissions,actions,field_mask FROM ACCESS_ROLE WHERE del_flag=0 FOR UPDATE')
        for role in cursor.fetchall():
            menus = decode(role['permissions'])
            if not isinstance(menus, list) or role['role_code'] == 'admin' or '*' in menus or 'admin' in menus:
                continue
            previous = decode(role['actions'])
            previous = previous if isinstance(previous, dict) else {}
            default = ['read'] if role['role_code'] == 'readonly' else ['read', 'create', 'update', 'delete']
            actions = {menu: (previous[menu] if isinstance(previous.get(menu), list) else default)
                       for menu in menus if isinstance(menu, str)}
            if actions != previous:
                cursor.execute('UPDATE ACCESS_ROLE SET actions=%s,field_mask=%s WHERE id=%s',
                               (encode(actions), role['field_mask'] | 8, role['id']))
        if state['operational_ready']:
            if state['schema_version'] != SCHEMA_VERSION:
                cursor.execute('UPDATE SCHEMA_VERSION SET schema_version=%s,modifier=%s,modified=UTC_TIMESTAMP() '
                               'WHERE schema_slot=1', (SCHEMA_VERSION, 'migration'))
                connection.commit()
            return
        repo = Repository(cursor, store._generator, 'migration')
        repo.read_index()
        for name in ('USER_STATE', 'PUBLIC_STATE'):
            cursor.execute(f'SELECT * FROM {name} WHERE del_flag=0')
            for row in cursor.fetchall():
                kind = row['state_key']
                value = decode(row['data_json'])
                if kind not in RECORDS or not isinstance(value, list):
                    continue
                uid = repo.index.codes['cdp_user'].get(row.get('user_id'), '')
                if kind == 'deploys':
                    uid = ''
                save_records(repo, kind, uid, value)
                cursor.execute(f'UPDATE {name} SET del_flag=1,modifier=%s,modified=UTC_TIMESTAMP() WHERE id=%s',
                               ('migration', row['id']))
        cursor.execute("SELECT id,config_value FROM CONFIG_ITEM WHERE config_key='node_monitor' AND del_flag=0")
        row = cursor.fetchone()
        if row:
            payload = decode(row['config_value'])
            split_monitor(repo, payload)
            cursor.execute('UPDATE CONFIG_ITEM SET config_value=%s WHERE id=%s', (encode(payload), row['id']))
        cursor.execute('SELECT id,user_id,data_json FROM USER_PREFERENCE WHERE del_flag=0')
        for row in cursor.fetchall():
            owner = repo.index.codes['cdp_user'].get(row['user_id'])
            if owner:
                preferences = decode(row['data_json'])
                split_notification(repo, owner, preferences, authoritative=False)
                cursor.execute('UPDATE USER_PREFERENCE SET data_json=%s WHERE id=%s', (encode(preferences), row['id']))
        cursor.execute('UPDATE SCHEMA_VERSION SET schema_version=%s,operational_ready=1,modifier=%s,modified=UTC_TIMESTAMP() '
                       'WHERE schema_slot=1', (SCHEMA_VERSION, 'migration'))
    connection.commit()
