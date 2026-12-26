# -*- coding: utf-8 -*-
"""MySQL persistence for the existing configuration and state aggregates.

The application currently edits whole aggregates.  These tables mirror those
transaction boundaries rather than maintaining unused, duplicate projections.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from queue import Empty, Full, LifoQueue
from threading import BoundedSemaphore
from urllib.parse import parse_qs, unquote, urlsplit

from backend.diagnostics import LOG, REQUEST, elapsed_ms, log_failure, mysql_error_code, record_sql
from storage import StorageBackend
from database.model_mapping import FIELDS, split_fields
from database.model_v4 import ORG_ID, SCHEMA_VERSION, encode
from database.relational_storage import RelationalStorage

_ACTOR = ContextVar('cdp_storage_actor', default='system')


@contextmanager
def audit_actor(user_id):
    token = _ACTOR.set(str(user_id or 'system'))
    try:
        yield
    finally:
        _ACTOR.reset(token)


def _split_sql_fields(table, value):
    packed, mask, fields = split_fields(table, value)
    return packed, mask, [encode(item) if kind == 'json' and item is not None else item
                          for (_, _, kind, _), item in zip(FIELDS.get(table, ()), fields)]


def _actor_id(value):
    value = str(value or 'system')
    if len(value) > 32:
        raise ValueError('操作人 ID 超过 32 个字符，无法写入审计字段')
    return value


def parse_dsn(dsn):
    """Parse connection settings without ever returning a password in errors."""
    try:
        parsed = urlsplit(str(dsn or ''))
        if parsed.scheme not in ('mysql', 'mysql+pymysql') or not parsed.hostname or not parsed.username:
            raise ValueError
        database = unquote(parsed.path.lstrip('/'))
        if not database or '/' in database:
            raise ValueError
        params = parse_qs(parsed.query, keep_blank_values=True)
        unknown = set(params) - {'connect_timeout', 'ssl_ca'}
        if unknown or any(len(v) != 1 for v in params.values()):
            raise ValueError
        timeout = int(params.get('connect_timeout', ['5'])[0])
        if timeout < 1 or timeout > 60:
            raise ValueError
        result = dict(host=parsed.hostname, port=parsed.port or 3306,
                      user=unquote(parsed.username), password=unquote(parsed.password or ''),
                      database=database, charset='utf8mb4', autocommit=False,
                      connect_timeout=timeout, read_timeout=30, write_timeout=30,
                      init_command="SET time_zone = '+00:00'")
        ca = params.get('ssl_ca', [''])[0]
        if ca:
            result['ssl'] = {'ca': ca, 'check_hostname': True}
        return result
    except (ValueError, TypeError):
        raise ValueError('CDP_MYSQL_DSN 格式应为 mysql://用户:密码@主机:端口/数据库；特殊字符需 URL 编码') from None


class MySQLStorage(RelationalStorage, StorageBackend):
    def __init__(self, dsn: str):
        self._connection_options = parse_dsn(dsn)
        try:
            import pymysql
        except ImportError:
            raise RuntimeError('缺少 PyMySQL，请安装 requirements-web.txt') from None
        self._driver = pymysql
        threshold = os.environ.get('CDP_MYSQL_SLOW_MS', '100').strip()
        try:
            self._slow_ms = None if threshold.lower() == 'off' else max(0, int(threshold))
        except ValueError:
            raise ValueError('CDP_MYSQL_SLOW_MS 应为非负整数或 off') from None
        active = int(os.environ.get('CDP_MYSQL_POOL_MAX_ACTIVE', '20'))
        idle = int(os.environ.get('CDP_MYSQL_POOL_MAX_IDLE', '5'))
        self._pool_wait = float(os.environ.get('CDP_MYSQL_POOL_WAIT_SECONDS', '3'))
        if not 1 <= idle <= active <= 100 or not 0 < self._pool_wait <= 30:
            raise ValueError('MySQL 连接池配置无效，请检查并发数、空闲数和等待时间')
        self._pool_slots = BoundedSemaphore(active)
        self._idle = LifoQueue(maxsize=idle)
        slow_ms = self._slow_ms

        class TimedCursor:
            def execute(self, query, args=None):
                started = time.perf_counter()
                try:
                    rows = super().execute(query, args)
                except pymysql.MySQLError as exc:
                    record_sql(started, slow_ms, query, error=exc)
                    raise
                record_sql(started, slow_ms, query, rows)
                return rows

        class TupleCursor(TimedCursor, pymysql.cursors.Cursor):
            pass

        class DictCursor(TimedCursor, pymysql.cursors.DictCursor):
            pass

        self._connection_options['cursorclass'] = TupleCursor
        self._dict_cursor = DictCursor
        self.configure_repository(lambda: _actor_id(_ACTOR.get()))

    def display_location(self):
        return 'mysql:' + self._connection_options['database']

    def _connect(self, *, io_timeout=None):
        try:
            options = self._connection_options
            if io_timeout is not None:
                options = {**options, 'read_timeout': io_timeout, 'write_timeout': io_timeout}
            return self._driver.connect(**options)
        except Exception as exc:
            # Driver messages can contain credentials; use only the numeric
            # MySQL error code and never echo the original exception.
            log_failure('mysql.connect_error', exc)
            code = mysql_error_code(exc)
            if code == 1049:
                database = repr(self._connection_options['database'])
                detail = f'数据库 {database} 不存在；请检查 CDP_MYSQL_DATABASE，或先创建专用空库'
            else:
                detail = {
                    1044: '账号没有目标数据库的访问权限，请检查数据库授权',
                    1045: '账号认证失败，请检查用户名、密码及允许连接的客户端地址',
                    2002: '无法连接 MySQL，请检查主机、端口和服务状态',
                    2003: '无法连接 MySQL，请检查主机、端口、网络和防火墙',
                    2005: '无法解析 MySQL 主机名，请检查 CDP_MYSQL_HOST',
                    2013: 'MySQL 连接中断，请检查网络和服务状态',
                }.get(code, '请检查连接配置和数据库服务')
            label = str(code) if code is not None else type(exc).__name__
            raise RuntimeError(f'MySQL 连接失败（{label}）：{detail}') from None

    def _acquire(self):
        started = time.perf_counter()
        try:
            while True:
                try:
                    conn, used_at = self._idle.get_nowait()
                except Empty:
                    return self._connect()
                if conn.open and time.monotonic() - used_at < 30:
                    return conn
                if conn.open:
                    conn.close()
        finally:
            duration = elapsed_ms(started)
            request = REQUEST.get()
            if request:
                request.connection_ms += duration
            if self._slow_ms is not None and duration >= self._slow_ms:
                LOG.warning('mysql.connection request_id=%s elapsed_ms=%.1f',
                            request.request_id if request else '-', duration)

    @contextmanager
    def _transaction(self):
        started = time.perf_counter()
        acquired = self._pool_slots.acquire(timeout=self._pool_wait)
        request = REQUEST.get()
        if request:
            request.pool_wait_ms += elapsed_ms(started)
        if not acquired:
            LOG.warning('mysql.pool_timeout')
            raise RuntimeError('MySQL 连接池已满，请稍后重试')
        try:
            with self._pooled_transaction() as conn:
                yield conn
        finally:
            self._pool_slots.release()

    @contextmanager
    def _pooled_transaction(self):
        conn = self._acquire()
        reusable = False
        try:
            yield conn
            self._end_transaction(conn.commit, 'COMMIT')
            reusable = True
        except Exception:
            if conn.open:
                try:
                    self._end_transaction(conn.rollback, 'ROLLBACK')
                except self._driver.MySQLError:
                    pass  # Preserve the original failure and discard this connection.
            raise
        finally:
            if reusable and conn.open:
                try:
                    self._idle.put_nowait((conn, time.monotonic()))
                except Full:
                    conn.close()
            elif conn.open:
                conn.close()

    def _end_transaction(self, operation, sql):
        started = time.perf_counter()
        try:
            operation()
        except self._driver.MySQLError as exc:
            record_sql(started, self._slow_ms, sql, error=exc)
            raise
        record_sql(started, self._slow_ms, sql)

