#!/usr/bin/env python3
"""Upgrade the version 1 MySQL model using shadow tables and an atomic swap."""
from __future__ import annotations

import json
import re
from pathlib import Path

from database.model_mapping import (FIELDS, ENTITY_SECTIONS, GRANT_TABLES, PUBLIC_STATES,
                                    grant_link_rows, split_user, split_region, split_preferences, split_user_scope)
from mysql_storage import SCHEMA_VERSION, _split_sql_fields

LEGACY_TABLES = frozenset({
    'cdp_schema_version', 'cdp_config_section', 'cdp_role', 'cdp_user',
    'cdp_region', 'cdp_user_profile', 'cdp_user_preference',
    'cdp_runtime_state', 'cdp_legacy_recovery',
})
AUDIT = 'is_deleted,created_by,updated_by,created_at,updated_at'


def _decode(value):
    if isinstance(value, (bytes, bytearray)):
        value = value.decode('utf-8')
    return json.loads(value) if isinstance(value, str) else value


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def upgrade_v1(conn, cur, existing_tables, ddl_path):
    if not LEGACY_TABLES.issubset(existing_tables):
        raise RuntimeError('旧版数据库表不完整，无法升级')
    ddl = Path(ddl_path).read_text(encoding='utf-8')
    new_tables = set(re.findall(r'CREATE TABLE IF NOT EXISTS\s+(cdp_\w+)', ddl))
    stage = {name: 'cdp_stage_' + name[4:] for name in new_tables}
    backup = {name: 'cdp_v1_' + name[4:] for name in LEGACY_TABLES}
    collisions = (set(stage.values()) | set(backup.values()) | (new_tables - LEGACY_TABLES)) & existing_tables
    if collisions:
        raise RuntimeError('发现升级暂存表、备份表或同名新表，请先核对数据库')

    # Reject values that cannot fit the requested new columns instead of
    # truncating audit identities or timestamps during the shadow-table copy.
    for table in sorted(LEGACY_TABLES):
        cur.execute(f'SELECT COUNT(*) FROM `{table}` WHERE CHAR_LENGTH(created_by)>32 '
                    "OR CHAR_LENGTH(updated_by)>32 OR created_at<'1970-01-01 00:00:01' "
                    "OR updated_at<'1970-01-01 00:00:01' OR created_at>'2038-01-19 03:14:06' "
                    "OR updated_at>'2038-01-19 03:14:06'")
        if cur.fetchone()[0]:
            raise RuntimeError(f'{table} 存在超过新字段范围的审计数据，请先核对')
    cur.execute('SELECT COUNT(*) FROM cdp_user WHERE CHAR_LENGTH(user_id)>32')
    if cur.fetchone()[0]:
        raise RuntimeError('旧版用户 ID 超过 32 个字符，无法写入审计字段，请先核对')

    cur.execute(f'SELECT section_key,ordinal,data_json,{AUDIT} FROM cdp_config_section')
    sections = cur.fetchall()
    groups = []
    for key, _, value, *audit in sections:
        if key != 'user_groups':
            continue
        value = _decode(value)
        if not isinstance(value, list) or any(not isinstance(row, dict) or not row.get('id') for row in value):
            raise RuntimeError('旧版用户组格式不符合新模型，请先核对')
        seen = set()
        for ordinal, row in enumerate(value):
            group_id = str(row['id'])
            if len(group_id) > 120 or group_id in seen:
                raise RuntimeError('旧版用户组 ID 重复或过长，请先核对')
            seen.add(group_id)
            groups.append((group_id, ordinal, row, tuple(audit)))

    for statement in (part.strip() for part in '\n'.join(
            line for line in ddl.splitlines() if not line.lstrip().startswith('--')).split(';')):
        if not statement:
            continue
        statement = re.sub(r'(CREATE TABLE IF NOT EXISTS\s+)(cdp_\w+)',
                           lambda match: match.group(1) + stage[match.group(2)], statement, count=1)
        cur.execute(statement)

    conn.begin()

    def insert(table, columns, values, audit, link=False):
        deleted, creator, modifier, created, modified = audit
        columns, values = list(columns), list(values)
        if table in FIELDS:
            index = columns.index('data_json')
            value = _decode(values[index])
            if table in {'cdp_user', 'cdp_role', 'cdp_user_group'}:
                value.pop('id', None)
            packed, mask, fields = _split_sql_fields(table, value)
            values[index] = _json(packed)
            columns += ['field_mask', *[field[1] for field in FIELDS[table]]]
            values += [mask, *fields]
        names = [*columns, 'org_id'] + ([] if link else ['del_flag']) + ['creator', 'modifier', 'created', 'modified']
        args = [*values, 1] + ([] if link else [deleted]) + [creator, modifier, created, modified]
        cur.execute(f"INSERT INTO `{stage[table]}` ({','.join(names)}) VALUES ({','.join(['%s'] * len(args))})", args)

    cur.execute(f"INSERT INTO `{stage['cdp_org']}` (org_id,org_name,del_flag,creator,modifier,created,modified) "
                "VALUES (1,'默认机构',0,'migration','migration',UTC_TIMESTAMP(),UTC_TIMESTAMP())")
    cur.execute(f'SELECT id,schema_version,source_summary,{AUDIT} FROM cdp_schema_version')
    for identifier, version, summary, *audit in cur.fetchall():
        if identifier != 1 or version != 1:
            raise RuntimeError('旧版数据库版本标记不正确')
        summary = _decode(summary)
        if isinstance(summary, dict):
            summary['schema'] = SCHEMA_VERSION
            summary['upgraded_from'] = 1
        layout = sum(ENTITY_SECTIONS.get(key, 0) for key, _, _, deleted, *_ in sections if not deleted)
        insert('cdp_schema_version', ('id', 'schema_version', 'entity_sections', 'source_summary'),
               (identifier, SCHEMA_VERSION, layout, _json(summary)), audit)

    for key, ordinal, value, *audit in sections:
        if key in ENTITY_SECTIONS:
            continue
        insert('cdp_config_section', ('section_key', 'ordinal', 'data_json'),
               (key, ordinal, value), audit)
    for group_id, ordinal, value, audit in groups:
        insert('cdp_user_group', ('group_id', 'ordinal', 'data_json'), (group_id, ordinal, _json(value)), audit)

    cur.execute(f'SELECT role_id,ordinal,data_json,{AUDIT} FROM cdp_role')
    for role, ordinal, value, *audit in cur.fetchall():
        insert('cdp_role', ('role_id', 'ordinal', 'data_json'), (role, ordinal, value), audit)

    cur.execute(f'SELECT user_id,ordinal,data_json,{AUDIT} FROM cdp_user')
    for uid, ordinal, value, *audit in cur.fetchall():
        data, user_groups, role = split_user(_decode(value))
        for code, position, entry in split_user_scope(data):
            insert('cdp_user_resource_scope', ('user_id', 'region_code', 'ordinal', 'scope_value'),
                   (uid, code, position, entry), audit, link=True)
        insert('cdp_user', ('user_id', 'ordinal', 'data_json'), (uid, ordinal, _json(data)), audit)
        if role is not None:
            insert('cdp_user_role_rel', ('user_id', 'role_id'), (uid, role), audit, link=True)
        for position, group in user_groups:
            insert('cdp_user_group_rel', ('user_id', 'ordinal', 'group_id'), (uid, position, group), audit, link=True)

    cur.execute(f'SELECT region_code,ordinal,data_json,{AUDIT} FROM cdp_region')
    for code, ordinal, value, *audit in cur.fetchall():
        data, separated, machines, grants = split_region(_decode(value))
        insert('cdp_region', ('region_code', 'ordinal', 'machine_split', 'data_json'),
               (code, ordinal, separated, _json(data)), audit)
        for machine_key, position, item in machines:
            insert('cdp_machine', ('region_code', 'machine_key', 'ordinal', 'data_json'),
                   (code, machine_key, position, _json(item)), audit)
        for key, rows in grant_link_rows((code, *grant) for grant in grants).items():
            table, columns, principal = GRANT_TABLES[key]
            for row in rows:
                insert(table, (*columns, principal), row, audit, link=True)

    cur.execute(f'SELECT user_id,data_json,{AUDIT} FROM cdp_user_profile')
    for uid, value, *audit in cur.fetchall():
        insert('cdp_user_profile', ('user_id', 'data_json'), (uid, value), audit)
    cur.execute(f'SELECT user_id,data_json,{AUDIT} FROM cdp_user_preference')
    for uid, value, *audit in cur.fetchall():
        data, credentials = split_preferences(_decode(value))
        insert('cdp_user_preference', ('user_id', 'data_json'), (uid, _json(data)), audit)
        for kind, ordinal, key, item in credentials:
            insert('cdp_user_credential', ('user_id', 'credential_type', 'credential_key', 'ordinal', 'data_json'),
                   (uid, kind, key, ordinal, _json(item)), audit)

    for table, columns in (('cdp_runtime_state', ('state_type', 'owner_user_id', 'data_json')),
                           ('cdp_legacy_recovery', ('id', 'source_path', 'reason', 'raw_content'))):
        cur.execute(f"SELECT {','.join(columns)},{AUDIT} FROM `{table}`")
        deployments = []
        deploy_audit = None
        for row in cur.fetchall():
            values, audit = row[:len(columns)], row[len(columns):]
            if table == 'cdp_runtime_state' and values[0] == 'deploys':
                if not audit[0]:
                    deploy_audit = audit
                    deployments.extend({**item, 'owner_user_id': values[1] or item.get('owner_user_id', '')}
                                       for item in _decode(values[2]) if isinstance(item, dict))
            elif table == 'cdp_runtime_state' and values[0] in PUBLIC_STATES and not values[1]:
                insert('cdp_public_state', ('state_type', 'data_json'), (values[0], values[2]), audit)
            else:
                insert(table, columns, values, audit)
        if deploy_audit is not None:
            insert('cdp_public_state', ('state_type', 'data_json'), ('deploys', _json(deployments)), deploy_audit)

    conn.commit()
    renames = []
    for table in sorted(new_tables):
        if table in LEGACY_TABLES:
            renames.append(f'`{table}` TO `{backup[table]}`')
        renames.append(f'`{stage[table]}` TO `{table}`')
    cur.execute('RENAME TABLE ' + ','.join(renames))
    conn.commit()
    print('[mysql] 旧版数据库已升级，原表以 cdp_v1_ 前缀保留', flush=True)
