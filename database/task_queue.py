"""Durable, bounded task queue for the Web scheduler."""
from __future__ import annotations

import json
import math
import re
import secrets
import threading
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.diagnostics import log_failure
from database.model_v4 import decode, encode
from database.operations import insert, update, utc_now

TASK_TYPES = {'balance', 'ssl', 'node', 'bastion', 'config_backup', 'database_cron'}
ACTIVE = ('queued', 'running')
current_run_log = ContextVar('current_run_log', default=None)


def next_run(task, after=None):
    if not task['enabled']:
        return None
    after = after or utc_now()
    mode = task['schedule_type']
    if mode == 'manual':
        return None
    if mode == 'interval':
        return after + timedelta(seconds=task['interval_seconds'])
    tz = ZoneInfo(task['timezone_name'])
    local = after.replace(tzinfo=timezone.utc).astimezone(tz)
    for days in range(370):
        candidate = (local + timedelta(days=days)).replace(hour=task['schedule_hour'],
                    minute=task['schedule_minute'], second=0, microsecond=0)
        if candidate <= local:
            continue
        if mode == 'weekly' and (candidate.weekday() + 1) % 7 != task['schedule_weekday']:
            continue
        if mode == 'monthly' and candidate.day != task['schedule_day']:
            continue
        return candidate.astimezone(timezone.utc).replace(tzinfo=None)
    raise ValueError('计划无法计算下次运行时间')


def _bounded(value, maximum, minimum=0):
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError('计划参数超出允许范围')
    return result


def task_fields(data, owner_id, *, managed=False):
    kind = str(data.get('task_type') or '')
    mode = str(data.get('schedule_type') or 'manual')
    if kind not in TASK_TYPES or mode not in ('manual', 'interval', 'daily', 'weekly', 'monthly'):
        raise ValueError('任务或计划类型不支持')
    if kind == 'database_cron' and not managed:
        raise ValueError('数据库任务巡检由脚本模块管理')
    name = str(data.get('task_name') or '').strip()
    if not name or len(name) > 255:
        raise ValueError('任务名称必填，最多 255 个字符')
    tz = str(data.get('timezone_name') or 'Asia/Shanghai')
    try:
        ZoneInfo(tz)
    except (ValueError, KeyError):
        raise ValueError('时区无效') from None
    return {'task_name': name, 'task_type': kind, 'owner_user_id': owner_id, 'managed': int(managed),
            'enabled': int(bool(data.get('enabled', True))), 'schedule_type': mode, 'timezone_name': tz,
            'interval_seconds': _bounded(data.get('interval_seconds') or 300, 31_536_000, 15) if mode == 'interval' else None,
            'schedule_hour': _bounded(data.get('schedule_hour') or 0, 23) if mode in ('daily', 'weekly', 'monthly') else None,
            'schedule_minute': _bounded(data.get('schedule_minute') or 0, 59) if mode in ('daily', 'weekly', 'monthly') else None,
            'schedule_weekday': _bounded(data.get('schedule_weekday') or 0, 6) if mode == 'weekly' else None,
            'schedule_day': _bounded(data.get('schedule_day') or 1, 31, 1) if mode == 'monthly' else None}


def _safe_result(value, depth=0):
    if depth > 5:
        return None
    if isinstance(value, dict):
        forbidden = re.compile(r'password|token|secret|headers|payload|command|body|raw|private|session|url|trace|(^|_)ip($|_)', re.I)
        return {str(key)[:100]: _safe_result(item, depth + 1) for key, item in list(value.items())[:60]
                if not forbidden.search(str(key)) and not isinstance(item, str)}
    if isinstance(value, list):
        return [_safe_result(item, depth + 1) for item in value[:100] if not isinstance(item, str)]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value if isinstance(value, (bool, int)) or value is None else None


