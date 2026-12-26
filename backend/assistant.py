"""Conversation commands shared by CloudDeploy Web and DingTalk."""
from __future__ import annotations

from datetime import datetime
import math
import re

from app_time import get_tzinfo


HELP = ('你好，我是小维。你可以直接问我：\n'
        '• 查看大区，或查看 na 大区机器\n'
        '• 查看 na 大区的 worker1 机器的实时资源\n'
        '• 查看 cn 大区 manager Swarm 服务详情\n'
        '• 最近部署、最近告警（可用大区缩小范围）\n'
        '• 可用功能，或打开应用部署')
RESOURCE_MENUS = ('nodeboard', 'nodemon', 'monitoralerts', 'monitor')
PAGES = (
    ('dashboard', '工作台'),
    ('bastion', '堡垒机会话'),
    ('monitor', 'SSH 终端'),
    ('deploy', '应用部署'),
    ('milestones', '版本里程碑'),
    ('upload', '文件与存储'),
    ('nodeboard', '节点大看板'),
    ('nodemon', '节点监控'),
    ('monitoralerts', '监控告警'),
    ('dkops', 'Docker 运维'),
    ('swarm', 'Swarm 集群'),
    ('scripts', '脚本与 cron'),
    ('xfer', '传输记录'),
    ('opsmon', '预警中心'),
    ('notify', '通知设置'),
    ('scheduler', '定时任务'),
    ('logs', '日志中心'),
    ('users', '用户与权限'),
    ('config', '系统设置'),
    ('external-api', '接口管理'),
)
PAGE_ALIASES = {'部署': 'deploy', '部署记录': 'deploy', '堡垒机': 'bastion', '大看板': 'nodeboard',
                '告警': 'monitoralerts', 'swarm': 'swarm', 'docker': 'dkops', '操作日志': 'logs'}
DEPLOY_STATES = {'ok': '成功', 'fail': '失败', 'running': '进行中', 'cancel': '已终止'}
IDENTIFIER = r'[^\s，。！？,!?/]{1,80}'
SERVICE = r'[A-Za-z0-9_.-]{1,128}'
COMMANDS = (
    ('resources', rf'(?:资源|实时资源)\s+({IDENTIFIER})\s+({IDENTIFIER})'),
    ('swarm', rf'swarm\s+({IDENTIFIER})\s+({IDENTIFIER})(?:\s+({SERVICE}))?'),
    ('resources', rf'({IDENTIFIER}?)\s*大区\s*(?:的\s*)?({IDENTIFIER}?)\s*(?:机器|节点)?\s*(?:的\s*)?(?:实时)?资源(?:采集|详情|状态)?'),
    ('swarm', rf'({IDENTIFIER}?)\s*大区\s*(?:的\s*)?({IDENTIFIER}?)\s*(?:的\s*)?swarm\s*服务(?:详情|列表)?(?:\s+({SERVICE}))?'),
)


def clean_command(value):
    if not isinstance(value, str) or len(value) > 300:
        return ''
    value = value.strip().rstrip('。！？!?').strip()
    return re.sub(r'^[@＠]小维(?:\s+|$)', '', value).strip()


def is_help(value):
    return value is None or (isinstance(value, str) and len(value) <= 300
                             and clean_command(value).casefold() in ('', '帮助', '菜单', 'help', '你能做什么', '怎么用'))


def help_reply():
    return _reply(HELP, [{'label': '查看大区', 'command': '查看大区'}, {'label': '可用功能', 'command': '可用功能'}])


def parse_command(value):
    value = clean_command(value)
    if not value:
        return None
    value = re.sub(r'^(?:我想|帮我|请)?\s*(?:查看|查询|看)\s*', '', value)
    for kind, pattern in COMMANDS:
        match = re.fullmatch(pattern, value, re.IGNORECASE)
        if match:
            region, machine, *service = match.groups()
            return kind, region, machine, next(iter(service), None)
    return None


