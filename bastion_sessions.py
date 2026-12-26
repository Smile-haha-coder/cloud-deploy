"""OCI session discovery. Only import verified owners with the configured SSH key."""
from datetime import datetime, timedelta, timezone
import hashlib
import time


# OCI's SDK otherwise uses a long read timeout.  Discovery is an interactive
# operation, so every request must return control quickly enough for the
# caller's region/overall deadline to be meaningful.
DISCOVERY_HTTP_TIMEOUT = (3, 6)
DISCOVERY_MAX_PAGES = 20


def utc_datetime(value):
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def session_record(remote, region, machine, region_cfg, user, host='', auth_src=''):
    """Never substitute configured TTL or the import time for OCI's actual lifetime."""
    created = utc_datetime(getattr(remote, 'time_created', None))
    ttl = int(getattr(remote, 'session_ttl_in_seconds', None) or 0)
    if not created or ttl <= 0:
        raise ValueError('OCI 未返回有效的会话创建时间或 TTL')
    target = getattr(remote, 'target_resource_details', None)
    metadata = getattr(remote, 'ssh_metadata', None) or {}
    command = metadata.get('command', '')
    if not host:
        import re
        match = re.search(r'@([\w.-]+\.oci\.oraclecloud\.com)', command)
        host = match.group(1) if match else ''
    sid = remote.id
    return {
        'id': sid, 'region': region, 'role': machine['role'],
        'session_name': str(getattr(remote, 'display_name', None) or '').strip(),
        'bastion_config_id': f"{region}:{machine['role']}",
        'machine_name': machine['role'], 'ip': machine.get('ip') or '',
        'session_ocid': sid, 'bastion_session_id': sid,
        'ssh_cmd': command, 'ssh_command': command,
        'bastion_host': host or region_cfg.get('bastion_host') or '',
        'key_file': region_cfg.get('key_file') or '',
        'ssh_user': getattr(target, 'target_resource_operating_system_user_name', None) or region_cfg.get('ssh_user') or 'ubuntu',
        'create_time': created.isoformat(),
        'expire_time': (created + timedelta(seconds=ttl)).isoformat(),
        'session_ttl_in_seconds': ttl,
        'lifecycle_state': str(getattr(remote, 'lifecycle_state', '') or '').upper(),
        'applied_by': user.get('name') or user.get('id') or '',
        'applied_by_id': user.get('id') or '', 'owner_user_id': user.get('id') or '',
        'auth_src': auth_src,
    }


def session_id(row):
    return row.get('session_ocid') or row.get('bastion_session_id') or row.get('id')


def session_is_personal(row, user_id):
    applicant = row.get('local_applied_by_id') or row.get('applied_by_id')
    return bool(user_id and applicant == user_id and
                (row.get('ownership_verified') in ('created', 'manual', 'name_verified') or row.get('local_request_id')))


def _matches_current_user_session_name(summary, region, machine, user, cfg):
    """Recognize this app's generated session name for the current login.

    The name is only an ownership hint. Callers must still fetch the remote
    session and validate its target, SSH key, lifecycle, and actual expiry.
    """
    import re
    login = str((user or {}).get('login') or (user or {}).get('name') or '').strip()
    safe_login = re.sub(r'[^A-Za-z0-9_.-]+', '-', login).strip('-')[:24] or 'user'
    prefix_cfg = (cfg.get('global') or {}).get('bastion_session_prefix') or 'cdp-'
    prefix = str(prefix_cfg).strip().rstrip('-') + '-'
    role = str((machine or {}).get('role') or '').strip()
    name = str(getattr(summary, 'display_name', None) or '').strip()
    if not login or not role or not name:
        return False
    expected = f'{prefix}{region}-{role}-{safe_login}-'
    suffix = name[len(expected):] if name.lower().startswith(expected.lower()) else ''
    return bool(re.fullmatch(r'[0-9a-fA-F]{12}', suffix))


def session_is_alive(row, now=None):
    expiry = utc_datetime(row.get('expire_time'))
    return bool(expiry and expiry > (now or datetime.now(timezone.utc))
                and str(row.get('lifecycle_state') or 'ACTIVE').upper() == 'ACTIVE'
                and not row.get('invalid_reason'))


