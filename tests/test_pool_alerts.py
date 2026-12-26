import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from app_scheduler import AppScheduler


class PoolAlertTests(unittest.TestCase):
    def test_docker_fallback_confirms_list_independently_of_info(self):
        import json, subprocess, os
        from ops_collectors import POOL_HELPERS
        for docker in [dict(available=False,error='info'),dict(available=True,containers=[],warnings=['containers: failed'])]:
            env = dict(json=json,subprocess=subprocess,os=os,docker=lambda:docker,disk=dict,procs=list,cpu_top=list)
            exec(POOL_HELPERS,env)
            with patch('subprocess.run', return_value=NS(returncode=0,stdout='{"Names":"orders","State":"running"}')) as run:
                sample = env['pool_metrics'](True,False,False,'',[])
            self.assertTrue(sample['docker']['containers_verified'])
            self.assertEqual(sum(c.args[0][0]=='docker' for c in run.call_args_list),1)
            snap = dict(resources=sample, containers=sample['containers'],docker_ok=True)
            self.assertEqual([(k,down) for k,down,*_ in self.scheduler._pool_services('docker_service',snap,[])],
                             [('@docker',False),('orders',False)])

    def test_repeat_reads_of_one_error_do_not_trigger_docker_failure(self):
        row = dict(state='ok',sampled_at=1000,stats={'cpu':15},resources_at=1000,
                   resources={'docker':dict(containers_verified=False,containers_error='permission')})
        self.scheduler.machine_pool=NS(read=lambda *a,**kw:{('CN','预发中国'):row},
                                       fresh_seconds=25,detail_fresh_seconds=180)
        self.scheduler._notify_node=Mock()
        cfg={'regions':{'CN':{'machines':[dict(role='预发中国')]}}}
        mon={'node_alerts':{'rules':[dict(id='docker',type='docker_service',service_name='*',duration_sec=0)]}}
        def check(now):
            with patch('app_scheduler.time.time',return_value=now):
                return self.scheduler._run_node_alerts('ops',cfg,mon)
        self.assertEqual(check(1001)['alerts'],0)
        self.assertEqual(check(1008)['alerts'],0)
        row['resources_at']=1010
        self.assertIn('无权',check(1011)['hits'][0]['value'])
        row.update(resources_at=1015,containers_at=1015,containers=[],resources={'docker':dict(containers_verified=True)})
        self.assertEqual(check(1016)['recoveries'],0)
        self.assertEqual(check(1046)['recoveries'],0)
        row.update(sampled_at=1047,resources_at=1047,containers_at=1047)
        self.assertEqual(check(1047)['recoveries'],1)

    def test_plain_footer_ding_preset_upgrades_without_replacing_custom_content(self):
        from app_scheduler import _previous_ding_body, _monitor_notice_design
        body='\n'.join(_monitor_notice_design()['resource']['previous_dingtalk'])
        body=body.replace('*告警冷却','告警冷却').replace('CloudDeploy*','CloudDeploy')
        body=body.replace('{{ding_duration_status}}','持续 {{duration}}')
        self.assertTrue(_previous_ding_body(body))
        self.assertFalse(_previous_ding_body('custom '+body))

    def test_direct_pool_only_uses_its_own_credential_for_fixed_script(self):
        from machine_pool import MachinePool
        pool = MachinePool.__new__(MachinePool)
        pool._exec_pool_command = Mock(return_value={'ok': True})
        entry = NS(target=('', 'alice', '192.0.2.5', 22, 'ops', '', 'example', 'password'),
                   client=None, session=None, sudo_retry_after=0)
        cfg = {'deploy': {'sudo_password': 'different'}}
        pool._exec_resource_command(entry, cfg, 'python3 -', Mock(), script='print(42)')
        call = pool._exec_pool_command.call_args
        self.assertNotIn('example', call.args[1])
        self.assertNotIn('different', str(call))
        self.assertTrue(call.kwargs['input_text'].startswith('example\n'))
        pool._exec_resource_command(entry, cfg, 'disk-ranking', Mock())
        self.assertIsNone(pool._exec_pool_command.call_args.kwargs['input_text'])
        cfg['deploy']['stats_sudo']=False
        pool._exec_resource_command(entry, cfg, 'python3 -', Mock(), script='print(42)')
        self.assertEqual(pool._exec_pool_command.call_args.kwargs['input_text'], 'print(42)')

    def setUp(self):
        self.scheduler = AppScheduler(NS(_window=None, _L=Mock()))

    def test_dynamic_pool_watches_service_health_and_replica_recovery(self):
        from database.seed_pool_alerts import plan
        groups, rules = plan([], [], False)
        cfg = {'regions': {'CN': {'machines': [{'role': 'mgr'}, {'role': 'outside'}]}}}
        mon = {'node_alerts': {'groups': groups, 'rules': rules}}
        docker = {'Names': 'db', 'State': 'running'}
        service = {'name': 'qc_api', 'replicas': '2/2'}
        sample = {'state': 'ok', 'stats': {'cpu': 23}, 'containers': [docker],
                  'swarm': {'snapshot': {'services': [service]}}}
        read = Mock(return_value={('CN','mgr'):sample})
        self.scheduler.machine_pool = NS(read=read, fresh_seconds=25, detail_fresh_seconds=180,
                                         managed_pairs=lambda keys: {('CN','mgr')})
        self.scheduler._notify_node = Mock()
        def check(now):
            sample.update(sampled_at=now, containers_at=now, resources_at=now)
            sample['swarm']['collected_at']=now
            with patch('app_scheduler.time.time', return_value=now):
                result=self.scheduler._run_node_alerts('alice',cfg,mon)
            self.assertEqual(list(read.call_args.args[0]),[('CN','mgr')])
            return result
        self.assertEqual(check(1000)['alerts'],0)
        service['replicas']='1/2'
        sample['containers']=[]
        self.assertEqual(check(1060)['alerts'],0)
        self.assertEqual({x['service'] for x in check(1180)['hits']},{'db','qc_api'})
        sample['resources']={'docker':{'available':False}}
        self.assertEqual(check(1240)['recoveries'],0)
        sample['containers']=[docker]
        sample['resources']={'docker':{'available':True}}
        service['replicas']='2/2'
        self.assertEqual(check(1300)['recoveries'],0)
        self.assertEqual(check(1360)['recoveries'],2)
        self.assertEqual(check(1420)['recoveries'],0)

    def test_docker_watch_skips_swarm_tasks_and_does_not_treat_errors_as_stops(self):
        watch = self.scheduler._pool_services
        sample={'docker_ok':True,'containers':[{'Names':'web.1.'+'a'*25,'State':'running'}]}
        self.assertEqual([r[0] for r in watch('docker_service',sample,[])],['@docker'])
        sample['resources']={'docker':{'warnings':['containers: no permission']}}
        self.assertEqual([r[:2] for r in watch('docker_service',sample,['db'])],[('@docker', True)])
        self.assertEqual(list(watch('swarm_restart',{'swarm_snapshot':{'services':[
            {'name':'test','replicas':'1/2','update_state':'updating'}]}},[])),[])
