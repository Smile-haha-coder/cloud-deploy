"""Application API credentials, call tracing and post-deploy callbacks."""
from __future__ import annotations

import copy
import base64
import hashlib
import hmac
import html
import json
import math
import re
import secrets
import string
import threading
import time
import uuid
import zlib
from app_time import now_app


STATE_KEY = 'external_api'
MAX_CALLS = 1200
MAX_CALL_FIELD = 64 * 1024
ALERT_DETAIL_TTL_SEC = 7 * 24 * 60 * 60
MAX_ALERT_DETAILS = 120
MAX_ALERT_DETAIL_STORE_BYTES = 8 * 1024 * 1024
MAX_ALERT_DETAIL_HTML_BYTES = 5 * 1024 * 1024


class ExternalAPIStore:
    _lock = threading.RLock()
    _rate = {}
    _touched = {}
    _early_deploy_progress = {}
    _call_update_locks = {}

    @classmethod
    def _load(cls, storage):
        try:
            state = storage.load_runtime_state(STATE_KEY, '') or {}
        except Exception:
            state = {}
        return state if isinstance(state, dict) else {}

    @classmethod
    def _save(cls, storage, state):
        storage.save_runtime_state(STATE_KEY, '', state)

    @classmethod
    def apps(cls, storage):
        with cls._lock:
            rows = copy.deepcopy(cls._load(storage).get('apps') or [])
        for row in rows:
            row.pop('secret_hash', None)
            row.pop('key_id', None)
            row.pop('token_hash', None)
        return rows

    @staticmethod
    def _new_key():
        key_id = secrets.token_hex(6)
        alphabet = string.ascii_letters + string.digits
        token = ''.join(secrets.choice(alphabet) for _ in range(32))
        return key_id, hashlib.sha256(token.encode('ascii')).hexdigest(), token

    @classmethod
    def save_app(cls, storage, cfg, payload, actor_id, *, app_id=''):
        body = payload if isinstance(payload, dict) else {}
        name = str(body.get('name') or '').strip()
        owner_id = str(body.get('owner_user_id') or '').strip()
        if not name or len(name) > 120:
            raise ValueError('应用名称必填，且不能超过 120 个字符')
        users = [row for row in (cfg.get('users') or []) if isinstance(row, dict)]
        owner = next((row for row in users if str(row.get('id') or '') == owner_id), None)
        if not owner or owner.get('enabled') is False:
            raise ValueError('请选择已启用的应用执行账号')
        endpoints = sorted(set(_strings(body.get('endpoints'))) & {'publish', 'collect', 'files'})
        if not endpoints:
            raise ValueError('至少启用一个接口能力')
        regions_cfg = cfg.get('regions') if isinstance(cfg.get('regions'), dict) else {}
        allowed_regions = _strings(body.get('allowed_regions'))
        if (('publish' in endpoints or 'collect' in endpoints) and not allowed_regions) or any(
                region not in regions_cfg for region in allowed_regions):
            raise ValueError('发布或采集接口至少选择一个有效大区')
        deploy = cfg.get('deploy') if isinstance(cfg.get('deploy'), dict) else {}
        configured_services = _service_names(deploy.get('services'))
        allowed_services = _strings(body.get('allowed_services'))
        if 'publish' in endpoints and (not configured_services or not allowed_services or
                                       any(svc not in configured_services for svc in allowed_services)):
            raise ValueError('至少选择一个有效服务')
        if 'publish' not in endpoints:
            allowed_services = []
        if 'publish' in endpoints and not _has_action(cfg, owner_id, 'deploy', 'create'):
            raise ValueError('应用执行账号缺少应用部署的创建权限')
        from web_server import _web_has_menu
        if 'collect' in endpoints and not any(_web_has_menu(cfg, owner_id, menu)
                                              for menu in ('nodeboard', 'nodemon', 'monitoralerts', 'monitor')):
            raise ValueError('应用执行账号缺少节点资源查看权限')
        upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
        configured_stores = upload.get('minio_configs') if isinstance(upload.get('minio_configs'), dict) else {}
        allowed_storage_ids = _strings(body.get('allowed_storage_business_ids'))
        if 'files' in endpoints:
            if not any(_web_has_menu(cfg, owner_id, menu) for menu in ('upload', 'config')):
                raise ValueError('应用执行账号缺少文件与存储配置权限')
            if not allowed_storage_ids or any(code not in configured_stores for code in allowed_storage_ids):
                raise ValueError('文件接口至少选择一个有效的存储业务标识')
        else:
            allowed_storage_ids = []
        publish_storage_ids = _strings(body.get('allowed_publish_storage_business_ids'))
        if 'publish' in endpoints:
            if any(code not in configured_stores for code in publish_storage_ids):
                raise ValueError('发布中转存储业务标识包含无效配置')
            if publish_storage_ids and not any(_web_has_menu(cfg, owner_id, menu)
                                                for menu in ('upload', 'config')):
                raise ValueError('应用执行账号缺少发布中转存储权限')
        else:
            publish_storage_ids = []
        raw_rate_limit = body.get('rate_limit_per_minute', 0)
        if isinstance(raw_rate_limit, bool):
            raise ValueError('每分钟限流必须是 0–100000 的整数')
        try:
            rate_limit = int(raw_rate_limit or 0)
        except (TypeError, ValueError):
            raise ValueError('每分钟限流必须是 0–100000 的整数')
        if not 0 <= rate_limit <= 100000 or str(raw_rate_limit or 0).strip() not in (str(rate_limit), ''):
            raise ValueError('每分钟限流必须是 0–100000 的整数；0 表示不限制')
        notify_user_ids = _strings(body.get('notify_user_ids'))[:50]
        valid_user_ids = {str(row.get('id') or '') for row in users if row.get('enabled') is not False}
        if any(uid not in valid_user_ids for uid in notify_user_ids):
            raise ValueError('发布完成通知人中包含无效用户')
        with cls._lock:
            state = cls._load(storage)
            rows = state.setdefault('apps', [])
            row = next((item for item in rows if str(item.get('id') or '') == str(app_id)), None) if app_id else None
            if app_id and not row:
                raise LookupError('接口应用不存在')
            if not row and any(str(item.get('name') or '').casefold() == name.casefold() for item in rows):
                raise ValueError('应用名称已存在')
            if row and any(str(item.get('name') or '').casefold() == name.casefold()
                           and str(item.get('id') or '') != str(app_id) for item in rows):
                raise ValueError('应用名称已存在')
            if row is None:
                key_id, secret_hash, token = cls._new_key()
                row = {'id': 'apiapp_' + uuid.uuid4().hex[:14], 'created_at': _now(),
                       'created_by': str(actor_id or '')}
                row.update(key_id=key_id, token_hash=secret_hash, key_format='random32',
                           key_prefix=f'{token[:8]}…', key_rotated_at=_now())
                rows.append(row)
            else:
                token = ''
            row.update(name=name, owner_user_id=owner_id, allowed_regions=allowed_regions,
                       allowed_services=allowed_services, endpoints=endpoints,
                       allowed_storage_business_ids=allowed_storage_ids,
                       allowed_publish_storage_business_ids=publish_storage_ids,
                       rate_limit_per_minute=rate_limit,
                       notify_user_ids=notify_user_ids, enabled=body.get('enabled') is not False,
                       updated_at=_now())
            cls._save(storage, state)
            safe = copy.deepcopy(row)
            safe.pop('secret_hash', None)
            safe.pop('key_id', None)
            safe.pop('token_hash', None)
            if token:
                safe['issued_key'] = token
            return safe

    @classmethod
    def rotate(cls, storage, app_id):
        with cls._lock:
            state = cls._load(storage)
            row = next((item for item in state.get('apps') or [] if str(item.get('id') or '') == str(app_id)), None)
            if not row:
                raise LookupError('接口应用不存在')
            key_id, secret_hash, token = cls._new_key()
            rotated_at = _now()
            row.update(key_id=key_id, token_hash=secret_hash, key_format='random32',
                       key_prefix=f'{token[:8]}…', key_rotated_at=rotated_at, updated_at=rotated_at)
            row.pop('secret_hash', None)
            cls._save(storage, state)
            return {'id': row['id'], 'name': row.get('name'), 'issued_key': token, 'updated_at': row['updated_at']}

    @classmethod
    def set_enabled(cls, storage, app_id, enabled):
        if not isinstance(enabled, bool):
            raise ValueError('enabled 必须是布尔值')
        with cls._lock:
            state = cls._load(storage)
            row = next((item for item in state.get('apps') or []
                        if str(item.get('id') or '') == str(app_id)), None)
            if not row:
                raise LookupError('接口应用不存在')
            row.update(enabled=enabled, updated_at=_now())
            cls._save(storage, state)
            return {'id': row['id'], 'name': row.get('name'), 'enabled': enabled,
                    'key_prefix': row.get('key_prefix') or '', 'updated_at': row['updated_at']}

    @classmethod
    def delete(cls, storage, app_id):
        with cls._lock:
            state = cls._load(storage)
            rows = state.get('apps') or []
            kept = [row for row in rows if str(row.get('id') or '') != str(app_id)]
            if len(kept) == len(rows):
                raise LookupError('接口应用不存在')
            state['apps'] = kept
            cls._save(storage, state)
        return {'ok': True, 'deleted': str(app_id)}

    @classmethod
    def docs_enabled(cls, storage):
        with cls._lock:
            return cls._load(storage).get('docs_enabled') is not False

    @classmethod
    def set_docs_enabled(cls, storage, enabled):
        if not isinstance(enabled, bool):
            raise ValueError('enabled 必须是布尔值')
        with cls._lock:
            state = cls._load(storage)
            state['docs_enabled'] = enabled
            cls._save(storage, state)
        return {'enabled': enabled}

    @classmethod
    def alert_push_key(cls, storage):
        with cls._lock:
            row = copy.deepcopy(cls._load(storage).get('alert_push_key') or {})
        return {
            'configured': bool(row.get('token_hash')),
            'enabled': bool(row.get('enabled')) and bool(row.get('token_hash')),
            'key_prefix': str(row.get('key_prefix') or ''),
            'key_rotated_at': str(row.get('key_rotated_at') or ''),
        }

    @classmethod
    def rotate_alert_push_key(cls, storage):
        token = 'cdp_alert_' + secrets.token_hex(6) + '_' + secrets.token_urlsafe(36)
        rotated_at = _now()
        with cls._lock:
            state = cls._load(storage)
            state['alert_push_key'] = {
                'token_hash': hashlib.sha256(token.encode('utf-8')).hexdigest(),
                'key_prefix': token[:20] + '…',
                'key_rotated_at': rotated_at,
                'enabled': True,
            }
            # Rotation revokes previously issued detail links immediately.
            state['alert_details'] = []
            cls._save(storage, state)
        return {'issued_key': token, 'key_prefix': token[:20] + '…', 'key_rotated_at': rotated_at,
                'enabled': True}

    @classmethod
    def set_alert_push_enabled(cls, storage, enabled):
        if not isinstance(enabled, bool):
            raise ValueError('enabled 必须是布尔值')
        with cls._lock:
            state = cls._load(storage)
            row = state.get('alert_push_key') if isinstance(state.get('alert_push_key'), dict) else {}
            if not row.get('token_hash'):
                raise ValueError('请先生成告警推送专用密钥')
            row['enabled'] = enabled
            row['updated_at'] = _now()
            state['alert_push_key'] = row
            cls._save(storage, state)
        return cls.alert_push_key(storage)

    @classmethod
    def delete_alert_push_app(cls, storage):
        with cls._lock:
            state = cls._load(storage)
            state.pop('alert_push_key', None)
            state.pop('alert_details', None)
            cls._save(storage, state)
        return {'configured': False, 'enabled': False}

    @classmethod
    def issue_alert_detail(cls, storage, payload, *, ttl_sec=ALERT_DETAIL_TTL_SEC):
        """Persist a bounded alert snapshot and return a signed, time-limited URL token."""
        now = int(time.time())
        try:
            ttl = max(300, min(ALERT_DETAIL_TTL_SEC, int(ttl_sec)))
        except (TypeError, ValueError, OverflowError):
            ttl = ALERT_DETAIL_TTL_SEC
        expires_at = now + ttl
        alert_id = secrets.token_hex(16)
        safe = _json_safe(payload if isinstance(payload, dict) else {})
        snapshot_html = str(safe.pop('snapshot_html', '') or '')
        if len(snapshot_html.encode('utf-8')) > MAX_ALERT_DETAIL_HTML_BYTES:
            return None
        try:
            packed_html = base64.b64encode(zlib.compress(snapshot_html.encode('utf-8'), 6)).decode('ascii')
        except (MemoryError, ValueError, zlib.error):
            return None
        with cls._lock:
            state = cls._load(storage)
            key = state.get('alert_push_key') if isinstance(state.get('alert_push_key'), dict) else {}
            key_hash = str(key.get('token_hash') or '')
            if not key.get('enabled') or not re.fullmatch(r'[0-9a-f]{64}', key_hash):
                return None
            rows = []
            stored_bytes = 0
            for row in state.get('alert_details') or []:
                if not isinstance(row, dict):
                    continue
                try:
                    row_expires = int(row.get('expires_at') or 0)
                except (TypeError, ValueError, OverflowError):
                    continue
                if row_expires <= now:
                    continue
                rows.append(row)
                stored_bytes += len(str(row.get('snapshot_html_z') or '').encode('ascii', errors='ignore'))
            record = {'id': alert_id, 'expires_at': expires_at, 'created_at': _now(),
                      'payload': safe, 'snapshot_html_z': packed_html}
            rows.insert(0, record)
            stored_bytes += len(packed_html.encode('ascii'))
            while rows and (len(rows) > MAX_ALERT_DETAILS or stored_bytes > MAX_ALERT_DETAIL_STORE_BYTES):
                removed = rows.pop()
                stored_bytes -= len(str(removed.get('snapshot_html_z') or '').encode('ascii', errors='ignore'))
            state['alert_details'] = rows
            cls._save(storage, state)
        message = f'{alert_id}.{expires_at}'.encode('ascii')
        signature = hmac.new(bytes.fromhex(key_hash), message, hashlib.sha256).hexdigest()
        return {'id': alert_id, 'expires_at': expires_at, 'signature': signature}

    @classmethod
    def get_alert_detail(cls, storage, alert_id, expires_at, signature):
        alert_id = str(alert_id or '')
        signature = str(signature or '').lower()
        try:
            expires = int(expires_at)
        except (TypeError, ValueError, OverflowError):
            return None
        now = int(time.time())
        if (not re.fullmatch(r'[0-9a-f]{32}', alert_id) or not re.fullmatch(r'[0-9a-f]{64}', signature)
                or expires <= now or expires > now + ALERT_DETAIL_TTL_SEC + 60):
            return None
        with cls._lock:
            state = cls._load(storage)
            key = state.get('alert_push_key') if isinstance(state.get('alert_push_key'), dict) else {}
            key_hash = str(key.get('token_hash') or '')
            if not key.get('enabled') or not re.fullmatch(r'[0-9a-f]{64}', key_hash):
                return None
            message = f'{alert_id}.{expires}'.encode('ascii')
            expected = hmac.new(bytes.fromhex(key_hash), message, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, signature):
                return None
            row = None
            for candidate in state.get('alert_details') or []:
                if not isinstance(candidate, dict) or candidate.get('id') != alert_id:
                    continue
                try:
                    candidate_expires = int(candidate.get('expires_at') or 0)
                except (TypeError, ValueError, OverflowError):
                    continue
                if candidate_expires == expires:
                    row = candidate
                    break
            if not row:
                return None
            result = copy.deepcopy(row.get('payload') or {})
            packed_html = str(row.get('snapshot_html_z') or '')
        try:
            compressed = base64.b64decode(packed_html, validate=True)
            decoder = zlib.decompressobj()
            snapshot_html = decoder.decompress(compressed, MAX_ALERT_DETAIL_HTML_BYTES + 1)
            if (len(snapshot_html) > MAX_ALERT_DETAIL_HTML_BYTES or decoder.unconsumed_tail
                    or not decoder.eof):
                return None
            result['snapshot_html'] = snapshot_html.decode('utf-8')
        except (ValueError, zlib.error, UnicodeDecodeError, TypeError):
            return None
        return result

    @classmethod
    def files(cls, storage, app_id, *, business_id='', limit=100):
        try:
            limit = max(1, min(500, int(limit or 100)))
        except (TypeError, ValueError):
            limit = 100
        business_id = str(business_id or '').strip()
        with cls._lock:
            rows = copy.deepcopy(cls._load(storage).get('files') or [])
        rows = [row for row in rows if str(row.get('app_id') or '') == str(app_id)
                and (not business_id or str(row.get('business_id') or '') == business_id)]
        rows.sort(key=lambda row: str(row.get('uploaded_at') or ''), reverse=True)
        return rows[:limit]

    @classmethod
    def get_file(cls, storage, app_id, file_id):
        with cls._lock:
            rows = cls._load(storage).get('files') or []
            row = next((item for item in rows if str(item.get('id') or '') == str(file_id)
                        and str(item.get('app_id') or '') == str(app_id)), None)
            return copy.deepcopy(row) if row else None

    @classmethod
    def save_file(cls, storage, row):
        if not isinstance(row, dict) or not row.get('id') or not row.get('app_id'):
            raise ValueError('文件记录无效')
        with cls._lock:
            state = cls._load(storage)
            rows = state.setdefault('files', [])
            rows.insert(0, copy.deepcopy(row))
            del rows[10000:]
            cls._save(storage, state)
        return copy.deepcopy(row)

    @classmethod
    def delete_file_record(cls, storage, app_id, file_id):
        with cls._lock:
            state = cls._load(storage)
            rows = state.get('files') or []
            kept = [row for row in rows if not (
                str(row.get('id') or '') == str(file_id) and
                str(row.get('app_id') or '') == str(app_id))]
            if len(kept) == len(rows):
                raise LookupError('文件记录不存在或不属于此应用')
            state['files'] = kept
            cls._save(storage, state)
        return {'deleted': str(file_id)}

    @classmethod
    def authenticate(cls, storage, authorization):
        raw = str(authorization or '').strip()
        if not raw.lower().startswith('bearer '):
            return None
        token = raw[7:].strip()
        match = re.fullmatch(r'cdp_live_([0-9a-f]{12})_([A-Za-z0-9_-]{30,})', token)
        if match:
            key_id, secret = match.groups()
            with cls._lock:
                state = cls._load(storage)
                row = next((item for item in state.get('apps') or [] if item.get('key_id') == key_id), None)
                if not row or row.get('enabled') is False:
                    return None
                actual = hashlib.sha256(secret.encode('utf-8')).hexdigest()
                if not hmac.compare_digest(actual, str(row.get('secret_hash') or '')):
                    return None
                return copy.deepcopy(row)
        if not re.fullmatch(r'[A-Za-z0-9]{32}', token):
            return None
        actual = hashlib.sha256(token.encode('ascii')).hexdigest()
        with cls._lock:
            state = cls._load(storage)
            for row in state.get('apps') or []:
                if row.get('enabled') is False or row.get('key_format') != 'random32':
                    continue
                if hmac.compare_digest(actual, str(row.get('token_hash') or '')):
                    return copy.deepcopy(row)
        return None

    @classmethod
    def rate_allowed(cls, app_id, client_ip, limit=60):
        try:
            limit = max(0, int(limit or 0))
        except (TypeError, ValueError):
            limit = 0
        if limit == 0:
            return True
        now = time.time()
        key = (str(app_id or 'unknown'), str(client_ip or 'unknown'))
        with cls._lock:
            recent = [stamp for stamp in cls._rate.get(key, []) if now - stamp < 60]
            allowed = len(recent) < limit
            if allowed:
                recent.append(now)
            cls._rate[key] = recent
            if len(cls._rate) > 4000:
                cls._rate = {item: stamps for item, stamps in cls._rate.items()
                             if stamps and now - stamps[-1] < 600}
            return allowed

    @classmethod
    def write_call(cls, storage, record):
        append = getattr(storage, 'append_external_api_call', None)
        if callable(append):
            append(record, MAX_CALLS)
            return
        with cls._lock:
            state = cls._load(storage)
            calls = state.setdefault('calls', [])
            calls.insert(0, record)
            del calls[MAX_CALLS:]
            cls._save(storage, state)

    @classmethod
    def finish_call(cls, storage, call_id, changes):
        update = getattr(storage, 'update_external_api_call', None)
        if callable(update):
            update(call_id, changes)
            return
        with cls._lock:
            state = cls._load(storage)
            for row in state.get('calls') or []:
                if row.get('id') == call_id:
                    row.update(changes)
                    break
            cls._save(storage, state)

    @classmethod
    def touch_app(cls, storage, app_id):
        now = time.time()
        with cls._lock:
            if now - cls._touched.get(str(app_id), 0) < 60:
                return
            state = cls._load(storage)
            row = next((item for item in state.get('apps') or [] if str(item.get('id') or '') == str(app_id)), None)
            if row:
                row['last_used_at'] = _now()
                cls._save(storage, state)
                cls._touched[str(app_id)] = now

    @classmethod
    def query_calls(cls, storage, params):
        query_store = getattr(storage, 'query_external_api_calls', None)
        if callable(query_store):
            return query_store(params, MAX_CALLS)
        query = {str(k): str(v or '').strip().lower() for k, v in (params or {}).items()}
        try:
            limit = max(1, min(200, int(query.get('limit') or 50)))
            offset = max(0, min(100000, int(query.get('offset') or 0)))
        except (TypeError, ValueError):
            limit, offset = 50, 0
        with cls._lock:
            rows = copy.deepcopy(cls._load(storage).get('calls') or [])
        filtered = []
        for row in rows:
            if query.get('app_id') and query['app_id'] not in str(row.get('app_id') or '').lower():
                continue
            if query.get('status') and query['status'] not in str(row.get('status') or '').lower():
                continue
            if query.get('endpoint') and query['endpoint'] not in str(row.get('endpoint') or '').lower():
                continue
            q = query.get('q')
            if q:
                haystack = json.dumps(row, ensure_ascii=False, default=str).lower()
                if q not in haystack:
                    continue
            filtered.append(row)
        return {'items': filtered[offset:offset + limit], 'total': len(filtered),
                'limit': limit, 'offset': offset, 'retention': {'max_records': MAX_CALLS}}

    @classmethod
    def register_deployment(cls, storage, *, deploy_id, app, call_id, request_id,
                            region='', service='', version='', machine_roles=None,
                            business_id='', file_name='', batch_id='', batch_size=1,
                            batch_regions=None):
        with cls._lock:
            state = cls._load(storage)
            progress_key = (str(app.get('owner_user_id') or ''), str(deploy_id))
            early = cls._early_deploy_progress.pop(progress_key, None)
            job = {
                'deploy_id': str(deploy_id), 'app_id': app.get('id'), 'app_name': app.get('name'),
                'owner_user_id': app.get('owner_user_id'), 'notify_user_ids': list(app.get('notify_user_ids') or []),
                'call_id': call_id, 'request_id': request_id, 'created_at': _now(),
                'batch_id': str(batch_id or deploy_id),
                'batch_size': max(1, int(batch_size or 1)),
                'batch_regions': list(batch_regions or [str(region or '')]),
                'batch_finalized': False,
                'batch_failures': [],
                'status': 'running', 'deployment_status': 'running', 'summary': '', 'result': None,
                'region': str(region or ''), 'service': str(service or ''),
                'version': str(version or ''), 'machine_roles': list(machine_roles or []),
                'business_id': str(business_id or ''), 'file_name': str(file_name or ''),
                'progress': 0, 'step': '等待任务调度', 'phase': 'queue',
                'step_key': 'queue', 'updated_at': _now(),
            }
            if isinstance(early, dict) and time.time() - float(early.get('_at') or 0) < 300:
                job.update({key: value for key, value in early.items() if key != '_at'})
            state.setdefault('pending_deploys', []).append(dict(job))
            del state['pending_deploys'][:-500]
            deployments = state.setdefault('deployments', [])
            deployments.insert(0, job)
            del deployments[2000:]
            cls._save(storage, state)

    @classmethod
    def finalize_deployment_batch(cls, storage, app_id, batch_id, failures=None):
        app_key, batch_key = str(app_id or ''), str(batch_id or '')
        with cls._lock:
            state = cls._load(storage)
            updated = False
            for row in state.get('deployments') or []:
                if (isinstance(row, dict) and str(row.get('app_id') or '') == app_key
                        and str(row.get('batch_id') or '') == batch_key):
                    row['batch_finalized'] = True
                    row['batch_failures'] = copy.deepcopy(failures or [])
                    updated = True
            if updated:
                cls._save(storage, state)

    @classmethod
    def update_deployment_progress(cls, storage, *, deploy_id, owner_id,
                                   progress, step, phase='', step_key=''):
        """Persist a small, monotonic progress snapshot for API-created deploys."""
        key = (str(owner_id or ''), str(deploy_id or ''))
        if not key[1]:
            return False
        try:
            pct = max(0, min(99, int(progress)))
        except (TypeError, ValueError):
            pct = 0
        snapshot = {
            'progress': pct, 'step': str(step or '')[:240],
            'phase': str(phase or '')[:80], 'step_key': str(step_key or '')[:100],
            'updated_at': _now(),
        }
        with cls._lock:
            state = cls._load(storage)
            found = False
            for collection in ('deployments', 'pending_deploys'):
                for row in state.get(collection) or []:
                    if (str(row.get('deploy_id') or '') != key[1]
                            or str(row.get('owner_user_id') or '') != key[0]
                            or str(row.get('status') or '') != 'running'):
                        continue
                    snapshot['progress'] = max(int(row.get('progress') or 0), snapshot['progress'])
                    row.update(snapshot)
                    found = True
            if not found:
                cls._early_deploy_progress[key] = {**snapshot, '_at': time.time()}
                if len(cls._early_deploy_progress) > 500:
                    cutoff = time.time() - 300
                    cls._early_deploy_progress = {
                        item_key: item for item_key, item in cls._early_deploy_progress.items()
                        if float(item.get('_at') or 0) >= cutoff
                    }
            else:
                cls._save(storage, state)
        return found

    @classmethod
    def deployments_for_owner(cls, storage, owner_id, limit=40):
        try:
            size = max(1, min(100, int(limit)))
        except (TypeError, ValueError):
            size = 40
        uid = str(owner_id or '')
        with cls._lock:
            rows = copy.deepcopy(cls._load(storage).get('deployments') or [])
        return [row for row in rows
                if str(row.get('owner_user_id') or '') == uid
                and not bool(row.get('hidden_from_queue'))][:size]

    @classmethod
    def deployments_for_batch(cls, storage, app_id, batch_id):
        app_key, batch_key = str(app_id or ''), str(batch_id or '')
        if not app_key or not batch_key:
            return []
        with cls._lock:
            rows = copy.deepcopy(cls._load(storage).get('deployments') or [])
        return [row for row in rows if isinstance(row, dict)
                and str(row.get('app_id') or '') == app_key
                and str(row.get('batch_id') or '') == batch_key]

    @classmethod
    def _deployment_call_changes(cls, state, call_id, request_id=''):
        rows = [row for row in state.get('deployments') or []
                if isinstance(row, dict) and str(row.get('call_id') or '') == str(call_id or '')]
        if not rows:
            return {'status': 'running', 'completed_at': ''}
        terminal = {'success', 'failed', 'cancelled'}
        statuses = [str(row.get('status') or 'running') for row in rows]
        try:
            batch_size = max(1, int(rows[0].get('batch_size') or len(rows)))
        except (TypeError, ValueError, OverflowError):
            batch_size = max(1, len(rows))
        def int_value(value, default=0):
            try:
                return int(value)
            except (TypeError, ValueError, OverflowError):
                return default
        is_batch = batch_size > 1
        finalized = all(bool(row.get('batch_finalized')) for row in rows)
        batch_failures = copy.deepcopy(rows[0].get('batch_failures') or [])
        if any(item not in terminal for item in statuses) or (is_batch and not finalized):
            overall = 'running'
        elif is_batch and (len(rows) < batch_size or batch_failures):
            overall = 'partial'
        elif all(item == 'success' for item in statuses):
            overall = 'success'
        elif all(item == 'cancelled' for item in statuses):
            overall = 'cancelled'
        elif all(item == 'failed' for item in statuses):
            overall = 'failed'
        else:
            overall = 'partial'
        deployments = [{
            'record_id': str(row.get('deploy_id') or ''),
            'deployment_id': str(row.get('deploy_id') or ''),
            'region': str(row.get('region') or ''),
            'service': str(row.get('service') or ''),
            'version': str(row.get('version') or ''),
            'machine_roles': list(row.get('machine_roles') or []),
            'status': str(row.get('status') or 'running'),
            'progress': max(0, min(100, int_value(row.get('progress'), 0))),
            'step': str(row.get('step') or '等待任务调度'),
            'summary': str(row.get('summary') or '')[:1000],
        } for row in rows]
        if not is_batch:
            row = rows[0]
            data = {
                'record_id': str(row.get('deploy_id') or ''),
                'deployment_id': str(row.get('deploy_id') or ''),
                'status': overall,
                'deployment_status': str(row.get('deployment_status') or ''),
                'summary': str(row.get('summary') or '')[:1000],
                'result': _bounded(row.get('result')),
                'region': str(row.get('region') or ''),
                'service': str(row.get('service') or ''),
                'version': str(row.get('version') or ''),
                'machine_roles': list(row.get('machine_roles') or []),
                'request_id': str(request_id or row.get('request_id') or ''),
            }
        else:
            batch_id = str(rows[0].get('batch_id') or '')
            data = {
                'accepted': True, 'batch_id': batch_id, 'record_id': batch_id,
                'status': overall, 'deployments': deployments,
                'regions': list(rows[0].get('batch_regions') or []),
                'rejected_regions': batch_failures,
                'partial_acceptance': bool(batch_failures),
                'request_id': str(request_id or rows[0].get('request_id') or ''),
            }
        response = {'code': 0, 'msg': '响应成功',
                    'reqId': str(request_id or rows[0].get('request_id') or ''), 'data': data}
        completed_at = '' if overall == 'running' else max(
            (str(row.get('completed_at') or '') for row in rows), default='')
        return {'status': overall, 'completed_at': completed_at, 'response': _bounded(response)}

    @classmethod
    def delete_finished_deployments(cls, storage, owner_id, deploy_ids):
        """Remove finished API jobs from the task queue while preserving call traces."""
        uid = str(owner_id or '').strip()
        ids = list(dict.fromkeys(str(value or '').strip() for value in (deploy_ids or [])
                                 if str(value or '').strip()))
        if not uid or not ids or len(ids) > 2000 or any(len(value) > 120 for value in ids):
            return {'ok': False, 'removed': 0, 'ids': [], 'failed': {value: '任务编号无效' for value in ids}}
        requested = set(ids)
        removed = set()
        failed = {}
        changed = False
        with cls._lock:
            state = cls._load(storage)
            rows = state.get('deployments') if isinstance(state.get('deployments'), list) else []
            kept = []
            for row in rows:
                if not isinstance(row, dict) or str(row.get('deploy_id') or '') not in requested:
                    kept.append(row)
                    continue
                deploy_id = str(row.get('deploy_id') or '')
                if str(row.get('owner_user_id') or '') != uid:
                    kept.append(row)
                    failed.setdefault(deploy_id, '任务不存在或无权删除')
                elif str(row.get('status') or 'running') == 'running':
                    kept.append(row)
                    failed.setdefault(deploy_id, '任务仍在发布中，不能清理')
                else:
                    removed.add(deploy_id)
                    if int(row.get('batch_size') or 1) > 1:
                        row['hidden_from_queue'] = True
                        kept.append(row)
                        changed = True
            for deploy_id in requested - removed - set(failed):
                failed[deploy_id] = '任务不存在或已被清理'
            if changed or removed:
                state['deployments'] = kept
                cls._save(storage, state)
        return {'ok': not failed, 'removed': len(removed), 'ids': sorted(removed), 'failed': failed}

    @classmethod
    def deployment(cls, storage, app_id, deploy_id):
        with cls._lock:
            rows = copy.deepcopy(cls._load(storage).get('deployments') or [])
        return next((row for row in rows
                     if str(row.get('deploy_id') or '') == str(deploy_id)
                     and str(row.get('app_id') or '') == str(app_id)), None)

    @classmethod
    def complete_deployment(cls, api, deploy_id, owner_id, status, summary='', result=None):
        storage = getattr(api, '_queue_store', None)
        if not storage:
            return
        job = None
        for attempt in range(20):
            with cls._lock:
                state = cls._load(storage)
                pending = state.get('pending_deploys') or []
                job = next((item for item in pending
                            if str(item.get('deploy_id') or '') == str(deploy_id)
                            and str(item.get('owner_user_id') or '') == str(owner_id)), None)
                if job:
                    pending.remove(job)
                    state['pending_deploys'] = pending
                    final_status = 'success' if status == 'ok' else 'cancelled' if status == 'cancel' else 'failed'
                    final_step = ('部署完成' if final_status == 'success' else
                                  '部署已取消' if final_status == 'cancelled' else
                                  f"部署失败：{str(summary or '执行异常')[:180]}")
                    for deployment in state.get('deployments') or []:
                        if (str(deployment.get('deploy_id') or '') == str(deploy_id)
                                and str(deployment.get('app_id') or '') == str(job.get('app_id') or '')):
                            deployment.update(status=final_status, deployment_status=status,
                                              summary=str(summary or '')[:1000],
                                              result=_bounded(result), completed_at=_now(),
                                              progress=100 if final_status == 'success' else int(deployment.get('progress') or 0),
                                              step=final_step, updated_at=_now())
                            break
                    call_changes = cls._deployment_call_changes(state, job.get('call_id'), job.get('request_id'))
                    for row in state.get('calls') or []:
                        if row.get('id') == job.get('call_id'):
                            row.update(call_changes)
                            break
                    cls._save(storage, state)
                    break
            if attempt < 19:
                time.sleep(0.1)
        if not job:
            return
        if callable(getattr(storage, 'update_external_api_call', None)):
            call_id = str(job.get('call_id') or '')
            with cls._lock:
                call_lock = cls._call_update_locks.setdefault(call_id, threading.Lock())
                if len(cls._call_update_locks) > 1200:
                    for old_id, old_lock in list(cls._call_update_locks.items()):
                        if old_id != call_id and not old_lock.locked():
                            cls._call_update_locks.pop(old_id, None)
                            if len(cls._call_update_locks) <= 1000:
                                break
            # The queue may finish before the HTTP handler stores its 202 trace.
            # Retry briefly so the final callback state cannot be lost in that race.
            with call_lock:
                for attempt in range(12):
                    with cls._lock:
                        fresh_state = cls._load(storage)
                        latest_changes = cls._deployment_call_changes(
                            fresh_state, call_id, job.get('request_id'))
                        if not latest_changes.get('response'):
                            latest_changes = call_changes
                    if storage.update_external_api_call(call_id, latest_changes):
                        break
                    if attempt < 11:
                        time.sleep(0.1)
        notify_ids = list(job.get('notify_user_ids') or [])
        if notify_ids:
            def send():
                outcome = '成功' if status == 'ok' else '已取消' if status == 'cancel' else '失败'
                title = f"外部发布{outcome} · {job.get('app_name') or '应用'}"
                body = (f"应用：{job.get('app_name') or '—'}\n大区：{job.get('region') or '—'}\n发布任务：{deploy_id}\n"
                        f"结果：{outcome}\n摘要：{summary or '—'}\n调用追踪：{job.get('request_id') or '—'}")
                targets = [{'type': 'inbox', 'title': title, 'body': body,
                            'account': {'id': 'inbox', 'name': '外部接口通知', 'recipient_user_id': uid}}
                           for uid in notify_ids]
                try:
                    api.send_ops_notify({'title': title, 'body': body, 'kind': 'external_deploy',
                                         'level': 'info' if status == 'ok' else 'error', 'targets': targets},
                                        str(job.get('owner_user_id') or ''))
                except Exception:
                    pass
            threading.Thread(target=send, name='external-api-deploy-notify', daemon=True).start()


