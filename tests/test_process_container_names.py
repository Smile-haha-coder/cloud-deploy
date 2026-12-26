import subprocess
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from main import AppAPI, SSHManager
from ops_collectors import NODE_STATS_COMMON


class ContainerNames(unittest.TestCase):
    def setUp(self):
        self.rows = [{'pid': 633341, 'name': 'java', 'container_id': 'a' * 64},
                     {'pid': 631115, 'name': 'mysqld', 'container_id': 'b' * 64}]
        self.env = {}
        exec(NODE_STATS_COMMON, self.env)
        self.env['procs'] = lambda: self.rows

    def test_direct_lookup_is_batched_and_scoped(self):
        output = 'a' * 64 + ' api\n' + 'b' * 64 + ' db\n' + 'c' * 64 + ' private\n'
        with patch('subprocess.check_output', return_value=output) as read:
            report = self.env['process_report']()
            read.assert_called_once()
            self.assertEqual(read.call_args.args[0][:2], ['docker', 'ps'])
            self.assertEqual(report['process_containers'],
                             [{'ID': 'a' * 64, 'Names': 'api'}, {'ID': 'b' * 64, 'Names': 'db'}])
            self.rows = [{'pid': 12, 'docker_association': 'none'}]
            self.assertEqual(self.env['process_report'](), {'procs': self.rows})
            read.assert_called_once()
        manager = SSHManager.__new__(SSHManager)
        self.assertIn('json.dumps(process_report()', manager._node_stats_cmd('procs', process_names=True))
        self.assertNotIn('json.dumps(process_report()', manager._node_stats_cmd('procs'))

    def test_docker_timeout_preserves_processes(self):
        with patch('subprocess.check_output', side_effect=subprocess.TimeoutExpired('docker', 3)):
            self.assertEqual(self.env['process_report'](), {'procs': self.rows})

    def test_redis_returns_only_matched_names_for_authorized_owner(self):
        api = AppAPI.__new__(AppAPI)
        api._machine_pool = SimpleNamespace(detail_fresh_seconds=60)
        api._ssh_mgr = SimpleNamespace(_lock=threading.Lock(), _conns={'t': {'user_id': 'alice'}},
            _NODE_STATS_BODY=SSHManager._NODE_STATS_BODY, fetch_node_stats=Mock())
        resources = {'procs': self.rows, 'docker': {'containers': [
            {'ID': 'a' * 12, 'Names': 'api'}, {'Id': 'b' * 64, 'Name': '/db'},
            {'ID': 'c' * 12, 'Names': 'other'}]}}
        api._connection_pool_read = Mock(return_value=dict(source='redis', state='ok',
            resources_at=time.time(), resources=resources))
        api._bastion_user_menu_actions = Mock(return_value={'read'})
        result = api.ssh_node_stats('t', 'procs', base_cfg={})
        self.assertEqual([c['Names'] for c in result['stats']['process_containers']], ['api', '/db'])
        api._bastion_user_menu_actions.assert_called_with({}, 'alice', 'dkops')
        api._bastion_user_menu_actions.return_value = set()
        self.assertEqual(api.ssh_node_stats('t', 'procs', base_cfg={})['stats'], {'procs': self.rows})
        api._ssh_mgr.fetch_node_stats.assert_not_called()