def _stamp(seconds):
    return datetime.fromtimestamp(seconds, get_tzinfo()).isoformat(sep=' ', timespec='seconds')


def _label(value, limit=128):
    return ' '.join(str(value or '').split())[:limit] or '—'


def _resources(title, row):
    from app_scheduler import AppScheduler

    stats = row.get('stats') or {}
    if not stats or not row.get('sampled_at'):
        return f'{title} 当前没有可用的实时资源采样。'
    lines = [f'{title} · 实时资源', f"采集时间 {_stamp(row['sampled_at'])}"]
    for key, label in (('cpu', 'CPU'), ('mem', '内存'), ('disk', '根目录磁盘'), ('swap', 'Swap'), ('load1', '1 分钟负载')):
        value = AppScheduler._node_metric_value(stats, key)
        if value is not None and math.isfinite(value):
            suffix = '' if key == 'load1' else '%'
            lines.append(f'{label} {value:.1f}{suffix}')
    return '\n'.join(lines)


def _swarm(title, row, service_name):
    swarm = row.get('swarm') or {}
    snap = swarm.get('snapshot')
    if not snap or not swarm.get('collected_at'):
        return f'{title} 暂无近期 Swarm 快照，请确认该节点为机器池中的 Manager。'
    if not snap.get('active') or not (snap.get('local') or {}).get('control'):
        return f'{title} 当前没有可查询的 Swarm Manager 状态。'
    if snap.get('ok') is False or any(str(item).startswith('services:') for item in snap.get('warnings') or []):
        return f'{title} 的 Swarm 服务采集失败，请稍后重试。'
    services = snap.get('services') or []
    lines = [f'{title} · Swarm 服务', f"采集时间 {_stamp(swarm['collected_at'])}"]
    if service_name:
        services = [item for item in services if item.get('name') == service_name]
        if not services:
            return '\n'.join([*lines, f'未找到服务 {service_name}。'])
        item = services[0]
        for label, key in (('名称', 'name'), ('Stack', 'stack'), ('副本', 'replicas'), ('模式', 'mode'),
                           ('镜像', 'image'), ('发布端口', 'ports'), ('更新状态', 'update_state')):
            lines.append(f'{label}  {_label(item.get(key), 200)}')
    else:
        lines.append(f'共 {len(services)} 个服务')
        for item in sorted(services, key=lambda item: item.get('name') or '')[:15]:
            lines.append(f"{_label(item.get('name'), 80)}  {_label(item.get('replicas'), 20)}")
        if len(services) > 15:
            lines.append('显示前 15 条。输入 Swarm 大区 机器 服务名可查询单项详情。')
    return '\n'.join(lines)


def _can_read(api, cfg, uid, page):
    if page == 'external-api':
        return api._bastion_user_is_admin(cfg, uid)
    return 'read' in api._bastion_user_menu_actions(cfg, uid, page)


def _match(rows, value, name):
    exact = [(key, row) for key, row in rows if key.casefold() == value.casefold()]
    matches = exact or [(key, row) for key, row in rows if str(row.get(name) or '').casefold() == value.casefold()]
    return matches[0] if len(matches) == 1 else (None, None)


def _regions(cfg, region_codes):
    return [(code, row) for code, row in (cfg.get('regions') or {}).items()
            if region_codes is None or code in region_codes]


def _machines(api, cfg, uid, region, row):
    return [(machine['role'], machine) for machine in row.get('machines') or [] if machine.get('role')
            and api._bastion_can_access_machine(cfg, uid, region, machine['role'])]


