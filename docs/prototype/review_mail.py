"""Offline design samples. No live hosts or log data."""
from html import escape

CSS = """
*{box-sizing:border-box}body{margin:0;background:#eff3f8;color:#162842;font:14px/1.56 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:940px;margin:18px auto;background:white;border:1px solid #dbe3ed;border-radius:12px;overflow:hidden}
article{padding:0 30px 24px}header,footer{background:#162c48;color:white;padding:14px 30px}header b{font-size:17px;letter-spacing:-.4px}header span{float:right;color:#c3d8f7;font-size:12px;line-height:26px}
header i{background:#69daca;color:#102b48;font-style:normal;font-weight:bold;border-radius:6px;padding:3px 7px;margin-right:9px}
footer{color:#667890;background:#f6f9fc;font-size:12px}
h1,h2,p{margin:0}h1{font-size:23px;line-height:1.45;margin:8px 0 4px}h2{font-size:17px;margin:24px 0 10px}
h2 span{font-size:12px;font-weight:400;color:#667890;margin-left:12px}
small,.hint{font-size:12px;color:#63758e}.hint{margin-top:7px}
table{border-spacing:0;border-collapse:collapse;width:100%;font-size:13px;table-layout:fixed}
th,td{text-align:left;padding:9px 10px;vertical-align:middle;border-bottom:1px solid #e5ebf3;overflow-wrap:anywhere}
th{font-size:12px;color:#475d7b;background:#f2f6fb;font-weight:600}
td:first-child{font-weight:600}td small{display:block}td em{display:none;font-style:normal}
.hero{margin-top:22px;border-radius:9px;background:VARBG;color:#152641}
.hero td{padding:20px;border:none;font-weight:400}.hero td:last-child{text-align:right;width:33%}
.hero strong{display:block;font-size:36px;letter-spacing:-1px;color:VARCOLOR;line-height:1.15}
.hero b{font-size:12px;color:white;display:inline-block;background:VARCOLOR;border-radius:5px;padding:3px 9px}
.hero p{font-size:13px;color:#445773}.hero small{display:block;margin-top:5px}
.focus{color:VARCOLOR;font-weight:600}.system{padding:12px 0 13px;border-bottom:1px solid #e1e9f3;line-height:2;font-size:13px}.system span{display:inline-block;margin-right:20px}
.system small{display:inline;margin-right:6px}.meter{display:inline-block;height:7px;background:#e4eaf1;width:54%;border-radius:4px;overflow:hidden;margin-right:8px;vertical-align:2px}.meter i{height:100%;display:block;border-radius:4px}
.mono{font:12px/1.6 Consolas,monospace;color:#516580;overflow-wrap:anywhere}.high{color:#bd293b;font-weight:700}.warm{color:#b8580f;font-weight:600}
.advice{padding:12px 0 2px;color:#364f6f}.advice a{display:inline-block;margin:6px 0 2px;background:#1e58c8;color:white;border-radius:6px;padding:7px 14px;text-decoration:none}
@media(max-width:670px){
main{margin:0;border:none;border-radius:0}article{padding:0 14px 16px}header,footer{padding:12px 14px}header b{font-size:15px}header span{font-size:11px}.hero{margin-top:14px}
.hero td{display:block;width:100%!important;text-align:left!important;padding:13px 14px}.hero td:last-child{padding-top:0}.hero strong{font-size:30px}h1{font-size:20px}h2{font-size:16px;margin-top:18px}h2 span{display:block;margin:1px 0}
table:not(.hero) th,table:not(.hero) td{font-size:12px;padding:8px 4px}.meter{display:none}.res th:nth-child(1){width:20%!important}.res th:nth-child(2){width:16%!important}.res th:nth-child(3){width:23%!important}.res th:nth-child(4){width:41%!important}
.detail,.detail tbody{display:block}.detail thead{display:none}.detail tr{display:flex;flex-wrap:wrap;padding:8px 0;border-bottom:1px solid #dce6ef}.detail td{display:inline-block;width:33.33%;border:0;padding:3px 4px!important}.detail td:first-child{width:100%;background:#f3f6fb;font-size:13px;font-weight:bold}.detail td em{display:block;font-size:11px;color:#657790}.detail td.full{width:100%}.detail td.wide{width:50%}.system span{margin-right:10px}.system{line-height:1.8}.advice{font-size:13px}}
"""