def session_can_purge(row):
    state = str(row.get('lifecycle_state') or '').upper()
    expiry = utc_datetime(row.get('expire_time'))
    return bool(row.get('invalid_reason') or state in ('INVALID', 'EXPIRED', 'DELETED', 'FAILED')
                or (expiry and expiry <= datetime.now(timezone.utc)))


def session_is_expired(row, now=None):
    expiry = utc_datetime(row.get('expire_time'))
    return bool(expiry and expiry <= (now or datetime.now(timezone.utc)))


def session_choice_key(row, user_id, now=None):
    alive = session_is_alive(row, now)
    return (alive, alive and session_is_personal(row, user_id),
            alive and bool(row.get('preferred_for_machine')),
            utc_datetime(row.get('expire_time')) or datetime.min.replace(tzinfo=timezone.utc),
            str(session_id(row) or ''))


def _read_options(oci):
    strategy = getattr(getattr(oci, 'retry', None), 'NoneRetryStrategy', None)
    return {'retry_strategy': strategy()} if strategy else {}


def _summary_expires(summary):
    created = utc_datetime(getattr(summary, 'time_created', None))
    try:
        ttl = int(getattr(summary, 'session_ttl_in_seconds', None) or 0)
        return created + timedelta(seconds=ttl) if created and ttl > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _session_summaries(oci, client, bastion_id, deadline=None, include_inactive=False):
    options = dict(sort_by='timeCreated', sort_order='DESC', limit=100, **_read_options(oci))
    if not include_inactive:
        options['session_lifecycle_state'] = 'ACTIVE'
    if deadline is None:
        return oci.pagination.list_call_get_all_results(client.list_sessions, bastion_id, **options).data
    rows, page = [], None
    for _ in range(DISCOVERY_MAX_PAGES):
        if time.monotonic() >= deadline: break
        response = client.list_sessions(bastion_id, **dict(options, **({'page': page} if page else {})))
        rows.extend(response.data or [])
        page = (getattr(response, 'headers', None) or {}).get('opc-next-page')
        if not page: break
    if page:
        raise TimeoutError(
            f'远程历史会话超过 {DISCOVERY_MAX_PAGES * int(options["limit"])} 条，'
            '已在安全上限停止读取并保留本地缓存'
        )
    return rows


def _active_summaries(oci, client, bastion_id, deadline=None):
    return _session_summaries(oci, client, bastion_id, deadline, include_inactive=False)


def _key_identity(key):
    # Ignore OpenSSH comments; both the algorithm and key material must match.
    return tuple(str(key or '').strip().split()[:2])


def _key_fingerprint(key):
    identity = _key_identity(key)
    if len(identity) != 2:
        return ''
    return hashlib.sha256((' '.join(identity)).encode('utf-8')).hexdigest()


