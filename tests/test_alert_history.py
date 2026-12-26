import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import main
from app_scheduler import AppScheduler, _email_snapshot_images
from backend.alert_analysis import analysis_config, analysis_metrics, build_analysis
from backend import alert_history as history
from database.operations import dashboard_alert_summary


class AlertHistoryTests(unittest.TestCase):
    def test_flat_history_api_paginates_filtered_summaries(self):
        api = main.AppAPI.__new__(main.AppAPI)
        rows = [dict(id=str(i), ts=i, kind='resource', status='recovered' if i == 4 else 'alert',
                     alert_level='critical', event='CPU', machines=[dict(region='CN', role='worker')])
                for i in range(1, 6)]
        view = dict(mode='history_list', status='active', level='critical', kind='resource')
        with patch.object(main, 'ops_alert_records_load', return_value=rows):
            page = api.list_ops_alert_records(2, 2, 'worker', view=view, base_cfg={})
        self.assertEqual((page['total'], page['pages']), (4, 2))
        self.assertEqual([row['id'] for row in page['items']], ['2', '1'])
        self.assertIn('machines', page['items'][0])

    def test_flat_history_filters_before_pagination(self):
        rows = [
            dict(id='a', ts=4, kind='resource', status='alert', alert_level='critical',
                 name='CPU', machines=[dict(region='CN', role='worker1', ip='192.0.2.1')]),
            dict(id='b', ts=3, kind='resource', status='recovered', alert_level='critical', name='CPU'),
            dict(id='c', ts=2, kind='resource', status='alert', alert_level='critical',
                 name='CPU', machines=[dict(region='CN', role='worker2')]),
        ]
        filtered = history.filter_history_list(rows, 'cpu', 'active', 'critical', 'resource')
        self.assertEqual([r['id'] for r in filtered], ['a', 'c'])
        self.assertEqual([r['id'] for r in history.filter_history_list(rows, '192.0.2.1')], ['a'])
        self.assertEqual([r['id'] for r in history.filter_history_list(rows, status='recovered')], ['b'])
        self.assertEqual(history.filter_history_list(rows, kind='docker_service'), [])

    def test_failure_in_optional_service_evidence_keeps_delivery(self):
        s = AppScheduler.__new__(AppScheduler)
        send = Mock(return_value={'ok': True})
        s.api = SimpleNamespace(send_ops_notify=send, append_ops_alert_record=Mock(), _L=Mock())
        node = dict(id='CN:worker1', region='CN', role='worker1', stats={})
        s._node_snapshot_nodes = Mock(return_value=[node])
        rule = dict(id='api', type='docker_service', channels=['email'], channel_account_ids={'email': 'smtp'})
        mon = dict(node_alerts=dict(rules=[rule]), notify=dict(accounts=[dict(id='smtp', type='email')]))
        hit = dict(id='api', machine_id=node['id'], kind='docker_service', event='Docker 服务离线',
                   service='api', value='离线', threshold='运行', rule=rule, _snapshot_nodes=[node])
        with patch('backend.service_evidence.build_service_evidence', side_effect=ValueError('invalid field')), \
                patch('backend.swarm_incident.collect_docker', return_value=[]), patch('app_scheduler.LOG'):
            s._notify_node('ops', mon, [hit])
        self.assertIn('Docker 服务离线 · api', send.call_args.args[0]['targets'][0]['title'])

    def test_service_mail_uses_archived_sort_links_and_one_incident(self):
        for kind, event, value in [('docker_service', 'Docker 容器已停止', '已停止'),
                                   ('swarm_restart', 'Swarm 副本不足', '0/1')]:
            with self.subTest(kind=kind):
                s = AppScheduler.__new__(AppScheduler)
                send = Mock(return_value={'ok': True})
                s.api = SimpleNamespace(send_ops_notify=send, append_ops_alert_record=Mock(),
                                        _alert_site_url='https://example.invalid/', _L=Mock())
                node = dict(id='CN:worker1', region='CN', role='worker1', stats=dict(cpu=54, mem_total=10240),
                            containers=[dict(Names='api', State='exited'), dict(Names='db', State='running')],
                            container_stats=[dict(Name='db', CPUPerc='12%', MemUsage='1MiB / 8MiB')])
                s._node_snapshot_nodes = Mock(return_value=[node])
                rule = dict(id='svc', type=kind, alert_level='important', channels=['email'],
                            channel_account_ids={'email': 'smtp'})
                mon = dict(node_alerts=dict(rules=[rule]), notify=dict(accounts=[dict(id='smtp', type='email')]))
                hit = dict(id='svc', machine_id=node['id'], kind=kind, event=event, value=value, service='api',
                           region='CN', node='worker1', threshold='正常运行', rule=rule, _snapshot_nodes=[node])
                with patch('backend.swarm_incident.collect_docker', return_value=[]), \
                        patch('backend.swarm_incident.collect', return_value=[]):
                    s._notify_node('ops', mon, [hit])
                target, = send.call_args.args[0]['targets']
                self.assertEqual(target['title'], f'🔴【重要告警】中国大陆 - worker1 {event} · api')
                html = target['body_html']
                self.assertEqual(html.count('class="cd-service-incident"'), 1)
                for key in ('cpu', 'share'):
                    self.assertRegex(html, 'ops_record=ar_[a-f0-9]+&amp;ops_sort=' + key)
                self.assertNotIn('<!--cdp-sort', html)
                self.assertNotIn('资源采样摘要', html)

    def test_memory_mail_includes_processes_after_inode_and_one_inline_trend(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        send = Mock(return_value={'ok': True})
        scheduler.api = SimpleNamespace(send_ops_notify=send, append_ops_alert_record=Mock(), _L=Mock())
        node = dict(id='CN:worker1', region='CN', role='worker1', stats=dict(mem_used=8561, mem_total=10000),
                    disk=dict(mounts=[dict(mount='/', inode_pct=33)]),
                    procs=[dict(pid=1, cpu=1, mem=22, name='java')])
        scheduler._node_snapshot_nodes = Mock(return_value=[node.copy()])
        rule = dict(id='mem', type='resource', metric='mem', threshold=80, alert_level='important',
                    email_trend=True, channels=['email'], channel_account_ids={'email': 'smtp'})
        mon = dict(node_alerts=dict(rules=[rule]), notify=dict(accounts=[dict(id='smtp', type='email')]))
        hit = dict(id='mem', machine_id=node['id'], kind='resource', metric='mem', threshold=80, value=85.61,
                   rule=rule, region='CN', node='worker1', _snapshot_nodes=[node])
        with patch('backend.alert_mail.trends', return_value=(['<img src="cid:test">'], [])):
            scheduler._notify_node('ops', mon, [hit])
        target, = send.call_args.args[0]['targets']
        self.assertEqual(target['title'], '🔴【重要告警】中国大陆 - worker1 内存达到 80%')
        html = target['body_html']
        for detail in ('⚠️ 中国大陆 - worker1 内存使用率过高', '内存使用率达到</td>', '阈值 80%</td>', '系统概览', '资源使用情况', '根分区 inode', '内存 占用 Top 5', 'java'):
            self.assertIn(detail, html)
        self.assertIn('font-size:28px;font-weight:700;line-height:34px">85.61%</td>', html)
        self.assertNotIn('高于阈值', html)
        for content in (html, target['body']):
            self.assertNotIn('资源采样摘要', content)
            self.assertNotIn('排查建议 · 对照进程', content)
        self.assertEqual(html.count('cid:test'), 1)
        self.assertLess(html.index('系统概览'), html.index('资源使用情况'))
        self.assertLess(html.index('资源使用情况'), html.index('cid:test'))
        scheduler._notify_node('ops', mon, [dict(hit, recovery=True, value=63)])
        recovered = send.call_args.args[0]['targets'][0]['body_html']
        for detail in ('✅ 中国大陆 - worker1 内存使用率已恢复', '内存使用率恢复至', '>63%</td>', '阈值 80%</td>'):
            self.assertIn(detail, recovered)

    def test_ding_uses_trigger_reading_and_keeps_snapshot_beside_picture(self):
        s = AppScheduler.__new__(AppScheduler)
        send = Mock(return_value={'ok': True})
        s.api = SimpleNamespace(send_ops_notify=send, append_ops_alert_record=Mock(), _L=Mock())
        rule = dict(id='mem', type='resource', metric='mem', threshold=80, duration_sec=10,
                    alert_level='important', channels=['dingtalk'], channel_account_ids={'dingtalk': 'dd'})
        mon = dict(node_alerts=dict(rules=[rule]), _node_history_revision=1,
                   notify=dict(accounts=[dict(id='dd', type='dingtalk')]))
        node = dict(id='CN:worker1', region='CN', role='worker1', ip='121.41.5.197',
                    stats=dict(cpu=68, mem_total=100, mem_used=89, disk_pct=79))
        s._node_snapshot_nodes = Mock(return_value=[node.copy()])
        s._node_snapshot_image_markdown = Mock(return_value=(
            '**CN · worker1** / 121.41.5.197\n\n![监控详情](https://example.invalid/demo.png)'))
        hit = dict(id='mem', machine_id=node['id'], kind='resource', metric='mem', threshold=80, value=87,
                   rule=rule, region='CN', node='worker1', _snapshot_nodes=[node])
        s._notify_node('alice', mon, [hit])
        target = send.call_args.args[0]['targets'][0]
        self.assertEqual(target['title'], '🟠 重要告警 · 中国大陆 / worker1 内存告警')
        body = target['body']
        self.assertIn('#### **内存使用率达到 87%**', body)
        self.assertIn('节点：worker1 · 121.41.5.197', body)
        self.assertIn('阈值：80.0% · 持续 10 秒', body)
        self.assertIn('快照：CPU 68% | 内存 89% | 磁盘 79%', body)
        self.assertEqual(body.count('121.41.5.197'), 1)
        self.assertEqual(body.count('![监控详情]'), 1)
        node.update(node='预发中国', alert_value=62.7)
        s._node_snapshot_nodes.return_value = [node.copy()]
        s._notify_node('alice', mon, [dict(hit, recovery=True, value=62.7, _snapshot_nodes=[node])])
        recovered = send.call_args.args[0]['targets'][0]
        self.assertEqual(recovered['title'], '🟢 告警恢复 · 中国大陆 / 预发中国 内存已恢复')
        self.assertIn('#### **内存使用率已恢复至 62.7%**', recovered['body'])

    def test_mail_region_and_display_name(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        hit = dict(kind='resource', metric='cpu', value=21.9,
                   _snapshot_nodes=[dict(region='CN', role='pre', node='预发中国')])
        self.assertEqual(scheduler._node_mail_copy(hit, '紧急告警', 'CPU', True),
                         ('🟢【告警恢复】中国大陆 - 预发中国 CPU已恢复', '【已恢复】中国大陆 - 预发中国 CPU：21.9%'))
        hit.update(value=79, threshold=70)
        self.assertEqual(scheduler._node_mail_copy(hit, '紧急告警', 'CPU', False)[1],
                         '【紧急】中国大陆 - 预发中国 · CPU:79%')

    def test_node_mail_theme_is_limited_to_styles(self):
        from main import _ops_notify_email_page
        target = dict(email_layout='v8', body_html='<b style="color:#193553;background:#ba253b">#193553</b>')
        original = _ops_notify_email_page(target, '', '')
        self.assertEqual(original, _ops_notify_email_page(dict(target, email_theme='unknown'), '', ''))
        for theme, color in [('classic', '#193553'), ('jade', '#104943'), ('iris', '#3e306c'), ('ink', '#242b36'),
                             ('amber', '#724110'), ('clay', '#7d3928'), ('rose', '#77334c')]:
            page = _ops_notify_email_page(dict(target, email_theme=theme), '', '')
            self.assertIn(f'color:{color};background:#ba253b">#193553</b>', page)

    def test_mail_subject_and_inbox_snippet(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        node = dict(region='EU', role='worker1', stats={'cpu': 99})
        hit = dict(kind='resource', metric='cpu', threshold=70.0, _snapshot_nodes=[node])
        def copy(recovered=False):
            return scheduler._node_mail_copy(hit, '紧急告警', 'CPU', recovered)
        hit.update(value=79)
        self.assertEqual(copy(), ('🔴【紧急告警】欧洲 - worker1 CPU达到 70%', '【紧急】欧洲 - worker1 · CPU:79%'))
        hit.update(value=58)
        self.assertEqual(copy(True), ('🟢【告警恢复】欧洲 - worker1 CPU已恢复', '【已恢复】欧洲 - worker1 CPU：58%'))
        hit.update(kind='heartbeat')
        self.assertEqual(copy(), ('🔴【紧急告警】欧洲 - worker1 心跳采集异常', '【紧急】欧洲 - worker1 请检查是否宕机'))
        self.assertEqual(copy(True), ('🟢【告警恢复】欧洲 - worker1 心跳采集已恢复', '【已恢复】欧洲 - worker1 已恢复采集'))
        hit.update(kind='docker_service', service='@docker')
        self.assertNotIn('@docker', str(copy()))
        self.assertEqual(copy()[0], '🔴【紧急告警】欧洲 - worker1 Docker 采集异常')
        hit.update(service='api', event='Docker 容器已停止')
        self.assertEqual(copy()[0], '🔴【紧急告警】欧洲 - worker1 Docker 容器已停止 · api')
        self.assertEqual(copy(True)[0], '🟢【告警恢复】欧洲 - worker1 Docker 服务已恢复 · api')
        hit.update(kind='swarm_restart', service='api', event='Swarm 副本数异常', value='1/3')
        self.assertEqual(copy()[1], '【紧急】欧洲 - worker1 api：1/3')
        self.assertEqual(copy()[0], '🔴【紧急告警】欧洲 - worker1 Swarm 副本数异常 · api')
        self.assertEqual(copy(True)[0], '🟢【告警恢复】欧洲 - worker1 Swarm 服务副本已恢复 · api')
        hit.update(kind='resource', metric='load1', threshold=4, value=5.25)
        self.assertEqual(scheduler._node_mail_copy(hit, '重要告警', '系统负载', False),
                         ('🔴【重要告警】欧洲 - worker1 系统负载达到 4', '【重要】欧洲 - worker1 · 系统负载:5.25'))

    def test_group_mail_pairs_metrics_and_preserves_custom_balance_title(self):
        s = AppScheduler.__new__(AppScheduler)
        hit = dict(kind='resource', metric='mem', threshold=80, _snapshot_nodes=[
            dict(region='EU', role='worker1', alert_value=87.5),
            dict(region='EU', role='worker2', alert_value=94)])
        self.assertEqual(s._node_mail_copy(hit, '重要告警', '内存', False),
                         ('🔴【重要告警】欧洲 - worker1 等 2 台 内存达到 80%', '【重要】欧洲 - worker1 · 内存:87.5% | 欧洲 - worker2 · 内存:94%'))
        send = Mock(return_value={'ok': True})
        s.api = SimpleNamespace(send_ops_notify=send)
        mon = dict(notify=dict(accounts=[dict(id='mail', type='email')]))
        rule = dict(field='availableBalance', threshold=500, value=300, alert_level='important',
                    notify_ways=[dict(account_id='mail'), dict(account_id='mail', title_tpl='自定义 {{company}}')])
        s._notify_balance('user', mon, dict(company='A&B'), [rule])
        auto, custom = [call.args[0]['targets'][0] for call in send.call_args_list]
        self.assertIn('🔴【重要告警】A&B 可用余额 达到阈值', auto['title'])
        self.assertEqual(custom['title'], '自定义 A&B')
        html = main._ops_notify_email_page(auto, auto['title'], auto['body'])
        self.assertIn('【重要】A&amp;B · 可用余额:', html)
        self.assertLess(html.index('【重要】A&amp;B'), html.index('<table'))

    def test_manager_mail_and_ding_use_this_nodes_cached_snapshot(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        send = Mock(return_value={'ok': True})
        scheduler.api = SimpleNamespace(get_sessions=Mock(return_value=[]), _L=Mock(),
                                        append_ops_alert_record=Mock(), send_ops_notify=send)
        stats = dict(cpu=70, mem_used=80, mem_total=100, disk_pct=43)
        services = [dict(name='healthy', replicas='2/2'), dict(name='api<app>', replicas='1/3')]
        row = dict(state='ok', sampled_at=1000, stats=stats,
                   swarm=dict(collected_at=990, snapshot=dict(services=services, local=dict(control=True))))
        scheduler.machine_pool = SimpleNamespace(read=Mock(return_value={('NA', 'pass'): row}),
                                                 fresh_seconds=25, detail_fresh_seconds=180)
        machine = dict(id='NA:pass', role='pass', deploy_role='manager', private_ip='10.0.0.5')
        cfg = {'regions': {'NA': {'name': '北美', 'machines': [machine]}}}
        rule = dict(id='cpu', type='resource', name='CPU', metric='cpu', threshold=60, duration_sec=0,
                    recovery_sec=0, channels=['email', 'dingtalk'], channel_account_ids={'email': 'smtp', 'dingtalk': 'dd'})
        mon = dict(node_alerts=dict(rules=[rule]), _node_history_revision=1,
                   notify=dict(accounts=[dict(id='smtp', type='email'), dict(id='dd', type='dingtalk')]))
        for cpu, mark in [(70, '🔴'), (21, '🟢')]:
            stats['cpu'] = cpu
            with patch('app_scheduler.time.time', return_value=1001):
                scheduler._run_node_alerts('alice', cfg, mon)
            targets = [call.args[0]['targets'][0] for call in send.call_args_list]
            mail = next(item for item in targets if item.get('body_html'))
            ding = next(item for item in targets if not item.get('body_html'))
            self.assertEqual(mail['title'], '🟢【告警恢复】北美 - pass CPU已恢复' if cpu == 21 else
                             '🔴【一般告警】北美 - pass CPU达到 60%')
            self.assertIn('【已恢复】北美 - pass CPU：21%' if cpu == 21 else '【一般】北美 - pass · CPU:70%', mail['body_html'])
            html = mail['body_html']
            self.assertIn('Swarm 服务 · 2 项', html)
            self.assertLess(html.index('api&lt;app&gt;'), html.index('healthy'))
            self.assertIn('副本不足', html)
            self.assertIn('节点：pass · 10.0.0.5', ding['body'])
            self.assertIn(f'快照：CPU {cpu}% | 内存 80% | 磁盘 43%', ding['body'])
            self.assertIn('#### **CPU使用率已恢复至 21%**' if cpu == 21 else '#### **CPU使用率达到 70%**', ding['body'])
            self.assertIn('阈值：60.0%', ding['body'])
            if cpu != 21:
                self.assertIn('已触发', ding['body'])
            if cpu == 21:
                self.assertEqual(ding['title'], '🟢 告警恢复 · 北美 / pass CPU已恢复')
            else:
                self.assertEqual(ding['title'], '🟡 一般告警 · 北美 / pass CPU告警')
            send.reset_mock()

    def test_email_inlines_the_chart_without_rendering_its_markdown_caption(self):
        message = r'告警详情 ![中国 \[资源\] 快照](https://example.invalid/chart.png?x=1&sig=2)'
        html = _email_snapshot_images(message)
        self.assertEqual(html.count('<img '), 1)
        self.assertIn('alt=""', html)
        self.assertIn('x=1&amp;sig=2', html)
        self.assertNotIn('告警详情', html)
        self.assertNotIn('快照', html)
        long_url = 'https://minio.example/ssl.png?sig=' + ('a' * 3000)
        long_html = _email_snapshot_images(f'![SSL 证书到期明细]({long_url})')
        self.assertIn('sig=' + 'a' * 3000, long_html)
        self.assertEqual(long_html.count('<img '), 1)

    def test_resource_alert_with_sample_time_dispatches_and_keeps_metrics(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        persist = Mock()
        send = Mock(return_value={'ok': True})
        scheduler.api = SimpleNamespace(get_sessions=Mock(return_value=[]),
                                        append_ops_alert_record=persist,
                                        send_ops_notify=send, _L=Mock())
        stats = {'cpu': 12.5, 'mem_used': 72, 'mem_total': 100, 'disk_pct': 43, 'hostname': 'worker'}
        scheduler.machine_pool = SimpleNamespace(
            read=Mock(return_value={('CN', 'worker'): {'state': 'ok', 'sampled_at': 1000, 'stats': stats}}),
            fresh_seconds=25, detail_fresh_seconds=180)
        cfg = {'regions': {'CN': {'machines': [{'id': 'CN:worker', 'role': 'worker'}]}}}
        rule = {'id': 'memory', 'name': '内存', 'metric': 'mem', 'threshold': 60, 'duration_sec': 30,
                'channels': ['email'], 'channel_account_ids': {'email': 'smtp'},
                'notify_ways': [{'account_id': 'smtp'}]}
        mon = {'node_alerts': {'rules': [rule]},
               'alerts_enabled': False, '_node_history_revision': 1,
               'notify': {'accounts': [{'id': 'smtp', 'type': 'email'}]}}
        first = '2026-12-09 00:10:00'
        second = '2026-12-09 00:11:00'
        with patch('app_scheduler.time.time', return_value=1001), patch('app_scheduler._now_str', return_value=first):
            waiting = scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(waiting['alerts'], 0)
        scheduler.machine_pool.read.return_value[('CN', 'worker')]['sampled_at'] = 1030
        with patch('app_scheduler.time.time', return_value=1031), patch('app_scheduler._now_str', return_value=second):
            triggered = scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(triggered['alerts'], 1)
        send.assert_called_once()
        persist.assert_called_once()
        record = persist.call_args.args[0]
        self.assertEqual(record['at'], second)
        self.assertTrue(record['deliveries'][0]['ok'])
        self.assertEqual(persist.call_args.kwargs['snapshot']()['nodes'][0]['sampled_at'], 1030)
        machines = {'CN:worker': {'region': 'CN', 'role': 'worker', 'label': 'worker'}}
        alert, = dashboard_alert_summary([triggered], machines, {'memory': rule})['alerts']
        self.assertEqual(alert['at'], second)
        self.assertEqual(alert['machines'][0]['stats'], {key: value for key, value in stats.items() if key != 'hostname'})
        self.assertEqual(history.summary(record)['machines'][0]['stats'], alert['machines'][0]['stats'])
        self.assertEqual(dashboard_alert_summary([triggered], {}, {'memory': rule})['alerts'], [])
        personal = scheduler._dispatch_account('alice', mon, {'type': 'email'}, '', '', {}, {'kind': 'ssl'})
        self.assertFalse(personal['ok'])
        send.assert_called_once()
        third = '2026-12-09 00:41:00'
        pool = scheduler.machine_pool.read.return_value[('CN', 'worker')]
        pool['sampled_at'] = 1190
        with patch('app_scheduler.time.time', return_value=1200), patch('app_scheduler._now_str', return_value=second):
            cooled = scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(cooled['alerts'], 1)
        self.assertEqual(persist.call_count, 1)
        pool['sampled_at'] = 2820
        with patch('app_scheduler.time.time', return_value=2832), patch('app_scheduler._now_str', return_value=third):
            again = scheduler._run_node_alerts('alice', cfg, mon)
        self.assertEqual(again['alerts'], 1)
        self.assertEqual(persist.call_count, 2)
        first_id, second_id = (call.args[0]['id'] for call in persist.call_args_list)
        self.assertNotEqual(first_id, second_id)
        self.assertEqual([call.args[0]['at'] for call in persist.call_args_list], [second, third])

    def test_heartbeat_chart_ends_at_last_good_sample_and_falls_back_per_machine(self):
        from contextlib import nullcontext
        from datetime import datetime
        scheduler = AppScheduler.__new__(AppScheduler)
        repo = Mock()
        repo.cursor.fetchone.return_value = {'id': 3}
        store = Mock()
        store._repository.return_value = nullcontext((repo, None))
        storage = Mock()
        storage.upload_bytes.side_effect = [{'ok': True, 'url': 'https://example.org/node.png'},
                                            {'ok': False, 'error': 'upload failed'}]
        scheduler.api = SimpleNamespace(_queue_store=store, _minio_mgr=storage)
        hit = {'kind': 'heartbeat', '_snapshot_nodes': [
            {'region': 'CN', 'role': role, 'last_known': True, 'sampled_at': 1700000000,
             'stats': dict(cpu=70, mem_used=8, mem_total=10, disk_pct='42%')}
            for role in ['worker1', 'worker2']]}
        template = dict(type='resource_image', image_bucket='reports', image_minio_code='test',
                        history_window='15m', elements=['current_cpu'])
        with patch('backend.http_api.ResourceAPI.machine_series', return_value={'items': []}) as series:
            body = scheduler._node_snapshot_image_markdown(hit, template)
            self.assertEqual(body, scheduler._node_snapshot_image_markdown(hit, template))
        self.assertEqual(series.call_count, 2)
        self.assertEqual(series.call_args.args[2], 'custom')
        self.assertEqual(datetime.fromisoformat(series.call_args.kwargs['end']).timestamp(), 1700000000)
        self.assertEqual(datetime.fromisoformat(series.call_args.kwargs['start']).timestamp(), 1699999100)
        self.assertEqual(body.count('![监控详情]'), 1)
        self.assertEqual(body.count('内存：80% | CPU：70% | 磁盘：42%'), 1)
        self.assertIn('worker2', body)

    def test_heartbeat_uses_only_last_good_pool_sample_and_sends_recovery(self):
        scheduler = AppScheduler.__new__(AppScheduler)
        persist = Mock()
        send = Mock(return_value={'ok': True})
        remote = Mock()
        scheduler.api = SimpleNamespace(get_sessions=Mock(return_value=[]), append_ops_alert_record=persist,
                                        send_ops_notify=send, _quick_shell_on_machine=remote, _L=Mock())
        pair = ('CN', 'p2p')
        stats = {'cpu': 98, 'mem_used': 95, 'mem_total': 100, 'mem_psi_some_avg10': 26.8}
        row = {'state': 'error', 'error': 'sampler_stale', 'sampled_at': 1000, 'stats': stats,
               'resources_at': 994, 'resources': {'procs': [{'pid': 51, 'name': 'java', 'rss_kb': 100}]}}
        scheduler.machine_pool = SimpleNamespace(read=Mock(return_value={pair: row}),
                                                 managed_pairs=Mock(side_effect=set),
                                                 fresh_seconds=25, detail_fresh_seconds=60)
        cfg = {'regions': {'CN': {'machines': [{'id': 'CN:p2p', 'role': 'p2p'}]}}}
        rule = {'id': 'heartbeat', 'type': 'heartbeat', 'name': '心跳中断', 'duration_sec': 120,
                'channels': ['email'], 'channel_account_ids': {'email': 'smtp'}}
        mon = {'node_alerts': {'rules': [rule]}, '_node_history_revision': 1,
               'notify': {'accounts': [{'id': 'smtp', 'type': 'email'}]}}
        with patch('app_scheduler.time.time', return_value=1119):
            self.assertEqual(scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        import threading
        scheduler._bas_worker_lock = threading.Lock()
        scheduler._bas_job_keys = {'alice:CN:p2p'}
        scheduler._bas_last = {}
        with patch('app_scheduler.time.time', return_value=1120):
            self.assertEqual(scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 0)
        with patch('app_scheduler.time.time', return_value=1240):
            self.assertEqual(scheduler._run_node_alerts('alice', cfg, mon)['alerts'], 1)
        send.assert_called_once()
        archive = persist.call_args.kwargs['snapshot']()
        node, = archive['nodes']
        self.assertTrue(node['last_known'])
        self.assertEqual(node['sampled_at'], 1000)
        self.assertEqual(node['stats'], stats)
        self.assertEqual(node['procs'][0]['pid'], 51)
        scheduler._bas_job_keys.clear()
        scheduler._bas_last['ok:alice:CN:p2p'] = 1241
        with patch('app_scheduler.time.time', return_value=1241):
            scheduler._run_node_alerts('alice', cfg, mon)
        send.assert_called_once()
        row.update(state='ok', error=None, sampled_at=1250, stats={'cpu': 12, 'mem_used': 50, 'mem_total': 100})
        with patch('app_scheduler.time.time', return_value=1251):
            self.assertEqual(scheduler._run_node_alerts('alice', cfg, mon)['recoveries'], 0)
        row.update(sampled_at=1280)
        with patch('app_scheduler.time.time', return_value=1281):
            self.assertEqual(scheduler._run_node_alerts('alice', cfg, mon)['recoveries'], 1)
        self.assertEqual(persist.call_args.args[0]['event'], '节点采集心跳已恢复')
        fired, recovered = [call.args[0]['targets'][0] for call in send.call_args_list]
        self.assertTrue(fired['title'].endswith('中国大陆 - p2p 心跳采集异常'))
        self.assertIn('中国大陆 - p2p 请检查是否宕机', fired['body_html'])
        self.assertEqual(recovered['title'], '🟢【告警恢复】中国大陆 - p2p 心跳采集已恢复')
        self.assertIn('【已恢复】中国大陆 - p2p 已恢复采集', recovered['body_html'])
        self.assertFalse(persist.call_args.kwargs['snapshot']()['nodes'][0]['last_known'])
        remote.assert_not_called()

    def test_group_and_level_keep_resolved_history_without_marking_it_active(self):
        base = {'kind': 'resource', 'metric': 'CPU', 'name': 'CPU 告警',
                'group': '中国', 'rule_id': 'cpu', 'machines': [{'role': 'worker1'}]}
        records = [
            {**base, 'id': 'c', 'ts': 4, 'alert_level': 'critical', 'status': 'recovered', 'group_id': 'cn'},
            {**base, 'id': 'b', 'ts': 3, 'alert_level': 'critical', 'status': 'alert', 'group_id': 'cn'},
            {**base, 'id': 'a', 'ts': 1, 'alert_level': 'normal', 'status': 'alert'},
        ]
        groups = history.grouped(records, 'worker1', {'中国': 'cn'}, {('cpu', 'resource', '', 'normal')})
        group, = groups
        self.assertEqual(group['count'], 3)
        self.assertEqual(group['key'], 'cn')
        self.assertTrue(group['active_known'])
        critical, normal = group['levels']
        self.assertEqual((critical['level'], critical['count'], critical['active_count']), ('critical', 2, 0))
        self.assertEqual(normal['current'][0]['id'], 'a')

    def test_snapshot_is_bounded_and_excludes_process_arguments(self):
        proc = {'pid': 10, 'cpu': 41, 'name': 'python --password fixture-secret'}
        containers = [{'Names': '你' * 600, 'Image': 'a' * 600, 'Status': 'running'}] * 80
        nodes = [{'id': str(index), 'role': 'worker', 'stats': {'cpu': 90, 'mem_total': 4096},
                  'procs': [proc], 'containers': containers} for index in range(40)]
        snapshot = history.build_snapshot({'_snapshot_nodes': nodes})
        encoded = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')).encode()
        self.assertLessEqual(len(encoded), history.SNAPSHOT_MAX_BYTES)
        self.assertEqual(len(snapshot['nodes']), 30)
        self.assertNotIn(b'fixture-secret', encoded)
        self.assertEqual(snapshot['nodes'][0]['procs'][0]['name'], 'python')

    def test_history_paginates_groups_before_expanding_matching_records(self):
        api = main.AppAPI.__new__(main.AppAPI)
        cfg = {'node_monitor': {'node_alerts': {'groups': [{'id': 'cn', 'name': '中国'}]}}}
        rows = [
            {'id': 'a', 'group': '中国', 'group_id': 'cn', 'ts': 3, 'name': 'CPU', 'at': '10:03',
             'event': 'CPU 超阈值', 'alert_level': 'critical', 'status': 'alert'},
            {'id': 'b', 'group': '欧洲', 'group_id': 'eu', 'ts': 2, 'name': 'CPU', 'at': '10:02'},
            {'id': 'c', 'group': '中国', 'ts': 1, 'name': '内存', 'at': '10:01'},
        ]
        with patch.object(main, 'ops_alert_records_load', return_value=rows):
            groups = api.list_ops_alert_records(1, 1, view={'mode': 'history_groups'}, base_cfg=cfg)
            records = api.list_ops_alert_records(1, 10, view={'mode': 'history', 'group': 'cn'}, base_cfg=cfg)
            search = api.list_ops_alert_records(1, 1, '内存', view={'mode': 'history_groups'}, base_cfg=cfg)
        self.assertEqual((groups['total'], groups['pages']), (2, 2))
        self.assertEqual(groups['items'], [{'key': 'cn', 'name': '中国', 'count': 2, 'latest_at': '10:03',
                                            'latest_level': 'critical', 'latest_status': 'alert', 'latest_event': 'CPU 超阈值'}])
        self.assertEqual([row['id'] for row in records['items']], ['a', 'c'])
        self.assertEqual(search['items'][0]['count'], 1)

    def test_snapshot_sections_are_independent_and_resolve_container_ids(self):
        container_id = 'a' * 64
        proc = {'pid': 12, 'name': 'java', 'workload': 'service.jar',
                'container_id': container_id, 'cpu': 71, 'mem': 19, 'rss_kb': 4096}
        container = {'ID': container_id[:12], 'Names': 'cloud-app'}
        hit = {'_snapshot_nodes': [{'id': 'node', 'procs': [proc], 'containers': [container],
                                    'stats': {'cpu': 90}, 'disk': {'mounts': [{'mount': '/', 'inode_pct': '80%'}]}}]}
        snapshot = history.build_snapshot(hit)
        self.assertEqual(snapshot['nodes'][0]['procs'], [{**proc, 'container_name': 'cloud-app'}])
        no_docker = history.build_snapshot({**hit, 'rule': {'snapshot_docker': False}})
        self.assertNotIn('containers', no_docker['nodes'][0])
        self.assertEqual(no_docker['nodes'][0]['procs'], [proc])
        no_top = history.build_snapshot({**hit, 'rule': {'snapshot_top': False}})
        self.assertNotIn('procs', no_top['nodes'][0])
        self.assertEqual(no_top['nodes'][0]['containers'], [container])
        self.assertEqual(no_top['nodes'][0]['stats'], {'cpu': 90})
        self.assertEqual(no_top['nodes'][0]['mounts'][0]['inode_pct'], '80%')

    def test_first_snapshot_survives_reminder_and_is_removed_with_record(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(main, 'CONF_DIR', directory),
            patch.object(main, '_mysql_state_store', return_value=None),
        ):
            event = {'id': 'test-alert', 'at': '2026-12-06 15:30:00', 'value': '90%'}
            main.ops_alert_record_append(event, 'alice', snapshot={'nodes': [{'stats': {'cpu': 90}}]})
            main.ops_alert_record_append({**event, 'at': '2026-12-06 15:33:00', 'value': '95%'}, 'alice',
                                         snapshot={'nodes': [{'stats': {'cpu': 95}}]})
            row, = main.ops_alert_records_load('alice')
            snapshot = main._ops_alert_snapshot_load(event['id'], 'alice')
            self.assertTrue(row['has_snapshot'])
            self.assertEqual(snapshot['event']['at'], event['at'])
            self.assertEqual(snapshot['nodes'][0]['stats']['cpu'], 90)
            self.assertTrue(main.ops_alert_record_delete(event['id'], 'alice')['ok'])
            self.assertIsNone(main._ops_alert_snapshot_load(event['id'], 'alice'))
            self.assertFalse(list(Path(directory).rglob('ops_alert_snapshot*.json')))

    def test_interrupted_disk_job_is_not_shown_as_pending_forever(self):
        api = main.AppAPI.__new__(main.AppAPI)
        row = {'id': 'alert-01', 'has_snapshot': True}
        node = {'region': 'CN', 'role': 'worker1', 'disk_top_pending': True, 'disk_top_pending_at': 1}
        with (
            patch.object(api, '_bastion_can_access_machine', return_value=True),
            patch.object(main, 'ops_alert_records_load', return_value=[row]),
            patch.object(main, '_ops_alert_snapshot_load', return_value={'nodes': [node]}),
        ):
            result = api.get_ops_alert_record(row['id'], 'viewer', base_cfg={})
        self.assertFalse(result['snapshot']['nodes'][0]['disk_top_pending'])
        self.assertTrue(node['disk_top_pending'])

    def test_snapshot_detail_filters_nodes_by_access(self):
        api = main.AppAPI.__new__(main.AppAPI)
        row = {'id': 'alert-01', 'has_snapshot': True}
        nodes = [{'region': 'CN', 'role': 'worker1'}, {'region': 'NA', 'role': 'manager'}]
        with (
            patch.object(api, '_bastion_can_access_machine', side_effect=lambda cfg, uid, region, role: region == 'CN'),
            patch.object(main, 'ops_alert_records_load', return_value=[row]),
            patch.object(main, '_ops_alert_snapshot_load', return_value={'nodes': nodes}),
        ):
            result = api.get_ops_alert_record(row['id'], 'viewer', base_cfg={})
        self.assertTrue(result['ok'])
        self.assertTrue(result['details_restricted'])
        self.assertEqual(result['snapshot']['nodes'], nodes[:1])


    def test_analysis_uses_recorded_settings_and_queries_only_allowed_nodes(self):
        from datetime import datetime

        api = main.AppAPI.__new__(main.AppAPI)
        row = {'id': 'alert-01', 'ts': 1796908217000, 'has_snapshot': True,
               'kind': 'heartbeat', 'analysis': {'pipelines': ['heartbeat', 'cpu'], 'minutes': 15}}
        allowed = {'id': '12', 'region': 'CN', 'role': 'worker1', 'sampled_at': 1796908000,
                   'last_known': True, 'stats': {'cpu': 84, 'cpu_iowait': 16}}
        private = {'id': '23', 'region': 'NA', 'role': 'private-node'}
        series = {'12': [{'at': 1796908020, 'cpu': 85, 'cpu_peak': 97}]}
        with (
            patch.object(api, '_bastion_can_access_machine', side_effect=lambda cfg, uid, region, role: region == 'CN'),
            patch.object(main, 'ops_alert_records_load', return_value=[row]),
            patch.object(main, '_ops_alert_snapshot_load', return_value={'nodes': [allowed, private]}),
            patch.object(main, '_mysql_state_store', return_value='store'),
            patch('database.machine_pool.read_alert_analysis_history', return_value=(series, {})) as read,
        ):
            detail = api.get_ops_alert_record(row['id'], 'viewer', base_cfg={})
            read.assert_not_called()
            self.assertEqual(detail['snapshot']['nodes'], [allowed])
            result = api.get_ops_alert_record(row['id'], 'viewer', {'mode': 'analysis'}, base_cfg={})
        read.assert_called_once_with('store', [allowed], datetime.utcfromtimestamp(row['ts'] / 1000), 15,
                                     include_logs=True, metrics=('cpu',))
        analysis = result['analysis']
        heartbeat, cpu = analysis['pipelines']
        self.assertEqual([pipeline['key'] for pipeline in (heartbeat, cpu)], ['heartbeat', 'cpu'])
        self.assertEqual(heartbeat['nodes'][0]['facts'][0]['source'], '最后有效采样')
        self.assertIn('97%', [fact['value'] for fact in cpu['nodes'][0]['facts']])
        self.assertNotIn('private-node', json.dumps(result))

    def test_analysis_defaults_and_explicit_off(self):
        self.assertEqual(analysis_config(None, {'kind': 'heartbeat'})['pipelines'][0], 'heartbeat')
        self.assertEqual(analysis_config(None, {'metric': '内存使用率'})['pipelines'][0], 'memory')
        self.assertEqual(analysis_config({'pipelines': [], 'minutes': 60}, {}), {'pipelines': [], 'minutes': 60})
        self.assertEqual(analysis_config({'pipelines': ['cpu', 'cpu', {}, 'unknown'], 'minutes': 999}, {}),
                         {'pipelines': ['cpu'], 'minutes': 30})

    def test_group_machine_filter_matches_multi_machine_records_before_pagination(self):
        api = main.AppAPI.__new__(main.AppAPI)
        target = {'region': 'CN', 'role': 'pass', 'node': 'Pass'}
        other = {'region': 'EU', 'role': 'worker', 'node': 'Worker'}
        rows = [
            {'id': 'other', 'group_id': 'cn', 'ts': 4, 'machines': [other]},
            {'id': 'multi', 'group_id': 'cn', 'ts': 3, 'machines': [other, target]},
            {'id': 'target', 'group_id': 'cn', 'ts': 2, 'machines': [target]},
            {'id': 'elsewhere', 'group_id': 'eu', 'ts': 1, 'machines': [target]},
        ]
        view = {'mode': 'history', 'group': 'cn', 'machine': '["CN","pass"]'}
        configured = {'regions': {'CN': {'machines': [{'id': '10', 'role': 'pass'}, {'id': '11', 'role': 'spare'}]}},
                      'node_monitor': {'node_alerts': {'groups': [{'id': 'cn', 'machine_ids': ['10', 'CN:spare']}]}}}
        with (
            patch.object(main, 'ops_alert_records_load', return_value=rows),
            patch.object(api, '_bastion_can_access_machine', side_effect=lambda cfg, uid, region, role: region == 'CN'),
        ):
            page = api.list_ops_alert_records(1, 1, user_id='viewer', view=view, base_cfg={})
            denied = api.list_ops_alert_records(1, 10, user_id='viewer',
                                                view={**view, 'machine': '["EU","worker"]'}, base_cfg={})
            spare = api.list_ops_alert_records(1, 10, user_id='viewer',
                                               view={**view, 'machine': '["CN","spare"]'}, base_cfg=configured)
        self.assertEqual((page['total'], page['pages']), (2, 2))
        self.assertEqual([row['id'] for row in page['items']], ['multi'])
        self.assertEqual(page['machines'], [{'key': '["CN","pass"]', 'label': 'CN / Pass · pass'}])
        self.assertEqual(denied['items'], [])
        self.assertEqual({item['key'] for item in spare['machines']}, {'["CN","pass"]', '["CN","spare"]'})
        self.assertEqual(spare['items'], [])

    def test_legacy_automatic_analysis_is_narrowed_to_the_trigger(self):
        event = {'kind': 'resource', 'metric': 'Swap 使用率'}
        legacy = {'pipelines': ['memory', 'cpu', 'service'], 'minutes': 15}
        config = analysis_config(legacy, event, archived=True)
        self.assertEqual(config['pipelines'], ['memory'])
        self.assertEqual(analysis_metrics(config, event), ('swap',))
        self.assertEqual(analysis_config({**legacy, 'mode': 'manual'}, event, archived=True)['pipelines'],
                         legacy['pipelines'])
        result = build_analysis(config, [{'id': '1', 'stats': {'swap_used': 500, 'swap_total': 1000}}], {},
                                {'1': [{'at': 60, 'swap_peak': 52}, {'at': 120, 'memory_peak': 98}]}, {},
                                history_status='available', event=event)
        self.assertEqual(len(result['machines'][0]['points']), 1)
        self.assertIn('52%', [fact['value'] for fact in result['pipelines'][0]['nodes'][0]['facts']])
        self.assertNotIn('OOM', json.dumps(result))

    def test_service_analysis_uses_only_matching_containers(self):
        event = {'kind': 'docker_service', 'service': 'api'}
        node = {'containers': [{'Name': 'other', 'Labels': 'com.docker.compose.service=api-worker', 'State': 'exited'},
                               {'Name': 'current', 'Labels': 'com.docker.compose.service=api', 'State': 'exited'}]}
        result = build_analysis(analysis_config(None, event), [node], {}, {}, {}, history_status='snapshot', event=event)
        self.assertEqual([fact['value'] for fact in result['pipelines'][0]['nodes'][0]['facts']], ['current · exited'])


if __name__ == '__main__':
    unittest.main()
