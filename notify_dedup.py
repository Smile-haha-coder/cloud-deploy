# -*- coding: utf-8 -*-
"""进程级告警去重闸门。

告警可能由后台调度线程、手动检测请求或多个登录端同时触发。
这里使用模块级锁和共享状态，保证同一进程内所有入口对同一告警指纹原子认领。
"""
from __future__ import annotations

import threading
import time


_LOCK = threading.RLock()
_CLAIMS: dict[str, float] = {}


def _ttl(value) -> int:
    try:
        return max(1, int(value or 1800))
    except (TypeError, ValueError):
        return 1800


def claim(key: str, ttl_sec: int = 1800) -> bool:
    """原子认领一个告警指纹；返回 True 表示当前调用方可以发送。"""
    token = str(key or '').strip()
    if not token:
        return True
    now = time.time()
    ttl = _ttl(ttl_sec)
    with _LOCK:
        previous = _CLAIMS.get(token)
        if previous is not None and now - previous < ttl:
            return False
        _CLAIMS[token] = now
        if len(_CLAIMS) > 2000:
            cutoff = now - 7200
            for item, at in list(_CLAIMS.items()):
                if at < cutoff:
                    _CLAIMS.pop(item, None)
        return True


def claim_target(key: str, target: str, ttl_sec: int = 1800) -> bool:
    """按告警指纹 + 通知账号认领，允许同一告警发送到多个渠道。"""
    target_id = str(target or '').strip() or 'default'
    alert_key = str(key or '').strip()
    return claim(f'{alert_key}|target:{target_id}', ttl_sec)


def reset() -> None:
    """测试或应用重启流程使用；业务代码不应主动清空去重状态。"""
    with _LOCK:
        _CLAIMS.clear()
