"""Bounded Web and MySQL diagnostics without request or SQL parameter values."""
from __future__ import annotations

import logging
import os
import re
import secrets
import sys
import time
import traceback
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app_time import get_tzinfo


LOG = logging.getLogger('cdp.backend')
LOG.addHandler(logging.NullHandler())
LOG.propagate = False
REQUEST = ContextVar('cdp_request', default=None)
SQL_VERB = re.compile(r'^\s*([A-Z]+)', re.I)
SQL_TABLE = re.compile(r'\b(?:FROM|INTO|UPDATE|TABLE(?:\s+IF\s+NOT\s+EXISTS)?)\s+`?([A-Z_][A-Z_0-9]*)', re.I)
MYSQL_ERRORS = {
    1044: 'database_access_denied', 1045: 'authentication_failed', 1049: 'unknown_database',
    1054: 'unknown_column', 1062: 'duplicate_key', 1064: 'sql_syntax', 1142: 'command_denied',
    1146: 'table_missing', 1205: 'lock_wait_timeout', 1213: 'deadlock',
    1264: 'out_of_range', 1406: 'value_too_long', 2003: 'connection_failed',
    2006: 'server_gone', 2013: 'connection_lost',
}


@dataclass
class RequestStats:
    request_id: str = field(default_factory=lambda: secrets.token_hex(8))
    started: float = field(default_factory=time.perf_counter)
    sql_count: int = 0
    sql_ms: float = 0
    connection_ms: float = 0
    lock_ms: float = 0
    lock_hold_ms: float = 0
    pool_wait_ms: float = 0
    status: int | None = None
    failed: bool = False
    rpc: str = '-'


def elapsed_ms(started):
    return (time.perf_counter() - started) * 1000


class BackendFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, get_tzinfo()).isoformat(timespec='milliseconds')


def configure_logging(base_dir, port):
    log_dir = Path(os.environ.get('CDP_LOG_DIR') or Path(base_dir) / 'bin' / 'log')
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f'backend-{port}.log'
    formatter = BackendFormatter('%(asctime)s %(levelname)s %(threadName)s %(message)s')
    for handler in LOG.handlers[:]:
        LOG.removeHandler(handler)
        handler.close()
    for handler in (RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=4,
                                        encoding='utf-8'), logging.StreamHandler()):
        handler.setFormatter(formatter)
        LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    return path


def mysql_error_code(exc):
    return exc.args[0] if exc.args and isinstance(exc.args[0], int) else None


def log_failure(event, exc):
    request = REQUEST.get()
    code = mysql_error_code(exc)
    frames = traceback.extract_tb(exc.__traceback__)[-8:]
    stack = '>'.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in frames)
    LOG.error('%s request_id=%s rpc=%s error_type=%s error_code=%s detail=%s stack=%s',
              event, request.request_id if request else '-', request.rpc if request else '-',
              type(exc).__name__, code or '-', MYSQL_ERRORS.get(code, '-'), stack or '-')


def record_sql(started, slow_ms, query, rows=0, error=None):
    duration = elapsed_ms(started)
    request = REQUEST.get()
    if request:
        request.sql_count += 1
        request.sql_ms += duration
    if error is None and (slow_ms is None or duration < slow_ms):
        return
    verb = SQL_VERB.match(query) if isinstance(query, str) else None
    table = SQL_TABLE.search(query, 0, 2000) if verb else None
    caller = sys._getframe(2)
    source = f'{Path(caller.f_code.co_filename).name}:{caller.f_lineno}'
    fields = (request.request_id if request else '-', request.rpc if request else '-',
              verb[1].upper() if verb else '-', table[1].upper() if table else '-', duration, source)
    if error is None:
        LOG.log(logging.INFO if slow_ms == 0 else logging.WARNING,
                'mysql.slow request_id=%s rpc=%s op=%s table=%s elapsed_ms=%.1f source=%s rows=%s',
                *fields, rows)
    else:
        code = mysql_error_code(error)
        LOG.error('mysql.error request_id=%s rpc=%s op=%s table=%s elapsed_ms=%.1f source=%s error_type=%s '
                  'error_code=%s detail=%s', *fields, type(error).__name__, code or '-', MYSQL_ERRORS.get(code, '-'))
