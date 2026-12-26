import contextlib
import http.client
from http.server import ThreadingHTTPServer
import io
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import business_logs
from main import AppAPI
from web_server import _BusinessLogResponse
import web_server


class StreamingLogTests(TestCase):
    def test_file_download_timeout_default_override_and_validation(self):
        api = AppAPI.__new__(AppAPI)
        api._terminal_business_log_connection = Mock(return_value=('client', '', 'UTC'))
        api._business_log_read = Mock(return_value='{"entries":[]}')
        args = ('cid', 'cloud-dns', '', '', 'alice', 100, {'recent':86400}, 'swarm', None, True, None)
        for extra, expected in [((), 300), ((600,), 600)]:
            api.query_terminal_business_logs(*args, *extra)
            call = api._business_log_read.call_args.args
            self.assertEqual(call[3], expected)
            self.assertEqual(json.loads(call[5])['download_timeout'], expected)
        for invalid in [0, -1, 3601, 2.5, True, '300']:
            with self.assertRaisesRegex(ValueError, '下载超时'):
                api.query_terminal_business_logs(*args, invalid)
        self.assertEqual(api._business_log_read.call_count, 2)

    def test_file_export_batches_complete_records_without_terminal_limit(self):
        end = datetime(2026, 12, 3, 4, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('app', '', '', end - timedelta(days=1), end,
            'UTC', None, '', raw_output=True, operation='file', export_stream=True)
        scope = {}
        with (patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))),
              patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True)):
            exec(business_logs._SCAN.split('scan_started = time.monotonic()')[0], scope)
        raw = b''.join(b'2026-12-03 03:00:00 line %d\n  detail\n' % i for i in range(1200))
        raw += b'2026-12-03 03:00:01 ' + b'x' * (256 * 1024) + b'\n'
        scope['early_dates'] = lambda _: scope['records_with_context'](
            scope['file_records'](io.BytesIO(raw)), 'app.log', '/logs/app')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            scope['scan_first']()
            scope['flush_export']()
        batches = [json.loads(line)['entries'] for line in output.getvalue().splitlines()]
        self.assertEqual([len(batch) for batch in batches], [512, 512, 176])
        self.assertEqual(scope['matched'], 1200)
        self.assertGreater(scope['result_bytes'], 0)
        self.assertEqual(scope['oversized'], 1)
        self.assertFalse(scope['first_entries'])
        self.assertEqual(batches[-1][-1], {'text':'2026-12-03 03:00:00 line 1199\n  detail'})

    def test_authenticated_rpc_streams_events_then_result(self):
        class Handler(web_server.Handler):
            def log_message(self, *args): pass

        def query(*args, on_event=None, **kwargs):
            on_event({'entries': [{'text': '第一条'}]})
            return {'ok': True, 'entries': [{'text': '第一条'}], 'matched': 1}

        with contextlib.ExitStack() as stack:
            for name, value in {
                '_web_session': lambda _: {'user_id': 'test'},
                '_web_request_config': lambda _: {},
                '_web_is_admin': lambda *_: True,
                '_web_rpc_action_policy': lambda *_: None,
                '_web_bind_user': lambda fn, args, uid, admin: (args, uid),
                '_web_validate_connection_scope': lambda *_: None,
                '_web_validate_user_key_paths': lambda *_: None,
                '_web_validate_staged_upload': lambda *_: None,
                '_web_audit_descriptor': lambda *_: None,
                '_web_log_context': lambda *_: {},
            }.items():
                stack.enter_context(patch.object(web_server, name, value))
            api = AppAPI.__new__(AppAPI)
            api._log_context = threading.local()
            api._log_context = threading.local()
            api.query_terminal_business_logs = query
            stack.enter_context(patch.object(web_server, 'API', api))
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                conn.request('POST', '/api/rpc', json.dumps({'method': 'query_terminal_business_logs', 'args': []}),
                             {'Content-Type': 'application/json', 'Accept': 'application/x-ndjson'})
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn('application/x-ndjson', response.getheader('Content-Type'))
                events = [json.loads(line) for line in response.read().splitlines()]
                self.assertIn('entries', events[0], events)
                self.assertEqual(events[0]['entries'], events[1]['result']['entries'])
                self.assertTrue(events[1]['ok'])
                conn.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_http_writer_sends_events_and_terminal_result(self):
        handler = Mock()
        handler.wfile = io.BytesIO()
        handler.connection.gettimeout.return_value = None
        response = _BusinessLogResponse(handler)
        response.write({'entries': [{'text': '日志'}]})
        response.write({'ok': True, 'result': {'entries': [{'text': '日志'}]}})
        handler.send_response.assert_called_once_with(200)
        handler.send_header.assert_any_call('Content-Type', 'application/x-ndjson; charset=utf-8')
        self.assertEqual(handler.connection.settimeout.call_args.args, (None,))
        events = [json.loads(line) for line in handler.wfile.getvalue().splitlines()]
        self.assertEqual(events[0]['entries'], events[1]['result']['entries'])
        self.assertTrue(events[1]['ok'])

    def test_reader_batches_fragmented_events_and_returns_final(self):
        class Channel:
            eof_received = True
            closed = False
            def __init__(self):
                self.blocks = [b'{"entries":[{"text":"a', b'"}],"entry_order":"desc"}\n{"entries":[{"text":"b"}],"entry_order":"desc"}\n',
                               b'{"scan_ms":12,"entries":[]}\n']
            def recv_ready(self): return bool(self.blocks)
            def recv(self, _): return self.blocks.pop(0)
            def recv_stderr_ready(self): return False
            def exit_status_ready(self): return not self.blocks
            def recv_exit_status(self): return 0
            def shutdown_write(self): pass
            def close(self): pass
        client = Mock()
        channel = Channel()
        client.exec_command.return_value = (Mock(), Mock(channel=channel), Mock())
        events = []
        result = AppAPI._business_log_read(client, '', 'test', 2, on_event=events.append)
        self.assertEqual(events, [{'entries': [{'text': 'a'}, {'text': 'b'}], 'entry_order': 'desc'}])
        self.assertEqual(json.loads(result)['scan_ms'], 12)

    def scanner(self, limit=2, context=(0, 0)):
        end = datetime(2026, 12, 3, 4, tzinfo=timezone.utc)
        payload = business_logs.scan_payload('app', '', 'needle', end - timedelta(hours=1),
                                             end, 'UTC', limit, '', raw_output=True,
                                             first_matches=True, streaming=True, context=context)
        scope = {}
        with (patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload.encode()))),
              patch.multiple(os, O_NOFOLLOW=0, O_NONBLOCK=0, O_DIRECTORY=0, create=True)):
            exec(business_logs._SCAN.split('scan_started = time.monotonic()')[0], scope)
        return scope

    def test_reverse_preserves_blank_lines_and_stops_before_window(self):
        scope = self.scanner()
        raw = (b'2026-12-03 02:59:00 needle old\n'
               b'2026-12-03 03:01:00 needle first\n\n  continuation\n'
               b'2026-12-03 03:02:00 needle second\n')
        records = list(scope['reverse_records'](io.BytesIO(raw)))
        self.assertEqual(len(records), 2)
        self.assertIn(b'\n', records[1][1])
        self.assertIn(b'second', records[0][1][0])

    def test_stream_emits_newest_and_counts_beyond_limit(self):
        scope = self.scanner(100)
        raw = b''.join(('2026-12-03 03:%02d:%02d needle %d\n' %
                        (i // 60, i % 60, i)).encode() for i in range(675))
        output = io.StringIO()

        def dates(_):
            for index, row in enumerate(scope['reverse_file_rows'](io.BytesIO(raw), 'app.log', '/logs/app')):
                if index == 1:
                    self.assertIn('needle 674', output.getvalue())
                yield row

        scope['early_dates'] = dates
        with contextlib.redirect_stdout(output):
            scope['scan_first']()
        entries = [row for line in output.getvalue().splitlines() for row in json.loads(line)['entries']]
        self.assertEqual(len(entries), 100)
        self.assertEqual(scope['matched'], 675)
        self.assertEqual(entries, list(scope['first_entries']))
        self.assertEqual([int(row['text'].split()[-1]) for row in entries], list(range(674, 574, -1)))

    def test_archive_keeps_latest_and_counts_evicted(self):
        scope = self.scanner(2)
        raw = b''.join(('2026-12-03 03:%02d:00 needle %d\n' % (i, i)).encode() for i in range(5))
        rows = list(scope['reverse_archive_records'](io.BytesIO(raw)))
        self.assertEqual(scope['matched'], 3)
        self.assertIn(b'needle 4', rows[0][1][0])

    def test_reverse_context_preserves_asymmetric_window_on_plain_and_archive(self):
        scope = self.scanner(context=(1, 2))
        raw = (b'2026-12-03 03:01:00 before\n  previous line\n'
               b'2026-12-03 03:02:00 needle\n  stack\n'
               b'2026-12-03 03:03:00 next\n  continuation\n  extra\n')
        plain = [r[3] for r in scope['reverse_file_rows'](io.BytesIO(raw), 'app', '/') if r[4]]
        archive = [r[1] for r in scope['reverse_archive_records'](io.BytesIO(raw))]
        self.assertEqual(plain, archive)
        self.assertEqual(plain[0], raw.splitlines(keepends=True)[1:-1])

    def test_mixed_plain_archive_orders_milliseconds_and_counts(self):
        scope = self.scanner(4)
        plain = (b'2026-12-03 03:10:00.900 needle plain 900\n'
                 b'2026-12-03 03:10:00.100 needle plain 100\n')
        archive = (b'2026-12-03 03:10:00.800 needle archive 800\n'
                   b'2026-12-03 03:10:00.200 needle archive 200\n')

        def dates(_):
            rows = scope['ordered_seconds'](
                scope['reverse_file_rows'](io.BytesIO(plain), 'plain', '/'), True)
            archived = ((stamp, 'archive', '/', lines, hit, size) for stamp, lines, hit, size
                        in scope['reverse_archive_records'](io.BytesIO(archive)))
            yield from scope['heapq'].merge(rows, archived, key=lambda row: row[0], reverse=True)

        scope['early_dates'] = dates
        with contextlib.redirect_stdout(io.StringIO()) as output:
            scope['scan_first']()
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(all(e['entry_order'] == 'desc' for e in events))
        self.assertEqual([e['entries'][0]['text'].split()[-1] for e in events],
                         ['900', '800', '200', '100'])
        self.assertEqual(scope['matched'], 4)

    def test_final_response_is_ascending(self):
        scope = self.scanner()
        scope['search'] = lambda: None
        def scan():
            scope['first_entries'].extend([{'timestamp': 3.9}, {'timestamp': 3.1}])
        scope['scan_first'] = scan
        import signal
        with (patch.object(signal, 'SIGALRM', 14, create=True),
              patch.object(signal, 'alarm', create=True),
              patch.object(signal, 'signal'),
              contextlib.redirect_stdout(io.StringIO()) as output):
            exec('scan_started = time.monotonic()' + business_logs._SCAN.split('scan_started = time.monotonic()')[1], scope)
        final = json.loads(output.getvalue())
        self.assertEqual(final['entry_order'], 'asc')
        self.assertEqual([x['timestamp'] for x in final['entries']], [3.1, 3.9])
