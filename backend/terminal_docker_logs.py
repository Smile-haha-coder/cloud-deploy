"""Bounded read-only Docker log queries on the selected SSH daemon."""
import json
import re
import shlex
from datetime import datetime

from backend.business_logs import LIST_SERVICES, DOCKER, SERVICE_NAME, LOCAL_CONTAINERS, validate_limit

MANAGER_MARKER = '__CDP_MANAGER_SERVICES__:'
CATALOG_COMMAND = (
    LOCAL_CONTAINERS + " || exit 1\n"
    "if [ \"$(" + DOCKER + " info --format '{{.Swarm.ControlAvailable}}' 2>/dev/null)\" = true ]; then\n"
    "  printf '\\n%s\\n' '" + MANAGER_MARKER + "'\n"
    "  " + LIST_SERVICES + "\nfi"
)


_TIME = re.compile(r'(?:\d+(?:\.\d+)?(?:ns|us|ms|s|m|h)|\d{4}-\d\d-\d\d(?:T[\d:.]+(?:Z|[+-]\d\d:\d\d)?)?)')
_STAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)')


def stamp_key(stamp):
    if not stamp:
        return None
    if not _STAMP.fullmatch(stamp):
        raise ValueError('监听时间无效')
    fraction = re.search(r'\.(\d+)', stamp)
    nanos = int((fraction.group(1) if fraction else '').ljust(9, '0') or '0')
    base = re.sub(r'\.\d+', '', stamp).replace('Z', '+00:00')
    try:
        return int(datetime.fromisoformat(base).timestamp()) * 1_000_000_000 + nanos
    except ValueError as exc:
        raise ValueError('监听时间无效') from exc


def options(value, source):
    if source not in ('swarm', 'docker') or not isinstance(value, dict):
        raise ValueError('Docker 日志选项无效')
    rows = value.get('docker_options')
    if not isinstance(rows, list) or len(rows) > 9:
        raise ValueError('Docker 日志选项无效')
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Docker 日志选项无效')
        key, val = row.get('key'), row.get('value')
        if key not in ('since', 'until', 'timestamps', 'follow', 'details', 'raw', 'no-trunc', 'no-task-ids', 'no-resolve') or key in result:
            raise ValueError('不支持或重复的 Docker 日志选项')
        if key in ('raw', 'no-trunc', 'no-task-ids', 'no-resolve') and source != 'swarm':
            raise ValueError('该选项仅支持 Swarm 服务日志')
        if key == 'until' and source == 'swarm':
            raise ValueError('Swarm 服务日志不支持 until')
        if key in ('since', 'until'):
            if not isinstance(val, str) or len(val) > 64 or not _TIME.fullmatch(val):
                raise ValueError('请输入有效时间，例如 15m 或 RFC3339 时间')
        elif type(val) is not bool:
            raise ValueError('Docker 开关选项必须为布尔值')
        result[key] = val
    return result


def command(name, source, limit, opts, *, cursor=None, streaming=False, export_all=False):
    if not isinstance(name, str) or not SERVICE_NAME.fullmatch(name) or source not in ('swarm', 'docker'):
        raise ValueError('Docker 日志目标无效')
    validate_limit(limit)
    args = ['docker', '--host', 'unix:///var/run/docker.sock']
    args += ['service', 'logs'] if source == 'swarm' else ['logs']
    args += ['--tail', 'all' if export_all or (cursor and opts.get('follow')) else str(limit)]
    for key, val in opts.items():
        if key == 'follow':
            if val and streaming:
                args.append('--follow')
        elif key == 'timestamps':
            if val and not cursor:
                args.append('--timestamps')
        elif key in ('since', 'until'):
            if key != 'since' or not cursor:
                args += ['--' + key, val]
        elif val:
            args.append('--' + key)
    if cursor:
        args += ['--since', cursor]
    # The polling cursor requires timestamps even if the display hides them.
    if opts.get('follow') and not streaming and '--timestamps' not in args:
        args.append('--timestamps')
    args.append(name)
    return args


