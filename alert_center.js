// Archive-backed alert center. View state is scoped to the signed-in user.
const ac = {user:null, category:'', detail:null, request:0, controls:null, saving:false, enteredView:null, controlsUser:null, controlsAt:0, controlsRequest:0, controlsPending:false, controlsAttemptAt:0};
const acLabels={open:['告警中','red'],acknowledged:['已确认','amber'],recovered:['已恢复','green'],muted:['静默中','slate'],maintenance:['维护静默','slate'],suppressed:['已抑制','slate']};
const acCategories={'':'全部',resource:'系统资源',docker:'Docker',swarm:'Docker Swarm',node:'节点断联'};
const acEl=id=>document.getElementById(id);
const acWrite=()=>canAct('monitoralerts','update')&&!monitorAlertsCfg()?.shared_read_only;
const acRecords=()=>monitorAlertsState.historyRecords||[];

const acBadge=([text,color])=>`<span class="badge bg-${color}"><i class="dot"></i>${escH(text)}</span>`;
const acOptions=(items,selected='')=>Object.entries(items).map(([k,v])=>`<option value="${escH(k)}" ${k===selected?'selected':''}>${escH(v)}</option>`).join('');
function acStats(items){
  return items.map(([name,value,hint,color,icon])=>`<div class="card metric"><div><div class="muted">${name}</div>
    <div class="statvalue ${color} num">${Number(value)||0}</div><div class="muted tiny">${hint}</div></div>
    <div class="micon bg-${color}">${workspaceIcon(icon)}</div></div>`).join('');
}
function acEnter(view){
  const user=getActiveUserId();
  if(ac.user!==user){
    ac.user=user;ac.category='';ac.controls=null;ac.detail=null;
    ac.enteredView=null;ac.controlsUser=null;ac.controlsAt=0;ac.controlsAttemptAt=0;ac.controlsPending=false;++ac.controlsRequest;
    for(const k of ['history','detail','policies','windows'])acEl('ma-panel-'+k).replaceChildren();
    monitorAlertsState.historyQuery='';
    monitorAlertsHistoryInvalidate();
  }
  // Runtime status refreshes also call this entry point. Keep the current
  // panel and its focused controls intact when the view has not changed.
  if(ac.enteredView===view){
    if(['policies','windows'].includes(view)&&!ac.controlsPending&&Date.now()-ac.controlsAttemptAt>=30000)void acLoadControls(view,true);
    return;
  }
  ac.enteredView=view;
  ++ac.controlsRequest;ac.controlsPending=false;
  if(view==='detail')return;
  clearTimeout(ac.timer);
  ++ac.request;
  acEl('ac-modal').replaceChildren();
  acEl('ma-panel-detail').replaceChildren();
  acEl('ma-panel-history').inert=false;
  ac.detail=null;
  if(view==='history'&&!acEl('ma-history-list')){
    const selects={region:{'':'全部大区'},kind:acCategories,level:{'':'全部等级',critical:'紧急',important:'重要',normal:'一般'},range:{'':'全部时间','24h':'近 24 小时','7d':'近 7 天','30d':'近 30 天'}};
    acEl('ma-panel-history').innerHTML=`<div class="ac-rail card">
      <h3>事件状态</h3><div id="ac-statuses"></div><h3>大区</h3><div id="ac-regions"></div>
      <input type="hidden" id="ma-history-status"></div>
      <div class="card ac-list">
        <form class="toolbar" onsubmit="event.preventDefault();monitorAlertsSearchHistory()">
          <div class="filters"><label class="search">${workspaceIcon('search')}<input type="search" placeholder="搜索告警、机器、IP" id="ma-history-query" aria-label="搜索告警" oninput="acSearch()"></label>
          ${Object.entries(selects).map(([k,v])=>`<select id="ma-history-${k}" aria-label="${k==='kind'?'全部类型':v['']}" onchange="monitorAlertsSearchHistory()">${acOptions(k==='kind'?{...v,'':'全部类型'}:v)}</select>`).join('')}
          <button type="button" class="btn link" onclick="monitorAlertsResetHistory()">重置</button></div>
          <button type="button" class="btn small ac-export" onclick="acExport(this)">${workspaceIcon('download')}导出</button>
        </form>
        <div class="toolbar ac-batch" hidden><span id="ac-selected" class="muted"></span><div class="actions" id="ac-batch-buttons"></div></div>
        <div class="tablewrap" id="ma-history-list"></div>
        <div class="ac-pager"><span id="ma-history-note" role="status"></span><select id="ma-history-page-size" aria-label="每页数量" onchange="monitorAlertsPageSizeChange(this.value)">${acOptions(Object.fromEntries([10,20,50,100].map(n=>[n,n+' / 页'])),String(monitorAlertsState.historyPageSize))}</select><div id="ma-history-pagination" class="pagination"></div></div>
      </div>`;
  }
  if(['policies','windows'].includes(view))void acLoadControls(view);
}
function acRefreshView(){
  const view=monitorAlertsState.view;
  if(view==='detail')return acOpen(ac.detail?.item?.id||ac.loadingId,ac.tab,true);
  if(view==='history'){monitorAlertsHistoryInvalidate();return monitorAlertsLoadHistory()}
  if(view==='windows'||view==='policies')return acLoadControls(view,true);
  return workspaceRefreshRuntime(false);
}
function acSearch(){
  clearTimeout(ac.timer);
  ac.timer=setTimeout(()=>{if(monitorAlertsState.view==='history')monitorAlertsSearchHistory()},280);
}
function acFilters(){
  const result={mode:'history_list',center:true,category:acEl('ma-history-kind')?.value||''};
  for(const k of ['region','level','status','range'])result[k]=acEl('ma-history-'+k)?.value||'';
  return result;
}
function acRestore(values){
  for(const k of ['query','region','level','status','range','kind']){
    const el=acEl('ma-history-'+k);if(el)el.value=values[k==='kind'?'category':k]||'';
  }
}
function acFilterBy(key,value){
  acEl('ma-history-'+key).value=value;
  monitorAlertsSearchHistory();
}
function acRail(result){
  const s=result.states||{},region=acEl('ma-history-region');
  const regions={'':'全部大区',...(region.value?{[region.value]:region.value}:{}),...result.regions};
  const options=acOptions(regions,region.value);
  if(region._acOptions!==options){region.innerHTML=options;region._acOptions=options}
  const states=[['','全部',Object.values(s).reduce((a,b)=>a+b,0),''],['open','待处理',s.open,'red'],['acknowledged','已确认',s.acknowledged,'amber'],['recovered','已恢复',s.recovered,'green'],['quiet','静默 / 抑制',(s.muted||0)+(s.maintenance||0)+(s.suppressed||0),'blue']];
  const railButton=(key,value,label,count,color='')=>`<button type="button" aria-pressed="${acEl('ma-history-'+key).value===value}" data-value="${escH(value)}" onclick="acFilterBy('${key}',this.dataset.value)"><span>${escH(label)}</span>${count==null?'':`<b class="${color}">${Number(count)}</b>`}</button>`;
  const updateRail=(id,html)=>{const el=acEl(id);if(el._acMarkup!==html){el.innerHTML=html;el._acMarkup=html}};
  updateRail('ac-statuses',states.map(args=>railButton('status',...args)).join(''));
  updateRail('ac-regions',Object.entries(regions).map(([key,label])=>railButton('region',key,label)).join(''));
}
function acMachineCell(r){
  const machines=r.machines||[],m=machines[0]||{};
  const region=[...new Set(machines.map(x=>x.region_label||x.region).filter(Boolean))].join('、')||r.region||r.group||'—';
  const names=machines.map(x=>x.node||x.role).filter(Boolean);
  const title=machines.length>1?machines.length+' 台机器':names[0]||r.service;
  const sub=machines.length>1?names.join('、'):m.ip||(m.current_ip?'当前 IP '+m.current_ip:r.service||'');
  return `<div class="ac-target">${escH([region,title].filter(Boolean).join(' · '))}</div><div class="eventsub" title="${escH(sub)}">${escH(sub||'—')}</div>`;
}
function acListSkeleton(){
  const titles=['告警事件','状态','大区 / 机器','触发值','阈值','首次触发','持续时间','操作'];
  const row=titles.map((_,i)=>'<td><i></i>'+([0,2,5].includes(i)?'<i></i>':'')+'</td>').join('');
  return '<table class="ac-loading-list" aria-label="正在读取告警记录" aria-busy="true"><thead><tr>'+
    titles.map(label=>'<th>'+label+'</th>').join('')+'</tr></thead><tbody>'+('<tr>'+row+'</tr>').repeat(12)+'</tbody></table>';
}
function acPaint(result){
  acRail(result);
  const writable=acWrite();
  const host=acEl('ma-history-list'),signature=JSON.stringify([writable,result.items||[]]);
  if(host._acRowsSignature===signature&&host.querySelector('table:not(.ac-loading-list)'))return;
  host._acRowsSignature=signature;
  const rows=(result.items||[]).map(r=>{
    const id=escH(String(r.id));
    const level={critical:['紧急','red'],important:['重要','amber']}[r.alert_level]||['一般','blue'];
    const state=r.state||(r.status==='recovered'?'recovered':'open');
    const name=escH(r.event||r.name||'监控告警');
    const at=String(r.first_at||r.at||'—').split(/[T ]/);
    return `<tr data-record="${id}" onclick="if(!event.target.closest('input,button,.ac-tick'))acOpen(this.dataset.record)">${writable?`<td class="ac-tick"><input type="checkbox" aria-label="选择 ${id}" data-ac-id="${id}" data-state="${escH(state)}" ${['open','acknowledged'].includes(state)?'':'disabled'} onchange="acSelected()"></td>`:''}
      <td class="ac-event"><button class="eventname" title="${name}" data-id="${id}" onclick="acOpen(this.dataset.id)"><i class="dot ${level[1]}" title="${level[0]}"></i>${name}</button>
      <div class="eventsub">${level[0]} · ${escH(acCategories[r.category]||r.kind||'')} · ${id}</div></td>
      <td>${acBadge(acLabels[state]||acLabels.open)}</td>
      <td class="ac-machine">${acMachineCell(r)}</td>
      <td><b class="num ${state==='recovered'?'green':'red'}">${escH(String(r.value??'—'))}</b></td>
      <td>${escH(String(r.threshold??'—'))}</td>
      <td>${escH(at[1]||at[0])}<div class="eventsub">${at[1]?escH(at[0]):''}</div></td>
      <td>${escH(String(r.duration||'—'))}</td>
      <td><button class="btn link" data-id="${id}" onclick="acOpen(this.dataset.id)">详情 →</button></td></tr>`;
  }).join('');
  acEl('ma-history-list').innerHTML=`<table><thead><tr>${writable?'<th class="ac-tick"><input type="checkbox" id="ac-all" aria-label="选择本页" onchange="acSelected(this.checked)"></th>':''}
    <th>告警事件</th><th>状态</th><th>大区 / 机器</th><th>触发值</th><th>阈值</th><th>首次触发</th><th>持续时间</th><th>操作</th></tr></thead>
    <tbody>${rows||`<tr><td colspan="${writable?9:8}" class="empty">没有匹配的告警事件</td></tr>`}</tbody></table>`;
  acSelected();
}
function acSelected(all){
  const inputs=Array.from(document.querySelectorAll('#ma-history-list [data-ac-id]:enabled'));
  if(all!==undefined)inputs.forEach(x=>x.checked=all);
  const selected=inputs.filter(x=>x.checked);
  const check=acEl('ac-all');
  if(check){
    check.disabled=!inputs.length;
    check.indeterminate=selected.length>0&&selected.length<inputs.length;
    check.checked=!!inputs.length&&inputs.length===selected.length;
  }
  acEl('ac-selected').parentElement.hidden=!selected.length;
  acEl('ac-selected').textContent=check?'已选 '+selected.length+' 条':'';
  acEl('ac-batch-buttons').innerHTML=check?`<button class="btn small" onclick="acAction('ack')" ${selected.length&&selected.every(x=>x.dataset.state==='open')?'':'disabled'}>批量确认</button>
    <button class="btn small" onclick="acAction('mute')" ${selected.length?'':'disabled'}>批量静默</button>`:'';
  return selected.map(x=>x.dataset.acId);
}
function acPagination(){
  const el=acEl('ma-history-pagination');if(!el)return;
  const {historyPage:p,historyPages:n}=monitorAlertsState;
  const btn=(label,d,disabled)=>`<button class="pagebtn ${!d?'active':''}" ${disabled?'disabled':''} onclick="monitorAlertsHistoryPage(${d})">${label}</button>`;
  el.innerHTML=btn('上一页',-1,p<=1)+Array.from({length:Math.min(3,n)},(_,i)=>Math.max(1,Math.min(n-2,p-1))+i).map(i=>btn(i,i-p,i===p)).join('')+btn('下一页',1,p>=n);
}
function acBack(){
  const focus=ac.invoker;
  monitorAlertsSetView('history',false);
  if(focus?.isConnected)focus.focus({preventScroll:true});
  ac.invoker=null;
}
function acDetailKeys(e){
  if(acEl('ac-modal')?.firstElementChild||document.querySelector('.mo.open'))return;
  if(e.key==='Escape'){e.stopPropagation();acBack();return}
  if(e.key!=='Tab')return;
  const buttons=Array.from(e.currentTarget.querySelectorAll('button:enabled,select:enabled,input:enabled,summary,a[href]')).filter(el=>el.getClientRects().length);
  const edge=e.shiftKey?buttons[0]:buttons.at(-1);
  if(document.activeElement===edge||!buttons.length){
    e.preventDefault();(e.shiftKey?buttons.at(-1):buttons[0])?.focus();
  }
}
async function acOpen(id,tab='diagnosis',force=false){
  if(!/^[A-Za-z0-9_-]{1,160}$/.test(String(id||'')))return;
  const user=getActiveUserId(),layer=acEl('ma-panel-detail');
  if(monitorAlertsState.view!=='detail'){
    ac.invoker=document.activeElement;
    monitorAlertsSetView('detail',false);
    layer.innerHTML='<div class="ac-sheet" role="dialog" aria-modal="true" aria-label="告警详情" tabindex="-1"></div>';
    layer.onclick=e=>{if(e.target===layer)acBack()};
    layer.onkeydown=acDetailKeys;
    acEl('ma-panel-history').inert=true;
  }
  ac.tab=tab;ac.loadingId=id;
  const token=++ac.request,host=layer.firstElementChild;
  if(!host)return;
  if(force||ac.detail?.item?.id!==id||ac.user!==user){
    ac.detail=null;
    host.innerHTML='<button class="btn" onclick="acBack()">关闭 ×</button><div class="ac-detail-loading" aria-label="正在读取快照"><i></i><i></i><i></i></div>';
    host.focus({preventScroll:true});
    const result=await opsmonApi('get_ops_alert_record',id);
    if(token!==ac.request||user!==getActiveUserId())return;
    if(!result?.ok||!result.item){
      host.innerHTML=`<button class="btn" onclick="acBack()">关闭 ×</button><div class="empty">${escH(result?.error||'快照读取失败')}</div>`;return;
    }
    ac.detail=result;host.scrollTop=0;
  }
  const event=acRecords().find(r=>r.id===id||r.archives?.some(x=>x.id===id));
  const archives=event?.archives;
  const attachIP=m=>{
    if(m.ip)return m;
    const found=event?.machines?.find(x=>x.region===m.region&&x.role===m.role&&(!m.id||m.id===x.id));
    return found?.current_ip?{...m,current_ip:found.current_ip}:m;
  };
  const {item,snapshot,details_restricted}=ac.detail;
  const data={...item,first_at:event?.first_at,machines:(item.machines||[]).map(attachIP)};
  const snap=snapshot?{...snapshot,nodes:(snapshot.nodes||[]).map(attachIP)}:null;
  ac.detail.item=data;
  ac.detail.snapshot=snap;
  host.innerHTML=acRenderDetail(data,snap,tab,details_restricted);
  const close=host.querySelector('.acd-toolbar .acd-close');
  if(archives?.length){
    const choices=Object.fromEntries(archives.map(r=>[r.id,(r.status==='recovered'?'恢复':'触发')+' · '+r.at]));
    close?.insertAdjacentHTML('beforebegin',`<select aria-label="事件快照" onchange="acOpen(this.value)">${acOptions(choices,id)}</select>`);
    if(archives[0].id!==id)host.querySelector('.acd-actions')?.remove();
  }else if(acRecords().length>1){
    const choices=Object.fromEntries(acRecords().map(r=>[r.id,r.event||r.name||r.id]));
    if(choices[id])close?.insertAdjacentHTML('beforebegin',`<select aria-label="切换告警" onchange="acOpen(this.value)">${acOptions(choices,id)}</select>`);
  }
  host.focus({preventScroll:true});
  if(tab==='diagnosis'&&typeof acDetailHydrate==='function')void acDetailHydrate();
}
function acHelp(view){
  const help=view==='windows'
    ?'在指定时间内暂停所选机器和规则的通知，继续采集并保留告警记录。多机告警只有全部受影响机器都在维护范围内才会静默。'
    :'根因规则触发时，暂停同一机器上指定关联规则的通知。告警记录仍会保留。';
  const example=view==='windows'
    ?'例如，16:00 至 17:00 扩容数据盘，只静默该机器的磁盘告警。'
    :'例如，节点断联时，保留断联通知，抑制由此引起的 Docker 和 Swarm 采集失败通知。';
  return `<button class="ac-info" type="button" aria-label="用途说明" popovertarget="ac-help-${view}" onclick="acHelpPosition(this)">i</button>
    <div class="ac-help" id="ac-help-${view}" popover><h3>${view==='windows'?'维护窗口':'告警抑制'}</h3><p>${help}</p><p>${example}</p></div>`;
}
function acHelpPosition(button){
  const rect=button.getBoundingClientRect(),box=acEl(button.getAttribute('popovertarget'));
  box.style.left=Math.max(10,Math.min(rect.left,innerWidth-370))+'px';
  box.style.top=Math.max(8,Math.min(rect.bottom+9,innerHeight-235))+'px';
}
async function acExport(btn){
  const user=getActiveUserId(),filters=acFilters(),query=monitorAlertsState.historyQuery;
  btn.disabled=true;
  try{
    const output=[['ID','告警事件','等级','状态','影响范围','触发值','阈值','首次触发','持续时间']];
    let pages=1;
    for(let page=1;page<=pages;page++){
      const res=await opsmonApi('list_ops_alert_records',page,100,query,filters);
      if(user!==getActiveUserId())return;
      if(!res?.ok)throw Error(res?.error||'读取失败');
      if(page===1)pages=res.pages;
      for(const r of res.items)output.push([r.id,r.event||r.name,opsmonAlertLevelLabel(r.alert_level),acLabels[r.state]?.[0],acTarget(r),r.value,r.threshold,r.first_at||r.at,r.duration]);
    }
    const csv=output.map(row=>row.map(v=>'"'+String(v??'').replace(/^[\s]*[=+@-]/,"'$&").replaceAll('"','""')+'"').join(',')).join('\r\n');
    const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));a.download='告警记录.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
  }catch(e){toast('err','导出失败',e.message)}finally{btn.disabled=false}
}

