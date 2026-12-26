"""Read-only DingTalk group queries over the Stream robot subscription."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

from backend.assistant import assist, help_reply, is_help, clean_command, _label
from backend.diagnostics import log_failure


STATE_KEY = 'dingtalk_bot'
TOPIC = '/v1.0/im/bot/messages/get'
GATEWAY = 'https://api.dingtalk.com/v1.0/gateway/connections/open'


def _ids(values, label):
    if not isinstance(values, list) or len(values) > 100 or any(
            not isinstance(value, str) or not re.fullmatch(r'[^\s\x00-\x1f]{1,160}', value) for value in values):
        raise ValueError(f'{label}格式无效，最多可填写 100 项')
    return list(dict.fromkeys(values))


def _settings(body, cfg):
    enabled = body.get('enabled')
    if type(enabled) is not bool:
        raise ValueError('启用状态无效')
    credentials = {}
    for key, label in (('app_key', 'AppKey'), ('corp_id', 'Corp ID')):
        value = body.get(key, '')
        if not isinstance(value, str) or (value or enabled) and not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', value):
            raise ValueError(f'请填写有效的钉钉 {label}')
        credentials[key] = value
    regions = _ids(body.get('region_codes'), '大区编码')
    if any(code not in (cfg.get('regions') or {}) for code in regions):
        raise ValueError('授权大区包含无效编码')
    groups = _ids(body.get('conversation_ids'), '群会话 ID')
    users = {str(user.get('login') or ''): str(user.get('id') or '') for user in cfg.get('users') or []}
    members = body.get('members')
    if not isinstance(members, dict):
        raise ValueError('成员绑定格式无效')
    _ids(list(members), '钉钉成员 ID')
    if any(not isinstance(login, str) or not users.get(login) for login in members.values()):
        raise ValueError('成员绑定包含无效的系统登录名')
    return {**credentials, 'enabled': enabled, 'region_codes': regions, 'conversation_ids': groups,
            'members': {staff: users[login] for staff, login in members.items()}}


def _callback(frame):
    """Return the protocol ACK and, for robot callbacks, the business payload."""
    headers = frame.get('headers') or {}
    topic = headers.get('topic')
    kind = frame.get('type')
    if kind == 'SYSTEM' and topic == 'disconnect':
        return None, None, True
    if not headers.get('messageId') or (kind, topic) not in (('SYSTEM', 'ping'), ('CALLBACK', TOPIC)):
        return None, None, False
    data = json.loads(frame.get('data') or '{}')
    ack = {'code': 200, 'message': 'OK', 'headers': {'messageId': headers['messageId'],
                                                    'contentType': 'application/json'}}
    if kind == 'SYSTEM':
        return {**ack, 'data': json.dumps({'opaque': data.get('opaque')})}, None, False
    return {**ack, 'data': '{"response":null}'}, data, False


class DingTalkBot:
    def __init__(self, api, store, conf_dir):
        self.api = api
        self.store = store
        self.secret_file = Path(conf_dir) / 'dingtalk.secret'
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name='dingtalk-stream', daemon=True)
        self.settings = {}
        self.status = 'disabled'
        self.discovered = None
        self._stream = None
        self._recent = OrderedDict()

    def start(self):
        settings = self.store.load_runtime_state(STATE_KEY, '') or {}
        self.thread.start()
        self._apply(settings)

    def stop(self):
        if not self.thread.is_alive():
            self.loop.close()
            return

        async def shutdown():
            tasks = asyncio.all_tasks() - {asyncio.current_task()}
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        future = asyncio.run_coroutine_threadsafe(shutdown(), self.loop)
        try:
            future.result(timeout=5)
        except (TimeoutError, asyncio.TimeoutError):
            log_failure('dingtalk.shutdown_timeout', TimeoutError())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=1)
            if not self.thread.is_alive():
                self.loop.close()

    def view(self, cfg):
        settings = self.settings
        logins = {str(row.get('id')): row.get('login') for row in cfg.get('users') or []}
        return {'enabled': settings.get('enabled', False), 'app_key': settings.get('app_key', ''),
                'corp_id': settings.get('corp_id', ''), 'region_codes': settings.get('region_codes', []),
                'conversation_ids': settings.get('conversation_ids', []), 'revision': settings.get('revision', 0),
                'members': {staff: logins.get(uid) or uid for staff, uid in (settings.get('members') or {}).items()},
                'status': self.status, 'discovered': self.discovered,
                'available_regions': list(cfg.get('regions') or {})}

    def save(self, body, cfg):
        revision = self.settings.get('revision', 0)
        if type(body.get('revision')) is not int or body['revision'] != revision:
            return {'ok': False, 'error': '钉钉数据源设置已变更，请重新打开此页后再保存'}
        settings = {**_settings(body, cfg), 'revision': revision + 1}
        self.store.save_runtime_state(STATE_KEY, '', settings)
        self._apply(settings)
        return self.view(cfg)

    def _apply(self, settings):
        previous = self.settings
        self.settings = settings
        if any(settings.get(key) != previous.get(key) for key in ('app_key', 'corp_id')):
            self.discovered = None
        self.status = 'connecting' if settings.get('enabled') else 'disabled'
        self.loop.call_soon_threadsafe(self._restart, settings)

    def _restart(self, settings):
        if settings is not self.settings:
            return
        if self._stream:
            self._stream.cancel()
        if settings.get('enabled'):
            self._stream = self.loop.create_task(self._connect(settings))

    async def _connect(self, settings):
        try:
            import aiohttp
        except ImportError:
            self.status = 'dependency_missing'
            return
        try:
            secret = os.environ.get('CDP_DINGTALK_APP_SECRET') or self.secret_file.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            secret = ''
        if not secret.strip():
            self.status = 'secret_missing'
            return
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            delay = 2
            while settings is self.settings:
                try:
                    registration = {'clientId': settings['app_key'], 'clientSecret': secret.strip(),
                                    'subscriptions': [{'type': 'CALLBACK', 'topic': TOPIC}]}
                    async with session.post(GATEWAY, json=registration, allow_redirects=False) as response:
                        if response.status != 200:
                            raise RuntimeError('DingTalk gateway rejected the connection')
                        connection = await response.json()
                    endpoint = urlsplit(connection['endpoint'])
                    if (endpoint.scheme != 'wss' or not (endpoint.hostname or '').endswith('.dingtalk.com')
                            or endpoint.username or endpoint.password or endpoint.port not in (None, 443)):
                        raise ValueError('Invalid DingTalk Stream endpoint')
                    async with session.ws_connect(connection['endpoint'], params={'ticket': connection['ticket']},
                                                  heartbeat=30, max_msg_size=256 * 1024) as socket:
                        self._set_status(settings, 'connected')
                        delay = 2
                        await self._receive(session, socket, settings)
                except Exception as exc:
                    log_failure('dingtalk.connection_failed', exc)
                self._set_status(settings, 'retrying')
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    def _set_status(self, settings, status):
        if settings is self.settings:
            self.status = status

    async def _receive(self, session, socket, settings):
        tasks = set()
        try:
            async for message in socket:
                if not isinstance(message.data, str):
                    continue
                try:
                    ack, data, disconnect = _callback(json.loads(message.data))
                except (ValueError, TypeError, AttributeError):
                    continue
                if disconnect or settings is not self.settings:
                    break
                if ack:
                    await socket.send_json(ack)
                if isinstance(data, dict) and len(tasks) < 8:
                    task = asyncio.create_task(self._message(session, settings, data))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _message(self, session, settings, data):
        if settings is not self.settings or not settings.get('enabled'):
            return
        corp_id = settings['corp_id']
        if not (str(data.get('conversationType')) == '2' and data.get('isInAtList') is True
                and data.get('senderCorpId') == corp_id and data.get('chatbotCorpId') == corp_id
                and data.get('msgtype') in ('text', None)):
            return
        group, staff = data.get('conversationId'), data.get('senderStaffId')
        if not all(isinstance(item, str) and 0 < len(item) <= 160 for item in (group, staff)):
            return
        text = data.get('text')
        content = text.get('content') if isinstance(text, dict) else None
        binding = clean_command(content) == '绑定信息'
        uid = settings['members'].get(staff) if group in settings['conversation_ids'] else None
        help_requested = is_help(content)
        if not (uid or binding or help_requested):
            return
        url = data.get('sessionWebhook')
        if not isinstance(url, str):
            return
        try:
            endpoint = urlsplit(url)
        except ValueError:
            return
        if (endpoint.scheme, endpoint.netloc, endpoint.path) != ('https', 'oapi.dingtalk.com', '/robot/sendBySession'):
            return
        expiry = data.get('sessionWebhookExpiredTime')
        if type(expiry) in (int, float) and expiry <= time.time() * 1000:
            return
        msg_id = data.get('msgId')
        if not isinstance(msg_id, str) or not msg_id or len(msg_id) > 320 or msg_id in self._recent:
            return
        self._recent[msg_id] = True
        if len(self._recent) > 1024:
            self._recent.popitem(last=False)
        if binding:
            self.discovered = {'conversation_id': group, 'staff_id': staff,
                               'group_title': _label(data.get('conversationTitle')), 'sender': _label(data.get('senderNick'))}
            reply = '已收到绑定请求，请管理员在「系统设置 → 钉钉数据源」刷新状态。'
        elif help_requested:
            reply = help_reply()['text']
            if not uid:
                reply += '\n\n请管理员授权此群和你的账号。可发送「绑定信息」发起绑定。'
        else:
            try:
                reply = await asyncio.to_thread(self._query, settings, uid, content)
            except Exception as exc:
                log_failure('dingtalk.query_failed', exc)
                reply = '查询暂时不可用，请稍后重试。'
        if settings is not self.settings or not reply:
            return
        try:
            payload = {'msgtype': 'text', 'text': {'content': reply}, 'at': {'atUserIds': [staff]}}
            async with session.post(url, json=payload, allow_redirects=False) as response:
                if response.status != 200 or (await response.json(content_type=None)).get('errcode') != 0:
                    raise RuntimeError('DingTalk rejected the group reply')
        except Exception as exc:
            log_failure('dingtalk.reply_failed', exc)

    def _query(self, settings, uid, content):
        cfg = self.store.load_global_config(with_monitor_history=False)
        if not any(str(user.get('id')) == uid and user.get('enabled') is not False for user in cfg.get('users') or []):
            return None
        return assist(self.api, self.store, cfg, uid, content, region_codes=settings['region_codes'])['text']
