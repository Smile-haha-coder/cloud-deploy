"""No network or wall clock dependencies for alert replay and delivery tests."""
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app_scheduler import AppScheduler
from backend.alert_samples import SampleWindow
from database.task_queue import TaskQueue, current_run_log


def fixture(duration=0, cooldown=600):
    s = AppScheduler.__new__(AppScheduler)
    s.api = SimpleNamespace(append_ops_alert_record=Mock(), send_ops_notify=Mock(return_value={'ok': True}),
                            _quick_shell_on_machine=Mock(), _L=Mock())
    s._node_alert_site_url = lambda: 'https://example.invalid'
    win = SampleWindow(Mock(), s._node_metric_value, s._node_rule_hit)
    pair = ('CN', 'worker')
    row = {'state': 'ok', 'sampled_at': 999, 'stats': {}}
    store = Mock()
    s.machine_pool = SimpleNamespace(read=Mock(return_value={pair: row}), managed_pairs=set,
                                     alert_window=win, store=store, fresh_seconds=25, detail_fresh_seconds=180)
    cfg = {'regions': {'CN': {'machines': [dict(id='m', role='worker')]}}}
    rule = dict(id='cpu', name='CPU', type='resource', metric='cpu', group_id='machine_pool',
                threshold=70, duration_sec=duration, cooldown_sec=cooldown, channels=['email','dingtalk'],
                channel_account_ids={'email':'smtp','dingtalk':'dd'})
    mon = dict(node_alerts=dict(rules=[rule], groups=[dict(id='machine_pool')]), _node_history_revision=1,
               notify=dict(accounts=[dict(id='smtp', type='email'), dict(id='dd', type='dingtalk')]))
    s._watch_resources(win, dict(cfg, node_monitor=mon), dict(user_id='ops', enabled=True, schedule_type='interval'))

    def publish(points):
        stats = {t:dict(cpu=value, mem_used=8, mem_total=10, disk_pct=52) for t,value in points}
        row.update(sampled_at=max(stats), stats=stats[max(stats)])
        win.publish(pair, stats)

    def tick(now):
        with patch('app_scheduler.time.time', return_value=now):
            return s._run_node_alerts('ops', cfg, mon)

    return s, win, publish, tick, mon


def test_peak_and_recovery_in_one_batch_keep_separate_evidence():
    s, win, publish, tick, mon = fixture()
    mon['node_alerts']['rules'][0]['recovery_sec'] = 0
    publish([(1004, 11), (1002, 88.1), (1000, 21)])
    win.signal.assert_called_once()
    result = tick(1005)
    assert (result['alerts'], result['recoveries']) == (1, 1)
    records = [call.args[0] for call in s.api.append_ops_alert_record.call_args_list]
    assert [r['machines'][0]['stats']['cpu'] for r in records] == [88.1, 11]
    assert [r['ts'] for r in records] == [1002000, 1004000]
    assert not mon['node_alerts']['runtime_state']['active_alerts']
    assert tick(1006)['alerts'] == 0
    assert s.api.send_ops_notify.call_count == 4
    s.api._quick_shell_on_machine.assert_not_called()
    s.machine_pool.store._repository.assert_not_called()


def test_process_evidence_stays_with_peak_through_email_and_archive():
    from machine_pool import MachinePool
    s, win, publish, tick, mon = fixture()
    mon['node_alerts']['rules'][0]['recovery_sec'] = 0
    pair = ('CN', 'worker')
    row = s.machine_pool.read.return_value[pair]
    points = {}
    for at, cpu, name in [(1002, 99.7, 'busy-worker'), (1004, 3, 'idle-worker')]:
        proc = dict(pid=21, cpu=1900 if at == 1002 else 2, host_cpu=95 if at == 1002 else .1,
                    name=name, container_id='a'*64,
                    cmdline='do-not-store')
        sample = dict(status='partial', seconds=2, exited=1, top=[proc])
        _, points[at] = MachinePool._reading(dict(at=at, stats=dict(
            mem_total=100, mem_used=8, cores=20, cpu=cpu, sample_seconds=2, cpu_sample=sample)))
    row.update(sampled_at=1004, stats=points[1004], resources_at=990,
               resources={'cpu_top': [dict(name='stale-worker', cpu=42)],
                          'docker': {'containers': [dict(ID='a'*12, Names='orders')]}})
    win.publish(pair, points)
    tick(1005)
    records = s.api.append_ops_alert_record.call_args_list
    nodes = [call.kwargs['snapshot']()['nodes'][0] for call in records]
    assert [node['cpu_top'][0]['name'] for node in nodes] == ['busy-worker', 'idle-worker']
    assert nodes[0]['cpu_top'][0]['container_name'] == 'orders'
    assert nodes[0]['cpu_sample'] == dict(status='partial', seconds=2, exited=1)
    assert 'do-not-store' not in str(points)
    assert 'cpu_sample' not in MachinePool.public_snapshot(row)['stats']
    html = next(c.args[0]['targets'][0]['body_html'] for c in s.api.send_ops_notify.call_args_list
                if c.args[0]['targets'][0]['type'] == 'email')
    assert 'busy-worker' in html and '1900%' in html and '单核' in html and '整机 95%' in html
    assert 'idle-worker' not in html and 'stale-worker' not in html
    s.api._quick_shell_on_machine.assert_not_called()


