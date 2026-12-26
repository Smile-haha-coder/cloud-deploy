"""Review overlays for the offline build only."""
import json
from review_mail import mail


def adapt(html, here):
    samples = {k: mail(k) for k in ('cpu','memory','restart','heartbeat','recovery')}
    for k in ('cpu','recovery'):
        (here.parent / f'CloudDeploy-{k}-v2.html').write_text(samples[k], encoding='utf-8')

    def insert(marker, content, before=True):
        nonlocal html
        assert html.count(marker)==1, marker
        html=html.replace(marker,content+marker if before else marker+content)

    insert('>规则与分组</button>','''<span class="rvActions" style="margin-left:auto;display:flex;gap:6px"><button class="btn btn-s btn-sm" onclick="rev.mail()">邮件预览</button>
    <button class="btn btn-s btn-sm" onclick="rev.setup()">采集配置</button>
    <button class="btn btn-s btn-sm" onclick="rev.archive()">恢复后查日志</button></span>''',False)
    insert('<div class="ma-group-heading"><strong>${escH(group.name)}</strong>',
           '<span class="rvTag">动态聚合 · 单机计时</span>',False)
    insert('${monitorAlertsRecordMetricChip(record)}','''<small>${escH(record.source)} · ${record.status==='recovered'?'计时已重置':record.log||record.id==='a0'?'单机间隔 30 分钟':'单机间隔 10 分钟'}</small>''',False)
    html=html.replace('固定分组 · 随机器池采集范围自动更新','动态聚合 · 按大区展示 · 单机计时').replace('随大区配置自动包含全部机器','动态聚合 · 按大区展示 · 单机计时')
    insert('<button type="button" data-ma-rule-section="channels"', '''<button type="button" data-ma-rule-section="logs" aria-pressed="false" onclick="monitorAlertsRuleSection('logs')">采集异常日志</button>''')
    insert('<div data-ma-rule-panel="channels" hidden>', '<div data-ma-rule-panel="logs" hidden>${rev.settings(id)}</div>')
    insert('function monitorAlertsRuleKindUi(){', """document.querySelector('[data-ma-rule-section="logs"]').hidden=!['docker_service','swarm_restart'].includes(document.getElementById('ma-rule-type').value);
    """, False)
    html=html.replace('onclick="monitorAlertsSaveRule()">保存规则','onclick="rev.save()">保存演示配置')
    insert('<button type="button" data-ma-snapshot-view="deliveries"', '''${record.log?'<button type="button" data-ma-snapshot-view="logs" aria-pressed="false" onclick="monitorAlertsSelectSnapshotView(this)">异常日志</button>':''}''')
    insert('<div data-ma-snapshot-panel="resources">','${record.log?rev.logs(record):""}')
    html=html.replace("每个分组分别判断触发条件并独立计算重复通知间隔。","采集机器池、全部机器按大区展示，每台机器独立判断并计时，恢复后重置。自定义分组沿用原规则。").replace("name:'全部大区机器'","name:'全部机器'")
    insert("show('ma-rule-aggregate-wrap',!swarm&&!heartbeat&&!auto);","rev.sync();",False)
    html=html.replace('data-ma-rule-group value=', 'data-ma-rule-group onchange="monitorAlertsRuleKindUi()" value=')
    script=(here/'review.js').read_text(encoding='utf-8')
    head,tail=html.rsplit('</body>',1)
    html=head+('<style>'+(here/'review.css').read_text(encoding='utf-8')+'</style><script>const reviewMails='+json.dumps(samples,ensure_ascii=False)+';\n'+script+'</script>')+'</body>'+tail
    return html
