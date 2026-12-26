"""Read-only Docker and Swarm discovery and bounded business log queries."""

import json
import re
import shlex
from datetime import date, datetime, time, timedelta


class BusinessLogCancelled(ConnectionAbortedError):
    """The requesting browser stopped a business log query."""


RANGES = {f'{hours}h': timedelta(hours=hours) for hours in (1, 6, 12, 24)}
RANGES.update({f'{minutes}m': timedelta(minutes=minutes) for minutes in (15, 30)})
RANGES.update({f'{days}d': timedelta(days=days) for days in (3, 5, 7, 15, 30, 60)})
SERVICE_NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}')
RESULT_LIMIT = 200
QUERY_LIMITS = (50, 100, 200, 500, 1000)
OUTPUT_LIMIT = 10 * 1024 * 1024
FILE_LOG_ROOT = '/var/lib/docker/volumes/qc_logs/_data'

# Always inspect the Docker daemon on the machine whose SSH session is open.
DOCKER = 'docker --host unix:///var/run/docker.sock'
LIST_SERVICES = DOCKER + " service ls --format '{{.Name}}'"
CONTAINER_FORMAT = ('{{.ID}}{{"\t"}}{{.Names}}{{"\t"}}{{.State}}{{"\t"}}'
                    '{{.Label "com.docker.swarm.service.name"}}{{"\t"}}'
                    '{{.Label "com.docker.compose.service"}}')
LOCAL_CONTAINERS = DOCKER + ' ps -a --no-trunc --format ' + shlex.quote(CONTAINER_FORMAT)
NODE_ID = DOCKER + " info --format '{{.Swarm.NodeID}}'"

_TOPOLOGY = r'''
import json, subprocess, sys

docker = ['docker', '--host', 'unix:///var/run/docker.sock']
service = sys.argv[1]

def read(*args):
    return subprocess.check_output(docker + list(args), text=True, timeout=10)

def inspect_many(kind, template, ids):
    for i in range(0, len(ids), 100):
        for line in read('inspect', '--type', kind, '--format', template, *ids[i:i+100]).splitlines():
            yield line.split('\t')

label = read('service', 'inspect', '--format', '{{json .Spec.Labels}}', service)
stack = (json.loads(label) or {}).get('com.docker.stack.namespace', '')
tasks = read('service', 'ps', '-q', '--no-trunc', '--filter', 'desired-state=running', service).split()
node_ids = sorted({node for node, state in inspect_many(
    'task', '{{.NodeID}}{{"\t"}}{{.Status.State}}', tasks) if node and state == 'running'})
nodes = [dict(id=node, hostname=host, addr=addr) for node, host, addr in inspect_many(
    'node', '{{.ID}}{{"\t"}}{{.Description.Hostname}}{{"\t"}}{{.Status.Addr}}', node_ids)]
print(json.dumps({'stack': stack, 'nodes': nodes}))
'''

