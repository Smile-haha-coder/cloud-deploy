"""Generate 63-bit IDs from a timestamp, worker number and sequence."""
from __future__ import annotations

import os
import threading
import time
from functools import lru_cache

EPOCH_MS = 1704067200000


class Snowflake:
    def __init__(self, worker_id):
        if not 0 <= worker_id <= 1023:
            raise ValueError('雪花 ID 工作节点编号必须在 0 到 1023 之间')
        self.worker_id = worker_id
        self._last_ms = -1
        self._sequence = 0
        self._lock = threading.Lock()

    def next(self):
        with self._lock:
            now = max(time.time_ns() // 1_000_000, self._last_ms)
            if now == self._last_ms:
                self._sequence += 1
                if self._sequence == 4096:
                    now += 1
                    self._sequence = 0
            else:
                self._sequence = 0
            elapsed = now - EPOCH_MS
            if not 0 <= elapsed < 1 << 41:
                raise ValueError('系统时间超出雪花 ID 范围')
            self._last_ms = now
            return (elapsed << 22) | (self.worker_id << 12) | self._sequence


def runtime_generator():
    worker_id = int(os.environ.get('CDP_SNOWFLAKE_WORKER', '0'))
    if worker_id == 1023:
        raise ValueError('工作节点 1023 已保留给数据迁移')
    return _worker_generator(worker_id)


@lru_cache(maxsize=None)
def _worker_generator(worker_id):
    return Snowflake(worker_id)
