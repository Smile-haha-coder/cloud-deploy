"""Per-user request history and target-scoped OCI session checks."""
import json
import os
import threading
import uuid
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bastion_sessions import (utc_datetime, session_record, _key_identity, _key_fingerprint,
                              session_id, session_is_alive, session_choice_key)

BASTION_REQUEST_RETENTION_DAYS = 7


def bastion_request_is_old(row, now=None):
    created = utc_datetime(row.get('at'))
    return bool(created and created < (now or datetime.now(timezone.utc))
                - timedelta(days=BASTION_REQUEST_RETENTION_DAYS))


class BastionRequestHistory:
    def __init__(self, cache):
        self.cache = cache
        self.lock = threading.RLock()
        # A deleted request can still have a worker finishing in the background.
        # Keep a bounded in-memory tombstone so that worker cannot recreate it.
        self.deleted_request_ids = set()

    def _path(self, cfg, uid):
        if not uid:
            raise ValueError('缺少用户 ID')
        return Path(self.cache.resolve_dir(cfg, uid)) / 'bastion_requests.json'

    def load(self, cfg, uid, *, include_old=False):
        with self.lock:
            if not uid:
                raise ValueError('缺少用户 ID')
            now = datetime.now(timezone.utc)

            def visible(rows):
                return [r for r in (rows or []) if isinstance(r, dict) and r.get('user_id') == uid
                        and (include_old or not bastion_request_is_old(r, now))]

            load_state = getattr(self.cache, 'load_backend_state', None)
            if callable(load_state):
                active, rows = load_state('bastion_requests', uid)
                if active:
                    return visible(rows)
            path = self._path(cfg, uid)
            try:
                rows = json.loads(path.read_text(encoding='utf-8'))
                return visible(rows)
            except (OSError, ValueError, TypeError):
                return []

    def update(self, cfg, uid, transform):
        with self.lock:
            rows = transform(self.load(cfg, uid))
            save_state = getattr(self.cache, 'save_backend_state', None)
            if callable(save_state) and save_state('bastion_requests', uid, rows):
                return rows
            path = self._path(cfg, uid)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                temp.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
                os.replace(temp, path)
            finally:
                if temp.exists(): temp.unlink()
            return rows

    def record(self, cfg, uid, entry):
        request_id = str(entry.get('id') or '')
        with self.lock:
            if bastion_request_is_old(entry) or (request_id and (str(uid), request_id) in self.deleted_request_ids):
                return self.load(cfg, uid)
            return self.update(cfg, uid, lambda rows: [entry] + [r for r in rows if r.get('id') != request_id])

    def purge_old_local(self, cfg, uid):
        with self.lock:
            now = datetime.now(timezone.utc)
            if any(bastion_request_is_old(row, now) for row in self.load(cfg, uid, include_old=True)):
                self.update(cfg, uid, lambda rows: rows)

    @staticmethod
    def _running_is_stale(row, now=None, timeout_seconds=300):
        if str(row.get('status') or '').lower() != 'running':
            return False
        raw = str(row.get('at') or '').strip()
        try:
            requested = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            if requested.tzinfo is None:
                from app_time import get_tzinfo
                requested = requested.replace(tzinfo=get_tzinfo())
        except (TypeError, ValueError):
            # Old/corrupt entries cannot represent a request still within its
            # five-minute window, so let the user clean them up.
            return True
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            from app_time import get_tzinfo
            current = current.replace(tzinfo=get_tzinfo())
        return (current - requested.astimezone(timezone.utc)).total_seconds() >= timeout_seconds

    def expire_running(self, cfg, uid, timeout_seconds=300):
        """Persist stale running requests as timed out, without touching OCI sessions."""
        if not uid:
            return []
        now = datetime.now(timezone.utc)
        current = self.load(cfg, uid)
        if not any(self._running_is_stale(row, now, timeout_seconds) for row in current):
            return current

        def expire(rows):
            result = []
            for row in rows:
                if self._running_is_stale(row, now, timeout_seconds):
                    row = dict(row, status='timed_out', timed_out_at=now.isoformat(),
                               error=row.get('error') or '申请超过 5 分钟仍未完成；请先同步远程会话核实结果。')
                result.append(row)
            return result

        return self.update(cfg, uid, expire)

    def delete(self, cfg, uid, ids, timeout_seconds=300):
        """Delete history rows; protect only requests that are genuinely recent."""
        if not uid:
            raise ValueError('缺少用户 ID')
        selected = {str(value) for value in ids if value is not None}
        if not selected:
            return self.load(cfg, uid), 0, 0
        now = datetime.now(timezone.utc)
        removed = set()

        def keep(rows):
            result = []
            for row in rows:
                request_id = str(row.get('id') or '')
                if request_id not in selected:
                    result.append(row)
                elif self._running_is_stale(row, now, timeout_seconds) or str(row.get('status') or '').lower() != 'running':
                    removed.add(request_id)
                else:
                    result.append(row)
            # This runs under update()'s lock, before any late worker can write.
            for request_id in removed:
                self.deleted_request_ids.add((str(uid), request_id))
            while len(self.deleted_request_ids) > 5000:
                self.deleted_request_ids.pop()
            return result

        rows = self.update(cfg, uid, keep)
        still_running = sum(1 for row in rows if str(row.get('id') or '') in selected
                            and str(row.get('status') or '').lower() == 'running')
        return rows, len(removed), still_running


