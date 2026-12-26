"""Private API workspaces. Only explicitly configured origins may receive requests."""
import json
import re
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit

from database.snowflake import runtime_generator

# The web service has a single writer. Never hold these locks across network I/O.
_locks = [threading.RLock() for _ in range(64)]
_TARGETS = 'api_test_targets'
_INDEX = 'api_test_projects'
_HISTORY = 'api_test_history'
_GLOBAL = 'api_test_globals'
_SECRET = re.compile(r'password|passwd|token|secret|authorization|cookie|(?:private|api|access)[-_]?key|credential', re.I)
_PLACEHOLDER = re.compile(r'(?:(?:Bearer|Basic) )?\{\{[^{}\r\n]+\}\}', re.I)


def _clean(value, depth=0):
    """Remove literal credentials from maps, examples, rows and saved cases."""
    if depth > 40:
        raise ValueError('配置嵌套过深')
    if isinstance(value, list):
        return [_clean(item, depth + 1) for item in value]
    if isinstance(value, dict):
        result = {}
        for k, v in value.items():
            if k in ('__proto__', 'constructor', 'prototype'):
                continue
            if ('/' not in k and _SECRET.search(k)) or (k in ('value', 'default', 'example') and
                                     _SECRET.search(str(value.get('name', '')))):
                if not isinstance(v, str) or not _PLACEHOLDER.fullmatch(v):
                    v = ''
            if k == 'body' and isinstance(v, str) and v.lstrip().startswith(('{', '[')):
                try:
                    decoded = json.loads(v)
                except (ValueError, RecursionError):
                    if _SECRET.search(v):
                        raise ValueError('含敏感字段的正文请使用有效 JSON 和变量引用')
                else:
                    cleaned = _clean(decoded, depth + 1)
                    if cleaned != decoded:
                        v = json.dumps(cleaned, ensure_ascii=False, indent=2)
            if k == 'script' and isinstance(v, str) and re.search(
                    r"""(?i)(?:secret|password|token|apiKey)\s*=\s*['"][^'"]+['"]""", v):
                raise ValueError('脚本中的密钥请改为环境变量引用')
            if k in ('url', 'baseUrl') and isinstance(v, str):
                parsed = urlsplit(v)
                if parsed.username is not None or (_SECRET.search(parsed.query) and
                        _SECRET.search(_PLACEHOLDER.sub('', parsed.query)) and
                        re.search(r'=[^&]', _PLACEHOLDER.sub('', parsed.query))):
                    raise ValueError('请移除地址中的凭据，鉴权信息使用变量')
            result[k] = _clean(v, depth + 1)
        return result
    return value


def _project(body):
    if not isinstance(body, dict) or not isinstance(body.get('operations'), list):
        raise ValueError('项目文档无效')
    title = str(body.get('title') or '').strip()
    if not title or len(title) > 160:
        raise ValueError('项目名称需为 1 到 160 个字符')
    if not all(isinstance(op, dict) and isinstance(op.get('id'), str) and
               isinstance(op.get('path'), str) and isinstance(op.get('method'), str)
               for op in body['operations']):
        raise ValueError('接口定义无效')
    fields = ('url', 'baseUrl', 'group', 'groups', 'operations', 'envs', 'vars',
              'headers', 'script', 'sign', 'configs')
    project = _clean({k: body[k] for k in fields if k in body})
    project['title'] = title
    return project


