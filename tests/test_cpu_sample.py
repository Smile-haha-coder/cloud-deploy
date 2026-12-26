import io
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ops_collectors import OVERVIEW_HELPERS


class CpuSampleTests(unittest.TestCase):
    def setUp(self):
        self.starts = {10: 100, 20: 1100}
        self.scope = {
            'os': SimpleNamespace(
                sysconf=lambda key: {'SC_CLK_TCK': 100, 'SC_PAGE_SIZE': 4096}[key],
                stat=lambda path: SimpleNamespace(st_uid=1000)),
            'open': self.open_file,
            'process_identity': lambda row: dict(row, container_id='abc'),
        }
        exec(OVERVIEW_HELPERS, self.scope)

    def open_file(self, path, **kwargs):
        if path == '/etc/passwd':
            return io.StringIO('alice:x:1000:1000::/:/bin/sh\n')
        pid = int(path.split('/')[2])
        fields = ['0'] * 22
        fields[0] = 'R'
        fields[19] = str(self.starts[pid])
        return io.StringIO(f'{pid} (test process) ' + ' '.join(fields))

    def test_deltas_include_new_process_and_ignore_pid_reuse(self):
        before = {'boot': 'a', 'uptime': 10, 'total': 10000,
                  'process_counters': ({10: (100, 30, 100, 'java'),
                                        20: (200, 900, 5, 'old')}, True)}
        after = {'boot': 'a', 'uptime': 12, 'total': 14000,
                 'process_counters': ({10: (100, 130, 100, 'java'),
                                       20: (1100, 40, 50, 'new')}, True)}
        sample = self.scope['process_cpu_sample'](before, after, 10000)
        self.assertEqual(sample['seconds'], 2)
        self.assertEqual(sample['exited'], 1)
        self.assertEqual(sample['status'], 'partial')
        self.assertEqual([r['cpu'] for r in sample['top']], [50, 20])
        self.assertEqual([r['host_cpu'] for r in sample['top']], [2.5, 1])
        self.assertEqual(sample['top'][0]['user'], 'alice')
        self.assertEqual(sample['top'][0]['container_id'], 'abc')

    def test_reboot_or_missing_counters_are_unavailable(self):
        sample = self.scope['process_cpu_sample'](
            {'boot': 'a', 'uptime': 10}, {'boot': 'b', 'uptime': 12}, 10000)
        self.assertEqual(sample['status'], 'unavailable')
        self.assertEqual(sample['top'], [])

    def test_proc_stat_parentheses_and_inaccessible_pid(self):
        fields = ['0'] * 22
        fields[0], fields[11], fields[12], fields[19], fields[21] = 'S', '72', '8', '101', '513'
        self.scope['os'].scandir = lambda path: nullcontext([SimpleNamespace(name=n) for n in ('net', '4', '8')])
        def read_stat(path, **kwargs):
            if path == '/proc/8/stat':
                raise PermissionError()
            return io.StringIO('4 (work) er) ' + ' '.join(fields))
        self.scope['open'] = read_stat
        rows, complete = self.scope['process_counters']()
        self.assertFalse(complete)
        self.assertEqual(rows, {4: (101, 80, 513, 'work) er')})

    def test_no_change_does_not_rank_lifetime_cpu(self):
        counters = ({10: (100, 9000, 10, 'java')}, True)
        sample = self.scope['process_cpu_sample'](
            {'boot': 'a', 'uptime': 10, 'process_counters': counters},
            {'boot': 'a', 'uptime': 12, 'process_counters': counters}, 10000)
        self.assertEqual(sample['status'], 'ok')
        self.assertEqual(sample['top'], [])


if __name__ == '__main__':
    unittest.main()
