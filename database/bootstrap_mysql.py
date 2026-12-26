#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Initialize a dedicated empty MySQL database once, before Web starts."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from database.migrate_to_mysql import generate
from database.model_v4 import SCHEMA_VERSION, UPGRADEABLE_SCHEMA_VERSIONS, TABLES as MODEL_TABLES
from database.operational_schema import OPERATIONS_DDL
from database.performance_indexes import install_performance_indexes

CORE_TABLES = frozenset(MODEL_TABLES.values())
TABLES = CORE_TABLES | OPERATIONS_DDL.keys()
ADDITIVE_TABLES = {'MACHINE_POOL_SNAPSHOT', 'MACHINE_POOL_LOG', 'EXTERNAL_API_CALL'}


def _statements(script):
    """Split our controlled DDL and generated, hex-encoded DML scripts.

    These scripts do not contain semicolons within strings or block comments;
    user-provided values in the DML are encoded as hex by the generator.
    """
    script = '\n'.join(line for line in script.splitlines()
                       if not line.lstrip().startswith('--'))
    return [part.strip() for part in script.split(';') if part.strip()]


def _require_supported_mysql(cursor):
    cursor.execute('SELECT VERSION()')
    row = cursor.fetchone()
    version = str(row[0]) if row else ''
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)', version)
    if ('mariadb' in version.lower() or not match or
            tuple(int(part) for part in match.groups()) < (8, 0, 11)):
        label = match.group(0) if match else '未知'
        raise RuntimeError(f'MySQL 版本 {label} 未达到初始化要求；请使用 MySQL 8.0.11 或更新版本')


def _copy_migration_assets(source_conf, source_keys, runtime_conf):
    """Copy missing key/certificate files without replacing existing files."""
    source_conf, source_keys = Path(source_conf), Path(source_keys)
    runtime_conf = Path(runtime_conf).resolve()
    if not source_keys.is_dir():
        raise RuntimeError('指定的迁移密钥目录不存在，请检查 CDP_MIGRATION_KEY_DIR')
    directories = [(source_keys, runtime_conf / 'keys', False),
                   (source_conf / 'ssl_certs', runtime_conf / 'ssl_certs', True)]
    users = source_conf / 'users'
    if users.is_dir():
        for user in sorted(users.iterdir()):
            if user.is_dir() and (user / 'keys').is_dir():
                directories.append((user / 'keys', runtime_conf / 'users' / user.name / 'keys', False))
    pending = []
    for source, target, certificates in directories:
        if not source.is_dir():
            continue
        source_root = source.resolve()
        for item in sorted(source.rglob('*')):
            if item.is_symlink():
                raise RuntimeError('迁移资源中存在符号链接，请检查密钥或证书目录')
            if not item.is_file() or (certificates and item.name.lower() == 'readme.txt'):
                continue
            try:
                item.resolve().relative_to(source_root)
                destination = target / item.relative_to(source)
                destination.resolve().relative_to(runtime_conf)
            except ValueError:
                raise RuntimeError('迁移资源路径超出允许目录，请检查密钥或证书目录') from None
            data = item.read_bytes()
            if destination.exists():
                if not destination.is_file() or destination.read_bytes() != data:
                    raise RuntimeError('迁移资源与已有文件冲突，拒绝覆盖：' +
                                       destination.relative_to(runtime_conf).as_posix())
            else:
                pending.append((destination, data))
    for destination, data in pending:
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(destination), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if destination.is_file() and destination.read_bytes() == data:
                continue
            raise RuntimeError('迁移资源与已有文件冲突，拒绝覆盖：' +
                               destination.relative_to(runtime_conf).as_posix()) from None
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
    return len(pending)


