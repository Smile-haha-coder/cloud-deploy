import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app_scheduler import AppScheduler
from main import AppAPI


class ServiceBaselineTests(unittest.TestCase):
    def setUp(self):
        self.api = AppAPI.__new__(AppAPI)
        self.api._config_update_lock = threading.RLock()
        self.api._bastion_user_is_admin = lambda cfg, uid: uid == 'admin'
        self.api._bastion_user_menu_actions = lambda *args: ['read']
        self.api._L = Mock()
        self.rule = dict(id='test', type='docker_service', service_name='*',
                         duration_sec=0, recovery_sec=0)
        self.node = dict(rules=[self.rule])
        self.cfg = dict(regions={'dev': {'machines': [dict(role='mgr', name='禅道')]}},
                        node_monitor=dict(runner_user_id='admin', node_alerts=self.node))
        self.api._cfg_mgr = Mock()
        self.api._cfg_mgr.load.return_value = self.cfg
        now = time.time()
        self.row = dict(state='ok', sampled_at=now, stats={'cpu': 8}, containers_at=now,
                        containers=[{'Names': 'nice_greider', 'State': 'running'}],
                        swarm=dict(collected_at=now, snapshot={'services': [{'name': 'orders', 'replicas': '1/1'}]}))
        self.api._machine_pool = SimpleNamespace(fresh_seconds=30, detail_fresh_seconds=180,
            read=Mock(return_value={('dev', 'mgr'): self.row}))
        self.scheduler = AppScheduler(self.api, initialize_workers=False)
        self.scheduler.machine_pool = self.api._machine_pool
        self.scheduler._notify_node = Mock()

    def check(self):
        return self.scheduler._run_node_alerts('admin', self.cfg, self.cfg['node_monitor'])

    def view(self):
        return self.api.get_node_service_baselines('test', 'admin')['items'][0]

    def save(self, item, names, mode='fixed', excluded=()):
        edit = dict(rule_id='test', scope=item['scope'], revision=item['revision'], mode=mode,
                    names=names, excluded=list(excluded))
        with patch('main._mysql_state_store', return_value=True):
            return self.api.save_node_monitor({'service_baseline_edit': edit}, False, 'admin')

    def test_remove_missing_container_without_fake_recovery_or_rediscovery(self):
        self.assertEqual(self.check()['alerts'], 0)
        self.row['containers'] = []
        self.assertEqual(self.check()['hits'][0]['service'], 'nice_greider')
        item = self.view()
        self.assertEqual(item['baseline'], ['nice_greider'])
        self.assertEqual(item['current'], [])
        self.assertTrue(self.save(item, [])['ok'])
        self.assertFalse(self.save(item, ['other'])['ok'])
        self.assertEqual(self.check()['recoveries'], 0)
        self.assertFalse(self.cfg['node_monitor']['node_alerts']['runtime_state']['active_alerts'])
        self.row['containers'] = [{'Names': 'nice_greider', 'State': 'running'}]
        self.check()
        self.row['containers'] = []
        self.assertEqual(self.check()['alerts'], 0)
        self.assertTrue(self.save(self.view(), [], 'auto')['ok'])
        self.assertEqual(self.check()['alerts'], 1)

    def test_excluding_one_container_still_discovers_new_services(self):
        self.check()
        self.row['containers'] = []
        self.check()
        self.assertTrue(self.save(self.view(), [], 'auto', ['nice_greider'])['ok'])
        self.assertEqual(self.check()['recoveries'], 0)
        self.row['containers'] = [dict(Names='new-api', State='running')]
        self.assertEqual(self.check()['alerts'], 0)
        self.assertEqual(self.view()['baseline'], ['new-api'])
        self.row['containers'] = []
        self.assertEqual([h['service'] for h in self.check()['hits']], ['new-api'])

    def test_invalid_snapshots_do_not_confirm_removal_or_recovery(self):
        self.rule['type'] = 'swarm_restart'
        self.check()
        snap = self.row['swarm']['snapshot']
        snap.update(services=[], ok=False)
        self.assertFalse(self.view()['available'])
        self.assertEqual(self.check()['alerts'], 0)
        snap.update(ok=True)
        self.row['swarm']['collected_at'] += 1
        self.assertEqual(self.check()['hits'][0]['value'], '未找到服务')
        snap['services'] = [dict(name='orders', replicas='0/1', update_state='updating')]
        self.assertEqual(self.check()['recoveries'], 0)
        snap['services'] = [dict(name='orders', replicas='1/1')]
        self.assertEqual(self.check()['recoveries'], 1)
        self.assertEqual(self.check()['recoveries'], 0)

    def test_swarm_same_region_never_borrows_services_or_recovers_legacy_incident(self):
        self.rule.update(type='swarm_restart', group_ids=[''])
        self.cfg['regions']['dev']['machines'].append(dict(id='pass', role='pass', deploy_role='standalone_swarm'))
        self.node['runtime_state'] = dict(swarm_baselines={json.dumps(['test','dev']): ['qc_kafka']},
            active_alerts={'test:swarm_restart:dev:qc_kafka': dict(rule_id='test', machine_id='pass',
                           service='qc_kafka', kind='swarm_restart')})
        self.node['service_baselines'] = {json.dumps(['test','swarm_restart','dev']): ['qc_kafka']}
        other = dict(self.row, swarm=dict(collected_at=time.time(), snapshot={'services': []}))
        self.api._machine_pool.read.return_value[('dev', 'pass')] = other
        self.row['swarm']['snapshot']['services'] = [dict(name='qc_kafka', replicas='1/1')]
        self.assertEqual(self.check()['alerts'], 0)
        self.assertFalse(self.node['runtime_state']['active_alerts'])
        self.assertIn([], self.node['runtime_state']['swarm_baselines'].values())
        other['swarm']['collected_at'] += 2
        self.assertEqual(self.check()['alerts'], 0)
        items = self.api.get_node_service_baselines('test', 'admin')['items']
        self.assertEqual(len(items), 2)
        self.assertEqual(next(i for i in items if 'pass' in i['label'])['baseline'], [])
        self.row['swarm']['snapshot']['services'] = []
        self.row['swarm']['collected_at'] += 1
        result = self.check()
        self.assertEqual([(h['machine_id'], h['service']) for h in result['hits']], [('dev:mgr','qc_kafka')])
        other['swarm']['snapshot']['services'] = [dict(name='qc_kafka', replicas='1/1')]
        other['swarm']['collected_at'] += 1
        self.assertEqual(self.check()['recoveries'], 0)
        self.row['swarm']['snapshot']['services'] = [dict(name='qc_kafka', replicas='1/1')]
        self.assertEqual(self.check()['recoveries'], 1)

    def test_first_valid_swarm_frame_only_seeds_even_when_polled_twice(self):
        self.rule.update(type='swarm_restart')
        snap = self.row['swarm']['snapshot']
        snap.update(ok=False, services=[])
        self.check()
        snap.update(ok=True, active=False)
        self.check()
        self.assertFalse(self.node['runtime_state'].get('swarm_baselines'))
        snap.update(active=True, services=[dict(name='orders', replicas='0/1')])
        self.assertEqual(self.check()['alerts'], 0)
        self.assertEqual(self.check()['alerts'], 0)
        self.row['swarm']['collected_at'] += 1
        self.assertEqual(self.check()['alerts'], 1)

    def test_admin_only_cache_comparison_and_input_validation(self):
        self.assertFalse(self.api.get_node_service_baselines('test', 'guest')['ok'])
        self.api._machine_pool.read.assert_not_called()
        item = self.view()
        self.assertFalse(self.save(item, ['bad/name'])['ok'])
        self.assertTrue(self.save(item, ['db'])['ok'])
        self.assertEqual(self.check()['hits'][0]['service'], 'db')
        self.row['containers_at'] = 1
        self.assertFalse(self.view()['available'])
        self.assertEqual(self.check()['recoveries'], 0)

    def test_swarm_recovery_retries_only_failed_channel_and_rearms(self):
        self.rule.update(type='swarm_restart', cooldown_sec=600,
                         notify_ways=[dict(account_id='a'), dict(account_id='b')])
        self.cfg['node_monitor']['notify'] = {'accounts': [dict(id=k, type='inbox') for k in 'ab']}
        del self.scheduler._notify_node
        self.api.append_ops_alert_record = Mock()
        self.scheduler._node_alert_site_url = lambda: ''
        sent = []

        def dispatch(user, mon, accounts, ways, *args, **kwargs):
            sent.append([way['account_id'] for way in ways])
            return [dict(account_id=key, ok=not (len(sent) == 2 and key == 'b')) for key in sent[-1]]

        self.scheduler._dispatch_ways = dispatch
        now = time.time()
        self.row['swarm']['collected_at'] = now - 1
        self.check()
        for offset, replicas in [(0,'0/1'), (601,'0/1'), (602,'1/1'), (603,'1/1'), (663,'1/1'), (664,'0/1')]:
            self.row['swarm']['collected_at'] = now + offset
            self.row['swarm']['snapshot']['services'][0]['replicas'] = replicas
            with patch('app_scheduler.time.time', return_value=now + offset), patch('backend.swarm_incident.collect', return_value={}):
                result = self.check()
                self.assertEqual(result['recoveries'], int(offset == 602))
        self.assertEqual(sent, [['a','b'], ['a','b'], ['b'], ['a','b']])
