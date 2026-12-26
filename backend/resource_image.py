"""Render a compact machine resource snapshot for Markdown alert delivery."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
import math
import os
import re

from PIL import Image, ImageDraw, ImageFont

from app_time import get_tzinfo
from backend.alert_history import process_rows

IMAGE_WINDOWS = {'15m': '15 分钟', '30m': '30 分钟', '1h': '1 小时', '6h': '6 小时', '24h': '24 小时'}


WIDTH = 1280
SCALE = 2
COLORS = {
    'canvas': '#F3F6FA', 'card': '#FFFFFF', 'ink': '#18243A', 'muted': '#667085',
    'border': '#E4EAF2', 'grid': '#E9EEF5', 'blue': '#3478F6', 'purple': '#8B5CF6',
    'teal': '#0E9F8A', 'orange': '#E99022', 'blue_fill': '#EAF1FF',
    'purple_fill': '#F1ECFF', 'teal_fill': '#E5F7F3', 'orange_fill': '#FFF3E3',
}


@lru_cache(maxsize=12)
def _font(size: int, bold: bool = False):
    candidates = [
        ('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc' if bold else
         '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', 2),
        ('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', 2),
        ('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc', 0),
    ]
    if os.name == 'nt':
        candidates[:0] = [
            (r'C:\Windows\Fonts\msyhbd.ttc' if bold else r'C:\Windows\Fonts\msyh.ttc', 0),
            (r'C:\Windows\Fonts\msyh.ttc', 0),
            (r'C:\Windows\Fonts\simhei.ttf', 0),
        ]
    elif os.name == 'posix':
        candidates.extend([
            ('/System/Library/Fonts/PingFang.ttc', 0),
        ])
    for path, index in candidates:
        try:
            return ImageFont.truetype(path, size * SCALE, index=index)
        except (OSError, ValueError):
            continue
    raise RuntimeError('资源图缺少中文字体，请安装 Noto Sans CJK')


class _Canvas:
    """Draw at native 2× resolution while laying out in logical pixels."""
    def __init__(self, canvas):
        self.draw = ImageDraw.Draw(canvas)

    @staticmethod
    def _pixels(coordinates):
        return tuple(round(value * SCALE) for value in coordinates)

    def rounded_rectangle(self, box, radius, *, fill, outline=None, width=1):
        self.draw.rounded_rectangle(self._pixels(box), radius*SCALE, fill=fill, outline=outline, width=width*SCALE)

    def rectangle(self, box, *, fill):
        self.draw.rectangle(self._pixels(box), fill=fill)

    def ellipse(self, box, *, fill, outline=None, width=1):
        self.draw.ellipse(self._pixels(box), fill=fill, outline=outline, width=width*SCALE)

    def line(self, points, *, fill, width=1, joint=None):
        coordinates = [self._pixels(point) for point in points] if isinstance(points[0], tuple) else self._pixels(points)
        self.draw.line(coordinates, fill=fill, width=width*SCALE, joint=joint)

    def text(self, position, value, *, font, fill):
        self.draw.text(self._pixels(position), value, font=font, fill=fill)

    def textbbox(self, position, value, *, font):
        return tuple(value / SCALE for value in self.draw.textbbox(self._pixels(position), value, font=font))


def _fit(draw, value, font, width):
    text = str(value or '—').replace('\n', ' ')
    if draw.textbbox((0, 0), text, font=font)[2] <= width:
        return text
    left, right = 0, len(text)
    while left < right:
        middle = (left + right + 1) // 2
        if draw.textbbox((0, 0), text[:middle] + '…', font=font)[2] <= width:
            left = middle
        else:
            right = middle - 1
    return text[:left] + '…'


def _number(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _percent(value):
    number = _number(value)
    return '—' if number is None else f'{number:g}%'


def _size_kb(value):
    amount = _number(value)
    if amount is None:
        return '—'
    units = ('KB', 'MB', 'GB', 'TB')
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f'{amount:.1f} {unit}' if amount < 10 else f'{amount:.0f} {unit}'
        amount /= 1024


def _timestamp(value):
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    try:
        parsed = datetime.fromisoformat(str(value or '').replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        try:
            numeric = float(value)
            return numeric if math.isfinite(numeric) else None
        except (TypeError, ValueError, OverflowError):
            return None


def _load_value(row, key):
    return _number(row.get(key)) if isinstance(row, dict) else None


def _load_name(machine):
    region = str(machine.get('region_label') or machine.get('region') or '').strip()
    role = str(machine.get('role') or machine.get('node') or 'machine').strip()
    return ' / '.join(value for value in (region, role) if value) or 'Machine resource overview'


def _current_stats(machine, history):
    stats = machine.get('stats') if isinstance(machine.get('stats'), dict) else {}
    latest = history[-1] if history else {}
    memory_raw = stats.get('mem')
    memory = _number(str(memory_raw).replace('%', '')) if memory_raw is not None else None
    if memory is None:
        try:
            total = float(stats.get('mem_total') or 0)
            memory = float(stats.get('mem_used') or 0) * 100 / total if total > 0 else None
        except (TypeError, ValueError, OverflowError):
            memory = None
    disk_raw = stats.get('disk_pct')
    disk = _number(str(disk_raw).replace('%', '')) if disk_raw is not None else None
    cpu_raw = stats.get('cpu')
    cpu = _number(str(cpu_raw).replace('%', '')) if cpu_raw is not None else None
    load = _number(str(stats.get('load') or '').replace(',', ' ').split()[0]) if stats.get('load') else None
    return {
        'cpu': cpu if cpu is not None else _load_value(latest, 'cpu_percent'),
        'memory': memory if memory is not None else _load_value(latest, 'memory_percent'),
        'disk': disk if disk is not None else _load_value(latest, 'disk_percent'),
        'load': load if load is not None else _load_value(latest, 'load_1'),
        'net_rx_rate': stats.get('net_rx_rate'),
        'net_tx_rate': stats.get('net_tx_rate'),
        'memory_note': '',
    }


def _chart_points(rows, key, plot_left, plot_top, plot_width, plot_height, scale):
    points = []
    count = len(rows)
    for index, row in enumerate(rows):
        value = _load_value(row, key)
        if value is None:
            continue
        px = plot_left + (plot_width * index / max(1, count - 1))
        py = plot_top + plot_height * (1 - min(scale, max(0, value)) / scale)
        points.append((int(px), int(py)))
    return points


def _dashed_line(draw, points, fill, width=3, dash=12, gap=7):
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        length = math.hypot(x2 - x1, y2 - y1) or 1
        pos = 0
        while pos < length:
            end = min(length, pos + dash)
            draw.line((
                x1 + (x2 - x1) * pos / length, y1 + (y2 - y1) * pos / length,
                x1 + (x2 - x1) * end / length, y1 + (y2 - y1) * end / length,
            ), fill=fill, width=width)
            pos += dash + gap


def _draw_chart(draw, font, bold_font, box, title, rows, key, color, unit='%', fixed_scale=None):
    x, y, width, height = box
    draw.rounded_rectangle((x, y, x + width, y + height), radius=18, fill=COLORS['card'], outline=COLORS['border'], width=2)
    has_peak = any(_load_value(row, key + '_max') is not None for row in rows)
    legend = '实线均值 · 虚线峰值' if has_peak else ''
    legend_width = draw.textbbox((0, 0), legend, font=font)[2] if legend else 0
    title_width = width - 40 - (legend_width + 16 if legend else 0)
    draw.text((x + 20, y + 14), _fit(draw, title, bold_font, title_width), font=bold_font, fill=COLORS['ink'])
    if legend:
        draw.text((x + width - 18 - legend_width, y + 18), legend, font=font, fill=COLORS['muted'])
    values = [value for value in (_load_value(row, key) for row in rows) if value is not None]
    peaks = [value for value in (_load_value(row, key + '_max') for row in rows) if value is not None]
    lows = [value for value in (_load_value(row, key + '_min') for row in rows) if value is not None]
    if not lows:
        lows = values
    if not peaks:
        peaks = values
    def shown(value):
        return '—' if value is None else (f'{value:.1f}{unit}' if unit else f'{value:.2f}')
    average = sum(values) / len(values) if values else None
    summary = f'平均 {shown(average)}   最低 {shown(min(lows) if lows else None)}   峰值 {shown(max(peaks) if peaks else None)}'
    draw.text((x + 20, y + 44), _fit(draw, summary, font, width - 40), font=font, fill=COLORS['muted'])
    plot_left, plot_top = x + 70, y + 78
    plot_width, plot_height = width - 95, height - 126
    scale_values = [*values, *peaks]
    scale = fixed_scale or (max(1.0, max(scale_values) * 1.15) if scale_values else 4.0)
    scale = max(scale, 0.1)
    for tick in range(5):
        fraction = tick / 4
        yy = plot_top + plot_height * fraction
        draw.line((plot_left, yy, plot_left + plot_width, yy), fill=COLORS['grid'], width=1)
        label = f'{scale * (1 - fraction):.3g}{unit}'
        label_width = draw.textbbox((0, 0), label, font=font)[2]
        draw.text((plot_left - 10 - label_width, yy - 8), label, font=font, fill=COLORS['muted'])
    points = _chart_points(rows, key, plot_left, plot_top, plot_width, plot_height, scale)
    peak_points = _chart_points(rows, key + '_max', plot_left, plot_top, plot_width, plot_height, scale)
    if len(points) > 1:
        draw.line(points, fill=color, width=4, joint='curve')
    if len(peak_points) > 1:
        _dashed_line(draw, peak_points, color, width=3)
    if peak_points:
        px, py = min(peak_points, key=lambda point: point[1])
        draw.ellipse((px - 5, py - 5, px + 5, py + 5), fill=COLORS['card'], outline=color, width=3)
    elif points:
        px, py = points[-1]
        draw.ellipse((px - 5, py - 5, px + 5, py + 5), fill=color, outline=COLORS['card'], width=2)
    else:
        draw.text((plot_left + 8, plot_top + plot_height // 2 - 8), '暂无历史采样', font=font, fill=COLORS['muted'])
    start = _timestamp(rows[0].get('sampled_at')) if rows else None
    end = _timestamp(rows[-1].get('sampled_at')) if rows else None
    tz = get_tzinfo()
    start_text = datetime.fromtimestamp(start, tz=tz).strftime('%H:%M') if start else '—'
    end_text = datetime.fromtimestamp(end, tz=tz).strftime('%H:%M') if end else '现在'
    draw.text((plot_left, plot_top + plot_height + 9), start_text, font=font, fill=COLORS['muted'])
    end_width = draw.textbbox((0, 0), end_text, font=font)[2]
    draw.text((plot_left + plot_width - end_width, plot_top + plot_height + 9), end_text, font=font, fill=COLORS['muted'])


def render_machine_resource_image(machine: dict, series: dict, template: dict | None = None,
                                  context: dict | None = None) -> bytes:
    """Create a configurable resource snapshot image for an alert notification."""
    rows = series.get('items') if isinstance(series, dict) and isinstance(series.get('items'), list) else []
    rows = sorted((row for row in rows if isinstance(row, dict)), key=lambda row: _timestamp(row.get('sampled_at')) or 0)
    # Short windows already fit the 500-point query cap. Keep brief spikes and the latest sample.
    if len(rows) > 500:
        rows = [rows[round(i * (len(rows) - 1) / 499)] for i in range(500)]
    stats = _current_stats(machine if isinstance(machine, dict) else {}, rows)
    template = template if isinstance(template, dict) else {}
    context = context if isinstance(context, dict) else {}
    alert_kind = str(context.get('kind') or '')
    service_name = str(context.get('service') or '').strip()
    default_elements = ['current_cpu', 'current_memory', 'current_disk', 'current_load',
                        'current_network', 'chart_cpu', 'chart_memory', 'chart_disk', 'chart_load',
                        'metric_top', 'docker_containers', 'swarm_service']
    configured_elements = template.get('elements')
    configured_order = configured_elements if isinstance(configured_elements, list) else []
    elements = list(dict.fromkeys(str(value) for value in configured_order if str(value) in default_elements))
    configured_rows = template.get('layout_rows')
    element_rows = []
    if isinstance(configured_rows, list):
        for row in configured_rows:
            if not isinstance(row, dict):
                continue
            raw_elements = row.get('elements') if isinstance(row.get('elements'), list) else []
            row_elements = list(dict.fromkeys(str(value) for value in raw_elements
                                               if str(value) in default_elements))
            if row_elements:
                columns = _number(row.get('columns')) or 1
                element_rows.append({'elements': row_elements,
                                     'columns': max(1, min(4, int(columns)))})
    elif elements:
        columns = 1 if template.get('layout') == 'single' else 2
        pending = []
        for element in elements:
            if element in ('docker_containers', 'swarm_service', 'metric_top'):
                if pending:
                    element_rows.append({'elements': pending, 'columns': columns})
                    pending = []
                element_rows.append({'elements': [element], 'columns': 1})
                continue
            pending.append(element)
            if len(pending) >= columns:
                element_rows.append({'elements': pending, 'columns': columns})
                pending = []
        if pending:
            element_rows.append({'elements': pending, 'columns': columns})
    if machine.get('last_known'):
        shown = {item for row in element_rows for item in row['elements']}
        missing = [key for key in ('chart_cpu', 'chart_memory', 'chart_disk') if key not in shown]
        if missing:
            element_rows.append({'elements': missing, 'columns': 1})
    title_font, small_font = _font(36, True), _font(18)
    card_font, value_font = _font(21, True), _font(34, True)
    sampled = machine.get('sampled_at') or machine.get('resources_at')
    stamp = _timestamp(sampled)
    window = IMAGE_WINDOWS.get(template.get('history_window'), '1 小时')
    sample_label = '中断前最后采样 ' if machine.get('last_known') else '采集于 '
    caption = sample_label + datetime.fromtimestamp(stamp, tz=get_tzinfo()).strftime('%Y-%m-%d %H:%M:%S') if stamp else ''
    if any(element.startswith('chart_') for row in element_rows for element in row['elements']):
        caption = ' · '.join(part for part in (caption, f'最近 {window}') if part)

    memory_note = ''
    try:
        used, total = float(machine.get('stats', {}).get('mem_used')), float(machine.get('stats', {}).get('mem_total'))
        if total > 0:
            # stats.mem_* are KiB. Convert to decimal GB to match the capacity
            # shown by the dashboard (15,740,000 KiB -> 15.74 GB).
            memory_note = f'{used / 1_000_000:.2f} / {total / 1_000_000:.2f} GB'
    except (TypeError, ValueError, OverflowError, AttributeError):
        pass
    cards = {
        'current_cpu': ('CPU', stats['cpu'], '%', COLORS['blue'], COLORS['blue_fill'], '当前使用率'),
        'current_memory': ('内存', stats['memory'], '%', COLORS['purple'], COLORS['purple_fill'], memory_note),
        'current_disk': ('磁盘', stats['disk'], '%', COLORS['teal'], COLORS['teal_fill'], '根目录'),
        'current_load': ('负载', stats['load'], '', COLORS['orange'], COLORS['orange_fill'], '1 分钟'),
    }
    def rate(value):
        amount = _number(value)
        return f'{_size_kb(amount / 1024)} / 秒' if amount is not None else '—'

    cards['current_network'] = ('网络', f'↑ {rate(stats["net_tx_rate"])} · ↓ {rate(stats["net_rx_rate"])}',
                                '', COLORS['teal'], COLORS['teal_fill'], '')
    chart_specs = [
        ('chart_cpu', 'CPU 使用率', 'cpu_percent', COLORS['blue'], '%', 100),
        ('chart_memory', '内存使用率', 'memory_percent', COLORS['purple'], '%', 100),
        ('chart_disk', '磁盘使用率', 'disk_percent', COLORS['teal'], '%', 100),
        ('chart_load', '系统负载（1 分钟）', 'load_1', COLORS['orange'], '', None),
    ]
    chart_specs = {spec[0]: spec[1:] for spec in chart_specs}
    metric = str(context.get('metric') or '').lower()
    top_title = 'CPU 占用 Top 5'
    top_headers = ('PID / 进程', 'CPU', '内存')
    top_rows = []
    if metric == 'disk':
        disk_top = machine.get('disk_top') if isinstance(machine.get('disk_top'), dict) else {}
        folders = [row for row in disk_top.get('items', []) if isinstance(row, dict)] if isinstance(disk_top.get('items'), list) else []
        if folders:
            top_title, top_headers = '磁盘目录占用 Top 5', ('目录', '已用空间', '占用率')
            top_rows = sorted(folders, key=lambda row: _number(row.get('used_kb')) or 0, reverse=True)[:5]
        else:
            disk = machine.get('disk') if isinstance(machine.get('disk'), dict) else {}
            mounts = [row for row in disk.get('mounts', []) if isinstance(row, dict)] if isinstance(disk.get('mounts'), list) else []
            top_title, top_headers = '磁盘挂载占用 Top 5', ('挂载点', '使用率', '已用 / 总量')
            top_rows = sorted(mounts, key=lambda row: _number(row.get('used_pct')) or 0, reverse=True)[:5]
    else:
        processes = machine.get('cpu_top') if metric in ('cpu', 'load1') else machine.get('procs')
        processes = process_rows(processes, machine.get('containers') or [], 12)
        if metric in ('mem', 'swap'):
            top_title = '内存占用 Top 5' if metric == 'mem' else 'Swap 压力进程 Top 5'
            top_headers = ('PID / 进程', '内存', '常驻')
            top_rows = sorted(processes, key=lambda row: _number(row.get('rss_kb')) or _number(row.get('mem')) or 0, reverse=True)[:5]
        else:
            top_title = 'CPU 占用 Top 5' if metric == 'cpu' else 'CPU 进程 Top 5（负载参考）'
            top_rows = sorted(processes, key=lambda row: _number(row.get('cpu')) or 0, reverse=True)[:5]
    stats_by_name = {str(row.get('Name') or row.get('Container') or '').lstrip('/').lower(): row
                     for row in (machine.get('container_stats') or []) if isinstance(row, dict)}
    docker_rows = []
    for row in (machine.get('containers') or []):
        if not isinstance(row, dict):
            continue
        name = str(row.get('Names') or row.get('Name') or '').lstrip('/')
        image_ref = str(row.get('Image') or '—')
        if alert_kind == 'docker_service' and service_name and service_name.lower() not in f'{name} {image_ref}'.lower():
            continue
        stat = stats_by_name.get(name.lower()) or {}
        docker_rows.append((name or '—', image_ref, row.get('State') or row.get('Status') or '—',
                            stat.get('CPUPerc') or '—', stat.get('MemUsage') or '—'))
    docker_rows = docker_rows[:6]
    current = context.get('swarm_current') if isinstance(context.get('swarm_current'), dict) else {}
    swarm_snapshot = context.get('swarm_snapshot') if isinstance(context.get('swarm_snapshot'), dict) else {}
    swarm_tasks = current.get('tasks') if isinstance(current.get('tasks'), list) else []
    if not swarm_tasks:
        swarm_tasks = swarm_snapshot.get('tasks') if isinstance(swarm_snapshot.get('tasks'), list) else []
    swarm_tasks = [row for row in swarm_tasks if isinstance(row, dict)][:6]
    valid_rows = []
    for row in element_rows:
        valid_elements = [element for element in row['elements']
                          if not (element == 'metric_top' and metric != 'disk' and machine.get('snapshot_top') is False)
                          and not (element == 'docker_containers' and machine.get('snapshot_docker') is False)]
        columns = min(row['columns'], 2) if any(element in chart_specs for element in valid_elements) else row['columns']
        pending = []
        for element in valid_elements:
            if element in ('docker_containers', 'swarm_service', 'metric_top', 'current_network'):
                if pending:
                    valid_rows.append({'elements': pending, 'columns': len(pending)})
                    pending = []
                valid_rows.append({'elements': [element], 'columns': 1})
            else:
                pending.append(element)
                if len(pending) == columns:
                    valid_rows.append({'elements': pending, 'columns': columns})
                    pending = []
        if pending:
            valid_rows.append({'elements': pending, 'columns': len(pending)})
    element_rows = valid_rows
    card_y, chart_gap = 144, 18
    chart_height = 286
    heights = {'docker_containers': 88 + max(1, len(docker_rows)) * 24,
               'swarm_service': 108 + max(1, len(swarm_tasks)) * 24,
               'metric_top': 88 + max(1, len(top_rows)) * 25}
    row_heights = [max(chart_height if key in chart_specs else heights.get(key, 116)
                       for key in row['elements']) for row in element_rows]
    content_bottom = card_y + sum(row_heights) + chart_gap * max(0, len(row_heights) - 1) + 42 if element_rows else 300
    image_height = max(320, content_bottom)
    image = Image.new('RGB', (WIDTH*SCALE, image_height*SCALE), COLORS['canvas'])
    draw = _Canvas(image)
    draw.rounded_rectangle((25, 25, WIDTH - 25, image_height - 25), radius=24, fill=COLORS['card'], outline=COLORS['border'], width=2)
    notice_color = str(context.get('notice_color') or '')
    notice_label = str(context.get('notice_label') or '').strip()
    if notice_label:
        detail = ''
        if context.get('value') not in (None, ''):
            detail = f"当前 {context.get('value')} / 阈值 {context.get('threshold') if context.get('threshold') not in (None, '') else '—'}"
        caption = ' · '.join(part for part in (notice_label, caption, detail) if part)
    accent = notice_color or COLORS['blue']
    draw.rounded_rectangle((55, 54, 64, 110), radius=4, fill=accent)
    draw.text((82, 47), _fit(draw, _load_name(machine), title_font, WIDTH - 140), font=title_font, fill=COLORS['ink'])
    if caption:
        draw.text((82, 99), _fit(draw, caption, small_font, WIDTH - 140), font=small_font, fill=accent if notice_label else COLORS['muted'])
    row_top = card_y
    for row_index, element_row in enumerate(element_rows):
        row_columns = max(1, min(4, int(_number(element_row.get('columns')) or 1)))
        cell_width = (WIDTH - 110 - chart_gap * (row_columns - 1)) / row_columns
        for col, element in enumerate(element_row['elements']):
            full_width = element in ('docker_containers', 'swarm_service', 'metric_top')
            left = 55 if full_width else int(55 + col * (cell_width + chart_gap))
            item_width = WIDTH - 110 if full_width else int(cell_width)
            if element in cards:
                label, value, unit, color, fill, note = cards[element]
                draw.rounded_rectangle((left, row_top, left + item_width, row_top + 116), radius=17, fill=fill, outline=COLORS['border'], width=1)
                draw.text((left + 17, row_top + 14), label, font=card_font, fill=COLORS['muted'])
                value_text = value if isinstance(value, str) else ('—' if value is None else f'{value:.1f}{unit}' if unit else f'{value:.2f}')
                value_font_current = small_font if draw.textbbox((0, 0), value_text, font=value_font)[2] > item_width - 34 else value_font
                value_text = _fit(draw, value_text, value_font_current, item_width - 34)
                draw.text((left + 17, row_top + 45), value_text, font=value_font_current, fill=color)
                if note:
                    draw.text((left + 17, row_top + 88), _fit(draw, note, small_font, item_width - 34), font=small_font, fill=COLORS['muted'])
            else:
                if element in chart_specs:
                    name, key, color, unit, scale = chart_specs[element]
                    _draw_chart(draw, small_font, card_font, (left, row_top, item_width, chart_height), name, rows, key, color, unit, scale)
                elif element == 'docker_containers':
                    draw.rounded_rectangle((left, row_top, left + item_width, row_top + heights[element]), radius=17, fill=COLORS['card'], outline=COLORS['border'], width=2)
                    docker_title = f'Docker 容器 · {service_name}' if alert_kind == 'docker_service' and service_name else 'Docker 容器'
                    draw.text((left + 20, row_top + 16), docker_title, font=card_font, fill=COLORS['ink'])
                    headers = [('容器', 0.03), ('镜像', 0.39), ('状态', 0.68), ('CPU', 0.82), ('内存', 0.91)]
                    for label, fraction in headers:
                        draw.text((left + int(item_width * fraction), row_top + 52), label, font=small_font, fill=COLORS['muted'])
                    rows_to_draw = docker_rows or [('未采集到匹配容器', '—', '—', '—', '—')]
                    for idx, values in enumerate(rows_to_draw):
                        y = row_top + 82 + idx * 24
                        draw.line((left + 18, y - 5, left + item_width - 18, y - 5), fill=COLORS['grid'], width=1)
                        for index, ((_, fraction), value) in enumerate(zip(headers, values)):
                            next_fraction = headers[index + 1][1] if index + 1 < len(headers) else 0.99
                            text = _fit(draw, value, small_font, item_width * (next_fraction - fraction) - 9)
                            draw.text((left + int(item_width * fraction), y), text, font=small_font, fill=COLORS['ink'])
                elif element == 'swarm_service':
                    draw.rounded_rectangle((left, row_top, left + item_width, row_top + heights[element]), radius=17, fill=COLORS['card'], outline=COLORS['border'], width=2)
                    replicas = str(current.get('replicas_text') or '—')
                    image_ref = str(current.get('image') or '—')
                    swarm_title = f'Swarm 服务 · {service_name}' if alert_kind == 'swarm_restart' and service_name else 'Swarm 服务'
                    draw.text((left + 20, row_top + 16), swarm_title, font=card_font, fill=COLORS['ink'])
                    draw.text((left + 20, row_top + 48), f'副本 {replicas} · 镜像 {image_ref[:96]}', font=small_font, fill=COLORS['blue'])
                    update_state = str(current.get('update_state') or '—')
                    draw.text((left + 20, row_top + 72), f'更新状态：{update_state} · 集群节点 {len(swarm_snapshot.get("nodes") or [])}', font=small_font, fill=COLORS['muted'])
                    for idx, task in enumerate(swarm_tasks or [{}]):
                        y = row_top + 103 + idx * 24
                        task_text = ' · '.join(str(value or '—') for value in (
                            task.get('Name') or task.get('name') or f'任务 {idx + 1}',
                            task.get('Node') or task.get('node') or '待调度',
                            task.get('CurrentState') or task.get('current') or task.get('Error') or '—'))
                        draw.text((left + 22, y), _fit(draw, '• ' + task_text, small_font, item_width - 44), font=small_font,
                                  fill='#B42318' if 'failed' in task_text.lower() or 'reject' in task_text.lower() else COLORS['ink'])
                elif element == 'metric_top':
                    draw.rounded_rectangle((left, row_top, left + item_width, row_top + heights[element]), radius=17, fill=COLORS['card'], outline=COLORS['border'], width=2)
                    draw.text((left + 20, row_top + 16), top_title, font=card_font, fill=COLORS['ink'])
                    fractions = (0.03, 0.60, 0.82)
                    for label, fraction in zip(top_headers, fractions):
                        draw.text((left + int(item_width * fraction), row_top + 50), label, font=small_font, fill=COLORS['muted'])
                    rows_to_draw = top_rows or [{}]
                    for idx, values in enumerate(rows_to_draw[:5]):
                        y = row_top + 80 + idx * 25
                        draw.line((left + 18, y - 5, left + item_width - 18, y - 5), fill=COLORS['grid'], width=1)
                        if not values:
                            draw.text((left + 22, y), '本次未采集到排行数据', font=small_font, fill=COLORS['muted'])
                            break
                        if metric == 'disk':
                            first = values.get('path') or values.get('mount') or '—'
                            second = (_size_kb(values.get('used_kb')) if values.get('path') else
                                      f"{values.get('used_pct', '—')}%")
                            third = f"{values.get('used_pct', '—')}%" if values.get('path') else f"{_size_kb(values.get('used_kb'))} / {_size_kb(values.get('total_kb'))}"
                        elif metric in ('mem', 'swap'):
                            second, third = _percent(values.get('mem')), _size_kb(values.get('rss_kb'))
                        else:
                            second, third = _percent(values.get('cpu')), _percent(values.get('mem'))
                        if metric != 'disk':
                            process = values.get('workload') or values.get('name') or '—'
                            container = values.get('container_name') or str(values.get('container_id') or '')[:12]
                            first = f"{values.get('pid', '—')} / {process}"
                            if container:
                                first += f' · 容器 {container}'
                        cell_widths = (int(item_width * 0.54), int(item_width * 0.18), int(item_width * 0.16))
                        for fraction, value, max_width in zip(fractions, (first, second, third), cell_widths):
                            text = _fit(draw, value, small_font, max_width)
                            draw.text((left + int(item_width * fraction), y), text, font=small_font, fill=COLORS['ink'])
        row_top += row_heights[row_index] + chart_gap

    output = BytesIO()
    image.save(output, format='PNG', compress_level=4)
    return output.getvalue()


def render_ssl_certificate_image(items: list[dict], template: dict | None = None,
                                 sampled_at: str = '') -> bytes:
    """Render certificate expiry details as a compact, risk-colored report image."""
    template = template if isinstance(template, dict) else {}
    items = [row for row in items if isinstance(row, dict)]
    items.sort(key=lambda row: _number(row.get('days_left')) if _number(row.get('days_left')) is not None else 10**9)
    allowed = {'ssl_summary', 'ssl_table'}
    configured = template.get('elements')
    elements = [key for key in configured if key in allowed] if isinstance(configured, list) else ['ssl_summary', 'ssl_table']
    elements = list(dict.fromkeys(elements)) or ['ssl_summary', 'ssl_table']
    title_font, card_font, body_font, small_font = _font(36, True), _font(23, True), _font(20), _font(17)
    summary_height = 116
    table_header_height, row_height = 48, 70
    table_height = table_header_height + max(1, len(items)) * row_height + 28
    content_height = sum(summary_height if key == 'ssl_summary' else table_height for key in elements) + 18 * max(0, len(elements) - 1)
    image_height = max(290, 158 + content_height + 42)
    image = Image.new('RGB', (WIDTH*SCALE, image_height*SCALE), '#F5F7FA')
    draw = _Canvas(image)
    draw.rounded_rectangle((25, 25, WIDTH - 25, image_height - 25), radius=24, fill=COLORS['card'], outline=COLORS['border'], width=2)
    draw.rounded_rectangle((55, 54, 64, 110), radius=4, fill='#D97706')
    draw.text((82, 51), 'SSL 证书到期提醒', font=title_font, fill=COLORS['ink'])
    draw.text((82, 96), sampled_at or datetime.now(get_tzinfo()).strftime('%Y-%m-%d %H:%M:%S'), font=small_font, fill=COLORS['muted'])
    y = 144
    nearest = _number(items[0].get('days_left')) if items else None
    for element in elements:
        if element == 'ssl_summary':
            cards = [
                ('待处理证书', f'{len(items)} 项', '#B42318', '#FEF3F2'),
                ('最近到期', f'{nearest:g} 天' if nearest is not None else '—', '#B54708', '#FFF7ED'),
                ('高风险（7 天内）', f'{sum(1 for row in items if (days := _number(row.get("days_left"))) is not None and days <= 7)} 项', '#B42318', '#FEF3F2'),
            ]
            gap = 14
            width = (WIDTH - 110 - gap * 2) // 3
            for index, (label, value, color, fill) in enumerate(cards):
                left = 55 + index * (width + gap)
                draw.rounded_rectangle((left, y, left + width, y + summary_height), radius=17, fill=fill, outline=COLORS['border'], width=1)
                draw.text((left + 17, y + 16), label, font=body_font, fill=COLORS['muted'])
                draw.text((left + 17, y + 54), value, font=_font(25, True), fill=color)
            y += summary_height + 18
        elif element == 'ssl_table':
            left, width = 55, WIDTH - 110
            draw.rounded_rectangle((left, y, left + width, y + table_height), radius=17, fill=COLORS['card'], outline=COLORS['border'], width=2)
            draw.text((left + 18, y + 14), '证书明细', font=card_font, fill=COLORS['ink'])
            top = y + 48
            draw.rectangle((left + 12, top, left + width - 12, top + table_header_height), fill='#F3F6FA')
            column_x = [left + 22, left + 280, left + 540, left + 785, left + 970]
            column_widths = [245, 248, 230, 165, 105]
            for x, label in zip(column_x, ('环境 / 证书', '域名', '预计到期时间', '剩余时间', '影响范围')):
                draw.text((x, top + 16), label, font=small_font, fill=COLORS['muted'])
            if not items:
                draw.text((left + 24, top + table_header_height + 22), '暂无证书到期记录', font=body_font, fill=COLORS['muted'])
            for index, row in enumerate(items):
                row_top = top + table_header_height + index * row_height
                draw.line((left + 12, row_top, left + width - 12, row_top), fill=COLORS['grid'], width=1)
                env = _fit(draw, row.get('env') or row.get('name') or '证书', body_font, column_widths[0])
                cert = _fit(draw, row.get('cert') or row.get('cert_label') or row.get('name'), small_font, column_widths[0])
                host = _fit(draw, row.get('host'), small_font, column_widths[1])
                expires = _fit(draw, row.get('expire_at'), small_font, column_widths[2])
                impact = _fit(draw, row.get('impact'), small_font, column_widths[4])
                days = _number(row.get('days_left'))
                days_label = f'{days:g} 天' if days is not None else '—'
                if days is not None and days <= 7:
                    color, fill = '#B42318', '#FEF3F2'
                elif days is not None and days <= 30:
                    color, fill = '#B54708', '#FFF7ED'
                else:
                    color, fill = '#175CD3', '#EFF8FF'
                draw.text((column_x[0], row_top + 13), env, font=body_font, fill=COLORS['ink'])
                draw.text((column_x[0], row_top + 39), cert, font=small_font, fill=COLORS['muted'])
                draw.text((column_x[1], row_top + 24), host, font=small_font, fill=COLORS['ink'])
                draw.text((column_x[2], row_top + 24), expires, font=small_font, fill=COLORS['ink'])
                badge_width = draw.textbbox((0, 0), days_label, font=small_font)[2] + 22
                draw.rounded_rectangle((column_x[3] - 7, row_top + 18, column_x[3] + badge_width, row_top + 46), radius=12, fill=fill)
                draw.text((column_x[3] + 4, row_top + 24), days_label, font=small_font, fill=color)
                draw.text((column_x[4], row_top + 24), impact, font=small_font, fill=COLORS['muted'])
            y += table_height + 18
    output = BytesIO()
    image.save(output, format='PNG', compress_level=4)
    return output.getvalue()
