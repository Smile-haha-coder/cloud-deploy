"""Prepare a numeric-ID seed and a rollback dump from the existing v2 database."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.connection_config import configure_mysql_environment
from database.bootstrap_mysql import CORE_TABLES, TABLES, _require_supported_mysql, _statements
from database.model_v4 import make_seed
from database.seed_sql import SQL_HEADER, render_inserts
from database.upgrade_operations import upgrade_operations
from database.model_mapping import (ENTITY_SECTIONS, FIELDS, GRANT_TABLES, PUBLIC_STATES,
                                    separate_node_monitor, split_user_scope)
from mysql_storage import MySQLStorage, SCHEMA_VERSION, _split_sql_fields

V2_TABLES = (
    'cdp_org', 'cdp_schema_version', 'cdp_config_section', 'cdp_role', 'cdp_user',
    'cdp_user_group', 'cdp_region', 'cdp_machine', 'cdp_user_role_rel', 'cdp_user_group_rel',
    'cdp_resource_grant', 'cdp_user_profile', 'cdp_user_preference', 'cdp_user_credential',
    'cdp_runtime_state', 'cdp_legacy_recovery',
)
AUDIT = ('org_id', 'creator', 'modifier', 'created', 'modified')


def read_v2(connection, driver):
    """Read one consistent snapshot from a dedicated v2 schema."""
    with connection.cursor(driver.cursors.DictCursor) as cursor:
        cursor.execute('SHOW FULL TABLES')
        tables = [tuple(row.values()) for row in cursor.fetchall()]
        if set(tables) != {(table, 'BASE TABLE') for table in V2_TABLES}:
            raise RuntimeError('目标库不是仅含应用表的完整 v2 库')
        cursor.execute('SHOW TRIGGERS')
        if cursor.fetchall():
            raise RuntimeError('目标库存在触发器，请先核对')
        definitions = {}
        records = {}
        for table in V2_TABLES:
            cursor.execute(f'SHOW CREATE TABLE {table}')
            definitions[table] = cursor.fetchone()['Create Table']
            cursor.execute(f'SELECT * FROM {table}')
            records[table] = list(cursor.fetchall())
    version = records['cdp_schema_version']
    if len(version) != 1 or version[0]['id'] != 1 or version[0]['schema_version'] != 2 or version[0]['del_flag']:
        raise RuntimeError('目标库缺少有效的 v2 版本标记')
    return definitions, records


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _normalize_fields(table, record, value):
    if table in {'cdp_user', 'cdp_role', 'cdp_user_group'}:
        value.pop('id', None)
    data, mask, values = _split_sql_fields(table, value)
    record['field_mask'] = record.get('field_mask', 0) | mask
    record['data_json'] = _json(data)
    for bit, ((_, column, _, _), item) in enumerate(zip(FIELDS[table], values)):
        if mask & (1 << bit):
            record[column] = item


def translate_v2(source):
    """Separate v2 data into the inputs for the numeric-ID model."""
    rows = copy.deepcopy(source)
    version = rows['cdp_schema_version'][0]
    summary = json.loads(version['source_summary'])
    version['schema_version'] = SCHEMA_VERSION
    version['entity_sections'] = 0
    audit = {key: version[key] for key in AUDIT}
    rows['cdp_user_resource_scope'] = []
    rows['cdp_public_state'] = []
    for table, _, _ in GRANT_TABLES.values():
        rows[table] = []
    sections = rows['cdp_config_section']
    public = []
    preferred = ''
    for section in sections:
        name = section['section_key']
        if name in ENTITY_SECTIONS:
            if not section['del_flag']:
                version['entity_sections'] |= ENTITY_SECTIONS[name]
        else:
            public.append(section)
            if name == 'global' and not section['del_flag']:
                preferred = (json.loads(section['data_json']) or {}).get('active_user_id', '')
    rows['cdp_config_section'] = public

    roles = {record['user_id']: record['role_id'] for record in rows['cdp_user_role_rel']}
    users = []
    for table in ('cdp_user', 'cdp_role', 'cdp_user_group', 'cdp_region', 'cdp_machine', 'cdp_user_profile'):
        for record in rows[table]:
            value = json.loads(record['data_json'])
            if table == 'cdp_user':
                uid = record['user_id']
                if not record['del_flag']:
                    users.append({'id': uid, 'enabled': record['enabled'] != 0, 'role_id': roles.get(uid)})
                for region, ordinal, scope in split_user_scope(value):
                    link = {'user_id': uid, 'region_code': region, 'ordinal': ordinal, 'scope_value': scope}
                    rows['cdp_user_resource_scope'].append({**link, **{key: record[key] for key in AUDIT}})
            if isinstance(value, dict):
                _normalize_fields(table, record, value)

    for record in rows.pop('cdp_resource_grant'):
        machine = record.pop('machine_key')
        kind = record.pop('principal_type')
        table, _, column = GRANT_TABLES[('machine' if machine else 'region', kind)]
        record[column] = record.pop('principal_id')
        if machine:
            record['machine_key'] = machine
        rows[table].append(record)

    preferences = {record['user_id']: json.loads(record['data_json'])
                   for record in rows['cdp_user_preference'] if not record['del_flag']}
    shared, alternate = separate_node_monitor(users, preferences, preferred)
    if shared:
        public.append({'section_key': 'node_monitor',
                       'ordinal': max((record['ordinal'] for record in public), default=-1) + 1,
                       'data_json': _json(shared), 'del_flag': 0, **audit})
    for record in rows['cdp_user_preference']:
        if record['user_id'] in preferences:
            record['data_json'] = _json(preferences[record['user_id']])
    for uid, node in sorted(alternate.items()):
        rows['cdp_legacy_recovery'].append({'source_path': f'mysql/cdp_user_preference/{uid}/node_alerts',
                                           'reason': '旧节点告警设置与公共配置不同',
                                           'raw_content': _json(node).encode('utf-8'), 'del_flag': 0, **audit})

    deployments, scoped = [], []
    for record in rows['cdp_runtime_state']:
        kind, uid = record['state_type'], record['owner_user_id']
        if kind == 'deploys' and not record['del_flag']:
            for item in json.loads(record['data_json']):
                if not isinstance(item, dict) or item.get('status') == 'running':
                    raise RuntimeError('部署历史包含未结束任务或异常记录，请先核对')
                deployments.append({**item, 'owner_user_id': uid or item.get('owner_user_id', '')})
        elif kind in PUBLIC_STATES and kind != 'deploys' and not uid:
            rows['cdp_public_state'].append({key: value for key, value in record.items() if key != 'owner_user_id'})
        else:
            scoped.append(record)
    if deployments:
        deployments.sort(key=lambda item: str(item.get('start') or ''), reverse=True)
        rows['cdp_public_state'].append({'state_type': 'deploys', 'data_json': _json(deployments),
                                         'del_flag': 0, **audit})
    rows['cdp_runtime_state'] = scoped
    summary.update(schema=SCHEMA_VERSION, upgraded_from=2, sections=len(public),
                   public_states=len(rows['cdp_public_state']), state_documents=len(scoped),
                   recovery_files=len(rows['cdp_legacy_recovery']))
    version['source_summary'] = _json(summary)
    return make_seed(rows)


def apply_script(connection, *scripts):
    with connection.cursor() as cursor:
        for script in scripts:
            for statement in _statements(script):
                cursor.execute(statement)
    connection.commit()


def verify_counts(connection, records, tables=None):
    with connection.cursor() as cursor:
        cursor.execute('SHOW FULL TABLES')
        if {(name.upper(), kind) for name, kind in cursor.fetchall()} != {
                (name.upper(), 'BASE TABLE') for name in (tables or records)}:
            raise RuntimeError('导入后的数据表集合不符')
        for table, rows in records.items():
            cursor.execute(f'SELECT COUNT(*) FROM `{table}`')
            if cursor.fetchone()[0] != len(rows):
                raise RuntimeError(f'导入后的记录数量不符: {table}')


def _write_new(path, value):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as output:
        output.write(value)
        output.flush()
        os.fsync(output.fileno())


def _drop_application_tables(connection):
    with connection.cursor() as cursor:
        cursor.execute('SHOW FULL TABLES')
        rows = cursor.fetchall()
        if any(kind != 'BASE TABLE' or (name not in V2_TABLES and name.upper() not in TABLES)
               for name, kind in rows):
            raise RuntimeError('专用库包含未知对象，已停止清表')
        if not rows:
            return
        cursor.execute('SET FOREIGN_KEY_CHECKS=0')
        try:
            names = ','.join(f'`{name}`' for name, _ in rows)
            cursor.execute('DROP TABLE ' + names)
            cursor.execute('SHOW FULL TABLES')
            if cursor.fetchall():
                raise RuntimeError('清表后目标库仍有表')
        finally:
            cursor.execute('SET FOREIGN_KEY_CHECKS=1')


def rebuild(store, backup_file, seed_file, execute=False):
    database = store._connection_options['database']
    lock = 'cdp:init:' + hashlib.sha256(database.encode('utf-8')).hexdigest()[:32]
    connection = store._connect()
    try:
        with connection.cursor() as cursor:
            _require_supported_mysql(cursor)
            cursor.execute('SELECT GET_LOCK(%s, 10)', (lock,))
            if cursor.fetchone()[0] != 1:
                raise RuntimeError('目标库正在初始化或重建')
        definitions, old = read_v2(connection, store._driver)
        new = translate_v2(old)
        if set(new) != CORE_TABLES:
            raise RuntimeError('重建数据表与新结构不一致')
        backup = SQL_HEADER + '\n'.join(statement + ';' for statement in definitions.values()) + '\n'
        backup += render_inserts(old)
        seed = render_inserts(new)
        ddl = (ROOT / 'database/mysql_ddl.sql').read_text(encoding='utf-8')
        _write_new(backup_file, backup)
        _write_new(seed_file, seed)
        if not execute:
            print(f'已导出旧结构 {len(old)} 张表及重建用的 {len(new)} 张表的数据。')
            return
        _drop_application_tables(connection)
        try:
            apply_script(connection, ddl, seed)
            verify_counts(connection, new, TABLES)
            upgrade_operations(store, connection)
        except Exception:
            connection.rollback()
            try:
                _drop_application_tables(connection)
                apply_script(connection, backup)
                verify_counts(connection, old)
            except Exception:
                raise RuntimeError('新版导入失败，自动恢复未完成，请使用刚生成的旧库备份 SQL') from None
            raise RuntimeError('新版导入失败，已恢复旧库结构和数据') from None
        print(f'已清除 {len(old)} 张旧表并重建 {len(new)} 张新表，数据条数已逐表核对。')
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, help='与 mysql.env 完全一致的专用库名')
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--apply', action='store_true', help='停止应用后清表重建，默认只导出')
    args = parser.parse_args()
    configure_mysql_environment(ROOT)
    store = MySQLStorage(os.environ['CDP_MYSQL_DSN'])
    if store._connection_options['database'] != args.database:
        parser.error('库名与实际配置不符')
    try:
        rebuild(store, args.backup, args.output, execute=args.apply)
    except store._driver.MySQLError as exc:
        raise SystemExit(f'MySQL 重建失败（错误码 {exc.args[0]}）') from None


if __name__ == '__main__':
    main()