class BastionCandidateDismissals:
    """Remember locally hidden, nonimportable OCI candidates per user."""
    def __init__(self, cache):
        self.cache = cache
        self.lock = threading.RLock()

    def _path(self, cfg, uid):
        if not uid:
            raise ValueError('缺少用户 ID')
        return Path(self.cache.resolve_dir(cfg, uid)) / 'bastion_hidden_candidates.json'

    def load(self, cfg, uid):
        with self.lock:
            if not uid:
                return set()
            load_state = getattr(self.cache, 'load_backend_state', None)
            if callable(load_state):
                active, rows = load_state('bastion_hidden_candidates', uid)
                if active:
                    return {(r['region'], r['id']) for r in (rows or []) if isinstance(r, dict)
                            and isinstance(r.get('region'), str) and isinstance(r.get('id'), str)}
            try:
                rows = json.loads(self._path(cfg, uid).read_text(encoding='utf-8'))
                return {(r['region'], r['id']) for r in rows if isinstance(r, dict)
                        and isinstance(r.get('region'), str) and isinstance(r.get('id'), str)}
            except (OSError, ValueError, TypeError, KeyError):
                return set()

    def add(self, cfg, uid, entries):
        with self.lock:
            if not uid:
                raise ValueError('缺少用户 ID')
            keys = self.load(cfg, uid) | {(r['region'], r['id']) for r in entries
                if isinstance(r, dict) and isinstance(r.get('region'), str) and isinstance(r.get('id'), str)}
            rows = [{'region': region, 'id': sid} for region, sid in sorted(keys)][-2000:]
            save_state = getattr(self.cache, 'save_backend_state', None)
            if callable(save_state) and save_state('bastion_hidden_candidates', uid, rows):
                return keys
            path = self._path(cfg, uid)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                temp.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
                os.replace(temp, path)
            finally:
                if temp.exists(): temp.unlink()
            return keys

def validate_remote_session(manager, cfg, region, machine, user, remote, auth_src='', manual=False, allow_expired=False):
    """Validate usability separately from the human/audit ownership decision."""
    if not isinstance(machine, dict): raise ValueError('目标机器配置已变更，请重新同步')
    rd = cfg['regions'][region]
    if str(getattr(remote, 'lifecycle_state', '')).upper() != 'ACTIVE' and not allow_expired:
        raise ValueError('该会话已失效或尚未激活')
    bastion = getattr(remote, 'bastion_id', None)
    if manual and not bastion:
        raise ValueError('OCI 未返回堡垒机归属，不能手动导入')
    if bastion and bastion != rd.get('bastion_ocid'):
        raise ValueError('该会话不属于当前大区配置的堡垒机')
    target = getattr(remote, 'target_resource_details', None)
    if not target or getattr(target, 'target_resource_id', None) != machine.get('machine_ocid'):
        raise ValueError('会话目标机器与当前配置不匹配')
    kind = str(getattr(target, 'session_type', '') or '').upper()
    if kind and kind != 'MANAGED_SSH':
        raise ValueError('只支持 Managed SSH 会话')
    public_key = manager._pub_key(rd.get('key_file') or '')
    if len(_key_identity(public_key)) != 2 or _key_identity(getattr(getattr(remote, 'key_details', None), 'public_key_content', '')) != _key_identity(public_key):
        raise ValueError('会话 SSH 公钥与本地大区密钥不匹配')
    expected_user = rd.get('ssh_user') or (cfg.get('global') or {}).get('ssh_user') or 'ubuntu'
    actual_user = getattr(target, 'target_resource_operating_system_user_name', None)
    actual_port = getattr(target, 'target_resource_port', None)
    actual_ip = getattr(target, 'target_resource_private_ip_address', None)
    if actual_user and actual_user != expected_user:
        raise ValueError('会话 SSH 用户与当前配置不匹配')
    if actual_port and int(actual_port) != int((cfg.get('global') or {}).get('ssh_port') or 22):
        raise ValueError('会话 SSH 端口与当前配置不匹配')
    if actual_ip and machine.get('ip') and actual_ip != machine['ip']:
        raise ValueError('会话目标 IP 与当前配置不匹配')
    row = session_record(remote, region, machine, rd, user, rd.get('bastion_host') or '', auth_src)
    row['ssh_key_fingerprint'] = _key_fingerprint(getattr(getattr(remote, 'key_details', None), 'public_key_content', ''))
    if utc_datetime(row['expire_time']) <= datetime.now(timezone.utc) and not allow_expired:
        raise ValueError('会话真实有效期已过，不能导入或复用')
    return row


