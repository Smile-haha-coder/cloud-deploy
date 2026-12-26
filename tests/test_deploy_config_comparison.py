"""Exercise deployment comparison events against a fake SSH target only."""
from copy import deepcopy
import json
import threading
import unittest
from unittest.mock import Mock

from main import AppAPI


class ImmediateQueue:
    def submit(self, region, job_id, run, cancelled, on_queued=None):
        run()
        return False


class DeployComparisonTests(unittest.TestCase):
    def run_deployment(self, confirm, mode='compose', large=False, with_rules=True, bootstrap_exists=True):
        original = ('services:\n  cloud-api:\n    image: cloud-api-prod:v1\n'
                    '    environment:\n      LOG_LEVEL: info\n')
        if large:
            original += ''.join(f'      EXTRA_{i:04}: example-value-abcdefghijklmnop\n' for i in range(800))
        if mode == 'swarm':
            original += '  cloud-web:\n    image: cloud-web-prod:v1\n'
        bootstrap = 'spring:\n  application:\n    name: original\n'
        cfg = {
            'global': {'active_user_id': 'alice'},
            'users': [{'id': 'alice', 'enabled': True}],
            'regions': {'AP': {'name': 'Asia', 'type': 'ssh', 'owner_user_id': 'alice',
                'machines': [{'role': 'host', 'ip': '127.0.0.1', 'owner_user_id': 'alice',
                              'deploy_role': 'standalone_swarm' if mode == 'swarm' else 'standalone_docker', 'user': 'deploy',
                              'auth_mode': 'password', 'password': 'fake'}]}},
            'deploy': {'replace_rules': [{'region': 'AP', 'template': 'stack',
                'services': ['cloud-api'], 'rows': [
                    {'key': 'services.cloud-api.environment.LOG_LEVEL', 'value': 'debug'}]}]},
        }
        if not with_rules:
            cfg['deploy']['replace_rules'] = []
        if mode == 'bootstrap' and with_rules:
            cfg['deploy']['replace_rules'].append({'region': 'AP', 'template': 'bootstrap',
                'services': ['cloud-api'], 'rows': [{'key': 'spring.application.name', 'value': 'updated'}]})
        api = AppAPI.__new__(AppAPI)
        api._cfg = cfg
        api._reload_cfg_with_prefs = lambda uid: deepcopy(cfg)
        api._log_context = threading.local()
        api._deploy_cancel = set()
        api._deploy_live_ids = set()
        api._deploy_live_lock = threading.RLock()
        api._deploy_hidden_history = set()
        api._deploy_swarm_gate_lock = threading.RLock()
        api._deploy_swarm_gate = {}
        api._deploy_region_queue = ImmediateQueue()
        api._deploy_hist = Mock()
        api._deploy_log_mgr = Mock()
        api._L = Mock()
        api._capture_milestone_configs = Mock(return_value=[])
        api._record_deploy_milestone = Mock()
        api._deploy_remember_swarm_path = Mock()
        api._ssh_mgr = Mock()
        def fake_shell(*args, **kwargs):
            script = kwargs.get('script') or ''
            if '__CDP_COMPOSE_BEGIN__' in script:
                return {'ok': True, 'output': '__CDP_COMPOSE_FILE__ docker-compose.yml\n'
                        '__CDP_COMPOSE_BEGIN__\n' + original + '__CDP_COMPOSE_END__\n'}
            if '__CDP_YML_BEGIN__' in script:
                return {'ok': True, 'output': '__CDP_YML_BEGIN__\n' + original + '__CDP_YML_END__\n'}
            if '__CDP_BOOTSTRAP_BEGIN__' in script:
                if not bootstrap_exists:
                    return {'ok': True, 'output': '__CDP_BOOTSTRAP_EXISTS__ 0\n'}
                return {'ok': True, 'output': '__CDP_BOOTSTRAP_EXISTS__ 1\n'
                        '__CDP_BOOTSTRAP_BEGIN__\n' + bootstrap + '__CDP_BOOTSTRAP_END__\n'}
            return {'ok': True, 'output': '__CDP_LOG__ simulated\n'}
        api._ssh_mgr.run_deploy_shell.side_effect = fake_shell
        events = []
        class Window:
            def evaluate_js(self, code, user_id=''):
                payload = code[len('window.onDeployEvent('):-1]
                deploy_id, kind, data = json.loads('[' + payload + ']')
                events.append((kind, data, user_id))
                if kind == 'swarm_confirm':
                    row = data['files'][0]
                    edited = row['content'].replace('LOG_LEVEL: debug', 'LOG_LEVEL: trace')
                    result = api.respond_swarm_confirm(
                        deploy_id, 'ok', json.dumps({row['name']: edited}), 'alice', data['confirm_id'])
                    assert result['ok']
        api._window = Window()
        result = api.deploy('AP', {'cloud-api': 'v2'}, ['host'],
                            phase='package' if mode == 'bootstrap' else 'manager',
                            pkg_urls={'cloud-api': 'https://packages.example.invalid/artifact'},
                            user_id='alice', deploy_opts={'confirm_swarm': confirm})
        self.assertTrue(result['ok'])
        return bootstrap if mode == 'bootstrap' else original, events

    def test_comparison_includes_package_original_replacements_and_pinned_image(self):
        original, events = self.run_deployment(False)
        rows = [(data, uid) for kind, data, uid in events if kind == 'config_compare']
        self.assertEqual(len(rows), 1)
        row, uid = rows[0]
        self.assertEqual(uid, 'alice')
        self.assertEqual(row['kind'], 'compose')
        self.assertEqual(row['before'], original)
        self.assertIn('image: cloud-api-prod:v2', row['after'])
        self.assertIn('LOG_LEVEL: debug', row['after'])
        self.assertEqual(row['state'], '已生成')
        self.assertTrue(any(kind == 'done' and data['ok'] for kind, data, _ in events))

    def test_confirmation_keeps_original_and_reports_manually_edited_final(self):
        original, events = self.run_deployment(True)
        confirmed = next(data for kind, data, _ in events if kind == 'swarm_confirm')
        self.assertEqual(confirmed['files'][0]['original_content'], original)
        self.assertIn('LOG_LEVEL: debug', confirmed['files'][0]['content'])
        rows = [data for kind, data, _ in events if kind == 'config_compare']
        self.assertEqual([row['state'] for row in rows], ['待确认', '已确认'])
        self.assertEqual(rows[-1]['before'], original)
        self.assertIn('LOG_LEVEL: trace', rows[-1]['after'])
        self.assertIn('image: cloud-api-prod:v2', rows[-1]['after'])

    def test_stack_comparison_includes_service_filtering_and_pinned_image(self):
        original, events = self.run_deployment(False, 'swarm')
        row = next(data for kind, data, _ in events if kind == 'config_compare')
        self.assertEqual(row['kind'], 'swarm')
        self.assertEqual(row['before'], original)
        self.assertIn('cloud-web:', row['before'])
        self.assertNotIn('cloud-web:', row['after'])
        self.assertIn('image: cloud-api-prod:v2', row['after'])
        self.assertIn('LOG_LEVEL: debug', row['after'])

    def test_image_change_is_compared_even_without_replacement_rules(self):
        original, events = self.run_deployment(False, with_rules=False)
        row = next(data for kind, data, _ in events if kind == 'config_compare')
        self.assertEqual(row['before'], original)
        self.assertIn('image: cloud-api-prod:v2', row['after'])
        self.assertIn('LOG_LEVEL: info', row['after'])

    def test_stack_confirmation_reports_edited_final_against_the_complete_original(self):
        original, events = self.run_deployment(True, 'swarm')
        confirmation = next(data for kind, data, _ in events if kind == 'swarm_confirm')
        rows = [data for kind, data, _ in events if kind == 'config_compare']
        self.assertEqual(confirmation['files'][0]['original_content'], original)
        self.assertEqual(rows[-1]['before'], original)
        self.assertIn('LOG_LEVEL: trace', rows[-1]['after'])
        self.assertNotIn('cloud-web:', rows[-1]['after'])

    def test_bootstrap_comparison_is_available_during_package_stage(self):
        original, events = self.run_deployment(False, 'bootstrap')
        row = next(data for kind, data, _ in events if kind == 'config_compare')
        self.assertEqual(row['kind'], 'bootstrap')
        self.assertEqual(row['before'], original)
        self.assertIn('name: updated', row['after'])

    def test_missing_optional_bootstrap_is_not_misrepresented_as_an_existing_file(self):
        _, events = self.run_deployment(False, 'bootstrap', with_rules=False, bootstrap_exists=False)
        row = next(data for kind, data, _ in events if kind == 'config_compare')
        self.assertEqual(row['before'], '')
        self.assertEqual(row['after'], '')
        self.assertFalse(row['before_exists'])
        self.assertFalse(row['after_exists'])

    def test_comparison_keeps_large_content_without_the_log_truncation(self):
        original, events = self.run_deployment(False, large=True)
        self.assertGreater(len(original), 24000)
        row = next(data for kind, data, _ in events if kind == 'config_compare')
        self.assertEqual(row['before'], original)
        self.assertIn('EXTRA_0799:', row['after'])


if __name__ == '__main__':
    unittest.main()
