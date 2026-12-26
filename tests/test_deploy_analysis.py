import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend import deploy_analysis as analysis
from main import AppAPI, DeployHistoryManager
import web_server


class DeploymentAnalysisTest(unittest.TestCase):
    def test_bean_conflict_beats_pull_and_rollback(self):
        pool = Mock()
        pool.collect_deploy_failure.return_value = {'lines': [
            "bean with name 'alexaSmartService' field 'ssManager' NoUniqueBeanDefinitionException "
            "bean of type 'com.cloud.SsManager' expected single matching bean but found 3: A,SS_ROUTER,B password=secret"]}
        result = {'machines': [{'ok': False, 'role': 'mgr', 'phase': 'ready', 'error': 'rollback_started'}]}
        analysis.capture(result, '__CDP_ROLL_TASK__ abcdefghijkl|worker1|Running|Starting|app:2|start|\n'
                         '__CDP_SVCLOG__ pulling image failed', pool, 'CN',
                         [{'role':'worker1'}, {'role':'worker2'}], 'app', 'qc', 'app:2', 60, 'me')
        pool.collect_deploy_failure.assert_called_once_with('CN', 'worker1', 'app', 'qc', 60, 'me')
        doc = analysis.report({'service_results': {'app': result}}, 'now')
        self.assertIn('Bean', doc['findings'][0]['title'])
        self.assertIn('ssManager', str(doc))
        self.assertIn('abcdefghijkl', str(doc))
        self.assertNotIn('secret', str(doc))

    def test_missing_session_and_invalid_names(self):
        r = {}
        analysis.capture(r, '', None, 'CN', [{'role':'worker1'}], 'app','qc','app:2',60)
        self.assertIn('未补采', str(r))
        for arg in ('../app','a/b','a;exit','-a'):
            with self.assertRaises(ValueError):
                analysis.collector(arg,'qc',60)
        compile(analysis.collector('app','qc',60),'collector','exec')

    @patch('main._mysql_state_store',return_value=None)
    def test_persist_and_read_without_logs(self, store):
        with tempfile.TemporaryDirectory() as d:
            cfg = {'global': {'active_user_id':'alice'}}
            api = AppAPI.__new__(AppAPI)
            api._cfg_mgr = Mock()
            api._cfg_mgr.load.return_value = cfg
            api._deploy_hist = DeployHistoryManager()
            api._deploy_hist.resolve_dir = lambda *args:d
            api._deploy_log_mgr = Mock()
            api._deploy_log_mgr.read_text.return_value = {'text':'OOMKilled=true'}
            api._bastion_user_menu_actions = Mock(return_value={'read'})
            api.get_deploy_history = lambda uid,cfg: api._deploy_hist.load(cfg, uid)
            api._deploy_hist.start(cfg, {'id':'dep_1','status':'fail'}, 'alice')
            self.assertFalse(api.analyze_deployment('wrong','alice')['ok'])
            first = api.analyze_deployment('dep_1','alice')
            self.assertIn('内存',str(first))
            api._deploy_log_mgr.read_text.side_effect = AssertionError
            self.assertEqual(api.analyze_deployment('dep_1','alice'),first)
            api._bastion_user_menu_actions.return_value = set()
            self.assertFalse(api.analyze_deployment('dep_1','alice')['ok'])
            args,_=web_server._web_bind_user(api.analyze_deployment,('dep_1','bob'),'alice',True)
            self.assertEqual(args[-1],'alice')

    def test_analysis_survives_normal_history_rotation(self):
        rows = [{'id':i} for i in range(503)]
        rows[-1]['failure_analysis'] = {'time': 'recorded'}
        self.assertEqual(DeployHistoryManager._retain_analysis(rows), rows[:500]+[rows[-1]])

    def test_package_source_enforces_scope(self):
        api = AppAPI.__new__(AppAPI)
        api._open_sftp_client = Mock(return_value=('client',''))
        api._bastion_user_menu_actions = Mock(return_value={'create'})
        cfg = {'global': {'active_user_id':'alice'}}
        source = {'region':'CN','role':'build','ip':'arbitrary'}
        self.assertIsNone(api._open_package_source(source,'bob',cfg)[0])
        self.assertEqual(api._open_package_source(source,'alice',cfg)[0],'client')
        api._open_sftp_client.assert_called_once_with('CN',role='build',machine_sessions=None,cfg=cfg)
        api._bastion_user_menu_actions.return_value = set()
        self.assertIsNone(api._open_package_source(source,'alice',cfg)[0])