def _strings(value):
    if isinstance(value, str):
        value = re.split(r'[,，;；\s]+', value)
    if not isinstance(value, (list, tuple, set)):
        return []
    return list(dict.fromkeys(str(item or '').strip() for item in value if str(item or '').strip()))


def _service_names(value):
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        value = (item.get('id') or item.get('name') or '') if isinstance(item, dict) else item
        text = str(value or '').strip()
        if text and text not in result:
            result.append(text)
    return result


def _has_action(cfg, user_id, menu, action):
    from web_server import _web_has_action
    return bool(_web_has_action(cfg, user_id, menu, action))


def _now():
    return now_app().isoformat(timespec='seconds')


def _bounded(value):
    safe = _json_safe(value)
    raw = json.dumps(safe, ensure_ascii=False, default=str, separators=(',', ':'), allow_nan=False)
    if len(raw.encode('utf-8')) > MAX_CALL_FIELD:
        return {'truncated': True, 'preview': raw[:MAX_CALL_FIELD // 3]}
    return json.loads(raw)


def _json_safe(value):
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value[:5000]]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def render_alert_detail_page(item):
    """Render a self-contained mobile page for a signed public alert link."""
    row = item if isinstance(item, dict) else {}
    esc = lambda value: html.escape(str(value if value is not None else '—'), quote=True)
    title = esc(row.get('title') or '告警详情')
    status = esc(row.get('status') or '告警')
    event = esc(row.get('event') or '监控条件已触发')
    group = esc(row.get('group') or '—')
    time_text = esc(row.get('time') or '—')
    rule_name = esc(row.get('rule_name') or row.get('metric') or '—')
    threshold = esc(row.get('threshold') or '—')
    duration = esc(row.get('duration') or '—')
    trigger_nodes = esc(row.get('trigger_nodes') or '—')
    count = esc(row.get('count') or 0)
    snapshot_html = str(row.get('snapshot_html') or '')
    if not snapshot_html:
        snapshot_html = '<p class="empty">告警发生时没有可用的机器快照。</p>'
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<meta name="robots" content="noindex,nofollow,noarchive">'
            f'<title>{title} · CloudDeploy 告警详情</title>'
            '<style>*,*::before,*::after{box-sizing:border-box}body{margin:0;background:#f3f5f8;color:#18243a;'
            'font:14px/1.6 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}.wrap{width:min(980px,100%);'
            'margin:0 auto;padding:18px 14px 40px}.hero,.summary,.snapshot{background:#fff;border:1px solid #e4e7ec;'
            'border-radius:14px;box-shadow:0 4px 18px #18243a0a}.hero{padding:20px;margin-bottom:12px;border-top:4px solid #c23b31}'
            '.brand{color:#8a5b35;font-size:11px;font-weight:700;letter-spacing:.08em}.hero h1{margin:8px 0 0;font-size:21px;line-height:1.35}'
            '.badge{display:inline-block;margin-top:10px;padding:3px 9px;border-radius:999px;background:#fff1f0;color:#b42318;font-size:11px;font-weight:700}'
            '.summary{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;margin-bottom:12px;overflow:hidden;background:#e4e7ec}'
            '.cell{min-width:0;padding:12px 14px;background:#fff}.cell small{display:block;color:#667085;font-size:10px}.cell strong{display:block;margin-top:3px;overflow-wrap:anywhere;font-size:13px}'
            '.snapshot{padding:14px;overflow:hidden}.snapshot>h2{margin:0 0 8px;font-size:15px}.snapshot table{max-width:100%}.empty{padding:14px;color:#667085;background:#f8fafc;border-radius:8px}'
            '@media(max-width:600px){.wrap{padding:10px 9px 24px}.hero{padding:16px}.hero h1{font-size:18px}.summary{grid-template-columns:1fr 1fr}.cell{padding:10px}.snapshot{padding:10px}.snapshot table{font-size:10px!important}.snapshot td,.snapshot th{padding:5px!important;overflow-wrap:anywhere}}</style>'
            '</head><body><main class="wrap"><header class="hero"><div class="brand">CLOUDDEPLOY · 告警详情</div>'
            f'<h1>{event}</h1><span class="badge">{status}</span></header>'
            '<section class="summary" aria-label="告警摘要">'
            f'<div class="cell"><small>监控分组</small><strong>{group}</strong></div>'
            f'<div class="cell"><small>告警时间</small><strong>{time_text}</strong></div>'
            f'<div class="cell"><small>触发规则</small><strong>{rule_name}</strong></div>'
            f'<div class="cell"><small>阈值 · 持续时间</small><strong>{threshold} · {duration}</strong></div>'
            f'<div class="cell"><small>触发节点</small><strong>{trigger_nodes}</strong></div>'
            f'<div class="cell"><small>影响机器</small><strong>{count} 台</strong></div>'
            '</section><section class="snapshot"><h2>机器资源与诊断快照</h2>'
            f'{snapshot_html}</section></main></body></html>')
