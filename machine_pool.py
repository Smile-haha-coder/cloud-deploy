"""One shared background sampler for registered machines."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import shlex
import threading
import time

from backend.diagnostics import LOG, log_failure
from bastion_sessions import session_id, session_is_alive
from database import machine_pool as db
from node_sampler import MAX_BATCH, POLL_SECONDS, SAMPLE_SECONDS, STALE_SECONDS, sampler_command
from ops_collectors import pool_script


COLLECTION_ERRORS = {
    'no_usable_session': '无有效堡垒机会话',
    'pool_offline': '后台采集未运行',
    'unsupported_machine': '该机器暂不支持后台采集',
    'ssh_key_missing': '会话密钥缺失或不可读取',
    'session_target_mismatch': '会话目标与机器配置不匹配',
    'timeout': '连接或采集超时',
    'authentication_failed': 'SSH 认证失败',
    'connection_failed': 'SSH 连接失败',
    'command_failed': '采集命令执行失败',
    'invalid_output': '采集结果无法解析',
    'overview_failed': '读取节点指标失败',
    'direct_credentials_missing': '缺少可用的 SSH 直连用户名和密码或密钥',
    'sampler_starting': '远端采样脚本正在启动',
    'sampler_unavailable': '远端采样脚本无法安装或读取，请检查 Python 3 和目录权限',
    'sampler_stale': '远端采样文件未更新',
    'sampler_clock': '节点时间与 Web 服务相差过大',
    'collection_failed': '采集失败',
}


def collection_error(raw):
    message = str(raw.get('error') or '').lower()
    if any(word in message for word in ('timeout', 'timed out', '超时')):
        return 'timeout'
    if any(word in message for word in ('auth', '认证', '鉴权', 'permission denied', 'publickey')):
        return 'authentication_failed'
    return 'command_failed' if raw.get('ssh_connected') else 'connection_failed'


def selected_machine(settings, machine_id):
    return settings['mode'] == 'all' or (
        settings['mode'] == 'selected' and str(machine_id) in settings['machine_ids'])


@dataclass
class CollectorConnection:
    target: tuple
    client: object
    jump: object
    session: dict | None
    sudo_retry_after: float = 0

    def active(self):
        transport = self.client.get_transport()
        return bool(transport and transport.is_active())

    def usable(self):
        return self.active() and (self.session is None or session_is_alive(self.session))


class CollectorRun:
    """Stops work from a previous lock session, including after a reconnect."""

    def __init__(self, stop_event):
        self.stop_event = stop_event
        self.cancelled = threading.Event()
        self.deadline = 0.0

    def heartbeat(self, connection):
        started = time.monotonic()
        if self.deadline and self.is_set():
            raise TimeoutError('机器池采集锁心跳超时')
        connection.ping(reconnect=False)
        # Leave time for in-flight writes before MySQL can expire the session.
        self.deadline = started + db.COLLECTOR_LOCK_IDLE_SECONDS - 10

    def is_set(self):
        return self.stop_event.is_set() or self.cancelled.is_set() or time.monotonic() >= self.deadline


class SnapshotCache:
    def __init__(self, store, conf):
        path = Path(conf) / 'redis.env'
        keys = {'HOST', 'PORT', 'DATABASE', 'PASSWORD', 'MAX_CONNECTIONS', 'TIMEOUT_SECONDS',
                'POOL_WAIT_SECONDS', 'CONNECT_TIMEOUT_SECONDS', 'SOCKET_TIMEOUT_SECONDS'}
        settings = {}
        if path.is_file():
            for line in path.read_text(encoding='utf-8-sig').splitlines():
                key, _, value = line.partition('=')
                if key.startswith('CDP_REDIS_') and key[10:] in keys:
                    settings[key] = value
        settings.update({f'CDP_REDIS_{key}': os.environ[f'CDP_REDIS_{key}'] for key in keys
                         if f'CDP_REDIS_{key}' in os.environ})
        self.client = None
        self.retry_at = 0.0
        self.last_success_at = None
        self.last_error_at = None
        self.last_error_type = ''
        self._health_lock = threading.Lock()
        self._probe_lock = threading.Lock()
        location = store._connection_options
        namespace = ':'.join(str(location[key]) for key in ('host', 'port', 'database'))
        self.prefix = 'cdp:machine-pool:v2:' + hashlib.sha256(namespace.encode()).hexdigest()[:16] + ':'
        self.stream = self.prefix + 'archive'
        self.rollups = self.prefix + 'rollups'
        self.archived_at = self.prefix + 'archive-at'
        if settings.get('CDP_REDIS_HOST'):
            try:
                import redis
                legacy_timeout = settings.get('CDP_REDIS_TIMEOUT_SECONDS', '2')
                pool_wait = float(settings.get('CDP_REDIS_POOL_WAIT_SECONDS', legacy_timeout))
                connect_timeout = float(settings.get('CDP_REDIS_CONNECT_TIMEOUT_SECONDS', legacy_timeout))
                socket_timeout = float(settings.get('CDP_REDIS_SOCKET_TIMEOUT_SECONDS', legacy_timeout))
                max_connections = int(settings.get('CDP_REDIS_MAX_CONNECTIONS', '24'))
                if (not 0 < pool_wait <= 60 or not 0 < connect_timeout <= 60 or
                        not 0 < socket_timeout <= 60 or not 1 <= max_connections <= 100):
                    raise ValueError('Redis 连接池与超时配置超出允许范围')
                pool = redis.BlockingConnectionPool(
                    host=settings['CDP_REDIS_HOST'], port=int(settings.get('CDP_REDIS_PORT', '6379')),
                    db=int(settings.get('CDP_REDIS_DATABASE', '15')),
                    password=settings.get('CDP_REDIS_PASSWORD') or None,
                    socket_connect_timeout=connect_timeout, socket_timeout=socket_timeout, timeout=pool_wait,
                    max_connections=max_connections,
                    health_check_interval=30, decode_responses=True,
                )
                self.client = redis.Redis(connection_pool=pool)
            except (ImportError, TypeError, ValueError) as exc:
                log_failure('machine_pool.redis_config', exc)

    def _key(self, pair):
        return self.prefix + hashlib.sha256(json.dumps(pair, ensure_ascii=False).encode()).hexdigest()

    def _call(self, operation):
        if not self.client:
            return None
        with self._health_lock:
            retry_at = self.retry_at
        if time.monotonic() < retry_at:
            return None
        probe = retry_at > 0
        if probe and not self._probe_lock.acquire(blocking=False):
            return None
        try:
            with self._health_lock:
                if time.monotonic() < self.retry_at:
                    return None
            try:
                result = operation(self.client)
                with self._health_lock:
                    self.last_success_at = time.time()
                    if self.retry_at == retry_at:
                        self.retry_at = 0.0
                return result
            except Exception as exc:
                with self._health_lock:
                    self.retry_at = time.monotonic() + 30
                    self.last_error_at = time.time()
                    self.last_error_type = type(exc).__name__
                log_failure('machine_pool.redis_fallback', exc)
        finally:
            if probe:
                self._probe_lock.release()
        return None

    def health_view(self):
        if not self.client:
            return {'state': 'disabled', 'last_success_at': None, 'last_error_at': None, 'last_error_type': ''}
        with self._health_lock:
            state = ('fallback' if self.retry_at else
                     'ready' if self.last_success_at is not None else 'checking')
            return {'state': state,
                    'last_success_at': datetime.fromtimestamp(self.last_success_at, timezone.utc).isoformat()
                    if self.last_success_at else None,
                    'last_error_at': datetime.fromtimestamp(self.last_error_at, timezone.utc).isoformat()
                    if self.last_error_at else None,
                    'last_error_type': self.last_error_type}

    def read(self, pairs, *, include_details=False):
        if not pairs:
            return {}
        keys = [self._key(pair) for pair in pairs]
        if include_details:
            keys += [key + ':details' for key in keys]
        data = self._call(lambda redis: redis.mget(keys))
        if data is None:
            return None
        output = {}
        for index, pair in enumerate(pairs):
            if not data[index]:
                continue
            try:
                value = json.loads(data[index])
            except ValueError:
                continue
            if not isinstance(value, dict):
                continue
            if include_details and data[index + len(pairs)]:
                try:
                    details = json.loads(data[index + len(pairs)])
                except ValueError:
                    details = None
                if isinstance(details, dict) and details.get('machine_id') == value.get('machine_id'):
                    value.update(details)
            output[pair] = value
        return output

    def _log_key(self, machine_id):
        return self.prefix + 'log:' + str(machine_id)

    def publish(self, pair, snapshot, records, *, run=None):
        def write(redis):
            with redis.pipeline() as pipe:
                for record in records:
                    pipe.xadd(self.stream, {'data': json.dumps(record, separators=(',', ':'))})
                if records[0].get('log'):
                    key = self._log_key(snapshot['machine_id'])
                    log = {name: snapshot[name] for name in ('attempted_at', 'state', 'error')}
                    pipe.xadd(key, {'data': json.dumps(log)}, maxlen=120)
                    pipe.expire(key, 86400)
                if run is not None and run.is_set():
                    return False
                pipe.execute()
            # Advance the live sampling cursor only after Redis accepts the archive records.
            if run is not None and run.is_set():
                return False
            return redis.setex(self._key(pair), max(300, STALE_SECONDS), json.dumps(snapshot, separators=(',', ':')))
        return self._call(write)

    def put_details(self, pair, details, ttl, *, run=None):
        def write(redis):
            payload = json.dumps(details)
            if run is not None and run.is_set():
                return False
            return redis.setex(self._key(pair) + ':details', ttl, payload)
        return self._call(write)

    def live_logs(self, machine_id):
        rows = self._call(lambda redis: redis.xrevrange(self._log_key(machine_id), count=100))
        return [json.loads(fields['data']) for _, fields in rows] if rows is not None else None

    def archive_status(self, now):
        def read(redis):
            with redis.pipeline(transaction=False) as pipe:
                pipe.xlen(self.stream)
                pipe.xrange(self.stream, count=1)
                pipe.zcount(self.rollups, '-inf', now)
                pipe.get(self.archived_at)
                count, first, rollups, archived = pipe.execute()
            oldest = int(first[0][0].split('-', 1)[0]) / 1000 if first else None
            return count, oldest, rollups, float(archived) if archived else None
        return self._call(read)

    def archive_batch(self, limit, now, *, ready):
        def read(redis):
            with redis.pipeline(transaction=False) as pipe:
                if ready:
                    pipe.xrange(self.stream, count=limit)
                pipe.zrangebyscore(self.rollups, '-inf', now, start=0, num=limit)
                result = pipe.execute()
            rows, rollups = result if ready else ([], result[0])
            return rows, rollups
        return self._call(read)

    def acknowledge(self, ids, rollups, deferred, now):
        def write(redis):
            if deferred:
                redis.zadd(self.rollups, {json.dumps(key): key[2] + 60 for key in deferred})
            with redis.pipeline() as pipe:
                if ids:
                    pipe.xdel(self.stream, *ids)
                if rollups:
                    pipe.zrem(self.rollups, *rollups)
                pipe.set(self.archived_at, now)
                pipe.execute()
                return True
        return self._call(write)


class MachinePool:
    def __init__(self, api, store, conf, metric_value):
        self.api = api
        self.store = store
        self.conf = Path(conf)
        self.metric_value = metric_value
        self.default_interval = min(86400, max(30, int(os.environ.get('CDP_MACHINE_POOL_INTERVAL_SECONDS', '60'))))
        self.interval = self.default_interval
        self.cache = SnapshotCache(store, conf)
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.retention_wake = threading.Event()
        self.thread = None
        self.archive_thread = None
        self.retention_thread = None
        self._archive_error = False
        self._retention_error = False
        self._retention_retry_seconds = 60
        self._retention_retry_at = 0.0
        self._collector_run = None
        self._collector_state = 'starting'
        self._last_sync_at = None
        self._last_sync_error = ''
        self._fallback_queue = Queue(maxsize=5000)
        self._fallback_pending = []
        self._fallback_dropped = 0
        self._fallback_last_drop_at = None
        self._fallback_last_warning = -math.inf
        self._fallback_lock = threading.Lock()
        self._fallback_live = {}
        self._fallback_live_lock = threading.Lock()
        self._connections = {}
        self._connection_lock = threading.Lock()
        self._sampling = {}
        self._details = {}
        self._retiring = {}
        self._detail_due = {}
        self._retry_after = {}
        self._policy = None
        self._inventory_ids = None
        self._unavailable = {}

    def start(self):
        if not self.thread or not self.thread.is_alive():
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._loop, name='cdp-machine-sync', daemon=True)
            self.thread.start()
        if not self.archive_thread or not self.archive_thread.is_alive():
            self.archive_thread = threading.Thread(target=self._archive_loop, name='cdp-machine-archive', daemon=True)
            self.archive_thread.start()
        if not self.retention_thread or not self.retention_thread.is_alive():
            self.retention_thread = threading.Thread(target=self._retention_loop, name='cdp-machine-retention', daemon=True)
            self.retention_thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        self.retention_wake.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2)
        if self.archive_thread and self.archive_thread.is_alive():
            self.archive_thread.join(timeout=2)
        if self.retention_thread and self.retention_thread.is_alive():
            self.retention_thread.join(timeout=2)

    def _fallback_count(self):
        with self._fallback_lock:
            return self._fallback_queue.qsize() + len(self._fallback_pending)

    def _archive_loop(self):
        settings = None
        refresh_at = 0
        drain_until = None
        while True:
            if self.stop_event.is_set():
                remaining = self._fallback_count()
                if not remaining:
                    break
                if drain_until is None:
                    drain_until = time.monotonic() + 5
                if time.monotonic() >= drain_until:
                    LOG.warning('machine_pool.fallback_unflushed pending_batches=%s', remaining)
                    break
            try:
                now = time.time()
                if drain_until is None and self.cache.client and (settings is None or time.monotonic() >= refresh_at):
                    settings = db.read_settings(self.store)
                    refresh_at = time.monotonic() + 15
                policy = self._policy or {}
                if settings and settings['revision'] > policy.get('revision', -1):
                    policy = settings
                self._archive_once(policy, now)
            except Exception as exc:
                self._archive_error = True
                log_failure('machine_pool.archive_error', exc)
                if self.stop_event.is_set():
                    log_failure('machine_pool.fallback_unflushed', RuntimeError(
                        f'{self._fallback_count()} 个后备批次未写入 MySQL'))
                    break
                self.stop_event.wait(4)
            if self.stop_event.is_set() and self._fallback_count():
                time.sleep(0.2)
            else:
                self.stop_event.wait(1)

    def _retention_loop(self):
        retry_seconds = 60
        next_run = time.monotonic()
        while not self.stop_event.is_set():
            delay = next_run - time.monotonic()
            if delay > 0:
                self.retention_wake.wait(delay)
            self.retention_wake.clear()
            if self.stop_event.is_set():
                break
            try:
                with db.collector_lease(self.store, archive=True) as lease:
                    if not lease:
                        next_run = time.monotonic() + 5
                        continue
                    backlog = db.expire_history(self.store)
                self._retention_error = False
                self._retention_retry_at = 0.0
                retry_seconds = 60
                next_run = time.monotonic() + (5 if backlog else 60)
            except Exception as exc:
                self._retention_error = True
                self._retention_retry_seconds = retry_seconds
                self._retention_retry_at = time.time() + retry_seconds
                log_failure('machine_pool.retention_error', exc)
                next_run = time.monotonic() + retry_seconds
                retry_seconds = min(retry_seconds * 2, 900)

    def _archive_once(self, settings, now):
        status = self.cache.archive_status(now)
        limit = settings.get('archive_batch_size', db.DEFAULT_ARCHIVE_BATCH)
        interval = settings.get('archive_interval_seconds', db.DEFAULT_ARCHIVE_INTERVAL)
        count, oldest, due, _ = status or (0, None, 0, None)
        ready = oldest is not None and (count >= limit or now - oldest >= interval)
        has_fallback = bool(self._fallback_pending or not self._fallback_queue.empty())
        if not (ready or due or has_fallback):
            return
        with db.collector_lease(self.store, archive=True) as lease:
            if not lease:
                return
            with self._fallback_lock:
                while len(self._fallback_pending) < 100:
                    try:
                        self._fallback_pending.append(self._fallback_queue.get_nowait())
                    except Empty:
                        break
                fallback_batch = list(self._fallback_pending[:100])
            if fallback_batch:
                fallback_records = [record for kind, _, _, payload in fallback_batch
                                    if kind == 'snapshot' for record in payload]
                if fallback_records:
                    db.write_archive(self.store, fallback_records, include_open=True)
                for kind, _, machine_id, payload in fallback_batch:
                    if kind == 'details':
                        db.write_details(self.store, machine_id, payload)
                with self._fallback_lock:
                    for _ in fallback_batch:
                        self._fallback_pending.pop(0)
                        self._fallback_queue.task_done()
            if ready or due:
                rows, rollups = self.cache.archive_batch(limit, now, ready=ready) or ([], [])
                if rows or rollups:
                    records = [json.loads(fields['data']) for _, fields in rows]
                    deferred = db.write_archive(self.store, records, [tuple(json.loads(key)) for key in rollups])
                    self._archive_error = not self.cache.acknowledge([key for key, _ in rows], rollups, deferred, time.time())
                else:
                    self._archive_error = False
            else:
                self._archive_error = False

    def archive_view(self):
        status = self.cache.archive_status(time.time())
        fallback_pending = self._fallback_count()
        redis_health = self.cache.health_view()
        extra = {'fallback_pending': fallback_pending, 'fallback_dropped': self._fallback_dropped,
                 'fallback_last_drop_at': self._iso(self._fallback_last_drop_at),
                 'retention_error': self._retention_error,
                 'retention_retry_at': self._iso(self._retention_retry_at) if self._retention_retry_at else None,
                 'redis': redis_health}
        if status is None:
            return {'state': 'fallback' if self.cache.client else 'disabled',
                    'pending': fallback_pending, **extra}
        count, oldest, due, at = status
        return {'state': 'error' if self._archive_error else 'running', 'pending': count + fallback_pending,
                'redis_pending': count, 'due_rollups': due, 'oldest_at': self._iso(oldest),
                'archived_at': self._iso(at), **extra}

    @staticmethod
    def _iso(stamp):
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp is not None else None

    def collection_logs(self, machine_id, *, historical):
        rows = db.read_logs(self.store, machine_id) if historical else self.cache.live_logs(machine_id)
        if rows is None:
            return {'ok': True, 'items': [], 'live_available': False}
        return {'ok': True, 'live_available': True, 'items': [
            {**row, 'attempted_at': self._iso(row['attempted_at']), 'reason': COLLECTION_ERRORS.get(row['error'], '')}
            for row in rows]}

    def _loop(self):
        live = ThreadPoolExecutor(max_workers=12, thread_name_prefix='cdp-sampler')
        details = ThreadPoolExecutor(max_workers=4, thread_name_prefix='cdp-docker')
        try:
            self._collect(live, details)
        finally:
            live.shutdown(wait=False)
            details.shutdown(wait=False, cancel_futures=True)

    def _collect(self, live, details):
        while not self.stop_event.is_set():
            run = None
            try:
                with db.collector_lease(self.store) as lease:
                    if not lease:
                        self._collector_state = 'standby'
                    else:
                        run = CollectorRun(self.stop_event)
                        self._collector_run = run
                        self._collector_state = 'starting'
                        LOG.info('machine_pool.lease_acquired')
                        try:
                            changed = True
                            while not self.stop_event.is_set():
                                started = time.monotonic()
                                changed = changed or self.wake.is_set()
                                self.wake.clear()
                                run.heartbeat(lease)
                                self.sync(live, details, run, changed=changed)
                                if run.is_set():
                                    if self.stop_event.is_set():
                                        break
                                    raise TimeoutError('机器池采集轮次超出锁心跳时间')
                                self._last_sync_at = time.time()
                                self._last_sync_error = ''
                                self._collector_state = 'collecting'
                                changed = False
                                self.wake.wait(max(0, POLL_SECONDS - (time.monotonic() - started)))
                        finally:
                            run.cancelled.set()
                            self._collector_run = None
                            # Close the SSH transports before another backend can take the lease.
                            with self._connection_lock:
                                remaining, self._connections = self._connections, {}
                            for entry in remaining.values():
                                self._close_connection(entry)
            except Exception as exc:
                self._collector_state = 'recovering'
                self._last_sync_error = type(exc).__name__
                log_failure('machine_pool.sync_error', exc)
            finally:
                if run is not None:
                    # Keep running futures tracked until they exit. Cancelling
                    # pending jobs leaves the same bounded pools available for takeover.
                    for future in (*self._sampling.values(), *self._details.values()):
                        future.cancel()
                    LOG.info('machine_pool.lease_released')
            self.stop_event.wait(POLL_SECONDS)

    def read(self, keys, *, durable=False, include_details=False):
        keys = list(dict.fromkeys(keys))
        hot = {} if durable else (self.cache.read(keys, include_details=include_details) or {})
        found = {key: {**row, 'source': 'redis'} for key, row in hot.items()
            if self._inventory_ids is None or self._inventory_ids.get(key) == row.get('machine_id')}
        if not durable:
            with self._fallback_live_lock:
                local = {key: self._fallback_live.get(key) for key in keys}
            for key, row in local.items():
                if not row or (self._inventory_ids is not None and self._inventory_ids.get(key) != row.get('machine_id')):
                    continue
                previous = found.get(key)
                if not previous:
                    found[key] = {**row, 'source': 'fallback'}
                    continue
                newer_sample = (row.get('sampled_at') or 0) > (previous.get('sampled_at') or 0)
                merged = {**previous, **({name: value for name, value in row.items()
                                         if name not in ('containers', 'containers_at', 'resources',
                                                         'resources_at', 'swarm')} if newer_sample else {})}
                for name, stamp_name in (('containers', 'containers_at'), ('resources', 'resources_at')):
                    if name in row and (row.get(stamp_name) or 0) >= (previous.get(stamp_name) or 0):
                        merged[name] = row[name]
                        merged[stamp_name] = row.get(stamp_name)
                if 'swarm' in row and ((row.get('swarm') or {}).get('collected_at') or 0) >= (
                        (previous.get('swarm') or {}).get('collected_at') or 0):
                    merged['swarm'] = row['swarm']
                if newer_sample:
                    merged['source'] = 'fallback'
                found[key] = merged
        missing = [key for key in keys if key not in found]
        if missing:
            found.update({key: {**row, 'source': 'mysql'} for key, row in db.read_snapshots(self.store, missing).items()})
        policy = db.read_settings(self.store) if durable and found else self._policy
        if policy and policy['mode'] != 'all':
            return {key: row for key, row in found.items() if selected_machine(policy, row.get('machine_id'))}
        return found

    def snapshot_view(self, pair, snapshot, *, managed=True, now=None):
        row = dict(snapshot or {})
        if not managed:
            return {**row, 'state': 'disabled', 'reason': '机器未启用后台采集'}
        stamp = row.get('sampled_at') or 0
        reason = self._unavailable.get(pair)
        if reason or row.get('state') == 'error':
            code = reason or row.get('error')
            return {**row, 'state': 'error', 'reason': COLLECTION_ERRORS.get(code, '后台采集失败')}
        if stamp and (now if now is not None else time.time()) - stamp > self.fresh_seconds:
            return {**row, 'state': 'stale', 'reason': '实时采样已过期'}
        if not stamp or row.get('state') != 'ok':
            message = COLLECTION_ERRORS.get(row.get('error'))
            if not message and not (self.thread and self.thread.is_alive()):
                message = COLLECTION_ERRORS['pool_offline']
            return {**row, 'state': 'waiting' if not message or row.get('state') == 'waiting' else 'error',
                    'reason': message or '等待首次采样'}
        return {**row, 'reason': ''}

    def managed_pairs(self, keys):
        policy = self._policy or db.read_settings(self.store)
        if policy['mode'] == 'all':
            return set(keys)
        if policy['mode'] == 'off':
            return set()
        inventory = self._inventory_ids
        if inventory is None:
            inventory = self._inventory_map(db.read_inventory(self.store))
        ids = set(policy['machine_ids'])
        return {key for key in keys if inventory.get(key) in ids}

    @staticmethod
    def _inventory_map(rows):
        return {(row['target_region'], row['target_role']): str(row['id']) for row in rows}

    def _supported(self, row):
        return self.api._machine_conn_type({'conn_type': row['conn_type']},
                                           {'region_type': row['region_type']}) in ('bastion', 'direct')

    @property
    def fresh_seconds(self):
        return STALE_SECONDS

    @property
    def detail_fresh_seconds(self):
        return max(180, self.interval * 3)

    def settings_view(self):
        settings, rows = db.read_catalog(self.store)
        interval = settings['collection_interval_seconds'] or self.default_interval
        thread_alive = bool(self.thread and self.thread.is_alive() and not self.stop_event.is_set())
        running = thread_alive
        run = self._collector_run
        lease_owned = bool(running and run and not run.is_set())
        collector_state = self._collector_state if running else 'stopped'
        if running and run and run.deadline and not lease_owned:
            collector_state = 'stalled'
        cutoff = time.time() - self.fresh_seconds
        heartbeats = self.cache.read([(row['region_code'], row['machine_role']) for row in rows]) or {}
        with self._fallback_live_lock:
            fallback_live = dict(self._fallback_live)
        sampling = self._sampling.copy()
        mode = settings['mode']
        selected = set(settings['machine_ids'])
        items = []
        for row in rows:
            mid = str(row['id'])
            hot = heartbeats.get((row['region_code'], row['machine_role'])) or {}
            local = fallback_live.get((row['region_code'], row['machine_role'])) or {}
            if local and (local.get('attempted_at') or 0) > (hot.get('attempted_at') or 0):
                hot = local
            if hot.get('machine_id') != mid:
                hot = {}
            attempted = row['attempted_at'].replace(tzinfo=timezone.utc).timestamp() if row['attempted_at'] else None
            sampled = row['sampled_at'].replace(tzinfo=timezone.utc).timestamp() if row['sampled_at'] else None
            state_code, error_code = row['state_code'], row['error_code']
            if (hot.get('attempted_at') or 0) >= (attempted or 0) and hot:
                attempted, sampled = hot.get('attempted_at'), hot.get('sampled_at') or sampled
                state_code, error_code = hot.get('state'), hot.get('error')
            supported = self._supported(row)
            enabled = supported and (mode == 'all' or (mode == 'selected' and mid in selected))
            if not supported:
                state, reason = 'unsupported', 'SSH 直连机器不使用共享堡垒机会话'
            elif not enabled:
                state, reason = 'disabled', '后台采集已关闭' if settings['mode'] == 'off' else '未选入采集范围'
            elif state_code == 'ok' and sampled is not None and sampled >= cutoff:
                state, reason = 'online', ''
            elif not running:
                state, reason = 'disconnected', '后台采集线程未运行'
            elif self.api._machine_conn_type({'conn_type': row['conn_type']},
                                             {'region_type': row['region_type']}) == 'bastion' and not row['has_session']:
                state, reason = 'disconnected', '无有效堡垒机会话'
            elif state_code == 'error' and attempted is not None and attempted >= cutoff:
                state, reason = 'disconnected', COLLECTION_ERRORS.get(error_code, '采集失败')
            elif collector_state in ('starting', 'standby', 'recovering', 'stalled') and (
                    sampled is None or sampled < cutoff):
                state, reason = 'syncing', {
                    'starting': '采集服务正在启动',
                    'standby': '本实例等待采集锁，暂无新心跳',
                    'recovering': '采集服务正在重连',
                    'stalled': '采集调度超时，等待恢复',
                }[collector_state]
            elif mid in sampling and not sampling[mid].done() and sampled is None:
                state, reason = 'syncing', ''
            elif state_code == 'waiting':
                state, reason = 'waiting', COLLECTION_ERRORS.get(error_code, '等待首次采集')
            elif state_code == 'error':
                state, reason = 'disconnected', COLLECTION_ERRORS.get(error_code, '采集失败')
            elif sampled is None:
                state, reason = 'waiting', '等待首次采集'
            elif sampled < cutoff:
                state, reason = 'disconnected', '心跳超时，未收到新指标'
            else:
                state, reason = 'online', ''
            items.append({
                'id': mid, 'region': row['region_code'], 'region_name': row['region_name'],
                'role': row['machine_role'], 'ip': row['ip_address'],
                'supported': supported, 'enabled': enabled, 'state': state, 'reason': reason,
                'attempted_at': self._iso(attempted), 'sampled_at': self._iso(sampled),
            })
        return {'ok': True, 'settings': {**settings, 'collection_interval_seconds': interval},
                'items': items, 'running': running, 'lease_owned': lease_owned,
                'collector_state': collector_state,
                'last_sync_at': self._iso(self._last_sync_at) if self._last_sync_at else None,
                'last_sync_error': self._last_sync_error, 'interval_seconds': interval,
                'archive': self.archive_view(),
                'sample_poll_seconds': POLL_SECONDS, 'sample_interval_seconds': SAMPLE_SECONDS}

    def save_settings(self, mode, machine_ids, revision, *, collection_interval=None, refresh_interval=None,
                      archive_interval=None, archive_batch=None, retention=None):
        eligible = set()
        if machine_ids:
            rows = db.read_inventory(self.store)
            eligible = {str(row['id']) for row in rows if self._supported(row)}
        result = db.write_settings(self.store, mode, machine_ids, revision, eligible,
                                   collection_interval=collection_interval, refresh_interval=refresh_interval,
                                   archive_interval=archive_interval, archive_batch=archive_batch, retention=retention)
        if result is not None:
            self._policy = result
            self.wake.set()
            if retention:
                self.retention_wake.set()
            result['collection_interval_seconds'] = result['collection_interval_seconds'] or self.default_interval
        return result

    @staticmethod
    def public_snapshot(snapshot, include_cluster=False):
        swarm = snapshot.get('swarm') or {}
        usage = swarm.get('usage')
        public_swarm = {'usage': usage} if isinstance(usage, dict) else {}
        if swarm.get('collected_at'):
            public_swarm['collected_at'] = swarm['collected_at']
        if include_cluster and isinstance(swarm.get('snapshot'), dict):
            public_swarm['snapshot'] = swarm['snapshot']
        stats = snapshot.get('stats')
        if isinstance(stats, dict) and 'cpu_sample' in stats:
            stats = {key: value for key, value in stats.items() if key != 'cpu_sample'}
        return {key: snapshot.get(key) for key in ('attempted_at', 'sampled_at', 'state', 'error', 'source')} | {
            'stats': stats,
            'swarm': public_swarm, 'reason': snapshot.get('reason', ''),
        }

    def sync(self, live, detail_pool, run=None, *, changed=False):
        run = self.stop_event if run is None else run
        now = time.monotonic()
        settings = db.read_settings(self.store)
        if run.is_set():
            return
        if self._policy and self._policy['revision'] > settings['revision']:
            settings = self._policy
        else:
            self._policy = settings
        self.interval = settings['collection_interval_seconds'] or self.default_interval
        self._retiring = {mid: future for mid, future in self._retiring.items() if not future.done()}
        for jobs in (self._sampling, self._details):
            for mid, future in list(jobs.items()):
                if future.done():
                    del jobs[mid]
                    if not future.cancelled():
                        try:
                            result = future.result()
                            if jobs is self._sampling:
                                self._retry_after[mid] = now + 15 if result else 0
                        except Exception as exc:
                            log_failure('machine_pool.worker_error', exc)

        candidates = defaultdict(list)
        enabled = settings['mode'] == 'all' or (settings['mode'] == 'selected' and settings['machine_ids'])
        if enabled:
            selected = set(settings['machine_ids']) if settings['mode'] == 'selected' else None
            for row, session in db.active_sessions(self.store):
                mid = str(row['machine_id'])
                if (selected is None or mid in selected) and session_is_alive(session) and session_id(session):
                    candidates[mid].append((row, session))
        if run.is_set():
            return

        if changed or now >= getattr(self, '_config_due', 0):
            self._cfg = self.store.load_global_config(with_monitor_history=False) if enabled else {}
            self._config_due = now + 15 if enabled else 0
            if changed:
                self._detail_due.clear()
                self._retry_after.clear()
        if run.is_set():
            return
        cfg = self._cfg
        inventory = db.read_inventory(self.store) if enabled else []
        self._inventory_ids = self._inventory_map(inventory) if enabled else None
        unavailable = {}
        if enabled:
            prefs = {}
            for row in inventory:
                mid = str(row['id'])
                if not selected_machine(settings, mid):
                    continue
                kind = self.api._machine_conn_type({'conn_type': row['conn_type']}, {'region_type': row['region_type']})
                if kind == 'direct':
                    candidates[mid] = [(row, None)]
                elif mid not in candidates:
                    pair = row['target_region'], row['target_role']
                    unavailable[pair] = 'no_usable_session' if kind == 'bastion' else 'unsupported_machine'
        self._unavailable = unavailable
        mon = (cfg.get('node_monitor') or {}).get('node_alerts') or {}
        rules = [rule for rule in mon.get('rules', []) if isinstance(rule, dict) and rule.get('enabled') is not False]
        # Docker and Swarm belong on every resource snapshot. Gating them on an
        # alert type left the Docker page and Swarm alerts without collected data.
        docker_needed = True
        service_names = [str(rule.get('service_name') or '') for rule in rules if rule.get('type') == 'swarm_restart']
        hot = self.cache.read([(row['target_region'], row['target_role']) for row, _ in
                               (entries[0] for entries in candidates.values())]) or {}

        for mid, entries in list(candidates.items()):
            if run.is_set():
                return
            if mid in self._retiring:
                continue
            row, _ = entries[0]
            region, role = row['target_region'], row['target_role']
            previous = hot.get((region, role)) or {}
            if previous.get('machine_id') != mid:
                previous = {}
            has_sample = row['last_sample'] is not None or bool(previous.get('sampled_at'))
            rc = (cfg.get('regions') or {}).get(region) or {}
            machine = next((m for m in rc.get('machines', []) if m.get('role') == role), None)
            direct = entries[0][1] is None
            if not machine or self.api._machine_conn_type(machine, rc) != ('direct' if direct else 'bastion'):
                del candidates[mid]
                continue
            if direct and (mid not in self._sampling and now >= self._retry_after.get(mid, 0)
                           or mid not in self._details and has_sample and now >= self._detail_due.get(mid, 0)):
                entries = [(dict(row, direct_target=self._direct_target(cfg, region, rc, machine, prefs)), None)]
            if mid not in self._sampling and now >= self._retry_after.get(mid, 0):
                self._sampling[mid] = live.submit(self._sample_machine, rc, machine, entries, previous, run)
            if not has_sample or mid in self._details or now < self._detail_due.get(mid, 0):
                continue
            with self._connection_lock:
                connection = self._connections.get(mid)
            if not connection or not connection.usable():
                continue
            kind = str(machine.get('deploy_role') or role).lower()
            manager = 'manager' in kind or kind in ('standalone_swarm', 'mgr', 'master')
            swarm_needed = manager or 'worker' in kind
            script = pool_script(docker_needed, swarm_needed, manager, service_names)
            self._details[mid] = detail_pool.submit(self._read_details, cfg, rc, machine, entries, connection, script, run)
            self._detail_due[mid] = now + self.interval

        for jobs in (self._sampling, self._details):
            for mid, future in jobs.items():
                if mid not in candidates:
                    future.cancel()
        with self._connection_lock:
            expired = {mid: entry for mid, entry in self._connections.items()
                       if mid not in candidates and mid not in self._retiring
                       and (mid not in self._sampling or self._sampling[mid].done())}
        for mid, entry in expired.items():
            self._retiring[mid] = live.submit(self._retire_connection, mid, entry, run)
        for mapping in (self._detail_due, self._retry_after):
            for mid in list(mapping):
                if mid not in candidates:
                    del mapping[mid]

    @staticmethod
    def _json_output(raw):
        if raw.get('ok'):
            for line in reversed((raw.get('output') or '').splitlines()):
                if line.strip().startswith('{'):
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(data, dict):
                        return data
            return {'error': 'invalid_output'}
        return {'error': collection_error(raw)}

    @staticmethod
    def _reading(row):
        if not isinstance(row, dict) or type(row.get('at')) is not int or not isinstance(row.get('stats'), dict):
            return None
        stats = row['stats']
        fields = ('cpu', 'mem_used', 'mem_total', 'swap_used', 'swap_total', 'disk_used', 'disk_total', 'disk_pct',
                  'net_rx', 'net_tx', 'net_rx_rate', 'net_tx_rate', 'load', 'uptime', 'cores', 'hostname', 'os', 'timezone',
                  'sample_seconds', 'cpu_iowait', 'cpu_steal', 'mem_psi_some_avg10',
                  'cpu_user', 'cpu_sys', 'tcp_connections', 'cpu_model')
        clean = {key: value[:128] if isinstance(value, str) else value for key in fields
                 if isinstance((value := stats.get(key)), str) or
                 (type(value) in (int, float) and abs(value) < 10**20 and math.isfinite(value))}
        from backend.alert_history import network_interfaces, process_rows
        if (interfaces := network_interfaces(stats.get('interfaces'))):
            clean['interfaces'] = interfaces
        sample = stats.get('cpu_sample')
        if isinstance(sample, dict):
            seconds = sample.get('seconds')
            exited = sample.get('exited')
            status = sample.get('status')
            if (status not in ('ok', 'partial') or type(seconds) not in (int, float)
                    or not 0 < seconds < 86400 or seconds != clean.get('sample_seconds')):
                clean['cpu_sample'] = {'status': 'unavailable', 'top': []}
            else:
                rows = process_rows(sample.get('top'), [], 5)
                top = [row for row in rows if type(row.get('pid')) is int and row['pid'] > 0
                       and type(row.get('cpu')) in (int, float) and row['cpu'] >= 0]
                clean['cpu_sample'] = {
                    'status': status if len(top) == len(rows) and isinstance(sample.get('top'), list) else 'partial',
                    'seconds': seconds, 'top': top, 'exited': exited if type(exited) is int and exited >= 0 else 0,
                }
        if not isinstance(clean.get('mem_total'), (int, float)) or clean['mem_total'] <= 0:
            return None
        return row['at'], clean

    def _sample_machine(self, rc, machine, entries, previous, run):
        row, _ = entries[0]
        mid = str(row['machine_id'])
        if run.is_set() or not self._allowed(mid):
            return
        last = row['last_sample']
        durable_since = int(last.replace(tzinfo=timezone.utc).timestamp()) if last else 0
        since = max(durable_since, int(previous.get('sampled_at') or 0))
        with self._connection_lock:
            cached = self._connections.get(mid)
        if cached and entries[0][1] is not None:
            sid = cached.target[1]
            entries = sorted(entries, key=lambda item: session_id(item[1]) != sid)
        data = {'error': 'no_usable_session'}
        attempted = set()
        for candidate, session in entries:
            sid = session_id(session) if session is not None else None
            if run.is_set() or not self._allowed(mid):
                return
            if sid in attempted or (session is not None and not session_is_alive(session)):
                continue
            attempted.add(sid)
            data = self._fetch_samples(mid, rc, machine, candidate, session, since, run)
            if (not data.get('error') or len(attempted) >= 2
                    or self._connection_matches(mid, rc, machine, candidate, session)):
                break
        now = time.time()
        remote = data.get('remote_time')
        error = data.get('error')
        latest, samples = None, []
        observations = {}
        if not error and type(remote) is not int:
            error = 'invalid_output'
        if not error and abs(now - remote) > 10:
            error = 'sampler_clock'
        if not error:
            incoming = data.get('samples')
            for point in incoming[:MAX_BATCH] if isinstance(incoming, list) else ():
                reading = self._reading(point)
                if reading and max(since, remote - SAMPLE_SECONDS * MAX_BATCH) < reading[0] <= remote + 2:
                    observations[reading[0]] = reading[1]
                    samples.append((reading[0], {kind: self.metric_value(reading[1], kind)
                                                for kind in ('cpu', 'mem', 'disk', 'swap', 'load1')}))
            latest = self._reading(data.get('latest'))
            if latest is None:
                error = 'sampler_starting'
            elif not max(since, remote - STALE_SECONDS) <= latest[0] <= remote + 2:
                error, latest = 'sampler_stale', None
        pair = (row['target_region'], row['target_role'])
        if run.is_set() or not self._allowed(mid):
            return
        stamp, stats = latest if latest else (None, None)
        state = 'ok' if latest else 'waiting' if error == 'sampler_starting' else 'error'
        snapshot = {'machine_id': mid, 'attempted_at': now, 'state': state, 'error': error,
                    'sampled_at': stamp if latest else previous.get('sampled_at'),
                    'stats': stats if latest else previous.get('stats')}
        state_before = previous.get('state'), previous.get('error')
        if (previous.get('attempted_at') or 0) < (row['last_attempt'].replace(tzinfo=timezone.utc).timestamp()
                                                 if row['last_attempt'] else 0):
            state_before = row.get('state_code'), row.get('error_code')
        records = db.archive_records(row, snapshot, samples, log=state_before != (state, error))
        if not self.cache.publish(pair, snapshot, records, run=run) and not run.is_set():
            self._queue_fallback(pair, snapshot, records)
        window = getattr(self, 'alert_window', None)
        if window is not None and not run.is_set():
            if latest:
                observations[stamp] = stats
            if observations:
                window.publish(pair, observations)
        return error if error != 'sampler_starting' else None

    def _queue_fallback(self, pair, snapshot, records):
        live = {**snapshot, 'machine_id': str(snapshot.get('machine_id') or ''), 'source': 'fallback'}
        with self._fallback_live_lock:
            previous = self._fallback_live.get(pair)
            if previous:
                if (previous.get('attempted_at') or 0) > (live.get('attempted_at') or 0):
                    merged = {**live, **previous}
                else:
                    merged = {**previous, **live}
                for name, stamp_name in (('containers', 'containers_at'), ('resources', 'resources_at')):
                    if name in previous and (previous.get(stamp_name) or 0) > (live.get(stamp_name) or 0):
                        merged[name] = previous[name]
                        merged[stamp_name] = previous.get(stamp_name)
                if 'swarm' in previous and ((previous.get('swarm') or {}).get('collected_at') or 0) > (
                        (live.get('swarm') or {}).get('collected_at') or 0):
                    merged['swarm'] = previous['swarm']
                live = merged
            self._fallback_live[pair] = live
        self._enqueue_fallback(('snapshot', pair, live['machine_id'], records))

    def _queue_detail_fallback(self, pair, machine_id, details):
        now = int(time.time())
        detail_view = {'machine_id': str(machine_id), 'source': 'fallback'}
        if 'containers' in details:
            detail_view.update(containers=details['containers'], containers_at=now)
        if 'swarm' in details:
            detail_view['swarm'] = {**details['swarm'], 'collected_at': now}
        detail_view['resources'] = {key: details[key] for key in ('docker', 'procs', 'cpu_top', 'disk') if key in details}
        detail_view['resources_at'] = now
        with self._fallback_live_lock:
            previous = self._fallback_live.get(pair) or {}
            if previous.get('machine_id') in (None, str(machine_id)):
                self._fallback_live[pair] = {**previous, **detail_view}
        self._enqueue_fallback(('details', pair, str(machine_id), details))

    def _enqueue_fallback(self, batch):
        try:
            self._fallback_queue.put_nowait(batch)
        except Full:
            # Keep live samples available even if the archive cannot drain.
            with self._fallback_lock:
                self._fallback_dropped += 1
                self._fallback_last_drop_at = time.time()
                now = time.monotonic()
                if now - self._fallback_last_warning >= 60:
                    self._fallback_last_warning = now
                    LOG.warning('machine_pool.fallback_queue_full dropped_batches=%s', self._fallback_dropped)

    def _allowed(self, machine_id):
        policy = self._policy
        return not self.stop_event.is_set() and (not policy or selected_machine(policy, machine_id))

    def _direct_target(self, cfg, region, rc, machine, prefs):
        role = machine['role']
        accounts = sorted((user for user in cfg.get('users') or [] if user.get('id') and user.get('enabled') is not False),
                          key=lambda user: (user['id'] != machine.get('owner_user_id'), user['id']))
        for account in accounts:
            uid = account['id']
            if not self.api._bastion_can_access_machine(cfg, uid, region, role):
                continue
            if uid not in prefs:
                prefs[uid] = self.store.load_user_prefs(uid) or {}
            credential = (prefs[uid].get('machine_creds') or {}).get(f'{region}:{role}') or {}
            regional = (prefs[uid].get('region_creds') or {}).get(region) or {}
            user = str(credential.get('user') or credential.get('ssh_user') or regional.get('ssh_user') or '').strip()
            key = self._resolve_key(regional, {'cache_owner': uid}, credential) if credential.get('key_file') or regional.get('key_file') else ''
            password = str(credential.get('password') or '')
            mode = credential.get('auth_mode') or ('password' if password else 'key')
            if machine.get('ip') and user and ((mode in ('key', 'auto') and key) or (mode in ('password', 'auto') and password)):
                return ('', uid, machine['ip'], int(machine.get('port') or rc.get('ssh_port') or 22),
                        user, key, password, mode)
        return None

    def _resolve_key(self, rc, candidate, session):
        from main import resolve_key_path, _safe_user_component
        allowed = (self.conf / 'keys', self.conf / 'users' / _safe_user_component(candidate['cache_owner']) / 'keys')
        for value in (session.get('key_file'), rc.get('key_file')):
            if not value:
                continue
            path = Path(resolve_key_path(value)).resolve()
            if path.is_file() and any(path.is_relative_to(root.resolve()) for root in allowed):
                return str(path)
        return ''

    def _target(self, rc, machine, candidate, session):
        if session is None:
            target = candidate.get('direct_target')
            return (target, None) if target else (None, 'direct_credentials_missing')
        key = self._resolve_key(rc, candidate, session)
        host = str(session.get('bastion_host') or rc.get('bastion_host') or '').strip().lower()
        configured = str(rc.get('bastion_host') or '').strip().lower()
        valid_host = host and (host == configured or re.fullmatch(r'[a-z0-9.-]+\.oci\.oraclecloud\.com', host))
        ip = str(machine.get('ip') or '').strip()
        if not key:
            return None, 'ssh_key_missing'
        if not valid_host or not ip or (session.get('ip') and session['ip'] != ip):
            return None, 'session_target_mismatch'
        port = int(machine.get('port') or rc.get('ssh_port') or 22)
        user = str(session.get('ssh_user') or rc.get('ssh_user') or 'ubuntu')
        return (host, session_id(session), ip, port, user, key), None

    def _close_connection(self, entry):
        try:
            entry.client.close()
        except OSError as exc:
            log_failure('machine_pool.ssh_close', exc)
        finally:
            self.api._ssh_mgr._close_bastion_transport(entry.jump)

    def _drop_connection(self, mid, entry):
        with self._connection_lock:
            if self._connections.get(mid) is not entry:
                return
            del self._connections[mid]
        self._close_connection(entry)

    def _retire_connection(self, mid, entry, run):
        try:
            if (not run.is_set() and not self._allowed(mid) and entry.active()
                    and (entry.session is None or session_is_alive(entry.session))):
                self._exec_pool_command(entry.client, sampler_command(mid, stop=True), 3,
                                        abort_evt=run, max_bytes=8192)
        finally:
            self._drop_connection(mid, entry)

    def _exec_pool_command(self, client, command, timeout, **kwargs):
        # A lost exec acknowledgement must close only this channel. Other
        # channels on the same transport may still be collecting successfully.
        guard = threading.Lock()
        channel = None
        opened = False
        finished = False
        timed_out = False

        def watch(current):
            nonlocal channel, opened
            with guard:
                channel = current
                opened = opened or current is not None
                expired = timed_out
            if expired and current is not None:
                current.close()

        def cancel_command():
            nonlocal timed_out
            with guard:
                if finished:
                    return
                timed_out = True
                current = channel
            if current is not None:
                try:
                    current.close()
                except Exception as exc:
                    log_failure('machine_pool.ssh_channel_timeout_close', exc)

        timer = threading.Timer(timeout, cancel_command)
        timer.daemon = True
        timer.start()
        try:
            result = self.api._ssh_mgr._exec_client_command(
                client, command, timeout, open_channel=True, channel_cb=watch, **kwargs)
        finally:
            with guard:
                finished = True
            timer.cancel()
        if timed_out:
            return {'ok': False, 'error': '采集命令超时', 'channel_opened': opened}
        return {**result, 'channel_opened': opened}

    def _connection_matches(self, mid, rc, machine, candidate, session):
        target, _ = self._target(rc, machine, candidate, session)
        with self._connection_lock:
            entry = self._connections.get(mid)
        return entry is not None and entry.target == target and entry.active()

    def _fetch_samples(self, mid, rc, machine, candidate, session, since, run):
        try:
            target, error = self._target(rc, machine, candidate, session)
            with self._connection_lock:
                entry = self._connections.get(mid)
            if error:
                if session is None and entry:
                    self._drop_connection(mid, entry)
                return {'error': error}
            if entry and (entry.target != target or not entry.active()):
                self._drop_connection(mid, entry)
                entry = None
            if run.is_set() or not self._allowed(mid):
                return {'error': 'pool_offline'}
            if entry is None:
                client, jump = self.api._ssh_mgr.open_pool_connection(*target)
                entry = CollectorConnection(target, client, jump, session)
                with self._connection_lock:
                    keep = not run.is_set() and self._allowed(mid)
                    if keep:
                        self._connections[mid] = entry
                if not keep:
                    self._close_connection(entry)
                    return {'error': 'pool_offline'}
            else:
                entry.session = session
        except Exception as exc:
            return {'error': collection_error({'error': f'{type(exc).__name__}: {exc}'})}

        client = entry.client
        raw = self._exec_pool_command(client, sampler_command(mid, since), 5,
                                      abort_evt=run, max_bytes=768 * 1024)
        data = self._json_output({**raw, 'ssh_connected': True})
        if data.get('error') == 'sampler_install_required' and not run.is_set():
            raw = self._exec_pool_command(client, sampler_command(mid, since, install=True), 8,
                                          abort_evt=run, max_bytes=768 * 1024)
            data = self._json_output({**raw, 'ssh_connected': True})
        # A TCP connection can look active locally after the peer disappears.
        # A timeout before opening a channel is enough to retire it.
        if not entry.active() or (data.get('error') == 'timeout' and not raw.get('channel_opened')):
            self._drop_connection(mid, entry)
        return data

    def _read_details(self, cfg, rc, machine, entries, entry, script, run):
        mid = str(entries[0][0]['machine_id'])
        if run.is_set() or not self._allowed(mid) or not entry.usable():
            return
        for candidate, session in entries:
            if session is not None and (session_id(session) != entry.target[1] or not session_is_alive(session)):
                continue
            target, error = self._target(rc, machine, candidate, session)
            if not error and target == entry.target:
                break
        else:
            return
        with self._connection_lock:
            if self._connections.get(mid) is not entry:
                return

        data = self._json_output(self._exec_resource_command(entry, cfg, 'python3 -', run, script=script))
        if (run.is_set() or not self._allowed(mid)
                or not any(key in data for key in ('containers', 'swarm', 'docker', 'procs', 'disk'))):
            return
        with self._connection_lock:
            if self._connections.get(mid) is not entry:
                return
        now = int(time.time())
        details = {'machine_id': mid}
        docker = data.get('docker')
        if isinstance(docker, dict) and docker.get('containers_verified') is False:
            docker['sudo_deferred'] = entry.sudo_retry_after > time.monotonic()
            LOG.warning('machine_pool.docker_read_failed mid=%s reason=%s uid=%s sudo_deferred=%s',
                        mid, docker.get('containers_error'), docker.get('run_uid'), docker['sudo_deferred'])
        if 'containers' in data:
            details.update(containers=data['containers'], containers_at=now)
        if 'swarm' in data:
            details['swarm'] = {**data['swarm'], 'collected_at': now}
        details['resources'] = {key: data[key] for key in ('docker', 'procs', 'cpu_top', 'disk', 'processes', 'logged_users') if key in data}
        details['resources_at'] = now
        pair = candidate['target_region'], candidate['target_role']
        if not self.cache.put_details(pair, details, self.detail_fresh_seconds * 2, run=run) and not run.is_set():
            self._queue_detail_fallback(pair, mid, data)

    def collect_swarm_incident(self, region, role, service, task_id, user_id):
        from backend.swarm_incident import collector
        return self._collect_existing_diagnostic(region, role, collector(service, task_id), user_id)

    def collect_docker_incident(self, region, role, service, user_id):
        from backend.incident_logs import collector
        return self._collect_existing_diagnostic(region, role, collector(service, 5), user_id)

    def _collect_existing_diagnostic(self, region, role, script, user_id):
        run = self._collector_run or self.stop_event
        if run.is_set():
            raise RuntimeError('采集已停止')
        mid = (self._inventory_ids or {}).get((region, role))
        with self._connection_lock:
            entry = self._connections.get(mid) if mid and self._allowed(mid) else None
        if entry and entry.usable():
            raw = self._exec_resource_command(entry, self._cfg, 'python3 -', run, script=script,
                                              timeout=5, incident=True)
            with self._connection_lock:
                if self._connections.get(mid) is not entry or run.is_set() or not self._allowed(mid):
                    raise RuntimeError('会话已变更')
        else:
            manager = self.api._ssh_mgr
            with manager._lock:
                candidates = [(key, conn) for key, conn in manager._conns.items()
                              if conn.get('active') and conn.get('region_code') == region
                              and conn.get('machine_role') == role
                              and str(conn.get('user_id') or '') == str(user_id or '')]
            raw = None
            for key, conn in candidates:
                client = conn.get('client')
                transport = client.get_transport() if client else None
                if not transport or not transport.is_active():
                    continue
                raw = self._exec_pool_command(client, 'python3 -', 5, abort_evt=run,
                                              max_bytes=256 * 1024, input_text=script)
                with manager._lock:
                    if manager._conns.get(key) is not conn or not conn.get('active') or run.is_set():
                        raise RuntimeError('会话已变更')
                break
            if raw is None:
                raise RuntimeError('无可复用的 SSH 会话')
        result = self._json_output(raw)
        if result.get('error'):
            raise RuntimeError('诊断失败')
        return result

    def collect_deploy_failure(self, region, role, service, stack, seconds, user_id):
        from backend.deploy_analysis import collector
        return self._collect_existing_diagnostic(region, role, collector(service, stack, seconds), user_id)

    def collect_incident(self, region, role, service, minutes):
        from backend.incident_logs import collector
        return self._collect_incident_script(region, role, collector(service, minutes))

    def _collect_incident_script(self, region, role, script):
        run = self._collector_run
        mid = (self._inventory_ids or {}).get((region, role))
        if not mid or not run or run.is_set() or not self._allowed(mid):
            raise RuntimeError('机器未采集')
        with self._connection_lock:
            entry = self._connections.get(mid)
        if not entry or not entry.usable():
            raise RuntimeError('连接不可用')
        raw = self._exec_resource_command(entry, self._cfg, 'python3 -', run, script=script,
                                          timeout=5, incident=True)
        result = self._json_output(raw)
        with self._connection_lock:
            if self._connections.get(mid) is not entry or run.is_set() or not self._allowed(mid) or result.get('error'):
                raise RuntimeError('无法读取故障现场')
        return result

    def collect_alert_disk_top(self, region, role):
        run = self._collector_run
        mid = (self._inventory_ids or {}).get((region, role))
        if not mid or not run or run.is_set() or not self._allowed(mid):
            raise RuntimeError('机器池未在采集此节点')
        with self._connection_lock:
            entry = self._connections.get(mid)
        if entry is None or not entry.usable():
            raise RuntimeError('等待机器池 SSH 连接恢复')
        command = self.api._ssh_mgr._node_disk_top_cmd('/', 5, 6, diagnose_deleted=True)
        result = self._exec_resource_command(entry, self._cfg, command, run, timeout=12)
        with self._connection_lock:
            if self._connections.get(mid) is not entry or run.is_set() or not self._allowed(mid):
                raise RuntimeError('机器池 SSH 连接已变化')
        return result

    def _exec_resource_command(self, entry, cfg, command, run, *, script=None, timeout=38, incident=False):
        options = {'abort_evt': run, 'max_bytes': 256 * 1024 if incident else 8 * 1024 * 1024}
        deploy = cfg.get('deploy') or {}
        sudo_enabled = str(deploy.get('stats_sudo', 'true')).strip().lower() not in ('0', 'false', 'off', 'none')
        if sudo_enabled and time.monotonic() >= entry.sudo_retry_after:
            password = str(deploy.get('sudo_password') or '').strip() if entry.session is not None else ''
            # Only the fixed resource collector may use the password of its own direct SSH login.
            # Never send a shared deploy password to a direct host or embed credentials in argv.
            if (entry.session is None and script is not None and len(entry.target) == 8
                    and entry.target[7] == 'password' and entry.target[6]):
                password = entry.target[6]
                if any(c in password for c in '\r\n\x00'):
                    password = ''
            if script is not None:
                # Keep the collector on stdin. Embedding it in python3 -c makes
                # Docker and Swarm collection fail once sudo quoting overflows.
                if password:
                    # NOPASSWD may leave the first line unread. Discard the prefix in both cases.
                    loader = ("import sys; data=sys.stdin.buffer.read().split(b'__CDP_SCRIPT__\\n',1);"
                              "exec(compile(data[1],'<collector>','exec'))")
                    sudo = "LC_ALL=C sudo -k -S -p '' python3 -c " + shlex.quote(loader)
                    payload = password + '\n__CDP_SCRIPT__\n' + script
                else:
                    sudo = 'LC_ALL=C sudo -n -E python3 -'
                    payload = script
            elif password:
                sudo = f"LC_ALL=C sudo -S -E -p '' bash -lc {shlex.quote(command)}"
                payload = password + '\n'
            else:
                sudo = f'LC_ALL=C sudo -n -E bash -lc {shlex.quote(command)}'
                payload = None
            result = self._exec_pool_command(entry.client, sudo, timeout, input_text=payload, **options)
            if incident or result.get('ok') or run.is_set() or collection_error(result) == 'timeout' or not entry.usable():
                return result
            if 'sudo:' in str(result.get('error') or '').lower():
                reason = str(result.get('error') or '').lower()
                denied = any(msg in reason for msg in ('password', 'not allowed', 'sudoers', 'authentication'))
                entry.sudo_retry_after = time.monotonic() + (600 if denied else 30)
        return self._exec_pool_command(entry.client, command, timeout, input_text=script, **options)
