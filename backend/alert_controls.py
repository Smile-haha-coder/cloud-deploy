"""Alert disposition and notification policies. Times are Unix milliseconds."""
import time
import uuid


def now_ms():
    return int(time.time() * 1000)


def disposition(row, now=None):
    now = now_ms() if now is None else now
    value = row.get('disposition') or {}
    if not isinstance(value, dict):
        return {'state': 'open'}
    if value.get('state') == 'muted' and (value.get('until') or 0) <= now:
        return {**value, 'state': 'open'}
    return value or {'state': 'open'}


def apply_action(row, change, actor, now=None):
    now = now_ms() if now is None else now
    action = change.get('action')
    if action not in ('ack', 'mute', 'unmute'):
        raise ValueError('未知处置操作')
    if row.get('status') == 'recovered':
        raise ValueError('已恢复的告警不能处置')
    reason = str(change.get('reason') or '').strip()[:500]
    until = None
    if action == 'mute':
        try:
            minutes = int(change.get('minutes') or 60)
        except (TypeError, ValueError, OverflowError):
            raise ValueError('静默时长无效') from None
        if not 1 <= minutes <= 10080 or not reason:
            raise ValueError('请填写静默原因和 1 至 10080 分钟的时长')
        until = now + minutes * 60000
    state = {'ack': 'acknowledged', 'mute': 'muted', 'unmute': 'open'}[action]
    entry = {'action': action, 'at': now, 'actor': str(actor or '')[:160], 'reason': reason}
    if until:
        entry['until'] = until
    previous = row.get('disposition') or {}
    if isinstance(previous, dict) and previous.get('state') in ('maintenance', 'suppressed'):
        history = list(row.get('actions') or [])
        history.append({**previous, 'action': previous['state'], 'actor': '系统'})
        row['actions'] = history
    row['disposition'] = {**entry, 'state': state}
    row['actions'] = ((row.get('actions') or []) + [entry])[-100:]
    return row


def normalize_controls(value):
    if not isinstance(value, dict):
        raise ValueError('告警配置无效')
    result = {}
    for key in ('policies', 'windows'):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > 200:
            raise ValueError('每类配置最多 200 条')
        result[key] = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError('告警配置项无效')
            ident = str(item.get('id') or uuid.uuid4().hex)[:160]
            name = str(item.get('name') or '').strip()[:200]
            if not name or ident in seen:
                raise ValueError('配置名称不能为空，编号不能重复')
            seen.add(ident)
            row = dict(id=ident, name=name, enabled=item.get('enabled') is not False)
            if key == 'policies':
                source = str(item.get('source_rule_id') or '')[:160]
                target = str(item.get('target_rule_id') or '')[:160]
                if not source or not target or source == target:
                    raise ValueError('抑制策略需要不同的来源和目标规则')
                row.update(source_rule_id=source, target_rule_id=target)
            else:
                try:
                    start, end = int(item.get('start')), int(item.get('end'))
                except (ValueError, TypeError, OverflowError):
                    raise ValueError('维护时间无效') from None
                if start <= 0 or end <= start:
                    raise ValueError('维护结束时间必须晚于开始时间')
                row.update(start=start, end=end, reason=str(item.get('reason') or '')[:500])
                for field in ('rule_ids', 'machine_ids'):
                    values = item.get(field) or []
                    if not isinstance(values, list):
                        raise ValueError('维护范围无效')
                    row[field] = list(dict.fromkeys(str(v)[:160] for v in values[:500] if v))
            result[key].append(row)
    return result


def notification_gate(controls, rule_id, machine_ids, active_rule_ids, now=None):
    """Return a reason when a notification is suppressed."""
    now = now_ms() if now is None else now
    machines = set(map(str, machine_ids or []))
    for window in controls.get('windows') or []:
        if not window.get('enabled') or not window.get('start', 0) <= now < window.get('end', 0):
            continue
        rules, scope = set(window.get('rule_ids') or []), set(window.get('machine_ids') or [])
        if (not rules or str(rule_id) in rules) and (not scope or machines and machines <= scope):
            return '维护窗口 · ' + str(window.get('name') or '')
    for policy in controls.get('policies') or []:
        source = active_rule_ids.get(str(policy.get('source_rule_id')), set()) if isinstance(active_rule_ids, dict) else set()
        if (policy.get('enabled') and str(policy.get('target_rule_id')) == str(rule_id)
                and machines and machines <= source):
            return '告警抑制 · ' + str(policy.get('name') or '')
    return ''


def incident_disposition(records, incident_key, now=None, generation=None):
    """Use only the current incident, stopping at a recovery record."""
    latest = None
    for row in records:
        if row.get('incident_key') != incident_key:
            continue
        if row.get('status') == 'recovered':
            break
        if generation is not None and row.get('incident_generation', 0) != generation:
            continue
        value = row.get('disposition') or {}
        if not isinstance(value, dict) or value.get('state') not in ('acknowledged', 'muted', 'open'):
            continue
        if latest is None or (value.get('at') or 0) > (latest.get('at') or 0):
            latest = value
    return disposition({'disposition': latest or {}}, now)
