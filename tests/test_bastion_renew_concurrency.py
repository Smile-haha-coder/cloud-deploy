import threading
import time

from app_scheduler import AppScheduler


def test_bastion_jobs_run_concurrently_with_bounded_workers():
    scheduler = AppScheduler.__new__(AppScheduler)
    scheduler._bas_worker_lock = threading.Lock()
    scheduler._bas_jobs = [{'mid': str(i), 'owner': 'alice', 'region': 'AP', 'role': str(i)} for i in range(8)]
    scheduler._bas_job_keys = set()
    scheduler._bas_last_run = {}
    scheduler._bas_worker = threading.current_thread()
    scheduler._bas_last_by_user = {}
    scheduler._push_js = lambda *args, **kwargs: None
    lock = threading.Lock()
    active = peak = 0

    def run(job, batch):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(.03)
        with lock:
            active -= 1
        return [job['mid']], [], {}

    scheduler._bas_run_job = run
    scheduler._bas_worker_loop()
    assert 1 < peak <= 4
    assert len(scheduler._bas_last_run['applied']) == 8
    assert scheduler._bas_worker is None


def test_same_region_verification_is_shared_by_concurrent_jobs():
    from unittest.mock import Mock
    from concurrent.futures import ThreadPoolExecutor
    scheduler = AppScheduler.__new__(AppScheduler)
    jobs = [dict(owner='alice', region='AP' if i < 2 else 'EU', role=str(i)) for i in range(4)]
    batch = {'lock': threading.Lock(), 'checks': {},
             'targets': {'alice': [{'region': j['region'], 'role': j['role']} for j in jobs]}}
    def verify(*args, **kwargs):
        time.sleep(.02)
        return {'ok': True}
    sync = Mock(side_effect=verify)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda job: scheduler._bas_verify_batch(job, batch, sync, 1), jobs))
    assert all(result['ok'] for result in results)
    assert sync.call_count == 1
    assert sync.call_args.args[0] == ''
    assert len(sync.call_args.kwargs['machine_targets']) == 4


def test_partial_batch_only_reports_failed_region_as_unverified():
    scheduler = AppScheduler.__new__(AppScheduler)
    batch = {'lock': threading.Lock(), 'checks': {}, 'targets': {'alice': []}}
    def sync(*args, **kwargs):
        return {'ok': True, 'partial': True, 'error': 'EU timeout',
                'region_results': [{'region': 'AP', 'ok': True}, {'region': 'EU', 'ok': False}]}
    assert scheduler._bas_verify_batch(dict(owner='alice', region='AP'), batch, sync, 1)['ok']
    assert not scheduler._bas_verify_batch(dict(owner='alice', region='EU'), batch, sync, 1)['ok']


def test_expired_bastion_run_no_longer_blocks_scheduler():
    from datetime import timedelta
    from unittest.mock import Mock, patch
    from database.task_queue import TaskQueue, utc_now
    repo = Mock()
    queue = TaskQueue(Mock(), Mock())
    queue._finish = Mock()
    job = dict(id=1, owner_user_id=2, task_type='bastion')
    running = dict(id=7, started_at=utc_now() - timedelta(hours=21), status_code='running')
    repo.cursor.fetchall.return_value = [running]
    with patch('database.task_queue.insert', return_value=8):
        assert queue._enqueue(repo, job, 'scheduled')['queued']
        queue._finish.assert_called_once()
        running['started_at'] = utc_now()
        assert not queue._enqueue(repo, job, 'scheduled')['queued']
        running['started_at'] -= timedelta(hours=21)
        assert not queue._enqueue(repo, dict(job, task_type='node'), 'scheduled')['queued']
        queue._finish.assert_called_once()


def test_active_session_timeout_not_mislabelled_as_missing_session():
    scheduler = AppScheduler.__new__(AppScheduler)
    scheduler._bas_worker_lock = threading.Lock()
    scheduler._bas_job_keys = {'alice:m'}
    scheduler._bas_last = {}
    rules = [{'id': 'r', 'type': 'resource'}]
    snapshots = {'m': {'collection_error': '采集超时', 'sampled_at': 50}}
    blocked = scheduler._session_outages('alice', True, {}, {'m': ('AP', {'conn_type': 'bastion'})},
                                         {'m'}, rules, {'r': ['m']}, snapshots, {}, 100)
    assert not blocked
    assert len(rules) == 1
    assert snapshots['m']['collection_error'] == '采集超时'


def test_production_board_preview_skips_alert_history():
    import main
    from unittest.mock import Mock, patch
    api = main.AppAPI.__new__(main.AppAPI)
    store = Mock()
    store.display_location.return_value = 'mysql:cloud_deploy'
    with patch.object(main, '_mysql_state_store', return_value=store), patch.object(
            api, '_bastion_user_menu_actions', return_value={'read'}):
        assert api.get_dashboard_node_alerts('alice', 'nodeboard_preview', base_cfg={}) == {'ok': True, 'preview': []}
    store._repository.assert_not_called()