_SCAN = r'''
import contextlib, datetime, gzip, hashlib, heapq, io, json, os, re, signal, socket, stat, subprocess, sys, time
from collections import deque
from functools import lru_cache

# With NOPASSWD, sudo may pass the unused password line through to stdin.
request = json.loads(sys.stdin.buffer.read().splitlines()[-1])
docker = ['docker', '--host', 'unix:///var/run/docker.sock']

def docker_read(*args):
    return subprocess.check_output(docker + list(args), text=True, timeout=8).strip()

if request['node_id'] and docker_read('info', '--format', '{{.Swarm.NodeID}}') != request['node_id']:
    print('SSH 目标与 Swarm 节点 ID 不一致', file=sys.stderr)
    sys.exit(1)
try:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(request['timezone'])
except (ImportError, KeyError, ValueError):
    tz = datetime.timezone(datetime.timedelta(seconds=request['offset']))
start, end = request['start'], request['end']
operation = request.get('operation', 'search')
watch = request.get('watch', False)
terminal_watch = request.get('terminal_watch', False)
positions = request.get('positions')
tail_start = terminal_watch and positions is None and request.get('tail_start', False)
tail_bytes = 0
next_positions = {}
catalog = {}
catalog_roots = {}
catalog_labels = {}
catalog_running = []
catalog_historical = []
watch_bytes = 0
watch_more = False
wall_start = datetime.datetime.fromtimestamp(start, tz)
wall_end = datetime.datetime.fromtimestamp(end, tz)
wall_window = None
if not watch and wall_start.utcoffset() == wall_end.utcoffset():
    wall_window = tuple(value.isoformat(timespec='seconds').encode()[:19]
                        for value in (wall_start, wall_end))
    space_window = tuple(value.replace(b'T', b' ') for value in wall_window)
limit = request['limit']
file_export = operation == 'file' and limit is None and not watch and request.get('raw_output')
export_stream = file_export and request.get('export_stream', False)
first_matches = request.get('first_matches', False) or file_export
before, after = request.get('context', (0, 0))
context_tail = request.get('context_tail', False)
first_entries = deque() if context_tail else []
context_sizes = deque()
first_roots = []
first_containers = []
first_stack = contextlib.ExitStack()
raw_output = request.get('raw_output', False)
streaming = request.get('streaming', False)
raw_entry_bytes = 256 * 1024
raw_result_bytes = 6 * 1024 * 1024
export_batch = []
export_bytes = 0

def flush_export():
    global export_bytes
    if export_batch:
        print('{"entries":[' + ','.join(export_batch) + ']}', flush=True)
        export_batch.clear()
        export_bytes = 0
flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
directory = flags | os.O_DIRECTORY
terms = request['keywords']
folded = [term.casefold() for term in terms]
ascii_terms = [term.lower().encode() if term.isascii() else None for term in terms]
all_mask = (1 << len(terms)) - 1
any_term = request['mode'] == 'any'
timestamp = re.compile(rb'\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d{1,9})?(?:Z|[+-]\d\d:?\d\d)?')
json_time = re.compile(rb'"(?:@timestamp|timestamp|time|datetime)"\s*:\s*"?(' + timestamp.pattern + rb'|\d{13}|\d{10})(?=["\s,}])')
plain_time = re.compile(rb'^\s*\[?(' + timestamp.pattern + rb')')
level = re.compile(r'\b(TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL)\b')
date_token = re.compile(r'(?<!\d)(\d{4})[-_]?(\d{2})[-_]?(\d{2})(?!\d)')
flat_log = re.compile(r'(?:\.(?:log|out|txt|jsonl?)(?:[._-]|$)|\.gz$)', re.I)
service_dir = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}')
heap, errors = [], []
matched = scanned = scope_bytes = days = undated = 0
result_bytes = oversized = 0
output_limited = False
timed_out = False
log_dirs = []
container_output = False

class ScanTimeout(Exception):
    pass

def alarm(*_):
    raise ScanTimeout()

def line_matches(line, seen):
    if not terms:
        return 0
    if len(terms) == 1:
        needle = ascii_terms[0]
        return int(needle in line.lower() if needle is not None
                   else folded[0] in line.decode('utf-8', errors='replace').casefold())
    lowered = line.lower()
    decoded = None
    hits = 0
    for i, needle in enumerate(ascii_terms):
        bit = 1 << i
        if seen & bit:
            continue
        if needle is not None:
            found = needle in lowered
        else:
            if decoded is None:
                decoded = line.decode('utf-8', errors='replace').casefold()
            found = folded[i] in decoded
        if found:
            hits |= bit
    return hits

def complete(hits):
    return bool(hits) if any_term and all_mask else hits == all_mask

@lru_cache(maxsize=8192)
def local_second(value):
    return datetime.datetime.fromisoformat(value.decode('ascii')).replace(tzinfo=tz).timestamp()

def entry_timestamp(raw_time):
    if raw_time.isdigit():
        return int(raw_time) / (1000 if len(raw_time) == 13 else 1)
    tail = raw_time[19:]
    if tail == b'Z' or tail[:1] in (b'.', b',') and tail.endswith(b'Z') and tail[1:-1].isdigit():
        stamp = local_second_utc(raw_time[:19])
        if len(tail) > 1:
            digits = tail[1:-1][:6]
            stamp += int(digits) / 10 ** len(digits)
        return stamp
    if not tail or tail[:1] in (b'.', b',') and tail[1:].isdigit():
        second = raw_time[:19].replace(b' ', b'T')
        stamp = local_second(second)
        if tail:
            digits = tail[1:7]
            stamp += int(digits) / 10 ** len(digits)
        return stamp
    value = raw_time.decode('ascii').replace(',', '.').replace('Z', '+00:00')
    # Support older Python fromisoformat implementations.
    value = re.sub(r'\.(\d+)', lambda m: '.' + m[1][:6].ljust(6, '0'), value)
    if re.search(r'[+-]\d{4}$', value):
        value = value[:-2] + ':' + value[-2:]
    return datetime.datetime.fromisoformat(value).timestamp()

def save(raw_time, parts, day, name, number, root, record_bytes):
    global matched, result_bytes, oversized, output_limited
    try:
        stamp = end if raw_time is None else entry_timestamp(raw_time)
    except (ValueError, OverflowError, OSError):
        return
    if not watch and not start <= stamp <= end:
        return
    matched += 1
    if raw_output and record_bytes > raw_entry_bytes:
        oversized += 1
        return
    rank = (stamp, matched)
    if limit is not None and len(heap) >= limit and rank <= heap[0][:2]:
        return
    row = {'file': (day + '/' if day else '') + name, 'line': 0 if watch else number, 'directory': root}
    if not raw_output and record_bytes > 8192:
        row['text'] = summarize_parts(parts)
    else:
        row['parts'] = parts
    size = record_bytes if raw_output else 0
    if limit is None:
        size += len(root.encode()) + len(row['file'].encode()) + 160
    heapq.heappush(heap, (*rank, row, size))
    result_bytes += size
    if limit is not None and len(heap) > limit:
        result_bytes -= heapq.heappop(heap)[3]
    while result_bytes > raw_result_bytes:
        output_limited = True
        result_bytes -= heapq.heappop(heap)[3]

def summarize_parts(parts):
    width = min(3500, 7000 // len(parts)) if parts else 3500
    return '\n'.join(excerpt(part, width) for part in parts)

def render_entries():
    global output_limited
    rendered, size = [], 0
    for stamp, _, saved, _ in sorted(heap, reverse=True):
        row = saved.copy()
        parts = row.pop('parts', ())
        if raw_output:
            lines = b''.join(parts).decode('utf-8', errors='replace')
            if lines.endswith('\n'):
                lines = lines[:-2] if lines.endswith('\r\n') else lines[:-1]
        else:
            lines = row.get('text') if 'text' in row else summarize_parts(parts)
        priority = level.search(lines.split('\n', 1)[0][:300])
        row.update(timestamp=stamp, time=datetime.datetime.fromtimestamp(stamp, tz).isoformat(timespec='milliseconds'),
                   text=lines, level=priority[1] if priority else '')
        if raw_output:
            size += len(json.dumps(row, ensure_ascii=False).encode('utf-8')) + 2
            if size > raw_result_bytes:
                output_limited = True
                break
        rendered.append(row)
    return rendered[::-1]

def excerpt(line, width):
    line = line.decode('utf-8', errors='replace').rstrip('\r\n')
    if len(line) <= width:
        return line
    hit = re.search('|'.join(map(re.escape, terms)), line, re.IGNORECASE) if terms else None
    begin = max(0, hit.start() - width // 4) if hit and hit.end() > width else 0
    return ('…' if begin else '') + line[begin:begin+width] + '…'

def scan(stream, day, name, root='', include_undated=False):
    global undated
    raw_time, number, parts = None, 0, []
    hits = 0
    record_bytes = 0
    in_window = True
    for index, line in enumerate(stream, 1):
        header = plain_time.match(line)
        if not header and line.lstrip().startswith(b'{'):
            header = json_time.search(line)
        if header:
            if number and in_window and complete(hits):
                save(raw_time or header[1], parts, day, name, number, root, record_bytes)
            raw_time, number, parts = header[1], index, []
            hits = 0
            record_bytes = 0
            in_window = True
            if wall_window and not raw_time.isdigit():
                tail = raw_time[19:]
                if not tail or tail[:1] in (b'.', b',') and tail[1:].isdigit():
                    bounds = wall_window if raw_time[10:11] == b'T' else space_window
                    in_window = bounds[0] <= raw_time[:19] <= bounds[1]
        if not in_window:
            continue
        line_hit = line_matches(line, hits) if not complete(hits) else 0
        if raw_time is None and not include_undated:
            undated += int(complete(line_hit))
            continue
        if not number:
            number = index
        if raw_output:
            record_bytes += len(line)
            if record_bytes <= raw_entry_bytes:
                parts.append(line)
        elif header or line_hit or (not terms and len(parts) < 2):
            parts.append(line)
            record_bytes += len(line)
        hits |= line_hit
    if number and in_window and complete(hits):
        save(raw_time, parts, day, name, number, root, record_bytes)

def log_header(line):
    return plain_time.match(line) or (json_time.search(line) if line.lstrip().startswith(b'{') else None)

def seek_near_start(stream, size):
    # Probe complete records in ordinary chronological log files. Compressed
    # files use sequential reads so reaching the limit can stop decompression.
    low, high = 0, size
    while high - low > 256 * 1024:
        middle = (low + high) // 2
        stream.seek(middle)
        stream.readline(raw_entry_bytes + 1)
        probe_end = stream.tell() + 64 * 1024
        while stream.tell() < probe_end:
            offset = stream.tell()
            line = stream.readline(raw_entry_bytes + 1)
            if not line:
                break
            header = log_header(line)
            if not header:
                continue
            try:
                stamp = entry_timestamp(header[1])
            except (ValueError, OverflowError, OSError):
                continue
            if stamp < start:
                low = offset
            else:
                high = middle
            break
        else:
            break
        if not line:
            break
    stream.seek(low)

def file_records(stream):
    stamp, parts, size, hits = None, [], 0, 0
    for line in stream:
        header = log_header(line)
        if header:
            if stamp is not None and start <= stamp <= end:
                yield stamp, parts, complete(hits), size
            try:
                stamp = entry_timestamp(header[1])
            except (ValueError, OverflowError, OSError):
                stamp = None
            parts, size, hits = [], 0, 0
            if stamp is not None and int(stamp) > int(end):
                return
        if stamp is not None and stamp >= start:
            size += len(line)
            if size <= raw_entry_bytes:
                parts.append(line)
                if not complete(hits):
                    hits |= line_matches(line, hits)
    if stamp is not None and start <= stamp <= end:
        yield stamp, parts, complete(hits), size

def reverse_lines(stream):
    stream.seek(0, os.SEEK_END)
    position = stream.tell()
    remainder = b''
    at_end = True
    while position:
        amount = min(position, 256 * 1024)
        position -= amount
        stream.seek(position)
        chunks = (stream.read(amount) + remainder).split(b'\n')
        remainder = chunks[0][:raw_entry_bytes + 1]
        for line in reversed(chunks[1:]):
            if at_end and not line:
                at_end = False
                continue
            at_end = False
            yield line + b'\n'
    if remainder:
        yield remainder + b'\n'

def reverse_records(stream):
    parts, size, hits = [], 0, 0
    for line in reverse_lines(stream):
        size += len(line)
        if size <= raw_entry_bytes:
            parts.append(line)
        hits |= line_matches(line, hits)
        header = log_header(line)
        if header:
            try:
                stamp = entry_timestamp(header[1])
                if int(stamp) < int(start):
                    return
                if start <= stamp <= end:
                    yield stamp, list(reversed(parts)), complete(hits), size
            except (ValueError, OverflowError, OSError):
                pass
            parts, size, hits = [], 0, 0

def ordered_seconds(records, reverse):
    """Order matching records within a second, keeping only its newest N."""
    global matched, output_limited
    second, sequence, total, pending = None, 0, 0, []
    for record in records:
        stamp, hit, size = record[0], record[-2], record[-1]
        current = int(stamp)
        if second is not None and current != second:
            for _, _, saved, _ in sorted(pending, reverse=reverse):
                yield saved
            pending, total = [], 0
        second = current
        if not hit:
            continue
        sequence += 1
        weight = max(size, sum(map(len, record[-3]))) + 256
        if weight > raw_result_bytes:
            matched += 1
            output_limited = True
            continue
        heapq.heappush(pending, (stamp, -sequence if reverse else sequence, record, weight))
        total += weight
        while len(pending) > limit or total > raw_result_bytes:
            _, _, _, removed = heapq.heappop(pending)
            total -= removed
            matched += 1
            if len(pending) < limit:
                output_limited = True
    for _, _, saved, _ in sorted(pending, reverse=reverse):
        yield saved

def reverse_archive_records(stream):
    global matched, output_limited
    recent, sizes, total = deque(), deque(), 0
    records = file_records(stream)
    if before or after:
        records = ((stamp, lines, hit, size) for stamp, _, _, lines, hit, size in
                   records_with_context(records, '', ''))
    if streaming:
        records = ordered_seconds(records, False)
    for record in records:
        if record[2]:
            size = max(record[3], sum(map(len, record[1]))) + 256
            while recent and (len(recent) >= limit or total + size > raw_result_bytes):
                if len(recent) < limit:
                    output_limited = True
                matched += 1
                total -= sizes.popleft()
                recent.popleft()
            if size > raw_result_bytes:
                matched += 1
                output_limited = True
                continue
            recent.append(record)
            sizes.append(size)
            total += size
    yield from reversed(recent)

def records_with_context(records, origin, location, *, before=before, after=after):
    previous = deque(maxlen=before)
    buffer = deque()
    offset = printed_until = 0
    def context_line(line):
        return line if len(line) <= 8192 else line[:8192] + b' ...\n'

    while True:
        record = buffer.popleft() if buffer else next(records, None)
        if record is None:
            break
        stamp, lines, hit, size = record
        if hit and size <= raw_entry_bytes and after:
            following = []
            for pending in buffer:
                following.extend(pending[1][:after - len(following)])
                if len(following) == after:
                    break
            while len(following) < after:
                pending = next(records, None)
                if pending is None:
                    break
                buffer.append(pending)
                if not pending[1]:
                    break
                following.extend(pending[1][:after - len(following)])
        else:
            following = []
        surrounding = lines
        if hit and size <= raw_entry_bytes:
            surrounding = [*previous, *lines, *(context_line(line) for line in following)]
            first_line = offset - len(previous)
            last_line = first_line + len(surrounding)
            surrounding = surrounding[max(0, printed_until - first_line):]
            printed_until = max(last_line, printed_until)
        yield stamp, origin, location, surrounding, hit, size
        if before:
            previous.extend(context_line(line) for line in lines[-before:])
        offset += len(lines)

def reverse_file_rows(stream, origin, root):
    records = reverse_records(stream)
    if not (before or after):
        for stamp, lines, hit, size in records:
            yield stamp, origin, root, lines, hit, size
        return
    # In a backward scan, newer lines precede the hit. Swap the window
    # and restore chronological order inside each displayed block.
    backwards = ((stamp, lines[::-1], hit, size) for stamp, lines, hit, size in records)
    for stamp, _, _, lines, hit, size in records_with_context(
            backwards, origin, root, before=after, after=before):
        yield stamp, origin, root, lines[::-1], hit, size

def early_file(fd, root, folder, name):
    global scanned, scope_bytes
    try:
        with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb', buffering=256 * 1024) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return
            scanned += 1
            scope_bytes += info.st_size
            origin = os.path.join(folder, name)
            if streaming:
                if name.endswith('.gz'):
                    with gzip.GzipFile(fileobj=stream) as archive:
                        records = reverse_archive_records(archive)
                        for stamp, lines, hit, size in records:
                            yield stamp, origin, root, lines, hit, size
                else:
                    yield from ordered_seconds(reverse_file_rows(stream, origin, root), True)
                return
            if name.endswith('.gz'):
                with gzip.GzipFile(fileobj=stream) as archive:
                    yield from records_with_context(file_records(archive), origin, root)
            else:
                seek_near_start(stream, info.st_size)
                yield from records_with_context(file_records(stream), origin, root)
    except (OSError, EOFError) as exc:
        errors.append(f'{root}/{folder}/{name}: {exc}')

def early_dates(layouts):
    global days
    for day in sorted(request['days'], reverse=streaming):
        with contextlib.ExitStack() as sources:
            streams = []
            for app, root, dated, _ in layouts:
                for folder in sorted(dated.get(day, [])):
                    try:
                        fd = os.open(folder, directory, dir_fd=app)
                        sources.callback(os.close, fd)
                        with os.scandir(fd) as files:
                            names = sorted(entry.name for entry in files if entry.is_file(follow_symlinks=False))
                        for name in names:
                            stream = early_file(fd, root, folder, name)
                            sources.callback(stream.close)
                            streams.append(stream)
                    except OSError as exc:
                        errors.append(f'{root}/{folder}: {exc}')
            if streams:
                days += 1
                yield from heapq.merge(*streams, key=lambda row: row[0], reverse=streaming)

def early_container(container):
    global output_limited
    cmd = docker + ['logs', '--timestamps', '--since', str(start), '--until', str(end), container]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        consumed = 0
        while True:
            line = proc.stdout.readline(raw_entry_bytes + 1)
            if not line:
                break
            consumed += len(line)
            if consumed > 24 * 1024 * 1024 or len(line) > raw_entry_bytes:
                output_limited = True
                errors.append('Docker 日志达到读取上限，已返回部分结果')
                return
            raw, _, message = line.partition(b' ')
            if timestamp.fullmatch(raw) and raw.endswith(b'Z'):
                stamp = entry_timestamp(raw)
                if start <= stamp <= end:
                    yield stamp, [message], complete(line_matches(message, 0)), len(message)
        if proc.wait(timeout=3):
            errors.append('无法读取容器输出，请检查 Docker 日志驱动或容器状态')
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()

def scan_first():
    global matched, oversized, result_bytes, output_limited, container_output, export_bytes
    layouts = [(app, root, *file_layout(app)) for app, root in first_roots]
    with contextlib.ExitStack() as stack:
        streams = [early_dates(layouts)]
        first_day = wall_start.date() - datetime.timedelta(days=1)
        last_day = wall_end.date() + datetime.timedelta(days=1)
        for app, root, _, flat in layouts:
            for name in sorted(flat):
                day = name_date(name)
                if not day or first_day <= day <= last_day:
                    streams.append(early_file(app, root, '', name))
        container_output = bool(first_containers)
        for container in first_containers:
            records = early_container(container)
            stack.callback(records.close)
            if streaming:
                def recent_container(records):
                    global matched, output_limited
                    recent, sizes, total = deque(), deque(), 0
                    records = ordered_seconds(records, False)
                    for stamp, lines, hit, size in records:
                        if hit:
                            weight = size + 256
                            while recent and (len(recent) >= limit or total + weight > raw_result_bytes):
                                matched += 1
                                total -= sizes.popleft()
                                recent.popleft()
                            if weight > raw_result_bytes:
                                matched += 1
                                output_limited = True
                                continue
                            recent.append((stamp, request['service'], 'Docker 标准输出 / 标准错误', lines, hit, size))
                            sizes.append(weight)
                            total += weight
                    yield from reversed(recent)
                streams.append(recent_container(records))
            else:
                streams.append(records_with_context(records, request['service'], 'Docker 标准输出 / 标准错误'))
        for stream in streams:
            stack.callback(stream.close)
        for stamp, origin, location, lines, hit, size in heapq.merge(*streams, key=lambda row: row[0], reverse=streaming):
            if not hit:
                continue
            if streaming and len(first_entries) >= limit:
                matched += 1
                continue
            if size > raw_entry_bytes:
                if streaming:
                    matched += 1
                oversized += 1
                continue
            text = b''.join(lines).decode('utf-8', errors='replace')
            # Target hosts may run Python 3.7/3.8, which has no str.removesuffix.
            if text.endswith('\n'):
                text = text[:-1]
            if text.endswith('\r'):
                text = text[:-1]
            if file_export:
                # Already merged chronologically. Downloads need only the raw
                # text, never per-row timestamps, paths or terminal styling.
                row = {'text': text}
                encoded = json.dumps(row, ensure_ascii=False)
                size = len(encoded.encode('utf-8')) + 2
                if result_bytes + size > (32 * 1024 * 1024 if export_stream else raw_result_bytes):
                    output_limited = True
                    break
                if export_stream:
                    export_batch.append(encoded)
                    export_bytes += size
                    if export_bytes >= 64 * 1024 or len(export_batch) >= 512:
                        flush_export()
                else:
                    first_entries.append(row)
                matched += 1
                result_bytes += size
                continue
            row = dict(file=origin, line=0, directory=location, timestamp=stamp, text=text)
            size = len(json.dumps(row, ensure_ascii=False).encode('utf-8')) + 2
            if context_tail:
                if size > raw_result_bytes:
                    oversized += 1
                    continue
                while first_entries and (len(first_entries) >= limit or result_bytes + size > raw_result_bytes):
                    if len(first_entries) < limit:
                        output_limited = True
                    result_bytes -= context_sizes.popleft()
                    first_entries.popleft()
                context_sizes.append(size)
            elif not streaming and result_bytes + size > raw_result_bytes:
                output_limited = True
                break
            matched += 1
            if streaming:
                if len(first_entries) < limit and result_bytes + size <= raw_result_bytes:
                    first_entries.append(row)
                    result_bytes += size
                    print(json.dumps({'entries': [row], 'entry_order': 'desc'}, ensure_ascii=False), flush=True)
                elif result_bytes + size > raw_result_bytes:
                    output_limited = True
            else:
                first_entries.append(row)
                result_bytes += size
                if not context_tail and matched >= limit:
                    break

def mounts_for_service():
    service = request['service']
    container, compose_name = '', ''
    if request.get('source') == 'docker':
        rows = docker_read('ps', '-a', '--no-trunc', '--format', request['container_format']).splitlines()
        for line in rows:
            ref, name, state, swarm, compose = (line.split('\t') + [''] * 4)[:5]
            if name == service and not swarm and re.fullmatch(r'[0-9a-f]{64}', ref):
                container, compose_name = ref, compose
                break
        ids = [container] if container else []
    else:
        ids = docker_read('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + service).split()
    if not ids:
        raise RuntimeError('当前节点没有该 Docker 容器，请刷新列表' if request.get('source') == 'docker'
                           else '当前节点没有该服务的运行容器，请刷新服务')
    if request.get('stdout_only'):
        return {}, set(ids)
    mounts = {}
    for offset in range(0, len(ids), 100):
        for line in docker_read(
            'inspect', '--type', 'container', '--format',
            '{{json .Mounts}}{{"\t"}}{{json (index .Config.Labels "com.docker.stack.namespace")}}',
            *ids[offset:offset+100],
        ).splitlines():
            raw, stack = map(json.loads, line.split('\t', 1))
            prefix = (stack + '_') if stack else ''
            app = service[len(prefix):] if prefix and service.startswith(prefix) else service
            aliases = ([compose_name] if compose_name else []) if container else [
                service[index + 1:] for index, char in enumerate(service) if char == '_']
            names = list(dict.fromkeys([app, *request['dirs'], service, *aliases]))
            for mount in raw or ():
                if mount.get('Type') not in ('bind', 'volume'):
                    continue
                source = os.path.normpath(mount.get('Source') or '')
                if (not source.startswith('/') or source in ('/', '/etc', '/var', '/var/log', '/var/lib', '/run')
                        or re.match(r'^/(?:dev|proc|sys|etc|run)(?:/|$)', source)):
                    continue
                tag = (mount.get('Destination') or '') + '/' + (mount.get('Name') or '')
                looks_like_logs = bool(re.search(r'(?:^|[/_.-])logs?(?:$|[/_.-])', tag, re.I))
                mounts[source] = (names, looks_like_logs or mounts.get(source, ([], False))[1])
    return mounts, set(ids)

def name_date(name, exact=False):
    found = date_token.fullmatch(name) if exact else date_token.search(name)
    if found:
        try:
            return datetime.date(*map(int, found.groups()))
        except ValueError:
            pass
    return None

def has_dated_dirs(fd):
    with os.scandir(fd) as entries:
        return any((entry.is_dir(follow_symlinks=False) and name_date(entry.name, exact=True))
                   or (entry.is_file(follow_symlinks=False) and flat_log.search(entry.name))
                   for entry in entries)

def find_dated_log_children(base):
    matches = []
    with os.scandir(base) as entries:
        for entry in entries:
            if (not service_dir.fullmatch(entry.name) or name_date(entry.name, exact=True)
                    or not entry.is_dir(follow_symlinks=False)):
                continue
            try:
                child = os.open(entry.name, directory, dir_fd=base)
            except FileNotFoundError:
                continue
            try:
                if has_dated_dirs(child):
                    matches.append(entry.name)
                    if len(matches) == 2:
                        break
            finally:
                os.close(child)
    return matches

def mount_is_shared(root, service_containers):
    args = ['ps', '-a', '-q'] if request.get('source') == 'docker' else ['ps', '-q']
    others = sorted(set(docker_read(*args).split()) - service_containers)
    for offset in range(0, len(others), 100):
        sources = docker_read('inspect', '--type', 'container', '--format',
                              '{{range .Mounts}}{{println .Source}}{{end}}', *others[offset:offset+100])
        if any(os.path.normpath(path) == root for path in sources.splitlines()):
            return True
    return False

def file_volume_root():
    root = request['file_root']
    try:
        mountpoint = docker_read('volume', 'inspect', '--format', '{{.Mountpoint}}', 'qc_logs')
    except (OSError, subprocess.SubprocessError):
        mountpoint = ''
    root = os.path.normpath(mountpoint or root)
    if not root.startswith('/') or root == '/' or re.match(r'^/(?:etc|proc|sys|dev|run)(?:/|$)', root):
        raise ValueError('Docker 返回的 qc_logs 路径无效')
    return root

def file_layout(fd):
    dated, flat = {}, []
    with os.scandir(fd) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                day = name_date(entry.name, exact=True)
                if day:
                    dated.setdefault(day.isoformat(), []).append(entry.name)
            elif entry.is_file(follow_symlinks=False) and flat_log.search(entry.name):
                flat.append(entry.name)
    return dated, flat

def sample_dates(fd, name):
    filename_day = name_date(name)
    samples = []
    try:
        with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return []
            if name.endswith('.gz'):
                with gzip.GzipFile(fileobj=stream) as archive:
                    samples.append(archive.read(16384))
            else:
                samples.append(stream.read(16384))
                if info.st_size > 16384:
                    stream.seek(max(16384, info.st_size - 16384))
                    samples.append(stream.read(16384))
        found = {filename_day} if filename_day else set()
        for sample in samples:
            for line in sample.splitlines():
                match = plain_time.match(line) or (json_time.search(line) if line.lstrip().startswith(b'{') else None)
                if match:
                    try:
                        found.add(datetime.datetime.fromtimestamp(entry_timestamp(match[1]), tz).date())
                    except (ValueError, OverflowError, OSError):
                        continue
        if found:
            first, last = min(found), max(found)
            return ([first + datetime.timedelta(days=i) for i in range((last - first).days + 1)]
                    if (last - first).days < 366 else sorted(found))
        return [datetime.datetime.fromtimestamp(info.st_mtime, tz).date()]
    except (OSError, EOFError, ValueError, OverflowError):
        return [filename_day] if filename_day else []

def dates_in(fd):
    dated, flat = file_layout(fd)
    dates = set(dated)
    for name in sorted(flat, reverse=True)[:64]:
        dates.update(day.isoformat() for day in sample_dates(fd, name))
    return sorted(dates)

def open_log_directory(path):
    """Open each component without following symlinks."""
    if not isinstance(path, str) or not path.startswith('/') or os.path.normpath(path) != path or path == '/':
        raise ValueError('无效的日志挂载路径')
    fd = os.open('/', directory)
    try:
        for part in path.split('/')[1:]:
            child = os.open(part, directory, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise

def discover_log_roots(selected=None, labels=None):
    # Mounts must be explicitly identified as logs. Never accept a path from a request.
    candidates = []
    try:
        qc_root = file_volume_root()
        candidates.append((qc_root, '', None, True))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        ids = docker_read('ps', '-aq', '--no-trunc').split()
        ids = [item for item in ids if re.fullmatch(r'[a-f0-9]{64}', item)][:1000]
        template = ('{{json .Mounts}}\t{{json .Name}}\t{{json .State.Running}}\t'
                    '{{json (index .Config.Labels "com.docker.swarm.service.name")}}\t'
                    '{{json (index .Config.Labels "com.docker.compose.service")}}\t'
                    '{{json (index .Config.Labels "com.docker.stack.namespace")}}')
        for offset in range(0, len(ids), 100):
            raw = docker_read('inspect', '--type', 'container', '--format', template, *ids[offset:offset+100])
            for line in raw.splitlines():
                try:
                    mounts, name, running, swarm, compose, stack = map(json.loads, line.split('\t'))
                except (ValueError, TypeError):
                    continue
                alias = compose or swarm or str(name or '').lstrip('/')
                if stack and alias.startswith(stack + '_'):
                    alias = alias[len(stack)+1:]
                if not service_dir.fullmatch(alias):
                    continue
                for mount in mounts or ():
                    if mount.get('Type') not in ('bind', 'volume'):
                        continue
                    source = os.path.normpath(mount.get('Source') or '')
                    tag = '/'.join(str(mount.get(key) or '') for key in ('Destination', 'Name', 'Source'))
                    if (not re.search(r'(?:^|[/_.-])logs?(?:$|[/_.-])', tag, re.I)
                            or not source.startswith('/') or source in ('/', '/var', '/var/lib', '/var/log', '/home', '/usr', '/opt')
                            or re.match(r'^/(?:etc|proc|sys|dev|run|root|usr|boot)(?:/|$)', source)):
                        continue
                    candidates.append((source, alias, bool(running), False))
    except (OSError, subprocess.SubprocessError):
        errors.append('Docker 挂载发现失败，已尝试 qc_logs')

    # Inspect a shared volume only once, even when hundreds of tasks mount it.
    by_root = {}
    for root, alias, running, shared in candidates:
        by_root.setdefault(root, []).append((alias, running, shared))
    found = {}
    # Resolve known application directory names only against containers
    # mounting this volume. Never guess from a partial service name.
    directory_aliases = {'cloud-dns': 'dns-boss'}
    gc_file = re.compile(r'(?:^|[._-])gc(?:[._-]|$)', re.I)
    for root, entries in sorted(by_root.items()):
        choices = sorted((row for row in entries if row[0]), key=lambda row: (row[1] is not True, row[0]))
        alias = choices[0][0] if choices else ''
        aliases = {candidate for candidate, _, _ in choices}
        # Some Swarm tasks expose the service label without a stack label.
        def mounted(service):
            return service in aliases or any(candidate.endswith('_' + service) for candidate in aliases)
        try:
            base = open_log_directory(root)
        except (OSError, ValueError):
            continue
        try:
            dated, flat = file_layout(base)
            with os.scandir(base) as directory_entries:
                children = sorted(entry.name for entry in directory_entries if service_dir.fullmatch(entry.name)
                                  and not name_date(entry.name, exact=True)
                                  and entry.is_dir(follow_symlinks=False))[:500]
            paths = ([(root, alias)] if dated or flat else []) + [
                (os.path.join(root, name), name) for name in children]
            for path, name in paths:
                if not name or not service_dir.fullmatch(name):
                    continue
                directory_name = name
                if path != root:
                    mapped = directory_aliases.get(name)
                    if mapped and not mounted(name) and mounted(mapped):
                        name = mapped
                elif len(aliases) > 1:
                    # A shared root cannot be attributed to the first container
                    # alphabetically. Only use a unique owner encoded in all files.
                    owners = {candidate for candidate in aliases if flat and not dated and
                              all(filename.startswith((candidate + '.', candidate + '_', candidate + '-'))
                                  for filename in flat)}
                    name = next(iter(owners)) if len(owners) == 1 else 'shared-logs'
                    directory_name = name
                # An explicit query only needs this service. Retain collision keys for
                # distinct mounts that have the same service directory name.
                if (selected and name != selected and selected != name[:125] + '-gc'
                        and not selected.startswith(name[:110] + '-')):
                    continue
                matched = [state for candidate, state, _ in entries if candidate == name or candidate.endswith('_' + name)]
                state = (True if True in matched else False if False in matched else None)
                try:
                    fd = open_log_directory(path)
                except (OSError, ValueError):
                    continue
                try:
                    child_days, child_files = (dated, flat) if path == root else file_layout(fd)
                    if not child_days and not child_files:
                        continue
                    gc_only = not child_days and all(gc_file.search(filename) for filename in child_files)
                    info = os.fstat(fd)
                    identity = (info.st_dev, info.st_ino)
                    if identity in found and (found[identity][2] is True or
                                              state is None or state == found[identity][2]):
                        continue
                    found[identity] = [name, path, state, gc_only, directory_name, path == root]
                finally:
                    os.close(fd)
        finally:
            os.close(base)
    result = {}
    # Give the application directory the plain service key. A root-level
    # gc.log should never shadow the service when a catalog is refreshed.
    for name, path, running, gc_only, dirname, is_root in sorted(
            found.values(), key=lambda row: (row[3], row[0], row[5], row[2] is not True, row[1])):
        key = name[:125] + '-gc' if gc_only else name
        label = name + (' · GC 日志' if gc_only else ' · 业务日志' if running is not None else '')
        if dirname != name:
            label += '（' + dirname + '）'
        if key in result:
            key = name[:110] + '-' + hashlib.sha256(path.encode()).hexdigest()[:12]
            label += ' · ' + path
        result[key] = (path, running)
        if labels is not None:
            labels[key] = label
    return result

def file_search():
    roots = discover_log_roots(None if operation == 'catalog' else request['service'], catalog_labels)
    if operation == 'catalog':
        if roots:
            log_dirs.append(os.path.dirname(next(iter(roots.values()))[0]))
        for name, (path, running) in roots.items():
            try:
                fd = open_log_directory(path)
            except (OSError, ValueError):
                continue
            try:
                available = dates_in(fd)
                if available:
                    catalog[name] = available
                    catalog_roots[name] = path
                    if running is True:
                        catalog_running.append(name)
                    elif running is False:
                        catalog_historical.append(name)
            finally:
                os.close(fd)
        return
    service = request['service']
    if not service_dir.fullmatch(service):
        raise ValueError('无效的服务目录名')
    if service not in roots:
        return
    path = roots[service][0]
    fd = open_log_directory(path)
    try:
        log_dirs.append(path)
        scan_directory(fd, path)
    finally:
        os.close(fd)

def watch_file(stream, info, day, name, root):
    global watch_bytes, watch_more, tail_bytes
    key = f'{info.st_dev}:{info.st_ino}'
    if key in next_positions:
        return
    if tail_start:
        next_positions[key] = info.st_size
        size = min(info.st_size, 64 * 1024, 256 * 1024 - tail_bytes)
        if not size:
            return
        offset = info.st_size - size
        stream.seek(offset)
        data = stream.read(size)
        tail_bytes += len(data)
        first = data.find(b'\n') + 1 if offset else 0
        last = data.rfind(b'\n') + 1
        if last:
            next_positions[key] = offset + last
        elif not offset:
            next_positions[key] = 0
        if last > first:
            recent = data[first:last].splitlines(keepends=True)[-limit:]
            scan(io.BytesIO(b''.join(recent)), day, name, root, include_undated=True)
        return
    old = positions.get(key, 0) if positions is not None else info.st_size
    offset = old if old <= info.st_size else 0
    next_positions[key] = offset
    if offset == info.st_size:
        return
    stream.seek(offset)

    def new_lines():
        global watch_bytes, watch_more
        local_bytes = 0
        while stream.tell() < info.st_size:
            if local_bytes >= 2 * 1024 * 1024 or watch_bytes >= 12 * 1024 * 1024:
                watch_more = True
                break
            line = stream.readline(256 * 1024 + 1)
            if not line.endswith(b'\n'):
                if len(line) <= 256 * 1024:
                    break
                while line and not line.endswith(b'\n'):
                    watch_bytes += len(line)
                    local_bytes += len(line)
                    if local_bytes >= 2 * 1024 * 1024 or watch_bytes >= 12 * 1024 * 1024:
                        break
                    line = stream.readline(256 * 1024 + 1)
                if not line:
                    break
                errors.append(f'{day}/{name}: 已略过超过 256 KiB 的单行日志')
                next_positions[key] = stream.tell()
                break
            local_bytes += len(line)
            watch_bytes += len(line)
            next_positions[key] = stream.tell()
            yield line

    scan(new_lines(), day, name, root, include_undated=terminal_watch)

def scan_directory(app, root):
    global days
    if first_matches:
        fd = os.dup(app)
        first_stack.callback(os.close, fd)
        first_roots.append((fd, root))
        return
    dated, flat = file_layout(app)
    requested_days = set(request['days'])
    covered = set()

    def scan_file(fd, name, folder=''):
        global scanned, scope_bytes
        if watch and name.endswith('.gz'):
            return
        try:
            with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb', buffering=256 * 1024) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return
                scanned += 1
                scope_bytes += info.st_size
                if watch:
                    watch_file(stream, info, folder, name, root)
                elif name.endswith('.gz'):
                    with io.BufferedReader(gzip.GzipFile(fileobj=stream), buffer_size=256 * 1024) as archive:
                        scan(archive, folder, name, root)
                else:
                    scan(stream, folder, name, root)
        except (OSError, EOFError) as exc:
            location = '/'.join(part for part in (root, folder, name) if part)
            errors.append(f'{location}: {exc}')

    for day in request['days']:
        for folder in sorted(dated.get(day, [])):
            try:
                fd = os.open(folder, directory, dir_fd=app)
            except FileNotFoundError:
                continue
            except OSError as exc:
                errors.append(f'{root}/{folder}: {exc.strerror}')
                continue
            covered.add(day)
            try:
                with os.scandir(fd) as entries:
                    names = sorted((entry.name for entry in entries
                                    if entry.is_file(follow_symlinks=False)), reverse=True)
                for name in names:
                    scan_file(fd, name, folder)
            finally:
                os.close(fd)
    for name in sorted(flat, reverse=True):
        named = name_date(name)
        if named and named.isoformat() not in requested_days:
            # An archive named for this day can contain records across midnight.
            if not (wall_start.date() - datetime.timedelta(days=1)
                    <= named <= wall_end.date() + datetime.timedelta(days=1)):
                continue
        if named and named.isoformat() in requested_days:
            covered.add(named.isoformat())
        scan_file(app, name)
    days += len(covered)

def search():
    seen = set()
    mounts, service_containers = mounts_for_service()
    for root, (names, looks_like_logs) in mounts.items():
        try:
            base = os.open(root, directory)
        except FileNotFoundError:
            continue
        except OSError as exc:
            if looks_like_logs:
                errors.append(f'{root}: {exc.strerror}')
            continue
        with contextlib.ExitStack() as stack:
            stack.callback(os.close, base)
            for name in names:
                if not service_dir.fullmatch(name):
                    continue
                try:
                    fd = os.open(name, directory, dir_fd=base)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    if looks_like_logs:
                        errors.append(f'{root}/{name}: {exc.strerror}')
                    continue
                stack.callback(os.close, fd)
                location = os.path.join(root, name)
                if looks_like_logs or has_dated_dirs(fd):
                    break
            else:
                if not looks_like_logs:
                    continue
                dated, flat = file_layout(base)
                children = [] if dated else find_dated_log_children(base)
                if children:
                    if len(children) > 1:
                        errors.append(f'{root}: 有多个按日期归档的子目录，无法关联到当前服务')
                        continue
                    if mount_is_shared(root, service_containers):
                        errors.append(f'{root}: 挂载由多个容器共享，无法自动关联日志子目录')
                        continue
                    fd = os.open(children[0], directory, dir_fd=base)
                    stack.callback(os.close, fd)
                    location = os.path.join(root, children[0])
                elif dated or flat:
                    if request.get('source') == 'docker' and mount_is_shared(root, service_containers):
                        errors.append(f'{root}: 共享挂载目录无法关联到当前容器')
                        continue
                    fd, location = base, root
                else:
                    continue
            info = os.fstat(fd)
            identity = (info.st_dev, info.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            log_dirs.append(location)
            scan_directory(fd, location)
    if not log_dirs and (request.get('stdout_only') or request.get('source') == 'docker' or terminal_watch or first_matches):
        for container in sorted(service_containers):
            if first_matches:
                first_containers.append(container)
            else:
                container_logs(container)

def container_logs(container):
    global container_output, output_limited
    container_output = True
    cursor = 'docker:' + container
    end_ns = int(end * 1_000_000_000)
    previous = (positions or {}).get(cursor)
    if terminal_watch and previous is None:
        previous = min((int(value) for key, value in (positions or {}).items() if key.startswith('docker:')), default=None)
    if watch and previous is None and not tail_start:
        next_positions[cursor] = str(end_ns)
        return
    since_ns = int(previous) if watch and previous is not None else int(start * 1_000_000_000)
    if since_ns >= end_ns:
        if watch:
            next_positions[cursor] = str(since_ns)
        return

    def epoch(value):
        return f'{value // 1_000_000_000}.{value % 1_000_000_000:09d}'

    args = ['logs', '--timestamps', '--since', epoch(since_ns), '--until', epoch(end_ns), '--tail',
            str(limit) if tail_start or (request.get('stdout_only') and limit and not watch and not terms) else '20000', container]
    last, consumed = since_ns, 0
    origin = 'Docker 标准输出 / 标准错误'
    proc = subprocess.Popen(docker + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for number in range(1, 20001):
            line = proc.stdout.readline(raw_entry_bytes + 1)
            if not line:
                break
            consumed += len(line)
            if consumed > 24 * 1024 * 1024 or len(line) > raw_entry_bytes:
                errors.append('Docker 日志达到读取上限，已返回部分结果')
                output_limited = True
                break
            raw_time, _, message = line.partition(b' ')
            if not timestamp.fullmatch(raw_time) or not raw_time.endswith(b'Z'):
                continue
            second = local_second_utc(raw_time[:19])
            fraction = raw_time[20:-1] if raw_time[19:20] == b'.' else b''
            stamp_ns = second * 1_000_000_000 + int(fraction.ljust(9, b'0'))
            if watch and stamp_ns <= since_ns:
                continue
            last = max(last, stamp_ns)
            if complete(line_matches(message, 0)):
                save(raw_time, [message], raw_time[:10].decode(), request['service'], number, origin, len(message))
        else:
            errors.append('Docker 日志最多读取最近 20000 行，已返回部分结果')
            output_limited = True
        if not output_limited:
            if proc.wait(timeout=3):
                errors.append('无法读取容器输出，请检查 Docker 日志驱动或容器状态')
            elif terminal_watch:
                last = end_ns
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        if watch:
            next_positions[cursor] = str(last)

@lru_cache(maxsize=8192)
def local_second_utc(value):
    return int(datetime.datetime.fromisoformat(value.decode('ascii')).replace(tzinfo=datetime.timezone.utc).timestamp())

scan_started = time.monotonic()
signal.signal(signal.SIGALRM, alarm)
# Leave time for the last batch and summary before the SSH deadline.
download_timeout = request.get('download_timeout', 300)
scan_timeout = download_timeout - min(5, download_timeout // 10) if file_export else 42
signal.alarm(15 if watch or operation == 'catalog' else scan_timeout)
try:
    if operation in ('catalog', 'file'):
        file_search()
    else:
        search()
    if first_matches:
        scan_first()
except ScanTimeout:
    timed_out = True
except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
    errors.append(str(exc))
finally:
    signal.alarm(0)
    first_stack.close()
if export_stream:
    flush_export()
scan_ms = round((time.monotonic() - scan_started) * 1000)
print(json.dumps({'entries': (list(reversed(first_entries)) if streaming else list(first_entries))
                  if first_matches else render_entries(), **({'entry_order': 'asc'} if streaming else {}),
                  'scan_ms': scan_ms,
                  'dir': log_dirs[0] if log_dirs else '', 'directories': log_dirs,
                  'files': scanned, 'days': days, 'undated': undated,
                  'scope_files': scanned, 'scope_bytes': scope_bytes,
                  'matched': matched, 'matched_partial': bool(timed_out or output_limited or errors or oversized),
                  'timed_out': timed_out, 'errors': errors[:8],
                  'oversized': oversized, 'output_limited': output_limited,
                  'catalog': catalog, 'roots': catalog_roots, 'labels': catalog_labels, 'running': catalog_running,
                  'historical': catalog_historical, 'host': socket.gethostname(), 'container_output': container_output,
                  'positions': next_positions, 'watch_more': watch_more},
                 ensure_ascii=False), flush=True)
'''


