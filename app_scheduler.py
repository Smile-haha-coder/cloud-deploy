# -*- coding: utf-8 -*-
"""CloudDeploy Pro — 后端常驻定时任务（不依赖浏览器页面打开）。

覆盖:
  - 预警：余额 / SSL / 资源与服务告警（间隔 + 指定日期）
  - 堡垒机：按用户自动申请 / 续期（user prefs.bastion_keepalive）

桌面 EXE 与 Web Server 启动后都会跑同一套调度。
"""
from __future__ import annotations

import base64
import copy
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
import json
import math
import os
import re
import threading
import time
import traceback
import uuid
from urllib.parse import urlencode, urlsplit, urlunsplit
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from html import escape as escape_html
from typing import Any, NamedTuple, Optional

from app_time import (
    configure_from_cfg,
    day_key_cn,
    fmt_cn,
    get_tz_label,
    get_tz_name,
    get_tzinfo,
    now_cn_naive,
    parse_to_cn_naive,
    tz_info,
)
from backend.diagnostics import LOG, mysql_error_code
from backend.database_scripts import DAILY_CHECK_HOUR, PREF as DATABASE_CRON_PREF

# Bound diagnostic work independently of alert delivery and monitoring threads.
_DISK_DIAGNOSTIC_SLOTS = threading.BoundedSemaphore(2)
_DISK_DIAGNOSTIC_LOCK = threading.Lock()
_DISK_DIAGNOSTIC_MACHINES = set()

NODE_DING_DETAILS_TPL = '**触发节点明细**\n\n{{alert_nodes}}'

OPSMON_TPL = {
    'balance': {
        'title': '【{{level}}】{{title_context}}',
        'body': (
            '规则：{{name}}\n字段：{{field}}\n当前：{{value}}\n'
            '阈值：{{threshold}}\n公司：{{company}}\n时间：{{time}}'
        ),
    },
    'ssl': {
        'title': '【{{level}}】{{title_context}}',
        'body': (
            '(重要告警) 【重要SSL证书到期告警】\n告警时间：{{time}}\n\n{{detail}}'
        ),
    },
    'node': {
        'title': '【{{level}}】{{title_context}}',
        'body': (
            '## 🚨 {{event}}\n> {{status}} · {{time}}\n\n'
            '- **规则：** {{rule_name}}\n- **监控分组：** {{group}}\n'
            '- **触发节点：** {{node}}（{{count}} 条）\n'
            '- **指标：** {{metric}} · 当前 {{value}} · 阈值 {{threshold}}\n'
            '- **触发状态：** {{duration_status}}\n\n'
            '### 触发明细\n{{alert_items}}\n\n{{snapshot}}'
        ),
    },
}

NODE_SNAPSHOT_TEMPLATE_DEFAULTS = {
    channel: {
        style: {
            'id': f'tpl_snapshot_{channel}_{style}',
            'channel': channel,
            'name': f'{label} · {style_name}',
            'snapshot_style': style,
            'body_tpl': token,
        }
        for style, style_name in (('summary', '资源概览'), ('detailed', '资源明细'), ('diagnostic', '故障诊断'))
    }
    for channel, label, token in (
        ('inbox', '站内信', '{{snapshot_text}}'),
        ('dingtalk', '钉钉 Markdown', '{{snapshot_markdown}}'),
        ('email', '邮件 HTML', '{{snapshot_html}}'),
    )
}

OPSMON_SSL_ITEM_TPL = (
    '**{{index}}. 【{{env}}】证书：{{cert}}**\n'
    '预计 {{expire_at}} 到期 · 剩余 {{days_left}} 天\n'
    '影响范围：{{impact}}'
)
OPSMON_SSL_ITEM_TPL_LEGACY = (
    '{{index}}.【{{env}}】证书：{{cert}} 预计 {{expire_at}} 到期，剩余 {{days_left}} 天\n'
    '影响范围：{{impact}}'
)
OPSMON_SSL_BODY_LEGACY = (
    '(重要告警) 【重要SSL证书到期告警】\n告警时间：{{time}}\n'
    '--------------------------------\n{{detail}}'
)

FIELD_LAB = {
    'availableBalance': '可用余额',
    'accountBalance': '钱包余额',
    'unsettledBillAmt': '已消费',
}

NODE_FIELD_LAB = {
    'cpu': 'CPU 使用率',
    'mem': '内存使用率',
    'disk': '根目录磁盘使用率',
    'swap': 'Swap 使用率',
    'load1': '系统负载（1 分钟）',
    'heartbeat': '采集心跳',
}


ALERT_LEVEL_LABELS = {'normal': '一般告警', 'important': '重要告警', 'critical': '紧急告警'}
# Mail keys follow the three alert templates. color/bg/border stay on the resource image.
ALERT_NOTICE_STYLES = {
    'normal': {
        'color': '#A65300', 'bg': '#FBF4EC', 'border': '#F0D7C2', 'heading': '#864200',
        'mail': '#245da8', 'chip': '#e8f1ff', 'panel': '#f2f7ff', 'ink': '#245da8',
        'bar': '#4b8bd8', 'track': '#dce9fa', 'note': '#48617f',
    },
    'important': {
        'color': '#8B5600', 'bg': '#FBF6EC', 'border': '#EAD7B0', 'heading': '#6F4500',
        'mail': '#9a5709', 'chip': '#fff0d7', 'panel': '#fffaef', 'ink': '#854a08',
        'bar': '#d99025', 'track': '#f5e3bf', 'note': '#795c35',
    },
    'critical': {
        'color': '#B42D3E', 'bg': '#FDF2F4', 'border': '#F4C9CF', 'heading': '#8E2432',
        'mail': '#b4233b', 'chip': '#ffe9ed', 'panel': '#fff5f6', 'ink': '#a1253a',
        'bar': '#dc5366', 'track': '#f6dce2', 'note': '#80515b',
    },
    'recovery': {
        'color': '#2A714D', 'bg': '#F1F7F4', 'border': '#C9E2D4', 'heading': '#1E5438',
        'mail': '#2A714D', 'chip': '#e7f6ee', 'panel': '#f3faf6', 'ink': '#1E5438',
        'bar': '#3d9a6a', 'track': '#d7eee3', 'note': '#4d6b5c',
    },
}


def _alert_level_label(value) -> str:
    return ALERT_LEVEL_LABELS.get(str(value or ''), ALERT_LEVEL_LABELS['normal'])


def alert_notice_style(level, recovery: bool = False) -> dict:
    """Colors and phase label shared by email, DingTalk and the resource image."""
    key = str(level or 'normal')
    if key not in ALERT_LEVEL_LABELS:
        key = 'normal'
    style = ALERT_NOTICE_STYLES['recovery' if recovery else key]
    return {**style, 'phase': '告警恢复' if recovery else '告警触发', 'level': _alert_level_label(key)}


def _node_v8_mail(notice: dict) -> dict:
    """Alert colors from the shared mail template. Structure stays the same at every level."""
    color = str((notice or {}).get('mail') or (notice or {}).get('color') or '#245da8')
    return {
        'color': color,
        'chip': str((notice or {}).get('chip') or '#e8f1ff'),
        'panel': str((notice or {}).get('panel') or '#f2f7ff'),
        'ink': str((notice or {}).get('ink') or color),
        'bar': str((notice or {}).get('bar') or color),
        'track': str((notice or {}).get('track') or '#dce9fa'),
        'note': str((notice or {}).get('note') or '#64748b'),
    }


RESOURCE_EMAIL_ID = 'tpl_resource_node_email'
RESOURCE_DING_ID = 'tpl_resource_node_dingtalk'
SHARED_INBOX_ID = 'tpl_shared_inbox'
SERVER_IMAGE_ID = 'img_server_resource'
RETIRED_TEMPLATE_IDS = frozenset({
    'tpl_node_default',
    'tpl_shared_email', 'tpl_shared_dingtalk',
    'tpl_node_resource_email', 'tpl_node_resource_dingtalk',
    'tpl_node_swarm_email', 'tpl_node_swarm_dingtalk',
    'tpl_node_docker_email', 'tpl_node_docker_dingtalk',
    'tpl_notice_resource_email', 'tpl_notice_resource_dingtalk', 'tpl_notice_resource_inbox',
    'tpl_notice_swarm_email', 'tpl_notice_swarm_dingtalk', 'tpl_notice_swarm_inbox',
    'tpl_notice_docker_email', 'tpl_notice_docker_dingtalk', 'tpl_notice_docker_inbox',
    'tpl_alert_machine_email', 'tpl_alert_machine_dingtalk',
    'tpl_alert_group_email', 'tpl_alert_group_dingtalk',
    'tpl_resource_email', 'tpl_resource_dingtalk',
    'tpl_docker_email', 'tpl_docker_dingtalk',
    'tpl_resource_group_email', 'tpl_resource_group_dingtalk',
    'tpl_docker_node_email', 'tpl_docker_node_dingtalk',
    'tpl_docker_group_email', 'tpl_docker_group_dingtalk',
    'img_docker_swarm', 'tpl_collect_server', 'tpl_collect_docker',
})
MONITOR_INBOX_BODY = (
    '{{level}} · {{phase}}\n'
    '{{title_context}}\n'
    '分组：{{group}}\n'
    '对象：{{node}}\n'
    '事件：{{event}}\n'
    '当前：{{value}}\n'
    '阈值：{{threshold}}\n'
    '时间：{{time}}'
)
RESOURCE_INBOX_BODY = (
    '{{level}} · {{phase}}\n'
    '{{summary}}\n'
    '{{time_label}} {{time}}\n'
    '{{items_heading}} · {{count_label}} {{count}} 台\n'
    '{{alert_items}}\n'
    '告警项：{{metric}} · 当前 {{value}} · 阈值 {{threshold}} · 持续 {{duration}}\n'
    '事件：{{event}}\n'
    '资源快照\n'
    '{{snapshot_text}}\n'
    '检测指标 {{detect}}'
)


def _previous_monitor_mail(body):
    # Only upgrade the exact shipped template. Preserve user-edited copies.
    import hashlib
    return hashlib.sha256(body.encode('utf-8')).hexdigest() in {
        'e74d35754d513a03a868c801cce159482792fc0e5b7f44c01e0ff8939648bf48',
        'ab38f3298d8a094bd5f8da2ab600891ecbb2be1f968301016e52f14ea5cfa268',
        '987a87876ae53f2452dc7cb0ff25c3fc9ce21828b4e4e1a9c130d0a1e01ed735',
        '9c2aca793c55a01335e8b6261ab5ff55d25b373db561789dfc7d0059a8ee99dd',
    }


@lru_cache(maxsize=1)
def _monitor_notice_design() -> dict:
    path = Path(__file__).resolve().parent / 'frontend' / 'email_layouts.json'
    return json.loads(path.read_text(encoding='utf-8'))['monitor_alerts']


def monitor_email_html(kind: str = 'resource') -> str:
    catalog = _monitor_notice_design()
    design = catalog.get(kind) or catalog.get('resource') or next(iter(catalog.values()))
    return ''.join(design['email'])


def monitor_ding_body(kind: str = 'resource') -> str:
    catalog = _monitor_notice_design()
    design = catalog.get(kind) or catalog.get('resource') or next(iter(catalog.values()))
    variant = {'heartbeat': 'dingtalk_heartbeat', 'docker_service': 'dingtalk_service',
               'swarm_restart': 'dingtalk_service'}.get(kind, 'dingtalk')
    return '\n'.join(design.get(variant) or design['dingtalk'])


def _previous_ding_body(body):
    previous = '\n'.join(_monitor_notice_design()['resource'].get('previous_dingtalk', []))
    normalized = str(body or '').replace('持续 {{duration}}', '{{ding_duration_status}}')
    # Older saved presets have a plain footer, newer ones use italics.
    def tokens(value):
        return value.replace('*告警冷却', '告警冷却').replace('CloudDeploy*', 'CloudDeploy').split()
    return bool(previous) and tokens(normalized) == tokens(previous)


def _shared_image_layout() -> list:
    """One picture: host metrics, process top, Docker containers, and Swarm."""
    return [
        {'columns': 4, 'elements': ['current_cpu', 'current_memory', 'current_disk', 'current_load']},
        {'columns': 1, 'elements': ['current_network']},
        {'columns': 2, 'elements': ['chart_cpu', 'chart_memory']},
        {'columns': 2, 'elements': ['chart_disk', 'chart_load']},
        {'columns': 1, 'elements': ['metric_top']},
        {'columns': 1, 'elements': ['docker_containers']},
        {'columns': 1, 'elements': ['swarm_service']},
    ]


def shared_image_templates() -> list:
    """The DingTalk resource picture. It covers host, Docker, and Swarm together."""
    layout = _shared_image_layout()
    return [{
        'id': SERVER_IMAGE_ID, 'type': 'resource_image', 'image_scope': 'resource', 'name': '服务器资源',
        'enabled': True, 'image_minio_code': '', 'image_bucket': '', 'image_prefix': 'resource-snapshot',
        'image_message_tpl': '{{机器大区}} · {{机器名称}} / {{ip}}\n\n{{详细资源图片}}',
        'layout': 'custom', 'history_window': '1h',
        'elements': [key for item in layout for key in item['elements']],
        'layout_rows': layout,
    }]


def _catalog_notice(template_id: str, channel: str) -> dict:
    design = _monitor_notice_design()['resource']
    row = {
        'id': template_id, 'scope': 'node', 'channel': channel, 'alert_kind': 'resource',
        'name': design['name'] + (' · 邮件' if channel == 'email' else ' · 钉钉'),
        'description': design['description'],
        'title_tpl': '【{{level}}】{{title_context}}',
        'body_tpl': monitor_ding_body('resource') if channel == 'dingtalk' else MONITOR_INBOX_BODY,
        'include_snapshot': True, 'snapshot_style': 'detailed', 'enabled': True,
    }
    if channel == 'email':
        row.update(email_layout=design['layout'], email_icon='warning', email_body_tpl=monitor_email_html('resource'))
    else:
        row['ding_msg_type'] = 'actionCard'
        row['resource_image_template_id'] = SERVER_IMAGE_ID
    return row


def notice_templates() -> list:
    """One email, one DingTalk picture, and one inbox card for every server alert."""
    return [
        _catalog_notice(RESOURCE_EMAIL_ID, 'email'),
        _catalog_notice(RESOURCE_DING_ID, 'dingtalk'),
        {
            'id': SHARED_INBOX_ID, 'scope': 'node', 'channel': 'inbox', 'alert_kind': 'resource',
            'name': '服务器资源 · 站内信',
            'description': '与邮件同一套内容：告警项、阈值，以及系统、Docker、Swarm 快照。',
            'title_tpl': '【{{level}}】{{title_context}}', 'body_tpl': RESOURCE_INBOX_BODY,
            'include_snapshot': True, 'snapshot_style': 'detailed', 'enabled': True,
        },
    ]


def collection_snapshot_templates() -> list:
    """Snapshots are rendered by the three server-resource notice templates."""
    return []


def public_template_rows() -> list:
    """Flat shared library: one email, one DingTalk picture, one inbox, and one resource image."""
    rows = [{**row, 'library': 'notice'} for row in notice_templates()]
    rows.extend({**row, 'library': 'snapshot'} for row in collection_snapshot_templates())
    rows.extend({**row, 'library': 'image'} for row in shared_image_templates())
    return rows


def prune_public_template_rows(rows) -> list:
    """Refresh built-in monitoring templates and preserve editable library entries."""
    source = [row for row in rows or [] if isinstance(row, dict)]
    donor = next((row for row in source if str(row.get('id') or '') == 'img_docker_swarm'
                  and row.get('image_minio_code') and row.get('image_bucket')), None)
    kept = [dict(row) for row in source if row.get('id')
            and (row.get('updated_at') or row['id'] not in RETIRED_TEMPLATE_IDS)]
    present = {(str(row.get('library') or 'notice'), str(row['id'])): row for row in kept}
    for preset in public_template_rows():
        current = present.get((preset['library'], str(preset['id'])))
        if current is None:
            kept.append(dict(preset))
        elif preset['library'] == 'notice':
            # Older built-ins are safe to upgrade when they have never been edited
            # or still use the original generated content.
            email = str(current.get('email_body_tpl') or '')
            ding = str(current.get('body_tpl') or '')
            old_email = _previous_monitor_mail(email) or ('资源使用情况</div>' in email and '适用于选择全部节点' in email)
            old_email = old_email or ('资源使用情况</div>' in email and 'color:#0f172a' in email
                                      and '详细资源</div>' in email)
            old_email = old_email or (
                '{{items_heading}}' in email and 'font-size:20px;font-weight:700' in email
                and '检测指标：{{detect}}' in email and 'background:{{card_header}}' in email)
            old_email = old_email or (
                'class="cdp-alert-summary"' in email
                and 'color:{{heading_color}};font-size:16px;font-weight:600' in email
                and '{{alert_items_html}}' in email)
            old_email = old_email or (
                'class="cdp-alert-summary"' in email and '资源快照' in email and '{{alert_items_html}}' in email)
            if preset.get('channel') == 'dingtalk' and _previous_ding_body(ding):
                current['body_tpl'] = preset['body_tpl']
            old_ding = '**告警资源**\\n- 分组：{{group}}' in ding
            old_ding = old_ding or (
                '### {{level}} · {{phase}}' in ding and '资源快照' in ding and '{{snapshot_image}}' in ding)
            if not current.get('updated_at') or (preset.get('channel') == 'email' and old_email) or (
                    preset.get('channel') == 'dingtalk' and old_ding):
                for field in ('name', 'description', 'title_tpl', 'body_tpl', 'email_body_tpl', 'ding_msg_type',
                              'resource_image_template_id', 'include_snapshot', 'alert_kind'):
                    if field in preset:
                        current[field] = preset[field]
                if preset.get('email_layout') and (
                        preset.get('channel') == 'email' or current.get('email_layout') in (None, '', 'signal')):
                    current['email_layout'] = preset['email_layout']
                if not current.get('email_icon') and preset.get('email_icon'):
                    current['email_icon'] = preset['email_icon']
                current.setdefault('include_snapshot', preset.get('include_snapshot', False))
                current.setdefault('snapshot_style', preset.get('snapshot_style', 'detailed'))
    if donor:
        target = next((row for row in kept if row.get('id') == SERVER_IMAGE_ID), None)
        if target is not None and not target.get('image_minio_code'):
            target['image_minio_code'] = donor.get('image_minio_code') or ''
            target['image_bucket'] = donor.get('image_bucket') or ''
            if donor.get('image_prefix'):
                target['image_prefix'] = donor.get('image_prefix')
    return kept


def merge_notice_templates(rows) -> tuple[list, int]:
    """Append missing notice templates without changing existing rows."""
    current = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    seen = {str(row.get('id') or '') for row in current}
    added = [row for row in notice_templates() if row['id'] not in seen]
    return current + added, len(added)


def normalize_alert_site_url(value: str) -> str:
    """Normalize the web entry point used in background alert links."""
    raw = str(value or '').strip()
    if not raw or len(raw) > 2048 or re.search(r'[\s\\<>"\x00-\x1f]', raw):
        return ''
    try:
        parts = urlsplit(raw)
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
            return ''
        port = parts.port
        if port == 0:
            return ''
        return urlunsplit((parts.scheme, parts.netloc, parts.path or '/', '', ''))
    except ValueError:
        return ''


def _now_str() -> str:
    return fmt_cn()


def _safe_email_image_url(value: str) -> str:
    """Accept the longer signed object URLs used by chart images."""
    raw = str(value or '').strip()
    if not raw or len(raw) > 8192 or re.search(r'[\s\\<>"\x00-\x1f]', raw):
        return ''
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ''
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
        return ''
    try:
        if parts.port == 0:
            return ''
    except ValueError:
        return ''
    return raw


def _email_snapshot_images(markdown: str) -> str:
    """Keep the actual charts inline without their Markdown captions."""
    pattern = r'!\[(?:\\.|[^\]\\])*\]\((https?://[^)\s]+)\)'
    images = []
    for url in re.findall(pattern, markdown or ''):
        if _safe_email_image_url(url):
            images.append('<div style="margin:4px 0 8px">'
                          f'<img src="{escape_html(url)}" width="680" alt="" '
                          'style="display:block;width:100%;max-width:680px;height:auto;border:0;border-radius:12px">'
                          '</div>')
    return ''.join(images)


def _render_tpl(tpl: str, vars_map: dict, *, html: bool = False) -> str:
    from main import ops_http_expand_sys_tokens, ops_http_is_reserved_key
    values = vars_map or {}
    alert_time = parse_to_cn_naive(values.get('time'))

    def _repl(m):
        k = m.group(1)
        if k in values:
            value = '' if values[k] is None else str(values[k])
            if html and k in ('snapshot', 'snapshot_html', 'snapshot_image', 'detail_html', 'alert_items_html', 'action_buttons_html', 'snapshot_nodes', 'snapshot_swarm', 'headline'):
                return value
            return escape_html(value) if html else value
        return m.group(0) if ops_http_is_reserved_key(k) or k.upper() == 'ISO' else ''

    text = re.sub(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}', _repl, str(tpl or ''))
    return ops_http_expand_sys_tokens(text, now=alert_time or now_cn_naive())


def _render_email_body(mail, scope, body_tpl, vars_map, title, body, ssl_items):
    html_tpl = str(mail.get('email_body_tpl') or '').strip()
    item_tpls = mail.get('item_tpls') if isinstance(mail.get('item_tpls'), dict) else {}
    item_tpl = str(item_tpls.get('email') or mail.get('email_item_tpl') or '').strip()
    # SSL rows are injected as raw HTML. A node template's snapshot_image is
    # already HTML in vars_map and must be rendered, not replaced by those rows.
    rich_token = (r'\{\{\s*(?:detail_html|snapshot_image)\s*\}\}' if scope == 'ssl'
                  else r'\{\{\s*detail_html\s*\}\}')
    wants_details = bool(re.search(r'\{\{\s*(?:detail|list|detail_html|snapshot_image)\s*\}\}', str(body_tpl or '')) or
                         re.search(rich_token, html_tpl))
    if scope == 'ssl' and wants_details and vars_map.get('detail_html'):
        details = str(vars_map.get('detail_html') or '')
    elif scope == 'ssl' and ssl_items and wants_details:
        if not item_tpl:
            from main import _ops_notify_email_design
            try:
                item_tpl = _ops_notify_email_design()['ssl_item']
            except (OSError, ValueError):
                pass
        details = ''.join(_render_tpl(item_tpl, item, html=True) for item in ssl_items)
    else:
        details = ''
    if html_tpl:
        values = {**vars_map, 'title': title, 'body': body}
        return details.join(_render_tpl(part, values, html=True) for part in re.split(rich_token, html_tpl))
    if not details:
        return ''
    # SSL mail without its own HTML body is the certificate cards. The plain
    # alternative keeps the text introduction and the same certificate lines.
    if scope == 'ssl':
        return details
    # A text body can keep its introductory text while showing the formatted rows.
    parts = re.split(r'\{\{\s*(?:detail|list|detail_html|snapshot_image)\s*\}\}', body_tpl)
    text = [_render_tpl(part, vars_map, html=True).replace('\r\n', '\n').replace('\r', '\n').replace('\n', '<br>')
            for part in parts]
    return details.join(text) if len(parts) > 1 else text[0] + ('<br><br>' if text[0] else '') + details


def _fmt_money(n, cur='CNY') -> str:
    try:
        v = float(n)
    except (TypeError, ValueError):
        return '—'
    cur = (cur or 'CNY').upper()
    if cur == 'CNY':
        return f'¥{v:,.2f} 元'
    return f'{v:,.2f} {cur}'


def _parse_hm(s: str) -> int:
    parts = str(s or '0:0').split(':')
    try:
        h = int(parts[0] or 0)
    except ValueError:
        h = 0
    try:
        m = int(parts[1] or 0) if len(parts) > 1 else 0
    except ValueError:
        m = 0
    return h * 60 + m


def _parse_expire(val) -> Optional[datetime]:
    return parse_to_cn_naive(val)


class _ResourceNotice(NamedTuple):
    account: dict
    title: str
    body: str
    options: dict
    mail: dict
    hit: dict
    receipts: list

    @property
    def severity(self):
        level = (self.hit.get('rule') or {}).get('alert_level') or self.hit.get('alert_tier')
        return level if level in ALERT_LEVEL_LABELS else 'normal'


class AppScheduler:
    """Daemon thread: tick every ``interval_sec`` seconds."""

    def __init__(self, api, interval_sec: float = 15.0, *, initialize_workers: bool = True):
        self.api = api
        self.interval_sec = max(5.0, float(interval_sec or 15))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._running_tick = False
        self._bas_last: dict[str, float] = {}
        self._bas_in_win: dict[str, bool] = {}
        self._bas_day_ensured = ''
        self._bas_jobs: list[dict] = []
        self._bas_job_keys: set[str] = set()
        self._bas_worker: Optional[threading.Thread] = None
        self._bas_worker_lock = threading.Lock()
        self._bas_last_by_user: dict[str, dict] = {}
        self._bas_last_run: dict[str, Any] = {}
        self._last_tick_at = 0.0
        self._last_summary: dict[str, Any] = {}
        self._started_at = 0.0
        self._jobs: dict[str, dict] = {}
        self._job_threads: dict[str, threading.Thread] = {}
        self._history: list[dict] = []
        self.task_queue = None
        self._database_cron_days = {}
        self._next_bastion_prune = 0.0
        self.machine_pool = None
        store = getattr(api, '_queue_store', None)
        if store is not None and initialize_workers:
            from database.task_queue import TaskQueue
            from machine_pool import MachinePool
            from main import CONF_DIR
            self.task_queue = TaskQueue(store, self._run_persisted_task)
            self.machine_pool = MachinePool(api, store, CONF_DIR, self._node_metric_value)
            from backend.alert_samples import SampleWindow
            self.machine_pool.alert_window = SampleWindow(self.task_queue.signal_samples, self._node_metric_value,
                                                          self._node_rule_hit)
            api._machine_pool = self.machine_pool

    # ── lifecycle ─────────────────────────────────────────────────────────

    def start(self) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return {'ok': True, 'already': True, 'running': True}
            self._stop.clear()
            if self.task_queue:
                self.task_queue.start()
            if self.machine_pool:
                self.machine_pool.start()
            self._started_at = time.time()
            self._thread = threading.Thread(
                target=self._loop, name='cdp-app-scheduler', daemon=True
            )
            self._thread.start()
            return {'ok': True, 'running': True, 'interval_sec': self.interval_sec}

    def stop(self) -> dict:
        self._stop.set()
        if self.machine_pool:
            self.machine_pool.stop()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        if self.task_queue:
            self.task_queue.stop()
        return {'ok': True, 'running': False}

    def status(self, user_id: str = '') -> dict:
        alive = bool(self._thread and self._thread.is_alive())
        now = now_cn_naive()
        info = tz_info()
        with self._lock:
            jobs = {k: dict(v) for k, v in self._jobs.items()
                    if ':' not in k or k == f'opsmon:{user_id}'}
            history = [dict(v) for v in self._history
                       if not v.get('user_id') or v.get('user_id') == user_id]
        with self._bas_worker_lock:
            if user_id:
                pending = sum(key.startswith(f'{user_id}:') for key in self._bas_job_keys)
                bastion_last = dict(self._bas_last_by_user.get(user_id, {}))
            else:
                pending = len(self._bas_job_keys)
                bastion_last = dict(self._bas_last_run or {})
        return {
            'ok': True,
            'running': alive,
            'interval_sec': self.interval_sec,
            'started_at': self._started_at,
            'last_tick_at': self._last_tick_at,
            'last_summary': dict(self._last_summary or {}),
            'busy': self._running_tick,
            'timezone': info.get('timezone') or get_tz_name(),
            'timezone_label': info.get('display') or '',
            'gmt': info.get('gmt') or get_tz_label(),
            'now_cn': info.get('now') or fmt_cn(),
            'now_hm': f'{now.hour:02d}:{now.minute:02d}',
            'bastion_worker': bool(self._bas_worker and self._bas_worker.is_alive()),
            'bastion_pending': pending,
            'bastion_last': bastion_last,
            'jobs': jobs,
            'history': history[:40],
            'executor': 'backend',
            'capabilities': ['balance', 'ssl', 'node', 'bastion', 'config_backup'],
        }

    def kick(self) -> dict:
        """配置变更后立刻跑一轮：opsmon 仍按 due，堡垒机强制检查一次。"""
        return self.tick(force=False, force_bastion=True)

    def _launch(self, key: str, callback, user_id: str = '') -> bool:
        with self._lock:
            current = self._job_threads.get(key)
            if current and current.is_alive():
                return False
            def run():
                started = time.time()
                with self._lock:
                    self._jobs[key] = {**self._jobs.get(key, {}), 'running': True, 'started_at': started, 'user_id': user_id}
                try:
                    result = callback()
                    if result is None or (isinstance(result, dict) and result.get('skipped')):
                        return
                    record = {'job': key, 'user_id': user_id, 'at': _now_str(),
                              'duration_sec': round(time.time() - started, 2), 'result': result}
                    if isinstance(result, dict):
                        record['ok'] = result.get('ok', True) is not False
                        if key.startswith('opsmon:'):
                            record['ok'] = all(r.get('ok', True) for r in (
                                result.get('balance'), result.get('ssl'), result.get('node'),
                            ) if isinstance(r, dict))
                    with self._lock:
                        self._history.insert(0, record)
                        del self._history[80:]
                        self._jobs[key]['last_run'] = record
                except Exception as exc:
                    with self._lock:
                        record = {'job': key, 'user_id': user_id, 'at': _now_str(), 'ok': False, 'error': str(exc)}
                        self._history.insert(0, record)
                        del self._history[80:]
                        self._jobs[key]['last_run'] = record
                    traceback.print_exc()
                finally:
                    with self._lock:
                        self._jobs[key]['running'] = False
                        self._jobs[key]['finished_at'] = time.time()
            thread = threading.Thread(target=run, name=f'cdp-job-{key}', daemon=True)
            self._job_threads[key] = thread
            thread.start()
            return True

    def run_job(self, kind: str, user_id: str = '') -> dict:
        if self.task_queue:
            cfg = self.api._cfg_mgr.load() or {}
            admin = self.api._bastion_user_is_admin(cfg, user_id)
            if kind in ('node', 'config_backup') and not admin:
                return {'ok': False, 'error': '仅管理员可运行此公共任务'}
            if kind == 'bastion':
                prefs = self.api._cfg_mgr.load_user_prefs(str(user_id or '')) if user_id else {}
                if not user_id or not (prefs.get('bastion_keepalive') or {}).get('enabled'):
                    return {'ok': False, 'error': '请先为当前用户启用堡垒机自动续期'}
            if kind in ('balance', 'ssl') and 'read' not in self.api._bastion_user_menu_actions(cfg, user_id, 'opsmon'):
                return {'ok': False, 'error': '没有预警权限'}
            if kind not in ('balance', 'ssl', 'node', 'bastion', 'config_backup'):
                return {'ok': False, 'error': '不支持的任务类型'}
            self.task_queue.sync_managed(self._managed_definitions(cfg))
            shared = kind in ('balance', 'ssl') and callable(getattr(
                getattr(self.api, '_queue_store', None), 'load_shared_alert_settings', None))
            runner = self.api._public_alert_runner(cfg) if shared else user_id
            key = kind if kind in ('node', 'config_backup') else f'{kind}:{runner}'
            try:
                return self.task_queue.enqueue(key, user_id, admin or shared, managed_key=True)
            except LookupError:
                return {'ok': False, 'error': '当前任务尚未配置'}
        if kind in ('balance', 'ssl', 'node'):
            if kind == 'node':
                cfg = self.api._cfg_mgr.load() or {}
                shared = cfg.get('node_monitor')
                if isinstance(shared, dict):
                    allowed = getattr(self.api, '_bastion_user_is_admin', None)
                    if not callable(allowed) or not allowed(cfg, user_id):
                        return {'ok': False, 'error': '仅管理员可手动触发公共监控'}
                    user_id = str(shared.get('runner_user_id') or '')
            users = self._iter_user_ids()
            if user_id not in users:
                return {'ok': False, 'error': '当前用户不存在或已停用'}
            queued = self._launch(f'opsmon:{user_id}', lambda: self._tick_opsmon(user_id, force=True, scope=kind), user_id)
        elif kind == 'bastion':
            uid = str(user_id or '').strip()
            prefs = self.api._cfg_mgr.load_user_prefs(uid) if uid else {}
            if not uid or not (prefs.get('bastion_keepalive') or {}).get('enabled'):
                return {'ok': False, 'error': '请先为当前用户启用堡垒机自动续期'}
            queued = self._launch(f'bastion:{uid}', lambda: self._tick_bastion(force=True, user_id=uid), uid)
        elif kind == 'config_backup':
            queued = self._launch('config_backup', lambda: self._tick_config_backup(force=True))
        else:
            return {'ok': False, 'error': '不支持的任务类型'}
        return {'ok': True, 'queued': queued, 'already_running': not queued}

    def kick_bastion(self, force: bool = True, user_id: str = '') -> dict:
        """仅跑堡垒机自动续期检查（可从 API 单独触发）。"""
        try:
            cfg0 = self.api._cfg_mgr.load() or {}
            configure_from_cfg(cfg0)
        except Exception:
            pass
        try:
            br = self._tick_bastion(force=bool(force), user_id=str(user_id or '').strip())
            return {'ok': True, 'bastion': br or {}}
        except Exception as e:
            traceback.print_exc()
            return {'ok': False, 'error': str(e)}

    def _loop(self):
        # 启动稍延后，等配置初始化
        self._stop.wait(2.0)
        while not self._stop.is_set():
            try:
                self._prune_bastion_history()
                try:
                    from backend.incident_logs import purge
                    purge()
                except Exception:
                    # Housekeeping must never block scheduling or notification delivery.
                    if time.monotonic() >= getattr(self, '_incident_warning_after', 0):
                        LOG.exception('Incident archive cleanup unavailable')
                        self._incident_warning_after = time.monotonic() + 300
                self.tick()
            except Exception as exc:
                code = mysql_error_code(exc)
                if code in (1205, 2006, 2013, 2055):
                    LOG.warning('scheduler.mysql_retry error_code=%s', code)
                    self._stop.wait(min(max(float(self.interval_sec), 3.0), 10.0))
                else:
                    traceback.print_exc()
            self._stop.wait(self.interval_sec)

    def _prune_bastion_history(self):
        now = time.monotonic()
        if now < self._next_bastion_prune:
            return
        self._next_bastion_prune = now + 60
        try:
            store = getattr(self.api, '_queue_store', None)
            if store is not None:
                store.prune_bastion_history()
                return
            from bastion_sessions import session_is_expired
            cfg = self.api._cfg_mgr.load() or {}
            for user in cfg.get('users') or []:
                uid = str(user.get('id') or '').strip()
                if uid:
                    self.api._sess_cache.purge(cfg, uid, session_is_expired)
                    self.api._bastion_history.purge_old_local(cfg, uid)
        except Exception as exc:
            LOG.warning('bastion.history_prune_failed error_type=%s', type(exc).__name__)

    # ── tick ──────────────────────────────────────────────────────────────

    def tick(self, force: bool = False, force_bastion: bool = False) -> dict:
        # 每轮同步配置时区，保存后无需重启即可生效
        cfg0 = {}
        try:
            cfg0 = self.api._cfg_mgr.load() or {}
            configure_from_cfg(cfg0)
        except Exception:
            pass
        with self._lock:
            if self._running_tick:
                return {'ok': True, 'skipped': True, 'reason': 'busy'}
            self._running_tick = True
        summary = {
            'at': _now_str(),
            'tz': get_tz_label(),
            'timezone': get_tz_name(),
            'opsmon': [],
            'bastion': [],
            'config_backup': None,
            'errors': [],
        }
        try:
            if self.task_queue:
                definitions = self._managed_definitions(cfg0)
                enabled_kinds = {value.strip() for value in os.environ.get('CDP_BACKGROUND_JOBS', '').split(',')
                                 if value.strip()}
                if enabled_kinds:
                    definitions = {key: item for key, item in definitions.items()
                                   if item['task_type'] in enabled_kinds}
                self.task_queue.sync_managed(definitions)
                window = getattr(getattr(self, 'machine_pool', None), 'alert_window', None)
                if window is not None:
                    self._watch_resources(window, cfg0, definitions.get('node') or {})
                self._last_tick_at = time.time()
                self._last_summary = summary
                return {'ok': True, **summary}
            for uid in self._iter_user_ids():
                if self._launch(f'opsmon:{uid}', lambda uid=uid: self._tick_opsmon(uid, force=force), uid):
                    summary['opsmon'].append({'user_id': uid, 'dispatched': True})
            for uid in self._iter_user_ids():
                if self._launch(f'bastion:{uid}', lambda uid=uid: self._tick_bastion(
                        force=force or force_bastion, user_id=uid), uid):
                    summary['bastion'].append({'user_id': uid, 'dispatched': True})
            now = now_cn_naive()
            if now.hour >= DAILY_CHECK_HOUR:
                for uid in self._iter_user_ids():
                    if (uid and self._database_cron_days.get(uid) != now.date()
                            and 'read' in self.api._bastion_user_menu_actions(cfg0, uid, 'scripts')):
                        self._launch(f'database_cron:{uid}', lambda uid=uid: self._check_database_cron(cfg0, uid, now), uid)
            summary['config_backup'] = {'dispatched': self._launch('config_backup', lambda: self._tick_config_backup(force=force))}
            self._last_tick_at = time.time()
            self._last_summary = summary
            return {'ok': True, **summary}
        finally:
            with self._lock:
                self._running_tick = False

    def _managed_definitions(self, cfg):
        from database.operations import utc_now
        definitions = {}
        now = now_cn_naive()
        public = cfg.get('global') or {}

        def record(key, kind, label, uid, auto, enabled=True):
            auto = dict(auto or {})
            schedule = auto.get('schedule') or {}
            mode = schedule.get('kind') or 'daily' if auto.get('mode') == 'schedule' else 'interval'
            mode = mode if mode in ('interval', 'daily', 'weekly', 'monthly') else 'daily'
            definitions[key] = {'task_type': kind, 'task_name': label, 'user_id': uid, 'enabled': enabled and bool(auto.get('enabled')),
                                'schedule_type': mode, 'interval_seconds': int(auto.get('interval_min') or 1) * 60,
                                'timezone_name': get_tz_name(), 'schedule_hour': schedule.get('hour', 13),
                                'schedule_minute': schedule.get('minute', 0), 'schedule_day': schedule.get('day', 1),
                                'schedule_weekday': schedule.get('weekday', 3),
                                'next_run_at': utc_now() if self._auto_due(auto, now) else None}

        shared_loader = getattr(getattr(self.api, '_queue_store', None), 'load_shared_alert_settings', None)
        cases = (('balance', 'oracle_balance', '费用余额检查'), ('ssl', 'ssl', 'SSL 到期检查'))
        if callable(shared_loader):
            uid = self.api._public_alert_runner(cfg)
            if uid:
                mon = shared_loader(include_templates=False)
                for kind, key, label in cases:
                    settings = mon.get(key) or {}
                    record(f'{kind}:{uid}', kind, label, uid, settings.get('auto'),
                           settings.get('enabled') is not False and mon.get('alerts_enabled') is not False)
        else:
            for user in cfg.get('users') or []:
                uid = str(user.get('id') or '')
                if not uid or user.get('enabled') is False or 'read' not in self.api._bastion_user_menu_actions(cfg, uid, 'opsmon'):
                    continue
                prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
                mon = prefs.get('ops_monitor') or {}
                for kind, key, label in cases:
                    settings = mon.get(key) or {}
                    if settings:
                        record(f'{kind}:{uid}', kind, label, uid, settings.get('auto'),
                               settings.get('enabled') is not False and mon.get('alerts_enabled') is not False)
        shared = cfg.get('node_monitor') or {}
        node = shared.get('node_alerts') or {}
        runner = str(shared.get('runner_user_id') or '')
        if runner and node:
            record('node', 'node', '节点告警检查', runner, node.get('auto'),
                   node.get('enabled') is not False and 'read' in self.api._bastion_user_menu_actions(cfg, runner, 'monitoralerts'))
        for user in cfg.get('users') or []:
            uid = str(user.get('id') or '').strip()
            if not uid or user.get('enabled') is False:
                continue
            prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
            legacy = (cfg.get('global') or {}).get('bastion_keepalive') or {}
            ka = prefs.get('bastion_keepalive') or (
                legacy if str(legacy.get('owner_user_id') or '') == uid else {}
            )
            record(f'bastion:{uid}', 'bastion', '堡垒机保活检查', uid,
                   {'enabled': bool(ka.get('enabled')), 'interval_min': 1})
            if 'read' in self.api._bastion_user_menu_actions(cfg, uid, 'scripts') and any(
                    job.get('enabled') for job in (prefs.get(DATABASE_CRON_PREF) or {}).values()):
                record(f'database_cron:{uid}', 'database_cron', '数据库定时脚本巡检', uid,
                       {'enabled': True, 'mode': 'schedule',
                        'schedule': {'kind': 'daily', 'hour': DAILY_CHECK_HOUR, 'minute': 0}})
        record('config_backup', 'config_backup', '配置备份', '', public.get('config_backup'))
        return definitions

    def _run_persisted_task(self, kind, uid):
        cfg = self.api._cfg_mgr.load() or {}
        if kind == 'bastion':
            return self._tick_bastion(wait_for_results=True, user_id=str(uid or ''))
        if kind == 'config_backup':
            return self._tick_config_backup(force=True)
        if kind == 'database_cron':
            return self._check_database_cron(cfg, str(uid or ''), now_cn_naive())
        if kind == 'node':
            uid = str((cfg.get('node_monitor') or {}).get('runner_user_id') or '')
        elif kind in ('balance', 'ssl') and callable(getattr(
                getattr(self.api, '_queue_store', None), 'load_shared_alert_settings', None)):
            if uid != self.api._public_alert_runner(cfg):
                return {'ok': True, 'skipped': True}
        if not uid or 'read' not in self.api._bastion_user_menu_actions(cfg, uid, 'monitoralerts' if kind == 'node' else 'opsmon'):
            return {'ok': False}
        result = self._tick_opsmon(uid, force=True, scope=kind, queued=True)
        if result and isinstance(result.get(kind), dict):
            result['ok'] = result[kind].get('ok') is not False
        return result

    def _check_database_cron(self, cfg, uid, now):
        result = self.api._database_scripts.check_daily(cfg, uid, now)
        if result.get('ok'):
            self._database_cron_days[uid] = now.date()
        return result

    def _iter_user_ids(self) -> list[str]:
        ids: list[str] = []
        seen = set()
        try:
            cfg = self.api._cfg_mgr.load() or {}
        except Exception:
            cfg = {}
        for u in (cfg.get('users') or []):
            if not isinstance(u, dict):
                continue
            if u.get('enabled') is False:
                continue
            uid = str(u.get('id') or '').strip()
            if uid and uid not in seen:
                seen.add(uid)
                ids.append(uid)
        # A deleted or disabled account must never keep sending scheduled alerts.
        if not (cfg.get('users') or []):
            ids.append('')
        return ids

    # ── opsmon ────────────────────────────────────────────────────────────

    def _tick_opsmon(self, user_id: str, force: bool = False, scope: str = '', queued: bool = False) -> Optional[dict]:
        uid = (user_id or '').strip()
        pool = getattr(self, 'machine_pool', None)
        stored = (self.api._cfg_mgr.load(with_monitor_history=False) if pool and scope == 'node'
                  else self.api._cfg_mgr.load()) or {}
        shared = stored.get('node_monitor')
        is_runner = isinstance(shared, dict) and bool(uid) and shared.get('runner_user_id') == uid
        # 有用户时：仅当该用户 prefs 里有 ops_monitor 才跑，避免拿全局模板误扫所有人
        if uid:
            try:
                prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
            except Exception:
                prefs = {}
            if ('ops_monitor' not in prefs and not is_runner and
                    not callable(getattr(getattr(self.api, '_queue_store', None), 'load_shared_alert_settings', None))):
                return None
        cfg = self.api._config_for_user(stored, user_id) if pool else self.api.get_config(user_id)
        mon = copy.deepcopy(cfg.get('ops_monitor')) if isinstance(cfg.get('ops_monitor'), dict) else {}
        if isinstance(shared, dict):
            mon.pop('node_alerts', None)
            if is_runner:
                mon['node_alerts'] = copy.deepcopy(shared.get('node_alerts') or {})
                mon['_node_history_revision'] = int(shared.get('history_revision') or 0)
        if not mon:
            return None
        personal_enabled = mon.get('alerts_enabled') is not False
        if not personal_enabled and not is_runner:
            return None
        mon['_base_inbox_ids'] = [m.get('id') for m in mon.get('inbox', [])]
        mon['_checked_kinds'] = []
        ba = (mon.get('oracle_balance') or {}).get('auto') if isinstance(mon.get('oracle_balance'), dict) else {}
        sa = (mon.get('ssl') or {}).get('auto') if isinstance(mon.get('ssl'), dict) else {}
        na = (mon.get('node_alerts') or {}).get('auto') if isinstance(mon.get('node_alerts'), dict) else {}
        if not queued and not any(isinstance(auto, dict) and auto.get('enabled') for auto in (ba, sa, na)):
            return None
        now = now_cn_naive()
        out = {'user_id': user_id or '-', 'balance': None, 'ssl': None, 'node': None}
        bal = mon.get('oracle_balance') if isinstance(mon.get('oracle_balance'), dict) else {}
        ssl = mon.get('ssl') if isinstance(mon.get('ssl'), dict) else {}
        node = mon.get('node_alerts') if isinstance(mon.get('node_alerts'), dict) else {}
        changed = False

        if personal_enabled and scope in ('', 'balance') and bal and bal.get('enabled') is not False:
            auto = bal.get('auto') if isinstance(bal.get('auto'), dict) else {}
            if queued or self._auto_due(auto, now, force=force):
                r = self._run_balance(user_id, cfg, mon)
                mon['_checked_kinds'].append('oracle_balance')
                out['balance'] = r
                changed = True
                auto['last_run_ms'] = int(time.time() * 1000)
                if auto.get('mode') == 'schedule':
                    auto['last_fire'] = auto.pop('_pending_fire_key', None) or (
                        f'{now.year}-{now.month}-{now.day}@{now.hour}:{now.minute}'
                    )
                else:
                    auto.pop('_pending_fire_key', None)
                bal['auto'] = auto
                mon['oracle_balance'] = bal

        if personal_enabled and scope in ('', 'ssl') and ssl and ssl.get('enabled') is not False:
            auto = ssl.get('auto') if isinstance(ssl.get('auto'), dict) else {}
            if queued or self._auto_due(auto, now, force=force):
                r = self._run_ssl(user_id, cfg, mon)
                mon['_checked_kinds'].append('ssl')
                out['ssl'] = r
                changed = True
                auto['last_run_ms'] = int(time.time() * 1000)
                if auto.get('mode') == 'schedule':
                    auto['last_fire'] = auto.pop('_pending_fire_key', None) or (
                        f'{now.year}-{now.month}-{now.day}@{now.hour}:{now.minute}'
                    )
                else:
                    auto.pop('_pending_fire_key', None)
                ssl['auto'] = auto
                mon['ssl'] = ssl

        if scope in ('', 'node') and node and node.get('enabled') is not False:
            auto = node.get('auto') if isinstance(node.get('auto'), dict) else {}
            if queued or self._auto_due(auto, now, force=force):
                r = self._run_node_alerts(user_id, cfg, mon)
                mon['_checked_kinds'].append('node_alerts')
                out['node'] = r
                changed = True
                auto['last_run_ms'] = int(time.time() * 1000)
                if auto.get('mode') == 'schedule':
                    auto['last_fire'] = auto.pop('_pending_fire_key', None) or (
                        f'{now.year}-{now.month}-{now.day}@{now.hour}:{now.minute}'
                    )
                else:
                    auto.pop('_pending_fire_key', None)
                node['auto'] = auto
                mon['node_alerts'] = node

        if changed:
            self._persist_ops_monitor(user_id, mon)
            self._push_js(
                f'window.onBackendSchedulerEvent&&window.onBackendSchedulerEvent('
                f'{json.dumps({"type": "opsmon", "user_id": user_id}, ensure_ascii=False)})',
                user_id=user_id,
            )
        if out['balance'] is None and out['ssl'] is None and out['node'] is None:
            return None
        return out

    @staticmethod
    def _schedule_weekday_match(now: datetime, want_js_day: int) -> bool:
        # JS getDay: 0=Sun..6=Sat；Python weekday: 0=Mon..6=Sun
        js_day = (now.weekday() + 1) % 7
        return js_day == int(want_js_day)

    def _auto_due(self, auto: dict, now: datetime, force: bool = False) -> bool:
        if force:
            return bool(auto and auto.get('enabled'))
        if not auto or not auto.get('enabled'):
            return False
        mode = str(auto.get('mode') or 'interval')
        if mode == 'schedule':
            sc = auto.get('schedule') if isinstance(auto.get('schedule'), dict) else {}
            try:
                hour = int(sc.get('hour', 13) if sc.get('hour') is not None else 13)
            except (TypeError, ValueError):
                hour = 13
            try:
                minute = int(sc.get('minute', 0) if sc.get('minute') is not None else 0)
            except (TypeError, ValueError):
                minute = 0
            hour = max(0, min(23, hour))
            minute = max(0, min(59, minute))
            kind = str(sc.get('kind') or 'daily')
            if kind == 'weekly':
                try:
                    wd = int(sc.get('weekday', 3) if sc.get('weekday') is not None else 3)
                except (TypeError, ValueError):
                    wd = 3
                if not self._schedule_weekday_match(now, wd):
                    return False
            elif kind == 'monthly':
                try:
                    day = int(sc.get('day') or 1)
                except (TypeError, ValueError):
                    day = 1
                if now.day != day:
                    return False
            # 补跑：到达/超过今日定点后，当天只跑一次（避免 tick 错过那一分钟就整天不跑）
            if (now.hour * 60 + now.minute) < (hour * 60 + minute):
                return False
            key = f'{now.year}-{now.month}-{now.day}@{hour}:{minute}'
            last = str(auto.get('last_fire') or '')
            # 兼容旧格式 "Y-M-D H:M"
            legacy = f'{now.year}-{now.month}-{now.day} {hour}:{minute}'
            if last in (key, legacy):
                return False
            auto['_pending_fire_key'] = key
            return True
        try:
            interval_min = max(1, int(auto.get('interval_min') or 60))
        except (TypeError, ValueError):
            interval_min = 60
        try:
            last = float(auto.get('last_run_ms') or 0)
        except (TypeError, ValueError):
            last = 0.0
        # 防护：时钟回拨 / 异常未来时间戳导致永远不跑
        now_ms = time.time() * 1000
        if last > now_ms + 60_000:
            last = 0.0
        return (now_ms - last) >= interval_min * 60 * 1000

    def _tick_config_backup(self, force: bool = False) -> Optional[dict]:
        """按 global.config_backup 自动备份配置。"""
        cfg = self.api._cfg_mgr.load() or {}
        g = (cfg.get('global') or {}) if isinstance(cfg, dict) else {}
        auto = g.get('config_backup') if isinstance(g.get('config_backup'), dict) else {}
        if not auto.get('enabled') and not force:
            return {'skipped': True, 'reason': 'disabled'}
        # 复用与 opsmon 相同的间隔/定点判定
        due_auto = {
            'enabled': True if force else bool(auto.get('enabled')),
            'mode': auto.get('mode') or 'interval',
            'interval_min': auto.get('interval_min') or 1440,
            'schedule': auto.get('schedule') if isinstance(auto.get('schedule'), dict) else {},
            'last_run_ms': auto.get('last_run_ms') or 0,
            'last_fire': auto.get('last_fire') or '',
        }
        now = now_cn_naive()
        if not self._auto_due(due_auto, now, force=force):
            return {'skipped': True, 'reason': 'not_due'}
        scheduled_backup = getattr(self.api, '_backup_config_scheduled', None)
        if callable(scheduled_backup):
            r = scheduled_backup(force=bool(force or due_auto.get('mode') == 'schedule'))
        else:
            r = self.api.backup_config_now(force=bool(force or due_auto.get('mode') == 'schedule'))
        # schedule 模式下把 last_fire 写回（backup_config_now 在 force 时也会写）
        if due_auto.get('mode') == 'schedule' and due_auto.get('_pending_fire_key'):
            try:
                cfg2 = self.api._cfg_mgr.load() or {}
                g2 = dict(cfg2.get('global') or {})
                bk2 = dict(g2.get('config_backup') or {})
                if r.get('ok'):
                    bk2['last_fire'] = due_auto.get('_pending_fire_key') or bk2.get('last_fire') or ''
                g2['config_backup'] = bk2
                cfg2['global'] = g2
                self.api._cfg_mgr.save(cfg2)
            except Exception:
                traceback.print_exc()
        if r.get('ok'):
            try:
                self.api._L('INFO', '配置', '自动备份完成', r.get('file') or '')
            except Exception:
                pass
        else:
            try:
                self.api._L('ERROR', '配置', '自动备份失败', r.get('error') or '')
            except Exception:
                pass
        return r

    def _run_balance(self, user_id: str, cfg: dict, mon: dict) -> dict:
        bal = mon.get('oracle_balance') or {}
        url = str(bal.get('url') or '').strip()
        token = str(bal.get('token') or '').strip()
        r = self.api.fetch_oracle_balance(url, token, user_id)
        if r.get('ok') and not r.get('checkedAt'):
            r['checkedAt'] = _now_str()
        hits = self._eval_bal_alerts(r, bal.get('alert_rules') or []) if r.get('ok') else []
        # history
        hist = bal.get('history') if isinstance(bal.get('history'), list) else []
        hist.insert(0, {
            'at': r.get('checkedAt') or _now_str(),
            'ok': bool(r.get('ok')),
            'availableBalance': r.get('availableBalance'),
            'accountBalance': r.get('accountBalance'),
            'currencyCode': r.get('currencyCode') or 'CNY',
            'alert': bool(hits),
            'error': r.get('error') or '',
        })
        bal['history'] = hist[:50]
        bal['last_result'] = r
        mon['oracle_balance'] = bal
        if hits:
            self._notify_balance(user_id, mon, r, hits)
            try:
                self.api._L('WARN', '预警', '余额预警触发(后端定时)', str(r.get('availableBalance') or ''))
            except Exception:
                pass
        else:
            try:
                detail = r.get('availableBalance') if r.get('ok') else (r.get('error') or '')
                self.api._L(
                    'INFO' if r.get('ok') else 'ERROR',
                    '预警',
                    '后端定时查询余额' if r.get('ok') else '后端定时余额失败',
                    str(detail or ''),
                )
            except Exception:
                pass
        return {'ok': bool(r.get('ok')), 'hits': len(hits), 'error': r.get('error') or ''}

    def _eval_bal_alerts(self, r: dict, rules) -> list:
        hits = []
        for rule in rules or []:
            if not isinstance(rule, dict) or rule.get('enabled') is False:
                continue
            field = rule.get('field') or 'availableBalance'
            try:
                val = float(r.get(field))
                th = float(rule.get('threshold'))
            except (TypeError, ValueError):
                continue
            op = rule.get('op') or 'lt'
            ok = val <= th if op == 'lte' else val < th
            if ok:
                hits.append({**rule, 'value': val})
        return hits

    def _run_ssl(self, user_id: str, cfg: dict, mon: dict) -> dict:
        from task_runtime import merge_ssl_results, ssl_target_key

        ssl = mon.get('ssl') or {}
        domains = []
        for target in ssl.get('domains') or []:
            d = {'host': target} if isinstance(target, str) else target
            if not isinstance(d, dict) or d.get('enabled') is False:
                continue
            if ssl_target_key(d)[1]:
                domains.append({**d, 'alert_days': self._ssl_alert_days_for(d, ssl)})
        if not domains:
            return {'ok': True, 'skipped': True, 'alerts': 0}
        days = ssl.get('default_alert_days', ssl.get('alert_days', 30))
        result = self.api.check_ssl_expiry(domains, days, user_id)
        items = result.get('items') or []
        merge_ssl_results(ssl.get('domains') or [], items)
        alert_count = sum(1 for row in items if row.get('alert'))
        mon['ssl'] = ssl
        if alert_count or ssl.get('alert_rules'):
            self._notify_ssl(user_id, mon, ssl.get('domains') or [], cfg=cfg)
        try:
            self.api._L(
                'WARN' if alert_count else 'INFO',
                '预警',
                '后端定时 SSL 检测',
                f'告警 {alert_count}',
            )
        except Exception:
            pass
        return {'ok': bool(result.get('ok', True)), 'alerts': alert_count, 'error': result.get('error') or ''}

    @staticmethod
    def _node_metric_value(stats: dict, metric: str):
        metric = str(metric or 'cpu').strip().lower()
        try:
            if metric == 'cpu':
                return float(stats.get('cpu'))
            if metric == 'mem':
                if not stats.get('mem_total'):
                    return float(str(stats.get('mem', stats.get('mem_pct'))).rstrip('%'))
                return float(stats.get('mem_used')) * 100 / float(stats.get('mem_total'))
            if metric == 'disk':
                raw = stats.get('disk_pct')
                return float(str(raw).replace('%', ''))
            if metric == 'swap':
                if not stats.get('swap_total') and 'swap' in stats:
                    return float(str(stats['swap']).rstrip('%'))
                total = float(stats.get('swap_total') or 0)
                return float(stats.get('swap_used') or 0) * 100 / total if total else 0.0
            if metric == 'load1':
                return float(str(stats.get('load') or '').split()[0])
        except (TypeError, ValueError, ZeroDivisionError, IndexError):
            return None
        return None

    @staticmethod
    def _node_rule_hit(value: float, op: str, threshold: float) -> bool:
        return {
            'gte': value >= threshold,
            'gt': value > threshold,
            'lte': value <= threshold,
            'lt': value < threshold,
        }.get(str(op or 'gte').lower(), value >= threshold)

    @staticmethod
    def _resource_alert_levels(rule: dict) -> list[dict]:
        """Return effective resource rules ordered from highest to lowest severity."""
        configured = rule.get('alert_levels')
        rows = configured if isinstance(configured, list) else [rule]
        levels = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            level = str(row.get('alert_level') or 'normal')
            if level not in ALERT_LEVEL_LABELS:
                if isinstance(configured, list):
                    continue
                level = 'normal'
            if level in levels:
                continue
            try:
                threshold = float(row.get('threshold'))
                duration = float(row.get('duration_sec') or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(threshold) or not math.isfinite(duration):
                continue
            level_seconds = row.get('cooldown_sec')
            if level_seconds in (None, '') and rule.get('cooldown_sec') not in (None, ''):
                level_seconds = rule.get('cooldown_sec')
            level_minutes = row.get('cooldown_min') or rule.get('cooldown_min') or 30
            levels[level] = {**rule, 'alert_level': level, 'threshold': threshold,
                             'op': row.get('op') or 'gte', 'duration_sec': max(0, duration),
                             'cooldown_sec': level_seconds,
                             'cooldown_min': level_minutes}
        return [levels[level] for level in reversed(ALERT_LEVEL_LABELS) if level in levels]

    @staticmethod
    def _node_json_lines(output: str) -> list:
        rows = []
        for line in str(output or '').replace('\r', '').splitlines():
            line = line.strip()
            if not (line.startswith('{') and line.endswith('}')):
                continue
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    rows.append(value)
            except Exception:
                pass
        return rows

    @staticmethod
    def _node_machine_name(machine: dict) -> str:
        return str(machine.get('name') or machine.get('role') or machine.get('id') or '节点')

    @staticmethod
    def _node_task_matches_machine(task_node: str, machine: dict) -> bool:
        node = str(task_node or '').strip().lower().rstrip('.')
        if not node:
            return False
        name_fields = ('role', 'swarm_host', 'scp_host', 'hostname', 'host_name')
        names = {str(machine.get(key) or '').strip().lower().rstrip('.') for key in name_fields}
        names.discard('')
        node_short = node.split('.', 1)[0]
        ip_fields = ('ip', 'private_ip', 'lan_ip', 'internal_ip', 'intranet_ip',
                     'swarm_ip', 'node_addr', 'advertise_addr')
        addresses = {str(machine.get(key) or '').strip().lower().split('/', 1)[0] for key in ip_fields}
        if node in addresses:
            return True
        for name in names:
            if node == name or node_short == name.split('.', 1)[0]:
                return True
            if any(node.endswith(separator + name) for separator in ('-', '_')):
                return True
        return False

    @staticmethod
    def _node_recovery_seconds(rule: dict) -> int:
        try:
            seconds = int(rule.get('recovery_sec', 30))
            return seconds if 0 <= seconds <= 2147483647 else 30
        except (TypeError, ValueError, OverflowError):
            return 30

    @staticmethod
    def _node_cooldown_seconds(rule: dict) -> int:
        """One repeat interval for every channel of the same alert."""
        raw = (rule or {}).get('cooldown_sec')
        if raw not in (None, ''):
            try:
                seconds = float(raw)
                if math.isfinite(seconds):
                    return max(60, int(seconds))
            except (TypeError, ValueError, OverflowError):
                pass
        try:
            minutes = float((rule or {}).get('cooldown_min') or 30)
        except (TypeError, ValueError, OverflowError):
            minutes = 30
        if not math.isfinite(minutes):
            minutes = 30
        return max(60, int(round(minutes * 60)))

    @staticmethod
    def _swarm_signal_from_snapshot(snapshot, service: str):
        if not isinstance(snapshot, dict):
            return None
        service = str(service or '').strip()
        listed = next((row for row in (snapshot.get('services') or [])
                       if isinstance(row, dict) and str(row.get('name') or row.get('Name') or '') == service), None)
        if not isinstance(listed, dict):
            return None
        tasks = [row for row in (snapshot.get('tasks') or [])
                 if isinstance(row, dict) and str(row.get('service') or '') == service]
        matching = sorted(
            f"{row.get('id') or row.get('ID') or ''}|{row.get('image') or row.get('Image') or ''}"
            for row in tasks if str(row.get('desired') or row.get('DesiredState') or '').lower() == 'running'
        )
        version = listed.get('spec_version')
        if version is None and isinstance(listed.get('Version'), dict):
            version = listed['Version'].get('Index')
        return {
            'image': str(listed.get('image') or listed.get('Image') or ''),
            'spec_version': version,
            'update_state': str(listed.get('update_state') or ''),
            'task_sig': '|'.join(matching),
            'replicas_text': str(listed.get('replicas') or listed.get('Replicas') or ''),
            'tasks': tasks[:50],
            'nodes': [row for row in (snapshot.get('nodes') or []) if isinstance(row, dict)][:50],
        }

    @staticmethod
    def _node_container_matches(row: dict, service: str) -> bool:
        service = str(service or '').strip()
        name = str(row.get('Names') or row.get('Name') or '').lstrip('/')
        labels = str(row.get('Labels') or '')
        if not service:
            return False
        return (
            name == service
            or f'com.docker.compose.service={service}' in labels
            or name.startswith(service + '-')
            or name.startswith(service + '_')
            or f'-{service}-' in name
            or f'_{service}_' in name
        )

    def _heartbeat_renewing(self, mid, region, machine, stamp, now):
        # Jobs use either the inventory id or region:role. Only wait for this target.
        lock = getattr(self, '_bas_worker_lock', None)
        if lock is None or machine.get('conn_type') == 'direct':
            return False
        ids = {str(mid), f"{region}:{machine.get('role')}"}
        with lock:
            if any(key.partition(':')[2] in ids for key in self._bas_job_keys):
                return True
            # Allow the pool one short interval to publish the first post-renewal sample.
            return any(key.startswith('ok:') and key.split(':', 2)[-1] in ids
                       and stamp < at and 0 <= now - at < 30
                       for key, at in self._bas_last.copy().items())

    def _session_outages(self, user_id, pool, cfg, machines, targets, rules, rule_targets, snapshots, state, now):
        """One session incident per machine, independent of the number of watched metrics."""
        previous = state.get('session_outages') or {}
        tracked = {}
        blocked = set()
        sources = {}
        for rule in rules:
            if rule.get('type', 'resource') not in ('heartbeat', 'resource', 'docker_service', 'swarm_restart'):
                continue
            for mid in rule_targets.get(str(rule.get('id') or ''), ()):
                sources.setdefault(mid, []).append(rule)
        for mid in sorted(targets):
            region, machine = machines[mid]
            rc = (cfg.get('regions') or {}).get(region) or {}
            connection = str(rc.get('type') or rc.get('region_type') or machine.get('conn_type') or '').lower()
            if connection in ('direct', 'ssh') or not sources.get(mid):
                continue
            snap = snapshots.setdefault(mid, {})
            stamp = snap.get('sampled_at') or 0
            outage = previous.get(mid) or {}
            reason = snap.get('session_error')
            # A live session can coexist with a slow sampler. Preserve the actual failure.
            renewing = (not snap.get('resource_ok') and (reason or not snap.get('collection_error'))
                        and self._heartbeat_renewing(mid, region, machine, stamp, now))
            lock = getattr(self, '_bas_worker_lock', None)
            if lock is not None and snap.get('missing_session') and not renewing:
                keys = (f'{user_id}:{mid}', f"{user_id}:{region}:{machine.get('role')}")
                with lock:
                    failed = max(self._bas_last.get('fail:' + key, 0) for key in keys)
                    succeeded = max(self._bas_last.get('ok:' + key, 0) for key in keys)
                if failed > max(stamp, succeeded) and 0 <= now - failed <= 600:
                    reason = '堡垒机会话申请或续期失败，当前无有效会话，请检查会话创建记录'
            if not reason and not outage and not renewing:
                continue
            if not reason and not outage and connection not in ('bastion', 'bas'):
                continue
            if reason or renewing:
                if not outage or outage.get('restored'):
                    outage = {'since': stamp or now, 'floor': stamp}
                outage['floor'] = max(stamp, outage.get('floor', 0))
                outage['reason'] = ('堡垒机会话申请或续期中，尚未收到新采样' if renewing else reason)
                outage['last_missing'] = now
            tracked[mid] = outage
            valid = snap.get('resource_ok') or (not pool and (snap.get('docker_ok') or snap.get('swarm')))
            fresh = not reason and not renewing and valid and stamp > outage['floor']
            if not fresh and not outage.get('restored'):
                blocked.add(mid)
                # Only last_* may be used in the notification. Cached details are not observations.
                snap.update(stats=None, resource_ok=False, containers=None, docker_ok=False,
                            resources={}, swarm={}, swarm_snapshot=None, collection_error=outage['reason'])
            elif fresh and not outage.get('restored'):
                outage['restored'] = stamp
            if outage.get('restored'):
                # The overview poll can recover before the next Docker/Swarm collection.
                floor = outage['last_missing']
                if (snap.get('resources_at') or 0) <= floor:
                    snap['resources'] = {}
                if (snap.get('containers_at') or snap.get('resources_at') or 0) <= floor:
                    snap.update(containers=None, docker_ok=False)
                if (snap.get('swarm_at') or 0) <= floor:
                    snap.update(swarm={}, swarm_snapshot=None)
            rid = '@bastion-session:' + mid
            key = rid + ':heartbeat:' + mid + ':'
            if (outage.get('restored') and key not in (state.get('active_alerts') or {})
                    and key not in (state.get('service_recovery_pending') or {})
                    and now - outage['restored'] > getattr(pool, 'detail_fresh_seconds', 180)):
                tracked.pop(mid)
                continue
            source = min(sources[mid], key=lambda r: (not bool(r.get('channels') or r.get('notify_ways')),
                                                       r.get('type') != 'heartbeat', str(r.get('id'))))
            timeout = source.get('duration_sec') if source.get('type') == 'heartbeat' else 30
            rules.append(dict(source, id=rid, type='heartbeat', name='堡垒机会话采集', duration_sec=timeout,
                              _session_incident=True, snapshot_top=False, snapshot_docker=False, incident_logs=False))
            rule_targets[rid] = {mid}
        state['session_outages'] = tracked
        return blocked

    def _read_machine_pool_alerts(self, pool, machines, targets):
        from machine_pool import COLLECTION_ERRORS

        pairs = {mid: (machines[mid][0], str(machines[mid][1].get('role') or '')) for mid in targets}
        rows = pool.read(pairs.values(), include_details=True)
        now = time.time()
        minimum = now - pool.fresh_seconds
        detail_minimum = now - pool.detail_fresh_seconds
        snapshots, errors, successful = {}, [], set()
        for mid, key in pairs.items():
            region, machine = machines[mid]
            row = rows.get(key)
            swarm = (row or {}).get('swarm') or {}
            stats = row.get('stats') if row and row['state'] == 'ok' and (row.get('sampled_at') or 0) >= minimum else None
            containers = row.get('containers') if row and (row.get('containers_at') or 0) >= detail_minimum else None
            signals = (swarm.get('signals') or {}) if (swarm.get('collected_at') or 0) >= detail_minimum else {}
            resources = row.get('resources') if row and (row.get('resources_at') or 0) >= detail_minimum else {}
            if not isinstance(resources, dict):
                resources = {}
            if containers is None:
                docker_doc = resources.get('docker') if isinstance(resources.get('docker'), dict) else {}
                raw_containers = docker_doc.get('containers')
                if isinstance(raw_containers, list):
                    containers = raw_containers
            swarm_snapshot = swarm.get('snapshot') if (swarm.get('collected_at') or 0) >= detail_minimum else None
            last = {}
            if row and row.get('sampled_at') and isinstance(row.get('stats'), dict):
                stamp = row['sampled_at']
                resources_at = row.get('resources_at') or 0
                containers_at = row.get('containers_at') or 0
                last = {'last_stats': row['stats'], 'sampled_at': stamp,
                        'collection_error': COLLECTION_ERRORS.get(row.get('error'), '')}
                if abs(resources_at - stamp) <= pool.detail_fresh_seconds:
                    last.update(last_resources=row.get('resources'), last_resources_at=resources_at)
                if abs((swarm.get('collected_at') or 0) - stamp) <= pool.detail_fresh_seconds:
                    last.update(last_swarm=swarm.get('snapshot'), last_swarm_at=swarm.get('collected_at'))
                if abs(containers_at - stamp) <= pool.detail_fresh_seconds:
                    last.update(last_containers=row.get('containers'), last_containers_at=containers_at)
            view = pool.snapshot_view(key, row, now=now) if hasattr(pool, 'snapshot_view') else row or {}
            if view.get('state') == 'error':
                code = view.get('error') or (row or {}).get('error')
                reason = view.get('reason') or COLLECTION_ERRORS.get(code, '')
                last['collection_error'] = reason
                if reason == COLLECTION_ERRORS['no_usable_session'] or code in ('no_usable_session', 'session_target_mismatch'):
                    last['missing_session'] = code != 'session_target_mismatch'
                    last['session_error'] = ('无有效堡垒机会话，可能已过期或申请未成功，请检查会话创建记录'
                                             if code != 'session_target_mismatch' else reason)
            if stats is None and containers is None and not signals and not resources and not swarm_snapshot:
                if last:
                    snapshots[mid] = last
                message = last.get('collection_error') or ('等待首次采样' if not row else '采集失败或快照已过期')
                errors.append({'machine_id': mid, 'node': self._node_machine_name(machine), 'region': region,
                               'stage': 'pool', 'ssh_connected': False, 'error': message})
                continue
            snapshots[mid] = {**last, 'stats': stats, 'resource_ok': bool(stats),
                              'containers': containers, 'docker_ok': isinstance(containers, list),
                              'swarm': signals, 'swarm_snapshot': swarm_snapshot,
                              'resources': resources, 'sampled_at': row.get('sampled_at') if row else None,
                              'resources_at': row.get('resources_at') if resources else None,
                              'containers_at': row.get('containers_at') if row and containers is not None else None,
                              'swarm_at': swarm.get('collected_at') if row else None}
            successful.add(mid)
        return snapshots, errors, successful

    @staticmethod
    def _node_kind_template_id(rule: dict, channel: str) -> str:
        """CPU, memory, Docker, and Swarm all use the same three templates."""
        if channel == 'inbox':
            return SHARED_INBOX_ID
        if channel == 'email':
            return RESOURCE_EMAIL_ID
        if channel == 'dingtalk':
            return RESOURCE_DING_ID
        return ''

    @staticmethod
    def _node_dingtalk_template_id(rule: dict, channel_template_id: str = '', way_template_id: str = '',
                                  rule_template_id: str = '') -> str:
        """Resolve legacy node defaults to the same category template shown in the UI."""
        explicit = str(channel_template_id or '').strip()
        if explicit:
            return explicit
        candidates = [str(value or '').strip() for value in (way_template_id, rule_template_id)]
        # Old rules commonly stored the generic node default. It predates the resource,
        # Swarm, and Docker templates and must not shadow the template edited in the UI.
        selected = next((value for value in candidates if value and value != 'tpl_node_default'), '')
        if selected:
            return selected
        return AppScheduler._node_kind_template_id(rule, 'dingtalk') or next(
            (value for value in candidates if value), '')

    @staticmethod
    def _node_legacy_template_customized(template: dict, channel: str, field: str = '') -> bool:
        if not isinstance(template, dict):
            return False
        common_inbox = '分组：{{group}}\n对象：{{node}}\n事件：{{event}}\n当前：{{value}}\n阈值：{{threshold}}\n持续：{{duration}}\n时间：{{time}}'
        counted_inbox = '分组：{{group}}\n对象：{{node}}（{{count}} 条）\n事件：{{event}}\n当前：{{value}}\n阈值：{{threshold}}\n持续：{{duration}}\n时间：{{time}}\n\n{{alert_items}}'
        current_inbox = '规则：{{rule_name}}\n分组：{{group}}\n对象：{{node}}（{{count}} 条）\n指标：{{metric}}\n事件：{{event}}\n当前：{{value}}\n阈值：{{threshold}}\n持续：{{duration}}\n时间：{{time}}\n\n{{alert_items}}'
        current_default = OPSMON_TPL['node']['body']
        allowed = {
            'inbox': {
                'title_tpl': {'【{{level}}】{{name}}', '【{{level}}】{{metric}} · {{event}}',
                              '{{level}} · {{event}} · {{name}}', '【{{level}}】{{event}}',
                              '【{{level}}】{{title_context}}', 'CloudDeploy · {{name}}',
                              '[CloudDeploy {{level}}] {{name}}'},
                'body_tpl': {common_inbox, counted_inbox, current_inbox, current_default},
            },
            'email': {
                'title_tpl': {'[CloudDeploy {{level}}] {{name}}', '{{level}} · {{event}} · {{name}}',
                              '【{{level}}】{{event}}', '【{{level}}】{{metric}} · {{event}}',
                              '【{{level}}】{{title_context}}', 'CloudDeploy · {{name}}',
                              '【{{level}}】{{name}}'},
                'body_tpl': {'告警分组：{{group}}\n告警对象：{{node}}\n服务：{{service}}\n事件：{{event}}\n当前值：{{value}}\n阈值：{{threshold}}\n持续时间：{{duration}}\n触发时间：{{time}}', current_default},
            },
            'dingtalk': {
                'title_tpl': {'CloudDeploy · {{name}}', '{{level}} · {{event}} · {{name}}',
                              '【{{level}}】{{event}}', '【{{level}}】{{metric}} · {{event}}',
                              '【{{level}}】{{title_context}}', '【{{level}}】{{name}}',
                              '[CloudDeploy {{level}}] {{name}}'},
                'body_tpl': {
                    '### {{name}}\n- 分组：{{group}}\n- 对象：{{node}}\n- 服务：{{service}}\n- 事件：{{event}}\n- 当前：{{value}}\n- 阈值：{{threshold}}\n- 持续：{{duration}}\n- 时间：{{time}}',
                    '**{{status}}** · {{time}}\n\n**{{group}}** · {{node}} · {{service}}\n{{event}} · 当前 {{value}} / 阈值 {{threshold}} · 持续 {{duration}}\n\n{{alert_items}}',
                    '**{{status}}** · {{time}}\n{{group}} · {{node}} · {{rule_name}}\n{{event}} · {{value}} / {{threshold}} · {{duration}}\n{{alert_items}}',
                    current_default},
            },
        }.get(channel)
        if not allowed:
            return False
        fields = (field,) if field in ('title_tpl', 'body_tpl') else ('title_tpl', 'body_tpl')
        return any(str(template.get(key) or '') and str(template.get(key) or '') not in allowed[key]
                   for key in fields)

    @staticmethod
    def _node_builtin_template(template_id: str, channel: str = '') -> dict:
        """Resolve a catalog preset, including retired ids still stored on old rules."""
        template_id = str(template_id or '')
        channel = str(channel or '')
        catalog = {row['id']: row for row in notice_templates()}
        if template_id in catalog and (not channel or catalog[template_id].get('channel') in ('', channel)):
            return dict(catalog[template_id])
        if 'docker' in template_id or 'swarm' in template_id:
            rule = {'type': 'docker_service'}
        elif 'group' in template_id:
            rule = {'type': 'resource', 'group_id': 'group'}
        else:
            rule = {'type': 'resource'}
        if not channel:
            if template_id.endswith('_dingtalk'):
                channel = 'dingtalk'
            elif template_id.endswith('_inbox'):
                channel = 'inbox'
            else:
                channel = 'email'
        mapped = AppScheduler._node_kind_template_id(rule, channel)
        if mapped not in catalog:
            return {}
        row = dict(catalog[mapped])
        row['id'] = template_id or mapped
        return row

    @staticmethod
    def _node_single_target(hit: dict) -> str:
        rule = hit.get('rule') or {}
        machine = str(hit.get('machine_id') or '')
        if hit.get('kind') == 'swarm_restart':
            return machine
        if hit.get('kind') == 'heartbeat' or (rule.get('group_id') in ('', None, 'machine_pool')
                and machine != 'group' and ',' not in machine):
            return machine
        return ''

    def _node_alert_title_context(self, hit: dict, kind: str, is_recovery: bool) -> str:
        group = str(hit.get('group') or '').strip()
        if not group or group in ('全部大区机器', '全部机器'):
            cfg = getattr(self, '_active_alert_cfg', {})
            regions = cfg.get('regions') if isinstance(cfg, dict) and isinstance(cfg.get('regions'), dict) else {}
            region_keys = [part.strip() for part in re.split(r'\s*(?:/|、|，|,)\s*', str(hit.get('region') or '')) if part.strip()]
            labels = [str((regions.get(key) or {}).get('name') or key) for key in region_keys]
            group = '、'.join(dict.fromkeys(labels)) or '全局'
        if self._node_single_target(hit) and hit.get('node'):
            group = f"{group} / {hit['node']} "
        if hit.get('service') == '@docker':
            return f'{group} Docker 采集{"恢复" if is_recovery else "异常"}'
        if kind == 'heartbeat':
            return f'{group}采集心跳{"恢复" if is_recovery else "中断"}'
        if kind == 'resource':
            metric = {'cpu': 'CPU', 'mem': '内存', 'disk': '磁盘', 'swap': 'Swap', 'load1': '系统负载'}.get(
                str(hit.get('metric') or '').lower(), '资源')
            suffix = '恢复正常' if is_recovery else '阈值告警'
            return f'{group}{metric}{suffix}'
        service = str(hit.get('service') or '服务').strip()
        if kind == 'swarm_restart':
            return f'{group}{service} Swarm 服务{"恢复正常" if is_recovery else "异常告警"}'
        return f'{group}{service} Docker 服务{"恢复正常" if is_recovery else "异常告警"}'

    @staticmethod
    def _node_snapshot_compact_markdown(text: str) -> str:
        """Tighten the Markdown snapshot so DingTalk shows more diagnostics per screen."""
        rows = []
        for raw in str(text or '').replace('\r', '').split('\n'):
            line = raw.strip()
            if not line:
                if rows and rows[-1] != '':
                    rows.append('')
                continue
            if line == '服务器实时快照（告警检查时采集）':
                line = '**服务器快照**'
            elif line == '最后有效资源快照':
                line = '**最后有效资源快照**'
            elif line.startswith('[') and line.endswith(']'):
                line = f'**{line[1:-1]}**'
            elif line.startswith('Swarm 集群快照（docker node ls / service ls）'):
                line = '**Swarm 集群 · 节点与服务**'
            line = line.replace('网络接收 ', '网络 ↓ ').replace(' · 发送 ', ' / ↑ ')
            line = line.replace(' · 时区 ', ' · TZ ')
            line = line.replace(' · 运行时长 ', ' · 运行 ')
            rows.append(line)
        return '\n'.join(rows).strip()

    @staticmethod
    def _node_snapshot_template(mon: dict, parent: dict, channel: str) -> dict:
        """Resolve the channel-specific snapshot child template, with legacy style fallback."""
        channel = channel if channel in NODE_SNAPSHOT_TEMPLATE_DEFAULTS else 'inbox'
        ids = parent.get('snapshot_template_ids') if isinstance(parent.get('snapshot_template_ids'), dict) else {}
        selected_id = str(ids.get(channel) or '').strip()
        notify = mon.get('notify') if isinstance(mon.get('notify'), dict) else {}
        rows = notify.get('snapshot_templates') if isinstance(notify.get('snapshot_templates'), list) else []
        selected = next((row for row in rows if isinstance(row, dict)
                         and str(row.get('id') or '') == selected_id
                         and row.get('enabled') is not False
                         and row.get('channel') == channel), None)
        if selected:
            fallback = NODE_SNAPSHOT_TEMPLATE_DEFAULTS[channel].get(
                str(selected.get('snapshot_style') or 'detailed'),
                NODE_SNAPSHOT_TEMPLATE_DEFAULTS[channel]['detailed'])
            return {**fallback, **selected}
        legacy_style = str(parent.get('snapshot_style') or 'detailed')
        return dict(NODE_SNAPSHOT_TEMPLATE_DEFAULTS[channel].get(
            legacy_style, NODE_SNAPSHOT_TEMPLATE_DEFAULTS[channel]['detailed']))

    @staticmethod
    def _alert_image_id(parent: dict, image_scope: str) -> str:
        ids = parent.get('resource_image_template_ids') if isinstance(parent.get('resource_image_template_ids'), dict) else {}
        scoped = str(ids.get(image_scope) or '').strip()
        if not scoped and image_scope in ('docker', 'swarm'):
            scoped = str(ids.get('docker' if image_scope == 'swarm' else 'swarm') or '').strip()
        return scoped or str(parent.get('resource_image_template_id') or '').strip()

    @staticmethod
    def _alert_image_template(mon: dict, parent: dict, image_scope: str = 'node') -> dict:
        """Resolve a reusable alert image template by its notification scope."""
        template_id = AppScheduler._alert_image_id(parent, image_scope)
        notify = mon.get('notify') if isinstance(mon.get('notify'), dict) else {}
        rows = notify.get('resource_image_templates') if isinstance(notify.get('resource_image_templates'), list) else []
        def matches_scope(row):
            stored = str(row.get('image_scope') or 'node')
            if stored == image_scope:
                return True
            if stored in ('docker', 'swarm', 'resource') and image_scope in ('docker', 'swarm', 'resource'):
                return True
            return stored == 'node' and image_scope in ('resource', 'docker', 'swarm')
        selected = next((row for row in rows if isinstance(row, dict)
                         and str(row.get('id') or '') == template_id
                         and row.get('enabled') is not False
                         and matches_scope(row)), None)
        if selected:
            return selected
        # A missing or disabled explicit reference must disable images; do not
        # unexpectedly fall back to an old embedded image configuration.
        if template_id:
            return {}
        # Keep existing installations working while image settings migrate out of
        # the DingTalk snapshot text template.
        if image_scope != 'resource':
            return {}
        legacy = AppScheduler._node_snapshot_template(mon, parent, 'dingtalk')
        if legacy.get('image_enabled') is True:
            return {**legacy, 'id': 'legacy_snapshot_image', 'enabled': True,
                    'elements': legacy.get('image_elements') or [],
                    'layout': legacy.get('image_layout') or 'grid',
                    'history_window': legacy.get('image_history_window') or '1h'}
        return {}

    @staticmethod
    def _node_resource_image_template(mon: dict, parent: dict, alert_kind: str = 'resource') -> dict:
        kind = str(alert_kind or 'resource')
        scope = {'resource': 'resource', 'docker_service': 'docker', 'docker': 'docker',
                 'swarm_restart': 'swarm', 'swarm': 'swarm'}.get(kind, 'resource')
        return AppScheduler._alert_image_template(mon, parent, scope)

    @staticmethod
    def _node_rule_wants_snapshot(mon: dict, rule: dict) -> bool:
        """Snapshot collection is opt-in per selected node notification template."""
        notify = mon.get('notify') if isinstance(mon.get('notify'), dict) else {}
        templates = notify.get('templates') if isinstance(notify.get('templates'), list) else []
        by_id = {str(row.get('id') or ''): row for row in templates if isinstance(row, dict)}
        node_cfg = mon.get('node_alerts') if isinstance(mon.get('node_alerts'), dict) else {}
        legacy_templates = node_cfg.get('channel_templates') if isinstance(node_cfg.get('channel_templates'), dict) else {}
        accounts = notify.get('accounts') if isinstance(notify.get('accounts'), list) else []
        channels = rule.get('channels') if isinstance(rule.get('channels'), list) else []
        ways = [row for row in (rule.get('notify_ways') or []) if isinstance(row, dict)]
        if not channels:
            channels = list(dict.fromkeys(str(next((acc.get('type') for acc in accounts
                if str(acc.get('id') or '') == str(row.get('account_id') or '')), '') or
                (by_id.get(str(row.get('template_id') or '')) or {}).get('channel') or '') for row in ways))
        channel_templates = rule.get('channel_template_ids') if isinstance(rule.get('channel_template_ids'), dict) else {}
        for channel in channels:
            way = next((row for row in ways if str(row.get('account_id') or '') ==
                        str((rule.get('channel_account_ids') or {}).get(channel) or '')), {})
            if channel == 'dingtalk':
                template_id = AppScheduler._node_dingtalk_template_id(
                    rule, channel_templates.get(channel), way.get('template_id'), rule.get('template_id'))
            else:
                template_id = (channel_templates.get(channel) or way.get('template_id') or rule.get('template_id') or '')
            legacy = legacy_templates.get(channel) if isinstance(legacy_templates.get(channel), dict) else {}
            has_custom_text = bool(way.get('title_tpl') or way.get('body_tpl') or
                                   AppScheduler._node_legacy_template_customized(legacy, channel))
            if legacy.get('include_snapshot') is True:
                return True
            if not template_id and not has_custom_text:
                template_id = AppScheduler._node_kind_template_id(rule, channel)
            template = by_id.get(str(template_id))
            if template is None:
                template = AppScheduler._node_builtin_template(str(template_id), str(channel)) or by_id.get('tpl_node_default')
            snapshot_template = AppScheduler._node_snapshot_template(mon, template or {}, str(channel))
            refs_snapshot = bool(re.search(
                r'\{\{\s*snapshot(?:_text|_html|_markdown)?\s*\}\}',
                '\n'.join(str((template or {}).get(key) or '') for key in
                           ('body_tpl', 'email_body_tpl'))))
            if template and template.get('enabled') is not False and template.get('scope') in ('node', 'general') and template.get('include_snapshot') is True:
                return True
            if channel in ('dingtalk', 'email') and template and template.get('enabled') is not False and template.get('scope') in ('node', 'general'):
                image_kind = {'resource': 'resource', 'docker_service': 'docker', 'swarm_restart': 'swarm'}.get(
                    str(rule.get('type') or ''), 'resource')
                image_template = AppScheduler._node_resource_image_template(mon, template, image_kind)
                if image_template and image_template.get('enabled') is not False:
                    return True
            if (template and template.get('enabled') is not False and
                    template.get('scope') in ('node', 'general') and refs_snapshot and
                    snapshot_template.get('enabled') is not False):
                return True
        return False

    @staticmethod
    def _node_snapshot_size_kb(value) -> str:
        if value is None or value == '':
            return '—'
        try:
            amount = float(value)
        except (TypeError, ValueError):
            return '—'
        units = ('KB', 'MB', 'GB', 'TB')
        for unit in units:
            if amount < 1024 or unit == units[-1]:
                return f'{amount:.1f} {unit}'
            amount /= 1024
        return '—'

    @staticmethod
    def _node_snapshot_pct(value) -> float:
        try:
            return float(str(value or 0).strip().rstrip('%'))
        except (TypeError, ValueError, OverflowError):
            return 0.0

    @staticmethod
    def _node_snapshot_rate(value) -> str:
        if value is None or value == '':
            return '—'
        try:
            amount = max(0.0, float(value))
        except (TypeError, ValueError):
            return '—'
        for unit in ('B/s', 'KB/s', 'MB/s', 'GB/s'):
            if amount < 1024 or unit == 'GB/s':
                return f'{amount:.1f} {unit}'
            amount /= 1024
        return '—'

    @staticmethod
    def _node_snapshot_time(value) -> str:
        try:
            stamp = float(value or 0)
            return fmt_cn(dt=datetime.fromtimestamp(stamp, get_tzinfo())) if stamp > 0 else ''
        except (TypeError, ValueError, OSError, OverflowError):
            return ''

    @staticmethod
    def _node_alert_action_url(base_url: str, kind: str, region: str, role: str) -> str:
        """Build a stable deep link that selects an instance by region and role."""
        base = normalize_alert_site_url(base_url)
        if not base:
            return ''
        query = urlencode({'ops_alert': '1', 'ops_kind': kind,
                           'ops_region': str(region or ''), 'ops_role': str(role or '')})
        return base + '?' + query

    def _node_alert_site_url(self) -> str:
        value = getattr(getattr(self, 'api', None), '_alert_site_url', '')
        return value if isinstance(value, str) else ''

    @staticmethod
    def _dingtalk_alert_link(url: str) -> str:
        """Accept HTTP(S) site links and escape Markdown link delimiters."""
        url = str(url or '').strip()
        return url.replace('(', '%28').replace(')', '%29') if normalize_alert_site_url(url) else ''

    def _node_dingtalk_summary(self, hit: dict, values: dict) -> str:
        """Keep the group message readable on mobile and link to live diagnostics."""
        def label(value, limit=80):
            text = ' '.join(str(value if value is not None else '').split())[:limit] or '—'
            return re.sub(r'([\\*`_<>\[\]])', r'\\\1', text)

        rule = hit.get('rule') or {}
        kind = hit.get('kind') or rule.get('type') or 'resource'
        rule_name, group = label(values.get('rule_name')), label(values.get('group'))
        lines = [f"> {label(values.get('status'))} · {label(values.get('time'))}", '',
                 f'**规则** {rule_name} · **分组** {group}', '']
        threshold = label(values.get('threshold'))
        if kind == 'resource':
            operator = {'gt': '>', 'gte': '≥', 'lt': '<', 'lte': '≤'}.get(rule.get('op'))
            condition = f'{operator} {threshold}' if operator else f'阈值 {threshold}'
            metric, duration = label(values.get('metric')), label(values.get('duration'))
            lines.append(f'**{metric}** {condition} · **持续** {duration}')
        else:
            service, current = label(values.get('service')), label(values.get('value'))
            lines.append(f'**服务** {service} · **当前** {current} · **条件** {threshold}')

        nodes = hit.get('_snapshot_nodes') or []
        if not nodes and isinstance(hit.get('_snapshot_node'), dict):
            nodes = [hit['_snapshot_node']]
        limit = 5
        count = hit.get('count') or len(nodes)
        if nodes:
            lines.extend(['', f'#### 节点资源（{label(count)} 台）'])
            link_label = {'docker_service': 'Docker 运维', 'swarm_restart': 'Swarm 集群'}.get(kind, '监控')
            for node in nodes[:limit]:
                region = node.get('region') or node.get('region_label')
                role = node.get('role') or node.get('node')
                name = f'{label(region, 24)} / {label(role, 40)}' if region else label(role, 40)
                stats = node.get('stats') or {}
                metrics = []
                for key, metric in (('cpu', 'CPU'), ('mem', '内存'), ('disk', '磁盘')):
                    value = self._node_metric_value(stats, key)
                    if value is not None and math.isfinite(value):
                        metrics.append(f'{metric} {value:.1f}%')
                if not metrics:
                    metrics.append('暂无资源采样')
                url = self._dingtalk_alert_link(node.get('action_url')) if self._node_alert_site_url() else ''
                if url:
                    metrics.append(f'[{link_label}]({url})')
                lines.append(f'- **{name}** · ' + ' · '.join(metrics))
            if isinstance(count, int) and count > min(len(nodes), limit):
                lines.append(f'其余 {count - min(len(nodes), limit)} 台见告警记录。')
        elif values.get('node'):
            lines.extend(['', f"**触发对象** {label(values['node'])} · **当前** {label(values.get('value'))}"])
        base_url = self._node_alert_site_url()
        history_url = self._dingtalk_alert_link(self._node_alert_action_url(base_url, 'history', '', ''))
        lines.extend(['', f'[查看告警记录]({history_url})' if history_url else '更多详情请打开 CloudDeploy 的「监控告警」。'])
        return '\n'.join(lines)

    def _node_dingtalk_card_body(self, hit: dict, values: dict) -> str:
        """Compact ActionCard summary; full diagnostics live in the linked H5 page."""
        def label(value, limit=100):
            text = ' '.join(str(value if value is not None else '').split())[:limit] or '—'
            return re.sub(r'([\\*`_<>{}\[\]()])', r'\\\1', text)

        rule = hit.get('rule') if isinstance(hit.get('rule'), dict) else {}
        kind = str(hit.get('kind') or rule.get('type') or 'resource')
        group = label(values.get('group'))
        event = label(values.get('event') or values.get('metric') or '监控条件触发')
        metric = label(values.get('metric') or '监控指标')
        threshold = label(values.get('threshold'))
        duration = label(values.get('duration') or '立即')
        time_text = label(values.get('time'))
        nodes = hit.get('_snapshot_nodes') or []
        if not nodes and isinstance(hit.get('_snapshot_node'), dict):
            nodes = [hit['_snapshot_node']]
        trigger_roles = list(dict.fromkeys(label(row.get('role') or row.get('node'), 48)
                                           for row in nodes if isinstance(row, dict)))
        count = hit.get('count') or len(nodes) or 1
        time_label = '恢复时间' if hit.get('recovery') is True else '告警时间'
        title = f'【{label(values.get("level") or _alert_level_label(None))}】{label(values.get("title_context") or event)}'
        if kind == 'resource':
            operator = {'gt': '>', 'gte': '≥', 'lt': '<', 'lte': '≤'}.get(rule.get('op'))
            condition = f'{operator} {threshold}' if operator else f'阈值 {threshold}'
            lines = [f'**{title}**', '', f'### {event} · 阈值 {threshold}', f'> {time_label} · {time_text}', '',
                     f'##### 触发节点：{"、".join(trigger_roles) or label(values.get("node"))}', '',
                     f'**触发规则：{metric}** {condition} · **持续** {duration}']
        else:
            lines = [f'**{title}**', '', f'### {event}', f'> {time_label} · {time_text}', '',
                     f'##### 触发节点：{"、".join(trigger_roles) or label(values.get("node"))}', '',
                     f'**触发规则：{label(values.get("rule_name"))}** · **当前** {label(values.get("value"))} · **条件** {threshold}']
        if kind in ('docker_service', 'swarm_restart'):
            lines.append(f'**服务：** {label(values.get("service"))} · **持续：** {duration}')
        lines.extend(['', f'**触发明细（{label(count)} 台）**'])

        def pct(value):
            try:
                number = float(value)
                return f'{number:g}%'
            except (TypeError, ValueError, OverflowError):
                return '—'

        for node in nodes[:30]:
            if not isinstance(node, dict):
                continue
            region = label(node.get('region') or node.get('region_label'), 32)
            role = label(node.get('role') or node.get('node'), 48)
            stats = node.get('stats') if isinstance(node.get('stats'), dict) else {}
            if kind == 'resource':
                metric_key = str(hit.get('metric') or '').lower()
                metric_name = {'cpu': 'CPU', 'mem': '内存', 'disk': '磁盘', 'swap': 'Swap', 'load1': '系统负载'}.get(metric_key, metric)
                value = node.get('alert_value')
                if value is None:
                    stat_key = {'disk': 'disk_pct', 'load1': 'load1'}.get(metric_key, metric_key)
                    value = stats.get(stat_key)
                value_text = label(value)
                threshold_text = label(node.get('alert_threshold') if node.get('alert_threshold') is not None else values.get('threshold'))
                if metric_key != 'load1':
                    if value_text != '—' and not value_text.endswith('%'):
                        value_text += '%'
                    if threshold_text != '—' and not threshold_text.endswith('%'):
                        threshold_text += '%'
                status = label(node.get('alert_status') or ('恢复正常' if hit.get('recovery') is True else '达到阈值'))
                if hit.get('recovery') is not True and status in ('持续达到阈值', '组合条件持续成立'):
                    status = '达到阈值'
                lines.append(f'- {region} / {role} · {metric_name} {value_text} · 阈值 {threshold_text} · {status}')
            else:
                lines.append(f'• **{region} / {role}** · CPU {pct(stats.get("cpu"))} · 内存 {pct(stats.get("mem"))} · 磁盘 {pct(stats.get("disk_pct"))}')
        if not nodes:
            lines.append(f'• **{label(values.get("node"))}** · 当前 {label(values.get("value"))}')
        return '\n'.join(lines)

    def _node_alert_detail_link(self, hit: dict, values: dict) -> str:
        base = self._node_alert_site_url()
        history = self._node_alert_action_url(base, 'history', '', '')
        if history and hit.get('_record_id'):
            return history + '&' + urlencode({'ops_record': hit['_record_id']})
        if not base.lower().startswith('https://'):
            return history
        nodes = hit.get('_snapshot_nodes') if isinstance(hit.get('_snapshot_nodes'), list) else []
        roles = list(dict.fromkeys(str(row.get('role') or row.get('node') or '').strip()
                                    for row in nodes if isinstance(row, dict)))
        severity = values.get('level') or _alert_level_label(None)
        event = str(values.get('event') or values.get('metric') or '监控条件触发')
        payload = {
            'title': f'【{severity}】{values.get("title_context") or values.get("group") or "监控告警"}',
            'status': values.get('status') or '告警', 'event': event,
            'time': values.get('time') or _now_str(), 'group': values.get('group') or '',
            'rule_name': values.get('rule_name') or values.get('metric') or '',
            'metric': values.get('metric') or '', 'value': values.get('value'),
            'threshold': values.get('threshold') or '', 'duration': values.get('duration') or '立即',
            'count': hit.get('count') or len(nodes) or 1, 'trigger_nodes': '、'.join(roles),
            'snapshot_html': self._node_snapshot_html(hit, 'diagnostic'),
        }
        try:
            from backend.external_api import ExternalAPIStore
            from main import app_storage
            issued = ExternalAPIStore.issue_alert_detail(app_storage(), payload)
            if not issued:
                return history
            parts = urlsplit(base)
            query = urlencode({'expires': issued['expires_at'], 'signature': issued['signature']})
            site_directory = parts.path.rpartition('/')[0]
            detail_path = site_directory + '/alert-detail/' + issued['id']
            return urlunsplit((parts.scheme, parts.netloc, detail_path, query, ''))
        except Exception:
            return history

    def _node_alert_process_url(self, hit: dict) -> str:
        nodes = hit.get('_snapshot_nodes') if isinstance(hit.get('_snapshot_nodes'), list) else []
        if nodes and isinstance(nodes[0], dict):
            url = self._dingtalk_alert_link(nodes[0].get('action_url'))
            if url:
                return url
        rule = hit.get('rule') if isinstance(hit.get('rule'), dict) else {}
        region, role = str(hit.get('region') or ''), str(hit.get('node') or '')
        if not region or not role:
            return ''
        kind = {'resource': 'resource', 'docker_service': 'docker', 'swarm_restart': 'swarm'}.get(
            str(hit.get('kind') or rule.get('type') or 'resource'), 'resource')
        return self._dingtalk_alert_link(self._node_alert_action_url(self._node_alert_site_url(), kind, region, role))

    def _node_snapshot_nodes(self, hit: dict) -> list:
        rows = []
        rule = hit.get('rule') or {}
        include_top = rule.get('snapshot_top') is not False
        include_docker = rule.get('snapshot_docker') is not False
        ids = hit.get('machine_ids') or []
        if not ids:
            ids = [part for part in str(hit.get('machine_id') or '').split(',') if part and part != 'group']
        for mid in list(dict.fromkeys(str(value) for value in ids))[:30]:
            record = getattr(self, '_active_alert_snapshots', {}).get(mid)
            if not isinstance(record, dict):
                continue
            region, machine = record.get('machine') or ('', {})
            region_cfg = ((getattr(self, '_active_alert_cfg', {}) or {}).get('regions') or {}).get(region) or {}
            if not isinstance(region_cfg, dict):
                region_cfg = {}
            region_label = str(region_cfg.get('name') or region)
            snap = record.get('snapshot') or {}
            frame = (hit.get('_sample_frame') or {}).get(mid)
            if frame:
                stamp, _, stats = frame
                snap = {**snap, 'stats': stats, 'sampled_at': stamp}
                if abs(stamp - (snap.get('resources_at') or 0)) > 180:
                    snap = {**snap, 'resources': {}, 'containers': [], 'swarm_snapshot': None}
            last_known = hit.get('kind') == 'heartbeat' and hit.get('recovery') is not True
            if last_known:
                snap = {**snap, 'stats': snap.get('last_stats'), 'resources': snap.get('last_resources'),
                        'containers': snap.get('last_containers'), 'resources_at': snap.get('last_resources_at'),
                        'containers_at': snap.get('last_containers_at'), 'swarm_snapshot': snap.get('last_swarm'),
                        'swarm_at': snap.get('last_swarm_at')}
            resources = snap.get('resources') if isinstance(snap.get('resources'), dict) else {}
            stats = snap.get('stats') if isinstance(snap.get('stats'), dict) else {}
            # Keep process evidence bound to the selected observation, including a replayed peak.
            cpu_sample = stats.get('cpu_sample')
            if stats:
                stats = {**stats, **{k: resources[k] for k in ('processes', 'logged_users') if k in resources}}
                stats.pop('cpu_sample', None)
            cpu_meta, cpu_rows = {}, []
            if include_top:
                if isinstance(cpu_sample, dict):
                    cpu_meta = {k: cpu_sample[k] for k in ('seconds', 'status', 'exited') if k in cpu_sample}
                    if cpu_meta.get('status') in ('ok', 'partial'):
                        cpu_rows = cpu_sample.get('top') or []
                elif frame:
                    # Numeric archive rows lack process counters. Never substitute the latest Top 5.
                    cpu_meta = {'status': 'unavailable'}
                else:
                    cpu_rows = snap.get('cpu_top') or resources.get('cpu_top') or []
            docker = resources.get('docker') if isinstance(resources.get('docker'), dict) else {}
            disk = snap.get('disk') if isinstance(snap.get('disk'), dict) else resources.get('disk')
            disk = disk if isinstance(disk, dict) else {}
            action_region, action_role = region, str(machine.get('role') or '')
            # Only this machine's cluster snapshot belongs in its email section.
            cluster = snap.get('swarm_snapshot') or {}
            role = str(machine.get('deploy_role') or action_role).lower()
            manager = (cluster.get('local') or {}).get('control')
            if manager is None:
                manager = 'manager' in role or role in ('standalone_swarm', 'mgr', 'master')
            action_kind = {'resource': 'resource', 'docker_service': 'docker',
                           'swarm_restart': 'swarm'}.get(str(hit.get('kind') or ''), 'resource')
            if action_kind == 'swarm':
                snapshot_map = getattr(self, '_active_alert_snapshots', {})
                raw_manager_ids = hit.get('machine_ids') or []
                manager_ids = ([part for part in raw_manager_ids.split(',') if part]
                               if isinstance(raw_manager_ids, str) else
                               [str(value) for value in raw_manager_ids if value])
                single_id = str(hit.get('machine_id') or '')
                if single_id and ',' not in single_id:
                    manager_ids.insert(0, single_id)
                candidates = [snapshot_map.get(candidate_id) for candidate_id in manager_ids]
                candidates.extend(record for record in snapshot_map.values()
                                  if isinstance(record, dict) and
                                  (record.get('machine') or ('', {}))[0] == region)
                def is_manager(record):
                    candidate = (record.get('machine') or ('', {}))[1] if isinstance(record, dict) else {}
                    configured_role = str(candidate.get('deploy_role') or candidate.get('role') or '').strip().lower()
                    return configured_role in ('manager', 'mgr', 'master', 'standalone_swarm')
                manager_record = next((record for record in candidates
                                       if is_manager(record)), {})
                manager_region, manager_machine = manager_record.get('machine') or ('', {})
                if manager_machine:
                    action_region = manager_region
                    action_role = str(manager_machine.get('role') or '')
            action_url = self._node_alert_action_url(self._node_alert_site_url(), action_kind, action_region, action_role)
            rows.append({
                'id': mid, 'region': region, 'region_label': region_label,
                'node': self._node_machine_name(machine),
                'ip': str(machine.get('private_ip') or machine.get('lan_ip') or machine.get('internal_ip')
                          or machine.get('intranet_ip') or machine.get('ip') or '').strip(),
                'role': str(machine.get('role') or ''), 'stats': stats,
                'snapshot_top': include_top, 'snapshot_docker': include_docker,
                'last_known': last_known, 'collection_error': snap.get('collection_error') if last_known else '',
                'action_region': action_region, 'action_role': action_role, 'action_kind': action_kind,
                'disk': disk, 'disk_top': snap.get('disk_top') or resources.get('disk_top') or disk.get('top') or {},
                'cpu_top': cpu_rows, **({'cpu_sample': cpu_meta} if cpu_meta else {}),
                'procs': (snap.get('procs') or resources.get('procs') or []) if include_top else [],
                'action_url': action_url,
                'containers': (docker.get('containers') or snap.get('containers') or []) if include_docker else [],
                'container_stats': (snap.get('container_stats') or docker.get('stats') or []) if include_docker else [],
                'sampled_at': snap.get('sampled_at') or snap.get('resources_at') or 0,
                'resources_at': snap.get('resources_at') or 0,
                'containers_at': ((snap.get('resources_at') if 'containers' in docker else snap.get('containers_at')) or 0)
                                 if include_docker else 0,
                'swarm_at': snap.get('swarm_at') or 0,
                'swarm_services': (cluster.get('services') if manager and include_docker
                                   and cluster.get('ok') is not False and cluster.get('active') is not False else None),
                'swarm_manager': bool(manager and include_docker),
            })
        return rows

    def _node_queue_disk_analysis(self, user_id, record_id, hit):
        """Enrich an already persisted alert using only the existing pool connection."""
        if hit.get('kind') != 'resource' or hit.get('metric') != 'disk' or hit.get('recovery'):
            return
        pool = getattr(self, 'machine_pool', None)
        save = getattr(self.api, '_save_ops_alert_disk_evidence', None)
        if pool is None or not callable(save):
            return
        nodes = copy.deepcopy((hit.get('_snapshot_nodes') or [])[:8])
        def collect():
            evidence = {}
            try:
                for node in nodes:
                    region, role = node.get('region'), node.get('role')
                    if not region or not role or not node.get('id'):
                        continue
                    identity = (str(region), str(role))
                    with _DISK_DIAGNOSTIC_LOCK:
                        if identity in _DISK_DIAGNOSTIC_MACHINES:
                            evidence[str(node['id'])] = {'disk_top_error': '同一机器正在分析，本次未重复扫描'}
                            continue
                        _DISK_DIAGNOSTIC_MACHINES.add(identity)
                    try:
                        raw = pool.collect_alert_disk_top(region, role)
                        rows = self._node_json_lines(raw.get('output') if raw.get('ok') else '')
                        payload = next((row['disk_top'] for row in reversed(rows)
                                        if isinstance(row, dict) and isinstance(row.get('disk_top'), dict)), None)
                        if not raw.get('ok') or payload is None:
                            raise RuntimeError(raw.get('error') or '目录排行未返回')
                        logs = payload.get('container_logs') or {}
                        names = {}
                        for container in node.get('containers') or []:
                            if isinstance(container, dict):
                                cid = str(container.get('ID') or container.get('Id') or '')
                                if cid:
                                    names[cid] = str(container.get('Names') or container.get('Name') or '').lstrip('/')
                        log_rows = []
                        for row in (logs.get('items') or [])[:10]:
                            cid = str(row.get('id') or '')
                            if not cid:
                                continue
                            name = str(row.get('name') or '') or next(
                                (name for key, name in names.items() if key.startswith(cid) or cid.startswith(key)), '')
                            log_rows.append({'name': name or '名称未采集', 'path': row.get('path'), 'used_kb': row.get('used_kb')})
                        evidence[str(node['id'])] = {
                            'disk_top': (payload.get('items') or [])[:10],
                            'disk_top_sampled_at': time.time(),
                            'disk_top_timed_out': bool(payload.get('timed_out')),
                            'disk_top_error': str(payload.get('error') or '')[:180],
                            'deleted_open': payload.get('deleted_open') or {},
                            'container_log_top': log_rows,
                            'container_log_partial': bool(logs.get('partial') or logs.get('error')),
                        }
                    except Exception as exc:
                        evidence[str(node['id'])] = {'disk_top_error': ('目录分析暂不可用：' + str(exc))[:180]}
                    finally:
                        with _DISK_DIAGNOSTIC_LOCK:
                            _DISK_DIAGNOSTIC_MACHINES.discard(identity)
                if evidence:
                    save(record_id, evidence, user_id)
            except Exception:
                LOG.exception('Disk alert evidence could not be saved')
            finally:
                _DISK_DIAGNOSTIC_SLOTS.release()
        if nodes and _DISK_DIAGNOSTIC_SLOTS.acquire(blocking=False):
            try:
                threading.Thread(target=collect, name='alert-disk-evidence', daemon=True).start()
            except Exception:
                _DISK_DIAGNOSTIC_SLOTS.release()
                LOG.exception('Disk alert analysis could not be scheduled')
                try:
                    save(record_id, {str(node['id']): {'disk_top_error': '后台分析启动失败'}
                                     for node in nodes if node.get('id')}, user_id)
                except Exception:
                    LOG.exception('Disk alert analysis status could not be saved')
        elif nodes:
            try:
                save(record_id, {str(node['id']): {'disk_top_error': '后台分析繁忙，本次未扫描'}
                                 for node in nodes if node.get('id')}, user_id)
            except Exception:
                LOG.exception('Disk alert analysis status could not be saved')

    @staticmethod
    def _node_snapshot_metric_top(node: dict, metric: str) -> tuple[str, list, str]:
        def number(value):
            try:
                return float(value or 0)
            except (TypeError, ValueError, OverflowError):
                return 0.0
        if metric == 'disk':
            disk_top = node.get('disk_top') if isinstance(node.get('disk_top'), dict) else {}
            rows = disk_top.get('items') if isinstance(disk_top.get('items'), list) else []
            if rows:
                return '磁盘目录占用 Top 5', sorted(rows, key=lambda row: number(row.get('used_kb')), reverse=True)[:5], 'disk'
            mounts = (node.get('disk') or {}).get('mounts') or []
            return '磁盘挂载占用 Top 5（目录排行暂不可用）', sorted(mounts, key=lambda row: number(row.get('used_pct')), reverse=True)[:5], 'mount'
        if metric == 'mem':
            rows = node.get('procs') or []
            return '内存占用 Top 5', sorted(rows, key=lambda row: (number(row.get('rss_kb')), number(row.get('mem'))), reverse=True)[:5], 'process'
        if metric == 'swap':
            rows = node.get('procs') or []
            return '内存进程 Top 5（Swap 压力参考）', sorted(rows, key=lambda row: number(row.get('rss_kb')), reverse=True)[:5], 'process'
        rows = node.get('cpu_top') or []
        title = 'CPU 占用 Top 5' if metric == 'cpu' else 'CPU 进程 Top 5（负载参考）'
        return title, sorted(rows, key=lambda row: number(row.get('cpu')), reverse=True)[:5], 'process'

    @staticmethod
    def _node_format_uptime(value) -> str:
        """Format uptime seconds as a fixed, readable year-to-second duration."""
        if value is None or value == '':
            return '—'
        try:
            total = max(0, int(float(str(value).strip())))
        except (TypeError, ValueError, OverflowError):
            return str(value)
        years, total = divmod(total, 365 * 24 * 60 * 60)
        months, total = divmod(total, 30 * 24 * 60 * 60)
        days, total = divmod(total, 24 * 60 * 60)
        hours, total = divmod(total, 60 * 60)
        minutes, seconds = divmod(total, 60)
        parts = [(years, '年'), (months, '月'), (days, '天'), (hours, '时'), (minutes, '分'), (seconds, '秒')]
        shown = [f'{amount}{label}' for amount, label in parts if amount]
        return ' '.join(shown) or '0秒'

    def _node_snapshot_text(self, hit: dict, style: str = 'detailed') -> str:
        style = style if style in ('summary', 'detailed', 'diagnostic') else 'detailed'
        show_resource_details = style != 'summary'
        row_limit = 50 if style == 'diagnostic' else 20
        nodes = hit.get('_snapshot_nodes') if isinstance(hit.get('_snapshot_nodes'), list) else []
        if not nodes and isinstance(hit.get('_snapshot_node'), dict):
            nodes = [hit['_snapshot_node']]
        if not nodes and not hit.get('_swarm_snapshot') and not hit.get('_swarm_current'):
            return ''
        last_known = hit.get('kind') == 'heartbeat' and hit.get('recovery') is not True
        lines = ['\n\n最后有效资源快照' if last_known else '\n\n服务器实时快照（告警检查时采集）']
        for node in nodes:
            stats = node.get('stats') or {}
            mem_total, mem_used = stats.get('mem_total'), stats.get('mem_used')
            disk = node.get('disk') or {}
            mounts = disk.get('mounts') if isinstance(disk.get('mounts'), list) else []
            stamp = node.get('sampled_at')
            at = self._node_snapshot_time(stamp) or '采集时间未知'
            resource_at = self._node_snapshot_time(node.get('resources_at'))
            containers_at = self._node_snapshot_time(node.get('containers_at'))
            usage = ' - '.join(
                f'{label}：{self._node_snapshot_percent_text(self._node_metric_value(stats, metric))}'
                for metric, label in (('mem', '内存'), ('cpu', 'CPU'), ('disk', '磁盘'))
            )
            lines.extend([
                f"\n[{node.get('region_label') or node.get('region') or ''} / {node.get('node') or '节点'} · {stats.get('hostname') or '主机名未知'} · {at}]",
                f"系统 {stats.get('os', '—')} · 时区 {stats.get('timezone', '—')}",
                usage,
                f"内存容量 {self._node_snapshot_size_kb(mem_used)} / {self._node_snapshot_size_kb(mem_total)}",
                f"Swap {self._node_snapshot_size_kb(stats.get('swap_used'))} / {self._node_snapshot_size_kb(stats.get('swap_total'))}",
                f"网络 ↑ {self._node_snapshot_rate(stats.get('net_tx_rate'))}\n↓ {self._node_snapshot_rate(stats.get('net_rx_rate'))}",
                f"负载 {stats.get('load', '—')} · 运行时长 {self._node_format_uptime(stats.get('uptime'))} · 核心 {stats.get('cores', '—')}",
            ])
            if last_known and node.get('collection_error'):
                lines.append(f"采集状态：{node['collection_error']}")
            pressure = [f'{label} {self._node_snapshot_percent_text(stats[key])}'
                        for key, label in (('mem_psi_some_avg10', '内存 PSI（10 秒）'), ('cpu_iowait', 'I/O 等待'),
                                           ('cpu_steal', 'CPU Steal')) if stats.get(key) is not None]
            if pressure:
                lines.append(' · '.join(pressure))
            if show_resource_details and resource_at and resource_at != at:
                lines.append(f'资源明细采集：{resource_at}')
            deleted = (node.get('disk_top') or {}).get('deleted_open') or {}
            if deleted.get('file_count'):
                scope = '（可见文件下限）' if deleted.get('partial') else ''
                lines.append(f"已删除仍被进程持有的文件 {self._node_snapshot_size_kb(deleted.get('allocated_kb'))}"
                             f" · {deleted['file_count']} 个{scope} · 可用 lsof +L1 定位")
            if (show_resource_details or hit.get('kind') == 'docker_service') and containers_at and containers_at != at:
                lines.append(f'Docker 容器采集：{containers_at}')
            if show_resource_details and mounts and hit.get('metric') != 'disk':
                lines.append('磁盘挂载：' + '；'.join(
                    f"{row.get('mount') or '?'} {row.get('used_pct', '—')}% ({self._node_snapshot_size_kb(row.get('used_kb'))}/{self._node_snapshot_size_kb(row.get('total_kb'))})"
                    for row in sorted(mounts, key=lambda value: self._node_snapshot_pct(value.get('used_pct')), reverse=True)[:(20 if style == 'diagnostic' else 8)]
                ))
            for metric in self._node_snapshot_context_metrics(hit):
                top_title, top_lines = self._node_snapshot_top_lines(node, metric)
                if not top_lines or any('未采集' in line or '暂不可用' in line for line in top_lines):
                    if metric != str(hit.get('metric') or ''):
                        continue
                lines.append(top_title + '：')
                lines.extend(top_lines)
            if node.get('action_url'):
                lines.append(f"快捷入口：{node.get('action_url')}")
            containers = self._node_snapshot_container_lines(node, style) if show_resource_details or hit.get('kind') == 'docker_service' else []
            if containers:
                lines.append('Docker ps：')
                lines.extend(containers)
        swarm = hit.get('_swarm_snapshot')
        current = hit.get('_swarm_current') or {}
        if isinstance(swarm, dict):
            lines.append('\nSwarm 集群快照（docker node ls / service ls）')
            swarm_at = self._node_snapshot_time(hit.get('_swarm_snapshot_at'))
            if swarm_at:
                lines.append(f'集群状态采集：{swarm_at}')
            for row in (swarm.get('nodes') or [])[:row_limit]:
                lines.append(f"- 节点 {row.get('Hostname') or row.get('Name') or '—'} · {row.get('Status') or '—'} · {row.get('ManagerStatus') or row.get('Availability') or ''}")
            service_rows = [row for row in (swarm.get('services') or [])
                            if not hit.get('service') or str(row.get('Name') or row.get('name') or '') == str(hit.get('service'))]
            for row in service_rows[:(100 if style == 'diagnostic' else 10)]:
                lines.append(f"- 服务 {row.get('Name') or row.get('name') or '—'} · 副本 {row.get('Replicas') or row.get('replicas') or '—'} · 镜像 {row.get('Image') or row.get('image') or '—'}")
        if current:
            lines.append(f"\nSwarm 服务：{hit.get('service') or '—'} · 副本 {current.get('replicas_text') or '—'} · 镜像 {current.get('image') or '—'}")
            for task in (current.get('tasks') or [])[:row_limit]:
                lines.append(f"- {task.get('Name') or task.get('name') or '任务'} · {task.get('Node') or task.get('node') or '待调度'} · {task.get('CurrentState') or task.get('current') or '—'} · {task.get('Error') or task.get('error') or ''}")
        return '\n'.join(lines).strip()

    def _node_snapshot_top_lines(self, node: dict, metric: str) -> tuple[str, list]:
        from backend.cpu_evidence import cpu_sample_note
        title, rows, kind = self._node_snapshot_metric_top(node, metric)
        size = self._node_snapshot_size_kb
        lines = []
        if metric in ('cpu', 'load1'):
            lines.append(cpu_sample_note(node, self._node_snapshot_time))
            from backend.alert_history import process_rows
            rows = process_rows(rows, node.get('containers') or [], 5)
        for row in rows[:5]:
            if kind == 'disk':
                lines.append(f"- {row.get('path') or '—'} · {size(row.get('used_kb'))}")
            elif kind == 'mount':
                lines.append(f"- {row.get('mount') or '—'} · {row.get('used_pct', '—')}% · {size(row.get('used_kb'))}/{size(row.get('total_kb'))}")
            else:
                lines.append(f"- PID {row.get('pid', '—')} · {row.get('user') or '—'} · CPU {row.get('cpu', '—')}% · 内存 {row.get('mem', '—')}% · 常驻 {size(row.get('rss_kb'))} · {row.get('name') or '—'} · 容器 {row.get('container_name') or '—'}")
        if not lines and metric == 'disk':
            disk_top = node.get('disk_top')
            error = disk_top.get('error') if isinstance(disk_top, dict) else ''
            lines.append('- ' + (error or '本次未采集到可用的目录排行'))
        return title, lines

    @staticmethod
    def _node_snapshot_container_lines(node: dict, style: str) -> list:
        stats_by_name = {str(row.get('Name') or row.get('Container') or '').lstrip('/').lower(): row
                         for row in (node.get('container_stats') or []) if isinstance(row, dict)}
        lines = []
        from backend.alert_history import container_running
        for container in (node.get('containers') or []):
            if not container_running(container):
                continue
            if len(lines) >= (30 if style == 'diagnostic' else 15):
                break
            name = str(container.get('Names') or container.get('Name') or '—')
            stat = stats_by_name.get(name.lstrip('/').lower()) or {}
            usage = f" · CPU {stat.get('CPUPerc', '—')} · 内存 {stat.get('MemUsage', '—')} ({stat.get('MemPerc', '—')})" if stat else ''
            lines.append(f"- {name} · {container.get('Image') or '—'} · {container.get('State') or container.get('Status') or '—'}{usage}")
        return lines

    def _node_snapshot_image_markdown(self, hit: dict, template: dict) -> str:
        if (not isinstance(template, dict) or template.get('enabled') is False or
                (template.get('type') != 'resource_image' and template.get('image_enabled') is not True) or
                str(hit.get('kind') or '') not in ('resource', 'docker_service', 'swarm_restart', 'heartbeat')):
            return ''
        minio_code = str(template.get('image_minio_code') or '').strip()
        bucket = str(template.get('image_bucket') or '').strip()
        prefix = str(template.get('image_prefix') or 'resource-snapshot').replace('\\', '/').strip('/')
        if prefix == 'resource-alerts':
            prefix = 'resource-snapshot'
        prefix_parts = [part for part in prefix.split('/') if part and part not in ('.', '..')]
        prefix = '/'.join(re.sub(r'[^a-zA-Z0-9._-]', '-', part) for part in prefix_parts) or 'resource-snapshot'
        if not minio_code or not bucket:
            LOG.warning('resource image configuration incomplete template=%s minio_code_set=%s bucket_set=%s',
                        str(template.get('id') or ''), bool(minio_code), bool(bucket))
            return ''
        cache = hit.setdefault('_resource_image_cache', {})
        layout_key = tuple((int(row.get('columns') or 1), tuple(row.get('elements') or ()))
                           for row in template.get('layout_rows', []) if isinstance(row, dict))
        message_tpl = str(template.get('image_message_tpl') or
                          '{{机器大区}} · {{机器名称}} / {{ip}}\n\n{{详细资源图片}}')
        rule = hit.get('rule') if isinstance(hit.get('rule'), dict) else {}
        notice = alert_notice_style(rule.get('alert_level') or hit.get('alert_tier'), hit.get('recovery') is True)
        cache_key = (minio_code, bucket, prefix, tuple(template.get('elements') or ()), layout_key,
                     str(template.get('layout') or 'grid'),
                     str(template.get('history_window') or template.get('image_history_window') or '1h'),
                     message_tpl, notice['phase'], notice['level'], notice['color'])
        if cache_key in cache:
            return cache[cache_key]
        cfg = getattr(self, '_active_alert_cfg', {}) or {}
        store = getattr(self.api, '_queue_store', None)
        minio_mgr = getattr(self.api, '_minio_mgr', None)
        if store is None or minio_mgr is None:
            LOG.warning('resource image runtime unavailable template=%s queue_store=%s minio_manager=%s',
                        str(template.get('id') or ''), store is not None, minio_mgr is not None)
            cache[cache_key] = ''
            return ''
        nodes = hit.get('_snapshot_nodes') if isinstance(hit.get('_snapshot_nodes'), list) else []
        if not nodes and isinstance(hit.get('_snapshot_node'), dict):
            nodes = [hit['_snapshot_node']]
        nodes = sorted((node for node in nodes if isinstance(node, dict)),
                       key=lambda node: self._node_ding_score(hit, node), reverse=True)
        if not nodes:
            LOG.warning('resource image has no snapshot nodes template=%s kind=%s',
                        str(template.get('id') or ''), str(hit.get('kind') or ''))
            cache[cache_key] = ''
            return ''

        try:
            from backend.http_api import ResourceAPI
            from backend.resource_image import IMAGE_WINDOWS, render_machine_resource_image
        except ImportError:
            LOG.exception('resource image dependencies are unavailable')
            cache[cache_key] = ''
            return ''
        from datetime import datetime
        from app_time import get_tzinfo

        now = datetime.now(get_tzinfo())
        images = []
        try:
            with store._repository(index=False) as (repo, _):
                for node in nodes[:10]:
                    region = str(node.get('region') or '').strip()
                    role = str(node.get('role') or '').strip()
                    if not region or not role:
                        LOG.warning('resource image skipped node with missing identity region_set=%s role_set=%s',
                                    bool(region), bool(role))
                        images.append(self._node_ding_image_block(node))
                        continue
                    try:
                        repo.cursor.execute(
                            'SELECT m.id FROM MACHINE m JOIN REGION r ON r.id=m.region_id '
                            'WHERE m.del_flag=0 AND r.del_flag=0 AND r.region_code=%s AND m.machine_role=%s '
                            'ORDER BY m.ordinal,m.id LIMIT 1', (region, role))
                        machine_row = repo.cursor.fetchone()
                        if not machine_row:
                            LOG.warning('resource image machine not found region=%s role=%s', region, role)
                            images.append(self._node_ding_image_block(node))
                            continue
                        window = str(template.get('history_window') or template.get('image_history_window') or '1h')
                        if window not in IMAGE_WINDOWS:
                            window = '1h'
                        if node.get('last_known') or hit.get('_sample_frame'):
                            from datetime import timedelta, timezone
                            from backend.http_api import MACHINE_HISTORY_WINDOWS
                            end = datetime.fromtimestamp(float(node['sampled_at']), timezone.utc)
                            start = end - timedelta(seconds=MACHINE_HISTORY_WINDOWS[window][0])
                            history = ResourceAPI.machine_series(repo.cursor, machine_row['id'], 'custom',
                                                                 start=start.isoformat(), end=end.isoformat())
                        else:
                            history = ResourceAPI.machine_series(repo.cursor, machine_row['id'], window)
                        image_context = {
                            'kind': hit.get('kind'), 'metric': hit.get('metric'), 'service': hit.get('service'),
                            'swarm_current': hit.get('_swarm_current'),
                            'swarm_snapshot': hit.get('_swarm_snapshot'),
                            'alert_level': notice['level'], 'phase': notice['phase'],
                            'notice_color': notice['color'], 'notice_label': f"{notice['level']} · {notice['phase']}",
                            'value': hit.get('value'), 'threshold': hit.get('threshold'),
                        }
                        png = render_machine_resource_image(node, history, {**template, 'history_window': window}, image_context)
                        safe_region = re.sub(r'[^a-zA-Z0-9._-]+', '-', region).strip('-') or 'region'
                        safe_role = re.sub(r'[^a-zA-Z0-9._-]+', '-', role).strip('-') or 'machine'
                        kind = str(hit.get('kind') or 'resource')
                        metric_source = hit.get('metric') if kind == 'resource' else kind.removesuffix('_service').removesuffix('_restart')
                        metric_type = re.sub(r'[^a-zA-Z0-9._-]+', '-', str(metric_source or 'resource').lower()).strip('-') or 'resource'
                        object_key = f"{prefix}/{now:%Y%m%d}/{metric_type}/{safe_region}-{safe_role}-{now:%H%M%S}-{uuid.uuid4().hex}.png"
                        uploaded = minio_mgr.upload_bytes(cfg, minio_code, bucket, object_key, png, 'image/png')
                        if not uploaded.get('ok') or not str(uploaded.get('url') or '').strip():
                            LOG.warning('resource image upload failed region=%s role=%s error=%s',
                                        region, role, uploaded.get('error') or 'unknown')
                            images.append(self._node_ding_image_block(node, '', region))
                            continue
                        image = f"![监控详情]({uploaded['url']})"
                        default_message = '{{机器大区}} · {{机器名称}} / {{ip}}\n\n{{详细资源图片}}'
                        if re.sub(r'\s+', '', message_tpl) in ('', re.sub(r'\s+', '', default_message)):
                            rendered = self._node_ding_image_block(node, uploaded['url'], region)
                        else:
                            fields = {'机器大区': region, '机器名称': node.get('node') or role, 'ip': node.get('ip') or '—',
                                      '详细资源图片': '\n\n' + image + '\n\n'}
                            rendered = re.sub(r'\{\{\s*(机器大区|机器名称|ip|详细资源图片)\s*\}\}',
                                              lambda match: fields[match[1]], message_tpl).strip()
                            if image not in rendered:
                                rendered = '\n\n'.join(filter(None, (rendered, image)))
                        images.append(rendered)
                    except Exception:
                        LOG.exception('resource image generation failed region=%s role=%s', region, role)
                        images.append(self._node_ding_image_block(node))
        except Exception:
            LOG.exception('resource image history query failed')
        markdown = '\n\n'.join(images)
        if markdown and len(nodes) > 10:
            markdown += f"\n\n> 资源趋势图仅展示前 10 台机器（共 {len(nodes)} 台）；其余节点可从告警链接查看。"
        cache[cache_key] = markdown
        return markdown

    def _ssl_expiry_image_markdown(self, mon: dict, parent: dict, items: list, sampled_at: str = '',
                                   *, cfg: dict) -> tuple:
        """Return the DingTalk markdown image and the PNG bytes embedded in email."""
        template = self._alert_image_template(mon, parent, 'ssl')
        if not template or template.get('enabled') is False or not items:
            LOG.warning('SSL expiry image unavailable template_id=%s template_found=%s enabled=%s item_count=%s',
                        str(parent.get('resource_image_template_id') or ''), bool(template),
                        template.get('enabled') is not False if template else False, len(items or []))
            return '', b''
        minio_code = str(template.get('image_minio_code') or '').strip()
        bucket = str(template.get('image_bucket') or '').strip()
        if not minio_code or not bucket:
            LOG.warning('SSL expiry image configuration incomplete template=%s minio_code_set=%s bucket_set=%s',
                        str(template.get('id') or ''), bool(minio_code), bool(bucket))
            return '', b''
        minio_mgr = getattr(self.api, '_minio_mgr', None)
        if minio_mgr is None:
            LOG.warning('SSL expiry image runtime unavailable template=%s minio_manager=False',
                        str(template.get('id') or ''))
            return '', b''
        try:
            from backend.resource_image import render_ssl_certificate_image
            from datetime import datetime
            from app_time import get_tzinfo
            now = datetime.now(get_tzinfo())
            prefix = str(template.get('image_prefix') or 'resource-snapshot').replace('\\', '/').strip('/')
            if prefix == 'resource-alerts':
                prefix = 'resource-snapshot'
            prefix = '/'.join(re.sub(r'[^a-zA-Z0-9._-]', '-', part)
                              for part in prefix.split('/') if part and part not in ('.', '..')) or 'resource-snapshot'
            png = bytes(render_ssl_certificate_image(items, template, sampled_at) or b'')
            if not png.startswith(b'\x89PNG\r\n\x1a\n'):
                LOG.warning('SSL expiry image render produced no PNG template=%s', str(template.get('id') or ''))
                return '', b''
            object_key = f"{prefix}/{now:%Y%m%d}/ssl/expiry-{now:%H%M%S}-{uuid.uuid4().hex}.png"
            uploaded = minio_mgr.upload_bytes(cfg, minio_code, bucket, object_key, png, 'image/png')
            if not uploaded.get('ok'):
                LOG.warning('SSL expiry image upload failed error=%s', uploaded.get('error') or 'unknown')
                return '', png
            return f"![SSL 证书到期明细]({uploaded['url']})", png
        except Exception:
            LOG.exception('SSL expiry image generation failed')
            return '', b''

    def _node_snapshot_child_vars(self, hit: dict, style: str, channel: str, template: dict,
                                  vars_map: dict, body_tpl: str) -> dict:
        result = {}
        if re.search(r'\{\{\s*snapshot_swarm\s*\}\}', body_tpl):
            swarm = {**hit, '_snapshot_nodes': [], '_snapshot_node': None}
            render = self._node_snapshot_html if channel == 'email' else self._node_snapshot_text
            result['snapshot_swarm'] = render(swarm, style)
        if not re.search(r'\{\{\s*snapshot_nodes\s*\}\}', body_tpl):
            return result
        nodes = hit.get('_snapshot_nodes') if isinstance(hit.get('_snapshot_nodes'), list) else []
        if not nodes and isinstance(hit.get('_snapshot_node'), dict):
            nodes = [hit['_snapshot_node']]
        node_tpl = str(template.get('node_body_tpl') or '')
        cards = []
        for node in nodes:
            stats = node.get('stats') or {}
            top_title, top_lines = ('', [])
            metric = str(hit.get('metric') or '')
            if hit.get('kind') == 'resource' and (metric == 'disk' or node.get('snapshot_top') is not False):
                top_title, top_lines = self._node_snapshot_top_lines(node, metric)
            container_lines = self._node_snapshot_container_lines(node, style)
            fields = {
                'machine_name': node.get('node') or '节点',
                'machine_region': node.get('region_label') or node.get('region') or '—',
                'machine_role': node.get('role') or '—',
                'hostname': stats.get('hostname') or '—',
                'sampled_at': self._node_snapshot_time(node.get('sampled_at')) or '—',
                'os': stats.get('os') or '—',
                'cpu': self._node_snapshot_percent_text(self._node_metric_value(stats, 'cpu')),
                'mem_pct': self._node_snapshot_percent_text(self._node_metric_value(stats, 'mem')),
                'mem_used': self._node_snapshot_size_kb(stats.get('mem_used')),
                'mem_total': self._node_snapshot_size_kb(stats.get('mem_total')),
                'disk_pct': self._node_snapshot_percent_text(self._node_metric_value(stats, 'disk')),
                'net_rx': self._node_snapshot_rate(stats.get('net_rx_rate')),
                'net_tx': self._node_snapshot_rate(stats.get('net_tx_rate')),
                'load': stats.get('load') or '—',
                'top_title': top_title,
                'top_items': '\n'.join(top_lines),
                'docker_items': '\n'.join(container_lines),
                'machine_url': self._dingtalk_alert_link(node.get('action_url')),
            }
            if node_tpl.strip():
                cards.append(_render_tpl(node_tpl, {**vars_map, **fields}, html=channel == 'email'))
        result['snapshot_nodes'] = ('\n' if channel == 'email' else '\n\n').join(cards)
        return result

    @staticmethod
    def _node_snapshot_percent_text(value) -> str:
        try:
            number = float(str(value).strip().removesuffix('%'))
            if not math.isfinite(number):
                return '—'
            rounded = round(number, 1)
            return f'{rounded:g}%'
        except (TypeError, ValueError, OverflowError):
            return '—'

    def _node_snapshot_markdown(self, hit: dict, style: str = 'detailed') -> str:
        """Keep the readable snapshot text while turning machine URLs into clickable Markdown links."""
        text = self._node_snapshot_compact_markdown(self._node_snapshot_text(hit, style))
        action_kind = {'resource': '节点监控', 'docker_service': 'Docker 运维',
                       'swarm_restart': 'Swarm 管理'}.get(str(hit.get('kind') or ''), '机器详情')
        return re.sub(r'快捷入口：\s*(https?://[^\s]+)',
                      lambda match: f'快捷入口：[打开{action_kind}]({match.group(1)})', text)

    @staticmethod
    def _node_email_style_html(content: str, palette: dict) -> str:
        """Apply the selected email preset to machine cards and tables without recoloring severity."""
        if not content or not isinstance(palette, dict):
            return content
        replacements = {
            '#263449': palette.get('body_color'), '#18243a': palette.get('heading_color'),
            '#475467': palette.get('muted'),
            '#344054': palette.get('body_color'), '#52647a': palette.get('muted'),
            '#4d6078': palette.get('muted'), '#465c79': palette.get('muted'),
            '#d0d5dd': palette.get('border'), '#e4e7ec': palette.get('border'),
            '#eaecf0': palette.get('border'), '#e7ebf0': palette.get('border'),
            '#edf0f4': palette.get('border'), '#e5e7eb': palette.get('border'),
            '#e5eaf0': palette.get('border'), '#f8fafc': palette.get('card_header'),
            '#f9fafb': palette.get('card_bg'), '#f1f4f8': palette.get('table_head'),
            '#f2f4f7': palette.get('table_head'), '#f6f8fb': palette.get('table_head'),
            '#fff': palette.get('card_bg'), '#ffffff': palette.get('card_bg'),
        }
        colors = '|'.join(re.escape(value) for value in sorted(replacements, key=len, reverse=True))
        return re.sub('(?:' + colors + ')(?![0-9a-f])',
                      lambda match: replacements[match[0].lower()] or match[0], str(content), flags=re.I)

    @staticmethod
    def _node_report_table(title, headings, rows, empty='暂无采集数据') -> str:
        cell = 'padding:8px 10px;border-bottom:1px solid #eef1f4;text-align:left;vertical-align:middle;font-size:13px;line-height:1.45;word-break:break-word'
        head = 'padding:8px 10px;color:#667085;font-size:12px;font-weight:600;text-align:left;border-bottom:1px solid #e7eaee'
        esc = lambda value: escape_html('—' if value is None or value == '' else str(value))
        header = ''.join(f'<th scope="col" style="{head}">{esc(label)}</th>' for label in headings)
        body_rows = []
        for row in rows:
            cells = []
            for index, value in enumerate(row):
                label = headings[index] if index < len(headings) else ''
                cells.append(f'<td style="{cell}"><span class="cd-k" style="display:none">{esc(label)}</span>{esc(value)}</td>')
            body_rows.append('<tr>' + ''.join(cells) + '</tr>')
        body = ''.join(body_rows)
        if not body:
            body = f'<tr><td colspan="{len(headings)}" style="{cell};color:#667085">{esc(empty)}</td></tr>'
        caption = (f'<div style="margin:14px 0 6px;color:#1f2937;font-size:14px;font-weight:600;line-height:1.4">{esc(title)}</div>'
                   if title else '')
        return (caption +
                '<div class="cd-scroll">'
                '<table class="cd-table" role="presentation" width="100%" cellspacing="0" cellpadding="0" '
                'style="width:100%;border-collapse:collapse;font-size:13px;color:#243044">'
                f'<thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>')

    def _node_report_containers(self, hit, node, limit):
        from backend.alert_history import container_running
        containers = [row for row in node.get('containers') or [] if container_running(row)]
        stat_by_name = {str(row.get('Name') or row.get('Container') or '').lstrip('/').lower(): row
                        for row in (node.get('container_stats') or []) if isinstance(row, dict)}
        ordered = sorted(containers, key=lambda row: not self._node_container_matches(
            row, str(hit.get('service') or ''))) if hit.get('service') else containers
        rows = []
        for row in ordered[:limit]:
            name = str(row.get('Names') or row.get('Name') or '')
            metrics = stat_by_name.get(name.lstrip('/').lower()) or {}
            rows.append((name, row.get('Image'), row.get('Status') or row.get('State'),
                         metrics.get('CPUPerc'), metrics.get('MemUsage'), metrics.get('MemPerc')))
        return self._node_report_table('Docker 容器', ('名称', '镜像', '运行时长', 'CPU', '内存使用', '容器内存%'),
                                       rows, '当前没有可展示的容器快照')

    @staticmethod
    def _node_usage_color(percent, alert: bool, notice_color: str) -> str:
        if alert and notice_color:
            return notice_color
        if percent is None:
            return '#142944'
        if percent >= 85:
            return '#B42D3E'
        if percent >= 70:
            return '#A65300'
        return '#175cd3'

    def _node_usage_table(self, rows, alert_name: str, notice: dict) -> str:
        """One resource per line: name, percent, capacity. The alerting row keeps the level color."""
        esc = lambda value: escape_html('—' if value is None or value == '' else str(value))
        cell = 'padding:8px 10px;border-bottom:1px solid #eef1f4;text-align:left;vertical-align:middle;font-size:13px;line-height:1.45;word-break:break-word'
        head = 'padding:8px 10px;color:#667085;font-size:12px;font-weight:600;text-align:left;border-bottom:1px solid #e7eaee'
        body = []
        for name, percent_text, total, extra, percent in rows:
            alert = bool(alert_name) and name == alert_name
            color = self._node_usage_color(percent, alert, notice.get('color') or '')
            emphasis = f'font-weight:600;color:{color}' if percent is not None else 'color:#8b95a1'
            meta = ' · '.join(part for part in (
                '' if total in (None, '', '—') else str(total),
                '' if extra in (None, '', '—') else str(extra),
            ) if part) or '—'
            meta_html = esc(meta).replace('\n', '<br>')
            name_html = f'<span style="font-weight:600;color:{color}">{esc(name)}</span>' if alert else esc(name)
            fill = f'background:{notice.get("bg")};' if alert and notice.get('bg') else ''
            body.append(
                '<tr>'
                f'<td style="{fill}{cell}">{name_html}</td>'
                f'<td style="{fill}{cell};{emphasis}">{esc(percent_text)}</td>'
                f'<td style="{fill}{cell};color:#667085">{meta_html}</td>'
                '</tr>')
        if not body:
            body.append(f'<tr><td colspan="3" style="{cell};color:#8b95a1">暂无采集数据</td></tr>')
        return ('<div style="margin:14px 0 6px;color:#1f2937;font-size:14px;font-weight:600;line-height:1.4">资源使用情况</div>'
                '<div class="cd-scroll"><table class="cd-table" role="presentation" width="100%" cellspacing="0" cellpadding="0" '
                'style="width:100%;border-collapse:collapse;font-size:13px;color:#243044">'
                f'<thead><tr><th scope="col" style="{head}">资源</th><th scope="col" style="{head}">使用率</th>'
                f'<th scope="col" style="{head}">容量 / 说明</th></tr></thead>'
                f'<tbody>{"".join(body)}</tbody></table></div>')

    def _node_report_resources(self, hit, node, detailed, limit):
        stats = node.get('stats') or {}
        disk = node.get('disk') or {}
        mem_avail = disk_avail = None
        try:
            mem_avail = max(0, float(stats['mem_total']) - float(stats['mem_used']))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        try:
            disk_avail = max(0, float(stats['disk_total']) - float(stats['disk_used']))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        esc = lambda value: escape_html('—' if value is None or value == '' else str(value))
        cpu = self._node_metric_value(stats, 'cpu')
        mem = self._node_metric_value(stats, 'mem')
        disk_pct = self._node_metric_value(stats, 'disk')
        swap = self._node_metric_value(stats, 'swap') if 'swap_total' in stats else None
        facts = ' · '.join(part for part in (
            '系统 ' + esc(stats.get('os') or '—'),
            '负载 ' + esc(stats.get('load') or '—'),
            '运行 ' + esc(self._node_format_uptime(stats.get('uptime'))),
            '时区 ' + esc(stats.get('timezone') or '—'),
        ))
        out = [f'<div style="margin:8px 0 0;color:#3d4754;font-size:13px;line-height:1.5;word-break:break-word">{facts}</div>']
        if not detailed:
            return ''.join(out)
        mounts = disk.get('mounts') or []
        root_mount = next((row for row in mounts if row.get('mount') == '/'), mounts[0] if mounts else {})
        inode_pct = root_mount.get('inode_pct') if isinstance(root_mount, dict) else None

        def numeric(value):
            try:
                number = float(value)
                return number if math.isfinite(number) else None
            except (TypeError, ValueError):
                return None

        usage = [
            ('CPU', self._node_snapshot_percent_text(cpu), f"{stats['cores']} 核" if stats.get('cores') else '—', '—', numeric(cpu)),
            ('内存', self._node_snapshot_percent_text(mem), self._node_snapshot_size_kb(stats.get('mem_total')),
             '可用 ' + self._node_snapshot_size_kb(mem_avail), numeric(mem)),
            ('Swap', self._node_snapshot_percent_text(swap) if swap is not None else '—',
             self._node_snapshot_size_kb(stats.get('swap_total')),
             '已用 ' + self._node_snapshot_size_kb(stats.get('swap_used')), numeric(swap)),
            ('磁盘', self._node_snapshot_percent_text(disk_pct), self._node_snapshot_size_kb(stats.get('disk_total')),
             '可用 ' + self._node_snapshot_size_kb(disk_avail), numeric(disk_pct)),
        ]
        if inode_pct not in (None, '', '-'):
            usage.append(('inode', self._node_snapshot_percent_text(inode_pct), '—', '根目录 /', numeric(inode_pct)))
        usage.append(('网络', '—', '—', '↑ ' + self._node_snapshot_rate(stats.get('net_tx_rate')) +
                      '\n↓ ' + self._node_snapshot_rate(stats.get('net_rx_rate')), None))
        alert_name = {'cpu': 'CPU', 'mem': '内存', 'disk': '磁盘', 'swap': 'Swap'}.get(str(hit.get('metric') or '').lower(), '')
        notice = alert_notice_style((hit.get('rule') or {}).get('alert_level') or hit.get('alert_tier'), hit.get('recovery') is True)
        out.append(self._node_usage_table(usage, alert_name, notice))
        if mounts and str(hit.get('metric') or '') == 'disk':
            out.append(self._node_report_table('磁盘挂载', ('挂载点', '使用率', 'inode', '已用 / 总计'), [
                (row.get('mount'), self._node_snapshot_percent_text(row.get('used_pct')),
                 self._node_snapshot_percent_text(row.get('inode_pct')) if row.get('inode_pct') not in (None, '', '-') else '—',
                 f"{self._node_snapshot_size_kb(row.get('used_kb'))} / {self._node_snapshot_size_kb(row.get('total_kb'))}")
                for row in mounts[:limit]]))
        for metric in self._node_snapshot_context_metrics(hit):
            title, ranked, kind = self._node_snapshot_metric_top(node, metric)
            if not ranked:
                continue
            if kind == 'disk':
                out.append(self._node_report_table(title, ('目录', '占用'), [
                    (row.get('path') or row.get('name') or '—', self._node_snapshot_size_kb(row.get('used_kb')))
                    for row in ranked]))
            elif kind == 'mount':
                out.append(self._node_report_table(title, ('挂载点', '使用率'), [
                    (row.get('mount') or '—', self._node_snapshot_percent_text(row.get('used_pct')))
                    for row in ranked]))
            else:
                out.append(self._node_report_table(title, ('PID', '用户', 'CPU', '内存', '进程'), [
                    (row.get('pid'), row.get('user'),
                     self._node_snapshot_percent_text(row.get('cpu')),
                     self._node_snapshot_percent_text(row.get('mem')),
                     (str(row.get('name') or '').split(maxsplit=1) or ['—'])[0])
                    for row in ranked]))
        return ''.join(out)

    @staticmethod
    def _node_snapshot_context_metrics(hit: dict) -> list:
        """Alert metric first, then the other host tables that already have samples."""
        ordered = []
        if hit.get('kind') == 'resource' and hit.get('metric'):
            ordered.append(str(hit.get('metric')))
        if (hit.get('rule') or {}).get('snapshot_top') is False:
            return ['disk'] if 'disk' in ordered else []
        for extra in ('cpu', 'mem'):
            if extra not in ordered:
                ordered.append(extra)
        return ordered

    @staticmethod
    def _node_root_mount(node: dict) -> dict:
        disk = node.get('disk') if isinstance(node.get('disk'), dict) else {}
        mounts = disk.get('mounts') if isinstance(disk.get('mounts'), list) else []
        for row in mounts:
            if isinstance(row, dict) and str(row.get('mount') or '') == '/':
                return row
        return mounts[0] if mounts and isinstance(mounts[0], dict) else {}

    def _node_v8_metrics(self, node: dict) -> dict:
        stats = node.get('stats') if isinstance(node.get('stats'), dict) else {}
        mount = self._node_root_mount(node)
        size = self._node_snapshot_size_kb
        percent = self._node_snapshot_percent_text

        def remain(total, used):
            if total in (None, '') or used in (None, ''):
                return None
            try:
                return float(total) - float(used)
            except (TypeError, ValueError):
                return None

        mem_total, mem_used = stats.get('mem_total'), stats.get('mem_used')
        mem_avail = stats.get('mem_avail')
        if mem_avail in (None, ''):
            mem_avail = remain(mem_total, mem_used)
        disk_total, disk_used = stats.get('disk_total'), stats.get('disk_used')
        disk_avail = stats.get('disk_avail')
        if disk_avail in (None, ''):
            disk_avail = remain(disk_total, disk_used)
        mem_raw = stats.get('mem')
        if mem_raw in (None, ''):
            mem_raw = self._node_metric_value(stats, 'mem')
        inode = mount.get('inode_pct')
        uptime = stats.get('uptime')
        return {
            'cpu': {'pct': percent(stats.get('cpu')), 'sub': f"{stats.get('cores')} 核" if stats.get('cores') else '—'},
            'mem': {
                'pct': percent(mem_raw), 'used': size(mem_used), 'total': size(mem_total), 'avail': size(mem_avail),
                'sub': f"{size(mem_total)} · 可用 {size(mem_avail)}",
            },
            'disk': {
                'pct': percent(stats.get('disk_pct')), 'used': size(disk_used), 'total': size(disk_total),
                'avail': size(disk_avail), 'sub': f"{size(disk_total)} · 可用 {size(disk_avail)}",
            },
            'swap': {
                'pct': percent(stats.get('swap')) if stats.get('swap') is not None else '—',
                'used': size(stats.get('swap_used')), 'total': size(stats.get('swap_total')),
                'sub': f"{size(stats.get('swap_total'))} · 已用 {size(stats.get('swap_used'))}",
            },
            'inode': {
                'pct': percent(inode) if inode not in (None, '', '-') else '—',
                'sub': '根目录 /',
            },
            'rx': self._node_snapshot_rate(stats.get('net_rx_rate')),
            'tx': self._node_snapshot_rate(stats.get('net_tx_rate')),
            'os': str(stats.get('os') or ''),
            'load': str(stats.get('load') or ''),
            'uptime': self._node_format_uptime(uptime) if uptime not in (None, '') else '',
            'tz': str(stats.get('timezone') or ''),
        }

    def _node_v8_highlight(self, hit: dict, facts: dict) -> tuple:
        metric_key = str(hit.get('metric') or '').lower()
        if metric_key == 'mem':
            row = facts['mem']
            return '内存使用率', row['pct'], f"总量 {row['total']} · 已用约 {row['used']} · 可用 {row['avail']}"
        if metric_key == 'disk':
            row = facts['disk']
            return '磁盘使用率', row['pct'], f"总量 {row['total']} · 已用约 {row['used']} · 可用 {row['avail']}"
        if metric_key == 'swap':
            row = facts['swap']
            return 'Swap 使用率', row['pct'], f"总量 {row['total']} · 已用 {row['used']}"
        if metric_key == 'cpu':
            return 'CPU 使用率', facts['cpu']['pct'], facts['cpu']['sub']
        if metric_key == 'load1':
            load = facts['load'].split()[0] if facts['load'] else '—'
            return '系统负载', load, facts['load'] or '—'
        return str(hit.get('event') or '状态'), str(hit.get('value') if hit.get('value') is not None else '—'), str(hit.get('service') or '')

    def _node_v8_top_table(self, hit: dict, node: dict, mail: dict) -> str:
        metric_key = str(hit.get('metric') or '').lower()
        if not metric_key:
            return ''
        title, ranked, kind = self._node_snapshot_metric_top(node, metric_key)
        if not ranked:
            return ''
        esc = lambda value: escape_html('—' if value is None or value == '' else str(value))
        if kind == 'disk':
            headers, widths, accent = ('目录', '占用'), (70, 30), 1
            body = [(row.get('path') or row.get('name') or '—', self._node_snapshot_size_kb(row.get('used_kb'))) for row in ranked]
        elif kind == 'mount':
            headers, widths, accent = ('挂载点', '使用率'), (70, 30), 1
            body = [(row.get('mount') or '—', self._node_snapshot_percent_text(row.get('used_pct'))) for row in ranked]
        else:
            headers, widths = ('进程', 'PID', '用户', 'CPU', '内存'), (40, 18, 14, 14, 14)
            accent = 3 if metric_key == 'cpu' else 4 if metric_key in ('mem', 'swap') else None
            body = []
            for row in ranked:
                body.append((
                    (str(row.get('name') or '').split(maxsplit=1) or ['—'])[0],
                    row.get('pid'), row.get('user') or '—',
                    self._node_snapshot_percent_text(row.get('cpu')),
                    self._node_snapshot_percent_text(row.get('mem')),
                ))
        cell = 'padding:7px 4px;border-bottom:1px solid #edf1f6;font-size:12px;line-height:1.5;overflow-wrap:anywhere;word-break:break-word'
        head = ''.join(
            f'<td style="{cell};color:#64748b;font-weight:600" width="{width}%">{esc(label)}</td>'
            for label, width in zip(headers, widths))
        rows = []
        for values in body:
            rows.append('<tr>' + ''.join(
                f'<td style="{cell};color:{mail["color"] if index == accent else "#334155"};'
                f'font-weight:{"600" if index == accent else "400"}" width="{width}%">{esc(value)}</td>'
                for index, (value, width) in enumerate(zip(values, widths))) + '</tr>')
        return (f'<div style="font-weight:600;font-size:13px;margin:12px 0 5px;color:#1e293b">{esc(title)}</div>'
                '<table cellpadding="0" cellspacing="0" role="presentation" class="cd-top" style="table-layout:fixed;border-collapse:collapse;font-family:Arial,\'PingFang SC\',\'Microsoft YaHei\',\'Hiragino Sans GB\',sans-serif" width="100%">'
                f'<tr>{head}</tr>{"".join(rows)}</table>')

    def _node_v8_card(self, hit: dict, node: dict, mail: dict, show_top: bool) -> str:
        esc = lambda value: escape_html('—' if value is None or value == '' else str(value))
        facts = self._node_v8_metrics(node)
        metric_key = str(hit.get('metric') or '').lower()
        name = str(node.get('role') or node.get('node') or '节点')
        sampled = self._node_snapshot_time(node.get('sampled_at'))
        sample_label = '最后有效采样' if node.get('last_known') else '采集于'
        meta = ' · '.join(part for part in (str(node.get('region_label') or node.get('region') or ''),
                                              str(node.get('ip') or ''), f'{sample_label} {sampled}' if sampled else '') if part)
        label = {'docker_service': 'Docker 运维', 'swarm_restart': 'Swarm 管理'}.get(hit.get('kind'), '节点监控')
        raw_url = str(node.get('action_url') or '')
        action = normalize_alert_site_url(raw_url)
        button = (f'<a href="{esc(raw_url)}" style="display:inline-block;background:#edf5ff;border:1px solid #dbeafe;'
                  f'border-radius:8px;padding:9px 15px;color:#245b99;text-decoration:none;font-size:13px;font-weight:600">{label} ›</a>'
                  if action else '')
        headline, big, caption = self._node_v8_highlight(hit, facts)
        width = ''
        if str(big).endswith('%'):
            try:
                number = float(str(big)[:-1])
                if math.isfinite(number):
                    width = f'{max(0.0, min(100.0, number)):g}%'
            except ValueError:
                width = ''
        bar = ''
        if width:
            bar = ('<table cellpadding="0" cellspacing="0" role="presentation" style="table-layout:fixed" width="100%"><tr>'
                   f'<td bgcolor="{mail["bar"]}" style="height:6px;font-size:0;border-radius:4px" width="{width}">&nbsp;</td>'
                   f'<td bgcolor="{mail["track"]}" style="height:6px;font-size:0;border-radius:4px">&nbsp;</td>'
                   '</tr></table>')
        tiles = [('cpu', 'CPU'), ('mem', '内存'), ('disk', '磁盘'), ('swap', 'Swap'), ('inode', 'inode')]
        chosen = [item for item in tiles if item[0] != metric_key and facts[item[0]]['pct'] != '—'][:4]
        tile_html = []
        for index, (key, title) in enumerate(chosen):
            if index % 2 == 0:
                tile_html.append('<tr>')
            row = facts[key]
            span = 'colspan="2" width="100%"' if index % 2 == 0 and index == len(chosen)-1 else 'width="50%"'
            tile_html.append(
                f'<td style="padding:4px" valign="top" {span}><div class="cd-tile" style="background:#f5f7fa;border-radius:8px;padding:9px">'
                f'<span style="font-size:12px;color:#64748b">{title}</span>'
                f'<span style="float:right;font-weight:600;color:#334155"> {esc(row["pct"])}</span>'
                f'<div style="font-size:12px;color:#64748b;margin-top:3px;line-height:1.5">{esc(row["sub"])}</div></div></td>')
            if index % 2 == 1 or index == len(chosen) - 1:
                tile_html.append('</tr>')
        bits = []
        if facts['os']:
            bits.append('系统 ' + facts['os'])
        if facts['load']:
            bits.append('负载 ' + facts['load'])
        if facts['uptime'] and facts['uptime'] != '—':
            bits.append('运行 ' + facts['uptime'])
        if facts['tz']:
            bits.append('时区 ' + facts['tz'])
        deleted = (node.get('disk_top') or {}).get('deleted_open') or {}
        if deleted.get('file_count'):
            scope = '（可见文件下限）' if deleted.get('partial') else ''
            bits.append(f"已删除仍被进程持有 {self._node_snapshot_size_kb(deleted.get('allocated_kb'))}{scope} · 可用 lsof +L1 定位")
        system = f'<div style="font-size:12px;color:#64748b;margin:10px 0;line-height:1.55">{esc(" · ".join(bits))}</div>' if bits else ''
        top = self._node_v8_top_table(hit, node, mail) if show_top else ''
        mail_font = "Arial,'PingFang SC','Microsoft YaHei','Hiragino Sans GB',sans-serif"
        return (
            f'<table cellpadding="0" cellspacing="0" class="cd-node" role="presentation" width="100%" style="table-layout:fixed;font-family:{mail_font}"><tr>'
            f'<td class="cd-panel" bgcolor="#ffffff" style="background:#ffffff;border:1px solid #e1e7ef;border-radius:14px;padding:16px;font-family:{mail_font}">'
            '<table cellpadding="0" cellspacing="0" role="presentation" width="100%"><tr>'
            f'<td><strong style="font-size:17px;font-weight:600;color:#1e293b;line-height:1.35">{esc(name)}</strong><br/>'
            f'<span style="font-size:12px;color:#64748b;line-height:1.5">{esc(meta)}</span></td>'
            f'<td class="cd-action" align="right" valign="top">{button}</td></tr></table>'
            f'<div style="background:{mail["panel"]};border-radius:10px;padding:12px;margin:12px 0">'
            '<table cellpadding="0" cellspacing="0" role="presentation" width="100%"><tr>'
            f'<td style="color:{mail["ink"]};font-size:13px;line-height:1.5">{esc(headline)}</td>'
            f'<td class="cd-big" align="right" style="font-size:24px;font-weight:700;color:{mail["color"]};line-height:1.2">{esc(big)}</td>'
            f'</tr></table>{bar}'
            f'<div style="margin-top:7px;font-size:12px;color:{mail["note"]};line-height:1.5">{esc(caption)}</div></div>'
            '<table cellpadding="0" cellspacing="0" role="presentation" style="table-layout:fixed" width="100%">'
            + ''.join(tile_html) + '</table>'
            '<div style="background:#f5f7fa;border-radius:8px;padding:9px;margin:4px">'
            '<table cellpadding="0" cellspacing="0" role="presentation" width="100%"><tr>'
            '<td><span style="font-size:12px;color:#64748b">网络</span></td>'
            f'<td align="right" style="font-size:12px;color:#356b9b">↑ {esc(facts["tx"])}<br>↓ {esc(facts["rx"])}</td>'
            f'</tr></table></div>{system}{top}</td></tr></table>'
            '<div style="height:12px;line-height:12px">&nbsp;</div>'
        )

    def _node_snapshot_html(self, hit: dict, style: str = 'detailed') -> str:
        nodes = hit.get('_snapshot_nodes') or ([hit['_snapshot_node']] if isinstance(hit.get('_snapshot_node'), dict) else [])
        nodes = [node for node in nodes if isinstance(node, dict)]
        rule = hit.get('rule') if isinstance(hit.get('rule'), dict) else {}
        notice = alert_notice_style(rule.get('alert_level') or hit.get('alert_tier'), hit.get('recovery') is True)
        mail = _node_v8_mail(notice)
        show_top = style != 'summary'
        return ''.join(self._node_v8_card(hit, node, mail, show_top) for node in nodes)

    @staticmethod
    def _docker_read_error(snap):
        doc = (snap.get('resources') or {}).get('docker') or {}
        verified = doc.get('containers_verified')
        if verified is True and snap.get('docker_ok'):
            return ''
        if verified is None and snap.get('docker_ok') and not (
                doc.get('available') is False or doc.get('error') or
                any(str(w).startswith('containers:') for w in doc.get('warnings') or [])):
            return ''
        reason = {'permission': '采集账号无权读取 Docker 容器列表', 'daemon': '采集端无法连接 Docker 守护进程',
                  'timeout': '读取 Docker 容器列表超时', 'missing': '采集环境未找到 Docker 命令',
                  'invalid': 'Docker 容器列表解析失败'}.get(doc.get('containers_error'), 'Docker 容器列表读取失败')
        if doc.get('sudo_deferred'):
            reason += '（sudo 暂缓重试）'
        return reason

    @staticmethod
    def _pool_services(kind, snap, previous, *, include_stopped=False):
        """Return observed service states. Unknown or incomplete snapshots never imply recovery."""
        if kind == 'swarm_restart':
            cluster = snap.get('swarm_snapshot') or {}
            if not AppScheduler._service_snapshot_ready(kind, snap):
                return
            present = set()
            for row in cluster.get('services') or []:
                name = row.get('name') or row.get('Name')
                present.add(name)
                counts = re.match(r'^\s*(\d+)\s*/\s*(\d+)(?:\s|$)', str(row.get('replicas') or row.get('Replicas') or ''))
                if not name or not counts or row.get('update_state') in ('updating', 'rollback_started'):
                    continue
                actual, desired = map(int, counts.groups())
                yield name, actual != desired, f'{actual}/{desired}', f'期望 {desired} 个运行副本'
            for name in sorted(set(previous) - present):
                yield name, True, '未找到服务', '服务应存在'
            return
        doc = (snap.get('resources') or {}).get('docker') or {}
        if not doc and not snap.get('docker_ok'):
            return
        unavailable = AppScheduler._docker_read_error(snap)
        yield '@docker', bool(unavailable), unavailable or '可用', '容器列表可读取'
        if unavailable:
            return
        seen = {}
        for row in snap.get('containers') or []:
            name = str(row.get('Names') or row.get('Name') or '').lstrip('/')
            # Swarm replaces individual tasks during rescheduling. Its manager owns the replica check.
            if not name or re.search(r'\.[^.]+\.[a-z0-9]{20,}$', name) or 'com.docker.swarm.' in str(row.get('Labels')):
                continue
            status = str(row.get('Status') or '').lower()
            running = str(row.get('State') or '').lower() == 'running' or status.startswith('up ')
            if running or name in previous or include_stopped:
                seen[name] = '运行中' if running and 'unhealthy' not in status else ('健康检查失败' if running else '已停止')
        for name in sorted(set(previous) | set(seen)):
            value = seen.get(name, '未找到容器')
            yield name, value != '运行中', value, '服务应在线'

    @staticmethod
    def _service_snapshot_ready(kind, snap):
        if kind == 'docker_service':
            return not AppScheduler._docker_read_error(snap)
        cluster = snap.get('swarm_snapshot') or {}
        rows = cluster.get('services')
        return (cluster.get('ok') is not False and cluster.get('active') is not False
                and (cluster.get('local') or {}).get('control') is not False
                and not any(str(w).startswith('services:') for w in cluster.get('warnings') or [])
                and isinstance(rows, list) and all(isinstance(row, dict) and
                    (row.get('name') or row.get('Name')) for row in rows))

    def _service_scopes(self, rule, ids, machines, snapshots, node):
        """Use the same scope, discovery and fresh evidence for checks and the editor."""
        kind, rid = rule['type'], str(rule['id'])
        swarm = kind == 'swarm_restart'
        for mid in sorted(ids):
            _, machine = machines[mid]
            # Dynamic rules used to share a region key. Never inherit those lists,
            # even when a machine ID happens to equal a region code.
            subject = ['machine', mid] if swarm and rule.get('_dynamic') else mid
            snap = snapshots.get(mid) or {}
            if swarm and not snap.get('swarm_snapshot') and not any(
                    word in str(machine.get('deploy_role') or machine.get('role')).lower()
                    for word in ('manager', 'mgr', 'master', 'standalone_swarm')):
                continue
            scope = json.dumps([rid, kind, subject], ensure_ascii=False)
            identity = json.dumps([rid, subject], ensure_ascii=False)
            store = 'swarm_baselines' if swarm else 'docker_baselines'
            learned = ((node.get('runtime_state') or {}).get(store) or {}).get(identity, [])
            fixed = (node.get('service_baselines') or {}).get(scope)
            yield mid, scope, store, identity, set(fixed if fixed is not None else learned), fixed is not None

    def service_baseline_view(self, user_id, cfg, rule_id):
        import hashlib
        shared = cfg.get('node_monitor') or {}
        node = shared.get('node_alerts') or {}
        # Preview disabled rules without enabling them in the scheduler.
        preview = [dict(r, enabled=True) for r in node.get('rules') or [] if isinstance(r, dict)
                   and rule_id and r.get('id') == rule_id and r.get('type') in ('docker_service', 'swarm_restart')
                   and r.get('service_name') == '*']
        machines, rules, targets = self._node_targets(user_id, cfg, {'node_alerts': dict(node, rules=preview)})
        if not rules:
            return {'ok': False, 'error': '请选择全部容器或全部服务规则'}
        ids = set().union(*(targets[r['id']] for r in rules))
        if not self.machine_pool:
            return {'ok': False, 'error': '机器池未启动，无法读取缓存'}
        snapshots, _, _ = self._read_machine_pool_alerts(self.machine_pool, machines, ids)
        items = []
        for rule in rules:
            kind = rule['type']
            for mid, scope, store, identity, baseline, fixed in self._service_scopes(
                    rule, targets[rule['id']], machines, snapshots, node):
                region, machine = machines[mid]
                automatic = set(((node.get('runtime_state') or {}).get(store) or {}).get(identity, []))
                ignored = set((node.get('service_exclusions') or {}).get(scope, []))
                automatic.update(ignored)
                snap = snapshots.get(mid) or {}
                ready = self._service_snapshot_ready(kind, snap)
                current = {}
                if ready:
                    for name, down, status, _ in self._pool_services(kind, snap, [], include_stopped=True):
                        if name == '@docker':
                            continue
                        current[name] = {'name': name, 'status': status, 'healthy': not down}
                        if status != '已停止':
                            automatic.add(name)
                    if kind == 'swarm_restart':
                        for row in snap['swarm_snapshot']['services']:
                            name = row.get('name') or row.get('Name')
                            current.setdefault(name, {'name': name, 'status': '更新中或副本数未知', 'healthy': None})
                label = str((cfg['regions'][region] or {}).get('name') or region)
                label += ' / ' + self._node_machine_name(machine) + ' · ' + str(machine.get('ip') or machine['role'])
                group = next((g.get('name') for g in node.get('groups') or [] if g.get('id') == rule.get('group_id')), '')
                if group:
                    label += ' / ' + str(group)
                names = sorted(baseline if fixed else automatic - ignored)
                auto_names = sorted(automatic)
                revision = hashlib.sha256(json.dumps([scope, fixed, names, auto_names, ready, sorted(current)]).encode()).hexdigest()
                items.append(dict(scope=scope, label=label, baseline=names, current=list(current.values()),
                                  kind=kind, sampled=fixed or identity in ((node.get('runtime_state') or {}).get(store) or {}),
                                  automatic=auto_names, excluded=sorted(ignored),
                                  available=ready, reason='' if ready else '暂无完整的有效缓存，不能判断对象是否缺失',
                                  mode='fixed' if fixed else 'auto', revision=revision))
        return {'ok': True, 'items': items}

    def _watch_resources(self, window, cfg, definition):
        watch = {}
        if definition.get('enabled') and definition.get('schedule_type') == 'interval':
            machines, rules, targets = self._node_targets(definition['user_id'], cfg, cfg['node_monitor'])
            for rule in rules:
                if rule.get('type', 'resource') != 'resource':
                    continue
                for mid in targets[str(rule.get('id') or '')]:
                    region, machine = machines[mid]
                    pair = region, str(machine['role'])
                    for tier in self._resource_alert_levels(rule):
                        watch.setdefault(pair, set()).add((rule.get('metric') or 'cpu', tier['op'],
                                                           tier['threshold'], tier['duration_sec']))
        window.configure(watch)

    def _node_targets(self, user_id, cfg, mon):
        node = mon.get('node_alerts') if isinstance(mon.get('node_alerts'), dict) else {}
        pool = getattr(self, 'machine_pool', None)
        rules = [r for r in (node.get('rules') or []) if isinstance(r, dict) and r.get('enabled') is not False]
        all_machines = {}
        aliases = {}
        for region, rc in ((cfg.get('regions') or {}).items() if isinstance(cfg, dict) else []):
            if not isinstance(rc, dict):
                continue
            for machine in (rc.get('machines') or []):
                if not isinstance(machine, dict):
                    continue
                role = str(machine.get('role') or '')
                mid = str(machine.get('id') or f'{region}:{role}')
                can_access = getattr(self.api, '_bastion_can_access_machine', None)
                if role and (pool or not callable(can_access) or can_access(cfg, user_id, region, role)):
                    all_machines[mid] = (str(region), machine)
                    aliases[f'{region}:{role}'] = mid
        def target(identity):
            identity = str(identity)
            return aliases.get(identity, identity)
        groups = {
            str(g.get('id') or ''): {target(x) for x in (g.get('machine_ids') or []) if target(x) in all_machines}
            for g in (node.get('groups') or []) if isinstance(g, dict) and g.get('enabled') is not False
        }
        if 'machine_pool' in groups:
            managed = pool.managed_pairs((region, str(machine['role'])) for region, machine in all_machines.values()) if pool else set()
            groups['machine_pool'] = {mid for mid, (region, machine) in all_machines.items()
                                      if (region, str(machine['role'])) in managed}
        expanded_rules = []
        for rule in rules:
            group_ids = rule.get('group_ids') if isinstance(rule.get('group_ids'), list) else [rule.get('group_id')]
            group_ids = list(dict.fromkeys(str(group_id or '') for group_id in group_ids)) or ['']
            for group_id in group_ids:
                expanded = dict(rule)
                if len(group_ids) > 1:
                    expanded['id'] = f"{rule.get('id') or 'rule'}::group::{group_id or 'all'}"
                    expanded['_source_rule_id'] = str(rule.get('id') or '')
                expanded['group_id'] = group_id
                if not group_id or group_id == 'machine_pool':
                    expanded['aggregate'] = 'any'
                    expanded['_dynamic'] = '采集机器池' if group_id else '全部机器'
                expanded_rules.append(expanded)
        rules = expanded_rules
        wanted = node.get('machine_ids') or []
        defaults = {target(x) for x in wanted if target(x) in all_machines} if wanted else set(all_machines)
        rule_targets = {}
        for rule in rules:
            rid = str(rule.get('id') or '')
            group_id = str(rule.get('group_id') or '')
            # Explicit "all" tracks inventory changes. Legacy rules without a scope keep their saved targets.
            explicit_all = pool and isinstance(rule.get('group_ids'), list) and '' in rule['group_ids']
            ids = set(groups.get(group_id, set())) if group_id else set(all_machines if explicit_all else defaults)
            if group_id == 'machine_pool' and explicit_all:
                ids.clear()
            if rule.get('_dynamic'):
                exclusions = node.get('dynamic_exclusions') if isinstance(node.get('dynamic_exclusions'), dict) else {}
                for skipped in (exclusions.get(group_id or 'all'), rule.get('excluded_machine_ids')):
                    if isinstance(skipped, list):
                        ids.difference_update(target(identity) for identity in skipped)
            if rule.get('machine_id'):
                ids &= {target(rule['machine_id'])}
            rule_targets[rid] = ids
        return all_machines, rules, rule_targets

    def _run_node_alerts(self, user_id: str, cfg: dict, mon: dict) -> dict:
        node = mon.get('node_alerts') if isinstance(mon.get('node_alerts'), dict) else {}
        pool = getattr(self, 'machine_pool', None)
        all_machines, rules, rule_targets = self._node_targets(user_id, cfg, mon)
        target_ids = set().union(*rule_targets.values()) if rule_targets else set()
        heartbeat_ids = set().union(*(rule_targets[str(r.get('id') or '')] for r in rules
                                     if r.get('type') == 'heartbeat'))
        heartbeat_pairs = (pool.managed_pairs((all_machines[mid][0], str(all_machines[mid][1].get('role') or ''))
                                              for mid in heartbeat_ids) if pool and heartbeat_ids else set())
        snapshot_swarm_rules = [r for r in rules if r.get('type') == 'swarm_restart'
                                and self._node_rule_wants_snapshot(mon, r)]
        if not target_ids or not rules:
            # Skip stale timers and replay checkpoints if every dynamic target was excluded.
            if rules and any(r.get('_dynamic') for r in rules):
                runtime = node.get('runtime_state')
                if isinstance(runtime, dict):
                    for name in ('active_alerts', 'conditions', 'sample_checks', 'sample_cursors', 'docker_read_failures',
                                 'session_outages'):
                        runtime.pop(name, None)
            result = {'ok': True, 'alerts': 0, 'targets': len(target_ids), 'checked': 0,
                      'errors': [], 'hits': [], 'at': _now_str(), 'skipped': True}
            node['last_result'] = result
            return result

        sessions = {}
        if pool:
            pool_targets = set(target_ids)
            if any(r.get('service_name') != '*' for r in snapshot_swarm_rules):
                pool_targets.update(all_machines)
            snapshots, errors, successful = self._read_machine_pool_alerts(pool, all_machines, pool_targets)
            successful.intersection_update(target_ids)
            errors = [row for row in errors if str(row.get('machine_id') or '') in target_ids]
        else:
            try:
                for row in self.api.get_sessions(user_id) or []:
                    if not isinstance(row, dict):
                        continue
                    key = f"{row.get('region') or ''}:{row.get('role') or ''}"
                    if key not in sessions:
                        sessions[key] = row
            except Exception:
                pass

            snapshots = {}; errors = []; successful = set()
            swarm_services = {
                str(r.get('service_name') or '').strip() for r in rules
                if r.get('type') == 'swarm_restart' and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', str(r.get('service_name') or '').strip())
            }
            for mid in list(target_ids)[:200]:
                region, machine = all_machines[mid]
                role = str(machine.get('role') or '')
                applicable = [r for r in rules if r.get('type') != 'heartbeat'
                              and mid in rule_targets.get(str(r.get('id') or ''), set())]
                if not applicable:
                    continue
                detailed_rules = [r for r in applicable if self._node_rule_wants_snapshot(mon, r)]
                need_snapshot = bool(detailed_rules)
                need_top = any(r.get('snapshot_top') is not False for r in detailed_rules)
                need_docker_details = any(r.get('snapshot_docker') is not False for r in detailed_rules)
                need_resource = any((r.get('type') or 'resource') == 'resource' for r in applicable) or need_snapshot
                need_docker = any(r.get('type') == 'docker_service' for r in applicable) or (
                    need_docker_details and any(r.get('type') == 'swarm_restart' for r in applicable))
                need_swarm = any(r.get('type') == 'swarm_restart' for r in applicable)
                snap = {'stats': None, 'resource_ok': False, 'containers': [], 'docker_ok': False,
                        'swarm': {}, 'swarm_snapshot': None, 'resources': {}, 'sampled_at': time.time()}
                try:
                    ctx = self.api._resolve_deploy_targets(region, [role], machine_sessions=sessions, user_id=user_id)
                except Exception as exc:
                    errors.append({'machine_id': mid, 'node': self._node_machine_name(machine), 'region': region,
                                   'stage': 'connect', 'ssh_connected': False,
                                   'error': ('连接准备：' + str(exc))[:240]})
                    continue
                if need_resource:
                    raw = {}; rows = []
                    try:
                        section = 'alert' if need_top else 'alert_basic' if need_snapshot else 'overview'
                        cmd = self.api._ssh_mgr._node_stats_cmd(section)
                        # 基础指标不需要 root。走非交互 exec 可避开切 root、长命令回显和 PTY 解析干扰。
                        raw = self.api._quick_shell_on_machine(
                            region, machine, cmd, ctx, step='monitor-alert-resource', timeout=30,
                            interactive_root=False,
                        )
                        rows = self._node_json_lines(raw.get('output') if raw.get('ok') else '')
                        if not raw.get('ok') or not rows:
                            raise RuntimeError(raw.get('error') or 'SSH 已连接，但未返回可解析的节点指标')
                        snap['stats'] = rows[-1]; snap['resource_ok'] = True
                        if need_snapshot:
                            snap['sampled_at'] = time.time()
                            snap['disk'] = rows[-1].get('disk') if isinstance(rows[-1].get('disk'), dict) else {}
                            if need_top:
                                snap['cpu_top'] = rows[-1].get('cpu_top') or []
                                snap['procs'] = rows[-1].get('procs') or []
                            snap['resources_at'] = snap['sampled_at']
                        successful.add(mid)
                        store = getattr(self.api, '_queue_store', None)
                        if store:
                            try:
                                store.save_machine_sample(region, role, {
                                    key: self._node_metric_value(snap['stats'], key)
                                    for key in ('cpu', 'mem', 'disk', 'swap', 'load1')
                                })
                            except Exception:
                                traceback.print_exc()
                    except Exception as exc:
                        connected = bool(raw.get('ssh_connected'))
                        stage = 'parse' if raw.get('ok') and not rows else ('command' if connected else 'connect')
                        prefix = '指标解析：' if stage == 'parse' else ('资源命令：' if connected else 'SSH 连接：')
                        errors.append({'machine_id': mid, 'node': self._node_machine_name(machine), 'region': region,
                                       'stage': stage, 'ssh_connected': connected,
                                       'error': (prefix + str(exc))[:240]})
                if need_docker:
                    raw = {}
                    try:
                        raw = self.api._quick_shell_on_machine(region, machine, "docker ps -a --no-trunc --format '{{json .}}'", ctx, step='monitor-alert-docker', timeout=25)
                        if not raw.get('ok'):
                            raise RuntimeError(raw.get('error') or 'Docker 状态采集失败')
                        snap['containers'] = self._node_json_lines(raw.get('output')); snap['docker_ok'] = True
                        snap['containers_at'] = time.time(); successful.add(mid)
                        if need_docker_details:
                            try:
                                stats_raw = self.api._quick_shell_on_machine(
                                    region, machine, "docker stats --no-stream --format '{{json .}}'", ctx,
                                    step='monitor-alert-docker-stats', timeout=20,
                                )
                                if stats_raw.get('ok'):
                                    snap['container_stats'] = self._node_json_lines(stats_raw.get('output'))
                            except Exception:
                                snap['container_stats'] = []
                    except Exception as exc:
                        connected = bool(raw.get('ssh_connected'))
                        errors.append({'machine_id': mid, 'node': self._node_machine_name(machine), 'region': region,
                                       'stage': 'command' if connected else 'connect', 'ssh_connected': connected,
                                       'error': (('Docker 命令：' if connected else 'SSH 连接：') + str(exc))[:240]})
                deploy_role = str(machine.get('deploy_role') or machine.get('role') or '').lower()
                if need_swarm and ('manager' in deploy_role or deploy_role in ('mgr', 'master')):
                    for service in swarm_services:
                        ir = {}; pr = {}; nr = {}; sr = {}
                        try:
                            inspect_cmd = f"docker service inspect {service} --format '{{{{json .}}}}'"
                            ir = self.api._quick_shell_on_machine(region, machine, inspect_cmd, ctx, step='monitor-alert-swarm', timeout=25)
                            docs = self._node_json_lines(ir.get('output') if ir.get('ok') else '')
                            if not ir.get('ok') or not docs:
                                raise RuntimeError(ir.get('error') or f'未找到 Swarm 服务 {service}')
                            doc = docs[-1]; spec = doc.get('Spec') or {}; task = spec.get('TaskTemplate') or {}
                            container = task.get('ContainerSpec') or {}; update = doc.get('UpdateStatus') or {}
                            ps_cmd = f"docker service ps {service} --no-trunc --format '{{{{json .}}}}'"
                            pr = self.api._quick_shell_on_machine(region, machine, ps_cmd, ctx, step='monitor-alert-swarm-tasks', timeout=25)
                            if not pr.get('ok'):
                                raise RuntimeError(pr.get('error') or '无法读取 Swarm 任务')
                            sr = self.api._quick_shell_on_machine(region, machine, "docker service ls --format '{{json .}}'", ctx, step='monitor-alert-swarm-services', timeout=25)
                            nr = self.api._quick_shell_on_machine(region, machine, "docker node ls --format '{{json .}}'", ctx, step='monitor-alert-swarm-nodes', timeout=25)
                            service_rows = self._node_json_lines(sr.get('output') if sr.get('ok') else '')
                            node_rows = self._node_json_lines(nr.get('output') if nr.get('ok') else '')
                            task_rows = self._node_json_lines(pr.get('output'))
                            task_rows = [row for row in task_rows if row.get('ID') or row.get('Name')]
                            task_signature = sorted(
                                f"{row.get('ID') or row.get('Name')}|{row.get('Image') or ''}"
                                for row in task_rows if str(row.get('DesiredState') or '').lower() == 'running'
                            )
                            listed_service = next((row for row in service_rows if str(row.get('Name') or '') == service), {})
                            replicas_text = str(listed_service.get('Replicas') or '')
                            replica_match = re.fullmatch(r'\s*(\d+)\s*/\s*(\d+)\s*', replicas_text)
                            actual_replicas = int(replica_match.group(1)) if replica_match else None
                            desired_replicas = int(replica_match.group(2)) if replica_match else None
                            running_tasks = sum(
                                1 for row in task_rows
                                if str(row.get('DesiredState') or '').lower() == 'running'
                                and str(row.get('CurrentState') or '').lower().startswith('running')
                            )
                            if actual_replicas is None:
                                actual_replicas = running_tasks
                            if desired_replicas is None:
                                mode = spec.get('Mode') or {}
                                replicated = mode.get('Replicated') if isinstance(mode, dict) else None
                                desired_replicas = replicated.get('Replicas') if isinstance(replicated, dict) else None
                            service_status = doc.get('ServiceStatus') if isinstance(doc.get('ServiceStatus'), dict) else {}
                            if desired_replicas is None and service_status.get('DesiredTasks') is not None:
                                desired_replicas = int(service_status.get('DesiredTasks') or 0)
                            if not replica_match and service_status.get('RunningTasks') is not None:
                                actual_replicas = int(service_status.get('RunningTasks') or 0)
                            snap['swarm'][service] = {
                                'image': str(container.get('Image') or ''),
                                'spec_version': (doc.get('Version') or {}).get('Index'),
                                'update_state': str(update.get('State') or ''),
                                'task_sig': '|'.join(task_signature),
                                'replicas_text': replicas_text or (f'{actual_replicas}/{desired_replicas}' if desired_replicas is not None else ''),
                                'replicas_actual': actual_replicas, 'replicas_desired': desired_replicas,
                                'running_tasks': running_tasks,
                                'tasks': task_rows[:50], 'nodes': node_rows[:50],
                            }
                            snap['swarm_snapshot'] = {
                                'nodes': node_rows[:50], 'services': service_rows[:100],
                                'tasks': task_rows[:100], 'active': True,
                            }
                            snap['swarm_at'] = time.time()
                            successful.add(mid)
                        except Exception as exc:
                            connected = bool(ir.get('ssh_connected') or pr.get('ssh_connected') or nr.get('ssh_connected') or sr.get('ssh_connected'))
                            errors.append({'machine_id': mid, 'node': self._node_machine_name(machine), 'region': region,
                                           'stage': 'command' if connected else 'connect', 'ssh_connected': connected,
                                           'error': (('Swarm 命令：' if connected else 'SSH 连接：') + str(exc))[:240]})
                snapshots[mid] = snap

            if snapshot_swarm_rules:
                need_top = any(r.get('snapshot_top') is not False for r in snapshot_swarm_rules)
                need_docker_details = any(r.get('snapshot_docker') is not False for r in snapshot_swarm_rules)
                task_node_names = set()
                for manager_snapshot in snapshots.values():
                    for service_name in (str(r.get('service_name') or '').strip() for r in snapshot_swarm_rules):
                        service_snapshot = (manager_snapshot.get('swarm') or {}).get(service_name) or {}
                        for task_row in service_snapshot.get('tasks') or []:
                            node_name = str(task_row.get('Node') or task_row.get('node') or '').strip().lower()
                            if node_name:
                                task_node_names.add(node_name)
                task_node_ids = set()
                for mid, (_, candidate_machine) in all_machines.items():
                    if any(self._node_task_matches_machine(name, candidate_machine) for name in task_node_names):
                        task_node_ids.add(mid)
                for mid in sorted(task_node_ids)[:200]:
                    region, machine = all_machines[mid]
                    role = str(machine.get('role') or '')
                    existing_snapshot = snapshots.get(mid) or {}
                    if ('disk' in existing_snapshot and (not need_top or 'cpu_top' in existing_snapshot)
                            and (not need_docker_details or 'container_stats' in existing_snapshot)):
                        continue
                    raw_stats = {}; raw_docker = {}
                    try:
                        ctx = self.api._resolve_deploy_targets(region, [role], machine_sessions=sessions, user_id=user_id)
                        raw_stats = self.api._quick_shell_on_machine(
                            region, machine, self.api._ssh_mgr._node_stats_cmd('alert' if need_top else 'alert_basic'), ctx,
                            step='monitor-alert-swarm-node-snapshot', timeout=30, interactive_root=False,
                        )
                        stat_rows = self._node_json_lines(raw_stats.get('output') if raw_stats.get('ok') else '')
                        if not raw_stats.get('ok') or not stat_rows:
                            raise RuntimeError(raw_stats.get('error') or '未返回节点资源快照')
                        raw_docker_stats = {}
                        if need_docker_details:
                            raw_docker = self.api._quick_shell_on_machine(
                                region, machine, "docker ps -a --no-trunc --format '{{json .}}'", ctx,
                                step='monitor-alert-swarm-node-docker', timeout=25,
                            )
                            if raw_docker.get('ok'):
                                try:
                                    raw_docker_stats = self.api._quick_shell_on_machine(
                                        region, machine, "docker stats --no-stream --format '{{json .}}'", ctx,
                                        step='monitor-alert-swarm-node-docker-stats', timeout=20,
                                    )
                                except Exception:
                                    pass
                        stat = stat_rows[-1]; captured_at = time.time()
                        snapshots[mid] = {**existing_snapshot,
                            'stats': stat, 'resource_ok': True,
                            'disk': stat.get('disk') if isinstance(stat.get('disk'), dict) else {},
                            'cpu_top': stat.get('cpu_top') if isinstance(stat.get('cpu_top'), list) else [],
                            'procs': stat.get('procs') or [],
                            'containers': self._node_json_lines(raw_docker.get('output')) if raw_docker.get('ok') else existing_snapshot.get('containers'),
                            'docker_ok': bool(raw_docker.get('ok') or existing_snapshot.get('docker_ok')),
                            'container_stats': self._node_json_lines(raw_docker_stats.get('output')) if raw_docker_stats.get('ok') else [],
                            'sampled_at': captured_at, 'resources_at': captured_at,
                            'containers_at': time.time() if raw_docker.get('ok') else existing_snapshot.get('containers_at'),
                        }
                    except Exception as exc:
                        connected = bool(raw_stats.get('ssh_connected') or raw_docker.get('ssh_connected'))
                        errors.append({'machine_id': mid, 'node': self._node_machine_name(machine), 'region': region,
                                       'stage': 'snapshot', 'ssh_connected': connected,
                                       'error': ('Swarm 部署节点快照：' + str(exc))[:240]})

        state = node.get('runtime_state') if isinstance(node.get('runtime_state'), dict) else {}
        conditions = state.get('conditions') if isinstance(state.get('conditions'), dict) else {}
        swarm_state = state.get('swarm') if isinstance(state.get('swarm'), dict) else {}
        previous_active = state.get('active_alerts') if isinstance(state.get('active_alerts'), dict) else {}
        now_ts = time.time(); hits = []; observed_conditions = set(); observed_values = {}; observed_truth = {}
        diagnostics = []
        mon['_alert_diagnostics'] = diagnostics
        if not pool:
            for error in errors:
                if error.get('stage') == 'connect' and '会话' in error.get('error', ''):
                    snapshots.setdefault(error['machine_id'], {})['session_error'] = '堡垒机会话不可用，请检查会话申请结果'
        blocked = self._session_outages(user_id, pool, cfg, all_machines, target_ids, rules, rule_targets,
                                         snapshots, state, now_ts)
        successful.difference_update(blocked)
        window = getattr(pool, 'alert_window', None)
        replay = window is not None and (node.get('auto') or {}).get('mode', 'interval') == 'interval'
        checkpoints = state.get('sample_checks') or {}
        next_checks = {}
        observation_times = {}
        recovery_frames = {}
        if replay:
            from backend.alert_samples import evaluate, HORIZON
            resource_ids = {mid for rule in rules if rule.get('type', 'resource') == 'resource'
                            for mid in rule_targets.get(str(rule.get('id') or ''), ())}
            pairs = {mid: (all_machines[mid][0], str(all_machines[mid][1]['role'])) for mid in resource_ids}
            batches = window.read(pool.store, pairs, state.get('sample_cursors') or {}, now_ts)
            cursors = {}
            for mid, rows in batches.items():
                outage = state['session_outages'].get(mid)
                if outage:
                    rows = batches[mid] = {at: point for at, point in rows.items()
                                           if mid not in blocked and at >= outage.get('restored', now_ts)}
                snap = snapshots.get(mid) or {}
                stamp = snap.get('sampled_at')
                if stamp and snap.get('resource_ok'):
                    rows[stamp] = snap['stats']
                cursors[mid] = max(rows, default=(state.get('sample_cursors') or {}).get(mid, 0))
            state['sample_cursors'] = cursors
        resource_timers = set()
        service_timers = set()
        retired_services = set()
        docker_failures = state.setdefault('docker_read_failures', {})
        docker_watches = set()

        def condition_key(rule_id, kind, subject, metric=''):
            return f'{rule_id}:{kind}:{subject}:{metric}'

        def mature(key: str, truth: bool, duration: float) -> bool:
            if not truth:
                conditions.pop(key, None); return False
            since = float(conditions.get(key) or now_ts)
            conditions[key] = since
            return now_ts - since >= max(0.0, duration)

        def group_meta(rule: dict, ids: set) -> tuple[str, str]:
            gid = str(rule.get('group_id') or '')
            group = next((g for g in (node.get('groups') or []) if str((g or {}).get('id') or '') == gid), None)
            name = str((group or {}).get('name') or '全部大区机器')
            regions = sorted({all_machines[mid][0] for mid in ids if mid in all_machines})
            return name, ' / '.join(regions)

        for rule in rules:
            rid = str(rule.get('id') or '')
            ids = rule_targets.get(rid, set())
            group_name, region_name = group_meta(rule, ids)
            kind = str(rule.get('type') or 'resource')
            duration = max(0.0, float(rule.get('duration_sec') or 0)) if kind != 'resource' else 0
            aggregate = str(rule.get('aggregate') or 'any')
            if kind == 'heartbeat':
                timeout = max(30.0, duration)
                for mid in sorted(ids):
                    region, machine = all_machines[mid]
                    session = rule.get('_session_incident')
                    if not session and (mid in blocked or (region, str(machine.get('role') or '')) not in heartbeat_pairs):
                        continue
                    snap = snapshots.get(mid) or {}
                    outage = state['session_outages'].get(mid) if session else None
                    valid = snap.get('resource_ok') or (session and not pool and (snap.get('docker_ok') or snap.get('swarm')))
                    if session and mid not in blocked and not valid:
                        continue
                    stamp = outage['since'] if session and mid in blocked else snap.get('sampled_at')
                    if not stamp:
                        continue
                    age = max(0, now_ts - stamp)
                    key = condition_key(rid, kind, mid)
                    if valid:
                        observed_conditions.add(key)
                        observed_truth[key] = False
                        observed_values[key] = '采样已恢复'
                        observation_times[key] = stamp
                        continue
                    if age < timeout:
                        continue
                    renewing = self._heartbeat_renewing(mid, region, machine, stamp, now_ts)
                    if renewing and age < timeout + 120:
                        continue
                    reason = snap.get('collection_error') or (
                        '堡垒机会话续期等待超时，仍未收到服务器采样' if renewing else '未收到新采样，请检查采集服务和连接')
                    if session:
                        reason = outage['reason']
                        observed_truth[key] = True
                        if key in previous_active:
                            # Keep the incident active without creating another check-history entry.
                            # A failed delivery still needs the normal per-account retry path.
                            notice = (state.get('notification_state') or {}).get('session|' + mid) or {}
                            if not notice.get('retry_after'):
                                continue
                    hits.append({'id': rid, 'rule': rule, 'kind': kind, 'machine_id': mid,
                                 'group': group_name, 'node': self._node_machine_name(machine), 'region': region,
                                 'metric': 'heartbeat', 'event': '堡垒机会话断联' if session else '节点采集心跳中断',
                                 'value': (f'采集中断 {int(age)} 秒' if session else f'最后成功采样距今 {int(age)} 秒'),
                                 'threshold': f'{timeout:g} 秒未收到有效采样',
                                 'status': reason,
                                 '_condition_key': key, '_recovery_track': True})
            elif kind == 'resource':
                metric = str(rule.get('metric') or 'cpu')
                levels = self._resource_alert_levels(rule)
                if not levels:
                    continue
                layered = isinstance(rule.get('alert_levels'), list)
                values = {}
                for mid in ids:
                    value = self._node_metric_value((snapshots.get(mid) or {}).get('stats') or {}, metric)
                    if value is not None and math.isfinite(value):
                        values[mid] = float(value)
                if aggregate == 'any':
                    subjects = [(mid, [values[mid]] if mid in values else [], mid in values) for mid in sorted(ids)]
                else:
                    subjects = [('group', list(values.values()), bool(ids) and len(values) == len(ids))]
                for mid, samples, complete in subjects:
                    if (aggregate == 'any' and mid in blocked) or (aggregate != 'any' and ids & blocked):
                        continue
                    active_key = (condition_key(rid, 'resource', mid, metric) if aggregate == 'any'
                                  else condition_key(rid, 'resource_group', metric, aggregate))
                    previous = previous_active.get(active_key) or {}
                    previous_level = previous.get('alert_tier') if isinstance(previous, dict) else None
                    current = sum(samples) / len(samples) if samples else 0
                    selected = None
                    any_true = False
                    recovery_value = current
                    peak_frame = None
                    if replay:
                        members = [mid] if aggregate == 'any' else sorted(ids)
                        signature = [(t['alert_level'], t['op'], t['threshold'], t['duration_sec']) for t in levels]
                        fingerprint = json.dumps([signature, members], separators=(',', ':'))
                        checkpoint = checkpoints.get(active_key) or {}
                        if checkpoint.get('signature') != fingerprint:
                            # Don't replay data from before a changed threshold or group.
                            since = (max((max(batches.get(m, {}), default=0) for m in members), default=0) - 1
                                     if checkpoint else now_ts - min(HORIZON, max(60, int((node.get('auto') or {}).get('interval_min') or 1) * 60)))
                            checkpoint = {'signature': fingerprint, 'at': since}
                        next_checks[active_key] = checkpoint
                        peak, final = evaluate(members, batches, metric, levels, aggregate, self._node_rule_hit,
                                               self._node_metric_value, checkpoint, now_ts, diagnostics, active_key)
                        if not final:
                            if not complete:
                                diagnostics.append(f'{active_key} 缺少有效采样')
                            continue
                        any_true, recovery_value, last_at, last_frame = final
                        complete = True
                        if peak:
                            _, tier, value, sampled, peak_frame = peak
                            if any_true or not previous or (previous_level and peak[0][0] <
                                    next((i for i, t in enumerate(levels) if t['alert_level'] == previous_level), len(levels))):
                                selected = (tier, value)
                    else:
                        for tier in levels:
                            level, threshold, op = tier['alert_level'], tier['threshold'], tier['op']
                            tier_value = current
                            if aggregate == 'all':
                                edge = min if str(op).lower().startswith('g') else max
                                tier_value = edge(samples, default=0)
                                truth = complete and all(self._node_rule_hit(v, op, threshold) for v in samples)
                            else:
                                truth = complete and self._node_rule_hit(tier_value, op, threshold)
                            if level == (previous_level or levels[0]['alert_level']):
                                recovery_value = tier_value
                            any_true = any_true or truth
                            timer_key = f'{rid}:{mid}'
                            if layered:
                                timer_key = (f'{rid}:resource-tier:{mid}:{metric}:{aggregate}:{level}:'
                                             f"{op}:{threshold}:{tier['duration_sec']}")
                                resource_timers.add(timer_key)
                            ready = mature(timer_key, truth, tier['duration_sec'])
                            if ready and selected is None:
                                selected = (tier, tier_value)
                    if complete:
                        observed_conditions.add(active_key)
                        observed_values[active_key] = recovery_value
                        observed_truth[active_key] = any_true
                        if not any_true:
                            if replay:
                                recovery_frames[active_key] = (last_at, last_frame)
                            else:
                                targets = [mid] if aggregate == 'any' else ids
                                observation_times[active_key] = min(
                                    snapshots[m].get('sampled_at') or 0 for m in targets)
                    if selected is None:
                        continue
                    tier, current = selected
                    if aggregate == 'any':
                        region, machine = all_machines[mid]
                        node_name = self._node_machine_name(machine)
                        event_prefix, status = '', '持续达到阈值'
                        machines = {}
                    else:
                        region, node_name = region_name, f'{group_name}（{len(samples)} 台）'
                        event_prefix = '全部机器' if aggregate == 'all' else '分组平均'
                        status, machines = '组合条件持续成立', {'machine_ids': sorted(ids)}
                    hit = {'id': rid, 'rule': tier, 'kind': kind, 'machine_id': mid, **machines,
                           'group': group_name, 'node': node_name, 'region': region, 'metric': metric,
                           'event': event_prefix + NODE_FIELD_LAB.get(metric, metric) + '达到阈值',
                           'value': round(current, 2), 'threshold': tier['threshold'], 'status': status,
                           '_condition_key': active_key, '_recovery_track': True}
                    if peak_frame:
                        hit['_sample_frame'] = peak_frame
                        hit['_sample_at'] = sampled
                        if not tier['duration_sec']:
                            hit['status'] = '已触发'
                        if not any_true:
                            hit['_closed_frame'] = last_frame
                            hit['_closed_at'] = last_at
                    if layered:
                        hit['alert_tier'] = tier['alert_level']
                    hits.append(hit)
            elif kind in ('docker_service', 'swarm_restart') and rule.get('service_name') == '*':
                # Scope by machine as different data centers often use identical service names.
                for mid, scope, store, identity, known, fixed in self._service_scopes(
                        rule, ids, all_machines, snapshots, node):
                    region, machine = all_machines[mid]
                    snap = snapshots.get(mid) or {}
                    subject = 'machine:' + mid if kind == 'swarm_restart' and rule.get('_dynamic') else mid
                    ignored = set((node.get('service_exclusions') or {}).get(scope, []))
                    if kind == 'swarm_restart' and not fixed and self._service_snapshot_ready(kind, snap):
                        # A verified empty list is a sample too. Polling the same
                        # cached frame must not turn it into a second observation.
                        learned = state.setdefault(store, {})
                        initial = state.setdefault('swarm_initial_samples', {})
                        if identity not in learned:
                            learned[identity] = sorted({row.get('name') or row.get('Name')
                                                        for row in snap['swarm_snapshot']['services']} - ignored)
                            initial[identity] = snap.get('swarm_at') or 0
                        if identity in initial:
                            if (snap.get('swarm_at') or 0) <= initial[identity]:
                                continue
                            initial.pop(identity)
                    if fixed or ignored:
                        for old_key, old in previous_active.items():
                            service = old.get('service') if isinstance(old, dict) else None
                            if (service and service != '@docker' and (service in ignored or fixed and service not in known)
                                    and old_key == condition_key(rid, kind, subject, service)):
                                retired_services.add(old_key)
                    discovered = set(known)
                    for service, down, value, expectation in self._pool_services(kind, snap, known):
                        if service != '@docker':
                            if service in ignored or fixed and service not in known:
                                continue
                            discovered.add(service)
                        key = condition_key(rid, kind, subject, service)
                        observed_conditions.add(key)
                        observed_truth[key] = down
                        observed_values[key] = value
                        observation_times[key] = (snap.get('swarm_at') if kind == 'swarm_restart' else
                                                  snap.get('containers_at') or snap.get('resources_at'))
                        service_timers.add(key)
                        if service == '@docker':
                            docker_watches.add(key)
                            at = snap.get('resources_at') or snap.get('containers_at')
                            if not down:
                                docker_failures.pop(key, None)
                                conditions.pop(key, None)
                                continue
                            if not at:
                                continue
                            failure = docker_failures.get(key)
                            if not failure or at - failure['last'] > pool.detail_fresh_seconds:
                                failure = docker_failures[key] = {'start': at, 'last': at}
                            failure['last'] = max(failure['last'], at)
                            if at <= failure['start'] or at - failure['start'] < duration:
                                diagnostics.append(f'{region} {machine.get("role")} {value}，等待下一次独立采样确认')
                                continue
                        elif not mature(key, down, duration):
                            continue
                        event = 'Docker 服务离线' if kind == 'docker_service' else 'Swarm 副本数异常'
                        if kind == 'swarm_restart' and value == '未找到服务':
                            event = 'Swarm 服务未找到'
                        if kind == 'docker_service' and value in ('健康检查失败', '未找到容器', '已停止'):
                            event = {'健康检查失败': 'Docker 健康检查失败', '未找到容器': 'Docker 容器未找到',
                                     '已停止': 'Docker 容器已停止'}[value]
                        if service == '@docker':
                            event = 'Docker 资源采集异常，容器运行状态未知'
                        hits.append({'id': rid, 'rule': rule, 'kind': kind, 'machine_id': mid,
                                     'machine_ids': [mid], 'group': group_name, 'region': region,
                                     'node': self._node_machine_name(machine), 'service': service,
                                     'event': event, 'value': value, 'threshold': expectation, 'status': event,
                                     '_condition_key': key, '_recovery_track': True})
                    if discovered and not fixed:
                        state.setdefault(store, {})[identity] = sorted(discovered)
            elif kind == 'docker_service':
                service = str(rule.get('service_name') or '').strip()
                if not service:
                    continue
                valid_ids = {mid for mid in ids if not self._docker_read_error(snapshots.get(mid) or {})}
                down = []
                for mid in valid_ids:
                    rows = (snapshots.get(mid) or {}).get('containers') or []
                    matches = [row for row in rows if self._node_container_matches(row, service)]
                    online = any(str(row.get('State') or '').lower() == 'running' or str(row.get('Status') or '').lower().startswith('up ') or str(row.get('Status') or '').lower() == 'up' for row in matches)
                    if not online:
                        down.append(mid)
                if rule.get('_dynamic'):
                    offline = set(down)
                    for mid in sorted(valid_ids):
                        key = condition_key(rid, kind, mid, service)
                        observed_conditions.add(key)
                        observed_truth[key] = mid in offline
                        snap = snapshots[mid]
                        observation_times[key] = snap.get('containers_at') or snap.get('resources_at') or snap.get('sampled_at')
                        observed_values[key] = '离线' if mid in offline else '在线'
                        service_timers.add(key)
                        if mature(key, mid in offline, duration):
                            region, machine = all_machines[mid]
                            hits.append({'id': rid, 'rule': rule, 'kind': kind, 'machine_id': mid,
                                         'machine_ids': [mid], 'group': group_name, 'region': region,
                                         'node': self._node_machine_name(machine), 'service': service,
                                         'event': 'Docker 服务离线', 'value': '离线', 'threshold': '服务应在线',
                                         'status': '持续离线', '_condition_key': key, '_recovery_track': True})
                    continue
                truth = bool(down) if aggregate != 'all' else bool(ids) and valid_ids == ids and len(down) == len(ids)
                active_key = condition_key(rid, 'docker_service', service)
                if ids and valid_ids == ids:
                    observed_conditions.add(active_key); observed_values[active_key] = len(down)
                    observed_truth[active_key] = truth
                    observation_times[active_key] = min(
                        snapshots[m].get('containers_at') or snapshots[m].get('resources_at')
                        or snapshots[m].get('sampled_at') or 0 for m in ids)
                if mature(f'{rid}:docker', truth, duration):
                    names = [self._node_machine_name(all_machines[mid][1]) for mid in down]
                    hits.append({'id': rid, 'rule': rule, 'kind': kind, 'machine_id': ','.join(down),
                                 'machine_ids': sorted(down), 'group': group_name,
                                 'node': '、'.join(names[:6]) + (f' 等 {len(names)} 台' if len(names) > 6 else ''), 'region': region_name,
                                 'service': service, 'event': 'Docker 服务离线', 'value': f'{len(down)} 台离线',
                                 'threshold': '服务应在线', 'status': '持续离线',
                                 '_condition_key': active_key, '_recovery_track': True})
            elif kind == 'swarm_restart':
                service = str(rule.get('service_name') or '').strip()
                for current_mid in sorted(ids):
                    scope_key = json.dumps([rid, current_mid, service], ensure_ascii=False)
                    snap = snapshots.get(current_mid) or {}
                    current = ((snap.get('swarm') or {}).get(service)
                               or self._swarm_signal_from_snapshot(snap.get('swarm_snapshot'), service))
                    if not current:
                        continue
                    active_key = condition_key(scope_key, 'swarm_replicas', service)
                    cluster = (snapshots.get(current_mid) or {}).get('swarm_snapshot')
                    if isinstance(cluster, dict):
                        listed = next((row for row in (cluster.get('services') or [])
                                       if str(row.get('Name') or row.get('name') or '') == service), {})
                        if not current.get('replicas_text'):
                            current['replicas_text'] = str(listed.get('Replicas') or listed.get('replicas') or '')
                        match = re.fullmatch(r'\s*(\d+)\s*/\s*(\d+)\s*', str(current.get('replicas_text') or ''))
                        if match:
                            current.setdefault('replicas_actual', int(match.group(1)))
                            current.setdefault('replicas_desired', int(match.group(2)))
                        task_rows = [row for row in (cluster.get('tasks') or [])
                                     if str(row.get('service') or '') == service]
                        if task_rows and not current.get('tasks'):
                            current['tasks'] = task_rows[:50]
                        if not current.get('nodes'):
                            current['nodes'] = (cluster.get('nodes') or [])[:50]
                    desired = current.get('replicas_desired')
                    actual = current.get('replicas_actual')
                    if desired is not None and actual is not None:
                        degraded = int(actual) < int(desired)
                        observed_conditions.add(active_key); observed_values[active_key] = current.get('replicas_text') or f'{actual}/{desired}'
                        observed_truth[active_key] = degraded
                        snap = snapshots[current_mid]
                        observation_times[active_key] = snap.get('swarm_at') or snap.get('sampled_at')
                    else:
                        degraded = False
                    previous = swarm_state.get(scope_key) if isinstance(swarm_state.get(scope_key), dict) else {}
                    changed_spec = bool(previous) and (previous.get('image') != current.get('image') or previous.get('spec_version') != current.get('spec_version'))
                    suppress_until = float(previous.get('suppress_until') or 0)
                    exclude_version_change = rule.get('exclude_version_change') is not False
                    update_in_progress = current.get('update_state') in ('updating', 'paused', 'rollback_started', 'rollback_paused')
                    if exclude_version_change and (changed_spec or update_in_progress):
                        suppress_until = now_ts + 900
                    unexpected = (bool(previous.get('task_sig')) and previous.get('task_sig') != current.get('task_sig')
                                  and (not exclude_version_change or now_ts >= suppress_until))
                    swarm_state[scope_key] = {**current, 'suppress_until': suppress_until, 'seen_at': now_ts}
                    if degraded or unexpected:
                        region, machine = all_machines[current_mid]
                        task_node_names = {str(row.get('Node') or row.get('node') or '').strip().lower()
                                           for row in (current.get('tasks') or []) if str(row.get('Node') or row.get('node') or '').strip()}
                        related_ids = []
                        for mid in ids:
                            candidate_machine = all_machines[mid][1]
                            if all_machines[mid][0] == region and any(self._node_task_matches_machine(name, candidate_machine) for name in task_node_names):
                                related_ids.append(mid)
                        hits.append({'id': rid, 'rule': rule, 'kind': kind, 'machine_id': current_mid, 'group': group_name,
                                     'machine_ids': sorted(related_ids or [current_mid]), 'node': self._node_machine_name(machine), 'region': region, 'service': service,
                                     'event': 'Swarm 副本不足' if degraded else 'Swarm 非版本变更重启',
                                     'value': current.get('replicas_text') if degraded else '运行任务集合发生变化',
                                     'threshold': f"期望 {desired} 个运行副本" if degraded else '版本 / Spec 未变化',
                                     'status': '副本低于期望数' if degraded else '检测到异常重启',
                                     '_condition_key': active_key if degraded else '',
                                     '_recovery_track': bool(degraded), '_swarm_current': current})

        state['docker_read_failures'] = {k: v for k, v in docker_failures.items() if k in docker_watches}
        if replay:
            state['sample_checks'] = next_checks
        rules_by_id = {str(rule.get('id') or ''): rule for rule in rules}
        for timer in list(conditions):
            if ':resource-tier:' in timer and timer not in resource_timers:
                conditions.pop(timer, None)
            elif (':docker_service:' in timer or ':swarm_restart:' in timer) and timer not in service_timers:
                conditions.pop(timer, None)
        active_now = {}
        for hit in hits:
            if (hit.get('rule') or {}).get('_dynamic'):
                code = hit.get('region')
                hit['group'] = str(((cfg.get('regions') or {}).get(code) or {}).get('name') or code or '大区未知')
            key = hit.get('_condition_key')
            if key and hit.get('_recovery_track'):
                active_now[key] = hit
        recoveries = []
        active_next = {}
        checked_at = _now_str()
        for key, hit in active_now.items():
            previous = previous_active.get(key)
            previous = previous if isinstance(previous, dict) else {}
            same_level = previous.get('alert_tier') == hit.get('alert_tier')
            hit['triggered_at'] = ((previous.get('triggered_at') if same_level else '') or
                                   self._node_snapshot_time(hit.get('_sample_at')) or checked_at)
            active_next[key] = {k: v for k, v in hit.items() if not k.startswith('_') and k != 'rule'}
            active_next[key]['rule_id'] = str((hit.get('rule') or {}).get('id') or hit.get('id') or '')
            active_next[key]['condition_key'] = key
        # Short excursions can begin and end inside one collection batch.
        closed = {key: active_next.pop(key) for key, hit in active_now.items() if hit.get('_closed_frame')}
        for key in closed:
            active_now.pop(key)
        for key, previous in {**previous_active, **closed}.items():
            if key in active_now:
                continue
            if not isinstance(previous, dict):
                continue
            rule_id = str(previous.get('rule_id') or previous.get('id') or '')
            rule = rules_by_id.get(rule_id)
            if not rule:
                continue
            if rule.get('type') == 'swarm_restart':
                mid = str(previous.get('machine_id') or '')
                service = previous.get('service')
                if rule.get('service_name') == '*':
                    subject = 'machine:' + mid if rule.get('_dynamic') else mid
                    expected = condition_key(rule_id, 'swarm_restart', subject, service)
                else:
                    scope_key = json.dumps([rule_id, mid, service], ensure_ascii=False)
                    expected = condition_key(scope_key, 'swarm_replicas', service)
                if key != expected or mid not in rule_targets.get(rule_id, set()):
                    # Legacy region incidents have no reliable machine attribution.
                    continue
            if key in retired_services:
                retired = {**previous, 'rule': rule}
                notification_state = state.get('notification_state') or {}
                notification_state.pop(self._node_notification_key(retired), None)
                continue
            if rule.get('_dynamic') and not set(previous.get('machine_ids') or [previous.get('machine_id')]).intersection(rule_targets.get(rule_id, set())):
                continue
            if key in observed_conditions and observed_truth.get(key) is False:
                wait = self._node_recovery_seconds(rule)
                if wait:
                    if key in next_checks:
                        # Replay accounts for every point, including relapses between ticks.
                        check = next_checks[key]
                        stamp = check['at']
                        if (now_ts - stamp > pool.fresh_seconds or
                                not all((snapshots.get(m) or {}).get('resource_ok') for m in recovery_frames[key][1])):
                            check.pop('normal_since', None)
                            active_next[key] = previous
                            diagnostics.append(f'{key} 等待新的有效采样确认恢复')
                            continue
                        since = check['normal_since']
                        if key in closed:
                            # A delayed batch must not dispatch both messages together.
                            previous['recovery_floor'] = now_ts
                        since = max(since, previous.get('recovery_floor', 0))
                    else:
                        stamp = observation_times.get(key) or 0
                        last = previous.get('normal_last', 0)
                        since = previous.get('normal_since', stamp)
                        # Service and heartbeat checks can run less often than raw CPU samples.
                        interval = max(1, int((node.get('auto') or {}).get('interval_min') or 1)) * 60
                        if stamp < last:
                            active_next[key] = previous
                            continue
                        if stamp - last > interval * 2 + 5:
                            since = stamp
                        if stamp > 0:
                            previous.update(normal_since=since, normal_last=stamp)
                    elapsed = max(0, stamp - since)
                    if not stamp or elapsed < wait:
                        active_next[key] = previous
                        diagnostics.append(f'{key} 恢复确认中，连续正常 {int(elapsed)}/{wait} 秒')
                        if key in next_checks:
                            for member in recovery_frames[key][1]:
                                window.remind(pairs[member], 'recovery:' + key, since + wait)
                        continue
                restored = dict(previous)
                for field in ('normal_since', 'normal_last', 'recovery_floor'):
                    restored.pop(field, None)
                if restored.get('alert_tier'):
                    level = restored['alert_tier']
                    rule = next((tier for tier in self._resource_alert_levels(rule)
                                 if tier['alert_level'] == level), {**rule, 'alert_level': level})
                restored['rule'] = rule
                restored_value = observed_values.get(key, restored.get('value'))
                if restored.get('kind') == 'resource' and isinstance(restored_value, (int, float)):
                    restored_value = round(restored_value, 2)
                restored['value'] = restored_value
                restored['event'] = (NODE_FIELD_LAB.get(restored.get('metric'), restored.get('metric') or '资源') + '恢复正常'
                                     if restored.get('kind') == 'resource' else
                                     {'docker_service': 'Docker 服务已恢复', 'heartbeat': '节点采集心跳已恢复'}
                                     .get(restored.get('kind'), 'Swarm 服务副本已恢复'))
                if restored.get('service') == '@docker':
                    restored['event'] = 'Docker 采集已恢复'
                if rule.get('_session_incident'):
                    restored['event'] = '堡垒机会话采集已恢复'
                restored['status'] = '恢复正常'; restored['recovery'] = True
                if key in recovery_frames:
                    sampled, frame = recovery_frames[key]
                    restored.update(_sample_frame=frame, _sample_at=sampled)
                recoveries.append(restored)
            else:
                # Missing or abnormal evidence cannot confirm recovery. Replay keeps
                # its own cursor so polling the same sample does not reset the timer.
                previous.pop('normal_since', None)
                previous.pop('normal_last', None)
                active_next[key] = previous

        state['conditions'] = conditions; state['swarm'] = swarm_state
        state['active_alerts'] = active_next
        self._active_alert_snapshots = {
            mid: {'machine': all_machines[mid], 'snapshot': snapshots.get(mid) or {}}
            for mid in (set(snapshots) | (set(batches) if replay else set())) if mid in all_machines
        }
        self._active_alert_cfg = cfg
        self._active_alert_sessions = sessions if isinstance(sessions, dict) else {}
        by_region = {}
        for mid, snap in snapshots.items():
            if mid in all_machines:
                by_region.setdefault(all_machines[mid][0], []).append(snap)
        for hit in hits + recoveries:
            hit['_snapshot_nodes'] = self._node_snapshot_nodes(hit)
            region = hit.get('region')
            manager = snapshots.get(str(hit.get('machine_id') or '')) or {}
            regional = [manager] if hit.get('kind') == 'swarm_restart' else by_region.get(region, [])
            cluster = manager if manager.get('swarm_snapshot') else next(
                (snap for snap in regional if snap.get('swarm_snapshot')), {})
            if cluster and not hit.get('_swarm_snapshot'):
                hit['_swarm_snapshot'] = cluster['swarm_snapshot']
                hit['_swarm_snapshot_at'] = cluster.get('swarm_at') or 0
            if not hit.get('_swarm_current') and hit.get('service'):
                for candidate in regional:
                    current = (candidate.get('swarm') or {}).get(hit['service'])
                    if current:
                        hit['_swarm_current'] = current
                        break
        node['runtime_state'] = state
        from backend.alert_history import resource_summary

        safe_hits = [{k: h.get(k) for k in ('id', 'kind', 'machine_id', 'machine_ids', 'group', 'node', 'region',
                                          'service', 'metric', 'event', 'value', 'threshold', 'status')} for h in hits]
        for item, hit in zip(safe_hits, hits):
            rule = hit.get('rule') or {}
            item['rule_name'] = rule.get('name') or '监控告警'
            item['alert_level'] = rule.get('alert_level') or 'normal'
            item['op'] = rule.get('op')
            item['duration_sec'] = rule.get('duration_sec')
            item['at'] = hit.get('triggered_at') or checked_at
            item['machines'] = [
                {'id': node['id'], 'stats': resource_summary(node.get('stats'))}
                for node in hit['_snapshot_nodes']
            ]
        safe_recoveries = [{k: h.get(k) for k in ('id', 'kind', 'machine_id', 'machine_ids', 'group', 'node', 'region',
                                                  'service', 'metric', 'event', 'value', 'threshold', 'status')} for h in recoveries]
        for item, hit in zip(safe_recoveries, recoveries):
            item['rule_name'] = (hit.get('rule') or {}).get('name') or '监控告警'
            item['alert_level'] = (hit.get('rule') or {}).get('alert_level') or 'normal'
        result = {'ok': not errors or bool(successful), 'alerts': len(hits), 'recoveries': len(recoveries), 'targets': len(target_ids),
                  'checked': len(successful), 'errors': errors[:100], 'at': checked_at, 'hits': safe_hits,
                  'recovered': safe_recoveries}
        hist = node.get('history') if isinstance(node.get('history'), list) else []
        hist.insert(0, result)
        node['history'] = hist[:50]; node['last_result'] = result; mon['node_alerts'] = node
        # Retry only failed recipients while a fresh sample still confirms recovery.
        # Do not count retries as additional recoveries in the check history.
        retries = []
        pending = state.get('service_recovery_pending') or {}
        for key, entry in list(pending.items()):
            rule = rules_by_id.get(entry.get('rule_id'))
            if (not rule or key in retired_services or observed_truth.get(key) is True
                    or now_ts > entry['expires'] or entry.get('kind') != rule.get('type')):
                pending.pop(key, None)
            elif observed_truth.get(key) is False and now_ts >= entry['retry_at']:
                retries.append(dict(entry['hit'], rule=rule, _retry_accounts=entry['accounts']))
        if hits or recoveries or retries:
            self._notify_node(user_id, mon, hits + recoveries + retries)
        try:
            self.api._L('WARN' if hits else ('ERROR' if errors and not successful else 'INFO'), '预警',
                        '后端监控告警检查', f'告警 {len(hits)} · 成功 {len(successful)}/{len(target_ids)}')
        except Exception:
            pass
        if diagnostics:
            from database.task_queue import current_run_log
            message = '；'.join(diagnostics[:28])[:1900]
            result['diagnostics'] = diagnostics[:50]
            log = current_run_log.get()
            if log:
                try:
                    log('info', message)
                except Exception:
                    LOG.exception('Cannot write node check diagnostics')
            LOG.info('node.alert_decisions %s', message)
        return result

    @staticmethod
    def _node_notification_item(hit: dict) -> tuple[str, str]:
        rule = hit.get('rule') or {}
        kind = str(hit.get('kind') or rule.get('type') or 'resource')
        region = str(hit.get('region') or '').strip()
        node = str(hit.get('node') or '').strip()
        target = ' · '.join(value for value in (region, node) if value) or str(hit.get('group') or '监控对象')
        event = str(hit.get('event') or '监控事件')
        value = str(hit.get('value') if hit.get('value') is not None else '—')
        threshold = str(hit.get('threshold') if hit.get('threshold') is not None else '—')
        if kind == 'resource':
            metric_key = str(hit.get('metric') or '').lower()
            metric = {'cpu': 'CPU', 'mem': '内存', 'disk': '磁盘', 'swap': 'Swap', 'load1': '系统负载'}.get(
                metric_key, NODE_FIELD_LAB.get(metric_key, metric_key or '资源指标'))
            if hit.get('metric') != 'load1' and value != '—' and not value.endswith('%'):
                value += '%'
            if hit.get('metric') != 'load1' and threshold != '—' and not threshold.endswith('%'):
                threshold += '%'
            detail = f'{metric} {value} · 阈值 {threshold}'
        else:
            detail = f'{event} · 当前 {value} · 阈值 {threshold}'
        status = str(hit.get('status') or '')
        if kind == 'resource' and hit.get('recovery') is not True and status in ('持续达到阈值', '组合条件持续成立'):
            status = '达到阈值'
        notice = alert_notice_style(rule.get('alert_level') or hit.get('alert_tier'), hit.get('recovery') is True)
        text = f'- {target} · {notice["phase"]} · {detail}' + (f' · {status}' if status else '')
        metric_name = metric if kind == 'resource' else str(hit.get('service') or event)
        shown = (AppScheduler._node_snapshot_percent_text(hit.get('value'))
                 if kind == 'resource' and hit.get('metric') != 'load1'
                 else str(hit.get('value') if hit.get('value') is not None else '—'))
        html = AppScheduler._node_alert_detail_row(target, '', metric_name, shown, notice)
        return text, html

    @staticmethod
    def _node_region_token(value) -> str:
        text = str(value or '').strip()
        return text.upper() if re.fullmatch(r'[A-Za-z]{2,6}', text) else text

    @staticmethod
    def _node_alert_detail_row(title, ip, label, value, notice: dict) -> str:
        color = notice.get('color') or '#B42D3E'
        cell = 'padding:8px 10px;border-bottom:1px solid #eef1f4;text-align:left;vertical-align:middle;font-size:13px;line-height:1.45;word-break:break-word'
        return ('<tr>'
                f'<td style="{cell};font-weight:600;color:#1f2937">{escape_html(title)}'
                + (f'<div style="font-weight:400;color:#8b95a1">{escape_html(ip)}</div>' if str(ip or '').strip() else '')
                + '</td>'
                f'<td style="{cell}"><span style="color:{color};font-weight:600">{escape_html(label)}</span></td>'
                f'<td style="{cell};font-weight:600;color:{color}">{escape_html(value)}</td>'
                '</tr>')

    @staticmethod
    def _ding_percent(value, places: int = 2) -> str:
        try:
            number = float(str(value).strip().removesuffix('%'))
        except (TypeError, ValueError):
            return ''
        if not math.isfinite(number):
            return ''
        return f'{number:.{places}f}%'

    @staticmethod
    def _ding_scope(group, region) -> str:
        text = str(group or '').strip()
        if text.endswith('组') and len(text) > 1:
            text = text[:-1]
        if not text or text == '全部大区机器':
            text = str(region or '').strip()
        return text or '监控'

    def _node_ding_score(self, hit: dict, node: dict) -> float:
        metric_key = str(hit.get('metric') or '').lower()
        raw = self._node_metric_value(node.get('stats') or {}, metric_key) if metric_key else None
        if raw is None:
            raw = node.get('alert_value')
        try:
            number = float(str(raw).strip().removesuffix('%'))
        except (TypeError, ValueError):
            return -1
        return number if math.isfinite(number) else -1

    def _node_ding_nodes(self, hit: dict) -> str:
        nodes = [node for node in (hit.get('_snapshot_nodes') or []) if isinstance(node, dict)]
        metric_key = str(hit.get('metric') or '').lower()
        kind = str(hit.get('kind') or (hit.get('rule') or {}).get('type') or 'resource')
        lines = []
        for node in sorted(nodes, key=lambda item: self._node_ding_score(hit, item), reverse=True):
            region = self._node_region_token(node.get('region') or hit.get('region'))
            name = str(node.get('role') or node.get('node') or '节点')
            label = ' · '.join(part for part in (region, name) if part)
            raw = self._node_metric_value(node.get('stats') or {}, metric_key) if metric_key else None
            if raw is None:
                raw = node.get('alert_value')
            if raw is None:
                raw = hit.get('value')
            if kind == 'resource' and metric_key not in ('', 'load1'):
                shown = self._ding_percent(raw, 2) or '—'
            elif metric_key == 'load1' and raw not in (None, ''):
                try:
                    shown = f'{float(raw):.2f}'
                except (TypeError, ValueError):
                    shown = str(raw)
            else:
                shown = '—' if raw in (None, '') else str(raw)
            lines.append(f'- {label}：**{shown}**')
        return '\n'.join(lines)

    @staticmethod
    def _node_ding_image_block(node: dict, url: str = '', region_fallback='') -> str:
        region = AppScheduler._node_region_token(node.get('region') or region_fallback)
        name = str(node.get('role') or node.get('node') or '节点')
        label = ' · '.join(part for part in (region, name) if part) or '节点'
        ip = str(node.get('ip') or '').strip()
        head = f'**{label}**' + (f' / {ip}' if ip else '')
        image = f'![监控详情]({url})' if str(url or '').strip() else ''
        if image:
            return head + '\n\n' + image
        stats = node.get('stats') or {}
        values = []
        for key, title in (('mem', '内存'), ('cpu', 'CPU'), ('disk', '磁盘')):
            value = AppScheduler._node_metric_value(stats, key)
            if value is None:
                value = stats.get(key + '_pct')
            values.append(title + '：' + AppScheduler._node_snapshot_percent_text(value))
        return head + '\n\n' + (' | '.join(values) if stats else '暂无有效资源采样')

    @staticmethod
    def _service_mail_event(hit, kind, recovery):
        if hit.get('service') == '@docker':
            return 'Docker 采集已恢复' if recovery else 'Docker 采集异常'
        platform = 'Swarm' if kind == 'swarm_restart' else 'Docker'
        event = str(hit.get('event') or '').strip()
        if recovery:
            return platform + (' 服务副本已恢复' if platform == 'Swarm' else ' 服务已恢复')
        if platform == 'Swarm' and '重启' in event:
            return 'Swarm 任务异常重启'
        return event if platform in event else f"{platform} {event or '服务异常'}"

    def _node_mail_focus(self, hit, recovery=False):
        """Choose the most affected machine using the rule's comparison direction."""
        kind, metric = hit.get('kind'), hit.get('metric')
        rule = hit.get('rule') or {}
        nodes = hit.get('_snapshot_nodes') or []
        target = nodes[0] if nodes else {}
        low = rule.get('op') in ('lt', 'lte')
        event = hit.get('event') or rule.get('name') or '监控告警'
        reading_label = ''
        value = str(hit.get('value') if hit.get('value') is not None else '—')
        note = str(hit.get('service') or '')
        if kind == 'resource':
            readings = []
            for node in nodes:
                raw = node.get('alert_value')
                if raw is None:
                    raw = self._node_metric_value(node.get('stats') or {}, metric)
                try:
                    number = float(str(raw).rstrip('%'))
                    if math.isfinite(number):
                        readings.append((number, node))
                except (ValueError, TypeError):
                    pass
            if readings:
                current, target = (min if low else max)(readings, key=lambda item:item[0])
                unit = '' if metric == 'load1' else '%'
                value = f'{current:.2f}'.rstrip('0').rstrip('.') + unit
                if isinstance(hit.get('threshold'), (int,float)):
                    delta = current - hit['threshold']
                    gap = f'{abs(delta):.2f}'.rstrip('0').rstrip('.')
                    note = ('等于阈值' if not delta else
                            ('高于阈值 ' if delta > 0 else '低于阈值 ') + gap + (' 个百分点' if unit else ''))
            label = {'cpu':'CPU 使用率','mem':'内存使用率','disk':'磁盘使用率','swap':'Swap 使用率','load1':'系统负载'}.get(metric,'资源指标')
            event = label + ('已恢复' if recovery else '过低' if low else '过高')
            reading_label = label + ('恢复至' if recovery else '低至' if low else '达到')
        elif kind == 'heartbeat':
            value = '心跳恢复' if recovery else '采集失联'
            note = '' if recovery else str(hit.get('value') or '')
            if (hit.get('rule') or {}).get('_session_incident') and not recovery:
                note = str(hit.get('status') or note)
        elif kind in ('docker_service', 'swarm_restart'):
            event = self._service_mail_event(hit, kind, recovery)
            if note == '@docker':
                note, value = 'Docker 状态采集', '已恢复' if recovery else '读取失败'
            elif note and note != '*':
                event += ' · ' + note
                note = '运行 / 期望副本' if kind == 'swarm_restart' and '/' in value else '当前状态'
        area = self._node_region_name(target, self._node_region_token(target.get('region') or hit.get('region')))
        who = ' - '.join(str(x) for x in (area,
                                          target.get('node') or target.get('role') or hit.get('node')) if x)
        if len(nodes)>1:
            who += f' 等 {len(nodes)} 台'
        return {'focus_icon': '✅' if recovery else '⚠️',
                'focus_reading_label': reading_label,
                'focus_event':event, 'focus_value':value, 'focus_note':note, 'focus_node':who or hit.get('group') or '节点',
                'focus_state':'已恢复' if recovery else _alert_level_label(rule.get('alert_level') or 'normal')}

    @staticmethod
    def _mail_copy(level, subject, preview, recovery=False):
        label = '告警恢复' if recovery else level
        state = '已恢复' if recovery else level.removesuffix('告警')
        lamp = '🟢' if recovery else '🔴'
        return (' '.join(f'{lamp}【{label}】{subject}'.split()), ' '.join(f'【{state}】{preview}'.split()))

    @staticmethod
    def _node_region_name(node, region):
        label = str(node.get('region_label') or '').strip()
        if label and label.upper() != region:
            return label
        return {'EU': '欧洲', 'CN': '中国大陆', 'AP': '亚太', 'NA': '北美'}.get(region, region)

    def _node_mail_copy(self, hit, level, metric_name, recovery):
        nodes = hit.get('_snapshot_nodes') or [{}]
        kind = hit.get('kind') or (hit.get('rule') or {}).get('type') or 'resource'
        metric = hit.get('metric')
        def identity(node):
            region = self._node_region_token(node.get('region') or hit.get('region'))
            role = node.get('node') or node.get('role') or hit.get('node') or '节点'
            return region, role

        code, role = identity(nodes[0])
        multi = len(nodes) > 1
        mixed = multi and len({identity(n)[0] for n in nodes}) > 1
        who = f'{role} 等 {len(nodes)} 台' if multi else role
        area = self._node_region_name(nodes[0], code)
        scope = ' - '.join(filter(None, (area, who)))
        if mixed:
            scope = f'{hit.get("group") or "跨大区"} · {len(nodes)} 台节点'
        location = scope

        if kind == 'resource':
            def number(raw):
                try:
                    value = float(str(raw).rstrip('%'))
                    if math.isfinite(value):
                        return f'{value:.2f}'.rstrip('0').rstrip('.') + ('' if metric == 'load1' else '%')
                except (ValueError, TypeError):
                    pass
                return '—'

            low = (hit.get('rule') or {}).get('op') in ('lt', 'lte')
            action = '低至' if low else '达到'
            limit = number(hit.get('threshold'))
            event = metric_name + ('已恢复' if recovery else f'{action} {limit}')
            parts = []
            for node in nodes[:3]:
                region, name = identity(node)
                raw = node.get('alert_value')
                if raw is None and not multi:
                    raw = hit.get('value')
                if raw is None:
                    raw = self._node_metric_value(node.get('stats') or {}, metric)
                label = ' - '.join(filter(None, (self._node_region_name(node, region), name)))
                separator = ' ' if recovery else ' · '
                parts.append(f"{label}{separator}{metric_name}{'：' if recovery else ':'}{number(raw)}")
            preview = ' | '.join(parts) + (f' 等 {len(nodes)} 台' if len(nodes) > 3 else '')
        elif kind == 'heartbeat':
            event = '心跳采集已恢复' if recovery else '心跳采集异常'
            preview = location + (' 已恢复采集' if recovery else ' 请检查是否宕机')
            if (hit.get('rule') or {}).get('_session_incident'):
                event = str(hit.get('event') or event)
                preview = location + (' 已恢复采集' if recovery else ' ' + str(hit.get('status') or event))
        else:
            service = str(hit.get('service') or '')
            if service == '@docker':
                event = 'Docker 采集已恢复' if recovery else 'Docker 采集异常'
                preview = location + (' Docker 采集已恢复' if recovery else ' 无法读取容器状态，请检查 Docker')
            else:
                event = self._service_mail_event(hit, kind, recovery)
                name = service if service not in ('', '*') else ''
                detail = hit.get('value')
                if recovery and not (kind == 'swarm_restart' and '/' in str(detail)):
                    detail = '已恢复运行'
                preview = f'{location} {name or event}：{detail}' if detail else f'{location} {name} {event}'
                if recovery and '已恢复' not in preview:
                    preview += ' 已恢复'
                if name and name not in event:
                    event = f'{event} · {name}'
        return self._mail_copy(level, f'{scope} {event}', preview, recovery)

    def _node_overview_row(self, hit: dict, node: dict) -> dict:
        facts = self._node_v8_metrics(node)
        metric_key = str(hit.get('metric') or '').lower()
        kind = str(hit.get('kind') or (hit.get('rule') or {}).get('type') or 'resource')
        if kind == 'resource' and metric_key == 'mem':
            current, total, pill = facts['mem']['used'], facts['mem']['total'], facts['mem']['pct']
        elif kind == 'resource' and metric_key == 'disk':
            current, total, pill = facts['disk']['used'], facts['disk']['total'], facts['disk']['pct']
        elif kind == 'resource' and metric_key == 'swap':
            current, total, pill = facts['swap']['used'], facts['swap']['total'], facts['swap']['pct']
        elif kind == 'resource' and metric_key == 'cpu':
            current, total, pill = str(hit.get('threshold', '—')).rstrip('%')+'%', facts['cpu']['sub'], facts['cpu']['pct']
        elif kind == 'resource' and metric_key == 'load1':
            load = facts['load'].split()[0] if facts['load'] else '—'
            current, total, pill = load, '—', load
        else:
            current = str(node.get('alert_value') if node.get('alert_value') is not None else hit.get('value') or '—')
            total, pill = str(hit.get('threshold') or '—'), current
            current = str(hit.get('service') or hit.get('event') or '—')
        try:
            score = float(str(pill).strip().removesuffix('%'))
            if not math.isfinite(score):
                score = -1
        except (TypeError, ValueError):
            score = -1
        return {
            'name': str(node.get('role') or node.get('node') or '节点'),
            'ip': ' · '.join(str(x) for x in (node.get('region_label') or node.get('region'), node.get('ip')) if x),
            'current': current, 'total': total, 'pill': pill, 'score': score,
        }

    def _node_alert_items_html(self, hit: dict) -> str:
        nodes = [node for node in (hit.get('_snapshot_nodes') or []) if isinstance(node, dict)]
        if not nodes:
            return ''
        rule = hit.get('rule') or {}
        notice = alert_notice_style(rule.get('alert_level') or hit.get('alert_tier'), hit.get('recovery') is True)
        mail = _node_v8_mail(notice)
        metric_key = str(hit.get('metric') or '').lower()
        headers = {
            'mem': ('当前内存', '总内存', '使用率'),
            'cpu': ('CPU 阈值', '核数', '使用率'),
            'disk': ('已用磁盘', '总容量', '使用率'),
            'swap': ('已用 Swap', '总 Swap', '使用率'),
            'load1': ('当前负载', '参考', '负载'),
        }.get(metric_key, ('服务 / 事件', '预期', '状态'))
        note = ('当前内存为估算已用容量 · 按使用率降序排列' if metric_key == 'mem'
                else '按负载降序排列' if metric_key == 'load1' else '按使用率降序排列')
        esc = lambda value: escape_html('—' if value is None or value == '' else str(value))
        if hit.get('kind') not in (None, 'resource'):
            note = ''
        ranked = sorted((self._node_overview_row(hit, node) for node in nodes), key=lambda row: row['score'], reverse=True)
        head = 'background:#f5f7fa;padding:8px 6px;color:#64748b;font-size:12px;font-weight:600;line-height:1.5'
        cell = 'padding:9px 6px;border-bottom:1px solid #edf1f6;font-size:13px;line-height:1.5'
        def mobile_label(index):
            return f'<small style="display:none;font-size:0;line-height:0">{esc(headers[index])}</small>'
        body = []
        for row in ranked:
            ip = f'<br/><span style="font-size:12px;color:#64748b;line-height:1.5">{esc(row["ip"])}</span>' if row['ip'] else ''
            body.append(
                '<tr>'
                f'<td style="{cell}"><span style="font-weight:600;color:#1e293b">{esc(row["name"])}</span>{ip}</td>'
                f'<td align="right" style="{cell};color:#64748b">{mobile_label(0)}{esc(row["current"])}</td>'
                f'<td align="right" style="{cell};color:#64748b">{mobile_label(1)}{esc(row["total"])}</td>'
                f'<td align="right" style="{cell}">{mobile_label(2)}<span style="background:{mail["chip"]};color:{mail["color"]};'
                f'font-weight:600;border-radius:8px;padding:4px 7px">{esc(row["pill"])}</span></td></tr>')
        mail_font = "Arial,'PingFang SC','Microsoft YaHei','Hiragino Sans GB',sans-serif"
        return (f'<table class="cd-summary" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-family:{mail_font};'
                'font-size:13px;margin-top:8px;color:#334155" width="100%">'
                f'<thead><tr><th align="left" style="{head}">告警节点</th>'
                + ''.join(f'<th align="right" style="{head}">{esc(label)}</th>' for label in headers)
                + f'</tr></thead><tbody>{"".join(body)}</tbody></table>'
                f'<div style="font-size:12px;color:#64748b;margin-top:8px;line-height:1.5">{esc(note)}</div>')

    def _aggregate_node_notification_hits(self, hits: list) -> list:
        """Keep all-node rules per machine and combine hits within configured groups."""
        grouped = {}
        for hit in hits or []:
            if not isinstance(hit, dict):
                continue
            rule = hit.get('rule') or {}
            group_key = str(rule.get('group_id') or hit.get('group') or '')
            key = (str(hit.get('id') or rule.get('id') or ''), group_key,
                   str(hit.get('kind') or rule.get('type') or ''), bool(hit.get('recovery')),
                   str(hit.get('service') or ''), str(hit.get('metric') or ''), str(hit.get('alert_tier') or ''),
                   (str(hit.get('machine_id') or '') if hit.get('kind') == 'docker_service'
                    else self._node_single_target(hit)))
            grouped.setdefault(key, []).append(hit)

        result = []
        for source_rows in grouped.values():
            # Pool refreshes and per-machine rules can report the same node more than
            # once in a scheduler tick. Keep one row for an identical machine/event.
            rows = []
            seen_rows = set()
            for row in source_rows:
                raw_ids = row.get('machine_ids')
                row_ids = ([part for part in raw_ids.split(',') if part] if isinstance(raw_ids, str) else
                           list(raw_ids) if isinstance(raw_ids, (list, tuple, set)) and raw_ids else
                           [part for part in str(row.get('machine_id') or '').split(',') if part and part != 'group'])
                identity = json.dumps({
                    'machines': sorted(str(mid) for mid in row_ids),
                    'machine_id': str(row.get('machine_id') or ''),
                    'event': row.get('event'), 'metric': row.get('metric'),
                    'service': row.get('service'), 'value': row.get('value'),
                    'threshold': row.get('threshold'), 'status': row.get('status'),
                    'recovery': bool(row.get('recovery')),
                }, ensure_ascii=False, sort_keys=True, default=str)
                if identity in seen_rows:
                    continue
                seen_rows.add(identity)
                rows.append(row)
            if not rows:
                continue
            merged = dict(rows[0])
            ids = []
            snapshot_nodes = []
            seen_nodes = set()
            for row in rows:
                raw_ids = row.get('machine_ids')
                row_ids = ([part for part in raw_ids.split(',') if part] if isinstance(raw_ids, str) else
                           list(raw_ids) if isinstance(raw_ids, (list, tuple, set)) and raw_ids else
                           [part for part in str(row.get('machine_id') or '').split(',') if part and part != 'group'])
                for mid in row_ids:
                    mid = str(mid)
                    if mid and mid not in ids:
                        ids.append(mid)
                for source_node in row.get('_snapshot_nodes') or []:
                    node = dict(source_node)
                    node['alert_event'] = row.get('event') or row.get('status')
                    node['alert_value'] = row.get('value')
                    node['alert_threshold'] = row.get('threshold')
                    node['alert_status'] = row.get('status')
                    node_id = str(node.get('id') or '')
                    if node_id and node_id not in seen_nodes:
                        seen_nodes.add(node_id); snapshot_nodes.append(node)
                if not merged.get('_swarm_snapshot') and row.get('_swarm_snapshot'):
                    merged['_swarm_snapshot'] = row.get('_swarm_snapshot')
                    merged['_swarm_snapshot_at'] = row.get('_swarm_snapshot_at')
                if not merged.get('_swarm_current') and row.get('_swarm_current'):
                    merged['_swarm_current'] = row.get('_swarm_current')

            if len(rows) > 1:
                if ids:
                    ids.sort()
                    merged['machine_ids'] = ids
                    merged['machine_id'] = ','.join(ids)
                    merged['node'] = f'{len(ids)} 台节点'
                    regions = list(dict.fromkeys(str(row.get('region') or '').strip() for row in rows if row.get('region')))
                    merged['region'] = '、'.join(regions)
                    if merged.get('kind') == 'resource':
                        merged['value'] = f"{len(rows)} 台节点{'恢复正常' if merged.get('recovery') else '触发'}"
                merged['_snapshot_nodes'] = snapshot_nodes
            elif snapshot_nodes:
                merged['_snapshot_nodes'] = snapshot_nodes

            item_rows = [self._node_notification_item(row) for row in rows]
            merged['count'] = len(ids) if ids else len(rows)
            merged['alert_items'] = '\n'.join(text for text, _ in item_rows)
            merged['alert_items_html'] = ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
                                           'style="width:100%;border-collapse:separate">' + ''.join(
                                               html for _, html in item_rows) + '</table>')
            result.append(merged)
        return result

    def _node_notification_key(self, hit: dict) -> str:
        rule = hit.get('rule') or {}
        if rule.get('_session_incident'):
            return 'session|' + str(hit.get('machine_id') or '')
        kind = str(hit.get('kind') or rule.get('type') or 'resource')
        group = str(rule.get('group_id') or ('@all' if rule.get('_dynamic') else hit.get('group') or ''))
        key = '|'.join((str(hit.get('id') or rule.get('id') or rule.get('name') or 'rule'),
                        group, kind, str(hit.get('metric') or ''), str(hit.get('service') or '')))
        per_machine = kind in ('docker_service', 'swarm_restart') and rule.get('service_name') == '*' and not rule.get('_dynamic')
        target = str(hit.get('machine_id') or '') if per_machine else self._node_single_target(hit)
        if kind == 'swarm_restart' and hit.get('_recovery_track') is False and not hit.get('recovery'):
            key += '|task-change'
        if target:
            key += '|' + target
        if hit.get('alert_tier'):
            key += '|' + str(hit['alert_tier'])
        return key

    def _notify_node(self, user_id: str, mon: dict, hits: list):
        accounts=((mon.get('notify') or {}).get('accounts') or [])
        account_channels = {str(account.get('id') or ''): account.get('type')
                            for account in accounts if isinstance(account, dict)}
        edited_templates = {str(row.get('id') or '') for row in (mon.get('notify') or {}).get('templates') or []
                            if isinstance(row, dict) and row.get('updated_at')}
        node_cfg=mon.get('node_alerts') if isinstance(mon.get('node_alerts'),dict) else {}
        templates=node_cfg.get('channel_templates') if isinstance(node_cfg.get('channel_templates'),dict) else {}
        runtime_state=node_cfg.get('runtime_state') if isinstance(node_cfg.get('runtime_state'),dict) else {}
        notification_state=runtime_state.setdefault('notification_state',{})
        if not isinstance(notification_state,dict):
            notification_state={};runtime_state['notification_state']=notification_state
        node_cfg['runtime_state']=runtime_state
        pending: list[_ResourceNotice] = []
        notifications = self._aggregate_node_notification_hits(hits)
        # Read persisted controls once for this evaluation, never from a monitored host.
        from backend.alert_controls import notification_gate, incident_disposition
        controls, control_records = {}, []
        if notifications and callable(getattr(self.api, '_ops_alert_control_context', None)):
            try:
                controls, control_records = self.api._ops_alert_control_context(user_id)
                if not isinstance(controls, dict) or not isinstance(control_records, list):
                    controls, control_records = {}, []
            except Exception:
                LOG.exception('Unable to read alert controls')
        records_by_incident = {}
        for row in control_records:
            if isinstance(row, dict) and row.get('incident_key'):
                records_by_incident.setdefault(row['incident_key'], []).append(row)
        def control_machine_ids(hit):
            nodes = hit.get('_snapshot_nodes') or []
            ids = {str(n.get('id') or '') for n in nodes if isinstance(n, dict)} - {''}
            if not ids:
                ids = set(map(str, hit.get('machine_ids') or []))
            if not ids and hit.get('machine_id'):
                ids = {str(hit['machine_id'])}
            return ids
        active_rules = {}
        for hit in hits:
            if not hit.get('recovery'):
                rid = str((hit.get('rule') or {}).get('id') or hit.get('id') or '')
                active_rules.setdefault(rid, set()).update(control_machine_ids(hit))
        batch_resources = sum((h.get('kind') or (h.get('rule') or {}).get('type') or 'resource') == 'resource'
                              for h in notifications) > 1

        def prepare(hit):
            rule=hit.get('rule') or {};ways=[]
            channels=rule.get('channels') if isinstance(rule.get('channels'),list) else []
            if channels:
                rule_accounts = rule.get('channel_account_ids') or {}
                rule_templates = rule.get('channel_template_ids') or {}
                stored_ways = {str(way.get('account_id') or ''): way for way in (rule.get('notify_ways') or [])
                               if isinstance(way, dict)}
                for channel in channels:
                    template=dict(templates.get(channel)) if isinstance(templates.get(channel),dict) else {}
                    for text_field in ('title_tpl', 'body_tpl'):
                        if channel in ('inbox', 'email', 'dingtalk') and not self._node_legacy_template_customized({text_field: template.get(text_field)}, channel, text_field):
                            template[text_field] = ''
                    account_id = rule_accounts.get(channel)
                    if not account_id:
                        if template.get('enabled') is False:
                            continue
                        account_id = template.get('account_id') or next((
                            a.get('id') for a in accounts if a.get('type') == channel
                            and str(a.get('id')) in stored_ways), '')
                    account=next((a for a in accounts if a.get('id')==account_id and a.get('type')==channel and a.get('enabled') is not False),None)
                    if not account:
                        continue
                    saved = dict(stored_ways.get(str(account_id), {}))
                    for text_field in ('title_tpl', 'body_tpl'):
                        if channel in ('inbox', 'email', 'dingtalk') and not self._node_legacy_template_customized({text_field: saved.get(text_field)}, channel, text_field):
                            saved[text_field] = ''
                    if channel == 'dingtalk':
                        selected_template_id = self._node_dingtalk_template_id(
                            rule, rule_templates.get(channel), saved.get('template_id'), rule.get('template_id'))
                    else:
                        selected_template_id = (rule_templates.get(channel) or saved.get('template_id') or
                                                rule.get('template_id') or '')
                    has_custom_text = bool(saved.get('title_tpl') or saved.get('body_tpl') or
                                            self._node_legacy_template_customized(template, channel))
                    if not selected_template_id and not has_custom_text:
                        selected_template_id = self._node_kind_template_id(rule, channel)
                    # Blank saved text means "use the channel template", not "send an empty title".
                    saved_text = {key: saved[key] for key in ('title_tpl', 'body_tpl')
                                  if str(saved.get(key) or '').strip()}
                    ways.append({
                        'id': f"maw_{rule.get('id')}_{channel}", 'account_id': account_id,
                        'title_tpl': template.get('title_tpl') or '', 'body_tpl': template.get('body_tpl') or '',
                        **{key: value for key, value in saved.items() if key not in ('title_tpl', 'body_tpl')},
                        **saved_text, 'template_id': selected_template_id,
                        'include_snapshot': template.get('include_snapshot') is True,
                    })
            else:
                ways=[]
                for source_way in rule.get('notify_ways') or []:
                    if not isinstance(source_way, dict):
                        continue
                    way = dict(source_way)
                    account = next((row for row in accounts if str(row.get('id') or '') ==
                                    str(way.get('account_id') or '')), {})
                    channel = str(account.get('type') or '')
                    for text_field in ('title_tpl', 'body_tpl'):
                        if channel in ('inbox', 'email', 'dingtalk') and not self._node_legacy_template_customized({text_field: way.get(text_field)}, channel, text_field):
                            way[text_field] = ''
                    has_custom_text = self._node_legacy_template_customized(way, channel)
                    if channel == 'dingtalk':
                        way['template_id'] = self._node_dingtalk_template_id(
                            rule, '', way.get('template_id'), rule.get('template_id'))
                    elif not (way.get('template_id') or rule.get('template_id') or has_custom_text):
                        way['template_id'] = self._node_kind_template_id(rule, channel)
                    ways.append(way)
            for way in ways:
                selected = str(way.get('template_id') or rule.get('template_id') or '')
                channel = account_channels.get(str(way.get('account_id') or ''))
                if selected in RETIRED_TEMPLATE_IDS and selected not in edited_templates:
                    way['template_id'] = self._node_kind_template_id(rule, channel)
            value=hit.get('value');threshold=hit.get('threshold');unit=''
            numeric_value=isinstance(value,(int,float))
            numeric_threshold=isinstance(threshold,(int,float))
            if hit.get('kind')=='resource' and hit.get('metric')!='load1' and numeric_value: unit='%'
            threshold_unit='%' if hit.get('kind')=='resource' and hit.get('metric')!='load1' and numeric_threshold else ''
            duration = max(0, float(rule.get('duration_sec') or 0))
            duration_label = '立即' if not duration else (
                f'{duration / 60:g} 分钟' if duration % 60 == 0 else f'{duration:g} 秒')
            duration_status = '已触发' if duration <= 0 else f'持续 {duration_label}'
            is_recovery = hit.get('recovery') is True
            cooldown = self._node_cooldown_seconds(rule)
            kind=str(hit.get('kind') or rule.get('type') or 'resource')
            throttle_key = self._node_notification_key(hit)
            base_key = throttle_key.rsplit('|', 1)[0] if hit.get('alert_tier') else throttle_key
            if hit.get('alert_tier'):
                if is_recovery:
                    for level in ALERT_LEVEL_LABELS:
                        other = notification_state.get(base_key + '|' + level)
                        if isinstance(other, dict):
                            other['last_alert_at'] = 0
                            other.pop('sent_by_account', None)
                            other.pop('retry_after', None)
                            other.pop('control_gate', None)
                            if base_key + '|' + level != throttle_key:
                                other['generation'] = int(other.get('generation') or 0) + 1
            throttle=notification_state.get(throttle_key) if isinstance(notification_state.get(throttle_key),dict) else {}
            try:
                control_generation = max(0, int(throttle.get('generation') or 0))
            except (TypeError, ValueError, OverflowError):
                control_generation = 0
            incident_key = str(uuid.uuid5(uuid.NAMESPACE_URL, throttle_key))
            disposition = incident_disposition(records_by_incident.get(incident_key, ()), incident_key,
                                               generation=control_generation)
            rid = str(rule.get('id') or hit.get('id') or '')
            gate_reason = notification_gate(controls, rid, control_machine_ids(hit), active_rules)
            suppress_recovery = is_recovery and (
                disposition.get('state') == 'muted' or bool(gate_reason) or
                bool(throttle.get('control_gate') and not throttle.get('sent_by_account')))
            if suppress_recovery:
                ways = []
            if not is_recovery:
                if disposition.get('state') in ('acknowledged', 'muted'):
                    diagnostics = mon.setdefault('_alert_diagnostics', [])
                    diagnostics.append('告警已确认或静默，跳过重复通知')
                    return
                if gate_reason:
                    if throttle.get('control_gate') == gate_reason:
                        return
                    throttle = {**throttle, 'control_gate': gate_reason}
                    ways = []
                elif throttle.get('control_gate'):
                    throttle = {k: v for k, v in throttle.items() if k not in
                                ('control_gate', 'sent_by_account', 'retry_after', 'last_alert_at')}
            now_ts=time.time()
            last_field='last_recovery_at' if is_recovery else 'last_alert_at'
            try:last_sent=float(throttle.get(last_field) or 0)
            except (TypeError,ValueError,OverflowError):last_sent=0
            diagnostics = mon.setdefault('_alert_diagnostics', [])
            label = ' · '.join(str(part) for part in (
                hit.get('group'), hit.get('node'), rule.get('name') or kind,
                '恢复' if is_recovery else '告警') if part)
            sent = throttle.get('sent_by_account')
            retry = throttle.get('retry_after') or {}
            if not isinstance(sent, dict):
                # Honour pre-upgrade cooldowns until this incident ends.
                sent = {str(w.get('account_id')): last_sent for w in ways} if last_sent else {}
            service_incident = (rule.get('_session_incident') or kind in ('docker_service', 'swarm_restart')) and (
                bool(hit.get('_recovery_track')) or is_recovery)
            recovery_sent = throttle.get('recovery_sent_by_account')
            if not isinstance(recovery_sent, dict):
                recovery_sent = {}
            if service_incident and is_recovery:
                retry_accounts = hit.get('_retry_accounts')
                ways = [way for way in ways if not recovery_sent.get(str(way.get('account_id')))
                        and (retry_accounts is None or str(way.get('account_id')) in retry_accounts)]
                if not ways and not suppress_recovery:
                    throttle.pop('sent_by_account', None)
                    throttle.pop('retry_after', None)
                    throttle['last_alert_at'] = 0
                    throttle.pop('control_gate', None)
                    throttle['generation'] = control_generation + 1
                    notification_state[throttle_key] = throttle
                    (runtime_state.get('service_recovery_pending') or {}).pop(hit.get('condition_key'), None)
                    return
            if not ways:
                diagnostics.append(f'{label} 未配置可用通知渠道')
            else:
                missing = set(channels) - {account_channels.get(str(w.get('account_id'))) for w in ways}
                if missing:
                    diagnostics.append(f"{label} {','.join(sorted(missing))} 账号未配置或已停用")
            def schedule_reminder(until):
                window = getattr(getattr(self, 'machine_pool', None), 'alert_window', None)
                if window is not None and kind == 'resource':
                    for item in hit.get('_snapshot_nodes') or []:
                        window.remind((item.get('region'), item.get('role')), throttle_key, until)
            if is_recovery:
                schedule_reminder(None)
            if not is_recovery:
                due = []
                blocked = []
                for way in ways:
                    account_id = str(way.get('account_id'))
                    channel = account_channels.get(account_id) or '未知渠道'
                    if service_incident and sent.get(account_id):
                        diagnostics.append(f'{label} {channel} 本次故障已投递')
                        continue
                    until = sent[account_id] + cooldown if sent.get(account_id) else 0
                    reason = '冷却中'
                    if retry.get(account_id, 0) > until:
                        until, reason = retry[account_id], '发送失败后等待重试'
                    if until > now_ts:
                        blocked.append(until)
                        diagnostics.append(f'{label} {channel} {reason}，剩余 {math.ceil(until-now_ts)} 秒')
                    else:
                        due.append(way)
                if ways and not due:
                    if blocked:
                        schedule_reminder(min(blocked))
                    return
                ways = due
                throttle.update(sent_by_account=sent, retry_after=retry)
            try:generation=max(0,int(throttle.get('generation') or 0))
            except (TypeError,ValueError,OverflowError):generation=0
            throttle={**throttle,last_field:now_ts}
            if service_incident and not is_recovery:
                throttle.pop('recovery_sent_by_account', None)
            elif service_incident:
                throttle['recovery_sent_by_account'] = recovery_sent
            if is_recovery:
                throttle['last_alert_at']=0
                throttle['generation']=generation+1
                throttle.pop('sent_by_account', None)
                throttle.pop('retry_after', None)
                throttle.pop('control_gate', None)
            notification_state[throttle_key]=throttle
            if len(notification_state)>5000:
                def _notify_stamp(item):
                    row=item[1] if isinstance(item[1],dict) else {}
                    stamps=[]
                    for field in ('last_alert_at','last_recovery_at'):
                        try: stamps.append(float(row.get(field) or 0))
                        except (TypeError,ValueError,OverflowError): stamps.append(0)
                    return max(stamps)
                for old_key,_ in sorted(notification_state.items(),key=_notify_stamp)[:len(notification_state)-5000]:
                    notification_state.pop(old_key,None)
            has_dingtalk = any(
                (next((account for account in accounts
                       if str(account.get('id') or '') == str(way.get('account_id') or '')), {}) or {}).get('type') == 'dingtalk'
                for way in ways if isinstance(way, dict)
            )
            frame = hit.get('_sample_frame') or {}
            live = not frame or (not hit.get('_closed_frame') and all(
                (getattr(self, '_active_alert_snapshots', {}).get(mid, {}).get('snapshot') or {}).get('sampled_at') == point[0]
                for mid, point in frame.items()))
            queue_disk = (live and not rule.get('_session_incident') and kind == 'resource'
                          and hit.get('metric') == 'disk' and not is_recovery)
            previous_nodes = {str(row.get('id') or ''): row for row in hit.get('_snapshot_nodes') or []
                              if isinstance(row, dict)}
            refreshed_nodes = (list(previous_nodes.values()) if frame and previous_nodes and (not live or len(previous_nodes) > 1)
                               else self._node_snapshot_nodes(hit))
            for snapshot_node in refreshed_nodes:
                old_node = previous_nodes.get(str(snapshot_node.get('id') or ''), {})
                for field in ('alert_event', 'alert_value', 'alert_threshold', 'alert_status'):
                    if field in old_node:
                        snapshot_node[field] = old_node[field]
            hit['_snapshot_nodes'] = refreshed_nodes
            if queue_disk and getattr(self, 'machine_pool', None) is not None:
                for index, node in enumerate(refreshed_nodes):
                    if not node.get('disk_top'):
                        node['disk_top'] = ({'pending': True, 'pending_at': time.time()} if index < 8 else
                                            {'error': '告警节点较多，本次仅分析前 8 台机器'})
            if kind in ('swarm_restart', 'docker_service'):
                try:
                    from backend.service_evidence import build_service_evidence
                    hit['_service_evidence'] = build_service_evidence(hit)
                except Exception:
                    hit.pop('_service_evidence', None)
                    LOG.exception('Cached service evidence unavailable; continuing alert delivery')
            if kind == 'docker_service' and not is_recovery and not last_sent and live and not hit.get('_closed_frame'):
                try:
                    from backend.swarm_incident import collect_docker, summary
                    hit['_docker_diagnostics'] = collect_docker(getattr(self, 'machine_pool', None), hit, user_id)
                    hit['_swarm_diagnostic_text'] = summary(hit['_docker_diagnostics'])
                except Exception:
                    LOG.exception('Docker incident diagnostics unavailable')
            # Archive matching Docker diagnostics before delivery, while the trigger is current.
            capture_failed = False
            options = None
            if rule.get('incident_logs'):
                try:
                    from backend import incident_logs
                    options = incident_logs.policy(rule)
                except Exception:
                    LOG.exception('Incident capture unavailable')
                    capture_failed = True
            evidence = throttle.get('evidence_id')
            if is_recovery:
                throttle.pop('evidence_id', None)
            elif options and live and not hit.get('_closed_frame') and (not last_sent or not hit.get('_recovery_track')) and hit.get('service') != '@docker':
                try:
                    evidence = incident_logs.start(getattr(self, 'machine_pool', None), user_id, hit, options)
                except Exception:
                    LOG.warning('Incident capture skipped')
                    evidence = ''
                if hit.get('_recovery_track'):
                    throttle['evidence_id'] = evidence
            if kind == 'swarm_restart' and not is_recovery and not last_sent and live and not hit.get('_closed_frame'):
                try:
                    from backend.swarm_incident import collect, summary
                    hit['_swarm_diagnostics'] = collect(getattr(self, 'machine_pool', None), hit,
                        getattr(self, '_active_alert_cfg', {}) or {}, self._node_task_matches_machine, user_id,
                        lambda region, role: self.api._bastion_can_access_machine(
                            getattr(self, '_active_alert_cfg', {}) or {}, user_id, region, role))
                    hit['_swarm_diagnostic_text'] = summary(hit['_swarm_diagnostics'])
                except Exception:
                    LOG.exception('Swarm incident diagnostics unavailable')
            rich_items = self._node_alert_items_html(hit)
            if rich_items:
                hit['alert_items_html'] = rich_items
            snapshot_text = snapshot_html = ''
            rule_name = rule.get('name') or '节点资源告警'
            metric_label=NODE_FIELD_LAB.get(hit.get('metric'),hit.get('metric') or '') or (
                'Swarm 服务' if kind=='swarm_restart' else ('Docker 容器' if kind=='docker_service' else '资源指标'))
            node_labels = sorted({
                ' · '.join(str(part) for part in (node.get('region'), node.get('role') or node.get('node')) if part)
                for node in refreshed_nodes
            } - {''})
            if not node_labels and hit.get('node'):
                node_labels = [' · '.join(str(part) for part in (hit.get('region'), hit['node']) if part)]
            notice = alert_notice_style(rule.get('alert_level'), is_recovery)
            threshold_text = f'{threshold}{threshold_unit}'
            cooldown_label = (f'{cooldown / 3600:g} 小时' if cooldown % 3600 == 0 else
                              f'{cooldown / 60:g} 分钟' if cooldown % 60 == 0 else f'{cooldown:g} 秒')
            metric_name = {'cpu': 'CPU', 'mem': '内存', 'disk': '磁盘', 'swap': 'Swap', 'load1': '系统负载'}.get(
                str(hit.get('metric') or '').lower(), metric_label)
            if kind == 'heartbeat':
                summary = str(hit.get('event') or metric_label)
                detect = '已收到新的有效采样' if is_recovery else f"{hit.get('value')} · {hit.get('status')}"
            elif is_recovery:
                summary = f'{metric_name}已恢复'
                detect = f'{metric_name}已恢复到阈值 {threshold_text} 以内，冷却时间 {cooldown_label}'
            elif kind == 'resource' and str(hit.get('metric') or '').lower() == 'load1':
                summary = f'系统负载超出阈值 {threshold_text}，{duration_status}'
                detect = f'系统负载超过阈值 {threshold_text}，{duration_status}，告警冷却 {cooldown_label}'
            elif kind == 'resource':
                summary = f'{metric_name}使用率超出阈值 {threshold_text}，{duration_status}'
                detect = f'{metric_name}超过阈值 {threshold_text}，{duration_status}，告警冷却 {cooldown_label}'
            else:
                summary = f'{hit.get("event") or metric_label}，{duration_status}'
                detect = (f'{hit.get("service") or metric_name} {hit.get("event") or ""}，'
                          f'{duration_status}，告警冷却 {cooldown_label}')
            mail = _node_v8_mail(notice)
            count_text = escape_html(str(hit.get('count', 1)))
            mark = f'<b style="color:{mail["color"]}">{escape_html(threshold_text)}</b>'
            duration_html = escape_html(duration_label)
            metric_html = escape_html(metric_name)
            if kind == 'heartbeat':
                headline = escape_html(str(hit.get('event') or metric_label))
            elif is_recovery:
                headline = f'{count_text} 台节点{metric_html}已恢复到 {mark} 以内'
            elif kind == 'resource' and str(hit.get('metric') or '').lower() == 'load1':
                headline = f'{count_text} 台节点系统负载超过 {mark}，{escape_html(duration_status)}'
            elif kind == 'resource':
                headline = f'{count_text} 台节点{metric_html}使用率超过 {mark}，{escape_html(duration_status)}'
            else:
                headline = f'{count_text} 台节点{escape_html(str(hit.get("event") or metric_name))}，{escape_html(duration_status)}'
            mail_subject, preheader = self._node_mail_copy(hit, notice['level'], metric_name, is_recovery)
            level_key = str(rule.get('alert_level') or hit.get('alert_tier') or 'normal')
            if level_key not in ALERT_LEVEL_LABELS:
                level_key = 'normal'
            ding_count = hit.get('count', 1)
            ding_condition = ''
            if kind == 'heartbeat':
                event = '服务器采集已恢复' if is_recovery else '服务器采集心跳中断'
                ding_headline = f'{event} · {ding_count} 台节点'
                stamp = self._node_snapshot_time(((hit.get('_snapshot_nodes') or [{}])[0]).get('sampled_at'))
                sample = ('最新采样 ' if is_recovery else '最后有效采样 ') + stamp if stamp and ding_count == 1 else ''
                ding_condition = ' · '.join(filter(None, (sample, '已收到有效采样' if is_recovery else
                                                         hit.get('status') or '请检查采集服务和连接')))
            elif kind in ('docker_service', 'swarm_restart'):
                service = str(hit.get('service') or '')
                if service == '@docker':
                    ding_headline = 'Docker 状态采集已恢复' if is_recovery else '无法获取 Docker 容器状态'
                    ding_condition = '已获取容器列表' if is_recovery else str(hit.get('value') or '容器运行状态未知')
                elif kind == 'docker_service':
                    event = 'Docker 服务已恢复' if is_recovery else hit.get('event') or 'Docker 服务未运行'
                    ding_headline = ' · '.join(filter(None, (event, service)))
                    ding_condition = '服务已重新运行' if is_recovery else str(hit.get('value') or '未检测到运行中的容器')
                else:
                    restart = '重启' in str(hit.get('event') or '')
                    event = ('Swarm 副本数已恢复' if is_recovery else 'Swarm 任务异常重启' if restart
                             else 'Swarm 服务未找到' if hit.get('value') == '未找到服务' else 'Swarm 副本数异常')
                    ding_headline = ' · '.join(filter(None, (event, service)))
                    ding_condition = str(hit.get('value') or '任务发生变化')
                    if '/' in ding_condition and not restart:
                        ding_condition = '运行 / 期望副本 ' + ding_condition
            elif is_recovery:
                metric_title = '系统负载' if hit.get('metric') == 'load1' else metric_name + '使用率'
                ding_headline = f'{metric_title}已恢复 · {ding_count} 台节点'
            elif kind == 'resource' and str(hit.get('metric') or '').lower() == 'load1':
                ding_headline = f'系统负载异常 · {ding_count} 台节点'
            elif kind == 'resource':
                ding_headline = f'{metric_name}使用率异常 · {ding_count} 台节点'
            else:
                ding_headline = f'{hit.get("event") or metric_name} · {ding_count} 台节点'
            focus = self._node_mail_focus(hit, is_recovery)
            if kind == 'resource' and len(hit.get('_snapshot_nodes') or []) == 1:
                headline = escape_html(f'规则阈值 {threshold_text}' if is_recovery else
                                       f'阈值 {threshold_text} · {duration_status}')
                if is_recovery:
                    focus['focus_state'] = '当前值'
            elif is_recovery or kind != 'resource' or rule.get('op') in ('lt','lte'):
                headline = escape_html(' · '.join(str(part) for part in (
                    '已恢复正常' if is_recovery else threshold_text if kind != 'resource' else '阈值 '+threshold_text,
                    duration_status if not is_recovery and kind != 'heartbeat' else '') if part))
            vars_map={**focus,'name':f'{rule_name}（恢复正常）' if is_recovery else rule_name,'node':hit.get('node') or '',
                'rule_name':rule_name,'region':hit.get('region') or '','metric':metric_label,
                'group':hit.get('group') or '全部大区机器','service':hit.get('service') or '—',
                'title_context':self._node_alert_title_context(hit,kind,is_recovery),
                'event':hit.get('event') or metric_label+'告警',
                'summary': summary, 'detect': detect, 'cooldown': cooldown_label,
                'value':f'{value}{unit}','threshold':threshold_text,
                'count':hit.get('count',1),'alert_items':hit.get('alert_items') or '',
                'alert_nodes':'\n'.join(f'{index}. {label}' for index, label in enumerate(node_labels, 1)),
                'alert_items_html':hit.get('alert_items_html') or '',
                'duration':duration_label,
                'duration_status':duration_status,
                'ding_duration_status':duration_status,
                'level':notice['level'],
                'phase':notice['phase'],
                'status':hit.get('status') or '告警','time':self._node_snapshot_time(hit.get('_sample_at')) or _now_str(),
                'level_color':notice['color'],
                'level_bg':notice['bg'],
                'level_border':notice['border'],
                'mail_color':mail['color'], 'mail_chip':mail['chip'], 'mail_panel':mail['panel'],
                'mail_ink':mail['ink'], 'mail_bar':mail['bar'], 'mail_track':mail['track'], 'mail_note':mail['note'],
                'headline':headline, 'preheader':preheader, 'mail_subject':mail_subject,
                'ding_mark': '🟢' if is_recovery else {'normal': '🟡', 'important': '🟠', 'critical': '🔴'}[level_key],
                'ding_level': '告警恢复' if is_recovery else notice['level'],
                'ding_scope': self._ding_scope(hit.get('group'), hit.get('region')),
                'ding_headline': ding_headline, 'ding_condition': ding_condition,
                'ding_threshold': self._ding_percent(threshold_text, 1) or threshold_text,
                'ding_time_label': '恢复时间' if is_recovery else '告警时间',
                'ding_section': '恢复节点' if is_recovery else '异常节点',
                'ding_nodes': self._node_ding_nodes(hit),
                'action_url':((hit.get('_snapshot_nodes') or [{}])[0].get('action_url') or ''),
                'snapshot_text':snapshot_text,'snapshot_html':snapshot_html}
            if len(refreshed_nodes) == 1:
                machine = refreshed_nodes[0]
                code = self._node_region_token(machine.get('region') or hit.get('region'))
                area = self._node_region_name(machine, code)
                name = machine.get('node') or machine.get('role') or '节点'
                location = ' / '.join(filter(None, (area, name)))
                topic = {'resource': metric_name, 'docker_service': 'Docker', 'heartbeat': '心跳采集',
                         'swarm_restart': 'Swarm 任务重启' if '重启' in str(hit.get('event')) else 'Swarm 副本'}.get(kind, metric_name)
                suffix = '已恢复' if is_recovery else '告警'
                vars_map['node_subject'] = f"{vars_map['ding_mark']} {vars_map['ding_level']} · {location} {topic}{suffix}"
                if kind == 'resource':
                    raw = machine.get('alert_value')
                    if raw is None:
                        raw = value
                    if raw is None:
                        raw = self._node_metric_value(machine.get('stats') or {}, hit.get('metric'))
                    load = hit.get('metric') == 'load1'
                    reading = (str(raw) if raw is not None else '—') if load else self._node_snapshot_percent_text(raw)
                    relation = '已恢复至' if is_recovery else '低至' if rule.get('op') in ('lt', 'lte') else '达到'
                    vars_map['ding_headline'] = f"{metric_name}{'' if load else '使用率'}{relation} {reading}"
                    if load:
                        vars_map['ding_threshold'] = threshold_text
            hit['_record_id'] = 'ar_' + uuid.uuid4().hex

            deliveries = self._dispatch_ways(user_id,mon,accounts,ways,'node',vars_map,
                {'kind':'node_recovery' if is_recovery else 'node',
                 # Shared rules have their own enable switch, checked by _tick_opsmon.
                 'force':'_node_history_revision' in mon,
                 'level':'info' if is_recovery else 'warn','template_id':rule.get('template_id') or '',
                 'meta':{'rule':hit.get('id'),'machine_id':hit.get('machine_id'),
                         'machine_ids':hit.get('machine_ids') or [],'count':hit.get('count',1),'group':hit.get('group'),'recovery':is_recovery},
                },
                snapshot_hit=hit, resource_batch=pending if batch_resources and kind == 'resource' else None)

            def finish():
                if isinstance(deliveries, list):
                    for delivery in deliveries:
                        account_id = str(delivery.get('account_id') or '')
                        channel = delivery.get('channel_name') or delivery.get('channel')
                        if delivery.get('ok'):
                            if not is_recovery:
                                sent[account_id] = now_ts
                                retry.pop(account_id, None)
                            elif service_incident:
                                recovery_sent[account_id] = now_ts
                            diagnostics.append(f'{label} {channel} 投递成功')
                        else:
                            if not is_recovery:
                                retry[account_id] = now_ts + 60
                            diagnostics.append(f'{label} {channel} 发送失败，详见通知投递记录')
                    if ways and not deliveries:
                        diagnostics.append(f'{label} 渠道或模板不可用，未投递')
                    if service_incident and is_recovery and hit.get('condition_key'):
                        key = hit['condition_key']
                        queue = runtime_state.setdefault('service_recovery_pending', {})
                        failed = {str(w.get('account_id')) for w in ways} - set(recovery_sent)
                        if failed:
                            queue[key] = dict(rule_id=hit.get('id'), kind=kind, accounts=sorted(failed),
                                hit={k: v for k, v in hit.items() if not k.startswith('_') and k not in
                                     ('rule', 'alert_items', 'alert_items_html', 'snapshot')},
                                retry_at=now_ts + 60, expires=queue.get(key, {}).get('expires', now_ts + 86400))
                        else:
                            queue.pop(key, None)
                    if not is_recovery:
                        throttle['last_alert_at'] = max(sent.values(), default=0)
                        deadlines = blocked + [retry.get(key) or sent.get(key, now_ts) + cooldown
                                               for key in (str(w.get('account_id')) for w in ways)]
                        if deadlines:
                            schedule_reminder(min(deadlines))
                try:
                    from backend.alert_history import build_snapshot
                    from backend.alert_analysis import analysis_config
                    source_nodes = hit.get('_snapshot_nodes') if isinstance(hit.get('_snapshot_nodes'), list) else []
                    machines = []
                    for item in source_nodes[:30]:
                        if not isinstance(item, dict):
                            continue
                        stats = item.get('stats') if isinstance(item.get('stats'), dict) else {}
                        machines.append({
                            'id': str(item.get('id') or '')[:160],
                            'region': str(item.get('region') or '')[:120],
                            'region_label': str(item.get('region_label') or item.get('region') or '')[:120],
                            'node': str(item.get('node') or '')[:160],
                            'role': str(item.get('role') or '')[:120],
                            'action_region': str(item.get('action_region') or item.get('region') or '')[:120],
                            'action_role': str(item.get('action_role') or item.get('role') or '')[:120],
                            'action_kind': str(item.get('action_kind') or kind)[:40],
                            'stats': {key: stats[key] for key in ('cpu', 'mem', 'mem_used', 'mem_total', 'disk', 'disk_pct',
                                                               'net_in', 'net_out') if key in stats},
                            'alert_value': item.get('alert_value'),
                            'alert_status': item.get('alert_status'),
                            'action_url': str(item.get('action_url') or '')[:2000],
                        })
                    try:
                        affected_count = max(0, int(hit.get('count') or len(machines) or 0))
                    except (TypeError, ValueError, OverflowError):
                        affected_count = len(machines)
                    event_record = {
                        # A digest shares delivery status, never history or incident identity.
                        'id': hit['_record_id'],
                        'dynamic_source': rule.get('_dynamic') or '',
                        'cooldown_sec': cooldown,
                        'type': 'node',
                        'kind': kind,
                        'analysis': {**analysis_config(rule.get('analysis'), hit),
                                     'mode': 'manual' if isinstance((rule.get('analysis') or {}).get('pipelines'), list) else 'auto'},
                        'status': 'recovered' if is_recovery else 'alert',
                        'alert_level': str(rule.get('alert_level') or 'normal'),
                        'name': str(rule_name or '节点资源告警')[:300],
                        'rule_id': str(hit.get('id') or rule.get('id') or '')[:160],
                        'group_id': str(rule.get('group_id') or '')[:160],
                        'incident_key': str(uuid.uuid5(uuid.NAMESPACE_URL, throttle_key)),
                        'incident_generation': control_generation,
                        'event': str(hit.get('event') or metric_label or '监控事件')[:500],
                        'at': str(vars_map.get('time') or _now_str())[:80],
                        'ts': int((hit.get('_sample_at') or time.time()) * 1000),
                        'last_at': str(vars_map.get('time') or _now_str())[:80],
                        'notify_count': 1 if deliveries else 0,
                        'group': str(hit.get('group') or '')[:200],
                        'region': str(hit.get('region') or '')[:120],
                        'service': str(hit.get('service') or '')[:300],
                        'metric': str(metric_label or '')[:120],
                        'value': str(vars_map['value'] if value is not None else '—')[:300],
                        'threshold': str(vars_map['threshold'] if threshold is not None else '—')[:300],
                        'duration': duration_label,
                        'count': affected_count,
                        'machines': machines,
                        'deliveries': deliveries,
                        'note': '',
                    }
                    if gate_reason and not is_recovery:
                        event_record['disposition'] = {
                            'state': 'maintenance' if gate_reason.startswith('维护窗口') else 'suppressed',
                            'reason': gate_reason, 'at': int(time.time() * 1000),
                        }
                    if evidence:
                        event_record['evidence_id'] = evidence
                    elif options or capture_failed:
                        event_record['evidence_missing'] = True
                    saved = self.api.append_ops_alert_record(event_record, user_id, snapshot=lambda: build_snapshot(hit))
                    if queue_disk and isinstance(saved, dict) and saved.get('ok') and (saved.get('item') or {}).get('has_snapshot'):
                        self._node_queue_disk_analysis(user_id, event_record['id'], hit)
                except Exception:
                    LOG.exception('failed to persist node alert record')

            return finish

        # Decide cooldown and recipients separately, then fan the actual delivery
        # result back to each incident before persisting its history.
        completions = []
        for hit in notifications:
            before = len(pending)
            finish = prepare(hit)
            if finish and len(pending) == before:
                finish()
            elif finish:
                completions.append(finish)
        self._send_resource_batches(user_id, mon, pending)
        for finish in completions:
            finish()

    def _send_resource_batches(self, user_id, mon, pending):
        """Batch only compatible deliveries from this user's current evaluation."""
        groups = {}
        for item in pending:
            opts = item.options
            channel = item.account.get('type')
            raw_recipients = opts.get('recipient_user_ids')
            recipients = tuple(sorted(set(map(str, raw_recipients)))) if isinstance(raw_recipients, list) else ()
            key = (channel, item.account.get('id'), recipients, opts.get('kind'),
                   opts.get('inbox_priority'), opts.get('ding_at_all'), opts.get('ding_msg_type'))
            groups.setdefault(key, []).append(item)

        for items in groups.values():
            # Leave space for headings, separators, and mentions within the
            # existing 18k DingTalk and 50k inbox HTML limits.
            batch, size, trends = [], 0, 0
            channel = items[0].account.get('type')
            limit = {'dingtalk': 17000, 'inbox': 49000}.get(channel, math.inf)
            for item in items:
                buttons = item.options.get('ding_action_buttons') or []
                weight = max(len(item.body), len(item.mail.get('body_html') or '')) + len(item.title) + 150
                weight += sum(len(str(button)) for button in buttons)
                image_count = len(item.mail.get('email_trend_attachments') or [])
                if batch and (size + weight > limit or trends + image_count > 4):
                    self._send_resource_batch(user_id, mon, batch)
                    batch, size, trends = [], 0, 0
                trends += image_count
                batch.append(item)
                size += weight
            if batch:
                self._send_resource_batch(user_id, mon, batch)

    def _send_resource_batch(self, user_id, mon, items):
        first = max(items, key=lambda row: {'normal': 0, 'important': 1, 'critical': 2}[row.severity])
        account, title, body = first.account, first.title, first.body
        channel = account.get('type')
        opts, mail = dict(first.options), dict(first.mail)
        if len(items) > 1:
            recovery = opts['kind'] == 'node_recovery'
            nodes = set()
            for row in items:
                ids = row.hit.get('machine_ids') or row.hit.get('machine_id') or ''
                nodes.update(str(mid) for mid in (ids.split(',') if isinstance(ids, str) else ids)
                             if mid and mid != 'group')
            label = '告警恢复' if recovery else ALERT_LEVEL_LABELS[first.severity]
            title = f'【{label}】{len(items)} 条资源告警' + ('已恢复' if recovery else '')
            if nodes:
                title += f' · {len(nodes)} 台节点'
            if channel == 'email':
                title = ('🟢' if recovery else '🔴') + title
            opts['meta'] = {'recovery': recovery, 'count': len(nodes), 'machine_ids': sorted(nodes),
                            'items': [dict(row.options['meta'], record_id=row.hit['_record_id']) for row in items]}
            sections = []
            for row in items:
                text = row.body.strip()
                if channel == 'dingtalk':
                    if not text.startswith('### ' + row.title):
                        text = '### ' + row.title + '\n\n' + text
                    # A shared card must not route every alert to the first incident.
                    links = ['[{}]({})'.format(b['title'], b['url']) for b in
                             row.options.get('ding_action_buttons') or [] if b.get('url') and b.get('title')]
                    if links:
                        text += '\n\n' + ' · '.join(links)
                else:
                    text = row.title + '\n' + text
                sections.append(text)
            body = '\n\n---\n\n'.join(sections)
            if channel == 'dingtalk':
                opts.update(ding_msg_type='markdown', ding_action_buttons=[],
                            ding_replace_action_buttons=True, ding_force_action_card=False)
            if any(row.mail.get('body_html') for row in items):
                mail['body_html'] = '<hr style="border:0;border-top:1px solid #ddd;margin:20px 0">'.join(
                    row.mail.get('body_html') or escape_html(row.title + '\n' + row.body).replace('\n', '<br>')
                    for row in items)
            for field in ('email_trend_attachments', 'email_inline_images'):
                attachments = [file for row in items for file in row.mail.get(field) or []]
                if attachments:
                    mail[field] = attachments
        http_vars = {'title': title, 'body': body} if channel == 'http' else {}
        result = self._dispatch_account(user_id, mon, account, title, body, http_vars, opts, **mail)
        for item in items:
            # Keep each history entry scoped to its own machines and links.
            item.receipts.append(self._alert_delivery_result(channel, account, item.title, item.body, result))

    def _ssl_alert_days_for(self, d: dict, ssl: dict) -> int:
        rules = [
            r for r in (ssl.get('alert_rules') or [])
            if isinstance(r, dict) and r.get('enabled') is not False
            and (r.get('scope') != 'one' or r.get('domain_id') == d.get('id'))
        ]
        if rules:
            try:
                return min(max(1, int(r.get('alert_days') or 30)) for r in rules)
            except Exception:
                pass
        try:
            return int(d.get('alert_days') if d.get('alert_days') is not None else ssl.get('default_alert_days') or 30)
        except (TypeError, ValueError):
            return 30

    def _notify_balance(self, user_id: str, mon: dict, r: dict, hits: list):
        cur = r.get('currencyCode') or 'CNY'
        accounts = ((mon.get('notify') or {}).get('accounts') or [])
        for h in hits:
            ways = h.get('notify_ways') or []
            if not ways:
                continue
            vars_map = {
                'name': h.get('name') or '预警',
                'field': FIELD_LAB.get(h.get('field'), h.get('field') or ''),
                'value': _fmt_money(h.get('value'), cur),
                'threshold': _fmt_money(h.get('threshold'), cur),
                'company': r.get('company') or '—',
                'time': r.get('checkedAt') or _now_str(),
                'level': _alert_level_label(h.get('alert_level')),
            }
            vars_map['title_context'] = f"{'' if vars_map['company'] == '—' else vars_map['company']}{vars_map['field'] or '费用余额'}阈值告警"
            company = '' if vars_map['company'] == '—' else vars_map['company'] + ' '
            label = company + (vars_map['field'] or '费用余额')
            prefix = company.strip() + ' · ' if company else ''
            reading = f"{prefix}{vars_map['field'] or '费用余额'}:{vars_map['value']}"
            subject, preview = self._mail_copy(vars_map['level'], f"{label} 达到阈值 {vars_map['threshold']}",
                                               f"{reading} · 阈值{vars_map['threshold']}")
            vars_map.update(mail_subject=subject, preheader=preview)
            self._dispatch_ways(user_id, mon, accounts, ways, 'balance', vars_map, {
                'kind': 'balance', 'level': 'warn', 'template_id': h.get('template_id') or '',
                'meta': {'rule': h.get('id')},
            })

    def _notify_ssl(self, user_id: str, mon: dict, domains: list, *, cfg=None, channel='full',
                    persist_inbox=False) -> dict:
        outcome = dict(matched=0, sent=0, failed=0, suppressed=0, unconfigured=0, errors=[], reason='')
        if mon.get('alerts_enabled') is False or (mon.get('ssl') or {}).get('enabled') is False:
            outcome['reason'] = 'manual_notify_disabled'
            return outcome
        rules = [
            r for r in ((mon.get('ssl') or {}).get('alert_rules') or [])
            if isinstance(r, dict) and r.get('enabled') is not False
        ]
        if not rules:
            outcome['reason'] = 'no_rules'
            return outcome
        accounts = ((mon.get('notify') or {}).get('accounts') or [])
        active_accounts = {str(acc.get('id')): acc.get('type') for acc in accounts
                           if isinstance(acc, dict) and acc.get('enabled') is not False}
        for rule in rules:
            ways = [way for way in rule.get('notify_ways') or [] if isinstance(way, dict)
                    and str(way.get('account_id')) in active_accounts
                    and (channel != 'inbox' or active_accounts[str(way.get('account_id'))] == 'inbox')]
            if rule.get('scope') == 'one':
                targets = [d for d in domains if isinstance(d, dict) and d.get('enabled') is not False and d.get('id') == rule.get('domain_id')]
            else:
                targets = [d for d in domains if isinstance(d, dict) and d.get('enabled') is not False]
            try:
                th = max(1, int(rule.get('alert_days') or 30))
            except (TypeError, ValueError):
                th = 30
            hits = []
            for d in targets:
                if d.get('ok') is False or d.get('error'):
                    hits.append(d)
                elif d.get('days_left') is not None and d.get('days_left') < th:
                    hits.append(d)
            if not hits:
                continue
            outcome['matched'] += len(hits)
            if not ways:
                outcome['unconfigured'] += 1
                continue
            batch_time = _now_str()
            item_vars_list = []
            def display_text(value, fallback=''):
                return re.sub(r'\\\.', '.', str(value if value is not None else fallback))
            for index, d in enumerate(hits, 1):
                st = (
                    f"检查失败：{d.get('error') or ''}"
                    if (d.get('ok') is False or d.get('error'))
                    else (d.get('status') or '告警')
                )
                item_vars = {
                    'name': display_text(d.get('name') or d.get('host'), '证书'),
                    'host': display_text(d.get('host')),
                    'days_left': '—' if d.get('days_left') is None else str(d.get('days_left')),
                    'expire_at': d.get('expire_at') or '—',
                    'status': st,
                    'time': batch_time,
                    'index': str(index),
                    'env': display_text(d.get('env') or d.get('name'), '证书'),
                    'cert': display_text(d.get('cert_label') or d.get('cert_name') or d.get('host') or d.get('name'), '证书'),
                    'impact': d.get('impact') or '—',
                }
                item_vars_list.append(item_vars)
            if len(item_vars_list) == 1:
                summary = item_vars_list[0]
                vars_map = dict(summary)
                vars_map.update({'count': '1', 'count_suffix': ''})
            else:
                nums = []
                for item in item_vars_list:
                    try:
                        if item['days_left'] != '—':
                            nums.append(int(item['days_left']))
                    except (TypeError, ValueError):
                        pass
                first = item_vars_list[0]
                vars_map = {
                    **first,
                    'name': f'SSL 证书告警（{len(item_vars_list)}项）',
                    'host': f"{first['host']} 等 {len(item_vars_list)} 个" if len(item_vars_list) > 1 else first['host'],
                    'days_left': str(min(nums)) if nums else '—',
                    'status': f'共 {len(item_vars_list)} 项告警',
                    'count': str(len(item_vars_list)),
                    'count_suffix': f'（{len(item_vars_list)}项）',
                }
            vars_map['level'] = _alert_level_label(rule.get('alert_level'))
            if len(item_vars_list) == 1:
                title_scope = str(item_vars_list[0].get('env') or '').strip()
                vars_map['title_context'] = f'{title_scope + " " if title_scope else ""}SSL证书到期告警'
            else:
                vars_map['title_context'] = f'SSL证书到期告警（{len(item_vars_list)}项）'
            if len(item_vars_list) > 1:
                subject = f"{len(item_vars_list)} 项 SSL 证书异常"
            else:
                item = item_vars_list[0]
                host = item['host'] or item['cert']
                if item['status'].startswith('检查失败') or item['days_left'] == '—':
                    subject = f'{host} SSL 证书检查异常'
                elif item['days_left'].startswith('-'):
                    subject = f'{host} SSL 证书已过期'
                else:
                    subject = f'{host} SSL 证书即将到期'
            def cert_summary(item):
                days = item['days_left']
                status = ('检查失败' if item['status'].startswith('检查失败') else
                          item['status'] if days == '—' else f'已过期 {-int(days)} 天' if re.fullmatch(r'-\d+', days)
                          else f'剩余 {days} 天')
                return f"{item['host'] or item['cert']} {status}"
            preview = ' | '.join(cert_summary(item) for item in item_vars_list[:3])
            subject, preview = self._mail_copy(vars_map['level'], subject, preview)
            vars_map.update(mail_subject=subject, preheader=preview)
            deliveries = self._dispatch_ways(user_id, mon, accounts, ways, 'ssl', vars_map, {
                'kind': 'ssl', 'level': 'warn', 'template_id': rule.get('template_id') or '',
                'meta': {'rule': rule.get('id'), 'ids': [d.get('id') for d in hits], 'count': len(hits)},
                'ssl_items': item_vars_list,
                'persist_inbox': persist_inbox,
            }, cfg=cfg)
            for result in deliveries:
                if result.get('ok'):
                    outcome['sent'] += 1
                else:
                    outcome['failed'] += 1
                    if result.get('error'):
                        outcome['errors'].append(result['error'])
        if not outcome['matched']:
            outcome['reason'] = 'no_matching_rule'
        return outcome

    @staticmethod
    def _managed_template(mon: dict, scope: str, template_id: str = '', channel: str = '') -> dict:
        if not template_id:
            return {}
        notify = mon.get('notify') if isinstance(mon.get('notify'), dict) else {}
        rows = notify.get('templates') if isinstance(notify.get('templates'), list) else []
        for row in rows:
            if not isinstance(row, dict) or str(row.get('id') or '') != str(template_id):
                continue
            if (row.get('scope') not in (scope, 'general') or row.get('enabled') is False
                    or row.get('channel') not in (None, '', channel)):
                return {}
            normalized = dict(row)
            if scope == 'node':
                if not normalized.get('snapshot_style'):
                    normalized['snapshot_style'] = 'detailed'
                builtin = AppScheduler._node_builtin_template(str(template_id), channel)
                if (channel in ('inbox', 'email', 'dingtalk') and
                        not AppScheduler._node_legacy_template_customized(
                            {'title_tpl': normalized.get('title_tpl')}, channel, 'title_tpl')):
                    normalized['title_tpl'] = OPSMON_TPL['node']['title']
                if channel == 'dingtalk' and builtin:
                    phased = str(builtin['body_tpl'])
                    plain = phased.replace('**【{{level}} · {{phase}}】**\n\n', '').replace('{{level}} · {{phase}}', '{{level}}')
                    legacy_bodies = {builtin.get('legacy_dingtalk_body_tpl'), plain, phased.replace('\n\n{{snapshot_image}}', '')}
                    legacy_bodies.add(plain.replace('\n\n{{snapshot_image}}', ''))
                    if str(template_id) == 'tpl_node_resource_dingtalk':
                        legacy_bodies.add(plain.replace(
                            '\n\n' + NODE_DING_DETAILS_TPL + '\n\n', '\n{{alert_items}}\n'))
                    current_ding = str(normalized.get('body_tpl') or '')
                    generated_ding = (
                        '### {{level}} · {{phase}}' in current_ding and '资源快照' in current_ding
                        and '{{snapshot_image}}' in current_ding)
                    if normalized.get('body_tpl') in legacy_bodies or generated_ding or _previous_ding_body(current_ding):
                        normalized['body_tpl'] = builtin['body_tpl']
                if channel == 'email' and builtin:
                    upgraded = str(builtin.get('email_body_tpl') or '')
                    status_badge = upgraded.replace('{{level}} · {{phase}}', '{{level}} · {{status}}')
                    old_border = status_badge.replace('{{level_border}}', '#fecdca')
                    previous = {status_badge, old_border,
                                status_badge.replace('{{snapshot_image}}', ''),
                                old_border.replace('{{snapshot_image}}', '')}
                    current_email = str(normalized.get('email_body_tpl') or '')
                    loud_email = (
                        '{{items_heading}}' in current_email and 'font-size:20px;font-weight:700' in current_email
                        and '检测指标：{{detect}}' in current_email and 'background:{{card_header}}' in current_email)
                    generated_summary = (
                        'class="cdp-alert-summary"' in current_email
                        and 'color:{{heading_color}};font-size:16px;font-weight:600' in current_email
                        and '{{alert_items_html}}' in current_email)
                    current_card = (
                        'class="cdp-alert-summary"' in current_email
                        and '资源快照' in current_email
                        and '{{alert_items_html}}' in current_email)
                    if upgraded and (current_email in previous or _previous_monitor_mail(current_email) or loud_email or generated_summary or current_card):
                        normalized['email_body_tpl'] = upgraded
                        if builtin.get('email_layout'):
                            normalized['email_layout'] = builtin['email_layout']
                if str(template_id) == 'tpl_node_default' and channel in ('inbox', 'email', 'dingtalk') and not AppScheduler._node_legacy_template_customized(
                        {'body_tpl': normalized.get('body_tpl')}, channel, 'body_tpl'):
                    normalized['body_tpl'] = OPSMON_TPL['node']['body']
            return normalized
        return AppScheduler._node_builtin_template(str(template_id), channel) if scope == 'node' else {}

    def _dispatch_ways(self, user_id, mon, accounts, ways, scope, vars_map, opts, snapshot_hit=None, *, cfg=None, resource_batch=None):
        tpl = OPSMON_TPL.get(scope) or OPSMON_TPL['balance']
        delivery_results = []
        template_id = str((opts or {}).get('template_id') or '')
        vars_map = {'level': _alert_level_label(None), **(vars_map or {})}
        vars_map.setdefault('title_context', str(vars_map.get('name') or vars_map.get('event') or vars_map.get('rule_name') or '运维告警'))
        ssl_items = [{**item, 'level': vars_map['level']} for item in (opts.get('ssl_items') or [])]
        acc_by_id = {str(a.get('id')): a for a in accounts if isinstance(a, dict)}
        node_action_links = None
        trend_cache = None
        for w in ways or []:
            if not isinstance(w, dict):
                continue
            acc = acc_by_id.get(str(w.get('account_id') or ''))
            if not acc or acc.get('enabled') is False:
                continue
            channel = acc.get('type') or ''
            delivery = {**opts, 'recipient_user_ids': w.get('recipient_user_ids') or [],
                        'inbox_priority': w.get('inbox_priority') or 'normal'}
            linked = (
                self._managed_template(mon, scope, str(w.get('template_id') or ''), channel)
                or self._managed_template(mon, scope, template_id, channel)
            )
            fallback_id = f'tpl_{scope}_default'
            if scope == 'node' and channel in ('email', 'dingtalk', 'inbox'):
                fallback_rule = snapshot_hit.get('rule') if isinstance(snapshot_hit, dict) else {}
                fallback_id = self._node_kind_template_id(fallback_rule or {}, channel) or fallback_id
            fallback = (self._managed_template(mon, scope, fallback_id, channel) or
                        self._managed_template(mon, scope, f'tpl_{scope}_default', channel))
            default_text = {} if scope == 'node' else fallback
            mail = linked or fallback
            if scope == 'ssl' and channel == 'email':
                try:
                    from main import _ops_notify_email_design
                    design = _ops_notify_email_design()
                    mail = {**mail,
                            'email_layout': mail.get('email_layout') or design.get('default_layout') or 'clouddeploy',
                            'email_icon': mail.get('email_icon') or 'warning'}
                except (ImportError, OSError, ValueError, TypeError):
                    pass
            if channel == 'dingtalk':
                if 'ding_at_all' in w:
                    delivery['ding_at_all'] = w['ding_at_all'] is True
                delivery['ding_msg_type'] = str(
                    mail.get('ding_msg_type') or acc.get('ding_msg_type') or acc.get('message_type') or 'markdown'
                )
            if linked:
                title_tpl = linked.get('title_tpl') or tpl['title']
                body_tpl = linked.get('body_tpl', tpl['body'])
                item_tpls = linked.get('item_tpls') if isinstance(linked.get('item_tpls'), dict) else {}
                item_tpl = (item_tpls.get(channel) or linked.get('item_tpl') or OPSMON_SSL_ITEM_TPL)
            else:
                title_tpl = w.get('title_tpl') or default_text.get('title_tpl') or tpl['title']
                body_tpl = (w.get('body_tpl') or
                            (default_text.get('body_tpl') if 'body_tpl' in default_text else tpl['body']))
                item_tpls = w.get('item_tpls') if isinstance(w.get('item_tpls'), dict) else {}
                item_tpl = (item_tpls.get(channel) or w.get('item_tpl') or
                            default_text.get('item_tpl') or OPSMON_SSL_ITEM_TPL)
            if scope == 'ssl':
                if item_tpl.strip() == OPSMON_SSL_ITEM_TPL_LEGACY:
                    item_tpl = OPSMON_SSL_ITEM_TPL
                if body_tpl.strip() == OPSMON_SSL_BODY_LEGACY:
                    body_tpl = OPSMON_TPL['ssl']['body']
            legacy_titles = {
                'balance': {'费用余额预警', '{{name}}', '【{{level}}】{{name}}', '[CloudDeploy {{level}}] {{name}}', 'CloudDeploy · {{name}}'},
                'ssl': {'【重要SSL证书到期告警】', '{{name}}', '【{{level}}】{{name}}', '[CloudDeploy {{level}}] {{name}}', 'CloudDeploy · {{name}}'},
                'node': {'{{name}}', '【{{level}}】{{name}}', '【{{level}}】{{metric}} · {{event}}', '【{{level}}】{{event}}',
                         '[CloudDeploy {{level}}] {{name}}', 'CloudDeploy · {{name}}', '{{level}} · {{event}} · {{name}}'},
                'general': {'{{name}}', '【{{level}}】{{name}}', '【{{level}}】{{metric}} · {{event}}', '【{{level}}】{{event}}',
                            '[CloudDeploy {{level}}] {{name}}', 'CloudDeploy · {{name}}', '{{level}} · {{event}} · {{name}}'},
            }
            if scope in legacy_titles and title_tpl.strip() in legacy_titles[scope]:
                title_tpl = OPSMON_TPL[scope]['title']
            builtin_ding = False
            if scope in ('node', 'general') and channel == 'dingtalk':
                body_tpl = re.sub(r'\{\{\s*snapshot_text\s*\}\}', '{{snapshot_markdown}}', body_tpl)
                if _previous_ding_body(body_tpl) or body_tpl.strip() == monitor_ding_body().strip():
                    builtin_ding = bool(snapshot_hit)
                    body_tpl = monitor_ding_body((snapshot_hit or {}).get('kind'))
                if ((snapshot_hit or {}).get('kind') == 'resource' and vars_map.get('alert_nodes')
                        and not re.search(r'\{\{\s*(?:alert_(?:nodes|items)|ding_nodes|snapshot_image)\s*\}\}', body_tpl)):
                    snapshot_token = re.search(r'\{\{\s*snapshot(?:_html|_markdown|_image)?\s*\}\}', body_tpl)
                    if snapshot_token:
                        before, after = body_tpl[:snapshot_token.start()], body_tpl[snapshot_token.start():]
                        body_tpl = '\n\n'.join(filter(None, (before.rstrip(), NODE_DING_DETAILS_TPL, after)))
                    else:
                        body_tpl = '\n\n'.join(filter(None, (body_tpl.rstrip(), NODE_DING_DETAILS_TPL)))
            node_alert_context = scope in ('node', 'general') and snapshot_hit is not None
            image_template = (self._node_resource_image_template(mon, mail, str(snapshot_hit.get('kind') or 'resource'))
                              if node_alert_context and channel in ('dingtalk', 'email', 'inbox') else {})
            node_image_selected = node_alert_context and channel in ('dingtalk', 'email', 'inbox') and bool(
                self._alert_image_id(mail, {'resource': 'resource', 'docker_service': 'docker', 'swarm_restart': 'swarm'}.get(
                    str((snapshot_hit or {}).get('kind') or ''), 'resource')))
            include_snapshot = node_alert_context and (
                mail.get('include_snapshot') is True or w.get('include_snapshot') is True or
                bool(image_template) or node_image_selected)
            ssl_image_selected = scope == 'ssl' and channel in ('dingtalk', 'email') and bool(mail.get('resource_image_template_id'))
            ssl_image_markdown, ssl_png = ('', b'')
            if ssl_image_selected:
                produced = self._ssl_expiry_image_markdown(
                    mon, mail, ssl_items, str(vars_map.get('time') or ''), cfg=cfg or {})
                if isinstance(produced, tuple):
                    ssl_image_markdown, ssl_png = (produced + ('', b''))[:2]
                else:
                    ssl_image_markdown = str(produced or '')
            ssl_image_markdown = str(ssl_image_markdown or '')
            ssl_png = bytes(ssl_png or b'') if isinstance(ssl_png, (bytes, bytearray)) else b''
            email_inline_images = []
            trend_blocks = []
            trend_attachments = []
            ssl_image_block = ssl_image_markdown
            if channel == 'email' and ssl_png.startswith(b'\x89PNG\r\n\x1a\n'):
                local = f'ssl-{uuid.uuid4().hex}'
                ssl_image_block = (
                    '<div style="margin:4px 0 8px">'
                    f'<img src="cid:{local}@clouddeploy.local" width="680" alt="SSL 证书到期明细" '
                    'style="display:block;width:100%;max-width:680px;height:auto;border:0;border-radius:12px">'
                    '</div>')
                email_inline_images = [{
                    'cid': f'<{local}@clouddeploy.local>',
                    'data': base64.b64encode(ssl_png).decode('ascii'),
                }]
            elif channel == 'email' and ssl_image_markdown:
                ssl_image_block = _email_snapshot_images(ssl_image_markdown)
            if ssl_image_selected and channel == 'dingtalk' and str(delivery['ding_msg_type']).lower() not in ('markdown', 'md', 'actioncard'):
                delivery['ding_msg_type'] = 'markdown'
            use_vars = dict(vars_map)
            if node_alert_context:
                recovery = (snapshot_hit or {}).get('recovery') is True or str((opts or {}).get('kind') or '') == 'node_recovery'
                rule = snapshot_hit.get('rule') if isinstance(snapshot_hit, dict) and isinstance(snapshot_hit.get('rule'), dict) else {}
                notice = alert_notice_style(rule.get('alert_level') or (snapshot_hit or {}).get('alert_tier'), recovery)
                use_vars.setdefault('phase', notice['phase'])
                use_vars.setdefault('level_color', notice['color'])
                use_vars.setdefault('level_bg', notice['bg'])
                use_vars.setdefault('level_border', notice['border'])
                use_vars['time_label'] = '恢复时间' if recovery else '触发时间'
                use_vars['items_heading'] = '恢复明细' if recovery else '告警明细'
                use_vars['count_label'] = '恢复节点' if recovery else '触发节点'
            if channel == 'dingtalk' and node_alert_context and snapshot_hit.get('kind') == 'resource':
                details = [line for line in str(use_vars.get('alert_items') or '').splitlines() if line.strip()]
                if details and not any('：**' in line for line in details):
                    use_vars['alert_items'] = '\n'.join(f'{index}. {line.removeprefix("- ")}'
                                                       for index, line in enumerate(details, 1))
            snapshot_template = self._node_snapshot_template(mon, mail, channel) if node_alert_context else {}
            snapshot_style = str(snapshot_template.get('snapshot_style') or mail.get('snapshot_style') or 'detailed')
            email_palette = {}
            email_layout = ''
            if node_alert_context and channel == 'email' and str(mail.get('email_layout') or '') != 'script':
                try:
                    from main import _ops_notify_email_design
                    email_design = _ops_notify_email_design()
                    email_layout = str(mail.get('email_layout') or email_design.get('default_layout') or '')
                    use_vars.update((email_design.get('layouts') or {}).get('clean') or {})
                except (ImportError, OSError, ValueError, TypeError):
                    email_palette = {}
            if builtin_ding:
                nodes = sorted((node for node in snapshot_hit.get('_snapshot_nodes') or [] if isinstance(node, dict)),
                               key=lambda node: self._node_ding_score(snapshot_hit, node), reverse=True)
                single = len(nodes) == 1 and str(use_vars.get('count') or 1) == '1'
                try:
                    detail = self._node_snapshot_image_markdown(snapshot_hit, image_template)
                except Exception:
                    LOG.exception('DingTalk image unavailable; using archived resource summary')
                    detail = ''
                if not detail:
                    detail = '\n\n'.join(self._node_ding_image_block(node) for node in nodes[:10])
                    if len(nodes) > 10:
                        detail += f'\n\n> 仅展示前 10 台，共 {len(nodes)} 台'
                use_vars['ding_identity'] = ''
                for node in nodes[:10]:
                    code = self._node_region_token(node.get('region') or snapshot_hit.get('region'))
                    name = node.get('role') or node.get('node') or '节点'
                    label = ' · '.join(filter(None, (code, name)))
                    region = node.get('region_label') or code or '—'
                    ip = str(node.get('ip') or '').strip()
                    identity = f"IP：{ip or '—'}\n\n大区：{region}"
                    original = f'**{label}**' + (f' / {ip}' if ip else '') + '\n\n'
                    if single:
                        use_vars.update(ding_scope=label, ding_identity=identity + '\n\n')
                        detail = detail.removeprefix(original)
                    else:
                        detail = detail.replace(original, f'**{label}**\n\n{identity}\n\n', 1)
                use_vars['snapshot_image'] = detail or '暂无有效资源采样'
                if single and use_vars.get('node_subject'):
                    stats = nodes[0].get('stats') or {}
                    readings = []
                    for key, metric in (('cpu', 'CPU'), ('mem', '内存'), ('disk', '磁盘')):
                        raw = self._node_metric_value(stats, key)
                        if raw is None:
                            raw = stats.get(key + '_pct')
                        readings.append(f'{metric} {self._node_snapshot_percent_text(raw)}')
                    snapshot = ' | '.join(readings) if stats else '暂无有效资源采样'
                    if nodes[0].get('last_known'):
                        snapshot = '最后有效采样 · ' + snapshot
                    name = nodes[0].get('node') or name
                    use_vars['ding_identity'] = '节点：' + ' · '.join(filter(None, (name, ip)))
                    use_vars['ding_snapshot'] = '快照：' + snapshot
                    use_vars['snapshot_image'] = detail if '![' in detail else ''
            elif node_alert_context:
                report = channel == 'email' and 'class="cd-incident"' in str(mail.get('email_body_tpl') or '')
                if report and '{{focus_reading_label}}' in mail.get('email_body_tpl', ''):
                    if use_vars.get('focus_reading_label'):
                        use_vars['focus_state'] = '已恢复' if recovery else notice['level']
                        use_vars['headline'] = '阈值 ' + escape_html(str(use_vars.get('threshold') or '—'))
                    else:
                        use_vars['focus_reading_label'] = use_vars.get('focus_note') or '当前状态'
                if channel == 'email' and rule.get('email_trend') is True:
                    if trend_cache is None:
                        try:
                            from backend.alert_mail import trends
                            trend_cache = trends(self, snapshot_hit)
                        except Exception:
                            LOG.exception('Email trend unavailable; retaining alert body')
                            trend_cache = (['<small>暂时无法生成趋势图</small>'], [])
                    trend_blocks, trend_attachments = trend_cache
                snapshot_text = (use_vars.get('snapshot_text') if snapshot_style == 'detailed' else None) or self._node_snapshot_text(snapshot_hit, snapshot_style)
                if report:
                    try:
                        from backend.alert_mail import render
                        snapshot_html = render(self, snapshot_hit, snapshot_style != 'summary', trend_blocks)
                    except Exception:
                        LOG.exception('Resource report unavailable, using plain snapshot')
                        snapshot_html = '<div>' + escape_html(snapshot_text or '暂无资源采样').replace('\n', '<br>') + '</div>'
                    if len(snapshot_hit.get('_snapshot_nodes') or []) == 1:
                        use_vars['alert_items_html'] = ''
                else:
                    snapshot_html = (use_vars.get('snapshot_html') if snapshot_style == 'detailed' else None) or self._node_snapshot_html(snapshot_hit, snapshot_style)
                if email_palette and channel == 'email':
                    snapshot_html = self._node_email_style_html(snapshot_html, email_palette)
                    use_vars['alert_items_html'] = self._node_email_style_html(
                        str(use_vars.get('alert_items_html') or ''), email_palette)
                use_vars.update(snapshot_text=snapshot_text, snapshot_html=snapshot_html,
                                snapshot_markdown=self._node_snapshot_markdown(snapshot_hit, snapshot_style))
                snapshot_tpl = str(snapshot_template.get('body_tpl') or
                                   ('{{snapshot_html}}' if channel == 'email' else
                                    '{{snapshot_markdown}}' if channel == 'dingtalk' else '{{snapshot_text}}'))
                image_markdown = (self._node_snapshot_image_markdown(snapshot_hit, image_template)
                                  if channel in ('dingtalk', 'email', 'inbox') else '')
                image_block = image_markdown
                if channel in ('email', 'inbox') and image_markdown:
                    image_block = _email_snapshot_images(image_markdown)
                use_vars['snapshot_image'] = image_block
                use_vars.update(self._node_snapshot_child_vars(
                    snapshot_hit, snapshot_style, channel, snapshot_template, use_vars, snapshot_tpl))
                snapshot_block = _render_tpl(snapshot_tpl, use_vars, html=channel == 'email')
                image_selected = node_image_selected
                template_sources = '\n'.join((
                    str(body_tpl or ''), str(mail.get('email_body_tpl') or ''),
                    str(mail.get('inbox_body_tpl') or ''), str(snapshot_tpl or '')))
                image_alongside = bool(re.search(r'\{\{\s*snapshot_image\s*\}\}', template_sources) and
                                       re.search(r'\{\{\s*snapshot(?:_text|_html|_markdown)?\s*\}\}', template_sources))
                if image_selected and not image_alongside and image_block:
                    # A template that only asks for the picture uses the relayed image
                    # in place of the long text snapshot.
                    snapshot_block = image_block
                    use_vars['snapshot_image'] = image_block
                    for key in ('snapshot_nodes', 'snapshot_swarm', 'snapshot_text',
                                'snapshot_html', 'snapshot_markdown'):
                        use_vars[key] = ''
                    if channel == 'email':
                        use_vars['snapshot_html'] = image_block
                elif image_selected and not image_alongside:
                    use_vars['snapshot_image'] = snapshot_block
                elif image_selected and image_alongside:
                    use_vars['snapshot_image'] = image_block
                elif image_block and not re.search(r'\{\{\s*snapshot_image\s*\}\}', snapshot_tpl):
                    # Keep the channel-specific representation: email needs real
                    # <img> markup, while DingTalk uses Markdown image syntax.
                    snapshot_block = '\n\n'.join(part for part in (snapshot_block.rstrip(), image_block) if part)
                if email_palette and channel == 'email':
                    snapshot_block = self._node_email_style_html(snapshot_block, email_palette)
                use_vars.update(snapshot=snapshot_block, snapshot_style=snapshot_style)
                if channel == 'dingtalk' and re.search(r'\{\{\s*snapshot_image\s*\}\}', body_tpl):
                    nodes = [node for node in (snapshot_hit.get('_snapshot_nodes') or []) if isinstance(node, dict)]
                    nodes.sort(key=lambda node: self._node_ding_score(snapshot_hit, node), reverse=True)
                    use_vars['snapshot_image'] = image_markdown or '\n\n'.join(
                        self._node_ding_image_block(node, '', snapshot_hit.get('region')) for node in nodes[:10]
                    ) or '暂无有效资源采样'
            if scope == 'ssl' and ssl_image_block:
                detail = f'\n\n{ssl_image_block}\n\n' if channel == 'dingtalk' else ''
                detail_html = detail if channel == 'dingtalk' else ssl_image_block
                use_vars = {**vars_map, 'detail': detail, 'list': detail,
                            'detail_html': detail_html, 'snapshot_image': detail_html}
            elif scope == 'ssl' and ssl_items:
                has_index = bool(re.search(r'\{\{\s*index\s*\}\}', item_tpl))
                details = []
                for item in ssl_items:
                    rendered_item = _render_tpl(item_tpl, item)
                    if not has_index:
                        rendered_item = ('- ' if channel == 'dingtalk' else item['index'] + '.') + rendered_item
                    elif channel == 'dingtalk':
                        # The default item starts with Markdown bold (**1. ...**).
                        # Move the ordinal into a real list marker while keeping the
                        # bold heading balanced, so preview and sent Markdown agree.
                        rendered_item = re.sub(r'^\s*\*\*(\d+)\.\s*', '- **', rendered_item, count=1)
                        rendered_item = re.sub(r'^\s*\d+\.\s*', '- ', rendered_item, count=1)
                    else:
                        rendered_item = rendered_item.replace('**', '')
                    details.append(rendered_item)
                separator = '\n\n' if channel == 'dingtalk' else '\n--------------------------------\n'
                detail = separator.join(text for text in details if text.strip())
                use_vars = {**vars_map, 'detail': detail, 'list': detail}
            if node_alert_context and channel in ('email', 'dingtalk', 'inbox'):
                if node_action_links is None:
                    node_action_links = (self._node_alert_detail_link(snapshot_hit, use_vars),
                                         self._node_alert_process_url(snapshot_hit))
                detail_url, process_url = node_action_links
                if channel == 'email':
                    links = [
                        f'<a href="{escape_html(url)}" style="font-size:13px;color:#1765bf;text-decoration:underline">{label}</a>'
                        for label, url in (('告警记录', detail_url), ('打开运维', process_url)) if url
                    ]
                    use_vars.update(detail_url=detail_url, process_url=process_url,
                                    action_buttons_html=('<div style="margin-top:14px;padding-top:10px;border-top:1px solid #e4e7ec">'
                                                         + ' &nbsp;·&nbsp; '.join(links) + '</div>' if links else ''))
                    if report:
                        label = '查看告警详情'
                        capture = (snapshot_hit.get('rule') or {}).get('incident_logs')
                        if isinstance(capture, dict) and capture.get('enabled') is True:
                            label = '查看详情与异常日志'
                        use_vars['action_buttons_html'] = (
                            f'<a href="{escape_html(detail_url)}" style="display:inline-block;'
                            f'color:{notice["mail"]};font-size:13px;font-weight:600;text-decoration:none">{label} ↗</a>'
                            if detail_url else '')
                if channel == 'inbox':
                    buttons = []
                    for label, url, color in (
                            ('查看详情', detail_url, '#a65300'),
                            ('去处理', process_url, '#344054')):
                        if url:
                            buttons.append(
                                f'<a href="{escape_html(url)}" target="_blank" rel="noopener noreferrer" '
                                f'style="display:inline-block;margin:0 8px 8px 0;padding:10px 18px;'
                                f'border:1px solid {color};border-radius:7px;background:{color};'
                                f'color:#ffffff;text-decoration:none;font-size:13px;font-weight:bold">{label}</a>')
                    use_vars.update(detail_url=detail_url, process_url=process_url,
                                    action_buttons_html=(
                                        '<div style="margin:18px 0 4px;text-align:center">' +
                                        ''.join(buttons) + '</div>' if buttons else ''))
            if node_alert_context and channel == 'dingtalk':
                if mail.get('ding_action_buttons_configured') is True:
                    configured_buttons = mail.get('ding_action_buttons')
                    buttons = []
                    if isinstance(configured_buttons, list):
                        for row in configured_buttons:
                            if not isinstance(row, dict):
                                continue
                            button_title = str(row.get('title') or '').strip()
                            button_url = str(row.get('url') or row.get('actionURL') or '').strip()
                            if button_title and button_url:
                                buttons.append({'title': button_title, 'url': button_url})
                            if len(buttons) >= 5:
                                break
                    # ActionCard needs a destination. An explicitly empty list
                    # removes system/account buttons and falls back to Markdown.
                    delivery.update(ding_action_buttons=buttons, ding_replace_action_buttons=True)
                    if buttons:
                        delivery.update(ding_msg_type='actionCard', ding_force_action_card=True)
                    else:
                        delivery.update(ding_msg_type='markdown', ding_force_action_card=False)
                else:
                    detail_url, process_url = node_action_links
                    buttons = []
                    if detail_url:
                        buttons.append({'title': '查看详情', 'url': detail_url})
                    if process_url:
                        buttons.append({'title': '去处理', 'url': process_url})
                    # Preserve generated navigation for legacy templates that have
                    # never saved an explicit button configuration.
                    delivery['ding_msg_type'] = 'actionCard'
                    delivery['ding_force_action_card'] = True
                    delivery.update(ding_action_buttons=buttons, ding_replace_action_buttons=True,
                                    ding_force_action_card=True)
            if acc.get('type') == 'http':
                var_tpls = {**((linked or fallback).get('http_var_tpls') or {}),
                            **(w.get('var_tpls') if isinstance(w.get('var_tpls'), dict) else {})}
                http_vars = {}
                # minimal: title/body + any keys in var_tpls
                keys = set(var_tpls.keys()) | {'title', 'body'}
                for k in keys:
                    raw = var_tpls.get(k)
                    if not raw:
                        raw = {'title': title_tpl, 'body': body_tpl}.get(k, '')
                    http_vars[k] = _render_tpl(str(raw), use_vars)
                if include_snapshot:
                    http_vars.setdefault('snapshot_text', str(use_vars.get('snapshot_text') or ''))
                    http_vars.setdefault('snapshot_html', str(use_vars.get('snapshot_html') or ''))
                    http_vars.setdefault('snapshot', str(use_vars.get('snapshot') or ''))
                title = http_vars['title']
                body = http_vars['body']
                if resource_batch is not None and set(http_vars) <= {'title', 'body'}:
                    resource_batch.append(_ResourceNotice(acc, title, body, delivery, {}, snapshot_hit, delivery_results))
                else:
                    result = self._dispatch_account(user_id, mon, acc, title, body, http_vars, delivery)
                    delivery_results.append(self._alert_delivery_result(channel, acc, title, body, result))
                continue
            title = _render_tpl(title_tpl, use_vars)
            body = _render_tpl(body_tpl, use_vars)
            if node_alert_context and channel == 'dingtalk':
                body = re.sub(r'持续\s*[:：]?\s*立即', '已触发', body)
            if (acc.get('type') == 'email' and node_alert_context and
                    re.sub(r'\s+', '', str(body_tpl or '')) == re.sub(r'\s+', '', MONITOR_INBOX_BODY)):
                summary = str(use_vars.get('summary') or use_vars.get('event') or '').strip()
                metric = str(use_vars.get('metric') or use_vars.get('service') or '').strip()
                value = str(use_vars.get('value') or '').strip()
                threshold = str(use_vars.get('threshold') or '').strip()
                duration = str(use_vars.get('duration') or '').strip()
                lines = [f"{use_vars.get('level')} · {use_vars.get('phase')}"]
                if summary:
                    lines.append(summary)
                detail_bits = [part for part in (metric,
                    f'当前 {value}' if value else '',
                    f'阈值 {threshold}' if threshold else '') if part]
                if detail_bits:
                    lines.append(' · '.join(detail_bits))
                if duration:
                    lines.append(str(use_vars.get('duration_status') or f'持续 {duration}'))
                time_label = str(use_vars.get('time_label') or '告警时间')
                time_val = str(use_vars.get('time') or '').strip()
                if time_val:
                    lines.append(f'{time_label} {time_val}')
                body = '\n'.join(lines)
            if scope == 'node' and str((snapshot_hit or {}).get('kind') or '') == 'resource':
                severity_prefix = f"【{str(use_vars.get('level') or _alert_level_label(None))}】"
                if not str(title or '').strip().startswith(severity_prefix):
                    title = severity_prefix + (str(title or '').strip() or str(use_vars.get('title_context') or '资源阈值告警'))
                if channel == 'dingtalk':
                    body = body.lstrip()
                    while body:
                        first, _, rest = body.partition('\n')
                        heading = re.sub(r'^#{1,6}\s+', '', first.strip()).strip('* ').strip()
                        if heading != title:
                            break
                        body = rest.lstrip()
                    if delivery.get('ding_force_action_card') is True and not body.lstrip().startswith('#'):
                        body = f'### {title}\n\n{body}'.rstrip()
            if builtin_ding:
                title = use_vars.get('node_subject') or body.partition('\n')[0].removeprefix('### ').strip()
                if use_vars.get('ding_snapshot'):
                    kind = snapshot_hit.get('kind')
                    condition = ('阈值：' + str(use_vars.get('ding_threshold') or '—') if kind == 'resource'
                                 else use_vars.get('ding_condition') or '')
                    duration = use_vars.get('ding_duration_status') if kind != 'heartbeat' and not recovery else ''
                    lines = ['### ' + title, f"#### **{use_vars['ding_headline']}**", use_vars['ding_identity'],
                             ' · '.join(filter(None, (condition, duration))), f"时间：{use_vars['time']}",
                             use_vars['ding_snapshot'], use_vars.get('snapshot_image')]
                    body = '\n\n'.join(filter(None, lines))
                else:
                    body = '### ' + title + '\n' + body.partition('\n')[2]
                if not delivery.get('ding_force_action_card'):
                    body = body.partition('\n')[2].lstrip()
            snapshot_ref = r'\{\{\s*snapshot(?:_text|_html|_markdown|_image)?\s*\}\}'
            inbox_html_tpl = acc.get('type') == 'inbox' and str(mail.get('inbox_body_tpl') or '').strip()
            if include_snapshot and acc.get('type') != 'email' and not inbox_html_tpl and use_vars.get('snapshot') and not re.search(snapshot_ref, body_tpl):
                body = (body.rstrip() + '\n\n' + str(use_vars['snapshot'])).strip()
            if ssl_image_selected and channel == 'dingtalk':
                if ssl_image_block and ssl_image_block not in body:
                    body = '\n\n'.join(filter(None, (body.rstrip(), ssl_image_block)))
                elif not ssl_image_block:
                    detail = str(use_vars.get('detail') or '')
                    if detail and detail not in body:
                        body = '\n\n'.join(filter(None, (body.rstrip(), detail)))
                    body = '\n\n'.join(filter(None, (body.rstrip(), '> SSL 图片生成或上传失败，请检查图片模板与 MinIO 配置。')))
            mail_fields = {}
            if inbox_html_tpl:
                mail_fields['body_html'] = _render_tpl(
                    str(mail.get('inbox_body_tpl') or ''), {**use_vars, 'title': title, 'body': body}, html=True)
            if acc.get('type') == 'email':
                if use_vars.get('preheader'):
                    mail_fields['email_preheader'] = use_vars['preheader']
                body_html = _render_email_body(mail, scope, body_tpl, use_vars, title, body,
                                               [] if ssl_image_block else ssl_items)
                if scope == 'ssl' and not body_html:
                    body_html = _render_tpl(body_tpl, use_vars, html=True).replace('\r\n', '\n').replace('\r', '\n').replace('\n', '<br>')
                email_body_tpl = str(mail.get('email_body_tpl') or '')
                email_image_ref_pattern = (r'\{\{\s*(?:detail_html|snapshot_image)\s*\}\}'
                                           if email_body_tpl.strip() else
                                           r'\{\{\s*(?:detail|list|detail_html|snapshot_image)\s*\}\}')
                email_image_ref_source = email_body_tpl if email_body_tpl.strip() else body_tpl
                if ssl_image_block and not re.search(email_image_ref_pattern, email_image_ref_source):
                    body_html += ssl_image_block
                html_uses_snapshot = bool(re.search(snapshot_ref, str(mail.get('email_body_tpl') or '')))
                body_uses_snapshot = bool(re.search(snapshot_ref, body_tpl))
                wants_email_snapshot = node_alert_context and bool(use_vars.get('snapshot')) and (include_snapshot or body_uses_snapshot)
                if node_alert_context and not body_html:
                    body_text_tpl = re.sub(snapshot_ref, '', body_tpl) if wants_email_snapshot and not html_uses_snapshot else body_tpl
                    body_html = _render_tpl(body_text_tpl, use_vars, html=True).replace('\r\n', '\n').replace('\r', '\n').replace('\n', '<br>')
                if wants_email_snapshot and not html_uses_snapshot:
                    body_html += str(use_vars['snapshot'])
                if node_alert_context and email_layout != 'v8' and use_vars.get('action_buttons_html') and not re.search(
                        r'\{\{\s*action_buttons_html\s*\}\}',
                        str(mail.get('email_body_tpl') or '') + '\n' + str(body_tpl or '')):
                    body_html += str(use_vars['action_buttons_html'])
                if (scope == 'node' and str((snapshot_hit or {}).get('kind') or '') == 'resource'
                        and mail.get('email_layout') == 'script'
                        and 'class="cdp-alert-summary"' not in body_html):
                    visible_alert_title = f"【{use_vars.get('level') or _alert_level_label(None)}】{use_vars.get('title_context') or '资源阈值告警'}"
                    if visible_alert_title not in body_html and escape_html(visible_alert_title) not in body_html:
                        title_block = ('<div style="margin:0 0 12px;padding:13px 16px;border-left:4px solid ' +
                                       str(use_vars.get('level_color') or '#b42318') +
                                       ';border-radius:7px;background:' + str(use_vars.get('level_bg') or '#fff1f0') +
                                       ";color:#18243a;font-family:Arial,'PingFang SC','Microsoft YaHei','Hiragino Sans GB',sans-serif;"
                                       'font-size:17px;font-weight:600;line-height:1.45">' +
                                       escape_html(visible_alert_title) + '</div>')
                        body_html = title_block + body_html
                # Custom layouts and picture-only templates may omit the resource table.
                if trend_blocks:
                    if not body_html:
                        body_html = escape_html(body).replace('\n', '<br>')
                    body_html += ''.join(block for block in trend_blocks if block not in body_html)
                diagnostic = str((snapshot_hit or {}).get('_swarm_diagnostic_text') or '') if node_alert_context else ''
                label = 'Docker 故障诊断' if (snapshot_hit or {}).get('_docker_diagnostics') else 'Swarm 故障诊断'
                if node_alert_context and snapshot_hit.get('kind') in ('docker_service', 'swarm_restart'):
                    if 'class="cd-service-incident"' not in (body_html or ''):
                        try:
                            from backend.alert_mail import incident_html
                            incident = incident_html(self, snapshot_hit)
                        except Exception:
                            LOG.exception('Incident card unavailable; retaining alert body')
                            incident = ''
                        if incident:
                            body_html = (body_html or escape_html(body).replace('\n', '<br>')) + incident
                        elif diagnostic:
                            body_html = (body_html or escape_html(body)) + '<div><b>' + label + '</b><br>' + escape_html(diagnostic).replace('\n', '<br>') + '</div>'
                    if diagnostic:
                        body = body.rstrip() + '\n\n' + label + '\n' + diagnostic
                if node_alert_context and body_html:
                    # Mail clients block scripts. Each link opens the same archived record.
                    for key, caption in (('cpu', 'CPU'), ('share', '系统占比')):
                        marker = f'<!--cdp-sort-{key}-->{caption}<!--/cdp-sort-->'
                        heading = caption
                        if marker in body_html and 'ops_record=' in (detail_url or ''):
                            href = escape_html(detail_url + '&ops_sort=' + key)
                            heading = (f'<a href="{href}" title="在告警详情按{caption}降序查看" '
                                       f'style="color:#175db3;text-decoration:underline">{caption} ↓</a>')
                        body_html = body_html.replace(marker, heading)
                if body_html:
                    if node_alert_context and email_palette:
                        body_html = self._node_email_style_html(body_html, email_palette)
                    mail_fields['body_html'] = body_html
                if trend_attachments:
                    mail_fields['email_trend_attachments'] = trend_attachments
                if email_inline_images:
                    mail_fields['email_inline_images'] = email_inline_images
                mail_fields.update({key: mail[key] for key in ('email_layout', 'email_icon', 'email_logo') if mail.get(key)})
                if node_alert_context and email_layout:
                    mail_fields['email_layout'] = email_layout
                    mail_fields['email_theme'] = mail.get('email_theme') or 'classic'
                if node_alert_context:
                    mail_fields.update(
                        email_accent=notice['color'],
                        email_notice_bg=notice['bg'],
                        email_notice_border=notice['border'],
                        email_phase=notice['phase'],
                        email_level_label=str(use_vars.get('level') or notice['level']),
                    )
                if scope == 'node' and str((opts or {}).get('kind') or '') == 'node_recovery':
                    mail_fields['email_icon'] = 'check'
                if any(mail.get(key) for key in ('email_layout', 'email_icon', 'email_logo')):
                    mail_fields.update(email_scope=scope, email_time=use_vars.get('time'))
                # Format only the outgoing Subject after rendering custom body {{title}} tokens.
                if use_vars.get('mail_subject') and title_tpl.strip() == tpl['title']:
                    title = use_vars['mail_subject']
                elif node_alert_context:
                    if recovery:
                        title = re.sub(r'^【(?:一般|重要|紧急)告警】', '【告警恢复】', title)
                    if not title.startswith(('🔴', '🟢')):
                        title = ('🟢' if recovery else '🔴') + title
            if resource_batch is not None and channel in ('email', 'inbox', 'dingtalk'):
                resource_batch.append(_ResourceNotice(acc, title, body, delivery, mail_fields, snapshot_hit, delivery_results))
                continue
            result = self._dispatch_account(user_id, mon, acc, title, body, {}, delivery, **mail_fields)
            delivery_results.append(self._alert_delivery_result(channel, acc, title, body, result))
        return delivery_results

    @staticmethod
    def _alert_delivery_result(channel, account, title, body, result):
        result = result if isinstance(result, dict) else {'ok': False, 'error': '未返回发送结果'}
        return {
            'channel': str(channel or ''),
            'channel_name': {'inbox': '站内信', 'email': '邮件', 'dingtalk': '钉钉', 'http': 'Webhook'}.get(str(channel or ''), str(channel or '通知')),
            'account_id': str((account or {}).get('id') or ''),
            'account_name': str((account or {}).get('name') or (account or {}).get('email') or ''),
            'ok': result.get('ok') is True,
            'error': str(result.get('error') or '')[:1000],
            'title': str(title or '')[:500],
            'body': str(body or '')[:8000],
        }

    def _dispatch_account(self, user_id, mon, acc, title, body, http_vars, opts, **mail_fields):
        if mon.get('alerts_enabled') is False and not opts.get('force'):
            return {'ok': False, 'error': '后台监控已停用'}
        kind = str(opts.get('kind') or 'alert')
        level = str(opts.get('level') or 'warn')
        if (acc.get('type') == 'inbox' and not opts.get('persist_inbox') and not opts.get('recipient_user_ids')
                and opts.get('inbox_priority') not in ('normal', 'urgent')):
            inbox = mon.get('inbox') if isinstance(mon.get('inbox'), list) else []
            inbox.insert(0, {
                'id': f'ib_{uuid.uuid4().hex[:10]}',
                'at': _now_str(),
                'title': title,
                'body': body,
                'body_html': str(mail_fields.get('body_html') or ''),
                'kind': kind,
                'level': level,
                'read': False,
                'meta': opts.get('meta') or {},
            })
            mon['inbox'] = inbox[:200]
            return {'ok': True, 'summary': '已写入站内通知'}
        try:
            result = self.api.send_ops_notify({
                'targets': [{
                    'type': acc.get('type'),
                    'title': title,
                    'body': body,
                    **({'ding_msg_type': opts.get('ding_msg_type')} if acc.get('type') == 'dingtalk' and opts.get('ding_msg_type') else {}),
                    **({'ding_at_all': opts['ding_at_all']} if acc.get('type') == 'dingtalk' and 'ding_at_all' in opts else {}),
                    **({'ding_action_buttons': opts.get('ding_action_buttons')} if acc.get('type') == 'dingtalk' and 'ding_action_buttons' in opts else {}),
                    **({'ding_replace_action_buttons': True} if acc.get('type') == 'dingtalk' and opts.get('ding_replace_action_buttons') is True else {}),
                    **({'ding_force_action_card': True} if acc.get('type') == 'dingtalk' and opts.get('ding_force_action_card') is True else {}),
                    **mail_fields,
                    'account': acc,
                    'http_vars': http_vars or {},
                    'meta': opts.get('meta') or {},
                    'recipient_user_ids': opts.get('recipient_user_ids') or [],
                    'inbox_priority': opts.get('inbox_priority') or 'normal',
                }],
                'kind': kind,
                'level': level,
            }, user_id)
            return result if isinstance(result, dict) else {'ok': False, 'error': '通知服务未返回发送结果'}
        except Exception:
            traceback.print_exc()
            return {'ok': False, 'error': '通知发送发生异常'}

    def _persist_ops_monitor(self, user_id: str, mon: dict):
        from task_runtime import apply_monitor_results
        with self.api._config_update_lock:
            uid = (user_id or '').strip()
            if '_node_history_revision' in mon and 'node_alerts' in mon.get('_checked_kinds', []):
                pool = getattr(self, 'machine_pool', None)
                if pool:
                    pool.store.save_pool_alert_result(uid, mon)
                else:
                    cfg = self.api._cfg_mgr.load() or {}
                    shared = cfg.get('node_monitor') or {}
                    if shared.get('runner_user_id') == uid:
                        node = dict(mon.get('node_alerts') or {})
                        if int(shared.get('history_revision') or 0) != mon['_node_history_revision']:
                            for key in ('history', 'last_result'):
                                node.pop(key, None)
                        result = apply_monitor_results({'node_alerts': shared.get('node_alerts') or {}},
                                                       {'node_alerts': node, '_checked_kinds': ['node_alerts']})
                        shared['node_alerts'] = result['node_alerts']
                        cfg['node_monitor'] = shared
                        self.api._cfg_mgr.save(cfg)
                mon = {**mon, '_checked_kinds': [kind for kind in mon['_checked_kinds'] if kind != 'node_alerts']}
            if uid:
                store = getattr(self.api, '_queue_store', None)
                if callable(getattr(store, 'load_shared_alert_settings', None)) and mon.get('_checked_kinds'):
                    shared = store.load_shared_alert_settings(include_templates=False)
                    saved_public = apply_monitor_results(shared, mon)
                    store.save_shared_alert_settings(saved_public, save_accounts=False)
                    mon = {**mon, '_checked_kinds': []}
                prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
                current = prefs.get('ops_monitor')
                if not isinstance(current, dict):
                    current = self.api.get_config(uid).get('ops_monitor') or {}
                prefs['ops_monitor'] = apply_monitor_results(current, mon)
                saved = self.api._cfg_mgr.save_user_prefs(uid, prefs)
                if isinstance(saved, dict) and saved.get('ok') is False:
                    raise RuntimeError(saved.get('error') or '保存检测结果失败')
            else:
                cfg = self.api._cfg_mgr.load() or {}
                cfg['ops_monitor'] = apply_monitor_results(cfg.get('ops_monitor') or {}, mon)
                self.api._cfg_mgr.save(cfg)

    # ── bastion keepalive ─────────────────────────────────────────────────

    def _tick_bastion(self, force: bool = False, wait_for_results: bool = False,
                      user_id: str = '') -> Optional[dict]:
        """检查配置 → 入队需要申请/续期的机器 → 后台 worker 执行 OCI 调用。

        真正的 create 在独立线程，避免阻塞 opsmon / 调度循环。
        """
        cfg = self.api._cfg_mgr.load() or {}
        uid = str(user_id or '').strip()
        if not uid:
            results = {}
            for account_id in self._iter_user_ids():
                if not account_id:
                    continue
                results[account_id] = self._tick_bastion(
                    force=force, wait_for_results=wait_for_results, user_id=account_id,
                ) or {}
            summary = {'users': results, 'at': _now_str()}
            if wait_for_results:
                applied = sum(int(row.get('applied_count') or 0) for row in results.values() if isinstance(row, dict))
                failed = sum(int(row.get('failed_count') or 0) for row in results.values() if isinstance(row, dict))
                summary.update(applied_count=applied, failed_count=failed, ok=failed == 0)
            return summary
        prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
        legacy = (cfg.get('global') or {}).get('bastion_keepalive') or {}
        g = prefs.get('bastion_keepalive') or (
            legacy if str(legacy.get('owner_user_id') or '') == uid else {}
        )
        if not isinstance(g, dict) or not g.get('enabled'):
            self._bas_in_win[uid] = False
            out = {'skipped': True, 'reason': 'disabled', 'at': _now_str(), 'in_window': False}
            self._bas_last_run = {**(self._bas_last_run or {}), **out}
            return out

        now = now_cn_naive()
        in_win = self._bas_in_window(g, now)
        window = f'{g.get("start_time") or "00:00"}–{g.get("end_time") or "23:59"}'
        now_hm = f'{now.hour:02d}:{now.minute:02d}'
        if not in_win:
            self._bas_in_win[uid] = False
            out = {
                'skipped': True,
                'reason': 'out_of_window',
                'at': _now_str(),
                'tz': get_tz_label(),
                'window': window,
                'now_hm': now_hm,
                'in_window': False,
            }
            self._bas_last_run = {**(self._bas_last_run or {}), **out}
            return out

        window_enter = not self._bas_in_win.get(uid, False)
        self._bas_in_win[uid] = True
        try:
            interval = max(10, int(g.get('check_interval_sec') or 30))
        except (TypeError, ValueError):
            interval = 30
        key = f'_bas_plan:{uid}'
        last = self._bas_last.get(key) or 0
        # force / 刚进入时段：立即检查；否则按间隔节流
        if not force and not window_enter and (time.time() - last) < interval:
            prev = dict(self._bas_last_run or {})
            return {
                'skipped': True,
                'reason': 'throttled',
                'pending': len(self._bas_job_keys),
                'need': list(prev.get('need') or []),
                'at': _now_str(),
                'in_window': True,
                'window': window,
                'now_hm': now_hm,
            }
        self._bas_last[key] = time.time()

        machine_ids = [str(x) for x in (g.get('machine_ids') or []) if str(x).strip()]
        if not machine_ids:
            out = {'skipped': True, 'reason': 'no_machines', 'at': _now_str(), 'in_window': True}
            self._bas_last_run = {**(self._bas_last_run or {}), **out}
            return out

        try:
            renew_min = max(5, int(g.get('renew_minutes') or 30))
        except (TypeError, ValueError):
            renew_min = 30

        owner = uid
        if not any(u.get('id') == owner and u.get('enabled') is not False for u in cfg.get('users', [])):
            return {'skipped': True, 'reason': 'invalid_owner', 'at': _now_str()}

        do_force = bool(force or window_enter)
        need: list[dict] = []
        ok_skip: list[str] = []
        unresolved: list[str] = []
        details: list[dict] = []
        # One consistent per-account read instead of reloading config and sessions per machine.
        sessions = self.api.get_sessions(owner, base_cfg=cfg) or []
        by_target = {}
        for row in sessions:
            if not isinstance(row, dict):
                continue
            for target in {row.get('bastion_config_id'), f"{row.get('region')}:{row.get('role')}"}:
                if target:
                    by_target.setdefault(target, []).append(row)
        from bastion_sessions import session_choice_key
        for mid in machine_ids:
            m = self._resolve_machine(cfg, mid)
            if not m or not self.api._bastion_can_access_machine(cfg, owner, m.get('region'), m.get('role')):
                unresolved.append(mid)
                details.append({'mid': mid, 'action': 'unresolved'})
                continue
            if m.get('conn_type') == 'direct' or m.get('region_type') == 'ssh':
                details.append({'mid': mid, 'action': 'skip_direct'})
                continue
            sess = max(by_target.get(f"{m['region']}:{m['role']}", ()),
                       key=lambda row: session_choice_key(row, owner), default=None)
            left_sec = None
            if sess:
                exp = _parse_expire(sess.get('expire_time'))
                if exp:
                    left_sec = (exp - now).total_seconds()
            needs = self._bas_needs_renew(sess, renew_min, now=now)
            if not needs:
                ok_skip.append(mid)
                details.append({'mid': mid, 'action': 'ok', 'left_sec': left_sec})
                continue
            action = 'renew' if sess and not self._bas_needs_renew(sess, 0, now=now) else 'apply'
            need.append({
                'mid': mid,
                'region': m['region'],
                'role': m['role'],
                'ip': m.get('ip') or '',
                'owner': owner,
                'has_sess': bool(sess),
                'action': action,
                'left_sec': left_sec,
            })
            details.append({'mid': mid, 'action': action, 'left_sec': left_sec})

        queued = 0
        for job in need:
            if self._bas_enqueue(job, force=do_force):
                queued += 1
        summary = {
            'at': _now_str(),
            'tz': get_tz_label(),
            'window': window,
            'now_hm': now_hm,
            'in_window': True,
            'owner': owner,
            'renew_minutes': renew_min,
            'need': [j['mid'] for j in need],
            'queued': queued,
            'pending': len(self._bas_job_keys),
            'ok_skip': ok_skip,
            'unresolved': unresolved,
            'window_enter': window_enter,
            'forced': do_force,
            'details': details,
        }
        self._bas_last_run = {
            'at': summary['at'],
            'need': list(summary['need']),
            'queued': queued,
            'pending': summary['pending'],
            'owner': owner,
            'in_window': True,
            'window': window,
            'now_hm': now_hm,
            'renew_minutes': renew_min,
            'reason': 'checked',
        }
        try:
            self.api._L(
                'INFO', '堡垒机',
                f'自动续期检查 · 需处理 {len(need)} · 入队 {queued} · 待执行 {summary["pending"]}',
                f'{window} {now_hm} {get_tz_label()} · 阈值{renew_min}m · owner={owner or "-"}',
                    user_id=owner,
            )
        except Exception:
            pass
        if queued or summary['pending']:
            self._bas_ensure_worker()
            if wait_for_results:
                with self._bas_worker_lock:
                    worker = self._bas_worker
                if worker:
                    worker.join(timeout=900)
                    if worker.is_alive():
                        return dict(summary, ok=False, error='部分会话仍在后台处理', pending=len(self._bas_job_keys))
                state = self._bas_last_run or {}
                succeeded, failed = len(state.get('applied') or []), len(state.get('errors') or [])
                summary.update(applied_count=succeeded, failed_count=failed, ok=failed == 0,
                               pending=len(self._bas_job_keys))
                self.api._L('WARN' if failed else 'INFO', '堡垒机', f'自动续期完成 · 成功 {succeeded} · 失败 {failed}')
        return summary

    def _bas_resolve_owner(self, cfg: dict, g: dict) -> str:
        owner = str(g.get('owner_user_id') or '').strip()
        if not owner:
            owner = str((cfg.get('global') or {}).get('active_user_id') or '').strip()
        if not owner:
            for u in (cfg.get('users') or []):
                if isinstance(u, dict) and u.get('enabled') is not False and u.get('id'):
                    owner = str(u['id'])
                    break
        return owner

    def _bas_enqueue(self, job: dict, force: bool = False) -> bool:
        mid = str(job.get('mid') or '')
        owner = str(job.get('owner') or '')
        key = f'{owner}:{mid}'
        with self._bas_worker_lock:
            if key in self._bas_job_keys:
                return False
            fail_key = f'fail:{key}'
            last_fail = self._bas_last.get(fail_key) or 0
            # 失败冷却：force 时缩短到 15s，否则 45s
            cool_fail = 15 if force else 45
            if last_fail and (time.time() - last_fail) < cool_fail:
                return False
            ok_key = f'ok:{key}'
            last_ok = self._bas_last.get(ok_key) or 0
            # 成功后短暂防抖，避免刚续完又入队；force 时也保留 20s
            cool_ok = 20 if force else 60
            if last_ok and (time.time() - last_ok) < cool_ok:
                return False
            self._bas_job_keys.add(key)
            self._bas_jobs.append(dict(job, _key=key))
            return True

    def _bas_ensure_worker(self):
        with self._bas_worker_lock:
            t = self._bas_worker
            if t and t.is_alive():
                return
            self._bas_worker = threading.Thread(
                target=self._bas_worker_loop, name='cdp-bastion-ka', daemon=True
            )
            self._bas_worker.start()

    def _bas_verify_batch(self, job, batch, sync_sessions, attempt):
        if batch is None:
            return sync_sessions(job['region'], job['owner'], force=True,
                                 machine_targets=[{'region': job['region'], 'role': job['role']}],
                                 request_timeout=(5, 15))
        key = (job['owner'], attempt)
        with batch['lock']:
            future = batch['checks'].get(key)
            leader = future is None
            if leader:
                future = batch['checks'][key] = Future()
        if leader:
            try:
                result = sync_sessions('', job['owner'], force=True,
                                       machine_targets=batch['targets'][job['owner']], request_timeout=(5, 15))
            except Exception as exc:
                result = {'ok': False, 'error': str(exc)}
            future.set_result(result)
        result = future.result()
        if isinstance(result, dict) and 'region_results' in result:
            region = next((row for row in result['region_results'] if row.get('region') == job['region']), None)
            if not region or not region.get('ok'):
                return dict(result, ok=False, error=result.get('error') or '该大区会话核验未完成')
        return result

    def _bas_run_job(self, job, batch=None):
        applied, errors, events_by_user = [], [], {}
        key = job.get('_key') or f"{job.get('owner')}:{job.get('mid')}"
        mid = str(job.get('mid') or '')
        uid = str(job.get('owner') or '')
        action = '续期' if job.get('action') == 'renew' else '申请'
        try:
            cfg = self.api._cfg_mgr.load() or {}
            prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
            legacy = (cfg.get('global') or {}).get('bastion_keepalive') or {}
            policy = prefs.get('bastion_keepalive') or (
                legacy if str(legacy.get('owner_user_id') or '') == uid else {}
            )
            owner_user = next((u for u in cfg.get('users', []) if u.get('id') == job.get('owner') and u.get('enabled') is not False), None)
            if (self._stop.is_set() or not policy.get('enabled')
                    or not self._bas_in_window(policy, now_cn_naive())
                    or mid not in (policy.get('machine_ids') or [])
                    or str(policy.get('owner_user_id') or uid) != uid or not owner_user):
                return applied, errors, events_by_user
            # A keepalive decision must be based on OCI's current session,
            # not only the cached expiry. Refresh this machine first; if
            # the real session is healthy past the configured threshold,
            # the job is complete without creating a replacement.
            sync_sessions = getattr(self.api, 'sync_bastion_sessions', None)
            checked = {'ok': True, 'verification_skipped': True}
            if callable(sync_sessions):
                checked = None
                for verify_attempt in range(1, 3):
                    try:
                            checked = self._bas_verify_batch(job, batch, sync_sessions, verify_attempt)
                    except Exception as sync_exc:
                        checked = {'ok': False, 'error': str(sync_exc)}
                    if isinstance(checked, dict) and checked.get('ok'):
                        break
                    verify_error = str(
                        (checked or {}).get('error') if isinstance(checked, dict)
                        else 'OCI 会话实时核验未返回有效结果'
                    )
                    if verify_attempt < 2:
                        try:
                            self.api._L(
                                'WARN', '堡垒机',
                                f'后端自动{action}实时核验失败，准备重试 {job["region"]}/{job["role"]}',
                                f'第 {verify_attempt}/2 次 · {verify_error[:400]}',
                                user_id=uid,
                            )
                        except Exception:
                            pass
                        time.sleep(2)
                if not isinstance(checked, dict):
                    checked = {'ok': False, 'error': 'OCI 会话实时核验未返回有效结果'}
            try:
                renew_min = max(5, int(policy.get('renew_minutes') or 30))
            except (TypeError, ValueError):
                renew_min = 30
            machine = {'region': job['region'], 'role': job['role']}
            current = self._find_session_any(uid, machine)
            needs_renew = self._bas_needs_renew(current, renew_min)
            if not checked.get('ok') and not needs_renew:
                # A failed OCI listing does not invalidate an unexpired cached session.
                # Keep the session and report verification separately from renewal.
                try:
                    self.api._L('WARN', '堡垒机',
                                f'会话核验暂不可用，保留有效会话 {job["region"]}/{job["role"]}',
                                str(checked.get('error') or 'OCI 核验失败')[:400], user_id=uid)
                except Exception:
                    pass
            if not checked.get('ok') and needs_renew:
                # Listing sessions can time out independently of session creation.
                # When the cached expiry is already inside the renewal window,
                # create a replacement anyway; request_bastion_sync keeps the
                # old session until the new one is ACTIVE and then cleans it up.
                try:
                    self.api._L(
                        'WARN', '堡垒机',
                        f'后端自动{action}实时核验失败，按续期窗口继续申请替换会话 {job["region"]}/{job["role"]}',
                        f'本地到期 {current.get("expire_time") if current else "无有效会话"} · '
                        f'{str(checked.get("error") or "OCI 实时核验失败")[:400]}',
                        user_id=uid,
                    )
                except Exception:
                    pass
            if not needs_renew:
                applied.append(mid)
                events_by_user.setdefault(uid, {'applied': [], 'errors': []})['applied'].append(mid)
                self._bas_last[f'ok:{key}'] = time.time()
                self._bas_last.pop(f'fail:{key}', None)
                reason = ('使用本地有效会话，远端核验暂不可用' if not checked.get('ok') else
                          '远端核验确认会话仍高于续期阈值'
                          if not checked.get('verification_skipped')
                          else '适配器未提供实时核验接口，会话仍高于续期阈值')
                self.api._L('INFO', '堡垒机',
                            f'后端自动续期跳过，复用有效会话 {job["region"]}/{job["role"]}',
                            f'{reason} · 到期 {current.get("expire_time") or "未知"}',
                            user_id=uid)
                return applied, errors, events_by_user
            r = self.api.request_bastion_sync(
                job['region'], job['role'], job.get('owner') or '',
                renew=True, origin='auto',
            )
            event = events_by_user.setdefault(uid, {'applied': [], 'errors': []})
            if r.get('ok'):
                applied.append(mid)
                event['applied'].append(mid)
                self._bas_last[f'ok:{key}'] = time.time()
                self._bas_last.pop(f'fail:{key}', None)
                created_session = r.get('session') or {}
                try:
                    self.api._L(
                        'INFO', '堡垒机',
                        f'后端自动{action}成功 {job["region"]}/{job["role"]}',
                        f'{job.get("ip") or ""} · 新到期 {created_session.get("expire_time") or "未返回"}',
                        user_id=uid,
                    )
                except Exception:
                    pass
                # 每台成功立即推送，便于前端及时刷新会话（不必等整批结束）
                try:
                    self._push_js(
                        f'window.onBackendSchedulerEvent&&window.onBackendSchedulerEvent('
                        f'{json.dumps({"type": "bastion", "applied": [mid], "errors": [], "partial": True}, ensure_ascii=False)})',
                        user_id=str(job.get('owner') or ''),
                    )
                except Exception:
                    pass
            else:
                err = f'{mid}: {r.get("error") or "失败"}'
                errors.append(err)
                event['errors'].append(err)
                self._bas_last[f'fail:{key}'] = time.time()
                try:
                    self.api._L(
                        'ERROR', '堡垒机',
                        f'后端自动{action}失败 {mid}',
                        r.get('error') or '',
                        user_id=uid,
                    )
                except Exception:
                    pass
        except Exception as e:
            err = f'{mid}: {e}'
            errors.append(err)
            events_by_user.setdefault(uid, {'applied': [], 'errors': []})['errors'].append(err)
            self._bas_last[f'fail:{key}'] = time.time()
            try:
                self.api._L(
                    'ERROR', '堡垒机',
                    f'后端自动{action}失败 {job.get("region")}/{job.get("role")}',
                    str(e)[:600],
                    user_id=uid,
                )
            except Exception:
                pass
            traceback.print_exc()
        finally:
            with self._bas_worker_lock:
                self._bas_job_keys.discard(key)

        for uid, event in events_by_user.items():
            if not event['errors']:
                continue
            try:
                self._push_js(
                    f'window.onBackendSchedulerEvent&&window.onBackendSchedulerEvent('
                    f'{json.dumps({"type": "bastion", **event, "partial": True}, ensure_ascii=False)})',
                    user_id=uid,
                )
            except Exception:
                pass
        return applied, errors, events_by_user

    def _bas_worker_loop(self):
        applied, errors, events_by_user = [], [], {}
        # Limit simultaneous OCI calls and preserve per-machine deduplication.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='bastion-renew') as executor:
            while True:
                with self._bas_worker_lock:
                    if not self._bas_jobs:
                        self._bas_worker = None
                        break
                    jobs, self._bas_jobs = self._bas_jobs, []
                targets = {}
                for job in jobs:
                    targets.setdefault(job['owner'], []).append(
                        {'region': job['region'], 'role': job['role']})
                batch = {'lock': threading.Lock(), 'checks': {}, 'targets': targets}
                futures = [executor.submit(self._bas_run_job, job, batch) for job in jobs]
                for future in as_completed(futures):
                    try:
                        ok, failed, events = future.result()
                    except Exception:
                        traceback.print_exc()
                        continue
                    applied.extend(ok)
                    errors.extend(failed)
                    for uid, event in events.items():
                        merged = events_by_user.setdefault(uid, {'applied': [], 'errors': []})
                        merged['applied'].extend(event['applied'])
                        merged['errors'].extend(event['errors'])

        done_at = _now_str()
        self._bas_last_run = {
            **(self._bas_last_run or {}),
            'applied': applied,
            'errors': errors,
            'done_at': done_at,
            'pending': len(self._bas_job_keys),
        }
        for uid, event in events_by_user.items():
            if not (event['applied'] or event['errors']):
                continue
            with self._bas_worker_lock:
                self._bas_last_by_user[uid] = {**event, 'done_at': done_at}
            self._push_js(
                f'window.onBackendSchedulerEvent&&window.onBackendSchedulerEvent('
                f'{json.dumps({"type": "bastion", **event}, ensure_ascii=False)})',
                user_id=uid,
            )

    def _bas_in_window(self, g: dict, now: datetime) -> bool:
        start = _parse_hm(g.get('start_time') or '00:00')
        end = _parse_hm(g.get('end_time') or '23:59')
        cur = now.hour * 60 + now.minute
        if start == end:
            return True
        if start < end:
            return start <= cur <= end
        return cur >= start or cur <= end

    def _bas_needs_renew(self, sess: Optional[dict], renew_min: int,
                         now: Optional[datetime] = None) -> bool:
        """无会话 / 已过期 / 剩余秒数 ≤ 阈值 → 需要申请或续期。"""
        if not sess or sess.get('invalid_reason') or str(sess.get('lifecycle_state') or 'ACTIVE').upper() != 'ACTIVE':
            return True
        exp = _parse_expire(sess.get('expire_time'))
        if not exp:
            return True
        left = (exp - (now or now_cn_naive())).total_seconds()
        return left <= float(renew_min) * 60.0

    def _resolve_machine(self, cfg: dict, mid: str) -> Optional[dict]:
        mid = str(mid or '').strip()
        if not mid:
            return None
        regions = cfg.get('regions') or {}
        if ':' in mid:
            rc, role = mid.split(':', 1)
            rd = regions.get(rc) or {}
            rgn_type = str(rd.get('type') or rd.get('region_type') or 'bastion').lower()
            for m in (rd.get('machines') or []):
                if not isinstance(m, dict):
                    continue
                if str(m.get('role') or '') != role:
                    continue
                conn = 'direct' if rgn_type in ('ssh', 'direct') else 'bastion'
                return {
                    'id': mid,
                    'region': rc,
                    'role': role,
                    'ip': m.get('ip') or '',
                    'conn_type': conn,
                    'region_type': 'ssh' if conn == 'direct' else 'bastion',
                    'name': f"{rd.get('name') or rc} {role}",
                }
        for rc, rd in regions.items():
            if not isinstance(rd, dict):
                continue
            rgn_type = str(rd.get('type') or rd.get('region_type') or 'bastion').lower()
            for m in (rd.get('machines') or []):
                if not isinstance(m, dict):
                    continue
                cid = f"{rc}:{m.get('role')}"
                if cid == mid or str(m.get('id') or '') == mid:
                    conn = 'direct' if rgn_type in ('ssh', 'direct') else 'bastion'
                    return {
                        'id': cid,
                        'region': rc,
                        'role': m.get('role'),
                        'ip': m.get('ip') or '',
                        'conn_type': conn,
                        'region_type': 'ssh' if conn == 'direct' else 'bastion',
                        'name': f"{rd.get('name') or rc} {m.get('role')}",
                    }
        return None

    def _find_session_any(self, user_id: str, m: dict) -> Optional[dict]:
        """按机器的默认会话顺序选择，保留已过期记录以供状态展示。"""
        from bastion_sessions import session_choice_key
        try:
            sessions = self.api.get_sessions(user_id) or []
        except Exception:
            sessions = []
        region, role = m.get('region'), m.get('role')
        matches = (row for row in sessions if isinstance(row, dict) and
                   (row.get('bastion_config_id') == f'{region}:{role}' or
                    (row.get('region'), row.get('role')) == (region, role)))
        return max(matches, key=lambda row: session_choice_key(row, user_id), default=None)

    def _find_live_session(self, user_id: str, m: dict) -> Optional[dict]:
        """兼容旧调用：仅返回未过期会话。"""
        s = self._find_session_any(user_id, m)
        return None if self._bas_needs_renew(s, 0) else s

    def _push_js(self, code: str, user_id: str = ''):
        try:
            w = getattr(self.api, '_window', None)
            if w and hasattr(w, 'evaluate_js'):
                try:
                    w.evaluate_js(code, user_id=str(user_id or ''))
                except TypeError:
                    w.evaluate_js(code)
        except Exception:
            pass


_SCHEDULER: Optional[AppScheduler] = None
_SCHED_LOCK = threading.Lock()


def get_scheduler() -> Optional[AppScheduler]:
    return _SCHEDULER


def start_scheduler(api, interval_sec: float = 15.0) -> dict:
    global _SCHEDULER
    with _SCHED_LOCK:
        try:
            cfg = api._cfg_mgr.load() or {}
            configure_from_cfg(cfg)
        except Exception:
            pass
        if _SCHEDULER is None:
            _SCHEDULER = AppScheduler(api, interval_sec=interval_sec)
        r = _SCHEDULER.start()
        try:
            r = dict(r or {})
            info = tz_info()
            r.update({
                'timezone': info.get('timezone'),
                'timezone_label': info.get('display'),
                'gmt': info.get('gmt'),
                'now_cn': info.get('now'),
            })
        except Exception:
            pass
        return r


def stop_scheduler() -> dict:
    global _SCHEDULER
    with _SCHED_LOCK:
        if _SCHEDULER is None:
            return {'ok': True, 'running': False}
        return _SCHEDULER.stop()
