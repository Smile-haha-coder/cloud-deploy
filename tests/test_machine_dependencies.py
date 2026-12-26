from unittest import TestCase
from threading import RLock
from backend.machine_dependencies import cleanup_command, dependencies


class FakeManager:
    def __init__(self):
        self.prefs = {'u': {'nodeboard': {'selected': ['m:42']}, 'database_cron_jobs': {}}}

    def load_user_prefs(self, uid):
        return self.prefs.get(uid, {})

    def save_user_prefs(self, uid, prefs):
        self.prefs[uid] = prefs
        return {'ok': True}

    def load(self):
        return self.cfg

    def save(self, cfg):
        return True


class FakeApi:
    def __init__(self):
        self._cfg_mgr = FakeManager()
        self._database_scripts = None
        self._config_update_lock = RLock()

    def config_revision(self, cfg):
        return repr(cfg.get('deploy'))

    def _bastion_user_is_admin(self, cfg, uid):
        return True

    def _bastion_user_menu_actions(self, cfg, uid, menu):
        return {'delete', 'update'}

    def _bastion_can_access_machine(self, cfg, uid, region, role):
        return True


class DependencyTests(TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.cfg = {'users': [{'id': 'u'}], 'regions': {'r': {'machines': [{'id': '42', 'role': 'web'}]}},
                    'deploy': {'oneclick': {'src_host_id': 'region://r%3Aweb'}}}
        self.api._cfg_mgr.cfg = self.cfg

    def test_discovery_and_token_required(self):
        target = {'kind': 'machine', 'region': 'r', 'role': 'web'}
        found = dependencies(self.api, self.cfg, 'u', target)
        self.assertEqual([i['type'] for i in found['items']], ['board', 'deploy'])
        with self.assertRaises(ValueError):
            dependencies(self.api, self.cfg, 'u', target, cleanup=True)
        target['token'] = found['token']
        target['revision'] = self.api.config_revision(self.cfg)
        dependencies(self.api, self.cfg, 'u', target, cleanup=True)
        self.assertEqual(self.api._cfg_mgr.prefs['u']['nodeboard']['selected'], [])
        self.assertEqual(self.cfg['deploy']['oneclick']['src_host_id'], '')

    def test_manual_command_validates_id(self):
        with self.assertRaises(ValueError):
            cleanup_command('../bad')
        self.assertIn('/etc/cron.d/cdp-db-' + 'a' * 32, cleanup_command('a' * 32))