def query(api, cfg, region_codes, uid, command):
    kind, region_input, machine_input, service_name = command
    menus = ('swarm',) if kind == 'swarm' else RESOURCE_MENUS
    if not any(_can_read(api, cfg, uid, menu) for menu in menus):
        return '当前账号没有此查询权限，请联系管理员。', None
    region, group = _match(_regions(cfg, region_codes), region_input, 'name')
    if region is None:
        return '大区不可用，请输入已授权的大区编码。', None
    role, _ = _match(_machines(api, cfg, uid, region, group), machine_input, 'name')
    if role is None:
        return '机器不可用，请输入已授权的机器角色编码。', None
    target = {'region': region, 'role': role}
    result = api.get_machine_pool_snapshots([target], kind == 'swarm', uid, base_cfg=cfg)
    if not result.get('ok') or not result.get('items'):
        return '机器池数据当前不可用，请稍后重试。', target
    row = result['items'][0]
    title = f'{_label(region)} / {_label(role)}'
    if row.get('state') != 'ok':
        return f"{title} 当前没有可用采样 · {row.get('reason') or '请稍后重试'}", target
    text = _swarm(title, row, service_name) if kind == 'swarm' else _resources(title, row)
    return text, target


def _reply(text, actions=()):
    return {'text': text, 'actions': list(actions)}


def _page_action(page):
    return {'label': f'打开{dict(PAGES)[page]}', 'page': page}


def _visible_pages(api, cfg, uid):
    return [(page, label) for page, label in PAGES if _can_read(api, cfg, uid, page)]


def _page_reply(api, cfg, uid, name):
    lookup = re.sub(r'\s+', '', name).casefold()
    page = PAGE_ALIASES.get(lookup)
    pages = _visible_pages(api, cfg, uid)
    for candidate, label in pages:
        if candidate == page or re.sub(r'\s+', '', label).casefold() == lookup:
            return {**_reply(f'可在 CloudDeploy 打开「{label}」。', [_page_action(candidate)]), 'open_page': candidate}
    return _reply('该功能当前不可访问。输入「可用功能」查看你的菜单。')


def _inventory(api, cfg, uid, regions, region_input):
    resources = any(_can_read(api, cfg, uid, menu) for menu in RESOURCE_MENUS)
    swarm = _can_read(api, cfg, uid, 'swarm')
    if not (resources or swarm):
        return _reply('当前账号没有节点资源或 Swarm 查看权限。')
    if not region_input:
        visible = [(code, row) for code, row in regions if _machines(api, cfg, uid, code, row)]
        if not visible:
            return _reply('当前没有可查看的大区。')
        lines = [f'可查看的大区（{len(visible)} 个）']
        lines.extend(f'• {_label(code, 40)} · {_label(row.get("name") or code, 60)}' for code, row in visible[:20])
        if len(visible) > 20:
            lines.append('显示前 20 个大区。')
        lines.append(f'继续输入「查看 {visible[0][0]} 大区机器」。')
        return _reply('\n'.join(lines), [{'label': code, 'command': f'查看 {code} 大区机器'} for code, _ in visible[:5]])
    region, row = _match(regions, region_input, 'name')
    machines = _machines(api, cfg, uid, region, row) if region is not None else []
    if not machines:
        return _reply('该大区暂无可查看的机器。')
    lines = [f'{_label(region)} · 可查看的机器（{len(machines)} 台）']
    lines.extend(f'• {_label(role, 60)} · {_label(machine.get("name") or role, 60)}'
                 for role, machine in machines[:20])
    if len(machines) > 20:
        lines.append('显示前 20 台机器。')
    command = '资源' if resources else 'Swarm'
    lines.append(f'继续输入「{command} {region} {machines[0][0]}」。')
    return _reply('\n'.join(lines), [{'label': role, 'command': f'{command} {region} {role}'} for role, _ in machines[:5]])


