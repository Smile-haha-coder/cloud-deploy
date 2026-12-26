"""Resolve and clean references before removing a configured machine."""
import hashlib
import json
from urllib.parse import quote

from backend.database_scripts import JOB_ID


def dependencies(api, cfg, uid, target, *, cleanup=False):
    if not uid or not isinstance(target, dict):
        raise ValueError('缺少账号或目标')
    kind = target.get('kind')
    admin = api._bastion_user_is_admin(cfg, uid)
    if kind == 'host':
        host_id = str(target.get('id') or '')
        own = api._cfg_mgr.load_user_prefs(uid) or {}
        hosts = (own.get('terminal') or {}).get('ssh_hosts') or []
        if not host_id or not any(str(h.get('id') or f'ssh_{i}') == host_id
                                  for i, h in enumerate(hosts) if isinstance(h, dict)):
            raise ValueError('SSH 连接不存在')
        keys = {'h:' + host_id}
        identities = {host_id}
        pairs = set()
    elif kind in ('machine', 'region'):
        allowed = any(api._bastion_user_menu_actions(cfg, uid, menu) & {'delete', 'update'}
                      for menu in ('config', 'monitor', 'bastion'))
        if not allowed:
            raise PermissionError('没有机器配置修改权限')
        region = str(target.get('region') or '')
        role = str(target.get('role') or '')
        machines = ((cfg.get('regions') or {}).get(region) or {}).get('machines') or []
        machines = [m for m in machines if m.get('role') and (kind == 'region' or m['role'] == role)]
        if not region or region not in (cfg.get('regions') or {}) or (kind == 'machine' and not machines) or any(not api._bastion_can_access_machine(cfg, uid, region, m['role'])
                                             for m in machines):
            raise ValueError('机器不存在或没有访问权限')
        pairs = {(region, m['role']) for m in machines}
        identities = {v for m in machines for v in (str(m.get('id') or ''), f"{region}:{m['role']}") if v}
        keys = {'m:' + str(m['id']) for m in machines if m.get('id')}
    else:
        raise ValueError('目标类型无效')

    # SSH connections belong to the caller. Region machines may be referenced by other accounts.
    users = [uid] if kind == 'host' else list(dict.fromkeys(
        [uid] + [str(u.get('id') or '') for u in cfg.get('users') or [] if isinstance(u, dict)]))
    items = []
    jobs = api._database_scripts
    for owner in filter(None, users):
        prefs = api._cfg_mgr.load_user_prefs(owner) or {}
        selected = (prefs.get('nodeboard') or {}).get('selected') or []
        if keys.intersection(selected):
            items.append({'type': 'board', 'label': '节点大看板' if owner == uid else '其他账号的节点大看板',
                          'owner': owner, 'editable': owner == uid or admin})
        for jid, job in (prefs.get('database_cron_jobs') or {}).items():
            if not isinstance(job, dict) or not JOB_ID.fullmatch(str(jid)):
                continue
            matches = (kind == 'host' and job.get('ssh_host_id') == host_id) or (
                kind != 'host' and not job.get('ssh_host_id') and (job.get('region'), job.get('role')) in pairs)
            if matches:
                items.append({'type': 'database', 'label': '数据库定时脚本 · ' + (
                    str(job.get('name') or jid) if owner == uid or admin else '其他账号'),
                    'owner': owner, 'id': jid, 'editable': ('delete' in api._bastion_user_menu_actions(cfg, uid, 'scripts')
                    and (owner == uid or (admin and kind != 'host'))),
                    'installed': bool(job.get('install_attempted'))})
    shared = (cfg.get('node_monitor') or {}).get('node_alerts') or {}
    if kind != 'host':
        for group in shared.get('groups') or []:
            if group.get('id') != 'machine_pool' and identities.intersection(map(str, group.get('machine_ids') or [])):
                items.append({'type': 'group', 'label': '节点分组 · ' + str(group.get('name') or group.get('id')),
                              'editable': admin})
        if identities.intersection(map(str, shared.get('machine_ids') or [])):
            items.append({'type': 'monitor', 'label': '节点监控配置', 'editable': admin})

    source = (((cfg.get('deploy') or {}).get('oneclick') or {}).get('src_host_id') or '')
    source_keys = {host_id} if kind == 'host' else {
        'region://' + quote(f'{r}:{role}', safe="~()*!.'-") for r, role in pairs}
    if source and source in source_keys:
        items.append({'type': 'deploy', 'label': '一键部署成果物来源',
                      'editable': 'update' in api._bastion_user_menu_actions(cfg, uid, 'config')})
    public = [{k: v for k, v in item.items() if k not in ('owner', 'id')} for item in items]
    token = hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if not cleanup:
        return {'ok': True, 'items': public, 'token': token}
    if target.get('token') != token:
        raise ValueError('关联配置已变化，请重新确认')
    if any(not item['editable'] for item in items):
        raise PermissionError('部分配置需要管理员清理，请联系管理员')
    for item in items:
        owner = item.get('owner')
        if item['type'] == 'database':
            jid = item['id']
            with jobs.locks[int(jid[:2], 16) % len(jobs.locks)]:
                job = jobs._jobs(owner).get(jid)
                if not job:
                    continue
                if not ((kind == 'host' and job.get('ssh_host_id') == host_id) or
                        (kind != 'host' and not job.get('ssh_host_id') and
                         (job.get('region'), job.get('role')) in pairs)):
                    raise ValueError('脚本目标已变化，请重新确认')
                if job.get('install_attempted'):
                    runtime = api._config_for_user(cfg, uid)
                    response = jobs._remote(runtime, uid, job, 'delete')
                    if not response.get('ok'):
                        return {'ok': False, 'error': '远端清理失败，配置已保留：' + str(response.get('error') or ''),
                                'manual_command': cleanup_command(jid)}
                jobs._save(owner, job, delete=True)
        elif item['type'] == 'board':
            with api._config_update_lock:
                prefs = api._cfg_mgr.load_user_prefs(owner) or {}
                board = dict(prefs.get('nodeboard') or {})
                board['selected'] = [k for k in board.get('selected') or [] if k not in keys]
                prefs['nodeboard'] = board
                result = api._cfg_mgr.save_user_prefs(owner, prefs)
                if result.get('ok') is False:
                    raise RuntimeError(result.get('error') or '看板配置保存失败')
    revision = None
    if any(item['type'] in ('group', 'monitor', 'deploy') for item in items):
        with api._config_update_lock:
            latest = api._cfg_mgr.load() or {}
            if api.config_revision(latest) != target.get('revision'):
                raise ValueError('配置已更新，请刷新页面后重新操作')
            if any(item['type'] == 'deploy' for item in items):
                current = ((latest.get('deploy') or {}).get('oneclick') or {})
                if current.get('src_host_id') in source_keys:
                    current['src_host_id'] = ''
            if any(item['type'] in ('group', 'monitor') for item in items):
                node = latest.setdefault('node_monitor', {}).setdefault('node_alerts', {})
                node['machine_ids'] = [v for v in node.get('machine_ids') or [] if str(v) not in identities]
                for group in node.get('groups') or []:
                    if group.get('id') != 'machine_pool':
                        group['machine_ids'] = [v for v in group.get('machine_ids') or [] if str(v) not in identities]
            if not api._cfg_mgr.save(latest):
                raise RuntimeError('共享节点配置保存失败')
            revision = api.config_revision(latest)
    return {'ok': True, 'items': public, 'config_revision': revision}


def cleanup_command(job_id):
    if not JOB_ID.fullmatch(str(job_id)):
        raise ValueError('任务编号无效')
    # Preserve backup files outside the job directory.
    from backend.database_scripts import ROOT
    return (f"sudo sh -ec 'base={ROOT}/{job_id}; "
            'if [ -d "$base" ]; then exec 9<"$base"; flock -n 9 || exit 1; fi; '
            f'rm -f -- /etc/cron.d/cdp-db-{job_id}; rm -rf -- "$base"\'')