def table(labels, widths, rows, cls='detail', spans=None):
    head=''.join(f'<th style="width:{w}%">{lab}</th>' for lab,w in zip(labels,widths))
    body=''
    for row in rows:
        body+='<tr>'
        for i,cell in enumerate(row):
            label=f'<em>{labels[i]}</em>' if i and cls=='detail' else ''
            body+=f'<td class="{(spans or {}).get(i,"")}">{label}{cell}</td>'
        body+='</tr>'
    return f'<table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def percent(n,bar=False):
    color='#c83344' if n>=90 else '#c36a13' if n>=70 else '#2371bd'
    meter=f'<span class="meter"><i style="width:{min(n,100)}%;background:{color}"></i></span>' if bar else ''
    return meter+f'<b style="color:{color}">{n:g}%</b>'


def mail(kind):
    recovery=kind=='recovery'
    service=kind in ('restart','recovery')
    at,title,number,delta,detail,advice={
        'cpu':('20:38:00','CPU 使用率过高','98.2%','高于阈值 8.2 个百分点','阈值 90%　·　已持续 2 分钟','先看 CPU 排行。cloud-app 进程和关联容器占用最高，可对照同一时段的应用日志。'),
        'memory':('20:40:00','内存使用率过高','94%','高于阈值 4 个百分点','阈值 90%　·　已持续 4 分钟','先核对进程常驻内存和容器上限。内存占用高本身不能证明发生了 OOM。'),
        'restart':('20:42:00','Docker 服务异常重启','3 次','过去 5 分钟','qc_cloud-app.1　·　最近退出码 137','事件日志已归档。退出码 137 可能与强制终止有关，需结合内核记录判断原因。'),
        'recovery':('20:48:00','Docker 服务已恢复','运行中','健康检查通过','qc_cloud-app.1　·　本次异常持续 6 分钟','服务已恢复，触发时的日志及快照仍可查看。归档将在 7 天后到期。'),
        'heartbeat':('20:45:00','采集心跳中断','3 分钟','未收到有效采样','最后有效采样 20:42:00　·　当前状态未知','先检查采集链路和主机可达性。下方为最后有效快照，不能据此确认宕机。')
    }[kind]
    cpu=98.2 if kind=='cpu' else 22.5 if recovery else 67.4
    mem=94 if kind in ('memory','heartbeat','restart') else 74
    stamp='20:42:00' if kind=='heartbeat' else at
    css=CSS.replace('VARCOLOR','#08735b' if recovery else '#be2c3f').replace('VARBG','#ebf9f3' if recovery else '#fff1f1')
    usage=table(['资源','使用率','总计','可用 / 速率 / 明细'],[17,24,17,42],[
        ['CPU',percent(cpu,True),'4 核',f'{cpu-5:.1f}% 用户 · 4% 系统 · 1% I/O 等待'],
        ['内存',percent(mem,True),'7.5 GB',f'可用 {7.5*(1-mem/100):.2f} GB'],
        ['Swap',percent(7,True),'4 GB','已用 287 MB'],
        ['磁盘 /',percent(71,True),'197 GB','可用 57 GB'],
        ['根目录 inode',percent(4,True),'1,024 万','可用 983 万'],
        ['网络入站',percent(14,True),'5 Mbps','↓ 82.2 KB/s · 0.67 Mbps'],
        ['网络出站',percent(10,True),'5 Mbps','↑ 61.14 KB/s · 0.50 Mbps']
    ],'res')
    processes=[
        ('455276','app',17.6 if recovery else 166.2,16.6,'java','qc_cloud-app.1','java -Xms512m -Xmx1024m -jar cloud-app.jar','1.24 GB'),
        ('2144377','app',10.1,14.1,'java','qc_cloud-boss.1','java -Xms512m -jar cloud-boss.jar','1.06 GB'),
        ('2998022','root',3.0,.8,'fluent-bit','fluent-bit','fluent-bit -c /etc/fluent-bit.conf','61 MB'),
        ('537355','root',1.2,.4,'agent','无关联 Docker','agent --mode monitor','31 MB'),
        ('244092','root',.8,.6,'dockerd','无关联 Docker','dockerd --containerd=/run/containerd.sock','46 MB')]
    rank='内存' if kind=='memory' else 'CPU'
    if kind=='memory':
        processes.sort(key=lambda row:row[3],reverse=True)
    top=table(['PID / 进程','用户','CPU','内存 / RSS','关联容器','命令摘要'],[14,8,10,13,21,34],
        [[f'{name}<small>{pid}</small>',user,percent(c),percent(m)+f'<small>{rss}</small>',cn,f'<span class="mono">{escape(cmd)}</span>'] for pid,user,c,m,name,cn,cmd,rss in processes],spans={4:'full',5:'full'})
    docker=table(['名称','镜像','运行时长','CPU','内存 / 限额','容器内存','系统占比'],[19,18,14,10,18,11,10],[
        ['qc_cloud-app.1','cloud-app-prod:3.6.3','6 分钟' if recovery else '4 天' if not service else '重启中',percent(17.6 if recovery else 166.2),'1.28 / 1.5 GiB',percent(85.3),'17%'],
        ['qc_cloud-boss.1','cloud-boss:2.1.0','6 天',percent(10.1),'1.06 / 1.5 GiB',percent(70.7),'14.1%'],
        ['fluent-bit','fluent-bit:3.1','4 周',percent(3),'61 / 256 MiB',percent(23.8),'0.8%'],
        ['qc_redis.1','redis:6.0','3 周',percent(.4),'56 / 2,048 MiB',percent(2.7),'0.7%']
    ],spans={1:'wide',2:'wide',4:'wide',5:'wide'})
    system=''.join(f'<span><small>{lab}</small>{val}</span>' for lab,val in [
        ('系统','Ubuntu 20.04.4 LTS'),('运行','43 周 4 天'),('CPU','Intel Xeon 8369B · 2.70 GHz'),('负载','3.84 / 2.51 / 1.26'),('进程','124'),('登录用户','2'),('TCP 连接','35')])
    link='<a href="CloudDeploy-prototype.html#archive">查看事件日志 ↗</a>' if service else '<a href="CloudDeploy-prototype.html#monitoralerts">打开告警记录 ↗</a>'
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{'已恢复' if recovery else '紧急'} · 中国大陆 / worker1 · {title} {number}</title><style>{css}</style>
<main><header><span>2026-12-14　{at} CST</span><i>CD</i><b>CloudDeploy</b></header>
<article><table class="hero" role="presentation"><tr><td><b>{'已恢复' if recovery else '紧急告警'}</b>　中国大陆 / worker1<h1>{title}</h1><p>{detail}</p></td>
<td><strong>{number}</strong><small class="focus">{delta}</small></td></tr></table>
<div class="advice">{advice}<br>{link}</div>
<h2>主机概览<span>中国大陆 · worker1　192.0.2.2　{'最后有效采样' if kind=='heartbeat' else '采样'} {stamp}</span></h2>
<div class="system">{system}</div><h2>资源使用<span>采样周期 5 秒</span></h2>{usage}
<div class="hint">网络占用按当前带宽与链路速率计算，eth0 链路速率来自云元数据。</div>
<h2>{rank} 占用 Top 5<span>命令参数已脱敏</span></h2>{top}
<p class="hint">进程 CPU 按单核计算，多线程进程可以超过 100%。RSS 为常驻内存。</p>
<h2>Docker 容器<span>按 CPU 使用率排序</span></h2>{docker}
</article><footer>采集机器池　·　按单机计时　·　{'本次事件已结束' if recovery else '同级重复提醒间隔 10 分钟'}　·　离线评审样例</footer></main></html>"""