def test_replayed_numeric_sample_never_borrows_processes():
    s, win, publish, tick, mon = fixture()
    s._active_alert_snapshots = {'m': {'machine': ('CN', {'role': 'worker'}),
        'snapshot': {'resources_at': 1004, 'resources': {'cpu_top': [{'name': 'stale'}]}}}}
    hit = dict(machine_id='m', metric='cpu', _sample_frame={'m': (1002, 99, {'cpu': 99})})
    node, = s._node_snapshot_nodes(hit)
    assert node['cpu_top'] == [] and node['cpu_sample']['status'] == 'unavailable'
    hit['rule'] = {'snapshot_top': False}
    hit['_sample_frame']['m'][2]['cpu_sample'] = {'status': 'ok', 'top': [{'name': 'private'}]}
    node, = s._node_snapshot_nodes(hit)
    assert not node['cpu_top'] and 'cpu_sample' not in node and 'cpu_sample' not in node['stats']


def test_resource_digest_keeps_metric_history_and_retries_only_failed_channel():
    s, win, publish, tick, mon = fixture()
    rules = mon['node_alerts']['rules']
    rules.append(dict(rules[0], id='mem', name='内存', metric='mem', alert_level='critical'))
    s.api.send_ops_notify.side_effect = [{'ok': False, 'error': 'smtp'}, {'ok': True}, {'ok': True}]
    publish([(1000, 91)])
    assert tick(1000)['alerts'] == 2
    targets = [call.args[0]['targets'][0] for call in s.api.send_ops_notify.call_args_list]
    assert [t['type'] for t in targets] == ['email', 'dingtalk']
    records = [call.args[0] for call in s.api.append_ops_alert_record.call_args_list]
    assert {r['rule_id'] for r in records} == {'cpu', 'mem'}
    assert len({r['incident_key'] for r in records}) == 2
    assert all([d['ok'] for d in r['deliveries']] == [False, True] for r in records)
    for target in targets:
        assert '紧急告警' in target['title'] and '1 台节点' in target['title']
        assert 'CPU' in target['body'] and '内存' in target['body']
        assert {m['record_id'] for m in target['meta']['items']} == {r['id'] for r in records}
    assert 'CPU' in targets[0]['body_html'] and '内存' in targets[0]['body_html']
    assert all(r['id'] in targets[1]['body'] for r in records)
    publish([(1002, 92)])
    tick(1002)
    assert s.api.send_ops_notify.call_count == 2
    publish([(t, 93) for t in range(1004, 1061, 2)])
    tick(1060)
    assert s.api.send_ops_notify.call_count == 3
    retry = s.api.send_ops_notify.call_args.args[0]['targets'][0]
    assert retry['type'] == 'email' and len(retry['meta']['items']) == 2
    s.api._quick_shell_on_machine.assert_not_called()


def test_resource_digest_isolates_recipients_and_recovery():
    s, _, _, _, mon = fixture()
    def hit(mid, recipients, recovery=False):
        rule = dict(id='cpu', name='CPU', type='resource', metric='cpu',
                    notify_ways=[dict(account_id='smtp', recipient_user_ids=recipients)])
        return dict(id='cpu', rule=rule, kind='resource', metric='cpu', machine_id=mid, node=mid,
                    region='CN', value=55 if recovery else 88, threshold=70, recovery=recovery)
    s._notify_node('ops', mon, [hit('a', ['u', 'v']), hit('b', ['v', 'u']), hit('c', ['v']),
                                hit('d', ['u', 'v'], True), hit('e', ['u', 'v'], True)])
    targets = [call.args[0]['targets'][0] for call in s.api.send_ops_notify.call_args_list]
    assert len(targets) == 3
    assert targets[0]['meta']['machine_ids'] == ['a', 'b']
    assert targets[1]['meta']['machine_id'] == 'c'
    assert targets[2]['meta']['machine_ids'] == ['d', 'e']
    assert '告警恢复' in targets[2]['title']
    assert s.api.append_ops_alert_record.call_count == 5


def test_resource_digest_keeps_inbox_priority_and_custom_webhook_fields():
    s, _, _, _, mon = fixture()
    mon['notify']['accounts'] = [dict(id='box', type='inbox'), dict(id='hook', type='http')]
    def hit(mid, priority):
        rule = dict(id='cpu', name='CPU', type='resource', metric='cpu', notify_ways=[
            dict(account_id='box', inbox_priority=priority),
            dict(account_id='hook', var_tpls={'host': '{{node}}'}),
        ])
        return dict(id='cpu', rule=rule, kind='resource', metric='cpu', machine_id=mid, node=mid,
                    region='CN', value=88, threshold=70)
    s._notify_node('ops', mon, [hit('a', 'normal'), hit('b', 'normal'), hit('c', 'urgent')])
    targets = [call.args[0]['targets'][0] for call in s.api.send_ops_notify.call_args_list]
    boxes = [t for t in targets if t['type'] == 'inbox']
    assert [t['inbox_priority'] for t in boxes] == ['normal', 'urgent']
    assert boxes[0]['meta']['machine_ids'] == ['a', 'b']
    assert [t['http_vars']['host'] for t in targets if t['type'] == 'http'] == ['a', 'b', 'c']


