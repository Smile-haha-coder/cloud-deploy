"""Bounded Swarm incident diagnostics using already connected SSH transports."""
import re


def targets(current, machines, matches):
    """Find the newest task per replica slot and resolve its node in inventory."""
    service = str(current.get('service') or '')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', service):
        return []
    slots = {}
    for task in current.get('tasks') or []:
        name = str(task.get('name') or task.get('Name') or '').lstrip('\\_ ')
        prefix = service + '.'
        if not name.startswith(prefix):
            continue
        slot = name[len(prefix):].split('.', 1)[0]
        if slot:
            slots.setdefault(slot, []).append(task)
    result = []
    for tasks in slots.values():
        newest = tasks[0]
        state = str(newest.get('current') or newest.get('CurrentState') or '').lower()
        desired = str(newest.get('desired') or newest.get('DesiredState') or '').lower()
        if state.startswith('running') and desired == 'running':
            continue
        for i, task in enumerate(tasks + [newest]):
            state = str(task.get('current') or task.get('CurrentState') or '').lower()
            error = str(task.get('error') or task.get('Error') or '')
            if re.search(r'(?i)password|passwd|token|secret|authorization|api[_-]?key|bearer|://[^ ]+@|[?&][a-z0-9_-]+=', error):
                error = '[REDACTED]'
            node = str(task.get('node') or task.get('Node') or '').strip()
            fallback = i == len(tasks)
            if not fallback and (not node or not (state.startswith(('failed', 'rejected', 'orphaned', 'complete')) or error)):
                continue
            tid = str(task.get('id') or task.get('ID') or '')
            if not re.fullmatch(r'[a-z0-9]{12,64}', tid):
                if not fallback:
                    continue
                tid = ''
            candidates = [m for m in machines if matches(node, m)] if node and tid else []
            result.append({'node': node, 'task_id': tid, 'state': state[:120],
                           'error': error[:240], 'machine': candidates[0] if len(candidates) == 1 else None})
            break
    return result



def collect(pool, hit, cfg, matches, user_id, can_access=None):
    current = dict(hit.get('_swarm_current') or {})
    current['service'] = hit.get('service') or ''
    region = str(hit.get('region') or '')
    machines = ((cfg.get('regions') or {}).get(region) or {}).get('machines') or []
    rows = targets(current, machines, matches)
    evidence = []
    for target in rows[:3]:
        machine = target.pop('machine')
        row = {**target, 'region': region}
        if not machine:
            row['message'] = '未能唯一匹配本地机器，未执行诊断'
        elif can_access is not None and not can_access(region, str(machine.get('role') or '')):
            row['message'] = '无权访问故障节点，未执行诊断'
        elif pool is None:
            row['message'] = '无可复用的 SSH 会话'
        else:
            row['role'] = str(machine.get('role') or '')
            try:
                row.update(pool.collect_swarm_incident(region, row['role'], current['service'],
                                                       row['task_id'], user_id))
            except Exception:
                row['message'] = '无可用会话或诊断执行失败'
        evidence.append(row)
    return evidence or [{'message': '未观测到可归属的异常任务，未执行远端诊断'}]


def collect_docker(pool, hit, user_id):
    service = str(hit.get('service') or '')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', service):
        return []
    rows = []
    for node in (hit.get('_snapshot_nodes') or [])[:3]:
        region, role = node.get('region'), node.get('role')
        if not region or not role:
            continue
        row = {'node': role, 'role': role, 'region': region}
        try:
            if pool is None:
                raise RuntimeError('no pool')
            row.update(pool.collect_docker_incident(region, role, service, user_id))
        except Exception:
            row['message'] = '无可用会话或诊断执行失败'
        rows.append(row)
    return rows


def summary(rows):
    lines = []
    for row in rows:
        fields = ['节点 ' + str(row.get('node') or '未分配')]
        if row.get('task_id'):
            fields.append('任务 ' + str(row['task_id']))
        lines.append(' · '.join(fields + [str(row[k]) for k in ('state', 'error') if row.get(k)]))
        lines.extend(str(line) for line in (row.get('lines') or [])[:35])
        if row.get('message'):
            lines.append(str(row['message']))
    return '\n'.join(lines)[:12000]


def collector(service, task_id):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', service) or not re.fullmatch(r'[a-z0-9]{12,64}', task_id):
        raise ValueError('invalid Swarm incident target')
    return 'service=%r\ntask_id=%r\n' % (service, task_id) + SCRIPT


# Run only on an existing transport, with bounded output and a remote deadline.
SCRIPT = r"""
import json, re, signal, subprocess
signal.alarm(4)
lines = []
def finish(message):
    print(json.dumps(dict(lines=lines, message=message), ensure_ascii=False))
    raise SystemExit
def run(args):
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        output = p.stdout.read(16385)
        if len(output) > 16384:
            p.kill()
        code = p.wait(timeout=1)
        return code, output[:16384].decode('utf-8', 'replace')
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
def redact(s):
    if re.search(r'(?i)password|passwd|token|secret|authorization|api[_-]?key|bearer|://[^ ]+@|[?&][a-z0-9_-]+=', s):
        return '[REDACTED sensitive log line]'
    s = re.sub(r'(?i)(password|passwd|token|secret|authorization|api[_-]?key)(["\x27]?\s*[:=]\s*["\x27]?)[^\s,;"\x27]+', r'\1\2[REDACTED]', s)
    s = re.sub(r'(?i)bearer\s+[a-z0-9._~+/=-]+', 'Bearer [REDACTED]', s)
    return s[:400]
try:
    code, ids = run(['docker','ps','-a','--no-trunc','--filter','label=com.docker.swarm.task.id='+task_id,
                     '--filter','label=com.docker.swarm.service.name='+service,'--format','{{.ID}}'])
    cid = ids.strip().splitlines()[0] if ids.strip() else ''
    if code or not re.fullmatch('[a-f0-9]{64}',cid):
        if not code:
            code, journal = run(['journalctl','-u','docker','--since','5 minutes ago','-n','60','--no-pager','-o','cat'])
            if not code:
                lines.extend('docker journal: '+redact(line) for line in journal.splitlines() if task_id in line)
        finish('容器已不存在，已匹配任务日志' if lines else '未找到对应任务容器或日志，或 Docker 查询失败')
    code, state = run(['docker','inspect','--type','container','--format',
                       '{{json .State}}',cid])
    if code:
        finish('容器状态查询失败')
    state = json.loads(state)
    lines.append('docker inspect: status=%s exitCode=%s OOMKilled=%s error=%s' %
                 (state.get('Status'),state.get('ExitCode'),state.get('OOMKilled'),redact(str(state.get('Error') or ''))))
    code, logs = run(['docker','logs','--timestamps','--tail','30','--since','5m',cid])
    lines.extend('docker logs: '+redact(line) for line in logs.splitlines()[-30:])
    finish('已采集容器状态和最近日志' if not code else '日志查询失败')
except Exception:
    finish('诊断命令失败或超时')
"""

