"""Build the unprivileged, lease-managed Linux node sampler commands."""
import hashlib
import shlex

from ops_collectors import NODE_STATS_COMMON, OVERVIEW_HELPERS

POLL_SECONDS = 5
SAMPLE_SECONDS = 2
LEASE_SECONDS = 60
STALE_SECONDS = 25
MAX_BATCH = 300

_AGENT = r'''
import fcntl
import signal
import stat
import sys
import tempfile
from pathlib import Path

def private_dir(root):
    os.umask(0o077)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError('sampler directory must be private')

def atomic_write(path, value):
    fd, name = tempfile.mkstemp(dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write(value)
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass

def collect(root, version):
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    current_file = root / 'samples.jsonl'
    lease = root / 'lease'
    previous = None
    deadline = time.monotonic()
    while True:
        try:
            expected, until = lease.read_text().split()
            if expected != version or time.monotonic() >= float(until):
                break
        except (OSError, ValueError):
            break
        try:
            current = counters(include_processes=True)
            sampled_at = int(time.time())
            if previous and current['boot'] == previous['boot'] and current['uptime'] > previous['uptime']:
                data = overview_from(previous, current)
                data.pop('_counters', None)
                if current_file.exists() and current_file.stat().st_size >= 512 * 1024:
                    os.replace(current_file, root / 'samples.previous.jsonl')
                with current_file.open('a', encoding='utf-8') as out:
                    out.write(json.dumps({'at': sampled_at, 'stats': data}, separators=(',', ':')) + '\n')
            previous = current
        except (OSError, ValueError, IndexError):
            previous = None
        deadline = max(deadline + SAMPLE_SECONDS, time.monotonic())
        time.sleep(max(0, deadline - time.monotonic()))

def tail(path, size):
    try:
        with path.open('rb') as stream:
            end = stream.seek(0, os.SEEK_END)
            offset = max(0, end - size)
            stream.seek(offset)
            if offset:
                stream.readline()
            lines = stream.read(size).splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
            if isinstance(row, dict) and type(row.get('at')) is int:
                rows.append(row)
        except (ValueError, UnicodeError):
            pass
    return rows

def read(root, version, since):
    lock_path = root / 'process.lock'
    with lock_path.open('a') as lock:
        atomic_write(root / 'lease', version + ' ' + str(time.monotonic() + LEASE_SECONDS))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            subprocess.Popen([sys.executable, __file__, 'collect', version], pass_fds=(lock.fileno(),),
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True)
    current = root / 'samples.jsonl'
    now = int(time.time())
    since = max(since, now - SAMPLE_SECONDS * MAX_BATCH)
    # The normal five-second poll includes two or three samples with process metadata.
    rows = tail(current, 32 * 1024)
    if not rows or rows[0]['at'] > since:
        rows = tail(current, 192 * 1024)
        if not rows or rows[0]['at'] > since:
            rows = tail(root / 'samples.previous.jsonl', 192 * 1024) + rows
    rows = [row for row in rows if row['at'] <= now + 2]
    latest = max(rows, key=lambda row: row['at'], default=None)
    fresh = [row for row in rows if since < row['at']]
    return {'samples': fresh[-MAX_BATCH:], 'latest': latest, 'remote_time': now}

def main():
    action, version = sys.argv[1:3]
    root = Path(__file__).parent
    try:
        private_dir(root)
        if action == 'collect':
            collect(root, version)
        elif action == 'stop':
            try:
                (root / 'lease').unlink()
            except FileNotFoundError:
                pass
            print('{"stopped":true}')
        elif action == 'read':
            print(json.dumps(read(root, version, int(sys.argv[3])), separators=(',', ':')))
    except (OSError, ValueError):
        if action != 'collect':
            print('{"error":"sampler_unavailable"}')

if __name__ == '__main__':
    main()
'''

_SOURCE = (
    NODE_STATS_COMMON + OVERVIEW_HELPERS + '\n'
    f'SAMPLE_SECONDS = {SAMPLE_SECONDS}\nLEASE_SECONDS = {LEASE_SECONDS}\nMAX_BATCH = {MAX_BATCH}\n'
    + _AGENT
)
_VERSION = hashlib.sha256(_SOURCE.encode()).hexdigest()
_HEADER = '# cdp-sampler ' + _VERSION
_INSTALL = r'''
import os, stat, sys, tempfile
from pathlib import Path
root = Path(sys.argv[1]).parent
os.umask(0o077)
try:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError('sampler directory must be private')
    fd, name = tempfile.mkstemp(dir=str(root))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write(sys.argv[2])
        os.replace(name, sys.argv[1])
    finally:
        if os.path.exists(name):
            os.unlink(name)
    os.execv(sys.executable, [sys.executable, sys.argv[1], 'read', sys.argv[3], sys.argv[4]])
except OSError:
    print('{"error":"sampler_unavailable"}')
'''


def sampler_command(machine_id, since=0, *, install=False, stop=False):
    """Read an existing version first. Install only after its explicit missing marker."""
    filename = f'"$HOME/.local/state/clouddeploy/{int(machine_id)}/collector.py"'
    args = f'{_VERSION} {int(since)}'
    if install:
        source = shlex.quote(_HEADER + '\n' + _SOURCE)
        return f'python3 -c {shlex.quote(_INSTALL)} {filename} {source} {args}'
    if stop:
        return f'if [ -f {filename} ]; then exec python3 {filename} stop {_VERSION}; fi'
    missing = shlex.quote('{"error":"sampler_install_required"}')
    return (f'if [ -f {filename} ] && IFS= read -r version < {filename} '
            f'&& [ "$version" = {shlex.quote(_HEADER)} ]; then exec python3 {filename} read {args}; fi; '
            f'printf "%s\\n" {missing}')
