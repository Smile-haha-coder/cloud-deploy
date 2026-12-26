"""Exercise DingTalk queries with synthetic callbacks and machine snapshots."""
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from backend.assistant import assist, parse_command, query
from backend.dingtalk_bot import DingTalkBot, TOPIC, _callback, _settings
from backend.http_api import ResourceAPI


CFG = {
    'users': [{'id': 'user1', 'login': 'ops', 'enabled': True}],
    'regions': {
        'na': {'name': '北美', 'machines': [{'role': 'worker1', 'name': '计算节点'}]},
        'cn': {'machines': [{'role': 'manager'}]},
    },
}
FORM = {'enabled': True, 'app_key': 'app1', 'corp_id': 'ding1', 'region_codes': ['na', 'cn'],
        'conversation_ids': ['cid1=='], 'members': {'staff1': 'ops'}}


class DingTalkQueryTests(unittest.TestCase):
    def test_command_examples(self):
        cases = {
            '我想查看 na 大区的 worker1 机器的实时资源采集': ('resources', 'na', 'worker1', None),
            '我想看 cn大区 manager swarm服务详情': ('swarm', 'cn', 'manager', None),
            '我想看na大区的worker1机器的实时资源采集': ('resources', 'na', 'worker1', None),
            'Swarm cn manager qc_cloud-app': ('swarm', 'cn', 'manager', 'qc_cloud-app'),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_command(text), expected)
        self.assertIsNone(parse_command('重启 cn 大区 manager Swarm 服务'))

    def test_query_permissions_and_resource_freshness(self):
        api = Mock()
        api._bastion_user_menu_actions.return_value = {'read'}
        api._bastion_can_access_machine.return_value = True
        regions = FORM['region_codes']
        command = parse_command('资源 北美 计算节点')
        row = {'state': 'ok', 'sampled_at': 1780000000, 'stats': {'cpu': 24, 'mem_used': 40, 'mem_total': 100}}
        api.get_machine_pool_snapshots.return_value = {'ok': True, 'items': [row]}
        result, target = query(api, CFG, regions, 'user1', command)
        self.assertEqual(target, {'region': 'na', 'role': 'worker1'})
        self.assertIn('CPU 24.0%', result)
        self.assertIn('内存 40.0%', result)
        self.assertIn('采集时间', result)
        api.get_machine_pool_snapshots.assert_called_once_with(
            [{'region': 'na', 'role': 'worker1'}], False, 'user1', base_cfg=CFG)
        row.update(state='stale', reason='实时采样已过期')
        result, target = query(api, CFG, regions, 'user1', command)
        self.assertEqual(target, {'region': 'na', 'role': 'worker1'})
        self.assertIn('实时采样已过期', result)
        self.assertNotIn('24.0%', result)

        api.get_machine_pool_snapshots.reset_mock()
        api._bastion_can_access_machine.return_value = False
        result, target = query(api, CFG, regions, 'user1', command)
        self.assertIn('机器不可用', result)
        self.assertIsNone(target)
        api.get_machine_pool_snapshots.assert_not_called()
        api._bastion_user_menu_actions.return_value = set()
        result, target = query(api, CFG, regions, 'user1', command)
        self.assertIn('没有此查询权限', result)
        self.assertIsNone(target)
        api.get_machine_pool_snapshots.assert_not_called()

    def test_swarm_uses_manager_snapshot_and_safe_fields(self):
        api = Mock()
        api._bastion_user_menu_actions.return_value = {'read'}
        api._bastion_can_access_machine.return_value = True
        api.get_machine_pool_snapshots.return_value = {'ok': True, 'items': [{
            'state': 'ok', 'swarm': {'collected_at': 1780000000, 'snapshot': {
                'active': True, 'local': {'control': True}, 'services': [{
                    'name': 'demo', 'replicas': '2/3', 'image': 'demo:1', 'ports': '80/tcp',
                    'update_state': 'completed', 'env': ['PASSWORD=hidden'], 'update_message': 'private',
                }],
            }},
        }]}
        result, _ = query(api, CFG, FORM['region_codes'], 'user1', parse_command('Swarm cn manager demo'))
        self.assertIn('2/3', result)
        self.assertIn('demo:1', result)
        self.assertNotIn('private', result)
        self.assertNotIn('PASSWORD', result)
        api.get_machine_pool_snapshots.assert_called_once_with(
            [{'region': 'cn', 'role': 'manager'}], True, 'user1', base_cfg=CFG)

    def test_settings_require_admin_and_resolve_logins_to_ids(self):
        service = ResourceAPI(Mock(), Mock(), 'user1', False, Mock(), config=CFG)
        with self.assertRaises(PermissionError):
            service.route('GET', '/api/v1/integrations/dingtalk', {})
        self.assertEqual(_settings(FORM, CFG)['members'], {'staff1': 'user1'})
        with self.assertRaises(ValueError):
            _settings({**FORM, 'members': {'staff1': 'unknown'}}, CFG)

    def test_stream_ack(self):
        headers = {'messageId': 'push1', 'topic': TOPIC}
        ack, data, disconnect = _callback({'type': 'CALLBACK', 'headers': headers, 'data': '{"msgId":"msg1"}'})
        self.assertFalse(disconnect)
        self.assertEqual(data, {'msgId': 'msg1'})
        self.assertEqual(ack['headers']['messageId'], 'push1')
        self.assertEqual(json.loads(ack['data']), {'response': None})
        headers['topic'] = 'ping'
        ack, _, _ = _callback({'type': 'SYSTEM', 'headers': headers, 'data': '{"opaque":"token"}'})
        self.assertEqual(json.loads(ack['data']), {'opaque': 'token'})

    def test_web_uses_the_same_command_and_scope_as_bound_dingtalk(self):
        api, store = Mock(), Mock()
        api._bastion_user_menu_actions.return_value = {'read'}
        api._bastion_can_access_machine.return_value = True
        api.get_machine_pool_snapshots.return_value = {'ok': True, 'items': [{
            'state': 'ok', 'sampled_at': 1780000000, 'stats': {'cpu': 42},
        }]}
        route = ResourceAPI(api, store, 'user1', False, Mock(), config=CFG)
        store.load_global_config.return_value = CFG
        bot = DingTalkBot(api, store, '.')
        self.addCleanup(bot.loop.close)
        settings = _settings(FORM, CFG)
        message = '@小维 我想查看 na 大区的 worker1 机器的实时资源'
        web = route.route('POST', '/api/v1/assistant', {'message': message, 'user_id': 'other'})
        self.assertEqual(web['text'], bot._query(settings, 'user1', message))
        self.assertIn('42.0%', web['text'])
        self.assertIn({'label': '打开节点监控', 'page': 'nodemon', 'node': {'region': 'na', 'role': 'worker1'}}, web['actions'])
        api.get_machine_pool_snapshots.assert_called_with(
            [{'region': 'na', 'role': 'worker1'}], False, 'user1', base_cfg=CFG)
        scoped = bot._query({**settings, 'region_codes': ['cn']}, 'user1', message)
        self.assertIn('大区不可用', scoped)

    def test_inventory_and_page_actions_follow_permissions(self):
        api = Mock()
        api._bastion_user_is_admin.return_value = False
        api._bastion_user_menu_actions.side_effect = lambda cfg, uid, page: {'read'} if page in ('nodemon', 'deploy') else set()
        api._bastion_can_access_machine.side_effect = lambda cfg, uid, region, role: role == 'worker1'
        result = assist(api, Mock(), CFG, 'user1', '查看大区')
        self.assertEqual(result['actions'], [{'label': 'na', 'command': '查看 na 大区机器'}])
        result = assist(api, Mock(), CFG, 'user1', '查看 北美 大区机器')
        self.assertEqual(result['actions'], [{'label': 'worker1', 'command': '资源 na worker1'}])
        self.assertEqual(assist(api, Mock(), CFG, 'user1', '帮我打开应用部署')['open_page'], 'deploy')
        denied = assist(api, Mock(), CFG, 'user1', '打开接口管理')
        self.assertEqual(denied['actions'], [])
        self.assertIn('不可访问', denied['text'])

    def test_recent_records_only_show_authorized_regions_and_machines(self):
        api, store = Mock(), MagicMock()
        store._repository.return_value.__enter__.return_value = (Mock(), None)
        api._bastion_user_menu_actions.return_value = {'read'}
        api._bastion_can_access_machine.return_value = True
        api.get_deploy_history.return_value = [
            {'start': '2026-11-30 12:00:00', 'region': 'cn', 'status': 'fail'},
            {'start': '2026-11-30 11:00:00', 'region': 'na', 'status': 'ok', 'summary': 'private'},
        ]
        result = assist(api, store, CFG, 'user1', '最近部署', region_codes=['na'])
        self.assertIn('11:00:00 · na', result['text'])
        self.assertNotIn('private', result['text'])
        self.assertNotIn(' · cn', result['text'])
        with patch('database.operations.load_checks', return_value=[{'at': '12:00', 'hits': [
            {'machine_ids': ['na:worker1', 'cn:manager'], 'event': '跨组告警'},
            {'machine_id': 'na:worker1', 'node': 'worker1', 'event': 'CPU 达到阈值'},
        ]}]):
            result = assist(api, store, CFG, 'user1', 'na 大区最近告警', region_codes=['na', 'cn'])
        self.assertIn('CPU 达到阈值', result['text'])
        self.assertNotIn('跨组告警', result['text'])


class DingTalkMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_only_for_authorized_group_member_and_once(self):
        bot = DingTalkBot(Mock(), Mock(), '.')
        self.addCleanup(bot.loop.close)
        settings = _settings(FORM, CFG)
        bot.settings = settings
        bot._query = Mock(return_value='资源回复')
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={'errcode': 0})
        message = {
            'conversationType': '2', 'isInAtList': True, 'senderCorpId': 'ding1', 'chatbotCorpId': 'ding1',
            'conversationId': 'cid1==', 'senderStaffId': 'staff1', 'msgtype': 'text', 'msgId': 'msg1',
            'text': {'content': '资源 na worker1'},
            'sessionWebhook': 'https://oapi.dingtalk.com/robot/sendBySession?session=fake',
        }
        for patch in ({'conversationId': 'other'}, {'senderStaffId': 'other'}, {'senderCorpId': 'other'},
                      {'isInAtList': False}, {'sessionWebhook': 'https://example.com/robot/sendBySession'}):
            await bot._message(session, settings, {**message, **patch})
        bot._query.assert_not_called()
        session.post.assert_not_called()
        await bot._message(session, settings, message)
        await bot._message(session, settings, message)
        bot._query.assert_called_once_with(settings, 'user1', '资源 na worker1')
        session.post.assert_called_once_with(
            message['sessionWebhook'], json={'msgtype': 'text', 'text': {'content': '资源回复'},
                                             'at': {'atUserIds': ['staff1']}}, allow_redirects=False)

    async def test_bare_mention_and_binding_for_unconfigured_group(self):
        bot = DingTalkBot(Mock(), Mock(), '.')
        self.addCleanup(bot.loop.close)
        settings = _settings(FORM, CFG)
        bot.settings = settings
        bot._query = Mock()
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={'errcode': 0})
        message = {'conversationType': '2', 'isInAtList': True, 'senderCorpId': 'ding1', 'chatbotCorpId': 'ding1',
                   'conversationId': 'other', 'senderStaffId': 'unbound', 'msgtype': 'text', 'msgId': 'msg1',
                   'text': {'content': '  '}, 'sessionWebhook': 'https://oapi.dingtalk.com/robot/sendBySession?session=fake'}
        await bot._message(session, settings, message)
        answer = session.post.call_args.kwargs['json']['text']['content']
        self.assertIn('查看大区', answer)
        self.assertIn('请管理员授权', answer)
        self.assertIsNone(bot.discovered)
        await bot._message(session, settings, {**message, 'msgId': 'msg2', 'text': {'content': '绑定信息'}})
        answer = session.post.call_args.kwargs['json']['text']['content']
        self.assertIn('已收到绑定请求', answer)
        self.assertEqual(bot.discovered['conversation_id'], 'other')
        bot._query.assert_not_called()
