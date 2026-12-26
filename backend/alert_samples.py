"""Bounded resource observations shared by the collector and alert worker."""
from datetime import timezone
import logging
import math
import threading
from node_sampler import MAX_BATCH, SAMPLE_SECONDS

LOG = logging.getLogger(__name__)
GAP = SAMPLE_SECONDS + 1  # timestamps are rounded to whole seconds
HORIZON = MAX_BATCH * SAMPLE_SECONDS


class SampleWindow:
    def __init__(self, signal, metric, compare):
        self.signal, self.metric, self.compare = signal, metric, compare
        self.lock = threading.Lock()
        self.rows = {}
        self.watch = {}
        self.timers = {}
        self.reminders = {}

    def configure(self, watch):
        with self.lock:
            self.watch = watch
            self.rows = {pair: rows for pair, rows in self.rows.items() if pair in watch}
            self.reminders = {pair: due for pair, due in self.reminders.items() if pair in watch}
            self.timers = {key: state for key, state in self.timers.items()
                           if key[1] in watch.get(key[0], ())}

    def remind(self, pair, key, due):
        with self.lock:
            if pair not in self.watch:
                return
            pending = self.reminders.setdefault(pair, {})
            if due:
                pending[key] = due
            else:
                pending.pop(key, None)

    def publish(self, pair, points):
        wake = False
        with self.lock:
            if pair not in self.watch:
                return
            rows = self.rows.setdefault(pair, {})
            last = max(rows, default=0)
            for stamp, stats in sorted(points.items()):
                if stamp <= last:
                    continue
                pending = self.reminders.get(pair, {})
                for key in [key for key, due in pending.items() if stamp >= due]:
                    wake = True
                    pending.pop(key)
                rows[stamp] = stats
                while len(rows) > MAX_BATCH:
                    rows.pop(next(iter(rows)))
                for spec in self.watch[pair]:
                    metric, op, threshold, duration = spec
                    value = self.metric(stats, metric)
                    key = pair, spec
                    start, active = self.timers.get(key, (stamp, False))
                    if start is None or stamp - last > GAP:
                        start = stamp
                    if value is None or not math.isfinite(value):
                        self.timers[key] = None, active
                        continue
                    if self.compare(value, op, threshold):
                        ready = stamp - start >= duration
                        wake |= ready and not active
                        self.timers[key] = start, ready or active
                    else:
                        wake |= active
                        self.timers.pop(key, None)
                last = stamp
        if wake:
            self.signal()

    def read(self, store, pairs, cursors, now):
        # Read the raw archive only when a previous checkpoint predates buffered data.
        with self.lock:
            batches = {mid: dict(self.rows.get(pair, {})) for mid, pair in pairs.items()}
        missing = {}
        for mid, rows in batches.items():
            since = cursors.get(mid)
            if not since:
                continue
            if not rows and now - since > HORIZON:
                continue
            since = max(since, now - HORIZON)
            first = min((at for at in rows if at > since), default=now)
            if first - since > GAP and (not rows or min(rows) > since or max(rows) <= since < now - GAP):
                missing[pairs[mid]] = (mid, since)
        if missing:
            try:
                self._restore(store, missing, batches, now)
            except Exception:
                LOG.exception('Resource archive unavailable, using buffered samples only')
        return batches

    @staticmethod
    def _restore(store, missing, batches, now):
        from database.machine_pool import RAW_SOURCE, timestamp
        with store._repository(index=False) as (repo, _):
            for pair, (mid, since) in missing.items():
                repo.cursor.execute(
                    'SELECT s.sampled_at,s.cpu_percent,s.memory_percent,s.disk_percent,s.swap_percent,s.load_1 '
                    'FROM MACHINE m JOIN REGION r ON r.id=m.region_id JOIN MACHINE_SAMPLE s ON s.machine_id=m.id '
                    'WHERE r.region_code=%s AND m.machine_role=%s AND m.del_flag=0 AND r.del_flag=0 '
                    'AND s.del_flag=0 AND s.source_code=%s AND s.sampled_at>%s AND s.sampled_at<=%s '
                    'ORDER BY s.sampled_at DESC LIMIT %s', (*pair, RAW_SOURCE, timestamp(since), timestamp(now), MAX_BATCH))
                for row in repo.cursor.fetchall():
                    at = row['sampled_at'].replace(tzinfo=timezone.utc).timestamp()
                    batches[mid].setdefault(at, dict(cpu=row['cpu_percent'], mem=row['memory_percent'],
                                                     swap=row['swap_percent'], disk_pct=row['disk_percent'],
                                                     load=row['load_1']))


def frames(ids, batches, metric, read_metric, after):
    """Carry a value only until the next expected sample, including for group rules."""
    current = {}
    events = {}
    for mid in ids:
        for at, stats in batches.get(mid, {}).items():
            if at >= after - GAP:
                events.setdefault(at, {})[mid] = stats
    for at in sorted(events):
        for mid, stats in events[at].items():
            value = read_metric(stats, metric)
            if value is None or not math.isfinite(value):
                current.pop(mid, None)
            else:
                current[mid] = at, value, stats
        if at <= after or len(current) != len(ids):
            continue
        if all(at - row[0] <= GAP for row in current.values()):
            yield at, current.copy()


def evaluate(ids, batches, metric, levels, aggregate, compare, read_metric, state, now, diagnostics, label):
    """Return strongest mature point and the final observation, without timing across gaps."""
    after = state.get('at', 0)
    starts = state.setdefault('starts', {})
    peak = final = None
    waiting = {}
    pending = {}
    for at, frame in frames(ids, batches, metric, read_metric, after):
        if at < now - HORIZON:
            continue
        if at - state.get('at', 0) > GAP:
            if starts:
                diagnostics.append(f"{label} 采样中断，重新计算持续时间")
            starts.clear()
            state.pop('normal_since', None)
        state['at'] = at
        values = [item[1] for item in frame.values()]
        mean = sum(values) / len(values)
        any_true = False
        waiting = {}
        for rank, tier in enumerate(levels):
            op = tier['op']
            low = op in ('lt', 'lte')
            value = (max if low else min)(values) if aggregate == 'all' else mean
            level = tier['alert_level']
            if not compare(value, op, tier['threshold']):
                starts.pop(level, None)
                continue
            any_true = True
            elapsed = at - starts.setdefault(level, at)
            if elapsed < tier['duration_sec']:
                waiting[level] = f"{elapsed:g}/{tier['duration_sec']:g} 秒"
                continue
            score = (rank, value if low else -value, -at)
            if not peak or score < peak[0]:
                peak = (score, tier, value, at, frame)
        if waiting:
            pending = waiting
        # A short relapse resets recovery even when it cannot trigger a new alert.
        if any_true:
            state.pop('normal_since', None)
        else:
            state.setdefault('normal_since', at)
        final = (any_true, mean, at, frame)
    if not final:
        return None, None
    if pending and not peak:
        diagnostics.append(f"{label} 持续时间不足 " + '、'.join(pending.values()))
    if peak and peak[3] < final[2]:
        diagnostics.append(f"{label} 窗口命中 {peak[2]:g}，最新 {final[1]:g}")
    return peak, final
