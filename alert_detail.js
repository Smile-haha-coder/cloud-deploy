/* Alert detail views use archived data only. */
function acDetailEsc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  })[c]);
}
function acDetailValue(value) {
  return value == null || value === '' ? '—' : acDetailEsc(value);
}
function acDetailKind(record) {
  const metric = String(record.metric || '') + ' ' + String(record.event || '');
  if (record.kind === 'heartbeat') return 'heartbeat';
  if (['docker_service','swarm_restart'].includes(record.kind)) return 'service';
  if (/disk|磁盘|inode/i.test(metric)) return 'disk';
  if (/cpu|load|负载/i.test(metric)) return 'cpu';
  if (/mem|内存|swap|oom/i.test(metric)) return 'memory';
  return 'resource';
}
function acDetailBlock(title, body) {
  return '<section class="acd-block"><header>' + acDetailEsc(title) + '</header><div class="acd-pad">' + body + '</div></section>';
}
function acDetailFacts(items) {
  return '<dl class="acd-facts">' + items.filter(([,v]) => v != null && v !== '').map(([k,v]) =>
    '<div><dt>' + acDetailEsc(k) + '</dt><dd>' + acDetailValue(v) + '</dd></div>').join('') + '</dl>';
}
function acDetailTable(headers, rows) {
  if (!rows.length) return '<p class="acd-muted">暂无归档明细</p>';
  return '<div class="acd-table-wrap"><table><thead><tr>' + headers.map(h=>'<th>' + acDetailEsc(h) + '</th>').join('') +
    '</tr></thead><tbody>' + rows.map(row=>'<tr>' + row.map(v=>'<td>' + acDetailValue(v) + '</td>').join('') + '</tr>').join('') +
    '</tbody></table></div>';
}
function acDetailNodeName(n) {
  return n.node || n.role || n.region_label || n.region || '节点';
}
function acDetailPct(v) {
  return v == null || v === '' || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(1).replace(/\.0$/,'') + '%';
}
function acDetailDiagnosis(record, snapshot, selected=0) {
  const kind = acDetailKind(record);
  const nodes = snapshot?.nodes || [];
  const node = nodes[selected] || record.machines?.[selected] || {};
  const stats = node.stats || {};
  const value = node.alert_value ?? record.value ?? '—';
  const metric = record.metric || '触发指标';
  const name = acDetailNodeName(node);
  let left = '', right = '';
  if (['cpu','memory','disk','resource'].includes(kind)) {
    left += acDetailBlock(metric + ' · ' + name,
      '<div class="acd-trend" data-acd-trend data-id="' + acDetailEsc(record.id) + '" data-kind="' + kind +
      '" data-node="' + acDetailEsc(node.id || '') +
      '" data-threshold="' + acDetailEsc(record.threshold) + '" data-metric="' + acDetailEsc(metric) +
      '"><p class="acd-muted">正在读取归档趋势</p></div>');
    if (kind === 'disk') {
      if (node.disk_top?.length) left += acDetailBlock('目录占用', acDetailTable(['目录','占用'],node.disk_top.map(d=>[d.path||d.name,d.used_kb == null?'':d.used_kb+' KiB'])));
      if (node.deleted_open?.file_count) left += acDetailBlock('已删除但仍被占用的文件', acDetailFacts([
        ['文件数',node.deleted_open.file_count],['占用',node.deleted_open.allocated_kb == null?'':node.deleted_open.allocated_kb+' KiB']
      ]));
      if (node.disk_top_pending || node.disk_top_error) left += '<p class="acd-notice">' + acDetailEsc(node.disk_top_error || '目录分析尚未完成') + '</p>';
    } else if (kind === 'cpu') {
        const breakdown = [['用户',stats.cpu_user,'#537de1'],['系统',stats.cpu_sys,'#9bace4'],
          ['I/O 等待',stats.cpu_iowait,'#d39b47'],['Steal',stats.cpu_steal,'#8b73c9']].filter(([,v])=>v!=null&&Number.isFinite(Number(v)));
        if (breakdown.length) left += acDetailBlock('CPU 使用分解',
          '<div class="acd-segments">' + breakdown.map(([label,v,color])=>
            '<span style="width:'+Math.max(0,Math.min(100,Number(v)))+'%;background:'+color+'" title="'+acDetailEsc(label)+'"></span>').join('') +
          '</div><div class="acd-legend">' + breakdown.map(([label,v,color])=>
            '<span><i style="background:'+color+'"></i>'+acDetailEsc(label)+' '+acDetailPct(v)+'</span>').join('') + '</div>');
    }
  } else if (kind === 'service') {
    const evidence = snapshot?.service_evidence || {};
    const cluster = snapshot?.swarm || {};
    left = acDetailBlock('服务状态 · ' + (record.service || evidence.service || 'Docker'),
      acDetailFacts([['服务',record.service||evidence.service],['运行 / 期望',evidence.replicas_text||cluster.replicas_text||value],['镜像',evidence.image||cluster.image],['更新状态',evidence.update_state]]));
    const tasks = evidence.tasks?.length ? evidence.tasks : cluster.tasks || [];
    left += acDetailBlock('任务异常诊断', acDetailTable(['任务','节点','当前状态','期望状态','错误'],tasks.map(t=>
      [t.name||t.Name||t.id,t.node||t.Node,t.current||t.CurrentState,t.desired,t.error||t.Error])));
    const diagnostics = [...(nodes.filter(n=>n.diagnostics).map(n=>({node:acDetailNodeName(n),...n.diagnostics}))), ...(cluster.diagnostics||[])];
    if (diagnostics.length) right = acDetailBlock('故障信息', diagnostics.map(d=>'<p><b>' + acDetailValue(d.node) + '</b></p><pre>' +
      acDetailEsc([d.error,d.message,...(d.lines||[])].filter(Boolean).join('\n')) + '</pre>').join(''));
    if (evidence.containers?.length) left += acDetailBlock('关联容器', acDetailTable(['名称','节点','状态','错误'],evidence.containers.map(c=>
      [c.name,c.node,c.status||c.state,c.error])));
  } else {
    left = acDetailBlock('节点连接状态', acDetailTable(['节点','IP 地址','最后采样','状态'], (nodes.length?nodes:record.machines||[]).map(n=>
      [acDetailNodeName(n),n.ip,n.sampled_at,n.collection_error||n.alert_status||record.status])));
    right = acDetailBlock('连接诊断', acDetailFacts([['触发值',value],['超时阈值',record.threshold],['持续时间',record.duration],['采集错误',node.collection_error]]));
  }
  if(kind!=='service'&&node.diagnostics){
    const d=node.diagnostics;
    left+=acDetailBlock('Docker 故障诊断','<pre>'+acDetailEsc([d.error,d.message,...(d.lines||[])].filter(Boolean).join('\n'))+'</pre>');
  }
  if(record.evidence_id||record.evidence_missing)left+='<section class="acd-block acd-pad"><button type="button" data-id="'+acDetailEsc(record.id)+'" onclick="monitorAlertsIncident(this.parentElement,this.dataset.id)">查看异常日志</button><div data-ma-snapshot-panel="incident" aria-live="polite"></div></section>';
  right+=acDetailPanels(node,kind)+acDetailOther(node,kind,snapshot);
  return '<div class="acd-grid"><div class="acd-stack">' + left +
    '</div><div class="acd-stack">' + right + '</div></div>';
}

