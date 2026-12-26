"""User resource ownership, private keys and independent deployment queues."""
from copy import deepcopy
from pathlib import Path
import json
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import main
import web_server
from main import AppAPI
from storage import merge_user_prefs_into_cfg
from task_runtime import RegionSerialQueue


def config():
    return {
        'global': {},
        'users': [
            {'id': 'alice', 'enabled': True, 'role_id': 'ops', 'group_ids': ['team-a']},
            {'id': 'bob', 'enabled': True, 'role_id': 'ops', 'group_ids': ['team-b']},
            {'id': 'carol', 'enabled': True, 'role_id': 'ops', 'group_ids': ['team-b']},
        ],
        'roles': [{'id': 'ops', 'perms': ['config', 'deploy']}],
        'regions': {},
    }


class MemoryConfig:
    def __init__(self, cfg):
        self.config = deepcopy(cfg)
        self.prefs = {}

    def load(self): return deepcopy(self.config)
    def save(self, cfg):
        self.config = deepcopy(cfg)
        return True
    def load_user_prefs(self, uid): return deepcopy(self.prefs.get(uid, {}))
    def save_user_prefs(self, uid, prefs):
        self.prefs[uid] = deepcopy(prefs)
        return {'ok': True}
    def path(self): return 'memory'


class UserResourceTests(unittest.TestCase):
    def test_new_region_and_machine_are_owned_and_secrets_are_personal(self):
        store = MemoryConfig(config())
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        api._config_update_lock = threading.RLock()
        api._L = Mock()
        api.scheduler_reload = Mock()
        incoming = store.load()
        incoming['regions']['AP'] = {
            'owner_user_id': 'bob', 'key_file': '/not/shared', 'ssh_user': 'other',
            'machines': [{'role': 'worker', 'owner_user_id': 'bob',
                          'user': 'login', 'password': 'secret', 'key_file': '/not/shared'}],
        }
        incoming['machine_creds'] = {'AP:worker': {'user': 'login', 'password': 'secret'}}
        incoming['region_creds'] = {'AP': {'key_file': 'bin/conf/users/alice/keys/id_rsa'}}
        with patch('main.app_storage', return_value=None), patch('main.configure_from_cfg'):
            result = api.save_config(incoming, 'alice')
        self.assertTrue(result['ok'])
        region = store.config['regions']['AP']
        machine = region['machines'][0]
        self.assertEqual((region['owner_user_id'], region['visibility']), ('alice', 'private'))
        self.assertEqual((machine['owner_user_id'], machine['visibility']), ('alice', 'private'))
        for field in ('key_file', 'ssh_user'):
            self.assertNotIn(field, region)
        for field in ('user', 'password', 'key_file'):
            self.assertNotIn(field, machine)
        self.assertEqual(store.prefs['alice']['machine_creds']['AP:worker']['password'], 'secret')
        self.assertEqual(store.prefs['alice']['region_creds']['AP']['key_file'],
                         'bin/conf/users/alice/keys/id_rsa')
        self.assertNotIn('machine_creds', store.config)

    def test_shared_region_does_not_expose_or_allow_deleting_foreign_machines(self):
        cfg = config()
        cfg['regions']['AP'] = {
            'owner_user_id': 'alice', 'visibility': 'public',
            'machines': [{'role': 'alice-m', 'owner_user_id': 'alice', 'visibility': 'private'}],
        }
        incoming = deepcopy(cfg['regions'])
        incoming['AP']['machines'].append({'role': 'bob-m', 'owner_user_id': 'alice'})
        cfg['regions'] = AppAPI._merge_user_scoped_regions(cfg, 'bob', incoming, {'create', 'update', 'delete'})
        added = cfg['regions']['AP']['machines'][1]
        self.assertEqual((added['owner_user_id'], added['visibility']), ('bob', 'private'))
        self.assertTrue(AppAPI._bastion_can_access_machine(cfg, 'bob', 'AP', 'bob-m'))
        self.assertFalse(AppAPI._bastion_can_access_machine(cfg, 'alice', 'AP', 'bob-m'))
        self.assertFalse(AppAPI._bastion_can_access_machine(cfg, 'carol', 'AP', 'bob-m'))
        collision = deepcopy(cfg['regions'])
        collision['AP']['machines'][1] = {'role': 'bob-m', 'owner_user_id': 'alice'}
        with self.assertRaisesRegex(ValueError, '机器角色已存在'):
            AppAPI._merge_user_scoped_regions(cfg, 'alice', collision, {'create', 'update'})
        added.update(visibility='group', visibility_group_ids=['team-b'])
        self.assertTrue(AppAPI._bastion_can_access_machine(cfg, 'carol', 'AP', 'bob-m'))
        # Omission from Alice's filtered page must not remove Bob's machine.
        alice_view = deepcopy(cfg['regions'])
        alice_view['AP']['machines'] = [alice_view['AP']['machines'][0]]
        merged = AppAPI._merge_user_scoped_regions(cfg, 'alice', alice_view, {'delete'})
        self.assertEqual([m['role'] for m in merged['AP']['machines']], ['alice-m', 'bob-m'])
        with self.assertRaisesRegex(ValueError, '其他用户'):
            AppAPI._merge_user_scoped_regions(cfg, 'alice', {}, {'delete'})

    def test_hidden_region_collision_fails_before_personal_prefs_are_saved(self):
        cfg = config()
        cfg['regions']['AP'] = {'owner_user_id': 'alice', 'visibility': 'private',
                                'machines': [{'role': 'm', 'owner_user_id': 'alice'}]}
        store = MemoryConfig(cfg)
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        api._config_update_lock = threading.RLock()
        api._L = Mock()
        payload = {'regions': {'AP': {'machines': []}}, 'region_creds': {'AP': {'ssh_user': 'bob'}}}
        with self.assertRaisesRegex(ValueError, '已存在或无权访问'):
            api.save_config(payload, 'bob')
        self.assertNotIn('bob', store.prefs)

    def test_region_credentials_overlay_does_not_mutate_shared_or_other_user_config(self):
        base = {'regions': {'AP': {'type': 'ssh', 'key_file': 'bin/conf/keys/legacy', 'machines': []}}}
        alice = merge_user_prefs_into_cfg(base, {'region_creds': {'AP': {'key_file': 'alice-key'}}})
        bob = merge_user_prefs_into_cfg(base, {'region_creds': {'AP': {'key_file': 'bob-key'}}})
        self.assertEqual(alice['regions']['AP']['key_file'], 'alice-key')
        self.assertEqual(bob['regions']['AP']['key_file'], 'bob-key')
        self.assertEqual(base['regions']['AP']['key_file'], 'bin/conf/keys/legacy')

    def test_bastion_connection_uses_shared_defaults_with_separate_owned_sessions(self):
        cfg = config()
        cfg['regions']['AP'] = {'type': 'bastion', 'visibility': 'public',
                                'key_file': 'shared-key', 'ssh_user': 'shared-user',
                                'bastion_host': 'bastion.invalid',
                                'machines': [{'role': 'worker', 'ip': '10.0.0.2', 'visibility': 'public'}]}
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = MemoryConfig(cfg)
        api._cfg_user_reload_lock = threading.RLock()
        api._ssh_mgr = Mock()
        api._ssh_mgr.connect.return_value = {'ok': True}
        api._sess_cache = Mock()
        api._sess_cache.load.side_effect = lambda _, uid: [
            {'id': uid, 'session_ocid': uid, 'region': 'AP', 'role': 'worker',
             'owner_user_id': uid, 'expire_time': '2099-01-01T12:00:00Z'}]
        api._is_shared_bastion_key = Mock(return_value=True)
        api._L = Mock()
        for uid in ('alice', 'bob'):
            api._cfg_mgr.prefs[uid] = {'region_creds': {'AP': {'key_file': uid, 'ssh_user': uid}},
                                     'machine_creds': {'AP:worker': {'user': uid}}}
        with patch('main._mysql_state_store', return_value=True):
            for uid in ('alice', 'bob'):
                result = api.ssh_connect(uid, 'AP', 'worker', uid, 'untrusted.invalid', uid, {'user': uid})
                self.assertTrue(result['ok'])
                self.assertEqual(api._ssh_mgr.connect.call_args.args[4:6], ('shared-user', 'shared-key'))
                self.assertEqual(api._ssh_mgr.connect.call_args.kwargs['session_id'], uid)
                self.assertEqual(api._ssh_mgr.connect.call_args.kwargs['bastion_host'], 'bastion.invalid')
            other_session = api.ssh_connect('bob', 'AP', 'worker', 'alice', user_id='bob')
            self.assertFalse(other_session['ok'])
            self.assertEqual(api._ssh_mgr.connect.call_count, 2)

    def test_private_key_paths_and_admin_cannot_select_other_users_preferences(self):
        api = AppAPI.__new__(AppAPI)
        args, uid = web_server._web_bind_user(api.get_config, ('bob',), 'alice', True)
        self.assertEqual((args, uid), (('alice',), 'alice'))
        args, uid = web_server._web_bind_user(api.save_user_prefs, ('bob', {}), 'alice', True)
        self.assertEqual((args, uid), (('alice', {}), 'alice'))
        args, uid = web_server._web_bind_user(api.ssh_list_dir_direct, ('builder', '/', 'bob'), 'alice', True)
        self.assertEqual((args, uid), (('builder', '/', 'alice'), 'alice'))
        args, uid = web_server._web_bind_user(api.deploy,
            ('AP', {}, [], '', '', None, 'full', None, 0, {}, 'bob'), 'alice', True)
        self.assertEqual((args[-1], uid), ('alice', 'alice'))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            conf, shared = root / 'bin/conf', root / 'bin/conf/keys'
            alice = conf / 'users/alice/keys/id_rsa'
            bob = conf / 'users/bob/keys/id_rsa'
            for key in (alice, bob):
                key.parent.mkdir(parents=True, exist_ok=True)
                key.write_text('private', encoding='utf-8')
            shared.mkdir(parents=True, exist_ok=True)
            with patch.object(main, 'BASE_DIR', str(root)), patch.object(main, 'CONF_DIR', str(conf)), \
                 patch.object(main, 'KEYS_DIR', str(shared)), patch.object(web_server, 'BASE_DIR', str(root)):
                own = {'machine_creds': {'AP:m': {'key_file': 'bin/conf/users/alice/keys/id_rsa'}}}
                web_server._web_validate_user_key_paths('save_user_prefs', api.save_user_prefs,
                                                        ('alice', own), 'alice')
                other = {'machine_creds': {'AP:m': {'key_file': 'bin/conf/users/bob/keys/id_rsa'}}}
                with self.assertRaises(PermissionError):
                    web_server._web_validate_user_key_paths('save_user_prefs', api.save_user_prefs,
                                                            ('alice', other), 'alice')
                machine_auth = json.dumps({'m': {'key_file': str(bob)}})
                with self.assertRaises(PermissionError):
                    web_server._web_validate_user_key_paths('deploy', api.deploy,
                        ('AP', {}, [], '', '', None, 'full', None, 0, machine_auth, 'alice'), 'alice')

    def test_stage_files_and_legacy_user_folder_names_cannot_cross_accounts(self):
        self.assertTrue(web_server._web_private_namespace_unique(config(), 'alice'))
        collision = {'users': [{'id': 'a/b'}, {'id': 'a_b'}]}
        self.assertFalse(web_server._web_private_namespace_unique(collision, 'a/b'))
        self.assertFalse(web_server._web_private_namespace_unique({'users': [{'id': '..'}]}, '..'))
        with tempfile.TemporaryDirectory() as directory, patch('tempfile.gettempdir', return_value=directory):
            own = Path(web_server._web_user_stage_root('alice')) / 'run' / 'package.tar.gz'
            other = Path(web_server._web_user_stage_root('bob')) / 'run' / 'package.tar.gz'
            for item in (own, other):
                item.parent.mkdir(parents=True, exist_ok=True)
                item.write_bytes(b'package')
            web_server._web_validate_staged_upload('minio_upload', ['bucket', [{'local': str(own)}]], 'alice')
            web_server._web_validate_staged_upload('ssh_put_file', ['AP', 'manager', str(own)], 'alice')
            with self.assertRaises(PermissionError):
                web_server._web_validate_staged_upload('ssh_put_file', ['AP', 'manager', str(other)], 'alice')

    def test_config_snapshot_resolves_the_original_users_resources(self):
        api = AppAPI.__new__(AppAPI)
        snapshot = config()
        snapshot['global']['active_user_id'] = 'alice'
        snapshot['regions']['AP'] = {'owner_user_id': 'alice', 'visibility': 'private',
                                     'machines': [{'role': 'm', 'owner_user_id': 'alice'}]}
        api._reload_cfg_with_prefs = Mock(side_effect=AssertionError('must use supplied snapshot'))
        region, machine, error = api._resolve_region_machine('AP', 'm', cfg=snapshot)
        self.assertFalse(error)
        self.assertEqual(machine['owner_user_id'], 'alice')
        self.assertEqual(region['owner_user_id'], 'alice')

    def test_certificate_detection_uses_request_users_direct_ssh_credentials(self):
        cfg = config()
        cfg['global']['active_user_id'] = 'bob'
        cfg['regions']['CN'] = {'type': 'ssh', 'owner_user_id': 'alice', 'visibility': 'private',
                                'machines': [{'id': '123', 'role': 'cert', 'ip': '192.0.2.5', 'port': 2222}]}
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = MemoryConfig(cfg)
        cert_config = {'ssl_cert': {'mother': {'region': 'CN', 'machine_id': 'CN:cert', 'sudo': False}}}
        api._cfg_mgr.prefs = {
            'alice': {'ops_monitor': cert_config, 'machine_creds': {'CN:cert': {
                'user': 'cert-user', 'password': 'test-password', 'auth_mode': 'password'}}},
            'bob': {'ops_monitor': cert_config},
        }
        api._reload_cfg_with_prefs = Mock(side_effect=AssertionError('request snapshot was lost'))
        api._resolve_machine_bastion = Mock(side_effect=AssertionError('direct SSH requires no session'))
        api._ssh_mgr = Mock(wraps=main.SSHManager)
        paramiko = Mock()
        client = paramiko.SSHClient.return_value
        channel = Mock(exit_status_ready=Mock(return_value=True), recv_ready=Mock(return_value=False),
                       recv_stderr_ready=Mock(return_value=False), recv_exit_status=Mock(return_value=0))
        client.exec_command.return_value = None, Mock(channel=channel), Mock(read=Mock(return_value=b''))

        with patch.object(main, 'HAS_PARAMIKO', True), patch.object(main, 'paramiko', paramiko, create=True):
            result = api.ssl_cert_mother_exec('docker ps', user_id='alice')
            denied = api.ssl_cert_mother_exec('docker ps', user_id='bob')
            api._cfg_mgr.prefs['alice'].pop('machine_creds')
            missing = api.ssl_cert_mother_exec('docker ps', user_id='alice')

        self.assertTrue(result['ok'], result)
        client.connect.assert_called_once()
        self.assertEqual(client.connect.call_args.kwargs['username'], 'cert-user')
        self.assertEqual(client.connect.call_args.kwargs['password'], 'test-password')
        self.assertEqual(client.connect.call_args.kwargs['port'], 2222)
        self.assertNotIn('sock', client.connect.call_args.kwargs)
        self.assertIn('无权访问机器 CN/cert', denied['error'])
        self.assertTrue(missing['need_reauth'])
        api._resolve_machine_bastion.assert_not_called()
        _, uid = web_server._web_bind_user(api.ssl_cert_mother_exec, ('docker ps', 30, {}, 'bob'), 'alice', True)
        self.assertEqual(uid, 'alice')