def dispatch(api, method, parts, body):
    uid, store = api.uid, api.store

    def require(action):
        if not uid or not (api.admin or api.can('api-test', action)):
            raise PermissionError('当前账号没有接口测试操作权限')

    def audit(action, result, detail):
        if callable(getattr(api, 'audit_test', None)):
            api.audit_test(action, result, detail)

    def get(key, default):
        return store.load_runtime_state(key, uid) or default

    def put(key, item):
        store.save_runtime_state(key, uid, item)

    require('read')
    lock = _locks[hash(uid) % len(_locks)]
    if parts == ['targets'] and method == 'PATCH':
        if not api.admin:
            raise PermissionError('只有管理员可以配置允许访问的目标')
        from backend.api_test_proxy import normalize_targets
        targets = normalize_targets(body.get('items'))
        with _locks[0]:
            store.save_runtime_state(_TARGETS, '', {'items': targets})
        audit('配置测试目标', '成功', f'允许 {len(targets)} 个目标')
        return {'items': targets}

    if parts in (['targets'], ['import'], ['send']):
        targets = (store.load_runtime_state(_TARGETS, '') or {}).get('items', [])
        if parts == ['targets'] and method == 'GET':
            return {'items': targets}
        # Do not route back into the control plane even if its origin was listed.
        platform = urlsplit('//' + getattr(api, 'platform_host', ''))
        if platform.hostname:
            targets = [target for target in targets if not (
                urlsplit(target).hostname == platform.hostname and
                urlsplit(target).port in ([platform.port] if platform.port else [80, 443]))]
        if parts == ['import'] and method == 'POST':
            require('update' if body.get('sync') else 'create')
            from backend.api_test_import import import_document
            return _clean(import_document(body, targets))
        if parts == ['send'] and method == 'POST':
            require('send')
            from backend.api_test_proxy import send_request
            try:
                response = send_request(body, targets)
            except Exception:
                audit('发送请求', '失败', '请求被拒绝或目标不可达')
                raise
            parsed = urlsplit(body['url'])
            origin = f'{parsed.scheme}://{parsed.netloc}'
            code, elapsed = response['status'], response['durationMs']
            verb = str(body.get('method', 'GET')).upper()
            audit('发送请求', '成功' if code < 400 else '失败', f'{verb} {origin} · HTTP {code} · {elapsed} ms')
            # An upstream request must never be retried because recording its history failed.
            try:
                with lock:
                    row = dict(at=datetime.now(timezone.utc).isoformat(), method=verb, origin=origin,
                               status=code, durationMs=elapsed,
                               projectId=str(body.get('projectId', ''))[:20],
                               operationId=str(body.get('operationId', ''))[:2048],
                               caseIndex=body.get('caseIndex') if type(body.get('caseIndex')) is int else -1)
                    put(_HISTORY, [row] + get(_HISTORY, [])[:99])
            except Exception:
                response['historyWarning'] = '请求已完成，历史记录写入失败'
            return response

    with lock:
        if parts == ['history'] and method == 'GET':
            return {'items': get(_HISTORY, [])}
        if parts == ['globals']:
            if method == 'PATCH':
                require('update')
                if not isinstance(body.get('vars'), dict):
                    raise ValueError('全局变量必须是对象')
                put(_GLOBAL, _clean(body['vars']))
            if method in ('GET', 'PATCH'):
                return {'vars': get(_GLOBAL, {})}
        if parts[:1] == ['projects'] and len(parts) <= 2:
            index = get(_INDEX, [])
            if len(parts) == 1:
                if method == 'GET':
                    return {'items': index}
                if method != 'POST':
                    raise LookupError
                require('create')
                pid = str(runtime_generator().next())
                version = 0
            else:
                pid = parts[1]
                if not pid.isdigit() or not any(item['id'] == pid for item in index):
                    raise LookupError
                key = 'api_test_project:' + pid
                if method == 'DELETE':
                    require('delete')
                    put(_INDEX, [item for item in index if item['id'] != pid])
                    put(key, {})
                    return {}
                current = get(key, {})
                if method == 'GET':
                    return {'item': current}
                if method != 'PATCH':
                    raise LookupError
                require('update')
                version = current.get('version', 0)
                if version != body.get('version'):
                    return {'ok': False, 'error': '项目已被其他窗口更新，请重新载入后再保存'}
            project = dict(_project(body), id=pid, version=version + 1)
            entry = dict(id=pid, title=project['title'], count=len(project['operations']))
            put('api_test_project:' + pid, project)
            updated = [entry if item['id'] == pid else item for item in index] if version else index + [entry]
            if updated != index:
                put(_INDEX, updated)
            return {'item': project}
    raise LookupError
