import json
import os
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

from app_scheduler import AppScheduler
from ops_collectors import DISK_HELPERS


def test_container_log_sizes_are_bounded_and_do_not_read_content(tmp_path):
    directory = tmp_path / 'containers' / 'abc123'
    directory.mkdir(parents=True)
    (directory / 'abc123-json.log').write_bytes(b'x' * 2048)
    (directory / 'abc123-json.log.1').write_bytes(b'x' * 1024)
    (directory / 'config.v2.json').write_bytes(b'x' * 9000)
    scope = dict(os=os, shutil=shutil, subprocess=subprocess, time=time, json=json)
    exec(DISK_HELPERS, scope)
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=str(tmp_path)))
    scope['subprocess'] = SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)
    result = scope['_disk_container_logs']()
    assert result['items'][0]['used_kb'] == 3
    assert result['items'][0]['id'] == 'abc123'
    assert run.call_args_list[0].kwargs['timeout'] == 2


def test_disk_analysis_is_async_and_uses_existing_pool_only():
    entered, release, saved = threading.Event(), threading.Event(), threading.Event()
    def collect(region, role):
        entered.set()
        assert release.wait(3)
        return {'ok': True, 'output': json.dumps({'disk_top': {
            'items': [{'path': '/var', 'used_kb': 500}],
            'container_logs': {'items': [{'id': 'abcdef', 'path': '/docker/containers/abcdef', 'used_kb': 42}]},
        }})}
    result = {}
    def save(record_id, evidence, user_id):
        result.update(record_id=record_id, evidence=evidence, user_id=user_id)
        saved.set()
    scheduler = AppScheduler.__new__(AppScheduler)
    scheduler.machine_pool = SimpleNamespace(collect_alert_disk_top=collect)
    scheduler.api = SimpleNamespace(_save_ops_alert_disk_evidence=save)
    hit = {'kind': 'resource', 'metric': 'disk', '_snapshot_nodes': [{
        'id': 'm', 'region': 'r', 'role': 'worker',
        'containers': [{'ID': 'abcde', 'Names': 'app'}],
    }]}
    scheduler._node_queue_disk_analysis('alice', 'record', hit)
    assert entered.wait(2)
    assert not saved.is_set()
    release.set()
    assert saved.wait(3)
    assert result['evidence']['m']['disk_top'][0]['path'] == '/var'
    assert result['evidence']['m']['container_log_top'][0]['name'] == 'app'
    assert result['user_id'] == 'alice'


def test_recovery_and_other_metrics_never_scan():
    pool = SimpleNamespace(collect_alert_disk_top=Mock())
    scheduler = AppScheduler.__new__(AppScheduler)
    scheduler.machine_pool = pool
    scheduler.api = SimpleNamespace(_save_ops_alert_disk_evidence=Mock())
    for hit in ({'kind': 'resource', 'metric': 'cpu'},
                {'kind': 'resource', 'metric': 'disk', 'recovery': True}):
        scheduler._node_queue_disk_analysis('alice', 'record', hit)
    pool.collect_alert_disk_top.assert_not_called()


def test_disk_evidence_updates_only_existing_owned_archive(monkeypatch):
    import main
    archive = {'nodes': [{'id': 'm', 'disk_top_pending': True, 'disk_top_pending_at': 1}]}
    save = Mock()
    monkeypatch.setattr(main, 'ops_alert_records_load', lambda uid: [{'id': 'r'}] if uid == 'alice' else [])
    monkeypatch.setattr(main, '_ops_alert_snapshot_load', lambda record, uid: archive)
    monkeypatch.setattr(main, '_ops_alert_snapshot_save', save)
    evidence = {'m': {'disk_top': [{'path': '/var', 'used_kb': 42}],
                      'container_log_top': [{'name': 'app', 'used_kb': 10}]}}
    assert not main._ops_alert_disk_evidence_save('r', 'other', evidence)
    save.assert_not_called()
    assert main._ops_alert_disk_evidence_save('r', 'alice', evidence)
    assert archive['nodes'][0]['disk_top'][0]['used_kb'] == 42
    assert 'disk_top_pending' not in archive['nodes'][0]
    save.assert_called_once()
