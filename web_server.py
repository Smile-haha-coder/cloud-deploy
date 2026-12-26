#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CloudDeploy Pro — Web 模式（完整后端：复用 main.AppAPI）。

提供:
  - 静态页面
  - POST /api/rpc  → 调用 AppAPI 全部方法（终端/堡垒机/MinIO/部署…）
  - POST /api/stage_upload → multipart 流式暂存浏览器文件（避免 Base64 OOM）
  - GET  /api/events → SSE，推送结构化事件（SSH 输出等）

依赖: Python 3.10+ + requirements-web.txt
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import copy
import hmac
import gzip
from functools import lru_cache
import inspect
import json
import logging
import mimetypes
import os
import queue
import re
import secrets
import select
import socket
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse, parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, 'frontend')
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend.diagnostics import LOG, REQUEST, RequestStats, configure_logging, elapsed_ms, log_failure
from backend.business_logs import BusinessLogCancelled
from account_password import verify_password
from app_time import now_app

APP_VERSION = os.environ.get('CDP_APP_VERSION', 'unknown')


class _BusinessLogResponse:
    """Write NDJSON only after the authenticated query has started."""

    def __init__(self, handler):
        self.handler = handler
        self.started = False

    def write(self, event):
        handler = self.handler
        previous_timeout = handler.connection.gettimeout()
        try:
            handler.connection.settimeout(10)
            if not self.started:
                handler.send_response(200)
                handler.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
                handler.send_header('Cache-Control', 'no-store')
                handler.send_header('X-Accel-Buffering', 'no')
                handler.send_header('Connection', 'close')
                handler.end_headers()
                handler.close_connection = True
                self.started = True
            handler.wfile.write((json.dumps(event, ensure_ascii=False, default=_json_default) + '\n').encode('utf-8'))
            handler.wfile.flush()
        except OSError as exc:
            raise BusinessLogCancelled('查询已停止') from exc
        finally:
            try:
                handler.connection.settimeout(previous_timeout)
            except OSError:
                pass

CLIENT_EVENTS = frozenset({
    'onBackendSchedulerEvent', 'onOpsInboxChanged', 'onBastionProgress', 'onBastionResult', 'onDeployEvent',
    'onDownloadDone', 'onDownloadProgress', 'onSSHDisconnect', 'onSSHOutput', 'onSSHOutputBatch',
    'onSwarmJobEvt', 'onUploadDone', 'onUploadFileDone', 'onUploadProgress',
})
_EVENT_PATTERN = re.compile(r'(?:\(function\(\)\{try\{)?(?:window\.(on\w+)&&)?'
                            r'window\.(on\w+)\((.*?)\)(?:\}catch\(e\)\{\}\}\)\(\))?;?', re.S)

# ── Event bus (SSH / bastion / upload progress → browser) ───────────────────
class EventBus:
    def __init__(self):
        self._subs: dict = {}
        self._lock = threading.Lock()

    def subscribe(self, user_id: str, is_admin: bool = False) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=800)
        with self._lock:
            self._subs[q] = {'user_id': str(user_id or ''), 'is_admin': bool(is_admin)}
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            self._subs.pop(q, None)

    def push_js(self, code: str, user_id: str = ''):
        match = _EVENT_PATTERN.fullmatch(str(code or '').strip())
        if not match:
            return
        guard, event, arguments = match.groups()
        if event not in CLIENT_EVENTS or guard not in (None, event):
            return
        try:
            args = json.loads('[' + arguments + ']')
        except ValueError:
            return
        payload = json.dumps({'event': event, 'args': args}, ensure_ascii=False)
        uid = str(user_id or '').strip()
        with self._lock:
            subs = [q for q, meta in self._subs.items()
                    if (meta.get('user_id') == uid if uid else meta.get('is_admin'))]
        dead = []
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                except Exception:
                    pass
                try:
                    q.put_nowait(payload)
                except Exception:
                    dead.append(q)
        if dead:
            with self._lock:
                for q in dead:
                    self._subs.pop(q, None)


EVENT_BUS = EventBus()

_WEB_LOKI_METHODS = {
    'test_loki_log_source', 'get_loki_log_labels', 'get_loki_log_label_values',
    'get_loki_log_label_values_batch', 'query_loki_logs',
}
_WEB_BUSINESS_LOG_METHODS = {'get_business_log_services', 'query_business_logs',
                             'get_business_file_catalog', 'query_business_file_logs',
                             'get_terminal_business_log_services', 'query_terminal_business_logs'}
_WEB_SCOPED_CONFIG_METHODS = _WEB_LOKI_METHODS | _WEB_BUSINESS_LOG_METHODS | {
    'database_cron_ops',
    'machine_dependency_ops',
    'get_dashboard_node_alerts',
    'get_unverified_bastion_sessions', 'dismiss_nonimportable_bastion_candidates',
    'request_bastion', 'create_bastion', 'get_bastion_request_result', 'delete_bastion_session',
}
_WEB_INBOX_METHODS = {'get_ops_inbox', 'update_ops_inbox'}

# Web 登录的权威会话由后端持有；浏览器只保存不可预测的 bearer token。
_WEB_AUTH_LOCK = threading.RLock()
_WEB_SESSIONS: dict = {}
_WEB_LOGIN_FAILURES: dict = {}
_WEB_SESSION_TTL = 30 * 24 * 60 * 60
_API_CALL_LOCK = threading.RLock()


def _external_request_sanitized(value, key=''):
    if isinstance(value, dict):
        out = {}
        for name, item in value.items():
            field = str(name or '')
            if re.search(r'authorization|api[_-]?key|password|passwd|secret|token|private[_-]?key|access[_-]?key|ssh[_-]?key|cookie|session|sudo', field, re.I):
                out[field] = '[已脱敏]'
            else:
                out[field] = _external_request_sanitized(item, field)
        return out
    if isinstance(value, (list, tuple)):
        return [_external_request_sanitized(item, key) for item in value[:200]]
    if isinstance(value, str) and re.search(r'(?:url|address|file)', key, re.I):
        try:
            from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
            parts = urlsplit(value)
            query = [(name, '[已脱敏]' if re.search(r'token|secret|key|signature|credential|password|auth', name, re.I)
                      else item) for name, item in parse_qsl(parts.query, keep_blank_values=True)]
            netloc = '[已脱敏]@' + parts.netloc.rsplit('@', 1)[-1] if '@' in parts.netloc else parts.netloc
            return urlunsplit((parts.scheme, netloc, parts.path, urlencode(query), parts.fragment))
        except Exception:
            return value[:1000]
    if isinstance(value, str):
        return value[:4000]
    return value


def _external_result(value):
    from backend.external_api import _bounded
    return _bounded(value if isinstance(value, dict) else {'result': str(value)})


def _external_api_envelope(http_status, data, request_id):
    data = data if isinstance(data, dict) else {'result': data}
    message = '响应成功' if int(http_status) < 400 else str(data.get('error') or '请求失败')[:500]
    return {'code': 0 if int(http_status) < 400 else int(http_status),
            'data': data, 'msg': message, 'reqId': str(request_id or '')}


@contextmanager
def _web_api_lock():
    started = time.perf_counter()
    with _API_CALL_LOCK:
        request = REQUEST.get()
        if request:
            request.lock_ms += elapsed_ms(started)
        acquired = time.perf_counter()
        try:
            yield
        finally:
            if request:
                request.lock_hold_ms += elapsed_ms(acquired)


class WebWindow:
    """向浏览器转发终端、部署和传输事件。"""

    def evaluate_js(self, code: str, user_id: str = ''):
        EVENT_BUS.push_js(str(code or ''), user_id=user_id)


class _RollingScheduler:
    """Keep the shared lock for the process lifetime after acquiring it."""

    def __init__(self, api, lock_path):
        self.api = api
        self.lock_path = lock_path
        self._owner = threading.Event()
        self._cancel_callbacks = False
        self._callbacks_lock = threading.Lock()
        self._lock_file = None
        self._start = api.start_background_scheduler
        # RPCs can also request a scheduler start while this instance is waiting.
        api.start_background_scheduler = self._start_if_owner

    def _start_if_owner(self, *args, **kwargs):
        if not self._owner.is_set():
            return {'ok': False, 'running': False, 'reason': 'rolling_standby'}
        return self._start(*args, **kwargs)

    def start(self):
        import fcntl  # Linux containers only; normal Windows startup does not use it.

        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)
        lock_file = open(self.lock_path, 'a', encoding='ascii')
        self._lock_file = lock_file

        def acquire():
            try:
                while True:
                    try:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        time.sleep(1)
                self._owner.set()
                result = self._start_if_owner()
                print(f'[web] rolling scheduler acquired: {result}', flush=True)
            except Exception as exc:
                # Keep an acquired lock until process exit, even if startup fails.
                log_failure('web.rolling_scheduler_error', exc)

        threading.Thread(target=acquire, name='rolling-scheduler-lock', daemon=True).start()

    def when_owner(self, callback):
        """Start other singleton services only after this process owns the lock."""
        def run():
            while not self._owner.wait(1):
                with self._callbacks_lock:
                    if self._cancel_callbacks:
                        return
            with self._callbacks_lock:
                if not self._cancel_callbacks:
                    callback()

        threading.Thread(target=run, name='rolling-owner-callback', daemon=True).start()

    def cancel_callbacks(self):
        # Wait for an in-progress startup before the caller stops the service.
        with self._callbacks_lock:
            self._cancel_callbacks = True

# ── Load AppAPI ─────────────────────────────────────────────────────────────
def _load_api(site_url='', site_cache_path=''):
    from database.connection_config import configure_mysql_environment
    configure_mysql_environment(BASE_DIR)
    if os.environ.get('CDP_STORAGE', 'mysql').strip().lower() != 'mysql':
        raise RuntimeError('Web 服务仅支持 MySQL')
    os.environ['CDP_STORAGE'] = 'mysql'

    try:
        from main import AppAPI, init_app_runtime, CONFIG_PATH, HAS_PARAMIKO, HAS_MINIO, HAS_OCI
    except Exception as e:
        missing = getattr(e, 'name', '') if isinstance(e, ModuleNotFoundError) else ''
        local_mods = {
            'bastion_workflow', 'ops_collectors', 'bastion_sessions',
            'app_scheduler', 'app_time', 'task_runtime', 'storage', 'main',
        }
        if missing in local_mods:
            print(f'[web] 无法加载 main.AppAPI：缺少本地模块 {missing}.py', flush=True)
            print('      请用最新 pack_web.py 重新打包后再部署', flush=True)
        else:
            print('[web] 无法加载 main.AppAPI，请先安装依赖:', flush=True)
            print('      pip install -r requirements-web.txt', flush=True)
        print(f'      详情: {e}', flush=True)
        sys.exit(1)

    from main import app_storage
    store = app_storage()
    if os.environ.get('CDP_STORAGE', '').strip().lower() == 'mysql' and not callable(getattr(store, 'validate_ready', None)):
        raise RuntimeError('MySQL 存储后端不可用，拒绝回退到本地文件')
    if callable(getattr(store, 'validate_ready', None)):
        from database.bootstrap_mysql import bootstrap_mysql
        bootstrap_mysql(store, BASE_DIR)
        store.validate_ready()
    api = AppAPI()
    api._alert_site_url = site_url
    api._alert_site_cache_path = site_cache_path
    api.adopt_legacy_ssh_credentials()
    api._queue_store = store if callable(getattr(store, 'save_machine_sample', None)) else None
    cfg = init_app_runtime(api._log_mgr)
    api._cfg = cfg or api.get_config()
    win = WebWindow()
    api.set_window(win)
    if os.environ.get('CDP_ROLLING') == '1':
        rolling = _RollingScheduler(api, os.path.join(BASE_DIR, 'bin', 'cache', 'rolling-scheduler.lock'))
        rolling.start()
        api._rolling_scheduler = rolling
    else:
        try:
            r = api.start_background_scheduler()
            print(f'[web] scheduler: {r}', flush=True)
        except Exception as e:
            print(f'[web] scheduler start failed: {e}', flush=True)
    try:
        from app_time import configure_from_cfg, get_tz_label, get_tz_name, fmt_cn
        configure_from_cfg(api._cfg if isinstance(getattr(api, '_cfg', None), dict) else None)
        print(f'[web] timezone: {get_tz_name()} {get_tz_label()} now={fmt_cn()}', flush=True)
    except Exception:
        pass
    print(f'[web] backend ready  version={APP_VERSION} paramiko={HAS_PARAMIKO} minio={HAS_MINIO} oci={HAS_OCI}', flush=True)
    print(f'[web] storage: {store.backend_name() if store else "unavailable"}', flush=True)
    return api, api._cfg_mgr.path()


API, CONFIG_PATH = None, os.path.join(BASE_DIR, 'bin', 'conf', 'config.json')

# These RPCs can mutate or export shared administrator configuration. Hiding
# their controls in the browser is not an authorization boundary.
_WEB_ADMIN_ONLY_METHODS = {
    'save_terminal_audit_policy',
    'import_config', 'reset_config', 'backup_config_now',
    'list_config_backups', 'delete_config_backup', 'restore_config_backup',
    'export_config', 'get_config_path',
    'save_user_oci_profile',
    'pick_and_import_key', 'import_key_file', 'import_key_content', 'open_keys_dir',
    'pick_and_import_ssl_cert', 'import_ssl_cert_file', 'import_ssl_cert_content',
    'get_ssl_certs_dir',
}

# Write RPCs are checked again server-side so hiding a button is never the
# authorization boundary. Unlisted read/personal-preference RPCs keep their
# existing scope checks.
_WEB_RPC_ACTIONS = {
    'get_terminal_audit': ('logs', 'read'),
    'save_terminal_audit_policy': ('logs', 'update'),
    'test_loki_log_source': ('logs', 'loki'),
    'get_loki_log_labels': ('logs', 'loki'),
    'get_loki_log_label_values': ('logs', 'loki'),
    'get_loki_log_label_values_batch': ('logs', 'loki'),
    'query_loki_logs': ('logs', 'loki'),
    'get_business_log_services': ('logs', 'business'),
    'query_business_logs': ('logs', 'business'),
    'get_business_file_catalog': ('logs', 'business'),
    'query_business_file_logs': ('logs', 'business'),
    'get_terminal_business_log_services': ('monitor', 'read'),
    'query_terminal_business_logs': ('monitor', 'read'),
    'request_bastion': ('bastion', 'create'),
    'create_bastion': ('bastion', 'create'),
    'get_bastion_request_result': ('bastion', 'create'),
    'save_bastion_keepalive': ('bastion', 'update'),
    'sync_bastion_sessions': ('bastion', 'update'),
    'confirm_bastion_session': ('bastion', 'update'),
    'save_sessions': ('bastion', 'update'),
    'delete_bastion_session': ('bastion', 'delete'),
    'cleanup_expired_bastion_sessions': ('bastion', 'delete'),
    'delete_bastion_requests': ('bastion', 'delete'),
    'dismiss_nonimportable_bastion_candidates': ('bastion', 'delete'),
    'clear_unverified_bastion_sessions': ('bastion', 'delete'),
    'minio_upload': ('upload', 'create'),
    'cancel_upload': ('upload', 'update'),
    'pause_upload': ('upload', 'update'),
    'resume_upload': ('upload', 'update'),
    'analyze_deployment': ('deploy', 'read'),
    'deploy': ('deploy', 'create'),
    # Creators can stop their own in-flight deployments; API-created tasks are
    # launched with deploy:create permission and remain owner-scoped by cancel_deploy.
    'cancel_deploy': ('deploy', 'create'),
    'delete_deploy_history': ('deploy', 'delete'),
    'delete_external_deployment_queue': ('deploy', 'delete'),
    'save_milestone_change': ('milestones', 'update'),
    'list_ops_alert_records': ('monitoralerts', 'read'),
    'get_ops_alert_record': ('monitoralerts', 'read'),
    'get_dashboard_node_alerts': ('monitoralerts', 'read'),
    'append_ops_alert_record': ('monitoralerts', 'create'),
    'update_ops_alert_record': ('monitoralerts', 'update'),
    'get_ops_alert_controls': ('monitoralerts', 'read'),
    'save_ops_alert_controls': ('monitoralerts', 'update'),
    'delete_ops_alert_record': ('monitoralerts', 'delete'),
    'save_milestone_release': ('milestones', 'update'),
    'download_milestone_mysql_archive': ('milestones', 'read'),
    'save_milestone_check': ('milestones', 'update'),
    'save_milestone_settings': ('milestones', 'update'),
    'save_milestone_settings_batch': ('milestones', 'update'),
    'list_milestone_settings': ('milestones', 'read'),
    'get_milestone_notification_history': ('milestones', 'read'),
    'delete_milestone_settings': ('milestones', 'delete'),
    'notify_milestone_people': ('milestones', 'update'),
    'mark_milestone_check_opened': ('milestones', 'read'),
    'update_milestone_notification': ('milestones', 'update'),
    'delete_milestone_notification': ('milestones', 'delete'),
    'delete_milestone_change': ('milestones', 'delete'),
    'ssh_send': ('monitor', 'update'),
    'save_terminal_xfer_prefs': ('monitor', 'read'),
    'ssh_docker_copy_images': ('dkops', 'create'),
    'ssh_fs_mkdir': ('monitor', 'create'),
    'ssh_fs_upload': ('monitor', 'create'),
    'ssh_fs_xfer_upload': ('monitor', 'create'),
    'ssh_fs_root': ('monitor', 'update'),
    'ssh_fs_extract': ('monitor', 'update'),
    'ssh_fs_write': ('monitor', 'update'),
    'ssh_fs_rename': ('monitor', 'update'),
    'ssh_fs_paste': ('monitor', 'update'),
    'ssh_fs_properties': ('monitor', 'read'),
    'ssh_fs_delete': ('monitor', 'delete'),
    'ssh_swarm_join': ('swarm', 'create'),
    'ssh_swarm_service_op': ('swarm', 'update'),
    'ssh_swarm_node_op': ('swarm', 'update'),
    'ssh_swarm_job_start': ('swarm', 'create'),
    'ssh_swarm_job_cancel': ('swarm', 'update'),
    'ssh_release_swarm': ('swarm', 'update'),
    'ssl_cert_replace': ('opsmon', 'update'),
    'fetch_oracle_balance': ('opsmon', 'read'),
    'check_ssl_expiry': ('opsmon', 'read'),
    'ssl_cert_detect_emqx': ('opsmon', 'update'),
    'ssl_cert_issue': ('opsmon', 'create'),
    'ssl_cert_upload_manual': ('opsmon', 'create'),
    'ssl_cert_delete_local_dir': ('opsmon', 'delete'),
    'ssl_cert_rename_file': ('opsmon', 'update'),
    'clear_logs': ('logs', 'delete'),
    'clear_terminal_logs': ('logs', 'delete'),
    'delete_local_log': ('logs', 'delete'),
}

# These methods are deliberately self-scoped even for administrators. The web
# session is the identity boundary; a JSON-RPC argument cannot select another
# account for a self-service action.
_WEB_SELF_ONLY_METHODS = _WEB_LOKI_METHODS | _WEB_BUSINESS_LOG_METHODS | _WEB_INBOX_METHODS | {
    'get_terminal_audit', 'save_terminal_audit_policy',
    'database_cron_ops',
    'machine_dependency_ops',
    'get_dashboard_node_alerts',
    'get_machine_pool_snapshots', 'get_machine_pool_settings', 'get_machine_pool_logs', 'save_machine_pool_settings',
    'get_my_oci_profile', 'save_my_oci_profile',
    'save_user_oci_profile',  # Bind the acting admin; target_user_id selects the managed account.
    'save_ssh_machine_credential', 'save_ssh_host_credential', 'change_user_password',
    'import_my_oci_key_content', 'pick_and_import_my_oci_key',
    'save_terminal_xfer_prefs', 'get_user_prefs', 'save_user_prefs',
    'get_config', 'save_config', 'check_ssl_expiry', 'fetch_oracle_balance',
    'analyze_deployment', 'get_deploy_history', 'get_external_deployment_queue', 'read_deploy_log', 'open_deploy_log_file', 'delete_deploy_history',
    'delete_external_deployment_queue',
    'save_node_monitor', 'get_node_service_baselines',
    'save_shared_alert_settings',
    'get_ops_alert_controls', 'save_ops_alert_controls', 'update_ops_alert_record',
    'get_sessions', 'save_sessions',
    'request_bastion', 'create_bastion', 'get_bastion_request_result', 'save_bastion_keepalive',
    'ssh_connect', 'ssh_connect_direct', 'ssh_list_dir_direct', 'ssh_fetch_file_direct',
    'ssl_cert_mother_exec', 'ssl_cert_ensure_container', 'ssl_cert_init_account',
    'ssl_cert_issue', 'ssl_cert_replace', 'ssl_cert_detect_emqx', 'ssl_cert_check_local_dir',
    'ssl_cert_delete_local_dir', 'ssl_cert_list_dir', 'ssl_cert_read_file',
    'ssl_cert_rename_file', 'ssl_cert_list_local', 'ssl_cert_check_replace_expiry',
    'ssl_cert_upload_manual',
}


def _json_default(o):
    if isinstance(o, (set,)):
        return list(o)
    return str(o)


def _web_user(cfg: dict, user_id: str) -> dict:
    uid = str(user_id or '').strip()
    return next((u for u in (cfg.get('users') or [])
                 if isinstance(u, dict) and str(u.get('id') or '') == uid), {})


def _web_is_admin(cfg: dict, user_id: str) -> bool:
    user = _web_user(cfg, user_id)
    if not user or user.get('enabled') is False:
        return False
    role_id = str(user.get('role_id') or '')
    if role_id == 'admin':
        return True
    role = next((r for r in (cfg.get('roles') or [])
                 if isinstance(r, dict) and str(r.get('id') or '') == role_id), {})
    perms = role.get('perms') or []
    return '*' in perms or 'admin' in perms


def _web_has_menu(cfg: dict, user_id: str, menu_id: str) -> bool:
    user = _web_user(cfg or {}, user_id)
    if not user or user.get('enabled') is False:
        return False
    role_id = str(user.get('role_id') or '')
    role = next((r for r in (cfg.get('roles') or [])
                 if isinstance(r, dict) and str(r.get('id') or '') == role_id), {})
    perms = role.get('perms') or []
    return '*' in perms or 'admin' in perms or str(menu_id or '') in perms


