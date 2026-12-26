"""Failure analysis uses only the selected deployment's bounded evidence."""
import re

# Only return recognized diagnostic tokens. Never archive arbitrary log lines,
# HTTP headers, command bodies, environment variables or application payloads.
RULES = (
    (r'NoUniqueBeanDefinitionException|expected single matching bean but found \d+|required a single bean, but \d+ were found',
     'Spring 依赖注入存在多个候选 Bean', '核对注入点和实现类，按业务明确限定 Bean，在预发验证启动。'),
    (r'NoSuchBeanDefinitionException|No qualifying bean of type .{1,160} available: expected at least 1',
     'Spring 缺少依赖 Bean', '检查组件扫描、依赖版本与激活的配置。'),
    (r'Could not resolve placeholder', '应用缺少配置项', '核对环境变量和 Nacos 配置。'),
    (r'OutOfMemoryError|OOMKilled=true|out of memory', '检测到内存耗尽信号', '对照容器内存限制、JVM 参数和主机内存曲线。'),
    (r'address already in use|port is already allocated', '端口占用', '核对端口映射和已有监听进程。'),
    (r'no space left on device', '磁盘空间或 inode 不足', '核对磁盘、inode 和 Docker 存储目录。'),
    (r'no suitable node|insufficient resources|scheduling constraints', 'Swarm 调度受阻', '核对节点可用性、约束、资源预留和启动新副本所需容量。'),
    (r'constraints must be a list|additional property [\w.-]+ is not allowed|yaml: line \d+', '部署文件校验失败', '核对本次使用的 YAML 和 placement.constraints 列表。'),
    (r'APPLICATION FAILED TO START|Application run failed|BeanCreationException|UnsatisfiedDependencyException',
     '应用初始化失败', '在失败节点查找最深层 Caused by 和启动失败说明。'),
    (r'unhealthy|health check failed', '健康检查失败', '核对探针路径、返回码、超时与启动耗时。'),
    (r'non-zero exit \(\d+\)|exitCode=[1-9]\d*|退出码 [1-9]\d*', '容器或命令异常退出', '结合任务 ID、容器日志和 OOM 标记确认退出原因。'),
    (r'no such image|manifest unknown|pull access denied|pulling image failed', '镜像拉取异常', '核对节点本地镜像、标签和仓库访问，已有本地镜像时需继续检查启动日志。'),
    (r'permission denied|authentication failed|无有效堡垒机会话|未配置 SSH', '认证或权限异常', '核对操作账号、有效会话和目标路径权限。'),
    (r'connection refused|connection timed out|i/o timeout', '连接失败', '检查目标地址、端口和服务可用性。'),
    (r'rollback_(?:started|completed|paused)|已回滚', 'Swarm 已触发回滚', '回滚是结果，需查看更新任务退出前的应用异常。'),
    (r'滚动更新中止|滚动未收敛|超时未完成滚动|新镜像副本不足', '滚动更新未收敛', '核对期望镜像、运行副本及旧任务状态。'),
)
COMMANDS = [
    ('Manager · 更新状态', "docker service inspect <服务全名> --format '{{json .UpdateStatus}}'"),
    ('Manager · 定位节点和失败任务', 'docker service ps --no-trunc <服务全名>'),
    ('Manager · 任务退出信息', "docker inspect --type task <任务ID> --format '{{json .Status}}'"),
    ('Manager · 任务日志', 'docker service logs --timestamps --tail 100 <任务ID>'),
    ('Worker · 定位容器', 'docker ps -a --filter label=com.docker.swarm.service.name=<服务全名>'),
    ('Worker · 退出码与健康状态', "docker inspect <容器ID> --format '{{json .State}}'"),
    ('Worker · 应用日志', 'docker logs --timestamps --tail 100 <容器ID>'),
    ('Worker · 已清理的任务', 'journalctl -u docker --since "<开始时间>" --until "<结束时间>" --no-pager | grep -F "<任务ID>"'),
    ('Worker · 持久卷', "docker volume inspect <栈名>_logs --format '{{.Mountpoint}}'"),
    ('Worker · 启动异常', "tail -c 524288 <日志目录>/<服务>/<日期>/{warn,error}.*.log | grep -E -A 10 'Caused by:|APPLICATION FAILED TO START|Exception encountered'"),
]


def signals(text):
    text = str(text or '')[-300000:]
    matches = []
    for pattern, title, tip in RULES:
        found = re.search(pattern, text, re.I)
        if found:
            matches.append((title, tip, found.group()[:90]))
    if matches and matches[0][0] == RULES[0][1]:
        details = []
        for pat in (r"bean with name '([\w.$-]+)'", r"field '([\w.$-]+)'",
                    r"bean of type '([\w.$-]+)'", r'found \d+: ([\w.$,-]+)'):
            hit = re.search(pat, text)
            if hit:
                details.append(hit[1][:160])
        matches[0] = (*matches[0][:2], ' · '.join([matches[0][2], *details]))
    return matches