def topology_command(service):
    return shlex.join(['python3', '-c', _TOPOLOGY, service])


SCAN_COMMAND = shlex.join(['python3', '-X', 'utf8', '-c', _SCAN])


def normalize_filters(filters):
    if isinstance(filters, str):
        filters = {'keywords': [line.strip() for line in filters.splitlines() if line.strip()], 'mode': 'all'}
    if not isinstance(filters, dict) or filters.get('mode', 'all') not in ('all', 'any'):
        raise ValueError('请选择全部匹配或任意匹配')
    terms = filters.get('keywords', [])
    if not isinstance(terms, list) or len(terms) > 8 or any(
        not isinstance(term, str) or len(term) > 250 or any(c in term for c in '\x00\r\n') for term in terms
    ):
        raise ValueError('最多 8 个单行关键词，每个不超过 250 字')
    return {'keywords': list(dict.fromkeys(term for term in terms if term.strip())),
            'mode': filters.get('mode', 'all')}


def local_log_targets(raw):
    swarm, containers = set(), set()
    for line in raw.splitlines():
        _, name, state, label, _ = (line.split('\t') + [''] * 4)[:5]
        if label:
            if state == 'running' and SERVICE_NAME.fullmatch(label):
                swarm.add(label)
        elif SERVICE_NAME.fullmatch(name):
            containers.add(name)
    return sorted(swarm), sorted(containers)