def _owned_audit_ids(oci, manager, user, oci_region, compartment, earliest, bastion_client=None, *, deadline=None, wanted_ids=None, request_timeout=None):
    if bastion_client is not None:
        # Reuse the credentials that successfully listed sessions, including CLI profiles.
        # Building config again would incorrectly require a manual user key_file.
        base = bastion_client.base_client
        cfg = dict(base.config)
        if cfg.get('user') and cfg['user'] != user.get('user_ocid'):
            raise ValueError('OCI 凭证身份与当前用户不符，已停止会话归属核验')
        options = {'signer': base.signer}
        if deadline is not None: options['timeout'] = tuple(request_timeout or (3, 5))
        audit = oci.audit.AuditClient(cfg, **options)
        session = getattr(base, 'session', None)
        if session is not None and session.trust_env is False:
            audit.base_client.session.trust_env = False
            audit.base_client.session.proxies = dict(session.proxies)
            audit.base_client.session.verify = session.verify
    else:
        cfg = manager._build_oci_config(user, oci_region)
        audit = oci.audit.AuditClient(cfg)
    now = datetime.now(timezone.utc)
    start = max(earliest - timedelta(minutes=1), now - timedelta(hours=24))
    start = start.replace(second=0, microsecond=0)
    end = (now + timedelta(minutes=1)).replace(second=0, microsecond=0)
    if deadline is None:
        events = oci.pagination.list_call_get_all_results(audit.list_events, compartment, start, end).data
    else:
        def pages():
            page = None
            for _ in range(3):
                if time.monotonic() >= deadline: return
                options = dict(_read_options(oci), **({'page': page} if page else {}))
                response = audit.list_events(compartment, start, end, **options)
                yield from response.data or []
                page = (getattr(response, 'headers', None) or {}).get('opc-next-page')
                if not page: return
        events = pages()
    owned = set()
    for event in events:
        data = getattr(event, 'data', None)
        identity = getattr(data, 'identity', None)
        if getattr(data, 'event_name', '') != 'CreateSession':
            continue
        if not user.get('user_ocid') or getattr(identity, 'principal_id', '') != user['user_ocid']:
            continue
        response = getattr(data, 'response', None)
        status = str(getattr(response, 'status', '') or '')
        if status and not status.startswith('2'):
            continue
        sid = getattr(data, 'resource_id', '')
        if str(sid).startswith('ocid1.bastionsession.'):
            owned.add(sid)
        additional = getattr(data, 'additional_details', None) or {}
        if isinstance(additional, dict):
            session_id = additional.get('sessionId') or additional.get('session_id')
            if str(session_id).startswith('ocid1.bastionsession.'):
                owned.add(session_id)
        payload = getattr(response, 'payload', None) or {}
        if isinstance(payload, dict) and str(payload.get('id', '')).startswith('ocid1.bastionsession.'):
            owned.add(payload['id'])
        if wanted_ids and wanted_ids.issubset(owned): break
    return owned


def _ownership_issue(exc, manager, phase):
    status = getattr(exc, 'status', None)
    code = str(getattr(exc, 'code', '') or '')
    if str(status) == '401':
        kind, message = 'oci_auth', 'OCI 身份认证未通过，暂不能核验未知会话'
        action = '请检查当前用户的 OCI 凭证、密钥和本机时间后重试。'
    elif str(status) in ('403', '404') or code == 'NotAuthorizedOrNotFound':
        if phase == 'audit':
            kind, message = 'audit_access', 'OCI 审计记录不可读取，暂不能核验未知会话'
            action = '请管理员确认该堡垒机所在区间的 read audit-events 权限及资源范围。'
        else:
            kind, message = 'bastion_access', '无法读取堡垒机详情，暂不能核验未知会话'
            action = '请管理员确认当前用户可读取该堡垒机及其所在区间。'
    else:
        kind, message = 'ownership_check', '会话归属核验暂不可用'
        action = '稍后重新同步；持续失败时按详细原因检查 OCI 配置或网络。'
    return {'code': kind, 'severity': 'warning', 'message': message,
            'action': action, 'detail': manager._short_error(exc)}