def catalog(raw, manager, services=''):
    targets = {}
    for line in raw.splitlines():
        parts = line.split('\t')
        if len(parts) < 3:
            continue
        _, name, state = parts[:3]
        if SERVICE_NAME.fullmatch(name):
            targets[('docker', name)] = {'name': name, 'source': 'docker', 'running': state == 'running'}
    if manager:
        for name in services.splitlines():
            name = name.strip()
            if SERVICE_NAME.fullmatch(name):
                targets[('swarm', name)] = {'name': name, 'source': 'swarm', 'running': True}
    return sorted(targets.values(), key=lambda x: (x['source'] != 'swarm', not x['running'], x['name']))


def parse_output(raw, opts, filters, limit, watch=None, export_all=False):
    """Keep a timestamp and occurrence count to deduplicate inclusive --since."""
    previous = (watch or {}).get('positions') or {}
    if not isinstance(previous, dict):
        raise ValueError('监听位置无效')
    cursor = previous.get('timestamp', '')
    count = previous.get('count', 0)
    if cursor and (not isinstance(cursor, str) or not _STAMP.fullmatch(cursor)):
        raise ValueError('监听时间无效')
    cursor_key = stamp_key(cursor)
    last_key = cursor_key
    if type(count) is not int or not 0 <= count <= 100000:
        raise ValueError('监听位置无效')
    entries, seen, last, occurrences = [], 0, cursor, count
    matched = 0
    terms = [term.casefold() for term in filters.get('keywords') or []]
    check = all if filters.get('mode') == 'all' else any
    for line in raw.splitlines():
        stamp = _STAMP.search(line) if opts.get('timestamps') or opts.get('follow') else None
        ts = stamp.group(0) if stamp else ''
        try:
            key = stamp_key(ts) if ts else None
        except ValueError:
            stamp, ts, key = None, '', None
        if cursor_key is not None and key is not None and key < cursor_key:
            continue
        if cursor_key is not None and key == cursor_key:
            seen += 1
            if seen <= count:
                continue
        if ts:
            if key == last_key:
                occurrences += 1
            elif last_key is None or key > last_key:
                last, last_key, occurrences = ts, key, 1
        text = line if opts.get('timestamps') or not stamp else line[:stamp.start()] + line[stamp.end():].lstrip()
        if terms:
            folded = text.casefold()
            if not check(term in folded for term in terms):
                continue
        matched += 1
        # --tail controls the initial Docker backlog. A watch advances its
        # cursor over this entire byte-bounded batch, so deliver every match.
        if export_all or watch is not None or len(entries) < limit:
            entries.append({'text': text, 'timestamp': ts})
    return {'entries': entries, 'matched': matched, 'positions': {'timestamp': last, 'count': occurrences}}


# The remote process merges Docker's stderr (container stderr is log data) and
# caps both bytes and execution time. Arguments arrive as JSON over stdin.
RUNNER = r'''
import json, os, selectors, signal, subprocess, sys, time
request = json.loads(sys.stdin.buffer.read().splitlines()[-1])
args = request['args']
started = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
out = bytearray()
deadline = time.monotonic() + 12
truncated = False
try:
    sel = selectors.DefaultSelector()
    sel.register(p.stdout, selectors.EVENT_READ)
    while True:
        if time.monotonic() >= deadline:
            truncated = True
            break
        if not sel.select(max(0, deadline-time.monotonic())):
            truncated = True
            break
        block = os.read(p.stdout.fileno(), 65536)
        if not block:
            break
        out.extend(block)
        if len(out) >= request['max_bytes']:
            del out[request['max_bytes']:]
            truncated = True
            break
    if truncated and p.poll() is None:
        p.kill()
    code = p.wait(timeout=1)
finally:
    if p.poll() is None:
        p.kill()
    p.stdout.close()
if truncated:
    out = out[:out.rfind(b'\n')+1] if b'\n' in out else bytearray()
print(json.dumps({'output':out.decode('utf-8','replace'), 'code':code, 'truncated':truncated, 'started':started}, ensure_ascii=False))
'''
RUN_COMMAND = 'python3 -c ' + shlex.quote(RUNNER)


def payload(args, export_all=False):
    return json.dumps({'args': args, 'max_bytes': 8 * 1024 * 1024 if export_all else 2 * 1024 * 1024})


def preview(args):
    return shlex.join(args)