def running_log_names(raw, *, historical=False):
    """Container names and labels grouped by observed Docker state."""
    names = set()
    for line in raw.splitlines():
        _, name, state, swarm, compose = (line.split('\t') + [''] * 5)[:5]
        if (state != 'running') if historical else (state == 'running'):
            names.update(value for value in (name, swarm, compose) if SERVICE_NAME.fullmatch(value))
    return sorted(names)


def validate_query(service, time_range, keyword, *, source='swarm'):
    if source not in ('swarm', 'docker'):
        raise ValueError('请选择有效的日志来源')
    if not isinstance(service, str) or not SERVICE_NAME.fullmatch(service):
        raise ValueError('请选择有效的 Docker 容器' if source == 'docker' else '请选择有效的 Swarm 服务')
    if isinstance(time_range, dict):
        _local_datetime(time_range.get('start'))
        _local_datetime(time_range.get('end'))
    elif not isinstance(time_range, str) or time_range not in RANGES:
        raise ValueError('查询时间范围无效')
    return normalize_filters(keyword)


def validate_limit(limit):
    if type(limit) is not int or limit not in QUERY_LIMITS:
        raise ValueError('请选择 50、100、200、500 或 1000 条')


def scan_payload(service, stack, keyword, start, end, timezone_name, limit, node_id, *,
                 raw_output=False, operation='search', watch=False, positions=None, source='swarm',
                 terminal_watch=False, tail_start=False, first_matches=False, context=(0, 0),
                 stdout_only=False, context_tail=False, streaming=False, export_stream=False, download_timeout=300):
    prefix = f'{stack}_' if stack else ''
    app = service[len(prefix):] if prefix and service.startswith(prefix) else service
    dirs = list(dict.fromkeys(name for name in (app, service) if SERVICE_NAME.fullmatch(name)))
    dates = [(end.date() - timedelta(days=i)).isoformat()
             for i in range((end.date() - start.date()).days + 1)]
    payload = dict(service=service, dirs=dirs, days=dates, node_id=node_id, start=start.timestamp(),
                   end=end.timestamp(), timezone=timezone_name, offset=end.utcoffset().total_seconds(),
                   limit=limit, raw_output=raw_output, operation=operation, file_root=FILE_LOG_ROOT,
                   watch=watch, positions=positions, source=source, terminal_watch=terminal_watch,
                   tail_start=tail_start, first_matches=first_matches, context=context, stdout_only=stdout_only,
                   context_tail=context_tail, streaming=streaming, export_stream=export_stream,
                   download_timeout=download_timeout, **normalize_filters(keyword))
    if source == 'docker':
        payload['container_format'] = CONTAINER_FORMAT
    return json.dumps(payload) + '\n'