def bootstrap_mysql(store, root):
    """Return True if initialized; never re-import into an existing database.

    MySQL DDL commits implicitly. A failed schema creation therefore leaves a
    partial database, which is intentionally rejected on the next start.
    """
    root = Path(root).resolve()
    conf = root / 'bin' / 'conf'
    database = store._connection_options['database']
    lock_name = 'cdp:init:' + hashlib.sha256(database.encode('utf-8')).hexdigest()[:32]
    conn = store._connect()
    locked = False
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT GET_LOCK(%s, %s)', (lock_name, 30))
            row = cur.fetchone()
            if not row or row[0] != 1:
                raise RuntimeError('无法获取 MySQL 初始化锁，请检查是否有其他实例正在迁移')
            locked = True
            cur.execute('SHOW FULL TABLES')
            tables = {row[0] for row in cur.fetchall()}
            if tables:
                if 'SCHEMA_VERSION' not in {name.upper() for name in tables}:
                    if any(name.casefold() == 'cdp_schema_version' for name in tables):
                        raise RuntimeError('检测到旧版 MySQL 结构，请备份后使用新 DDL 和迁移数据重建专用库')
                    raise RuntimeError('数据库非空但应用表不完整，拒绝自动迁移；请检查数据库或使用专用空库')
                cur.execute('SELECT schema_version FROM SCHEMA_VERSION WHERE schema_slot=1 AND del_flag=0')
                row = cur.fetchone()
                actual = {name.upper() for name in tables}
                if not CORE_TABLES.issubset(actual):
                    raise RuntimeError('数据库非空但应用表不完整，拒绝自动迁移；请检查数据库或使用专用空库')
                if not row or row[0] not in (*UPGRADEABLE_SCHEMA_VERSIONS, SCHEMA_VERSION):
                    raise RuntimeError('数据库已建表但初始化标记缺失或版本不匹配，拒绝自动覆盖')
                cur.execute('SHOW COLUMNS FROM SCHEMA_VERSION LIKE %s', ('operational_ready',))
                if cur.fetchone():
                    cur.execute('SELECT operational_ready FROM SCHEMA_VERSION WHERE schema_slot=1')
                    ready = cur.fetchone()[0] == 1
                else:
                    ready = False
                if row[0] != SCHEMA_VERSION or not ready:
                    if ready and not (TABLES - ADDITIVE_TABLES).issubset(actual):
                        raise RuntimeError('业务表不完整，拒绝启动')
                    from database.upgrade_operations import upgrade_operations
                    _require_supported_mysql(cur)
                    upgrade_operations(store, conn)
                    install_performance_indexes(store, cur)
                    return True
                if not (TABLES - ADDITIVE_TABLES).issubset(actual):
                    raise RuntimeError('业务表不完整，拒绝启动')
                for table in sorted(ADDITIVE_TABLES - actual):
                    cur.execute(OPERATIONS_DDL[table])
                conn.commit()
                install_performance_indexes(store, cur)
                return False

            _require_supported_mysql(cur)
            source_conf = Path(os.environ.get('CDP_MIGRATION_CONF_DIR') or conf).expanduser().resolve()
            source_keys = Path(os.environ.get('CDP_MIGRATION_KEY_DIR') or source_conf / 'keys').expanduser().resolve()
            skip_cache = os.environ.get('CDP_MIGRATION_SKIP_CACHE', '0').strip()
            if skip_cache not in ('0', '1'):
                raise RuntimeError('CDP_MIGRATION_SKIP_CACHE 只能设置为 0 或 1')
            config = source_conf / 'config.json'
            if not config.is_file():
                raise RuntimeError('找不到迁移源 config.json，请检查 CDP_MIGRATION_CONF_DIR')
            sql, summary, notices = generate(root, config, conf_dir=source_conf, key_dir=source_keys,
                                             skip_cache=skip_cache == '1')
            missing = summary['managed_key_files_missing']
            if missing:
                raise RuntimeError(f'迁移前发现 {missing} 处配置引用的密钥不存在，请先恢复密钥挂载')
            copied = 0
            if source_conf != conf.resolve() or source_keys != (conf / 'keys').resolve():
                copied = _copy_migration_assets(source_conf, source_keys, conf)
            ddl = _statements((Path(__file__).resolve().parent / 'mysql_ddl.sql').read_text(encoding='utf-8'))
            dml = _statements(sql)
            if (len(dml) < 5 or dml[0] != 'SET NAMES utf8mb4' or
                    dml[1] != "SET time_zone = '+00:00'" or
                    dml[2] != 'START TRANSACTION' or dml[-1] != 'COMMIT'):
                raise RuntimeError('自动迁移脚本格式不正确，拒绝执行')
            for statement in ddl:
                cur.execute(statement)
            cur.execute(dml[0])
            cur.execute(dml[1])
            conn.begin()
            for statement in dml[3:-1]:
                cur.execute(statement)
            conn.commit()
            from database.upgrade_operations import upgrade_operations
            upgrade_operations(store, conn)
            print('[mysql] 已完成空库初始化：用户 %d，角色 %d，大区 %d，恢复文件 %d' %
                  (summary['users'], summary['roles'], summary['regions'], summary['recovery_files']), flush=True)
            if copied:
                print('[mysql] 已补齐 %d 个密钥或证书文件' % copied, flush=True)
            if summary['other_key_references']:
                print('[mysql] 存在非标准位置的密钥引用，请核对其部署路径', flush=True)
            for notice in notices:
                print('[mysql] 注意：' + notice, flush=True)
            return True
    except store._driver.MySQLError as exc:
        conn.rollback()
        raise RuntimeError(f'MySQL 自动初始化失败（{type(exc).__name__}）；请检查数据库和初始化权限') from None
    except Exception:
        conn.rollback()
        raise
    finally:
        if locked:
            try:
                with conn.cursor() as cur:
                    cur.execute('SELECT RELEASE_LOCK(%s)', (lock_name,))
            except store._driver.MySQLError:
                pass
        conn.close()
