import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from queue import Queue
import sys
import tempfile
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import node_sampler


class NodeSamplerTests(unittest.TestCase):
    def test_agent_writes_two_second_samples_and_reads_incrementally_without_duplicate_process(self):
        filesystem_lock = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=Mock(side_effect=BlockingIOError))
        elapsed = 0

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds

        epoch = 1700000000
        clock = SimpleNamespace(time=lambda: epoch + elapsed, monotonic=lambda: elapsed, sleep=sleep)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scope = {'__name__': 'sampler_fixture', '__file__': str(root / 'collector.py')}
            with patch.dict(sys.modules, {'fcntl': filesystem_lock}):
                exec(compile(node_sampler._SOURCE, 'sampler-agent', 'exec'), scope)
            scope.update(time=clock, signal=SimpleNamespace(signal=Mock(), SIGHUP=1, SIG_IGN=1),
                         counters=lambda **kwargs: {'boot': 'boot', 'uptime': elapsed},
                         overview_from=lambda previous, current: {'cpu': 22, 'mem_total': 16384})
            (root / 'lease').write_text('v1 7', encoding='utf-8')
            scope['collect'](root, 'v1')
            samples = [json.loads(line) for line in (root / 'samples.jsonl').read_text().splitlines()]
            self.assertEqual([row['at'] for row in samples], [epoch + 2, epoch + 4, epoch + 6])
            self.assertEqual(elapsed, 8)
            with patch.object(scope['subprocess'], 'Popen') as launch:
                batch = scope['read'](root, 'v1', epoch + 2)
                launch.assert_not_called()
                self.assertEqual([row['at'] for row in batch['samples']], [epoch + 4, epoch + 6])
                self.assertEqual(batch['latest'], samples[-1])
                filesystem_lock.flock.side_effect = None
                scope['read'](root, 'v2', epoch + 6)
                self.assertEqual(launch.call_args.args[0][-2:], ['collect', 'v2'])
                self.assertEqual(len(launch.call_args.kwargs['pass_fds']), 1)
            self.assertEqual((root / 'lease').read_text().split()[0], 'v2')
            scope['collect'](root, 'v1')
            self.assertEqual(elapsed, 8)
            scope['private_dir'] = Mock()
            with patch.object(sys, 'argv', ['collector.py', 'stop', 'v2']), patch('builtins.print'):
                scope['main']()
            self.assertFalse((root / 'lease').exists())

    def test_probe_only_uploads_source_after_missing_marker(self):
        probe = node_sampler.sampler_command(27, 1700000000)
        install = node_sampler.sampler_command(27, 1700000000, install=True)
        self.assertIn('/27/collector.py', probe)
        self.assertIn('sampler_install_required', probe)
        self.assertNotIn('def collect', probe)
        self.assertIn('def collect', install)

    def test_archive_retries_failed_transaction_before_confirming_redis(self):
        from machine_pool import MachinePool, db
        pool = MachinePool.__new__(MachinePool)
        pool.store = object()
        pool._fallback_queue, pool._fallback_pending, pool._fallback_lock = Queue(), [], Lock()
        pool.cache = Mock()
        record = {'kind': 'sample', 'machine_id': '27', 'region_id': '4', 'time': 120, 'metrics': {'cpu': 35}}
        pool.cache.archive_status.return_value = (1, 120, 0, None)
        pool.cache.archive_batch.return_value = ([('120000-0', {'data': json.dumps(record)})], [])
        settings = {'archive_interval_seconds': 30, 'archive_batch_size': 50}
        with patch.object(db, 'collector_lease', return_value=nullcontext(True)), \
             patch.object(db, 'write_archive', side_effect=[RuntimeError('database unavailable'), {('27', '4', 120)}]) as write:
            pool._archive_once(settings, 149)
            write.assert_not_called()
            with self.assertRaises(RuntimeError):
                pool._archive_once(settings, 150)
            pool.cache.acknowledge.assert_not_called()
            pool._archive_once(settings, 151)
        self.assertEqual(write.call_args.args, (pool.store, [record], []))
        self.assertEqual(pool.cache.acknowledge.call_args.args[:3], (['120000-0'], [], {('27', '4', 120)}))

    def test_retention_settings_persist_and_use_independent_cutoffs(self):
        from database import machine_pool as db
        repo = Mock()
        repo.rows.return_value = []
        store = SimpleNamespace(_repository=lambda **_: nullcontext((repo, None)))
        self.assertEqual({key: db.read_settings(store)[key] for key in db.RETENTION_DEFAULTS}, db.RETENTION_DEFAULTS)
        updated = db.write_settings(store, 'all', [], 0, set(), retention={
            'raw_retention_days': 4, 'rollup_retention_days': 45, 'log_retention_days': 12})
        self.assertEqual(updated['revision'], 1)
        repo.rows.return_value = [{'id': 1, **repo.insert.call_args.args[1]}]
        self.assertEqual(db.read_settings(store), updated)
        self.assertIsNone(db.write_settings(store, 'all', [], 0, set(), retention={'raw_retention_days': 1}))
        with self.assertRaisesRegex(ValueError, '保留天数'):
            db.write_settings(store, 'all', [], 1, set(), retention={'raw_retention_days': 0})
        now = datetime(2026, 12, 4, 19, 50)
        repo.cursor.execute.side_effect = [1000, 10, 20, 30, 40]
        with patch.object(db, 'utc_now', return_value=now):
            self.assertTrue(db.expire_history(store))
        self.assertEqual([call.args[1] for call in repo.cursor.execute.call_args_list], [
            (db.RAW_SOURCE, now - timedelta(days=4), 1000),
            (db.ROLLUP_SOURCE, now - timedelta(days=45), 1000),
            (db.ROLLUP_PEAK_SOURCE, now - timedelta(days=45), 1000),
            (db.ROLLUP_LOW_SOURCE, now - timedelta(days=45), 1000),
            (now - timedelta(days=12), 5000),
        ])
        paused = db.write_settings(store, 'all', [], 1, set(), retention={'retention_enabled': False})
        repo.rows.return_value = [{'id': 1, **repo.update.call_args.args[2]}]
        self.assertEqual(paused['raw_retention_days'], 4)
        repo.cursor.reset_mock()
        self.assertFalse(db.expire_history(store))
        repo.cursor.execute.assert_not_called()

    def test_redis_live_read_and_publish_keep_sql_off_the_hot_path(self):
        from machine_pool import MachinePool, db
        with tempfile.TemporaryDirectory() as conf, patch.dict('os.environ', {'CDP_REDIS_HOST': ''}):
            store = SimpleNamespace(_connection_options={'host': 'db', 'port': 3306, 'database': 'app'})
            pool = MachinePool(Mock(), store, conf, lambda stats, key: stats.get(key))
        cache = pool.cache
        cache.client = Mock()
        pipe = Mock()
        cache.client.pipeline.return_value = nullcontext(pipe)
        cache.client.setex.return_value = True
        pipe.execute.return_value = []
        pair = ('CN', 'manager')
        snapshot = {'machine_id': '27', 'attempted_at': 122, 'sampled_at': 122, 'state': 'ok', 'stats': {'cpu': 35}, 'error': None}
        records = db.archive_records({'machine_id': '27', 'region_id': '4'}, snapshot, [(122, {'cpu': 35})], log=True)
        self.assertTrue(cache.publish(pair, snapshot, records))
        self.assertEqual(pipe.xadd.call_count, 3)
        self.assertEqual(pipe.xadd.call_args_list[0].args[0], cache.stream)
        self.assertEqual(cache.client.setex.call_args.args[0], cache._key(pair))
        details = {'machine_id': '27', 'containers': [], 'containers_at': 122}
        cache.client.mget.return_value = [json.dumps(snapshot), json.dumps(details)]
        with patch.object(db, 'read_snapshots') as query:
            self.assertEqual(pool.read([pair], include_details=True)[pair]['containers'], [])
            query.assert_not_called()

    def test_direct_sampler_uses_authorized_saved_machine_credentials_without_session(self):
        from machine_pool import MachinePool
        pool = MachinePool.__new__(MachinePool)
        pool.api = SimpleNamespace(_bastion_can_access_machine=Mock(side_effect=lambda cfg, uid, *args: uid == 'owner'))
        pool.store = SimpleNamespace(load_user_prefs=Mock(return_value={
            'machine_creds': {'A:worker': {'user': 'monitor', 'password': 'fixture', 'auth_mode': 'password'}},
        }))
        machine = {'role': 'worker', 'ip': '192.0.2.1', 'port': 2222}
        cfg = {'users': [{'id': 'other'}, {'id': 'owner'}]}
        target = pool._direct_target(cfg, 'A', {}, machine, {})
        self.assertEqual(target, ('', 'owner', '192.0.2.1', 2222, 'monitor', '', 'fixture', 'password'))
        self.assertEqual(pool._target({}, machine, {'direct_target': target}, None), (target, None))
        pool.store.load_user_prefs.assert_called_once_with('owner')

    def test_sample_details_and_alert_share_connection_until_transport_fails(self):
        from machine_pool import MachinePool

        pool = MachinePool.__new__(MachinePool)
        transport = Mock(is_active=Mock(return_value=True))
        client = Mock(get_transport=Mock(return_value=transport))
        replacement = Mock(get_transport=Mock(return_value=Mock(is_active=Mock(return_value=True))))
        ssh = SimpleNamespace(open_pool_connection=Mock(side_effect=[(client, None), (replacement, None)]),
                              _close_bastion_transport=Mock(), _node_disk_top_cmd=Mock(return_value='disk-ranking'))
        pool.api = SimpleNamespace(_ssh_mgr=ssh)
        pool._connections, pool._connection_lock = {}, Lock()
        pool._policy, pool.stop_event, pool.interval = None, Event(), 30
        pool._cfg, pool._inventory_ids, pool._collector_run = {}, {('A', 'worker'): '27'}, Event()
        pool.cache = Mock()
        target = ('', 'owner', '192.0.2.1', 22, 'monitor', '', 'fixture', 'password')
        candidate = {'machine_id': '27', 'target_region': 'A', 'target_role': 'worker', 'direct_target': target}
        run = pool._collector_run
        sample_started = Event()
        allow_sample = Event()
        pause_sampler = False

        def execute(conn, command, timeout, **options):
            self.assertIs(conn, client if transport.is_active.return_value else replacement)
            self.assertFalse(options.get('use_pty'))
            if command.startswith('LC_ALL=C sudo'):
                return {'ok': False, 'error': 'sudo: a password is required'}
            if command == 'python3 -':
                self.assertEqual(options['input_text'], 'detail script')
                return {'ok': True, 'output': '{"docker":{},"swarm":{}}'}
            if command == 'disk-ranking':
                return {'ok': True, 'output': '{"disk_top":{"items":[]}}'}
            if pause_sampler:
                sample_started.set()
                self.assertTrue(allow_sample.wait(5))
            return {'ok': True, 'output': '{"remote_time":123}'}

        pool._exec_pool_command = Mock(side_effect=execute)
        self.assertEqual(pool._fetch_samples('27', {}, {}, candidate, None, 0, run)['remote_time'], 123)
        entry = pool._connections['27']
        pause_sampler = True
        with ThreadPoolExecutor(max_workers=1) as workers:
            sample = workers.submit(pool._fetch_samples, '27', {}, {}, candidate, None, 0, run)
            try:
                self.assertTrue(sample_started.wait(5))
                for _ in range(2):
                    pool._read_details({}, {}, {}, [(candidate, None)], entry, 'detail script', run)
                self.assertTrue(pool.collect_alert_disk_top('A', 'worker')['ok'])
            finally:
                allow_sample.set()
            self.assertEqual(sample.result()['remote_time'], 123)
        ssh.open_pool_connection.assert_called_once_with(*target)
        self.assertEqual(pool.cache.put_details.call_count, 2)
        self.assertEqual(sum(call.args[1].startswith('LC_ALL=C sudo')
                             for call in pool._exec_pool_command.call_args_list), 1)
        client.close.assert_not_called()

        transport.is_active.return_value = False
        self.assertEqual(pool._fetch_samples('27', {}, {}, candidate, None, 0, run)['remote_time'], 123)
        self.assertIs(pool._connections['27'].client, replacement)
        self.assertEqual(ssh.open_pool_connection.call_count, 2)
        client.close.assert_called_once()

    def test_command_timeout_cancels_only_the_channel(self):
        from machine_pool import MachinePool

        pool = MachinePool.__new__(MachinePool)
        channel, client = Mock(), Mock()
        callback = None

        def timer(timeout, on_timeout):
            nonlocal callback
            callback = on_timeout
            return Mock()

        def execute(conn, command, timeout, *, open_channel, channel_cb):
            self.assertTrue(open_channel)
            channel_cb(channel)
            callback()
            channel_cb(None)
            return {'ok': False}

        pool.api = SimpleNamespace(_ssh_mgr=SimpleNamespace(_exec_client_command=execute))
        with patch('machine_pool.threading.Timer', side_effect=timer):
            result = pool._exec_pool_command(client, 'collect', 5)
        self.assertEqual(result, {'ok': False, 'error': '采集命令超时', 'channel_opened': True})
        channel.close.assert_called_once()
        client.close.assert_not_called()

    def test_registered_node_reads_overview_and_swarm_usage_from_pool_even_with_legacy_live_flag(self):
        from main import AppAPI
        from machine_pool import MachinePool
        api = AppAPI.__new__(AppAPI)
        api._ssh_mgr = SimpleNamespace(
            _lock=nullcontext(), _NODE_STATS_BODY={'overview': None, 'swarm_usage': None},
            _conns={'tab': {'via_bastion': True, 'region_code': 'A', 'machine_role': 'manager'}},
            fetch_node_stats=Mock(return_value={'ok': True, 'stats': {'swarm_usage': {'tasks': []}}}),
        )
        pool = MachinePool.__new__(MachinePool)
        pool.interval, pool.thread, pool._unavailable = 60, None, {}
        pool.managed_pairs = lambda pairs: set(pairs)
        pool.read = Mock(return_value={('A', 'manager'): {'state': 'ok', 'sampled_at': 1000, 'source': 'redis',
            'stats': {'mem_total': 16384, 'cpu': 12}, 'swarm': {'usage': {'tasks': []}, 'collected_at': 998}}})
        api._machine_pool = pool
        with patch('main.time.time', return_value=1002):
            view = api.ssh_node_stats('tab', 'overview', base_cfg={})
            self.assertEqual((view['collected_at'], view['stats']['cpu']), (1000, 12))
            api._ssh_mgr.fetch_node_stats.assert_not_called()
            swarm = api.ssh_node_stats('tab', 'swarm_usage', base_cfg={})
            live = api.ssh_node_stats('tab', 'overview', {'_live': True}, base_cfg={})
        self.assertEqual(swarm['stats']['swarm_usage']['memory_total_bytes'], 16384 * 1024)
        self.assertEqual((live['source'], live['collected_at'], live['stats']['cpu']), ('redis', 1000, 12))
        api._ssh_mgr.fetch_node_stats.assert_not_called()

    def test_redis_miss_preserves_archived_snapshot_and_explains_collection_failure(self):
        from machine_pool import MachinePool, db
        pool = MachinePool.__new__(MachinePool)
        pool.store, pool.cache, pool._policy = object(), Mock(), None
        good, missing = ('A', 'manager'), ('A', 'worker')
        pool.thread = None
        pool._inventory_ids = {good: '7', missing: '8'}
        pool._unavailable = {missing: 'no_usable_session'}
        pool._fallback_live, pool._fallback_live_lock = {}, Lock()
        pool.cache.read.return_value = {good: {'machine_id': '7', 'state': 'error', 'error': 'ssh_key_missing'}}
        old = {'machine_id': '8', 'sampled_at': 850, 'state': 'ok', 'stats': {'cpu': 30}}
        with patch.object(db, 'read_snapshots', return_value={missing: old}) as archived:
            rows = pool.read([good, missing])
        archived.assert_called_once_with(pool.store, [missing])
        self.assertEqual(rows[good]['source'], 'redis')
        self.assertEqual(pool.snapshot_view(good, rows[good], now=1000)['state'], 'error')
        view = pool.snapshot_view(missing, rows[missing], now=1000)
        self.assertEqual((view['source'], view['stats']['cpu'], view['reason']), ('mysql', 30, '无有效堡垒机会话'))

    def test_overview_uses_ssh_when_redis_has_no_fresh_metrics(self):
        from main import AppAPI
        api = AppAPI.__new__(AppAPI)
        api._ssh_mgr = SimpleNamespace(_NODE_STATS_BODY={'overview': None}, fetch_node_stats=Mock(
            return_value={'ok': True, 'stats': {'mem_total': 1024, 'cpu': 17}, 'collected_at': 1234}))
        rows = (None, {'state': 'disabled'}, {'state': 'waiting'}, {'state': 'stale', 'source': 'redis'},
                {'state': 'ok', 'source': 'mysql', 'stats': {'cpu': 31}})
        api._connection_pool_read = Mock(side_effect=rows)
        for row in rows:
            with self.subTest(row=row):
                result = api.ssh_node_stats('tab', 'overview', {'_live': True}, base_cfg={})
                self.assertEqual((result['source'], result['stats']['cpu']), ('ssh', 17))
        self.assertEqual(api._ssh_mgr.fetch_node_stats.call_count, len(rows))

    def test_swarm_task_only_read_bypasses_incomplete_redis_data(self):
        from main import AppAPI
        api = AppAPI.__new__(AppAPI)
        metrics = {'swarm_usage': {'node_id': 'worker', 'tasks': [{'task_id': 'task', 'memory_bytes': 512}]}}
        api._ssh_mgr = SimpleNamespace(_NODE_STATS_BODY={'swarm_usage_only': None}, fetch_node_stats=Mock(
            return_value={'ok': True, 'stats': metrics, 'collected_at': 1245}))
        api._connection_pool_read = Mock(side_effect=AssertionError('task memory fallback accessed Redis again'))
        result = api.ssh_node_stats('ops', 'swarm_usage_only', base_cfg={})
        self.assertEqual((result['source'], result['stats']), ('ssh', metrics))
        api._ssh_mgr.fetch_node_stats.assert_called_once_with(
            'ops', section='swarm_usage_only', cfg_override={}, deploy_override=None)

    def test_docker_console_live_request_skips_redis_for_docker_and_overview(self):
        from main import AppAPI
        api = AppAPI.__new__(AppAPI)
        api._ssh_mgr = SimpleNamespace(_NODE_STATS_BODY={'docker': None, 'overview': None},
                                     fetch_node_stats=Mock(return_value={'ok': True, 'stats': {}}))
        api._connection_pool_read = Mock(side_effect=AssertionError('live Docker read accessed Redis'))
        for section in ('docker', 'overview'):
            result = api.ssh_node_stats('ops', section, {'_ssh_only': True, '_live': True}, base_cfg={})
            self.assertEqual(result['source'], 'ssh')
            api._ssh_mgr.fetch_node_stats.assert_called_with(
                'ops', section=section, cfg_override={}, deploy_override={}, live=True)
