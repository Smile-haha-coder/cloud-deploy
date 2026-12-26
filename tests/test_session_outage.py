from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app_scheduler import AppScheduler
from machine_pool import MachinePool
import pytest


def test_snapshot_view_exposes_session_failure():
    pool = MachinePool.__new__(MachinePool)
    pair = ('EU', 'worker')
    pool._unavailable = {pair: 'no_usable_session'}
    row = {'state': 'ok', 'sampled_at': 1000, 'stats': {'cpu': 99}}
    view = pool.snapshot_view(pair, row, now=1001)
    assert view['state'] == 'error'
    assert '堡垒机会话' in view['reason']


@pytest.mark.parametrize('kinds', [
    ('resource', 'docker_service', 'swarm_restart', 'heartbeat'),
    ('docker_service',),
    ('swarm_restart',),
])
def test_session_outage_and_recovery_are_single_notifications(kinds):
    scheduler = AppScheduler.__new__(AppScheduler)
    scheduler._bas_worker_lock = Lock()
    scheduler._bas_job_keys = set()
    scheduler._bas_last = {'fail:alice:EU:worker': 1010}
    send = Mock(return_value={'ok': True})
    persist = Mock()
    remote = Mock()
    scheduler.api = SimpleNamespace(get_sessions=Mock(return_value=[]), append_ops_alert_record=persist,
                                    send_ops_notify=send, _quick_shell_on_machine=remote, _L=Mock())
    pair = ('EU', 'worker')
    row = {'state': 'error', 'error': 'no_usable_session', 'sampled_at': 1000,
           'stats': {'cpu': 99, 'mem_used': 90, 'mem_total': 100},
           'resources_at': 1000, 'containers_at': 1000, 'swarm': {}}
    scheduler.machine_pool = SimpleNamespace(read=Mock(return_value={pair: row}),
                                             managed_pairs=lambda keys: set(keys),
                                             fresh_seconds=25, detail_fresh_seconds=180)
    cfg = {'regions': {'EU': {'machines': [{'id': 'm', 'role': 'worker', 'conn_type': 'bastion'}]}}}
    rules = [dict(id=kind, type=kind, name=kind, metric='cpu', threshold=70,
                  service_name='*', duration_sec=30, recovery_sec=0, cooldown_sec=60,
                  channels=['email'], channel_account_ids={'email': 'smtp'})
             for kind in kinds]
    mon = {'node_alerts': {'rules': rules}, '_node_history_revision': 1,
           'notify': {'accounts': [{'id': 'smtp', 'type': 'email'}]}}

    def tick(at):
        with patch('app_scheduler.time.time', return_value=at):
            return scheduler._run_node_alerts('alice', cfg, mon)

    tick(1020)
    first_result = tick(1031)
    assert first_result['hits'][0]['kind'] == 'heartbeat'
    assert '堡垒机会话' in first_result['hits'][0]['status']
    assert '申请或续期失败' in first_result['hits'][0]['status']
    assert '堡垒机会话' in send.call_args.args[0]['targets'][0]['body_html']
    first = send.call_count
    assert first == 1
    assert tick(1100)['alerts'] == 0
    assert tick(1700)['alerts'] == 0
    assert send.call_count == first
    row.update(state='ok', error=None, sampled_at=1701,
               stats={'cpu': 10, 'mem_used': 20, 'mem_total': 100})
    tick(1702)
    assert send.call_count == first + 1
    tick(1703)
    assert send.call_count == first + 1
    row.update(state='error', error='no_usable_session')
    again = tick(1740)
    assert again['alerts'] == 1
    assert '申请或续期失败' not in again['hits'][0]['status']
    assert send.call_count == first + 2
    remote.assert_not_called()


def test_first_session_missing_blocks_cached_details_until_new_sample():
    scheduler = AppScheduler.__new__(AppScheduler)
    scheduler.api = SimpleNamespace(_L=Mock())
    scheduler._notify_node = Mock()
    pool = MachinePool.__new__(MachinePool)
    pair = ('EU', 'manager')
    pool._unavailable = {pair: 'no_usable_session'}
    rows = {}
    scheduler.machine_pool = SimpleNamespace(read=lambda *a, **kw: rows, snapshot_view=pool.snapshot_view,
                                             fresh_seconds=25, detail_fresh_seconds=180, managed_pairs=set)
    cfg = {'regions': {'EU': {'type': 'bastion', 'machines': [{'id': 'm', 'role': 'manager'}]}}}
    rules = [dict(id=k, type=k, recovery_sec=0, service_name='app', metric='cpu', threshold=80)
             for k in ['resource', 'docker_service', 'swarm_restart']]
    mon = {'node_alerts': {'rules': rules}}

    def tick(at):
        with patch('app_scheduler.time.time', return_value=at):
            return scheduler._run_node_alerts('alice', cfg, mon)

    assert tick(1000)['alerts'] == 0
    assert tick(1031)['alerts'] == 1
    rows[pair] = dict(state='ok', sampled_at=1032, stats={'cpu': 99}, containers=[], containers_at=1029,
                      swarm={'collected_at': 1029, 'signals': {'app': {'replicas_actual': 0, 'replicas_desired': 1}}})
    assert tick(1033)['alerts'] == 0
    pool._unavailable.clear()
    assert tick(1034)['recoveries'] == 0
    rows[pair].update(sampled_at=1035, stats={'cpu': 2})
    result = tick(1036)
    assert (result['alerts'], result['recoveries']) == (0, 1)
    assert scheduler._notify_node.call_count == 2
