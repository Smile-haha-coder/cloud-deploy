import unittest

from backend.cpu_evidence import cpu_sample_note
from backend.alert_analysis import _process, _node_findings


class CpuEvidenceTests(unittest.TestCase):
    def test_aligned_window_and_units(self):
        node = {'sampled_at': 100, 'cpu_sample': {'status': 'ok', 'seconds': 2}}
        note = cpu_sample_note(node, lambda ts: str(ts))
        self.assertIn('98.0 至 100', note)
        self.assertIn('单核 100%', note)

    def test_partial_and_legacy_are_explicit(self):
        self.assertIn('仅供参考', cpu_sample_note({}, str))
        self.assertIn('不完整', cpu_sample_note(
            {'sampled_at': 100, 'cpu_sample': {'status': 'partial', 'seconds': 1}}, str))
        self.assertIn('不可用', cpu_sample_note({'cpu_sample': {'status': 'unavailable'}}, str))
        self.assertIn('未知', cpu_sample_note({'cpu_sample': {'status': 'ok', 'seconds': 'nan'}}, str))

    def test_legacy_process_is_reference(self):
        node = {'resources_at': 20, 'cpu_top': [{'pid': 1, 'name': 'java', 'cpu': 40}]}
        finding = _process(node, 'cpu_top', 'CPU 排名首位', 'cpu')
        self.assertIn('仅供参考', finding['source'])
        self.assertEqual(finding['at'], 20)

    def test_aligned_process_uses_host_timestamp(self):
        node = {'sampled_at': 100, 'resources_at': 20, 'cpu_sample': {'status': 'ok', 'seconds': 2},
                'cpu_top': [{'pid': 1, 'name': 'java', 'cpu': 140, 'container_name': 'app'}]}
        finding = _process(node, 'cpu_top', 'CPU 排名首位', 'cpu')
        self.assertEqual(finding['at'], 100)
        self.assertIn('140%', finding['value'])
        self.assertIn('容器 app', finding['value'])