def find_reusable_session(oci, manager, cfg, region, role, user, cached):
    """Try known IDs first (one OCI read), then discover only the requested target."""
    rd = (cfg.get('regions') or {}).get(region) or {}
    machine = next((m for m in rd.get('machines', []) if m.get('role') == role), None)
    if not machine:
        raise ValueError('未找到目标机器配置')
    deadline = time.monotonic() + 8
    client, auth = manager._create_bastion_client(region, rd, user, manager._resolve_oci_region(region, rd),
                                                  timeout=(3, 5), network_cfg=cfg)
    known = [r for r in cached if r.get('region') == region and r.get('role') == role
             and (r.get('owner_user_id') or r.get('applied_by_id')) == user.get('id')
             and utc_datetime(r.get('expire_time')) and utc_datetime(r['expire_time']) > datetime.now(timezone.utc)]
    known.sort(key=lambda row: session_choice_key(row, user.get('id')), reverse=True)
    for existing in known[:3]:
        if time.monotonic() >= deadline: break
        sid = existing.get('session_ocid') or existing.get('bastion_session_id')
        if not sid: continue
        try:
            remote = client.get_session(sid).data
            row = validate_remote_session(manager, cfg, region, machine, user, remote, auth)
            row.update(source=existing.get('source') or 'oci', ownership_verified=existing.get('ownership_verified') or 'cache')
            for field in ('synced_at', 'manually_confirmed_at', 'manually_confirmed_by', 'preferred_for_machine',
                          'local_request_id', 'local_applied_by_id', 'local_applied_by'):
                if existing.get(field): row[field] = existing[field]
            return row
        except ValueError:
            continue
        except Exception as exc:
            if str(getattr(exc, 'status', '')) == '404': continue
            raise RuntimeError('当前机器会话检查未完成：' + manager._short_error(exc)) from exc
    if time.monotonic() >= deadline:
        raise TimeoutError('当前机器会话检查达到等待预算，请重试或手动同步')
    from bastion_sessions import discover_sessions
    result = discover_sessions(oci, manager, cfg, region, user, cached, machine_role=role, include_unverified=False, client_context=(client, auth), deadline=deadline)
    rows = result.get('sessions') or []
    if not rows and time.monotonic() >= deadline:
        raise TimeoutError('当前机器会话核验尚未完成，请手动同步或直接申请')
    return max(rows, key=lambda row: session_choice_key(row, user.get('id')), default=None)


def pin_session_choices(rows, user_id, targets):
    """Persist the usable choice for each machine included in this refresh."""
    now = datetime.now(timezone.utc)
    choices = {}
    for row in rows:
        target = (row.get('region'), row.get('role'))
        if target not in targets or not session_id(row) or not session_is_alive(row, now):
            continue
        rank = session_choice_key(row, user_id, now)
        if target not in choices or rank > choices[target][0]:
            choices[target] = (rank, row)
    result = []
    for row in rows:
        target = (row.get('region'), row.get('role'))
        if target in targets:
            preferred = target in choices and choices[target][1] is row
            if preferred != bool(row.get('preferred_for_machine')):
                row = dict(row, preferred_for_machine=preferred)
        result.append(row)
    return result


def merge_session_choice(rows, selected):
    """Switch the local machine's active choice without deleting any OCI sessions."""
    selected = dict(selected, preferred_for_machine=True)
    sid = selected.get('session_ocid') or selected.get('bastion_session_id') or selected.get('id')
    region, role = selected.get('region'), selected.get('role')
    result = []
    for previous in rows:
        previous_id = previous.get('session_ocid') or previous.get('bastion_session_id') or previous.get('id')
        if previous_id == sid: continue
        if previous.get('region') == region and previous.get('role') == role:
            previous = dict(previous, preferred_for_machine=False)
        result.append(previous)
    return result + [selected]


def merge_confirmation_candidates(previous, current, successful_regions):
    successful = set(successful_regions)
    rows = [r for r in previous if r.get('region') not in successful] + current
    return list({(r.get('region'), r.get('id')): r for r in rows}.values())
