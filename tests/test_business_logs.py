import contextlib
import gzip
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend import business_logs
from main import AppAPI


class BusinessLogsTests(unittest.TestCase):
    def test_tokenized_keywords_preserve_spaces_and_commas_through_normalization(self):
        phrases = {'keywords': [' 请求失败，等待重试 ', 'error, retry'], 'mode': 'all'}
        self.assertEqual(business_logs.normalize_filters(phrases), phrases)
        self.assertEqual(business_logs.normalize_filters('  retry  \n error ')['keywords'], ['retry', 'error'])

    def test_stopping_terminal_query_closes_only_its_exec_channel(self):
        channel = Mock()
        client = Mock()
        client.exec_command.return_value = (Mock(), SimpleNamespace(channel=channel), None)
        cancelled = Mock(side_effect=[False, True])
        with self.assertRaises(ConnectionAbortedError):
            AppAPI._business_log_read(client, '', 'read logs', 1, cancelled=cancelled)
        channel.close.assert_called_once()
        client.close.assert_not_called()

    @unittest.skipUnless(os.open in os.supports_dir_fd and hasattr(signal, 'SIGALRM'), 'requires Linux scanner paths')
    def test_service_query_prefers_single_dated_child_over_root_gc_log(self):
        end = datetime(2026, 12, 8, 16, 8, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            volume = Path(folder)
            (volume / 'iot-boss-gc.log.0.current').write_text('2026-12-08 15:58:00 GC activity\n', encoding='utf-8')
            child = volume / 'pass-iot'
            day = child / '2026-12-08'
            day.mkdir(parents=True)
            (day / 'info.0.log').write_text('2026-12-08 15:58:14 INFO request-id target\n', encoding='utf-8')
            mounts = [{'Type': 'volume', 'Name': 'qc_logs', 'Source': str(volume), 'Destination': '/logs'}]

            def docker_read(args, **kwargs):
                command = args[3]
                if command == 'ps':
                    return 'container-id\n'
                if command == 'inspect':
                    return json.dumps(mounts) + '\t"qc"\n'
                raise AssertionError(args)

            for first_matches in (False, True):
                payload = business_logs.scan_payload('qc_iot-boss', '', 'request-id', end - timedelta(hours=1), end,
                                                     'UTC', 200, '', raw_output=True, first_matches=first_matches)
                output = io.StringIO()
                with patch.object(subprocess, 'check_output', side_effect=docker_read), \
                     patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
                     patch.object(signal, 'alarm'), patch.object(signal, 'signal'), contextlib.redirect_stdout(output):
                    exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), {})
                result = json.loads(output.getvalue())
                self.assertEqual(result['directories'], [str(child)])
                self.assertEqual(result['scope_files'], 1)
                self.assertEqual(result['scope_bytes'], (day / 'info.0.log').stat().st_size)
                self.assertEqual(result['matched'], 1)
                self.assertIn('request-id target', result['entries'][0]['text'])

    def test_terminal_file_catalog_and_query_reuse_current_connection(self):
        api = AppAPI.__new__(AppAPI)
        client = object()
        api._terminal_business_log_connection = lambda *_: (client, '', 'UTC')
        calls = []

        def read(connected_client, _password, _command, _timeout, _max_bytes, payload):
            self.assertIs(connected_client, client)
            request = json.loads(payload)
            calls.append(request)
            if request['operation'] == 'catalog':
                return json.dumps({'catalog': {'cloud-app': ['2026-01-02', '2026-01-03']}})
            return json.dumps({'entries': [{'text': 'log'}]})

        api._business_log_read = read
        result = api.get_terminal_business_log_services('ssh-session', 'user-a', True)
        self.assertEqual(result['dates']['cloud-app'], ['2026-01-02', '2026-01-03'])
        result = api.query_terminal_business_logs('ssh-session', 'cloud-app', '', '', 'user-a', 50,
                                                  ['2026-01-02', '2026-01-03'])
        self.assertTrue(result['file_mode'])
        self.assertEqual(calls[-1]['days'], ['2026-01-03', '2026-01-02'])
        self.assertEqual(calls[-1]['limit'], 50)
        self.assertFalse(calls[-1]['first_matches'])
        self.assertTrue(calls[-1]['raw_output'])
        result = api.query_terminal_business_logs('ssh-session', 'cloud-app', '24h', '', 'user-a', 50,
                                                  watch={'file_mode': True, 'positions': {'1:2': 42}})
        self.assertTrue(result['file_mode'])
        self.assertTrue(calls[-1]['terminal_watch'])
        self.assertTrue(calls[-1]['watch'])
        self.assertEqual(calls[-1]['positions'], {'1:2': 42})

        api.query_terminal_business_logs('ssh-session', 'cloud-app', '24h', '', 'user-a', 50,
                                        watch={'file_mode': True, 'positions': None, 'tail': True})
        self.assertTrue(calls[-1]['tail_start'])
        self.assertEqual(calls[-1]['limit'], 50)
        self.assertFalse(calls[-1]['stdout_only'])
        api.query_terminal_business_logs('ssh-session', 'cloud-app', '1h', 'needle', 'user-a', 100,
                                         source='docker', context=(1, 2))
        self.assertEqual(calls[-1]['context'], [1, 2])
        self.assertTrue(calls[-1]['stdout_only'])
        self.assertTrue(calls[-1]['context_tail'])
        api.query_terminal_business_logs('ssh-session', 'cloud-app', '', '', 'user-a', 50,
                                        ['2026-01-02', '2026-01-03'], export_all=True)
        self.assertIsNone(calls[-1]['limit'])
        self.assertFalse(calls[-1]['watch'])
        self.assertFalse(calls[-1]['first_matches'])

    def test_running_log_names_exclude_stopped_and_invalid_labels(self):
        raw = ('abc\tweb-1\trunning\tstack_web\tweb\n'
               'def\told-1\texited\tstack_old\told\n'
               'ghi\tbad name\trunning\tbad label\t')
        self.assertEqual(business_logs.running_log_names(raw), ['stack_web', 'web', 'web-1'])
        self.assertEqual(business_logs.running_log_names(raw, historical=True), ['old', 'old-1', 'stack_old'])

    def test_terminal_stdout_keeps_last_hit_and_context_without_mount_lookup(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('app', '', 'needle', end - timedelta(hours=1), end,
                'UTC', 1, '', raw_output=True, first_matches=True, context=(1, 1),
                stdout_only=True, context_tail=True)
        proc = Mock()
        proc.stdout = io.BytesIO(b'2026-12-03T03:01:00Z needle old\n'
                                 b'2026-12-03T03:02:00Z old after\n'
                                 b'2026-12-03T03:03:00Z before\n'
                                 b'2026-12-03T03:04:00Z needle newest\n'
                                 b'2026-12-03T03:05:00Z after\n')
        proc.wait.return_value = 0
        with patch.object(subprocess, 'check_output', return_value='aaaaaaaaaaaa') as listing, \
             patch.object(subprocess, 'Popen', return_value=proc), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), patch.object(signal, 'alarm', create=True), \
             patch.object(signal, 'signal'), contextlib.redirect_stdout(io.StringIO()) as output:
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), {})
        listing.assert_called_once()
        data = json.loads(output.getvalue())
        self.assertEqual(data['matched'], 2)
        self.assertEqual([x['text'] for x in data['entries']], ['before\nneedle newest\nafter'])

    def test_first_matches_merge_chronologically_and_stop_after_context(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('app', '', 'needle', end - timedelta(hours=1), end,
                                             'UTC', 1, '', raw_output=True, first_matches=True, context=(1, 1))
        scope = {}
        with patch.object(subprocess, 'check_output', return_value=''), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), patch.object(signal, 'alarm', create=True), \
             patch.object(signal, 'signal'), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)

        def lines():
            yield b'2026-12-03 03:01:00 previous\n'
            yield b'    previous continuation\n'
            yield b'2026-12-03 03:02:00 needle first\n'
            yield b'2026-12-03 03:03:00 next\n'
            yield b'2026-12-03 03:04:00 another entry\n'
            self.fail('scanner read past the requested match and context')

        def dates(_layouts):
            first = scope['records_with_context'](scope['file_records'](lines()), 'info.log', '/logs')
            later = scope['records_with_context'](scope['file_records'](io.BytesIO(
                b'2026-12-03 03:05:00 needle later\n')), 'error.log', '/logs')
            yield from scope['heapq'].merge(first, later, key=lambda row: row[0])

        scope['early_dates'] = dates
        scope['scan_first']()
        self.assertEqual(scope['matched'], 1)
        self.assertEqual(scope['first_entries'][0]['text'],
                         '    previous continuation\n2026-12-03 03:02:00 needle first\n2026-12-03 03:03:00 next')

    def test_first_query_seeks_past_old_portion_of_large_flat_log(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('app', '', '', end - timedelta(hours=1), end,
                                             'UTC', 1, '', raw_output=True, first_matches=True)
        scope = {}
        with patch.object(subprocess, 'check_output', return_value=''), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), patch.object(signal, 'alarm', create=True), \
             patch.object(signal, 'signal'), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)
        old = b'2026-12-03 02:00:00 old content\n' * 100000
        new = b'2026-12-03 03:00:00 first in range\n2026-12-03 03:00:01 second in range\n'
        stream = io.BytesIO(old + new)
        scope['seek_near_start'](stream, len(old + new))
        self.assertGreater(stream.tell(), len(old) - 256 * 1024)
        self.assertEqual(next(scope['file_records'](stream))[1], [new.splitlines(keepends=True)[0]])

    def test_file_query_targets_old_nodes_without_a_running_service(self):
        api = AppAPI.__new__(AppAPI)
        machine = {'role': 'worker1'}
        calls = []

        def context(_region, _user, _cfg, *, require_manager):
            self.assertFalse(require_manager)
            return {}, {'timezone': 'Asia/Shanghai'}, [machine], []

        def remote(_region, target, _command, _sessions, _cfg, _timeout, _limit, payload):
            calls.append((target, json.loads(payload)))
            return json.dumps({'entries': [], 'dir': '/logs/cloud-app', 'directories': ['/logs/cloud-app'],
                               'files': 3, 'days': 2, 'matched': 0, 'undated': 0,
                               'timed_out': False, 'errors': []})

        api._business_log_context = context
        api._business_log_exec = remote
        response = api.query_business_file_logs('CN', 'cloud-app', '2026-01-02', '2026-01-03',
                                               roles=['worker1'], watch={}, limit=500)
        self.assertEqual(response['nodes'][0]['role'], 'worker1')
        self.assertEqual(response['limit'], 500)
        self.assertEqual(calls[0][1]['limit'], 500)
        self.assertTrue(calls[0][1]['watch'])
        self.assertEqual(calls[0][1]['operation'], 'file')
        self.assertTrue(calls[0][1]['raw_output'])
        self.assertEqual(calls[0][1]['days'], ['2026-01-03', '2026-01-02'])
        self.assertEqual(calls[0][1]['node_id'], '')
        with self.assertRaises(PermissionError):
            api.query_business_file_logs('CN', 'cloud-app', '2026-01-02', '2026-01-03', roles=['private-worker'])

    def test_watch_initializes_at_end_and_does_not_consume_partial_new_lines(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('cloud-app', '', 'needle', end - timedelta(hours=1),
                                             end, 'UTC', 200, '', watch=True)
        scope = {}
        with patch.object(subprocess, 'check_output', return_value=''), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), patch.object(signal, 'signal'), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)
        original = b'2026-12-03 03:01:00 INFO needle old\n'
        added = b'2026-12-03 04:03:00 INFO needle appended\n'
        partial = b'2026-12-03 04:04:00 INFO needle awaiting newline'

        def watch(content, name):
            scope['watch_file'](io.BytesIO(content), SimpleNamespace(st_dev=1, st_ino=2, st_size=len(content)),
                                '2026-12-03', name, '/logs/cloud-app')

        watch(original, 'app.log')
        self.assertEqual(scope['matched'], 0)
        scope['positions'], scope['next_positions'] = scope['next_positions'], {}
        watch(original + added + partial, 'app.log.1')
        self.assertEqual(scope['matched'], 1)
        self.assertEqual(scope['next_positions']['1:2'], len(original + added))
        self.assertEqual(scope['heap'][0][2]['line'], 0)
        scope['positions'], scope['next_positions'] = scope['next_positions'], {}
        watch(original + added + partial + b'\n', 'app.log.1')
        self.assertEqual(scope['matched'], 2)

    def test_terminal_watch_keeps_appended_lines_without_a_timestamp(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('cloud-app', '', 'needle', end - timedelta(hours=1), end,
                                             'UTC', 200, '', raw_output=True, watch=True, terminal_watch=True)
        scope = {}
        with patch.object(subprocess, 'check_output', return_value=''), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), patch.object(signal, 'signal'), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)
        original = b'old needle\n'
        scope['watch_file'](io.BytesIO(original), SimpleNamespace(st_dev=1, st_ino=2, st_size=len(original)), '', 'app.log', '')
        self.assertEqual(scope['render_entries'](), [])
        scope['positions'], scope['next_positions'] = scope['next_positions'], {}
        later = original + b'  new needle\n'
        scope['watch_file'](io.BytesIO(later), SimpleNamespace(st_dev=1, st_ino=2, st_size=len(later)), '', 'app.log', '')
        self.assertEqual([entry['text'] for entry in scope['render_entries']()], ['  new needle'])
        self.assertEqual(scope['next_positions']['1:2'], len(later))

    def test_terminal_tail_shows_recent_records_and_retains_the_unfinished_line(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('cloud-app', '', '', end - timedelta(hours=1), end,
                                             'UTC', 10, '', raw_output=True, watch=True,
                                             terminal_watch=True, tail_start=True)
        scope = {}
        with patch.object(subprocess, 'check_output', return_value=''), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), patch.object(signal, 'signal'), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)
        records = [f'2026-12-03 03:59:{i:02d} INFO {i}' for i in range(15)]
        complete = ('\n'.join(records) + '\n').encode()
        partial = b'2026-12-03 04:00:00 INFO new'

        def read(content):
            scope['watch_file'](io.BytesIO(content), SimpleNamespace(st_dev=1, st_ino=2, st_size=len(content)),
                                '', 'app.log', '')

        read(complete + partial)
        self.assertEqual([entry['text'] for entry in scope['render_entries']()], records[-10:])
        self.assertEqual(scope['next_positions']['1:2'], len(complete))
        scope.update(positions=scope['next_positions'], next_positions={}, heap=[], result_bytes=0, tail_start=False)
        read(complete + partial + b' line\n')
        self.assertEqual([entry['text'] for entry in scope['render_entries']()], [partial.decode() + ' line'])

    def test_builds_only_date_partitions_intersecting_the_window(self):
        tz = timezone(timedelta(hours=8))
        end = datetime(2026, 12, 3, 0, 15, tzinfo=tz)
        start = end - business_logs.RANGES['1h']
        body = business_logs.scan_payload('prod_cloud-app', 'prod', '<foo>', start, end,
                                          'Asia/Shanghai', 200, 'node-a')
        request = json.loads(body)
        self.assertEqual(request['dirs'], ['cloud-app', 'prod_cloud-app'])
        self.assertEqual(request['days'], ['2026-12-03', '2026-12-02'])
        self.assertEqual(request['end'] - request['start'], 3600)
        self.assertNotIn('<foo>', business_logs.SCAN_COMMAND)

    def test_routes_only_running_nodes(self):
        docker_calls = [
            '{"com.docker.stack.namespace":"prod"}',
            'task-a\ntask-b\ntask-c\n',
            'node-a\trunning\nnode-b\tstarting\nnode-a\trunning\n',
            'node-a\thost-a\t192.0.2.1\n',
        ]
        with patch.object(sys, 'argv', ['', 'prod_cloud-app']), \
             patch.object(subprocess, 'check_output', side_effect=docker_calls) as docker, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            exec(compile(business_logs._TOPOLOGY, 'remote-topology', 'exec'), {})
        self.assertEqual(docker.call_args.args[0][-1:], ['node-a'])
        self.assertEqual(json.loads(out.getvalue()), {
            'stack': 'prod', 'nodes': [{'id': 'node-a', 'hostname': 'host-a', 'addr': '192.0.2.1'}],
        })

    def test_filters_multiline_gzip_and_sorts_by_actual_timestamp(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('cloud-app', '', {'keywords': ['error[42]', 'multiline'], 'mode': 'all'}, end - timedelta(hours=1),
                                             end, 'UTC', 2, 'node-a')
        data = (
            b'2026-12-03 03:10:00.123 INFO error[42] older\n'
            b'2026-12-03 03:58:00.001 ERROR multiline\n'
            b'  caused by: ERROR[42]\n'
            b'2026-12-03 02:58:00 ERROR error[42] outside time window\n'
            b'{"@timestamp":"2026-12-03T03:55:00Z","message":"Error[42]"}\n'
            b'2026-12-03 03:59:00 ERROR unrelated\n'
            b'2026-12-03 03:57:00 error[42] multiline second\n'
        )
        scope = {}
        # Mock Linux-only setup so the actual record parser runs on Windows too.
        mount = {'Type': 'volume', 'Source': '/custom/docker/volumes/apache-data/_data', 'Destination': '/logs'}
        with patch.object(subprocess, 'check_output', side_effect=['node-a\n', 'container-a', json.dumps([mount]) + '\t""']), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(b'unused sudo input\n' + payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(os, 'open', side_effect=FileNotFoundError('test root')), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), patch.object(signal, 'signal'), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)
        with gzip.GzipFile(fileobj=io.BytesIO(gzip.compress(data))) as stream:
            scope['scan'](stream, '2026-12-03', 'app.log.gz')
        rows = scope['render_entries']()
        self.assertEqual(scope['matched'], 2)
        self.assertEqual([row['line'] for row in rows], [7, 2])
        self.assertIn('ERROR[42]', rows[1]['text'])

    def test_file_catalog_and_time_filter_include_flat_rotated_logs(self):
        zone = timezone(timedelta(hours=8))
        start, end = business_logs.file_window('2026-12-04T00:01:00', '2026-12-04T00:10:00', zone)
        payload = business_logs.scan_payload('cloud-app', '', '', start, end, 'Asia/Shanghai', 10, '',
                                             operation='file')
        scope = {}
        open_file = os.open
        with patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.object(subprocess, 'check_output', return_value=''), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(os, 'open', side_effect=FileNotFoundError), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), \
             patch.object(signal, 'signal'), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '20261202').mkdir()
            (root / 'app-20261203.log.gz').write_bytes(gzip.compress(b'2026-12-03 02:03:00 archived\n'))
            (root / 'app.log').write_bytes(
                b'2026-12-03T16:15:00Z later\n'
                b'2026-12-03T16:10:00.400Z last\n'
                b'2026-12-03T16:02:00Z first\n'
                b'2026-12-03T16:00:00Z earlier\n'
            )
            with patch.object(os, 'open', side_effect=lambda name, flags, dir_fd: open_file(Path(dir_fd) / name, flags)):
                self.assertEqual(scope['dates_in'](str(root)), ['2026-12-02', '2026-12-03', '2026-12-04'])
                scope['scan_directory'](str(root), '/logs/cloud-app')
            rows = scope['render_entries']()
            self.assertEqual([row['text'].split()[-1] for row in rows], ['first', 'last'])
            self.assertEqual([row['file'] for row in rows], ['app.log', 'app.log'])

    def test_service_picker_reuses_existing_cluster_snapshot(self):
        api = AppAPI.__new__(AppAPI)
        manager = {'role': 'manager'}
        api._business_log_context = lambda *_: ({}, {}, [manager], [manager])
        api.get_machine_pool_snapshots = lambda *_, **__: {'items': [{'swarm': {'snapshot': {
            'active': True, 'services': [{'name': 'qc_cloud-app'}],
            'tasks': [{'service': 'qc_cloud-app', 'node': 'worker1', 'desired': 'Running', 'current': 'Running 1 hour'}],
        }}}]}
        api._business_log_manager = lambda *_: self.fail('fresh snapshots should not open SSH')
        data = api.get_business_log_services('CN', user_id='user-a')
        self.assertEqual(data['source'], 'swarm')
        self.assertEqual(data['hosts'], {'qc_cloud-app': ['worker1']})

    def test_terminal_raw_output_keeps_complete_records_at_the_requested_limit(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('cloud-app', '', 'error[42]', end - timedelta(hours=1),
                                             end, 'UTC', 1, '', raw_output=True)
        scope = {}
        with patch.object(subprocess, 'check_output', return_value=''), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), patch.object(signal, 'signal'), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)

        original = ('2026-12-03 03:59:00 ERROR  with whitespace  \r\n'
                    '    first continuation\r\n'
                    '\r\n'
                    '    ERROR[42] ' + 'z' * 4000 + '\r\n'
                    '    last continuation  ')
        data = ('2026-12-03 03:30:00 ERROR error[42] older\r\n' + original + '\r\n').encode()
        scope['scan'](io.BytesIO(data), '2026-12-03', 'app.log')
        self.assertEqual(scope['matched'], 2)
        self.assertEqual([row['text'] for row in scope['render_entries']()], [original])

    def test_ssh_waits_for_the_last_chunk_of_log_output(self):
        class Channel:
            eof_received = False
            closed = False

            def __init__(self):
                self.parts = [b'{"text":"']

            def shutdown_write(self):
                pass

            def recv_ready(self):
                return bool(self.parts)

            def recv_stderr_ready(self):
                return False

            def recv(self, _size):
                return self.parts.pop(0)

            def exit_status_ready(self):
                if not self.eof_received:
                    self.parts.append(b'last chunk"}')
                    self.eof_received = True
                return True

            def recv_exit_status(self):
                return 0

            def close(self):
                self.closed = True

        channel = Channel()
        client = SimpleNamespace(exec_command=lambda *_args, **_kwargs: (None, SimpleNamespace(channel=channel), None))
        self.assertEqual(json.loads(AppAPI._business_log_read(client, '', 'test', 2)), {'text': 'last chunk'})
        self.assertTrue(channel.closed)

    def test_resolves_single_mismatched_service_directory_but_skips_shared_mounts(self):
        end = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('qc_dns-boss', 'qc', '', end - timedelta(hours=1),
                                             end, 'UTC', 200, 'node-a')
        scope = {}
        with patch.object(subprocess, 'check_output', side_effect=['node-a', '']), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))), \
             patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True), \
             patch.object(signal, 'SIGALRM', 14, create=True), \
             patch.object(signal, 'alarm', create=True), patch.object(signal, 'signal'), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(business_logs._SCAN, 'remote-scanner', 'exec'), scope)

        with tempfile.TemporaryDirectory() as temp:
            mount = Path(temp)
            app = mount / 'cloud-dns'
            (app / '2026-12-03').mkdir(parents=True)
            (mount / 'no-logs').mkdir()

            def open_dir(name, _flags, *, dir_fd=None):
                path = Path(dir_fd, name) if dir_fd else Path(name)
                if not path.is_dir():
                    raise FileNotFoundError(name)
                return path

            scope['mounts_for_service'] = lambda: ({str(mount): (['dns-boss', 'qc_dns-boss'], True)}, {'dns'})
            scanned = []
            scope['scan_directory'] = lambda _fd, name: scanned.append(name)
            with patch.object(os, 'open', side_effect=open_dir), patch.object(os, 'close'), \
                 patch.object(os, 'fstat', return_value=SimpleNamespace(st_dev=1, st_ino=1)):
                with patch.object(subprocess, 'check_output', side_effect=['dns\nother', '/another/volume']):
                    scope['search']()
                self.assertEqual(scanned, [str(app)])
                scanned.clear()

                with patch.object(subprocess, 'check_output', side_effect=['dns\nother', str(mount)]):
                    scope['search']()
                self.assertFalse(scanned)
                self.assertIn('共享', scope['errors'][-1])

                (mount / 'another-app' / '2026-12-03').mkdir(parents=True)
                scope['search']()
                self.assertFalse(scanned)
                self.assertIn('多个', scope['errors'][-1])

    def test_merges_nodes_and_reports_unresolved_or_failed_nodes(self):
        api = AppAPI.__new__(AppAPI)
        available = [{'role': 'manager', 'ip': '192.0.2.1', 'deploy_role': 'manager'},
                     {'role': 'worker', 'ip': '192.0.2.2', 'deploy_role': 'worker'}]
        api._business_log_context = lambda *_: ({}, {}, available, available[:1])
        nodes = [{'id': str(i), 'hostname': f'node-{i}', 'addr': f'192.0.2.{i}'} for i in (1, 2, 3)]
        api._business_log_manager = lambda *_: json.dumps({'stack': '', 'nodes': nodes})

        def remote(_region, machine, command, _sessions, _cfg, _timeout, _limit=0, payload=None):
            index = available.index(machine) + 1
            if command == business_logs.NODE_ID:
                return str(index)
            request = json.loads(payload)
            self.assertTrue(request['raw_output'])
            size = 50 if request['limit'] == 50 else 1
            return json.dumps({'entries': [{'timestamp': index + 2 * i, 'text': 'foo\n  full continuation',
                                            'file': 'app.log', 'line': i + 1} for i in range(size)],
                               'dir': 'cloud-app', 'files': 1, 'days': 1, 'matched': size,
                               'undated': 0, 'timed_out': machine['role'] == 'worker',
                               'oversized': 1 if machine['role'] == 'worker' else 0, 'errors': []})

        api._business_log_exec = remote
        result = api.query_business_logs('CN', 'cloud-app', '12h', 'foo')
        self.assertEqual([row['host'] for row in result['entries']], ['node-1', 'node-2'])
        self.assertEqual([row['text'] for row in result['entries']], ['foo\n  full continuation'] * 2)
        self.assertTrue(result['partial'])
        self.assertIn('42 秒', result['nodes'][1]['issues'][0])
        self.assertIn('超过单条大小上限', result['nodes'][1]['issues'][1])
        self.assertIn('未匹配', result['nodes'][2]['issues'][0])
        self.assertEqual(result['limit'], 200)
        limited = api.query_business_logs('CN', 'cloud-app', '12h', 'foo', limit=50)
        self.assertEqual(limited['limit'], 50)
        self.assertEqual(limited['matched'], 100)
        self.assertEqual([row['timestamp'] for row in limited['entries']], list(range(51, 101)))
        with self.assertRaises(ValueError):
            api.query_business_logs('CN', 'cloud-app', '1h', limit=10000)
        with self.assertRaises(ValueError):
            api.query_business_logs('CN', '../some-directory', '1h')


if __name__ == '__main__':
    unittest.main()