def _history(api, store, cfg, uid, regions, region_input, kind):
    page = 'deploy' if kind == '部署' else 'monitoralerts'
    if not _can_read(api, cfg, uid, page):
        return _reply('当前账号没有此查询权限，请联系管理员。')
    if region_input:
        region, row = _match(regions, region_input, 'name')
        if region is None:
            return _reply('大区不可用，请输入已授权的大区编码。')
        regions = [(region, row)]
    if kind == '部署':
        allowed = {code for code, _ in regions}
        rows = [row for row in api.get_deploy_history(uid, cfg=cfg)
                if row.get('region') in allowed and row.get('kind', 'deploy') in ('deploy', 'rollback')][:5]
        lines = [f"• {_label(row.get('start'), 32)} · {_label(row.get('region'), 30)} · "
                 f"{'回滚' if row.get('kind') == 'rollback' else '部署'} {DEPLOY_STATES.get(row.get('status'), '状态未知')}"
                 for row in rows]
    else:
        from database.operations import load_checks

        machine_ids = {key for code, row in regions for role, machine in _machines(api, cfg, uid, code, row)
                       for key in (str(machine.get('id') or f'{code}:{role}'), f'{code}:{role}')}
        lines = []
        if machine_ids:
            with store._repository(index=False) as (repo, _):
                reports = load_checks(repo, 50)
            for report in reports:
                for hit in report.get('hits') or []:
                    refs = hit.get('machine_ids') or str(hit.get('machine_id') or '').split(',')
                    refs = {str(ref).strip() for ref in refs if ref}
                    if refs and refs <= machine_ids:
                        lines.append(f"• {_label(report.get('at'), 30)} · {_label(hit.get('node'), 65)} · "
                                     f"{_label(hit.get('event'), 85)}")
                        if len(lines) == 5:
                            return _reply('\n'.join([f'最近{kind}', *lines]), [_page_action(page)])
    return _reply('\n'.join([f'最近{kind}', *lines]) if lines else f'当前范围内暂无近期{kind}记录。', [_page_action(page)])


def assist(api, store, cfg, uid, message, *, region_codes=None):
    """Resolve one read or page shortcut using the current account and channel scope."""
    command = clean_command(message)
    if is_help(message):
        return help_reply()
    command = re.sub(r'^(?:我想|帮我|请)\s*', '', command)
    parsed = parse_command(command)
    if parsed:
        text, target = query(api, cfg, region_codes, uid, parsed)
        destinations = ('swarm',) if parsed[0] == 'swarm' else ('nodeboard', 'nodemon')
        actions = []
        for page in destinations:
            if _can_read(api, cfg, uid, page) and (page != 'nodemon' or target):
                action = _page_action(page)
                if page == 'nodemon':
                    action['node'] = target
                actions.append(action)
        return _reply(text, actions)
    if command in ('可用功能', '功能列表', '查看功能', '有哪些功能'):
        pages = _visible_pages(api, cfg, uid)
        if not pages:
            return _reply('当前账号暂无可打开的功能。')
        return _reply('可用功能\n' + '、'.join(label for _, label in pages) + '\n输入「打开 功能名」进入对应页面。',
                      [_page_action(page) for page, _ in pages[:5]])
    opened = re.fullmatch(r'(?:打开|进入|去)\s*(.+)', command)
    if opened:
        return _page_reply(api, cfg, uid, opened[1])
    command = re.sub(r'^(?:查看|查询|看)\s*', '', command)
    regions = _regions(cfg, region_codes)
    if command in ('大区', '大区列表', '有哪些大区'):
        return _inventory(api, cfg, uid, regions, None)
    machines = re.fullmatch(rf'({IDENTIFIER}?)\s*大区\s*(?:的\s*)?(?:机器|节点)(?:列表)?', command)
    if machines:
        return _inventory(api, cfg, uid, regions, machines[1])
    history = re.fullmatch(rf'(?:({IDENTIFIER}?)\s*大区\s*(?:的\s*)?)?最近\s*(部署|告警)(?:记录)?', command)
    if history:
        return _history(api, store, cfg, uid, regions, *history.groups())
    help_result = help_reply()
    help_result['text'] = '这句话暂时无法识别，试试下面的问法。\n\n' + help_result['text']
    return help_result