function acDrawer(title,html,submit,label='保存'){
  const host=acEl('ac-modal');
  host.innerHTML=`<div class="overlay"><form class="drawer" role="dialog" aria-modal="true" aria-label="${title}">
    <div class="drawerhead"><h2>${title}</h2><button class="btn small" type="button" aria-label="关闭" onclick="acEl('ac-modal').replaceChildren()">×</button></div>
    <div class="drawerbody">${html}</div><div class="drawerfoot"><span role="alert" class="red"></span><button class="btn" type="button" onclick="acEl('ac-modal').replaceChildren()">取消</button><button class="btn primary">${label}</button></div></form></div>`;
  const form=host.querySelector('form'),user=getActiveUserId();
  form.querySelector('input,select,textarea')?.focus();
  form.onkeydown=e=>{if(e.key==='Escape')host.replaceChildren()};
  form.onsubmit=async e=>{
    e.preventDefault();if(getActiveUserId()!==user||ac.saving)return;
    const btn=form.querySelector('.primary');btn.disabled=true;
    try{await submit(new FormData(form));if(form.isConnected)host.replaceChildren()}
    catch(err){form.querySelector('[role=alert]').textContent=err.message}
    finally{btn.disabled=false}
  };
}
async function acAction(action,id){
  if(!acWrite()||ac.saving)return;
  const ids=id?[id]:acSelected(),user=getActiveUserId();
  if(!ids.length)return;
  async function run(form){
    ac.saving=true;
    try{
      const change={action,...(form?Object.fromEntries(form):{})};
      const result=await opsmonApi('update_ops_alert_record',id||ids,change);
      if(user!==getActiveUserId())return;
      if(!result?.ok)throw Error(result?.error||'操作失败');
      monitorAlertsHistoryInvalidate();
      if(id&&monitorAlertsState.view==='detail'&&ac.detail?.item.id===id)await acOpen(id,'diagnosis',true);
      else monitorAlertsRenderHistory();
    }finally{ac.saving=false}
  }
  if(action==='mute')return acDrawer('静默告警',`<div class="notice">静默 ${ids.length} 条告警，继续记录监控和恢复情况。</div>
    <label>静默时长<select name="minutes">${acOptions({15:'15 分钟',30:'30 分钟',60:'1 小时',240:'4 小时',1440:'24 小时'},'60')}</select></label>
    <label>原因<textarea name="reason" required maxlength="500"></textarea></label>`,run,'确认静默');
  try{await run()}catch(e){toast('err','告警处置失败',e.message)}
}
async function acLoadControls(view,force=false){
  const user=getActiveUserId(),panel=acEl('ma-panel-'+view);
  if(!panel)return;
  const cached=ac.controls&&ac.controlsUser===user;
  if(cached&&!force&&Date.now()-ac.controlsAt<30000){
    panel._acControlsSignature=null;acShowControls(view);return;
  }
  const token=++ac.controlsRequest;
  ac.controlsPending=true;ac.controlsAttemptAt=Date.now();
  const current=()=>user===getActiveUserId()&&token===ac.controlsRequest&&monitorAlertsState.view===view;
  // Keep the previous table visible while refreshing, including on errors.
  if(!panel.firstElementChild) {
    if(cached)acShowControls(view);
    else panel.innerHTML='<div class="ma-empty" role="status">正在读取…</div>';
  }
  try{
    const [res,stats]=await Promise.all([opsmonApi('get_ops_alert_controls',user),opsmonApi('list_ops_alert_records',1,1,'',{mode:'history_list',center:true})]);
    if(!current())return;
    if(!res?.ok)throw Error(res?.error||'读取失败');
    const counts=stats?.states||{};
    const now=Date.now();
    const phases=view==='windows'?(res.windows||[]).map(r=>!r.enabled?0:r.end<=now?3:r.start>now?1:2):[];
    const signature=JSON.stringify([res[view],counts,acWrite(),phases]);
    ac.controls=res;ac.controlsUser=user;ac.controlsAt=Date.now();ac.counts=counts;
    if(panel._acControlsSignature!==signature||!panel.querySelector('.heading')){
      acShowControls(view);panel._acControlsSignature=signature;
    }
    panel.querySelector('.ac-controls-error')?.remove();
  }catch(error){
    if(!current())return;
    const message=escH(error?.message||'读取失败');
    if(!panel.querySelector('.heading'))panel.innerHTML=`<div class="empty">${message}</div>`;
    else{
      panel.querySelector('.ac-controls-error')?.remove();
      panel.insertAdjacentHTML('afterbegin',`<div class="ac-controls-error" role="status">刷新失败 · ${message}</div>`);
    }
  }finally{if(token===ac.controlsRequest)ac.controlsPending=false}
}
function acScopeChoices(){
  const rules=Object.fromEntries((monitorAlertsCfg()?.rules||[]).map(r=>[r.id,r.name||r.id]));
  const machines=Object.fromEntries(monitorAlertsMachines().map(m=>[m.id||m.region+':'+m.source.role,m.region+' / '+m.label]));
  return {rules,machines};
}
function acShowControls(view){
  const isPlan=view==='windows',rows=ac.controls[view],now=Date.now(),write=acWrite();
  const title=isPlan?'维护窗口':'告警抑制', create=isPlan?'维护窗口':'抑制策略';
  const {rules,machines}=acScopeChoices();
  const names=(ids,map,all)=>ids.length?ids.map(id=>map[id]||id).join('、'):all;
  const phase=r=>!r.enabled?['已停用','slate']:r.end<=now?['已结束','slate']:r.start>now?['待生效','amber']:['生效中','green'];
  const date=ms=>nodeBoardHistoryWallTime(ms).slice(0,16).replace('T',' ');
  const body=rows.map((r,i)=>{
    const cells=isPlan?`<td class="wrap">${escH(names(r.machine_ids,machines,'全部节点'))}<div class="eventsub">${escH(names(r.rule_ids,rules,'全部规则'))}</div></td><td>${date(r.start)}<div class="eventsub">至 ${date(r.end)}</div></td><td>${acBadge(phase(r))}</td>`:
      `<td>${escH(rules[r.source_rule_id]||r.source_rule_id)}</td><td>${escH(rules[r.target_rule_id]||r.target_rule_id)}</td><td>同一节点</td>`;
    return `<tr><td class="strong">${escH(r.name)}<div class="eventsub">${escH(r.reason||'')}</div></td>${cells}
      <td><button role="switch" aria-checked="${!!r.enabled}" aria-label="启用 ${escH(r.name)}" class="switch ${r.enabled?'on':''}" ${write?'':'disabled'} onclick="acChange(${i},'toggle')"></button></td>
      ${write?`<td><button class="btn link" onclick="acEdit(${i})">编辑</button><button class="btn small danger" onclick="acChange(${i},'delete')">删除</button></td>`:''}</tr>`;
  }).join('');
  const stats=isPlan?[['维护窗口',rows.length,'全部计划','blue','clock'],['生效中',rows.filter(r=>phase(r)[0]==='生效中').length,'正在静默匹配告警','green','shield'],['待生效',rows.filter(r=>phase(r)[0]==='待生效').length,'后续维护计划','amber','clock'],['维护静默',ac.counts.maintenance,'保留告警与恢复记录','slate','bell']]:
    [['抑制策略',rows.length,'关联根因的判定规则','blue','shield'],['已启用',rows.filter(r=>r.enabled).length,'参与匹配评估','green','check'],['根因抑制',ac.counts.suppressed,'保留原始异常记录','slate','link'],['人工静默',ac.counts.muted,'暂停重复通知','amber','clock']];
  acEl('ma-panel-'+view).innerHTML=`<div class="heading"><h1>${title} ${acHelp(view)}</h1>${write?`<button class="btn primary" onclick="acEdit()">＋ 新建${create}</button>`:''}</div>
    <div class="grid stats">${acStats(stats)}</div>

    <div class="card"><div class="cardhead"><h2>${isPlan?'维护计划':'抑制策略'}</h2></div><div class="tablewrap"><table><thead><tr>
    ${isPlan?'<th>名称 / 原因</th><th>范围</th><th>时间窗口</th><th>状态</th>':'<th>策略名称</th><th>根因规则</th><th>被抑制规则</th><th>匹配维度</th>'}<th>启用</th>${write?'<th>操作</th>':''}</tr></thead>
    <tbody>${body||`<tr><td colspan="6" class="empty">暂无${create}</td></tr>`}</tbody></table></div></div>`;
}
async function acSaveControls(view,rows){
  if(ac.saving||!acWrite())throw Error('暂时无法保存');
  const user=getActiveUserId(),{windows,policies}=ac.controls;
  ac.saving=true;
  try{
    const res=await opsmonApi('save_ops_alert_controls',{windows,policies,[view]:rows},user);
    if(user!==getActiveUserId())return;
    if(!res?.ok)throw Error(res?.error||'保存失败');
    ++ac.controlsRequest;ac.controlsPending=false;
    ac.controls=res;ac.controlsUser=user;ac.controlsAt=Date.now();
    acEl('ma-panel-'+view)._acControlsSignature=null;
    if(view===monitorAlertsState.view)acShowControls(view)
  }finally{ac.saving=false}
}
async function acChange(index,op){
  const view=monitorAlertsState.view,rows=ac.controls[view].slice(),user=getActiveUserId();
  if(op==='delete'){
    if(!await cdpConfirm('删除「'+rows[index].name+'」？',{title:'删除配置',danger:true})||user!==getActiveUserId())return;
    rows.splice(index,1);
  }else rows[index]={...rows[index],enabled:!rows[index].enabled};
  try{await acSaveControls(view,rows)}catch(e){toast('err','保存失败',e.message)}
}
function acEdit(index=-1){
  const view=monitorAlertsState.view,plan=view==='windows',rows=ac.controls[view].slice(),r=rows[index]||{enabled:true};
  const {rules,machines}=acScopeChoices();
  const when=ms=>nodeBoardHistoryWallTime(ms).slice(0,16);
  const scope=(key,label,options)=>{
    const selected=r[key]||[];
    return `<fieldset><legend>${label}（不选则全部）</legend>${Object.entries({...Object.fromEntries(selected.map(id=>[id,id])),...options}).map(([id,name])=>`<label><input type="checkbox" name="${key}" value="${escH(id)}" ${selected.includes(id)?'checked':''}>${escH(name)}</label>`).join('')}</fieldset>`;
  };
  const fields=plan?`<div class="formgrid"><label>开始时间（UTC+8）<input required type="datetime-local" name="start" value="${when(r.start||Date.now())}"></label><label>结束时间（UTC+8）<input required type="datetime-local" name="end" value="${when(r.end||Date.now()+3600000)}"></label></div>
    <p class="muted">多节点告警仅在全部受影响节点都属于维护范围时静默。</p>
    ${scope('machine_ids','节点',machines)}${scope('rule_ids','告警规则',rules)}<label>维护原因<textarea name="reason" required maxlength="500">${escH(r.reason||'')}</textarea></label>`:
    `<label>根因规则<select required name="source_rule_id">${acOptions({'':'请选择',...rules},r.source_rule_id)}</select></label><label>被抑制规则<select required name="target_rule_id">${acOptions({'':'请选择',...rules},r.target_rule_id)}</select></label>`;
  acDrawer((index<0?'新建':'编辑')+(plan?'维护窗口':'抑制策略'),`<label>名称<input name="name" required maxlength="100" value="${escH(r.name||'')}"></label>${fields}`,async form=>{
    const item={...r,...Object.fromEntries(form)};
    if(plan){
      for(const k of ['start','end'])item[k]=Date.parse(form.get(k)+':00+08:00');
      for(const k of ['machine_ids','rule_ids'])item[k]=form.getAll(k);
    }
    const updated=rows.slice();updated[index<0?rows.length:index]=item;
    await acSaveControls(view,updated);
  });
}
