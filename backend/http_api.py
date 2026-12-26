"""Versioned, authenticated HTTP resources for the Web application."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlparse

from database.model_v4 import decode, logical
from database.machine_pool import RAW_SOURCE, ROLLUP_SOURCE, ROLLUP_PEAK_SOURCE, ROLLUP_LOW_SOURCE
from database.operations import METRICS, load_checks, utc_now
from database.task_queue import TASK_TYPES


def _identifier(value):
    if not str(value or '').isdigit() or not 0 < int(value) < 1 << 63:
        raise ValueError('ID 无效')
    return int(value)


def _json_rows(rows):
    return [{key: str(value) if value is not None and (key == 'id' or key.endswith('_id')) else
             value.isoformat(timespec='seconds') + 'Z' if isinstance(value, datetime) else value
             for key, value in row.items()} for row in rows]


def _require(value):
    if not value:
        raise PermissionError('当前账号没有操作权限')


RESOURCES = {
    'users': ('cdp_user', 'users', 'users', ('login', 'name', 'enabled', 'role_id', 'group_ids')),
    'roles': ('cdp_role', 'roles', 'users', ('name', 'perms', 'actions')),
    'groups': ('cdp_user_group', 'user_groups', 'users', ('name',)),
    'regions': ('cdp_region', 'regions', 'config', ('name', 'type', 'timezone', 'bastion_ocid', 'bastion_host',
                                                 'oci_region', 'visibility')),
    'machines': ('cdp_machine', 'regions', 'config', ('role', 'name', 'ip', 'machine_ocid', 'deploy_role',
                                                     'conn_type', 'port', 'swarm_host', 'visibility',
                                                     'ssh_user', 'user', 'password', 'sudo_password', 'key_file', 'auth_mode')),
}
MACHINE_HISTORY_WINDOWS = {'15m': (900, 2), '30m': (1800, 10), '1h': (3600, 30), '6h': (21600, 60),
                           '24h': (86400, 300), '7d': (604800, 1800), '30d': (2592000, 7200)}


def _machine_history_range(window, start, end, now):
    if window != 'custom':
        if window not in MACHINE_HISTORY_WINDOWS:
            raise ValueError('历史时间范围无效')
        duration, bucket = MACHINE_HISTORY_WINDOWS[window]
        return now - timedelta(seconds=duration), now, bucket

    def parse(value):
        try:
            stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return stamp.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0) if stamp.tzinfo else None
        except (AttributeError, ValueError, OverflowError):
            return None

    begin, finish = parse(start), parse(end)
    if begin is None or finish is None or begin.year < 1970 or finish <= begin:
        raise ValueError('请选择有效的起止时间，结束时间须晚于开始时间')
    duration = (finish - begin).total_seconds()
    if duration > MACHINE_HISTORY_WINDOWS['30d'][0]:
        raise ValueError('自定义时间范围最多 30 天')
    bucket = next(bucket for seconds, bucket in MACHINE_HISTORY_WINDOWS.values() if duration <= seconds)
    if begin < now - timedelta(days=1):
        bucket = max(60, bucket)
    return begin, finish, bucket


class ResourceAPI:
    def __init__(self, api, store, uid, admin, can, *, config=None):
        self.api = api
        self.store = store
        self.uid = uid
        self.admin = admin
        self.can = can
        self.queue = getattr(getattr(api, '_scheduler', None), 'task_queue', None)
        self.cfg = (api._cfg_mgr.load() or {}) if config is None else config

    def _task_permission(self, kind):
        _require(kind in TASK_TYPES and (
            self.can('scripts', 'read') if kind == 'database_cron'
            else self.admin if kind in ('node', 'bastion', 'config_backup') else self.can('opsmon', 'read')))

    def jobs(self, method, parts, body, limit, status):
        _require(self.queue and (self.admin or self.can('scheduler', 'read')))
        action = {'POST': 'update' if parts else 'create', 'PATCH': 'update', 'DELETE': 'delete'}.get(method)
        if action:
            _require(self.admin or self.can('scheduler', action))
        uid, admin, queue = self.uid, self.admin, self.queue
        if not parts:
            if method == 'GET':
                return {'items': queue.list(uid, admin, limit=limit)}
            if method == 'POST':
                self._task_permission(body.get('task_type'))
                return queue.define(uid, body, admin=admin)
        if parts and parts[0] == 'runs':
            if method == 'GET' and len(parts) == 1:
                return {'items': queue.list(uid, admin, runs=True, limit=limit, status=status)}
            if method == 'GET' and len(parts) in (2, 3) and (len(parts) == 2 or parts[2] == 'logs'):
                return queue.logs(_identifier(parts[1]), uid, admin)
            if method == 'DELETE' and len(parts) == 2:
                return queue.cancel(_identifier(parts[1]), uid, admin)
        elif parts:
            identifier = _identifier(parts[0])
            task = queue.get(identifier, uid, admin)
            if method == 'GET' and len(parts) == 1:
                return {'item': task}
            if method == 'PATCH' and len(parts) == 1:
                self._task_permission(body.get('task_type') or task['task_type'])
                return queue.define(uid, body, identifier, admin)
            if method == 'DELETE' and len(parts) == 1:
                return queue.delete(identifier, uid, admin)
            if method == 'POST' and parts[1:] == ['run']:
                self._task_permission(task['task_type'])
                return queue.enqueue(identifier, uid, admin)
        raise LookupError('任务接口不存在')

    def machine_history(self, identifier, limit, window=None, *, region='', role='', start=None, end=None):
        _require(self.admin or any(self.can(menu, 'read') for menu in ('monitoralerts', 'nodemon', 'nodeboard')))
        with self.store._repository(index=False) as (repo, _):
            where, args = ('m.id=%s', (identifier,)) if identifier is not None else (
                'r.region_code=%s AND m.machine_role=%s', (region, role))
            repo.cursor.execute('SELECT m.id,m.machine_role,r.region_code FROM MACHINE m JOIN REGION r ON r.id=m.region_id '
                                f'WHERE {where} AND m.del_flag=0 AND r.del_flag=0 ORDER BY m.ordinal,m.id LIMIT 1', args)
            row = repo.cursor.fetchone()
            if not row:
                raise LookupError('机器不存在')
            _require(self.api._bastion_can_access_machine(self.cfg, self.uid, row['region_code'], row['machine_role']))
            identifier = row['id']
            if window is not None:
                return self.machine_series(repo.cursor, identifier, window, start=start, end=end)
            repo.cursor.execute('SELECT id,machine_id,sampled_at,source_code,cpu_percent,memory_percent,'
                                'disk_percent,swap_percent,load_1 FROM MACHINE_SAMPLE '
                                'WHERE machine_id=%s AND del_flag=0 AND source_code NOT IN (%s,%s) '
                                'ORDER BY sampled_at DESC,id DESC LIMIT %s',
                                (identifier, ROLLUP_PEAK_SOURCE, ROLLUP_LOW_SOURCE, limit))
            return {'items': _json_rows(repo.cursor.fetchall())}

    @staticmethod
    def machine_series(cursor, identifier, window, *, start=None, end=None):
        begin, end, bucket = _machine_history_range(window, start, end, utc_now())
        source = RAW_SOURCE if bucket < 60 else ROLLUP_SOURCE
        def source_bounds(code):
            cursor.execute('SELECT MIN(sampled_at) AS first_sample,MAX(sampled_at) AS last_sample FROM MACHINE_SAMPLE '
                           'WHERE machine_id=%s AND del_flag=0 '
                           'AND source_code=%s AND sampled_at BETWEEN %s AND %s', (identifier, code, begin, end))
            return cursor.fetchone()

        bounds = source_bounds(source)
        if window == 'custom' and source == RAW_SOURCE and bounds['first_sample'] is None:
            bucket, source = 60, ROLLUP_SOURCE
            bounds = source_bounds(source)
        first = bounds['first_sample'] or datetime.max.replace(microsecond=0)
        archived_through = bounds['last_sample']
        scope = (' FROM MACHINE_SAMPLE WHERE machine_id=%s AND del_flag=0 AND sampled_at BETWEEN %s AND %s '
                 'AND (source_code=%s OR (sampled_at<%s AND source_code NOT IN (%s,%s,%s,%s))) ')
        args = (identifier, begin, end, source, first, RAW_SOURCE, ROLLUP_SOURCE,
                ROLLUP_PEAK_SOURCE, ROLLUP_LOW_SOURCE)
        metrics = tuple(METRICS.values())
        if bucket == 2:
            cursor.execute(f'SELECT sampled_at,source_code,{",".join(metrics)}{scope}ORDER BY sampled_at,id LIMIT 500', args)
            items = cursor.fetchall()
        else:
            anchor = "TIMESTAMP('1970-01-01 00:00:00')"
            span = f'TIMESTAMPDIFF(SECOND,{anchor},sampled_at) DIV {bucket} * {bucket}'
            stamp = f'TIMESTAMPADD(SECOND,{span},{anchor}) AS sampled_at'
            bounds_sql = 'MIN(sampled_at) AS first_sampled_at,MAX(sampled_at) AS last_sampled_at'
            means = ','.join(f'AVG({field}) AS {field}' for field in metrics)
            extrema = ','.join(f'MAX({field}) AS {field}_max,MIN({field}) AS {field}_min' for field in metrics)
            group = ' GROUP BY 1 ORDER BY 1 LIMIT 500'
            stats = f'{means},{extrema}' if source == RAW_SOURCE else means
            cursor.execute(f'SELECT {stamp},{bounds_sql},{stats}{scope}{group}', args)
            items = cursor.fetchall()
            if source == ROLLUP_SOURCE:
                by_bucket = {row['sampled_at']: row for row in items}
                extremes = ','.join(
                    f"MAX(CASE WHEN source_code='{ROLLUP_PEAK_SOURCE}' THEN {field} END) AS {field}_max,"
                    f"MIN(CASE WHEN source_code='{ROLLUP_LOW_SOURCE}' THEN {field} END) AS {field}_min"
                    for field in metrics)
                bounds_scope = (' FROM MACHINE_SAMPLE WHERE machine_id=%s AND del_flag=0 '
                                'AND sampled_at BETWEEN %s AND %s ')
                cursor.execute(f'SELECT {stamp},{extremes}{bounds_scope}AND source_code IN (%s,%s){group}',
                               (identifier, begin, end, ROLLUP_PEAK_SOURCE, ROLLUP_LOW_SOURCE))
                for row in cursor.fetchall():
                    if row['sampled_at'] in by_bucket:
                        by_bucket[row['sampled_at']].update(row)
                # Older minute rows may contain only means. Recover extrema from
                # recent raw data that is still retained, with a bounded read.
                raw_start = max(begin, end - timedelta(days=1))
                cursor.execute(f'SELECT {stamp},{bounds_sql},{means},{extrema}{bounds_scope}'
                               f'AND source_code=%s{group}', (identifier, raw_start, end, RAW_SOURCE))
                for raw in cursor.fetchall():
                    last = raw['last_sampled_at']
                    archived_through = max(last, archived_through or last)
                    row = by_bucket.setdefault(raw['sampled_at'], raw.copy())
                    for field in metrics:
                        for operator, suffix in ((max, '_max'), (min, '_min')):
                            name = field + suffix
                            if raw[name] is not None:
                                row[name] = raw[name] if row.get(name) is None else operator(row[name], raw[name])
                items = [by_bucket[key] for key in sorted(by_bucket)]
        return {'items': _json_rows(items), 'bucket_seconds': bucket,
                'sample_seconds': 2 if source == RAW_SOURCE else 60,
                'range_start': begin.isoformat(timespec='seconds') + 'Z', 'range_end': end.isoformat(timespec='seconds') + 'Z',
                'archived_through': _json_rows([{'time': archived_through}])[0]['time']}

    def read_history(self, route, limit):
        if route == 'alerts':
            _require(self.admin or self.can('monitoralerts', 'read'))
            with self.store._repository(index=False) as (repo, _):
                reports = load_checks(repo, limit)
            return {'items': self.api._shared_node_view(self.cfg, self.uid, {'history': reports})['history']}
        if route == 'bastion/sessions':
            _require(self.admin or self.can('bastion', 'read'))
            return {'items': self.api.get_sessions(self.uid)[:limit]}
        if route == 'bastion/requests':
            _require(self.admin or self.can('bastion', 'read'))
            rows = self.api.get_bastion_requests(self.uid).get('items') or []
            return {'items': rows[:limit]}
        if route == 'deployments':
            _require(self.admin or self.can('deploy', 'read'))
            return {'items': self.api.get_deploy_history(self.uid)[:limit]}
        if route == 'releases':
            _require(self.admin or self.can('milestones', 'read'))
            return self.api.list_milestones()
        if route == 'notifications/deliveries':
            _require(self.admin or self.can('notify', 'read') or self.can('opsmon', 'read'))
            return self.api.list_ops_notify_logs(limit, self.uid)
        if route in ('uploads', 'transfers'):
            _require(self.admin or self.can('upload', 'read'))
            return {'items': (self.api.get_upload_history(self.uid) if route == 'uploads'
                              else self.api.get_minio_xfer_history(self.uid))[:limit]}
        if route == 'operations/events':
            _require(self.admin or self.can('logs', 'read'))
            with self.store._repository(index=False) as (repo, _):
                uid = None if self.admin else (repo.user_id(self.uid) or -1)
                scope = '' if self.admin else ' AND owner_user_id=%s'
                repo.cursor.execute(f'SELECT id,owner_user_id,event_at,level_code,module_name,message FROM OPS_EVENT '
                                    f'WHERE del_flag=0{scope} ORDER BY event_at DESC,id DESC LIMIT %s',
                                    ((limit,) if self.admin else (uid, limit)))
                return {'items': _json_rows(repo.cursor.fetchall())}
        raise LookupError('业务记录接口不存在')

    def integrations(self, method, parts, body, query):
        """Admin-only application credentials and searchable external call traces."""
        _require(self.admin)
        if parts == ['dingtalk']:
            bot = getattr(self.api, '_dingtalk_bot', None)
            if bot is None:
                return {'ok': False, 'error': '钉钉连接服务未启动'}
            if method == 'GET':
                return bot.view(self.cfg)
            if method == 'PATCH':
                return bot.save(body, self.cfg)
            raise LookupError('钉钉数据源接口不存在')
        from backend.external_api import ExternalAPIStore, _service_names
        if parts == ['alert-push-key']:
            if method == 'GET':
                return {'item': ExternalAPIStore.alert_push_key(self.store)}
            if method == 'PATCH':
                return {'item': ExternalAPIStore.set_alert_push_enabled(self.store, body.get('enabled'))}
            if method == 'DELETE':
                return {'item': ExternalAPIStore.delete_alert_push_app(self.store)}
        if parts == ['alert-push-key', 'rotate'] and method == 'POST':
            return {'item': ExternalAPIStore.rotate_alert_push_key(self.store)}
        if parts == ['docs']:
            if method == 'GET':
                return {'enabled': ExternalAPIStore.docs_enabled(self.store)}
            if method == 'PATCH':
                return ExternalAPIStore.set_docs_enabled(self.store, body.get('enabled'))
        if parts == ['apps']:
            if method == 'GET':
                cfg = self.api._cfg_mgr.load(with_monitor_history=False) or {}
                deploy = cfg.get('deploy') if isinstance(cfg.get('deploy'), dict) else {}
                configured_regions = cfg.get('regions') if isinstance(cfg.get('regions'), dict) else {}
                users = cfg.get('users') if isinstance(cfg.get('users'), list) else []
                upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
                storage_configs = upload.get('minio_configs') if isinstance(upload.get('minio_configs'), dict) else {}
                services = _service_names(deploy.get('services'))
                return {'items': ExternalAPIStore.apps(self.store),
                        'regions': [{'code': code, 'name': (item or {}).get('name') or code}
                                    for code, item in configured_regions.items() if isinstance(item, dict)],
                        'services': services,
                        'storage_configs': [{'code': str(code),
                                             'name': str((item or {}).get('name') or code),
                                             'bucket': str((item or {}).get('bucket') or '')}
                                            for code, item in storage_configs.items()
                                            if isinstance(item, dict)],
                        'docs_enabled': ExternalAPIStore.docs_enabled(self.store),
                        'users': [{'id': str(row.get('id') or ''),
                                   'name': row.get('name') or row.get('login') or row.get('id'),
                                   'login': row.get('login'), 'enabled': row.get('enabled') is not False}
                                  for row in users if isinstance(row, dict)]}
            if method == 'POST':
                cfg = self.api._cfg_mgr.load(with_monitor_history=False) or {}
                return {'item': ExternalAPIStore.save_app(self.store, cfg, body, self.uid)}
        if len(parts) == 2 and parts[0] == 'apps':
            app_id = parts[1]
            cfg = self.api._cfg_mgr.load(with_monitor_history=False) or {}
            if method == 'PATCH':
                return {'item': ExternalAPIStore.save_app(self.store, cfg, body, self.uid, app_id=app_id)}
            if method == 'DELETE':
                return ExternalAPIStore.delete(self.store, app_id)
        if len(parts) == 3 and parts[0] == 'apps' and parts[2] == 'rotate' and method == 'POST':
            return {'item': ExternalAPIStore.rotate(self.store, parts[1])}
        if len(parts) == 3 and parts[0] == 'apps' and parts[2] == 'key-status' and method == 'PATCH':
            return {'item': ExternalAPIStore.set_enabled(self.store, parts[1], body.get('enabled'))}
        if parts == ['calls'] and method == 'GET':
            return ExternalAPIStore.query_calls(self.store, query)
        raise LookupError('外部接口管理路径不存在')

    def resources(self, method, kind, identifier, body, limit):
        table, section, menu, fields = RESOURCES[kind]
        action = {'GET': 'read', 'POST': 'create', 'PATCH': 'update', 'DELETE': 'delete'}[method]
        if kind in ('users', 'roles', 'groups'):
            _require(self.admin)
        elif method == 'GET' and kind == 'machines':
            _require(self.admin or any(self.can(item, 'read') for item in
                                      ('config', 'monitor', 'nodemon', 'monitoralerts', 'nodeboard', 'deploy')))
        else:
            _require(self.admin or self.can(menu, action))
        with self.store._repository() as (repo, _):
            rows = repo.rows(table, {'id': identifier} if identifier else {}, active=True)
            index = repo.index
        if identifier and not rows:
            raise LookupError('资源不存在')
        if method == 'GET':
            items = []
            for raw in sorted(rows, key=lambda row: row.get('ordinal', 0)):
                row = logical(table, raw, index)
                stable = str(raw['id'])
                if kind == 'machines':
                    region, role = row['region_code'], row.get('machine_role')
                    if not self.api._bastion_can_access_machine(self.cfg, self.uid, region, role):
                        continue
                    items.append({'id': stable, 'region_id': str(raw['region_id']), 'region_code': region, 'role': role,
                                  'ip': row.get('ip_address'), 'conn_type': row.get('conn_type'),
                                  'deploy_role': row.get('deploy_role')})
                elif kind == 'regions':
                    code = row['region_code']
                    if not self.admin and code not in self.api._bastion_visible_regions(self.cfg, self.uid):
                        continue
                    items.append({'id': stable, 'code': code, 'name': row.get('region_name'), 'type': row.get('region_type')})
                elif kind == 'users':
                    items.append({'id': stable, 'code': row['user_id'], 'login': row.get('login_name'),
                                  'name': row.get('user_name'), 'enabled': row.get('enabled'),
                                  'last_login_at': row['last_login_at'].isoformat(timespec='seconds') + 'Z'
                                  if row.get('last_login_at') else None})
                elif kind == 'roles':
                    items.append({'id': stable, 'code': row['role_id'], 'name': row.get('role_name'),
                                  'perms': decode(row.get('permissions')), 'actions': decode(row.get('actions'))})
                else:
                    items.append({'id': stable, 'code': row['group_id'], 'name': row.get('group_name')})
            if identifier:
                if not items:
                    raise LookupError('资源不存在或不可查看')
                return {'item': items[0]}
            return {'items': items[:limit]}

        config = self.cfg
        patch = {field: body[field] for field in fields if field in body}
        old = logical(table, rows[0], index) if rows else {}
        if method != 'DELETE' and kind in ('users', 'roles', 'groups') and body.get('password') is not None:
            if kind == 'users' and isinstance(body['password'], str):
                patch['password'] = body['password']
        if kind == 'users' and 'role_id' in patch:
            patch['role_id'] = index.codes['cdp_role'][_identifier(patch['role_id'])]
        if kind == 'users' and 'group_ids' in patch:
            patch['group_ids'] = [index.codes['cdp_user_group'][_identifier(value)] for value in patch['group_ids']]
        if kind == 'machines':
            region = old.get('region_code')
            if not region:
                region = index.codes['cdp_region'].get(_identifier(body.get('region_id')))
            item = (config.get('regions') or {}).get(region)
            if not item:
                raise LookupError('大区不存在')
            machines = item.setdefault('machines', [])
            if method == 'POST':
                if not patch.get('role') or any(m.get('role') == patch['role'] for m in machines):
                    raise ValueError('机器角色必填且在大区内唯一')
                machines.append(patch)
            else:
                target = next((m for m in machines if m.get('role') == old.get('machine_role')), None)
                if target is None:
                    raise LookupError('机器不存在')
                if method == 'DELETE':
                    machines.remove(target)
                else:
                    patch.pop('role', None)
                    target.update(patch)
        elif kind == 'regions':
            regions = config.setdefault(section, {})
            key = old.get('region_code') or str(body.get('code') or '').strip()
            if method == 'POST':
                if not key or key in regions:
                    raise ValueError('大区编码必填且唯一')
                regions[key] = {**patch, 'machines': []}
            elif method == 'DELETE':
                regions.pop(key, None)
            else:
                regions[key].update(patch)
        else:
            key_name = {'users': 'user_id', 'roles': 'role_id', 'groups': 'group_id'}[kind]
            items = config.setdefault(section, [])
            key = old.get(key_name) or str(body.get('code') or '').strip()
            if method == 'POST':
                if not key or any(row['id'] == key for row in items):
                    raise ValueError('业务编码必填且唯一')
                items.append({'id': key, **patch})
            elif method == 'DELETE':
                if kind == 'users' and key == self.uid:
                    raise ValueError('不能删除当前登录用户')
                config[section] = [item for item in items if item['id'] != key]
            else:
                next(item for item in items if item['id'] == key).update(patch)
        return self.api.save_config(config, self.uid, force=True)

    def route(self, method, path, body):
        parsed = urlparse(path)
        parts = [unquote(part) for part in parsed.path.removeprefix('/api/v1/').split('/') if part]
        if parts[:1] == ['api-test']:
            from backend.api_test import dispatch
            return dispatch(self, method, parts[1:], body)
        if parts == ['assistant'] and method == 'POST':
            from backend.assistant import assist

            message = body.get('message')
            if not isinstance(message, str) or len(message) > 300:
                raise ValueError('对话指令最多 300 个字符')
            return assist(self.api, self.store, self.cfg, self.uid, message)
        query = parse_qs(parsed.query)
        limit = max(1, min(500, int(query.get('limit', ['100'])[0])))
        if parts and parts[0] == 'integrations':
            flat_query = {key: values[0] if values else '' for key, values in query.items()}
            return self.integrations(method, parts[1:], body, flat_query)
        if parts and parts[0] == 'jobs':
            return self.jobs(method, parts[1:], body, limit, query.get('status', [None])[0])
        if parts[0:1] == ['machines'] and parts[-1] == 'samples' and len(parts) in (2, 3) and method == 'GET':
            window, start, end = (query.get(field, [None])[0] for field in ('window', 'start', 'end'))
            if len(parts) == 3:
                return self.machine_history(_identifier(parts[1]), limit, window, start=start, end=end)
            region, role = (query.get(field, [''])[0] for field in ('region', 'role'))
            if not region or not role:
                raise ValueError('请选择节点')
            return self.machine_history(None, limit, window, region=region, role=role, start=start, end=end)
        if parts and parts[0] in RESOURCES and len(parts) <= 2:
            if (method in ('PATCH', 'DELETE') and len(parts) != 2) or (method == 'POST' and len(parts) != 1):
                raise LookupError('资源路径不存在')
            return self.resources(method, parts[0], _identifier(parts[1]) if len(parts) == 2 else None, body, limit)
        if method == 'POST' and parts == ['bastion', 'requests']:
            _require(self.admin or self.can('bastion', 'create'))
            return self.api.request_bastion(str(body.get('region') or ''), str(body.get('role') or ''), self.uid)
        if len(parts) == 3 and parts[:2] == ['bastion', 'requests'] and method == 'DELETE':
            _require(self.admin or self.can('bastion', 'delete'))
            return self.api.delete_bastion_requests([parts[2]], self.uid)
        if len(parts) == 2 and parts[0] == 'deployments' and method == 'DELETE':
            _require(self.admin or self.can('deploy', 'delete'))
            return self.api.delete_deploy_history([parts[1]], self.uid)
        if method == 'GET':
            return self.read_history('/'.join(parts), limit)
        raise LookupError('业务接口不存在')