def _web_has_action(cfg: dict, user_id: str, menu_id: str, action: str) -> bool:
    if _web_is_admin(cfg or {}, user_id):
        return True
    if not _web_has_menu(cfg or {}, user_id, menu_id):
        return False
    if action == 'read':
        return True
    user = _web_user(cfg or {}, user_id)
    role_id = str(user.get('role_id') or '')
    role = next((r for r in (cfg.get('roles') or [])
                 if isinstance(r, dict) and str(r.get('id') or '') == role_id), {})
    actions = role.get('actions')
    configured = actions.get(str(menu_id)) if isinstance(actions, dict) else None
    if menu_id == 'logs' and action in ('loki', 'business'):
        return (not isinstance(configured, list) or 'log_sources_configured' not in configured
                or action in configured)
    # Old role documents did not store per-action permissions: preserve their
    # historical full access until an administrator saves explicit settings.
    if not isinstance(configured, list):
        return role_id != 'readonly' and action in ('create', 'update', 'delete')
    return str(action) in {str(value) for value in configured}


def _web_rpc_action_policy(method: str, args=None):
    """Resolve context-sensitive RPC actions without misclassifying deploy terminals."""
    args = args if isinstance(args, (list, tuple)) else []
    if method == 'monitor_script_ops':
        action = str(args[2] if len(args) > 2 else 'list')
        return 'scripts', {'list': 'read', 'read': 'read', 'delete': 'delete', 'push': 'create'}.get(action, 'update')
    if method == 'ssh_swarm_service_op' and len(args) > 1 and args[1] in ('rm', 'remove', 'delete'):
        return 'swarm', 'delete'
    if method == 'ssh_swarm_network':
        action = str(args[1] if len(args) > 1 else '')
        return 'swarm', {'ls': 'read', 'list': 'read', 'inspect': 'read', 'create': 'create',
                         'rm': 'delete', 'remove': 'delete'}.get(action, 'update')
    if method == 'ssh_stack_file':
        origin = 'swarm' if len(args) > 5 and args[5] == 'swarm' else 'dkops'
        action = args[1] if len(args) > 1 else ''
        return origin, 'read' if action == 'read' else 'delete' if action == 'stop' else 'update'
    if method == 'ssh_send' and args and str(args[0] or '').startswith('dep__'):
        return 'deploy', 'update'
    # Root file transfers are privileged reads/writes even though ordinary
    # downloads are read-only and uploads use the create permission.
    if method == 'ssh_fs_xfer_download' and len(args) > 5 and bool(args[5]):
        return 'monitor', 'update'
    if method == 'ssh_fs_xfer_upload' and len(args) > 7 and bool(args[7]):
        return 'monitor', 'update'
    if method == 'ssh_fs_xfer_upload' and len(args) > 5:
        meta = args[5] if isinstance(args[5], dict) else {}
        # MinIO relay writes the downloaded object into the SSH destination
        # through sudo, so it needs the same permission as a Root upload.
        if str(meta.get('mode') or '').strip().lower() == 'minio':
            return 'monitor', 'update'
    if method == 'ssh_fs_extract' and len(args) > 2 and bool(args[2]):
        return 'monitor', 'update'
    if method == 'ssh_fs_properties' and len(args) > 2 and args[2] is True:
        return 'monitor', 'update'
    return _WEB_RPC_ACTIONS.get(method)


# User initiated RPC mutations are audited at the dispatch boundary so both
# successful and failed requests receive the same required fields. Methods
# that persist transient UI history are intentionally excluded.
_WEB_AUDIT_EXTRA = {
    'save_config': ('配置', '保存配置'),
    'change_user_password': ('用户管理', '修改用户密码'),
    'save_my_oci_profile': ('配置', '保存个人 OCI 配置'),
    'save_user_oci_profile': ('用户管理', '保存用户 OCI 身份'),
    'import_my_oci_key_content': ('配置', '导入个人 OCI 密钥'),
    'pick_and_import_my_oci_key': ('配置', '导入个人 OCI 密钥'),
    'save_bastion_keepalive': ('堡垒机', '保存会话保活设置'),
    'save_terminal_xfer_prefs': ('终端', '保存终端传输设置'),
    'save_nodeboard_prefs': ('节点看板', '保存看板设置'),
    'save_user_prefs': ('配置', '保存个人偏好'),
    'import_config': ('配置', '导入配置'),
    'export_config': ('配置', '导出配置'),
    'reset_config': ('配置', '重置配置'),
    'backup_config_now': ('配置', '创建配置备份'),
    'delete_config_backup': ('配置', '删除配置备份'),
    'restore_config_backup': ('配置', '恢复配置备份'),
    'save_milestone_change': ('版本里程碑', '保存版本历史'),
    'save_milestone_release': ('版本里程碑', '保存发布成果'),
    'save_milestone_check': ('版本里程碑', '记录测试或验收'),
    'save_milestone_settings': ('版本里程碑', '保存测试验收设置'),
    'delete_milestone_settings': ('版本里程碑', '删除测试验收设置'),
    'notify_milestone_people': ('版本里程碑', '通知测试或验收人员'),
    'delete_milestone_change': ('版本里程碑', '删除版本历史'),
    'pull_milestone_snapshot': ('版本里程碑', '拉取版本快照'),
    'save_sessions': ('堡垒机', '更新会话列表'),
    'delete_bastion_session': ('堡垒机', '删除堡垒机会话'),
    'delete_bastion_requests': ('堡垒机', '删除会话申请'),
    'dismiss_nonimportable_bastion_candidates': ('堡垒机', '忽略不可导入会话'),
    'clear_unverified_bastion_sessions': ('堡垒机', '清理未验证会话'),
    'confirm_bastion_session': ('堡垒机', '确认堡垒机会话'),
    'request_bastion': ('堡垒机', '申请或更新堡垒机会话'),
    'create_bastion': ('堡垒机', '创建堡垒机会话'),
    'sync_bastion_sessions': ('堡垒机', '同步堡垒机会话'),
    'delete_deploy_history': ('部署', '删除部署历史'),
    'delete_external_deployment_queue': ('部署', '清理 API 发布队列'),
    'cancel_deploy': ('部署', '取消部署'),
    'deploy': ('部署', '执行部署'),
    'minio_upload': ('MinIO', '上传对象'),
    'minio_delete': ('MinIO', '删除对象'),
    'minio_delete_prefix': ('MinIO', '删除对象前缀'),
    'minio_mkdir': ('MinIO', '创建对象目录'),
    'minio_download': ('MinIO', '下载对象'),
    'minio_download_prefix': ('MinIO', '下载对象目录'),
    'minio_presign': ('MinIO', '生成对象下载链接'),
    'cancel_upload': ('上传', '取消上传'),
    'pause_upload': ('上传', '暂停上传'),
    'resume_upload': ('上传', '继续上传'),
    'cancel_download': ('下载', '取消下载'),
    'pause_download': ('下载', '暂停下载'),
    'resume_download': ('下载', '继续下载'),
    'ssh_fs_mkdir': ('终端文件', '创建远程目录'),
    'ssh_fs_upload': ('终端文件', '上传远程文件'),
    'ssh_fs_xfer_upload': ('终端文件', '上传远程文件'),
    'ssh_fs_xfer_download': ('终端文件', '下载远程文件'),
    'ssh_fs_extract': ('终端文件', '解压远程压缩包'),
    'ssh_fs_root': ('终端文件', '切换文件操作权限'),
    'ssh_fs_write': ('终端文件', '写入远程文件'),
    'ssh_write_text': ('终端文件', '写入远程文本'),
    'ssh_fs_rename': ('终端文件', '重命名远程文件'),
    'ssh_fs_paste': ('终端文件', '粘贴远程文件'),
    'ssh_fs_delete': ('终端文件', '删除远程文件'),
    'ssh_put_file': ('终端文件', '上传远程文件'),
    'ssh_connect': ('终端', '建立 SSH 连接'),
    'ssh_connect_direct': ('终端', '建立直连 SSH'),
    'ssh_disconnect': ('终端', '断开 SSH 连接'),
    'ssh_fs_xfer_delete': ('终端文件', '删除传输记录'),
    'ssh_fs_xfer_clear': ('终端文件', '清理传输记录'),
    'ssh_fs_xfer_cancel': ('终端文件', '取消文件传输'),
    'ssh_swarm_join': ('容器集群', '加入集群节点'),
    'ssh_swarm_service_op': ('容器集群', '执行服务操作'),
    'ssh_swarm_node_op': ('容器集群', '执行节点操作'),
    'ssh_swarm_job_start': ('容器集群', '启动集群任务'),
    'ssh_swarm_job_cancel': ('容器集群', '取消集群任务'),
    'ssh_release_swarm': ('容器集群', '发布集群版本'),
    'ssh_stack_file': ('容器集群', '操作 Stack 文件'),
    'ssh_docker_copy_images': ('容器集群', '复制镜像'),
    'respond_swarm_confirm': ('容器集群', '响应部署确认'),
    'respond_bastion_wait': ('应用部署', '继续等待中的发布'),
    'clear_logs': ('日志', '清理操作日志'),
    'clear_terminal_logs': ('日志', '清理终端日志'),
    'delete_local_log': ('日志', '删除日志文件'),
    'send_ops_notify': ('运维通知', '发送运维通知'),
    'save_shared_alert_settings': ('运维通知', '更新公共告警配置'),
    'clear_ops_notify_logs': ('运维通知', '清理通知记录'),
    'ssl_cert_issue': ('SSL 证书', '签发证书'),
    'ssl_cert_replace': ('SSL 证书', '部署证书'),
    'ssl_cert_upload_manual': ('SSL 证书', '上传证书'),
    'ssl_cert_delete_local_dir': ('SSL 证书', '删除证书目录'),
    'ssl_cert_rename_file': ('SSL 证书', '重命名证书文件'),
    'import_ssl_cert_content': ('SSL 证书', '导入证书文件'),
    'import_ssl_cert_file': ('SSL 证书', '导入证书文件'),
    'import_key_content': ('配置', '导入 SSH 密钥'),
    'import_key_file': ('配置', '导入 SSH 密钥'),
}

_WEB_AUDIT_SAFE_ARGS = {
    'region_code', 'region', 'machine_role', 'svc', 'version', 'deploy_id',
    'session_id', 'session_ocid', 'bucket', 'remote_dir', 'remote_path',
    'src', 'dst', 'action', 'name', 'ids', 'deploy_ids', 'kind', 'rel',
    'done_only', 'upload_id', 'download_id', 'issue_id', 'job_id', 'path',
    'new_name', 'target_user_id', 'object_key', 'prefix', 'conn_id',
    'host', 'port', 'file_name', 'filename', 'phase', 'machine_roles', 'svc_versions', 'ver',
}


def _web_audit_descriptor(method: str, args, fn):
    if method == 'machine_dependency_ops':
        return ('机器配置', '清理关联配置') if args and args[0] == 'cleanup' else None
    if method == 'database_cron_ops':
        action = args[0] if args and isinstance(args[0], str) else ''
        label = {'save': '保存草稿', 'apply': '下发任务', 'pause': '停用任务', 'delete': '删除任务', 'forget': '移除已失联任务记录', 'manual_cleanup': '查看手动清理命令'}.get(action)
        return ('数据库脚本', label) if label else None
    desc = _WEB_AUDIT_EXTRA.get(method)
    if desc:
        return desc
    policy = _web_rpc_action_policy(method, args)
    if not policy or method == 'ssh_send':
        return None
    module = {
        'bastion': '堡垒机', 'upload': '上传', 'deploy': '部署',
        'monitor': '终端', 'swarm': '容器集群', 'logs': '日志',
        'dkops': '容器集群',
    }.get(policy[0], str(policy[0]))
    verb = {'create': '新增', 'update': '更新', 'delete': '删除'}.get(policy[1], '操作')
    return module, f'{verb}{method}'


def _web_audit_detail(method: str, args, fn, error: str = '') -> str:
    items = [f'RPC={method}']
    try:
        bound = inspect.signature(fn).bind_partial(*args)
        for key, value in bound.arguments.items():
            if key not in _WEB_AUDIT_SAFE_ARGS or value in (None, '', [], {}):
                continue
            if isinstance(value, (list, tuple, set)):
                value = ','.join(str(part) for part in list(value)[:10])
            elif isinstance(value, dict):
                value = ','.join(str(part) for part in list(value.keys())[:10])
            text = str(value).replace('\r', ' ').replace('\n', ' ')[:180]
            items.append(f'{key}={text}')
    except (TypeError, ValueError):
        pass
    if error:
        items.append('错误=' + str(error).replace('\r', ' ').replace('\n', ' ')[:500])
    return ' · '.join(items)


def _web_audit_result(method: str, value) -> str:
    if method == 'delete_deploy_history' and isinstance(value, dict) and value.get('removed') and value.get('failed'):
        return '部分失败'
    if isinstance(value, dict) and (value.get('ok') is False or value.get('success') is False):
        return '失败'
    if isinstance(value, dict) and value.get('cancelled'):
        return '已停止'
    if isinstance(value, dict) and any(value.get(key) for key in ('failed', 'errors')):
        return '部分失败'
    if method in {'deploy', 'minio_upload', 'ssh_fs_xfer_upload',
                  'ssh_fs_xfer_download', 'ssh_swarm_job_start'}:
        return '已发起'
    return '成功'


def _web_audit_output_detail(value) -> str:
    if not isinstance(value, dict):
        return ''
    fields = ('deploy_id', 'upload_id', 'download_id', 'job_id', 'id', 'count', 'file_total', 'removed')
    return ' · '.join(f'{key}={str(value[key])[:120]}' for key in fields if value.get(key) not in (None, '', 0))


def _web_log_context(handler, session: dict) -> dict:
    uid = str((session or {}).get('user_id') or '').strip()
    login = str((session or {}).get('login') or '').strip()
    return {
        'source': 'Web',
        'session_id': str((session or {}).get('session_id') or ''),
        'client_ip': str(handler.client_address[0] if handler.client_address else 'unknown'),
        'client': str(handler.headers.get('User-Agent') or '')[:240],
        'actor_id': uid,
        'actor': f'{login}#{uid}' if login and uid else (login or uid),
    }


def _web_request_config(handler):
    cfg = getattr(handler, '_request_config', None)
    if cfg is None:
        if API and getattr(handler, '_pool_settings_read', False):
            load_access = getattr(getattr(API, '_queue_store', None), 'load_session_access', None)
            if callable(load_access):
                cfg = load_access()
        if cfg is None:
            if API and getattr(handler, '_pool_snapshot_read', False):
                cfg = API._cfg_mgr.load(with_monitor_history=False) or {}
            else:
                cfg = (API._cfg_mgr.load() or {}) if API else {}
        handler._request_config = cfg
    return cfg


def _web_write_audit(handler, session: dict, module: str, action: str,
                     result: str, detail: str):
    if not API:
        return
    try:
        uid = str((session or {}).get('user_id') or '').strip()
        login = str((session or {}).get('login') or '').strip()
        if not uid:
            return
        cfg = _web_request_config(handler)
        context = _web_log_context(handler, session)
        level = 'ERROR' if result == '失败' else 'SUCCESS'
        API._log_mgr.write(
            cfg, level, module, action, detail,
            user=f'{login}#{uid}' if login else uid,
            result=result, actor_id=uid, context=context,
        )
        store = getattr(API, '_queue_store', None)
        if store:
            store.append_ops_event(uid, level, module, action, result)
    except Exception as exc:
        log_failure('web.audit_error', exc)


def _web_private_namespace_unique(cfg: dict, user_id: str) -> bool:
    """Prevent legacy sanitized user folders from aliasing on any platform."""
    from main import _safe_user_component
    uid = str(user_id or '').strip()
    if not uid:
        return False
    def namespace(value):
        return _safe_user_component(value).rstrip('. ').casefold()
    component = namespace(uid)
    device = component.split('.', 1)[0]
    reserved = {'con', 'prn', 'aux', 'nul'} | {f'com{i}' for i in range(1, 10)} | {f'lpt{i}' for i in range(1, 10)}
    if not component or device in reserved:
        return False
    users = [str(row.get('id') or '').strip() for row in (cfg.get('users') or []) if isinstance(row, dict)]
    return sum(1 for other in users if other and namespace(other) == component) == 1


