"""Integration tests require a disposable, initially empty MySQL database.

Set CDP_TEST_MYSQL_DSN only to a database created specifically for this test.
No configured application server or user data is contacted by default.
"""
import json
import base64
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import http.cookiejar
from pathlib import Path
from unittest.mock import Mock, patch

from database.migrate_to_mysql import generate, sql_text
from mysql_storage import MySQLStorage, audit_actor, parse_dsn


class MySQLDsnTests(unittest.TestCase):
    def test_mysql_connection_errors_are_actionable_and_do_not_disclose_credentials(self):
        import pymysql
        store = MySQLStorage('mysql://alice:private-password@127.0.0.1:3306/cloud-oci')
        cases = ((1049, '不存在'), (1045, '认证失败'), (1044, '访问权限'),
                 (2003, '无法连接'), (2005, '无法解析'))
        for code, expected in cases:
            with self.subTest(code=code):
                error = pymysql.err.OperationalError(code, 'private-password mysql://secret')
                with patch.object(store._driver, 'connect', side_effect=error):
                    with self.assertRaises(RuntimeError) as caught:
                        store._connect()
                self.assertIn(str(code), str(caught.exception))
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('private-password', str(caught.exception))
                self.assertNotIn('mysql://secret', str(caught.exception))

    def test_url_decoding_and_invalid_input_never_discloses_password(self):
        opts = parse_dsn('mysql://alice:p%40ss%3Aword@localhost:3307/cloud')
        self.assertEqual(opts['password'], 'p@ss:word')
        self.assertEqual(opts['database'], 'cloud')
        with self.assertRaises(ValueError) as raised:
            parse_dsn('mysql://alice:secret@localhost/')
        self.assertNotIn('secret', str(raised.exception))

    def test_health_fails_when_mysql_becomes_unavailable(self):
        import web_server
        import main
        handler = web_server.Handler.__new__(web_server.Handler)
        handler.path = '/api/health'
        handler._json = Mock()
        store = Mock()
        store.validate_ready.side_effect = RuntimeError('unavailable')
        with patch.object(web_server, 'API', object()), patch.object(main, 'app_storage', return_value=store):
            handler._handle_get()
        self.assertEqual(handler._json.call_args.args[0], 503)

    def test_legacy_cache_is_assigned_only_to_proven_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / 'bin/conf'
            cache = root / 'bin/cache'
            conf.mkdir(parents=True)
            cache.mkdir(parents=True)
            config = {'users': [{'id': 'alice'}, {'id': 'bob'}], 'roles': [], 'regions': {},
                      'global': {'active_user_id': 'alice'}}
            (conf / 'config.json').write_text(json.dumps(config), encoding='utf-8')
            (cache / 'sessions.json').write_text(json.dumps([
                {'id': 'one'}, {'id': 'two', 'owner_user_id': 'bob'}]), encoding='utf-8')
            script, summary, _ = generate(root, conf / 'config.json')
            owned_document = sql_text(json.dumps({'id': 'one', 'owner_user_id': 'alice'}, separators=(',', ':')))
            self.assertTrue(any(owned_document in line and 'INSERT INTO `BASTION_SESSION`' in line
                                for line in script.splitlines()))
            self.assertEqual(summary['state_documents'], 0)
            self.assertEqual(summary['bastion_collections'], 2)