function acDetailTime(value) {
  if (!value) return '—';
  if (typeof value==='string'&&/^\d{10}(?:\.\d+)?$|^\d{13}$/.test(value)) value=Number(value);
  if (typeof value === 'number' && Number.isFinite(value)) {
    const d = new Date(value < 1e11 ? value * 1000 : value);
    if (!Number.isNaN(d.getTime())) return acDetailEsc(d.toLocaleString());
  }
  return acDetailEsc(value);
}
function acDetailTimeline(record, snapshot) {
  const entries = [{at:record.at, title:'首次触发', text:record.event || record.name}];
  if (snapshot) entries.push({at:snapshot.event?.at || record.at,title:'归档告警快照',text:'保存触发时的指标与关联对象'});
  const disposition = record.disposition || {};
  if (['suppressed','maintenance'].includes(disposition.state) &&
      !(record.actions||[]).some(a=>a.action===disposition.state && a.at===disposition.at)) {
    entries.push({at:disposition.at,title:disposition.state==='maintenance'?'维护窗口静默':'根因抑制',
      text:disposition.reason});
  }
  for (const item of record.actions || []) {
    const title = ({ack:'确认告警',mute:'静默告警',unmute:'解除静默',
      suppressed:'根因抑制',maintenance:'维护窗口静默'})[item.action] || '告警处置';
    entries.push({at:item.at,title,text:[item.actor,item.reason,
      item.action==='mute'&&item.until?'静默至 '+acDetailTime(item.until):''].filter(Boolean).join(' · ')});
  }
  for (const item of record.deliveries || []) {
    entries.push({at:item.at || item.sent_at,title:item.ok?'通知已发送':'通知发送失败',
      text:[item.channel_name||item.channel,item.account_name,item.error].filter(Boolean).join(' · ')});
  }
  if (record.status === 'recovered') entries.push({at:record.last_at,title:'已恢复',text:record.value});
  const timestamp = v => typeof v === 'number' ? (v<1e11?v*1000:v) : Date.parse(String(v||''));
  entries.sort((a,b)=>(Number.isFinite(timestamp(a.at))?timestamp(a.at):Infinity) -
    (Number.isFinite(timestamp(b.at))?timestamp(b.at):Infinity));
  return acDetailBlock('事件时间线', '<ol class="acd-timeline">' + entries.map(e =>
    '<li><strong>' + acDetailEsc(e.title) + '</strong><time>' + acDetailTime(e.at) + '</time><p>' + acDetailValue(e.text) + '</p></li>').join('') + '</ol>');
}
function acDetailNotifications(record) {
  const items = record.deliveries || [];
  return acDetailBlock('通知记录', items.length ? items.map(item =>
    '<details class="acd-delivery"><summary><b>' + acDetailValue(item.channel_name||item.channel) +
    '</b><span>' + acDetailValue(item.account_name) + '</span><strong data-ok="' + !!item.ok + '">' +
    (item.ok?'已发送':'发送失败') + '</strong></summary>' +
    (item.error?'<p class="acd-notice">' + acDetailEsc(item.error) + '</p>':'') +
    '<p>' + acDetailValue(item.title) + '</p><pre>' + acDetailEsc(item.body||'（无正文）') + '</pre></details>').join('') :
    '<p class="acd-muted">没有归档的通知发送结果</p>');
}
function acDetailMachines(record, snapshot) {
  const nodes = snapshot?.nodes?.length ? snapshot.nodes : record.machines || [];
  if (!nodes.length) return '';
  const groups = new Map();
  nodes.forEach((n,index)=>{
    const area=n.region_label || n.region || record.group || record.region || '大区';
    if (!groups.has(area)) groups.set(area,[]);
    groups.get(area).push({n,index});
  });
  return '<section class="acd-machines">' + Array.from(groups,([area,entries])=>
    '<div class="acd-area"><header><strong>' + acDetailEsc(area) + '</strong><small>' + entries.length + ' 台机器</small></header>' +
    entries.map(({n,index})=>'<button type="button" class="acd-machine" data-index="' + index +
      '" aria-pressed="' + (index===0) + '" onclick="acDetailSelectMachine(this)"><i>' + (index+1) + '</i><b>' +
      acDetailEsc(acDetailNodeName(n)) + '</b><code>' + acDetailValue(n.ip || n.current_ip) + '</code>' +
      (n.current_ip&&!n.ip?'<small>当前 IP</small>':'') + '<strong>' +
      acDetailValue(n.alert_value ?? (nodes.length===1?record.value:null)) + '</strong>'+acDetailResources(n,record)+'</button>').join('') + '</div>'
  ).join('') + '</section>';
}
function acDetailSelectMachine(button) {
  const root=button.closest('.acd-detail'), index=Number(button.dataset.index);
  if (!root || !Number.isInteger(index) || typeof ac==='undefined' || !ac.detail) return;
  const {item:record,snapshot}=ac.detail;
  const nodes=snapshot?.nodes?.length?snapshot.nodes:record?.machines||[];
  if (!record || index<0 || index>=nodes.length) return;
  root.querySelectorAll('.acd-machine').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  const panel=root.querySelector('.acd-diagnosis');
  if (panel) {
    panel.innerHTML=acDetailDiagnosis(record,snapshot,index);
    acDetailHydrate();
  }
}
function acDetailResources(node,record) {
  const s=node.stats||{}, root=node.mounts?.find(m=>m.mount==='/')||{};
  const ratio=(used,total)=>used!=null&&total>0?100*used/total:null;
  const capacity=(used,total)=>[used,total].map(x=>monitorAlertsSnapshotSize(x)).join(' / ');
  const interfaces=s.interfaces||[];
  const rate=(key,value)=>{
    if(value==null&&interfaces.length&&interfaces.every(i=>i[key]!=null))
      value=interfaces.reduce((sum,i)=>sum+Number(i[key]),0);
    return value!=null&&Number.isFinite(+value)?monFmtBytes(value):'—';
  };
  const sampled=node.sampled_at?((node.last_known?'最后有效采样 ':'采样 ')+acDetailTime(node.sampled_at)):'';
  const uptime=s.uptime!=null&&Number.isFinite(+s.uptime)?monFmtUptime(s.uptime):'—';
  const load=Array.isArray(s.load)?s.load.join(' / '):s.load??[s.load1,s.load5,s.load15].filter(v=>v!=null).join(' / ');
  const stamp='<span class="acd-meta-line">'+[['运行时间',uptime],['负载',load],['系统版本',s.os]].map(([label,value])=>
    '<span><small>'+label+'</small>'+acDetailValue(value)+'</span>').join('')+'</span>'+
    (sampled?'<span class="acd-stamp">'+sampled+'</span>':'');
  if(!node.stats&&!node.mounts?.length)return sampled?stamp:'';
  const du=s.disk_used??root.used_kb, dt=s.disk_total??root.total_kb;
  const cells=[
    ['CPU',acDetailPct(s.cpu),s.cores?s.cores+' 核':'—',/cpu/i],
    ['内存',acDetailPct(s.mem??ratio(s.mem_used,s.mem_total)),capacity(s.mem_used,s.mem_total),/mem|内存/i],
    ['磁盘',acDetailPct(s.disk_pct??root.used_pct??ratio(du,dt)),capacity(du,dt),/disk|磁盘/i],
    ['网络','↑ '+rate('tx_rate',s.net_tx_rate),'↓ '+rate('rx_rate',s.net_rx_rate),/net|网络|带宽/i],
    ['Swap',acDetailPct(ratio(s.swap_used,s.swap_total)),capacity(s.swap_used,s.swap_total),/swap/i]
  ];
  return '<span class="acd-resources">'+cells.map(([key,v,sub,re])=>
    '<span><small>'+key+'</small><b data-focus="'+re.test(record.metric||record.event)+'">'+acDetailEsc(v)+'</b><small>'+acDetailEsc(sub)+'</small></span>'
  ).join('')+'</span>'+stamp;
}
function acDetailContainers(node) {
  const metrics=node.container_stats||[], byKey=new Map(), matched=new Set();
  const keys=c=>[c.Names,c.Name,c.name,c.Container,c.ID,c.id].filter(Boolean).map(x=>String(x).replace(/^\//,''));
  for(const row of metrics)for(const k of keys(row))byKey.set(k,row);
  const rows=(node.containers||[]).map(c=>{
    const m=keys(c).map(k=>byKey.get(k)).find(Boolean);
    if(m)matched.add(m);
    return {...m,...c};
  });
  for(const m of metrics)if(!matched.has(m))rows.push(m);
  const extra=[['PIDs','进程'],['NetIO','网络 I/O'],['BlockIO','磁盘 I/O']].filter(([key])=>rows.some(c=>c[key]!=null));
  const data=rows.map(c=>{
    const name=c.Names||c.Name||c.name||(!/^[a-f0-9]{12,64}$/i.test(c.Container||'')?c.Container:'');
    const kb=typeof monitorAlertsDockerMemoryKb==='function'?monitorAlertsDockerMemoryKb(c.MemUsage):null;
    const share=kb!=null&&node.stats?.mem_total>0?acDetailPct(kb*100/node.stats.mem_total):null;
    const status=c.Status||c.status||[c.State||c.state,c.RunningFor].filter(Boolean).join(' · ');
    return [[name,c.Image||c.image].filter(Boolean).join('\n'),status,c.CPUPerc,c.MemUsage,c.MemPerc,share,...extra.map(([key])=>c[key])];
  });
  return (node.containers_at?'<small class="acd-sample-time">采样 '+acDetailTime(node.containers_at)+'</small>':'')+
    acDetailTable(['Docker 容器 · '+rows.length,'状态 / 时长','CPU','内存 / 限额','容器占比','系统占比',...extra.map(([,title])=>title)],data);
}
function acDetailProcesses(rows,key) {
  const cpu=key==='cpu';
  const sorted=[...rows].sort((a,b)=>(parseFloat(b[key])||0)-(parseFloat(a[key])||0));
  return acDetailTable(['进程','PID','关联容器',cpu?'CPU ↓':'内存 ↓',cpu?'内存':'CPU','RSS','用户'],sorted.map(p=>{
    const usage=acDetailPct(p.cpu)+(p.host_cpu!=null?' · 整机 '+acDetailPct(p.host_cpu):'');
    return [p.workload||p.name,p.pid,p.container_name||'—',cpu?usage:acDetailPct(p.mem),cpu?acDetailPct(p.mem):usage,
      p.rss_kb==null?'':monitorAlertsSnapshotSize(p.rss_kb),p.user];
  }));
}
function acDetailEvidence(title,views,active) {
  const buttons=views.map(([key,label])=>'<button type="button" data-evidence="'+key+
    '" aria-pressed="'+(key===active)+'" onclick="acDetailSwitchEvidence(this)">'+label+'</button>').join('');
  const panes=views.map(([key,label,body])=>'<div data-pane="'+key+'" aria-label="'+label+'"'+
    (key===active?'':' hidden')+'>'+body+'</div>').join('');
  return '<section class="acd-block acd-evidence"><div class="acd-evidence-tabs" role="group" aria-label="'+title+'">'+buttons+'</div>'+panes+'</section>';
}
function acDetailSwitchEvidence(button) {
  const group=button.closest('.acd-evidence');
  if(!group||button.getAttribute('aria-pressed')==='true')return;
  group.querySelectorAll('[data-evidence]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  group.querySelectorAll('[data-pane]').forEach(p=>p.hidden=p.dataset.pane!==button.dataset.evidence);
}
function acDetailPanels(node,kind) {
  const sample=node.cpu_sample;
  const cpu=sample?.status==='unavailable'?[]:node.cpu_top||[];
  const memory=node.procs||[];
  const hasDocker=node.containers?.length||node.container_stats?.length;
  let usage='',disk='';
  if(cpu.length||memory.length||sample||hasDocker||kind==='cpu'||kind==='memory'){
    const note=sample?.status==='unavailable'?'告警窗口内进程数据不可用':[
      sample?.seconds!=null?'采样 '+sample.seconds+' 秒':'',sample?.status==='partial'?'部分数据不可用':'',
      sample?.exited?sample.exited+' 个进程已退出':''].filter(Boolean).join(' · ');
    const active=kind==='cpu'?'cpu':kind==='memory'?'memory':kind==='service'&&hasDocker?'docker':memory.length?'memory':cpu.length?'cpu':'docker';
    usage=acDetailEvidence('资源占用',[
      ['memory','内存占用进程',acDetailProcesses(memory,'mem')],
      ['cpu','CPU 占用进程',(note?'<small class="acd-sample-time">'+acDetailEsc(note)+'</small>':'')+
        (sample?.status==='unavailable'?'':acDetailProcesses(cpu,'cpu'))],
      ['docker','容器占用',acDetailContainers(node)]
    ],active);
  }
  const mounts=node.mounts||[],logs=node.container_log_top||[],size=v=>monitorAlertsSnapshotSize(v);
  if(mounts.length||logs.length||kind==='disk'){
    disk=acDetailEvidence('磁盘分析',[
      ['mounts','磁盘挂载',acDetailTable(['挂载点','设备','类型','已用 / 总容量','使用率','inode'],mounts.map(m=>
        [m.mount,m.filesystem||m.device,m.type||m.fs,size(m.used_kb)+' / '+size(m.total_kb),acDetailPct(m.used_pct),acDetailPct(m.inode_pct)]))],
      ['logs','容器日志占用',acDetailTable(['容器','日志路径','占用 ↓'],[...logs].sort((a,b)=>(b.used_kb||0)-(a.used_kb||0)).map(c=>[c.name,c.path,size(c.used_kb)]))]
    ],mounts.length||!logs.length?'mounts':'logs');
  }
  return kind==='disk'?disk+usage:usage+disk;
}
function acDetailOther(node,kind,snapshot) {
  const s=node.stats||{}, size=v=>monitorAlertsSnapshotSize(v);
  let html='';
  const table=(title,cols,rows,map)=>{if(rows?.length)html+=acDetailBlock(title,acDetailTable(cols,rows.map(map)))};
  if(kind!=='disk')table('目录占用',['目录','占用'],node.disk_top,d=>[d.path||d.name,size(d.used_kb)]);
  table('网卡带宽',['网卡','链路','上行','下行','上行占比','下行占比'],s.interfaces,i=>{
    const pct=v=>v!=null&&i.speed_mbps>0?acDetailPct(v*800/i.speed_mbps/1e6):null;
    return [i.name,i.speed_mbps?i.speed_mbps+' Mbps':null,i.tx_rate==null?null:monFmtBytes(i.tx_rate),i.rx_rate==null?null:monFmtBytes(i.rx_rate),pct(i.tx_rate),pct(i.rx_rate)];
  });
  table('Swarm 节点',['节点','角色','可用性','状态'],snapshot?.swarm?.nodes,n=>
    [n.Hostname||n.hostname||n.Name||n.name,n.ManagerStatus||n.role,n.Availability||n.availability,n.Status||n.status]);
  const notes=[node.resources_at&&node.resources_at!==node.sampled_at&&'资源明细 '+acDetailTime(node.resources_at),
    node.disk_top_sampled_at&&'目录采样 '+acDetailTime(node.disk_top_sampled_at),node.details_trimmed&&'部分明细已截取',node.disk_top_timed_out&&'目录扫描超时',node.disk_top_limited&&'目录扫描范围受限',
    node.deleted_open?.partial&&'已删除文件扫描不完整',kind!=='heartbeat'&&node.collection_error].filter(Boolean);
  if(notes.length)html+='<p class="acd-notice">'+acDetailEsc(notes.join(' · '))+'</p>';
  return html;
}
function acDetailAnalysis(analysis,id) {
  const machines=analysis.machines||[];
  const index=id?machines.findIndex(n=>String(n.id)===id):machines.length===1?0:-1;
  return (analysis.pipelines||[]).map(p=>{
    const data=p.nodes?.[index], facts=[...(data?.facts||[]),...(p.cluster||[])];
    const gaps=data?.gaps||[];
    if(!facts.length&&!gaps.length)return '';
    return acDetailBlock(p.title||'告警分析',(facts.length?acDetailTable(['指标','记录值','来源'],facts.map(f=>[f.label,f.value,f.source])):'')+
      (gaps.length?'<p class="acd-muted">待核实 · '+acDetailEsc(gaps.join('、'))+'</p>':''));
  }).join('');
}
function acRenderDetail(record, snapshot=null, tab='diagnosis', restricted=false) {
  if (!record) return '<p class="acd-muted">告警记录不可用</p>';
  const id=acDetailEsc(record.id), disposition=record.disposition?.state || 'open';
  const recovered=record.status==='recovered';
  const level=({critical:'紧急',important:'重要',normal:'一般'})[record.alert_level]||'一般';
  const state=recovered?'已恢复':({muted:'静默中',acknowledged:'已确认',suppressed:'已抑制',maintenance:'维护静默'})[disposition]||'告警中';
  const allow=typeof canAct==='function' && canAct('monitoralerts','update') &&
    (typeof acWrite!=='function'||acWrite());
  const deleteAllowed=typeof canAct==='function' && canAct('monitoralerts','delete') &&
    (typeof monitorAlertsCfg!=='function'||!monitorAlertsCfg()?.shared_read_only);
  const tabs=[['diagnosis','诊断与快照'],['timeline','事件时间线'],['notifications','通知记录']];
  if (!tabs.some(([key])=>key===tab)) tab='diagnosis';
  const content=tab==='diagnosis'?'<div class="acd-diagnosis">'+acDetailDiagnosis(record,snapshot)+'</div>':
    tab==='timeline'?acDetailTimeline(record,snapshot):acDetailNotifications(record);
  const actions=(allow&&!recovered?(disposition==='muted'?
    '<button type="button" data-id="'+id+'" onclick="acAction(\'unmute\',this.dataset.id)">解除静默</button>':
    (disposition!=='acknowledged'?'<button type="button" class="acd-primary" data-id="'+id+'" onclick="acAction(\'ack\',this.dataset.id)">确认告警</button>':'')+
    '<button type="button" data-id="'+id+'" onclick="acAction(\'mute\',this.dataset.id)">静默告警</button>'):'')+
    (allow?'<button type="button" data-id="'+id+'" data-note="'+acDetailEsc(record.note)+'" onclick="acDetailEditNote(this.dataset.id,this.dataset.note)">编辑备注</button>':'')+
    (deleteAllowed?'<button type="button" data-id="'+id+'" onclick="monitorAlertsDeleteRecord(this.dataset.id)">删除记录</button>':'');
  return '<div class="acd-detail"><div class="acd-toolbar"><h2>告警详情</h2><small>'+id+'</small>'+
    '<button type="button" class="acd-close" onclick="acBack()">关闭 ×</button></div>'+
    '<section class="acd-hero" data-level="'+acDetailEsc(record.alert_level||'normal')+'">'+
    '<div class="acd-tags" data-state="'+(recovered?'recovered':acDetailEsc(disposition))+'"><span>'+level+'</span><span>'+state+'</span>'+
    '<small>'+acDetailTime(record.first_at||record.at)+'</small></div><h2>'+acDetailEsc(record.event||record.name||'监控告警')+'</h2>'+
    '<div class="acd-kpis">'+[['触发值',record.value],['阈值',record.threshold],['影响机器',(record.count||snapshot?.nodes?.length||record.machines?.length||'—')+' 台'],['持续时间',record.duration]]
      .map(([label,value])=>'<div><small>'+label+'</small><strong>'+acDetailValue(value)+'</strong></div>').join('')+
    '</div>'+(record.note?'<p class="acd-meta">备注 · '+acDetailEsc(record.note)+'</p>':'')+
    '<div class="acd-actions">'+actions+'</div></section>'+
    acDetailMachines(record,snapshot)+
    '<nav class="acd-tabs" aria-label="告警详情">'+tabs.map(([key,label])=>
      '<button type="button" aria-current="'+(key===tab?'page':'false')+'" data-id="'+id+'" data-tab="'+key+
      '" onclick="acOpen(this.dataset.id,this.dataset.tab)">'+label+'</button>').join('')+
    '</nav><div class="acd-content">'+(restricted?'<p class="acd-notice">部分机器明细超出当前账号访问范围。</p>':'')+content+'</div></div>';
}

async function acDetailEditNote(id, previous) {
  const user=getActiveUserId();
  const note=await cdpPrompt('为这条告警记录添加或修改备注',{title:'编辑告警备注',defaultValue:String(previous||''),placeholder:'备注内容'});
  if (note===null || user!==getActiveUserId()) return;
  try {
    const result=await opsmonApi('update_ops_alert_record',id,{note});
    if (!result?.ok) throw Error(result?.error||'备注保存失败');
    if (user!==getActiveUserId()) return;
    monitorAlertsHistoryInvalidate();
    await acOpen(id,'diagnosis',true);
  } catch (error) {
    if (user===getActiveUserId()) toast('err','备注保存失败',error.message);
  }
}

function acDetailTrendChart(analysis, kind, threshold, metric, nodeId='') {
  const key = kind === 'cpu' ? (/load|负载/i.test(metric)?'load1':'cpu') :
    kind === 'memory' ? (/swap/i.test(metric)?'swap':'memory') : kind === 'disk'?'disk':'';
  const machine = (analysis.machines||[]).find(n=>(!nodeId || String(n.id)===String(nodeId)) &&
    (n.points||[]).some(p=>p[key]!=null||p[key+'_peak']!=null));
  if (!key || !machine) return '<p class="acd-muted">没有该指标的归档趋势数据</p>';
  const points = (machine.points||[]).map(p=>({at:Number(p.at),v:p[key+'_peak']??p[key]}))
    .filter(p=>Number.isFinite(p.at)&&p.v!=null&&Number.isFinite(Number(p.v))).sort((a,b)=>a.at-b.at);
  if (!points.length) return '<p class="acd-muted">没有该指标的归档趋势数据</p>';
  const limit = Number(String(threshold||'').replace(/%$/,''));
  const hasLimit = threshold!=null && threshold!=='' && Number.isFinite(limit) && limit>=0;
  const top = key==='load1' ? Math.max(1, ...points.map(p=>Number(p.v)),hasLimit?limit:0)*1.1 : 100;
  const x0=46,x1=588,y0=14,y1=182,start=points[0].at,end=points[points.length-1].at;
  const x=t=>x0+(x1-x0)*(end===start?0.5:(t-start)/(end-start));
  const y=v=>y1-(y1-y0)*Math.max(0,Math.min(top,Number(v)))/top;
  const grid=Array.from({length:5},(_,i)=>{
    const v=top*i/4,yy=y(v);
    return '<line x1="'+x0+'" x2="'+x1+'" y1="'+yy+'" y2="'+yy+'" class="acd-gridline"/><text x="38" y="'+(yy+4)+'" text-anchor="end">'+
      (key==='load1'?v.toFixed(1):Math.round(v)+'%')+'</text>';
  }).join('');
  // Gaps in archived minutes must remain visible.
  let path='';
  points.forEach((p,i)=>{const prev=points[i-1];path+=(i&&p.at-prev.at<=90?' L':' M')+x(p.at).toFixed(1)+' '+y(p.v).toFixed(1);});
  const dots=points.map(p=>'<circle cx="'+x(p.at)+'" cy="'+y(p.v)+'" r="2.6"><title>'+
    acDetailTime(p.at)+' · '+acDetailEsc(p.v)+(key==='load1'?'':'%')+'</title></circle>').join('');
  const clock=t=>new Date(t<1e11?t*1000:t).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
  const color=kind==='disk'?'#d39b47':kind==='memory'?'#8b73c9':'#537de1';
  return '<svg viewBox="0 0 610 215" role="img" aria-label="归档指标趋势" style="color:'+color+'">'+grid+
    (hasLimit&&limit<=top?'<line x1="'+x0+'" x2="'+x1+'" y1="'+y(limit)+'" y2="'+y(limit)+'" class="acd-threshold"/>':'')+
    '<path d="'+path+'" class="acd-chartline"/>'+dots+
    '<text x="'+x0+'" y="204">'+acDetailEsc(clock(start))+'</text><text x="'+x1+'" y="204" text-anchor="end">'+acDetailEsc(clock(end))+'</text></svg>'+
    '<p class="acd-muted">'+acDetailEsc(acDetailNodeName(machine))+' · '+points.length+' 个归档区间'+
    (hasLimit?' · 阈值 '+acDetailEsc(threshold):'')+'</p>';
}
async function acDetailHydrate() {
  const host = document.querySelector('[data-acd-trend]');
  if (!host || host.dataset.loading) return;
  host.dataset.loading='true';
  const user = typeof getActiveUserId==='function'?getActiveUserId():null;
  const current = ()=>host.isConnected && (typeof getActiveUserId!=='function'||getActiveUserId()===user);
  try {
    const entry=typeof ac!=='undefined'&&ac.detail?.item?.id===host.dataset.id?ac.detail:null;
    const request=entry?.analysisRequest||opsmonApi('get_ops_alert_record',host.dataset.id,{mode:'analysis'});
    if(entry)entry.analysisRequest=request;
    const result=await request;
    if(entry&&!result?.analysis)delete entry.analysisRequest;
    if (!current()) return;
    if (!result?.ok || !result.analysis) throw Error(result?.error||'归档趋势读取失败');
    const chart=acDetailTrendChart(result.analysis,host.dataset.kind,host.dataset.threshold,host.dataset.metric,host.dataset.node);
    host.innerHTML=chart+acDetailAnalysis(result.analysis,host.dataset.node);
  } catch (error) {
    if(current()&&typeof ac!=='undefined'&&ac.detail?.item?.id===host.dataset.id)delete ac.detail.analysisRequest;
    if (current()) {
      host.innerHTML='<p class="acd-muted">'+acDetailEsc(error.message||'归档趋势读取失败')+
        ' <button type="button" onclick="this.closest(\'[data-acd-trend]\').dataset.loading=\'\';acDetailHydrate()">重试</button></p>';
    }
  }
}
