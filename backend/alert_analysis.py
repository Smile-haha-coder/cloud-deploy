"""Analyze alert evidence without requesting live data from a monitored node."""
from datetime import datetime, timezone
import math

from backend.alert_history import container_matches_service
from backend.cpu_evidence import cpu_sample_note


PIPELINES = {
    'heartbeat': ('节点失联', '核对 SaaS 侧可达性、宿主机开机时间、Swarm 心跳和业务健康检查。'),
    'cpu': ('CPU 异常', '对照进程、容器与宿主机采样时间，再核对同一分钟的操作审计。'),
    'memory': ('内存与 OOM', '核对内核 OOM 事件、被杀 PID、容器 ID 和退出码。RSS 高只说明占用，根因还需要事件链。'),
    'disk': ('磁盘与 I/O', '对照挂载空间、inode、读写吞吐和等待时间。目录排行以已保存结果为准。'),
    'service': ('容器与服务恢复', '按任务创建、进程启动、健康检查、代理恢复的顺序对齐时间。'),
}
HISTORY_MINUTES = (15, 30, 60)


def trigger_metric(event):
    metric = str(event.get('metric') or '').casefold()
    if 'swap' in metric:
        return 'swap'
    if metric in ('mem', 'memory') or '内存' in metric:
        return 'memory'
    if metric == 'disk' or '磁盘' in metric:
        return 'disk'
    if metric == 'load1' or '负载' in metric:
        return 'load1'
    return 'cpu' if 'cpu' in metric else ''


def analysis_config(value, event, *, archived=False):
    value = value if isinstance(value, dict) else {}
    minutes = value.get('minutes')
    minutes = minutes if type(minutes) is int and minutes in HISTORY_MINUTES else 30
    kind = event.get('kind')
    metric = trigger_metric(event)
    if kind == 'heartbeat':
        primary, legacy = 'heartbeat', ['heartbeat', 'cpu', 'memory', 'disk', 'service']
    elif kind in ('docker_service', 'swarm_restart'):
        primary, legacy = 'service', ['service', 'heartbeat']
    elif metric in ('memory', 'swap'):
        primary, legacy = 'memory', ['memory', 'cpu', 'service']
    elif metric == 'disk':
        primary, legacy = 'disk', ['disk', 'cpu']
    else:
        primary, legacy = ('cpu' if metric else ''), ['cpu', 'memory', 'disk']
    chosen = value.get('pipelines')
    if isinstance(chosen, list) and value.get('mode') != 'auto' and not (
            archived and not value.get('mode') and chosen == legacy):
        keys = list(dict.fromkeys(key for key in chosen if isinstance(key, str) and key in PIPELINES))
    else:
        keys = [primary] if primary else []
    return {'minutes': minutes, 'pipelines': keys}


def analysis_metrics(config, event):
    metric = trigger_metric(event)
    fields = {'cpu': 'load1' if metric == 'load1' else 'cpu',
              'memory': 'swap' if metric == 'swap' else 'memory', 'disk': 'disk'}
    return tuple(fields[key] for key in config['pipelines'] if key in fields)


def _num(value):
    try:
        number = float(str(value).strip().removesuffix('%'))
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _percent(value):
    number = _num(value)
    return f'{number:.2f}'.rstrip('0').rstrip('.') + '%' if number is not None else ''


def _size(kib):
    number = _num(kib)
    if number is None:
        return ''
    return f'{number / (1024 ** 2):.2f} GiB' if number >= 1024 ** 2 else f'{number / 1024:.1f} MiB'


def _finding(label, value, source, at=None):
    return {'label': label, 'value': value, 'source': source, 'at': at}


def _peak(history, key, label):
    peaks = [(point[key + '_peak'], point['at']) for point in history if point.get(key + '_peak') is not None]
    if peaks:
        value, at = max(peaks)
        return _finding(label + '峰值', f'{value:g}' if key == 'load1' else _percent(value), '归档采样 · 分钟区间', at)
    averages = [(point[key], point['at']) for point in history if point.get(key) is not None]
    if averages:
        value, at = max(averages)
        return _finding(label + '最高分钟均值', f'{value:g}' if key == 'load1' else _percent(value), '归档采样 · 分钟区间', at)
    return None


def _process(node, section, label, metric):
    rows = [row for row in node.get(section) or [] if _num(row.get(metric)) is not None]
    if not rows:
        return None
    row = max(rows, key=lambda item: _num(item[metric]))
    name = row.get('workload') or row.get('name') or '进程'
    container = row.get('container_name') or ''
    values = (name, f"PID {row['pid']}" if row.get('pid') else '', container and f'容器 {container}',
              _percent(row.get(metric)) if metric == 'cpu' else _size(row.get(metric)),
              '整机 ' + _percent(row['host_cpu']) if metric == 'cpu' and _num(row.get('host_cpu')) is not None else '')
    sample = node.get('cpu_sample') if section == 'cpu_top' else None
    source = ('同步进程采样' if isinstance(sample, dict) and sample.get('status') in ('ok', 'partial')
              else '归档进程快照 · 仅供参考' if section == 'cpu_top' else '归档进程快照')
    at = node.get('sampled_at') if section == 'cpu_top' and isinstance(sample, dict) else node.get('resources_at')
    return _finding(label, ' · '.join(value for value in values if value), source, at)