def discover_sessions(oci, manager, cfg, region, user, cached, machine_role='', include_unverified=True, *, client_context=None, deadline=None, ignored_candidates=None, local_sessions=None, audit_state=None, request_timeout=None):
    discovery_started = time.monotonic()
    rd = (cfg.get('regions') or {}).get(region) or {}
    bastion_id = str(rd.get('bastion_ocid') or '').strip()
    if not bastion_id:
        raise ValueError('未配置堡垒机 OCID')
    oci_region = manager._resolve_oci_region(region, rd)
    client, auth_src = client_context or manager._create_bastion_client(
        region, rd, user, oci_region, timeout=tuple(request_timeout or DISCOVERY_HTTP_TIMEOUT),
    )
    # Synchronization is a current-state operation.  Ask OCI for ACTIVE rows at
    # the API boundary so years of expired history cannot delay the UI.
    summaries = _active_summaries(oci, client, bastion_id, deadline)
    cached_by_id = {(s.get('session_ocid') or s.get('bastion_session_id')): s for s in cached
                    if s.get('region') == region and (s.get('session_ocid') or s.get('bastion_session_id'))}
    known = set(cached_by_id)
    local_by_id = {(s.get('session_ocid') or s.get('bastion_session_id') or s.get('id')): s
                   for s in (local_sessions or [])
                   if s.get('region') == region and (s.get('session_ocid') or s.get('bastion_session_id') or s.get('id'))}
    machines = {m.get('machine_ocid'): m for m in rd.get('machines', []) if m.get('machine_ocid') and (not machine_role or m.get('role') == machine_role)}
    now = datetime.now(timezone.utc)
    direct_details = {}
    if not machine_role:
        # A newly created ACTIVE session can be visible to GetSession before it
        # appears in ListSessions. Bound direct lookups and treat failure as unknown.
        present = {s.id for s in summaries if getattr(s, 'id', None)}
        roles = {machine.get('role') for machine in machines.values()}
        missing = [sid for sid, row in cached_by_id.items()
                   if str(sid).startswith('ocid1.bastionsession.') and sid not in present
                   and row.get('role') in roles and session_is_alive(row, now)]
        for sid in missing[:2]:
            if deadline is not None and deadline - time.monotonic() <= max(request_timeout or DISCOVERY_HTTP_TIMEOUT):
                break
            try:
                details = client.get_session(sid, **_read_options(oci)).data
            except Exception:
                continue
            if getattr(details, 'id', None) == sid:
                direct_details[sid] = details
                summaries = [*summaries, details]
    # Bound every later result and count to machines the caller is allowed to
    # see. The OCI list endpoint returns sessions for the whole bastion, not
    # just the selected user's visible targets.
    authorized_summaries = [s for s in summaries
                            if getattr(getattr(s, 'target_resource_details', None), 'target_resource_id', None)
                            in machines]
    relevant = [s for s in authorized_summaries
                if str(getattr(s, 'lifecycle_state', '') or '').upper() == 'ACTIVE'
                and (_summary_expires(s) is None or _summary_expires(s) > now)]
    candidates = list(relevant)
    candidates.sort(key=lambda s: _summary_expires(s) or now, reverse=True)
    remote_sessions = [{
        'id': str(s.id),
        'lifecycle_state': str(getattr(s, 'lifecycle_state', '') or '').upper(),
        'expire_time': (_summary_expires(s).isoformat() if _summary_expires(s) else ''),
        'usable': bool(str(getattr(s, 'lifecycle_state', '') or '').upper() == 'ACTIVE'
                       and (_summary_expires(s) is None or _summary_expires(s) > now)),
    } for s in authorized_summaries if getattr(s, 'id', None)]
    remote_by_id = {row['id']: row for row in remote_sessions}
    # A session previously created by this installation is already attributable,
    # even when another local application user initiated it. It still goes through
    # the same key, target, user, port and expiry validation below.
    # A recognizable app-generated name can identify the current user's own
    # session even when OCI audit-event permissions are unavailable. It is
    # imported only after the same live detail/key/target/expiry checks below.
    name_owned = {
        s.id for s in candidates
        if (machine := machines.get(getattr(getattr(s, 'target_resource_details', None), 'target_resource_id', None)))
        and _matches_current_user_session_name(s, region, machine, user, cfg)
    }
    owned = set(known) | set(local_by_id) | name_owned
    warnings, issues = [], []
    unknown = [s for s in candidates if s.id not in owned]
    if unknown and audit_state and audit_state.get('disabled'):
        issues.append({
            'code': 'audit_access_cached', 'severity': 'info',
            'message': 'OCI 审计权限不可用，已跳过重复归属查询',
            'action': '未知有效会话仍保留在「待确认会话」，可由本人核对后手动导入。',
            'detail': str(audit_state.get('reason') or '')[:300],
        })
    elif unknown and (deadline is None or time.monotonic() < deadline):
        phase = 'bastion'
        try:
            bastion = client.get_bastion(bastion_id, **_read_options(oci)).data
            earliest = min(utc_datetime(s.time_created) or datetime.now(timezone.utc) for s in unknown)
            phase = 'audit'
            options = {'deadline': deadline, 'wanted_ids': {s.id for s in unknown}} if deadline is not None else {}
            if request_timeout is not None:
                options['request_timeout'] = tuple(request_timeout)
            owned.update(_owned_audit_ids(oci, manager, user, oci_region, bastion.compartment_id, earliest, client, **options))
        except Exception as exc:
            issue = _ownership_issue(exc, manager, phase)
            issues.append(issue)
            warnings.append(issue['message'] + '：' + issue['detail'])
            if audit_state is not None and issue['code'] == 'audit_access':
                audit_state.update(disabled=True, new_failure=True, reason=issue['detail'])
    if machine_role:
        def reuse_rank(summary):
            cached = cached_by_id.get(summary.id) or {}
            origin = local_by_id.get(summary.id) or cached
            return (session_is_personal(origin, user.get('id')), bool(cached.get('preferred_for_machine')),
                    _summary_expires(summary) or now)
        candidates.sort(key=reuse_rank, reverse=True)
    local_public_key = manager._pub_key(rd.get('key_file') or '') if any(s.id in owned for s in candidates) else ''
    local_key = _key_identity(local_public_key)
    local_key_fingerprint = _key_fingerprint(local_public_key)
    if any(s.id in owned for s in candidates) and len(local_key) != 2:
        raise ValueError('无法读取当前大区 SSH 公钥，不能确认已有会话可用')
    records = []
    skipped_key = 0
    skipped_target = 0
    for summary in candidates:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('读取本人会话详情超时，已保留该大区原有缓存')
        if summary.id not in owned:
            continue
        previous = cached_by_id.get(summary.id) or local_by_id.get(summary.id) or {}
        summary_target = getattr(summary, 'target_resource_details', None)
        machine = machines.get(getattr(summary_target, 'target_resource_id', None))
        if not machine:
            continue
        target = summary_target
        expected_user = rd.get('ssh_user') or (cfg.get('global') or {}).get('ssh_user') or 'ubuntu'
        actual_user = getattr(target, 'target_resource_operating_system_user_name', None)
        expected_port = int((cfg.get('global') or {}).get('ssh_port') or 22)
        actual_port = getattr(target, 'target_resource_port', None)
        actual_ip = getattr(target, 'target_resource_private_ip_address', None)
        if ((actual_user and actual_user != expected_user)
                or (actual_port and int(actual_port) != expected_port)
                or (actual_ip and machine.get('ip') and actual_ip != machine['ip'])):
            skipped_target += 1
            remote_by_id[summary.id]['invalid_reason'] = '远程会话的 SSH 用户、端口或目标地址不匹配'
            continue
        created = utc_datetime(getattr(summary, 'time_created', None))
        expires = _summary_expires(summary)
        can_reuse_verified_detail = bool(
            previous.get('ssh_key_fingerprint') == local_key_fingerprint
            and local_key_fingerprint and created and expires
            and (previous.get('ssh_command') or previous.get('ssh_cmd'))
        )
        if can_reuse_verified_detail:
            row = dict(previous)
            row.update(
                id=summary.id, session_ocid=summary.id, bastion_session_id=summary.id,
                region=region, role=machine.get('role') or row.get('role') or '',
                bastion_config_id=f"{region}:{machine.get('role') or row.get('role') or ''}",
                machine_name=machine.get('role') or row.get('machine_name') or '',
                ip=machine.get('ip') or row.get('ip') or '',
                session_name=str(getattr(summary, 'display_name', None) or row.get('session_name') or '').strip(),
                create_time=created.isoformat(), expire_time=expires.isoformat(),
                session_ttl_in_seconds=int(getattr(summary, 'session_ttl_in_seconds', None) or 0),
                lifecycle_state='ACTIVE', auth_src=auth_src,
            )
            row.pop('invalid_reason', None)
            row.pop('invalidated_at', None)
        else:
            remote = direct_details.get(summary.id) or client.get_session(summary.id, **_read_options(oci)).data
            if remote.lifecycle_state != 'ACTIVE':
                remote_by_id[summary.id]['lifecycle_state'] = remote.lifecycle_state
                continue
            key = getattr(getattr(remote, 'key_details', None), 'public_key_content', '')
            if _key_identity(key) != local_key:
                skipped_key += 1
                remote_by_id[summary.id]['invalid_reason'] = '远程会话的 SSH 公钥与本地配置不匹配'
                continue
            row = session_record(remote, region, machine, rd, user, rd.get('bastion_host') or '', auth_src)
            row['ssh_key_fingerprint'] = _key_fingerprint(key)
        if utc_datetime(row['expire_time']) <= datetime.now(timezone.utc):
            continue
        if summary.id in local_by_id:
            verification = 'created'
        elif summary.id in name_owned:
            verification = 'name_verified'
        elif summary.id in known:
            verification = previous.get('ownership_verified') or 'cache'
        else:
            verification = 'audit'
        row.update(source='oci', ownership_verified=verification,
                   synced_at=datetime.now(timezone.utc).isoformat())
        if summary.id in name_owned:
            applicant = str(user.get('login') or user.get('name') or user.get('id') or '')
            row.update(owner_user_id=user.get('id') or '', applied_by_id=user.get('id') or '',
                       applied_by=applicant, local_applied_by_id=user.get('id') or '',
                       local_applied_by=applicant)
        if summary.id in local_by_id:
            origin = local_by_id[summary.id]
            applicant_id = origin.get('local_applied_by_id') or origin.get('applied_by_id') or origin.get('owner_user_id') or ''
            applicant = origin.get('local_applied_by') or origin.get('applied_by') or applicant_id
            row.update(local_applied_by_id=applicant_id, local_applied_by=applicant,
                       applied_by_id=applicant_id, applied_by=applicant)
        origin = local_by_id.get(summary.id) or previous
        for field in ('local_request_id', 'local_applied_by_id', 'local_applied_by'):
            if origin.get(field): row[field] = origin[field]
        for field in ('manually_confirmed_at', 'manually_confirmed_by', 'preferred_for_machine'):
            if previous.get(field): row[field] = previous[field]
        records.append(row)
        # The fast reuse path asks for one machine and needs only the best row.
        # A full manual sync has a deadline too, but must still validate all
        # locally attributable active rows inside that budget.
        if deadline is not None and machine_role: break
    for count, code, message in (
            (skipped_target, 'target_mismatch', '个本人会话的 SSH 用户、端口或目标地址与当前配置不符，已跳过'),
            (skipped_key, 'key_mismatch', '个本人会话使用其他 SSH 密钥，已跳过')):
        if count:
            message = f'{count} {message}'
            warnings.append(message)
            issues.append({'code': code, 'severity': 'info', 'message': message})
    ignored_candidates = ignored_candidates or set()
    confirmation_candidates = []
    if include_unverified:
        reviewable = [s for s in relevant if s.id not in owned]
        for summary in reviewable:
            if summary.id in owned or (region, summary.id) in ignored_candidates: continue
            machine = machines.get(getattr(summary.target_resource_details, 'target_resource_id', None))
            expires = _summary_expires(summary)
            created = utc_datetime(getattr(summary, 'time_created', None))
            lifecycle = str(getattr(summary, 'lifecycle_state', '') or '').upper()
            candidate = {'id': summary.id, 'region': region, 'role': (machine or {}).get('role', ''),
                         'ip': (machine or {}).get('ip', ''), 'session_name': str(getattr(summary, 'display_name', None) or '').strip(),
                         'lifecycle_state': lifecycle,
                         'create_time': created.isoformat() if created else '',
                         'expire_time': expires.isoformat() if expires else '',
                         'session_ttl_in_seconds': int(getattr(summary, 'session_ttl_in_seconds', None) or 0),
                         'can_confirm': bool(machine), 'validation_pending': bool(machine),
                         'usable': True, 'expired': False}
            if not machine:
                candidate['reason'] = '目标机器不在当前大区配置中，不能导入'
            confirmation_candidates.append(candidate)
    unverified = sum(s.id not in owned and (region, s.id) not in ignored_candidates for s in relevant)
    if unverified:
        message = f'{unverified} 个会话归属尚未确认，未导入'
        warnings.append(message)
        issues.append({'code': 'unverified', 'severity': 'info', 'message': message,
                       'action': '请在「待确认会话」核对并手动确认本人申请的有效会话；公钥或目标机器不匹配时不可导入。'})
    return {'sessions': records, 'warnings': warnings, 'issues': issues, 'remote_count': len(authorized_summaries),
            'unverified_count': unverified, 'skipped_count': unverified + skipped_key + skipped_target,
            'auth_source': auth_src, 'unverified_candidates': confirmation_candidates,
            'remote_sessions': remote_sessions,
            'duration_ms': round((time.monotonic() - discovery_started) * 1000)}
