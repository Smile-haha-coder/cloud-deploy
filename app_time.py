# -*- coding: utf-8 -*-
"""应用全局时区（可配置）。

调度、日志、会话/告警展示一律用配置的时区，不依赖操作系统本地时区。
默认 Asia/Shanghai（GMT+8）。在「配置管理 → 系统配置」中可改。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

# 常用预设：id 为 IANA；offset_hint 仅作无 tzdata 时的固定偏移回退（忽略夏令时）
TZ_PRESETS: list[dict[str, Any]] = [
    {'id': 'Asia/Shanghai', 'label': '中国 (北京/上海)', 'offset_hint': 8},
    {'id': 'Asia/Hong_Kong', 'label': '中国香港', 'offset_hint': 8},
    {'id': 'Asia/Taipei', 'label': '中国台北', 'offset_hint': 8},
    {'id': 'Asia/Singapore', 'label': '新加坡', 'offset_hint': 8},
    {'id': 'Asia/Tokyo', 'label': '日本 (东京)', 'offset_hint': 9},
    {'id': 'Asia/Seoul', 'label': '韩国 (首尔)', 'offset_hint': 9},
    {'id': 'Asia/Bangkok', 'label': '泰国 (曼谷)', 'offset_hint': 7},
    {'id': 'Asia/Kolkata', 'label': '印度 (加尔各答)', 'offset_hint': 5.5},
    {'id': 'UTC', 'label': 'UTC (协调世界时)', 'offset_hint': 0},
    {'id': 'Europe/London', 'label': '英国 (伦敦)', 'offset_hint': 0},
    {'id': 'Europe/Berlin', 'label': '欧洲中部 (柏林)', 'offset_hint': 1},
    {'id': 'Europe/Moscow', 'label': '俄罗斯 (莫斯科)', 'offset_hint': 3},
    {'id': 'America/New_York', 'label': '美国东部 (纽约)', 'offset_hint': -5},
    {'id': 'America/Chicago', 'label': '美国中部 (芝加哥)', 'offset_hint': -6},
    {'id': 'America/Denver', 'label': '美国山地 (丹佛)', 'offset_hint': -7},
    {'id': 'America/Los_Angeles', 'label': '美国西部 (洛杉矶)', 'offset_hint': -8},
    {'id': 'America/Sao_Paulo', 'label': '巴西 (圣保罗)', 'offset_hint': -3},
    {'id': 'Australia/Sydney', 'label': '澳大利亚 (悉尼)', 'offset_hint': 10},
]

_DEFAULT_ID = 'Asia/Shanghai'
_PRESET_BY_ID = {p['id']: p for p in TZ_PRESETS}

_tzinfo = timezone(timedelta(hours=8))
_tz_name = _DEFAULT_ID
_tz_display = '中国 (北京/上海)'


def _resolve_tzinfo(name: str):
    name = (name or '').strip() or _DEFAULT_ID
    preset = _PRESET_BY_ID.get(name)
    if name.upper() == 'UTC' or name == 'Etc/UTC':
        return timezone.utc, 'UTC', 'UTC (协调世界时)'
    if ZoneInfo is not None:
        try:
            zi = ZoneInfo(name)
            label = (preset or {}).get('label') or name
            return zi, name, label
        except Exception:
            pass
    hint = (preset or {}).get('offset_hint')
    if hint is None:
        # 尝试解析 GMT+8 / UTC+8
        m = None
        import re
        m = re.match(r'(?:GMT|UTC)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$', name, re.I)
        if m:
            sign = 1 if m.group(1) == '+' else -1
            h = int(m.group(2))
            mi = int(m.group(3) or 0)
            off = timedelta(hours=sign * h, minutes=sign * mi)
            return timezone(off), name, f'GMT{_format_offset(off)}'
        hint = 8
        name = _DEFAULT_ID
        preset = _PRESET_BY_ID[name]
    hours = float(hint)
    whole = int(hours)
    mins = int(round(abs(hours - whole) * 60))
    off = timedelta(hours=whole, minutes=mins if hours >= 0 else -mins)
    label = (preset or {}).get('label') or name
    return timezone(off), name, label


def _format_offset(off: Optional[timedelta]) -> str:
    if off is None:
        return '+0'
    total = int(off.total_seconds() // 60)
    sign = '+' if total >= 0 else '-'
    total = abs(total)
    h, m = divmod(total, 60)
    if m:
        return f'{sign}{h}:{m:02d}'
    return f'{sign}{h}'


def configure(tz_name: str = '') -> dict:
    """设置当前应用时区，返回 info 字典。"""
    global _tzinfo, _tz_name, _tz_display
    global TZ_CN, TZ_NAME, TZ_LABEL  # noqa: PLW0603 — 兼容旧引用
    zi, name, label = _resolve_tzinfo(tz_name)
    _tzinfo = zi
    _tz_name = name
    _tz_display = label
    TZ_CN = zi
    TZ_NAME = name
    TZ_LABEL = gmt_offset_label()
    return tz_info()


def configure_from_cfg(cfg: Optional[dict] = None) -> dict:
    g = (cfg or {}).get('global') if isinstance(cfg, dict) else None
    if not isinstance(g, dict):
        g = {}
    name = str(g.get('timezone') or g.get('tz') or '').strip() or _DEFAULT_ID
    return configure(name)


def get_tzinfo():
    return _tzinfo


def get_tz_name() -> str:
    return _tz_name


def get_tz_display() -> str:
    return _tz_display


def gmt_offset_label(dt: Optional[datetime] = None) -> str:
    """当前（或指定时刻）相对 UTC 的 GMT±N 标签。"""
    d = now_app() if dt is None else to_app(dt)
    return f'GMT{_format_offset(d.utcoffset())}'


def get_tz_label() -> str:
    return gmt_offset_label()


def tz_info() -> dict:
    now = now_app()
    return {
        'timezone': _tz_name,
        'display': _tz_display,
        'gmt': gmt_offset_label(now),
        'offset_minutes': int((now.utcoffset() or timedelta(0)).total_seconds() // 60),
        'now': now.strftime('%Y-%m-%d %H:%M:%S'),
        'presets': [
            {
                'id': p['id'],
                'label': p['label'],
                'gmt': _preset_gmt_label(p),
            }
            for p in TZ_PRESETS
        ],
    }


def _preset_gmt_label(p: dict) -> str:
    try:
        zi, _, _ = _resolve_tzinfo(p['id'])
        now = datetime.now(zi)
        return f'GMT{_format_offset(now.utcoffset())}'
    except Exception:
        hint = p.get('offset_hint', 0)
        hours = float(hint)
        whole = int(hours)
        mins = int(round(abs(hours - whole) * 60))
        off = timedelta(hours=whole, minutes=mins if hours >= 0 else -mins)
        return f'GMT{_format_offset(off)}'


def list_presets() -> list:
    return tz_info()['presets']


def now_app() -> datetime:
    return datetime.now(_tzinfo)


def now_app_naive() -> datetime:
    return now_app().replace(tzinfo=None)


def fmt_app(fmt: str = '%Y-%m-%d %H:%M:%S', dt: Optional[datetime] = None) -> str:
    if dt is None:
        return now_app().strftime(fmt)
    return to_app(dt).strftime(fmt)


def to_app(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_tzinfo)
    return dt.astimezone(_tzinfo)


def to_app_naive(dt: datetime) -> datetime:
    return to_app(dt).replace(tzinfo=None)


def parse_to_app_naive(val) -> Optional[datetime]:
    if not val:
        return None
    s = str(val).strip()
    try:
        if 'T' in s:
            raw = s.replace('Z', '+00:00')
            dt = datetime.fromisoformat(raw)
            return to_app_naive(dt)
        return datetime.strptime(s[:19], '%Y-%m-%d %H:%M:%S')
    except Exception:
        return None


def day_key_app(dt: Optional[datetime] = None) -> str:
    d = now_app() if dt is None else to_app(dt)
    return f'{d.year}-{d.month}-{d.day}'


# ── 兼容旧名（历史代码 / 导入）──────────────────────────────────────────
configure(_DEFAULT_ID)

now_cn = now_app
now_cn_naive = now_app_naive
fmt_cn = fmt_app
to_cn = to_app
to_cn_naive = to_app_naive
parse_to_cn_naive = parse_to_app_naive
day_key_cn = day_key_app
TZ_CN = _tzinfo
TZ_NAME = _tz_name
TZ_LABEL = gmt_offset_label()
