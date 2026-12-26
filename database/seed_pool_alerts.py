"""One-time CloudDeploy 1.5.4 settings migration. Run from the app root with python -m database.seed_pool_alerts."""
from copy import deepcopy
import hashlib
import os

from database.connection_config import configure_mysql_environment
from database import operations

GROUP = 'machine_pool'


def plan(groups, rules, production):
    if any(g.get('id') == GROUP for g in groups):
        if len([r for r in rules if GROUP in (r.get('group_ids') or [])]) < 6:
            raise ValueError('已有自定义机器池配置，停止自动合并')
        return groups, rules
    groups = [dict(id=GROUP, name='采集机器池', enabled=True, machine_ids=[]), *groups]
    active = [r for r in rules if r.get('enabled') is not False]
    if len(active) != int(production) or (production and active[0].get('metric') != 'mem'):
        raise ValueError('规则已发生变化，请重新核对')
    base = deepcopy(active[0]) if production else {
        'channels':['inbox'], 'channel_account_ids':{'inbox':'acc_inbox'},
        'channel_template_ids':{'inbox':'tpl_shared_inbox'},
        'notify_ways':[{'account_id':'acc_inbox','template_id':'tpl_shared_inbox'}],
    }
    rows = [r for r in rules if r.get('enabled') is False]
    for key, title, kind, seconds in [
        ('cpu','CPU 使用率过高','resource',60),
        ('disk','磁盘使用率过高','resource',60),
        ('mem','内存使用率过高','resource',30),
        ('heartbeat','节点失联 · 采集心跳中断','heartbeat',180),
        ('docker','Docker 服务宕机','docker_service',120),
        ('replicas','Swarm 副本数异常','swarm_restart',120),
    ]:
        row = deepcopy(base)
        row.update(id='pool_'+key, name=title, type=kind, enabled=True, machine_id='',
                   group_id=GROUP, group_ids=[GROUP], aggregate='any', metric=key if kind=='resource' else '',
                   service_name='*' if key in ('docker','replicas') else '', snapshot_top=True,
                   snapshot_docker=True, analysis={'mode':'auto'}, duration_sec=seconds, duration_unit='seconds',
                   cooldown_min=30, cooldown_sec=1800, cooldown_unit='minutes', alert_level='critical',
                   threshold=0, op='gte')
        row.pop('alert_levels', None)
        for i,way in enumerate(row['notify_ways']):
            way['id'] = f'pool_{key}_{i}'
        if kind == 'resource':
            limits = (80,90,95) if key=='cpu' else (70,80,90)
            tiers = [dict(alert_level=level, threshold=limit, op='gte', duration_sec=duration,
                          duration_unit='seconds', cooldown_min=cooldown, cooldown_sec=cooldown*60,
                          cooldown_unit='minutes')
                     for level,limit,duration,cooldown in zip(('normal','important','critical'),limits,
                          (30,10,0) if key=='mem' else (60,30,0),(360,60,10))]
            if production and key=='mem':
                row['id'] = base['id']
                tiers = base['alert_levels']
            row.update(tiers[0],alert_levels=tiers)
        rows.append(row)
    return groups, rows


def apply(store, expected):
    from app_scheduler import monitor_email_html
    assert expected in ('cloud_deploy_dev','cloud_deploy')
    with store._repository(write=True) as (repo,_):
        repo.cursor.execute('SELECT DATABASE() AS db')
        if repo.cursor.fetchone()['db'] != expected:
            raise RuntimeError('数据库不匹配')
        repo.rows('cdp_config_section', {'config_key':'node_monitor'}, active=True, lock=True)
        for kind in ('node_groups', 'node_rules', 'notify_templates'):
            table = operations.RECORDS[kind].table
            repo.cursor.execute(f'SELECT id FROM {table} WHERE scope_user_id=0 FOR UPDATE')
            repo.cursor.fetchall()
        def read(kind):
            return operations.load_records(repo,kind,'') or []
        groups,rules = plan(read('node_groups'),read('node_rules'),expected=='cloud_deploy')
        templates=read('notify_templates')
        email=next(t for t in templates if t.get('id')=='tpl_resource_node_email')
        old=email.get('email_body_tpl','')
        if old!=monitor_email_html():
            if email.get('updated_at') or hashlib.sha256(old.encode()).hexdigest() not in (
                'ef42bc98eed783620255dcd73ded42649b23e500b6c805381a9d5a4f7be14320',
                '01fe97318565131888c5ee1c5b2ba3be08c2ccdaba1282912ce4ae8086c881c2',
                'fbdec54a46a5e6986fe9325cd1261b0ddc585a5a1f1ee45aeb5def26a53de116'):
                raise ValueError('请保留已编辑的模板')
            email['email_body_tpl']=monitor_email_html()
            operations.save_records(repo,'notify_templates','',templates)
        operations.save_records(repo,'node_groups','',groups)
        operations.save_records(repo,'node_rules','',rules)
        assert len([r for r in read('node_rules') if r.get('group_id')==GROUP and r.get('enabled')])==6
        print(expected,'6 rules',len(groups),'groups')


if __name__=='__main__':
    configure_mysql_environment('.')
    from main import app_storage
    apply(app_storage(),os.environ['CDP_MYSQL_DATABASE'])

