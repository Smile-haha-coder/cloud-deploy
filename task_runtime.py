"""Merge scheduled results without overwriting settings edited during a slow check."""
from copy import deepcopy
from collections import deque
import threading
import time

SSL_RESULT_KEYS = ('ok', 'error', 'status', 'expire_at', 'expire_at_ms', 'days_left',
                   'last_check', 'checked_at_ms', 'issuer', 'subject')
AUTO_RESULT_KEYS = ('last_run_ms', 'last_fire')


def ssl_target_key(domain):
    if not isinstance(domain, dict):
        domain = {'host': domain}
    mode = str(domain.get('check_mode') or domain.get('mode') or '').strip().lower()
    if mode in ('file', 'cert', 'upload', 'local'):
        return ('file', str(domain.get('cert_path') or domain.get('cert_file') or '').strip())
    host = str(domain.get('host') or domain.get('domain') or '').strip().lower()
    host = host.removeprefix('https://').removeprefix('http://').split('/', 1)[0]
    host, _, embedded_port = host.partition(':')
    try:
        port = int(domain.get('port') or embedded_port or 443)
    except (TypeError, ValueError):
        port = 443
    return ('domain', host, port)


def merge_ssl_results(domains, results):
    """Apply completed checks to matching targets without reverting a newer check."""
    by_id = {str(row['id']): row for row in results if isinstance(row, dict) and row.get('id')}
    by_target = {ssl_target_key(row): row for row in results if isinstance(row, dict)}
    for index, domain in enumerate(domains):
        if isinstance(domain, dict) and domain.get('id'):
            checked = by_id.get(str(domain['id']))
        else:
            checked = by_target.get(ssl_target_key(domain))
        if not checked or not checked.get('last_check') or ssl_target_key(checked) != ssl_target_key(domain):
            continue
        if isinstance(domain, str):
            _, host, port = ssl_target_key(domain)
            domain = domains[index] = {'id': checked.get('id') or f'ssl_{index}_{host}',
                                       'name': host, 'host': host, 'port': port}
        if not isinstance(domain, dict):
            continue
        if not domain.get('id'):
            domain['id'] = checked.get('id') or f'ssl_legacy_{index}'
        current_at = domain.get('checked_at_ms')
        checked_at = checked.get('checked_at_ms')
        current_at = current_at if isinstance(current_at, (int, float)) else 0
        checked_at = checked_at if isinstance(checked_at, (int, float)) else 0
        if current_at and (not checked_at or current_at > checked_at):
            continue
        if not current_at and not checked_at and str(domain.get('last_check') or '') > str(checked['last_check']):
            continue
        for key in SSL_RESULT_KEYS:
            if key in checked:
                domain[key] = checked[key]


class RegionSerialQueue:
    """FIFO within a region, independent workers for different regions."""

    def __init__(self):
        self._lock = threading.Lock()
        self._queues = {}

    def submit(self, region, job_id, run, cancelled, on_queued=None):
        key = str(region)
        with self._lock:
            queue = self._queues.get(key)
            queued = queue is not None
            if queue is None:
                queue = self._queues[key] = deque()
            if queued and on_queued:
                # Announce the wait before the worker can pick up this job.
                on_queued()
            queue.append((job_id, run, cancelled))
            if not queued:
                threading.Thread(target=self._worker, args=(key,), daemon=True).start()
        return queued

    def cancel(self, job_id):
        callback = None
        with self._lock:
            for queue in self._queues.values():
                for entry in tuple(queue):
                    if entry[0] == job_id:
                        queue.remove(entry)
                        callback = entry[2]
                        break
                if callback:
                    break
        if callback:
            callback()
            return True
        return False

    def _worker(self, key):
        while True:
            with self._lock:
                queue = self._queues.get(key)
                if not queue:
                    self._queues.pop(key, None)
                    return
                _, run, _ = queue.popleft()
            try:
                run()
            except Exception:
                # The caller reports failures; never strand subsequent jobs.
                import traceback
                traceback.print_exc()


def trim_ops_inbox(rows, limit=200):
    """Retain unacknowledged urgent notices until the recipient acts."""
    recent = rows[:limit]
    return recent + [row for row in rows[limit:] if row.get('inbox_priority') == 'urgent'
                     and not row.get('acknowledged_at')]


def apply_monitor_results(current, result):
    out = deepcopy(current or {})
    for name in ('oracle_balance', 'ssl', 'node_alerts'):
        if name not in result.get('_checked_kinds', ('oracle_balance', 'ssl')):
            continue
        source = result.get(name) or {}
        target = out.setdefault(name, {})
        auto = target.setdefault('auto', {})
        for key in AUTO_RESULT_KEYS:
            if key in (source.get('auto') or {}):
                auto[key] = source['auto'][key]
        if name == 'oracle_balance':
            for key in ('history', 'last_result'):
                if key in source:
                    target[key] = deepcopy(source[key])
        elif name == 'node_alerts':
            for key in ('history', 'last_result', 'runtime_state'):
                if key in source:
                    target[key] = deepcopy(source[key])
        else:
            merge_ssl_results(target.get('domains') or [], source.get('domains') or [])
    old_ids = set(result.get('_base_inbox_ids') or [])
    current_ids = {m.get('id') for m in out.get('inbox', [])}
    additions = [m for m in result.get('inbox', []) if m.get('id') not in old_ids | current_ids]
    out['inbox'] = trim_ops_inbox(deepcopy(additions) + out.get('inbox', []))
    if additions:
        out['inbox_revision'] = int(out.get('inbox_revision') or 0) + 1
    out['runtime_updated_ms'] = int(time.time() * 1000)
    return out


def preserve_monitor_runtime(incoming, current):
    if float((incoming or {}).get('runtime_updated_ms') or 0) >= float((current or {}).get('runtime_updated_ms') or 0):
        saved_ssl = ((current or {}).get('ssl') or {}).get('domains') or []
        if not saved_ssl:
            return incoming
        out = deepcopy(incoming)
        merge_ssl_results(((out or {}).get('ssl') or {}).get('domains') or [], saved_ssl)
        return out
    source = deepcopy(current)
    source['_base_inbox_ids'] = []
    out = apply_monitor_results(incoming, source)
    out['runtime_updated_ms'] = current.get('runtime_updated_ms')
    return out
