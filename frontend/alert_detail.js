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
function acDetailDiagnosis(record, snapshot) {
  const kind = acDetailKind(record);
  const nodes = snapshot?.nodes || [];
  const node = nodes[0] || record.machines?.[0] || {};
  const stats = node.stats || {};
  const value = record.value || node.alert_value || '—';
  const metric = record.metric || '触发指标';
  const name = acDetailNodeName(node);
  let left = '', right = '';
  if (['cpu','memory','disk','resource'].includes(kind)) {
    left += acDetailBlock(metric + ' · ' + name,
      '<div class="acd-trend" data-acd-trend data-id="' + acDetailEsc(record.id) + '" data-kind="' + kind +
      '" data-threshold="' + acDetailEsc(record.threshold) + '" data-metric="' + acDetailEsc(metric) +
      '"><p class="acd-muted">正在读取归档趋势</p></div>');
    if (kind === 'disk') {
      left += acDetailBlock('挂载点容量', acDetailTable(['挂载点','设备','使用率','总容量'], (node.mounts||[]).map(m=>
        [m.mount,m.filesystem||m.device,acDetailPct(m.used_pct),m.total_kb == null ? '' : m.total_kb + ' KiB'])));
      if (node.disk_top?.length) left += acDetailBlock('目录占用', acDetailTable(['目录','占用'],node.disk_top.map(d=>[d.path||d.name,d.used_kb == null?'':d.used_kb+' KiB'])));
      if (node.deleted_open?.file_count) left += acDetailBlock('已删除但仍被占用的文件', acDetailFacts([
        ['文件数',node.deleted_open.file_count],['占用',node.deleted_open.allocated_kb == null?'':node.deleted_open.allocated_kb+' KiB']
      ]));
      if (node.disk_top_pending || node.disk_top_error) left += '<p class="acd-notice">' + acDetailEsc(node.disk_top_error || '目录分析尚未完成') + '</p>';
    } else if (kind === 'cpu' || kind === 'memory') {
      const rows = kind === 'cpu' ? node.cpu_top || node.procs || [] : node.procs || [];
      left += acDetailBlock(kind === 'cpu' ? 'CPU 占用进程' : '内存占用进程', acDetailTable(['进程','PID','关联容器','CPU','内存','RSS'], rows.map(p=>
        [p.workload||p.name,p.pid,p.container_name||'—',acDetailPct(p.cpu),acDetailPct(p.mem),p.rss_kb == null?'':p.rss_kb+' KiB'])));
      if (kind === 'cpu') {
        const breakdown = [['用户',stats.cpu_user,'#537de1'],['系统',stats.cpu_sys,'#9bace4'],
          ['I/O 等待',stats.cpu_iowait,'#d39b47'],['Steal',stats.cpu_steal,'#8b73c9']].filter(([,v])=>v!=null&&Number.isFinite(Number(v)));
        if (breakdown.length) left += acDetailBlock('CPU 使用分解',
          '<div class="acd-segments">' + breakdown.map(([label,v,color])=>
            '<span style="width:'+Math.max(0,Math.min(100,Number(v)))+'%;background:'+color+'" title="'+acDetailEsc(label)+'"></span>').join('') +
          '</div><div class="acd-legend">' + breakdown.map(([label,v,color])=>
            '<span><i style="background:'+color+'"></i>'+acDetailEsc(label)+' '+acDetailPct(v)+'</span>').join('') + '</div>');
      } else if (node.container_stats?.length) {
        left += acDetailBlock('容器内存占用',acDetailTable(['容器','内存使用','容器内存占比'],
          node.container_stats.map(c=>[c.Name||c.Container,c.MemUsage,c.MemPerc])));
      }
    }
    right = acDetailBlock(kind === 'disk' ? '磁盘快照' : '节点快照', acDetailFacts([
      ['节点', name], ['IP 地址',node.ip], ['采样时间',node.sampled_at],
      ...(kind === 'cpu' ? [['CPU 核数',stats.cores],['系统负载',stats.load1??stats.load],['用户使用率',acDetailPct(stats.cpu_user)],['系统使用率',acDetailPct(stats.cpu_sys)],['I/O 等待',acDetailPct(stats.cpu_iowait)]] :
        kind === 'memory' ? [['总内存',stats.mem_total == null?'':stats.mem_total+' KiB'],['已用内存',stats.mem_used == null?'':stats.mem_used+' KiB'],['Swap 已用',stats.swap_used == null?'':stats.swap_used+' KiB']] :
        kind === 'disk' ? [['挂载点',node.mounts?.[0]?.mount],['设备',node.mounts?.[0]?.filesystem||node.mounts?.[0]?.device],['文件系统',node.mounts?.[0]?.type||node.mounts?.[0]?.fs],['Inode 使用率',acDetailPct(node.mounts?.[0]?.inode_pct)]] : [])
    ]));
  } else if (kind === 'service') {
    const evidence = snapshot?.service_evidence || {};
    const cluster = snapshot?.swarm || {};
    left = acDetailBlock('服务状态 · ' + (record.service || evidence.service || 'Docker'),
      acDetailFacts([['服务',record.service||evidence.service],['运行 / 期望',evidence.replicas_text||cluster.replicas_text||value],['镜像',evidence.image||cluster.image],['更新状态',evidence.update_state]]));
    const tasks = evidence.tasks || cluster.tasks || [];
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
  const affected = nodes.length && kind !== 'heartbeat' ? acDetailBlock('影响对象 · ' + nodes.length + ' 台',
    acDetailTable(['节点','IP 地址','触发值','阈值','状态'],nodes.map(n=>
      [acDetailNodeName(n),n.ip,n.alert_value??(nodes.length===1?record.value:null),n.alert_threshold??record.threshold,n.alert_status||(record.status==='recovered'?'恢复':'触发')]))) : '';
  const more = nodes.length > 1 && ['cpu','memory','disk','resource'].includes(kind) ?
    nodes.slice(1).map(n=>'<details class="acd-delivery"><summary><b>'+acDetailEsc(acDetailNodeName(n))+
      '</b><span>'+acDetailValue(n.alert_value)+'</span></summary>'+
      acDetailFacts([['IP 地址',n.ip],['采样时间',n.sampled_at],['CPU',acDetailPct(n.stats?.cpu)],
        ['内存',acDetailPct(n.stats?.mem)],['磁盘',acDetailPct(n.stats?.disk_pct)]])+
      (kind==='disk'?acDetailTable(['挂载点','使用率'],(n.mounts||[]).map(m=>[m.mount,acDetailPct(m.used_pct)])):
        acDetailTable(['进程','PID','关联容器','CPU','内存'],(kind==='cpu'?n.cpu_top||n.procs||[]:n.procs||[])
          .map(p=>[p.workload||p.name,p.pid,p.container_name||'—',acDetailPct(p.cpu),acDetailPct(p.mem)])))+'</details>').join('') : '';
  return affected + '<div class="acd-grid"><div class="acd-stack">' + left +
    (more?acDetailBlock('其他节点快照',more):'') + '</div><div class="acd-stack">' + right + '</div></div>';
}

function acDetailTime(value) {
  if (!value) return '—';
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
  if (['suppressed','maintenance'].includes(disposition.state)) {
    entries.push({at:disposition.at,title:disposition.state==='maintenance'?'维护窗口静默':'根因抑制',
      text:disposition.reason});
  }
  for (const item of record.actions || []) {
    const title = ({ack:'确认告警',mute:'静默告警',unmute:'解除静默'})[item.action] || '告警处置';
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
function acRenderDetail(record, snapshot=null, tab='diagnosis', restricted=false) {
  if (!record) return '<p class="acd-muted">告警记录不可用</p>';
  const id = acDetailEsc(record.id);
  const disposition = record.disposition?.state || 'open';
  const recovered = record.status === 'recovered';
  const level = ({critical:'紧急',important:'重要',normal:'一般'})[record.alert_level] || '一般';
  const state = recovered ? '已恢复' : ({muted:'静默中',acknowledged:'已确认',
    suppressed:'已抑制',maintenance:'维护静默'})[disposition] || '告警中';
  const allow = typeof canAct === 'function' && canAct('monitoralerts','update') &&
    (typeof acWrite !== 'function' || acWrite());
  const deleteAllowed = typeof canAct === 'function' && canAct('monitoralerts','delete') &&
    (typeof monitorAlertsCfg !== 'function' || !monitorAlertsCfg()?.shared_read_only);
  const tabs = [['diagnosis','告警诊断'],['timeline','事件时间线'],['notifications','通知记录'],['snapshot','快照数据']];
  if (!tabs.some(([key])=>key===tab)) tab = 'diagnosis';
  let content = '';
  if (tab === 'diagnosis') content = acDetailDiagnosis(record,snapshot);
  if (tab === 'timeline') content = acDetailTimeline(record,snapshot);
  if (tab === 'notifications') content = acDetailNotifications(record);
  if (tab === 'snapshot') content = acDetailBlock('归档快照', '<p class="acd-muted">' +
    (snapshot?'以下数据来自告警归档。':'此记录没有可用的详细快照。') + '</p>' +
    (snapshot?'<pre>' + acDetailEsc(JSON.stringify(snapshot,null,2)) + '</pre>':''));
  return '<div class="acd-detail"><div class="acd-toolbar"><button type="button" onclick="acBack()">← 返回列表</button>' +
    '<button type="button" data-id="' + id + '" onclick="acFullSnapshot(this.dataset.id)">完整快照</button></div>' +
    '<section class="acd-hero" data-level="' + acDetailEsc(record.alert_level||'normal') + '">' +
    '<div class="acd-hero-top"><div class="acd-tags" data-state="' + (recovered?'recovered':acDetailEsc(disposition)) + '"><span>' + level + '</span><span>' + state + '</span><span>' +
    acDetailEsc(record.metric || record.service || '告警') + '</span><small>' + id + '</small></div>' +
    '<div class="acd-actions">' + (allow && !recovered ? (disposition === 'muted' ?
      '<button type="button" data-id="' + id + '" onclick="acAction(\'unmute\',this.dataset.id)">解除静默</button>' :
      (disposition !== 'acknowledged'?'<button type="button" class="acd-primary" data-id="' + id + '" onclick="acAction(\'ack\',this.dataset.id)">确认告警</button>':'') +
      '<button type="button" data-id="' + id + '" onclick="acAction(\'mute\',this.dataset.id)">静默告警</button>') : '') +
    (allow?'<button type="button" data-id="' + id + '" data-note="' + acDetailEsc(record.note) +
      '" onclick="acDetailEditNote(this.dataset.id,this.dataset.note)">编辑备注</button>':'') +
    (deleteAllowed?'<button type="button" data-id="' + id + '" onclick="monitorAlertsDeleteRecord(this.dataset.id)">删除记录</button>':'') +
    '</div></div><h2>' + acDetailEsc(record.event||record.name||'监控告警') + '</h2><p class="acd-meta">' +
    acDetailEsc([record.group||record.region,record.service,record.machines?.length===1?acDetailNodeName(record.machines[0]):''].filter(Boolean).join(' · ')) +
    (record.first_at?' · 首次触发 ':recovered?' · 恢复时间 ':' · 触发时间 ') + acDetailTime(record.first_at||record.at) + '</p>' +
    (record.note?'<p class="acd-meta">备注 · '+acDetailEsc(record.note)+'</p>':'') + '<div class="acd-kpis">' +
    [['触发值',record.value],['告警阈值',record.threshold],['异常对象',(record.count||record.machines?.length)?(record.count||record.machines.length)+' 个':null],['持续时间',record.duration]]
      .map(([label,value])=>'<div><small>' + label + '</small><strong>' + acDetailValue(value) + '</strong></div>').join('') +
    '</div></section><nav class="acd-tabs" aria-label="告警详情">' + tabs.map(([key,label]) =>
      '<button type="button" aria-current="' + (key===tab?'page':'false') + '" data-id="' + id +
      '" data-tab="' + key + '" onclick="acOpen(this.dataset.id,this.dataset.tab)">' + label + '</button>').join('') +
    '</nav><div class="acd-content">' + (restricted?'<p class="acd-notice">部分机器明细超出当前账号访问范围。</p>':'') +
    (tab==='diagnosis'&&snapshot?'<div class="snapshot">归档快照 · '+acDetailTime(snapshot.event?.at||record.at)+'</div>':'') + content + '</div></div>';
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

function acDetailTrendChart(analysis, kind, threshold, metric) {
  const key = kind === 'cpu' ? (/load|负载/i.test(metric)?'load1':'cpu') :
    kind === 'memory' ? (/swap/i.test(metric)?'swap':'memory') : kind === 'disk'?'disk':'';
  const machine = (analysis.machines||[]).find(n=>(n.points||[]).some(p=>p[key]!=null||p[key+'_peak']!=null));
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
    const result=await opsmonApi('get_ops_alert_record',host.dataset.id,{mode:'analysis'});
    if (!current()) return;
    if (!result?.ok || !result.analysis) throw Error(result?.error||'归档趋势读取失败');
    host.innerHTML=acDetailTrendChart(result.analysis,host.dataset.kind,host.dataset.threshold,host.dataset.metric);
  } catch (error) {
    if (current()) {
      host.innerHTML='<p class="acd-muted">'+acDetailEsc(error.message||'归档趋势读取失败')+
        ' <button type="button" onclick="this.closest(\'[data-acd-trend]\').dataset.loading=\'\';acDetailHydrate()">重试</button></p>';
    }
  }
}
