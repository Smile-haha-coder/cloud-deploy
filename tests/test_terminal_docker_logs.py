import json
import os
import subprocess
import sys
import unittest
from unittest.mock import Mock

from backend import terminal_docker_logs as docker
from main import AppAPI


def opts(source, **values):
    return docker.options({'docker_options': [{'key': k, 'value': v} for k, v in values.items()]}, source)


class DockerLogTests(unittest.TestCase):
    def test_empty_follow_uses_remote_time_for_first_burst(self):
        api = AppAPI.__new__(AppAPI)
        api._terminal_business_log_connection = Mock(return_value=('client', None, 'UTC'))
        started = '2026-12-22T12:00:01Z'
        api._business_log_read = Mock(side_effect=[
            json.dumps(dict(output='', started=started, code=0)),
            json.dumps(dict(output='\n'.join(f'{started} line-{i}' for i in range(175)), code=0))])
        options = {'docker_options': [{'key':'follow','value':True}]}
        empty = api.query_terminal_business_logs('cid', 'app', options, limit=100, source='docker', watch={})
        self.assertEqual(empty['positions'], {'timestamp':started, 'count':0})
        burst = api.query_terminal_business_logs('cid', 'app', options, limit=100, source='docker',
                                                  watch={'positions':empty['positions']})
        self.assertIn('--tail all --since ' + started, burst['command'])
        self.assertEqual(len(burst['entries']), 175)

    def test_follow_delivers_whole_burst_before_advancing_cursor(self):
        api = AppAPI.__new__(AppAPI)
        api._terminal_business_log_connection = Mock(return_value=('client', None, 'UTC'))
        stamp = '2026-12-22T12:00:00.123456789Z'
        lines = [f'qc_dns-boss.1@node | {stamp} item-{i}' for i in range(352)]
        api._business_log_read = Mock(side_effect=[
            json.dumps(dict(output='\n'.join(lines[:351]), code=-9, truncated=True)),
            json.dumps(dict(output='\n'.join(lines), code=0))])
        options = {'docker_options': [{'key':'follow','value':True}]}
        watch = {'positions': {'timestamp':stamp, 'count':1}}
        first = api.query_terminal_business_logs('cid', 'qc_dns-boss', options, limit=100, watch=watch)
        self.assertEqual(len(first['entries']), 350)
        self.assertTrue(first['watch_more'])
        self.assertIn('--tail all', first['command'])
        self.assertTrue(first['entries'][-1]['text'].endswith('item-350'))
        second = api.query_terminal_business_logs('cid', 'qc_dns-boss', options, limit=100,
                                                  watch={'positions':first['positions']})
        self.assertEqual([e['text'] for e in second['entries']], ['qc_dns-boss.1@node | item-351'])
        self.assertEqual(len(docker.parse_output('\n'.join(lines), {}, {}, 100)['entries']), 100)

    def test_command_is_bounded_and_validated(self):
        args = docker.command('qc_app', 'swarm', 100,
                              opts('swarm', since='15m', follow=True, **{'no-task-ids': True}))
        self.assertEqual(args[:6], ['docker', '--host', 'unix:///var/run/docker.sock', 'service', 'logs', '--tail'])
        self.assertIn('--timestamps', args)
        self.assertNotIn('--follow', args)
        self.assertEqual(args[-1], 'qc_app')
        self.assertIn('--follow', docker.command('qc_app', 'swarm', 100, {'follow': True}, streaming=True))
        self.assertIn('all', docker.command('app', 'docker', 100, {}, export_all=True))
        for name in ('--help', 'x;id', 'a b', '../a'):
            with self.assertRaises(ValueError):
                docker.command(name, 'docker', 100, {})
        for source, values in [('swarm', {'until': '15m'}), ('docker', {'raw': True}),
                               ('docker', {'since': '1m;id'}), ('swarm', {'follow': 'true'})]:
            with self.assertRaises(ValueError):
                opts(source, **values)

    def test_catalog_includes_local_swarm_tasks_and_stopped_containers(self):
        rows = docker.catalog('abc\tqc_app.1.task\trunning\tqc_app\t\nxyz\told\texited\t\t',
                              True, 'qc_app\nother')
        self.assertIn({'name': 'qc_app.1.task', 'source': 'docker', 'running': True}, rows)
        self.assertIn({'name': 'old', 'source': 'docker', 'running': False}, rows)
        self.assertIn({'name': 'qc_app', 'source': 'swarm', 'running': True}, rows)
        self.assertFalse(any(r['source'] == 'swarm' for r in docker.catalog('', False, 'qc_app')))

    def test_follow_deduplicates_timestamp_and_filters(self):
        filters = {'keywords': ['fail'], 'mode': 'all'}
        first = docker.parse_output('2026-01-01T00:00:00.1Z fail\n2026-01-01T00:00:00.11Z other',
                                    {'follow': True}, filters, 100)
        self.assertEqual(first['positions']['timestamp'], '2026-01-01T00:00:00.11Z')
        second = docker.parse_output('2026-01-01T00:00:00.11Z other\n2026-01-01T00:00:00.11Z fail again',
                                     {'follow': True}, filters, 100, {'positions': first['positions']})
        self.assertEqual([e['text'] for e in second['entries']], ['fail again'])
        self.assertEqual(second['positions']['count'], 2)
        self.assertEqual(docker.parse_output('2026-01-01T00:00:00Z text', {}, {}, 100)['entries'][0]['text'],
                         '2026-01-01T00:00:00Z text')

    @unittest.skipIf(os.name == 'nt', '远端选择器依赖 Linux 管道')
    def test_runner_captures_stderr_and_limits_output(self):
        request = docker.payload([sys.executable, '-c', "import sys; print('out'); print('err', file=sys.stderr)"])
        proc = subprocess.run([sys.executable, '-c', docker.RUNNER], input=request, text=True,
                              capture_output=True, timeout=15, check=True)
        result = json.loads(proc.stdout)
        self.assertIn('out', result['output'])
        self.assertIn('err', result['output'])
        request = json.dumps({'args': [sys.executable, '-c', "print('x'*10000)"], 'max_bytes': 100})
        proc = subprocess.run([sys.executable, '-c', docker.RUNNER], input=request, text=True,
                              capture_output=True, timeout=15, check=True)
        self.assertTrue(json.loads(proc.stdout)['truncated'])

    def test_api_uses_existing_connection_and_returns_preview(self):
        api = AppAPI.__new__(AppAPI)
        api._terminal_business_log_connection = Mock(return_value=('client', None, 'UTC'))
        api._business_log_read = Mock(return_value=json.dumps({'output': 'line fail', 'code': 0}))
        result = api.query_terminal_business_logs('cid', 'app', {'docker_options': []},
                                                'fail', 'alice', limit=100, source='docker')
        self.assertEqual(result['entries'][0]['text'], 'line fail')
        self.assertIn('--tail 100 app', result['command'])
        self.assertEqual(api._business_log_read.call_count, 1)


if __name__ == '__main__':
    unittest.main()