@unittest.skipUnless(os.environ.get('CDP_TEST_MYSQL_DSN'), 'requires a disposable MySQL database')
class MySQLStorageIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory()
        root = Path(cls.fixture.name)
        conf = root / 'bin/conf'
        (conf / 'users/alice').mkdir(parents=True)
        (conf / 'users/bob').mkdir(parents=True)
        (root / 'bin/cache/users/alice').mkdir(parents=True)
        cfg = {'regions': {'A': {'name': '区域', 'machines': [{'role': 'manager', 'port': 22}]}},
               'users': [{'id': 'alice', 'login': 'Alice', 'role_id': 'ops'},
                         {'id': 'bob', 'role_id': 'ops'}],
               'roles': [{'id': 'ops', 'perms': ['deploy']}],
               'global': {'timezone': 'Asia/Shanghai'}, 'extra': {'special': "'\\中文"}}
        (conf / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
        (conf / 'users/alice/profile.json').write_text(json.dumps({'password': 'private', 'fingerprint': 'abc'}), encoding='utf-8')
        (conf / 'users/alice/prefs.json').write_text(json.dumps({'theme': 'dark'}), encoding='utf-8')
        (conf / 'users/bob/prefs.json').write_bytes(b'{broken')
        (root / 'bin/cache/users/alice/sessions.json').write_text(json.dumps([{'id': 'one'}]), encoding='utf-8')
        cls.store = MySQLStorage(os.environ['CDP_TEST_MYSQL_DSN'])
        with cls.store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute('SHOW TABLES')
                if cur.fetchall():
                    raise RuntimeError('integration database must be empty')
        ddl = (Path(__file__).resolve().parents[1] / 'database/mysql_ddl.sql').read_text(encoding='utf-8')
        seed, cls.summary, cls.notices = generate(root, conf / 'config.json')
        # Test fixture SQL strings contain no literal semicolons; generated
        # content uses hex literals, so statement splitting is deterministic.
        with cls.store._transaction() as conn:
            with conn.cursor() as cur:
                script = '\n'.join(line for line in (ddl + '\n' + seed).splitlines()
                                   if not line.lstrip().startswith('--'))
                for statement in script.split(';'):
                    if statement.strip():
                        cur.execute(statement)
        from database.bootstrap_mysql import bootstrap_mysql
        bootstrap_mysql(cls.store, root)
        cls.store.validate_ready()
        cls.original = cfg

    @classmethod
    def tearDownClass(cls):
        cls.fixture.cleanup()

    def test_01_migration_preserves_configuration_and_raw_broken_file(self):
        self.assertEqual(self.store.load_global_config(), self.original)
        config, profiles = self.store.load_global_with_profiles()
        self.assertEqual(config, self.original)
        self.assertEqual(profiles, {uid: self.store.load_user_profile(uid) for uid in ('alice', 'bob')})
        self.assertEqual(self.store.load_user_profile('alice')['password'], 'private')
        self.assertEqual(self.store.load_user_prefs('alice')['theme'], 'dark')
        self.assertEqual(self.store.load_user_prefs('bob'), {})
        self.assertEqual(self.store.load_runtime_state('sessions', 'alice'), [{'id': 'one'}])
        self.assertIsNone(self.store.load_runtime_state('sessions', 'bob'))
        with self.store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT raw_content FROM LEGACY_RECORD')
                self.assertEqual(cur.fetchone()[0], b'{broken')
        self.assertEqual(self.summary['recovery_files'], 1)

    def test_02_audit_soft_delete_restore_and_atomic_validation(self):
        cfg = self.store.load_global_config()
        cfg['regions']['A']['name'] = '更新'
        cfg['users'] = [cfg['users'][0]]
        with audit_actor('alice'):
            self.store.save_global_config(cfg)
        with self.store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT del_flag,modifier,org_id FROM USER_ACCOUNT WHERE user_code='bob'")
                self.assertEqual(cur.fetchone(), (1, 'alice', 1))
                cur.execute("SELECT modifier,org_id FROM REGION WHERE region_code='A'")
                self.assertEqual(cur.fetchone(), ('alice', 1))
        invalid = dict(cfg, roles=[{'id': 'dup'}, {'id': 'dup'}])
        with self.assertRaises(ValueError):
            self.store.save_global_config(invalid)
        self.assertEqual(self.store.load_global_config(), cfg)
        cfg['users'].append({'id': 'bob', 'role_id': 'ops'})
        self.store.save_global_config(cfg)
        with self.store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT del_flag,org_id FROM USER_ACCOUNT WHERE user_code='bob'")
                self.assertEqual(cur.fetchone(), (0, 1))
        self.store.save_global_config({})
        self.store.validate_ready()
        self.assertEqual(self.store.load_global_config(), {})
        self.store.save_global_config(cfg)

    def test_03_profile_merge_state_scoping_and_main_managers(self):
        self.store.save_user_profile('alice', {'fingerprint': 'new'})
        self.assertEqual(self.store.load_user_profile('alice')['password'], 'private')
        self.store.save_user_prefs('bob', {'theme': 'light'})
        self.assertEqual(self.store.load_user_prefs('alice')['theme'], 'dark')
        self.assertEqual(self.store.load_user_prefs('bob')['theme'], 'light')
        self.assertEqual(set(self.store.list_user_preference_ids()), {'alice', 'bob'})
        self.assertIn('alice', self.store.list_user_profile_ids())
        self.store.save_runtime_state('sessions', 'bob', [{'id': 'two'}])
        import main
        with patch.object(main, 'app_storage', return_value=self.store), \
                patch.object(main, 'ensure_cache_dir', return_value=self.fixture.name):
            self.assertEqual(main.SessionCacheManager().load({}, 'bob'), [{'id': 'two'}])
            self.assertEqual(main.SessionCacheManager().load({}, 'alice'), [{'id': 'one'}])
            main.UploadCacheManager().save({}, [{'id': 'upload'}], 'bob')
            self.assertEqual(main.UploadCacheManager().load({}, 'bob')[0]['owner_user_id'], 'bob')
            self.assertEqual(main.UploadCacheManager().load({}, 'alice'), [])
            main.ops_notify_log_save([{'id': 'notice'}], 'bob')
            self.assertEqual(main.ops_notify_log_load('bob'), [{'id': 'notice'}])
            self.assertEqual(main.ops_notify_log_load('alice'), [])
            main.ops_notify_log_append({'id': 'next'}, 'bob')
            self.assertEqual([row['id'] for row in main.ops_notify_log_load('bob')], ['next', 'notice'])
            history = main.BastionRequestHistory(main.SessionCacheManager())
            history.record({}, 'bob', {'id': 'request', 'user_id': 'bob'})
            self.assertEqual(history.load({}, 'bob')[0]['id'], 'request')
            self.assertEqual(history.load({}, 'alice'), [])
            plans = main.MilestonePlanStore()
            plans.save({}, [{'region': 'A', 'ver': '1'}])
            self.assertTrue(plans.exists({}))
            self.assertEqual(plans.load({})[0]['ver'], '1')

    def test_03a_cleanup_physically_deletes_expired_rows_including_tombstones(self):
        from bastion_sessions import session_can_purge
        self.store.save_runtime_state('sessions', 'alice', [
            {'id': 'old', 'session_ocid': 'old', 'region': 'A', 'role': 'manager', 'expire_time': '2000-01-01T00:00:00Z'},
            {'id': 'tombstone', 'session_ocid': 'tombstone', 'region': 'A', 'role': 'manager', 'expire_time': '2000-01-01T00:00:00Z'},
            {'id': 'alive', 'session_ocid': 'alive', 'region': 'A', 'role': 'manager', 'expire_time': '2099-01-01T00:00:00Z',
             'local_applied_by_id': 'alice', 'ssh_command': 'ssh demo', 'ssh_cmd': 'ssh demo', 'lifecycle_state': 'ACTIVE'},
            {'id': 'unknown', 'session_ocid': 'unknown', 'region': 'A', 'role': 'manager'},
        ])
        self.store.save_runtime_state('sessions', 'alice', [row for row in self.store.load_runtime_state('sessions', 'alice')
                                                           if row['id'] != 'tombstone'])
        self.store.save_runtime_state('sessions', 'bob', [
            {'id': 'old', 'session_ocid': 'old', 'region': 'A', 'role': 'manager', 'expire_time': '2000-01-01T00:00:00Z'},
        ])
        self.store.save_runtime_state('bastion_requests', 'alice', [{'id': 'request', 'session_id': 'old'}])
        kept, removed = self.store.purge_bastion_sessions('alice', session_can_purge)
        self.assertEqual({row['id'] for row in removed}, {'old', 'tombstone'})
        self.assertEqual({row['id'] for row in kept}, {'alive', 'unknown'})
        self.assertEqual(self.store.load_runtime_state('sessions', 'bob')[0]['id'], 'old')
        self.assertEqual(self.store.load_runtime_state('bastion_requests', 'alice')[0]['session_id'], 'old')
        with self.store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT session_ocid FROM BASTION_SESSION s JOIN USER_ACCOUNT u ON u.id=s.scope_user_id "
                            "WHERE u.user_code='alice' AND session_ocid IS NOT NULL")
                self.assertEqual({row[0] for row in cur.fetchall()}, {'alive', 'unknown'})
                cur.execute("SELECT expires_at,session_state,applicant_user_id,extra_json FROM BASTION_SESSION "
                            "WHERE session_ocid='alive'")
                expires, state, applicant, extra = cur.fetchone()
                self.assertEqual((expires.year, state), (2099, 'ACTIVE'))
                self.assertIsInstance(applicant, int)
                self.assertFalse({'id', 'ssh_cmd', 'ssh_command', 'expire_time', 'local_applied_by_id'} & json.loads(extra).keys())

    def test_03b_machine_reorder_preserves_identity_and_grants(self):
        cfg = self.store.load_global_config()
        original = json.loads(json.dumps(cfg['regions']['A']))
        cfg['regions']['A']['machines'].append({
            'role': 'worker', 'ip': '127.0.0.2', 'visibility_user_ids': ['bob']})
        with audit_actor('alice'):
            self.store.save_global_config(cfg)
        cfg['regions']['A']['machines'].reverse()
        with audit_actor('bob'):
            self.store.save_global_config(cfg)
        self.assertEqual(self.store.load_global_config()['regions']['A'], cfg['regions']['A'])
        with self.store._transaction() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT m.creator,m.modifier,m.ordinal,m.machine_role,m.ip_address FROM MACHINE m "
                            "JOIN REGION r ON r.id=m.region_id WHERE r.region_code='A' AND m.machine_code='role:worker'")
                self.assertEqual(cur.fetchone(), ('alice', 'bob', 0, 'worker', '127.0.0.2'))
                cur.execute("SELECT u.user_code FROM USER_MACHINE rel JOIN USER_ACCOUNT u ON u.id=rel.user_id "
                            "JOIN MACHINE m ON m.id=rel.machine_id JOIN REGION r ON r.id=m.region_id "
                            "WHERE r.region_code='A' AND m.machine_code='role:worker'")
                self.assertEqual(cur.fetchone()[0], 'bob')
        cfg['regions']['A'] = original
        self.store.save_global_config(cfg)

    def test_04_web_startup_login_and_preferences_against_mysql(self):
        cfg = self.store.load_global_config()
        cfg['roles'][0]['perms'] = ['config', 'deploy', 'scheduler', 'opsmon', 'nodeboard']
        next(user for user in cfg['users'] if user['id'] == 'bob')['login'] = 'Bob'
        self.store.save_global_config(cfg)
        self.store.save_user_profile('bob', {'password': 'bob-password'})
        source = Path(__file__).resolve().parents[1]
        app = Path(self.fixture.name) / 'web'
        app.mkdir()
        for name in ('web_server.py', 'main.py', 'storage.py', 'mysql_storage.py', 'notify_dedup.py',
                     'bastion_workflow.py', 'bastion_sessions.py', 'ops_collectors.py', 'app_scheduler.py',
                     'app_time.py', 'task_runtime.py', 'machine_pool.py', 'node_sampler.py'):
            shutil.copyfile(source / name, app / name)
        (app / 'database').mkdir()
        for name in ('bootstrap_mysql.py', 'migrate_to_mysql.py', 'model_mapping.py', 'model_v4.py',
                     'relational_storage.py', 'snowflake.py', 'seed_sql.py', 'connection_config.py',
                     'mysql_ddl.sql', 'operational_schema.py', 'operations.py', 'task_queue.py', 'upgrade_operations.py',
                     'performance_indexes.py', 'machine_pool.py'):
            shutil.copyfile(source / 'database' / name, app / 'database' / name)
        (app / 'frontend').mkdir()
        (app / 'frontend/index.html').write_text('<html></html>', encoding='utf-8')
        (app / 'backend').mkdir()
        for name in ('http_api.py', 'diagnostics.py'):
            shutil.copyfile(source / 'backend' / name, app / 'backend' / name)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env.pop('CDP_STORAGE', None)  # Web selects MySQL automatically.
        env['CDP_MYSQL_DSN'] = env['CDP_TEST_MYSQL_DSN']
        env['CDP_MYSQL_SLOW_MS'] = '0'
        env.pop('CDP_LOG_DIR', None)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        log = app / 'web-test.log'
        with log.open('w+', encoding='utf-8') as output:
            process = subprocess.Popen([sys.executable, '-u', 'web_server.py', '--port', str(port), '--no-browser'],
                                       cwd=app, env=env, stdout=output, stderr=subprocess.STDOUT,
                                       creationflags=flags)
            try:
                base = f'http://127.0.0.1:{port}'
                cookies = http.cookiejar.CookieJar()
                opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
                ready = False
                for _ in range(80):
                    if process.poll() is not None:
                        break
                    try:
                        with opener.open(base + '/api/health', timeout=1) as response:
                            ready = response.status == 200
                            break
                    except OSError:
                        time.sleep(0.25)
                if not ready:
                    output.flush()
                    output.seek(0)
                    self.fail('Web startup failed: ' + output.read()[-3000:])

                def rpc(method, args, account=''):
                    payload = json.dumps({'method': method, 'args': args}).encode('utf-8')
                    request = urllib.request.Request(base + '/api/rpc', data=payload,
                                                     headers={'Content-Type': 'application/json', 'X-CDP-Account': account})
                    with opener.open(request, timeout=10) as response:
                        return json.load(response)

                def resource(path, method='GET', data=None):
                    payload = json.dumps(data).encode('utf-8') if data is not None else None
                    request = urllib.request.Request(base + '/api/v1/' + path, method=method, data=payload,
                                                     headers={'Content-Type': 'application/json'})
                    with opener.open(request, timeout=10) as response:
                        return json.load(response)

                with opener.open(base + '/login', timeout=10) as response:
                    self.assertEqual(response.status, 200)
                with self.assertRaises(urllib.error.HTTPError) as expired:
                    opener.open(base + '/api/auth/session', timeout=10)
                self.assertEqual(expired.exception.code, 401)
                self.assertFalse(rpc('web_auth_login', ['Alice', 'wrong'])['ok'])
                sign_in = rpc('web_auth_login', ['Alice', 'private'])
                self.assertTrue(sign_in['ok'])
                self.assertIn('config', sign_in['result'])
                self.assertTrue(all('password' not in user for user in sign_in['result']['config']['users']))
                cookie = next(c for c in cookies if c.name == 'cdp_session')
                self.assertTrue(cookie.discard)
                with opener.open(base + '/api/auth/session', timeout=10) as response:
                    self.assertEqual(json.load(response)['user']['id'], 'alice')
                task = resource('jobs', 'POST', {'task_name': '历史与队列验证', 'task_type': 'balance',
                                                'schedule_type': 'manual'})
                run = resource(f"jobs/{task['id']}/run", 'POST')
                for _ in range(30):
                    detail = resource(f"jobs/runs/{run['run_id']}/logs")
                    if detail['run']['status_code'] not in ('queued', 'running'):
                        break
                    time.sleep(.1)
                self.assertEqual(detail['run']['status_code'], 'skipped')
                self.assertEqual(len(detail['logs']), 3)
                saved = rpc('save_user_prefs', ['alice', {'theme': 'web-dark'}])
                self.assertTrue(saved['ok'], saved)
                self.assertEqual(self.store.load_user_prefs('alice')['theme'], 'web-dark')
                with self.store._transaction() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT p.modifier FROM USER_PREFERENCE p JOIN USER_ACCOUNT u ON p.user_id=u.id "
                                    "WHERE u.user_code='alice'")
                        self.assertEqual(cur.fetchone()[0], 'alice')

                uploaded = rpc('import_my_oci_key_content', [
                    'id_rsa', base64.b64encode(b'test private key').decode('ascii'), 'alice'])
                self.assertTrue(uploaded['result']['ok'], uploaded)
                private_key = uploaded['result']['path']
                visible = rpc('get_config', ['alice'])['result']
                visible.setdefault('regions', {})['OWN'] = {
                    'name': 'Alice owned', 'type': 'ssh', 'visibility': 'user',
                    'visibility_user_ids': ['bob'], 'owner_user_id': 'bob',
                    'machines': [{'role': 'manager', 'ip': '127.0.0.1',
                                  'deploy_role': 'manager', 'owner_user_id': 'bob'}],
                }
                visible['machine_creds'] = {'OWN:manager': {'user': 'alice-ssh', 'password': 'alice-secret',
                                                            'auth_mode': 'password', 'key_file': private_key}}
                dns = [{'id': 'dns_ali', 'name': 'fixture', 'env': {
                    'Ali_Key': 'test-key', 'Ali_Secret': 'test-secret&"<>'}}]
                visible.setdefault('ops_monitor', {}).setdefault('ssl_cert', {})['dns_creds'] = dns
                saved = rpc('save_config', [visible, 'alice'])
                self.assertTrue(saved['result']['ok'], saved)
                self.assertEqual(rpc('get_config', ['alice'])['result']['ops_monitor']['ssl_cert']['dns_creds'], dns)
                self.assertFalse(rpc('save_config', [visible, 'alice'])['result']['ok'])
                shared = self.store.load_global_config()['regions']['OWN']
                self.assertEqual(shared['owner_user_id'], 'alice')
                self.assertEqual(shared['machines'][0]['owner_user_id'], 'alice')
                self.store.save_machine_sample('OWN', 'manager', {'cpu': 17.5})
                machine = next(row for row in resource('machines')['items'] if row['region_code'] == 'OWN')
                samples = resource(f"machines/{machine['id']}/samples")['items']
                self.assertEqual(samples[0]['cpu_percent'], 17.5)
                self.assertNotIn('password', shared['machines'][0])
                self.assertEqual(self.store.load_user_prefs('alice')['machine_creds']['OWN:manager']['password'],
                                 'alice-secret')
                with self.store._transaction() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT c.login_user,c.password,m.machine_role FROM USER_CREDENTIAL c "
                                    "JOIN USER_ACCOUNT u ON c.user_id=u.id JOIN MACHINE m ON c.machine_id=m.id "
                                    "WHERE u.user_code='alice' AND c.credential_type='machine' AND c.credential_key='OWN:manager'")
                        self.assertEqual(cur.fetchone(), ('alice-ssh', 'alice-secret', 'manager'))
                auto_sync = {'enabled': True, 'autoSyncEnabled': True, 'mode': 'recommended', 'intervalMinutes': 5}
                self.assertTrue(rpc('save_user_prefs', ['alice', {'bastion_auto_sync': auto_sync}])['result']['ok'])
                self.assertTrue(rpc('save_user_prefs', ['alice', {'machine_creds': {
                    'OWN:manager': {'password': ''}}}])['result']['ok'])
                alice_prefs = self.store.load_user_prefs('alice')
                self.assertEqual(alice_prefs['machine_creds']['OWN:manager']['password'], 'alice-secret')
                self.assertEqual(alice_prefs['bastion_auto_sync'], auto_sync)
                self.assertTrue(rpc('web_auth_logout', [])['ok'])
                with self.assertRaises(urllib.error.HTTPError) as expired:
                    opener.open(base + '/api/auth/session', timeout=10)
                self.assertEqual(expired.exception.code, 401)
                self.assertTrue(rpc('web_auth_login', ['Bob', 'bob-password'])['ok'])
                self.assertFalse(rpc('get_machine_pool_settings', ['alice'])['result']['ok'])
                self.assertFalse(rpc('save_machine_pool_settings', [{}, 'alice'])['result']['ok'])
                with self.assertRaises(urllib.error.HTTPError) as switched:
                    rpc('save_user_prefs', ['alice', {'bastion_auto_sync': {}}], account='alice')
                self.assertEqual(switched.exception.code, 401)
                self.assertEqual(self.store.load_user_prefs('alice')['bastion_auto_sync'], auto_sync)
                self.assertNotIn('bastion_auto_sync', self.store.load_user_prefs('bob'))
                self.assertNotIn(task['id'], {row['id'] for row in resource('jobs')['items']})
                bob_view = rpc('get_config', ['bob'])['result']
                self.assertNotEqual(bob_view.get('ops_monitor', {}).get('ssl_cert', {}).get('dns_creds'), dns)
                self.assertIn('OWN', bob_view['regions'])
                self.assertNotIn('password', bob_view['regions']['OWN']['machines'][0])
                self.assertNotIn('machine_creds', bob_view)
                denied = rpc('save_user_prefs', ['bob', {'machine_creds': {
                    'OWN:manager': {'key_file': private_key}}}])
                self.assertFalse(denied['ok'])
                cfg = self.store.load_global_config()
                cfg['roles'].append({'id': 'admin', 'perms': ['*']})
                next(user for user in cfg['users'] if user['id'] == 'alice')['role_id'] = 'admin'
                self.store.save_global_config(cfg)
                self.assertTrue(rpc('web_auth_login', ['Alice', 'private'])['ok'])
                admin_view = rpc('get_config', ['alice'])['result']
                pool_view = rpc('get_machine_pool_settings', [])['result']
                self.assertTrue(pool_view['ok'], pool_view)
                manager = next(item for item in pool_view['items'] if item['role'] == 'manager' and item['supported'])
                pool_draft = dict(mode='selected', machine_ids=[manager['id']], revision=pool_view['settings']['revision'],
                                  collection_interval_seconds=90, refresh_interval_seconds=5)
                pool_saved = rpc('save_machine_pool_settings', [pool_draft])['result']
                self.assertTrue(pool_saved['ok'], pool_saved)
                pool_view = rpc('get_machine_pool_settings', [])['result']
                self.assertEqual(pool_view['settings'], pool_saved['settings'])
                self.assertEqual([item['id'] for item in pool_view['items'] if item['enabled']], [manager['id']])
                self.assertEqual((pool_view['interval_seconds'], pool_view['settings']['refresh_interval_seconds']), (90, 5))
                stale_pool = rpc('save_machine_pool_settings', [pool_draft])['result']
                self.assertEqual(stale_pool['code'], 'stale_settings')
                bob = next(user for user in admin_view['users'] if user['id'] == 'bob')
                self.assertNotIn('password', bob)
                bob['password'] = ''
                self.assertTrue(rpc('save_config', [admin_view, 'alice'])['result']['ok'])
                self.assertEqual(self.store.load_user_profile('bob')['password'], 'bob-password')
                rule = {'id': 'nr-test', 'name': 'CPU regression', 'type': 'resource', 'metric': 'cpu',
                        'threshold': 91, 'enabled': True}
                saved_rule = rpc('save_node_monitor', [{'rules': [rule], 'auto': {'enabled': False}}, False, 'alice'])
                self.assertTrue(saved_rule['result']['ok'])
                self.assertEqual(saved_rule['result']['node_alerts']['rules'][0]['id'], 'nr-test')
                returned = rpc('get_config', ['alice'])['result']['ops_monitor']['node_alerts']['rules']
                self.assertEqual(returned[0]['name'], 'CPU regression')
                with opener.open(base + '/api/auth/session?probe=log-redaction-marker', timeout=5) as response:
                    request_id = response.headers['X-Request-ID']
                    self.assertTrue(json.load(response)['ok'])
                diagnostics = app / f'bin/log/backend-{port}.log'
                for _ in range(20):
                    messages = diagnostics.read_text(encoding='utf-8')
                    if f'http.request request_id={request_id}' in messages:
                        break
                    time.sleep(.05)
                self.assertIn(f'http.request request_id={request_id}', messages)
                self.assertIn(f'mysql.slow request_id={request_id}', messages)
                self.assertIn('sql_count=', messages)
                self.assertIn('api_lock_ms=', messages)
                self.assertNotIn('log-redaction-marker', messages)
                self.assertNotIn('bob-password', messages)
            finally:
                process.terminate()
                process.wait(timeout=15)

    def test_05_web_without_dsn_fails_closed(self):
        app = Path(self.fixture.name) / 'web'
        env = os.environ.copy()
        env.pop('CDP_STORAGE', None)
        env.pop('CDP_MYSQL_DSN', None)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        result = subprocess.run([sys.executable, '-u', 'web_server.py', '--port', str(port), '--no-browser'],
                                cwd=app, env=env, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=15,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CDP_MYSQL_DSN', result.stderr)

    def test_06_reuses_clean_connections_and_sanitizes_mysql_errors(self):
        store = MySQLStorage(os.environ['CDP_TEST_MYSQL_DSN'])
        with store._transaction() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT CONNECTION_ID()')
            first = cursor.fetchone()[0]
        with self.assertLogs('cdp.backend', level='ERROR') as logs:
            with self.assertRaises(store._driver.MySQLError):
                with store._transaction() as conn, conn.cursor() as cursor:
                    cursor.execute('SELECT CONNECTION_ID()')
                    self.assertEqual(first, cursor.fetchone()[0])
                    cursor.execute('SELECT %s FROM NONEXISTENT_TEST_TABLE', ('sql-private-value',))
        self.assertIn('error_code=1146', logs.output[0])
        self.assertNotIn('sql-private-value', logs.output[0])
        with store._transaction() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT CONNECTION_ID()')
            self.assertNotEqual(first, cursor.fetchone()[0])

    def test_07_machine_pool_uses_sessions_across_accounts_and_deduplicates_sample_batches(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime, timedelta, timezone
        from backend.http_api import ResourceAPI
        from database.machine_pool import active_sessions, expire_history, write_snapshot, write_details
        from machine_pool import MachinePool

        fresh = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        stale = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        for owner, expiry in (('alice', stale), ('bob', fresh)):
            sessions = [{
                'id': 'machine-pool-' + owner, 'session_ocid': 'machine-pool-' + owner,
                'region': 'A', 'role': 'manager', 'expire_time': expiry, 'lifecycle_state': 'ACTIVE',
            }]
            if owner == 'alice':
                sessions.append({**sessions[0], 'id': 'machine-pool-alternate', 'session_ocid': 'machine-pool-alternate',
                                 'expire_time': (datetime.now(timezone.utc) + timedelta(minutes=25)).isoformat()})
            self.store.save_runtime_state('sessions', owner, sessions)
        rows = [(row, session) for row, session in active_sessions(self.store)
                if row['target_region'] == 'A' and row['target_role'] == 'manager']
        self.assertEqual([row['cache_owner'] for row, _ in rows], ['bob', 'alice'])
        row, _ = rows[0]
        self.assertTrue(any(m.get('role') == 'manager' for m in self.store.load_global_config()['regions']['A']['machines']))
        api = Mock()
        api._machine_conn_type.return_value = 'bastion'
        with patch.dict(os.environ, {'CDP_REDIS_HOST': ''}):
            pool = MachinePool(api, self.store, self.fixture.name, lambda stats, key: stats.get(key))
        stamp = int(datetime.now(timezone.utc).timestamp()) - 1
        points = [{'at': at, 'stats': {'cpu': cpu, 'mem_total': 100, 'mem_used': 42}}
                  for at, cpu in ((stamp - 4, 27), (stamp - 2, 29), (stamp, 31))]
        response = {'samples': points, 'latest': points[-1], 'remote_time': stamp + 1}
        with patch.object(pool, '_fetch_samples', return_value=response) as collect, \
             patch.object(pool, '_read_details'), ThreadPoolExecutor(1) as live, ThreadPoolExecutor(1) as details:
            pool.sync(live, details)
        self.assertEqual(collect.call_count, 1)
        self.assertEqual(collect.call_args.args[3]['cache_owner'], 'bob')
        write_snapshot(self.store, row, (stamp - 2, points[1]['stats']), [(stamp - 2, {'cpu': 29})])
        write_details(self.store, row['machine_id'], {'swarm': {'usage': {'tasks': []}}, 'containers': []})
        write_snapshot(self.store, row, None, [], 'collection_failed')
        pool.cache.client = Mock()
        pool.cache.client.mget.side_effect = ConnectionError('unavailable')
        snap = pool.read([('A', 'manager')])[('A', 'manager')]
        self.assertEqual(snap['state'], 'error')
        self.assertEqual(snap['stats'], points[-1]['stats'])
        self.assertEqual(snap['sampled_at'], stamp)
        self.assertEqual(snap['swarm']['usage']['tasks'], [])
        self.assertNotIn('machine-pool-bob', json.dumps(snap))
        with self.store._repository(index=False) as (repo, _):
            series = ResourceAPI.machine_series(repo.cursor, row['machine_id'], '15m')
            self.assertEqual([entry['cpu_percent'] for entry in series['items']], [27, 29, 31])
            rollup = ResourceAPI.machine_series(repo.cursor, row['machine_id'], '6h')
            self.assertEqual(rollup['bucket_seconds'], 60)
            minutes = {point['at'] // 60 for point in points}
            means = [sum(point['stats']['cpu'] for point in points if point['at'] // 60 == minute) /
                     sum(point['at'] // 60 == minute for point in points) for minute in sorted(minutes)]
            self.assertEqual([entry['cpu_percent'] for entry in rollup['items']], means)
        write_snapshot(self.store, row, None, [(stamp - 172800, {'cpu': 16})], 'timeout')
        expire_history(self.store)
        with self.store._repository(index=False) as (repo, _):
            retained = ResourceAPI.machine_series(repo.cursor, row['machine_id'], '7d')['items']
            self.assertEqual(retained[0]['cpu_percent'], 16)
            repo.cursor.execute("SELECT COUNT(*) AS count FROM MACHINE_SAMPLE WHERE machine_id=%s AND source_code='pool_2s'",
                                (row['machine_id'],))
            self.assertEqual(repo.cursor.fetchone()['count'], 3)
        mid = str(row['machine_id'])
        pool.thread = Mock()
        view = pool.settings_view()
        heartbeat = next(item for item in view['items'] if item['id'] == mid)
        self.assertEqual((heartbeat['state'], heartbeat['reason']), ('disconnected', '连接或采集超时'))
        self.assertIsNotNone(heartbeat['attempted_at'])
        self.assertIsNotNone(heartbeat['sampled_at'])
        initial = view['settings']['revision']
        self.assertIsNotNone(pool.save_settings('selected', [], initial))
        self.assertIsNone(pool.save_settings('selected', [mid], initial))
        self.assertEqual(pool.read([('A', 'manager')], durable=True), {})
        with patch.object(pool, '_fetch_samples') as collect, ThreadPoolExecutor(1) as live, ThreadPoolExecutor(1) as details:
            pool.sync(live, details)
        collect.assert_not_called()
        self.assertIsNotNone(pool.save_settings('selected', [mid], initial + 1))
        with self.assertRaisesRegex(ValueError, '页面刷新间隔'):
            pool.save_settings('selected', [mid], initial + 2, refresh_interval=0)
        with self.assertRaisesRegex(ValueError, '归档间隔'):
            pool.save_settings('selected', [mid], initial + 2, archive_interval=0)
        updated = pool.save_settings('selected', [mid], initial + 2, collection_interval=123, refresh_interval=7,
                                     archive_interval=40, archive_batch=500)
        self.assertEqual(updated['refresh_interval_seconds'], 7)
        self.assertEqual((updated['archive_interval_seconds'], updated['archive_batch_size']), (40, 500))
        self.assertEqual(pool.settings_view()['settings'], updated)
        for owner in ('alice', 'bob'):
            self.store.save_runtime_state('sessions', owner, [])
        with ThreadPoolExecutor(1) as live, ThreadPoolExecutor(1) as details:
            pool.sync(live, details)
        self.assertEqual((pool.interval, pool.fresh_seconds, pool.detail_fresh_seconds), (123, 25, 369))
        heartbeat = next(item for item in pool.settings_view()['items'] if item['id'] == mid)
        self.assertEqual((heartbeat['state'], heartbeat['reason']), ('disconnected', '无有效堡垒机会话'))

    def test_08_archive_retries_keep_one_log_and_roll_up_a_closed_minute(self):
        from datetime import datetime, timedelta, timezone
        from database import machine_pool as db
        row = next(row for row in db.read_inventory(self.store) if row['target_role'] == 'manager')
        clock = datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0) + timedelta(minutes=2)
        minute = int(clock.replace(tzinfo=timezone.utc).timestamp())
        samples = [(minute + 2, {'cpu': 30}), (minute + 4, {'cpu': 99})]
        snapshot = {'attempted_at': minute + 5, 'sampled_at': minute + 4, 'state': 'ok',
                    'stats': {'cpu': 99}, 'error': None}
        records = db.archive_records(row, snapshot, samples, log=True)
        with patch.object(db, 'utc_now', return_value=clock):
            deferred = db.write_archive(self.store, records)
        self.assertEqual(deferred, {(str(row['machine_id']), str(row['region_id']), minute)})
        with self.store._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT COUNT(*) AS count FROM MACHINE_SAMPLE WHERE machine_id=%s AND sampled_at=%s '
                                'AND source_code=%s', (row['machine_id'], clock, db.ROLLUP_SOURCE))
            self.assertEqual(repo.cursor.fetchone()['count'], 0)
        with patch.object(db, 'utc_now', return_value=clock + timedelta(minutes=1)):
            self.assertFalse(db.write_archive(self.store, records, deferred))
        with self.store._repository(index=False) as (repo, _):
            repo.cursor.execute('SELECT source_code,cpu_percent FROM MACHINE_SAMPLE '
                                'WHERE machine_id=%s AND sampled_at=%s',
                                (row['machine_id'], clock))
            self.assertEqual({entry['source_code']: entry['cpu_percent'] for entry in repo.cursor.fetchall()},
                             {db.ROLLUP_SOURCE: 64.5, db.ROLLUP_PEAK_SOURCE: 99, db.ROLLUP_LOW_SOURCE: 30})
            from backend.http_api import ResourceAPI
            with patch('backend.http_api.utc_now', return_value=clock + timedelta(minutes=1)):
                for window in ('1h', '6h'):
                    items = ResourceAPI.machine_series(repo.cursor, row['machine_id'], window)['items']
                    self.assertEqual(items[-1]['cpu_percent'], 64.5)
                    self.assertEqual(items[-1]['cpu_percent_max'], 99)
                    self.assertEqual(items[-1]['cpu_percent_min'], 30)
        self.assertEqual(sum(log['attempted_at'] == minute + 5 for log in db.read_logs(self.store, row['machine_id'])), 1)
