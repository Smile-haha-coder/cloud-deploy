import os
import tempfile
import threading
import unittest

from unittest.mock import Mock, patch

from web_server import Handler, _RollingScheduler


class RollingClientTests(unittest.TestCase):
    @patch.dict(os.environ, {'CDP_ROLLING': '1'})
    @patch('web_server.socket.gethostbyname', return_value='172.20.0.2')
    @patch('http.server.BaseHTTPRequestHandler.parse_request', return_value=True)
    def test_only_edge_can_forward_ip(self, parse, lookup):
        handler = Handler.__new__(Handler)
        handler.connection = Mock()
        handler.headers = {'X-Real-IP': '192.0.2.1'}
        handler.connection.getpeername.return_value = ('172.20.0.3', 123)
        self.assertTrue(handler.parse_request())
        self.assertEqual(handler.client_address[0], '172.20.0.3')
        handler.connection.getpeername.return_value = ('172.20.0.2', 123)
        self.assertTrue(handler.parse_request())
        self.assertEqual(handler.client_address[0], '192.0.2.1')
        handler.headers.clear()
        self.assertTrue(handler.parse_request())
        self.assertEqual(handler.client_address[0], '172.20.0.2')


class _Api:
    def __init__(self):
        self.started = threading.Event()
        self.calls = 0

    def start_background_scheduler(self, interval_sec=15):
        self.calls += 1
        self.started.set()
        return {'ok': True, 'running': True}


class RollingSchedulerTests(unittest.TestCase):
    def test_standby_rejects_rpc_start(self):
        api = _Api()
        _RollingScheduler(api, 'unused')
        self.assertEqual(api.start_background_scheduler()['reason'], 'rolling_standby')
        self.assertEqual(api.calls, 0)

    def test_singleton_callback_waits_for_ownership(self):
        rolling = _RollingScheduler(_Api(), 'unused')
        started = threading.Event()
        rolling.when_owner(started.set)
        self.assertFalse(started.wait(0.1))
        rolling._owner.set()
        self.assertTrue(started.wait(2))
        rolling.cancel_callbacks()

    def test_cancel_prevents_late_singleton_start(self):
        rolling = _RollingScheduler(_Api(), 'unused')
        started = threading.Event()
        rolling.when_owner(started.set)
        rolling.cancel_callbacks()
        rolling._owner.set()
        self.assertFalse(started.wait(0.2))

    @unittest.skipIf(os.name == 'nt', 'flock requires POSIX')
    def test_waits_for_previous_owner_then_starts_and_holds_lock(self):
        import fcntl

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'rolling-scheduler.lock')
            with open(path, 'a') as previous:
                fcntl.flock(previous, fcntl.LOCK_EX)
                api = _Api()
                rolling = _RollingScheduler(api, path)
                rolling.start()
                self.assertFalse(api.started.wait(0.1))
                self.assertFalse(api.start_background_scheduler()['ok'])
                fcntl.flock(previous, fcntl.LOCK_UN)
                self.assertTrue(api.started.wait(4))
                self.assertEqual(api.calls, 1)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(previous, fcntl.LOCK_EX | fcntl.LOCK_NB)
                rolling._lock_file.close()


if __name__ == '__main__':
    unittest.main()
