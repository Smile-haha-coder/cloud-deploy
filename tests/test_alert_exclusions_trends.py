from contextlib import nullcontext
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import Mock, patch

import main
from app_scheduler import AppScheduler
from backend.alert_mail import network_rows, trends


def test_dynamic_exclusions_are_scoped_and_accept_aliases():
    s = AppScheduler.__new__(AppScheduler)
    s.api = SimpleNamespace()
    s.machine_pool = SimpleNamespace(managed_pairs=set)
    cfg = {'regions': {'CN': {'machines': [dict(id=str(i), role=f'w{i}') for i in range(4)]}}}
    node = dict(groups=[dict(id='machine_pool'), dict(id='fixed', machine_ids=['0','1'])],
                dynamic_exclusions={'all':['CN:w0'], 'machine_pool':['1']},
                rules=[dict(id='pool', group_id='machine_pool', excluded_machine_ids=['CN:w2']),
                       dict(id='mixed', group_ids=['','fixed'], excluded_machine_ids=['1']),
                       dict(id='another', group_id='machine_pool')])
    targets = s._node_targets('admin', cfg, {'node_alerts':node})[2]
    assert targets == {'pool':{'0','3'}, 'mixed::group::all':{'2','3'},
                       'mixed::group::fixed':{'0','1'}, 'another':{'0','2','3'}}
    cfg['regions']['CN']['machines'].append(dict(id='new',role='new'))
    assert 'new' in s._node_targets('admin', cfg, {'node_alerts':node})[2]['pool']


def test_network_separates_directions_and_missing_link_speed():
    stats = {'interfaces':[dict(name='eth0',tx_rate=1250000,rx_rate=2500000,speed_mbps=100)]}
    row, = network_rows(AppScheduler, stats)
    assert row[:3] == ['网络','↑ 10.00%<br>↓ 20.00%','100 Mbps']
    up, down = row[3].split('<br>')
    assert '↑ 1.2 MB/s（10.00 Mbps）' in up and '↓ 2.4 MB/s（20.00 Mbps）' in down
    assert row[3].count('white-space:nowrap') == 2
    bare, = network_rows(AppScheduler, dict(net_tx_rate=1024, net_rx_rate=0))
    assert bare[1:3] == ['—','—']
    assert '↑ 1.0 KB/s' in bare[3] and '↓ 0.0 B/s' in bare[3]


def test_trend_is_visible_inline_from_archived_window():
    cursor = Mock()
    cursor.fetchone.return_value = {'id': 21}
    store = Mock()
    store._repository.side_effect = lambda **kw: nullcontext((SimpleNamespace(cursor=cursor),None))
    s = AppScheduler.__new__(AppScheduler)
    s.api = SimpleNamespace(_queue_store=store, _alert_site_url='https://example.invalid/')
    hit = dict(rule=dict(email_trend=True,email_trend_window='15m'),
               _snapshot_nodes=[dict(region='CN',role='worker',sampled_at=1800,last_known=True)])
    png = b'\x89PNG\r\n\x1a\nexample'
    with patch('backend.http_api.ResourceAPI.machine_series',return_value={'items':[{},{}]}) as read, \
            patch('backend.resource_image.render_machine_resource_image',return_value=png) as render:
        blocks, images = trends(s, hit)
        read.assert_called_once_with(cursor,21,'custom',start='1970-01-01T00:15:00+00:00',end='1970-01-01T00:30:00+00:00')
        assert '<details' not in blocks[0] and 'href=' not in blocks[0]
        assert 'display:none' not in blocks[0] and '展开' not in blocks[0]
        page = main._ops_notify_email_page(dict(email_layout='v8', body_html=blocks[0]), '', '')
        assert blocks[0] in page
        mail = EmailMessage()
        mail.set_content('资源告警')
        mail.add_alternative(page, subtype='html')
        related = mail.get_payload()[-1]
        main._ops_notify_attach_trends(related,images)
        from email import policy
        from email.parser import BytesParser
        parsed = BytesParser(policy=policy.default).parsebytes(mail.as_bytes())
        related = parsed.get_body(preferencelist=('related',))
        assert related.get_content_type() == 'multipart/related'
        attachment, = related.iter_attachments()
        assert attachment.get_payload(decode=True) == png
        assert attachment.get_content_disposition() == 'inline'
        assert f'src="cid:{attachment["Content-ID"][1:-1]}"' in parsed.get_body(('html',)).get_content()
        assert attachment.get_filename() == 'trend-1-CN-worker-15m.png'
        s.api._alert_site_url = ''
        offline, files = trends(s, hit)
        assert 'href=' not in offline[0] and files[0]['cid'] in offline[0]
        read.return_value={'items':[]}
        blocks, images = trends(s, hit)
        assert not images and '采样不足' in blocks[0]
        assert render.call_count == 2
