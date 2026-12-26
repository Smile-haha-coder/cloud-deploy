import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app_scheduler import AppScheduler


class ServiceNotificationLifecycle(unittest.TestCase):
    def setUp(self):
        self.scheduler = AppScheduler.__new__(AppScheduler)
        self.scheduler.api = SimpleNamespace(append_ops_alert_record=Mock())
        self.scheduler._node_alert_site_url = lambda: 'https://example.invalid'
        self.scheduler._dispatch_ways = Mock(side_effect=lambda uid, mon, accounts, ways, *a, **kw: [
            {'account_id': way['account_id'], 'ok': True} for way in ways])
        self.rule = dict(id='r', name='service', type='docker_service', group_id='machine_pool',
                         notify_ways=[{'account_id': 'a'}, {'account_id': 'b'}], cooldown_sec=60)
        self.mon = {'node_alerts': {}, 'notify': {'accounts': [
            {'id': 'a', 'type': 'email'}, {'id': 'b', 'type': 'dingtalk'}]}}

    def hit(self, service='orders', machine='m1', recovery=False):
        return dict(id='r', rule=self.rule, kind='docker_service', service=service,
                    machine_id=machine, group='pool', node=machine, region='CN', metric='docker',
                    event='服务异常', status='异常', recovery=recovery, _recovery_track=True)

    def send(self, *hits):
        self.scheduler._notify_node('alice', self.mon, list(hits))

    def test_success_latches_until_recovery_and_recurrence(self):
        with patch('app_scheduler.time.time', return_value=1000):
            self.send(self.hit())
        with patch('app_scheduler.time.time', return_value=2000):
            self.send(self.hit())
            self.assertEqual(self.scheduler._dispatch_ways.call_count, 1)
            self.send(self.hit(recovery=True))
            self.send(self.hit(recovery=True))
            self.assertEqual(self.scheduler._dispatch_ways.call_count, 2)
            self.send(self.hit())
            self.assertEqual(self.scheduler._dispatch_ways.call_count, 3)

    def test_failed_account_retries_independently(self):
        calls = []
        def dispatch(uid, mon, accounts, ways, *args, **kwargs):
            calls.append([way['account_id'] for way in ways])
            return [{'account_id': way['account_id'], 'ok': way['account_id'] == 'a' or len(calls) > 1}
                    for way in ways]
        self.scheduler._dispatch_ways.side_effect = dispatch
        for now in (1000, 1010, 1061, 2000):
            with patch('app_scheduler.time.time', return_value=now):
                self.send(self.hit())
        self.assertEqual(calls, [['a', 'b'], ['b']])

    def test_services_and_nodes_are_independent(self):
        self.send(self.hit(), self.hit('billing'), self.hit(machine='m2'))
        self.assertEqual(self.scheduler._dispatch_ways.call_count, 3)
        self.send(self.hit(), self.hit('billing'), self.hit(machine='m2'))
        self.assertEqual(self.scheduler._dispatch_ways.call_count, 3)


if __name__ == '__main__':
    unittest.main()