def report(record, stamp, log=''):
    findings = []
    results = record.get('service_results') or {}
    for name, result in results.items():
        if not isinstance(result, dict) or result.get('status') == 'ok':
            continue
        failures = [x for x in result.get('machines', []) if isinstance(x, dict) and x.get('ok') is False]
        evidence = list(result.get('failure_evidence') or [])
        for item in failures:
            evidence.extend(signals(item.get('error')))
        if not evidence and len(results) == 1:
            evidence = signals(log)
        if failures or evidence or result.get('status') == 'fail':
            findings.append(finding(name, failures, evidence, result.get('diagnostic_nodes')))
    if not findings:
        findings.append(finding('部署任务', [], signals(str(record.get('summary') or '') + '\n' + log), []))
    return {'time': stamp, 'findings': findings[:40]}


def finding(name, failures, evidence, nodes):
    ordered = {rule[1]: i for i, rule in enumerate(RULES)}
    evidence = sorted(evidence, key=lambda e: ordered.get(e[0], 100))
    return {'service': name, 'stages': list(dict.fromkeys(
                f"{x.get('role')} · {x.get('phase')}" for x in failures))[:12],
            'title': evidence[0][0] if evidence else '证据不足，无法判定具体原因',
            'tip': evidence[0][1] if evidence else '查看部署日志和失败阶段。缺失的历史现场无法补采。',
            'signals': list(dict.fromkeys(x[2] for x in evidence))[:12],
            'nodes': (nodes or [])[:9]}


def collector(service, stack, seconds):
    if not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,126}', x) for x in (service, stack)):
        raise ValueError('invalid service')
    return "service=%r\nvolume=%r\nseconds=%d\n" % (
        service, stack + '_logs', min(300, max(1, seconds))) + SCRIPT


# Read bounded tails from a local named volume only. Never follow application symlinks.
SCRIPT = r"""
import os, stat, datetime, subprocess, json, signal, re
signal.alarm(4)
now = datetime.datetime.now()
start = now - datetime.timedelta(seconds=seconds)
root = subprocess.check_output(['docker','volume','inspect',volume,'--format','{{.Mountpoint}}'], timeout=1).decode().strip()
if not root.endswith('/volumes/'+volume+'/_data') or os.path.realpath(root)!=root:
    raise ValueError('volume')
rows = []
for day in {start.date(), now.date()}:
    folder = os.path.join(root,service,str(day))
    if os.path.realpath(folder)!=folder or not os.path.isdir(folder):
        continue
    fd = os.open(folder,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for level in ['warn','error']:
            names = [n for n in os.listdir(fd) if re.fullmatch(level+r'(?:\.\d+)?\.log',n)]
            for name in sorted(names,key=lambda n:(len(n),n),reverse=True)[:2]:
                with os.fdopen(os.open(name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=fd),'rb') as f:
                    st = os.fstat(f.fileno())
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    f.seek(max(0,st.st_size-262144))
                    for line in f.read(262144).decode('utf8','replace').splitlines():
                        if str(start)[:19] <= line[:19] <= str(now)[:19] and '| main ' in line:
                            parts = re.findall(r"NoUniqueBeanDefinitionException|NoSuchBeanDefinitionException|OutOfMemoryError|Application run failed|Could not resolve placeholder|BeanCreationException|UnsatisfiedDependencyException|(?:bean with name|field|bean of type) '[\w.$-]+'|expected single matching bean but found \d+: [\w.$,-]+",line[:4000])
                            if parts:
                                rows.append(' '.join(parts)[:900])
    finally:
        os.close(fd)
print(json.dumps({'lines':rows[-8:]}))
"""


def capture(result, output, pool, region, machines, service, stack, image, seconds, user_id=None):
    """Called only by the running deployment, never by a history RPC."""
    lines = output.splitlines()
    tasks = [line for line in lines if image in line and
             ('__CDP_ROLL_TASK__' in line or ('__CDP_LOG__' in line and f'{stack}_{service}.' in line))]
    diagnostics = [line for line in lines if line.startswith(('__CDP_ERR__', '__CDP_SVCLOG__'))]
    result['failure_evidence'] = signals('\n'.join(tasks + diagnostics))
    nodes = result['diagnostic_nodes'] = []
    latest = {}
    for line in tasks:
        if not line.startswith('__CDP_ROLL_TASK__ '):
            continue
        fields = line.split(' ', 1)[1].split('|', 6)
        if len(fields) == 7 and re.fullmatch(r'[a-z0-9]{12,64}', fields[0]) and re.fullmatch(r'[\w.-]{1,128}', fields[1]):
            state = re.match(r'[A-Za-z]+', fields[3])
            if state:
                latest[fields[0]] = f'{fields[1]} · {fields[0]} · {state.group()}'
    targets = []
    for machine in machines:
        role = machine['role']
        host = machine.get('swarm_host') or machine.get('scp_host') or role
        if any(host in line.replace('|', ' ').split() for line in tasks):
            targets.append(machine)
    for machine in (targets or machines)[:3]:
        role = machine['role']
        try:
            data = pool.collect_deploy_failure(region, role, service, stack, seconds, user_id)
            evidence = signals('\n'.join(data.get('lines') or []))
            result['failure_evidence'].extend(evidence)
            nodes.append(role + ' · ' + (evidence[0][2] if evidence else '时间窗内未命中启动异常'))
        except Exception:
            nodes.append(role + ' · 无可用会话或持久卷日志，未补采')
    nodes.extend(list(latest.values())[-6:])
