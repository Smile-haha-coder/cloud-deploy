#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a one-time MySQL seed from the existing local installation.

The output contains credentials and private operational data. It is never
printed or included in a release archive. This tool does not contact MySQL.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from storage import USER_PREF_KEYS, USER_PROFILE_KEYS, UPLOAD_USER_PREF_KEYS, _safe_user_id
from database.model_mapping import (FIELDS, ENTITY_SECTIONS, GRANT_TABLES, PUBLIC_STATES, grant_link_rows,
                                    split_user, split_region, split_preferences, split_fields, split_user_scope)
from database.model_mapping import separate_node_monitor
from database.model_v4 import SCHEMA_VERSION, TABLES, KeyIndex, encode, make_seed
from database.operational_schema import RECORDS
from database.operations import record_rows
from database.relational_storage import field_record
from database.seed_sql import render_inserts, sql_text
from database.snowflake import Snowflake
from datetime import datetime, timezone

STATE_FILES = {
    'sessions.json': ('sessions', ('sessions',)),
    'uploads.json': ('uploads', ('uploads',)),
    'minio_xfers.json': ('minio_xfers', ('transfers', 'xfers')),
    'deploys.json': ('deploys', ('deploys',)),
    'milestones.json': ('milestones', ('versions',)),
    'milestone_plans.json': ('milestone_plans', ('plans',)),
    'bastion_requests.json': ('bastion_requests', ()),
    'bastion_hidden_candidates.json': ('bastion_hidden_candidates', ()),
    'ops_notify_send_logs.json': ('ops_notify_send_logs', ('items',)),
}


def sql_json(value):
    text = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return 'CAST(%s AS JSON)' % sql_text(text)


def read_json(path):
    with path.open('r', encoding='utf-8-sig') as handle:
        return json.load(handle)


