"""Run MySQL integration tests against a new disposable local server.

Usage: python tests/run_isolated_mysql.py <mysql-installation-directory>
No existing MySQL server or data directory is touched.
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import hashlib
import json
from pathlib import Path

import pymysql


def main():
    if len(sys.argv) < 2:
        raise SystemExit('expected the MySQL installation directory and optional --verify-current[=seed-file] --source-conf=DIR')
    root = Path(__file__).resolve().parents[1]
    home = Path(sys.argv[1]).resolve()
    executable = home / 'bin' / ('mysqld.exe' if os.name == 'nt' else 'mysqld')
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    with tempfile.TemporaryDirectory(prefix='mysql-test-', dir=root / 'database') as temp:
        directory = Path(temp).resolve()
        if directory.parent != (root / 'database').resolve():
            raise RuntimeError('unsafe temporary test directory')
        data = directory / 'data'
        data.mkdir()
        log = directory / 'mysql.log'
        base = [str(executable), '--no-defaults', f'--basedir={home}', f'--datadir={data}']
        with log.open('w+', encoding='utf-8') as output:
            initialized = subprocess.run(base + ['--initialize-insecure', '--console'],
                                         stdout=output, stderr=subprocess.STDOUT,
                                         creationflags=flags, timeout=60)
            if initialized.returncode:
                output.seek(0)
                raise RuntimeError('isolated MySQL initialization failed: ' + output.read()[-3000:])
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen(base + [f'--port={port}', '--bind-address=127.0.0.1',
                                            '--skip-mysqlx', '--console'], stdout=output,
                                    stderr=subprocess.STDOUT, creationflags=flags)
            conn = None
            result = 1
            try:
                for _ in range(80):
                    if proc.poll() is not None:
                        break
                    try:
                        conn = pymysql.connect(host='127.0.0.1', port=port, user='root',
                                               password='', connect_timeout=1)
                        break
                    except pymysql.MySQLError:
                        time.sleep(0.25)
                if conn is None:
                    output.flush()
                    output.seek(0)
                    raise RuntimeError('isolated MySQL startup failed: ' + output.read()[-3000:])
                with conn.cursor() as cur:
                    for db in ('cdp_test', 'cdp_bootstrap', 'cdp_external', 'cdp_guard', 'cdp_failure', 'cdp_web',
                               'cdp_upgrade', 'cdp_upgrade_fail'):
                        cur.execute(f'CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_bin')
                conn.close()
                env = os.environ.copy()
                env['CDP_TEST_MYSQL_DSN'] = f'mysql://root@127.0.0.1:{port}/cdp_test'
                for name, db in (('CDP_TEST_BOOTSTRAP_DSN', 'cdp_bootstrap'),
                                 ('CDP_TEST_BOOTSTRAP_EXTERNAL_DSN', 'cdp_external'),
                                 ('CDP_TEST_BOOTSTRAP_GUARD_DSN', 'cdp_guard'),
                                 ('CDP_TEST_BOOTSTRAP_FAILURE_DSN', 'cdp_failure'),
                                 ('CDP_TEST_BOOTSTRAP_WEB_DSN', 'cdp_web'),
                                 ('CDP_TEST_BOOTSTRAP_UPGRADE_DSN', 'cdp_upgrade'),
                                 ('CDP_TEST_BOOTSTRAP_UPGRADE_FAIL_DSN', 'cdp_upgrade_fail')):
                    env[name] = f'mysql://root@127.0.0.1:{port}/{db}'
                checked = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests',
                                          '-p', 'test_mysql_storage.py', '-v'], cwd=root, env=env,
                                         creationflags=flags, capture_output=True, text=True,
                                         encoding='utf-8', errors='replace')
                print(checked.stdout + checked.stderr, flush=True)
                result = checked.returncode
                if result == 0:
                    checked = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests',
                                              '-p', 'test_mysql_bootstrap.py', '-v'], cwd=root, env=env,
                                             creationflags=flags, capture_output=True, text=True,
                                             encoding='utf-8', errors='replace')
                    print(checked.stdout + checked.stderr, flush=True)
                    result = checked.returncode
                if result == 0 and len(sys.argv) > 2:
                    options = sys.argv[2:]
                    verify = next((x for x in options if x == '--verify-current' or
                                   x.startswith('--verify-current=')), None)
                    source = next((x.split('=', 1)[1] for x in options if x.startswith('--source-conf=')), None)
                    keys = next((x.split('=', 1)[1] for x in options if x.startswith('--source-key=')), None)
                    legacy = next((x.split('=', 1)[1] for x in options if x.startswith('--verify-v1-seed=')), None)
                    if not verify or any(x != verify and not x.startswith(('--source-conf=', '--source-key=', '--verify-v1-seed=')) for x in options):
                        raise ValueError('unknown verification option')
                    seed = Path(verify.split('=', 1)[1]) if '=' in verify else None
                    verify_current(root, port, seed, Path(source) if source else None,
                                   Path(keys) if keys else None)
                    if legacy:
                        verify_v1_upgrade(root, port, Path(legacy))
            finally:
                try:
                    conn = pymysql.connect(host='127.0.0.1', port=port, user='root', password='', connect_timeout=2)
                    with conn.cursor() as cur:
                        cur.execute('SHUTDOWN')
                    conn.close()
                except pymysql.MySQLError:
                    pass
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=10)
        return result


def verify_current(root, port, seed=None, source_conf=None, source_key=None):
    """Import the generated local snapshot into a second disposable database."""
    sys.path.insert(0, str(root))
    seed = seed or root / 'bin/conf/mysql_seed.sql'
    source_conf = source_conf or root / 'bin/conf'
    if not seed.is_file():
        raise RuntimeError('generate the local seed before running --verify-current')
    conn = pymysql.connect(host='127.0.0.1', port=port, user='root', password='', charset='utf8mb4')
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE DATABASE cdp_snapshot_test CHARACTER SET utf8mb4 COLLATE utf8mb4_bin')
            cur.execute('USE cdp_snapshot_test')
            ddl = (root / 'database/mysql_ddl.sql').read_text(encoding='utf-8')
            script = ddl + '\n' + seed.read_text(encoding='utf-8')
            script = '\n'.join(line for line in script.splitlines() if not line.lstrip().startswith('--'))
            for statement in script.split(';'):
                if statement.strip():
                    cur.execute(statement)
            cur.execute('SELECT source_summary FROM SCHEMA_VERSION WHERE schema_slot=1')
            summary = json.loads(cur.fetchone()[0])
            digest = hashlib.sha256((source_conf / 'config.json').read_bytes()).hexdigest()
            if summary['config_sha256'] != digest:
                raise RuntimeError('snapshot does not match current config')
            for table, key in (('USER_ACCOUNT', 'users'), ('ACCESS_ROLE', 'roles'), ('REGION', 'regions'),
                               ('USER_GROUP', 'groups'), ('MACHINE', 'machines'), ('USER_CREDENTIAL', 'credentials'),
                               ('USER_PREFERENCE', 'preferences'), ('USER_STATE', 'state_documents'),
                               ('PUBLIC_STATE', 'public_states'), ('LEGACY_RECORD', 'recovery_files')):
                cur.execute(f'SELECT COUNT(*) FROM {table} WHERE del_flag=0')
                if cur.fetchone()[0] != summary[key]:
                    raise RuntimeError(f'snapshot count mismatch: {table}')
            cur.execute('SELECT COUNT(*) FROM USER_ACCOUNT WHERE profile_extra IS NOT NULL')
            if cur.fetchone()[0] != summary['profiles']:
                raise RuntimeError('snapshot profile count mismatch')
            for table, key in (('USER_ROLE', 'role_relations'), ('USER_GROUP_MEMBER', 'group_relations')):
                cur.execute(f'SELECT COUNT(*) FROM {table}')
                if cur.fetchone()[0] != summary[key]:
                    raise RuntimeError(f'snapshot relation count mismatch: {table}')
            from database.model_mapping import GRANT_TABLES, separate_node_monitor, FIELDS, restore_fields
            from database.model_v4 import TABLES as TABLE_NAMES
            grants = 0
            for table, _, _ in GRANT_TABLES.values():
                cur.execute(f'SELECT COUNT(*) FROM {TABLE_NAMES[table]}')
                grants += cur.fetchone()[0]
            if grants != summary['grants']:
                raise RuntimeError('snapshot resource grant count mismatch')
            from database.bootstrap_mysql import TABLES
            from database.upgrade_operations import LINK_TABLES
            for table in TABLES:
                if table in LINK_TABLES:
                    cur.execute(f'SHOW COLUMNS FROM {table} LIKE %s', ('org_id',))
                    if cur.fetchone():
                        raise RuntimeError(f'relation contains org_id: {table}')
                    continue
                field = 'id' if table == 'ORGANIZATION' else 'org_id'
                cur.execute(f'SELECT COUNT(*) FROM {table} WHERE {field} IS NULL OR {field}<>1')
                if cur.fetchone()[0]:
                    raise RuntimeError(f'snapshot organization mismatch: {table}')
        from mysql_storage import MySQLStorage
        from storage import USER_PREF_KEYS, USER_PROFILE_KEYS, UPLOAD_USER_PREF_KEYS, _safe_user_id
        store = MySQLStorage(f'mysql://root@127.0.0.1:{port}/cdp_snapshot_test')
        source = json.loads((source_conf / 'config.json').read_text(encoding='utf-8-sig'))
        expected = {k: v for k, v in source.items() if k not in USER_PREF_KEYS}
        if isinstance(expected.get('upload'), dict):
            expected['upload'] = {k: v for k, v in expected['upload'].items() if k not in UPLOAD_USER_PREF_KEYS}
        for row in expected.get('users', []):
            if isinstance(row, dict):
                for key in USER_PROFILE_KEYS:
                    row.pop(key, None)
        public = store.load_global_config()
        migrated_node = public.pop('node_monitor', {})
        if public != expected:
            raise RuntimeError('imported configuration differs from the source')
        original = json.loads((source_conf / 'config.json').read_text(encoding='utf-8-sig'))
        users = {str(row['id']): row for row in original.get('users', [])}
        mapped = {_safe_user_id(uid): uid for uid in users}
        user_root = source_conf / 'users'
        all_prefs = {}
        if user_root.is_dir():
            for directory in (p for p in user_root.iterdir() if p.is_dir() and p.name != '_legacy_unassigned'):
                uid = mapped.get(directory.name, directory.name)
                path = directory / 'profile.json'
                if path.is_file():
                    profile = {k: v for k, v in users.get(uid, {}).items() if k in USER_PROFILE_KEYS}
                    profile.update(json.loads(path.read_text(encoding='utf-8-sig')))
                    with conn.cursor() as cur:
                        fields = ','.join('password' if field[1] == 'login_password' else field[1]
                                          for field in FIELDS['cdp_user_profile'])
                        cur.execute(f'SELECT profile_extra,profile_mask,{fields} FROM USER_ACCOUNT WHERE user_code=%s', (uid,))
                        stored = cur.fetchone()
                    if not stored or restore_fields('cdp_user_profile', json.loads(stored[0]), stored[1], stored[2:]) != profile:
                        raise RuntimeError('imported user profile differs from the source')
                path = directory / 'prefs.json'
                if path.is_file():
                    prefs = json.loads(path.read_text(encoding='utf-8-sig'))
                    prefs['_meta'] = {'user_id': uid, 'storage': 'mysql', 'schema': 1}
                    all_prefs[uid] = prefs
        expected_node, _ = separate_node_monitor(list(users.values()), all_prefs,
                                                 (original.get('global') or {}).get('active_user_id', ''))
        if migrated_node != expected_node:
            raise RuntimeError('public node monitoring differs from the source')
        for uid, prefs in all_prefs.items():
            if store.load_user_prefs(uid) != prefs:
                raise RuntimeError('imported user preferences differ from the source')
        with conn.cursor() as cur:
            cur.execute('SELECT source_path,raw_content FROM LEGACY_RECORD WHERE del_flag=0')
            for source_path, raw_content in cur.fetchall():
                source_file = (source_conf / source_path[len('bin/conf/'):]
                               if source_path.startswith('bin/conf/') else root / Path(source_path))
                if source_file.read_bytes() != raw_content:
                    raise RuntimeError('preserved recovery bytes differ from the source')
        if source_key:
            seed_bytes = seed.read_bytes()
            for directory in (source_key, user_root):
                for key in directory.rglob('*'):
                    if key.is_file() and key.suffix.lower() in ('.key', '.pem'):
                        data = key.read_bytes()
                        if len(data) > 32 and (data in seed_bytes or data.hex().encode('ascii') in seed_bytes):
                            raise RuntimeError('private key file contents must not appear in the seed')
        print('Generated seed verified: configuration, profiles, preferences, counts and recovery bytes match; key files remain external.', flush=True)
    finally:
        conn.close()


def verify_v1_upgrade(root, port, seed):
    """Upgrade the previously generated snapshot in a disposable database."""
    from database.bootstrap_mysql import _statements, bootstrap_mysql
    from mysql_storage import MySQLStorage
    conn = pymysql.connect(host='127.0.0.1', port=port, user='root', password='', charset='utf8mb4')
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE DATABASE cdp_snapshot_upgrade CHARACTER SET utf8mb4 COLLATE utf8mb4_bin')
            cur.execute('USE cdp_snapshot_upgrade')
            legacy = (root / 'tests/mysql_v1_ddl.sql').read_text(encoding='utf-8') + '\n' + seed.read_text(encoding='utf-8')
            for statement in _statements(legacy):
                cur.execute(statement)
        conn.commit()
        upgraded = MySQLStorage(f'mysql://root@127.0.0.1:{port}/cdp_snapshot_upgrade')
        fresh = MySQLStorage(f'mysql://root@127.0.0.1:{port}/cdp_snapshot_test')
        if not bootstrap_mysql(upgraded, root):
            raise RuntimeError('legacy snapshot was not upgraded')
        if upgraded.load_global_config() != fresh.load_global_config():
            raise RuntimeError('legacy upgrade changed configuration')
        for table, getter in (('cdp_user_profile', 'load_user_profile'),
                              ('cdp_user_preference', 'load_user_prefs')):
            with conn.cursor() as cur:
                cur.execute(f'SELECT user_id FROM {table} WHERE del_flag=0')
                ids = [row[0] for row in cur.fetchall()]
            for uid in ids:
                if getattr(upgraded, getter)(uid) != getattr(fresh, getter)(uid):
                    raise RuntimeError('legacy upgrade changed user data')
        with conn.cursor() as cur:
            cur.execute('SELECT COUNT(*) FROM cdp_v1_schema_version WHERE schema_version=1')
            if cur.fetchone()[0] != 1:
                raise RuntimeError('legacy upgrade did not retain the old version')
        print('Previous snapshot upgraded successfully; configuration, user data and legacy backup match.', flush=True)
    finally:
        conn.close()


if __name__ == '__main__':
    raise SystemExit(main())
