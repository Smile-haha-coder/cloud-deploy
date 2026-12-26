"""Offline regressions: no real configuration, SSH, Docker or OCI requests."""
import contextlib
import io
import json
import posixpath
import shlex
import subprocess
import struct
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from ops_collectors import CollectionCache, apply_counter_rates, collection_key, network_command, SWARM_SNAPSHOT_SCRIPT, DISK_HELPERS, SWARM_USAGE_HELPERS
from main import SSHManager, AppAPI


class OpsPerformanceTests(unittest.TestCase):
    def manager(self, channel=None):
        manager = SSHManager.__new__(SSHManager)
        manager._lock = threading.Lock()
        manager._conns = {'demo': {'active': True}}
        if channel:
            client = types.SimpleNamespace(exec_command=lambda *a, **kw: (None, types.SimpleNamespace(channel=channel), None))
            manager._conns['demo']['client'] = client
        return manager

    def test_sftp_file_list_formats_mtime_with_the_servers_timezone(self):
        manager = self.manager()
        sftp = Mock()
        sftp.normalize.return_value = '/backups'
        epoch = 1796641209
        utc_plus_eight = (
            b'TZif\0' + b'\0' * 15 + struct.pack('>6I', 0, 0, 0, 0, 1, 4)
            + struct.pack('>lBB', 8 * 3600, 0, 0) + b'CST\0'
        )
        sftp.open.return_value = io.BytesIO(utc_plus_eight)
        manager._sftp_open_conn = Mock(return_value=(sftp, ''))
        entry = {'mtime': epoch, 'name': 'backup.sql.gz'}
        with patch.object(AppAPI, '_sftp_list_dir_payload', return_value={
            'ok': True, 'files': [entry], 'dirs': [],
        }):
            self.assertEqual(manager.fs_list('demo', '/backups')['time_source'], 'server')
            manager.fs_list('demo', '/backups')
        self.assertEqual(entry['server_mtime'], '2026/12/07 19:00:09')
        sftp.open.assert_called_once_with('/etc/localtime', 'rb')

    def test_parallel_reads_share_one_collection_and_are_copy_isolated(self):
        cache = CollectionCache()
        gate = threading.Barrier(8)
        calls = []
        def loader():
            calls.append(1)
            time.sleep(.05)
            return {'ok': True, 'stats': {'cpu': 42}}
        def request(_):
            gate.wait()
            return cache.read('overview', .25, loader)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(request, range(8)))
        self.assertEqual(len(calls), 1)
        results[0]['stats']['cpu'] = 99
        self.assertEqual(results[-1]['stats']['cpu'], 42)
        self.assertIn('duration_ms', results[0])
        cache.invalidate()
        cache.read('overview', .25, loader)
        self.assertEqual(len(calls), 2)

    def test_collection_privilege_variants_and_reconnects_do_not_reuse(self):
        self.assertNotEqual(collection_key('docker', {}, {'sudo_password': 'a'}), collection_key('docker', {}, {'sudo_password': 'b'}))
        manager = self.manager()
        calls = []
        manager._fetch_node_stats = lambda *a: calls.append(1) or {'ok': True, 'stats': {'cpu': 10}}
        manager.fetch_node_stats('demo', 'overview')
        manager.fetch_node_stats('demo', 'overview')
        self.assertEqual(len(calls), 1)
        manager._conns['demo'] = {'active': True}
        manager.fetch_node_stats('demo', 'overview')
        self.assertEqual(len(calls), 2)

    def test_operations_transport_has_no_terminal_and_survives_terminal_disconnect(self):
        manager = self.manager()
        manager._conns = {}
        manager._term_log = Mock()
        manager._js_out_lock = threading.Lock()
        for name in ('_output_bufs', '_js_out_q', '_js_out_sizes', '_decode_pending'):
            setattr(manager, name, {})
        with patch('main.HAS_PARAMIKO', True), patch('main.paramiko') as client_module, \
             patch.object(manager, '_schedule_idle_ssh_close') as expiry, patch('main.threading.Thread'):
            transport = client_module.SSHClient.return_value
            self.assertTrue(manager.connect({}, 'ops', '192.0.2.2', 22, 'ubuntu',
                                            auth_mode='password', password='fixture', interactive=False)['ok'])
            transport.invoke_shell.assert_not_called()
            self.assertEqual(manager.list_connections(), [])
            expiry.assert_called_once()
            terminal = Mock()
            client_module.SSHClient.return_value = terminal
            self.assertTrue(manager.connect({}, 'terminal', '192.0.2.2', 22, 'ubuntu',
                                            auth_mode='password', password='fixture')['ok'])
            self.assertEqual([row['id'] for row in manager.list_connections()], ['terminal'])
            self.assertTrue(manager.disconnect('terminal')['ok'])
            terminal.close.assert_called_once()
            transport.close.assert_not_called()
            self.assertTrue(manager._conns['ops']['active'])

    def test_swarm_live_probe_bypasses_pool_and_inactive_cache_falls_back(self):
        api = AppAPI.__new__(AppAPI)
        live = {'ok': True, 'active': True, 'local': {'node_id': 'real-manager'}}
        cached = {'ok': True, 'active': True, 'local': {'node_id': 'old-manager'}}
        api._ssh_mgr = types.SimpleNamespace(fetch_swarm_snapshot=Mock(return_value=live))
        api._machine_pool = types.SimpleNamespace(detail_fresh_seconds=60)
        api._connection_pool_read = Mock(return_value={
            'source': 'redis', 'swarm': {'snapshot': cached, 'collected_at': 1000},
        })
        with patch('main.time.time', return_value=1002):
            self.assertEqual(api.ssh_swarm_snapshot('ops', {'_live': True}, base_cfg={})['local'], live['local'])
            api._connection_pool_read.assert_not_called()
            api._ssh_mgr.fetch_swarm_snapshot.assert_called_once_with(
                'ops', cfg_override={}, deploy_override={}, live=True)
            api._ssh_mgr.fetch_swarm_snapshot.reset_mock()
            self.assertEqual(api.ssh_swarm_snapshot('ops', base_cfg={})['local'], cached['local'])
            api._ssh_mgr.fetch_swarm_snapshot.assert_not_called()
            cached.update(ok=False, active=False, error='后台误判')
            self.assertEqual(api.ssh_swarm_snapshot('ops', base_cfg={})['source'], 'ssh')
            api._ssh_mgr.fetch_swarm_snapshot.assert_called_once()

    def test_swarm_identity_probe_returns_hostname_and_interface_addresses(self):
        api = AppAPI.__new__(AppAPI)
        api._ssh_mgr = types.SimpleNamespace(exec_command=Mock(return_value={
            'ok': True, 'output': 'worker2\n192.0.2.2 10.0.4.12\n3: eth0 inet 10.0.4.12/24\n',
        }))
        self.assertEqual(api.ssh_node_identity('ops'),
                         {'ok': True, 'hostname': 'worker2', 'ips': ['10.0.4.12', '192.0.2.2']})

    def test_stack_operations_use_the_selected_file_and_report_docker_failure(self):
        api = AppAPI.__new__(AppAPI)
        manager = self.manager()
        api._ssh_mgr = manager
        config = '/srv/workloads/app-stack.yaml'
        content = 'services:\n  app:\n    image: demo:1\n'
        manager.read_remote_text = Mock(return_value={'ok': True, 'content': content})
        manager.write_remote_text = Mock(return_value={'ok': True})
        manager.wrap_docker_op_command = Mock(side_effect=lambda _cfg, command: command)
        manager.exec_command = Mock(side_effect=[
            {'ok': False, 'error': 'invalid compose file'},
            {'ok': True, 'output': 'Removing service blue_app'},
        ])
        self.assertEqual(api.ssh_stack_file('demo', 'read', config)['content'], content)
        manager.read_remote_text.assert_called_once_with('demo', config)
        self.assertTrue(api.ssh_stack_file('demo', 'save', config, content=content)['ok'])
        manager.write_remote_text.assert_called_once_with('demo', config, content, deploy_override=None)
        self.assertFalse(api.ssh_stack_file('demo', 'start', '/srv/../app.yml', 'blue')['ok'])
        self.assertFalse(api.ssh_stack_file('demo', 'stop', stack='--test')['ok'])
        launch = api.ssh_stack_file('demo', 'start', config, 'blue')
        self.assertEqual((launch['ok'], launch['error']), (False, 'invalid compose file'))
        self.assertTrue(api.ssh_stack_file('demo', 'stop', stack='blue')['ok'])
        self.assertEqual([call.args[1] for call in manager.exec_command.call_args_list], [
            'cd /srv/workloads && docker stack deploy --compose-file ./app-stack.yaml blue',
            'docker stack rm blue',
        ])

    def test_disk_top_is_scoped_and_force_refresh_bypasses_short_cache(self):
        manager = self.manager()
        cmd = manager._node_disk_top_cmd('/var/log/app data', 99)
        self.assertIn('_disk_top(', cmd)
        self.assertIn('app data', cmd)
        self.assertNotIn("du -x -k -d 1 -P /", DISK_HELPERS)
        self.assertEqual(manager._disk_top_path('/var/../opt'), '/opt')
        with self.assertRaises(ValueError):
            manager._disk_top_path('relative/path')

        cache = CollectionCache()
        calls = []
        loader = lambda: calls.append(1) or {'ok': True}
        cache.read('disk_top:/', 20, loader)
        cache.read('disk_top:/', 20, loader)
        cache.read('disk_top:/', 20, loader, force=True)
        self.assertEqual(len(calls), 2)

    def test_disk_scan_keeps_ranked_results_when_a_subtree_times_out(self):
        entries = [types.SimpleNamespace(path=path, is_dir=lambda **_: True)
                   for path in ('/demo/small', '/demo/slow', '/demo/large')]
        filesystem = types.SimpleNamespace(path=types.SimpleNamespace(normpath=posixpath.normpath, isdir=lambda _: True),
                                           scandir=lambda _: contextlib.nullcontext(iter(entries)))

        def scan(args, **options):
            self.assertLessEqual(options['timeout'], 12)
            self.assertEqual(args[-2], '--')
            if args[-1].endswith('slow'):
                raise subprocess.TimeoutExpired(args, 12)
            size = 50 if args[-1].endswith('large') else 4
            return types.SimpleNamespace(returncode=0, stdout=f'{size}\t{args[-1]}\n')

        scope = {'os': filesystem, 'shutil': types.SimpleNamespace(which=lambda _: 'du'), 'time': time,
                 'subprocess': types.SimpleNamespace(run=scan, TimeoutExpired=subprocess.TimeoutExpired)}
        exec(DISK_HELPERS, scope)
        result = scope['_disk_top']('/demo')
        self.assertEqual([row['used_kb'] for row in result['items']], [50, 4])
        self.assertEqual(result['skipped_paths'], ['/demo/slow'])
        self.assertTrue(result['incomplete'])

    def test_cpu_and_network_use_elapsed_remote_sample_time_and_handle_reset(self):
        prev = {'boot': 'a', 'interfaces': ['eth0'], 'uptime': 10, 'total': 100, 'idle': 50, 'rx': 1000, 'tx': 2000}
        stats = {'cpu': 1, '_counters': {**prev, 'uptime': 11, 'total': 200, 'idle': 75, 'rx': 3000, 'tx': 5000}}
        apply_counter_rates(stats, prev)
        self.assertEqual(stats['cpu'], 75)
        self.assertEqual(stats['net_rx_rate'], 2000)
        self.assertEqual(stats['net_tx_rate'], 3000)
        self.assertEqual(stats['sample_seconds'], 1)
        self.assertNotIn('_counters', stats)
        old = dict(prev)
        apply_counter_rates({'_counters': {**prev, 'uptime': 9}}, prev)
        self.assertEqual(prev, old)
        reboot = {'cpu': 23, '_counters': {**prev, 'boot': 'b', 'uptime': 1, 'total': 10, 'rx': 5}}
        apply_counter_rates(reboot, prev)
        self.assertEqual(reboot['cpu'], 23)
        self.assertNotIn('net_rx_rate', reboot)

    def test_command_drain_preserves_large_unicode_output_without_per_chunk_sleeps(self):
        expected = ('节点日志 Docker Swarm 🟢\n' * 30000).encode()
        chunks = [expected[i:i+4093] for i in range(0, len(expected), 4093)]
        class Channel:
            closed = False
            def recv_ready(self): return bool(chunks)
            def recv(self, size): return chunks.pop(0)
            def recv_stderr_ready(self): return False
            def exit_status_ready(self): return not chunks
            def recv_exit_status(self): return 0
            def close(self): self.closed = True
        channel = Channel()
        with patch('main.time.sleep') as sleep:
            result = self.manager(channel).exec_command('demo', 'fake', 10)
        self.assertTrue(result['ok'])
        self.assertEqual(result['output'], expected.decode())
        self.assertTrue(channel.closed)
        sleep.assert_not_called()

    def test_interactive_paste_uses_complete_utf8_write(self):
        channel = types.SimpleNamespace(sendall=lambda value: writes.append(value))
        manager = self.manager()
        manager._conns['demo']['channel'] = channel
        writes = []
        value = '中文🟢' * 12000
        self.assertTrue(manager.send('demo', value)['ok'])
        self.assertEqual(b''.join(writes).decode(), value)

    def test_explicit_key_keeps_existing_agent_fallback_for_encrypted_keys(self):
        kwargs = {}
        with patch('main.resolve_key_path', return_value='fake.pem'), patch('main.os.path.isfile', return_value=True):
            SSHManager._apply_ssh_auth(kwargs, 'fake.pem', auth_mode='key')
        self.assertEqual(kwargs['key_filename'], 'fake.pem')
        self.assertNotIn('allow_agent', kwargs)
        self.assertNotIn('look_for_keys', kwargs)

    def snapshot(self, count, fail_nodes=False):
        calls = []
        def docker(args, **kwargs):
            calls.append(args)
            kind, action = args[1:3]
            data = []
            if kind == 'info': data = {'Name': 'manager', 'Swarm': {'LocalNodeState': 'active', 'ControlAvailable': True}}
            elif action == 'ls':
                if fail_nodes and kind == 'node': return types.SimpleNamespace(returncode=1, stdout='', stderr='permission denied')
                data = [{'ID': ('n' if kind == 'node' else 's' if kind == 'service' else 'net')+str(i), 'Name': 'svc'+str(i), 'Replicas': '1/1'} for i in range(count if kind != 'network' else 2)]
            elif action == 'inspect':
                ids = [x for x in args[3:] if not x.startswith('--')]
                if kind == 'node': data = [{'ID': ref, 'Spec': {'Role': 'worker'}, 'Description': {'Hostname': ref, 'Resources': {'MemoryBytes': 17179869184}}, 'Status': {'State': 'ready'}} for ref in ids]
                elif kind == 'service': data = [{'ID': ref, 'Spec': {'Name': 'svc'+ref[1:], 'TaskTemplate': {'ContainerSpec': {'Image': 'app:v1', 'Env': ['SECRET=do-not-return']}, 'Networks': [{'Target': 'net0'}]}, 'Mode': {'Replicated': {'Replicas': 1}}}, 'Endpoint': {'VirtualIPs': [{'Addr': '10.0.0.2/24'}]}} for ref in ids]
                else: data = [{'Id': ref, 'Name': ref, 'Driver': 'overlay', 'Scope': 'swarm', 'IPAM': {'Config': [{'Subnet': '10.1.0.0/24'}]}, 'Peers': [{'Name': 'peer', 'IP': '10.0.0.1'}]} for ref in ids]
            elif kind == 'service' and action == 'ps':
                data = [{'ID': 't'+str(i), 'Name': 'svc'+str(i)+'.1', 'DesiredState': 'Running', 'CurrentState': 'Running', 'Image': 'app:v1', 'Node': 'n'+str(i)} for i in range(count)]
            raw = '\n'.join(json.dumps(x) for x in data) if action in ('ls', 'ps') else json.dumps(data)
            return types.SimpleNamespace(returncode=0, stdout=raw, stderr='')
        output = io.StringIO()
        with patch('subprocess.run', docker), contextlib.redirect_stdout(output):
            exec(compile(SWARM_SNAPSHOT_SCRIPT, '<remote-swarm>', 'exec'), {})
        return json.loads(output.getvalue()), calls

    def test_swarm_50_nodes_and_services_use_batched_commands_and_no_env_leaks(self):
        small, short_calls = self.snapshot(1)
        large, calls = self.snapshot(50)
        self.assertTrue(large['ok'])
        self.assertEqual(len(large['nodes']), 50)
        self.assertEqual(large['nodes'][0]['memory_total_bytes'], 17179869184)
        self.assertEqual(len(large['services']), 50)
        self.assertEqual(len(large['tasks']), 50)
        self.assertEqual(len(calls), len(short_calls))
        self.assertEqual(len(calls), 8)
        self.assertNotIn('do-not-return', json.dumps(large))
        self.assertEqual(large['tasks'][-1]['service'], 'svc49')
        self.assertEqual(large['networks'][0]['subnets'], ['10.1.0.0/24'])

    def test_swarm_permission_failures_are_not_empty_healthy_clusters(self):
        result, _ = self.snapshot(3, fail_nodes=True)
        self.assertFalse(result['ok'])
        self.assertIn('permission denied', result['error'])
        self.assertTrue(result['warnings'])

    def test_network_form_uses_validated_arguments(self):
        command = network_command('create', {'name': 'app_backend', 'subnet': '10.40.0.0/24', 'attachable': True, 'encrypted': True})
        self.assertEqual(shlex.split(command), ['docker','network','create','--driver','overlay','--scope','swarm','--attachable','--opt','encrypted','--subnet','10.40.0.0/24','app_backend'])
        for payload in ({'name': 'x;reboot'}, {'name': 'ingress'}, {'name': 'x', 'subnet': '10.40.0.1/24'}):
            with self.assertRaises(ValueError): network_command('create', payload)
        with self.assertRaises(ValueError): network_command('remove', {'id': '--force'})

    def test_used_network_is_not_deleted(self):
        manager = self.manager()
        manager._fetch_swarm_snapshot = lambda *a: {'ok': True, 'networks': [{'id': 'app', 'name': 'app', 'scope': 'swarm'}], 'services': [{'networks': ['app']}]}
        manager.exec_docker_op = lambda *a: self.fail('must not execute deletion')
        self.assertFalse(manager.swarm_network_op('demo', 'remove', {'id': 'app'})['ok'])

    def test_probe_input_and_generated_remote_program(self):
        api = AppAPI.__new__(AppAPI)
        commands = []
        api._ssh_mgr = types.SimpleNamespace(exec_command=lambda *a, **kw: commands.append(a[1]) or {'ok': True, 'output': '{"ok":true,"items":[]}'})
        self.assertFalse(api.ssh_network_probe('demo', 'x;reboot', [22])['ok'])
        self.assertFalse(api.ssh_network_probe('demo', 'example.invalid', [0])['ok'])
        self.assertTrue(api.ssh_network_probe('demo', 'example.invalid', [22, 443])['ok'])
        compile(shlex.split(commands[0])[-1], '<probe>', 'exec')

    def test_all_metric_sections_compile_with_only_the_optimized_helpers(self):
        for section, body in SSHManager._NODE_STATS_BODY.items():
            compile(SSHManager._NODE_STATS_HELPERS + body, '<remote-' + section + '>', 'exec')
        self.assertNotIn('time.sleep(0.35)', SSHManager._NODE_STATS_HELPERS)
        self.assertNotIn('time.sleep(0.2)', SSHManager._NODE_STATS_HELPERS)

    def test_swarm_usage_reads_memory_without_inspecting_disk_size(self):
        first, second = 'a' * 64, 'b' * 64
        output = {
            'ps': f'{first}\tapi.1\ttask-one\tapi\n{second}\tweb.1\ttask-two\tweb',
            'stats': '\n'.join([json.dumps({'ID': first[:12], 'MemUsage': '1.5MiB / 1GiB'}),
                                json.dumps({'Container': '/web.1', 'MemUsage': '0B / 0B'})]),
            'info': 'node-worker',
        }
        def docker(args, **kwargs):
            if args[1] == 'info':
                self.assertEqual(args[-1], '{{.Swarm.NodeID}}')
            return types.SimpleNamespace(returncode=0, stdout=output[args[1]])
        calls = []
        def overview():
            calls.append('overview')
            return {'mem_total': 16 * 1024 * 1024, 'mem_used': 7 * 1024 * 1024}
        scope = {'subprocess': types.SimpleNamespace(run=docker), 'json': json, 'overview': overview}
        exec(SWARM_USAGE_HELPERS, scope)
        metrics = scope['swarm_node_metrics']()
        self.assertEqual(calls, ['overview'])
        self.assertEqual(metrics['mem_used'], 7 * 1024 * 1024)
        self.assertEqual(metrics['swarm_usage'], {'node_id': 'node-worker', 'memory_total_bytes': 17179869184, 'tasks': [
            {'task_id': 'task-one', 'service': 'api', 'memory_bytes': 1572864},
            {'task_id': 'task-two', 'service': 'web'},
        ], 'warnings': []})
        output['ps'] = ''
        del output['stats']
        self.assertEqual(scope['swarm_node_metrics']()['swarm_usage'], {
            'node_id': 'node-worker', 'memory_total_bytes': 17179869184, 'tasks': [], 'warnings': [],
        })
        def unavailable_memory():
            raise OSError('meminfo unavailable')
        scope['overview'] = unavailable_memory
        self.assertEqual(scope['swarm_node_metrics'](), {
            'swarm_usage': {'node_id': 'node-worker', 'tasks': [], 'warnings': []},
        })

    def test_old_terminal_reader_cannot_remove_or_signal_a_reconnected_transport(self):
        manager = self.manager()
        old_channel, new_channel = object(), object()
        manager._conns['demo']['channel'] = new_channel
        events = []
        manager._window = types.SimpleNamespace(evaluate_js=events.append)
        manager._reader('demo', old_channel, {})
        self.assertIs(manager._conns['demo']['channel'], new_channel)
        self.assertEqual(events, [])


if __name__ == '__main__': unittest.main()
