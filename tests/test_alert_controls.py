import unittest
from unittest.mock import Mock, patch

from backend.alert_controls import (
    apply_action, disposition, incident_disposition, normalize_controls, notification_gate,
)


class AlertControlsTest(unittest.TestCase):
    def test_ack_mute_expiry_and_recovery(self):
        row = {'status': 'alert', 'incident_key': 'key'}
        apply_action(row, {'action': 'ack'}, 'operator', now=1000)
        self.assertEqual(incident_disposition([row], 'key', 2000)['state'], 'acknowledged')
        apply_action(row, {'action': 'mute', 'minutes': 1, 'reason': 'maintenance'}, 'operator', now=1000)
        self.assertEqual(disposition(row, 60999)['state'], 'muted')
        self.assertEqual(disposition(row, 61000)['state'], 'open')
        self.assertEqual(len(row['actions']), 2)
        self.assertEqual(incident_disposition([{'status': 'recovered', 'incident_key': 'key'}, row],
                                            'key', 2000)['state'], 'open')
        with self.assertRaises(ValueError):
            apply_action(row, {'action': 'mute', 'minutes': 2}, 'operator')
        with self.assertRaises(ValueError):
            apply_action({'status': 'recovered'}, {'action': 'ack'}, 'operator')

    def test_scoped_windows_and_same_machine_inhibition(self):
        controls = normalize_controls({
            'windows': [{'id': 'w', 'name': 'window', 'start': 100, 'end': 200,
                         'rule_ids': ['target'], 'machine_ids': ['a']}],
            'policies': [{'id': 'p', 'name': 'policy', 'source_rule_id': 'source',
                          'target_rule_id': 'target'}],
        })
        active = {'source': {'a'}}
        self.assertTrue(notification_gate(controls, 'target', ['a'], active, 150).startswith('维护窗口'))
        self.assertTrue(notification_gate(controls, 'target', ['a'], active, 200).startswith('告警抑制'))
        self.assertEqual(notification_gate(controls, 'target', ['b'], active, 200), '')
        self.assertEqual(notification_gate(controls, 'target', ['a', 'b'], active, 200), '')
        self.assertEqual(notification_gate(controls, 'other', ['a'], active, 150), '')
        with self.assertRaises(ValueError):
            normalize_controls({'windows': [{'name': 'bad', 'start': 5, 'end': 4}]})

    def test_batch_is_atomic_and_bounded(self):
        from main import ops_alert_record_update
        rows = [{'id': 'one', 'status': 'alert'}, {'id': 'two', 'status': 'recovered'}]
        with patch('main.ops_alert_records_load', return_value=rows), patch('main.ops_alert_records_save') as save:
            result = ops_alert_record_update(['one', 'two'], {'action': 'ack'}, 'owner', 'actor')
            self.assertFalse(result['ok'])
            save.assert_not_called()
            self.assertNotIn('disposition', rows[0])
            result = ops_alert_record_update(['one'], {'action': 'ack'}, 'owner', 'actor')
            self.assertTrue(result['ok'])
            self.assertEqual(result['item']['disposition']['actor'], 'actor')
            save.assert_called_once()
        self.assertFalse(ops_alert_record_update(list(map(str, range(101))), {'action': 'ack'})['ok'])

    def test_scheduler_maintenance_and_ack(self):
        from test_alert_samples import fixture
        scheduler, _, publish, tick, _ = fixture(cooldown=0)
        controls = normalize_controls({'windows': [
            {'name': 'maintenance', 'start': 1, 'end': 9999999999999, 'machine_ids': ['m']}]})
        records = []
        scheduler.api._ops_alert_control_context = Mock(side_effect=lambda _: (controls, records))
        publish([(1000, 90)])
        tick(1001)
        scheduler.api.send_ops_notify.assert_not_called()
        first = scheduler.api.append_ops_alert_record.call_args.args[0]
        self.assertEqual(first['disposition']['state'], 'maintenance')
        publish([(1002, 91)])
        tick(1003)
        self.assertEqual(scheduler.api.append_ops_alert_record.call_count, 1)
        controls['windows'] = []
        publish([(1004, 92)])
        tick(1005)
        self.assertTrue(scheduler.api.send_ops_notify.called)
        current = scheduler.api.append_ops_alert_record.call_args.args[0]
        records.insert(0, apply_action(dict(current), {'action': 'ack'}, 'operator', now=1006000))
        scheduler.api.send_ops_notify.reset_mock()
        publish([(1006, 93)])
        tick(1007)
        scheduler.api.send_ops_notify.assert_not_called()

    def test_new_incident_after_recovery_is_not_muted_or_acknowledged(self):
        from test_alert_samples import fixture
        for action in ('ack', 'mute'):
            with self.subTest(action=action):
                scheduler, _, publish, tick, mon = fixture(cooldown=0)
                mon['node_alerts']['rules'][0]['recovery_sec'] = 0
                records = []
                controls = {'windows': [], 'policies': []}
                scheduler.api._ops_alert_control_context = Mock(side_effect=lambda _: (controls, records))
                publish([(1000, 90)])
                tick(1001)
                first = scheduler.api.append_ops_alert_record.call_args.args[0]
                records.insert(0, apply_action(dict(first), {'action': action, 'reason': 'test', 'minutes': 10},
                                               'operator', now=1001000))
                scheduler.api.send_ops_notify.reset_mock()
                publish([(1002, 10)])
                tick(1003)
                recovered = scheduler.api.append_ops_alert_record.call_args.args[0]
                self.assertEqual(recovered['status'], 'recovered')
                if action == 'mute':
                    scheduler.api.send_ops_notify.assert_not_called()
                records.insert(0, recovered)
                scheduler.api.send_ops_notify.reset_mock()
                publish([(1004, 95)])
                tick(1005)
                self.assertTrue(scheduler.api.send_ops_notify.called)
                new = scheduler.api.append_ops_alert_record.call_args.args[0]
                self.assertGreater(new['incident_generation'], first['incident_generation'])

    def test_shared_read_only_cannot_write_controls_or_dispositions(self):
        from main import AppAPI
        api = AppAPI.__new__(AppAPI)
        api._cfg_mgr = Mock()
        api._cfg_mgr.load.return_value = {'node_monitor': {'node_alerts': {}}}
        api._bastion_user_is_admin = Mock(return_value=False)
        api._bastion_user_menu_actions = Mock(return_value={'read', 'update'})
        api._ops_alert_record_owner = Mock(return_value='runner')
        with patch('main._ops_alert_controls_save') as save, patch('main.ops_alert_record_update') as update:
            self.assertFalse(api.save_ops_alert_controls({'windows': [], 'policies': []}, 'viewer')['ok'])
            for ids in ('one', ['one', 'two']):
                self.assertFalse(api.update_ops_alert_record(ids, {'action': 'ack'}, 'viewer')['ok'])
            save.assert_not_called()
            update.assert_not_called()
        api._bastion_user_is_admin.return_value = True
        with patch('main._ops_alert_controls_save') as save:
            self.assertTrue(api.save_ops_alert_controls({'windows': [], 'policies': []}, 'admin')['ok'])
            save.assert_called_once()

    def test_recovery_in_maintenance_does_not_notify_and_next_incident_can(self):
        from test_alert_samples import fixture
        scheduler, _, publish, tick, mon = fixture(cooldown=0)
        mon['node_alerts']['rules'][0]['recovery_sec'] = 0
        controls = normalize_controls({'windows': [
            {'name': 'maintenance', 'start': 1, 'end': 9999999999999, 'machine_ids': ['m']}]})
        records = []
        scheduler.api._ops_alert_control_context = Mock(side_effect=lambda _: (controls, records))
        publish([(1000, 90)])
        tick(1001)
        first = scheduler.api.append_ops_alert_record.call_args.args[0]
        records.insert(0, first)
        publish([(1002, 10)])
        tick(1003)
        recovered = scheduler.api.append_ops_alert_record.call_args.args[0]
        self.assertEqual(recovered['status'], 'recovered')
        scheduler.api.send_ops_notify.assert_not_called()
        records.insert(0, recovered)
        controls['windows'] = []
        publish([(1004, 95)])
        tick(1005)
        self.assertTrue(scheduler.api.send_ops_notify.called)
        self.assertGreater(scheduler.api.append_ops_alert_record.call_args.args[0]['incident_generation'],
                           first['incident_generation'])

    def test_automatic_reason_remains_in_timeline(self):
        row = {'status': 'alert', 'disposition': {'state': 'maintenance', 'reason': 'window', 'at': 100}}
        apply_action(row, {'action': 'ack'}, 'operator', now=200)
        self.assertEqual([item['action'] for item in row['actions']], ['maintenance', 'ack'])


if __name__ == '__main__':
    unittest.main()