def generate(root, config_path, conf_dir=None, cache_dir=None, key_dir=None, skip_cache=False):
    root = Path(root).resolve()
    config_path = Path(config_path).resolve()
    conf = Path(conf_dir).resolve() if conf_dir is not None else root / 'bin' / 'conf'
    key_dir = Path(key_dir).resolve() if key_dir is not None else conf / 'keys'
    cfg = read_json(config_path)
    if not isinstance(cfg, dict):
        raise ValueError('主配置必须是 JSON 对象')
    cache_value = str((cfg.get('global') or {}).get('cache_dir') or '').strip()
    if skip_cache:
        cache = None
    elif cache_dir is not None:
        cache = Path(cache_dir).resolve()
    else:
        cache = Path(cache_value.replace('\\', os.sep).replace('/', os.sep)) if cache_value else root / 'bin' / 'cache'
        if not cache.is_absolute():
            cache = root / cache
        # Docker commonly mounts the old host cache at bin/cache in-container.
        if not cache.is_dir() and (root / 'bin' / 'cache').is_dir():
            cache = root / 'bin' / 'cache'
    raw_hash = hashlib.sha256(config_path.read_bytes()).hexdigest()
    recovery, notices, states, profiles, prefs = [], [], {}, {}, {}

    def keep_raw(path, reason):
        for base, prefix in ((root, ''), (conf, 'bin/conf'), (cache, 'bin/cache')):
            if base is None:
                continue
            try:
                relative = path.resolve().relative_to(base)
                label = '/'.join(part for part in (prefix, relative.as_posix()) if part)
                break
            except ValueError:
                continue
        else:
            label = path.name
        recovery.append((label, reason[:255], path.read_bytes()))
        notices.append(f'{label}: {reason}；已保留原始内容')

    users = cfg.get('users', [])
    if not isinstance(users, list) or any(not isinstance(row, dict) or not row.get('id') for row in users):
        raise ValueError('users 必须为包含 id 的对象数组')
    safe_ids = {}
    for row in users:
        uid = str(row['id'])
        safe = _safe_user_id(uid)
        if safe in safe_ids and safe_ids[safe] != uid:
            raise ValueError('用户 ID 的本地目录名称发生冲突，不能自动迁移')
        safe_ids[safe] = uid
        inline = {key: row[key] for key in USER_PROFILE_KEYS if key in row}
        if inline:
            profiles[uid] = inline

    user_root = conf / 'users'
    if user_root.is_dir():
        for directory in sorted(p for p in user_root.iterdir() if p.is_dir()):
            uid = safe_ids.get(directory.name, directory.name)
            if directory.name == '_legacy_unassigned':
                for path in directory.glob('*.json'):
                    keep_raw(path, '旧版未归属用户的数据，不能自动分配')
                continue
            for name, destination in (('profile.json', profiles), ('prefs.json', prefs)):
                path = directory / name
                if not path.is_file():
                    continue
                try:
                    value = read_json(path)
                    if not isinstance(value, dict):
                        raise ValueError('不是 JSON 对象')
                except (OSError, ValueError, UnicodeError) as exc:
                    keep_raw(path, f'JSON 无法解析（{type(exc).__name__}）')
                    continue
                if name == 'profile.json':
                    # Preserve legacy metadata and extension fields in MySQL;
                    # the normal profile API exposes only USER_PROFILE_KEYS.
                    destination[uid] = {**destination.get(uid, {}), **value}
                else:
                    value['_meta'] = {'user_id': uid, 'storage': 'mysql', 'schema': 1}
                    destination[uid] = value

    # Legacy shared preference fields can only be assigned when ownership is
    # unambiguous. Preserve older/stale copies instead of discarding them.
    old_prefs = {key: cfg[key] for key in USER_PREF_KEYS if key in cfg and key != 'upload_preferences'}
    upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
    personal_upload = {key: upload[key] for key in UPLOAD_USER_PREF_KEYS if key in upload}
    if isinstance(cfg.get('upload_preferences'), dict):
        personal_upload.update(cfg['upload_preferences'])
    if personal_upload:
        old_prefs['upload_preferences'] = personal_upload
    if old_prefs:
        owner = str((cfg.get('global') or {}).get('active_user_id') or '')
        matches = [str(row['id']) for row in users if owner and owner in
                   (str(row.get('id') or ''), str(row.get('login') or ''), str(row.get('name') or ''))]
        if len(matches) == 1 and matches[0] not in prefs:
            prefs[matches[0]] = old_prefs
        else:
            states[('legacy_unassigned_prefs', '')] = old_prefs
            notices.append('旧版共享偏好无法安全归属或已有新偏好，保留为 legacy_unassigned_prefs')

    def add_state(path, owner):
        entry = STATE_FILES.get(path.name)
        if not entry or not path.is_file():
            return
        kind, wrapper_keys = entry
        try:
            value = read_json(path)
            if isinstance(value, dict):
                value = next((value[k] for k in wrapper_keys if isinstance(value.get(k), list)), None)
            if not isinstance(value, list):
                raise ValueError('不是记录数组')
        except (OSError, ValueError, UnicodeError) as exc:
            keep_raw(path, f'JSON 无法解析或格式不符（{type(exc).__name__}）')
            return
        states[(kind, owner)] = value

    if cache is not None:
        for filename in STATE_FILES:
            if filename != 'ops_notify_send_logs.json':
                add_state(cache / filename, '')
        if (cache / 'users').is_dir():
            for directory in sorted(p for p in (cache / 'users').iterdir() if p.is_dir()):
                uid = safe_ids.get(directory.name, directory.name)
                for filename in STATE_FILES:
                    if filename != 'ops_notify_send_logs.json':
                        add_state(directory / filename, uid)
    # Match the local upgrade's ownership rule: only a known active account
    # may inherit old shared indexes, only when no per-user index exists, and
    # explicitly different owners are excluded.
    legacy_owner = str((cfg.get('global') or {}).get('active_user_id') or '').strip()
    if legacy_owner in {str(row['id']).strip() for row in users}:
        for kind in ('sessions', 'uploads', 'minio_xfers'):
            source = states.get((kind, ''))
            if source is None or (kind, legacy_owner) in states:
                continue
            copied = []
            for original in source:
                if not isinstance(original, dict):
                    continue
                declared = next((str(original.get(key) or '').strip()
                                 for key in ('owner_user_id', 'applied_by_id', 'user_id')
                                 if str(original.get(key) or '').strip()), '')
                if declared and declared != legacy_owner:
                    continue
                row = dict(original)
                if not str(row.get('owner_user_id') or '').strip():
                    row['owner_user_id'] = legacy_owner
                copied.append(row)
            states[(kind, legacy_owner)] = copied
    add_state(conf / 'ops_notify_send_logs.json', '')
    if user_root.is_dir():
        for directory in sorted(p for p in user_root.iterdir() if p.is_dir() and p.name != '_legacy_unassigned'):
            add_state(directory / 'ops_notify_send_logs.json', safe_ids.get(directory.name, directory.name))

    other_recovery = conf / 'legacy_unassigned' / 'prefs.json'
    if other_recovery.is_file():
        keep_raw(other_recovery, '旧版未归属用户的数据，不能自动分配')

    sections, entities = [], {'users': [], 'roles': [], 'user_groups': [], 'regions': []}
    layout = 0
    for key, value in cfg.items():
        if key in USER_PREF_KEYS:
            continue
        if key == 'upload' and isinstance(value, dict):
            value = {k: v for k, v in value.items() if k not in UPLOAD_USER_PREF_KEYS}
        if key in ('users', 'roles', 'user_groups'):
            if not isinstance(value, list) or any(not isinstance(r, dict) or not r.get('id') for r in value):
                raise ValueError(f'{key} 必须为包含 id 的对象数组')
            seen = set()
            for original in value:
                row = dict(original)
                identifier = str(row['id'])
                if identifier in seen or len(identifier) > 120:
                    raise ValueError(f'{key} 有重复或过长的 id')
                if key == 'users' and len(identifier) > 32:
                    raise ValueError('用户 ID 不能超过 32 个字符，无法写入审计字段')
                seen.add(identifier)
                if key == 'users':
                    for field in USER_PROFILE_KEYS:
                        row.pop(field, None)
                entities[key].append((identifier, row))
            layout |= ENTITY_SECTIONS[key]
        elif key == 'regions':
            if not isinstance(value, dict) or any(not str(k) or len(str(k)) > 120 for k in value):
                raise ValueError('regions 必须为合法编码到配置的映射')
            entities[key] = list(value.items())
            layout |= ENTITY_SECTIONS[key]
        else:
            sections.append((key, value))

    key_counts = {'key_references': 0, 'managed_key_files_missing': 0, 'other_key_references': 0}

    def check_key_references(value):
        if isinstance(value, dict):
            for field, item in value.items():
                if field == 'key_file' and isinstance(item, str) and item.strip():
                    key_counts['key_references'] += 1
                    name = item.strip().replace('\\', '/')
                    if name.startswith('bin/conf/keys/'):
                        base, relative = key_dir, name[len('bin/conf/keys/'):]
                    elif name.startswith('bin/conf/users/'):
                        base, relative = conf, name[len('bin/conf/'):]
                    else:
                        key_counts['other_key_references'] += 1
                        continue
                    try:
                        resolved = (base / relative).resolve()
                        resolved.relative_to(base.resolve())
                        if not resolved.is_file():
                            key_counts['managed_key_files_missing'] += 1
                    except (OSError, ValueError):
                        key_counts['managed_key_files_missing'] += 1
                else:
                    check_key_references(item)
        elif isinstance(value, list):
            for item in value:
                check_key_references(item)

    check_key_references(cfg)
    for value in profiles.values():
        check_key_references(value)
    for value in prefs.values():
        check_key_references(value)

    shared_node, alternate_nodes = separate_node_monitor(users, prefs, legacy_owner)
    if shared_node:
        sections.append(('node_monitor', shared_node))
    for directory in sorted(user_root.iterdir()) if user_root.is_dir() else ():
        path = directory / 'prefs.json'
        if not path.is_file() or directory.name == '_legacy_unassigned':
            continue
        uid = safe_ids.get(directory.name, directory.name)
        if uid in alternate_nodes:
            keep_raw(path, '旧节点告警设置与公共配置不同')

    public_states = {}
    for kind in PUBLIC_STATES - {'deploys'}:
        if (kind, '') in states:
            public_states[kind] = states.pop((kind, ''))
    deployments = []
    for (kind, owner), rows in list(states.items()):
        if kind == 'deploys':
            deployments.extend({**row, 'owner_user_id': owner or row.get('owner_user_id', '')}
                               for row in rows if isinstance(row, dict))
            del states[(kind, owner)]
    if deployments:
        deployments.sort(key=lambda row: str(row.get('start') or ''), reverse=True)
        public_states['deploys'] = deployments

    user_rows, role_relations, group_relations, region_rows, machines, grants, preference_rows, credentials = [], [], [], [], [], [], [], []
    scopes = []
    for ordinal, (uid, value) in enumerate(entities['users']):
        data, groups, role = split_user(value)
        scopes.extend((uid, *scope) for scope in split_user_scope(data))
        user_rows.append((uid, ordinal, data))
        if role is not None:
            role_relations.append((uid, role))
        group_relations.extend((uid, pos, group) for pos, group in groups)
    for ordinal, (code, value) in enumerate(entities['regions']):
        data, separated, children, access = split_region(value)
        region_rows.append((code, ordinal, separated, data))
        machines.extend((code, machine_key, pos, child) for machine_key, pos, child in children)
        grants.extend((code, machine, kind, pos, principal) for machine, kind, pos, principal in access)
    for uid, value in sorted(prefs.items()):
        data, items = split_preferences(value)
        preference_rows.append((uid, data))
        credentials.extend((uid, kind, ordinal, key, item) for kind, ordinal, key, item in items)

    summary = {'schema': SCHEMA_VERSION, 'config_sha256': raw_hash, 'sections': len(sections),
               'users': len(entities['users']), 'roles': len(entities['roles']),
               'groups': len(entities['user_groups']), 'machines': len(machines),
               'role_relations': len(role_relations), 'group_relations': len(group_relations),
               'grants': len(grants), 'credentials': len(credentials),
               'regions': len(entities['regions']), 'profiles': len(profiles),
               'preferences': len(prefs), 'state_documents': len(states), 'public_states': len(public_states),
               'recovery_files': len(recovery),
               **key_counts}
    recorded_at = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    audit = {'org_id': 1, 'creator': 'migration', 'modifier': 'migration',
             'created': recorded_at, 'modified': recorded_at}
    records = {key: [] for key in (*TABLES, 'cdp_user_profile')}

    def add(table, **row):
        records[table].append({**row, **audit})

    def add_data(table, data, **row):
        if table in {'cdp_user', 'cdp_role', 'cdp_user_group'}:
            data = {key: value for key, value in data.items() if key != 'id'}
        add(table, **row, **field_record(table, data))

    add('cdp_org', org_name='默认机构')
    for ordinal, (key, value) in enumerate(sections):
        add('cdp_config_section', section_key=key, ordinal=ordinal, data_json=encode(value))
    for entity, table, keycol in (('roles', 'cdp_role', 'role_id'), ('user_groups', 'cdp_user_group', 'group_id')):
        for ordinal, (key, value) in enumerate(entities[entity]):
            add_data(table, value, **{keycol: key}, ordinal=ordinal)
    for uid, ordinal, data in user_rows:
        add_data('cdp_user', data, user_id=uid, ordinal=ordinal)
    for uid, role in role_relations:
        if role:
            add('cdp_user_role_rel', user_id=uid, role_id=role)
    for uid, ordinal, group in group_relations:
        add('cdp_user_group_rel', user_id=uid, ordinal=ordinal, group_id=group)
    for code, ordinal, separated, data in region_rows:
        add_data('cdp_region', data, region_code=code, ordinal=ordinal, machine_split=separated)
    for code, machine_key, ordinal, data in machines:
        add_data('cdp_machine', data, region_code=code, machine_key=machine_key, ordinal=ordinal)
    for key, rows in grant_link_rows(grants).items():
        table, columns, principal = GRANT_TABLES[key]
        for row in rows:
            add(table, **dict(zip((*columns, principal), row)))
    for uid, code, ordinal, entry in scopes:
        add('cdp_user_resource_scope', user_id=uid, region_code=code, ordinal=ordinal, scope_value=entry)
    for uid, value in profiles.items():
        add_data('cdp_user_profile', value, user_id=uid)
    for uid, value in preference_rows:
        add('cdp_user_preference', user_id=uid, data_json=encode(value))
    for uid, kind, ordinal, key, item in credentials:
        add_data('cdp_user_credential', item, user_id=uid, credential_type=kind, credential_key=key, ordinal=ordinal)
    bastion_states = {}
    for (kind, uid), value in sorted(states.items()):
        if len(uid) > 120:
            raise ValueError('状态所属用户编码过长')
        if (kind in ('sessions', 'bastion_requests', 'bastion_hidden_candidates') and isinstance(value, list)
                and all(isinstance(item, dict) for item in value)):
            bastion_states[kind, uid] = value
            continue
        add('cdp_runtime_state', state_type=kind, owner_user_id=uid, data_json=encode(value))
    for kind, value in sorted(public_states.items()):
        add('cdp_public_state', state_type=kind, data_json=encode(value))
    for path, reason, raw in recovery:
        add('cdp_legacy_recovery', source_path=path, reason=reason, raw_content=raw)
    summary.update(state_documents=len(records['cdp_runtime_state']), bastion_collections=len(bastion_states))
    add('cdp_schema_version', schema_version=SCHEMA_VERSION, entity_sections=layout, source_summary=encode(summary))
    seed = make_seed(records)
    if bastion_states:
        index = KeyIndex()
        for user in seed['USER_ACCOUNT']:
            index.register('cdp_user', user['user_code'], user['id'])
        for region in seed['REGION']:
            index.register('cdp_region', region['region_code'], region['id'])
        for machine in seed['MACHINE']:
            index.register_machine(index.codes['cdp_region'][machine['region_id']], machine['machine_code'],
                                   machine.get('machine_role'), machine['id'])
        repo = SimpleNamespace(index=index)
        generator = Snowflake(1022)
        for (kind, uid), items in bastion_states.items():
            owner_id = index.ids['cdp_user'][uid] if uid else 0
            seed.setdefault('STATE_COLLECTION', []).append({'id': generator.next(), **audit,
                                                            'state_key': kind, 'scope_user_id': owner_id})
            table = RECORDS[kind].table
            seed.setdefault(table, []).extend({'id': generator.next(), **audit, **row}
                                              for _, row in record_rows(repo, kind, owner_id, items))
    return render_inserts(seed), summary, notices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--config', type=Path, help='默认为 ROOT/bin/conf/config.json')
    parser.add_argument('--conf-dir', type=Path, help='源配置目录；默认 ROOT/bin/conf')
    parser.add_argument('--cache-dir', type=Path, help='源缓存目录；显式指定可避免读取其他安装的缓存')
    parser.add_argument('--key-dir', type=Path, help='共享密钥目录，只校验引用，不写入密钥内容')
    parser.add_argument('--skip-cache', action='store_true', help='只迁移配置目录中的账户和资源')
    parser.add_argument('--output', type=Path, help='默认为 ROOT/bin/conf/mysql_seed.sql')
    parser.add_argument('--force', action='store_true', help='允许替换已有输出文件')
    args = parser.parse_args()
    root = args.root.resolve()
    conf = args.conf_dir or root / 'bin' / 'conf'
    config = args.config or conf / 'config.json'
    output = args.output or root / 'bin' / 'conf' / 'mysql_seed.sql'
    try:
        sql, summary, notices = generate(root, config, conf, args.cache_dir, args.key_dir, skip_cache=args.skip_cache)
        output.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if args.force else os.O_EXCL)
        fd = os.open(str(output), flags, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(sql)
        print('已生成一次性迁移脚本:', output)
        print('迁移摘要:', json.dumps(summary, ensure_ascii=False))
        for notice in notices:
            print('注意:', notice)
    except (OSError, ValueError, TypeError) as exc:
        print(f'迁移脚本生成失败: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