def _web_authenticate(handler, login: str, password: str) -> dict:
    login = str(login or '').strip().lower()
    password = str(password or '')
    ip = str(handler.client_address[0] if handler.client_address else 'unknown')
    now = __import__('time').time()
    with _WEB_AUTH_LOCK:
        fail = _WEB_LOGIN_FAILURES.get(ip) or {'count': 0, 'until': 0}
        if fail.get('until', 0) > now:
            return {'ok': False, 'error': '登录尝试过多，请稍后再试'}
    cfg = _web_request_config(handler)
    user = next((u for u in (cfg.get('users') or [])
                 if isinstance(u, dict) and str(u.get('login') or '').strip().lower() == login), None)
    expected = str((user or {}).get('password') or '')
    record_login = getattr(getattr(API, '_queue_store', None), 'record_login', None)
    valid_password = verify_password(password, expected, allow_legacy=not callable(record_login))
    if not valid_password or user.get('enabled') is False:
        with _WEB_AUTH_LOCK:
            fail = _WEB_LOGIN_FAILURES.get(ip) or {'count': 0, 'until': 0}
            fail['count'] = int(fail.get('count') or 0) + 1
            if fail['count'] >= 8:
                fail['count'] = 0
                fail['until'] = now + 300
            _WEB_LOGIN_FAILURES[ip] = fail
        if user and user.get('id'):
            _web_write_audit(handler, {
                'user_id': str(user.get('id') or ''),
                'login': str(user.get('login') or login),
                'session_id': secrets.token_hex(6),
            }, '鉴权', '登录', '失败', '认证方式=账号密码 · 原因=账号或密码错误，或账号已停用')
        return {'ok': False, 'error': '账号或密码错误，或账号已停用'}
    if not _web_private_namespace_unique(cfg, user.get('id')):
        return {'ok': False, 'error': '用户私有目录存在冲突或无效，请联系管理员处理'}
    uid = str(user.get('id') or '')
    if callable(record_login):
        if not record_login(uid, expected):
            return {'ok': False, 'error': '账号状态已更新，请重新登录'}
        user['last_login_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    config = _web_scrub_config(API._config_for_user(cfg, uid), uid, _web_is_admin(cfg, uid))
    config['_config_revision'] = API.config_revision(cfg)
    for account in config.get('users') or []:
        if isinstance(account, dict):
            account.pop('password', None)
    with _WEB_AUTH_LOCK:
        _WEB_LOGIN_FAILURES.pop(ip, None)
        _WEB_SESSIONS.pop(_web_token(handler), None)
        token = secrets.token_urlsafe(40)
        new_session = {
            'user_id': str(user.get('id') or ''),
            'expires_at': now + _WEB_SESSION_TTL,
            'login': str(user.get('login') or ''),
            # A public audit identifier distinguishes concurrent logins without
            # exposing the bearer token or persisting anything in the browser.
            'session_id': secrets.token_hex(6),
        }
        _WEB_SESSIONS[token] = new_session
    _web_write_audit(handler, new_session, '鉴权', '登录', '成功', '认证方式=账号密码')
    return {
        'ok': True, 'token': token,
        'config': config,
        'expires_at': int((now + _WEB_SESSION_TTL) * 1000),
        'user': {'id': str(user.get('id') or ''), 'login': str(user.get('login') or ''),
                 'name': str(user.get('name') or user.get('login') or '')},
    }


def _web_token(handler) -> str:
    header = str(handler.headers.get('Authorization') or '')
    token = header[7:].strip() if header.lower().startswith('bearer ') else ''
    if not token:
        cookie = str(handler.headers.get('Cookie') or '')
        for part in cookie.split(';'):
            key, sep, value = part.strip().partition('=')
            if sep and key == 'cdp_session':
                token = value.strip()
                break
    return token


def _web_session(handler) -> dict:
    token = _web_token(handler)
    if not token:
        return {}
    now = __import__('time').time()
    with _WEB_AUTH_LOCK:
        session = _WEB_SESSIONS.get(token)
        if not session:
            return {}
        if float(session.get('expires_at') or 0) <= now:
            _WEB_SESSIONS.pop(token, None)
            return {}
        session['expires_at'] = now + _WEB_SESSION_TTL
        session = dict(session)
    expected_account = unquote(str(handler.headers.get('X-CDP-Account') or '')).strip()
    if expected_account and not hmac.compare_digest(expected_account.encode(), session['user_id'].encode()):
        return {}
    # Sessions are invalidated immediately when an account is deleted or
    # disabled, not only when its cookie expires.
    cfg = _web_request_config(handler)
    user = _web_user(cfg or {}, session.get('user_id'))
    if not user or user.get('enabled') is False or not _web_private_namespace_unique(cfg or {}, session.get('user_id')):
        with _WEB_AUTH_LOCK:
            _WEB_SESSIONS.pop(token, None)
        return {}
    return session


def _web_initial_login_page(handler, data: bytes) -> bytes:
    """Let the browser see the sign-in form before the Web app boots."""
    return _login_markup(data) if _needs_login_form(handler) else data


def _needs_login_form(handler):
    token = _web_token(handler)
    if token:
        with _WEB_AUTH_LOCK:
            session = _WEB_SESSIONS.get(token)
            if session and float(session.get('expires_at') or 0) > time.time():
                return False
    return True


def _accepts_gzip(header):
    for part in (header or '').lower().split(','):
        coding, _, params = part.strip().partition(';')
        if coding.strip() != 'gzip':
            continue
        if not params:
            return True
        key, _, value = params.strip().partition('=')
        try:
            return key.strip() == 'q' and 0 < float(value) <= 1
        except ValueError:
            return False
    return False


@lru_cache(maxsize=48)
def _static_asset(path, fingerprint, login_form, compressed):
    # Only immutable frontend bytes, never session data, RPC responses or logs.
    with open(path, 'rb') as stream:
        data = stream.read()
    if login_form:
        data = _login_markup(data)
    return gzip.compress(data, compresslevel=5, mtime=0) if compressed else data


def _login_markup(data):
    data = data.replace(b'class="app-booting"', b'class="app-booting login-initial"', 1)
    return data.replace(
        b'<div class="auth-gate" id="auth-gate" aria-hidden="true">',
        b'<div class="auth-gate show" id="auth-gate" aria-hidden="false">',
        1,
    )


def _web_scrub_config(cfg: dict, user_id: str, is_admin: bool) -> dict:
    """Hide credentials belonging to shared infrastructure from non-admin clients."""
    out = copy.deepcopy(cfg if isinstance(cfg, dict) else {})
    for user in out.get('users') or []:
        if isinstance(user, dict):
            user.pop('password', None)
    if is_admin:
        return out
    monitor_view = getattr(API, '_visible_ops_monitor', None)
    if callable(monitor_view) and isinstance(out.get('ops_monitor'), dict):
        out['ops_monitor'] = monitor_view(cfg, user_id, out['ops_monitor'])
    log_source = out.get('log_source')
    if isinstance(log_source, dict):
        for key in ('token', 'password', 'username'):
            log_source.pop(key, None)
    for user in out.get('users') or []:
        if not isinstance(user, dict):
            continue
        if str(user.get('id') or '') != str(user_id or ''):
            for key in ('user_ocid', 'tenancy_ocid', 'fingerprint', 'key_file'):
                user.pop(key, None)
    if not _web_has_menu(cfg or {}, user_id, 'deploy'):
        out.pop('deploy', None)
    has_upload_menu = _web_has_menu(cfg or {}, user_id, 'upload')
    if not has_upload_menu:
        # SSH users may configure their personal relay bucket without having
        # access to the file upload module. Expose only the shared MinIO
        # connection metadata needed by the terminal; credentials and upload
        # module settings remain administrator-only.
        if _web_has_menu(cfg or {}, user_id, 'monitor'):
            raw_upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
            raw_stores = raw_upload.get('minio_configs') if isinstance(raw_upload.get('minio_configs'), dict) else {}
            stores = {}
            for code, store in raw_stores.items():
                if not isinstance(store, dict):
                    continue
                stores[str(code)] = {
                    key: store[key] for key in ('name', 'endpoint', 'bucket')
                    if store.get(key) not in (None, '')
                }
            out['upload'] = {
                'default_minio_code': str(raw_upload.get('default_minio_code') or ''),
                'minio_configs': stores,
            }
        else:
            out.pop('upload', None)
    if not any(_web_has_menu(cfg or {}, user_id, feature) for feature in (
            'bastion', 'monitor', 'nodemon', 'nodeboard', 'monitoralerts',
            'dkops', 'swarm', 'deploy', 'upload', 'config')):
        out.pop('regions', None)
    regions = out.get('regions') or {}
    for region_code, region in list(regions.items()):
        if not isinstance(region, dict):
            continue
        if API is not None and hasattr(API, '_bastion_can_access_machine'):
            machines = [machine for machine in (region.get('machines') or [])
                        if isinstance(machine, dict) and API._bastion_can_access_machine(
                            cfg, user_id, str(region_code), str(machine.get('role') or ''))]
            owns_region = str(region.get('owner_user_id') or region.get('owner') or '') == str(user_id)
            if not machines and not owns_region:
                regions.pop(region_code, None)
                continue
            region['machines'] = machines
        key_file = region.pop('key_file', None)
        if str(region.get('type') or region.get('region_type') or '').lower() in ('ssh', 'direct'):
            private = (out.get('region_creds') or {}).get(region_code) or {}
            if isinstance(private, dict) and private.get('key_file'):
                region['key_file'] = private['key_file']
        elif key_file and API is not None and hasattr(API, '_is_shared_bastion_key') and API._is_shared_bastion_key(key_file):
            region['key_file'] = key_file
        minio = region.get('minio')
        if isinstance(minio, dict):
            minio.pop('access_key', None)
            minio.pop('secret_key', None)
        for machine in region.get('machines') or []:
            if isinstance(machine, dict):
                for key in ('password', 'sudo_password', 'key_file'):
                    machine.pop(key, None)
                if not _web_has_menu(cfg or {}, user_id, 'deploy'):
                    for key in ('deploy_role', 'swarm_host', 'scp_host'):
                        machine.pop(key, None)
    if not any(_web_has_menu(cfg or {}, user_id, feature) for feature in (
            'bastion', 'monitor', 'deploy', 'nodemon', 'nodeboard', 'dkops', 'swarm')):
        out.pop('terminal', None)
    upload = out.get('upload') or {}
    for region in (upload.get('regions') or {}).values():
        if isinstance(region, dict):
            region.pop('access_key', None)
            region.pop('secret_key', None)
    for store in (upload.get('minio_configs') or {}).values():
        if isinstance(store, dict):
            store.pop('access_key', None)
            store.pop('secret_key', None)
    deploy = out.get('deploy') or {}
    if isinstance(deploy, dict):
        deploy.pop('sudo_password', None)
    return out


def _web_bind_user(fn, args, authenticated_user_id: str, is_admin: bool):
    """Override client-supplied user ids with the authenticated principal."""
    try:
        sig = inspect.signature(fn)
        bound = sig.bind_partial(*args)
    except (TypeError, ValueError):
        return tuple(args), authenticated_user_id
    effective_uid = authenticated_user_id
    if 'user_id' in sig.parameters:
        requested = str(bound.arguments.get('user_id') or '').strip()
        if is_admin:
            effective_uid = requested or authenticated_user_id
            if 'user_id' in bound.arguments:
                bound.arguments['user_id'] = requested
            else:
                bound.arguments['user_id'] = ''
        else:
            bound.arguments['user_id'] = authenticated_user_id
    if (fn.__name__ in _WEB_SELF_ONLY_METHODS or 'machine_auth' in sig.parameters) and 'user_id' in sig.parameters:
        bound.arguments['user_id'] = authenticated_user_id
        effective_uid = authenticated_user_id
    if not is_admin and fn.__name__ in ('get_logs', 'search_logs'):
        if 'user' in sig.parameters:
            bound.arguments['user'] = authenticated_user_id
    if not is_admin and fn.__name__ == 'write_log' and 'user' in sig.parameters:
        # The caller may provide a display label, but not another account's
        # login#id tag to redirect writes into its log folder.
        bound.arguments['user'] = ''
    return tuple(bound.args), effective_uid


def _web_user_stage_root(user_id: str):
    import tempfile
    from main import _safe_user_component
    component = _safe_user_component(user_id)
    return os.path.realpath(os.path.join(tempfile.gettempdir(), 'cdp_ul_stage', component))


def _web_validate_staged_upload(method: str, args, user_id: str):
    if method == 'minio_upload':
        raw = args[1] if len(args) > 1 else None
    elif method == 'ssh_put_file':
        raw = args[2] if len(args) > 2 else None
    else:
        return
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = [raw]
    paths = []

    def collect(value):
        if isinstance(value, str):
            paths.append(value)
        elif isinstance(value, dict):
            for key in ('local', 'path'):
                if value.get(key):
                    collect(value[key])
        elif isinstance(value, (list, tuple)):
            for item in value:
                collect(item)

    collect(raw)
    if not paths:
        raise PermissionError('Web 上传只能使用当前登录用户暂存的文件')
    root = _web_user_stage_root(user_id)
    for path in paths:
        candidate = os.path.realpath(os.path.abspath(path))
        try:
            inside = os.path.commonpath([root, candidate]) == root
        except ValueError:
            inside = False
        if not inside or not os.path.isfile(candidate):
            raise PermissionError('上传文件不属于当前用户的暂存目录，请重新选择文件')


def _web_validate_user_key_paths(method: str, fn, args, user_id: str):
    """Personal SSH settings must not reference another account's key file."""
    from main import CONF_DIR, KEYS_DIR, _safe_user_component, resolve_key_path
    from storage import USER_PREF_KEYS

    try:
        bound = inspect.signature(fn).bind_partial(*args).arguments
    except (TypeError, ValueError):
        return
    roots = [os.path.realpath(os.path.join(CONF_DIR, 'users', _safe_user_component(user_id), 'keys')),
             os.path.realpath(KEYS_DIR)]

    def allowed(path):
        candidate = os.path.realpath(path)
        for root in roots:
            try:
                if os.path.commonpath([root, candidate]) == root:
                    return True
            except ValueError:
                pass
        return False

    def check(value):
        raw = str(value or '').strip()
        if not raw:
            return
        normalized = raw.replace('/', os.sep).replace('\\', os.sep)
        if os.path.dirname(normalized):
            original = normalized if os.path.isabs(normalized) else os.path.join(BASE_DIR, normalized)
            if not allowed(original):
                raise PermissionError('密钥必须位于本人私有密钥目录或已有共享密钥目录')
        if not allowed(resolve_key_path(raw)):
            raise PermissionError('密钥必须位于本人私有密钥目录或已有共享密钥目录')

    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == 'key_file':
                    check(item)
                else:
                    visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)

    def parse(value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (TypeError, ValueError):
                return {}
        return value

    if 'key_file' in bound:
        check(bound['key_file'])
    if 'machine_auth' in bound:
        visit(parse(bound['machine_auth']))
    if method in ('save_config', 'save_user_prefs'):
        payload = parse(bound.get('data') if method == 'save_config' else bound.get('prefs'))
        if isinstance(payload, dict):
            visit({key: payload[key] for key in USER_PREF_KEYS if key in payload})


def _web_validate_connection_scope(method: str, args, user_id: str, is_admin: bool):
    if is_admin:
        return
    if method in ('ssh_connect', 'ssh_connect_direct'):
        conn_ids = [str(args[0] or '')] if args else []
    else:
        conn_first = {
            'ssh_send', 'ssh_resize', 'ssh_disconnect', 'ssh_node_stats', 'ssh_node_disk_top', 'ssh_node_identity',
            'ssh_exec', 'ssh_read_text', 'ssh_write_text', 'ssh_stack_file', 'ssh_fs_home', 'ssh_fs_list',
            'ssh_fs_stat', 'ssh_fs_read', 'ssh_fs_root', 'ssh_fs_mkdir', 'ssh_fs_write', 'ssh_fs_rename',
            'ssh_fs_extract', 'ssh_fs_paste', 'ssh_fs_properties',
            'ssh_fs_delete', 'ssh_fs_download', 'ssh_fs_download_b64', 'ssh_fs_upload',
            'ssh_fs_xfer_download', 'ssh_fs_xfer_upload', 'ssh_swarm_network',
            'ssh_network_probe', 'ssh_swarm_snapshot', 'ssh_swarm_join_token',
            'ssh_swarm_join', 'ssh_swarm_node_op', 'ssh_swarm_service_op',
            'ssh_swarm_job_start', 'ssh_release_swarm',
            'get_terminal_business_log_services', 'query_terminal_business_logs',
        }
        conn_ids = [str(args[0] or '')] if method in conn_first and args else []
        if method == 'ssh_docker_copy_images' and args:
            conn_ids = [str(args[0] or '')]
            targets = args[1] if len(args) > 1 else []
            if isinstance(targets, str):
                try:
                    targets = json.loads(targets)
                except Exception:
                    targets = [targets]
            if isinstance(targets, (list, tuple)):
                conn_ids.extend(str(x or '') for x in targets)
    for conn_id in conn_ids:
        if not conn_id:
            continue
        with API._ssh_mgr._lock:
            conn = API._ssh_mgr._conns.get(conn_id)
        if conn and str(conn.get('user_id') or '') != str(user_id or ''):
            raise PermissionError('无权访问其他用户的 SSH 会话')
        if not conn and method not in ('ssh_connect', 'ssh_connect_direct'):
            raise PermissionError('SSH 会话不存在或已关闭')


# ── Injected frontend bridge ────────────────────────────────────────────────
_ALERT_SITE_LOCK = threading.Lock()


def _remember_alert_site(handler):
    """Record the URL used by a same-origin, authenticated browser."""
    from app_scheduler import normalize_alert_site_url

    fetch_site = handler.headers.get('Sec-Fetch-Site')
    if fetch_site and fetch_site != 'same-origin':
        return
    entry = normalize_alert_site_url(handler.headers.get('Referer') or handler.headers.get('Origin'))
    if not entry:
        return
    parts = urlsplit(entry)
    if not fetch_site and parts.netloc.lower() != handler.headers.get('Host', '').lower():
        return
    path = parts.path
    if path.endswith('/login'):
        path = path[:-len('login')]
    site = urlunsplit((parts.scheme, parts.netloc, path, '', ''))
    with _ALERT_SITE_LOCK:
        if site == getattr(API, '_alert_site_url', ''):
            return
        API._alert_site_url = site
        cache = getattr(API, '_alert_site_cache_path', '')
        if cache:
            try:
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                with open(cache + '.tmp', 'w', encoding='utf-8') as handle:
                    handle.write(site)
                os.replace(cache + '.tmp', cache)
            except OSError:
                LOG.warning('web.alert_site_cache_write_failed')


class Handler(BaseHTTPRequestHandler):
    server_version = 'CloudDeployWeb/2.0'
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True

    def parse_request(self):
        if not super().parse_request():
            return False
        # The private Docker edge overwrites X-Real-IP. Never trust a direct
        # client's header or carry its address over to a keep-alive request.
        if os.environ.get('CDP_ROLLING') == '1':
            peer = self.connection.getpeername()
            self.client_address = peer
            forwarded = self.headers.get('X-Real-IP')
            if forwarded:
                try:
                    if peer[0] == socket.gethostbyname('cloud-deploy-edge'):
                        from ipaddress import ip_address
                        self.client_address = (str(ip_address(forwarded)), peer[1])
                except (OSError, ValueError):
                    pass
        return True

    def handle_one_request(self):
        self._request_config = None
        self._pool_snapshot_read = False
        self._pool_settings_read = False
        stats = RequestStats()
        token = REQUEST.set(stats)
        try:
            return super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True
        finally:
            try:
                self._log_request_stats(stats)
            finally:
                REQUEST.reset(token)

    def log_request(self, code='-', size='-'):
        stats = REQUEST.get()
        if stats and isinstance(code, int):
            stats.status = int(code)

    def log_message(self, fmt, *args):
        # BaseHTTPRequestHandler can include the original request line in its
        # errors. Log the status separately, without URL parameters.
        return

    def _log_request_stats(self, stats):
        if stats.status is None:
            return
        path = getattr(self, 'path', '').split('?', 1)[0]
        method = self.command if self.command in {'GET', 'POST', 'PATCH', 'DELETE', 'OPTIONS'} else '-'
        duration = elapsed_ms(stats.started)
        if not path.startswith('/api/') and stats.status < 500:
            return
        if path == '/api/events' and stats.status == 200:
            return
        if path.startswith('/api/v1/'):
            parts = path.split('/')
            resources = {'jobs', 'machines', 'users', 'roles', 'groups', 'regions', 'alerts', 'integrations',
                         'bastion', 'deployments', 'releases', 'notifications', 'uploads',
                         'transfers', 'operations', 'assistant'}
            labels = {'runs', 'logs', 'run', 'samples', 'sessions', 'requests', 'deliveries', 'events',
                      'publish', 'collect', 'calls', 'apps', 'rotate', 'dingtalk'}
            path = '/api/v1/' + (parts[3] if parts[3] in resources else ':resource')
            path += ''.join('/' + (part if part in labels else ':id') for part in parts[4:7])
        elif path not in {'/api/app_info', '/api/auth/session', '/api/config', '/api/download_log',
                          '/api/events', '/api/get_config', '/api/health', '/api/minio_download',
                          '/api/rpc', '/api/save_config', '/api/stage_upload'}:
            if not re.fullmatch(r'/api/ssh/transfers/[A-Za-z0-9_-]{6,64}/download', path):
                path = '/api/other'
        failed = stats.failed or stats.status >= 400
        if not failed and duration < 300 and (path == '/api/health' or stats.rpc == 'ssh_send'):
            return
        LOG.log(logging.WARNING if failed or duration >= 300 else logging.INFO,
                'http.request request_id=%s method=%s route=%s rpc=%s status=%s outcome=%s '
                'elapsed_ms=%.1f sql_count=%s sql_ms=%.1f connection_ms=%.1f api_lock_ms=%.1f '
                'api_lock_hold_ms=%.1f db_pool_wait_ms=%.1f',
                stats.request_id, method, path, stats.rpc, stats.status, 'failed' if failed else 'ok',
                duration, stats.sql_count, stats.sql_ms, stats.connection_ms, stats.lock_ms,
                stats.lock_hold_ms, stats.pool_wait_ms)

    def _cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET,POST,PATCH,DELETE,OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-CDP-Account, X-Request-ID')
        self.send_header('Connection', 'close')

    def _json(self, code: int, obj, headers=None):
        raw = json.dumps(obj, ensure_ascii=False, default=_json_default).encode('utf-8')
        self.send_response(code)
        stats = REQUEST.get()
        if stats:
            if isinstance(obj, dict):
                result = obj.get('result')
                stats.failed |= obj.get('ok') is False or isinstance(result, dict) and result.get('ok') is False
            self.send_header('X-Request-ID', stats.request_id)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)

    def _html(self, code: int, content: str, headers=None):
        raw = str(content or '').encode('utf-8')
        self.send_response(code)
        stats = REQUEST.get()
        if stats:
            self.send_header('X-Request-ID', stats.request_id)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'private, no-store, max-age=0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Robots-Tag', 'noindex, nofollow, noarchive')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> bytes:
        n = int(self.headers.get('Content-Length') or 0)
        return self.rfile.read(n) if n > 0 else b''

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        try:
            self._handle_get()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            raise
        except Exception as exc:
            log_failure('web.request_error', exc)
            try:
                self._json(500, {'ok': False, 'error': 'internal error'})
            except Exception:
                pass

    def _handle_get(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path or '/')

        if path.startswith('/alert-detail/'):
            match = re.fullmatch(r'/alert-detail/([0-9a-f]{32})', path)
            if not match:
                return self._html(404, '<!doctype html><meta charset="utf-8"><title>页面不存在</title><p>告警详情不存在。</p>')
            try:
                from backend.external_api import ExternalAPIStore, render_alert_detail_page
                from main import app_storage
                remote = self.client_address[0] if self.client_address else 'unknown'
                if not ExternalAPIStore.rate_allowed('alert-detail', remote):
                    return self._html(429, '<!doctype html><meta charset="utf-8"><title>请求过于频繁</title><p>请求过于频繁，请稍后重试。</p>')
                query = parse_qs(parsed.query)
                item = ExternalAPIStore.get_alert_detail(
                    app_storage(), match.group(1), (query.get('expires') or [''])[0],
                    (query.get('signature') or [''])[0])
                if not item:
                    return self._html(410, '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>链接已失效</title><main style="max-width:560px;margin:12vh auto;padding:24px;font:15px/1.7 system-ui;color:#18243a"><h1>告警详情链接已失效</h1><p>该链接可能已过期，或管理员已轮换 / 停用告警推送密钥。请在 CloudDeploy 中查看告警记录。</p></main>')
                return self._html(200, render_alert_detail_page(item))
            except Exception as exc:
                log_failure('web.alert_detail_error', exc)
                return self._html(503, '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>暂不可用</title><main style="max-width:560px;margin:12vh auto;padding:24px;font:15px/1.7 system-ui;color:#18243a"><h1>告警详情暂不可用</h1><p>请稍后重试，或登录 CloudDeploy 查看告警记录。</p></main>')

        if path == '/api-docs/schema':
            return self._handle_public_api_docs_schema()

        if path.startswith('/api/v1/'):
            return self._handle_v1('GET')

        if path == '/api/auth/session':
            session = _web_session(self)
            if not session:
                return self._json(401, {'ok': False, 'code': 'AUTH_REQUIRED'})
            _remember_alert_site(self)
            user = _web_user(_web_request_config(self), session['user_id'])
            return self._json(200, {'ok': True, 'expires_at': int(session['expires_at'] * 1000),
                                    'user': {'id': session['user_id'], 'login': session['login'],
                                             'name': user.get('name') or session['login']}})

        if path == '/api/health':
            try:
                if API is not None:
                    from main import app_storage
                    store = app_storage()
                    if callable(getattr(store, 'validate_ready', None)):
                        store.validate_ready()
            except Exception:
                self._json(503, {'ok': False, 'mode': 'web', 'backend': False,
                                 'error': 'storage unavailable'})
                return
            self._json(200, {
                'ok': True, 'mode': 'web', 'backend': True,
                'config': CONFIG_PATH,
            })
            return

        if path == '/api/events':
            session = _web_session(self)
            if not session:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            self._sse(session)
            return

        if path == '/api/download_log':
            session = _web_session(self)
            if not session:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            self._download_log(parsed, session)
            return

        if path == '/api/minio_download':
            session = _web_session(self)
            if not session:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            self._minio_browser_download(parsed, session)
            return

        match = re.fullmatch(r'/api/ssh/transfers/([A-Za-z0-9_-]{6,64})/download', path)
        if match:
            session = _web_session(self)
            if not session:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            try:
                uid = str(session.get('user_id') or '')
                info = API._ssh_fs_xfer_download_info(match.group(1), uid)
                stream = API._ssh_fs_xfer_stream_open(
                    match.group(1), uid,
                ) if not info.get('ok') else None
            except Exception as exc:
                log_failure('web.ssh_transfer_download_error', exc)
                self._json(500, {'ok': False, 'error': '下载暂不可用'})
                return
            if stream and stream.get('ok'):
                self._send_sftp_stream_attachment(stream)
                return
            if not info.get('ok'):
                error = (stream or {}).get('error') if (stream or {}).get('stream') else info.get('error')
                self._json(404, {'ok': False, 'error': error or '下载不存在'})
                return
            if info.get('redirect'):
                self.send_response(302)
                self.send_header('Location', info['redirect'])
                self.send_header('Cache-Control', 'private, no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self._send_range_file_attachment(info['path'], info.get('name') or 'download.bin')
            return

        # compat shortcuts
        if path in ('/api/config', '/api/get_config'):
            session = _web_session(self)
            if not session:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            _remember_alert_site(self)
            base = _web_request_config(self)
            uid = session['user_id']
            cfg = API._config_for_user(base, uid)
            self._json(200, _web_scrub_config(cfg, uid, _web_is_admin(base, uid)))
            return
        if path == '/api/app_info':
            self._json(200, API.get_app_info())
            return

        if path in ('/api-docs', '/api-docs/', '/external-api', '/external-api/'):
            try:
                from backend.external_api import ExternalAPIStore
                from main import app_storage
                if not ExternalAPIStore.docs_enabled(app_storage()):
                    self.send_error(404, 'API 文档未开放')
                    return
            except Exception:
                self.send_error(503, 'API 文档设置暂不可用')
                return
            rel = 'external-api.html'
        elif path in ('', '/', '/login'):
            rel = 'index.html'
        else:
            rel = path.lstrip('/').replace('\\', '/')
            if '..' in rel.split('/'):
                self.send_error(403)
                return

        fpath = os.path.realpath(os.path.join(FRONTEND_DIR, rel))
        base_norm = os.path.realpath(FRONTEND_DIR)
        if not (fpath == base_norm or fpath.startswith(base_norm + os.sep)) or not os.path.isfile(fpath):
            self.send_error(404)
            return

        ctype, _ = mimetypes.guess_type(fpath)
        if not ctype:
            ctype = 'application/octet-stream'
        if fpath.endswith('.js'):
            ctype = 'application/javascript; charset=utf-8'
        elif fpath.endswith('.css'):
            ctype = 'text/css; charset=utf-8'
        elif fpath.endswith('.html'):
            ctype = 'text/html; charset=utf-8'
        elif fpath.endswith('.json'):
            ctype = 'application/json; charset=utf-8'

        stat = os.stat(fpath)
        is_index = os.path.normcase(fpath) == os.path.normcase(os.path.join(base_norm, 'index.html'))
        text_asset = fpath.lower().endswith(('.html', '.css', '.js', '.json', '.svg'))
        vary = text_asset and stat.st_size >= 1024
        compressed = vary and _accepts_gzip(self.headers.get('Accept-Encoding'))
        fingerprint = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
        etag = 'W/"' + '-'.join(format(n, 'x') for n in fingerprint) + '"'
        matches = [tag.strip() for tag in self.headers.get('If-None-Match', '').split(',')]
        unchanged = not is_index and (etag in matches or '*' in matches)
        if not unchanged:
            if text_asset and stat.st_size <= 5 * 1024 * 1024:
                data = _static_asset(fpath, fingerprint, is_index and _needs_login_form(self), compressed)
            else:
                data = _static_asset.__wrapped__(fpath, fingerprint, is_index and _needs_login_form(self), compressed)
        self.send_response(304 if unchanged else 200)
        if vary:
            self.send_header('Vary', 'Accept-Encoding')
        if is_index:
            self.send_header('Cache-Control', 'private, no-store')
        else:
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('ETag', etag)
        if not unchanged:
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            if compressed:
                self.send_header('Content-Encoding', 'gzip')
        self._cors()
        self.end_headers()
        if not unchanged:
            self.wfile.write(data)

    def _download_log(self, parsed, session):
        qs = parse_qs(parsed.query or '')
        kind = (qs.get('kind') or ['ops'])[0]
        rel = (qs.get('rel') or [''])[0]
        cfg = API._cfg_mgr.load() or {}
        admin = _web_is_admin(cfg, session.get('user_id'))
        requested_uid = (qs.get('user_id') or [''])[0] if admin else session.get('user_id', '')
        try:
            info = API.resolve_local_log_download(kind, rel, requested_uid)
        except Exception as e:
            self._json(500, {'ok': False, 'error': str(e)})
            return
        if not info or not info.get('ok') or not info.get('path'):
            self._json(404, {'ok': False, 'error': (info or {}).get('error') or 'not found'})
            return
        fpath = info['path']
        name = info.get('name') or os.path.basename(fpath)
        self._send_file_attachment(fpath, name)

    def _minio_browser_download(self, parsed, session):
        qs = parse_qs(parsed.query or '')
        token = (qs.get('token') or [''])[0]
        try:
            info = API.minio_resolve_browser_download(token, session.get('user_id', ''))
        except Exception as e:
            self._json(500, {'ok': False, 'error': str(e)})
            return
        if not info or not info.get('ok') or not info.get('path'):
            self._json(404, {'ok': False, 'error': (info or {}).get('error') or 'not found'})
            return
        self._send_file_attachment(info['path'], info.get('name') or 'download.zip')

    def _send_file_attachment(self, fpath, name):
        try:
            size = os.path.getsize(fpath)
        except OSError:
            self._json(404, {'ok': False, 'error': '文件不可读'})
            return
        try:
            name_ascii = name.encode('ascii', 'ignore').decode('ascii') or 'download.bin'
        except Exception:
            name_ascii = 'download.bin'
        from urllib.parse import quote
        name_utf = quote(name)
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(size))
        self.send_header(
            'Content-Disposition',
            f'attachment; filename="{name_ascii}"; filename*=UTF-8\'\'{name_utf}',
        )
        self._cors()
        self.end_headers()
        with open(fpath, 'rb') as f:
            while True:
                chunk = f.read(1024 * 256)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _send_range_file_attachment(self, fpath, name):
        try:
            size = os.path.getsize(fpath)
        except OSError:
            self._json(404, {'ok': False, 'error': '文件不可读'})
            return
        start, end, partial = 0, max(0, size - 1), False
        range_header = str(self.headers.get('Range') or '').strip()
        if range_header:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', range_header)
            if not match or size <= 0:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            left, right = match.groups()
            if not left:
                suffix = int(right or 0)
                if suffix <= 0:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                start = max(0, size - suffix)
            else:
                start = int(left)
                end = min(size - 1, int(right)) if right else size - 1
            if start >= size or end < start:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            partial = True
        length = max(0, end - start + 1)
        safe_name = os.path.basename(str(name or 'download.bin').replace('\\', '/')) or 'download.bin'
        try:
            name_ascii = safe_name.encode('ascii', 'ignore').decode('ascii') or 'download.bin'
        except Exception:
            name_ascii = 'download.bin'
        name_ascii = re.sub(r'[\r\n"\\]', '_', name_ascii)
        from urllib.parse import quote
        self.send_response(206 if partial else 200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(length))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if partial:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header(
            'Content-Disposition',
            f'attachment; filename="{name_ascii}"; filename*=UTF-8\'\'{quote(safe_name)}',
        )
        self._cors()
        self.end_headers()
        try:
            with open(fpath, 'rb') as f:
                f.seek(start)
                remaining = length
                while remaining:
                    chunk = f.read(min(1024 * 256, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_sftp_stream_attachment(self, info):
        """Stream a remote SFTP handle to the browser without local disk use."""
        try:
            size = max(0, int(info.get('size') or 0))
            start, end, partial = 0, max(0, size - 1), False
            range_header = str(self.headers.get('Range') or '').strip()
            if range_header:
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', range_header)
                if not match or size <= 0:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                left, right = match.groups()
                if not left:
                    suffix = int(right or 0)
                    if suffix <= 0:
                        self.send_response(416)
                        self.send_header('Content-Range', f'bytes */{size}')
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return
                    start = max(0, size - suffix)
                else:
                    start = int(left)
                    end = min(size - 1, int(right)) if right else size - 1
                if start >= size or end < start:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                partial = True
            length = max(0, end - start + 1)
            name = os.path.basename(str(info.get('name') or 'download.bin').replace('\\', '/')) or 'download.bin'
            from urllib.parse import quote
            ascii_name = re.sub(r'[\r\n"\\]', '_', name.encode('ascii', 'ignore').decode('ascii') or 'download.bin')
            self.send_response(206 if partial else 200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(length))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if partial:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.send_header('Content-Disposition', f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}')
            self._cors()
            self.end_headers()
            handle = info['handle']
            handle.seek(start)
            remaining = length
            while remaining:
                chunk = handle.read(min(1024 * 256, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            try: API._ssh_fs_xfer_stream_close(info)
            except Exception: pass

    def _sse(self, session):
        cfg = _web_request_config(self)
        uid = str(session.get('user_id') or '')
        token = _web_token(self)
        q = EVENT_BUS.subscribe(uid, _web_is_admin(cfg, uid))
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Connection', 'keep-alive')
        self.end_headers()
        try:
            # hello
            self.wfile.write(b': connected\n\n')
            self.wfile.flush()
            while True:
                try:
                    code = q.get(timeout=15)
                except queue.Empty:
                    code = None
                with _WEB_AUTH_LOCK:
                    live_session = _WEB_SESSIONS.get(token)
                    valid = live_session and live_session['expires_at'] > __import__('time').time()
                if not valid:
                    self.close_connection = True
                    break
                if code is None:
                    self.wfile.write(b': ping\n\n')
                    self.wfile.flush()
                    continue
                # SSE data lines
                payload = str(code).replace('\r\n', '\n').replace('\r', '\n')
                for line in payload.split('\n'):
                    self.wfile.write(('data: ' + line + '\n').encode('utf-8'))
                self.wfile.write(b'\n')
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            log_failure('web.events_error', exc)
        finally:
            EVENT_BUS.unsubscribe(q)

    def _request_peer_closed(self):
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and not self.connection.recv(1, socket.MSG_PEEK)
        except (ConnectionError, OSError):
            return True
        except ValueError:
            return False

    def do_POST(self):
        try:
            self._handle_post()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            raise
        except Exception as exc:
            log_failure('web.request_error', exc)
            try:
                self._json(500, {'ok': False, 'error': 'internal error'})
            except Exception:
                pass

    def _handle_login_form(self, query):
        fetch_site = self.headers.get('Sec-Fetch-Site', '')
        origin = self.headers.get('Origin') or self.headers.get('Referer') or ''
        origin = urlsplit(origin)
        if ((fetch_site and fetch_site != 'same-origin') or
                (origin.geturl() and (origin.scheme not in ('http', 'https') or
                 origin.netloc.lower() != self.headers.get('Host', '').lower())) or
                (not fetch_site and not origin.netloc)):
            return self.send_error(403)
        try:
            if (self.headers.get_content_type() != 'application/x-www-form-urlencoded' or
                    not 0 < int(self.headers.get('Content-Length', '0')) <= 16384):
                return self.send_error(400)
            form = parse_qs(self._read_body().decode('utf-8'), max_num_fields=16)
            args = [(key, value) for key, value in parse_qsl(query, max_num_fields=32) if key != 'login_error']
        except (ValueError, UnicodeError):
            return self.send_error(400)
        result = _web_authenticate(self, form.get('username', [''])[0], form.get('password', [''])[0])
        success = result.get('ok')
        if not success:
            args.append(('login_error', 'locked' if '尝试过多' in result.get('error', '') else 'invalid'))
        self.send_response(303)
        self.send_header('Location', ('/' if success else '/login') + ('?' + urlencode(args) if args else ''))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        if success:
            self.send_header('Set-Cookie', f"cdp_session={result['token']}; Path=/; HttpOnly; SameSite=Strict")
        self.end_headers()

    def _handle_post(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path or '/')

        if path == '/login':
            return self._handle_login_form(parsed.query)

        if path.startswith('/api/v1/'):
            return self._handle_v1('POST')

        # Multipart 必须先处理：不可先把整包读进内存（大文件会 OOM）
        if path == '/api/stage_upload':
            self._web_auth = _web_session(self)
            if not self._web_auth:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            self._stage_upload_multipart()
            return

        body = self._read_body()

        if path in ('/api/config', '/api/save_config'):
            session = _web_session(self)
            if not session:
                self._json(401, {'ok': False, 'error': '请先登录'})
                return
            audit_logged = False
            try:
                text = body.decode('utf-8')
                data = json.loads(text) if text else {}
                if isinstance(data, str):
                    data = json.loads(data)
                _web_validate_user_key_paths('save_config', API.save_config, (data, session['user_id']), session['user_id'])
                old_log_context = getattr(API._log_context, 'value', None)
                API._log_context.value = _web_log_context(self, session)
                try:
                    from mysql_storage import audit_actor
                    with audit_actor(session['user_id']), _web_api_lock():
                        API._reload_cfg_with_prefs(session['user_id'])
                        result = API.save_config(data, session['user_id'])
                finally:
                    API._log_context.value = old_log_context
                audit_result = '失败' if isinstance(result, dict) and result.get('ok') is False else '成功'
                _web_write_audit(self, session, '配置', '保存配置', audit_result,
                                 'RPC=save_config' + ((' · 错误=' + str(result.get('error') or '')[:500])
                                                      if audit_result == '失败' else ''))
                audit_logged = True
                self._json(200, result)
            except Exception as e:
                if not audit_logged:
                    _web_write_audit(self, session, '配置', '保存配置', '失败',
                                     'RPC=save_config · 错误=' + str(e)[:500])
                self._json(400, {'ok': False, 'error': str(e)})
            return

        if path == '/api/rpc':
            try:
                req = json.loads(body.decode('utf-8') or '{}')
            except Exception as e:
                self._json(400, {'ok': False, 'error': f'bad json: {e}', 'raise': True})
                return
            method = str(req.get('method') or '').strip()
            self._pool_snapshot_read = method in _WEB_SCOPED_CONFIG_METHODS or method in (
                                                  'sync_bastion_sessions', 'get_machine_pool_snapshots', 'get_machine_pool_settings', 'get_machine_pool_logs',
                                                  'save_machine_pool_settings', 'ssh_node_stats', 'ssh_swarm_snapshot',
                                                  'ssh_node_disk_top', 'get_deploy_history', 'get_external_deployment_queue', 'delete_deploy_history', 'list_milestones',
                                                  'list_milestone_overview', 'get_service_milestone_tree',
                                                  'list_ops_alert_records', 'get_ops_alert_record')
            self._pool_settings_read = method in _WEB_INBOX_METHODS or method in (
                'get_machine_pool_settings', 'get_machine_pool_logs', 'ssh_send', 'ssh_resize')
            args = req.get('args')
            if args is None:
                args = []
            if not isinstance(args, list):
                self._json(400, {'ok': False, 'error': 'args must be array', 'raise': True})
                return
            if not method or method.startswith('_') or method in ('set_window',):
                self._json(403, {'ok': False, 'error': f'method not allowed: {method}', 'raise': True})
                return
            fn = None if method in ('web_auth_login', 'web_auth_logout') else getattr(API, method, None)
            if method not in ('web_auth_login', 'web_auth_logout') and not callable(fn):
                self._json(404, {'ok': False, 'error': f'unknown method: {method}', 'raise': True})
                return
            stats = REQUEST.get()
            if stats and re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_]{0,79}', method):
                stats.rpc = method
            if method == 'web_auth_login':
                try:
                    result = _web_authenticate(
                        self, args[0] if args else '', args[1] if len(args) > 1 else '',
                    )
                    if not result.get('ok'):
                        self._json(200, {'ok': False, 'error': result.get('error') or '登录失败', 'raise': True})
                        return
                    token = result.pop('token')
                    cookie = f'cdp_session={token}; Path=/; HttpOnly; SameSite=Strict'
                    self._json(200, {'ok': True, 'result': result}, {'Set-Cookie': cookie})
                except Exception as e:
                    self._json(200, {'ok': False, 'error': str(e), 'raise': True})
                return
            if method == 'web_auth_logout':
                token = _web_token(self)
                session = _web_session(self)
                if not session:
                    self._json(200, {'ok': True, 'result': {'ok': True}})
                    return
                _web_write_audit(self, session, '鉴权', '退出登录', '成功', '')
                with _WEB_AUTH_LOCK:
                    _WEB_SESSIONS.pop(token, None)
                self._json(200, {'ok': True, 'result': {'ok': True}}, {
                    'Set-Cookie': 'cdp_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
                })
                return
            session = _web_session(self)
            if method != 'get_app_info' and not session:
                self._json(401, {'ok': False, 'code': 'AUTH_REQUIRED', 'error': '登录状态已失效，请重新登录', 'raise': True})
                return
            audit_desc = (_web_audit_descriptor(method, args, fn)
                          if method != 'get_app_info' and method != 'write_log' else None)
            audit_logged = False
            stream_logs = (method == 'query_terminal_business_logs' and
                           'application/x-ndjson' in self.headers.get('Accept', ''))
            log_response = _BusinessLogResponse(self)
            log_event = log_response.write

            def rpc_reply(value):
                if stream_logs:
                    log_event(value)
                else:
                    self._json(200, value)
            try:
                if method == 'get_app_info':
                    result = fn(*args)
                else:
                    cfg = _web_request_config(self)
                    uid = str(session.get('user_id') or '')
                    if method in ('get_config', 'save_node_monitor'):
                        _remember_alert_site(self)
                    is_admin = _web_is_admin(cfg, uid)
                    if not is_admin and method in _WEB_ADMIN_ONLY_METHODS:
                        raise PermissionError('仅管理员可执行此配置操作')
                    action_policy = _web_rpc_action_policy(method, args)
                    if action_policy and not _web_has_action(cfg, uid, *action_policy):
                        label = {'create': '新增', 'update': '编辑 / 更新', 'delete': '删除'}.get(action_policy[1], action_policy[1])
                        raise PermissionError(f'当前角色没有「{label}」操作权限')
                    bound_args, effective_uid = _web_bind_user(fn, args, uid, is_admin)
                    if method == 'save_config':
                        payload = bound_args[0] if bound_args else {}
                        if isinstance(payload, str):
                            payload = json.loads(payload)
                        if not isinstance(payload, dict) or not payload.get('_config_revision'):
                            return self._json(200, {'ok': True, 'result': {'ok': False, 'rejected': 'stale_config',
                                                                          'error': '请重新载入页面后保存配置'}})
                    if method == 'ssh_fetch_file_direct':
                        # Remote build artifacts are staged under the requesting
                        # user so that both MinIO and SFTP can consume them.
                        bound = inspect.signature(fn).bind_partial(*bound_args)
                        bound.arguments['local_dir'] = os.path.join(_web_user_stage_root(uid), secrets.token_hex(16))
                        bound_args = tuple(bound.args)
                    if method == 'write_log':
                        # A browser may submit display fields, but the logged-in
                        # principal and per-login context always come from this
                        # server-side session.
                        try:
                            bound = inspect.signature(fn).bind_partial(*bound_args)
                            bound.arguments['user'] = f"{session.get('login') or uid}#{uid}"
                            bound.arguments['user_id'] = uid
                            if 'context' in inspect.signature(fn).parameters:
                                bound.arguments['context'] = _web_log_context(self, session)
                            bound.apply_defaults()
                            bound_args = tuple(bound.args)
                        except (TypeError, ValueError, KeyError):
                            pass
                    _web_validate_staged_upload(method, bound_args, uid)
                    _web_validate_connection_scope(method, bound_args, uid, is_admin)
                    _web_validate_user_key_paths(method, fn, bound_args, uid)
                    if is_admin and method in ('get_config', 'save_config'):
                        try:
                            sig = inspect.signature(fn)
                            bound = sig.bind_partial(*bound_args)
                            bound.arguments['user_id'] = str(bound.arguments.get('user_id') or uid)
                            bound_args = tuple(bound.args)
                            effective_uid = str(bound.arguments.get('user_id') or uid)
                        except (TypeError, ValueError, KeyError):
                            pass
                    old_log_context = getattr(API._log_context, 'value', None)
                    API._log_context.value = _web_log_context(self, session)
                    try:
                        from mysql_storage import audit_actor
                        if method == 'get_config':
                            with audit_actor(uid):
                                result = API._config_for_user(cfg, effective_uid)
                        elif method in ('get_deploy_history', 'get_external_deployment_queue', 'list_milestones',
                                        'list_milestone_overview', 'get_service_milestone_tree'):
                            # These endpoints only read deployment/milestone rows.
                            # Use a request-local API/config snapshot so they do
                            # not wait behind slow SSH, deploy, or config writes.
                            read_uid = str(effective_uid or uid)
                            read_cfg = copy.deepcopy(cfg)
                            global_cfg = dict(read_cfg.get('global') or {})
                            global_cfg['active_user_id'] = read_uid
                            read_cfg['global'] = global_cfg
                            read_api = copy.copy(API)
                            read_api._cfg = read_cfg
                            with audit_actor(uid):
                                if method == 'get_deploy_history':
                                    result = read_api.get_deploy_history(read_uid, read_cfg)
                                elif method == 'get_external_deployment_queue':
                                    limit = bound_args[1] if len(bound_args) > 1 else 40
                                    result = read_api.get_external_deployment_queue(read_uid, limit, read_cfg)
                                elif method == 'get_service_milestone_tree':
                                    result = read_api.get_service_milestone_tree(*bound_args[:1], cfg=read_cfg)
                                else:
                                    result = getattr(read_api, method)(cfg=read_cfg)
                        elif method in ('get_sessions', 'get_upload_history', 'get_minio_xfer_history'):
                            result = fn(*bound_args, base_cfg=cfg)
                        elif method == 'analyze_deployment':
                            with audit_actor(uid):
                                result = copy.copy(API).analyze_deployment(args[0] if args else '', uid)
                        elif method == 'delete_deploy_history':
                            # The history manager serializes writes and the database
                            # transaction locks only the selected deployment rows.
                            with audit_actor(uid):
                                result = API.delete_deploy_history(args[0] if args else None, user_id=uid, cfg=cfg)
                        elif method == 'query_terminal_business_logs':
                            with audit_actor(uid):
                                result = fn(*bound_args, base_cfg=cfg, cancelled=self._request_peer_closed,
                                            **({'on_event': log_event} if stream_logs else {}))
                        elif method in _WEB_SCOPED_CONFIG_METHODS:
                            with audit_actor(uid):
                                result = fn(*bound_args, base_cfg=cfg)
                        elif method in _WEB_INBOX_METHODS:
                            with audit_actor(uid):
                                result = fn(*bound_args)
                        elif method == 'sync_bastion_sessions':
                            # OCI still uses process-wide proxy settings. Reuse
                            # the request config while preserving that serialization.
                            with audit_actor(uid), _web_api_lock():
                                result = fn(*bound_args, base_cfg=cfg)
                        elif method in ('list_ops_alert_records', 'get_ops_alert_record'):
                            result = fn(*bound_args, base_cfg=cfg)
                        elif method in ('get_machine_pool_snapshots', 'get_machine_pool_settings', 'get_machine_pool_logs',
                                      'save_machine_pool_settings'):
                            with audit_actor(uid):
                                result = fn(*bound_args, base_cfg=cfg)
                        elif method in ('ssh_node_stats', 'ssh_swarm_snapshot', 'ssh_node_disk_top'):
                            with audit_actor(uid):
                                result = fn(*bound_args, base_cfg=cfg)
                        elif method in ('ssh_fs_paste', 'ssh_fs_properties'):
                            with audit_actor(uid):
                                result = fn(*bound_args)
                        elif method in ('get_scheduler_status', 'ssh_node_identity', 'ssh_stack_file', 'ssh_send', 'ssh_resize'):
                            result = fn(*bound_args)
                        elif method in ('ssh_connect', 'ssh_connect_direct'):
                            with _web_api_lock():
                                snapshot = copy.deepcopy(API._reload_cfg_with_prefs(uid, base_cfg=cfg))
                            with audit_actor(uid):
                                result = fn(*bound_args, runtime_cfg=snapshot)
                        elif method in ('ssh_put_file', 'ssh_fetch_file_direct'):
                            # Copy the authenticated user's runtime once, then
                            # release the global lock during network transfer.
                            with _web_api_lock():
                                snapshot = copy.deepcopy(API._reload_cfg_with_prefs(uid, base_cfg=cfg))
                            with audit_actor(uid):
                                if method == 'ssh_put_file':
                                    result = API._ssh_put_file_snapshot(snapshot, *bound_args)
                                else:
                                    result = API._ssh_fetch_file_direct_snapshot(snapshot, *bound_args)
                        elif method == 'ssl_cert_replace':
                            # Certificate deployment uses a per-request config and remote release lock.
                            with audit_actor(uid):
                                result = fn(*bound_args)
                        else:
                            with audit_actor(uid), _web_api_lock():
                                API._reload_cfg_with_prefs(uid, base_cfg=cfg)
                                result = fn(*bound_args)
                    finally:
                        API._log_context.value = old_log_context
                    if audit_desc:
                        audit_result = _web_audit_result(method, result)
                        err = ''
                        if audit_result in ('失败', '部分失败'):
                            err = str(result.get('error') or result.get('message') or '')
                        audit_detail = _web_audit_detail(method, bound_args, fn, err)
                        output_detail = _web_audit_output_detail(result)
                        if output_detail:
                            audit_detail += ' · ' + output_detail
                        _web_write_audit(
                            self, session, audit_desc[0], audit_desc[1],
                            audit_result, audit_detail,
                        )
                        audit_logged = True
                    if method == 'change_user_password' and isinstance(result, dict) and result.get('ok'):
                        target_uid = str(result.get('target_user_id') or '')
                        current_token = _web_token(self)
                        with _WEB_AUTH_LOCK:
                            for token_key, token_session in list(_WEB_SESSIONS.items()):
                                if str(token_session.get('user_id') or '') != target_uid:
                                    continue
                                if target_uid == uid and token_key == current_token:
                                    continue
                                _WEB_SESSIONS.pop(token_key, None)
                    if method == 'get_config' and isinstance(result, dict):
                        result = _web_scrub_config(result, effective_uid, is_admin)
                        result['_config_revision'] = API.config_revision(cfg)
                rpc_reply({'ok': True, 'result': result})
            except BusinessLogCancelled:
                self.close_connection = True
            except Exception as e:
                if audit_desc and not audit_logged:
                    _web_write_audit(
                        self, session, audit_desc[0], audit_desc[1], '失败',
                        _web_audit_detail(method, args, fn, str(e)),
                    )
                log_failure('web.rpc_error', e)
                rpc_reply({'ok': False, 'error': str(e), 'result': None, 'raise': True})
            return

        self._json(404, {'ok': False, 'error': 'not found'})

    def do_PATCH(self):
        self._handle_v1('PATCH')

    def do_DELETE(self):
        self._handle_v1('DELETE')

    def _handle_v1(self, method):
        path = urlparse(self.path).path
        if path == '/api/v1/storage/configs' or path == '/api/v1/files' or path.startswith('/api/v1/files/'):
            return self._handle_external_file_api(method, path)
        if method == 'GET' and path == '/api/v1/integrations/schema':
            return self._handle_external_schema()
        if path in ('/api/v1/deployments/publish', '/api/v1/machines/collect'):
            if method == 'POST':
                return self._handle_external_v1(path)
            return self._json(405, _external_api_envelope(
                405, {'error': '此接口只支持 POST'}, uuid.uuid4().hex))
        if re.fullmatch(r'/api/v1/deployments/[A-Za-z0-9_-]{1,100}/cancel', path):
            if method == 'POST':
                deploy_id = path.split('/')[-2]
                return self._handle_external_deployment_cancel(deploy_id)
            return self._json(405, _external_api_envelope(
                405, {'error': '终止接口只支持 POST'}, uuid.uuid4().hex))
        if re.fullmatch(r'/api/v1/deployments/[A-Za-z0-9_-]{1,100}', path):
            if method == 'GET':
                return self._handle_external_deployment_status(path.rsplit('/', 1)[-1])
            if method == 'DELETE':
                return self._handle_external_deployment_cancel(path.rsplit('/', 1)[-1])
            return self._json(405, _external_api_envelope(
                405, {'error': '部署接口只支持 GET 查询或 DELETE 终止'}, uuid.uuid4().hex))
        if path.startswith('/api/v1/deployments/'):
            return self._json(404, _external_api_envelope(
                404, {'error': '部署结果接口不存在'}, uuid.uuid4().hex))
        if not path.startswith('/api/v1/'):
            return self._json(404, {'ok': False, 'error': '接口不存在'})
        assistant = path == '/api/v1/assistant' and method == 'POST'
        testing = path.startswith('/api/v1/api-test/')
        try:
            if assistant or testing:
                self._pool_snapshot_read = True
            session = _web_session(self)
            if not session:
                return self._json(401, {'ok': False, 'error': '请先登录'})
            body = {}
            if method in ('POST', 'PATCH'):
                length = int(self.headers.get('Content-Length') or 0)
                # Allow bounded JSON document/file envelopes only for the tester.
                maximum = 16 * 1024 * 1024 if testing else 1_048_576
                if length < 0 or length > maximum:
                    return self._json(413, {'ok': False, 'error': '请求过大'})
                if length:
                    if self.headers.get_content_type() != 'application/json':
                        return self._json(415, {'ok': False, 'error': '请提交 JSON'})
                    body = json.loads(self._read_body())
                    if not isinstance(body, dict):
                        raise ValueError('请求体必须是对象')
            from backend.http_api import ResourceAPI
            from main import app_storage
            from mysql_storage import audit_actor
            uid = session['user_id']
            store = app_storage()
            if not callable(getattr(store, 'save_machine_sample', None)):
                return self._json(503, {'ok': False, 'error': '业务存储不可用'})
            previous = getattr(API._log_context, 'value', None)
            API._log_context.value = _web_log_context(self, session)
            try:
                # These routes use their own SQL transactions and only consult
                # the request's configuration when checking permissions.
                direct_read = testing or assistant or method == 'GET' and (
                    path in ('/api/v1/alerts', '/api/v1/operations/events', '/api/v1/jobs', '/api/v1/machines/samples')
                    or path.startswith('/api/v1/jobs/')
                    or path in ('/api/v1/integrations/apps', '/api/v1/integrations/calls')
                    or path == '/api/v1/integrations/docs'
                    or re.fullmatch(r'/api/v1/machines/[0-9]+/samples', path)
                )
                with audit_actor(uid), (nullcontext() if direct_read else _web_api_lock()):
                    cfg = _web_request_config(self)
                    admin = _web_is_admin(cfg, uid)
                    service = ResourceAPI(API, store, uid, admin,
                                          lambda menu, action: _web_has_action(cfg, uid, menu, action),
                                          config=cfg if testing or assistant or method == 'GET' else None)
                    if testing:
                        service.platform_host = self.headers.get('Host', '')
                        service.audit_test = lambda action, result, detail: _web_write_audit(
                            self, session, '接口测试', action, result, detail)
                    data = service.route(method, self.path, body)
            finally:
                API._log_context.value = previous
            if data.get('ok') is False:
                return self._json(409, data)
            created = method == 'POST' and not assistant and (not testing or path == '/api/v1/api-test/projects')
            return self._json(201 if created else 200, {'ok': True, **data})
        except PermissionError as exc:
            return self._json(403, {'ok': False, 'error': str(exc)})
        except LookupError:
            return self._json(404, {'ok': False, 'error': '资源或接口不存在'})
        except (ValueError, TypeError) as exc:
            return self._json(400, {'ok': False, 'error': str(exc)})
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as exc:
            log_failure('web.request_error', exc)
            return self._json(500, {'ok': False, 'error': '业务操作失败'})

    def _handle_public_api_docs_schema(self):
        """Public, secret-free parameter catalog used by the anonymous API docs."""
        try:
            from backend.external_api import ExternalAPIStore, _service_names
            if not ExternalAPIStore.docs_enabled(__import__('main').app_storage()):
                return self._json(404, {'ok': False, 'error': 'API 文档未开放'})
            cfg = API._cfg_mgr.load(with_monitor_history=False) or {}
            regions = cfg.get('regions') if isinstance(cfg.get('regions'), dict) else {}
            deploy = cfg.get('deploy') if isinstance(cfg.get('deploy'), dict) else {}
            upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
            stores = upload.get('minio_configs') if isinstance(upload.get('minio_configs'), dict) else {}
            machine_roles = sorted({str(machine.get('role') or '').strip()
                                    for region in regions.values() if isinstance(region, dict)
                                    for machine in (region.get('machines') or []) if isinstance(machine, dict)
                                    and str(machine.get('role') or '').strip()})
            return self._json(200, {
                'ok': True,
                'regions': [{'code': str(code), 'name': str((item or {}).get('name') or code)}
                            for code, item in regions.items() if isinstance(item, dict)],
                'services': [{'code': str(code), 'name': str(code)}
                             for code in _service_names(deploy.get('services'))],
                'storage_business_ids': [
                    {'code': str(code), 'name': str((item or {}).get('name') or code)}
                    for code, item in stores.items() if isinstance(item, dict)],
                'machine_roles': machine_roles,
                'package_suffix': str(deploy.get('pkg_suffix') or '-prod'),
            })
        except Exception as exc:
            log_failure('external_api.public_docs_schema_failed', exc)
            return self._json(500, {'ok': False, 'error': '读取公开接口参数失败'})

    def _read_external_multipart(self, length, *, max_bytes=1_073_741_824):
        """Stream a single multipart file part to a temporary file without buffering it all."""
        import email.message
        import email.parser
        import tempfile

        if length <= 0:
            raise ValueError('multipart 请求体为空')
        if length > max_bytes:
            raise OverflowError('上传文件超过 1 GiB 限制')
        boundary = self.headers.get_boundary()
        if not boundary or len(boundary) > 200:
            raise ValueError('multipart boundary 无效')
        boundary_bytes = boundary.encode('ascii', errors='strict')
        opening = b'--' + boundary_bytes + b'\r\n'
        remaining = int(length)

        def read_line(limit=16384):
            nonlocal remaining
            line = self.rfile.readline(min(limit + 1, remaining + 1))
            remaining -= len(line)
            if not line or len(line) > limit:
                raise ValueError('multipart 头部不完整或过长')
            return line

        if read_line(4096) != opening:
            raise ValueError('multipart 起始 boundary 无效')
        parsed_fields = {}
        file_path = ''
        original_name = ''
        file_size = 0
        output = None
        delimiter = b'\r\n--' + boundary_bytes
        buffered = bytearray()

        def refill(minimum=1):
            nonlocal remaining
            while len(buffered) < minimum and remaining > 0:
                block = self.rfile.read(min(65536, remaining))
                if not block:
                    break
                remaining -= len(block)
                buffered.extend(block)

        def read_buffered_line(limit=8192):
            while b'\n' not in buffered and remaining > 0:
                refill(len(buffered) + 1)
            index = buffered.find(b'\n')
            if index < 0 or index + 1 > limit:
                raise ValueError('multipart 头部不完整或过长')
            line = bytes(buffered[:index + 1])
            del buffered[:index + 1]
            return line

        try:
            while True:
                header_lines = []
                header_size = 0
                while True:
                    line = read_buffered_line(8192)
                    header_size += len(line)
                    if header_size > 16384:
                        raise ValueError('multipart part 头部过长')
                    if line == b'\r\n':
                        break
                    header_lines.append(line.decode('latin-1').rstrip('\r\n'))
                header_msg = email.parser.Parser().parsestr('\n'.join(header_lines))
                disposition = email.message.Message()
                disposition['Content-Disposition'] = header_msg.get('Content-Disposition', '')
                field_name = str(disposition.get_param('name', header='content-disposition') or '')
                part_filename = disposition.get_filename()
                is_file = field_name == 'file' or part_filename is not None
                if is_file:
                    if field_name != 'file':
                        raise ValueError('文件流字段名必须是 file')
                    if file_path:
                        raise ValueError('每次只能上传一个文件')
                    raw_name = str(part_filename or parsed_fields.get('file_name') or 'upload.bin')
                    raw_name = raw_name.replace('\\', '/').rsplit('/', 1)[-1]
                    original_name = re.sub(r'[^\w.()+ -]+', '_', raw_name, flags=re.UNICODE)[:180].strip(' .') or 'upload.bin'
                    fd, file_path = tempfile.mkstemp(prefix='cdp_api_upload_')
                    output = os.fdopen(fd, 'wb')
                    text_buffer = None
                else:
                    output = None
                    text_buffer = bytearray()

                while True:
                    index = buffered.find(delimiter)
                    if index >= 0:
                        chunk = bytes(buffered[:index])
                        del buffered[:index + len(delimiter)]
                        if output:
                            output.write(chunk)
                            file_size += len(chunk)
                        else:
                            if len(text_buffer) + len(chunk) > 8192:
                                raise ValueError('multipart 文本字段超过 8 KiB')
                            text_buffer.extend(chunk)
                        break
                    keep = len(delimiter) - 1
                    if len(buffered) > keep:
                        chunk = bytes(buffered[:-keep])
                        del buffered[:-keep]
                        if output:
                            output.write(chunk)
                            file_size += len(chunk)
                        else:
                            if len(text_buffer) + len(chunk) > 8192:
                                raise ValueError('multipart 文本字段超过 8 KiB')
                            text_buffer.extend(chunk)
                    if remaining <= 0:
                        raise ValueError('multipart 请求体在结束 boundary 前结束')
                    refill(len(buffered) + 1)
                if output:
                    output.close()
                    output = None
                else:
                    parsed_fields[field_name] = bytes(text_buffer).decode('utf-8', errors='replace').strip()
                refill(2)
                ending = bytes(buffered[:2])
                if ending == b'--':
                    del buffered[:2]
                    refill(2)
                    if buffered[:2] == b'\r\n':
                        del buffered[:2]
                    break
                if ending == b'\r\n':
                    del buffered[:2]
                    continue
                raise ValueError('multipart boundary 结束符无效')
            if not file_path:
                raise ValueError('multipart 请求缺少 file 文件流')
            if file_size <= 0:
                raise ValueError('不能上传空文件')
            name_override = str(parsed_fields.get('file_name') or '').strip()
            if name_override:
                if len(name_override) > 180 or '/' in name_override or '\\' in name_override or '\x00' in name_override:
                    raise ValueError('file_name 必须是 1–180 字符的文件名，不能包含路径')
                original_name = re.sub(r'[^\w.()+ -]+', '_', name_override, flags=re.UNICODE).strip(' .') or original_name
            buffered.clear()
            while remaining > 0:
                block = self.rfile.read(min(65536, remaining))
                if not block:
                    break
                remaining -= len(block)
            return parsed_fields, file_path, original_name, file_size
        except Exception:
            if output and not output.closed:
                try:
                    output.close()
                except OSError:
                    pass
            if file_path:
                try:
                    os.remove(file_path)
                except OSError:
                    pass
            raise

    def _handle_external_file_api(self, method, path):
        """App-scoped object storage APIs and file records for external clients."""
        from datetime import datetime
        from urllib.parse import parse_qs, quote
        from backend.external_api import ExternalAPIStore, _bounded, _now

        parts = [part for part in path.split('/') if part]
        if path == '/api/v1/files/upload' and method == 'POST':
            endpoint = 'files.upload'
        elif path == '/api/v1/files' and method == 'GET':
            endpoint = 'files.list'
        elif path == '/api/v1/storage/configs' and method == 'GET':
            endpoint = 'storage.configs'
        elif len(parts) == 4 and parts[:3] == ['api', 'v1', 'files'] and method == 'DELETE':
            endpoint = 'files.delete'
        else:
            return self._json(404, _external_api_envelope(
                404, {'error': '文件接口不存在'}, uuid.uuid4().hex))

        call_id = 'call_' + uuid.uuid4().hex[:18]
        rid = uuid.uuid4().hex
        started = time.perf_counter()
        started_at = now_app().isoformat(timespec='seconds')
        client_ip = str(self.client_address[0] if self.client_address else 'unknown')
        storage = None
        app = None
        validations = []
        request_doc = {'content_type': self.headers.get_content_type() or ''}
        temp_file = ''
        
        def finish(code, payload, result_status=None):
            status = result_status or ('success' if code < 400 else 'failed')
            envelope = _external_api_envelope(code, payload, rid)
            if storage is not None:
                try:
                    ExternalAPIStore.write_call(storage, {
                        'id': call_id, 'request_id': rid, 'app_id': (app or {}).get('id', ''),
                        'app_name': (app or {}).get('name', '未识别应用'),
                        'owner_user_id': (app or {}).get('owner_user_id', ''),
                        'endpoint': endpoint, 'method': method, 'caller_ip': client_ip,
                        'user_agent': str(self.headers.get('User-Agent') or '')[:300],
                        'started_at': started_at, 'completed_at': _now(),
                        'duration_ms': int(round((time.perf_counter() - started) * 1000)),
                        'http_status': int(code), 'status': status, 'validation': validations,
                        'request': _bounded(request_doc), 'response': _bounded(envelope),
                    })
                    if app:
                        ExternalAPIStore.touch_app(storage, app.get('id'))
                except Exception as exc:
                    log_failure('external_api.trace_write_failed', exc)
            return self._json(code, envelope)

        try:
            from main import app_storage
            storage = app_storage()
            app = ExternalAPIStore.authenticate(storage, self.headers.get('Authorization') or '')
            validations.append({'name': '接口密钥', 'ok': bool(app),
                                'message': '已识别应用密钥' if app else 'Bearer 密钥缺失、无效或已停用'})
            if not app:
                self.close_connection = True
                return finish(401, {'error': '接口认证失败'}, 'unauthorized')
            validations.append({'name': '应用状态', 'ok': True, 'message': app.get('name') or app.get('id')})
            endpoint_caps = set(app.get('endpoints') or [])
            allowed_files = set(app.get('allowed_storage_business_ids') or [])
            allowed_publish = set(app.get('allowed_publish_storage_business_ids') or [])
            if (endpoint == 'storage.configs'
                    and not (('files' in endpoint_caps and allowed_files)
                             or ('publish' in endpoint_caps and allowed_publish))):
                validations.append({'name': '接口能力', 'ok': False, 'message': '此应用未授权任何存储业务标识'})
                return finish(403, {'error': '此应用未授权任何存储业务标识'})
            if endpoint != 'storage.configs' and 'files' not in endpoint_caps:
                validations.append({'name': '接口能力', 'ok': False, 'message': '此应用未启用文件接口'})
                self.close_connection = True
                return finish(403, {'error': '此应用未启用文件接口能力'})
            if not ExternalAPIStore.rate_allowed(app.get('id'), client_ip, app.get('rate_limit_per_minute', 0)):
                validations.append({'name': '频率限制', 'ok': False,
                                    'message': f"已达到应用配置的每分钟 {app.get('rate_limit_per_minute')} 次上限"})
                self.close_connection = method == 'POST'
                return finish(429, {'error': '请求过于频繁，请稍后重试'})
            uid = str(app.get('owner_user_id') or '')
            base_cfg = API._cfg_mgr.load(with_monitor_history=False) or {}
            owner = _web_user(base_cfg, uid)
            if not owner or owner.get('enabled') is False:
                validations.append({'name': '执行账号', 'ok': False, 'message': '应用绑定账号不存在或已停用'})
                return finish(403, {'error': '应用执行账号不可用'})
            if not any(_web_has_menu(base_cfg, uid, menu) for menu in ('upload', 'config')):
                validations.append({'name': '文件权限', 'ok': False, 'message': '应用执行账号已无文件与存储配置权限'})
                return finish(403, {'error': '应用执行账号缺少文件与存储配置权限'})
            user_cfg = API._reload_cfg_with_prefs(uid, base_cfg=base_cfg)
            upload = user_cfg.get('upload') if isinstance(user_cfg.get('upload'), dict) else {}
            stores = upload.get('minio_configs') if isinstance(upload.get('minio_configs'), dict) else {}
            authorized = allowed_files
            if endpoint == 'storage.configs':
                authorized = allowed_files | allowed_publish
                rows = [{'business_id': str(code), 'name': str((item or {}).get('name') or code),
                         'bucket': str((item or {}).get('bucket') or ''),
                         'endpoint': str((item or {}).get('endpoint') or '')}
                        for code, item in stores.items() if code in authorized and isinstance(item, dict)]
                validations.append({'name': '存储配置', 'ok': bool(rows), 'message': f'{len(rows)} 个应用授权存储业务标识'})
                return finish(200, {'items': rows, 'total': len(rows)})
            if endpoint == 'files.list':
                query = parse_qs(urlparse(self.path).query)
                business_id = str((query.get('business_id') or query.get('storage_business_id') or [''])[0]).strip()
                try:
                    limit = max(1, min(500, int((query.get('limit') or ['100'])[0])))
                except (TypeError, ValueError):
                    raise ValueError('limit 必须是 1–500 的整数')
                if business_id and business_id not in authorized:
                    raise PermissionError('business_id 不在此应用授权范围内')
                rows = ExternalAPIStore.files(storage, app.get('id'), business_id=business_id, limit=limit)
                request_doc['query'] = {'business_id': business_id, 'limit': limit}
                validations.append({'name': '应用隔离', 'ok': True, 'message': '只返回当前应用上传的文件记录'})
                return finish(200, {'items': rows, 'total': len(rows)})
            if endpoint == 'files.delete':
                file_id = parts[3]
                row = ExternalAPIStore.get_file(storage, app.get('id'), file_id)
                if not row:
                    raise LookupError('文件记录不存在或不属于此应用')
                business_id = str(row.get('business_id') or '')
                if business_id not in authorized or business_id not in stores:
                    raise PermissionError('文件存储业务标识不在应用当前授权范围内')
                result = API._minio_mgr.delete_object(
                    user_cfg, business_id, row.get('object_key') or '',
                    bucket_override=str(row.get('bucket') or ''))
                if not result.get('ok'):
                    validations.append({'name': '对象删除', 'ok': False, 'message': str(result.get('error') or 'MinIO 删除失败')[:400]})
                    return finish(502, {'error': str(result.get('error') or 'MinIO 删除失败')[:500]})
                ExternalAPIStore.delete_file_record(storage, app.get('id'), file_id)
                validations.append({'name': '对象删除', 'ok': True, 'message': '对象与文件记录均已删除'})
                return finish(200, {'record_id': file_id, 'deleted': True, 'status': 'deleted'})

            length = int(self.headers.get('Content-Length') or 0)
            request_doc['bytes'] = length
            if self.headers.get_content_type() != 'multipart/form-data':
                self.close_connection = True
                return finish(415, {'error': '上传请使用 multipart/form-data，文件字段名为 file'})
            fields, temp_file, file_name, file_size = self._read_external_multipart(length)
            request_doc.update({'fields': {key: value for key, value in fields.items() if key != 'file'},
                                'file_name': file_name, 'file_size': file_size})
            business_id = str(fields.get('business_id') or fields.get('storage_business_id') or '').strip()
            if not business_id:
                raise ValueError('business_id 为必填存储业务标识')
            if business_id not in authorized:
                raise PermissionError('business_id 不在此应用授权范围内')
            store_cfg = stores.get(business_id)
            if not isinstance(store_cfg, dict):
                raise ValueError('存储业务标识不存在或配置已删除')
            bucket = str(store_cfg.get('bucket') or '').strip()
            if not bucket:
                raise ValueError('所选存储配置未设置 bucket')
            record_id = 'file_' + uuid.uuid4().hex[:20]
            object_name = quote(file_name, safe='._-()')
            object_key = f"external-api/{app.get('id')}/{record_id}/{object_name}"
            result = API._minio_mgr.upload(user_cfg, business_id, temp_file,
                                           remote_dir='', bucket_override=bucket,
                                           object_key=object_key)
            if not result.get('ok'):
                validations.append({'name': 'MinIO 上传', 'ok': False, 'message': str(result.get('error') or '上传失败')[:400]})
                return finish(502, {'error': str(result.get('error') or 'MinIO 上传失败')[:500],
                                    'record_id': record_id, 'status': 'failed'})
            record = {
                'id': record_id, 'record_id': record_id, 'app_id': str(app.get('id') or ''),
                'app_name': str(app.get('name') or ''), 'business_id': business_id,
                'bucket': bucket, 'object_key': str(result.get('object') or object_key),
                'file_name': file_name, 'size': int(result.get('size') or file_size),
                'address': str(result.get('url') or ''), 'status': 'uploaded',
                'uploaded_at': _now(),
            }
            try:
                ExternalAPIStore.save_file(storage, record)
            except Exception:
                API._minio_mgr.delete_object(user_cfg, business_id, object_key,
                                             bucket_override=bucket)
                raise
            validations.extend([
                {'name': '存储业务标识', 'ok': True, 'message': business_id},
                {'name': '文件大小', 'ok': True, 'message': f'{file_size} bytes'},
                {'name': 'MinIO 上传', 'ok': True, 'message': '文件对象和应用文件记录已保存'},
            ])
            return finish(201, {'record_id': record_id, 'id': record_id, 'status': 'uploaded',
                                'file_name': file_name, 'size': record['size'],
                                'business_id': business_id, 'bucket': bucket,
                                'address': record['address']})
        except OverflowError as exc:
            validations.append({'name': '上传大小', 'ok': False, 'message': str(exc)})
            self.close_connection = True
            return finish(413, {'error': str(exc)})
        except LookupError as exc:
            validations.append({'name': '文件记录', 'ok': False, 'message': str(exc)})
            return finish(404, {'error': str(exc)})
        except PermissionError as exc:
            validations.append({'name': '权限校验', 'ok': False, 'message': str(exc)})
            return finish(403, {'error': str(exc)})
        except (ValueError, TypeError) as exc:
            validations.append({'name': '参数校验', 'ok': False, 'message': str(exc)[:400]})
            if endpoint == 'files.upload':
                self.close_connection = True
            return finish(400, {'error': str(exc)[:500]})
        except Exception as exc:
            validations.append({'name': '服务执行', 'ok': False, 'message': f'{type(exc).__name__}: {str(exc)[:400]}'})
            log_failure('external_api.file_call_failed', exc)
            return finish(500, {'error': '文件操作失败'})
        finally:
            if temp_file:
                try:
                    os.remove(temp_file)
                except OSError:
                    pass

    def _handle_external_schema(self):
        """Return only the authenticated application's current, permitted API enums."""
        from datetime import datetime
        from backend.external_api import ExternalAPIStore, _bounded, _now, _service_names
        ip = str(self.client_address[0] if self.client_address else 'unknown')
        call_id = 'call_' + uuid.uuid4().hex[:18]
        rid = uuid.uuid4().hex
        started = time.perf_counter()
        started_at = now_app().isoformat(timespec='seconds')
        storage = None
        app = None
        validations = []

        def finish(code, payload, result_status=None):
            status = result_status or ('success' if code < 400 else 'failed')
            envelope = _external_api_envelope(code, payload, rid)
            if storage is not None:
                try:
                    ExternalAPIStore.write_call(storage, {
                        'id': call_id, 'request_id': rid, 'app_id': (app or {}).get('id', ''),
                        'app_name': (app or {}).get('name', '未识别应用'),
                        'owner_user_id': (app or {}).get('owner_user_id', ''),
                        'endpoint': 'integrations.schema', 'method': 'GET', 'caller_ip': ip,
                        'user_agent': str(self.headers.get('User-Agent') or '')[:300],
                        'started_at': started_at, 'completed_at': _now(),
                        'duration_ms': int(round((time.perf_counter() - started) * 1000)),
                        'http_status': int(code), 'status': status, 'validation': validations,
                        'request': {'method': 'GET', 'path': '/api/v1/integrations/schema', 'query': {}},
                        'response': _bounded(envelope),
                    })
                    if app:
                        ExternalAPIStore.touch_app(storage, app.get('id'))
                except Exception as exc:
                    log_failure('external_api.trace_write_failed', exc)
            return self._json(code, envelope)

        try:
            app_api = API
            from main import app_storage
            storage = app_storage()
            app = ExternalAPIStore.authenticate(storage, self.headers.get('Authorization') or '')
            validations.append({'name': '接口密钥', 'ok': bool(app),
                                'message': '已识别应用密钥' if app else 'Bearer 密钥缺失、无效或已停用'})
            if not app:
                return finish(401, {'error': '请输入有效且已启用的应用 Bearer 密钥'}, 'unauthorized')
            validations.append({'name': '应用状态', 'ok': True, 'message': app.get('name') or app.get('id')})
            if not ExternalAPIStore.rate_allowed(app.get('id'), ip, app.get('rate_limit_per_minute', 0)):
                validations.append({'name': '频率限制', 'ok': False,
                                    'message': f"已达到应用配置的每分钟 {app.get('rate_limit_per_minute')} 次上限"})
                return finish(429, {'error': '请求过于频繁，请稍后重试'})
            base_cfg = app_api._cfg_mgr.load(with_monitor_history=False) or {}
            uid = str(app.get('owner_user_id') or '')
            owner = _web_user(base_cfg, uid)
            if not owner or owner.get('enabled') is False:
                validations.append({'name': '执行账号', 'ok': False, 'message': '应用绑定账号不存在或已停用'})
                return finish(403, {'error': '应用执行账号不可用'})
            cfg = app_api._reload_cfg_with_prefs(uid, base_cfg=base_cfg)
            configured_regions = cfg.get('regions') if isinstance(cfg.get('regions'), dict) else {}
            allowed_region_set = set(app.get('allowed_regions') or [])
            regions = [
                {'code': code, 'name': (value or {}).get('name') or code}
                for code, value in configured_regions.items()
                if code in allowed_region_set and isinstance(value, dict)
            ]
            endpoints = sorted(set(app.get('endpoints') or []) & {'publish', 'collect', 'files'})
            deploy = cfg.get('deploy') if isinstance(cfg.get('deploy'), dict) else {}
            configured_services = set(_service_names(deploy.get('services')))
            allowed_service_set = set(app.get('allowed_services') or [])
            services = ([{'code': code, 'name': code} for code in _service_names(deploy.get('services'))
                         if code in configured_services and code in allowed_service_set]
                        if 'publish' in endpoints else [])
            machine_roles = {'publish': {}, 'collect': {}}
            for region in regions:
                code = region['code']
                region_cfg = configured_regions.get(code) or {}
                if not isinstance(region_cfg, dict):
                    continue
                for machine in region_cfg.get('machines') or []:
                    if not isinstance(machine, dict):
                        continue
                    role = str(machine.get('role') or '').strip()
                    if not role or not app_api._bastion_can_access_machine(cfg, uid, code, role):
                        continue
                    if 'collect' in endpoints:
                        machine_roles['collect'].setdefault(code, []).append(role)
                    if 'publish' in endpoints and machine.get('deploy_role'):
                        machine_roles['publish'].setdefault(code, []).append(role)
            for endpoint in machine_roles:
                machine_roles[endpoint] = {region: list(dict.fromkeys(roles))
                                           for region, roles in machine_roles[endpoint].items()}
            upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
            minio_configs = upload.get('minio_configs') if isinstance(upload.get('minio_configs'), dict) else {}
            allowed_storage_ids = (set(app.get('allowed_storage_business_ids') or [])
                                   | set(app.get('allowed_publish_storage_business_ids') or []))
            result = {
                'application': {'name': app.get('name') or '', 'endpoints': endpoints},
                'regions': regions,
                'services': services,
                'machine_roles': machine_roles,
                'package_suffix': str(deploy.get('pkg_suffix') or '-prod'),
                'minio_codes': sorted(str(code) for code in minio_configs
                                      if str(code).strip() and (not allowed_storage_ids or code in allowed_storage_ids)),
                'storage_business_ids': [
                    {'code': str(code), 'name': str((item or {}).get('name') or code),
                     'bucket': str((item or {}).get('bucket') or '')}
                for code, item in minio_configs.items()
                    if isinstance(item, dict) and code in allowed_storage_ids],
            }
            validations.append({'name': '动态参数读取', 'ok': True,
                                'message': f"{len(regions)} 个大区 · {len(services)} 个服务 · 按执行账号权限过滤机器角色"})
            return finish(200, result)
        except Exception as exc:
            validations.append({'name': '动态参数读取', 'ok': False,
                                'message': f'{type(exc).__name__}: {str(exc)[:400]}'})
            log_failure('external_api.schema_failed', exc)
            return finish(500, {'error': '读取接口授权参数失败'})

    def _handle_external_deployment_status(self, deploy_id):
        """Return a deployment result owned by the authenticated API application."""
        from datetime import datetime
        from backend.external_api import ExternalAPIStore, _bounded, _now

        ip = str(self.client_address[0] if self.client_address else 'unknown')
        call_id = 'call_' + uuid.uuid4().hex[:18]
        request_id = uuid.uuid4().hex
        started = time.perf_counter()
        started_at = now_app().isoformat(timespec='seconds')
        storage = None
        app = None
        validations = []
        request_doc = {'method': 'GET', 'path': f'/api/v1/deployments/{deploy_id}', 'query': {}}

        def finish(http_status, data, result_status=None):
            envelope = _external_api_envelope(http_status, data, request_id)
            if storage is not None:
                try:
                    ExternalAPIStore.write_call(storage, {
                        'id': call_id, 'request_id': request_id,
                        'app_id': (app or {}).get('id', ''),
                        'app_name': (app or {}).get('name', '未识别应用'),
                        'owner_user_id': (app or {}).get('owner_user_id', ''),
                        'endpoint': 'deployments.status', 'method': 'GET', 'caller_ip': ip,
                        'user_agent': str(self.headers.get('User-Agent') or '')[:300],
                        'started_at': started_at, 'completed_at': _now(),
                        'duration_ms': int(round((time.perf_counter() - started) * 1000)),
                        'http_status': int(http_status),
                        'status': result_status or ('success' if http_status < 400 else 'failed'),
                        'validation': validations, 'request': request_doc,
                        'response': _bounded(envelope),
                    })
                    if app:
                        ExternalAPIStore.touch_app(storage, app.get('id'))
                except Exception as exc:
                    log_failure('external_api.trace_write_failed', exc)
            return self._json(http_status, envelope)

        try:
            from main import app_storage
            storage = app_storage()
            app = ExternalAPIStore.authenticate(storage, self.headers.get('Authorization') or '')
            validations.append({'name': '接口密钥', 'ok': bool(app),
                                'message': '已识别应用密钥' if app else 'Bearer 密钥缺失、无效或已停用'})
            if not app:
                return finish(401, {'error': '接口认证失败'}, 'unauthorized')
            validations.append({'name': '应用状态', 'ok': True,
                                'message': app.get('name') or app.get('id')})
            if 'publish' not in (app.get('endpoints') or []):
                validations.append({'name': '接口能力', 'ok': False,
                                    'message': '此应用未启用发布接口'})
                return finish(403, {'error': '此应用未启用发布接口能力'})
            if not ExternalAPIStore.rate_allowed(
                    app.get('id'), ip, app.get('rate_limit_per_minute', 0)):
                validations.append({'name': '频率限制', 'ok': False,
                                    'message': f"已达到应用配置的每分钟 {app.get('rate_limit_per_minute')} 次上限"})
                return finish(429, {'error': '请求过于频繁，请稍后重试'})
            deployment = ExternalAPIStore.deployment(storage, app.get('id'), deploy_id)
            if not deployment:
                batch_rows = ExternalAPIStore.deployments_for_batch(storage, app.get('id'), deploy_id)
                if not batch_rows:
                    validations.append({'name': '部署记录', 'ok': False,
                                        'message': '记录不存在或不属于当前应用'})
                    return finish(404, {'error': '部署记录不存在或不属于当前应用'})
                terminal = {'success', 'failed', 'cancelled'}
                states = [str(row.get('status') or 'running') for row in batch_rows]
                try:
                    batch_size = max(1, int(batch_rows[0].get('batch_size') or len(batch_rows)))
                except (TypeError, ValueError, OverflowError):
                    batch_size = max(1, len(batch_rows))
                batch_failures = batch_rows[0].get('batch_failures') or []
                batch_finalized = all(bool(row.get('batch_finalized')) for row in batch_rows)
                if any(state not in terminal for state in states) or not batch_finalized:
                    overall = 'running'
                elif len(batch_rows) < batch_size or batch_failures:
                    overall = 'partial'
                elif all(state == 'success' for state in states):
                    overall = 'success'
                elif all(state == 'cancelled' for state in states):
                    overall = 'cancelled'
                elif all(state == 'failed' for state in states):
                    overall = 'failed'
                else:
                    overall = 'partial'
                batch_items = []
                steps = []
                progress_values = []
                for row in batch_rows:
                    try:
                        item_progress = max(0, min(100, int(row.get('progress') or 0)))
                    except (TypeError, ValueError):
                        item_progress = 0
                    progress_values.append(100 if row.get('status') == 'success' else item_progress)
                    item_step = str(row.get('step') or '等待任务调度')
                    if row.get('status') == 'running':
                        steps.append(f"{row.get('region') or '—'}：{item_step}")
                    batch_items.append({
                        'record_id': str(row.get('deploy_id') or ''),
                        'deployment_id': str(row.get('deploy_id') or ''),
                        'region': str(row.get('region') or ''),
                        'service': str(row.get('service') or ''),
                        'version': str(row.get('version') or ''),
                        'machine_roles': list(row.get('machine_roles') or []),
                        'status': str(row.get('status') or 'running'),
                        'step': item_step, 'progress': item_progress,
                        'summary': str(row.get('summary') or '')[:500],
                    })
                data = {
                    'record_id': deploy_id, 'batch_id': deploy_id,
                    'status': overall,
                    'step': '；'.join(steps)[:1000] if steps else '所有大区任务已结束',
                    'progress': int(round(sum(progress_values) / max(1, len(progress_values)))),
                    'completed': min(batch_size,
                                     sum(1 for state in states if state in terminal) + len(batch_failures)),
                    'total': batch_size, 'deployments': batch_items,
                    'regions': list(batch_rows[0].get('batch_regions') or []),
                    'rejected_regions': batch_failures,
                    'partial_acceptance': bool(batch_failures),
                }
                validations.append({'name': '批量部署记录', 'ok': True,
                                    'message': f"{data['completed']}/{data['total']} 个大区已结束 · {overall}"})
                return finish(200, data)
            try:
                progress = max(0, min(100, int(deployment.get('progress') or 0)))
            except (TypeError, ValueError):
                progress = 0
            data = {
                'record_id': str(deployment.get('deploy_id') or deploy_id),
                'status': str(deployment.get('status') or 'running'),
                'step': str(deployment.get('step') or '等待任务调度'),
                'progress': progress,
            }
            validations.append({'name': '部署记录', 'ok': True,
                                'message': f"{data['status']} · {data['progress']}% · {data['step']}"})
            return finish(200, data)
        except Exception as exc:
            validations.append({'name': '结果查询', 'ok': False,
                                'message': f'{type(exc).__name__}: {str(exc)[:400]}'})
            log_failure('external_api.deployment_status_failed', exc)
            return finish(500, {'error': '查询部署结果失败'})

    def _handle_external_deployment_cancel(self, deploy_id):
        """Cancel one API deployment or every region in an API deployment batch."""
        from datetime import datetime
        from backend.external_api import ExternalAPIStore, _bounded, _now

        ip = str(self.client_address[0] if self.client_address else 'unknown')
        call_id = 'call_' + uuid.uuid4().hex[:18]
        request_id = uuid.uuid4().hex
        started = time.perf_counter()
        started_at = now_app().isoformat(timespec='seconds')
        storage = None
        app = None
        validations = []
        request_doc = {'method': str(self.command or 'DELETE').upper(),
                       'path': str(self.path or f'/api/v1/deployments/{deploy_id}').split('?', 1)[0],
                       'body': {}}

        def finish(http_status, data, result_status=None):
            envelope = _external_api_envelope(http_status, data, request_id)
            if storage is not None:
                try:
                    ExternalAPIStore.write_call(storage, {
                        'id': call_id, 'request_id': request_id,
                        'app_id': (app or {}).get('id', ''),
                        'app_name': (app or {}).get('name', '未识别应用'),
                        'owner_user_id': (app or {}).get('owner_user_id', ''),
                        'endpoint': 'deployments.cancel',
                        'method': str(self.command or 'DELETE').upper(),
                        'caller_ip': ip, 'user_agent': str(self.headers.get('User-Agent') or '')[:300],
                        'started_at': started_at, 'completed_at': _now(),
                        'duration_ms': int(round((time.perf_counter() - started) * 1000)),
                        'http_status': int(http_status),
                        'status': result_status or ('success' if http_status < 400 else 'failed'),
                        'validation': validations, 'request': request_doc,
                        'response': _bounded(envelope),
                    })
                    if app:
                        ExternalAPIStore.touch_app(storage, app.get('id'))
                except Exception as exc:
                    log_failure('external_api.trace_write_failed', exc)
            return self._json(http_status, envelope)

        try:
            from main import app_storage
            from mysql_storage import audit_actor
            storage = app_storage()
            app = ExternalAPIStore.authenticate(storage, self.headers.get('Authorization') or '')
            validations.append({'name': '接口密钥', 'ok': bool(app),
                                'message': '已识别应用密钥' if app else 'Bearer 密钥缺失、无效或已停用'})
            if not app:
                return finish(401, {'error': '接口认证失败'}, 'unauthorized')
            if 'publish' not in (app.get('endpoints') or []):
                validations.append({'name': '接口能力', 'ok': False, 'message': '此应用未启用发布接口'})
                return finish(403, {'error': '此应用未启用发布接口能力'})
            if not ExternalAPIStore.rate_allowed(
                    app.get('id'), ip, app.get('rate_limit_per_minute', 0)):
                validations.append({'name': '频率限制', 'ok': False,
                                    'message': f"已达到应用配置的每分钟 {app.get('rate_limit_per_minute')} 次上限"})
                return finish(429, {'error': '请求过于频繁，请稍后重试'})

            deployment = ExternalAPIStore.deployment(storage, app.get('id'), deploy_id)
            targets = [deployment] if deployment else ExternalAPIStore.deployments_for_batch(
                storage, app.get('id'), deploy_id)
            if not targets:
                validations.append({'name': '部署记录', 'ok': False,
                                    'message': '记录不存在或不属于当前应用'})
                return finish(404, {'error': '部署记录不存在或不属于当前应用'})

            uid = str(app.get('owner_user_id') or '')
            actor = {'source': 'External API', 'actor_id': uid,
                     'actor': f"{app.get('name')} (API)", 'request_id': request_id,
                     'client_ip': ip}
            results = []
            failures = []
            for row in targets:
                child_id = str(row.get('deploy_id') or '')
                if not child_id:
                    continue
                if str(row.get('status') or '') != 'running':
                    results.append({'record_id': child_id,
                                    'region': str(row.get('region') or ''),
                                    'status': str(row.get('status') or 'unknown'),
                                    'cancel_requested': False, 'already_finished': True})
                    continue
                previous = getattr(API._log_context, 'value', None)
                API._log_context.value = actor
                try:
                    with audit_actor(uid), _web_api_lock():
                        base_cfg = _web_request_config(self)
                        API._reload_cfg_with_prefs(uid, base_cfg=base_cfg)
                        result = API.cancel_deploy(child_id, user_id=uid)
                finally:
                    API._log_context.value = previous
                if not isinstance(result, dict) or not result.get('ok'):
                    message = str((result or {}).get('error') or '终止请求失败')[:400]
                    failures.append({'record_id': child_id,
                                     'region': str(row.get('region') or ''), 'error': message})
                    results.append({'record_id': child_id,
                                    'region': str(row.get('region') or ''),
                                    'status': 'failed', 'cancel_requested': False,
                                    'error': message})
                    continue
                terminal_status = {'ok': 'success', 'fail': 'failed', 'cancel': 'cancelled'}
                final_status = str(result.get('status') or '')
                cancel_requested = bool(result.get('live') or result.get('queued_cancelled')
                                        or result.get('stale') or final_status in ('cancel', 'cancelled'))
                results.append({'record_id': child_id,
                                'region': str(row.get('region') or ''),
                                'status': 'cancelling' if result.get('live') else terminal_status.get(final_status, final_status or 'cancelled'),
                                'cancel_requested': cancel_requested,
                                'queued_cancelled': bool(result.get('queued_cancelled')),
                                'already_finished': not bool(result.get('live')) and not bool(result.get('stale'))
                                                   and not bool(result.get('queued_cancelled'))
                                                   and not cancel_requested})

            if not results:
                validations.append({'name': '部署记录', 'ok': False, 'message': '没有可终止的部署任务'})
                return finish(404, {'error': '没有可终止的部署任务'})
            requested = any(item.get('cancel_requested') for item in results)
            validations.append({'name': '终止任务', 'ok': not failures,
                                'message': f'{sum(1 for item in results if item.get("cancel_requested"))} 个任务已受理终止'
                                           + (f'；{len(failures)} 个失败' if failures else '')})
            http_status = 409 if failures and len(failures) == len(results) else 200
            return finish(http_status, {
                'accepted': bool(requested), 'record_id': deploy_id,
                'cancel_requested': bool(requested), 'status': 'cancelling' if requested else 'finished',
                'deployments': results, 'failures': failures,
            }, 'partial' if failures else 'success')
        except Exception as exc:
            validations.append({'name': '终止任务', 'ok': False,
                                'message': f'{type(exc).__name__}: {str(exc)[:400]}'})
            log_failure('external_api.deployment_cancel_failed', exc)
            return finish(500, {'error': '终止部署任务失败'})

    def _handle_external_v1(self, path):
        """Bearer-key endpoints for service publishing and server resource collection."""
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit, unquote
        from backend.external_api import ExternalAPIStore, _bounded, _now, _service_names
        endpoint = 'deployments.publish' if path.endswith('/publish') else 'machines.collect'
        call_id = 'call_' + uuid.uuid4().hex[:18]
        rid = uuid.uuid4().hex
        started = time.perf_counter()
        client_ip = str(self.client_address[0] if self.client_address else 'unknown')
        app = None
        validations = []
        response = {}
        status, http_status = 'failed', 500
        temp_file = ''
        upload_meta = None

        def finish(code, payload, result_status=None):
            nonlocal status, http_status, response
            http_status = int(code)
            status = result_status or ('success' if code < 400 else 'failed')
            response = _external_api_envelope(code, payload, rid)
            record = {
                'id': call_id, 'request_id': rid, 'app_id': (app or {}).get('id', ''),
                'app_name': (app or {}).get('name', '未识别应用'), 'owner_user_id': (app or {}).get('owner_user_id', ''),
                'endpoint': endpoint, 'method': 'POST', 'caller_ip': client_ip,
                'user_agent': str(self.headers.get('User-Agent') or '')[:300],
                'started_at': started_at, 'completed_at': _now(),
                'duration_ms': int(round((time.perf_counter() - started) * 1000)),
                'http_status': http_status, 'status': status, 'validation': validations,
                'request': _bounded(request_doc), 'response': _bounded(response),
            }
            if storage is not None:
                try:
                    if not wrote_log:
                        ExternalAPIStore.write_call(storage, record)
                    else:
                        ExternalAPIStore.finish_call(storage, call_id, record)
                    if endpoint == 'deployments.publish' and code == 202 and isinstance(payload, dict) and payload.get('accepted'):
                        latest = ExternalAPIStore._deployment_call_changes(
                            ExternalAPIStore._load(storage), call_id, rid)
                        if latest.get('status') != 'running':
                            ExternalAPIStore.finish_call(storage, call_id, latest)
                            status = latest.get('status') or status
                    if app:
                        ExternalAPIStore.touch_app(storage, app.get('id'))
                except Exception as exc:
                    log_failure('external_api.trace_write_failed', exc)
            return self._json(http_status, response)

        from datetime import datetime
        started_at = now_app().isoformat(timespec='seconds')
        request_doc = {}
        storage = None
        wrote_log = False
        try:
            from main import app_storage
            storage = app_storage()
            if not callable(getattr(storage, 'load_runtime_state', None)):
                return self._json(503, _external_api_envelope(503, {'error': '接口凭据存储不可用'}, rid))
            app = ExternalAPIStore.authenticate(storage, self.headers.get('Authorization') or '')
            validations.append({'name': '接口密钥', 'ok': bool(app),
                                'message': '已识别应用密钥' if app else 'Bearer 密钥缺失、无效或已停用'})
            request_doc = {'content_type': self.headers.get_content_type() or '', 'body': {}}
            if app:
                validations.append({'name': '应用状态', 'ok': True, 'message': app.get('name') or app.get('id')})
            if not app:
                if not ExternalAPIStore.rate_allowed('unknown', client_ip):
                    self.close_connection = True
                    return self._json(429, _external_api_envelope(429, {'error': '来源 IP 调用过于频繁'}, rid))
                self.close_connection = True
                body_preview = {'unavailable': '未读取请求体'}
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    if 0 < length <= 1_048_576 and self.headers.get_content_type() == 'application/json':
                        raw_body = self._read_body()
                        try:
                            parsed_body = json.loads(raw_body.decode('utf-8'))
                            body_preview = {'body': _external_request_sanitized(parsed_body)}
                        except Exception:
                            body_preview = {'body': '[JSON 无法解析]', 'bytes': length}
                    else:
                        body_preview = {'content_type': self.headers.get_content_type() or '',
                                        'bytes': max(0, length)}
                except Exception:
                    pass
                request_doc = {'content_type': self.headers.get_content_type() or '', **body_preview}
                ExternalAPIStore.write_call(storage, {
                    'id': call_id, 'request_id': rid, 'app_id': '', 'app_name': '未识别应用',
                    'owner_user_id': '', 'endpoint': endpoint, 'method': 'POST', 'caller_ip': client_ip,
                    'user_agent': str(self.headers.get('User-Agent') or '')[:300], 'started_at': started_at,
                    'completed_at': _now(), 'duration_ms': int(round((time.perf_counter() - started) * 1000)),
                    'http_status': 401, 'status': 'unauthorized', 'validation': validations,
                    'request': request_doc,
                    'response': _external_api_envelope(401, {'error': '接口认证失败'}, rid),
                })
                wrote_log = True
                return finish(401, {'error': '接口认证失败'}, 'unauthorized')
            if not ExternalAPIStore.rate_allowed(app.get('id'), client_ip, app.get('rate_limit_per_minute', 0)):
                self.close_connection = True
                validations.append({'name': '频率限制', 'ok': False,
                                    'message': f"已达到应用配置的每分钟 {app.get('rate_limit_per_minute')} 次上限"})
                return finish(429, {'error': '请求过于频繁，请稍后重试'})
            length = int(self.headers.get('Content-Length') or 0)
            content_type = self.headers.get_content_type()
            if endpoint == 'deployments.publish' and content_type == 'multipart/form-data':
                if length <= 0 or length > 1_074_000_000:
                    self.close_connection = True
                    return finish(413 if length > 1_074_000_000 else 400,
                                  {'error': 'multipart 请求体为空或超过 1 GiB'})
                fields, temp_file, file_name, file_size = self._read_external_multipart(
                    length, max_bytes=1_074_000_000)
                body = dict(fields)
                if 'machine_roles' in body:
                    try:
                        body['machine_roles'] = json.loads(body['machine_roles'])
                    except Exception:
                        return finish(400, {'error': 'machine_roles 必须是 JSON 字符串数组'})
                if 'regions' in body and isinstance(body['regions'], str):
                    try:
                        body['regions'] = json.loads(body['regions'])
                    except Exception:
                        return finish(400, {'error': 'regions 必须是 JSON 字符串数组或对象数组'})
                upload_meta = {'file_path': temp_file, 'file_name': file_name, 'file_size': file_size}
                request_doc = {'content_type': content_type, 'bytes': length,
                               'fields': _external_request_sanitized(fields),
                               'file': {'file_name': file_name, 'file_size': file_size}}
            else:
                if length <= 0 or length > 1_048_576:
                    if length > 1_048_576:
                        self.close_connection = True
                    validations.append({'name': '请求大小', 'ok': False, 'message': 'JSON 请求体必填，最大 1 MiB'})
                    return finish(413 if length > 1_048_576 else 400, {'error': '请求体为空或超过 1 MiB'})
                raw_body = self._read_body()
                body = None
                parse_error = False
                try:
                    body = json.loads(raw_body.decode('utf-8'))
                except Exception:
                    parse_error = True
                if not parse_error:
                    request_doc = {'content_type': content_type or '',
                                   'body': _external_request_sanitized(body)}
                else:
                    request_doc = {'content_type': content_type or '',
                                   'body': '[JSON 无法解析]', 'bytes': len(raw_body)}
                if content_type != 'application/json':
                    validations.append({'name': 'Content-Type', 'ok': False,
                                        'message': 'JSON 请求必须为 application/json；文件流使用 multipart/form-data'})
                    return finish(415, {'error': '请提交 application/json，或使用 multipart/form-data 文件流'})
                if parse_error:
                    validations.append({'name': 'JSON 格式', 'ok': False, 'message': '请求体不是有效 UTF-8 JSON'})
                    return finish(400, {'error': '请求体不是有效 JSON'})
                if not isinstance(body, dict):
                    validations.append({'name': '请求结构', 'ok': False, 'message': 'JSON 顶层必须是对象'})
                    return finish(400, {'error': '请求体必须是 JSON 对象'})
            allowed_endpoint = 'publish' if endpoint == 'deployments.publish' else 'collect'
            if allowed_endpoint not in (app.get('endpoints') or []):
                validations.append({'name': '接口能力', 'ok': False, 'message': '此应用未启用该接口'})
                return finish(403, {'error': '此应用未启用该接口能力'})
            cfg = _web_request_config(self)
            uid = str(app.get('owner_user_id') or '')
            user = _web_user(cfg, uid)
            if not user or user.get('enabled') is False:
                validations.append({'name': '执行账号', 'ok': False, 'message': '应用绑定账号不存在或已停用'})
                return finish(403, {'error': '应用执行账号不可用'})
            if endpoint == 'deployments.publish':
                return self._external_publish(ExternalAPIStore, storage, app, cfg, body, request_doc,
                                              call_id, rid, validations, finish, upload_meta=upload_meta)
            return self._external_collect(ExternalAPIStore, storage, app, cfg, body, request_doc,
                                          call_id, rid, validations, finish)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            raise
        except (ValueError, TypeError) as exc:
            validations.append({'name': '参数校验', 'ok': False, 'message': str(exc)[:500]})
            if self.headers.get_content_type() == 'multipart/form-data':
                self.close_connection = True
            return finish(400, {'error': str(exc)[:500]})
        except OverflowError as exc:
            validations.append({'name': '请求大小', 'ok': False, 'message': str(exc)[:500]})
            self.close_connection = True
            return finish(413, {'error': str(exc)[:500]})
        except PermissionError as exc:
            validations.append({'name': '权限校验', 'ok': False, 'message': str(exc)[:500]})
            return finish(403, {'error': str(exc)[:500]})
        except Exception as exc:
            validations.append({'name': '服务执行', 'ok': False, 'message': f'{type(exc).__name__}: {str(exc)[:400]}'})
            log_failure('external_api.call_failed', exc)
            return finish(500, {'error': '服务执行失败', 'detail': str(exc)[:500]})
        finally:
            if temp_file:
                try:
                    os.remove(temp_file)
                except OSError:
                    pass

    def _external_publish(self, store_class, storage, app, base_cfg, body, request_doc,
                          call_id, request_id, validations, finish, upload_meta=None):
        from urllib.parse import urlsplit, quote
        from backend.external_api import _service_names
        from mysql_storage import audit_actor
        app_api = API
        uid = str(app.get('owner_user_id') or '').strip()
        actor = {'source': 'External API', 'actor_id': uid,
                 'actor': f"{app.get('name')} (API)", 'request_id': request_id,
                 'client_ip': str(self.client_address[0] if self.client_address else '')}

        def call_in_api_context(callback, *args, **kwargs):
            previous = getattr(app_api._log_context, 'value', None)
            app_api._log_context.value = actor
            try:
                with audit_actor(uid):
                    return callback(*args, **kwargs)
            finally:
                app_api._log_context.value = previous

        allowed_body_fields = {'file_url', 'business_id', 'region', 'regions', 'service', 'version', 'machine_roles'}
        unknown_fields = sorted(str(key) for key in body if key not in allowed_body_fields)
        if unknown_fields:
            raise ValueError('请求包含未知字段：' + '、'.join(unknown_fields))

        def text_param(name):
            value = body.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'{name} 为必填字符串')
            return value.strip()

        service = text_param('service')
        version = text_param('version')
        raw_regions = body.get('regions')
        raw_region = body.get('region')
        if raw_region not in (None, '') and raw_regions not in (None, ''):
            raise ValueError('region 与 regions 只能选择一种')
        if raw_regions in (None, ''):
            if not isinstance(raw_region, str) or not raw_region.strip():
                raise ValueError('region 或 regions 为必填')
            raw_regions = [raw_region.strip()]
        if not isinstance(raw_regions, list) or not raw_regions:
            raise ValueError('regions 必须是非空大区编码数组')
        common_roles = body.get('machine_roles')

        def normalize_roles(value, region_code):
            if not isinstance(value, list) or not value or any(
                    not isinstance(item, str) or not item.strip() for item in value):
                raise ValueError(f'{region_code} 的 machine_roles 必须是非空字符串数组')
            roles = [item.strip() for item in value]
            if len(set(roles)) != len(roles):
                raise ValueError(f'{region_code} 的 machine_roles 不能包含重复角色')
            return roles

        targets = []
        seen_regions = set()
        for item in raw_regions:
            if isinstance(item, str):
                region_code, override_roles = item.strip(), None
            elif isinstance(item, dict):
                unknown = sorted(str(key) for key in item if key not in {'region', 'machine_roles'})
                if unknown:
                    raise ValueError('regions 对象仅支持 region、machine_roles：' + '、'.join(unknown))
                region_code = str(item.get('region') or '').strip()
                override_roles = item.get('machine_roles')
            else:
                raise ValueError('regions 项必须是大区编码字符串或包含 region 的对象')
            if not region_code:
                raise ValueError('regions 中包含空大区编码')
            if region_code in seen_regions:
                raise ValueError(f'regions 不能重复：{region_code}')
            seen_regions.add(region_code)
            role_values = override_roles if override_roles is not None else common_roles
            targets.append({'region': region_code,
                            'roles': normalize_roles(role_values, region_code)})

        is_stream = isinstance(upload_meta, dict)
        package_url = ''
        business_id = ''
        file_name = str((upload_meta or {}).get('file_name') or '')
        file_size = int((upload_meta or {}).get('file_size') or 0)
        file_path = str((upload_meta or {}).get('file_path') or '')
        uploaded_object_key = ''
        uploaded_bucket = ''
        if is_stream:
            if 'file_url' in body:
                raise ValueError('file_url 与文件流只能选择一种')
            business_id = text_param('business_id')
            if not file_path or file_size <= 0:
                raise ValueError('multipart 请求缺少有效文件流')
        else:
            if 'business_id' in body:
                raise ValueError('business_id 只用于文件流发布')
            package_url = text_param('file_url')
            if len(package_url) > 4096:
                raise ValueError('file_url 最长 4096 个字符')
            parsed = urlsplit(package_url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('file_url 必须是有效的 http/https 地址，不能包含内嵌账号密码')

        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,159}', version):
            raise ValueError('version 必须为 1–160 字符的有效版本号')
        if not uid or not _web_has_action(base_cfg, uid, 'deploy', 'create'):
            validations.append({'name': '部署权限', 'ok': False, 'message': '应用执行账号当前没有部署创建权限'})
            return finish(403, {'error': '应用执行账号缺少部署创建权限'})

        configured_regions = base_cfg.get('regions') if isinstance(base_cfg.get('regions'), dict) else {}
        configured_services = _service_names((base_cfg.get('deploy') or {}).get('services'))
        if service not in configured_services:
            return finish(400, {'error': 'service 必须是系统中当前配置的发布服务编码'})
        for target in targets:
            region = target['region']
            if region not in configured_regions:
                return finish(400, {'error': f'{region} 不是系统中当前配置的大区编码'})
            if region not in (app.get('allowed_regions') or []):
                return finish(403, {'error': f'该应用密钥未授权大区 {region}'})
        if service not in (app.get('allowed_services') or []):
            return finish(403, {'error': '该应用密钥未授权此服务'})

        with _web_api_lock():
            user_cfg = app_api._reload_cfg_with_prefs(uid, base_cfg=base_cfg)
            user_regions = user_cfg.get('regions') if isinstance(user_cfg.get('regions'), dict) else {}
            for target in targets:
                region = target['region']
                region_cfg = user_regions.get(region)
                region_cfg = region_cfg if isinstance(region_cfg, dict) else {}
                region_machines = region_cfg.get('machines') if isinstance(region_cfg.get('machines'), list) else []
                machines_by_role = {
                    str(machine.get('role') or '').strip(): machine
                    for machine in region_machines
                    if isinstance(machine, dict) and str(machine.get('role') or '').strip()
                }
                roles = target['roles']
                allowed_roles = {
                    role for role, machine in machines_by_role.items()
                    if machine.get('deploy_role')
                    and app_api._bastion_can_access_machine(user_cfg, uid, region, role)
                }
                if any(role not in allowed_roles for role in roles):
                    validations.append({'name': '部署机器', 'ok': False,
                                        'message': f'{region} 的机器角色不存在或无权访问'})
                    return finish(403, {'error': f'{region} 的 machine_roles 不存在或未授权'})
                target.update(region_cfg=region_cfg, region_name=str(region_cfg.get('name') or region),
                              machines_by_role={role: machines_by_role[role] for role in roles})

            upload_cfg = user_cfg.get('upload') if isinstance(user_cfg.get('upload'), dict) else {}
            stores = upload_cfg.get('minio_configs') if isinstance(upload_cfg.get('minio_configs'), dict) else {}
            allowed_publish_stores = set(app.get('allowed_publish_storage_business_ids') or [])
            if is_stream:
                if business_id not in allowed_publish_stores:
                    return finish(403, {'error': 'business_id 不在应用授权的发布中转存储范围内'})
                if not any(_web_has_menu(base_cfg, uid, menu) for menu in ('upload', 'config')):
                    return finish(403, {'error': '应用执行账号缺少文件与存储配置权限'})
                store_cfg = stores.get(business_id)
                if not isinstance(store_cfg, dict) or not str(store_cfg.get('bucket') or '').strip():
                    return finish(400, {'error': '发布中转存储业务标识不存在或未配置 bucket'})

            owner_deploy = user_cfg.get('deploy') if isinstance(user_cfg.get('deploy'), dict) else {}
            if service not in _service_names(owner_deploy.get('services')):
                return finish(400, {'error': '应用执行账号配置中不存在该发布服务'})

        admin_users = [row for row in (base_cfg.get('users') or [])
                       if isinstance(row, dict) and row.get('enabled') is not False
                       and app_api._bastion_user_is_admin(base_cfg, str(row.get('id') or ''))]
        admin_users.sort(key=lambda row: (
            0 if str(row.get('login') or '').strip().lower() == 'admin' else 1,
            str(row.get('login') or row.get('id') or '').lower(),
        ))
        trusted_admin_sessions = {}
        for target in targets:
            region = target['region']
            region_cfg = target['region_cfg']
            for role in target['roles']:
                machine = target['machines_by_role'][role]
                if app_api._machine_conn_type(machine, region_cfg) == 'direct':
                    continue
                sid, _, session_error = app_api._resolve_machine_tunnel(
                    region, machine, cfg=user_cfg, user_id=uid)
                if sid:
                    continue
                applied = None
                session_errors = []
                for admin in admin_users:
                    admin_id = str(admin.get('id') or '')
                    request_result = call_in_api_context(
                        app_api.request_admin_bastion_for_deploy, region, role, uid, admin_id)
                    if request_result.get('ok') and isinstance(request_result.get('session'), dict):
                        candidate = dict(request_result['session'])
                        session_owner = str(candidate.get('owner_user_id') or candidate.get('applied_by_id') or '').strip()
                        if session_owner and session_owner != admin_id:
                            session_errors.append('管理员申请接口返回了其他账号的会话')
                            continue
                        applied = candidate
                        applied.setdefault('region', region)
                        applied.setdefault('role', role)
                        applied.setdefault('bastion_config_id', f'{region}:{role}')
                        applied.setdefault('applied_by_id', admin_id)
                        applied.setdefault('owner_user_id', admin_id)
                        applied.setdefault('session_ocid', applied.get('bastion_session_id') or applied.get('id') or '')
                        break
                    session_errors.append(str(request_result.get('error') or '管理员会话申请失败')[:240])
                if not applied:
                    detail = session_errors[-1] if session_errors else session_error
                    validations.append({'name': '管理员堡垒机会话', 'ok': False,
                                        'message': f'{region}/{role}: {detail or "未找到可用管理员账号"}'})
                    return finish(502, {'error': f'{region}/{role} 无有效堡垒机会话，管理员自动申请失败：{detail or "未找到可用管理员账号"}'})
                trusted_admin_sessions[f'{region}:{role}'] = applied

        if is_stream:
            bucket = str(store_cfg.get('bucket') or '').strip()
            uploaded_bucket = bucket
            uploaded_object_key = (
                f"external-api/{app.get('id')}/publish/{uuid.uuid4().hex}/"
                f"{quote(file_name, safe='._-()+')}"
            )
            uploaded = call_in_api_context(
                app_api._minio_mgr.upload, user_cfg, business_id, file_path,
                remote_dir='', bucket_override=bucket, object_key=uploaded_object_key,
            )
            if not uploaded.get('ok'):
                validations.append({'name': '发布包中转上传', 'ok': False,
                                    'message': str(uploaded.get('error') or 'MinIO 上传失败')[:400]})
                return finish(502, {'error': str(uploaded.get('error') or '发布包中转上传失败')[:500]})
            package_url = str(uploaded.get('url') or '')
            if not package_url:
                app_api._minio_mgr.delete_object(user_cfg, business_id, uploaded_object_key,
                                                 bucket_override=bucket)
                return finish(502, {'error': '中转存储上传成功，但没有返回可供部署读取的文件地址'})
            request_doc['uploaded_object'] = {
                'business_id': business_id, 'bucket': bucket, 'file_name': file_name,
                'file_size': file_size, 'object_key': uploaded_object_key,
            }

        validations.extend([
            {'name': '必填参数', 'ok': True, 'message': '成果物、regions、service、version、machine_roles 已填写'},
            {'name': '接口授权', 'ok': True,
             'message': f'{len(targets)} 个大区 / {service} 已在应用范围内'},
            {'name': '目标机器', 'ok': True,
             'message': '；'.join(f"{target['region']}：{', '.join(target['roles'])}" for target in targets)},
            {'name': '堡垒机会话', 'ok': True,
             'message': f'{len(trusted_admin_sessions)} 台由管理员自动申请，其余复用当前会话或直连'},
        ])
        batch_id = 'batch_' + uuid.uuid4().hex
        old_admin_sessions = getattr(app_api._external_api_deploy_context, 'admin_sessions', None)
        app_api._external_api_deploy_context.admin_sessions = trusted_admin_sessions
        started_deployments = []
        rejected_regions = []
        try:
            resource_keys = [(target['region'], service) for target in targets]
            with app_api._deploy_resource_lock:
                conflicts = [key for key in resource_keys
                             if key in app_api._deploy_resource_claims]
                if conflicts:
                    labels = '、'.join(f'{region_code}/{svc}' for region_code, svc in conflicts)
                    if uploaded_object_key:
                        try:
                            app_api._minio_mgr.delete_object(
                                user_cfg, business_id, uploaded_object_key,
                                bucket_override=uploaded_bucket,
                            )
                        except Exception:
                            pass
                    validations.append({'name': '并发部署检查', 'ok': False,
                                        'message': f'{labels} 已有部署任务正在运行或排队'})
                    return finish(409, {'error': f'{labels} 已有部署任务正在运行或排队'})
                for target in targets:
                    region = target['region']
                    try:
                        result = call_in_api_context(
                            app_api.deploy, region, {service: version}, target['roles'], '', '',
                            {service: package_url}, 'full', None, 0, {}, uid, {})
                    except Exception as exc:
                        log_failure('external_api.region_deploy_start_failed', exc)
                        rejected_regions.append({'region': region, 'error': str(exc)[:400]})
                        continue
                    if not isinstance(result, dict) or not result.get('ok'):
                        rejected_regions.append({
                            'region': region,
                            'error': str((result or {}).get('error') or '发布任务未能创建')[:400],
                        })
                        continue
                    deploy_id = str(result.get('deploy_id') or '')
                    if not deploy_id:
                        rejected_regions.append({'region': region, 'error': '发布任务未返回记录 ID'})
                        continue
                    store_class.register_deployment(
                        storage, deploy_id=deploy_id, app=app, call_id=call_id, request_id=request_id,
                        region=region, service=service, version=version, machine_roles=target['roles'],
                        business_id=business_id, file_name=file_name, batch_id=batch_id,
                        batch_size=len(targets), batch_regions=[item['region'] for item in targets],
                    )
                    started_deployments.append({
                        'record_id': deploy_id, 'deployment_id': deploy_id,
                        'region': region, 'region_name': target['region_name'],
                        'service': service, 'version': version,
                        'machine_roles': target['roles'], 'status': 'running',
                        'step': '等待任务调度', 'progress': 0,
                        'queued': bool(result.get('queued')),
                        'poll_url': f'/api/v1/deployments/{deploy_id}',
                        'cancel_url': f'/api/v1/deployments/{deploy_id}',
                    })
        finally:
            app_api._external_api_deploy_context.admin_sessions = old_admin_sessions

        if not started_deployments:
            if uploaded_object_key:
                try:
                    app_api._minio_mgr.delete_object(
                        user_cfg, business_id, uploaded_object_key,
                        bucket_override=uploaded_bucket,
                    )
                except Exception:
                    pass
            error = '；'.join(f"{row['region']}：{row['error']}" for row in rejected_regions)
            validations.append({'name': '发布任务校验', 'ok': False,
                                'message': error or '发布任务未能创建'})
            return finish(409, {'error': error or '发布任务未能创建',
                                'failed_regions': rejected_regions})

        store_class.finalize_deployment_batch(
            storage, app.get('id'), batch_id, failures=rejected_regions)
        validations.append({'name': '发布任务创建', 'ok': True,
                            'message': f'{len(started_deployments)} 个大区已进入后台发布队列'})
        record_id = started_deployments[0]['record_id'] if len(targets) == 1 else batch_id
        return finish(202, {
            'accepted': True, 'status': 'running',
            'record_id': record_id, 'deployment_id': record_id, 'batch_id': batch_id,
            'step': '等待任务调度', 'progress': 0,
            'region': started_deployments[0]['region'] if len(targets) == 1 else None,
            'regions': [target['region'] for target in targets],
            'service': service, 'version': version,
            'deployments': started_deployments,
            'rejected_regions': rejected_regions,
            'partial_acceptance': bool(rejected_regions),
            'queued': any(item['queued'] for item in started_deployments),
            'poll_url': f'/api/v1/deployments/{record_id}',
            'cancel_url': f'/api/v1/deployments/{record_id}',
        }, 'running')
    def _external_collect(self, store_class, storage, app, base_cfg, body, request_doc,
                          call_id, request_id, validations, finish):
        from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeout
        app_api = API
        from mysql_storage import audit_actor
        uid = str(app.get('owner_user_id') or '')
        allowed_body_fields = {'region', 'region_code', 'machine_roles', 'sections'}
        unknown_fields = sorted(str(key) for key in body if key not in allowed_body_fields)
        if unknown_fields:
            raise ValueError('请求包含未知字段：' + '、'.join(unknown_fields))
        region_values = []
        for key in ('region', 'region_code'):
            value = body.get(key)
            if value not in (None, ''):
                if not isinstance(value, str):
                    raise ValueError(f'{key} 必须是字符串')
                if value.strip():
                    region_values.append((key, value.strip()))
        if len({value for _, value in region_values}) > 1:
            raise ValueError('region 与 region_code 同时传入时必须相同')
        region = region_values[0][1] if region_values else ''
        if not region:
            validations.append({'name': '必填参数', 'ok': False, 'message': 'region 为必填'})
            return finish(400, {'error': 'region 为必填'})
        configured_regions = base_cfg.get('regions') if isinstance(base_cfg.get('regions'), dict) else {}
        if region not in configured_regions:
            validations.append({'name': '采集大区', 'ok': False, 'message': '大区编码不存在或已从系统配置移除'})
            return finish(400, {'error': 'region 必须是系统中当前配置的大区编码'})
        if region not in (app.get('allowed_regions') or []):
            validations.append({'name': '采集大区', 'ok': False, 'message': '该应用密钥未授权此大区'})
            return finish(403, {'error': '该应用密钥未授权此大区'})
        if not any(_web_has_menu(base_cfg, uid, menu) for menu in ('nodeboard', 'nodemon', 'monitoralerts', 'monitor')):
            validations.append({'name': '资源查看权限', 'ok': False, 'message': '应用执行账号当前没有节点资源查看权限'})
            return finish(403, {'error': '应用执行账号缺少节点资源查看权限'})
        sections = body.get('sections') if 'sections' in body else ['overview']
        if not isinstance(sections, list) or not sections:
            raise ValueError('sections 必须是非空数组；省略时默认 overview')
        allowed_sections = {'overview', 'disk', 'procs', 'docker', 'all', 'all_details'}
        if any(not isinstance(section, str) or not section.strip() for section in sections):
            raise ValueError('sections 必须只包含非空字符串')
        if len(sections) > 4:
            raise ValueError('sections 每次最多 4 项')
        sections = [section.strip().lower() for section in sections]
        if len(set(sections)) != len(sections):
            raise ValueError('sections 不能包含重复项目')
        if not sections or len(sections) > 4 or any(section not in allowed_sections for section in sections):
            raise ValueError('sections 可选 overview、disk、procs、docker、all、all_details；每次最多 4 项')
        with _web_api_lock():
            user_cfg = app_api._reload_cfg_with_prefs(uid, base_cfg=base_cfg)
            read_api = copy.copy(app_api)
            read_api._cfg = copy.deepcopy(user_cfg)
        user_regions = user_cfg.get('regions') if isinstance(user_cfg.get('regions'), dict) else {}
        region_cfg = user_regions.get(region)
        region_cfg = region_cfg if isinstance(region_cfg, dict) else {}
        region_machines = region_cfg.get('machines') if isinstance(region_cfg.get('machines'), list) else []
        all_roles = list(dict.fromkeys(
            str(machine.get('role') or '').strip() for machine in region_machines
            if isinstance(machine, dict) and str(machine.get('role') or '').strip() and
            read_api._bastion_can_access_machine(user_cfg, uid, region, str(machine.get('role') or ''))
        ))
        wanted = body.get('machine_roles')
        if wanted is not None:
            if (not isinstance(wanted, list) or not wanted or
                    any(not isinstance(item, str) or not item.strip() for item in wanted)):
                raise ValueError('machine_roles 必须为非空字符串数组，且不能包含空值')
            wanted = [item.strip() for item in wanted]
            if len(set(wanted)) != len(wanted):
                raise ValueError('machine_roles 不能包含重复角色')
            if not wanted or any(item not in all_roles for item in wanted):
                raise PermissionError('machine_roles 中包含不存在或未授权的目标')
            all_roles = wanted
        if not all_roles:
            return finish(403, {'error': '目标大区没有可访问的机器'})
        if len(all_roles) > 30:
            raise ValueError('单次最多采集 30 台服务器')
        region_machines = {str(machine.get('role') or ''): machine for machine in region_machines
                           if isinstance(machine, dict)}
        actor = {'source': 'External API', 'actor_id': uid,
                 'actor': f"{app.get('name')} (API)", 'request_id': request_id,
                 'client_ip': str(self.client_address[0] if self.client_address else '')}
        old_context = getattr(read_api._log_context, 'value', None)
        read_api._log_context.value = actor
        try:
            with audit_actor(uid):
                context = read_api._resolve_deploy_targets(region, all_roles, user_id=uid)
                targets = [region_machines[role] for role in all_roles if role in region_machines]
                cmd_jobs = [(machine, section) for machine in targets for section in sections]

                def collect(pair):
                    machine, section = pair
                    role = str(machine.get('role') or '')
                    command = read_api._ssh_mgr._node_stats_cmd(section)
                    raw = read_api._quick_shell_on_machine(region, machine, command, context,
                                                           step='external-api-resource', timeout=45,
                                                           interactive_root=False)
                    try:
                        from app_scheduler import AppScheduler
                        rows = AppScheduler._node_json_lines(raw.get('output') if raw.get('ok') else '')
                    except Exception:
                        rows = []
                        for line in str(raw.get('output') or '').splitlines():
                            try:
                                rows.append(json.loads(line))
                            except Exception:
                                continue
                    if not raw.get('ok') or not rows:
                        return {'region': region, 'role': role, 'section': section, 'ok': False,
                                'error': str(raw.get('error') or '未返回可解析的资源数据')[:500]}
                    stats = rows[-1]
                    if section in ('overview', 'all') and isinstance(stats, dict) and stats.get('mem_total') is not None:
                        sample_store = getattr(read_api, '_queue_store', None)
                        if sample_store:
                            try:
                                from app_scheduler import AppScheduler
                                sample_store.save_machine_sample(region, role, {
                                    key: AppScheduler._node_metric_value(stats, key)
                                    for key in ('cpu', 'mem', 'disk', 'swap', 'load1')
                                }, source='external_api')
                            except Exception:
                                pass
                    return {'region': region, 'role': role, 'section': section, 'ok': True,
                            'collected_at': raw.get('collected_at') or _now(), 'data': stats}

                results = []
                with ThreadPoolExecutor(max_workers=min(8, max(1, len(cmd_jobs))),
                                        thread_name_prefix='external-api-collect') as pool:
                    futures = [pool.submit(collect, pair) for pair in cmd_jobs]
                    try:
                        for future in as_completed(futures, timeout=240):
                            try:
                                results.append(future.result())
                            except Exception as exc:
                                results.append({'ok': False, 'error': str(exc)[:500]})
                    except FuturesTimeout:
                        for future in futures:
                            if not future.done():
                                future.cancel()
                                results.append({'ok': False, 'error': '采集超时'})
        finally:
            read_api._log_context.value = old_context
        ok_count = sum(1 for row in results if row.get('ok'))
        error_count = len(results) - ok_count
        validations.extend([
            {'name': '采集范围', 'ok': True, 'message': f'{region} · {len(targets)} 台 · {", ".join(sections)}'},
            {'name': 'SSH 采集', 'ok': error_count == 0, 'message': f'成功 {ok_count} 项，失败 {error_count} 项'},
        ])
        code = 200 if error_count == 0 else 207 if ok_count else 502
        return finish(code, {'region': region, 'requested': len(cmd_jobs), 'succeeded': ok_count,
                             'failed': error_count, 'items': results},
                      'success' if error_count == 0 else 'partial' if ok_count else 'failed')

    def _stage_upload_multipart(self):
        """Stream browser File → temp path (no base64 / no full-body JS heap)."""
        import re
        import tempfile
        import uuid
        from email.parser import BytesParser
        from email.policy import default as email_policy

        ctype = self.headers.get('Content-Type') or ''
        if 'multipart/form-data' not in ctype.lower():
            self._json(400, {'ok': False, 'error': '需要 multipart/form-data'})
            return

        length = int(self.headers.get('Content-Length') or 0)
        if length <= 0:
            self._json(400, {'ok': False, 'error': '空请求体'})
            return
        # 硬上限 8GB，防止异常 Content-Length
        if length > 8 * 1024 * 1024 * 1024:
            self._json(413, {'ok': False, 'error': '文件过大'})
            return

        name = 'upload.bin'
        uid = str((getattr(self, '_web_auth', None) or {}).get('user_id') or '').strip()
        stage_root = _web_user_stage_root(uid)
        try:
            os.makedirs(stage_root, exist_ok=True)
        except OSError as e:
            self._json(500, {'ok': False, 'error': f'无法创建临时目录: {e}'})
            return
        # 子目录隔离冲突，对象名始终用原始文件名
        dest_dir = os.path.join(stage_root, uuid.uuid4().hex)
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as e:
            self._json(500, {'ok': False, 'error': f'无法创建临时目录: {e}'})
            return
        dest = os.path.join(dest_dir, 'pending.bin')
        size = 0

        # Prefer cgi streaming when available (Python < 3.13)
        item = None
        try:
            import cgi  # type: ignore
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={
                    'REQUEST_METHOD': 'POST',
                    'CONTENT_TYPE': ctype,
                    'CONTENT_LENGTH': str(length),
                },
                keep_blank_values=True,
            )
            if 'file' in form:
                item = form['file']
            else:
                for key in form.keys():
                    cand = form[key]
                    if getattr(cand, 'filename', None) or getattr(cand, 'file', None):
                        item = cand
                        break
            if isinstance(item, list):
                item = item[0] if item else None
        except Exception:
            item = None

        try:
            if item is not None:
                raw_name = getattr(item, 'filename', None) or 'upload.bin'
                name = os.path.basename(str(raw_name).strip()) or 'upload.bin'
                name = re.sub(r'[^\w.\-()+ ]+', '_', name)[:180] or 'upload.bin'
                dest = os.path.join(dest_dir, name)
                src = getattr(item, 'file', None)
                if src is None:
                    data = item.value if hasattr(item, 'value') else b''
                    if isinstance(data, str):
                        data = data.encode('utf-8', errors='replace')
                    with open(dest, 'wb') as out:
                        out.write(data or b'')
                    size = len(data or b'')
                else:
                    with open(dest, 'wb') as out:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            out.write(chunk)
                            size += len(chunk)
            else:
                # Fallback: read body once then email parser (no cgi)
                body = self.rfile.read(length)
                msg = BytesParser(policy=email_policy).parsebytes(
                    f'Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n'.encode('utf-8') + body
                )
                part = None
                if msg.is_multipart():
                    for p in msg.iter_parts():
                        cd = p.get('Content-Disposition', '')
                        if 'filename=' in cd or p.get_filename():
                            part = p
                            break
                    if part is None:
                        for p in msg.iter_parts():
                            if p.get_content_disposition() == 'form-data':
                                part = p
                                break
                if part is None:
                    self._json(400, {'ok': False, 'error': '未收到文件字段'})
                    return
                raw_name = part.get_filename() or 'upload.bin'
                name = os.path.basename(str(raw_name).strip()) or 'upload.bin'
                name = re.sub(r'[^\w.\-()+ ]+', '_', name)[:180] or 'upload.bin'
                dest = os.path.join(dest_dir, name)
                payload = part.get_payload(decode=True)
                if payload is None:
                    payload = b''
                elif isinstance(payload, str):
                    payload = payload.encode('utf-8', errors='replace')
                with open(dest, 'wb') as out:
                    out.write(payload)
                size = len(payload)
        except Exception as e:
            log_failure('web.upload_error', e)
            try:
                if os.path.isfile(dest):
                    os.remove(dest)
            except Exception:
                pass
            self._json(500, {'ok': False, 'error': f'写入失败: {e}'})
            return

        self._json(200, {
            'ok': True,
            'path': os.path.normpath(dest),
            'name': name,
            'size': size,
        })

class ReuseHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, 'SO_REUSEADDR'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        super().server_bind()


def _port_in_use(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(0.5)
        return s.connect_ex((host if host != '0.0.0.0' else '127.0.0.1', port)) == 0
    finally:
        s.close()


def _claim_pid_file(value: str, port: int) -> str:
    """Record the instance that has already bound the listening socket."""
    if not value:
        return ''
    path = value.replace('{port}', str(port))
    if not os.path.isabs(path):
        path = os.path.join(BASE_DIR, path)
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, 'r', encoding='ascii') as fh:
            previous = int(fh.read().strip())
    except (OSError, ValueError):
        previous = 0
    if previous and previous != os.getpid():
        print(f'[web] 替换陈旧 PID 文件: {path} (原 PID {previous})', flush=True)
    temp = path + f'.{os.getpid()}.tmp'
    with open(temp, 'w', encoding='ascii', newline='\n') as fh:
        fh.write(str(os.getpid()) + '\n')
    os.replace(temp, path)
    return path


def _release_pid_file(path: str):
    if not path:
        return
    try:
        with open(path, 'r', encoding='ascii') as fh:
            owner = int(fh.read().strip())
        if owner == os.getpid():
            os.remove(path)
    except (OSError, ValueError):
        pass


def main():
    global API, CONFIG_PATH
    ap = argparse.ArgumentParser(description='CloudDeploy Pro Web Server (full backend)')
    ap.add_argument('--host', default='127.0.0.1', help='局域网访问用 0.0.0.0')
    ap.add_argument('--port', type=int, default=18080)
    ap.add_argument('--no-browser', action='store_true')
    ap.add_argument('--pid-file', default='', help='PID 文件；路径中的 {port} 会替换为实际端口')
    args = ap.parse_args()

    if not 1 <= args.port <= 65535:
        ap.error('--port 必须在 1 到 65535 之间')

    if _port_in_use(args.host, args.port):
        print(f'[web] 错误: 端口 {args.port} 已被占用。', flush=True)
        print(f'      换端口: python web_server.py --port {args.port + 1}', flush=True)
        sys.exit(2)

    httpd = None
    pid_file = ''
    bot = None
    try:
        httpd = ReuseHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        print(f'[web] 绑定失败 {args.host}:{args.port} -> {e}', flush=True)
        sys.exit(1)
    try:
        log_path = configure_logging(BASE_DIR, args.port)
        from app_scheduler import normalize_alert_site_url
        host = '127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host
        authority = f'[{host}]' if ':' in host else host
        url = f'http://{authority}:{args.port}/'
        site_cache = os.path.join(BASE_DIR, 'bin', 'cache', f'alert-site-{args.port}.txt')
        try:
            with open(site_cache, encoding='utf-8') as handle:
                site = normalize_alert_site_url(handle.read(2049))
        except OSError:
            site = ''
        API, CONFIG_PATH = _load_api(site or url, site_cache)
        pid_file = _claim_pid_file(args.pid_file, args.port)
        from backend.dingtalk_bot import DingTalkBot
        from main import app_storage, CONF_DIR
        bot = DingTalkBot(API, app_storage(), CONF_DIR)

        def start_bot():
            try:
                bot.start()
                API._dingtalk_bot = bot
            except Exception as exc:
                bot.stop()
                log_failure('dingtalk.start_failed', exc)

        rolling = getattr(API, '_rolling_scheduler', None)
        if rolling:
            rolling.when_owner(start_bot)
        else:
            start_bot()
        print('=' * 56, flush=True)
        print(' CloudDeploy Pro  Web 模式（完整后端）', flush=True)
        print(f' 地址: {url}', flush=True)
        print(f' 存储: {os.environ.get("CDP_STORAGE", "mysql")}', flush=True)
        print(f' 日志: {log_path}', flush=True)
        if pid_file:
            print(f' PID : {os.getpid()} ({pid_file})', flush=True)
        print(' 终端 / 堡垒机 / MinIO / 部署 / 自动化任务', flush=True)
        print(' 按 Ctrl+C 停止', flush=True)
        print('=' * 56, flush=True)

        if not args.no_browser and args.host in ('127.0.0.1', 'localhost'):
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n[web] stopped', flush=True)
    except Exception as exc:
        log_failure('web.startup_error', exc)
        raise
    finally:
        if httpd is not None:
            httpd.server_close()
        rolling = getattr(API, '_rolling_scheduler', None) if API is not None else None
        if rolling:
            rolling.cancel_callbacks()
        if API is not None and getattr(API, '_dingtalk_bot', None):
            API._dingtalk_bot.stop()
        elif bot is not None and rolling:
            bot.stop()
        if API is not None and getattr(API, '_machine_pool', None):
            API._machine_pool.stop()
        _release_pid_file(pid_file)


if __name__ == '__main__':
    main()