def test_duration_excludes_missing_samples_and_scheduler_delay():
    s, win, publish, tick, mon = fixture(6)
    publish([(1000, 75), (1002, 85)])
    assert tick(1002)['alerts'] == 0
    publish([(1010, 90), (1012, 95)])
    result = tick(1012)
    assert not result['alerts'] and '采样中断' in str(result['diagnostics'])
    win.signal.assert_not_called()
    publish([(1014, 80), (1016, 78)])
    win.signal.assert_called_once()
    assert tick(1018)['alerts'] == 1
    publish([(1018, 12)])
    assert tick(1019)['recoveries'] == 0
    publish([(t, 12) for t in range(1020, 1049, 2)])
    assert tick(1049)['recoveries'] == 1


def test_recovery_needs_new_samples_and_restarts_after_relapse_or_gap():
    s, win, publish, tick, mon = fixture()
    publish([(1000, 90), (1002, 20)])
    result = tick(1002)
    assert (result['alerts'], result['recoveries']) == (1, 0)
    assert s.api.send_ops_notify.call_count == 2
    assert tick(1004)['recoveries'] == 0
    publish([(t, 80 if t == 1026 else 21) for t in range(1004, 1035, 2)])
    assert tick(1034)['recoveries'] == 0
    publish([(t, 22) for t in range(1040, 1069, 2)])
    assert tick(1068)['recoveries'] == 0
    assert tick(1070)['recoveries'] == 0
    win.signal.reset_mock()
    publish([(1070, 24)])
    win.signal.assert_called_once()
    result = tick(1071)
    assert result['recoveries'] == 1 and result['recovered'][0]['value'] == 24
    assert not mon['node_alerts']['runtime_state']['active_alerts']
    assert tick(1072)['recoveries'] == 0
    assert s.api.send_ops_notify.call_count == 4


def test_delayed_batch_cannot_send_both_notices_even_after_long_normal_tail():
    s, win, publish, tick, mon = fixture()
    mon['node_alerts']['rules'][0]['recovery_sec'] = 10
    publish([(1000, 88)] + [(t, 20) for t in range(1002, 1015, 2)])
    assert tick(1014)['recoveries'] == 0
    publish([(t, 19) for t in range(1016, 1025, 2)])
    assert tick(1024)['recoveries'] == 1


def test_failure_retries_only_failed_channel_and_records_decisions():
    s, win, publish, tick, mon = fixture()
    s.api.send_ops_notify.side_effect = [{'ok':False, 'error':'smtp'}, {'ok':True}, {'ok':True}]
    publish([(1000, 80)])
    assert '发送失败' in str(tick(1000)['diagnostics'])
    publish([(1002, 84)])
    log = Mock()
    ctx = current_run_log.set(log)
    try:
        assert '冷却中' in str(tick(1002)['diagnostics'])
    finally:
        current_run_log.reset(ctx)
    assert '等待重试' in log.call_args.args[1]
    publish([(t, 80) for t in range(1004,1061,2)])
    assert win.signal.call_count == 2
    tick(1060)
    assert [call.args[0]['targets'][0]['type'] for call in s.api.send_ops_notify.call_args_list] == [
        'email', 'dingtalk', 'email']


def test_restart_replays_raw_archive_only_after_checkpoint():
    s, win, publish, tick, mon = fixture()
    publish([(1000, 25)])
    tick(1000)
    win.rows.clear()
    repo = Mock()
    repo.cursor.fetchall.return_value = [dict(sampled_at=datetime.fromtimestamp(1002,timezone.utc).replace(tzinfo=None),
                                               cpu_percent=92, memory_percent=67, disk_percent=49,
                                               swap_percent=5, load_1=2)]
    s.machine_pool.store._repository.return_value = nullcontext((repo, None))
    publish([(1006, 20)])
    assert tick(1006)['alerts'] == 1
    assert 'pool_2s' in repo.cursor.execute.call_args.args[1]
    assert s.api.append_ops_alert_record.call_args_list[0].args[0]['machines'][0]['stats']['cpu'] == 92
    assert tick(1007)['alerts'] == 0
    repo.cursor.execute.assert_called_once()
    s.api._quick_shell_on_machine.assert_not_called()


def test_queue_coalesces_and_rechecks_enabled_definition():
    repo = Mock()
    store = Mock()
    store._repository.return_value = nullcontext((repo, None))
    queue = TaskQueue(store, Mock())
    queue._enqueue = Mock()
    queue.signal_samples()
    queue.signal_samples()
    store._repository.assert_not_called()
    queue._queue_samples()
    assert not queue._sample_due.is_set()
    queue._enqueue.assert_called_once()
    assert "enabled=1" in repo.cursor.execute.call_args.args[0]
    repo.cursor.fetchone.return_value = None
    queue._queue_samples()
    queue._enqueue.assert_called_once()