def _node_findings(key, node, history, logs, event):
    stats = node.get('stats') or {}
    at = node.get('sampled_at')
    source = '最后有效采样' if node.get('last_known') else '归档机器快照'
    facts, gaps = [], []
    metric = trigger_metric(event)

    def add(label, value):
        if value:
            facts.append(_finding(label, value, source, at))

    if key == 'heartbeat':
        if at:
            add('最近有效采样', '失联前保留的有效样本' if node.get('last_known') else '记录关联的有效样本')
        else:
            gaps.append('最后成功采样时间')
        if node.get('collection_error'):
            facts.append(_finding('采集错误', node['collection_error'], '告警归档'))
        for log in logs[:4]:
            facts.append(_finding('采集状态',
                                  f"{log['state']} · {log['reason']} · {log['count']} 次",
                                  '归档采集状态变更', log['at']))
        if not logs:
            gaps.append('时间范围内的采集状态变更')
        gaps.append('独立业务健康检查或云主机状态')
    elif key == 'cpu':
        add('CPU 使用率', _percent(stats.get('cpu')))
        add('I/O 等待', _percent(stats.get('cpu_iowait')))
        add('CPU Steal', _percent(stats.get('cpu_steal')))
        load = stats.get('load') or stats.get('load1')
        add('系统负载', str(load) if load is not None else '')
        peak_metric = 'load1' if metric == 'load1' else 'cpu'
        facts.extend([_peak(history, peak_metric, '系统负载' if peak_metric == 'load1' else 'CPU'),
                      _process(node, 'cpu_top', 'CPU 排名首位', 'cpu')])
        if not node.get('cpu_top'):
            gaps.append('CPU 进程排行')
        facts.append(_finding('进程采样说明', cpu_sample_note(
            node, lambda ts: datetime.fromtimestamp(float(ts), timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')),
            '归档采样信息', at))
        if stats.get('cpu_iowait') is None or stats.get('cpu_steal') is None:
            gaps.append('I/O 等待或 CPU Steal')
    elif key == 'memory':
        used, total = _num(stats.get('mem_used')), _num(stats.get('mem_total'))
        if metric == 'swap':
            swap_used, swap_total = _num(stats.get('swap_used')), _num(stats.get('swap_total'))
            if swap_used is not None and swap_total:
                add('Swap 使用率', _percent(100 * swap_used / swap_total))
                add('Swap 用量', f'{_size(swap_used)} / {_size(swap_total)}')
            facts.append(_peak(history, 'swap', 'Swap'))
        else:
            add('内存使用率', _percent(100 * used / total) if used is not None and total else _percent(stats.get('mem')))
            add('内存 PSI（10 秒）', _percent(stats.get('mem_psi_some_avg10')))
            facts.extend([_peak(history, 'memory', '内存'), _process(node, 'procs', 'RSS 排名首位', 'rss_kb')])
            if not node.get('procs'):
                gaps.append('内存进程排行')
            if 'oom' in str(event.get('event') or '').casefold():
                gaps.append('内核 OOM 事件与退出码')
    elif key == 'disk':
        add('根分区使用率', _percent(stats.get('disk_pct')))
        add('I/O 等待', _percent(stats.get('cpu_iowait')))
        facts.append(_peak(history, 'disk', '根分区使用率'))
        deleted = node.get('deleted_open') or {}
        if deleted.get('file_count'):
            usage = _size(deleted.get('allocated_kb'))
            scope = ' · 可见文件下限' if deleted.get('partial') else ''
            facts.append(_finding('已删除仍被占用', f"{usage} · {deleted['file_count']} 个{scope}",
                                  '归档磁盘诊断', node.get('disk_top_sampled_at')))
        for mount in node.get('mounts', [])[:4]:
            parts = [mount.get('mount') or '挂载点', _percent(mount.get('used_pct'))]
            if (inode := _percent(mount.get('inode_pct'))):
                parts.append('inode ' + inode)
            facts.append(_finding('挂载占用', ' · '.join(filter(None, parts)), '归档挂载快照', node.get('resources_at')))
        for directory in (node.get('disk_top') or [])[:3]:
            parts = (directory.get('path') or directory.get('name'), _size(directory.get('used_kb')))
            facts.append(_finding('目录占用', ' · '.join(filter(None, parts)), '归档目录排行',
                                  node.get('disk_top_sampled_at')))
        if not node.get('mounts'):
            gaps.append('挂载及 inode')
        gaps.append('磁盘吞吐和延迟曲线')
    elif key == 'service':
        containers = node.get('containers') or []
        service = str(event.get('service') or '').strip()
        if containers and service and event.get('kind') == 'docker_service':
            usage = {str(item.get('Name') or item.get('Container') or '').lstrip('/'): item
                     for item in node.get('container_stats') or []}
            findings = [row for row in containers if container_matches_service(row, service)]
            if not findings:
                facts.append(_finding('目标服务', f'{service} · 归档列表中无匹配容器', '归档 Docker 快照', node.get('containers_at')))
            for row in findings[:4]:
                name = str(row.get('Names') or row.get('Name') or row.get('ID') or '').lstrip('/')
                metrics = usage.get(name) or {}
                parts = (name, row.get('Status') or row.get('State'),
                         f"CPU {metrics['CPUPerc']}" if metrics.get('CPUPerc') else '',
                         f"内存 {metrics['MemUsage']}" if metrics.get('MemUsage') else '')
                value = ' · '.join(str(part) for part in parts if part)
                if value:
                    facts.append(_finding('容器状态', value, '归档 Docker 快照', node.get('containers_at')))
        elif event.get('kind') != 'swarm_restart':
            gaps.append('容器及用量快照')
    return {'facts': [fact for fact in facts if fact], 'gaps': gaps}


def resource_mail_summary(hit):
    """Render the same bounded snapshot evidence that is available in history."""
    from backend.alert_history import build_snapshot
    metric = trigger_metric(hit)
    if metric not in ('cpu', 'load1', 'memory', 'swap', 'disk'):
        return ''
    key = {'swap': 'memory', 'load1': 'cpu'}.get(metric, metric)
    nodes = (build_snapshot(hit) or {}).get('nodes') or []
    lines = []
    for node in nodes[:5]:
        info = _node_findings(key, node, [], [], hit)
        title = str(node.get('role') or node.get('node') or node.get('id') or '节点')
        facts = [f"{x['label']} {x['value']}" for x in info['facts'][:7]]
        lines.append(title + ' · ' + ('，'.join(facts) or '未保存相关采样'))
        if info['gaps']:
            lines.append('缺少 ' + '、'.join(info['gaps'][:3]))
    if len(nodes) > 5:
        lines.append('其余节点请查看告警历史')
    lines.append('排查建议 · ' + PIPELINES[key][1])
    return '\n'.join(lines)[:4000] if nodes else '未保存节点采样，无法核实资源占用来源'


def build_analysis(config, nodes, swarm, series, logs, *, history_status, event):
    pipelines = []
    metric = trigger_metric(event)
    for key in config['pipelines']:
        title, next_step = PIPELINES[key]
        if (key, metric) == ('cpu', 'load1'):
            title = '系统负载'
        elif (key, metric) == ('memory', 'swap'):
            title = 'Swap 占用'
            next_step = '核对 Swap 使用率与换入、换出记录。'
        elif key == 'memory' and 'oom' not in str(event.get('event') or '').casefold():
            title = '内存占用'
            next_step = '对照归档内存、内存压力和进程 RSS。'
        sections = [_node_findings(key, node, series.get(str(node.get('id')), []),
                                   logs.get(str(node.get('id')), []), event) for node in nodes]
        cluster = []
        if key == 'service' and swarm:
            if swarm.get('replicas_text'):
                cluster.append(_finding('Swarm 副本', swarm['replicas_text'], '归档 Swarm 快照'))
            for item in (swarm.get('tasks') or [])[:6]:
                value = ' · '.join(str(field) for field in (item.get('Name') or item.get('name'), item.get('Node') or item.get('node'),
                    item.get('CurrentState') or item.get('current'), item.get('Error') or item.get('error')) if field)
                if value:
                    cluster.append(_finding('Swarm 任务', value, '归档 Swarm 快照'))
        pipelines.append({'key': key, 'title': title, 'nodes': sections, 'cluster': cluster, 'next_step': next_step})
    metrics = analysis_metrics(config, event)
    machines = [{**{key: node.get(key) for key in ('id', 'region', 'region_label', 'role', 'node', 'ip',
                                                    'alert_event', 'alert_value', 'alert_threshold', 'alert_status')},
                 'hostname': (node.get('stats') or {}).get('hostname'),
                 'points': [point for point in series.get(str(node.get('id')), [])
                            if any(point.get(key) is not None or point.get(key + '_peak') is not None for key in metrics)]}
                for node in nodes]
    return {'minutes': config['minutes'], 'pipelines': pipelines, 'machines': machines, 'metrics': metrics,
            'history_status': history_status, 'has_nodes': bool(nodes)}
