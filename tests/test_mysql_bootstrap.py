"""First-start migration checks; integration databases must be disposable."""
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from database.bootstrap_mysql import (TABLES, _copy_migration_assets, _require_supported_mysql,
                                      _statements, bootstrap_mysql)
from database.generate_pdm import parse_ddl
from database.migrate_to_mysql import generate
from database.connection_config import configure_mysql_environment
from database.model_mapping import split_fields, restore_fields
from database.model_v4 import LINKS, TABLES as TABLE_NAMES
from database.operational_schema import OPERATION_LINK_TABLES
from mysql_storage import MySQLStorage, parse_dsn

ROOT = Path(__file__).resolve().parents[1]


def fixture_config(root, with_missing_key=False):
    conf = Path(root) / 'bin' / 'conf'
    (conf / 'users' / 'alice').mkdir(parents=True, exist_ok=True)
    config = {'users': [{'id': 'alice', 'login': 'Alice'}], 'roles': [],
              'regions': {'A': {'name': 'One'}}, 'global': {}}
    (conf / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    profile = {'password': 'test-password'}
    if with_missing_key:
        profile['key_file'] = 'bin/conf/keys/missing.key'
    (conf / 'users/alice/profile.json').write_text(json.dumps(profile), encoding='utf-8')
    return conf


def fixture_v1(store, long_actor=False):
    config = {
        'users': [{'id': 'alice', 'login': 'Alice', 'role_id': 'ops', 'group_ids': ['team']}],
        'roles': [{'id': 'ops', 'perms': ['deploy']}], 'user_groups': [{'id': 'team', 'name': 'Team'}],
        'regions': {'A': {'name': 'Region', 'visibility_user_ids': ['alice'], 'machines': [
            {'role': 'api', 'ip': '127.0.0.1', 'visibility_group_ids': ['team']}]}}
    }
    prefs = {'theme': 'dark', 'machine_creds': {'A:api': {'user': 'alice', 'password': 'secret'}},
             'region_creds': {'A': {'key_file': 'bin/conf/keys/a.key'}}}
    encode = lambda value: json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    with store._transaction() as conn:
        with conn.cursor() as cur:
            for statement in _statements((ROOT / 'tests/mysql_v1_ddl.sql').read_text(encoding='utf-8')):
                cur.execute(statement)
            cur.execute('INSERT INTO cdp_schema_version (id,schema_version,source_summary) VALUES (1,1,%s)',
                        (encode({'schema': 1}),))
            for ordinal, (key, value) in enumerate(config.items()):
                stored = None if key in ('users', 'roles', 'regions') else value
                cur.execute('INSERT INTO cdp_config_section (section_key,ordinal,data_json) VALUES (%s,%s,%s)',
                            (key, ordinal, encode(stored)))
            cur.execute('INSERT INTO cdp_role (role_id,ordinal,data_json) VALUES (%s,0,%s)',
                        ('ops', encode(config['roles'][0])))
            cur.execute('INSERT INTO cdp_user (user_id,ordinal,data_json,created_by,updated_by,created_at,updated_at) '
                        "VALUES (%s,0,%s,%s,'alice','2024-01-02 03:04:05','2024-01-03 03:04:05')",
                        ('alice', encode(config['users'][0]), 'x' * 33 if long_actor else 'alice'))
            cur.execute("INSERT INTO cdp_user (user_id,ordinal,data_json,is_deleted,deleted_by,deleted_at) "
                        "VALUES ('bob',1,%s,1,'alice','2024-01-04 03:04:05')", (encode({'id': 'bob'}),))
            cur.execute('INSERT INTO cdp_region (region_code,ordinal,data_json) VALUES (%s,0,%s)',
                        ('A', encode(config['regions']['A'])))
            cur.execute('INSERT INTO cdp_user_profile (user_id,data_json) VALUES (%s,%s)',
                        ('alice', encode({'password': 'login'})))
            cur.execute('INSERT INTO cdp_user_preference (user_id,data_json) VALUES (%s,%s)',
                        ('alice', encode(prefs)))
            cur.execute('INSERT INTO cdp_runtime_state (state_type,owner_user_id,data_json) VALUES (%s,%s,%s)',
                        ('sessions', 'alice', encode([{'id': 'one'}])))
            cur.execute('INSERT INTO cdp_legacy_recovery (source_path,reason,raw_content) VALUES (%s,%s,%s)',
                        ('legacy/prefs.json', 'legacy', b'old bytes'))
    return config, prefs


class MigrationSourceTests(unittest.TestCase):
    def test_initialization_rejects_unsupported_server_before_ddl(self):
        class Cursor:
            def __init__(self, version):
                self.version = version

            def execute(self, sql):
                pass

            def fetchone(self):
                return (self.version,)

        with self.assertRaisesRegex(RuntimeError, '8.0.11'):
            _require_supported_mysql(Cursor('8.0.10'))
        with self.assertRaisesRegex(RuntimeError, '8.0.11'):
            _require_supported_mysql(Cursor('10.11.6-MariaDB'))
        _require_supported_mysql(Cursor('8.0.11'))
        _require_supported_mysql(Cursor('8.0.16'))
        _require_supported_mysql(Cursor('8.0.29-commercial'))

    def test_field_round_trip_preserves_empty_null_and_oversized_values(self):
        for table, value in (('cdp_user', {'login': '', 'name': None, 'enabled': False}),
                             ('cdp_user_credential', {'password': 'x' * 70000, 'user': '', 'auth_mode': None}),
                             ('cdp_machine', {'role': None, 'ip': '127.0.0.1', 'extra': 1})):
            stored, mask, columns = split_fields(table, value)
            self.assertEqual(restore_fields(table, stored, mask, columns), value)

    def test_mysql_env_password_special_characters_and_environment_override(self):
        with tempfile.TemporaryDirectory() as temp:
            conf = Path(temp) / 'bin/conf'
            conf.mkdir(parents=True)
            (conf / 'mysql.env').write_text(
                'CDP_MYSQL_HOST=db.example\nCDP_MYSQL_PORT=3307\nCDP_MYSQL_DATABASE=app\n'
                'CDP_MYSQL_USER=file-user\nCDP_MYSQL_PASSWORD=p@ss:#=word\n', encoding='utf-8')
            with patch.dict(os.environ, {'CDP_MYSQL_USER': 'env-user'}, clear=True):
                configure_mysql_environment(temp)
                parsed = parse_dsn(os.environ['CDP_MYSQL_DSN'])
            self.assertEqual(parsed['user'], 'env-user')
            self.assertEqual(parsed['password'], 'p@ss:#=word')
            self.assertEqual((parsed['host'], parsed['port'], parsed['database']), ('db.example', 3307, 'app'))

    def test_release_excludes_local_configuration_and_keys(self):
        import pack_web
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / 'release.tar.gz'
            pack_web.build_archive(archive, 0)
            with tarfile.open(archive, 'r:gz') as bundle:
                files = [item.name for item in bundle if item.isfile()]
            self.assertNotIn('cdp-web/bin/conf/config.json', files)
            self.assertNotIn('cdp-web/bin/conf/mysql.env', files)
            self.assertNotIn('cdp-web/default/default-config.json', files)
            self.assertFalse([name for name in files if Path(name).suffix.lower() in ('.key', '.pem', '.pub')])
            self.assertFalse([name for name in files if Path(name).name.startswith('mysql_seed')])

    def test_all_schema_columns_have_comments(self):
        tables = parse_ddl((ROOT / 'database/mysql_ddl.sql').read_text(encoding='utf-8'))
        self.assertEqual(len(tables), len(TABLES))
        self.assertFalse([(name, column['code']) for name, _, columns, *_ in tables
                          for column in columns if not column['comment']])

    def test_external_conf_keys_cache_and_recovery_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            app = base / 'app'
            conf = fixture_config(base / 'external')
            keys = base / 'separate-keys'
            keys.mkdir()
            (keys / 'test.key').write_bytes(b'test key')
            (conf / 'users/alice/profile.json').write_text(
                json.dumps({'key_file': 'bin/conf/keys/test.key'}), encoding='utf-8')
            (conf / 'legacy_unassigned').mkdir()
            (conf / 'legacy_unassigned/prefs.json').write_bytes(b'{old')
            sql, summary, _ = generate(app, conf / 'config.json', conf, base / 'absent-cache', keys)
            self.assertEqual(summary['key_references'], 1)
            self.assertEqual(summary['managed_key_files_missing'], 0)
            self.assertEqual(summary['recovery_files'], 1)
            from database.migrate_to_mysql import sql_text
            self.assertIn(sql_text('bin/conf/legacy_unassigned/prefs.json'), sql)
            self.assertNotIn(b'test key'.hex(), sql)

    def test_skip_cache_does_not_import_another_installations_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'app'
            conf = fixture_config(Path(temp) / 'source')
            cache = root / 'bin/cache'
            cache.mkdir(parents=True)
            (cache / 'sessions.json').write_text('[{"id":"unrelated"}]', encoding='utf-8')
            _, normal, _ = generate(root, conf / 'config.json', conf)
            _, skipped, _ = generate(root, conf / 'config.json', conf, skip_cache=True)
            self.assertEqual(normal['bastion_collections'], 1)
            self.assertEqual(skipped['bastion_collections'], 0)

    def test_external_assets_never_overwrite_existing_files(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / 'source'
            keys = source / 'keys'
            keys.mkdir(parents=True)
            (keys / 'a.key').write_bytes(b'new')
            (keys / 'b.key').write_bytes(b'source')
            target = base / 'target'
            (target / 'keys').mkdir(parents=True)
            (target / 'keys/b.key').write_bytes(b'existing')
            with self.assertRaisesRegex(RuntimeError, '拒绝覆盖'):
                _copy_migration_assets(source, keys, target)
            self.assertFalse((target / 'keys/a.key').exists())
            self.assertEqual((target / 'keys/b.key').read_bytes(), b'existing')

            (target / 'keys/b.key').write_bytes(b'source')
            (source / 'ssl_certs').mkdir()
            (source / 'ssl_certs/README.txt').write_text('source', encoding='utf-8')
            (source / 'ssl_certs/cert.pem').write_bytes(b'certificate')
            (target / 'ssl_certs').mkdir()
            (target / 'ssl_certs/README.txt').write_text('existing', encoding='utf-8')
            self.assertEqual(_copy_migration_assets(source, keys, target), 2)
            self.assertEqual((target / 'keys/a.key').read_bytes(), b'new')
            self.assertEqual((target / 'ssl_certs/cert.pem').read_bytes(), b'certificate')
            self.assertEqual((target / 'ssl_certs/README.txt').read_text(encoding='utf-8'), 'existing')


@unittest.skipUnless(os.environ.get('CDP_TEST_BOOTSTRAP_DSN'), 'requires disposable MySQL databases')
class BootstrapIntegrationTests(unittest.TestCase):
    def test_selected_external_conf_initializes_without_unrelated_runtime_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / 'app'
            runtime_conf = fixture_config(root)
            original = (runtime_conf / 'config.json').read_bytes()
            source_conf = fixture_config(base / 'source')
            config = json.loads((source_conf / 'config.json').read_text(encoding='utf-8'))
            config['regions']['A']['name'] = 'Selected source'
            (source_conf / 'config.json').write_text(json.dumps(config), encoding='utf-8')
            keys = base / 'shared-keys'
            keys.mkdir()
            (keys / 'test.key').write_bytes(b'private key')
            (source_conf / 'users/alice/profile.json').write_text(
                json.dumps({'key_file': 'bin/conf/keys/test.key'}), encoding='utf-8')
            cache = root / 'bin/cache'
            cache.mkdir(parents=True)
            (cache / 'sessions.json').write_text('[{"id":"unrelated"}]', encoding='utf-8')
            store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_EXTERNAL_DSN'])
            settings = {'CDP_MIGRATION_CONF_DIR': str(source_conf), 'CDP_MIGRATION_KEY_DIR': str(keys),
                        'CDP_MIGRATION_SKIP_CACHE': '1'}
            with patch.dict(os.environ, settings):
                self.assertTrue(bootstrap_mysql(store, root))
                self.assertFalse(bootstrap_mysql(store, root))
            self.assertEqual(store.load_global_config()['regions']['A']['name'], 'Selected source')
            self.assertEqual(store.load_user_profile('alice')['key_file'], 'bin/conf/keys/test.key')
            self.assertIsNone(store.load_runtime_state('sessions'))
            self.assertEqual((runtime_conf / 'config.json').read_bytes(), original)
            self.assertEqual((runtime_conf / 'keys/test.key').read_bytes(), b'private key')

    def test_legacy_schema_requires_explicit_rebuild(self):
        store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_UPGRADE_DSN'])
        fixture_v1(store)
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, '旧版 MySQL 结构'):
                bootstrap_mysql(store, temp)
        with store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT schema_version FROM cdp_schema_version WHERE id=1')
                self.assertEqual(cur.fetchone()[0], 1)
                cur.execute('SELECT COUNT(*) FROM cdp_user')
                self.assertEqual(cur.fetchone()[0], 2)

    def test_v5_and_v6_upgrade_preserve_records_and_remove_org_from_relations(self):
        store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_UPGRADE_FAIL_DSN'])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture_config(root)
            self.assertTrue(bootstrap_mysql(store, root))
            with store._transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute('DROP TABLE BASTION_SESSION')
                    cur.execute('CREATE TABLE BASTION_SESSION ('
                                'id BIGINT PRIMARY KEY,scope_user_id BIGINT,record_key CHAR(64),ordinal INT,org_id BIGINT,'
                                'del_flag INT,creator VARCHAR(32),modifier VARCHAR(32),created TIMESTAMP NULL,modified TIMESTAMP NULL,'
                                'actor_user_id BIGINT,external_code VARCHAR(512),machine_role VARCHAR(255),status_code VARCHAR(64),'
                                'display_name VARCHAR(512),session_ocid VARCHAR(512),expires_label VARCHAR(64),'
                                'ip_address VARCHAR(255),ssh_user VARCHAR(255),preferred TINYINT,extra_json JSON)')
                    payload = {'region': 'A', 'session_name': 'legacy-session', 'ownership_verified': 'created',
                               'local_applied_by_id': 'alice', 'lifecycle_state': 'ACTIVE', 'unknown_field': 7}
                    cur.execute('INSERT INTO BASTION_SESSION '
                                '(id,scope_user_id,record_key,ordinal,org_id,del_flag,creator,modifier,created,'
                                'external_code,machine_role,session_ocid,expires_label,preferred,extra_json) '
                                "SELECT 42,id,'old-key',0,1,0,'alice','migration','2026-01-01 00:00:00',"
                                "'old-oci','manager','old-oci','2099-01-01T00:00:00Z',1,%s FROM USER_ACCOUNT WHERE user_code='alice'",
                                (json.dumps(payload),))
                    cur.execute('ALTER TABLE TRANSFER_RECORD ADD actor_user_id BIGINT DEFAULT NULL')
                    cur.execute('UPDATE SCHEMA_VERSION SET schema_version=5 WHERE schema_slot=1')
            self.assertTrue(bootstrap_mysql(store, root))
            self.assertFalse(bootstrap_mysql(store, root))
            [session] = store.load_runtime_state('sessions', 'alice')
            self.assertEqual((session['id'], session['local_applied_by_id'], session['unknown_field']), ('old-oci', 'alice', 7))
            self.assertTrue(session['preferred_for_machine'])
            with store._transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute('SELECT id,creator,modified,expires_at FROM BASTION_SESSION')
                    identifier, creator, modified, expires = cur.fetchone()
                    self.assertEqual((identifier, creator, modified, expires.year), (42, 'alice', None, 2099))
                    cur.execute('SHOW COLUMNS FROM TRANSFER_RECORD LIKE %s', ('actor_user_id',))
                    self.assertIsNone(cur.fetchone())
                    cur.execute('ALTER TABLE USER_ROLE ADD org_id BIGINT DEFAULT 1')
                    cur.execute('ALTER TABLE DEPLOYMENT_TARGET ADD org_id BIGINT DEFAULT 1')
                    cur.execute("INSERT INTO USER_ROLE (id,user_id,role_id,creator,org_id) "
                                "SELECT 17,id,31,'alice',1 FROM USER_ACCOUNT WHERE user_code='alice'")
                    cur.execute("INSERT INTO DEPLOYMENT_TARGET (id,deployment_id,machine_id,ordinal,creator,org_id) "
                                "VALUES (18,31,32,1,'alice',1)")
                    cur.execute('UPDATE SCHEMA_VERSION SET schema_version=6 WHERE schema_slot=1')
            self.assertTrue(bootstrap_mysql(store, root))
            self.assertFalse(bootstrap_mysql(store, root))
            with store._transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute('SELECT id,role_id,creator FROM USER_ROLE')
                    self.assertEqual(cur.fetchone(), (17, 31, 'alice'))
                    cur.execute('SELECT id,deployment_id,machine_id,ordinal,creator FROM DEPLOYMENT_TARGET')
                    self.assertEqual(cur.fetchone(), (18, 31, 32, 1, 'alice'))
                    for table in ('USER_ROLE', 'DEPLOYMENT_TARGET'):
                        cur.execute(f'SHOW COLUMNS FROM {table} LIKE %s', ('org_id',))
                        self.assertIsNone(cur.fetchone())

    def test_concurrent_first_start_and_restart_never_reimport(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            conf = fixture_config(root)
            store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_DSN'])
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: bootstrap_mysql(store, root), range(2)))
            self.assertEqual(sorted(results), [False, True])
            self.assertEqual(store.load_global_config()['regions']['A']['name'], 'One')
            self.assertEqual(store.load_user_profile('alice')['password'], 'test-password')
            store.append_ops_event('alice', 'INFO', 'test', 'keep-existing-event', '')
            with store._transaction() as conn, conn.cursor() as cur:
                cur.execute('ALTER TABLE OPS_EVENT DROP INDEX ix_ops_event_owner_list')
                cur.execute('DROP TABLE MACHINE_POOL_SNAPSHOT')
                cur.execute('DROP TABLE MACHINE_POOL_LOG')
            (conf / 'config.json').write_text('{corrupt', encoding='utf-8')
            self.assertFalse(bootstrap_mysql(store, root))
            self.assertFalse(bootstrap_mysql(store, root))
            self.assertEqual(store.load_global_config()['regions']['A']['name'], 'One')
            with store._transaction() as conn, conn.cursor() as cur:
                cur.execute("SHOW TABLES LIKE 'MACHINE_POOL_SNAPSHOT'")
                self.assertIsNotNone(cur.fetchone())
                cur.execute("SHOW TABLES LIKE 'MACHINE_POOL_LOG'")
                self.assertIsNotNone(cur.fetchone())
                cur.execute("SHOW INDEX FROM OPS_EVENT WHERE Key_name='ix_ops_event_owner_list'")
                self.assertEqual([row[4] for row in cur.fetchall()], ['owner_user_id', 'del_flag', 'event_at'])
                cur.execute("SELECT COUNT(*) FROM OPS_EVENT WHERE message='keep-existing-event'")
                self.assertEqual(cur.fetchone()[0], 1)

    def test_missing_keys_and_nonempty_or_partial_database_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture_config(root, with_missing_key=True)
            store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_GUARD_DSN'])
            with self.assertRaisesRegex(RuntimeError, '密钥'):
                bootstrap_mysql(store, root)
            with store._transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute('SHOW TABLES')
                    self.assertEqual(cur.fetchall(), ())
                    cur.execute('CREATE TABLE sentinel (id INT PRIMARY KEY)')
                    cur.execute('INSERT INTO sentinel VALUES (42)')
            with self.assertRaisesRegex(RuntimeError, '拒绝自动迁移'):
                bootstrap_mysql(store, root)
            with store._transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute('SELECT id FROM sentinel')
                    self.assertEqual(cur.fetchone()[0], 42)
                    cur.execute('DROP TABLE sentinel')
                    cur.execute('CREATE TABLE cdp_role (role_id INT PRIMARY KEY)')
            with self.assertRaisesRegex(RuntimeError, '拒绝自动迁移'):
                bootstrap_mysql(store, root)

    def test_failed_dml_rolls_back_and_partial_schema_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture_config(root)
            store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_FAILURE_DSN'])

            def invalid_seed(*args, **kwargs):
                sql, summary, notices = generate(*args, **kwargs)
                return sql.replace('COMMIT;', 'INSERT INTO missing_table VALUES (1);\nCOMMIT;'), summary, notices

            with patch('database.bootstrap_mysql.generate', side_effect=invalid_seed):
                with self.assertRaisesRegex(RuntimeError, '自动初始化失败'):
                    bootstrap_mysql(store, root)
            with store._transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute('SHOW TABLES')
                    self.assertEqual({row[0].upper() for row in cur.fetchall()}, TABLES)
                    cur.execute('SELECT COUNT(*) FROM SCHEMA_VERSION')
                    self.assertEqual(cur.fetchone()[0], 0)
                    cur.execute('SELECT COUNT(*) FROM USER_ACCOUNT')
                    self.assertEqual(cur.fetchone()[0], 0)
            with self.assertRaisesRegex(RuntimeError, '初始化标记缺失'):
                bootstrap_mysql(store, root)

    def test_web_process_initializes_empty_database_before_health(self):
        with tempfile.TemporaryDirectory() as temp:
            import pack_web
            base = Path(temp)
            archive = base / 'release.tar.gz'
            pack_web.build_archive(archive, 0)
            with tarfile.open(archive, 'r:gz') as bundle:
                bundle.extractall(base)
            app = base / pack_web.PACKAGE_ROOT
            fixture_config(app)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            env = os.environ.copy()
            env.pop('CDP_STORAGE', None)
            dsn = env['CDP_TEST_BOOTSTRAP_WEB_DSN']
            options = parse_dsn(dsn)
            for key in ('CDP_MYSQL_DSN', 'CDP_MYSQL_HOST', 'CDP_MYSQL_PORT', 'CDP_MYSQL_DATABASE',
                        'CDP_MYSQL_USER', 'CDP_MYSQL_PASSWORD', 'CDP_MYSQL_SSL_CA', 'CDP_MYSQL_ENV_FILE'):
                env.pop(key, None)
            (app / 'bin/conf/mysql.env').write_text(
                f"CDP_MYSQL_HOST={options['host']}\nCDP_MYSQL_PORT={options['port']}\n"
                f"CDP_MYSQL_DATABASE={options['database']}\nCDP_MYSQL_USER={options['user']}\n"
                f"CDP_MYSQL_PASSWORD={options['password']}\n", encoding='utf-8')
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            with (app / 'web.log').open('w+', encoding='utf-8') as log:
                process = subprocess.Popen([sys.executable, '-u', 'web_server.py', '--port', str(port), '--no-browser'],
                                           cwd=app, env=env, stdout=log, stderr=subprocess.STDOUT,
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                try:
                    ready = False
                    for _ in range(80):
                        if process.poll() is not None:
                            break
                        try:
                            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=1) as response:
                                ready = response.status == 200
                                break
                        except OSError:
                            time.sleep(0.25)
                    if not ready:
                        log.flush()
                        log.seek(0)
                        self.fail('Web first startup failed: ' + log.read()[-3000:])
                    store = MySQLStorage(dsn)
                    self.assertEqual(store.load_global_config()['regions']['A']['name'], 'One')
                    self.assertEqual(store.load_user_profile('alice')['password'], 'test-password')
                finally:
                    process.terminate()
                    process.wait(timeout=15)

    def test_zz_standard_columns_and_organization(self):
        store = MySQLStorage(os.environ['CDP_TEST_BOOTSTRAP_DSN'])
        relations = {TABLE_NAMES[name] for name in LINKS} | OPERATION_LINK_TABLES
        with store._transaction() as conn:
            with conn.cursor() as cur:
                for table in TABLES:
                    cur.execute(f'SHOW COLUMNS FROM `{table}`')
                    columns = {row[0]: row for row in cur.fetchall()}
                    self.assertTrue({'id', 'creator', 'modifier', 'created', 'modified'} <= columns.keys())
                    self.assertEqual(columns['id'][3], 'PRI')
                    self.assertEqual('del_flag' in columns, table not in relations)
                    self.assertEqual('auto_increment' in columns['id'][5], table in relations)
                    self.assertFalse({'deleted_at', 'deleted_by', 'is_deleted', 'revision'} & columns.keys())
                    if table in relations:
                        self.assertNotIn('org_id', columns)
                        continue
                    org_key = 'id' if table == 'ORGANIZATION' else 'org_id'
                    cur.execute(f'SELECT COUNT(*) FROM `{table}` WHERE {org_key} IS NULL OR {org_key}<>1')
                    self.assertEqual(cur.fetchone()[0], 0)
