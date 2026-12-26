import ast
import contextlib
import hashlib
import json
import posixpath
import re
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend import business_logs


class DiscoveryTests(unittest.TestCase):
    def test_recent_window_is_bounded_and_rejects_paths(self):
        now = datetime(2026, 12, 18, tzinfo=timezone.utc)
        self.assertEqual(business_logs.recent_file_window({'recent': 3600}, now),
                         (now - timedelta(hours=1), now))
        for value in ({'recent': True}, {'recent': 0}, {'recent': 2592001},
                      {'recent': 60, 'path': '/etc'}, '/etc', {'recent': '60'}):
            with self.assertRaises(ValueError):
                business_logs.recent_file_window(value, now)

    def discovery(self, layouts, children, services, flat=None, stack='qc'):
        tree = ast.parse(business_logs._SCAN)
        funcs = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name == 'discover_log_roots']
        self.assertEqual(len(funcs), 1)
        def scan(path):
            return contextlib.nullcontext(iter(SimpleNamespace(name=name, is_dir=lambda **_: True)
                                              for name in children.get(path, [])))
        def open_dir(path):
            if path not in layouts:
                raise FileNotFoundError(path)
            return path
        def row(name, running, service):
            mounts = [{'Type': 'volume', 'Source': '/data/logs', 'Destination': '/logs'},
                      {'Type': 'bind', 'Source': '/etc', 'Destination': '/logs'}]
            return '\t'.join(map(json.dumps, [mounts, name, running, service, '', stack]))
        def docker(*args):
            if args[0] == 'ps':
                return '\n'.join(['a' * 64, 'b' * 64])
            return '\n'.join(row('/app', running, 'qc_' + name) for name, running in services)
        fake_os = SimpleNamespace(path=posixpath, scandir=scan, close=lambda _: None,
                                  fstat=lambda path: SimpleNamespace(st_dev=1, st_ino=path))
        scope = {'os': fake_os, 're': re, 'json': json, 'hashlib': hashlib, 'subprocess': subprocess,
                 'service_dir': re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}'),
                 'file_volume_root': lambda: '/data/logs', 'docker_read': docker,
                 'open_log_directory': open_dir,
                 'file_layout': lambda path: ({'2026-12-18': []} if layouts[path] else {}, (flat or {}).get(path, [])),
                 'name_date': lambda *args, **kwargs: None,
                 'has_dated_dirs': lambda path: bool(layouts[path]), 'errors': []}
        exec(compile(ast.Module(body=funcs, type_ignores=[]), '<discovery>', 'exec'), scope)
        return scope['discover_log_roots']

    def test_discovery_deduplicates_shared_mount_and_rejects_system_paths(self):
        discover = self.discovery({'/data/logs': [], '/data/logs/cloud-app': ['2026-12-18'],
                                   '/data/logs/old-app': ['2026-12-17']},
                                  {'/data/logs': ['cloud-app', 'old-app']},
                                  [('cloud-app', True), ('old-app', False)])
        self.assertEqual(discover(),
                         {'cloud-app': ('/data/logs/cloud-app', True),
                          'old-app': ('/data/logs/old-app', False)})

    def test_current_container_selects_business_child_and_keeps_gc_separate(self):
        for service, directory in [('dns-boss', 'cloud-dns'), ('cloud-app', 'cloud-app')]:
            path = '/data/logs/' + directory
            discover = self.discovery({'/data/logs': [], path: ['2026-12-18']},
                {'/data/logs':[directory]}, [(service, True), ('nginx', True)],
                {'/data/logs':[service+'-gc.log.0.current']})
            labels = {}
            catalog = discover(labels=labels)
            self.assertEqual(catalog[service], (path, True))
            self.assertEqual(catalog[service+'-gc'], ('/data/logs', True))
            self.assertIn('业务日志', labels[service])
            self.assertIn(directory, labels[service])
            self.assertIn('GC 日志', labels[service+'-gc'])
            for key in catalog:
                self.assertEqual(discover(key)[key], catalog[key])

    def test_dns_directory_does_not_attach_to_unrelated_container(self):
        discover = self.discovery({'/data/logs': [], '/data/logs/cloud-dns': ['2026-12-18']},
            {'/data/logs':['cloud-dns']}, [('nginx', True)])
        self.assertEqual(discover(), {'cloud-dns':('/data/logs/cloud-dns', None)})

    def test_dns_missing_stack_label_and_ambiguous_shared_root(self):
        discover = self.discovery({'/data/logs': [], '/data/logs/cloud-dns': ['2026-12-18']},
            {'/data/logs':['cloud-dns']}, [('dns-boss', True), ('nginx', True)],
            {'/data/logs':['gc.log']}, stack='')
        self.assertEqual(discover()['dns-boss'], ('/data/logs/cloud-dns', True))
        self.assertEqual(discover()['shared-logs-gc'], ('/data/logs', None))


    def test_catalog_single_remote_call_for_manager(self):
        from main import AppAPI
        from backend.terminal_docker_logs import MANAGER_MARKER
        from unittest.mock import Mock
        api = AppAPI.__new__(AppAPI)
        api._terminal_business_log_connection = lambda *_: (None, '', 'UTC')
        api._business_log_read = Mock(return_value='id\tweb\trunning\t\t\n'+MANAGER_MARKER+'\nqc_app\n')
        result = api.get_terminal_business_log_services('ssh', 'me')
        api._business_log_read.assert_called_once()
        self.assertTrue(result['manager'])
        self.assertEqual([(t['name'], t['source']) for t in result['docker_targets']],
                         [('qc_app','swarm'), ('web','docker')])

if __name__ == '__main__':
    unittest.main()
