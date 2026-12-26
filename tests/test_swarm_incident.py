import unittest

from backend.swarm_incident import collector, collect, collect_docker, targets


class SwarmIncidentTests(unittest.TestCase):
    def test_pending_slot_uses_previous_failed_task(self):
        tasks = [
            {'name': 'stack.service.1', 'current': 'Pending 1 second ago', 'desired': 'Running'},
            {'name': '\\_ stack.service.1', 'current': 'Failed 1 second ago', 'node': 'worker-1',
             'id': 'a' * 25, 'error': 'exit 1'},
            {'name': 'stack.service.2', 'current': 'Running 1 minute ago', 'desired': 'Running'},
            {'name': '\\_ stack.service.2', 'current': 'Failed 1 hour ago', 'node': 'worker-2', 'id': 'b' * 25},
        ]
        rows = targets({'service': 'stack.service', 'tasks': tasks},
                       [{'role': 'worker-1'}], lambda name, machine: name == machine['role'])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['task_id'], 'a' * 25)
        self.assertEqual(rows[0]['machine']['role'], 'worker-1')

    def test_ambiguous_machine_never_executes(self):
        class Pool:
            def collect_swarm_incident(self, *args):
                raise AssertionError('unexpected command')
        hit = {'service': 'svc', 'region': 'r', '_swarm_current': {'tasks': [
            {'name': 'svc.1', 'id': 'a' * 25, 'node': 'worker', 'current': 'Failed'}]}}
        rows = collect(Pool(), hit, {'regions': {'r': {'machines': [{'role': 'a'}, {'role': 'b'}]}}},
                       lambda name, machine: True, 'u')
        self.assertIsNone(rows[0].get('role'))
        self.assertIn('未执行', rows[0]['message'])

    def test_remote_script_validates_inputs_and_compiles(self):
        compile(collector('stack_service', 'a' * 25), '<remote>', 'exec')
        with self.assertRaises(ValueError):
            collector('svc;bad', 'a' * 25)
        with self.assertRaises(ValueError):
            collector('svc', 'bad;command')

    def test_unassigned_task_preserves_scheduling_error(self):
        hit = {'service': 'svc', '_swarm_current': {'tasks': [
            {'name': 'svc.1', 'current': 'Pending', 'error': 'no suitable node'}]}}
        row, = collect(None, hit, {}, None, 'u')
        self.assertEqual(row['error'], 'no suitable node')
        self.assertIn('未执行', row['message'])

    def test_resource_mail_uses_archived_evidence(self):
        from backend.alert_analysis import resource_mail_summary
        hit = {'metric': 'cpu', '_snapshot_nodes': [{'role': 'worker-1', 'stats': {'cpu': 94},
               'cpu_top': [{'name': 'java', 'pid': 21, 'cpu': 75}]}]}
        text = resource_mail_summary(hit)
        self.assertIn('worker-1', text)
        self.assertIn('java', text)
        self.assertIn('缺少', text)
        hit['rule'] = {'snapshot_top': False}
        self.assertNotIn('java', resource_mail_summary(hit))

    def test_docker_no_session(self):
        rows = collect_docker(None, {'service': 'app', '_snapshot_nodes': [{'region': 'r', 'role': 'w'}]}, 'u')
        self.assertIn('无可用会话', rows[0]['message'])


if __name__ == '__main__':
    unittest.main()

