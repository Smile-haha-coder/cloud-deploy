"""Regression tests use memory stores and fake OCI; never contact configured servers."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
import json
import io
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main
from app_scheduler import AppScheduler, alert_notice_style
from bastion_sessions import discover_sessions, session_record, _owned_audit_ids
from task_runtime import apply_monitor_results, preserve_monitor_runtime
from main import AppAPI, BastionManager, SessionCacheManager, SSHManager, build_dingtalk_robot_payload
from storage import LocalJsonStorage, USER_PREF_KEYS, USER_PROFILE_KEYS
import web_server


class MemoryConfig:
    def __init__(self):
        self.config = {'users': [{'id': 'alice', 'enabled': True, 'role_id': 'ops'}, {'id': 'disabled', 'enabled': False}],
                       'roles': [{'id': 'ops', 'perms': []}], 'global': {}}
        self.prefs = {'alice': {'ops_monitor': {
            'alerts_enabled': True,
            'oracle_balance': {'enabled': True, 'auto': {'enabled': True, 'interval_min': 60}, 'history': []},
            'ssl': {'enabled': False, 'auto': {'enabled': False}, 'domains': []},
        }}}
    def load(self, *, with_monitor_history=True): return deepcopy(self.config)
    def save(self, data): self.config = deepcopy(data)
    def load_user_prefs(self, uid): return deepcopy(self.prefs.get(uid, {}))
    def save_user_prefs(self, uid, data): self.prefs[uid] = deepcopy(data)


class ConfigBackupStorageTests(unittest.TestCase):
    def test_backup_collects_account_and_unassigned_mysql_documents(self):
        manager = MemoryConfig()
        manager.config['users'][0]['password'] = 'account-password'
        store = NS(
            list_user_profile_ids=lambda: ['alice', 'unassigned'],
            list_user_preference_ids=lambda: ['alice', 'unassigned'],
            load_user_profile=lambda uid: {'password': 'unassigned-password'} if uid == 'unassigned' else {},
            load_user_prefs=lambda uid: {'theme': uid},
        )
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = manager
        with patch.object(main, 'app_storage', return_value=store):
            payload = api._build_config_backup_payload()
        self.assertNotIn('password', payload['config']['users'][0])
        self.assertEqual(payload['user_profiles']['alice']['password'], 'account-password')
        self.assertEqual(payload['user_profiles']['unassigned']['password'], 'unassigned-password')
        self.assertEqual(payload['user_prefs']['alice']['theme'], 'alice')
        self.assertEqual(payload['user_prefs']['unassigned']['theme'], 'unassigned')

    def test_backup_fails_when_preferences_cannot_be_read(self):
        manager = MemoryConfig()
        store = NS(list_user_preference_ids=lambda: ['alice'],
                   load_user_prefs=Mock(side_effect=RuntimeError('database unavailable')))
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = manager
        with patch.object(main, 'app_storage', return_value=store):
            with self.assertRaisesRegex(RuntimeError, 'database unavailable'):
                api._build_config_backup_payload()

    def test_local_backup_ignores_files_in_user_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            conf = Path(temp) / 'conf'
            conf.mkdir()
            store = LocalJsonStorage(temp, str(conf), str(conf / 'config.json'))
            store.save_user_prefs('alice', {'theme': 'dark'})
            (Path(store.users_dir) / 'notes.txt').write_text('not a user', encoding='utf-8')
            api = AppAPI.__new__(AppAPI)
            api._cfg_mgr = MemoryConfig()
            with patch.object(main, 'app_storage', return_value=store):
                payload = api._build_config_backup_payload()
            self.assertEqual(payload['user_prefs']['alice']['theme'], 'dark')
            self.assertNotIn('notes.txt', payload['user_prefs'])


class WebStaticResponseTests(unittest.TestCase):
    def test_personalized_page_is_not_cached_and_frontend_assets_revalidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixtures = {
                'index.html': '<html><head></head><body></body></html>',
                'lib/login/login.css': '.auth-gate { background: #F8F2E8; }',
                'workspace_ui.js': 'window.fixture = true;',
            }
            for relative, content in fixtures.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding='utf-8')
            with patch.object(web_server, 'FRONTEND_DIR', directory):
                for route in ('/', '/index.html', '/lib/login/login.css?v=2', '/workspace_ui.js'):
                    with self.subTest(route=route):
                        handler = web_server.Handler.__new__(web_server.Handler)
                        handler.path = route
                        handler.headers = {}
                        handler.wfile = io.BytesIO()
                        status, headers = [], {}
                        handler.send_response = status.append
                        handler.send_header = lambda key, value: headers.__setitem__(key, value)
                        handler.end_headers = Mock()
                        handler._cors = Mock()
                        handler._handle_get()
                        self.assertEqual(status, [200])
                        expected = 'private, no-store' if route in ('/', '/index.html') else 'no-cache'
                        self.assertEqual(headers.get('Cache-Control'), expected)
                        self.assertEqual(int(headers['Content-Length']), len(handler.wfile.getvalue()))


class SharedResourceHistoryTests(unittest.TestCase):
    def test_node_results_require_permission_for_every_referenced_machine(self):
        cfg = {'users': [{'id': 'viewer', 'role_id': 'ops'}],
               'roles': [{'id': 'ops', 'perms': ['monitoralerts', 'deploy']}],
               'regions': {'AP': {'machines': [
                   {'role': 'visible', 'visibility': 'public'},
                   {'role': 'restricted', 'visibility': 'private', 'owner_user_id': 'owner'},
               ]}}}
        allowed = {'machine_id': 'AP:visible', 'group': 'private group', 'event': 'visible'}
        hidden = {'machine_id': 'AP:restricted', 'event': 'unavailable'}
        combined = {'machine_id': 'group', 'machine_ids': ['AP:visible', 'AP:restricted'],
                    'event': 'combined'}
        check = {'at': 'now', 'hits': [allowed, hidden, combined],
                 'errors': [hidden], 'targets': 9}
        node = {'history': [check], 'last_result': check, 'runtime_state': {'secret': 1},
                'groups': [{'id': 'a', 'name': 'private group',
                            'machine_ids': ['AP:visible', 'AP:restricted']}]}
        view = AppAPI._shared_node_view(cfg, 'viewer', node)
        self.assertTrue(view['shared_read_only'])
        self.assertEqual(view['history'][0]['hits'], [{**allowed, 'group': ''}])
        self.assertFalse(view['history'][0]['errors'])
        self.assertNotIn('runtime_state', view)
        self.assertFalse(AppAPI._can_view_deployment(cfg, 'viewer', {'region': 'AP'}))
        cfg['regions']['AP']['machines'][1]['visibility'] = 'public'
        self.assertTrue(AppAPI._can_view_deployment(cfg, 'viewer', {'region': 'AP'}))


class NodeBoardPreferenceTests(unittest.TestCase):
    def test_nodeboard_preferences_merge_into_account_without_credentials_or_metrics(self):
        store = MemoryConfig()
        store.prefs['alice']['theme'] = {'preset': 'cloud'}
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        api._config_update_lock = threading.RLock()
        result = api.save_nodeboard_prefs('alice', json.dumps({
            'selected': ['m:AP:manager', 'm:AP:manager', 'h:jump', 'invalid'],
            'interval': 1000, 'view': 'severity', 'region': 'AP\n',
            'stats': {'cpu': 99}, 'ssh_password': 'must-not-persist',
        }))
        self.assertTrue(result['ok'])
        saved = store.prefs['alice']['nodeboard']
        self.assertEqual(saved['selected'], ['m:AP:manager', 'h:jump'])
        self.assertEqual(saved['interval'], 1000)
        self.assertEqual(saved['view'], 'severity')
        self.assertEqual(saved['region'], 'AP')
        self.assertGreater(saved['updated_at'], 0)
        self.assertNotIn('stats', saved)
        self.assertNotIn('ssh_password', saved)
        self.assertEqual(store.prefs['alice']['theme'], {'preset': 'cloud'})
        self.assertEqual(api.get_nodeboard_prefs('alice')['prefs'], saved)
        self.assertIn('nodeboard', USER_PREF_KEYS)


class MilestoneCurrentViewTests(unittest.TestCase):
    def setUp(self):
        self.api = AppAPI.__new__(AppAPI)
        self.api._cfg = {}
        self.api._cfg_mgr = MemoryConfig()
        self.api._milestones = Mock()
        self.api._milestones.local_root.return_value = 'cache'
        self.api._milestone_catalog = lambda *_args, **_kwargs: [
            {'region': 'AP', 'region_name': '亚太', 'svc': 'cloud-app', 'ver': '1.0', 'end': '2026-11-01', 'deploy_id': '1', 'kind': 'deploy', 'changes': []},
            {'region': 'AP', 'region_name': '亚太', 'svc': 'cloud-app', 'ver': '2.0', 'end': '2026-11-02', 'deploy_id': '2', 'kind': 'deploy', 'changes': [{'id': 'ap-local', 'kind': 'other', 'title': 'AP 独立配置'}]},
            {'region': 'EU', 'region_name': '欧洲', 'svc': 'cloud-app', 'ver': '1.0', 'end': '2026-11-01', 'deploy_id': '2a', 'kind': 'deploy', 'changes': []},
            {'region': 'EU', 'region_name': '欧洲', 'svc': 'cloud-app', 'ver': '2.0', 'end': '2026-11-02', 'deploy_id': '3', 'kind': 'deploy', 'changes': []},
            {'region': 'NA', 'region_name': '北美', 'svc': 'cloud-app', 'ver': '1.0', 'end': '2026-11-01', 'deploy_id': '4', 'kind': 'deploy', 'changes': []},
            {'region': main.MILESTONE_COMMON_REGION, 'region_name': '所有大区通用', 'svc': 'cloud-app', 'ver': '2.0', 'end': '', 'deploy_id': '', 'kind': 'deploy', 'changes': [{'id': 'common', 'kind': 'other', 'title': '通用配置'}]},
        ]

    def test_overview_has_only_latest_release_and_each_regions_current_version(self):
        result = self.api.list_milestone_overview()
        self.assertTrue(result['ok'])
        self.assertEqual(len(result['services']), 1)
        service = result['services'][0]
        self.assertEqual(service['version_count'], 1)
        self.assertTrue(service['available_all_regions'])
        self.assertEqual(service['versions'][0]['ver'], '2.0')
        self.assertEqual({r['region']: r['ver'] for r in service['versions'][0]['regions']}, {
            'AP': '2.0', 'EU': '2.0', 'NA': '1.0',
        })

    def test_detail_includes_historical_regional_rows_and_specific_changes_override_common(self):
        result = self.api.get_service_milestone_tree('cloud-app')
        self.assertTrue(result['ok'])
        self.assertEqual(result['latest_ver'], '2.0')
        self.assertEqual({v['ver'] for v in result['versions']}, {'1.0', '2.0'})
        old_version = next(v for v in result['versions'] if v['ver'] == '1.0')
        self.assertEqual({r['region']: r['current'] for r in old_version['regions']}, {
            'AP': False, 'EU': False, 'NA': True,
        })
        version = next(v for v in result['versions'] if v['ver'] == '2.0')
        self.assertEqual([c['id'] for c in version['common_changes']], ['common'])
        regions = {r['region']: r for r in version['regions']}
        self.assertTrue(regions['AP']['current']);self.assertTrue(regions['EU']['current'])
        self.assertEqual(regions['AP']['change_source'], 'region')
        self.assertEqual([c['id'] for c in regions['AP']['effective_changes']], ['ap-local'])
        self.assertEqual(regions['EU']['change_source'], 'common')
        self.assertEqual([c['id'] for c in regions['EU']['effective_changes']], ['common'])

    def test_rollback_uses_region_specific_changes_instead_of_common_changes(self):
        result = self.api.milestone_rollback_hints('AP', 'cloud-app', '1.0')
        self.assertTrue(result['ok'])
        self.assertEqual([c['id'] for c in result['changes_after']], ['ap-local'])

    def test_rollback_uses_common_changes_when_region_has_no_override(self):
        result = self.api.milestone_rollback_hints('EU', 'cloud-app', '1.0')
        self.assertTrue(result['ok'])
        self.assertEqual([c['id'] for c in result['changes_after']], ['common'])


class TerminalMinioTransferConfigTests(unittest.TestCase):
    def test_shared_minio_resolution_uses_config_id_or_default_not_machine_area(self):
        cfg = {
            'upload': {
                'default_minio_code': 'shared-prod',
                'minio_configs': {
                    'shared-prod': {'endpoint': 'https://shared.example:9000', 'bucket': 'release'},
                    'archive': {'endpoint': 'https://archive.example:9000', 'bucket': 'archive'},
                },
            },
            'regions': {
                'AP': {'minio': {'endpoint': 'https://old-ap.example:9000'}},
            },
        }
        self.assertEqual(main._get_minio_cfg(cfg, 'shared-prod')['endpoint'], 'https://shared.example:9000')
        self.assertEqual(main._get_minio_cfg(cfg, '')['bucket'], 'release')

    def test_terminal_transfer_prefers_global_terminal_storage_over_machine_region(self):
        store = MemoryConfig()
        store.config = {
            'global': {'active_user_id': 'alice'},
            'upload': {
                'default_minio_code': 'shared-prod',
                'minio_configs': {
                    'shared-prod': {
                        'endpoint': 'https://shared.example:9000',
                        'bucket': 'common',
                    },
                    'archive': {
                        'endpoint': 'https://archive.example:9000',
                        'bucket': 'cold-storage',
                    },
                },
            },
            'regions': {'AP': {'minio': {'endpoint': 'https://old-ap.example:9000'}}},
            'terminal': {'xfer_minio_code': 'shared-prod'},
        }
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store

        code, minio = api._term_xfer_minio_ctx({'region': 'AP', 'minio_code': 'archive'})

        self.assertEqual(code, 'archive')
        self.assertEqual(minio['endpoint'], 'https://archive.example:9000')

    def test_transfer_context_merges_terminal_bucket_from_active_user_preferences(self):
        store = MemoryConfig()
        store.config = {
            'global': {'active_user_id': 'alice'},
            'upload': {'regions': {'HK': {'endpoint': 'https://minio.example:9001'}}},
        }
        store.prefs['alice'] = {'terminal': {
            'xfer_minio_code': 'HK', 'xfer_minio_bucket': 'test',
        }}
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store

        region, minio = api._term_xfer_minio_ctx({'region': 'HK'})

        self.assertEqual(region, 'HK')
        self.assertEqual(main._term_xfer_bucket(api._cfg, region, minio), 'test')

    def test_transfer_snapshot_bucket_is_used_only_for_its_region(self):
        cfg = {'terminal': {'xfer_minio_code': 'HK', 'xfer_minio_bucket': 'configured'}}
        self.assertEqual(main._term_xfer_bucket(cfg, 'HK', {}, {'region': 'HK', 'bucket': 'snapshot'}), 'snapshot')
        self.assertEqual(main._term_xfer_bucket(cfg, 'AP', {}, {'region': 'HK', 'bucket': 'snapshot'}), '')

    def test_remote_minio_upload_progress_is_parsed_from_curl_stream(self):
        ssh = SSHManager.__new__(SSHManager)
        progress = []

        def fake_exec(_conn_id, command, **kwargs):
            self.assertIn('--progress-bar', command)
            self.assertTrue(kwargs.get('use_pty'))
            stream_cb = kwargs.get('output_cb')
            for chunk in ('  1.0%', ' 42.5%', ' 100.0%'):
                stream_cb(chunk)
            return {'ok': True}

        ssh.exec_command = fake_exec
        result = ssh.fs_http_put('conn', '/var/log/app.log', 'https://minio.example/presigned',
                                 progress_cb=progress.append)

        self.assertTrue(result['ok'])
        self.assertEqual(progress, [1, 42, 100])

    def test_terminal_upload_uses_minio_relay_before_remote_pull(self):
        store = MemoryConfig()
        store.config = {
            'global': {'active_user_id': 'alice'},
            'upload': {'regions': {'HK': {
                'endpoint': 'https://minio.example:9001',
                'access_key': 'ak', 'secret_key': 'sk',
            }}},
        }
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        api._minio_mgr = Mock()
        api._ssh_mgr = Mock()
        api._minio_mgr.upload.return_value = {
            'ok': True, 'size': 3,
        }
        api._minio_mgr.presign_get.return_value = {
            'ok': True, 'url': 'https://minio.example/presigned-get',
        }
        api._ssh_mgr.fs_http_get.return_value = {
            'ok': True, 'remote_path': '/opt/app.bin',
        }
        with tempfile.NamedTemporaryFile(delete=False) as fh:
            fh.write(b'abc')
            local = fh.name
        try:
            result = api._term_xfer_minio_up(
                {'id': 'xf1', 'region': 'HK', 'bucket': 'relay', 'size': 3},
                'conn', local, '/opt/app.bin', threading.Event(), None,
            )
        finally:
            Path(local).unlink(missing_ok=True)

        self.assertTrue(result['ok'])
        api._minio_mgr.upload.assert_called_once()
        self.assertEqual(api._minio_mgr.upload.call_args.args[0:3], (api._cfg, 'HK', local))
        key = api._minio_mgr.upload.call_args.kwargs['object_key']
        self.assertTrue(key.endswith('/app.bin'))
        api._ssh_mgr.fs_http_get.assert_called_once_with(
            'conn', 'https://minio.example/presigned-get', '/opt/app.bin',
            timeout=180, abort_evt=unittest.mock.ANY, handle_cb=None,
        )
        api._minio_mgr.delete_object.assert_called_once_with(
            api._cfg, 'HK', key, bucket_override='relay',
        )


class SshTransferLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.api = AppAPI.__new__(AppAPI)
        self.api._cfg_mgr = NS(load=lambda: {})
        self.api._cfg = {}
        self.api._log_mgr = NS(write=Mock())
        self.api._term_xfer_lock = threading.Lock()
        self.api._term_xfers = {
            'running': {'id': 'running', 'status': 'run', 'name': 'active.bin'},
            'finished': {'id': 'finished', 'status': 'ok', 'name': 'done.bin'},
        }
        self.api._term_xfer_blobs = {}
        self.api._term_xfer_abort = {
            'running': threading.Event(), 'finished': threading.Event(),
        }
        self.api._term_xfer_handles = {}

    def test_stop_keeps_record_visible_until_worker_finishes(self):
        result = self.api.ssh_fs_xfer_cancel(['running'])
        self.assertEqual(result['cancelled'], 1)
        self.assertTrue(self.api._term_xfer_abort['running'].is_set())
        self.assertEqual(self.api._term_xfers['running']['status'], 'stopping')
        self.assertEqual([x['id'] for x in self.api.ssh_fs_xfer_list()['items']], ['running', 'finished'])
        self.api._term_xfer_finish(self.api._term_xfers['running'], False, '已停止')
        self.assertIn('running', self.api._term_xfers)
        self.assertEqual(self.api._term_xfers['running']['status'], 'stop')

    def test_delete_active_transfer_aborts_then_hides_it_and_removes_finished_rows(self):
        result = self.api.ssh_fs_xfer_delete(['running', 'finished'])
        self.assertEqual(result['removed'], 2)
        self.assertTrue(self.api._term_xfer_abort['running'].is_set())
        self.assertIn('running', self.api._term_xfers)  # worker cleans up after stop
        self.assertTrue(self.api._term_xfers['running']['_hide'])
        self.assertEqual(self.api.ssh_fs_xfer_list()['items'], [])
        self.api._term_xfer_finish(self.api._term_xfers['running'], False, '已停止')
        self.assertNotIn('running', self.api._term_xfers)

    def test_clear_completed_never_removes_running_or_stopping_records(self):
        self.api._term_xfers['running']['status'] = 'stopping'
        result = self.api.ssh_fs_xfer_clear(True)
        self.assertEqual(result['removed'], 1)
        self.assertIn('running', self.api._term_xfers)
        self.assertNotIn('finished', self.api._term_xfers)

    def test_transfer_history_and_download_blobs_are_scoped_to_owner(self):
        self.api._cfg = {}
        self.api._term_xfers = {
            'alice': {'id': 'alice', 'status': 'ok', 'name': 'a.bin', '_user_id': 'alice'},
            'bob': {'id': 'bob', 'status': 'ok', 'name': 'b.bin', '_user_id': 'bob'},
        }
        self.api._term_xfer_blobs = {'bob': 'secret-blob'}
        self.api._term_xfer_abort = {'alice': threading.Event(), 'bob': threading.Event()}
        self.api._term_xfer_handles = {}
        self.assertEqual([x['id'] for x in self.api.ssh_fs_xfer_list('alice')['items']], ['alice'])
        self.assertEqual(self.api.ssh_fs_xfer_delete(['bob'], 'alice')['removed'], 0)
        self.assertEqual(self.api.ssh_fs_xfer_cancel(['bob'], 'alice')['cancelled'], 0)
        self.assertFalse(self.api.ssh_fs_xfer_take_blob('bob', 'alice')['ok'])
        self.assertEqual(self.api._term_xfer_blobs['bob'], 'secret-blob')


class UserProfileStorageTests(unittest.TestCase):
    def test_loading_legacy_config_converts_personal_settings_once_to_active_user(self):
        with tempfile.TemporaryDirectory() as root:
            conf_dir = Path(root) / 'bin' / 'conf'
            conf_dir.mkdir(parents=True)
            config_path = conf_dir / 'config.json'
            legacy = {
                'users': [{'id': 'alice', 'login': 'alice'}, {'id': 'bob', 'login': 'bob'}],
                'roles': [], 'regions': {},
                'global': {'active_user_id': 'alice'},
                'theme': {'preset': 'dark'},
                'terminal': {'font_size': 15},
                'ops_monitor': {'notify': {'accounts': [{'id': 'alice-mail'}]}},
                'upload': {
                    'regions': {'AP': {'endpoint': 'https://minio.example'}},
                    'presets': [{'id': 'personal'}],
                    'download_dir': 'C:/Users/alice/Downloads',
                },
            }
            config_path.write_text(json.dumps(legacy), encoding='utf-8')
            store = LocalJsonStorage(root, str(conf_dir), str(config_path))
            manager = main.ConfigManager()
            with patch('main.app_storage', return_value=store):
                loaded = manager.load()
                self.assertNotIn('theme', loaded)
                self.assertNotIn('terminal', loaded)
                self.assertNotIn('ops_monitor', loaded)
                self.assertNotIn('presets', loaded['upload'])
                self.assertEqual(loaded['upload']['regions']['AP']['endpoint'],
                                 'https://minio.example')
                self.assertEqual(store.load_user_prefs('alice')['theme'], {'preset': 'dark'})
                self.assertEqual(store.load_user_prefs('alice')['upload_preferences']['presets'],
                                 [{'id': 'personal'}])
                self.assertEqual(store.load_user_prefs('bob'), {})
                persisted = store.load_global_config()
                self.assertNotIn('theme', persisted)
                self.assertNotIn('ops_monitor', persisted)
                self.assertNotIn('presets', persisted['upload'])
                self.assertEqual(persisted['global']['active_user_id'], 'alice')
                manager.load()  # repeated startup is idempotent and does not overwrite prefs
                self.assertEqual(store.load_user_prefs('alice')['terminal'], {'font_size': 15})

    def test_ambiguous_legacy_preferences_are_archived_outside_account_directories(self):
        with tempfile.TemporaryDirectory() as root:
            conf_dir = Path(root) / 'conf'
            conf_dir.mkdir()
            config_path = conf_dir / 'config.json'
            config_path.write_text(json.dumps({
                'users': [{'id': 'alice'}, {'id': 'bob'}],
                'global': {'active_user_id': 'removed-user'},
                'theme': {'preset': 'legacy'},
            }), encoding='utf-8')
            store = LocalJsonStorage(root, str(conf_dir), str(config_path))
            with patch('main.app_storage', return_value=store):
                loaded = main.ConfigManager().load()
            self.assertNotIn('theme', loaded)
            self.assertEqual(store.load_user_prefs('alice'), {})
            self.assertEqual(store.load_user_prefs('bob'), {})
            self.assertEqual(store.load_user_prefs('_legacy_unassigned'), {})
            self.assertEqual(store.load_legacy_unassigned_prefs()['theme'],
                             {'preset': 'legacy'})

    def test_legacy_cache_copy_requires_a_confirmed_matching_owner(self):
        with tempfile.TemporaryDirectory() as root:
            cache_dir = Path(root) / 'cache'
            cache_dir.mkdir()
            (cache_dir / 'uploads.json').write_text(json.dumps([
                {'name': 'alice.bin', 'owner_user_id': 'alice'},
                {'name': 'bob.bin', 'owner_user_id': 'bob'},
                {'name': 'legacy.bin'},
            ]), encoding='utf-8')
            self.assertFalse(main.migrate_legacy_cache_to_user(
                str(cache_dir), 'bob', ['uploads.json'], legacy_owner_user_id='alice'))
            self.assertFalse((cache_dir / 'users' / 'bob' / 'uploads.json').exists())
            self.assertTrue(main.migrate_legacy_cache_to_user(
                str(cache_dir), 'alice', ['uploads.json'], legacy_owner_user_id='alice'))
            migrated = json.loads((cache_dir / 'users' / 'alice' / 'uploads.json').read_text(encoding='utf-8'))
            self.assertEqual([row['name'] for row in migrated], ['alice.bin', 'legacy.bin'])
            self.assertTrue(all(row['owner_user_id'] == 'alice' for row in migrated))

    def test_legacy_account_secrets_migrate_to_per_user_profiles(self):
        with tempfile.TemporaryDirectory() as root:
            conf_dir = Path(root) / 'bin' / 'conf'
            conf_dir.mkdir(parents=True)
            config_path = conf_dir / 'config.json'
            keys_dir = conf_dir / 'keys'
            keys_dir.mkdir()
            (keys_dir / 'alice.pem').write_bytes(b'alice-private-key')
            legacy = {
                'users': [
                    {'id': 'alice', 'login': 'alice', 'password': 'a-pass',
                     'user_ocid': 'a-ocid', 'tenancy_ocid': 'a-tenancy',
                     'fingerprint': 'a-fp', 'key_file': 'bin/conf/keys/alice.pem'},
                    {'id': 'bob', 'login': 'bob', 'password': 'b-pass',
                     'user_ocid': 'b-ocid', 'tenancy_ocid': 'b-tenancy',
                     'fingerprint': 'b-fp', 'key_file': 'b.key'},
                ],
                'roles': [], 'regions': {}, 'global': {},
            }
            config_path.write_text(json.dumps(legacy), encoding='utf-8')
            store = LocalJsonStorage(root, str(conf_dir), str(config_path))
            manager = main.ConfigManager()
            with patch.multiple(main, BASE_DIR=root, CONF_DIR=str(conf_dir), KEYS_DIR=str(keys_dir)), \
                    patch('main.app_storage', return_value=store):
                from account_password import verify_password
                loaded = manager.load()
                self.assertTrue(verify_password('a-pass', loaded['users'][0]['password']))
                self.assertEqual(loaded['users'][1]['user_ocid'], 'b-ocid')
                shared = store.load_global_config()
                self.assertTrue(all(not (set(row) & set(USER_PROFILE_KEYS))
                                    for row in shared['users']))
                expected_key = 'bin/conf/users/alice/keys/alice.pem'
                self.assertEqual(store.load_user_profile('alice')['key_file'], expected_key)
                self.assertEqual(loaded['users'][0]['key_file'], expected_key)
                self.assertEqual((conf_dir / 'users' / 'alice' / 'keys' / 'alice.pem').read_bytes(),
                                 b'alice-private-key')
                self.assertTrue((keys_dir / 'alice.pem').is_file())
                self.assertTrue(verify_password('b-pass', store.load_user_profile('bob')['password']))
                loaded['users'][0]['password'] = 'a-new-pass'
                self.assertTrue(manager.save(loaded))
                self.assertTrue(verify_password('a-new-pass', manager.load()['users'][0]['password']))
                self.assertTrue(verify_password('b-pass', manager.load()['users'][1]['password']))

    def test_non_admin_config_and_log_rpc_cannot_expose_or_spoof_user_scope(self):
        cfg = {'users': [{'id': 'alice', 'password': 'a-pass', 'user_ocid': 'a-ocid',
                          'tenancy_ocid': 'a-tenancy', 'fingerprint': 'a-fp',
                          'key_file': 'a.pem'}]}
        safe = web_server._web_scrub_config(cfg, 'alice', False)
        self.assertNotIn('password', safe['users'][0])
        self.assertEqual({key: safe['users'][0][key] for key in USER_PROFILE_KEYS if key != 'password'},
                         {'user_ocid': 'a-ocid', 'tenancy_ocid': 'a-tenancy',
                          'fingerprint': 'a-fp', 'key_file': 'a.pem'})
        self.assertNotIn('password', web_server._web_scrub_config(cfg, 'alice', True)['users'][0])
        api = AppAPI.__new__(AppAPI)
        args, effective = web_server._web_bind_user(
            api.ssh_fs_xfer_list, ('bob',), 'alice', False,
        )
        self.assertEqual((args, effective), (('alice',), 'alice'))
        args, _ = web_server._web_bind_user(
            api.write_log, ('INFO', 'test', 'x', '', 'root#bob', 'bob'),
            'alice', False,
        )
        self.assertEqual(args[4], '')
        self.assertEqual(args[5], 'alice')

    def test_menu_action_permissions_default_legacy_roles_to_crud_and_enforce_saved_limits(self):
        cfg = {
            'users': [{'id': 'alice', 'role_id': 'ops', 'enabled': True}],
            'roles': [{'id': 'ops', 'perms': ['deploy']}],
        }
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'deploy', 'create'))
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'deploy', 'update'))
        cfg['roles'][0]['actions'] = {'deploy': ['read', 'create']}
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'deploy', 'read'))
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'deploy', 'create'))
        self.assertFalse(web_server._web_has_action(cfg, 'alice', 'deploy', 'update'))
        self.assertFalse(web_server._web_has_action(cfg, 'alice', 'deploy', 'delete'))

    def test_deploy_terminal_send_uses_deploy_action_not_monitor_action(self):
        self.assertEqual(web_server._web_rpc_action_policy('ssh_send', ['dep__job-1', 'ls']),
                         ('deploy', 'update'))
        self.assertEqual(web_server._web_rpc_action_policy('ssh_send', ['tab_machine-1', 'ls']),
                         ('monitor', 'update'))

    def test_scoped_config_updates_preserve_unassigned_machines_and_machine_secrets(self):
        cfg = {
            'users': [{'id': 'alice', 'enabled': True,
                       'resource_scope': {'enabled': True, 'regions': {'AP': {'machines': ['one']}}}}],
            'regions': {'AP': {'bastion_ocid': 'keep-region', 'machines': [
                {'role': 'one', 'host': 'old-one', 'key_file': 'secret.pem'},
                {'role': 'two', 'host': 'keep-two'},
            ]}},
        }
        incoming = {'AP': {'bastion_ocid': 'forged-region', 'machines': [
            {'role': 'one', 'host': 'new-one'}, {'role': 'added', 'host': 'not-in-scope'},
        ]}}
        merged = AppAPI._merge_user_scoped_regions(cfg, 'alice', incoming, {'update', 'create', 'delete'})
        self.assertEqual(merged['AP']['bastion_ocid'], 'keep-region')
        self.assertEqual(merged['AP']['machines'], [
            {'role': 'one', 'host': 'new-one', 'key_file': 'secret.pem'},
            {'role': 'two', 'host': 'keep-two'},
        ])

    def test_create_only_config_permission_cannot_edit_existing_values(self):
        merged = AppAPI._merge_config_action_value(
            {'old': {'name': 'original'}, 'stable': 1},
            {'old': {'name': 'tampered'}, 'stable': 2, 'new': {'name': 'created'}},
            {'create'},
        )
        self.assertEqual(merged, {'old': {'name': 'original'}, 'stable': 1,
                                  'new': {'name': 'created'}})

    def test_legacy_shared_preferences_are_not_returned_to_an_unrelated_user(self):
        cfg = {
            'global': {'active_user_id': 'alice'},
            'theme': {'preset': 'dark'},
            'upload': {'presets': [{'name': 'personal'}], 'regions': {'AP': {}}},
        }
        safe = AppAPI._hide_unowned_legacy_prefs(cfg, 'bob', 'alice')
        self.assertNotIn('theme', safe)
        self.assertNotIn('presets', safe['upload'])
        self.assertIn('regions', safe['upload'])
        self.assertIn('theme', AppAPI._hide_unowned_legacy_prefs(cfg, 'alice', 'alice'))


class DingTalkPayloadTests(unittest.TestCase):
    def test_official_custom_robot_message_families(self):
        title, body = 'CloudDeploy 告警', 'CPU 已持续 3 分钟超过 70%'
        text_msg = build_dingtalk_robot_payload({
            'ding_msg_type': 'text', 'ding_at_mobiles': '13800000000, 13800000000',
            'ding_at_user_ids': 'ops01', 'ding_at_all': False,
        }, title, body)
        self.assertEqual(text_msg['msgtype'], 'text')
        self.assertEqual(text_msg['at']['atMobiles'], ['13800000000'])
        self.assertIn(title, text_msg['text']['content'])

        markdown = build_dingtalk_robot_payload({'ding_msg_type': 'markdown'}, title, body)
        self.assertEqual(markdown['msgtype'], 'markdown')
        self.assertTrue(markdown['markdown']['text'].startswith('### ' + title))

        link = build_dingtalk_robot_payload({
            'ding_msg_type': 'link', 'ding_message_url': 'https://ops.example/alert',
            'ding_pic_url': 'https://ops.example/alert.png',
        }, title, body)
        self.assertEqual(link['link']['messageUrl'], 'https://ops.example/alert')
        self.assertEqual(link['link']['picUrl'], 'https://ops.example/alert.png')

        action = build_dingtalk_robot_payload({
            'ding_msg_type': 'actionCard', 'ding_btn_orientation': '1',
            'ding_action_buttons': [
                {'title': '查看 {{title}}', 'url': 'https://ops.example/alert'},
                {'title': '任务队列', 'url': 'https://ops.example/jobs'},
            ],
        }, title, body)
        self.assertEqual(action['msgtype'], 'actionCard')
        self.assertEqual(action['actionCard']['btnOrientation'], '1')
        self.assertEqual(len(action['actionCard']['btns']), 2)
        self.assertIn(title, action['actionCard']['btns'][0]['title'])

        feed = build_dingtalk_robot_payload({
            'ding_msg_type': 'feedCard', 'ding_message_url': 'https://ops.example/alert',
            'ding_pic_url': 'https://ops.example/alert.png',
            'ding_feed_links': [{'title': '任务队列', 'url': 'https://ops.example/jobs', 'pic_url': 'https://ops.example/jobs.png'}],
        }, title, body)
        self.assertEqual(feed['msgtype'], 'feedCard')
        self.assertEqual(len(feed['feedCard']['links']), 2)
        self.assertEqual(feed['feedCard']['links'][0]['title'], title)

    def test_link_and_feed_cards_require_a_primary_jump_url(self):
        for message_type in ('link', 'feedCard'):
            with self.subTest(message_type=message_type):
                with self.assertRaises(ValueError):
                    build_dingtalk_robot_payload({'ding_msg_type': message_type}, 'title', 'body')
        with self.assertRaisesRegex(ValueError, '图片 URL'):
            build_dingtalk_robot_payload({
                'ding_msg_type': 'feedCard', 'ding_message_url': 'https://ops.example/alert',
            }, 'title', 'body')


    def test_alert_delivery_group_member_all_and_invalid_member_modes(self):
        from contextlib import nullcontext

        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = Mock()
        api._cfg_mgr.load.return_value = {'users': [
            {'id': 'member', 'enabled': True, 'notify_preferences': {'dingtalk': 'ding-user'}},
            {'id': 'missing', 'enabled': True, 'notify_preferences': {}},
        ]}
        account = {'type': 'dingtalk', 'webhook': 'https://example.invalid/robot',
                   'ding_at_mobiles': ['13800000000']}
        target = {'type': 'dingtalk', 'account': account, 'ding_msg_type': 'actionCard'}
        response = Mock(status=200)
        response.read.return_value = b'{"errcode":0,"errmsg":"ok"}'
        payload = {'title': '预警', 'body': '测试内容', 'kind': 'node_alert'}
        cases = [
            ([], False, {'atMobiles': [], 'atUserIds': [], 'isAtAll': False}),
            (['member'], False, {'atMobiles': [], 'atUserIds': ['ding-user'], 'isAtAll': False}),
            (['missing'], True, {'atMobiles': [], 'atUserIds': [], 'isAtAll': True}),
        ]
        with patch('main.ops_notify_log_append') as log, patch('urllib.request.urlopen',
                side_effect=lambda *args, **kwargs: nullcontext(response)) as send:
            for users, at_all, expected in cases:
                with self.subTest(users=users, at_all=at_all):
                    result = api.send_ops_notify({**payload, 'targets': [
                        {**target, 'recipient_user_ids': users, 'ding_at_all': at_all},
                    ]}, 'tester')
                    self.assertTrue(result['ok'])
                    outgoing = json.loads(send.call_args.args[0].data)
                    self.assertEqual(outgoing['msgtype'], 'markdown')
                    self.assertEqual(outgoing['at'], expected)
                    if expected['atUserIds']:
                        self.assertIn('@ding-user', outgoing['markdown']['text'])
            send.reset_mock()
            failure = api.send_ops_notify({**payload, 'targets': [
                {**target, 'recipient_user_ids': ['missing'], 'ding_at_all': False},
            ]}, 'tester')
            self.assertFalse(failure['ok'])
            send.assert_not_called()
            self.assertFalse(log.call_args.args[0][0]['ok'])
            response.read.return_value = b'<html>unexpected response</html>'
            unexpected = api.send_ops_notify({**payload, 'targets': [target]}, 'tester')
            self.assertFalse(unexpected['ok'])

    def test_action_card_preserves_jump_link_when_mentions_need_markdown(self):
        message = build_dingtalk_robot_payload({
            'ding_msg_type': 'actionCard',
            'ding_at_all': True,
            'ding_action_buttons': [{'title': '查看节点', 'url': 'https://ops.example/node'}],
        }, '预警', 'CPU')
        self.assertEqual(message['msgtype'], 'markdown')
        self.assertTrue(message['at']['isAtAll'])
        self.assertIn('[查看节点](https://ops.example/node)', message['markdown']['text'])


    def test_node_alert_uses_saved_template_and_sends_action_card_actions(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        scheduler._managed_template = Mock(return_value={
            'title_tpl': '【{{level}}】{{event}}',
            'body_tpl': (
                '## 🚨 {{event}}\n> {{status}} · {{time}}\n\n'
                '- **规则：** {{rule_name}}\n- **监控分组：** {{group}}\n'
                '- **触发节点：** {{node}}（{{count}} 条）\n'
                '- **指标：** {{metric}} · 当前 {{value}} · 阈值 {{threshold}}\n'
                '- **持续时间：** {{duration}}\n\n'
                '### 触发明细\n{{alert_items}}\n\n{{snapshot_text}}'
            ),
            'include_snapshot': True,
            'ding_msg_type': 'actionCard',
        })
        scheduler._dispatch_account = Mock()
        scheduler._node_snapshot_text = Mock(return_value='安全资源摘要')
        scheduler._node_snapshot_html = Mock(return_value='<p>安全资源摘要</p>')
        scheduler._node_snapshot_markdown = Mock(return_value='安全资源摘要\n快捷入口：[打开节点监控](https://ops.example.invalid/node)')
        scheduler._node_alert_detail_link = Mock(return_value='https://ops.example.invalid/alert-detail/signed')
        scheduler._node_alert_process_url = Mock(return_value='https://ops.example.invalid/ops/node')
        base = 'https://ops.example.invalid/cloud'
        nodes = [{
            'region': 'CN', 'role': f'worker{idx}',
            'stats': {'cpu': 10, 'mem_used': 60, 'mem_total': 100, 'disk_pct': '40%'},
            'procs': [{'name': 'secret command line'}],
            'action_url': scheduler._node_alert_action_url(base, 'resource', 'CN', f'worker{idx}'),
        } for idx in range(1, 7)]
        hit = {'kind': 'resource', 'rule': {'op': 'gt', 'app_base_url': base}, 'count': len(nodes), '_snapshot_nodes': nodes}
        values = {'level': '告警', 'event': '内存使用率达到阈值', 'metric': '内存使用率', 'threshold': '30%',
                  'rule_name': '内存规则', 'group': '中国', 'duration': '30 秒',
                  'status': '持续达到阈值', 'time': '2026-11-30 20:08:04', 'node': '6 台节点', 'count': 6,
                  'value': '60%', 'alert_items': '- CN / worker1 · 内存使用率 60% · 阈值 30%'}
        account = {'id': 'ding', 'type': 'dingtalk'}
        way = {'account_id': 'ding', 'template_id': 'saved', 'ding_at_all': True}
        scheduler._dispatch_ways('ops', {}, [account], [way], 'node', values, {}, hit)
        _, _, _, title, body, _, options = scheduler._dispatch_account.call_args.args
        self.assertEqual(options['ding_msg_type'], 'actionCard')
        self.assertTrue(options['ding_at_all'])
        self.assertTrue(options['ding_force_action_card'])
        self.assertTrue(options['ding_replace_action_buttons'])
        self.assertEqual(options['ding_action_buttons'], [
            {'title': '查看详情', 'url': 'https://ops.example.invalid/alert-detail/signed'},
            {'title': '去处理', 'url': 'https://ops.example.invalid/ops/node'},
        ])
        self.assertEqual(title, '【告警】内存使用率达到阈值')
        self.assertIn('## 🚨 内存使用率达到阈值', body)
        self.assertIn('**规则：** 内存规则', body)
        self.assertIn('**指标：** 内存使用率 · 当前 60% · 阈值 30%', body)
        self.assertIn('1. CN / worker1 · 内存使用率 60% · 阈值 30%', body)
        self.assertIn('安全资源摘要', body)
        self.assertNotIn('{{', body)
        self.assertNotIn('secret command line', body)

        scheduler._node_snapshot_text = Mock(return_value='收件箱资源快照')
        scheduler._dispatch_ways('ops', {}, [{'id': 'inbox', 'type': 'inbox'}],
                                 [{'account_id': 'inbox', 'template_id': 'saved'}], 'node', values, {}, hit)
        self.assertIn('收件箱资源快照', scheduler._dispatch_account.call_args.args[4])

    def test_email_and_dingtalk_keep_snapshot_when_image_relay_is_selected(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        image = '![中国 / worker1 · 最近 1h 资源快照](https://minio.example/snap.png)'
        email_body = '<h3>服务器与服务快照</h3>{{snapshot_image}}{{snapshot}}'
        ding_body = '**{{status}}** · {{time}}\n\n{{snapshot_image}}\n\n{{snapshot}}'

        def managed(_mon, _scope, _template_id='', channel=''):
            return {
                'title_tpl': '【{{level}}】{{event}}',
                'body_tpl': ding_body if channel == 'dingtalk' else '正文 {{event}}',
                'email_body_tpl': email_body if channel == 'email' else '',
                'include_snapshot': True,
                'resource_image_template_id': 'img-1',
                'email_layout': 'clouddeploy',
                'ding_msg_type': 'markdown',
                'ding_action_buttons_configured': True,
                'ding_action_buttons': [],
            }

        scheduler._managed_template = managed
        scheduler._dispatch_account = Mock()
        scheduler._node_snapshot_text = Mock(return_value='安全资源摘要')
        scheduler._node_snapshot_html = Mock(return_value='<p>安全资源摘要</p>')
        scheduler._node_snapshot_markdown = Mock(return_value='**服务器快照**\n安全资源摘要')
        scheduler._node_resource_image_template = Mock(return_value={'id': 'img-1', 'enabled': True, 'type': 'resource_image'})
        scheduler._node_snapshot_image_markdown = Mock(return_value=image)
        scheduler._node_alert_detail_link = Mock(return_value='')
        scheduler._node_alert_process_url = Mock(return_value='')
        hit = {'kind': 'resource', 'rule': {}, '_snapshot_nodes': [{
            'region': 'CN', 'role': 'worker1', 'stats': {'cpu': 80, 'swap_used': 128, 'swap_total': 1024},
        }]}
        values = {'level': '重要告警', 'event': 'CPU 使用率过高', 'metric': 'CPU', 'threshold': '70%',
                  'status': '持续达到阈值', 'time': '2026-12-08 14:00:00', 'node': 'worker1',
                  'count': 1, 'value': '80%', 'alert_items': '- worker1 · CPU 80%', 'group': '中国',
                  'rule_name': 'CPU', 'duration': '5 分钟', 'title_context': '中国CPU阈值告警'}
        accounts = [{'id': 'mail', 'type': 'email'}, {'id': 'ding', 'type': 'dingtalk'}]
        ways = [{'account_id': 'mail', 'template_id': 'tpl_node_resource_email'},
                {'account_id': 'ding', 'template_id': 'tpl_node_resource_dingtalk'}]
        scheduler._dispatch_ways('ops', {}, accounts, ways, 'node', values, {}, hit)
        email_html = scheduler._dispatch_account.call_args_list[0].kwargs['body_html']
        ding_text = scheduler._dispatch_account.call_args_list[1].args[4]
        self.assertIn('<img ', email_html)
        self.assertIn('https://minio.example/snap.png', email_html)
        self.assertIn('安全资源摘要', email_html)
        self.assertIn('![中国 / worker1 · 最近 1h 资源快照](https://minio.example/snap.png)', ding_text)
        self.assertIn('安全资源摘要', ding_text)

        def managed_image_only(_mon, _scope, _template_id='', channel=''):
            return {
                'title_tpl': '【{{level}}】{{event}}',
                'body_tpl': '正文\n\n{{snapshot}}',
                'email_body_tpl': '<h3>快照</h3>{{snapshot}}' if channel == 'email' else '',
                'include_snapshot': True,
                'resource_image_template_id': 'img-1',
                'email_layout': 'clouddeploy',
                'ding_msg_type': 'markdown',
                'ding_action_buttons_configured': True,
                'ding_action_buttons': [],
            }

        scheduler._managed_template = managed_image_only
        scheduler._dispatch_account.reset_mock()
        scheduler._dispatch_ways('ops', {}, accounts, ways, 'node', values, {}, hit)
        replaced_email = scheduler._dispatch_account.call_args_list[0].kwargs['body_html']
        replaced_ding = scheduler._dispatch_account.call_args_list[1].args[4]
        self.assertIn('<img ', replaced_email)
        self.assertNotIn('安全资源摘要', replaced_email)
        self.assertIn('![中国 / worker1 · 最近 1h 资源快照](https://minio.example/snap.png)', replaced_ding)
        self.assertNotIn('安全资源摘要', replaced_ding)

    def test_notice_style_follows_alert_level_and_recovery(self):
        from io import BytesIO
        from PIL import Image
        from backend.resource_image import SCALE, render_machine_resource_image

        critical = alert_notice_style('critical', False)
        recovery = alert_notice_style('critical', True)
        self.assertEqual(critical['phase'], '告警触发')
        self.assertEqual(critical['level'], '紧急告警')
        self.assertEqual(critical['color'], '#B42D3E')
        self.assertEqual(recovery['phase'], '告警恢复')
        self.assertEqual(recovery['color'], '#2A714D')

        scheduler = AppScheduler.__new__(AppScheduler)
        scheduler._dispatch_account = Mock()
        scheduler._node_snapshot_text = Mock(return_value='快照')
        scheduler._node_snapshot_html = Mock(return_value='<p>快照</p>')
        scheduler._node_snapshot_markdown = Mock(return_value='快照')
        scheduler._node_resource_image_template = Mock(return_value={})
        scheduler._node_snapshot_image_markdown = Mock(return_value='')
        scheduler._node_alert_detail_link = Mock(return_value='')
        scheduler._node_alert_process_url = Mock(return_value='')
        scheduler._managed_template = lambda *_args, **_kwargs: {
            'title_tpl': '【{{level}}】{{event}}',
            'body_tpl': '**【{{level}} · {{phase}}】**\n{{snapshot}}',
            'email_body_tpl': '<b style="color:{{level_color}}">{{level}} · {{phase}}</b>{{snapshot}}',
            'include_snapshot': True,
            'email_layout': 'clouddeploy',
            'ding_msg_type': 'markdown',
            'ding_action_buttons_configured': True,
            'ding_action_buttons': [],
        }
        hit = {'kind': 'resource', 'recovery': False, 'rule': {'alert_level': 'important'},
               '_snapshot_nodes': [{'region': 'CN', 'role': 'worker1', 'stats': {}}]}
        values = {'level': '重要告警', 'event': 'CPU 使用率达到阈值', 'status': '持续达到阈值',
                  'time': '2026-12-08 14:00:00', 'title_context': '中国CPU阈值告警'}
        accounts = [{'id': 'mail', 'type': 'email'}, {'id': 'ding', 'type': 'dingtalk'}]
        ways = [{'account_id': 'mail', 'template_id': 'tpl_node_resource_email'},
                {'account_id': 'ding', 'template_id': 'tpl_node_resource_dingtalk'}]
        scheduler._dispatch_ways('ops', {}, accounts, ways, 'node', values, {}, hit)
        alert_mail = scheduler._dispatch_account.call_args_list[0].kwargs
        email_html = alert_mail['body_html']
        ding_text = scheduler._dispatch_account.call_args_list[1].args[4]
        self.assertIn('重要告警 · 告警触发', email_html)
        self.assertIn('#8B5600', email_html)
        self.assertEqual(alert_mail['email_accent'], '#8B5600')
        self.assertEqual(alert_mail['email_phase'], '告警触发')
        self.assertIn('重要告警 · 告警触发', ding_text)
        hit['recovery'] = True
        scheduler._dispatch_account.reset_mock()
        scheduler._dispatch_ways('ops', {}, accounts, ways, 'node', values, {'kind': 'node_recovery'}, hit)
        recovered_mail = scheduler._dispatch_account.call_args_list[0].kwargs
        recovered = recovered_mail['body_html']
        self.assertIn('重要告警 · 告警恢复', recovered)
        self.assertIn('#2A714D', recovered)
        self.assertEqual(recovered_mail['email_accent'], '#2A714D')
        self.assertEqual(recovered_mail['email_notice_bg'], '#F1F7F4')
        self.assertEqual(recovered_mail['email_phase'], '告警恢复')

        png = render_machine_resource_image(
            {'node': 'worker1', 'stats': {}}, {'items': []}, {'elements': []},
            {'notice_color': critical['color'], 'notice_label': '紧急告警 · 告警触发',
             'value': '91%', 'threshold': '90%'})
        image = Image.open(BytesIO(png)).convert('RGB')
        self.assertEqual(image.getpixel((59 * SCALE, 80 * SCALE)), (0xB4, 0x2D, 0x3E))
        chart = render_machine_resource_image(
            {'node': 'worker2', 'stats': {'cpu': 7.3}},
            {'items': [
                {'sampled_at': '2026-12-10T00:10:00Z', 'cpu_percent': 7.0, 'cpu_percent_min': 0.5, 'cpu_percent_max': 20},
                {'sampled_at': '2026-12-10T00:40:00Z', 'cpu_percent': 8.0, 'cpu_percent_min': 1.0, 'cpu_percent_max': 95.5},
            ]},
            {'elements': ['chart_cpu'], 'history_window': '1h'}, {})
        self.assertGreater(len(chart), 1000)

    def test_resource_email_snapshot_stacks_cleanly(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        hit = {
            'kind': 'resource', 'metric': 'mem', 'value': 50, 'threshold': 70,
            'event': '内存达到阈值', 'rule': {'alert_level': 'important'},
            '_snapshot_nodes': [{
                'region': 'cn', 'region_label': '中国大陆', 'role': 'manager', 'node': 'manager',
                'ip': '10.0.0.8',
                'stats': {
                    'os': 'Linux 5.15', 'load': '0.54 0.48 0.41', 'uptime': 10 * 30 * 24 * 3600 + 3 * 24 * 3600,
                    'timezone': 'Asia/Shanghai', 'cores': 4, 'cpu': 9.4, 'mem': 56.7615,
                    'mem_total': 15.4 * 1024 * 1024, 'mem_used': 15.4 * 1024 * 1024 * 0.567615,
                    'disk_pct': 43.2, 'disk_total': 492 * 1024 * 1024, 'disk_used': 212.7 * 1024 * 1024,
                    'swap_total': 0, 'swap_used': 0, 'swap': 0,
                    'net_rx_rate': 90.2 * 1024, 'net_tx_rate': 152.2 * 1024,
                },
                'disk': {'mounts': [{'mount': '/', 'inode_pct': 2, 'used_pct': 43.2, 'used_kb': 1, 'total_kb': 2}]},
                'procs': [{'pid': 11, 'user': 'app', 'cpu': 4, 'mem': 20, 'name': 'java', 'rss_kb': 1000}],
                'alert_value': 50,
            }],
        }
        html = scheduler._node_snapshot_html(hit)
        self.assertNotIn('资源使用情况', html)
        self.assertIn('>manager<', html)
        self.assertIn('系统 Linux 5.15', html)
        self.assertIn('border:1px solid #e1e7ef;border-radius:14px', html)
        self.assertIn('padding:16px', html)
        self.assertNotIn('系统概况', html)
        self.assertNotIn('background:#f6f7f9', html)
        self.assertNotIn('background:#f8fafc', html)
        self.assertNotIn('border-left:4px solid', html)
        self.assertIn('Asia/Shanghai', html)
        self.assertIn('10月 3天', html)
        self.assertNotIn('0年', html)
        self.assertIn('56.8%', html)
        self.assertNotIn('56.7615', html)
        self.assertIn('word-break:break-word', html)
        self.assertNotIn('word-break:break-wordbackground', html)
        self.assertIn('>20%</td>', html)
        self.assertIn('内存占用 Top 5', html)
        self.assertIn('java', html)
        self.assertIn('color:#9a5709', html)
        self.assertIn('background:#fffaef', html)
        items = scheduler._node_alert_items_html(hit)
        self.assertIn('>manager<', items)
        self.assertIn('10.0.0.8', items)
        self.assertIn('56.8%', items)
        self.assertIn('告警节点', items)
        self.assertIn('当前内存', items)
        self.assertIn('color:#9a5709', items)
        self.assertIn('background:#fff0d7', items)
        self.assertNotIn('>机器</th>', items)
        self.assertNotIn('font-size:20px', items)
        self.assertNotIn('border-left:4px solid', items)
        self.assertEqual(items.count('<table'), 1)
        hit['recovery'] = True
        recovered_items = scheduler._node_alert_items_html(hit)
        self.assertIn('color:#2A714D', recovered_items)
        self.assertNotIn('background:#F1F7F4', recovered_items)
        from app_scheduler import alert_notice_style
        self.assertEqual(alert_notice_style('normal')['mail'], '#245da8')
        self.assertEqual(alert_notice_style('critical')['mail'], '#b4233b')
        ding_nodes = scheduler._node_ding_nodes(hit)
        self.assertIn('- CN · manager：**56.76%**', ding_nodes)
        self.assertEqual(scheduler._ding_scope('中国生产组', 'CN'), '中国生产')
        self.assertEqual(AppScheduler._ding_percent(50, 1), '50.0%')

    def test_notice_templates_are_shared_presets(self):
        from app_scheduler import merge_notice_templates, notice_templates
        rows = notice_templates()
        self.assertEqual([row['id'] for row in rows], [
            'tpl_resource_node_email', 'tpl_resource_node_dingtalk', 'tpl_shared_inbox'])
        email = rows[0]
        self.assertEqual(email['email_layout'], 'v8')
        self.assertEqual(email['alert_kind'], 'resource')
        self.assertIn('Cloud Deploy', email['email_body_tpl'])
        self.assertIn('告警节点总览', email['email_body_tpl'])
        self.assertIn('节点资源明细', email['email_body_tpl'])
        self.assertIn('{{headline}}', email['email_body_tpl'])
        self.assertIn('{{preheader}}', email['email_body_tpl'])
        self.assertIn('{{time_label}}', email['email_body_tpl'])
        self.assertIn('{{mail_color}}', email['email_body_tpl'])
        self.assertIn('{{alert_items_html}}', email['email_body_tpl'])
        self.assertIn('{{snapshot}}', email['email_body_tpl'])
        self.assertNotIn('资源快照', email['email_body_tpl'])
        ding = rows[1]
        self.assertIn('{{ding_mark}}', ding['body_tpl'])
        self.assertIn('{{ding_headline}}', ding['body_tpl'])
        self.assertNotIn('{{ding_nodes}}', ding['body_tpl'])
        self.assertIn('{{ding_duration_status}}', ding['body_tpl'])
        self.assertIn('{{snapshot_image}}', ding['body_tpl'])
        self.assertIn('告警冷却 {{cooldown}} · CloudDeploy', ding['body_tpl'])
        self.assertNotIn('{{snapshot}}', ding['body_tpl'])
        self.assertEqual(ding['resource_image_template_id'], 'img_server_resource')
        self.assertEqual(ding['ding_msg_type'], 'actionCard')
        inbox = rows[-1]
        self.assertNotIn('inbox_body_tpl', inbox)
        self.assertNotIn('<table', inbox['body_tpl'])
        self.assertNotIn('**', inbox['body_tpl'])
        self.assertIn('{{alert_items}}', inbox['body_tpl'])
        self.assertIn('{{snapshot_text}}', inbox['body_tpl'])
        self.assertTrue(inbox['include_snapshot'])
        old = {'id': 'tpl_balance_default', 'name': '费用', 'body_tpl': '保持原样'}
        merged, added = merge_notice_templates([old])
        self.assertEqual(added, 3)
        self.assertEqual(merged[0], old)

        again, added_again = merge_notice_templates(merged)
        self.assertEqual(added_again, 0)

        scheduler = AppScheduler.__new__(AppScheduler)
        scheduler._node_snapshot_text = Mock(return_value='快照')
        scheduler._node_snapshot_html = Mock(return_value='<p>安全资源摘要</p>')
        scheduler._node_snapshot_markdown = Mock(return_value='快照')
        scheduler._node_resource_image_template = Mock(return_value={})
        scheduler._node_snapshot_image_markdown = Mock(return_value='')
        scheduler._node_alert_detail_link = Mock(return_value='https://ops.example/detail')
        scheduler._node_alert_process_url = Mock(return_value='https://ops.example/process')
        scheduler._dispatch_account = Mock()
        mon = {'notify': {'templates': rows}}
        scheduler._dispatch_ways(
            'ops', mon, [{'id': 'in1', 'type': 'inbox', 'enabled': True}],
            [{'account_id': 'in1', 'template_id': 'tpl_shared_inbox'}], 'node',
            {'level': '紧急告警', 'phase': '告警触发', 'title_context': 'CPU',
             'event': 'CPU 持续偏高', 'group': 'CN', 'node': 'worker1', 'service': 'host',
             'metric': 'CPU', 'value': '91%', 'threshold': '90%', 'duration': '5 分钟',
             'rule_name': 'CPU', 'time': '12:00', 'status': '持续达到阈值'},
            {}, {'kind': 'resource', 'rule': {'id': 'r1', 'alert_level': 'critical'},
                 '_snapshot_nodes': [{'region': 'CN', 'role': 'worker1', 'stats': {}}]})
        body = scheduler._dispatch_account.call_args.args[4]
        self.assertIn('紧急告警 · 告警触发', body)
        self.assertIn('CPU 持续偏高', body)
        self.assertNotIn('**', body)
        self.assertNotIn('<table', body)

    def test_resource_dingtalk_body_matches_the_sample_arrangement(self):
        from app_scheduler import notice_templates
        scheduler = AppScheduler.__new__(AppScheduler)
        image = '\n\n'.join([
            '**CN · worker1** / 121.41.5.197\n\n![监控详情](https://minio.example/worker1.png)',
            '**CN · worker2** / 47.97.9.168\n\n![监控详情](https://minio.example/worker2.png)',
            '**CN · manager** / 121.43.103.147\n\n![监控详情](https://minio.example/manager.png)',
        ])
        scheduler._node_snapshot_text = Mock(return_value='快照')
        scheduler._node_snapshot_html = Mock(return_value='<p>快照</p>')
        scheduler._node_snapshot_markdown = Mock(return_value='快照')
        scheduler._node_resource_image_template = Mock(return_value={'id': 'img_server_resource', 'enabled': True})
        scheduler._node_snapshot_image_markdown = Mock(return_value=image)
        scheduler._node_alert_detail_link = Mock(return_value='https://ops.example/detail')
        scheduler._node_alert_process_url = Mock(return_value='https://ops.example/process')
        scheduler._dispatch_account = Mock()
        values = {
            'level': '紧急告警', 'phase': '告警触发', 'title_context': '中国生产内存阈值告警',
            'event': '内存使用率达到阈值', 'group': '中国生产组', 'node': '3 台节点',
            'metric': '内存使用率', 'value': '72.33%', 'threshold': '50%', 'duration': '30 秒',
            'cooldown': '10 分钟', 'rule_name': '内存', 'time': '2026-12-09 19:39:53',
            'status': '持续达到阈值', 'count': 3, 'service': '—',
            'ding_mark': '🔴', 'ding_level': '紧急告警', 'ding_scope': '中国生产',
            'ding_headline': '内存使用率异常 · 3 台节点', 'ding_threshold': '50.0%',
            'ding_duration_status': '持续 30 秒',
            'ding_time_label': '告警时间', 'ding_section': '异常节点',
            'ding_nodes': '- CN · worker1：**72.33%**\n- CN · worker2：**60.41%**\n- CN · manager：**56.94%**',
            'alert_nodes': '1. CN · worker1', 'alert_items': '- CN · worker1 · 内存 72.33%',
        }
        scheduler._dispatch_ways(
            'ops', {'notify': {'templates': notice_templates()}},
            [{'id': 'ding', 'type': 'dingtalk', 'enabled': True}],
            [{'account_id': 'ding', 'template_id': 'tpl_resource_node_dingtalk'}],
            'node', values, {},
            {'kind': 'resource', 'metric': 'mem', 'rule': {'alert_level': 'critical'},
             '_snapshot_nodes': [{'region': 'CN', 'role': 'worker1'}]})
        body = scheduler._dispatch_account.call_args.args[4]
        self.assertEqual(body, '\n'.join([
            '### 🔴 紧急告警 · 中国生产',
            '',
            '**内存使用率异常 · 3 台节点**',
            '',
            '> 告警阈值：50.0% · 持续 30 秒',
            '> ',
            '> 告警时间：2026-12-09 19:39:53',
            '',
            '---',
            '',
            image,
            '',
            '---',
            '',
            '> *告警冷却 10 分钟 · CloudDeploy*',
        ]))
        self.assertNotIn('触发节点明细', body)
        self.assertNotIn('【紧急告警】', body)

    def test_monitor_catalog_does_not_replace_custom_templates_or_affect_public_scopes(self):
        from app_scheduler import prune_public_template_rows

        edited = [
            {'id': 'tpl_resource_node_email', 'scope': 'node', 'name': '我的单机模板',
             'email_body_tpl': '<h2>我的版式</h2>', 'updated_at': '2026-12-09'},
            {'id': 'my_image', 'library': 'image', 'image_scope': 'docker', 'name': '我的图表'},
            *({'id': scope, 'scope': scope, 'body_tpl': '保持原文'}
              for scope in ('ssl', 'test', 'acceptance', 'balance')),
        ]
        refreshed = prune_public_template_rows(edited)
        self.assertEqual(refreshed[:len(edited)], edited)
        self.assertTrue(any(row['id'] == 'tpl_resource_node_dingtalk' for row in refreshed))
        self.assertFalse(any(row['id'] == 'tpl_resource_group_email' for row in refreshed))
        self.assertFalse(any(row['id'] == 'tpl_docker_node_email' for row in refreshed))

    def test_all_node_rules_send_distinct_alerts_and_group_rules_aggregate(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        base = {'id': 'cpu', 'kind': 'resource', 'metric': 'cpu', 'value': 90, 'group': '中国生产'}
        for group_id, expected in (('', 2), ('cn', 1)):
            hits = [{**base, 'machine_id': role, 'node': role, 'rule': {'group_id': group_id}}
                    for role in ('worker1', 'worker2')]
            notifications = scheduler._aggregate_node_notification_hits(hits)
            self.assertEqual(len(notifications), expected)
            self.assertEqual(sum(item['count'] for item in notifications), 2)

    def test_dingtalk_summary_omits_loopback_links(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        base = 'http://127.0.0.1:18080/'
        text = scheduler._node_dingtalk_summary({
            'rule': {'app_base_url': base}, 'count': 1,
            '_snapshot_nodes': [{'region': 'CN', 'role': 'manager', 'action_url': base}],
        }, {})
        self.assertIn('CN / manager', text)
        self.assertIn('暂无资源采样', text)
        self.assertIn('监控告警', text)
        self.assertNotIn('127.0.0.1', text)


class NodeBoardPreferenceRecoveryTests(unittest.TestCase):
    def test_nodeboard_preferences_recover_from_invalid_values(self):
        store = MemoryConfig()
        store.prefs['alice']['nodeboard'] = {
            'selected': ['bad'], 'interval': 1234, 'view': 'unknown',
            'region': 'EU\x00test', 'updated_at': 'bad',
        }
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        result = api.get_nodeboard_prefs('alice')['prefs']
        self.assertEqual(result['selected'], [])
        self.assertEqual(result['interval'], 5000)
        self.assertEqual(result['view'], 'cards')
        self.assertEqual(result['region'], 'EUtest')
        self.assertEqual(result['updated_at'], 0)

    def test_unrelated_config_save_preserves_newer_nodeboard_preferences(self):
        store = MemoryConfig()
        store.prefs['alice']['nodeboard'] = {
            'version': 2, 'selected': ['m:EU:manager'], 'interval': 10000,
            'view': 'cards', 'region': 'EU', 'updated_at': 500,
        }
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        api._config_update_lock = threading.RLock()
        api._L = Mock()
        data = {**store.load(), **store.load_user_prefs('alice')}
        data['nodeboard'] = {
            'version': 2, 'selected': ['m:AP:worker'], 'interval': 1000,
            'view': 'list', 'region': 'AP', 'updated_at': 100,
        }
        with patch('main.app_storage', return_value=None), patch('main.configure_from_cfg'):
            result = api.save_config(data, 'alice')
        self.assertTrue(result['ok'])
        self.assertEqual(store.prefs['alice']['nodeboard']['selected'], ['m:EU:manager'])
        self.assertEqual(store.prefs['alice']['nodeboard']['updated_at'], 500)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryConfig()
        self.api = NS(_cfg_mgr=self.store, _config_update_lock=threading.RLock(), _window=None, _L=Mock(),
                      get_config=lambda uid: {**self.store.load(), **self.store.load_user_prefs(uid)},
                      fetch_oracle_balance=Mock(return_value={'ok': True, 'availableBalance': 42}),
                      backup_config_now=Mock(return_value={'ok': True}), send_ops_notify=Mock(),
                      _bastion_can_access_machine=lambda *_args, **_kwargs: True,
                      _bastion_user_menu_actions=lambda *_args, **_kwargs: set())
        self.scheduler = AppScheduler(self.api)

    def test_backend_runs_and_persists_without_window_then_deduplicates(self):
        self.assertTrue(self.scheduler._tick_opsmon('alice')['balance']['ok'])
        self.assertIsNone(self.scheduler._tick_opsmon('alice'))
        self.assertEqual(self.api.fetch_oracle_balance.call_count, 1)
        self.assertEqual(len(self.store.prefs['alice']['ops_monitor']['oracle_balance']['history']), 1)

    def test_running_scheduler_executes_without_browser_connection(self):
        fired=threading.Event()
        def fetch(*args):
            fired.set()
            return {'ok':True,'availableBalance':42}
        self.api.fetch_oracle_balance.side_effect=fetch
        try:
            self.assertTrue(self.scheduler.start()['running'])
            self.assertTrue(fired.wait(4), 'backend timer did not run without a window')
        finally:
            self.scheduler.stop()
            for thread in list(self.scheduler._job_threads.values()):
                thread.join(1)
        self.assertIn('opsmon:alice',self.scheduler.status('alice')['jobs'])

    def test_due_schedule_catches_missed_minute_once_after_restart(self):
        auto = {'enabled': True, 'mode': 'schedule', 'schedule': {'kind': 'daily', 'hour': 13, 'minute': 0}}
        now = datetime(2026, 11, 9, 13, 27)
        self.assertTrue(self.scheduler._auto_due(auto, now))
        auto['last_fire'] = auto.pop('_pending_fire_key')
        self.assertFalse(AppScheduler(self.api)._auto_due(auto, now))
        self.assertTrue(self.scheduler._auto_due(auto, now + timedelta(days=1)))

    def test_weekly_monthly_and_clock_rollback(self):
        auto = {'enabled': True, 'mode': 'schedule', 'schedule': {'kind': 'weekly', 'weekday': 0, 'hour': 12}}
        self.assertFalse(self.scheduler._auto_due(auto, datetime(2026, 11, 9, 13)))
        self.assertTrue(self.scheduler._auto_due(auto, datetime(2026, 11, 8, 13)))
        auto['schedule'] = {'kind': 'monthly', 'day': 9, 'hour': 12}
        self.assertTrue(self.scheduler._auto_due(auto, datetime(2026, 11, 9, 13)))
        self.assertFalse(self.scheduler._auto_due(auto, datetime(2026, 11, 10, 13)))
        self.assertTrue(self.scheduler._auto_due({'enabled': True, 'last_run_ms': 10**16}, datetime.now()))

    def test_disabled_and_deleted_users_do_not_run(self):
        self.assertEqual(self.scheduler._iter_user_ids(), ['alice'])
        self.store.config['users'] = [{'id': 'disabled', 'enabled': False}]
        self.assertEqual(self.scheduler._iter_user_ids(), [])
        self.assertFalse(self.scheduler.run_job('balance', 'alice')['ok'])

    def test_overlapping_jobs_collapse_without_blocking_other_jobs(self):
        entered, release = threading.Event(), threading.Event()
        def slow(): entered.set(); release.wait(2); return {'ok': True}
        try:
            self.assertTrue(self.scheduler._launch('opsmon:alice', slow, 'alice'))
            self.assertTrue(entered.wait(1))
            self.assertFalse(self.scheduler._launch('opsmon:alice', slow, 'alice'))
            self.assertTrue(self.scheduler._launch('config_backup', lambda: {'ok': True}))
            self.scheduler._job_threads['config_backup'].join(1)
            self.assertFalse(self.scheduler.status('alice')['jobs']['config_backup']['running'])
        finally:
            release.set(); self.scheduler._job_threads['opsmon:alice'].join(2)

    def test_cross_midnight_and_invalid_lifetime(self):
        window = {'start_time': '22:00', 'end_time': '06:00'}
        self.assertTrue(self.scheduler._bas_in_window(window, datetime(2026, 11, 9, 2)))
        self.assertFalse(self.scheduler._bas_in_window(window, datetime(2026, 11, 9, 12)))
        self.assertTrue(self.scheduler._bas_needs_renew({'expire_time': 'invalid'}, 30))

    def test_bastion_status_reports_pending_and_last_result_for_current_user(self):
        self.scheduler._bas_job_keys.update({'alice:AP:manager', 'bob:CN:manager', 'bob:CN:worker1'})
        self.scheduler._bas_last_by_user['bob'] = {'errors': ['续期失败']}
        self.assertEqual(self.scheduler.status('alice')['bastion_pending'], 1)
        self.assertEqual(self.scheduler.status('alice')['bastion_last'], {})
        self.assertEqual(self.scheduler.status('bob')['bastion_pending'], 2)
        self.assertEqual(self.scheduler.status('bob')['bastion_last']['errors'], ['续期失败'])

    def test_bastion_keepalive_is_loaded_per_account_and_survives_other_preference_updates(self):
        store = self.store
        store.config['users'].append({'id': 'bob', 'enabled': True, 'role_id': 'ops'})
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr, api._config_update_lock, api._cfg = store, threading.RLock(), {}
        api._L, api.scheduler_reload, api.bastion_keepalive_run = Mock(), Mock(), Mock(return_value={})
        saved = api.save_bastion_keepalive({
            'enabled': True, 'machine_ids': ['AP:manager'], 'start_time': '07:00',
            'end_time': '21:00', 'renew_minutes': 25,
        }, 'alice')
        self.assertTrue(saved['ok'])
        api.save_user_prefs('alice', {'theme': {'preset': 'cloud'}, 'bastion_keepalive': {'enabled': False}})
        with patch('main.app_storage', return_value=None):
            reloaded = api._config_for_user(store.load(), 'alice')
            other = api._config_for_user(store.load(), 'bob')
        self.assertEqual(reloaded['bastion_keepalive'], saved['bastion_keepalive'])
        self.assertEqual(reloaded['theme']['preset'], 'cloud')
        self.assertNotIn('bastion_keepalive', other)

    def test_due_synced_session_and_empty_machine_both_request_a_new_session(self):
        self.store.config['regions']={'AP':{'machines':[{'role':'manager'}, {'role':'worker'}]}}
        self.store.config.setdefault('global', {})['bastion_keepalive']={
            'enabled':True,'start_time':'00:00','end_time':'00:00','owner_user_id':'alice',
            'machine_ids':['AP:manager','AP:worker'],'renew_minutes':30,
        }
        now=datetime.now(timezone.utc)
        self.api.get_sessions=Mock(return_value=[
            {'id':'pinned','region':'AP','role':'manager','expire_time':(now+timedelta(minutes=10)).isoformat(),
             'preferred_for_machine':True,'ownership_verified':'created','local_applied_by_id':'bob'},
            {'id':'longer','region':'AP','role':'manager','expire_time':(now+timedelta(hours=2)).isoformat()},
        ])
        self.api.request_bastion_sync=Mock(return_value={'ok':True})
        result=self.scheduler._tick_bastion(force=True,wait_for_results=True)
        self.assertTrue(result['ok']);self.assertEqual(result['applied_count'],2)
        self.assertCountEqual(self.api.request_bastion_sync.call_args_list,[
            unittest.mock.call('AP','manager','alice',renew=True,origin='auto'),
            unittest.mock.call('AP','worker','alice',renew=True,origin='auto'),
        ])

    def test_each_balance_rule_trigger_can_deliver(self):
        self.scheduler._dispatch_ways = Mock()
        mon = {'notify': {'accounts': []}}
        hits = [{'id': 'same-rule', 'value': 1, 'notify_ways': [{'account_id': 'inbox'}]}]
        self.scheduler._notify_balance('alice', mon, {}, hits)
        self.scheduler._notify_balance('bob', mon, {}, hits)
        self.scheduler._notify_balance('alice', mon, {}, hits)
        self.assertEqual(self.scheduler._dispatch_ways.call_count, 3)

    def test_managed_notification_templates_follow_their_scope(self):
        configured = {'id': 'ssl', 'scope': 'ssl', 'enabled': False}
        unassigned = {'id': 'draft', 'scope': '', 'enabled': True}
        shared = {'id': 'shared', 'scope': 'general'}
        mon = {'notify': {'templates': [configured, unassigned, shared]}}

        self.assertEqual(self.scheduler._managed_template(mon, 'ssl', 'ssl'), {})
        self.assertEqual(self.scheduler._managed_template(mon, 'ssl', 'draft'), {})
        self.assertEqual(self.scheduler._managed_template(mon, 'balance', 'ssl'), {})
        self.assertEqual(self.scheduler._managed_template(mon, 'balance', 'shared'), shared)

    def test_ssl_alerts_are_aggregated_into_one_notification(self):
        domains = [
            {
                'id': f'ssl-{i}', 'name': f'证书 {i}', 'host': f'api-{i}.example.com',
                'days_left': i, 'expire_at': f'2026-12-{i:02d} 00:00:00',
                'env': '生产环境', 'cert_label': f'prod-{i}', 'impact': 'cloud-app',
                'status': '告警', 'enabled': True,
            }
            for i in range(1, 9)
        ]
        mon = {
            'alerts_enabled': True,
            'notify': {
                'accounts': [{'id': 'inbox', 'type': 'inbox', 'name': '站内信', 'enabled': True}],
                'templates': [{
                    'id': 'ssl-summary', 'scope': 'ssl', 'enabled': True,
                    'title_tpl': '【重要SSL证书到期告警】',
                    'body_tpl': '告警时间：{{time}}\n数量：{{count}}\n{{detail}}',
                    'item_tpl': '{{index}} {{host}} 剩余 {{days_left}} 天',
                }],
            },
            'ssl': {'alert_rules': [{
                'id': 'ssl-rule', 'enabled': True, 'scope': 'all', 'alert_days': 30,
                'template_id': 'ssl-summary',
                'notify_ways': [{'id': 'way-1', 'account_id': 'inbox'}],
            }]},
        }

        self.scheduler._notify_ssl('alice', mon, domains)

        self.assertEqual(self.api.send_ops_notify.call_count, 1)
        [target] = self.api.send_ops_notify.call_args.args[0]['targets']
        self.assertEqual(target['type'], 'inbox')
        self.assertEqual(target['title'], '【一般告警】SSL证书到期告警（8项）')
        self.assertIn('数量：8', target['body'])
        for domain in domains:
            self.assertIn(domain['host'], target['body'])
        self.assertEqual(target['meta']['count'], 8)
        self.assertEqual(target['meta']['ids'], [d['id'] for d in domains])

    def test_ssl_http_template_renders_legacy_datetime_in_the_alert_timezone(self):
        self.api.send_ops_notify.reset_mock()
        mon = {'alerts_enabled': True,
               'notify': {'accounts': [{'id': 'ssl-time-hook', 'type': 'http'}]},
               'ssl': {'alert_rules': [{'id': 'ssl-time-rule', 'notify_ways': [{
                   'account_id': 'ssl-time-hook', 'var_tpls': {
                       'body': '告警时间：{{DATETIME}}\n{{detail}}',
                       'message': '{{DATETIME-(YYYY-mm-DD HH:MM:SS)}} / {{time}}',
                   },
               }]}]}}
        domains = [{'id': 'ssl-time-domain', 'host': 'example.invalid', 'days_left': 1}]
        with patch('app_scheduler._now_str', return_value='2026-11-23 16:20:35'):
            self.scheduler._notify_ssl('alice', mon, domains)
        [target] = self.api.send_ops_notify.call_args.args[0]['targets']
        self.assertTrue(target['body'].startswith('告警时间：2026-11-23 16:20:35\n'))
        self.assertEqual(target['http_vars']['message'], '2026-11-23 16:20:35 / 2026-11-23 16:20:35')

    def test_ssl_mail_renders_each_html_item_and_keeps_inbox_text(self):
        from app_scheduler import OPSMON_TPL
        template = {
            'id': 'rich-ssl', 'scope': 'ssl', 'body_tpl': OPSMON_TPL['ssl']['body'],
            'item_tpl': '{{index}} {{host}} 剩余 {{days_left}} 天',
            'email_layout': 'clean', 'email_icon': 'warning',
        }
        mon = {
            'notify': {'templates': [template], 'accounts': [
                {'id': 'mail', 'type': 'email'}, {'id': 'inbox', 'type': 'inbox'},
            ]},
            'ssl': {'alert_rules': [{
                'id': 'rich-ssl-rule', 'scope': 'all', 'template_id': template['id'],
                'notify_ways': [{'account_id': 'mail'}, {'account_id': 'inbox'}],
            }]},
        }
        domains = [
            {'id': 'rich-a', 'host': 'a.example.invalid<&>', 'days_left': 3},
            {'id': 'rich-b', 'host': 'b.example.invalid', 'days_left': 5},
        ]
        self.scheduler._notify_ssl('alice', mon, domains)
        sent = [call.args[0]['targets'][0] for call in self.api.send_ops_notify.call_args_list]
        target = next(row for row in sent if row['type'] == 'email')
        inbox = next(row for row in sent if row['type'] == 'inbox')
        self.assertEqual(target['body'], inbox['body'])
        self.assertIn('1 a.example.invalid<&> 剩余 3 天', target['body'])
        self.assertNotIn('告警时间：', target['body_html'])
        self.assertEqual(target['body_html'].count('<table'), 2)
        self.assertIn('a.example.invalid&lt;&amp;&gt;', target['body_html'])
        self.assertEqual(target['email_icon'], 'warning')

        template.update(
            email_body_tpl='<h2>证书明细 {{count}}</h2><section>{{detail_html}}</section>',
            email_item_tpl='<p data-index="{{index}}"><strong>{{host}}</strong> · {{days_left}} 天</p>',
        )
        mon['ssl']['alert_rules'][0]['id'] = 'custom-rich-ssl-rule'
        self.api.send_ops_notify.reset_mock()
        self.scheduler._notify_ssl('alice', mon, domains)
        sent = [call.args[0]['targets'][0] for call in self.api.send_ops_notify.call_args_list]
        target = next(row for row in sent if row['type'] == 'email')
        self.assertEqual(target['body_html'], '<h2>证书明细 2</h2><section>'
                         '<p data-index="1"><strong>a.example.invalid&lt;&amp;&gt;</strong> · 3 天</p>'
                         '<p data-index="2"><strong>b.example.invalid</strong> · 5 天</p></section>')

    def test_ssl_email_embeds_the_certificate_picture(self):
        import base64
        from app_scheduler import OPSMON_TPL
        png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 24
        template = {
            'id': 'ssl-picture', 'scope': 'ssl', 'body_tpl': OPSMON_TPL['ssl']['body'],
            'item_tpl': '{{host}}', 'email_layout': 'clean', 'email_icon': 'warning',
            'resource_image_template_id': 'ssl-image',
        }
        mon = {
            'notify': {'templates': [template], 'accounts': [{'id': 'mail', 'type': 'email'}]},
            'ssl': {'alert_rules': [{
                'id': 'ssl-picture-rule', 'scope': 'all', 'template_id': template['id'],
                'notify_ways': [{'account_id': 'mail'}],
            }]},
        }
        self.scheduler._ssl_expiry_image_markdown = Mock(return_value=(
            '![SSL 证书到期明细](https://minio.example/ssl.png?sig=' + ('a' * 3000) + ')', png))
        self.scheduler._notify_ssl('alice', mon, [{'id': 'cert-a', 'host': 'a.example.invalid', 'days_left': 3}])
        target = self.api.send_ops_notify.call_args.args[0]['targets'][0]
        self.assertIn('cid:ssl-', target['body_html'])
        self.assertIn('alt="SSL 证书到期明细"', target['body_html'])
        self.assertNotIn('https://minio.example', target['body_html'])
        image = target['email_inline_images'][0]
        self.assertTrue(image['cid'].startswith('<ssl-'))
        self.assertEqual(base64.b64decode(image['data']), png)


    def test_background_ssl_alert_uses_the_same_linked_template_after_an_edit(self):
        migrated = {
            'id': 'ssl-legacy-linked', 'scope': 'ssl',
            'title_tpl': '自定义证书告警',
            'body_tpl': '{{detail}}', 'item_tpl': '{{index}} 自定义 {{host}}',
            'email_layout': 'navy', 'email_icon': 'warning',
            'email_body_tpl': '<h2>例行检查</h2>{{detail_html}}',
            'email_item_tpl': '<p>{{host}}</p>',
        }
        default = {
            'id': 'tpl_ssl_default', 'scope': 'ssl',
            'title_tpl': '默认告警', 'body_tpl': '{{detail}}',
            'item_tpl': '{{index}} 默认 {{host}}', 'email_layout': 'clean',
        }
        mon = {
            'notify': {'templates': [migrated, default], 'accounts': [
                {'id': 'mail-custom', 'type': 'email'}, {'id': 'mail-default', 'type': 'email'},
            ]},
            'ssl': {'alert_rules': [{
                'id': 'shared-template-rule', 'scope': 'all',
                'notify_ways': [
                    {'account_id': 'mail-custom', 'template_id': migrated['id'], 'body_tpl': '旧副本'},
                    {'account_id': 'mail-default'},
                ],
            }]},
        }
        domains = [{'id': 'shared-template-domain', 'host': 'example.invalid', 'days_left': 2}]
        self.scheduler._notify_ssl('alice', mon, domains)
        custom, fallback = [call.args[0]['targets'][0] for call in self.api.send_ops_notify.call_args_list]
        self.assertEqual(custom['title'], '自定义证书告警')
        self.assertEqual(custom['body'], '1 自定义 example.invalid')
        self.assertEqual(custom['body_html'], '<h2>例行检查</h2><p>example.invalid</p>')
        self.assertEqual(custom['email_layout'], 'navy')
        self.assertEqual(fallback['title'], '默认告警')
        self.assertEqual(fallback['body'], '1 默认 example.invalid')

        migrated.update(email_layout='warm', email_item_tpl='<strong>{{days_left}} 天</strong>')
        domains[0]['days_left'] = 1
        self.scheduler._notify_ssl('alice', mon, domains)
        updated = self.api.send_ops_notify.call_args_list[-2].args[0]['targets'][0]
        self.assertEqual(updated['body_html'], '<h2>例行检查</h2><strong>1 天</strong>')
        self.assertEqual(updated['email_layout'], 'warm')

    def test_group_resource_rule_waits_for_full_duration_then_alerts(self):
        machines = [
            {'id': 'm1', 'role': 'worker1', 'name': 'worker-1'},
            {'id': 'm2', 'role': 'worker2', 'name': 'worker-2'},
        ]
        cfg = {'regions': {'AP': {'machines': machines}}}
        mon = {'node_alerts': {
            'machine_ids': ['m1', 'm2'],
            'groups': [{'id': 'g1', 'name': '分组 1', 'machine_ids': ['m1', 'm2']}],
            'rules': [{'id': 'cpu-all', 'name': 'CPU 全组', 'type': 'resource', 'group_id': 'g1',
                       'metric': 'cpu', 'op': 'gt', 'threshold': 70, 'aggregate': 'all',
                       'duration_sec': 180, 'enabled': True}],
            'runtime_state': {}, 'history': [],
        }}
        self.api.get_sessions = Mock(return_value=[])
        self.api._resolve_deploy_targets = Mock(return_value={})
        self.api._ssh_mgr = NS(_node_stats_cmd=Mock(return_value='stats'))
        self.api._quick_shell_on_machine = Mock(return_value={'ok': True, 'output': '{"cpu": 82}\n'})
        self.scheduler._notify_node = Mock()
        with patch('app_scheduler.time.time', return_value=1000):
            first = self.scheduler._run_node_alerts('alice', cfg, mon)
        with patch('app_scheduler.time.time', return_value=1179):
            second = self.scheduler._run_node_alerts('alice', cfg, mon)
        with patch('app_scheduler.time.time', return_value=1181):
            third = self.scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(first['alerts'], 0)
        self.assertEqual(second['alerts'], 0)
        self.assertEqual(third['alerts'], 1)
        self.assertEqual(third['hits'][0]['group'], '分组 1')
        self.assertEqual(third['hits'][0]['rule_name'], 'CPU 全组')
        self.assertTrue(all(call.kwargs.get('interactive_root') is False
                            for call in self.api._quick_shell_on_machine.call_args_list))
        self.scheduler._notify_node.assert_called_once()

    def test_pool_alert_evaluates_live_samples_without_using_viewer_sessions(self):
        cfg = {'regions': {'AP': {'machines': [{'id': 'worker', 'role': 'worker'}]}}}
        mon = {'node_alerts': {'rules': [{'id': 'cpu', 'metric': 'cpu', 'threshold': 70, 'op': 'gt'}]}}
        self.api.get_sessions = Mock(side_effect=AssertionError('must not load viewer sessions'))
        self.api._quick_shell_on_machine = Mock(side_effect=AssertionError('must not open SSH'))
        self.scheduler._notify_node = Mock()
        read = Mock(return_value={('AP', 'worker'): {'attempted_at': 1000, 'sampled_at': 999, 'state': 'ok', 'stats': {'cpu': 82}}})
        self.scheduler.machine_pool = NS(read=read, fresh_seconds=25, detail_fresh_seconds=180)
        with patch('app_scheduler.time.time', return_value=1001):
            result = self.scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual((result['checked'], result['alerts']), (1, 1))
        self.assertEqual(result['hits'][0]['machine_id'], 'worker')
        self.assertEqual(read.call_args.kwargs, {'include_details': True})
        self.api._quick_shell_on_machine.assert_not_called()

    def test_resource_parse_failure_is_distinct_from_ssh_connection_failure(self):
        machine = {'id': 'worker', 'role': 'worker', 'name': 'worker-1'}
        cfg = {'regions': {'AP': {'machines': [machine]}}}
        mon = {'node_alerts': {
            'machine_ids': ['worker'], 'groups': [], 'history': [], 'runtime_state': {},
            'rules': [{'id': 'cpu', 'name': 'CPU', 'type': 'resource',
                       'metric': 'cpu', 'op': 'gt', 'threshold': 70,
                       'duration_sec': 0, 'enabled': True}],
        }}
        self.api.get_sessions = Mock(return_value=[])
        self.api._resolve_deploy_targets = Mock(return_value={})
        self.api._ssh_mgr = NS(_node_stats_cmd=Mock(return_value='stats'))
        self.api._quick_shell_on_machine = Mock(return_value={
            'ok': True, 'output': 'command completed without metrics',
            'ssh_connected': True, 'exit_code': 0,
        })
        self.scheduler._notify_node = Mock()
        result = self.scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(result['alerts'], 0)
        self.assertEqual(result['checked'], 0)
        self.assertEqual(result['errors'][0]['stage'], 'parse')
        self.assertTrue(result['errors'][0]['ssh_connected'])
        self.assertIn('SSH 已连接', result['errors'][0]['error'])

    def test_swarm_restart_suppresses_version_change_then_detects_unexpected_task_change(self):
        machine = {'id': 'manager', 'role': 'manager', 'deploy_role': 'manager', 'name': 'manager'}
        cfg = {'regions': {'AP': {'machines': [machine]}}}
        mon = {'node_alerts': {
            'machine_ids': ['manager'], 'groups': [], 'history': [], 'runtime_state': {},
            'rules': [{'id': 'swarm', 'name': 'Swarm restart', 'type': 'swarm_restart',
                       'service_name': 'qc_cloud-app', 'duration_sec': 0, 'enabled': True}],
        }}
        state = {'spec': 1, 'image': 'cloud-app:1', 'task': 'task-a'}
        def shell(_region, _machine, command, _ctx, **_kwargs):
            if 'service inspect' in command:
                return {'ok': True, 'output': json.dumps({'Version': {'Index': state['spec']}, 'Spec': {'TaskTemplate': {'ContainerSpec': {'Image': state['image']}}}})}
            if 'service ps' in command:
                return {'ok': True, 'output': json.dumps({
                    'ID': state['task'], 'Image': state['image'],
                    'DesiredState': 'running', 'CurrentState': 'Running',
                })}
            if 'service ls' in command or 'node ls' in command:
                return {'ok': True, 'output': ''}
            raise AssertionError(command)
        self.api.get_sessions = Mock(return_value=[])
        self.api._resolve_deploy_targets = Mock(return_value={})
        self.api._quick_shell_on_machine = Mock(side_effect=shell)
        self.scheduler._notify_node = Mock()
        with patch('app_scheduler.time.time', return_value=1000):
            self.assertEqual(self.scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        state.update(spec=2, image='cloud-app:2', task='task-b')
        with patch('app_scheduler.time.time', return_value=1060):
            self.assertEqual(self.scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        state['task'] = 'task-c'
        with patch('app_scheduler.time.time', return_value=1500):
            self.assertEqual(self.scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        state['task'] = 'task-d'
        with patch('app_scheduler.time.time', return_value=2000):
            result = self.scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(result['alerts'], 1)
        self.assertEqual(result['hits'][0]['event'], 'Swarm 非版本变更重启')


    def test_monitor_channel_templates_drive_rule_notifications(self):
        self.scheduler._dispatch_ways = Mock()
        mon = {
            'notify': {'accounts': [{'id': 'ding', 'type': 'dingtalk', 'enabled': True}]},
            'node_alerts': {'channel_templates': {'dingtalk': {
                'enabled': True, 'account_id': 'ding', 'title_tpl': '钉钉 {{name}}', 'body_tpl': '{{event}} {{group}}',
            }}},
        }
        hit = {'id': 'r1', 'kind': 'docker_service', 'machine_id': 'm1', 'group': '分组 2',
               'node': 'worker-1', 'region': 'AP', 'service': 'cloud-app', 'event': 'Docker 服务离线',
               'value': '1 台离线', 'threshold': '服务应在线', 'status': '持续离线',
               'rule': {'id': 'r1', 'name': 'Docker 离线', 'channels': ['dingtalk'], 'duration_sec': 300}}
        self.scheduler._notify_node('alice', mon, [hit])
        ways = self.scheduler._dispatch_ways.call_args.args[3]
        vars_map = self.scheduler._dispatch_ways.call_args.args[5]
        self.assertEqual(ways[0]['account_id'], 'ding')
        self.assertEqual(ways[0]['title_tpl'], '钉钉 {{name}}')
        self.assertEqual(vars_map['service'], 'cloud-app')
        self.assertEqual(vars_map['duration'], '5 分钟')

    def test_node_email_uses_html_and_honors_only_the_rule_interval(self):
        mon = {'node_alerts': {}, 'notify': {'accounts': [{'id': 'smtp', 'type': 'email'}], 'templates': [
            {'id': 'html', 'scope': 'node', 'title_tpl': '告警 {{name}}', 'body_tpl': '{{duration}}',
             'email_layout': 'navy', 'email_body_tpl': '<h2>{{title}}</h2><p>{{body}}</p>'},
        ]}}
        hit = {'id': 'rule-interval-email', 'machine_id': 'm1', 'rule': {
            'id': 'rule-interval-email', 'name': '<CPU & 内存>', 'duration_sec': 20, 'cooldown_sec': 60,
            'template_id': 'html', 'notify_ways': [{'account_id': 'smtp'}],
        }}
        for stamp in (10000, 10059, 10060):
            with patch('app_scheduler.time.time', return_value=stamp):
                self.scheduler._notify_node('alice', mon, [hit])
        self.assertEqual(self.api.send_ops_notify.call_count, 2)
        payload = self.api.send_ops_notify.call_args.args[0]
        target, = payload['targets']
        self.assertNotIn('dedup_ttl_sec', payload)
        self.assertEqual(target['body'], '20 秒')
        self.assertEqual(target['body_html'], '<h2>告警 &lt;CPU &amp; 内存&gt;</h2><p>20 秒</p>')
        self.assertEqual(target['email_layout'], 'navy')
        self.assertEqual(target['email_scope'], 'node')
        self.assertTrue(target['email_time'])

    def test_email_and_dingtalk_share_the_rule_repeat_interval(self):
        mon = {'node_alerts': {}, 'notify': {'accounts': [
            {'id': 'smtp', 'type': 'email', 'enabled': True},
            {'id': 'ding', 'type': 'dingtalk', 'enabled': True},
            {'id': 'box', 'type': 'inbox', 'enabled': True},
        ]}}
        hit = {'id': 'shared-interval', 'machine_id': 'm1', 'kind': 'resource', 'metric': 'cpu',
               'rule': {
                   'id': 'shared-interval', 'name': 'CPU', 'duration_sec': 30, 'cooldown_sec': 600,
                   'alert_levels': [{'alert_level': 'important', 'threshold': 80, 'duration_sec': 30}],
                   'channels': ['email', 'dingtalk', 'inbox'],
                   'channel_account_ids': {'email': 'smtp', 'dingtalk': 'ding', 'inbox': 'box'},
               }}
        levels = AppScheduler._resource_alert_levels(hit['rule'])
        self.assertEqual(AppScheduler._node_cooldown_seconds(levels[0]), 600)
        hit['rule'] = levels[0]
        for stamp in (10000, 10599, 10600):
            with patch('app_scheduler.time.time', return_value=stamp):
                self.scheduler._notify_node('alice', mon, [hit])
        sent = [target['type'] for call in self.api.send_ops_notify.call_args_list
                for target in call.args[0]['targets']]
        self.assertEqual(sent, ['email', 'dingtalk', 'inbox', 'email', 'dingtalk', 'inbox'])

    def test_swarm_snapshot_supplies_a_service_signal_without_a_preselected_name(self):
        signal = AppScheduler._swarm_signal_from_snapshot({
            'services': [{'name': 'qc_cloud-app', 'image': 'app:2', 'spec_version': 9,
                          'update_state': '', 'replicas': '1/1'}],
            'tasks': [{'id': 'task-1', 'service': 'qc_cloud-app', 'image': 'app:2', 'desired': 'running'}],
            'nodes': [{'hostname': 'worker1'}],
        }, 'qc_cloud-app')
        self.assertEqual(signal['image'], 'app:2')
        self.assertEqual(signal['spec_version'], 9)
        self.assertIn('task-1|app:2', signal['task_sig'])
        self.assertIsNone(AppScheduler._swarm_signal_from_snapshot({'services': []}, 'missing'))

    def test_docker_service_matching_supports_container_and_compose_names(self):
        match = AppScheduler._node_container_matches
        self.assertTrue(match({'Names': 'cloud-app'}, 'cloud-app'))
        self.assertTrue(match({'Names': 'prod_cloud-app_1'}, 'cloud-app'))
        self.assertTrue(match({'Names': 'random', 'Labels': 'com.docker.compose.service=cloud-app'}, 'cloud-app'))
        self.assertFalse(match({'Names': 'cloud-boss'}, 'cloud-app'))

    def test_docker_collection_failure_is_unknown_instead_of_service_down(self):
        machine = {'id': 'worker', 'role': 'worker', 'name': 'worker-1'}
        cfg = {'regions': {'AP': {'machines': [machine]}}}
        mon = {'node_alerts': {
            'machine_ids': ['worker'], 'groups': [], 'history': [], 'runtime_state': {},
            'rules': [{'id': 'docker', 'name': 'Docker down', 'type': 'docker_service',
                       'service_name': 'cloud-app', 'duration_sec': 0, 'enabled': True}],
        }}
        self.api.get_sessions = Mock(return_value=[])
        self.api._resolve_deploy_targets = Mock(return_value={})
        self.api._quick_shell_on_machine = Mock(return_value={'ok': False, 'error': 'SSH timeout'})
        self.scheduler._notify_node = Mock()
        result = self.scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(result['alerts'], 0)
        self.assertEqual(len(result['errors']), 1)
        self.scheduler._notify_node.assert_not_called()


    def test_swarm_relative_current_state_text_does_not_look_like_a_restart(self):
        machine = {'id': 'manager', 'role': 'manager', 'deploy_role': 'manager', 'name': 'manager'}
        cfg = {'regions': {'AP': {'machines': [machine]}}}
        mon = {'node_alerts': {
            'machine_ids': ['manager'], 'groups': [], 'history': [], 'runtime_state': {},
            'rules': [{'id': 'swarm', 'name': 'Swarm restart', 'type': 'swarm_restart',
                       'service_name': 'qc_cloud-app', 'exclude_version_change': True, 'enabled': True}],
        }}
        current_state = {'text': 'Running 1 minute ago'}
        def shell(_region, _machine, command, _ctx, **_kwargs):
            if 'service inspect' in command:
                return {'ok': True, 'output': json.dumps({'Version': {'Index': 1}, 'Spec': {'TaskTemplate': {'ContainerSpec': {'Image': 'cloud-app:1'}}}})}
            return {'ok': True, 'output': 'task-a|cloud-app:1|' + current_state['text']}
        self.api.get_sessions = Mock(return_value=[])
        self.api._resolve_deploy_targets = Mock(return_value={})
        self.api._quick_shell_on_machine = Mock(side_effect=shell)
        self.scheduler._notify_node = Mock()
        with patch('app_scheduler.time.time', return_value=1000):
            self.assertEqual(self.scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        current_state['text'] = 'Running 2 minutes ago'
        with patch('app_scheduler.time.time', return_value=1060):
            self.assertEqual(self.scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        self.scheduler._notify_node.assert_not_called()


class NotificationDedupTests(unittest.TestCase):
    def test_smtp_sends_html_as_an_alternative_and_keeps_plain_mail_compatible(self):
        from email import message_from_string, policy
        api = AppAPI.__new__(AppAPI)
        target = {'type': 'email', 'title': '节点告警', 'body': '纯文本内容', 'account': {
            'smtp_host': 'smtp.example.invalid', 'from_addr': 'ops@example.invalid', 'to_addrs': 'oncall@example.invalid',
        }}
        with patch('smtplib.SMTP_SSL') as smtp, patch('main.ops_notify_log_append'):
            for html in ('<p>告警正文</p>', ''):
                result = api.send_ops_notify({'targets': [{**target, 'body_html': html}]}, 'alice')
                self.assertEqual(result['sent'], ['email'])
                mime = smtp.return_value.__enter__.return_value.sendmail.call_args.args[2]
                message = message_from_string(mime, policy=policy.default)
                self.assertEqual(message.get_body(preferencelist=('plain',)).get_content().strip(), '纯文本内容')
                html_part = message.get_body(preferencelist=('html',))
                self.assertIsNotNone(html_part)
                rendered = html_part.get_content()
                self.assertIn(html or '纯文本内容', rendered)
                self.assertIn('本邮件由 CloudDeploy 运维平台自动发送，请勿回复', rendered)

    def test_smtp_applies_the_email_layout_without_replacing_the_body(self):
        from email import message_from_string, policy
        api = AppAPI.__new__(AppAPI)
        target = {'type': 'email', 'title': '节点 <告警>', 'body': '第一行 &\n第二行 <检查>',
                  'email_scope': 'node', 'email_time': '2026-11-26 10:00:00', 'account': {
                      'smtp_host': 'smtp.example.invalid', 'from_addr': 'ops@example.invalid',
                      'to_addrs': 'oncall@example.invalid',
                  }}
        custom_html = '<p><strong>修复指南</strong></p>'
        cases = [
            ('clean', custom_html, custom_html),
            ('navy', custom_html, custom_html),
            ('warm', '', '第一行 &amp;<br>第二行 &lt;检查&gt;'),
        ]
        with patch('smtplib.SMTP_SSL') as smtp, patch('main.ops_notify_log_append'):
            for layout, custom_body, expected_body in cases:
                with self.subTest(layout=layout):
                    result = api.send_ops_notify({'targets': [
                        {**target, 'email_layout': layout, 'body_html': custom_body},
                    ]}, 'alice')
                    self.assertEqual(result['sent'], ['email'])
                    mime = smtp.return_value.__enter__.return_value.sendmail.call_args.args[2]
                    message = message_from_string(mime, policy=policy.default)
                    self.assertEqual(message.get_body(('plain',)).get_content().strip(), target['body'])
                    html = message.get_body(('html',)).get_content()
                    for expected in ('background:#f6f7f9', '节点 &lt;告警&gt;',
                                     target['email_time'], expected_body,
                                     '本邮件由 CloudDeploy 运维平台自动发送，请勿回复'):
                        self.assertIn(expected, html)
                    self.assertNotIn('节点监控', html)

    def test_smtp_embeds_the_logo_and_renders_the_icon(self):
        import base64
        from email import message_from_string, policy
        png = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8'
               '/x8AAwMCAO+aB1sAAAAASUVORK5CYII=')
        api = AppAPI.__new__(AppAPI)
        target = {'type': 'email', 'title': '证书预警', 'body': '还有 5 天',
                  'email_icon': 'warning', 'email_logo': f'data:image/png;base64,{png}', 'email_scope': 'ssl',
                  'account': {'smtp_host': 'smtp.example.invalid', 'from_addr': 'ops@example.invalid',
                              'to_addrs': 'oncall@example.invalid'}}
        with patch('smtplib.SMTP_SSL') as smtp, patch('main.ops_notify_log_append'):
            result = api.send_ops_notify({'targets': [target]}, 'alice')
            self.assertEqual(result['sent'], ['email'])
            mime = smtp.return_value.__enter__.return_value.sendmail.call_args.args[2]
        message = message_from_string(mime, policy=policy.default)
        self.assertEqual(message.get_body(('plain',)).get_content().strip(), '还有 5 天')
        [image] = [part for part in message.walk() if part.get_content_type() == 'image/png']
        self.assertEqual(image.get_payload(decode=True), base64.b64decode(png))
        self.assertEqual(image.get_content_disposition(), 'inline')
        html = message.get_body(('html',)).get_content()
        self.assertIn('src="cid:' + image['Content-ID'][1:-1] + '"', html)
        self.assertNotIn('⚠ &nbsp;证书预警', html)

    def test_server_inbox_does_not_apply_channel_cooldown(self):
        store = MemoryConfig()
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = store
        api._config_update_lock = threading.RLock()
        payload = {
            'targets': [{
                'type': 'inbox', 'title': 'SSL 告警', 'body': '8 个证书',
                'account': {'id': 'acc_inbox', 'type': 'inbox', 'name': '站内信'},
            }],
            'kind': 'ssl', 'level': 'warn',
            'dedup_key': 'sslrule:alice:shared-client-test',
        }

        first = api.send_ops_notify(payload, 'alice')
        second = api.send_ops_notify(payload, 'alice')

        self.assertTrue(first['ok'])
        self.assertEqual(first['sent'], ['inbox'])
        self.assertTrue(second['ok'])
        self.assertEqual(second['sent'], ['inbox'])
        self.assertEqual(len(store.prefs['alice']['ops_monitor']['inbox']), 2)


class LogCenterAccessTests(unittest.TestCase):
    def test_loki_and_business_log_grants_are_independent(self):
        cfg = {'users': [{'id': 'alice', 'role_id': 'r'}],
               'roles': [{'id': 'r', 'perms': ['logs'], 'actions': {
                   'logs': ['read', 'log_sources_configured', 'loki']}}]}
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'logs', 'loki'))
        self.assertFalse(web_server._web_has_action(cfg, 'alice', 'logs', 'business'))
        self.assertNotIn('business', AppAPI._bastion_user_menu_actions(cfg, 'alice', 'logs'))
        self.assertEqual(web_server._web_rpc_action_policy('query_business_file_logs'), ('logs', 'business'))
        cfg['roles'][0]['actions']['logs'] = ['read', 'log_sources_configured', 'business']
        self.assertFalse(web_server._web_has_action(cfg, 'alice', 'logs', 'loki'))
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'logs', 'business'))
        cfg['roles'][0]['actions']['logs'] = ['read']
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'logs', 'loki'))
        self.assertTrue(web_server._web_has_action(cfg, 'alice', 'logs', 'business'))

    def test_clear_removes_persisted_actor_logs_without_clearing_another_account(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = {'global': {'log_path': directory}, 'users': [
                {'id': 'alice', 'login': 'alice', 'name': '同名'}, {'id': 'bob', 'login': 'bob', 'name': '同名'}]}
            logs = main.LogManager()
            logs.write(cfg, 'INFO', '日志', 'alice private record', actor_id='alice')
            logs.write(cfg, 'INFO', '日志', 'bob private record', actor_id='bob')
            shared = Path(directory) / 'app.log'
            shared.write_text('\n'.join(json.dumps(row) for row in (
                {'actor_id': 'alice', 'actor': 'alice#alice', 'action': 'alice legacy'},
                {'actor_id': 'bob', 'actor': 'alice', 'action': 'bob legacy'},
            ))+'\n', encoding='utf-8')
            self.assertEqual(logs.clear(cfg, 'alice'), 2)
            self.assertEqual(logs.read_recent(cfg, user_id='alice'), [])
            self.assertNotIn('alice legacy', shared.read_text(encoding='utf-8'))
            self.assertIn('bob legacy', shared.read_text(encoding='utf-8'))
            self.assertIn('bob private record', '\n'.join(logs.read_recent(cfg, user_id='bob')))


class SessionTests(unittest.TestCase):
    def test_web_login_form_is_visible_before_startup_for_missing_and_expired_sessions(self):
        from pathlib import Path
        from types import SimpleNamespace
        import web_server

        html = (Path(__file__).resolve().parents[1] / 'frontend' / 'index.html').read_bytes()
        handler = SimpleNamespace(headers={})
        initial = web_server._web_initial_login_page(handler, html)
        self.assertIn(b'class="app-booting login-initial"', initial)
        self.assertIn(b'class="auth-gate show" id="auth-gate" aria-hidden="false"', initial)
        handler.headers = {'Cookie': 'cdp_session=fixture-login'}
        for expires_at, visible in ((99, True), (101, False)):
            with patch.object(web_server.time, 'time', return_value=100), patch.dict(
                web_server._WEB_SESSIONS, {'fixture-login': {'expires_at': expires_at}}, clear=True
            ):
                rendered = web_server._web_initial_login_page(handler, html)
            self.assertEqual(b'class="app-booting login-initial"' in rendered, visible)

    def test_delete_oci_conflict_is_success_for_already_terminating_but_not_active(self):
        class ConflictError(RuntimeError):
            status = 409

        mgr = BastionManager(Mock())
        client = NS(delete_session=Mock(side_effect=ConflictError()), get_session=Mock())
        cfg = {'regions': {'AP': {'name': 'AP'}}, 'users': [{'id': 'alice'}]}
        sdk = NS(retry=NS(NoneRetryStrategy=lambda: None))
        with patch('main.HAS_OCI', True), patch('main.oci', sdk, create=True), \
             patch.object(mgr, '_resolve_oci_region', return_value='ap-singapore-1'), \
             patch.object(mgr, '_create_bastion_client', return_value=(client, '')):
            client.get_session.return_value = NS(data=NS(lifecycle_state='DELETING'))
            result = mgr.delete(cfg, 'AP', 'session', user_id='alice')
            self.assertTrue(result['ok'], result)
            self.assertTrue(result['already_inactive'])
            client.get_session.return_value = NS(data=NS(lifecycle_state='ACTIVE'))
            self.assertFalse(mgr.delete(cfg, 'AP', 'session', user_id='alice')['ok'])
    def test_real_ttl_not_requested_ttl_or_import_time(self):
        created = datetime.now(timezone.utc) - timedelta(minutes=50)
        remote = NS(id='sid', time_created=created, session_ttl_in_seconds=3600, target_resource_details=NS(), ssh_metadata={}, lifecycle_state='ACTIVE')
        row = session_record(remote, 'AP', {'role': 'manager'}, {}, {'id': 'alice'})
        self.assertEqual(datetime.fromisoformat(row['expire_time']), created + timedelta(hours=1))
        self.assertTrue(AppAPI._session_is_alive(row))
        self.assertFalse(AppAPI._session_is_alive({'expire_time': 'not-a-date'}))
        self.assertFalse(AppAPI._session_is_alive(dict(row, lifecycle_state='DELETED')))

    def test_empty_cache_index_does_not_resurrect_role_files(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'sessions.json').write_text('[]')
            cache = SessionCacheManager();cache.resolve_dir = lambda *_: directory
            cache._load_from_role_files = Mock(return_value=[{'id': 'stale'}])
            self.assertEqual(cache.load({}, 'alice'), [])
            cache._load_from_role_files.assert_not_called()


    def test_renewal_failure_preserves_working_session(self):
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = MemoryConfig();api._L = Mock()
        api._bastion_mgr = NS(create=Mock(return_value={'ok': False, 'error': 'quota'}), delete=Mock())
        api._sess_cache = NS(update=Mock())
        result = api._request_bastion_sync_body('AP', 'manager', 'alice', {'id': 'alice'}, 'Alice', True, cfg={})
        self.assertFalse(result['ok']);api._bastion_mgr.delete.assert_not_called();api._sess_cache.update.assert_not_called()

    def test_discovery_requires_owner_and_matching_ssh_key(self):
        target = NS(target_resource_id='machine', target_resource_operating_system_user_name='ubuntu')
        created = datetime.now(timezone.utc) - timedelta(minutes=50)
        def session(sid, key='ssh-rsa AAA', ttl=3600):
            return NS(id=sid, lifecycle_state='ACTIVE', target_resource_details=target, time_created=created, session_ttl_in_seconds=ttl, key_details=NS(public_key_content=key), ssh_metadata={})
        sessions = [session('known'),session('other'),session('wrong-key','ssh-rsa BBB'),session('expired',ttl=60),session('wrong-user')]
        sessions[-1].target_resource_details = NS(target_resource_id='machine',target_resource_operating_system_user_name='opc')
        client = NS(list_sessions=Mock(return_value=NS(data=sessions)), get_session=lambda sid: NS(data=next(s for s in sessions if s.id==sid)), get_bastion=Mock(return_value=NS(data=NS(compartment_id='comp'))))
        sdk = NS(pagination=NS(list_call_get_all_results=lambda method,*a,**kw: method(*a,**kw)))
        manager = NS(_resolve_oci_region=lambda *_:'ap-region', _create_bastion_client=lambda *_,**kw:(client,'user:alice'), _pub_key=lambda *_:'ssh-rsa AAA comment', _short_error=str)
        cfg={'regions':{'AP':{'bastion_ocid':'bas','key_file':'key','machines':[{'role':'manager','machine_ocid':'machine','ip':'10.0.0.1'}]}}}
        cached=[{'region':'AP','session_ocid':s.id,'owner_user_id':'alice'} for s in sessions if s.id!='other']
        with patch('bastion_sessions._owned_audit_ids',return_value=set()):
            result=discover_sessions(sdk,manager,cfg,'AP',{'id':'alice','user_ocid':'user'},cached)
        self.assertEqual([s['session_ocid'] for s in result['sessions']],['known'])
        self.assertTrue(result['warnings'])

    def test_audit_additional_details_identifies_only_selected_principal(self):
        def event(principal, sid):
            return NS(data=NS(event_name='CreateSession', identity=NS(principal_id=principal),
                             resource_id='bastion', additional_details={'sessionId':sid},
                             response=NS(status='200', payload={})))
        audit=NS(list_events=Mock(return_value=NS(data=[event('user-alice','ocid1.bastionsession.owned'),event('other','ocid1.bastionsession.other')])))
        sdk=NS(audit=NS(AuditClient=lambda cfg:audit),pagination=NS(list_call_get_all_results=lambda method,*args,**kw:method(*args,**kw)))
        manager=NS(_build_oci_config=lambda *_:{})
        owned=_owned_audit_ids(sdk,manager,{'user_ocid':'user-alice'},'region','compartment',datetime.now(timezone.utc)-timedelta(hours=2))
        self.assertEqual(owned,{'ocid1.bastionsession.owned'})
        start,end=audit.list_events.call_args.args[1:]
        self.assertEqual(start.second,0);self.assertEqual(end.second,0)

    def test_audit_reuses_list_client_profile_and_signer_without_manual_key(self):
        event = NS(data=NS(event_name='CreateSession', identity=NS(principal_id='user-alice'),
                           resource_id='ocid1.bastionsession.owned', response=NS(status='200')))
        audit = NS(list_events=Mock(return_value=NS(data=[event])))
        factory = Mock(return_value=audit)
        sdk = NS(audit=NS(AuditClient=factory), pagination=NS(list_call_get_all_results=lambda method,*args,**kw:method(*args,**kw)))
        config = {'user':'user-alice', 'region':'ap-region', 'key_file':'profile.pem'}
        signer = object()
        client = NS(base_client=NS(config=config, signer=signer))
        manager = NS(_build_oci_config=Mock(side_effect=ValueError('key_file 未配置')))
        owned = _owned_audit_ids(sdk, manager, {'user_ocid':'user-alice'}, 'ap-region', 'comp', datetime.now(timezone.utc), client)
        self.assertEqual(owned, {'ocid1.bastionsession.owned'})
        manager._build_oci_config.assert_not_called()
        factory.assert_called_once_with(config, signer=signer)
        self.assertIsNot(factory.call_args.args[0], config)

    def test_audit_rejects_profile_for_another_user(self):
        factory = Mock()
        client = NS(base_client=NS(config={'user':'another-user'}, signer=object()))
        with self.assertRaisesRegex(ValueError, '身份与当前用户不符'):
            _owned_audit_ids(NS(audit=NS(AuditClient=factory)), NS(), {'user_ocid':'user-alice'}, 'region', 'comp', datetime.now(timezone.utc), client)
        factory.assert_not_called()

    def test_audit_denied_does_not_import_unknown_or_drop_verified_session(self):
        target = NS(target_resource_id='machine', target_resource_operating_system_user_name='ubuntu')
        created = datetime.now(timezone.utc)-timedelta(minutes=20)
        sessions = [NS(id=sid, lifecycle_state='ACTIVE', target_resource_details=target, time_created=created,
                       session_ttl_in_seconds=3600, key_details=NS(public_key_content='ssh-rsa AAA'), ssh_metadata={})
                    for sid in ('known', 'unknown')]
        client = NS(list_sessions=Mock(return_value=NS(data=sessions)),
                    get_session=lambda sid:NS(data=next(s for s in sessions if s.id==sid)),
                    get_bastion=Mock(return_value=NS(data=NS(compartment_id='comp'))))
        sdk = NS(pagination=NS(list_call_get_all_results=lambda method,*args,**kw:method(*args,**kw)))
        manager = NS(_resolve_oci_region=lambda *_:'region', _create_bastion_client=lambda *_,**kw:(client,'profile:AP'),
                     _pub_key=lambda *_:'ssh-rsa AAA', _short_error=str)
        cfg = {'regions':{'AP':{'bastion_ocid':'bas', 'machines':[{'role':'manager','machine_ocid':'machine'}]}}}
        denied = RuntimeError('NotAuthorizedOrNotFound');denied.status=403
        with patch('bastion_sessions._owned_audit_ids', side_effect=denied) as lookup:
            result = discover_sessions(sdk, manager, cfg, 'AP', {'id':'alice','user_ocid':'user-alice'},
                                       [{'region':'AP','session_ocid':'known','owner_user_id':'alice'}])
        self.assertIs(lookup.call_args.args[-1], client)
        self.assertEqual([s['id'] for s in result['sessions']], ['known'])
        self.assertEqual(result['issues'][0]['code'], 'audit_access')
        self.assertIn('read audit-events', result['issues'][0]['action'])
        self.assertEqual(result['skipped_count'], 1)
        self.assertEqual(result['auth_source'], 'profile:AP')
        self.assertEqual(result['issues'][-1]['severity'], 'info')

    def test_unverified_sessions_are_informational_and_do_not_require_ssh_key(self):
        summary = NS(id='unknown', lifecycle_state='ACTIVE', target_resource_details=NS(target_resource_id='machine'), time_created=datetime.now(timezone.utc))
        client = NS(list_sessions=lambda *_,**kw:NS(data=[summary]), get_session=Mock(),
                    get_bastion=lambda *_:NS(data=NS(compartment_id='comp')))
        manager = NS(_resolve_oci_region=lambda *_:'region', _create_bastion_client=lambda *_,**kw:(client,'profile:AP'),
                     _pub_key=Mock(side_effect=AssertionError('No owned candidate needs a key')), _short_error=str)
        sdk = NS(pagination=NS(list_call_get_all_results=lambda method,*args,**kw:method(*args,**kw)))
        cfg = {'regions':{'AP':{'bastion_ocid':'bas','machines':[{'role':'manager','machine_ocid':'machine'}]}}}
        with patch('bastion_sessions._owned_audit_ids', return_value=set()):
            result = discover_sessions(sdk, manager, cfg, 'AP', {'id':'alice','user_ocid':'user-alice'}, [], include_unverified=False)
        self.assertEqual(result['sessions'], [])
        self.assertEqual([i['severity'] for i in result['issues']], ['info'])
        manager._pub_key.assert_not_called();client.get_session.assert_not_called()

    def test_renewal_replaces_preferred_session_without_deleting_other_sessions(self):
        future=datetime.now(timezone.utc)+timedelta(hours=1)
        rows=[{'id':'long','session_ocid':'long','region':'AP','role':'manager','expire_time':future.isoformat(),
               'preferred_for_machine':True,'local_applied_by_id':'bob','ownership_verified':'created'},
              {'id':'short','session_ocid':'short','region':'AP','role':'manager','expire_time':(future-timedelta(minutes=20)).isoformat(),
               'local_applied_by_id':'alice','ownership_verified':'created'},
              {'id':'shorter','session_ocid':'shorter','region':'AP','role':'manager','expire_time':(future-timedelta(minutes=25)).isoformat(),
               'local_applied_by_id':'alice','ownership_verified':'created'}]
        api=AppAPI.__new__(AppAPI);api._L=Mock()
        remote={'id':'new','bastion_session_id':'new','region':'AP','role':'manager','expire_time':(future+timedelta(hours=1)).isoformat()}
        api._bastion_mgr=NS(create=Mock(return_value={'ok':True,'session':remote}),delete=Mock(return_value={'ok':True}))
        api._sess_cache=NS(update=lambda cfg,uid,change: rows.__setitem__(slice(None),change(rows)))
        result=api._request_bastion_sync_body('AP','manager','alice',{'id':'alice'},'Alice',True,cfg={
            'users':[{'id':'alice','role_id':'ops','enabled':True}],
            'roles':[{'id':'ops','perms':[]}],
            'regions':{'AP':{'machines':[{'role':'manager','visibility':'public'}]}},
        })
        self.assertTrue(result['ok']);self.assertEqual({r['session_ocid'] for r in rows},{'new','long'})
        self.assertEqual(result['replaced_session_ids'],['short','shorter'])
        self.assertEqual([call.args[2] for call in api._bastion_mgr.delete.call_args_list],['short','shorter'])
        api._bastion_mgr.delete.reset_mock()
        rows[:] = [r for r in rows if r['session_ocid'] == 'long']
        rows[0]['preferred_for_machine'] = True
        result=api._request_bastion_sync_body('AP','manager','alice',{'id':'alice'},'Alice',True,cfg={
            'users':[{'id':'alice','role_id':'ops','enabled':True}],
            'roles':[{'id':'ops','perms':[]}],
            'regions':{'AP':{'machines':[{'role':'manager','visibility':'public'}]}},
        })
        self.assertTrue(result['ok']);self.assertEqual({r['session_ocid'] for r in rows},{'long','new'})
        self.assertEqual([r['id'] for r in rows if r.get('preferred_for_machine')],['new'])
        api._bastion_mgr.delete.assert_not_called()

    def test_sync_pins_longest_fallback_only_after_personal_or_pinned_session_expires(self):
        cfg=MemoryConfig()
        cfg.config['regions']={'AP':{'bastion_ocid':'ap','machines':[{'role':'manager','visibility':'public'}]}}
        api=AppAPI.__new__(AppAPI);api._cfg_mgr=cfg;api._bastion_mgr=NS(_short_error=str)
        api._bastion_sync_cache={};api._bastion_user_locks={};api._bastion_user_locks_guard=threading.Lock()
        now=datetime.now(timezone.utc)
        def session(sid, minutes, **extra):
            return {'id':sid,'session_ocid':sid,'region':'AP','role':'manager','lifecycle_state':'ACTIVE',
                    'expire_time':(now+timedelta(minutes=minutes)).isoformat(),**extra}
        own=session('own',10,ownership_verified='created',local_applied_by_id='alice')
        first=session('first',60,ownership_verified='created',local_applied_by_id='bob',preferred_for_machine=True)
        later=session('later',120,ownership_verified='audit',applied_by_id='alice')
        rows=[first]
        def update(config,user,change):
            rows[:]=change(rows)
            return deepcopy(rows)
        api._sess_cache=NS(load=lambda *_:deepcopy(rows),update=update)
        remote=Mock(side_effect=[{'sessions':[own,first]}, {'sessions':[first]},
                                 {'sessions':[first,later]}, {'sessions':[later], 'remote_sessions':[
                                     {'id':'first','lifecycle_state':'DELETED','usable':False}]}])
        with patch('main.HAS_OCI',True),patch('main.oci',NS(),create=True),\
             patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'),\
             patch('bastion_sessions.discover_sessions',remote):
            for expected in ('own','first','first','later'):
                if expected == 'first' and remote.call_count == 1:
                    next(row for row in rows if row['id']=='own')['expire_time']=now.isoformat()
                result=api.sync_bastion_sessions('AP','alice',True)
                self.assertTrue(result['ok'],result.get('error'))
                self.assertEqual([row['id'] for row in result['sessions'] if row.get('preferred_for_machine')],[expected])

    def test_partial_sync_keeps_failed_region_and_reports_errors(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig()
        store.config['regions']={'AP':{'bastion_ocid':'ap','machines':[{'role':'manager','visibility':'public'}]},
                                 'EU':{'bastion_ocid':'eu','machines':[{'role':'manager','visibility':'public'}]}}
        api._cfg_mgr=store;api._bastion_mgr=NS(_short_error=str)
        api._bastion_discovery_lock=threading.RLock();api._bastion_sync_cache={}
        api._bastion_user_locks={};api._bastion_user_locks_guard=threading.Lock()
        future=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
        old=[{'id':'old-ap','region':'AP','role':'manager','lifecycle_state':'ACTIVE','expire_time':future},
             {'id':'old-eu','region':'EU','role':'manager','lifecycle_state':'ACTIVE','expire_time':future}]
        cache=NS(load=lambda *_:deepcopy(old))
        def update(cfg,uid,change): old[:]=change(old);return deepcopy(old)
        cache.update=update;api._sess_cache=cache
        deadlines=[]
        def discover(sdk,mgr,cfg,region,user,cached,**options):
            deadlines.append(options.get('deadline'))
            if region=='EU':raise RuntimeError('network error')
            return {'sessions':[{'id':'new-ap','region':'AP','role':'manager'}], 'warnings':[], 'issues':[{'code':'unverified','severity':'info','message':'1 个会话未确认'}], 'skipped_count':1, 'auth_source':'profile:AP'}
        with patch('main.HAS_OCI',True),patch('main.oci',NS(),create=True),patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'),patch('bastion_sessions.discover_sessions',side_effect=discover):
            result=api.sync_bastion_sessions('', 'alice', True)
        self.assertTrue(result['partial']);self.assertEqual({r['id'] for r in old},{'new-ap','old-ap','old-eu'})
        existing=next(r for r in old if r['id']=='old-ap')
        self.assertEqual(existing['lifecycle_state'],'ACTIVE')
        self.assertEqual(result['invalidated_count'],0)
        self.assertIn('network error',result['error'])
        self.assertNotIn('local_remote_mismatch',[i.get('code') for i in result['issues']])
        self.assertEqual(result['skipped_count'],1)
        self.assertEqual(result['region_results'][0]['auth_source'],'profile:AP');self.assertEqual(result['region_results'][0]['invalidated_count'],0)
        self.assertTrue(all(isinstance(value,float) for value in deadlines));self.assertGreaterEqual(result['duration_ms'],0)

    def test_automatic_sync_keeps_recent_apply_when_active_list_temporarily_omits_it(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig()
        store.config['regions']={'AP':{'bastion_ocid':'ap','machines':[
            {'role':'worker1','visibility':'public'},{'role':'worker2','visibility':'public'}]}}
        api._cfg_mgr=store;api._bastion_mgr=NS(_short_error=str)
        api._bastion_sync_cache={};api._bastion_user_locks={};api._bastion_user_locks_guard=threading.Lock()
        now=datetime.now(timezone.utc)
        expiry=(now+timedelta(hours=2,minutes=58)).isoformat()
        rows=[{'id':role,'session_ocid':role,'region':'AP','role':role,'lifecycle_state':'ACTIVE',
               'create_time':(now-timedelta(minutes=2)).isoformat(),'expire_time':expiry,
               'local_request_id':role,'ownership_verified':'created','local_applied_by_id':'alice'}
              for role in ('worker1','worker2')]
        def update(cfg,uid,change):
            rows[:]=change(rows)
            return deepcopy(rows)
        api._sess_cache=NS(load=lambda *_:deepcopy(rows),update=update)
        with patch('main.HAS_OCI',True),patch('main.oci',NS(),create=True),\
             patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'),\
             patch('bastion_sessions.discover_sessions',return_value={'sessions':[rows[1]]}):
            result=api.sync_bastion_sessions('AP','alice',True)
        self.assertEqual(result['invalidated_count'],0)
        self.assertEqual({row['id']:row['lifecycle_state'] for row in result['sessions']},
                         {'worker1':'ACTIVE','worker2':'ACTIVE'})
        self.assertTrue(all(row['expire_time']==expiry for row in result['sessions']))

    def test_sync_timeout_preserves_region_cache_and_reports_bounded_failure(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig();store.config['regions']={'AP':{'bastion_ocid':'ap','machines':[{'role':'manager','visibility':'public'}]}}
        api._cfg_mgr=store;api._bastion_mgr=NS(_short_error=str);api._bastion_discovery_lock=threading.RLock();api._bastion_sync_cache={}
        api._bastion_user_locks={};api._bastion_user_locks_guard=threading.Lock()
        rows=[{'id':'old-ap','region':'AP','role':'manager'}]
        cache=NS(load=lambda *_:deepcopy(rows))
        def update(cfg,uid,change): rows[:]=change(rows);return deepcopy(rows)
        cache.update=update;api._sess_cache=cache
        def timeout(*args,**options):
            self.assertIsInstance(options.get('deadline'),float)
            raise TimeoutError('OCI read timed out')
        with patch('main.HAS_OCI',True),patch('main.oci',NS(),create=True),patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'),patch('bastion_sessions.discover_sessions',side_effect=timeout):
            result=api.sync_bastion_sessions('AP','alice',True)
        self.assertFalse(result['ok']);self.assertTrue(result['timed_out']);self.assertEqual(rows,[{'id':'old-ap','region':'AP','role':'manager'}])
        self.assertEqual(result['issues'][0]['code'],'region_timeout');self.assertTrue(result['region_results'][0]['timed_out'])

    def test_second_sync_returns_busy_instead_of_waiting_for_discovery_lock(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig();store.config['regions']={'AP':{'bastion_ocid':'ap','machines':[{'role':'manager','visibility':'public'}]}}
        busy_lock=NS(acquire=Mock(return_value=False))
        api._cfg_mgr=store;api._bastion_user_locks={'alice':busy_lock};api._bastion_user_locks_guard=threading.Lock()
        api._bastion_sync_cache={}
        api._sess_cache=NS(load=Mock(return_value=[{'id':'cached','region':'AP','role':'manager'}]));api._bastion_confirmation_candidates={'alice':[{'id':'pending','region':'AP','role':'manager'}]}
        with patch('main.HAS_OCI',True):result=api.sync_bastion_sessions('AP','alice',True)
        self.assertFalse(result['ok']);self.assertTrue(result['busy']);self.assertEqual(result['sessions'],[{'id':'cached','region':'AP','role':'manager'}])
        busy_lock.acquire.assert_called_once_with(timeout=2)

    def test_deleting_remote_mismatch_session_only_cleans_local_invalid_record(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig();store.config['regions']={'AP':{'machines':[{'role':'manager','visibility':'public'}]}};api._cfg_mgr=store;api._L=Mock();api._bastion_sync_cache={('alice','AP'):object()}
        request_config=store.load()
        api._cfg_mgr=NS(load=Mock(side_effect=AssertionError('Web deletion already has a verified config snapshot')))
        rows=[{'id':'missing','session_ocid':'missing','region':'AP','role':'manager','lifecycle_state':'INVALID','invalid_reason':'远程同步未匹配到该本地会话'}]
        cache=NS(load=lambda *_:deepcopy(rows))
        def purge(cfg,uid,should_remove):
            removed=[row for row in rows if should_remove(row)]
            rows[:]=[row for row in rows if row not in removed]
            return deepcopy(rows),removed
        cache.purge=purge;api._sess_cache=cache;api._bastion_mgr=NS(delete=Mock())
        result=api.delete_bastion_session('AP','missing','alice',base_cfg=request_config)
        self.assertTrue(result['ok']);self.assertTrue(result['local_only']);self.assertEqual(rows,[])
        api._bastion_mgr.delete.assert_not_called();self.assertEqual(api._bastion_sync_cache,{})

    def test_deleting_expired_session_only_cleans_local_record(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig();store.config['regions']={'AP':{'machines':[{'role':'worker','visibility':'public'}]}};api._cfg_mgr=store;api._L=Mock();api._bastion_sync_cache={('alice','AP'):object()}
        past=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()
        rows=[{'id':'expired','session_ocid':'expired','region':'AP','role':'worker','lifecycle_state':'ACTIVE','expire_time':past}]
        cache=NS(load=lambda *_:deepcopy(rows))
        def purge(cfg,uid,should_remove):
            removed=[row for row in rows if should_remove(row)]
            rows[:]=[row for row in rows if row not in removed]
            return deepcopy(rows),removed
        cache.purge=purge
        api._sess_cache=cache;api._bastion_mgr=NS(delete=Mock())
        result=api.delete_bastion_session('AP','expired','alice')
        self.assertTrue(result['ok']);self.assertTrue(result['local_only']);self.assertEqual(result['reason'],'expired_or_invalid')
        self.assertEqual(rows,[]);api._bastion_mgr.delete.assert_not_called()

    def test_cleanup_expired_sessions_can_be_scoped_to_machine(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig();store.config['regions']={'AP':{'machines':[{'role':'worker','visibility':'public'}]},'EU':{'machines':[{'role':'worker','visibility':'public'}]}};api._cfg_mgr=store;api._L=Mock();api._bastion_sync_cache={('alice','AP'):object()}
        past=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat();future=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
        rows=[{'id':'ap-old','region':'AP','role':'worker','expire_time':past},
              {'id':'ap-live','region':'AP','role':'worker','expire_time':future},
              {'id':'eu-old','region':'EU','role':'worker','expire_time':past}]
        def purge(config,uid,should_remove):
            self.assertEqual(uid,'alice')
            removed=[row for row in rows if should_remove(row)]
            rows[:]=[row for row in rows if row not in removed]
            return deepcopy(rows),removed
        api._sess_cache=NS(purge=purge)
        result=api.cleanup_expired_bastion_sessions('AP','worker','alice')
        self.assertEqual(result['removed'],1);self.assertEqual({r['id'] for r in rows},{'ap-live','eu-old'})
        self.assertEqual(api._bastion_sync_cache,{})

    def test_confirmed_remote_expiry_hides_the_session_and_preserves_its_expiry_for_cleanup(self):
        api=AppAPI.__new__(AppAPI);store=MemoryConfig();store.config['regions']={'AP':{'bastion_ocid':'ap','machines':[{'role':'manager','visibility':'public'}]}}
        api._cfg_mgr=store;api._bastion_mgr=NS(_short_error=str);api._bastion_discovery_lock=threading.RLock();api._bastion_sync_cache={}
        api._bastion_user_locks={};api._bastion_user_locks_guard=threading.Lock()
        past=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        rows=[{'id':'old-ap','session_ocid':'old-ap','region':'AP','role':'manager','lifecycle_state':'ACTIVE',
               'expire_time':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}]
        cache=NS(load=lambda *_:deepcopy(rows))
        def update(cfg,uid,change): rows[:]=change(rows);return deepcopy(rows)
        cache.update=update;api._sess_cache=cache
        discovery={'sessions':[],'warnings':[],'issues':[],'skipped_count':0,'auth_source':'profile:AP',
                   'remote_count':1,'remote_sessions':[{'id':'old-ap','lifecycle_state':'ACTIVE','expire_time':past,'usable':False}]}
        with patch('main.HAS_OCI',True),patch('main.oci',NS(),create=True),patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'),patch('bastion_sessions.discover_sessions',return_value=discovery):
            result=api.sync_bastion_sessions('AP','alice',True)
        self.assertEqual(result['invalidated_count'],0)
        self.assertEqual(result['sessions'],[])
        self.assertEqual(rows[0]['lifecycle_state'],'EXPIRED')
        self.assertEqual(rows[0]['expire_time'],past)
        self.assertFalse(rows[0]['preferred_for_machine'])


class BastionVisibilityAccessTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            'users': [
                {'id': 'alice', 'role_id': 'ops', 'group_ids': ['ops-a'], 'enabled': True},
                {'id': 'bob', 'role_id': 'ops', 'group_ids': ['ops-b'], 'enabled': True},
                {'id': 'carol', 'role_id': 'ops', 'group_ids': ['ops-a'], 'enabled': True},
                {'id': 'admin', 'role_id': 'admin', 'enabled': True},
            ],
            'roles': [{'id': 'ops', 'perms': []}],
            'regions': {'AP': {'bastion_ocid': 'bas', 'machines': [
                {'role': 'private', 'visibility': 'private', 'owner_user_id': 'alice'},
                {'role': 'legacy', 'visibility': 'private'},
                {'role': 'single', 'visibility': 'user', 'visibility_user_ids': ['bob']},
                {'role': 'group', 'visibility': 'group', 'visibility_group_ids': ['ops-a']},
                {'role': 'public', 'visibility': 'public'},
            ]}},
        }

    def _new_api(self):
        """Build a minimally initialized API for tests that bypass __init__."""
        api = AppAPI.__new__(AppAPI)
        api._cfg_user_reload_lock = threading.RLock()
        api._log_context = threading.local()
        return api

    def test_user_private_group_public_and_legacy_defaults_fail_closed(self):
        check = AppAPI._bastion_can_access_machine
        self.assertTrue(check(self.cfg, 'alice', 'AP', 'private'))
        self.assertFalse(check(self.cfg, 'bob', 'AP', 'private'))
        self.assertFalse(check(self.cfg, 'bob', 'AP', 'legacy'))
        self.assertTrue(check(self.cfg, 'bob', 'AP', 'single'))
        self.assertFalse(check(self.cfg, 'bob', 'AP', 'group'))
        self.assertTrue(check(self.cfg, 'carol', 'AP', 'group'))
        self.assertTrue(check(self.cfg, 'bob', 'AP', 'public'))
        self.assertTrue(check(self.cfg, 'admin', 'AP', 'legacy'))

    def test_explicit_region_machine_scope_overrides_legacy_visibility_and_fails_closed(self):
        cfg = deepcopy(self.cfg)
        cfg['users'][0]['resource_scope'] = {
            'enabled': True,
            'regions': {'AP': {'all': False, 'machines': ['legacy', 'public']}},
        }
        check = AppAPI._bastion_can_access_machine
        self.assertTrue(check(cfg, 'alice', 'AP', 'legacy'))
        self.assertTrue(check(cfg, 'alice', 'AP', 'public'))
        # Explicit scope is authoritative: machine ownership alone cannot add access.
        self.assertFalse(check(cfg, 'alice', 'AP', 'private'))
        self.assertFalse(check(cfg, 'alice', 'EU', 'public'))
        cfg['users'][0]['resource_scope']['regions'] = {'AP': {'all': True}}
        self.assertTrue(check(cfg, 'alice', 'AP', 'private'))
        self.assertFalse(check(cfg, 'alice', 'EU', 'public'))

    def test_backend_hides_foreign_private_sessions_and_blocks_apply(self):
        rows = [
            {'id': 'alice-session', 'region': 'AP', 'role': 'private', 'owner_user_id': 'alice'},
            {'id': 'bob-session', 'region': 'AP', 'role': 'private', 'owner_user_id': 'bob'},
            {'id': 'carol-group-session', 'region': 'AP', 'role': 'group', 'owner_user_id': 'carol'},
            {'id': 'alice-public-session', 'region': 'AP', 'role': 'public', 'owner_user_id': 'alice'},
            {'id': 'bob-public-session', 'region': 'AP', 'role': 'public', 'owner_user_id': 'bob'},
        ]
        api = self._new_api()
        api._cfg_mgr = NS(load=lambda *args, **kwargs: deepcopy(self.cfg))
        api._sess_cache = NS(load=lambda *_: deepcopy(rows))
        self.assertEqual([row['id'] for row in api.get_sessions('bob')], ['bob-public-session'])
        self.assertEqual([row['id'] for row in api.get_sessions('alice')],
                         ['alice-session', 'alice-public-session'])
        result = api.request_bastion('AP', 'private', 'bob')
        self.assertFalse(result['ok'])
        self.assertIn('无权访问', result['error'])

    def test_session_claim_cannot_override_private_machine_scope(self):
        forged = {'id': 'secret-session', 'region': 'AP', 'role': 'private', 'owner_user_id': 'bob'}
        self.assertFalse(AppAPI._bastion_can_access_session(self.cfg, 'bob', forged))
        self.assertFalse(AppAPI._bastion_can_access_session(self.cfg, 'alice', forged))
        self.assertTrue(AppAPI._bastion_can_access_session(self.cfg, 'alice', {**forged, 'owner_user_id': 'alice'}))

    def test_hidden_machine_is_blocked_at_ssh_tunnel_and_file_resolution(self):
        api = self._new_api()
        api._cfg_mgr = NS(load=lambda: deepcopy(self.cfg))
        api._cfg = deepcopy(self.cfg)
        api._cfg['global'] = {'active_user_id': 'bob'}
        sid, host, error = api._resolve_machine_bastion(
            'AP', 'private', {'AP:private': {'session_id': 'forged-session', 'bastion_host': 'host'}})
        self.assertEqual((sid, host), ('', ''))
        self.assertIn('无权访问', error)
        rc, machine, error = api._resolve_region_machine('AP', 'private')
        self.assertIsNone(machine)
        self.assertIn('无权访问', error)

    def test_deploy_and_version_check_reject_hidden_machine_roles(self):
        cfg = deepcopy(self.cfg)
        api = self._new_api()
        api._cfg_mgr = NS(load=lambda: deepcopy(cfg))
        api._cfg_mgr.load_user_prefs = lambda _uid: {}
        result = api.deploy('AP', {'svc': '1.0'}, ['private'], user_id='bob')
        self.assertFalse(result['ok'])
        self.assertIn('无权部署', result['error'])
        result = api.check_deploy_version('AP', 'svc', '1.0', machine_roles=['private'], user_id='bob')
        self.assertFalse(result['ok'])
        self.assertIn('无权检查', result['error'])

    def test_deploy_context_does_not_expose_hidden_machines_to_fallback_paths(self):
        cfg = deepcopy(self.cfg)
        cfg['regions']['AP']['machines'][0]['deploy_role'] = 'manager'
        cfg['regions']['AP']['machines'][-1]['deploy_role'] = 'worker'
        api = self._new_api()
        api._cfg_mgr = NS(load=lambda: deepcopy(cfg), load_user_prefs=lambda _uid: {})
        ctx = api._resolve_deploy_targets('AP', user_id='bob')
        self.assertEqual({m['role'] for m in ctx['rc']['machines']}, {'single', 'public'})
        self.assertEqual({m['role'] for m in ctx['workers']}, {'public'})

    def test_session_save_cannot_claim_a_private_machine(self):
        rows = []
        api = self._new_api()
        api._cfg_mgr = NS(load=lambda: deepcopy(self.cfg))
        api._cfg_mgr.load_user_prefs = lambda _uid: {}
        def update(cfg, uid, change):
            rows[:] = change(rows)
            return deepcopy(rows)
        api._sess_cache = NS(update=update, resolve_dir=lambda *_: 'cache')
        result = api.save_sessions([{
            'id': 'forged-session', 'region': 'AP', 'role': 'private', 'owner_user_id': 'bob',
        }], 'bob')
        self.assertTrue(result['ok'])
        self.assertEqual(result['count'], 0)
        self.assertEqual(rows, [])


class WebIdentityAndConfigScopeTests(unittest.TestCase):
    def test_web_config_keeps_only_own_oci_identity_and_authorized_machines(self):
        cfg = {
            'users': [
                {'id': 'alice', 'enabled': True, 'role_id': 'ops', 'password': 'a',
                 'user_ocid': 'alice-ocid', 'tenancy_ocid': 'tenant-a', 'fingerprint': 'fp-a', 'key_file': 'alice.pem',
                 'resource_scope': {'enabled': True, 'regions': {'AP': {'machines': ['one']}}}},
                {'id': 'bob', 'enabled': True, 'role_id': 'ops', 'password': 'b',
                 'user_ocid': 'bob-ocid', 'tenancy_ocid': 'tenant-b', 'fingerprint': 'fp-b', 'key_file': 'bob.pem'},
            ],
            'roles': [{'id': 'ops', 'perms': ['config', 'bastion']}],
            'regions': {'AP': {'key_file': 'region.pem', 'machines': [
                {'role': 'one', 'visibility': 'private', 'password': 'ssh'},
                {'role': 'two', 'visibility': 'public', 'password': 'ssh'},
            ]}},
            'deploy': {'services': ['secret-service']},
            'upload': {'minio_configs': {'shared': {
                'endpoint': 'https://minio.example', 'access_key': 'secret-ak',
                'secret_key': 'secret-sk',
            }}},
            'terminal': {'commands': []},
        }
        with patch.object(web_server, 'API', NS(_bastion_can_access_machine=AppAPI._bastion_can_access_machine)):
            out = web_server._web_scrub_config(cfg, 'alice', False)
        alice, bob = out['users']
        self.assertEqual(alice['user_ocid'], 'alice-ocid')
        self.assertEqual(alice['key_file'], 'alice.pem')
        self.assertNotIn('password', alice)
        for key in ('user_ocid', 'tenancy_ocid', 'fingerprint', 'key_file', 'password'):
            self.assertNotIn(key, bob)
        self.assertEqual([item['role'] for item in out['regions']['AP']['machines']], ['one'])
        self.assertNotIn('key_file', out['regions']['AP'])
        self.assertNotIn('password', out['regions']['AP']['machines'][0])
        self.assertNotIn('deploy', out)
        self.assertNotIn('upload', out)
        self.assertIn('terminal', out)

    def test_web_self_service_rpc_cannot_select_another_user_even_for_admin(self):
        def get_my_oci_profile(user_id=''):
            return user_id
        args, effective = web_server._web_bind_user(get_my_oci_profile, ('bob',), 'alice', True)
        self.assertEqual(args, ('alice',))
        self.assertEqual(effective, 'alice')

    def test_user_can_save_only_own_oci_profile_and_upload_private_key(self):
        class ProfileManager:
            def __init__(self):
                self.cfg = {'users': [{'id': 'alice', 'enabled': True},
                                      {'id': 'bob', 'enabled': True}]}
                self.profiles = {}
            def load(self):
                cfg = deepcopy(self.cfg)
                for row in cfg['users']:
                    row.update(self.profiles.get(row['id'], {}))
                return cfg
            def save_user_profile(self, uid, profile):
                self.profiles.setdefault(uid, {}).update(profile)
                return {'ok': True}

        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = ProfileManager()
        api._cfg = {'global': {'active_user_id': 'alice'}}
        api._config_update_lock = threading.RLock()
        api._L = Mock()
        self.assertEqual(api.get_my_oci_profile('alice')['profile']['user_ocid'], '')
        saved = api.save_my_oci_profile({
            'user_ocid': 'alice-ocid', 'tenancy_ocid': 'tenant-a',
            'fingerprint': 'fp-a', 'key_file': '', 'password': 'must-ignore',
        }, 'alice')
        self.assertTrue(saved['ok'])
        self.assertEqual(saved['profile']['user_ocid'], 'alice-ocid')
        self.assertNotIn('password', api._cfg_mgr.profiles['alice'])
        self.assertFalse(api.save_my_oci_profile({'user_ocid': 'bad'}, 'bob').get('ok'))
        with patch('main._store_user_oci_key_bytes', return_value={
                'ok': True, 'path': 'bin/conf/users/alice/keys/key.pem',
                'name': 'key.pem', 'abs_path': 'private-file'} ) as store_key:
            imported = api.import_my_oci_key_content('key.pem', 'YWJj', 'alice')
        self.assertTrue(imported['ok'])
        self.assertNotIn('abs_path', imported)
        store_key.assert_called_once_with('alice', 'key.pem', b'abc')


class RuntimeMergeTests(unittest.TestCase):
    def test_manual_and_scheduled_ssl_checks_persist_new_times_and_keep_preferences(self):
        manager = MemoryConfig()
        target = {'id': 'web', 'host': 'example.invalid', 'port': 443}
        paused = {'id': 'paused', 'host': 'paused.invalid', 'enabled': False, 'last_check': 'previous'}
        manager.prefs['alice']['theme'] = {'preset': 'amber'}
        manager.prefs['alice']['ops_monitor']['ssl'] = {
            'enabled': True, 'auto': {'enabled': True}, 'domains': [target, paused],
        }
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = manager
        api._config_update_lock = threading.RLock()
        api._L = Mock()
        api.get_config = lambda uid: {'ops_monitor': manager.load_user_prefs(uid).get('ops_monitor', {})}
        scheduler = AppScheduler(api)
        scheduler._push_js = Mock()
        scheduler._notify_ssl = Mock()
        first_time = datetime(2026, 11, 23, 1, tzinfo=timezone.utc)
        second_time = first_time + timedelta(days=1)
        expiry = first_time + timedelta(days=40)

        with patch('main.datetime', wraps=datetime) as clock, patch.object(
                api, '_ssl_fetch_expiry', side_effect=[(expiry, 40), (expiry, 39)]):
            clock.now.return_value = first_time
            manual = api.check_ssl_expiry([target], 30, 'alice', True)
            self.assertTrue(manual['persisted'])
            first_row = manager.load_user_prefs('alice')['ops_monitor']['ssl']['domains'][0]
            self.assertEqual(first_row['checked_at_ms'], int(first_time.timestamp() * 1000))
            self.assertEqual(first_row['days_left'], 40)
            self.assertEqual(first_row['expire_at_ms'], int(expiry.timestamp() * 1000))

            clock.now.return_value = second_time
            self.assertTrue(scheduler._tick_opsmon('alice', force=True, scope='ssl')['ssl']['ok'])

        saved = manager.load_user_prefs('alice')
        self.assertEqual(saved['theme'], {'preset': 'amber'})
        last_row, paused_row = saved['ops_monitor']['ssl']['domains']
        self.assertEqual(last_row['checked_at_ms'], int(second_time.timestamp() * 1000))
        self.assertNotEqual(last_row['last_check'], first_row['last_check'])
        self.assertEqual(last_row['days_left'], 39)
        self.assertEqual(paused_row['last_check'], 'previous')
        scheduler._push_js.assert_called_once()
        args, uid = web_server._web_bind_user(api.check_ssl_expiry, ([target], 30, 'other', True), 'alice', True)
        self.assertEqual((uid, args[2], args[3]), ('alice', 'alice', True))
        with patch.object(api, '_ssl_fetch_expiry', side_effect=TimeoutError('probe timeout')), patch(
                'main.datetime', wraps=datetime) as clock:
            clock.now.return_value = second_time + timedelta(hours=1)
            failed = api.check_ssl_expiry([target], 30, 'alice', True)
        self.assertTrue(failed['persisted'])
        failed_row = manager.load_user_prefs('alice')['ops_monitor']['ssl']['domains'][0]
        self.assertFalse(failed_row['ok'])
        self.assertGreater(failed_row['checked_at_ms'], last_row['checked_at_ms'])
        self.assertEqual(failed_row['expire_at_ms'], last_row['expire_at_ms'])

    def test_ssl_refresh_keeps_newer_results_and_does_not_touch_edited_targets(self):
        row = {'id': 'one', 'host': 'example.invalid', 'last_check': '2026-11-23 10:00:00',
               'checked_at_ms': 200, 'expire_at_ms': 500, 'days_left': 10}
        current = {'ssl': {'domains': [row]}}
        incoming = {'ssl': {'domains': [{**row, 'last_check': '2026-11-23 09:00:00',
                                         'checked_at_ms': 100, 'days_left': 11}]}}
        self.assertEqual(preserve_monitor_runtime(incoming, current)['ssl']['domains'][0], row)
        self.assertEqual(apply_monitor_results(current, incoming)['ssl']['domains'][0], row)
        incoming['ssl']['domains'][0]['host'] = 'other.invalid'
        self.assertEqual(preserve_monitor_runtime(incoming, current)['ssl']['domains'][0]['checked_at_ms'], 100)

    def test_settings_changed_during_check_are_preserved(self):
        current={'oracle_balance':{'auto':{'enabled':False,'interval_min':10}},'ssl':{'domains':[]},'inbox':[{'id':'old','read':True}]}
        result={'oracle_balance':{'auto':{'enabled':True,'last_run_ms':123},'history':[{'at':'now'}]},'inbox':[{'id':'new','read':False},{'id':'old','read':False}],'_base_inbox_ids':['old']}
        merged=apply_monitor_results(current,result)
        self.assertFalse(merged['oracle_balance']['auto']['enabled'])
        self.assertEqual(merged['oracle_balance']['auto']['last_run_ms'],123)
        self.assertEqual(merged['inbox'],[{'id':'new','read':False},{'id':'old','read':True}])

    def test_stale_browser_save_cannot_erase_new_results(self):
        current={'runtime_updated_ms':100,'oracle_balance':{'auto':{'last_run_ms':100},'history':[{'at':'new'}]},'inbox':[{'id':'new'}]}
        incoming={'runtime_updated_ms':10,'oracle_balance':{'auto':{'enabled':False}},'inbox':[]}
        merged=preserve_monitor_runtime(incoming,current)
        self.assertFalse(merged['oracle_balance']['auto']['enabled'])
        self.assertEqual(merged['oracle_balance']['history'],[{'at':'new'}])
        self.assertEqual(merged['inbox'],[{'id':'new'}])

    def test_monitor_runtime_duration_state_survives_scheduler_merge(self):
        current={'node_alerts':{'auto':{'enabled':True},'rules':[{'id':'r1'}]}}
        result={'_checked_kinds':['node_alerts'],'node_alerts':{
            'auto':{'last_run_ms':123},'history':[{'at':'now'}],'last_result':{'alerts':0},
            'runtime_state':{'conditions':{'r1:group':1000},'swarm':{'r2':{'task_sig':'abc'}}},
        }}
        merged=apply_monitor_results(current,result)
        self.assertEqual(merged['node_alerts']['runtime_state']['conditions']['r1:group'],1000)
        self.assertEqual(merged['node_alerts']['runtime_state']['swarm']['r2']['task_sig'],'abc')


if __name__ == '__main__':
    unittest.main()
