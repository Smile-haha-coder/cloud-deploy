import unittest

from backend.alert_history import build_snapshot
from backend.service_evidence import build_service_evidence, filter_service_evidence


class ServiceEvidenceTests(unittest.TestCase):
    def test_swarm_and_docker_cached_fields_are_archived(self):
        hit = {
            'kind': 'swarm_restart', 'service': 'api', 'event': 'replica deficit',
            'value': '1/2', 'threshold': '2', '_swarm_snapshot_at': 123,
            '_swarm_current': {
                'replicas_text': '1/2', 'replicas_actual': 1, 'replicas_desired': 2,
                'tasks': [{'ID': 'abc', 'Name': 'api.2', 'Node': 'worker',
                           'CurrentState': 'Failed 2 minutes ago', 'DesiredState': 'Running',
                           'Error': 'exit status 1'}]},
            '_snapshot_nodes': [{
                'region': 'cn', 'role': 'worker', 'node': 'worker', 'sampled_at': 120,
                'stats': {'cpu': 30, 'mem': 45},
                'containers': [{'ID': 'abcdef', 'Names': 'api-1', 'State': 'exited',
                                'Status': 'Exited (1)', 'RestartCount': 2},
                               {'ID': 'other', 'Names': 'other'}],
                'container_stats': [{'ID': 'abcdef', 'CPUPerc': '10%', 'MemUsage': '20MiB'}]}]}
        hit['_service_evidence'] = build_service_evidence(hit)
        ev = hit['_service_evidence']
        self.assertEqual(ev['tasks'][0]['error'], 'exit status 1')
        self.assertEqual(ev['containers'][0]['restarts'], 2)
        self.assertEqual(ev['containers'][0]['cpu'], '10%')
        self.assertEqual(len(ev['containers']), 1)
        self.assertEqual(ev['nodes'][0]['stats']['cpu'], 30)
        self.assertEqual(build_snapshot(hit)['service_evidence'], ev)

    def test_disabled_snapshots_and_unreadable_docker_do_not_attach_containers(self):
        hit = {'kind': 'docker_service', 'service': 'api', 'rule': {'snapshot_docker': False},
               '_snapshot_nodes': [{'containers': [{'Names': 'api', 'State': 'running'}]}]}
        self.assertFalse(build_service_evidence(hit)['containers'])
        hit.update(service='@docker', rule={})
        self.assertFalse(build_service_evidence(hit)['containers'])

    def test_sensitive_task_errors_are_redacted(self):
        ev = build_service_evidence({'kind': 'swarm_restart', 'service': 'api', '_swarm_current': {
            'tasks': [{'Error': 'token=secret-value'}]}})
        self.assertEqual(ev['tasks'][0]['error'], '[REDACTED]')

    def test_permission_filter_and_service_scope(self):
        hit = {'kind': 'swarm_restart', 'service': 'api', '_swarm_current': {'tasks': [
            {'Name': 'api.1', 'Error': 'failed'}, {'Name': 'other.1', 'Error': 'private'}]},
            '_snapshot_nodes': [{'region': 'cn', 'role': 'a'}, {'region': 'cn', 'role': 'b'}]}
        ev = build_service_evidence(hit)
        self.assertEqual(len(ev['tasks']), 1)
        filtered, restricted = filter_service_evidence(ev, [{'region': 'cn', 'role': 'a'}], False)
        self.assertTrue(restricted)
        self.assertEqual(len(filtered['nodes']), 1)
        self.assertNotIn('tasks', filtered)

    def test_limits_are_global_and_non_service_alerts_are_ignored(self):
        nodes = [{'region': 'cn', 'role': str(i), 'containers': [
            {'Names': 'api-' + str(j)} for j in range(40)]} for i in range(4)]
        ev = build_service_evidence({'kind': 'docker_service', 'service': 'api', '_snapshot_nodes': nodes})
        self.assertEqual(len(ev['containers']), 40)
        self.assertEqual(len(ev['nodes']), 4)
        self.assertEqual(build_service_evidence({'kind': 'resource'}), {})


if __name__ == '__main__':
    unittest.main()

