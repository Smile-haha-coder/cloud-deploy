"""Publish pauses when a bastion session is gone, then resumes after a live one."""
import threading
import unittest

from main import AppAPI


class BastionDeployWaitTests(unittest.TestCase):
    def make(self):
        api = AppAPI.__new__(AppAPI)
        api._cfg = {'global': {'active_user_id': 'alice'}}
        api._deploy_bastion_gate = {}
        api._deploy_bastion_gate_lock = threading.Lock()
        return api

    def hold(self, api, emit, resolve, grace_sec=0):
        api._resolve_machine_tunnel = resolve
        return api._hold_for_bastion_session(
            deploy_id='dep1', region_code='CN', region_label='中国大陆 (CN)',
            machine={'role': 'worker1', 'ip': '10.0.0.8'},
            machine_sessions={}, cfg={}, user_id='alice', svc='cloud-app',
            reason='机器 worker1 无有效堡垒机会话',
            emit=emit, cancelled=lambda: False, grace_sec=grace_sec, manual_sec=60,
        )

    def test_live_session_skips_the_pause_dialog(self):
        api = self.make()
        events = []
        sid, host, err = self.hold(
            api, lambda kind, data: events.append((kind, data)),
            lambda *args, **kwargs: ('ocid.live', 'bastion.example', ''),
        )
        self.assertEqual((sid, host, err), ('ocid.live', 'bastion.example', ''))
        self.assertFalse(any(kind == 'bastion_wait' for kind, _data in events))

    def test_pause_until_continue_finds_a_session(self):
        api = self.make()
        calls = {'n': 0}

        def resolve(*_args, **_kwargs):
            calls['n'] += 1
            if calls['n'] >= 3:
                return 'ocid.session', 'bastion.example', ''
            return '', 'bastion.example', '机器 worker1 无有效堡垒机会话'

        events = []

        def emit(kind, data):
            events.append((kind, data))
            if kind == 'bastion_wait':
                result = api.respond_bastion_wait('dep1', 'continue', 'alice', data['wait_id'])
                self.assertTrue(result['ok'])

        sid, host, err = self.hold(api, emit, resolve)
        self.assertEqual((sid, host, err), ('ocid.session', 'bastion.example', ''))
        self.assertEqual(sum(kind == 'bastion_wait' for kind, _data in events), 2)
        self.assertTrue(any(kind == 'bastion_wait_done' and data.get('ok') for kind, data in events))
        self.assertEqual(api._deploy_bastion_gate, {})

    def test_cancel_stops_the_paused_publish(self):
        api = self.make()

        def emit(kind, data):
            if kind == 'bastion_wait':
                api.respond_bastion_wait('dep1', 'cancel', 'alice', data['wait_id'])

        sid, _host, err = self.hold(
            api, emit, lambda *args, **kwargs: ('', '', '机器 worker1 无有效堡垒机会话'),
        )
        self.assertEqual(sid, '')
        self.assertIn('取消', err)

    def test_other_user_and_stale_window_cannot_resume(self):
        api = self.make()
        event = threading.Event()
        api._deploy_bastion_gate['dep1'] = {
            'event': event, 'action': None, 'wait_id': 'wait-1', 'user_id': 'alice',
        }
        denied = api.respond_bastion_wait('dep1', 'continue', 'bob', 'wait-1')
        stale = api.respond_bastion_wait('dep1', 'continue', 'alice', 'wait-old')
        self.assertFalse(denied['ok'])
        self.assertFalse(stale['ok'])
        self.assertFalse(event.is_set())
        self.assertIsNone(api._deploy_bastion_gate['dep1']['action'])


if __name__ == '__main__':
    unittest.main()