class RegionQueueTests(unittest.TestCase):
    def test_regions_run_independently_and_same_region_is_fifo(self):
        queue = RegionSerialQueue()
        first_started, release_first, second_started, other_started = (threading.Event() for _ in range(4))
        done = threading.Event()
        order = []
        def first():
            order.append('AP1-start')
            first_started.set()
            release_first.wait(3)
            order.append('AP1-end')
        def second():
            order.append('AP2')
            second_started.set()
            done.set()
        self.assertFalse(queue.submit('AP', 'one', first, lambda: None))
        self.assertTrue(first_started.wait(1))
        self.assertTrue(queue.submit('AP', 'two', second, lambda: None))
        self.assertFalse(queue.submit('EU', 'three', other_started.set, lambda: None))
        self.assertTrue(other_started.wait(1), 'EU must not wait for AP')
        self.assertFalse(second_started.is_set(), 'AP2 must wait for AP1')
        release_first.set()
        self.assertTrue(done.wait(2))
        self.assertEqual(order, ['AP1-start', 'AP1-end', 'AP2'])

    def test_queued_cancellation_does_not_stop_later_jobs(self):
        queue = RegionSerialQueue()
        started, release, cancelled, later = (threading.Event() for _ in range(4))
        queue.submit('AP', 'one', lambda: (started.set(), release.wait(3)), lambda: None)
        self.assertTrue(started.wait(1))
        queue.submit('AP', 'two', lambda: self.fail('cancelled job ran'), cancelled.set)
        queue.submit('AP', 'three', later.set, lambda: None)
        self.assertTrue(queue.cancel('two'))
        self.assertTrue(cancelled.is_set())
        release.set()
        self.assertTrue(later.wait(2))

    def test_history_writes_are_not_lost_when_regions_finish_concurrently(self):
        class Store:
            def __init__(self): self.state = {}
            def load_runtime_state(self, kind, uid): return deepcopy(self.state.get((kind, uid), []))
            def save_runtime_state(self, kind, uid, rows): self.state[(kind, uid)] = deepcopy(rows)
        store = Store()
        history = main.DeployHistoryManager()
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(main, '_mysql_state_store', return_value=store), \
             patch.object(main, 'ensure_cache_dir', return_value=directory):
            threads = [threading.Thread(target=history.start,
                       args=({}, {'id': str(i), 'status': 'running'}, 'alice')) for i in range(30)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(3)
            self.assertEqual(len(history.load({}, 'alice')), 30)
            threads = [threading.Thread(target=history.finish,
                       args=({}, str(i), 'ok', '', 'alice')) for i in range(30)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(3)
            self.assertEqual(sum(row['status'] == 'ok' for row in history.load({}, 'alice')), 30)

    def test_history_keeps_one_config_compare_per_file(self):
        class Store:
            def __init__(self): self.state = {}
            def load_runtime_state(self, kind, uid): return deepcopy(self.state.get((kind, uid), []))
            def save_runtime_state(self, kind, uid, rows): self.state[(kind, uid)] = deepcopy(rows)
        store = Store()
        history = main.DeployHistoryManager()
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(main, '_mysql_state_store', return_value=store), \
             patch.object(main, 'ensure_cache_dir', return_value=directory):
            history.start({}, {'id': 'dep_1', 'status': 'running'}, 'alice')
            history.remember_config_compare({}, 'dep_1', {
                'kind': 'swarm', 'svc': 'cloud-app', 'ver': '1', 'path': 'swarm.yml',
                'state': '待确认', 'before': 'a', 'after': 'b',
            }, 'alice')
            history.remember_config_compare({}, 'dep_1', {
                'kind': 'swarm', 'svc': 'cloud-app', 'ver': '1', 'path': 'swarm.yml',
                'state': '已生成', 'before': 'image: old', 'after': 'image: new',
            }, 'alice')
            history.remember_config_compare({}, 'dep_1', {
                'kind': 'swarm', 'svc': 'cloud-app', 'ver': '1', 'path': 'swarm.yml',
                'state': '已确认', 'before': 'image: old', 'after': 'image: confirmed',
            }, 'alice')
            rows = history.load({}, 'alice')[0]['config_compares']
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['state'], '已确认')
            self.assertEqual(rows[0]['after'], 'image: confirmed')


if __name__ == '__main__':
    unittest.main()
