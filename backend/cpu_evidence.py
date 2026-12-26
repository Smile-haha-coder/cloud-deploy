"""Describe the coverage of archived CPU process samples."""
import math


def cpu_sample_note(node, format_time):
    sample = node.get('cpu_sample')
    if not isinstance(sample, dict):
        return '旧版进程排名仅供参考，采样窗口未知，无法定位触发进程。'
    status = sample.get('status')
    if status == 'unavailable':
        return '本次进程 CPU 差值采样不可用，无法确定触发进程。'
    try:
        seconds = float(sample.get('seconds'))
    except (ValueError, TypeError, OverflowError):
        seconds = 0
    if not math.isfinite(seconds) or seconds <= 0:
        return '进程采样窗口未知，排名仅供参考。'
    end = node.get('sampled_at')
    try:
        start = float(end) - seconds
        window = f'{format_time(start)} 至 {format_time(end)} · ' if start > 0 else ''
    except (ValueError, TypeError, OverflowError, OSError):
        window = ''
    note = f'{window}采样 {seconds:.2f} 秒 · 进程 CPU 以单核 100% 计，可超过 100%。整机占比按全部核心计算。'
    if status != 'ok':
        note += ' 部分进程可能已退出或无法读取，排名可能不完整。'
    return note