def file_dates(start_value, end_value):
    try:
        start, end = date.fromisoformat(start_value), date.fromisoformat(end_value)
    except (ValueError, TypeError):
        raise ValueError('请选择已有的起止日期') from None
    if start.isoformat() != start_value or end.isoformat() != end_value or start > end or (end - start).days >= 366:
        raise ValueError('请选择有效的起止日期，单次查询最多 366 天')
    return start, end


def _local_datetime(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?', value):
        raise ValueError('请填写有效的开始和结束时间')
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValueError('请填写有效的开始和结束时间') from None


def _validate_window(start, end):
    if start.timestamp() > end.timestamp():
        raise ValueError('开始时间不能晚于结束时间')
    return start, end


def file_window(first, last, zone):
    begin, finish = file_dates(first.split('T')[0] if isinstance(first, str) else first,
                              last.split('T')[0] if isinstance(last, str) else last)
    start = _local_datetime(first) if 'T' in first else datetime.combine(begin, time.min)
    end = (_local_datetime(last).replace(microsecond=999999) if 'T' in last
           else datetime.combine(finish, time.max))
    return _validate_window(start.replace(tzinfo=zone), end.replace(tzinfo=zone))


def recent_file_window(value, now):
    if (not isinstance(value, dict) or set(value) != {'recent'} or type(value['recent']) is not int
            or not 60 <= value['recent'] <= 30 * 86400):
        raise ValueError('最近时间范围必须为 60 秒至 30 天')
    return now - timedelta(seconds=value['recent']), now


def query_window(selected, now, zone, *, watch=False):
    if isinstance(selected, dict):
        if watch:
            raise ValueError('实时监听请选择相对时间范围')
        start = _local_datetime(selected.get('start')).replace(tzinfo=zone)
        end = _local_datetime(selected.get('end')).replace(tzinfo=zone, microsecond=999999)
        if end.timestamp() - start.timestamp() > RANGES['60d'].total_seconds() + 1:
            raise ValueError('自定义查询范围最多 60 天')
        return _validate_window(start, end)
    duration = min(RANGES[selected], RANGES['24h']) if watch else RANGES[selected]
    return (now - duration).astimezone(zone), now.astimezone(zone)


def watch_positions(state, node, *, docker=False):
    if not isinstance(state, dict) or node not in state:
        return None
    positions = state[node]
    if not isinstance(positions, dict) or len(positions) > 12000:
        raise ValueError('监听位置无效，请停止并重新开始')
    for key, offset in positions.items():
        if not isinstance(key, str):
            raise ValueError('监听位置无效，请停止并重新开始')
        # Docker timestamps use decimal strings to keep nanoseconds through browser JSON.
        if docker and re.fullmatch(r'docker:[0-9a-f]{64}', key) and isinstance(offset, str) and re.fullmatch(r'[0-9]{1,19}', offset):
            offset = int(offset)
        elif not re.fullmatch(r'\d{1,24}:\d{1,24}', key):
            raise ValueError('监听位置无效，请停止并重新开始')
        if type(offset) is not int or not 0 <= offset <= 2**63 - 1:
            raise ValueError('监听位置无效，请停止并重新开始')
    return positions


def match_machine(node, machines):
    hostname = str(node['hostname']).lower().rstrip('.')
    addr = str(node['addr']).lower()
    names = ('swarm_host', 'hostname', 'host_name', 'scp_host', 'role')
    ips = ('ip', 'private_ip', 'lan_ip', 'internal_ip', 'intranet_ip', 'swarm_ip',
           'node_addr', 'advertise_addr', 'host')
    matches = []
    for machine in machines:
        if (hostname and any(hostname == str(machine.get(k) or '').lower().rstrip('.') for k in names + ips)
                or addr and any(addr == str(machine.get(k) or '').lower() for k in ips)):
            matches.append(machine)
    return matches[0] if len(matches) == 1 else None