class TaskQueue:
    def __init__(self, store, dispatch, workers=2):
        self.store = store
        self.dispatch = dispatch
        self.workers = workers
        self.token = secrets.token_hex(16)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._sample_due = threading.Event()
        self._threads = []

    def start(self):
        if self._threads:
            return
        with self.store._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute("SELECT id FROM TASK_RUN WHERE status_code='running'")
            for row in repo.cursor.fetchall():
                self._finish(repo, row['id'], 'interrupted', None, '上次进程退出，执行状态未知')
        for number in range(self.workers):
            thread = threading.Thread(target=self._worker, name=f'task-worker-{number + 1}', daemon=True)
            self._threads.append(thread)
            thread.start()
        thread = threading.Thread(target=self._worker, args=(True,), name='cdp-machine-alerts', daemon=True)
        self._threads.append(thread)
        thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout=2)

    @staticmethod
    def _where_owner(repo, uid, admin):
        return ('1=1', ()) if admin else ('owner_user_id=%s', (repo.user_id(uid) or -1,))

    def define(self, uid, data, identifier=None, admin=False):
        with self.store._repository(write=True, index=False) as (repo, _):
            uid_number = repo.user_id(uid)
            if not uid_number:
                raise PermissionError('任务缺少执行用户')
            row = None
            if identifier:
                where, args = ('1=1', ()) if admin else ('owner_user_id=%s', (uid_number,))
                repo.cursor.execute(f'SELECT * FROM TASK_DEFINITION WHERE id=%s AND del_flag=0 AND {where}',
                                    (identifier, *args))
                row = repo.cursor.fetchone()
                if not row:
                    raise LookupError('任务不存在')
                if row['managed']:
                    raise ValueError('系统任务的配置应从对应功能页面维护')
            fields = task_fields({**(row or {}), **data}, row['owner_user_id'] if row else uid_number)
            fields['next_run_at'] = next_run(fields)
            if row:
                update(repo, 'TASK_DEFINITION', identifier, fields)
            else:
                identifier = insert(repo, 'TASK_DEFINITION', {'task_key': 'user:' + secrets.token_hex(16), **fields})
            return self._style({'id': identifier, **fields})

    def sync_managed(self, definitions):
        with self.store._repository(write=True) as (repo, _):
            repo.cursor.execute('SELECT * FROM TASK_DEFINITION WHERE managed=1 AND del_flag=0')
            old = {row['task_key']: row for row in repo.cursor.fetchall()}
            for key, data in definitions.items():
                owner = repo.index.ids['cdp_user'].get(data.get('user_id'), 0)
                fields = task_fields(data, owner, managed=True)
                row = old.pop(key, None)
                if not row:
                    start = data.get('next_run_at')
                    fields['next_run_at'] = start if fields['enabled'] and start else next_run(fields)
                    insert(repo, 'TASK_DEFINITION', {'task_key': key, **fields})
                else:
                    changes = {name: item for name, item in fields.items() if row[name] != item}
                    if changes:
                        changes['next_run_at'] = (data.get('next_run_at') or next_run(fields)) if fields['enabled'] else None
                        update(repo, 'TASK_DEFINITION', row['id'], changes)
            for row in old.values():
                if row['enabled']:
                    update(repo, 'TASK_DEFINITION', row['id'], {'enabled': 0, 'next_run_at': None})
            repo.cursor.execute('SELECT * FROM TASK_DEFINITION WHERE enabled=1 AND del_flag=0 '
                                'AND next_run_at<=UTC_TIMESTAMP(6) ORDER BY next_run_at,id LIMIT 100')
            for task in repo.cursor.fetchall():
                self._enqueue(repo, task, 'scheduled')
                update(repo, 'TASK_DEFINITION', task['id'], {'next_run_at': next_run(task)})
        self._wake.set()

    def enqueue(self, identifier, uid='', admin=False, *, managed_key=False):
        with self.store._repository(write=True, index=False) as (repo, _):
            where, args = self._where_owner(repo, uid, admin)
            column = 'task_key' if managed_key else 'id'
            repo.cursor.execute(f'SELECT * FROM TASK_DEFINITION WHERE {column}=%s AND del_flag=0 AND {where}',
                                (identifier, *args))
            task = repo.cursor.fetchone()
            if not task:
                raise LookupError('任务不存在')
            result = self._enqueue(repo, task, 'manual')
        self._wake.set()
        return result

    def _enqueue(self, repo, task, trigger):
        repo.cursor.execute("SELECT id,status_code,started_at FROM TASK_RUN WHERE task_id=%s AND del_flag=0 "
                            "AND status_code IN ('queued','running') FOR UPDATE", (task['id'],))
        for active in repo.cursor.fetchall():
            # A crashed renewal must not suppress this user's future schedules forever.
            if (task.get('task_type') == 'bastion' and active['status_code'] == 'running'
                    and active.get('started_at') and active['started_at'] < utc_now() - timedelta(minutes=30)):
                self._finish(repo, active['id'], 'interrupted', None, '续期任务超过 30 分钟，重新核验会话')
                continue
            return {'ok': True, 'queued': False, 'already_running': True, 'run_id': str(active['id'])}
        identifier = insert(repo, 'TASK_RUN', {'task_id': task['id'], 'owner_user_id': task['owner_user_id'],
                              'task_type': task['task_type'], 'status_code': 'queued',
                              'trigger_type': trigger, 'enqueued_at': utc_now()})
        self._log(repo, identifier, 'info', '任务已入队')
        return {'ok': True, 'queued': True, 'already_running': False, 'run_id': str(identifier)}

    def delete(self, identifier, uid, admin):
        with self.store._repository(write=True, index=False) as (repo, _):
            where, args = self._where_owner(repo, uid, admin)
            repo.cursor.execute(f'SELECT * FROM TASK_DEFINITION WHERE id=%s AND del_flag=0 AND {where}',
                                (identifier, *args))
            task = repo.cursor.fetchone()
            if not task:
                raise LookupError('任务不存在')
            if task['managed']:
                raise ValueError('系统管理的任务不能删除')
            repo.cursor.execute("SELECT id,status_code FROM TASK_RUN WHERE task_id=%s AND status_code IN ('queued','running')",
                                (identifier,))
            for row in repo.cursor.fetchall():
                if row['status_code'] == 'queued':
                    self._finish(repo, row['id'], 'cancelled', None, '任务定义已删除')
            update(repo, 'TASK_DEFINITION', identifier, {'enabled': 0, 'del_flag': 1, 'next_run_at': None})
        return {'ok': True}

    @staticmethod
    def _log(repo, identifier, level, message):
        insert(repo, 'TASK_RUN_LOG', {'run_id': identifier, 'logged_at': utc_now(),
                                     'level_code': level, 'message': message[:3000]})

    def _finish(self, repo, identifier, status, result, error=''):
        update(repo, 'TASK_RUN', identifier, {'status_code': status, 'finished_at': utc_now(),
               'result_json': encode(_safe_result(result)) if result is not None else None, 'error_text': error or None})
        self._log(repo, identifier, 'error' if status in ('failed', 'interrupted') else 'info',
                  error or {'succeeded': '执行完成', 'skipped': '当前没有需要执行的检查',
                            'cancelled': '任务已取消'}.get(status, '任务结束'))

    def _claim(self, machine_alerts=False):
        lane = "r.task_type='node'" if machine_alerts else "r.task_type<>'node'"
        with self.store._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute("SELECT r.*,u.user_code FROM TASK_RUN r LEFT JOIN USER_ACCOUNT u ON u.id=r.owner_user_id "
                                f"WHERE r.status_code='queued' AND r.del_flag=0 AND {lane} AND NOT EXISTS (SELECT 1 FROM TASK_RUN other "
                                "WHERE other.status_code='running' AND other.del_flag=0 AND other.task_type=r.task_type "
                                "AND (other.owner_user_id=r.owner_user_id OR r.task_type='node')) "
                                "ORDER BY r.enqueued_at,r.id LIMIT 1")
            job = repo.cursor.fetchone()
            if job:
                repo.cursor.execute("UPDATE TASK_RUN SET status_code='running',started_at=%s,worker_token=%s,"
                                    "modifier=%s,modified=UTC_TIMESTAMP() WHERE id=%s AND status_code='queued' AND del_flag=0",
                                    (utc_now(), self.token, repo.actor, job['id']))
                if repo.cursor.rowcount != 1:
                    return None
                self._log(repo, job['id'], 'info', '开始执行 ' + job['task_type'])
            return job

    def signal_samples(self):
        # No I/O on sampling threads. Coalesce simultaneous machine transitions.
        self._sample_due.set()
        self._wake.set()

    def _queue_samples(self):
        self._sample_due.clear()
        with self.store._repository(write=True, index=False) as (repo, _):
            repo.cursor.execute("SELECT * FROM TASK_DEFINITION WHERE task_key='node' AND managed=1 "
                                "AND enabled=1 AND del_flag=0 AND schedule_type='interval' FOR UPDATE")
            task = repo.cursor.fetchone()
            if task:
                self._enqueue(repo, task, 'sample')

    def _worker(self, machine_alerts=False):
        while not self._stop.is_set():
            try:
                if machine_alerts and self._sample_due.is_set():
                    self._queue_samples()
                job = self._claim(machine_alerts)
                if not job:
                    self._wake.wait(2)
                    self._wake.clear()
                    continue

                def write_progress(level, message):
                    with self.store._repository(write=True, index=False) as (repo, _):
                        repo.cursor.execute('SELECT COUNT(*) AS total FROM TASK_RUN_LOG WHERE run_id=%s', (job['id'],))
                        if repo.cursor.fetchone()['total'] < 200:
                            self._log(repo, job['id'], str(level).lower()[:16], message)

                context = current_run_log.set(write_progress)
                try:
                    result = self.dispatch(job['task_type'], job.get('user_code') or '')
                    status = ('skipped' if result is None or result.get('skipped') else
                              'failed' if result.get('ok') is False else 'succeeded')
                    error = '检查返回失败，可在对应业务历史查看详情' if status == 'failed' else ''
                except Exception as exc:
                    log_failure('task.dispatch_error', exc)
                    result, status, error = None, 'failed', f'执行失败（{type(exc).__name__}）'
                finally:
                    current_run_log.reset(context)
                while not self._stop.is_set():
                    try:
                        with self.store._repository(write=True, index=False) as (repo, _):
                            repo.cursor.execute("SELECT id FROM TASK_RUN WHERE id=%s AND status_code='running' "
                                                "AND worker_token=%s FOR UPDATE", (job['id'], self.token))
                            if repo.cursor.fetchone():
                                self._finish(repo, job['id'], status, result, error)
                        break
                    except self.store._driver.MySQLError:
                        self._stop.wait(2)
            except Exception as exc:
                log_failure('task.worker_error', exc)
                self._stop.wait(2)

    @staticmethod
    def _style(row):
        result = dict(row)
        for name in ('id', 'task_id', 'owner_user_id', 'run_id'):
            if name in result:
                result[name] = str(result[name])
        for name, value in list(result.items()):
            if isinstance(value, datetime):
                result[name] = value.isoformat(timespec='seconds') + 'Z'
        if 'result_json' in result:
            result['result'] = decode(result.pop('result_json'))
        result.pop('worker_token', None)
        return result

    def list(self, uid, admin, *, runs=False, limit=100, status=None):
        with self.store._repository(index=False) as (repo, _):
            where, values = self._where_owner(repo, uid, admin)
            if runs:
                if status in ('queued', 'running', 'succeeded', 'failed', 'skipped', 'interrupted', 'cancelled'):
                    where += ' AND status_code=%s'
                    values = (*values, status)
                repo.cursor.execute(f'SELECT * FROM TASK_RUN WHERE {where} AND del_flag=0 ORDER BY enqueued_at DESC,id DESC LIMIT %s',
                                    (*values, limit))
            else:
                repo.cursor.execute(f'SELECT * FROM TASK_DEFINITION WHERE {where} AND del_flag=0 ORDER BY next_run_at,id LIMIT %s',
                                    (*values, limit))
            return [self._style(row) for row in repo.cursor.fetchall()]

    def get(self, task_id, uid, admin):
        with self.store._repository(index=False) as (repo, _):
            where, args = self._where_owner(repo, uid, admin)
            repo.cursor.execute(f'SELECT * FROM TASK_DEFINITION WHERE id=%s AND del_flag=0 AND {where}', (task_id, *args))
            row = repo.cursor.fetchone()
            if not row:
                raise LookupError('任务不存在')
            return self._style(row)

    def cancel(self, run_id, uid, admin):
        with self.store._repository(write=True, index=False) as (repo, _):
            where, args = self._where_owner(repo, uid, admin)
            repo.cursor.execute(f'SELECT status_code FROM TASK_RUN WHERE id=%s AND del_flag=0 AND {where}', (run_id, *args))
            row = repo.cursor.fetchone()
            if not row:
                raise LookupError('任务运行记录不存在')
            if row['status_code'] != 'queued':
                raise ValueError('仅排队中的任务可以取消')
            self._finish(repo, run_id, 'cancelled', None, '已取消排队任务')
            return {'ok': True}

    def logs(self, run_id, uid, admin):
        with self.store._repository(index=False) as (repo, _):
            where, args = self._where_owner(repo, uid, admin)
            repo.cursor.execute(f'SELECT * FROM TASK_RUN WHERE id=%s AND del_flag=0 AND {where}', (run_id, *args))
            run = repo.cursor.fetchone()
            if not run:
                raise LookupError('任务运行记录不存在')
            repo.cursor.execute('SELECT id,logged_at,level_code,message FROM TASK_RUN_LOG '
                                'WHERE run_id=%s AND del_flag=0 ORDER BY logged_at,id LIMIT 300', (run_id,))
            return {'run': self._style(run), 'logs': [self._style(row) for row in repo.cursor.fetchall()]}
