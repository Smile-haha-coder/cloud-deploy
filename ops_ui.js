'use strict';

// Terminal tabs and background SSH transports have independent lifecycles.
const opsConnections=new Map(),opsInputs=new Map();
const opsManagedConnections=new Map();
const opsConnectionFailures=new Map();
const opsOverviewSamples=new WeakMap();
function opsOn(name,...args){return `onclick="${escH(name+'('+args.map(v=>JSON.stringify(v)).join(',')+')')}"`}
async function opsPool(items,limit,fn){
  let index=0;
  await Promise.all(Array.from({length:Math.min(limit,items.length)},async()=>{
    while(index<items.length){const item=items[index++];await fn(item)}
  }));
}
async function opsJoinConnection(key,loader,activate){
  const initialTab=activate?monActiveTabId:null;
  let promise=opsConnections.get(key);
  if(!promise){
    promise=Promise.resolve().then(loader);opsConnections.set(key,promise);
    promise.finally(()=>{if(opsConnections.get(key)===promise)opsConnections.delete(key)}).catch(()=>{});
  }
  const id=await promise;
  // The loader selects its tab immediately. Never interrupt a subsequent tab switch.
  if(activate&&id&&monTabs[id]?.connected&&monActiveTabId===initialTab&&id!==initialTab)monSetActiveTab(id);
  return id;
}
async function monConnectMach(id,reuse,opts){
  const pickerId=!opts?.background&&typeof monResolvePickerTabId==='function'?monResolvePickerTabId():null;
  const activate=opts?.activate!==false||!!pickerId,connectOpts={...(opts||{}),activate};
  // An explicit new terminal owns its picker even during another connection to this host.
  const key=opsUser()+':machine:'+id+(opts?.forceNew&&reuse?':tab:'+reuse:'');
  const result=await opsJoinConnection(key,()=>monConnectMachRaw(id,reuse,connectOpts),activate);
  if(pickerId&&result&&pickerId!==result&&monTabs[pickerId]?.mode==='picker')monCloseTab(pickerId);
  return result;
}
async function monConnectDirect(id,reuse,opts){
  const pickerId=!opts?.background&&typeof monResolvePickerTabId==='function'?monResolvePickerTabId():null;
  const activate=opts?.activate!==false||!!pickerId,connectOpts={...(opts||{}),activate};
  const result=await opsJoinConnection(opsUser()+':host:'+id,()=>monConnectDirectRaw(id,reuse,connectOpts),activate);
  if(pickerId&&result&&pickerId!==result&&monTabs[pickerId]?.mode==='picker')monCloseTab(pickerId);
  return result;
}
function opsConnectionSlot(key,lane='resources',user=opsUser()){
  return JSON.stringify([user,lane,key]);
}
function opsManagedConnectionLive(connection){
  return connection?.connected&&Date.now()-connection.usedAt<28*60*1000;
}
function opsTargetTab(key){
  const node=nodeBoardCatalog().find(item=>item.key===key);
  if(!node)return null;
  const source=node.source;
  const base=node.kind==='machine'
    ?{machineId:node.id,machine:source,connType:isMchDirect(source)?'rgn-direct':'bastion'}
    :{hostId:node.id,directHost:source,connType:'direct'};
  return {id:node.key,...base,...opsManagedConnections.get(opsConnectionSlot(node.key))};
}
function opsLookupTab(id){
  if(!id)return null;
  if(monTabs[id])return monTabs[id];
  if(id.startsWith('m:')||id.startsWith('h:'))return opsTargetTab(id);
  return [...opsManagedConnections.values()].find(tab=>tab.user===opsUser()&&tab.id===id)||null;
}
function opsManagedMachine(id,lane='swarm'){
  return opsManagedConnections.get(opsConnectionSlot('m:'+id,lane))||null;
}
async function opsEnsureNode(node,interactive=false,{lane='resources',fresh=false,retry=false}={}){
  const user=opsUser(),key=(node.kind==='machine'?'m:':'h:')+node.id;
  const slot=opsConnectionSlot(key,lane,user);
  const pendingKey='background:'+slot;
  const pending=opsConnections.get(pendingKey);
  if(fresh&&pending)await pending.catch(()=>{});
  const previous=opsConnectionFailures.get(slot);
  if(!fresh&&!interactive&&!retry&&previous?.retryAt>Date.now())throw Error(previous.error);
  return opsJoinConnection(pendingKey,async()=>{
    const old=opsManagedConnections.get(slot);
    if(!fresh&&opsManagedConnectionLive(old)){old.usedAt=Date.now();return old.id}
    if(old){
      opsManagedConnections.delete(slot);
      await cdpApiCall('ssh_disconnect',old.connId).catch(()=>{});
    }
    const machine=node.kind==='machine'?getMchById(node.id):null;
    const host=node.kind==='host'?getSshHostById(node.id):null;
    if(!machine&&!host)throw Error('节点已从配置移除');
    const direct=host||isMchDirect(machine);
    const id='ops_'+uid();
    let result,auth,session;
    if(!workspaceHasBackend())result={ok:true};
    else if(direct){
      const target=machine
        ?{kind:'mch',machine,label:machine.region+'/'+machine.role}
        :{kind:'host',hostId:node.id,label:host.name||host.host};
      const address=machine?machine.ip:host.host;
      ({result,auth}=await monConnectWithDirectAuth(target,cred=>cdpApiCall(
        'ssh_connect_direct',id,address,Number((machine||host).port)||22,cred.user,
        cred.auth_mode==='password'?'':cred.key_file,cred.auth_mode==='password'?cred.password:'',
        cred.auth_mode,target.label,cred.sudo_password||'',user,machine?.region||'',machine?.role||'',false
      ).catch(error=>({ok:false,error:cdpShortErr(error)})),!interactive));
    }else{
      session=getMchBastionSess(machine);
      if(!session)throw Error('缺少有效堡垒机会话，请先申请或同步');
      result=await cdpApiCall('ssh_connect',id,machine.region,machine.role,session.session_ocid||'',
        session.bastion_host||'',user,null,false);
    }
    if(!result?.ok)throw Error(result?.error||'SSH 连接失败');
    if(user!==opsUser())return null;
    opsConnectionFailures.delete(slot);
    opsManagedConnections.set(slot,{id,connId:id,user,connected:true,usedAt:Date.now(),
      connType:machine?(direct?'rgn-direct':'bastion'):'direct',
      machineId:machine?.id,machine,hostId:host?node.id:null,directHost:host,
      bastionSession:session&&{id:session.id,session_ocid:session.session_ocid,expire_time:session.expire_time},
      authPassword:auth?.auth_mode==='password'?auth.password:'',sudoPassword:auth?.sudo_password||'',
    });
    return id;
  },false).catch(error=>{
    opsConnectionFailures.set(slot,{error:cdpShortErr(error),retryAt:Date.now()+10000});
    throw error;
  });
}
async function opsWithNodeConnection(node,interactive,read,options){
  let tab=opsLookupTab(await opsEnsureNode(node,interactive,options));
  if(!tab?.connected)throw Error('SSH 连接已断开');
  let result=await read(tab).catch(error=>({ok:false,error:cdpShortErr(error)}));
  if(opsConnectionLost(result)){
    tab=opsLookupTab(await opsEnsureNode(node,interactive,{...options,fresh:true}));
    if(!tab?.connected)throw Error('SSH 连接已断开');
    result=await read(tab).catch(error=>({ok:false,error:cdpShortErr(error)}));
    if(opsConnectionLost(result))tab.connected=false;
  }
  return result;
}
function opsConnectionLost(result){
  return !result?.ok&&/SSH 会话不存在|连接不存在或已断开|SSH session not active|SSH transport is not active|socket is closed/i.test(result?.error||'');
}
function opsOverviewEntry(tab){
  const scope=JSON.stringify([opsUser(),tab.connId||tab.id]);
  let entry=opsOverviewSamples.get(tab);
  if(entry?.scope!==scope){
    entry={scope,livePending:null};
    opsOverviewSamples.set(tab,entry);
  }
  return entry;
}
function opsReadLiveOverview(tab,deploy){
  const entry=opsOverviewEntry(tab);
  if(!entry.livePending){
    entry.livePending=cdpApiCall('ssh_node_stats',tab.connId||tab.id,'overview',{...deploy,_live:true})
      .finally(()=>{entry.livePending=null});
  }
  return entry.livePending;
}
function opsUsesMachinePool(machine){
  return typeof window!=='undefined'&&window.__CDP_MACHINE_POOL__===true&&!!machine;
}
async function opsReadMachinePool(targets,includeCluster=false,section=''){
  const args=section?[targets,includeCluster,opsUser(),section]:[targets,includeCluster];
  const result=await cdpApiCall('get_machine_pool_snapshots',...args);
  if(!result?.ok)throw Error(result?.error||'无法读取机器池');
  return new Map((result.items||[]).map(row=>[JSON.stringify([row.region,row.role]),row]));
}
const MACHINE_POOL_HEARTBEATS={
  online:['在线','ok'],syncing:['同步中','acc'],waiting:['待同步','warn'],
  disconnected:['断开','err'],disabled:['未启用','mute'],unsupported:['不适用','mute']
};
const MACHINE_POOL_NUMERIC_FIELDS={collection_interval_seconds:'mp-collection',refresh_interval_seconds:'mp-poll',
  archive_interval_seconds:'mp-archive-interval',archive_batch_size:'mp-archive-batch',
  raw_retention_days:'mp-retention-raw',rollup_retention_days:'mp-retention-rollup',log_retention_days:'mp-retention-logs'};
const MACHINE_POOL_DEFAULTS={archive_interval_seconds:30,archive_batch_size:1000,
  retention_enabled:true,raw_retention_days:1,rollup_retention_days:30,log_retention_days:30};
let machinePoolSettingsState={user:null};
function machinePoolSettingsActive(){
  return document.getElementById('page-config')?.classList.contains('active')&&
    document.getElementById('tc-machinepool')?.classList.contains('active')&&canAccessCfgTab('machinepool');
}
function machinePoolSettingsStop(){
  clearTimeout(machinePoolSettingsState.timer);
}
function machinePoolSettingsHasChanges(state){
  return !!state.saved&&(state.mode!==state.saved.mode||
    (state.mode==='selected'&&(state.selected.size!==state.saved.machine_ids.length||
      state.saved.machine_ids.some(id=>!state.selected.has(id))))||
    state.retentionEnabled!==state.saved.retention_enabled||
    Object.keys(MACHINE_POOL_NUMERIC_FIELDS).some(key=>state.intervals[key]!==String(state.saved[key])));
}
function machinePoolSettingsApply(state,settings){
  settings={...MACHINE_POOL_DEFAULTS,...settings};
  state.saved=settings;
  state.mode=settings.mode;
  state.selected=new Set(settings.machine_ids);
  state.retentionEnabled=settings.retention_enabled;
  state.intervals=Object.fromEntries(Object.keys(MACHINE_POOL_NUMERIC_FIELDS).map(key=>[key,String(settings[key])]));
  state.conflict=false;
}
function machinePoolText(element,value){
  if(element.textContent!==value)element.textContent=value;
}
function machinePoolDate(state,value){
  if(state.timeZone!==APP_TZ){
    state.timeZone=APP_TZ;
    state.dateFormat=new Intl.DateTimeFormat('zh-CN',{timeZone:APP_TZ,year:'numeric',month:'2-digit',day:'2-digit',
      hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  }
  const stamp=value?Date.parse(value):NaN;
  return Number.isFinite(stamp)?state.dateFormat.format(stamp):'—';
}
function machinePoolSettingsFilter(rowsChanged=false){
  const state=machinePoolSettingsState;
  const query=document.getElementById('mp-search').value.trim().toLowerCase();
  const queryChanged=query!==state.query;
  if(rowsChanged||queryChanged||state.shown==null){
    state.query=query;
    state.shown=0;
    for(const view of state.rowViews?.values()||[]){
      const visible=!query||view.searchText.includes(query);
      if(view.element.hidden===visible)view.element.hidden=!visible;
      if(visible)state.shown++;
    }
    if(queryChanged)document.getElementById('mp-table').scrollTop=0;
  }
  const empty=document.getElementById('mp-empty-row');
  empty.hidden=state.shown>0;
  if(!empty.hidden)machinePoolText(empty.cells[0],!state.saved&&state.request?'正在读取机器池…':
    state.refreshError&&!state.saved?'暂时无法读取机器池':query?'没有匹配的机器':'暂无机器');
  const total=state.items?.length||0;
  machinePoolText(document.getElementById('mp-count'),state.saved?(query?`${state.shown} / ${total} 台`:`${total} 台机器`):'');
}
function machinePoolSettingsRows(state,editing){
  const tbody=document.getElementById('mp-rows'),empty=document.getElementById('mp-empty-row');
  const views=state.rowViews??=new Map(),items=state.items||[];
  let filterChanged=false;
  if(state.renderedItems!==items){
    const template=document.getElementById('mp-row-template');
    const keep=new Set(items.map(item=>item.id));
    for(const [id,view] of views){
      if(!keep.has(id)){view.element.remove();views.delete(id);filterChanged=true;}
    }
    let cursor=tbody.firstElementChild;
    for(const item of items){
      let view=views.get(item.id);
      if(!view){
        const element=template.content.firstElementChild.cloneNode(true);
        const [select,machine,heartbeat,attempted,sampled,reason,actions]=element.cells;
        view={element,checkbox:select.firstElementChild,role:machine.firstElementChild,meta:machine.lastElementChild,
          status:heartbeat.firstElementChild,attempted,sampled,reason};
        view.checkbox.dataset.mpMachine=item.id;
        actions.firstElementChild.dataset.mpMachine=item.id;
        views.set(item.id,view);
      }
      if(view.element!==cursor)tbody.insertBefore(view.element,cursor||empty);
      cursor=view.element.nextElementSibling;
    }
    state.renderedItems=items;
  }
  const zone=APP_TZ;
  for(const item of items){
    const view=views.get(item.id),previous=view.item;
    if(!previous||previous.region!==item.region||previous.region_name!==item.region_name||previous.role!==item.role||previous.ip!==item.ip){
      view.searchText=[item.region,item.region_name,item.role,item.ip].join(' ').toLowerCase();
      view.checkbox.setAttribute('aria-label',`采集 ${item.region} / ${item.role}`);
      machinePoolText(view.role,item.role);
      machinePoolText(view.meta,[item.region_name||item.region,item.ip].filter(Boolean).join(' · '));
      filterChanged=true;
    }
    if(previous?.state!==item.state){
      const [label,tone]=MACHINE_POOL_HEARTBEATS[item.state]||MACHINE_POOL_HEARTBEATS.waiting;
      machinePoolText(view.status,label);view.status.dataset.tone=tone;
    }
    if(view.zone!==zone||previous?.attempted_at!==item.attempted_at)machinePoolText(view.attempted,machinePoolDate(state,item.attempted_at));
    if(view.zone!==zone||previous?.sampled_at!==item.sampled_at)machinePoolText(view.sampled,machinePoolDate(state,item.sampled_at));
    machinePoolText(view.reason,item.reason||'—');
    const checked=!!item.supported&&(state.mode==='all'||(state.mode==='selected'&&state.selected.has(item.id)));
    if(view.checkbox.checked!==checked)view.checkbox.checked=checked;
    const disabled=!editing||!item.supported;
    if(view.checkbox.disabled!==disabled)view.checkbox.disabled=disabled;
    view.item=item;view.zone=zone;
  }
  machinePoolSettingsFilter(filterChanged);
}
function machinePoolSettingsRender(updateRows=true){
  const state=machinePoolSettingsState;
  if(!document.getElementById('mp-rows'))return;
  const mode=document.getElementById('mp-mode'),editing=!!state.saved&&!state.saving&&!state.conflict;
  mode.disabled=!editing;
  mode.value=state.mode||'all';
  const retention=document.getElementById('mp-retention-enabled');
  retention.checked=state.retentionEnabled===true;
  retention.disabled=!editing;
  const saved=state.saved;
  machinePoolText(document.getElementById('mp-retention-summary'),saved ?
    `原始 ${saved.raw_retention_days} 天 · 汇总 ${saved.rollup_retention_days} 天 · 日志 ${saved.log_retention_days} 天${saved.retention_enabled?'':' · 自动清理已关闭'}`:'');
  const invalidFields=[];
  for(const [key,id] of Object.entries(MACHINE_POOL_NUMERIC_FIELDS)){
    const input=document.getElementById(id),value=state.intervals?.[key]??'';
    if(input.value!==value)input.value=value;
    if(!Number.isInteger(Number(value))||Number(value)<Number(input.min)||Number(value)>Number(input.max)){
      const label=input.closest('label').firstElementChild.textContent;
      invalidFields.push(`${label} ${input.min}–${input.max}`);
    }
    input.disabled=!editing;
  }
  const dirty=machinePoolSettingsHasChanges(state),save=document.getElementById('mp-save');
  document.getElementById('mp-refresh').disabled=!!(state.manualRefresh||state.saving);
  save.disabled=!editing||!dirty||invalidFields.length>0;
  machinePoolText(save,state.saving?'保存中…':'保存设置');
  document.getElementById('mp-reload').hidden=!state.conflict;
  document.getElementById('mp-reload').disabled=!!(state.manualRefresh||state.saving);
  machinePoolText(document.getElementById('mp-feedback'),state.message||(
    state.conflict?'机器池设置已被其他管理员修改。':dirty&&invalidFields.length?`请输入有效整数 · ${invalidFields.join(' · ')}`:dirty?'有未保存的修改。':''));
  const collectorLabels={
    starting:'采集服务启动中',
    collecting:'本实例正在采集',
    standby:state.online?'其他实例持有采集锁':'等待采集锁，暂无在线节点',
    recovering:'采集连接异常，正在重试',
    stalled:'采集调度超时，等待接管',
    stopped:'采集线程未运行',
  };
  const collectorLabel=state.saved?.mode==='off'?'采集已暂停':(collectorLabels[state.collectorState]||'正在读取采集状态');
  machinePoolText(document.getElementById('mp-summary'),state.saved?
    `${collectorLabel} · ${state.enabled} 台启用 · ${state.online} 台在线${state.lastSyncAt?` · 最近同步 ${machinePoolDate(state,state.lastSyncAt)}`:''}${state.lastSyncError?` · 最近异常 ${state.lastSyncError}`:''}${state.sampleEvery&&state.samplePoll?` · 节点每 ${state.sampleEvery} 秒采样 · 后端每 ${state.samplePoll} 秒读取`:''}`:'');
  const live=document.getElementById('mp-live');
  live.dataset.tone=state.refreshError?'err':state.refreshedAt?'ok':'mute';
  machinePoolText(live,state.manualRefresh?'正在刷新…':state.refreshError?`刷新失败 · ${state.refreshError}`:
    state.refreshedAt?`每 ${state.saved.refresh_interval_seconds} 秒刷新 · 最近刷新 ${machinePoolDate(state,state.refreshedAt)}`:'');
  const archive=document.getElementById('mp-archive'),progress=state.archive||{};
  const redisState=progress.redis?.state||'unknown';
  const redisHealth=progress.redis||{};
  const retentionError=saved?.retention_enabled&&progress.retention_error;
  archive.dataset.tone=progress.state==='error'||redisState==='fallback'||retentionError||progress.fallback_dropped?'err':
    (progress.fallback_pending||0)>0?'warn':'mute';
  const redisLabel={disabled:'Redis 未配置',checking:'Redis 检查中',fallback:'Redis 暂不可用',ready:'Redis 正常'}[redisState]||'Redis 状态未知';
  const redisActivity=redisState==='fallback'?(redisHealth.last_error_type?` · 最近故障 ${redisHealth.last_error_type}`:''):
    redisHealth.last_success_at?` · 最近成功 ${machinePoolDate(state,redisHealth.last_success_at)}`:'';
  const retentionLabel=retentionError?`历史清理退避重试${progress.retention_retry_at?` · 下次 ${machinePoolDate(state,progress.retention_retry_at)}`:''}`:
    saved?.retention_enabled?'自动清理已启用':'自动清理已关闭';
  const dropped=progress.fallback_dropped?` · 本次运行跳过归档 ${progress.fallback_dropped} 批 · 最近 ${machinePoolDate(state,progress.fallback_last_drop_at)}`:'';
  const redisPending=progress.redis_pending==null?(redisState==='disabled'?'未启用':'暂不可读'):`${progress.redis_pending} 条`;
  machinePoolText(archive,progress.state?
    `${redisLabel}${redisActivity} · Redis 待归档 ${redisPending} · MySQL 待写 ${progress.fallback_pending??0} 批${dropped} · ${retentionLabel}${progress.archived_at?` · 最近入库 ${machinePoolDate(state,progress.archived_at)}`:''}`:'');
  if(updateRows)machinePoolSettingsRows(state,editing);
}
function machinePoolSettingsMode(mode,id=null,checked=false){
  const state=machinePoolSettingsState;
  if(!state.saved||state.saving||state.conflict)return;
  if(id!==null&&!state.rowViews?.get(id)?.item.supported)return;
  if(mode==='selected'&&state.mode!=='selected'){
    state.selected=new Set(state.mode==='all'?state.items.filter(row=>row.supported).map(row=>row.id):[]);
  }
  if(id!==null){
    if(checked)state.selected.add(id);else state.selected.delete(id);
  }
  state.mode=mode;
  state.message='';
  machinePoolSettingsRender();
}
function machinePoolSettingsSelect(id,checked){
  machinePoolSettingsMode('selected',id,checked);
}
function machinePoolSettingsRetention(enabled){
  const state=machinePoolSettingsState;
  if(!state.saved||state.saving||state.conflict)return;
  state.retentionEnabled=enabled;
  state.message='';
  machinePoolSettingsRender(false);
}
function machinePoolSettingsInterval(key,value){
  const state=machinePoolSettingsState;
  if(!state.saved||state.saving||state.conflict)return;
  state.intervals[key]=value;
  state.message='';
  machinePoolSettingsRender(false);
}
function machinePoolOpenLogs(machineId){
  const item=machinePoolSettingsState.items?.find(row=>row.id===machineId);
  if(!item)return;
  const user=opsUser();
  const modal=opsModal('mo-machine-pool-logs',`采集日志 · ${item.region} / ${item.role}`,`
    <div class="mp-log-toolbar"><label>记录来源 <select class="fs" id="mp-log-source">
      <option value="live">实时日志</option><option value="history">归档历史</option>
    </select></label><button type="button" class="btn btn-s btn-sm" id="mp-log-refresh">刷新</button></div>
    <div id="mp-log-message" class="ops-muted" role="status"></div>
    <div class="mp-log-table" role="region" aria-label="采集状态变更" tabindex="0">
      <table class="tbl"><thead><tr><th>时间</th><th>状态</th><th>原因</th></tr></thead><tbody id="mp-log-items"></tbody></table>
    </div>`, '<button type="button" class="btn btn-g" onclick="closeMo(\'mo-machine-pool-logs\')">关闭</button>');
  const source=modal.querySelector('#mp-log-source'),refresh=modal.querySelector('#mp-log-refresh');
  const tbody=modal.querySelector('#mp-log-items'),message=modal.querySelector('#mp-log-message');
  let seq=0;
  async function load(){
    const revision=++seq,historical=source.value==='history';
    const current=()=>revision===seq&&tbody.isConnected&&modal.classList.contains('open')&&user===opsUser();
    refresh.disabled=true;
    message.textContent='正在读取采集记录…';
    try{
      const result=await cdpApiCall('get_machine_pool_logs',machineId,historical);
      if(!current())return;
      if(!result?.ok)throw Error(result?.error||'读取日志失败');
      const labels={ok:'采集成功',waiting:'等待采集',error:'采集失败'};
      replaceListHtml(tbody,(result.items||[]).map(row=>`<tr><td>${escH(machinePoolDate(machinePoolSettingsState,row.attempted_at))}</td><td>${escH(labels[row.state]||'—')}</td><td>${escH(row.reason||'—')}</td></tr>`).join(''));
      message.textContent=result.live_available===false?'Redis 实时日志暂不可用，可切换至归档历史。':
        result.items?.length?'显示采集状态或失败原因发生变化的记录。':'暂无采集状态变更记录。';
    }catch(error){if(current()){tbody.textContent='';message.textContent=cdpShortErr(error)}}
    finally{if(current())refresh.disabled=false}
  }
  source.addEventListener('change',()=>{tbody.textContent='';load()});
  refresh.addEventListener('click',load);
  load();
}
async function machinePoolSettingsRefresh(manual=false,reload=false){
  if(!machinePoolSettingsActive())return;
  const user=opsUser();
  if(machinePoolSettingsState.user!==user){
    machinePoolSettingsStop();
    for(const view of machinePoolSettingsState.rowViews?.values()||[])view.element.remove();
    machinePoolSettingsState={user};
    document.getElementById('mp-search').value='';
  }
  const state=machinePoolSettingsState;
  if(state.saving)return;
  if(state.request){
    if(reload){
      await state.request.catch(()=>{});
      if(state===machinePoolSettingsState&&state.user===opsUser())return machinePoolSettingsRefresh(manual,reload);
    }else if(manual){
      state.manualRefresh=true;
      machinePoolSettingsRender(false);
    }
    return;
  }
  machinePoolSettingsStop();
  state.manualRefresh=manual;
  const revision=state.saved?.revision;
  const request=state.request=cdpApiCall('get_machine_pool_settings');
  if(manual||!state.saved)machinePoolSettingsRender(!state.saved);
  try{
    const result=await request;
    if(state!==machinePoolSettingsState||user!==opsUser()||state.saving||state.saved?.revision!==revision)return;
    if(!result?.ok)throw Error(result?.error||'读取机器池失败');
    state.items=result.items||[];
    state.enabled=0;state.online=0;
    for(const item of state.items){
      if(item.enabled){state.enabled++;if(item.state==='online')state.online++;}
    }
    if(reload||!machinePoolSettingsHasChanges(state))machinePoolSettingsApply(state,result.settings);
    else if(state.saved.revision!==result.settings.revision)state.conflict=true;
    if(reload)state.message='';
    state.running=result.running;
    state.leaseOwned=result.lease_owned;
    state.collectorState=result.collector_state;
    state.lastSyncAt=result.last_sync_at;
    state.lastSyncError=result.last_sync_error;
    state.archive=result.archive;
    state.samplePoll=result.sample_poll_seconds;
    state.sampleEvery=result.sample_interval_seconds;
    state.refreshedAt=new Date().toISOString();
    state.refreshError='';
  }catch(error){
    if(user===opsUser()&&!state.saving&&state.saved?.revision===revision)state.refreshError=cdpShortErr(error);
  }finally{
    state.request=null;
    state.manualRefresh=false;
    const refreshAfterSave=state.refreshAfterSave;
    state.refreshAfterSave=false;
    if(state===machinePoolSettingsState&&user===opsUser()&&machinePoolSettingsActive()){
      machinePoolSettingsRender();
      if(refreshAfterSave){
        machinePoolSettingsRefresh();
      }else if(!state.saving&&!document.hidden){
        state.timer=setTimeout(()=>machinePoolSettingsRefresh(),(state.saved?.refresh_interval_seconds??15)*1000);
      }
    }
  }
}
async function machinePoolSettingsSave(){
  const state=machinePoolSettingsState;
  if(!machinePoolSettingsActive()||document.getElementById('mp-save').disabled)return;
  machinePoolSettingsStop();
  state.saving=true;
  state.message='';
  machinePoolSettingsRender();
  try{
    const intervals=Object.fromEntries(Object.entries(state.intervals).map(([key,value])=>[key,Number(value)]));
    const machineIds=state.mode==='selected'?state.items.filter(row=>row.supported&&state.selected.has(row.id)).map(row=>row.id):[];
    const result=await cdpApiCall('save_machine_pool_settings',{
      mode:state.mode,machine_ids:machineIds,revision:state.saved.revision,retention_enabled:state.retentionEnabled,...intervals
    });
    if(state!==machinePoolSettingsState||state.user!==opsUser())return;
    if(!result?.ok){
      state.conflict=result?.code==='stale_settings';
      throw Error(result?.error||'保存机器池设置失败');
    }
    machinePoolSettingsApply(state,result.settings);
    state.message='机器池设置已保存。';
  }catch(error){
    if(state.user===opsUser())state.message=cdpShortErr(error);
  }finally{
    state.saving=false;
    if(state===machinePoolSettingsState&&state.user===opsUser()&&machinePoolSettingsActive()){
      machinePoolSettingsRender();
      if(state.request)state.refreshAfterSave=true;
      else machinePoolSettingsRefresh();
    }
  }
}
if(typeof document!=='undefined')document.addEventListener?.('visibilitychange',()=>{
  if(document.hidden)machinePoolSettingsStop();
  else machinePoolSettingsRefresh();
});
function monSendFast(id,text,logManaged=false){
  if(!text)return Promise.resolve({ok:true});
  if(!logManaged && typeof businessLogTerminalUserInput==='function') businessLogTerminalUserInput(id);
  let state=opsInputs.get(id);
  if(!state){state={parts:[],waiters:[],running:false};opsInputs.set(id,state)}
  return new Promise((resolve,reject)=>{
    state.parts.push(text);state.waiters.push({resolve,reject});
    if(!state.running)opsFlushInput(id,state);
  });
}
async function opsFlushInput(id,state){
  state.running=true;
  try{
    while(state.parts.length){
      const text=state.parts.join(''),waiters=state.waiters.splice(0);state.parts=[];
      try{
        // Bound bridge payloads, preserve input order and all Unicode characters.
        let offset=0;
        while(offset<text.length){
          let end=Math.min(offset+16384,text.length);
          if(end<text.length&&/[\uD800-\uDBFF]/.test(text[end-1]))end--;
          const result=await window.cdpBackend.ssh_send(id,text.slice(offset,end));
          if(!result?.ok)throw Error(result?.error||'终端发送失败');
          offset=end;
        }
        waiters.forEach(v=>v.resolve({ok:true}));
      }catch(e){
        waiters.forEach(v=>v.reject(e));
        state.parts=[];state.waiters.splice(0).forEach(v=>v.reject(e));
        toast('err','终端发送失败',String(e.message||e));break;
      }
    }
  }finally{state.running=false;if(opsInputs.get(id)===state)opsInputs.delete(id)}
}

const nodeBoard={user:'',selected:[],samples:new Map(),draft:new Set(),timer:null,persistTimer:null,prefTimer:null,saveSeq:0,interval:5000,view:'cards',region:'',group:'',generation:0,busy:false,refreshQueued:false,lastMs:0,persistState:'local',alertRead:null,previewView:''};
function opsUser(){return String(typeof getActiveUserId==='function'?getActiveUserId()||'':'')}
function nodeBoardKey(user=opsUser()){return 'cdp_nodeboard_v1:'+encodeURIComponent(user)}
function nodeBoardCacheKey(user=opsUser()){return 'cdp_nodeboard_samples_v1:'+encodeURIComponent(user)}
function nodeBoardNormalize(value){
  const raw=value&&typeof value==='object'&&!Array.isArray(value)?value:{};
  let updated=Number(raw.updated_at)||0;
  if(!Number.isFinite(updated)||updated<0)updated=0;
  return {version:2,
    selected:Array.isArray(raw.selected)?[...new Set(raw.selected.filter(v=>typeof v==='string'&&/^[mh]:.{1,250}$/.test(v)))].slice(0,200):[],
    interval:[0,1000,2000,5000,10000,30000].includes(Number(raw.interval))?Number(raw.interval):5000,
    view:['list','severity'].includes(raw.view)?raw.view:'cards',region:typeof raw.region==='string'?raw.region.replace(/[\x00-\x1f]/g,'').trim().slice(0,120):'',updated_at:updated};
}
function nodeBoardReadLocal(user){
  try{
    const text=localStorage.getItem(nodeBoardKey(user));if(!text)return{...nodeBoardNormalize(null),exists:false,pending:false};
    const value=JSON.parse(text),clean=nodeBoardNormalize(value);return{...clean,exists:true,pending:value?.pending===true};
  }catch(_){return{...nodeBoardNormalize(null),exists:false,pending:false}}
}
function nodeBoardRead(user){
  const local=nodeBoardReadLocal(user),serverRaw=typeof CFG!=='undefined'?CFG?.nodeboard:null,server=nodeBoardNormalize(serverRaw);
  const serverExists=!!serverRaw&&(server.updated_at>0||server.selected.length>0||server.region||server.view!=='cards'||server.interval!==5000);
  const localWins=local.exists&&(local.pending||!serverExists),chosen=localWins?local:server;
  return{...nodeBoardNormalize(chosen),needsSync:localWins&&(!serverExists||local.pending),source:localWins?'local':serverExists?'account':'default'};
}
function nodeBoardWriteLocal(user,payload,pending){
  try{localStorage.setItem(nodeBoardKey(user),JSON.stringify({...nodeBoardNormalize(payload),pending:!!pending}))}
  catch(_){nodeBoard.persistState='memory'}
}
function nodeBoardRestoreSamples(user){
  const restored=new Map();
  try{
    const raw=JSON.parse(localStorage.getItem(nodeBoardCacheKey(user))||'null');
    Object.entries(raw?.samples||{}).forEach(([key,value])=>{
      if(!/^[mh]:.{1,250}$/.test(key)||!value||typeof value!=='object')return;
      const stats=value.stats&&typeof value.stats==='object'?value.stats:null;
      const ts=Number(value.ts)||0;
      if(!stats||!Number.isFinite(ts)||ts<=0)return;
      restored.set(key,{stats,ts,source:['redis','ssh','mysql'].includes(value.source)?value.source:'',
        duration:Number(value.duration)||0,error:String(value.error||''),retryAt:0,
        history:Array.isArray(value.history)?value.history.map(Number).filter(Number.isFinite).slice(-30):[]});
    });
  }catch(_){/* corrupt cache is disposable */}
  return restored;
}
function nodeBoardPersistSamples(){
  clearTimeout(nodeBoard.persistTimer);nodeBoard.persistTimer=null;
  if(!nodeBoard.user)return;
  const user=nodeBoard.user,samples={};
  nodeBoard.samples.forEach((value,key)=>{
    if(!value?.stats||!value.ts)return;
    samples[key]={stats:value.stats,ts:value.ts,source:value.source,duration:value.duration||0,error:value.error||'',history:(value.history||[]).slice(-30)};
  });
  const timer=setTimeout(()=>{
    try{
      localStorage.setItem(nodeBoardCacheKey(user),JSON.stringify({version:1,samples}));
    }catch(_){/* the in-memory snapshot remains usable */}
    if(nodeBoard.persistTimer===timer)nodeBoard.persistTimer=null;
  },180);
  nodeBoard.persistTimer=timer;
}
function nodeBoardPersistPaint(text,state=''){
  if(typeof document==='undefined')return;const el=document.getElementById('nb-persist-state');if(!el)return;el.textContent=text||'';el.className=state?'nb-persist '+state:'nb-persist';
}
async function nodeBoardPersistPrefs(user,payload,seq,quiet=false){
  try{
    const result=await cdpApiCall('save_nodeboard_prefs',user,JSON.stringify(payload));
    if(result?.ok===false)throw Error(result.error||'账号偏好保存失败');
    const saved=nodeBoardNormalize(result?.prefs||payload);nodeBoardWriteLocal(user,saved,false);
    if(user===nodeBoard.user&&user===opsUser()&&seq===nodeBoard.saveSeq){
      if(typeof CFG!=='undefined')CFG.nodeboard=saved;nodeBoard.persistState='account';nodeBoardPersistPaint('已保存到当前账号','ok');
    }
    return result;
  }catch(error){
    if(user===nodeBoard.user&&user===opsUser()&&seq===nodeBoard.saveSeq){
      nodeBoard.persistState='local';nodeBoardPersistPaint('账号同步失败 · 已保存在本机','warn');
      if(!quiet&&!nodeBoard._persistWarned&&typeof toast==='function'){nodeBoard._persistWarned=true;toast('warn','看板已保存在本机','账号持久化失败：'+String(error?.message||error))}
    }
    return{ok:false,error:String(error?.message||error)};
  }
}
function nodeBoardSave(quiet=false){
  if(!nodeBoard.user)return;
  const user=nodeBoard.user,payload=nodeBoardNormalize({selected:nodeBoard.selected,interval:nodeBoard.interval,view:nodeBoard.view,region:nodeBoard.region,updated_at:Date.now()});
  if(typeof CFG!=='undefined')CFG.nodeboard=payload;nodeBoard.persistState='saving';nodeBoardWriteLocal(user,payload,true);nodeBoardPersistPaint('正在保存到当前账号…','saving');
  if(typeof cdpApiCall!=='function'||typeof setTimeout!=='function'){nodeBoard.persistState='local';nodeBoardPersistPaint('已保存在本机','');return}
  if(nodeBoard.prefTimer&&typeof clearTimeout==='function')clearTimeout(nodeBoard.prefTimer);
  const seq=++nodeBoard.saveSeq;
  nodeBoard.prefTimer=setTimeout(()=>{nodeBoard.prefTimer=null;return nodeBoardPersistPrefs(user,payload,seq,quiet)},350);
}
function nodeBoardCatalog(){
  const machines=getAllMachines().map(m=>({key:'m:'+m.id,kind:'machine',id:m.id,region:m.region,label:m.name||m.role,host:m.ip,role:m.deploy_role||m.role,source:m}));
  const hosts=getSshHosts();
  // Legacy direct hosts are addressed by their original position, including empty rows.
  const legacy=hosts.some(h=>!h.id)&&typeof CFG!=='undefined'
    ?new Map((CFG.terminal?.ssh_hosts||[]).map((h,i)=>[h,'ssh_'+i])):null;
  const targets=hosts.map(h=>{
    const id=h.id||legacy?.get(h)||h.host;
    return {key:'h:'+id,kind:'host',id,region:h.folder||'SSH 直连',label:h.name||h.host,host:h.host,role:'SSH',source:h};
  });
  return [...machines,...targets];
}
function nodeBoardGroups(){
  return (typeof CFG!=='undefined'?(CFG.nodeboard_groups??CFG.ops_monitor?.node_alerts?.groups):null)||[];
}
function nodeBoardKeys(catalog){
  if(nodeBoard.focusKeys)return nodeBoard.focusKeys.filter(key=>catalog.has(key));
  const group=nodeBoard.group&&nodeBoardGroups().find(item=>String(item.id)===nodeBoard.group);
  if(!group)return nodeBoard.selected;
  const members=new Set((group.machine_ids||[]).map(String));
  return [...catalog.values()].filter(node=>node.kind==='machine'&&
    (members.has(String(node.id))||members.has(node.source.machineCode))).map(node=>node.key);
}
function nodeBoardIsPage(){return !!document.getElementById('page-nodeboard')?.classList.contains('active')}
const NODE_HISTORY_METRICS=[['cpu_percent','CPU','%'],['memory_percent','内存','%'],['disk_percent','磁盘','%'],
  ['swap_percent','Swap','%'],['load_1','1 分钟负载','']];
const NODE_HISTORY_WINDOWS=[['15m','最近 15 分钟'],['1h','最近 1 小时'],['6h','最近 6 小时'],
  ['24h','最近 24 小时'],['7d','最近 7 天'],['30d','最近 30 天'],['custom','自定义时间']];
function nodeBoardHistoryWallTime(at){
  return new Date(at).toLocaleString('sv-SE',{timeZone:APP_TZ,hourCycle:'h23'}).replace(' ','T');
}
function nodeBoardHistoryInstant(value){
  const wall=Date.parse((value.length===16?value+':00':value)+'Z');
  if(!Number.isFinite(wall))return null;
  let at=wall;
  for(let attempt=0;attempt<3;attempt++){
    const represented=Date.parse(nodeBoardHistoryWallTime(at)+'Z');
    if(represented===wall)return at;
    at+=wall-represented;
  }
  return null;
}
function nodeBoardHistoryPoints(items){
  return (items||[]).map(row=>({...row,at:Date.parse(row.sampled_at)}))
    .filter(row=>Number.isFinite(row.at)).sort((a,b)=>a.at-b.at);
}
function nodeBoardHistoryValue(row,key){
  const value=row?.[key];
  return value==null||value===''||!Number.isFinite(Number(value))?null:Number(value);
}
function nodeBoardHistoryCoverage(items,resolution){
  const spans=[];
  for(const row of items){
    const first=Date.parse(row.first_sampled_at)||row.at;
    const last=Date.parse(row.last_sampled_at)||row.at;
    const previous=spans.at(-1);
    if(previous&&first-previous[1]<=resolution*1.5)previous[1]=Math.max(previous[1],last+resolution);
    else spans.push([first,last+resolution]);
  }
  return spans;
}
function nodeBoardHistoryRender(data,items){
  const bucket=Number(data.bucket_seconds)||2,bucketMs=bucket*1000;
  const start=Date.parse(data.range_start)||items[0]?.at||Date.now()-900000;
  const end=Date.parse(data.range_end)||items.at(-1)?.at||Date.now();
  const span=Math.max(1,end-start),width=600,height=150;
  const x=at=>Math.min(width,Math.max(0,(at-start)*width/span));
  const dateOnly={hour:undefined,minute:undefined,second:undefined};
  const crossesDate=fmtCn(start,dateOnly)!==fmtCn(end,dateOnly);
  const labels=Array.from({length:5},(_,i)=>escH(fmtCn(start+span*i/4,crossesDate
    ?{year:undefined,second:undefined}:{year:undefined,month:undefined,day:undefined,second:undefined})));
  const axis=`<div class="nb-history-axis" aria-hidden="true">${labels.map(label=>`<span>${label}</span>`).join('')}</div>`;
  const coverage=nodeBoardHistoryCoverage(items,(Number(data.sample_seconds)||(bucket<60?2:60))*1000);
  const strip=coverage.map(([first,last])=>`<span style="left:${x(first)/6}%;width:${(x(last)-x(first))/6}%" title="${escH(fmtCn(first)+' 至 '+fmtCn(Math.min(last,end)))}"></span>`).join('');
  const fmt=(value,unit)=>value==null?'—':value.toFixed(1)+unit;
  const grid=[0,1,2,3,4].map(i=>`M0 ${i*height/4}H${width}M${i*width/4} 0V${height}`).join(' ');
  const aggregated=bucket>2;
  const charts=NODE_HISTORY_METRICS.map(([key,label,unit],index)=>{
    const values=field=>items.map(item=>nodeBoardHistoryValue(item,field)).filter(value=>value!==null);
    const readings=values(key);
    const lows=aggregated?values(key+'_min'):readings;
    const peaks=aggregated?values(key+'_max'):readings;
    const low=lows.length?Math.min(...lows):null,peak=peaks.length?Math.max(...peaks):null;
    const avg=readings.length?readings.reduce((sum,value)=>sum+value,0)/readings.length:null;
    const scale=unit==='%'?100:Math.max(4,Math.ceil(Math.max(peak||0,...readings)/4)*4);
    const y=value=>height-Math.max(0,Math.min(1,value/scale))*height;
    function plot(field){
      const segments=[];
      let previous=null;
      for(const item of items){
        const value=nodeBoardHistoryValue(item,field);
        if(value===null){previous=null;continue}
        if(previous===null||item.at-previous>bucketMs*1.5)segments.push([]);
        segments.at(-1).push([x(item.at),y(value)]);
        previous=item.at;
      }
      return segments;
    }
    const path=segments=>segments.map(points=>'M'+points.map(([a,b])=>`${a.toFixed(2)} ${b.toFixed(2)}`).join('L')+(points.length===1?'h1':'')).join(' ');
    const segments=plot(key);
    const peakLine=aggregated&&peaks.length?path(plot(key+'_max')):'';
    const top=peakLine&&items.find(row=>nodeBoardHistoryValue(row,key+'_max')===peak);
    const area=segments.filter(points=>points.length>1).map(points=>'M'+points.map(([a,b])=>`${a.toFixed(2)} ${b.toFixed(2)}`).join('L')+`V${height}H${points[0][0].toFixed(2)}Z`).join(' ');
    const yAxis=Array.from({length:5},(_,i)=>`<span>${(4-i)*scale/4}${unit}</span>`).join('');
    return `<section class="nb-history-chart" data-metric="${key}" data-color="${index}"><header><strong>${label}</strong><div class="nb-history-stat"><span>平均 <b>${fmt(avg,unit)}</b></span><span>最低 <b>${fmt(low,unit)}</b></span><span>峰值 <b>${fmt(peak,unit)}</b></span></div></header>
      <div class="nb-history-plot"><div class="nb-history-scale">${yAxis}</div><div>
        <div class="nb-history-graph" tabindex="0" aria-label="${label}趋势，按左右方向键查看数据">
          <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true"><path class="nb-history-grid" d="${grid}"/><path class="nb-history-area" d="${area}"/><path class="nb-history-line" d="${path(segments)}"/>${peakLine?`<path class="nb-history-peak" d="${peakLine}"/><circle class="nb-history-peak-dot" cx="${x(top.at)}" cy="${y(peak)}" r="2.8"/>`:''}</svg>
          ${readings.length?'':'<span class="nb-history-no-data">暂无数据</span>'}<i class="nb-history-cross" hidden></i><output class="nb-history-tooltip" hidden></output>
        </div>${axis}
      </div></div></section>`;
  }).join('');
  const bucketLabel=bucket>=60?bucket/60+' 分钟':bucket+' 秒';
  const peakNote=items.some(row=>NODE_HISTORY_METRICS.some(([key])=>nodeBoardHistoryValue(row,key+'_max')!==null))
    ?' · 实线均值 · 虚线峰值':'';
  const legacyNote=aggregated&&items.some(row=>NODE_HISTORY_METRICS.some(([key])=>
    nodeBoardHistoryValue(row,key)!==null&&nodeBoardHistoryValue(row,key+'_max')===null))?' · 部分旧区间仅有均值':'';
  const resolution=bucket===2?'2 秒采样':bucketLabel+'汇总'+peakNote+legacyNote;
  return `<div class="nb-history-meta"><span>${escH(fmtCn(start))} – ${escH(fmtCn(end))}</span><span>${items.length} 个数据点 · ${resolution}</span></div>
    <div class="nb-history-coverage"><header><strong>采集时段</strong><span><i></i>有采集</span><span>空白为无数据</span></header><div class="nb-history-strip">${strip}</div>${axis}</div>
    <div class="nb-history-charts">${charts}</div>`;
}
function nodeBoardHistoryBind(root,data,items){
  const bucket=(Number(data.bucket_seconds)||2)*1000;
  const start=Date.parse(data.range_start)||items[0]?.at||0,end=Date.parse(data.range_end)||items.at(-1)?.at||0;
  const span=Math.max(1,end-start);
  root.querySelectorAll('.nb-history-chart').forEach((chart,index)=>{
    const [key,,unit]=NODE_HISTORY_METRICS[index];
    const graph=chart.querySelector('.nb-history-graph'),cross=graph.querySelector('i'),tip=graph.querySelector('output');
    let active=-1;
    function show(fraction,row){
      const value=nodeBoardHistoryValue(row,key);
      cross.hidden=tip.hidden=false;
      cross.style.left=fraction*100+'%';
      tip.style.left=fraction>0.57?'auto':`min(${fraction*100}% + 8px, 58%)`;
      tip.style.right=fraction>0.57?`min(${(1-fraction)*100}% + 8px, 58%)`:'auto';
      const high=nodeBoardHistoryValue(row,key+'_max');
      tip.textContent=row&&value!==null?`${fmtCn(row.at)} · ${bucket>2000?'均值 ':''}${value.toFixed(1)}${unit}${high===null?'':` · 峰值 ${high.toFixed(1)}${unit}`}`:'此时段无数据';
    }
    function hide(){cross.hidden=tip.hidden=true}
    graph.onpointermove=event=>{
      const rect=graph.getBoundingClientRect(),fraction=Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width));
      const at=start+span*fraction;
      active=items.reduce((best,row,i)=>best<0||Math.abs(row.at-at)<Math.abs(items[best].at-at)?i:best,-1);
      const row=items[active];
      show(fraction,row&&Math.abs(row.at-at)<=bucket*.75?row:null);
    };
    graph.onpointerleave=graph.onblur=hide;
    graph.onkeydown=event=>{
      if(!items.length||!['ArrowLeft','ArrowRight'].includes(event.key))return;
      event.preventDefault();
      active=Math.min(items.length-1,Math.max(0,active+(event.key==='ArrowLeft'?-1:1)));
      const row=items[active];
      show(Math.max(0,Math.min(1,(row.at-start)/span)),row);
    };
  });
}
async function nodeBoardHistory(key,initialRange=null,inline=null){
  const user=opsUser();
  const node=nodeBoardCatalog().find(item=>item.key===key&&item.kind==='machine');
  if(!node)return;
  const json = async path => {
    const response = await fetch('/api/v1/' + path,{headers:window.cdpAccountHeaders?.()});
    if (response.status === 401) window.cdpSessionExpired?.();
    const data = await response.json();
    if (!response.ok || !data.ok) throw Error(data.error || '读取采集历史失败');
    return data;
  };
  try {
    const markup=`<form class="nb-history-controls nb-history-fixed-node" id="nb-history-form">
      <label><span>时间范围</span><select class="fs" id="nb-history-window">${NODE_HISTORY_WINDOWS.map(([value,label])=>`<option value="${value}">${label}</option>`).join('')}</select></label>
      <div class="nb-history-custom" hidden>
        <label><span>开始时间</span><input class="fi" type="datetime-local" step="1" id="nb-history-start" aria-describedby="nb-history-timezone"></label>
        <label><span>结束时间</span><input class="fi" type="datetime-local" step="1" id="nb-history-end" aria-describedby="nb-history-timezone"></label>
      </div>
      <button type="submit" class="btn btn-s btn-sm" id="nb-history-refresh">刷新</button>
      <p class="nb-history-timezone ops-muted" id="nb-history-timezone" hidden>图表时区 ${escH(APP_TZ)} · 最长 30 天</p>
      <p class="nb-history-validation ops-issue" id="nb-history-validation" role="alert" hidden></p>
      </form>
      <div id="nb-history-scroll" tabindex="0" role="region" aria-label="历史监控图表">
        <p id="nb-history-status" class="ops-muted" role="status"></p>
        <div id="nb-history-samples"></div>
      </div>`;
    const root=inline||opsModal('nb-sample-history',`${node.label} · 历史数据`,markup);
    // The board dialog and monitor can coexist in the same document.
    if(inline)inline.innerHTML=markup.replace(/(id|aria-describedby)="nb-history-/g,'$1="nm-history-');
    const field=name=>root.querySelector((inline?'#nm-history-':'#nb-history-')+name);
    const range=field('window'),table=field('samples'),status=field('status');
    const refresh=field('refresh'),viewport=field('scroll');
    const form=field('form'),custom=form.querySelector('.nb-history-custom');
    const start=field('start'),end=field('end');
    const timezone=field('timezone'),validation=field('validation');
    let shownRange=null,shownQuery='';
    let seq=0;
    function setValidation(message){validation.textContent=message;validation.hidden=!message}
    async function load(){
      const query=new URLSearchParams({region:node.region,role:node.source.role,window:range.value});
      setValidation('');
      if(range.value==='custom'){
        const from=nodeBoardHistoryInstant(start.value),to=nodeBoardHistoryInstant(end.value);
        if(from===null||to===null||to<=from){setValidation('请选择有效的起止时间，结束时间须晚于开始时间');return}
        if(to-from>30*86400000){setValidation('自定义时间范围最多 30 天');return}
        query.set('start',new Date(from).toISOString());
        query.set('end',new Date(to).toISOString());
      }
      const request=query.toString();
      const revision=++seq;
      refresh.disabled=true;refresh.textContent='读取中';status.textContent='';
      table.setAttribute('aria-busy','true');
      const current=()=>revision===seq&&table.isConnected&&user===opsUser()&&
        (inline?monRtState.nmTabId===key:root.classList.contains('open'));
      try {
        const data=await json('machines/samples?'+request);
        if(current()){
          const top=shownQuery===request?viewport.scrollTop:0;
          const items=nodeBoardHistoryPoints(data.items);
          replaceListHtml(table,inline&&!items.length?'<p class="nm-trend-empty">所选时段暂无归档数据，请尝试更长的时间范围。</p>':nodeBoardHistoryRender(data,items));
          nodeBoardHistoryBind(table,data,items);
          shownQuery=request;
          shownRange=[data.range_start,data.range_end];
          if(data.archived_through)status.textContent=`最新归档采样 ${fmtCn(data.archived_through)}`;
          viewport.scrollTop=top;
        }
      }catch(error){if(current()){table.textContent='';status.textContent=cdpShortErr(error);viewport.scrollTop=0;}}
      finally{if(current()){refresh.disabled=false;refresh.textContent='刷新';table.removeAttribute('aria-busy');}}
    }
    range.addEventListener('change',()=>{
      const isCustom=range.value==='custom';
      form.classList.toggle('is-custom',isCustom);
      custom.hidden=timezone.hidden=!isCustom;
      setValidation('');
      if(!isCustom){load();return}
      if(!start.value&&!end.value){
        const now=Date.now();
        const [from,to]=shownRange||[now-3600000,now];
        start.value=nodeBoardHistoryWallTime(from);
        end.value=nodeBoardHistoryWallTime(to);
      }
      start.focus();
    });
    custom.addEventListener('input',()=>setValidation(''));
    form.addEventListener('submit',event=>{event.preventDefault();load()});
    if(initialRange){
      range.value='custom';
      form.classList.toggle('is-custom',true);
      custom.hidden=timezone.hidden=false;
      start.value=nodeBoardHistoryWallTime(initialRange.from);
      end.value=nodeBoardHistoryWallTime(initialRange.to);
    }
    await load();
  }catch(error){if(user===opsUser())toast('err','读取采集历史失败',error.message);}
}
function nodeBoardStop(){
  nodeBoard.focusKeys=null;
  nodeBoard.loading?.clear();
  nodeBoard.refreshQueued=false;
  clearTimeout(nodeBoard.timer);nodeBoard.timer=null;nodeBoard.generation++;
  document.getElementById('nb-pool-detail')?.classList.remove('open');
  document.getElementById('nb-sample-history')?.classList.remove('open');
  clearTimeout(nodeBoard.detailTimer);
}
function nodeBoardSchedule(delay){
  clearTimeout(nodeBoard.timer);nodeBoard.timer=null;
  const interval=nodeBoard.interval;
  if(nodeBoardIsPage()&&!nodeBoard.previewView&&interval>0)nodeBoard.timer=setTimeout(()=>nodeBoardRefresh(false),Math.max(0,delay??interval));
}
function nodeBoardReadAlerts(force=false){
  const user=opsUser();
  if(!user||typeof cdpApiCall!=='function'||typeof canAccess!=='function'||!canAccess('monitoralerts'))return;
  if(nodeBoard.alertRead?.user!==user)nodeBoard.alertRead={user,loadedAt:0,data:null,pending:null};
  const state=nodeBoard.alertRead;
  if(state.pending||(!force&&state.loadedAt&&Date.now()-state.loadedAt<30000))return state.pending;
  state.loadedAt=Date.now();
  state.pending=cdpApiCall('get_dashboard_node_alerts',user,'nodeboard_preview').then(result=>{
    if(result?.ok===true&&nodeBoard.alertRead===state&&user===opsUser()){
      const hadPreview=!!state.data?.preview?.length;
      state.data=result;
      if(!result.preview?.length)nodeBoard.previewView='';
      if(hadPreview||result.preview?.length)nodeBoardRender();
    }
  }).catch(()=>{}).finally(()=>{state.pending=null});
  return state.pending;
}
function rNodeBoard(skipRefresh=false){
  const user=opsUser();
  if(user!==nodeBoard.user){
    const focus=nodeBoard.focusUser===user?nodeBoard.focusKeys:null;
    nodeBoardStop();nodeBoard.user=user;nodeBoard.group='';nodeBoard.samples.clear();
    nodeBoard.focusKeys=focus;
    nodeBoard.alertRead=null;nodeBoard.previewView='';
    const prefs=nodeBoardRead(user);nodeBoard.selected=prefs.selected;nodeBoard.interval=prefs.interval;nodeBoard.view=prefs.view;nodeBoard.region=prefs.region;nodeBoard.persistState=prefs.source;
    nodeBoardRestoreSamples(user).forEach((sample,key)=>nodeBoard.samples.set(key,sample));
    if(prefs.needsSync)nodeBoardSave(true);else if(prefs.source==='account'){nodeBoardWriteLocal(user,prefs,false);nodeBoardPersistPaint('已从当前账号恢复','ok')}
  }
  const interval=document.getElementById('nb-interval');if(interval)interval.value=String(nodeBoard.interval);
  const view=document.getElementById('nb-view');if(view)view.value=nodeBoard.view;
  const regions=[...new Set(nodeBoardCatalog().map(n=>n.region))];const filter=document.getElementById('nb-region');
  filter.innerHTML='<option value="">全部大区</option>'+regions.map(r=>`<option value="${escH(r)}">${escH(r)}</option>`).join('');
  if(nodeBoard.region&&!regions.includes(nodeBoard.region))nodeBoard.region='';filter.value=nodeBoard.region;
  const group=document.getElementById('nb-group'),groups=nodeBoardGroups();
  if(group){
    if(!groups.some(item=>String(item.id)===nodeBoard.group))nodeBoard.group='';
    group.innerHTML='<option value="">自选节点</option>'+groups.map(item=>`<option value="${escH(item.id)}">${escH(item.name||'未命名分组')}</option>`).join('');
    group.value=nodeBoard.group;
  }
  nodeBoardPersistPaint(nodeBoard.persistState==='account'?'已从当前账号恢复':nodeBoard.persistState==='saving'?'正在保存到当前账号…':nodeBoard.persistState==='default'?'尚未保存看板偏好':'使用本机缓存',nodeBoard.persistState==='account'?'ok':nodeBoard.persistState==='saving'?'saving':'');
  nodeBoardRender();void nodeBoardReadAlerts();if(!skipRefresh)nodeBoardRefresh(false);
}
function nodeBoardInterval(){
  nodeBoard.interval=Number(document.getElementById('nb-interval').value);nodeBoardSave();nodeBoardSchedule();
}
function nodeBoardViewChange(){
  const value=document.getElementById('nb-view')?.value;
  if(nodeBoard.previewView){
    nodeBoard.previewView=value==='list'?'list':'severity';
  }else{
    nodeBoard.view=['list','severity'].includes(value)?value:'cards';nodeBoardSave();
  }
  nodeBoardRender();
}
function nodeBoardTogglePreview(){
  if(!nodeBoard.alertRead?.data?.preview?.length)return;
  nodeBoard.previewView=nodeBoard.previewView?'':'severity';
  nodeBoard.generation++;
  clearTimeout(nodeBoard.timer);nodeBoard.timer=null;
  nodeBoardRender();
  if(!nodeBoard.previewView)nodeBoardSchedule(0);
}
function nodeBoardRegionChange(){
  nodeBoard.focusKeys=null;
  nodeBoard.region=String(document.getElementById('nb-region')?.value||'');nodeBoardSave();
  nodeBoard.generation++;nodeBoardRender();nodeBoardRefresh(true);
}
function nodeBoardGroupChange(){
  nodeBoard.focusKeys=null;
  nodeBoard.group=document.getElementById('nb-group').value;
  nodeBoard.generation++;nodeBoardRender();nodeBoardRefresh(true);
}
async function nodeBoardLiveReading(node,interactive,current){
  const result=await opsWithNodeConnection(node,interactive,tab=>current()?opsReadLiveOverview(tab,monTabDeployCfg(tab.id)):Promise.resolve(null));
  if(!current())return;
  if(!result?.ok||!result.stats||!Object.keys(result.stats).length){
    const error=Error('SSH 已连接，指标采集失败：'+(result?.error||'节点未返回指标'));
    error.collect=true;throw error;
  }
  return {stats:result.stats||{},ts:Number(result.collected_at)*1000||Date.now(),
    error:'',duration:result.duration_ms||0,source:result.source||'ssh'};
}
async function nodeBoardPoolReadings(nodes){
  const result=new Map();
  if(!nodes.length)return result;
  let rows,error='';
  try{rows=await opsReadMachinePool(nodes.map(node=>({region:node.region,role:node.source.role})));}
  catch(e){error=cdpShortErr(e)}
  for(const node of nodes){
    const row=rows?.get(JSON.stringify([node.region,node.source.role]));
    const ts=Number(row?.sampled_at)*1000;
    if(row?.managed!==false&&row?.state==='ok'&&['redis','mysql'].includes(row.source)&&Number.isFinite(ts)&&ts>0&&row.stats&&Object.keys(row.stats).length){
      result.set(node.key,{stats:row.stats,ts,source:row.source,error:'',errorStage:'',retryAt:0,fallbackReason:'',sshPending:false});
      continue;
    }
    const fallbackReason=error||row?.reason||(row?.managed===false?'机器未启用后台采集':row?'Redis 暂无实时采样':'机器池没有此节点的采样');
    result.set(node.key,{fallbackReason});
  }
  return result;
}
function nodeBoardStoreReading(node,reading){
  const old=nodeBoard.samples.get(node.key)||{},history=[...(old.history||[])];
  if(reading.stats&&Number(old.ts)>Number(reading.ts))return;
  if(reading.stats&&reading.ts!==old.ts)history.push(Number(reading.stats.cpu)||0);
  nodeBoard.samples.set(node.key,{...old,...reading,stats:reading.stats||old.stats,ts:reading.ts||old.ts||0,
    history:history.slice(-30)});
}
async function nodeBoardReadSsh(node,current,{force=false,interactive=false,fallbackReason=''}={}){
  if(!current()||(!force&&nodeBoard.samples.get(node.key)?.retryAt>Date.now()))return;
  const pending=Symbol(),ownsPending=()=>nodeBoard.samples.get(node.key)?.sshPending===pending;
  nodeBoardStoreReading(node,{sshPending:pending,fallbackReason});
  nodeBoardPaintPoolDetail();
  try{
    const reading=await nodeBoardLiveReading(node,interactive,current);
    if(current()&&ownsPending()&&reading)nodeBoardStoreReading(node,{...reading,sshPending:false,
      fallbackReason:reading.source==='redis'?'':fallbackReason,errorStage:'',retryAt:0});
  }catch(e){
    if(current()&&ownsPending())nodeBoardStoreReading(node,{sshPending:false,fallbackReason,error:cdpShortErr(e),
      errorStage:e.collect?'collect':'connect',retryAt:Date.now()+30000});
  }finally{
    if(ownsPending())nodeBoardStoreReading(node,{sshPending:false});
  }
}
async function nodeBoardRefresh(manual=false){
  if(!nodeBoardIsPage()||!opsUser()||nodeBoard.user!==opsUser())return;
  if(nodeBoard.previewView){
    if(manual)await nodeBoardReadAlerts(true);
    return;
  }
  if(manual)void nodeBoardReadAlerts(true);
  if(nodeBoard.busy&&nodeBoard.busy.generation===nodeBoard.generation&&nodeBoard.busy.user===opsUser()){
    if(manual){
      nodeBoard.refreshQueued=true;
      nodeBoardRenderStatus('等待下一次刷新');
    }
    return;
  }
  if(document.hidden&&!manual){nodeBoardSchedule();return}
  const generation=nodeBoard.generation,user=nodeBoard.user,start=performance.now();
  const run={generation,user};nodeBoard.busy=run;
  const current=()=>nodeBoard.busy===run&&generation===nodeBoard.generation&&user===opsUser();
  const catalog=new Map(nodeBoardCatalog().map(n=>[n.key,n]));
  const targets=nodeBoardKeys(catalog).map(key=>catalog.get(key)).filter(node=>node&&(nodeBoard.focusKeys||!nodeBoard.region||node.region===nodeBoard.region));
  const pooled=targets.filter(node=>node.kind==='machine'&&opsUsesMachinePool(node.source));
  nodeBoard.loading=new Set(pooled.map(node=>node.key));
  for(const node of targets){
    if(!nodeBoard.loading.has(node.key)&&!nodeBoard.samples.get(node.key)?.stats){
      nodeBoardStoreReading(node,{fallbackReason:'未接入机器池，可在实时详情中查看'});
    }
  }
  nodeBoardPaintReady(targets);
  if(manual)nodeBoardRenderStatus('正在刷新 '+targets.length+' 个节点…');
  try{
    // Read only cached pool snapshots in bounded batches. Each response is
    // painted immediately; the board never starts SSH or a new collection.
    const batches=[];
    for(let i=0;i<pooled.length;i+=12)batches.push(pooled.slice(i,i+12));
    await opsPool(batches,3,async batch=>{
      if(!current())return;
      const readings=await nodeBoardPoolReadings(batch);
      if(!current())return;
      for(const node of batch){
        const reading=readings.get(node.key);
        if(reading)nodeBoardStoreReading(node,reading);
        nodeBoard.loading.delete(node.key);
      }
      nodeBoardPaintReady(batch);
    });
    if(current()){nodeBoardPersistSamples();nodeBoard.lastMs=Math.round(performance.now()-start);nodeBoardRender()}
  }finally{
    if(nodeBoard.busy!==run)return;
    const valid=current();
    nodeBoard.busy=false;
    nodeBoard.loading?.clear();
    const rerun=nodeBoard.refreshQueued;nodeBoard.refreshQueued=false;
    if(nodeBoardIsPage()){
      if(rerun&&nodeBoard.user===opsUser())setTimeout(()=>nodeBoardRefresh(true),0);
      else if(valid)nodeBoardSchedule(Math.max(0,nodeBoard.interval-(performance.now()-start)));
      else nodeBoardSchedule(0);
    }
  }
}
function nodeBoardRenderStatus(text){const el=document.getElementById('nb-status');if(el)el.textContent=text}
function nodeBoardPct(value,total){
  if(value==null||value===''||!Number.isFinite(Number(value))||!Number.isFinite(Number(total))||Number(total)<=0)return null;
  return Math.min(100,Math.max(0,value*100/total));
}
function nodeBoardMetricLevel(value){
  if(value>=90)return ['urgent','紧急提示'];
  if(value>=80)return ['important','重要提示'];
  if(value>=70)return ['notice','一般提示'];
  if(value>=60)return ['attention','需关注'];
  return ['normal',''];
}
function nodeBoardMetric(label,value,sub,compact=false,loading=false){
  const known=Number.isFinite(value),pct=known?Math.min(100,Math.max(0,value)):0;
  if(!known&&loading)return `<div class="nb-metric nb-metric-loading" aria-label="${escH(label)}加载中">
    <div class="nb-metric-label"><span>${escH(label)}</span><i class="nb-skeleton nb-skeleton-value"></i></div>
    <div class="nb-skeleton nb-skeleton-meter"></div></div>`;
  const [tone,grade]=nodeBoardMetricLevel(pct);
  const display=known?pct.toFixed(1)+'%':'—';
  const meter=`<div class="nb-meter" ${known?`role="meter" aria-label="${escH(label)}使用率" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"`:'aria-hidden="true"'}><i style="width:${pct}%"></i></div>`;
  if(compact)return `<div class="nb-metric nb-metric-compact" data-level="${tone}" title="${escH([label,display,sub].filter(Boolean).join(' · '))}">
    <div class="nb-metric-label"><span>${escH(label)}</span><b>${display}</b></div>${meter}
    ${sub?`<small class="nb-metric-amount">${escH(sub)}</small>`:''}</div>`;
  return `<div class="nb-metric" data-level="${tone}">
    <div class="nb-metric-label"><span>${escH(label)}</span>${grade?`<span class="nb-metric-grade">${grade}</span>`:''}</div>
    ${meter}
    <div class="nb-metric-caption">${sub?`<small>${escH(sub)}</small>`:''}<b>${display}</b></div>
  </div>`;
}
function nodeBoardResources(st){
  return [
    {label:'CPU',value:nodeBoardPct(st?.cpu,100)},
    {label:'内存',value:nodeBoardPct(st?.mem_used,st?.mem_total),used:st?.mem_used,total:st?.mem_total},
    {label:'磁盘',value:nodeBoardPct(st?.disk_used,st?.disk_total),used:st?.disk_used,total:st?.disk_total},
  ];
}
const DS_NODE_INITIAL_ROWS=6;
const DS_NODE_FRESH_MS=25000;
let dsNodeAttention=null;

async function dsRefreshNodeAttention(){
  const panel=document.getElementById('ds-node-panel');
  if(!panel||!document.getElementById('page-dashboard')?.classList.contains('active'))return null;
  const user=opsUser(),allowed=!!user&&(canAccess('nodeboard')||canAccess('nodemon'));
  panel.hidden=document.getElementById('ds-node-kpi').hidden=!allowed;
  if(!allowed){dsNodeAttention=null;return null}
  document.getElementById('ds-node-board').hidden=!canAccess('nodeboard');

  const selected=new Set(nodeBoardRead(user).selected);
  const catalog=nodeBoardCatalog();
  const nodes=catalog.filter(node=>selected.size?selected.has(node.key):node.kind==='machine');
  const targets=nodes.filter(node=>node.kind==='machine'&&opsUsesMachinePool(node.source))
    .map(node=>({region:node.region,role:node.source.role}));
  const key=JSON.stringify([user,[...selected],targets]);
  if(dsNodeAttention?.key!==key){
    dsNodeAttention={key,user,rows:null,at:0,error:'',expanded:false,pending:null,saved:nodeBoardRestoreSamples(user)};
  }
  const state=dsNodeAttention;
  state.nodes=nodes;
  state.selected=selected.size>0;
  state.poolAvailable=opsUsesMachinePool(true);
  dsRenderNodeAttention();
  if(state.pending)return state.pending;
  if(!targets.length)return null;
  const request=opsReadMachinePool(targets).then(rows=>{
    if(dsNodeAttention!==state||opsUser()!==user)return null;
    state.rows=rows;
    state.at=Date.now();
    state.error='';
    return null;
  }).catch(error=>{
    if(dsNodeAttention!==state||opsUser()!==user)return null;
    state.error=cdpShortErr(error);
    return state.error;
  }).finally(()=>{
    state.pending=null;
    if(dsNodeAttention===state&&opsUser()===user&&document.getElementById('page-dashboard')?.classList.contains('active')){
      dsRenderNodeAttention();
    }
  });
  state.pending=request;
  return request;
}

function dsNodeAttentionReading(node,row,cached,readsFailed,now,poolAvailable){
  const stamp=Number(row?.sampled_at)*1000||0;
  const poolFresh=row?.state==='ok'&&stamp>0&&now-stamp<=DS_NODE_FRESH_MS&&row.stats;
  const sshFresh=cached?.source==='ssh'&&cached.stats&&!cached.error&&cached.ts>0&&now-cached.ts<=DS_NODE_FRESH_MS;
  const latest=sshFresh&&!poolFresh?cached:(stamp>=Number(cached?.ts||0)?{
    stats:row?.stats,ts:stamp,source:row?.source
  }:cached);
  const sample=poolFresh?{stats:row.stats,ts:stamp,source:row.source}:latest||{};
  const metrics=nodeBoardResources(sample.stats);
  const live=Boolean(poolFresh||sshFresh);
  const high=live?metrics.filter(metric=>nodeBoardMetricLevel(metric.value)[0]!=='normal'):[];
  const peak=high.reduce((max,metric)=>Math.max(max,metric.value),0);
  const [level,grade]=nodeBoardMetricLevel(peak);
  const reason=String(row?.reason||'');
  let status='',detail='',tone=level,rank=0;
  if(row?.state==='error'){
    status='采集异常';detail=reason||'机器池采集失败';tone='urgent';rank=7;
  }else if(high.length){
    status=grade;detail=high.map(metric=>`${metric.label} ${metric.value.toFixed(1)}%`).join(' · ');
    rank={urgent:6,important:5,notice:4,attention:3}[level];
  }else if(live&&metrics.every(metric=>Number.isFinite(metric.value))){
    return null;
  }else if(live){
    status='指标不完整';detail='缺少 '+metrics.filter(metric=>!Number.isFinite(metric.value)).map(metric=>metric.label).join('、');
    tone='attention';rank=2;
  }else{
    if(cached?.error){
      status='SSH 采集异常';detail=cached.error;tone='urgent';rank=7;
    }else if(row?.managed===false||node.kind==='host'||!poolAvailable){
      status='等待 SSH 采集';detail=reason||'请在节点监控中采集实时指标';tone='attention';rank=1;
    }else if(row?.state==='stale'||sample.ts){
      status='采样过期';detail=readsFailed?'机器池读取失败，当前显示旧快照':reason||'未收到新的有效采样';
      tone='important';rank=3;
    }else{
      status=readsFailed?'读数不可用':'等待采样';detail=reason||(readsFailed?'机器池读取失败':'尚无机器池采样');
      tone='attention';rank=1;
    }
  }
  return {node,sample,metrics,rank,tone,status,detail,peak,live,high:high.length>0};
}

function dsRenderNodeAttention(){
  const state=dsNodeAttention,list=document.getElementById('ds-node-list');
  if(!list||!state||state.user!==opsUser())return;
  const now=Date.now(),waiting=state.poolAvailable&&!state.rows&&!state.error&&state.nodes.some(node=>node.kind==='machine');
  const nodes=state.selected?state.nodes:state.nodes.filter(node=>
    state.rows?.get(JSON.stringify([node.region,node.source.role]))?.managed===true);
  const entries=nodes.map(node=>{
    const row=node.kind==='machine'?state.rows?.get(JSON.stringify([node.region,node.source.role])):null;
    const cached=(nodeBoard.user===state.user?nodeBoard.samples.get(node.key):null)||state.saved.get(node.key);
    return dsNodeAttentionReading(node,row,cached,state.error,now,state.poolAvailable);
  }).filter(Boolean).sort((a,b)=>b.rank-a.rank||b.peak-a.peak||a.node.region.localeCompare(b.node.region)||a.node.label.localeCompare(b.node.label));
  const count=entries.length,high=entries.filter(entry=>entry.high).length;
  const scope=state.selected?'节点大看板自选节点':'当前可见的机器池节点';
  const unavailable=!state.rows&&!state.selected;
  const sub=document.getElementById('ds-node-sub');
  sub.textContent=[scope,'CPU、内存、磁盘任一项 ≥60% 时提示',state.at?`读取于 ${fmtCn(state.at)}`:'',
    state.error?`机器池读取失败 · ${state.error}`:''].filter(Boolean).join(' · ');
  dsSetKpi('ds-node-count',waiting||unavailable?'—':count);
  dsSetKpi('ds-node-kpi-sub',waiting?'正在读取节点指标':unavailable?(state.error?'指标读取失败':'暂无机器池数据'):
    count?`${high} 台资源偏高 · ${count-high} 台采集待核对`:`已检查 ${nodes.length} 台节点`);
  const kpi=document.getElementById('ds-node-kpi');
  kpi.dataset.tone=count||state.error?'warn':waiting||unavailable?'acc':'ok';
  const openMonitor=canAccess('nodemon'),openTerminal=canAccess('monitor');
  const visible=state.expanded?entries:entries.slice(0,DS_NODE_INITIAL_ROWS);
  let empty='',message='';
  if(waiting){empty='正在读取节点指标';message='正在获取机器池采样。'}
  else if(state.error&&!state.rows){empty='节点指标读取失败';message=state.error}
  else if(!nodes.length){empty='暂无可检查的节点';message=state.poolAvailable?'机器池没有启用且可访问的节点。':'当前没有机器池实时数据。'}
  else{empty='当前暂无需关注节点';message=`已检查 ${nodes.length} 台节点的 CPU、内存和磁盘。`}
  replaceListHtml(list,visible.length?visible.map(({node,sample,metrics,tone,status,detail,live})=>{
    const region=node.kind==='machine'?(CFG.regions?.[node.region]?.name||node.region):node.region;
    const label=node.kind==='machine'?node.source.role:node.label;
    const source=sample.source==='fallback'?'后台 SSH 采样':opsMetricSourceLabel(sample.source);
    const time=nodeBoardSnapshotTime(sample.ts);
    return `<article class="ds-node-row">
      <div class="ds-node-identity"><strong>${escH(label)}</strong><small>${escH(region)}${node.host?' · '+escH(node.host):''}</small></div>
      <div class="ds-node-why"><span class="ds-node-status" data-level="${tone}">${escH(status)}</span><span>${escH(detail)}</span></div>
      <div class="ds-node-metrics" aria-label="${live?'采样指标':'上次采样指标'}">${metrics.map(metric=>{
        const known=Number.isFinite(metric.value),[level]=nodeBoardMetricLevel(metric.value);
        return `<span data-level="${live?level:'normal'}">${metric.label} <b>${known?metric.value.toFixed(1)+'%':'—'}</b></span>`;
      }).join('')}</div>
      <div class="ds-node-stamp"><span>${escH((!live&&sample.ts?'上次采样 · ':'')+(source||'暂无来源'))}</span>${time}</div>
      <div class="ds-node-actions">${openMonitor?`<button type="button" class="btn btn-s btn-xs" ${opsOn('monOpenNodeMonitorPage',node.key)}>进入运维</button>`:''}
        ${openTerminal?`<button type="button" class="btn ${openMonitor?'btn-g':'btn-s'} btn-xs" ${opsOn('nodeBoardTerminal',node.key)}>SSH 终端</button>`:''}</div>
    </article>`;
  }).join(''):`<div class="ds-node-empty"><strong>${escH(empty)}</strong><span>${escH(message)}</span></div>`);
  const more=document.getElementById('ds-node-more');
  more.hidden=count<=DS_NODE_INITIAL_ROWS;
  more.textContent=state.expanded?'收起节点列表':`查看其余 ${count-DS_NODE_INITIAL_ROWS} 台节点`;
  more.setAttribute('aria-expanded',String(state.expanded));
}

function dsToggleNodeAttention(){
  if(dsNodeAttention){dsNodeAttention.expanded=!dsNodeAttention.expanded;dsRenderNodeAttention()}
}

function dsFocusNodeAttention(){
  const title=document.getElementById('ds-node-title');
  title?.focus({preventScroll:true});
  title?.scrollIntoView({block:'nearest'});
}
function nodeBoardResourcesHtml(st,compact=false,loading=false){
  return nodeBoardResources(st).map(metric=>{
    const hasCapacity=metric.value!=null&&metric.total>0;
    const amount=hasCapacity?`${monFmtKiB(metric.used)} / ${monFmtKiB(metric.total)}`:'';
    return nodeBoardMetric(metric.label,metric.value,compact&&amount?`已用 ${amount}`:amount,compact,loading);
  }).join('');
}
function nodeBoardSnapshotTime(ts){
  if(!ts||!Number.isFinite(new Date(ts).getTime()))return '';
  return `<time class="nb-snapshot-time" datetime="${new Date(ts).toISOString()}" title="采样快照时间">${escH(fmtCn(ts))}</time>`;
}
function nodeBoardAge(ts){
  if(!ts)return'尚未采集';
  const sec=Math.max(0,Math.round((Date.now()-ts)/1000));
  if(sec<5)return'刚刚更新';
  if(sec<60)return`${sec} 秒前更新`;
  return`${Math.floor(sec/60)} 分钟前更新`;
}
function nodeBoardLoad(st){
  return String(st?.load||'—').trim().split(/\s+/).slice(0,3).join(' / ')||'—';
}
function opsMetricSourceLabel(source){
  return {redis:'Redis 实时',ssh:'SSH 实时',mysql:'MySQL 快照'}[source]||'';
}
function nodeBoardReadingStatus(sample,missing=false){
  if(sample.previewState){
    return {text:({error:'采集异常',stale:'数据已过期',waiting:'等待采集'})[sample.previewState]||'',
      tone:sample.previewState==='ok'?'ok':sample.previewState==='waiting'?'':'warn'};
  }
  if(missing)return {text:'节点已移除',tone:'warn'};
  if(sample.sshPending)return {text:'SSH 采集中',tone:''};
  if(sample.error)return {text:'SSH 采集异常',tone:'warn'};
  if(!sample.stats||!(Number(sample.ts)>0))return {text:sample.fallbackReason?'暂无快照':'等待采集',tone:''};
  const stale=Date.now()-sample.ts>Math.max(sample.source==='redis'?25000:15000,nodeBoard.interval*3);
  return stale?{text:'数据已过期',tone:'warn'}:{text:'',tone:'ok'};
}
function nodeBoardSourceBadge(sample){
  const label=opsMetricSourceLabel(sample.source)||(sample.stats?'上次采样':'');
  return label?`<span class="nb-source" title="${escH(sample.fallbackReason||label)}">${escH(label)}</span>`:'';
}
function nodeBoardActions(node){
  if(node.missing)return '';
  return `<span class="nb-card-actions"><button type="button" class="btn btn-s btn-xs" ${opsOn('nodeBoardDetail',node.key)}>实时详情</button>
    <button type="button" class="btn btn-g btn-xs" aria-label="节点操作" aria-haspopup="menu" onclick="nodeBoardContext(event)">⋯</button></span>`;
}
function nodeBoardContext(event){
  const anchor=event.target.closest('[data-node-key]');
  const node=anchor&&nodeBoardCatalog().find(item=>item.key===anchor.dataset.nodeKey);
  if(!node)return;
  event.preventDefault();
  const menu=document.getElementById('mon-ctx-menu');
  if(!menu)return;
  const button=(label,action)=>`<button type="button" class="mon-ctx-item nb-node-menu-action" role="menuitem" onclick="monHideCtxMenu();${escH(action+'('+JSON.stringify(node.key)+')')}">${label}</button>`;
  menu.innerHTML=(node.kind==='machine'?button('查看历史','nodeBoardHistory'):'')+
    (canAccess('monitor')?button('进入终端','nodeBoardTerminal'):'')+button('查看机器详细资源','nodeBoardDetail');
  const rect=(event.type==='click'?event.currentTarget:anchor).getBoundingClientRect();
  const atPointer=event.type==='contextmenu'&&(event.clientX||event.clientY);
  monPositionMenu(menu,atPointer?event.clientX:rect.right-174,atPointer?event.clientY:rect.bottom+4,174,116);
  menu.classList.add('show');
  requestAnimationFrame(()=>{monArmCtxDismiss();menu.querySelector('button')?.focus()});
}
async function nodeBoardTerminal(key){
  const node=nodeBoardCatalog().find(item=>item.key===key);
  if(!node||!canAccess('monitor'))return;
  nav('monitor');
  if(node.kind==='machine')await monConnectMach(node.id);
  else await monConnectDirect(node.id);
}
const NODE_BOARD_ALERT_LEVELS={
  critical:{rank:80,tone:'urgent',label:'紧急告警'},
  important:{rank:60,tone:'important',label:'重要告警'},
  normal:{rank:40,tone:'notice',label:'一般告警'}
};
function nodeBoardListEntries(nodes){
  return nodes.map((node,index)=>{
    const sample=node.demo?{stats:node.demo.stats,ts:node.demo.ts,previewState:node.demo.state}:nodeBoard.samples.get(node.key)||{};
    const status=nodeBoardReadingStatus(sample,node.missing);
    // Stored alert results belong to the explicit test preview only.
    const alert=node.demo?NODE_BOARD_ALERT_LEVELS[node.demo.level]:null;
    const metrics=status.tone==='ok'?nodeBoardResources(sample.stats).filter(m=>Number.isFinite(m.value)):[];
    const highest=metrics.reduce((best,m)=>!best||m.value>best.value?m:best,null);
    const peak=highest?.value??0;
    const [tone,grade]=nodeBoardMetricLevel(peak);
    const metricRank={urgent:65,important:50,notice:30,attention:20}[tone]||0;
    const failed=Boolean(sample.error||sample.previewState==='error');
    const rank=alert?.rank??(highest?metricRank:-1);
    const mark=alert?{...alert,event:node.demo.event}:
      grade?{tone,label:highest.label+' '+grade,event:highest.label+' '+peak.toFixed(1)+'%'}:
      failed?{tone:'attention',label:'采集异常'}:null;
    return {node,sample,status,mark,rank,peak,index};
  });
}
function nodeBoardListHtml(entries,urgentFirst=false){
  if(!entries.length)return '';
  const groups=new Map();
  if(urgentFirst){
    groups.set(entries.some(entry=>entry.node.demo)?'紧急优先 · 测试预览':'紧急优先 · 实时资源使用率',[...entries].sort((a,b)=>b.rank-a.rank||b.peak-a.peak||a.index-b.index));
  }else{
    for(const entry of entries){
      const group=entry.node.regionLabel||entry.node.region;
      if(!groups.has(group))groups.set(group,[]);
      groups.get(group).push(entry);
    }
  }
  return [...groups].map(([region,items])=>`<section class="nb-region-list"><header><strong>${escH(region)}</strong><span>${items.length} 个节点</span></header><div class="nb-list-rows">${items.map(({node,sample,status,mark})=>{
    const st=sample.stats;
    const details=[urgentFirst?(node.regionLabel||node.region):'',st?.hostname||node.host,node.role].filter(Boolean).join(' · ');
    const demoAction=node.demo?.id?`<span class="nb-card-actions"><button type="button" class="btn btn-s btn-xs"
      ${opsOn('dsOpenAlertRecord',node.demo.id)}>告警详情</button></span>`:'';
    return `<div class="nb-list-row" data-node-key="${escH(node.key)}" data-priority="${escH(mark?.tone||'')}">
      <div class="nb-list-main"><span class="nb-list-dot ${escH(status.tone)}"></span><div><strong>${escH(node.label)}</strong><small title="${escH(details)}">${escH(details||'—')}</small></div></div>
      <div class="nb-list-metrics">${nodeBoardResourcesHtml(st,true,!!nodeBoard.loading?.has(node.key))}</div>
      <div class="nb-list-status ${escH(status.tone)}" title="${escH(sample.error||sample.fallbackReason||mark?.event||'')}">
        ${mark?`<span class="nb-list-priority" data-tone="${escH(mark.tone)}">${escH(mark.label)}</span>`:''}
        ${status.text&&status.text!==mark?.label?`<span>${escH(status.text)}</span>`:''}
        ${nodeBoardSnapshotTime(sample.ts)}
        ${node.demo?'<span class="nb-source">测试样本</span>':nodeBoardSourceBadge(sample)}
      </div>${node.demo?demoAction:nodeBoardActions(node)}
    </div>`;
  }).join('')}</div></section>`).join('');
}
// Keep existing meters and controls mounted across refreshes. Replacing the
// entire grid restarts meter transitions and drops keyboard focus.
const nodeBoardMarkup = new WeakMap();
function nodeBoardSetMarkup(element,markup){
  if(nodeBoardMarkup.get(element)===markup)return;
  element.innerHTML=markup;nodeBoardMarkup.set(element,markup);
}
function nodeBoardPatchNode(current, next){
  if(current.nodeType!==next.nodeType || current.nodeName!==next.nodeName){
    current.replaceWith(next.cloneNode(true));return;
  }
  if(current.nodeType===3 || current.nodeType===8){
    if(current.nodeValue!==next.nodeValue)current.nodeValue=next.nodeValue;
    return;
  }
  if(current.nodeType!==1 || current.isEqualNode(next))return;
  for(const attr of [...current.attributes])if(!next.hasAttribute(attr.name))current.removeAttribute(attr.name);
  for(const attr of [...next.attributes])if(current.getAttribute(attr.name)!==attr.value)current.setAttribute(attr.name,attr.value);
  const oldChildren=[...current.childNodes],newChildren=[...next.childNodes];
  for(let i=0;i<newChildren.length;i++){
    if(i<oldChildren.length)nodeBoardPatchNode(oldChildren[i],newChildren[i]);
    else current.appendChild(newChildren[i].cloneNode(true));
  }
  for(let i=newChildren.length;i<oldChildren.length;i++)oldChildren[i].remove();
}
function nodeBoardPatchGrid(grid,markup){
  if(nodeBoardMarkup.get(grid)===markup && grid.childNodes.length)return;
  const template=document.createElement('template');template.innerHTML=markup;
  const existing=[...grid.childNodes], incoming=[...template.content.childNodes];
  const keyed=new Map(existing.filter(n=>n.nodeType===1&&n.dataset.nodeKey).map(n=>[n.dataset.nodeKey,n]));
  for(let i=0;i<incoming.length;i++){
    const next=incoming[i], key=next.nodeType===1?next.dataset.nodeKey:null;
    const current=key?keyed.get(key):grid.childNodes[i];
    const at=grid.childNodes[i]||null;
    if(current&&current.parentNode===grid&&(!key||current.dataset.nodeKey===key)){
      if(current!==at)grid.insertBefore(current,at);
      nodeBoardPatchNode(current,next);
    }else grid.insertBefore(next.cloneNode(true),at);
  }
  while(grid.childNodes.length>incoming.length)grid.lastChild.remove();
  nodeBoardMarkup.set(grid,markup);
}
// Local filters use the same cached samples and alert ranks as the board.
const nodeBoardTools=(() => {
  const state={filter:'all',search:'',previousView:null};
  let entries=[],owner=null,total=0,preview=false;
  const el=id=>document.getElementById(id);
  const classify=entry=>{
    const sampling=!!(entry.node.missing||entry.sample.error||entry.sample.previewState==='error'||entry.status.tone==='warn');
    return {sampling,urgent:entry.rank>=50,attention:entry.rank>=20&&entry.rank<50};
  };
  const matches=(entry,filter,search)=>{
    const flags=classify(entry);
    const text=[entry.node.label,entry.node.role,entry.node.host,entry.node.region,entry.node.regionLabel,
      entry.sample.stats?.hostname,entry.node.source?.ip].filter(Boolean).join(' ').toLocaleLowerCase();
    return (filter==='all'||flags[filter]) && (!search||text.includes(search));
  };
  function apply(){
    if(!nodeBoardIsPage()||nodeBoard.user!==opsUser())return;
    const grid=el('nb-grid'),tools=document.querySelector('.nb-tools');
    if(!grid||!tools)return;
    const byKey=new Map(entries.map(entry=>[entry.node.key,entry]));
    const search=state.search.trim().toLocaleLowerCase();
    let visible=0;
    for(const row of grid.querySelectorAll('[data-node-key]')){
      const entry=byKey.get(row.dataset.nodeKey);
      const show=!!entry&&matches(entry,state.filter,search);
      row.hidden=!show;
      if(show)visible++;
    }
    for(const group of grid.querySelectorAll('.nb-region-list')){
      const count=group.querySelectorAll('[data-node-key]:not([hidden])').length;
      group.hidden=!count;
      const label=group.querySelector('header span');
      if(label)label.textContent=count+' 个节点';
    }
    for(const button of tools.querySelectorAll('[data-nb-filter]')){
      const key=button.dataset.nbFilter;
      const count=key==='all'?entries.length:entries.filter(entry=>classify(entry)[key]).length;
      const badge=button.querySelector('b');
      if(badge.textContent!==String(count))badge.textContent=count;
      button.setAttribute('aria-pressed',String(state.filter===key));
    }
    const sort=el('nb-tool-sort');
    const view=preview?nodeBoard.previewView:nodeBoard.view;
    sort.setAttribute('aria-pressed',String(view==='severity'));
    el('nb-tool-empty').hidden=!!visible||!entries.length||(state.filter==='all'&&!search);
    nodeBoardRenderStatus((preview?'开发库测试预览 · ':'')+'已展示 '+visible+' / '+total+' 个节点'+
      (!preview&&nodeBoard.lastMs?' · 本轮 '+nodeBoard.lastMs+'ms':''));
    const reset=tools.querySelector('.nb-tool-reset');
    reset.disabled=state.filter==='all'&&!search;
  }
  const sync=(rows,selectedCount,isPreview)=>{
    if(owner!==nodeBoard.user||preview!==isPreview){
      state.filter='all';state.search='';state.previousView=null;
      el('nb-tool-search').value='';
    }
    owner=nodeBoard.user;entries=rows;total=selectedCount;preview=isPreview;
    apply();
  };
  const filter=key=>{
    if(!['all','urgent','attention','sampling'].includes(key))return;
    state.filter=key;apply();
  };
  const search=value=>{state.search=String(value||'');apply()};
  const sort=()=>{
    const key=preview?'previewView':'view';
    if(nodeBoard[key]==='severity'){
      nodeBoard[key]=state.previousView||(key==='previewView'?'list':'cards');
      state.previousView=null;
    }else{
      state.previousView=nodeBoard[key];nodeBoard[key]='severity';
    }
    nodeBoardRender();
  };
  const reset=()=>{
    state.filter='all';state.search='';el('nb-tool-search').value='';apply();
  };
  return {sync,filter,search,sort,reset};
})();

function nodeBoardCardHtml(node){
    const sample=nodeBoard.samples.get(node.key)||{},st=sample.stats;
    const status=nodeBoardReadingStatus(sample,node.missing);
    const note=node.missing?'请重新选择或移除此节点':sample.error||sample.fallbackReason||'';
    const points=(sample.history||[]).map((v,i,a)=>`${(i*160/Math.max(1,a.length-1)).toFixed(1)},${(30-Math.min(100,v)*.28).toFixed(1)}`).join(' ');
    const facts=`<div class="nb-facts">
        <span><small>主机名</small><b>${escH(st?.hostname||node.host||'—')}</b></span>
        <span><small>角色 / CPU</small><b>${escH(node.role||'—')} · ${escH(st?.cores||'—')} 核</b></span>
        <span><small>系统负载</small><b>${escH(nodeBoardLoad(st))}</b></span>
        <span><small>Swap</small><b>${st?.swap_total?escH(monFmtKiB(st.swap_used)+' / '+monFmtKiB(st.swap_total)):st?.swap_total===0?'未启用':'—'}</b></span>
        <span><small>时区</small><b>${escH(st?.timezone||'—')}</b></span>
        <span><small>数据年龄</small><b>${escH(nodeBoardAge(sample.ts))}</b></span>
      </div>`;
    return `<article class="nb-node" data-node-key="${escH(node.key)}">
      <header><span class="nb-node-icon">${workspaceIcon('server')}</span><div><span class="nb-region">${escH(node.region)}</span><h3>${escH(node.label)}</h3><p>${escH(st?.hostname||node.host||'—')}</p></div>${status.text?`<span class="nb-state ${status.tone}"><i></i>${status.text}</span>`:''}</header>
      <div class="nb-node-meta"><span>${escH(node.host||'—')}</span><span>${st?escH(st.cores+' 核 · '+monFmtKiB(st.mem_total)):'尚无资源数据'}</span></div>
      <div class="nb-metrics">${nodeBoardResourcesHtml(st,false,!!nodeBoard.loading?.has(node.key))}</div>
      ${facts}
      <div class="nb-node-bottom"><div class="nb-net"><span>↓ ${st?.net_rx_rate!=null?monFmtBytes(st.net_rx_rate):'—'}</span><span>↑ ${st?.net_tx_rate!=null?monFmtBytes(st.net_tx_rate):'—'}</span><small>${st?'运行 '+monFmtUptime(st.uptime):'连接后显示运行时长'}</small></div><svg class="nb-spark" viewBox="0 0 160 34" role="img" aria-label="最近 CPU 采样趋势"><polyline points="${points}"/></svg></div>
      <p class="nb-reading-note ${status.tone}" title="${escH(note)}">${escH(note)}</p>
      <footer><span class="nb-reading-source">${nodeBoardSourceBadge(sample)}${nodeBoardSnapshotTime(sample.ts)||'尚未采集'}</span>${nodeBoard.focusKeys?'<button type="button" class="btn btn-s btn-xs" onclick="nodeBoardClearFocus()">返回所选节点</button>':''}${nodeBoardActions(node)}</footer>
    </article>`;

}

// Update only completed nodes. Sorting and aggregate counters settle once per round.
function nodeBoardPaintReady(nodes){
  const grid=document.getElementById('nb-grid');
  if(!grid?.querySelectorAll||!nodeBoardIsPage()||nodeBoard.user!==opsUser()||nodeBoard.previewView)return;
  const list=!nodeBoard.focusKeys&&nodeBoard.view!=='cards';
  const existing=new Map(Array.from(grid.querySelectorAll('[data-node-key]'),el=>[el.dataset.nodeKey,el]));
  const template=document.createElement('template');
  for(const node of nodes){
    const old=existing.get(node.key);
    if(!old)continue;
    template.innerHTML=list?nodeBoardListHtml(nodeBoardListEntries([node]),nodeBoard.view==='severity'):nodeBoardCardHtml(node);
    const next=template.content.querySelector('[data-node-key]');
    if(next){nodeBoardPatchNode(old,next);nodeBoardMarkup.delete(grid)}
  }
}
function nodeBoardRender(){
  if(!nodeBoardIsPage()||nodeBoard.user!==opsUser())return;
  const catalog=new Map(nodeBoardCatalog().map(n=>[n.key,n]));const region=document.getElementById('nb-region').value;
  const alertData=nodeBoard.alertRead?.user===nodeBoard.user?nodeBoard.alertRead.data:null;
  const preview=Boolean(nodeBoard.previewView&&alertData?.preview?.length);
  const view=preview?nodeBoard.previewView:nodeBoard.focusKeys?'cards':nodeBoard.view;
  const listMode=view!=='cards';
  const selected=preview?alertData.preview.map(demo=>({demo,key:'demo:'+demo.id,label:demo.label,region:demo.region,regionLabel:demo.region_label,role:demo.role})):
    nodeBoardKeys(catalog).map(key=>catalog.get(key)||{key,label:'节点已从配置移除',region:'配置已变更',host:'',missing:true});
  const viewPicker=document.getElementById('nb-view');
  if(viewPicker){viewPicker.value=view;const cards=viewPicker.options?.[0];if(cards)cards.disabled=preview}
  const previewButton=document.getElementById('nb-preview');
  if(previewButton){previewButton.hidden=!alertData?.preview?.length;previewButton.setAttribute('aria-pressed',String(preview));
    previewButton.textContent=preview?'退出测试预览':'测试预览'}
  const entries=nodeBoardListEntries(selected);
  let healthy=0,warning=0,failed=0;
  for(const {node,sample,rank} of entries){
    if(node.missing||sample.error||sample.previewState==='error')failed++;
    else if(rank)warning++;
    else healthy++;
  }
  nodeBoardSetMarkup(document.getElementById('nb-summary'),[['已选节点',selected.length,'server'],['状态正常',healthy,'activity'],['风险或等待采样',warning,'clock'],['连接或采集异常',failed,'network']].map(([label,count,icon])=>`<div><span class="nb-summary-ic">${workspaceIcon(icon)}</span><span>${label}<b>${count}</b></span></div>`).join(''));
  const grid=document.getElementById('nb-grid'),scroll=grid.scrollTop;
  const scoped=entries.filter(({node})=>nodeBoard.focusKeys||!region||node.region===region);
  const visible=scoped.map(entry=>entry.node);
  const cardHtml=listMode?'':visible.map(nodeBoardCardHtml).join('');
  const emptyHtml=`<div class="nb-empty">${workspaceIcon('activity')}<h3>${selected.length?'当前大区没有已选节点':'建立你的节点看板'}</h3><p>${selected.length?'切换大区，或添加其他节点。':'选择需要关注的节点，集中查看基础信息和资源状态。'}</p><button class="btn btn-p" onclick="nodeBoardChoose()">选择节点</button></div>`;
  grid.classList.toggle('nb-list-mode',listMode);
  nodeBoardPatchGrid(grid,(listMode?nodeBoardListHtml(scoped,view==='severity'):cardHtml)||emptyHtml);
  grid.oncontextmenu=preview?null:nodeBoardContext;
  if(grid.scrollTop!==scroll)grid.scrollTop=scroll;
  nodeBoardPaintPoolDetail();
  nodeBoardTools.sync(scoped,selected.length,preview);
}
function opsModal(id,title,body,footer=''){
  let modal=document.getElementById(id);
  if(!modal){modal=document.createElement('div');modal.className='mo';modal.id=id;document.body.appendChild(modal)}
  modal.innerHTML=`<div class="md ops-dialog"><div class="md-hd"><span class="md-ttl">${escH(title)}</span><button type="button" class="btn btn-g btn-sm" aria-label="关闭" ${opsOn('closeMo',id)}>✕</button></div><div class="md-bd ops-dialog-body">${body}</div>${footer?'<div class="md-ft">'+footer+'</div>':''}</div>`;
  openMo(id);return modal;
}
function nodeBoardChoose(){
  nodeBoard.draft=new Set(nodeBoard.selected);
  opsModal('mo-nodeboard','选择看板节点',`<div class="nb-choose-top"><input class="fi" id="nb-choose-search" placeholder="搜索大区、节点名称或 IP" oninput="nodeBoardChooseFilter()"><button class="btn btn-s" onclick="nodeBoardChooseAll(true)">全选当前结果</button><button class="btn btn-g" onclick="nodeBoardChooseAll(false)">清除当前结果</button></div><div id="nb-choose-list"></div>`, `<button class="btn btn-g" onclick="closeMo('mo-nodeboard')">取消</button><button class="btn btn-p" onclick="nodeBoardChooseApply()">应用选择</button>`);
  nodeBoardChooseFilter();
}
function nodeBoardChooseFilter(){
  const q=String(document.getElementById('nb-choose-search').value||'').toLowerCase();
  const list=nodeBoardCatalog().filter(n=>[n.label,n.region,n.host].join(' ').toLowerCase().includes(q));
  const groups=new Map();list.forEach(n=>{if(!groups.has(n.region))groups.set(n.region,[]);groups.get(n.region).push(n)});
  document.getElementById('nb-choose-list').innerHTML=[...groups].map(([region,nodes])=>`<section><h4>${escH(region)} <span>${nodes.length}</span></h4>${nodes.map(n=>`<label class="nb-choose-row"><input type="checkbox" value="${escH(n.key)}" ${nodeBoard.draft.has(n.key)?'checked':''} onchange="nodeBoardChooseToggle(this)"><span>${escH(n.label)}<small>${escH(n.host)} · ${escH(n.role)}</small></span></label>`).join('')}</section>`).join('')||'<div class="sw-empty">无匹配节点</div>';
}
function nodeBoardChooseToggle(input){if(input.checked)nodeBoard.draft.add(input.value);else nodeBoard.draft.delete(input.value)}
function nodeBoardChooseAll(checked){document.querySelectorAll('#nb-choose-list input').forEach(el=>{el.checked=checked;nodeBoardChooseToggle(el)})}
function nodeBoardChooseApply(){
  const available=new Set(nodeBoardCatalog().map(n=>n.key));nodeBoard.selected=[...nodeBoard.draft].filter(key=>available.has(key)).slice(0,200);
  nodeBoard.generation++;nodeBoardSave();closeMo('mo-nodeboard');nodeBoardRender();nodeBoardRefresh(true);
}
const monitorAlertsState={view:'history',groupFilter:'',writeVersion:0,saving:false,historyPage:1,historyPageSize:20,historyQuery:'',historyTotal:0,historyPages:1,historyLoading:false,historyLoadedAt:0,historyRequest:0,historyUser:null,historyKey:'',historyRecords:[],historyExpanded:new Map()};
const MONITOR_ALERT_CHANNELS={
  inbox:{label:'站内信',icon:'mail'},email:{label:'邮件',icon:'mail'},dingtalk:{label:'钉钉',icon:'bell'},http:{label:'Webhook URL',icon:'network'},
};
function monitorAlertsCfg(){return typeof ensureOpsMonitorCfg==='function'?ensureOpsMonitorCfg().node_alerts:null}
function monitorAlertsMachines(){return nodeBoardCatalog().filter(n=>n.kind==='machine')}
function monitorAlertsMetricLabel(metric){return ({cpu:'CPU 使用率',mem:'内存使用率',disk:'根目录磁盘使用率',swap:'Swap 使用率',load1:'系统负载（1 分钟）'})[metric]||metric||'指标'}
function monitorAlertsOpLabel(op){return ({gte:'≥',gt:'>',lte:'≤',lt:'<'})[op]||'≥'}
function monitorAlertsGroups(){
  const all=monitorAlertsMachines();
  return [{id:'',name:'全部大区机器',machine_ids:all.map(m=>String(m.id)),builtin:true,enabled:true},...(monitorAlertsCfg()?.groups||[])];
}
function monitorAlertsGroup(id){return monitorAlertsGroups().find(g=>String(g.id||'')===String(id||''))||monitorAlertsGroups()[0]}
function monitorAlertsRuleGroupIds(rule){
  const values=Array.isArray(rule?.group_ids)?rule.group_ids:[rule?.group_id];
  return [...new Set(values.map(value=>String(value||'')))];
}
function monitorAlertsSyncTargets(){
  const cfg=monitorAlertsCfg();if(!cfg)return;
  cfg.machine_ids=[...new Set((cfg.groups||[]).flatMap(g=>g.machine_ids||[]).concat((cfg.rules||[]).some(r=>monitorAlertsRuleGroupIds(r).includes(''))?monitorAlertsMachines().map(m=>m.id):[]).map(String).filter(Boolean))].slice(0,200);
}
function monitorAlertsDuration(seconds){const n=Math.max(0,Number(seconds)||0);if(!n)return'立即';if(n%60===0)return`${n/60} 分钟`;return`${n} 秒`}
function monitorAlertsKindLabel(kind){return ({resource:'资源指标',heartbeat:'采集心跳',docker_service:'Docker 服务',swarm_restart:'Swarm 副本 / 重启'})[kind]||'资源指标'}
const MONITOR_ANALYSIS_PIPELINES=[['heartbeat','节点失联'],['cpu','CPU 异常'],['memory','内存与 OOM'],
  ['disk','磁盘与 I/O'],['service','容器与服务恢复']];
function rMonitorAlerts({restoreView=true}={}){
  const cfg=monitorAlertsCfg();if(!cfg)return;
  if(restoreView)try{monitorAlertsState.view=localStorage.getItem('cdp_monitor_alert_view')||'history'}catch(_){}
  if(monitorAlertsState.view==='detail'&&typeof ac!=='undefined'&&ac.user!==getActiveUserId())monitorAlertsState.view='history';
  const enabled=document.getElementById('ma-enabled');if(enabled)enabled.checked=cfg.enabled!==false&&!!cfg.auto?.enabled;
  const interval=document.getElementById('ma-interval');if(interval)interval.value=String([1,3,5,10].includes(Number(cfg.auto?.interval_min))?Number(cfg.auto.interval_min):1);
  monitorAlertsSetView(monitorAlertsState.view,false);
  monitorAlertsRenderAll();
}
function monitorAlertsSetView(view,persist=true){
  const panels=['rules','history','policies','windows','detail'];
  monitorAlertsState.view=panels.includes(view)?view:'history';
  const page=document.getElementById('page-monitoralerts');
  if(page)page.dataset.alertView=monitorAlertsState.view;
  if(persist)try{localStorage.setItem('cdp_monitor_alert_view',monitorAlertsState.view)}catch(_){}
  document.querySelectorAll('#page-monitoralerts .ma-tab').forEach(btn=>{const on=btn.dataset.maView===(monitorAlertsState.view==='detail'?'history':monitorAlertsState.view);btn.classList.toggle('on',on);btn.setAttribute('aria-selected',String(on))});
  panels.forEach(key=>document.getElementById('ma-panel-'+key)?.classList.toggle('on',key===monitorAlertsState.view||(key==='history'&&monitorAlertsState.view==='detail')));
  if(typeof acEnter==='function')acEnter(monitorAlertsState.view);
  if(monitorAlertsState.view==='history')monitorAlertsRenderHistory();
}
function monitorAlertsRenderAll(){
  if(monitorAlertsBaselineState&&monitorAlertsBaselineState.user!==getActiveUserId()){closeMo('mo-monitor-baseline');document.getElementById('mo-monitor-baseline')?.replaceChildren();monitorAlertsBaselineState=null}
  monitorAlertsRenderSummary();monitorAlertsRenderGroups();monitorAlertsRenderRules();if(monitorAlertsState.view==='history')monitorAlertsRenderHistory();
  const readOnly=!!monitorAlertsCfg()?.shared_read_only;
  document.querySelectorAll('#page-monitoralerts .ma-head-actions input,#page-monitoralerts .ma-head-actions select,#page-monitoralerts .ma-head-actions button,#page-monitoralerts button[onclick*="OpenGroup"],#page-monitoralerts button[onclick*="OpenRule"],#page-monitoralerts .ma-group-actions button,#page-monitoralerts .ma-rule-side input,#page-monitoralerts .ma-rule-side button').forEach(el=>{el.disabled=readOnly});
}
async function monitorAlertsPersist(clearHistory=false){
  const cfg=monitorAlertsCfg();
  if(!cfg?.shared_monitor)return opsmonPersist();
  if(cfg.shared_read_only)return {ok:false,error:'仅管理员可修改公共监控'};
  if(monitorAlertsState.saving)return {ok:false,error:'监控设置正在保存'};
  const user=getActiveUserId();
  monitorAlertsState.saving=true;
  monitorAlertsState.writeVersion++;
  try{
    const result=await cdpApiCall('save_node_monitor',cfg,clearHistory,user);
    if(getActiveUserId()!==user)return {ok:false,stale:true};
    if(result?.ok===false)toast('err','公共监控保存失败',result.error||'');
    if(result?.ok&&result.node_alerts)CFG.ops_monitor.node_alerts=result.node_alerts;
    return result;
  }catch(error){
    toast('err','公共监控保存失败',String(error));
    return {ok:false,error:String(error)};
  }finally{
    monitorAlertsState.saving=false;
    monitorAlertsState.writeVersion++;
  }
}
function monitorAlertsRenderSummary(){
  const host=document.getElementById('ma-summary'),cfg=monitorAlertsCfg();if(!host||!cfg)return;
  const rules=(cfg.rules||[]).filter(r=>r.enabled!==false),groups=(cfg.groups||[]).filter(g=>g.enabled!==false);
  const bound=rules.filter(r=>Array.isArray(r.notify_ways)&&r.notify_ways.length).length;
  const last=cfg.last_result||{},on=cfg.enabled!==false&&!!cfg.auto?.enabled&&(cfg.shared_monitor||ensureOpsMonitorCfg().alerts_enabled!==false);
  host.innerHTML=`<div><span class="ma-summary-icon">${workspaceIcon('activity')}</span><span>运行状态<b class="${on?'c-ok':'tc3'}">${on?'后台运行':'已停用'}</b></span></div><div><span class="ma-summary-icon">${workspaceIcon('list')}</span><span>启用规则<b>${rules.length}</b></span></div><div><span class="ma-summary-icon">${workspaceIcon('users')}</span><span>自定义分组<b>${groups.length}</b></span></div><div><span class="ma-summary-icon">${workspaceIcon('bell')}</span><span>已绑定通知规则<b>${bound} / ${rules.length}</b></span></div><div><span class="ma-summary-icon">${workspaceIcon(last.alerts?'bell':'check')}</span><span>最近检查<b class="${last.alerts?'c-err':''}">${last.at?(last.alerts?last.alerts+' 项触发':'正常'):'未执行'}</b></span></div>`;
}
async function monitorAlertsToggleEnabled(on){
  const cfg=monitorAlertsCfg();if(!cfg)return;cfg.enabled=!!on;cfg.auto=cfg.auto||{};cfg.auto.enabled=!!on;cfg.auto.mode='interval';monitorAlertsSyncTargets();
  const r=await monitorAlertsPersist();if(r?.ok===false)return;try{workspaceInitRuntime();workspaceRefreshRuntime()}catch(_){}monitorAlertsRenderAll();toast('ok',on?'后台监控已启用':'后台监控已停用',on?`资源随采样判断，每 ${cfg.auto.interval_min||1} 分钟补查`:'不会继续采集或发出通知');
}
async function monitorAlertsSaveInterval(value){const cfg=monitorAlertsCfg();if(!cfg)return;cfg.auto=cfg.auto||{};cfg.auto.mode='interval';cfg.auto.interval_min=Math.max(1,Number(value)||1);if((await monitorAlertsPersist())?.ok===false)return;toast('ok','检查间隔已保存',`资源随采样判断，每 ${cfg.auto.interval_min} 分钟补查并检查心跳和服务状态`)}
async function monitorAlertsRunNow(){
  const cfg=monitorAlertsCfg();if(!cfg?.auto?.enabled){toast('warn','请先启用后台监控','启用后才能提交立即检查');return}
  await workspaceRunTask('node');setTimeout(()=>{workspaceRefreshRuntime();rMonitorAlerts({restoreView:false})},700);
}
function monitorAlertsToggleGroups(button){
  const open=document.getElementById('ma-panel-rules').classList.toggle('show-groups');
  button.setAttribute('aria-expanded',String(open));
  if(!open&&monitorAlertsState.groupFilter)monitorAlertsSelectGroup('');
}
function monitorAlertsSelectGroup(id){monitorAlertsState.groupFilter=String(id||'');monitorAlertsRenderGroups();monitorAlertsRenderRules()}
function monitorAlertsRenderGroups(){
  const host=document.getElementById('ma-group-list');if(!host)return;const machines=new Map(monitorAlertsMachines().map(m=>[String(m.id),m]));
  const settings=monitorAlertsCfg();
  const aliases=new Map([...machines].map(([id,m])=>[m.region+':'+m.source.role,id]));
  host.innerHTML=monitorAlertsGroups().map(g=>{
    const dynamic=g.id==='machine_pool'||g.builtin,key=g.id==='machine_pool'?'machine_pool':'all';
    const ignored=new Set((dynamic?settings.dynamic_exclusions?.[key]||[]:[]).map(id=>aliases.get(id)||id));
    const ids=(g.machine_ids||[]).map(id=>aliases.get(id)||String(id)).filter(id=>machines.has(id)&&!ignored.has(id)),regions=[...new Set(ids.map(id=>machines.get(String(id))?.region).filter(Boolean))];
    const selected=String(g.id||'')===monitorAlertsState.groupFilter;
    return `<article class="ma-group ${selected?'active':''}" onclick='monitorAlertsSelectGroup(${JSON.stringify(g.id||'')})'><div class="ma-group-top"><span class="ma-group-dot"></span><div><strong>${escH(g.name)}</strong><small>${ids.length} 台机器 · ${regions.length?escH(regions.join(' / ')):'暂无节点'}</small></div><span class="ma-group-count">${ids.length}</span></div>${dynamic?`<p>动态聚合 · 按大区展示 · 单机计时</p>${settings.shared_read_only?'':`<div class="ma-group-actions"><button type="button" onclick="event.stopPropagation();monitorAlertsOpenExclusions('${key}')">排除设备 · ${ignored.size} 台</button></div>`}`:`<div class="ma-group-actions"><button type="button" onclick='event.stopPropagation();monitorAlertsOpenGroup(${JSON.stringify(g.id)})'>编辑</button><button type="button" class="c-err" onclick='event.stopPropagation();monitorAlertsDeleteGroup(${JSON.stringify(g.id)})'>删除</button></div>`}</article>`;
  }).join('');
}
function monitorAlertsOpenGroup(id=''){
  const cfg=monitorAlertsCfg(),group=(cfg?.groups||[]).find(g=>g.id===id),chosen=new Set((group?.machine_ids||[]).map(String)),groups=new Map();
  monitorAlertsMachines().forEach(m=>{if(!groups.has(m.region))groups.set(m.region,[]);groups.get(m.region).push(m)});
  const targets=[...groups].map(([region,items])=>`<section class="ma-target-region"><header><strong>${escH(region)}</strong><button type="button" onclick="monitorAlertsGroupRegionToggle(this,true)">全选</button></header>${items.map(m=>`<label><input type="checkbox" data-ma-group-machine value="${escH(m.id)}" ${chosen.has(String(m.id))?'checked':''}><span>${escH(m.label)}<small>${escH(m.host)} · ${escH(m.role)}</small></span></label>`).join('')}</section>`).join('')||'<div class="ops-muted">暂无已配置的大区机器。</div>';
  opsModal('mo-monitor-alert-group',group?'编辑监控分组':'新建监控分组',`<input type="hidden" id="ma-group-id" value="${escH(group?.id||'')}"><div class="fg"><label class="fl">分组名称 *</label><input class="fi" id="ma-group-name" value="${escH(group?.name||'')}" placeholder="如：生产核心服务 / 分组 1"></div><div class="ma-target-tools"><span>选择该组需要持续监控的机器</span><div><button type="button" onclick="monitorAlertsGroupToggleAll(true)">全部选择</button><button type="button" onclick="monitorAlertsGroupToggleAll(false)">清空</button></div></div><div class="ma-target-grid">${targets}</div>`,`<button type="button" class="btn btn-g" onclick="closeMo('mo-monitor-alert-group')">取消</button><button type="button" class="btn btn-p" onclick="monitorAlertsSaveGroup()">保存分组</button>`);
}
function monitorAlertsGroupToggleAll(on){document.querySelectorAll('[data-ma-group-machine]').forEach(el=>el.checked=!!on)}
function monitorAlertsGroupRegionToggle(btn,on){btn.closest('.ma-target-region')?.querySelectorAll('[data-ma-group-machine]').forEach(el=>el.checked=!!on)}
async function monitorAlertsSaveGroup(){
  const cfg=monitorAlertsCfg(),id=document.getElementById('ma-group-id')?.value||'',name=String(document.getElementById('ma-group-name')?.value||'').trim(),machine_ids=[...document.querySelectorAll('[data-ma-group-machine]:checked')].map(el=>String(el.value));
  if(!name){toast('warn','请填写分组名称','');return}if(!machine_ids.length){toast('warn','请至少选择一台机器','');return}
  const row={id:id||opsmonNewId('mag'),name,machine_ids,enabled:true},index=(cfg.groups||[]).findIndex(g=>g.id===id);if(index>=0)cfg.groups[index]=row;else cfg.groups.push(row);
  monitorAlertsSyncTargets();if((await monitorAlertsPersist())?.ok===false)return;closeMo('mo-monitor-alert-group');monitorAlertsState.groupFilter=row.id;monitorAlertsRenderAll();toast('ok','监控分组已保存',`${name} · ${machine_ids.length} 台机器`);
}
async function monitorAlertsDeleteGroup(id){
  const cfg=monitorAlertsCfg(),group=(cfg?.groups||[]).find(g=>g.id===id);if(!group||!await cdpConfirm(`删除监控分组“${group.name}”？多分组规则会移除此分组，若没有其他分组则改为全部大区机器。`,{title:'删除监控分组',danger:true}))return;
  cfg.groups=cfg.groups.filter(g=>g.id!==id);(cfg.rules||[]).forEach(r=>{const ids=monitorAlertsRuleGroupIds(r).filter(value=>value!==String(id));r.group_ids=ids.length?ids:[''];r.group_id=r.group_ids[0]});monitorAlertsSyncTargets();await monitorAlertsPersist();monitorAlertsState.groupFilter='';monitorAlertsRenderAll();
}
function monitorAlertsConfiguredLevels(rule){
  if(rule.type==='resource'&&Array.isArray(rule.alert_levels)){
    return Object.keys(OPSMON_ALERT_LEVELS).map(level=>rule.alert_levels.find(row=>row?.alert_level===level)).filter(Boolean);
  }
  return [{...rule,alert_level:opsmonAlertLevel(rule.alert_level)}];
}
function monitorAlertsConditionText(rule){
  const ids=monitorAlertsRuleGroupIds(rule),dynamic=id=>!id||id==='machine_pool';
  const names=ids.map(id=>monitorAlertsGroup(id).name).join('、')||'全部大区机器';
  const timing=rule.type==='swarm_restart'?'按机器和服务独立检测':'单机计时';
  const group=names+(ids.some(dynamic)?' · 动态聚合 · '+timing:'')+(rule.incident_logs?.enabled?' · 采集异常日志':'');
  const scope=ids.every(dynamic)?'每台机器':rule.aggregate==='all'?'全部机器':rule.aggregate==='avg'?'平均值':'任一机器';
  const duration=monitorAlertsDuration(rule.duration_sec);
  if(rule.type==='heartbeat')return `${group} · 每台机器 ${duration}未收到有效采样`;
  if(rule.service_name==='*'&&rule.type==='swarm_restart')return group+' · 全部 Swarm 服务 · 本机基准中的服务缺失或副本异常 · '+duration;
  if(rule.service_name==='*'&&rule.type==='docker_service')return group+' · 独立容器停止、消失或不健康 · '+duration;
  if(rule.type==='docker_service')return `${group} · ${scope} · ${rule.service_name||'未填写服务'} 离线 · ${duration}`;
  if(rule.type==='swarm_restart')return `${group} · ${rule.service_name||'未填写服务'} · ${rule.exclude_version_change!==false?'排除版本变更':'所有'}重启 · 立即`;
  const unit=rule.metric==='load1'?'':'%';
  const levels=monitorAlertsConfiguredLevels(rule);
  const conditions=levels.map(tier=>{
    const threshold=`${monitorAlertsOpLabel(tier.op)} ${tier.threshold}${unit}`;
    return `${levels.length>1?opsmonAlertLevelLabel(tier.alert_level)+' ':''}${threshold} · ${monitorAlertsDuration(tier.duration_sec)}`;
  });
  return [group,`${scope} ${monitorAlertsMetricLabel(rule.metric)}`,conditions.join(' / ')].filter(Boolean).join(' · ');
}
function monitorAlertsRenderRules(){
  const host=document.getElementById('ma-rule-list'),cfg=monitorAlertsCfg();if(!host||!cfg)return;const kind=document.getElementById('ma-rule-kind-filter')?.value||'';
  const rules=cfg.rules||[],stats=document.getElementById('ma-rule-stats');
  const groupNames=new Map(monitorAlertsGroups().map(g=>[String(g.id||''),g.name]));
  if(stats){
    const enabled=rules.filter(r=>r.enabled!==false).length;
    const critical=rules.filter(r=>monitorAlertsConfiguredLevels(r).some(t=>t.alert_level==='critical')).length;
    stats.innerHTML=[
      ['规则总数',rules.length,'list',''],['已启用',enabled,'check','ok'],
      ['已停用',rules.length-enabled,'clock','muted'],['紧急规则',critical,'bell','critical']
    ].map(([label,value,icon,tone])=>`<div class="ac-rule-stat" data-tone="${tone}"><span class="ac-rule-stat-icon">${workspaceIcon(icon)}</span><div><span>${label}</span><strong>${value}</strong></div></div>`).join('');
  }
  const query=(document.getElementById('ma-rule-query')?.value||'').trim().toLowerCase();
  const status=document.getElementById('ma-rule-status')?.value||'';
  const list=(cfg.rules||[]).filter(r=>{
    if(kind&&r.type!==kind)return false;
    if(monitorAlertsState.groupFilter&&!monitorAlertsRuleGroupIds(r).includes(monitorAlertsState.groupFilter))return false;
    if(status&&((status==='disabled')!==(r.enabled===false)))return false;
    return !query||[r.name,monitorAlertsKindLabel(r.type),monitorAlertsConditionText(r)].join(' ').toLowerCase().includes(query);
  });
  const matches=document.getElementById('ma-rule-count');
  if(matches)matches.textContent='显示 '+list.length+' / '+(cfg.rules||[]).length+' 条';
  host.innerHTML=list.map(r=>{
    const ways=Array.isArray(r.notify_ways)?r.notify_ways:[],accounts=ensureOpsMonitorCfg().notify.accounts||[],channels=[...new Set((r.channels||[]).concat(ways.map(w=>accounts.find(a=>a.id===w.account_id)?.type||'' )).filter(Boolean))];
    const channelHtml=channels.map(type=>{
      const way=ways.find(item=>accounts.some(account=>account.id===item.account_id&&account.type===type&&account.enabled!==false));
      const number=way?.recipient_user_ids?.length||0;
      const level=type==='inbox'&&way?MONITOR_INBOX_LEVELS[way.inbox_priority||'normal']?.label:'';
      const audience=type==='dingtalk'?(way?.ding_at_all?'@全员':number?`@${number} 人`:'群消息'):(number?`${number} 人`:'');
      const text=[MONITOR_ALERT_CHANNELS[type]?.label||type,way?audience:'请在规则内选择账号',level].filter(Boolean);
      return `<span class="ma-channel ${way?'ready':'missing'}">${escH(text.join(' · '))}</span>`;
    }).join('')||'<span class="ma-channel missing">未选择通知渠道</span>';
    const levels=monitorAlertsConfiguredLevels(r);
    const badges=levels.map(({alert_level:level})=>
      `<span class="ma-rule-level" data-level="${level}">${opsmonAlertLevelLabel(level)}</span>`).join('');
    const scope=monitorAlertsRuleGroupIds(r).map(id=>groupNames.get(id)||'全部大区机器').join('、')||'全部大区机器';
    const condition=r.type==='resource'
      ? levels.map(t=>`${monitorAlertsMetricLabel(r.metric)} ${monitorAlertsOpLabel(t.op)} ${t.threshold}${r.metric==='load1'?'':'%'}`).join(' / ')
      : r.type==='heartbeat'?'采集心跳超时':r.type==='swarm_restart'
        ? `${r.service_name==='*'?'全部 Swarm 服务':r.service_name||'未指定服务'} · 副本 / 重启异常`
        : `${r.service_name==='*'?'全部独立容器':r.service_name||'未指定服务'} · 离线或不健康`;
    const timing=levels.map(t=>`${monitorAlertsDuration(t.duration_sec)} / ${monitorAlertsDuration(t.cooldown_sec??((t.cooldown_min||30)*60))}`).filter((v,i,a)=>a.indexOf(v)===i).join(' · ');
    const baseline=isAdmin()&&!cfg.shared_read_only&&['docker_service','swarm_restart'].includes(r.type)&&r.service_name==='*';
    const id=escH(String(r.id));
    return `<tr class="${r.enabled===false?'ac-rule-disabled':''}">
      <td><button type="button" class="ac-rule-name" data-rule-id="${id}" onclick="monitorAlertsOpenRule(this.dataset.ruleId)">${escH(r.name)}</button><small>${escH(monitorAlertsKindLabel(r.type))}</small></td>
      <td><div class="ac-rule-badges">${badges}</div></td><td>${escH(scope)}${r.excluded_machine_ids?.length?`<small>排除 ${Number(r.excluded_machine_ids.length)} 台</small>`:''}</td>
      <td>${escH(condition)}${r.email_trend?'<small>邮件趋势图</small>':''}</td><td>${escH(timing)}</td>
      <td><div class="ac-rule-badges">${channelHtml}</div></td>
      <td><label class="ac-rule-switch" title="启用规则"><input type="checkbox" aria-label="启用规则" data-rule-id="${id}" ${r.enabled===false?'':'checked'} onchange="monitorAlertsToggleRule(this.dataset.ruleId,this.checked)"><span></span></label></td>
      <td><div class="ac-rule-actions"><button type="button" data-rule-id="${id}" onclick="monitorAlertsOpenRule(this.dataset.ruleId)">编辑</button><button type="button" data-rule-id="${id}" onclick="monitorAlertsCloneRule(this.dataset.ruleId)">复制</button>${baseline?`<button type="button" data-rule-id="${id}" onclick="monitorAlertsOpenBaseline(this.dataset.ruleId)">基准</button>`:''}<button type="button" class="ac-rule-delete" data-rule-id="${id}" onclick="monitorAlertsDeleteRule(this.dataset.ruleId)">删除</button></div></td>
    </tr>`;
  }).join('')||'<tr><td colspan="8" class="ac-rule-empty">没有匹配的告警规则</td></tr>';
  if(cfg.shared_read_only)host.querySelectorAll('input,button').forEach(el=>el.disabled=true);
}
function monitorAlertsPreset(name){
  if(name==='cpu_all')return{name:'全组 CPU 持续过高',type:'resource',metric:'cpu',op:'gt',threshold:70,aggregate:'all',duration_sec:180,channels:['dingtalk']};
  if(name==='heartbeat')return{name:'节点采集心跳中断',type:'heartbeat',alert_level:'critical',duration_sec:120,cooldown_sec:1800,channels:['dingtalk']};
  if(name==='docker_down')return{name:'Docker 服务离线',type:'docker_service',service_name:'cloud-app',aggregate:'any',duration_sec:300,channels:['email']};
  if(name==='swarm_restart')return{name:'Swarm 非版本变更重启',type:'swarm_restart',service_name:'qc_cloud-app',aggregate:'any',duration_sec:0,exclude_version_change:true,channels:['dingtalk']};
  return{name:'',type:'resource',metric:'cpu',op:'gte',threshold:70,aggregate:'any',duration_sec:30,cooldown_sec:3600,channels:['inbox']};
}
function monitorAlertsTimeValue(seconds,unit){
  return unit==='minutes'?Number((seconds/60).toFixed(8)):seconds;
}
function monitorAlertsTimeField(key,label,seconds,preferredUnit){
  const unit=['seconds','minutes'].includes(preferredUnit)?preferredUnit:(seconds%60===0?'minutes':'seconds');
  const id='ma-rule-'+key;
  const minimum=key.endsWith('cooldown')?(unit==='minutes'?1:60):0;
  return `<label class="fl" for="${id}">${label}</label><div class="ma-rule-time">
    <input class="fi" id="${id}" type="number" min="${minimum}" step="any" value="${monitorAlertsTimeValue(seconds,unit)}">
    <select class="fs" id="${id}-unit" aria-label="${label}单位" data-unit="${unit}" onchange="monitorAlertsChangeTimeUnit(this)">
      <option value="seconds" ${unit==='seconds'?'selected':''}>秒</option><option value="minutes" ${unit==='minutes'?'selected':''}>分钟</option>
    </select></div>`;
}
function monitorAlertsChangeTimeUnit(select){
  const input=document.getElementById(select.id.replace(/-unit$/,''));
  if(input&&select.id.endsWith('cooldown-unit'))input.min=select.value==='minutes'?'1':'60';
  if(input&&input.value!==''){
    const value=Number(input.value);
    if(Number.isFinite(value))input.value=String(monitorAlertsTimeValue(Math.round(value*(select.dataset.unit==='minutes'?60:1)),select.value));
  }
  select.dataset.unit=select.value;
}
function monitorAlertsReadTiming(key,defaultValue){
  const id='ma-rule-'+key;
  const value=String(document.getElementById(id)?.value??defaultValue).trim();
  const unit=document.getElementById(id+'-unit')?.value==='minutes'?'minutes':'seconds';
  const seconds=value&&Number(value)>=0?Math.round(Number(value)*(unit==='minutes'?60:1)):NaN;
  return {unit,seconds};
}
function monitorAlertsResourceLevelFields(rule){
  const configured=new Map(monitorAlertsConfiguredLevels({...rule,type:'resource'}).map(tier=>[tier.alert_level,tier]));
  const defaults={
    normal:{threshold:70,cooldown_sec:3600},
    important:{threshold:80,cooldown_sec:1800},
    critical:{threshold:90,cooldown_sec:900},
  };
  return Object.entries(OPSMON_ALERT_LEVELS).map(([level,label])=>{
    const enabled=configured.has(level);
    const tier=configured.get(level)||{...defaults[level],op:'gte',duration_sec:30};
    const key='tier-'+level;
    const opOptions=['gte','gt','lte','lt'].map(op=>
      `<option value="${op}" ${(tier.op||'gte')===op?'selected':''}>${escH(monitorAlertsOpLabel(op))}</option>`).join('');
    const duration=Math.max(0,Number(tier.duration_sec)||0);
    const cooldown=Math.max(60,Number(tier.cooldown_sec??((tier.cooldown_min||30)*60))||1800);
    return `<section class="ma-rule-tier">
      <label class="ops-check ma-rule-tier-toggle">
        <input type="checkbox" data-ma-rule-tier value="${level}" ${enabled?'checked':''} onchange="monitorAlertsTierChanged(this)">
        ${label}
      </label>
      <fieldset class="ma-rule-tier-fields" aria-label="${label}触发条件" ${enabled?'':'hidden disabled'}>
        <div class="fg"><label class="fl" for="ma-rule-${key}-threshold">条件与阈值</label>
          <div class="ma-rule-time ma-rule-tier-comparison">
            <select class="fs" id="ma-rule-${key}-op" aria-label="比较条件">${opOptions}</select>
            <input class="fi" id="ma-rule-${key}-threshold" type="number" step="any" value="${escH(String(tier.threshold??defaults[level].threshold))}">
          </div>
        </div>
        <div class="fg">${monitorAlertsTimeField(key+'-duration','持续时间',duration,tier.duration_unit)}</div>
        <div class="fg">${monitorAlertsTimeField(key+'-cooldown','重复通知间隔',cooldown,tier.cooldown_unit)}</div>
      </fieldset>
    </section>`;
  }).join('');
}
function monitorAlertsTierChanged(input){
  const fields=input.closest('.ma-rule-tier').querySelector('fieldset');
  fields.hidden=fields.disabled=!input.checked;
  monitorAlertsSyncPreviewLevel();
}
function monitorAlertsRulePreviewLevel(){
  const select=document.getElementById('ma-rule-type')?.value==='resource'?'ma-rule-preview-level':'ma-rule-alert-level';
  return opsmonAlertLevel(document.getElementById(select)?.value);
}
function monitorAlertsSyncPreviewLevel(){
  const select=document.getElementById('ma-rule-preview-level');
  if(!select)return;
  const resource=document.getElementById('ma-rule-type')?.value==='resource';
  const levels=[...document.querySelectorAll('[data-ma-rule-tier]:checked')].map(input=>input.value);
  const previous=select.value;
  select.closest('label').hidden=!resource||levels.length<2;
  select.innerHTML=levels.map(level=>`<option value="${level}">${opsmonAlertLevelLabel(level)}</option>`).join('');
  if(levels.includes(previous))select.value=previous;
  monitorAlertsRefreshRulePreviews();
}
const MONITOR_INBOX_LEVELS={
  silent:{label:'静默',description:'仅写入站内信'},
  normal:{label:'弹窗',description:'弹窗提醒，可以稍后查看'},
  urgent:{label:'需确认',description:'弹窗提醒，确认后才能继续'},
};
function monitorAlertsRecipientPicker(type,selected){
  const users=getUsers().filter(user=>user.id&&user.enabled!==false);
  return `<details class="ma-recipient-picker">
    <summary><strong>${type==='dingtalk'?'@指定群成员':'通知人'}</strong><span data-ma-recipient-summary></span></summary>
    <input type="search" class="fi sm" aria-label="搜索通知人" placeholder="搜索姓名或账号" oninput="monitorAlertsFilterRecipients(this)">
    <div class="ma-recipient-list">${users.map(user=>{
      const name=user.name||user.login||user.id,prefs=umNotifyPreferences(user);
      const missing=type==='email'&&!String(prefs.email||'').includes('@')?'未配置邮箱'
        :type==='dingtalk'&&!String(prefs.dingtalk||'').trim()?'未配置钉钉账号':'';
      return `<label data-ma-recipient-search="${escH([name,user.login,user.id].filter(Boolean).join(' ').toLowerCase())}">
        <input type="checkbox" data-ma-recipient="${escH(user.id)}" data-name="${escH(name)}" ${selected.has(String(user.id))?'checked':''} ${type==='dingtalk'&&missing&&!selected.has(String(user.id))?'disabled':''} onchange="monitorAlertsUpdateRecipients(this.closest('details'))">
        <span>${escH(name)}</span>${missing?`<small class="c-warn">${missing}</small>`:''}
      </label>`;
    }).join('')||'<small class="tc3">暂无启用用户</small>'}</div>
  </details>`;
}
function monitorAlertsFilterRecipients(input){
  const query=input.value.trim().toLowerCase();
  for(const row of input.closest('details').querySelectorAll('[data-ma-recipient-search]'))row.hidden=!row.dataset.maRecipientSearch.includes(query);
}
function monitorAlertsUpdateRecipients(picker){
  const selected=[...picker.querySelectorAll('[data-ma-recipient]:checked')].map(box=>box.dataset.name);
  const summary=picker.querySelector('[data-ma-recipient-summary]');
  const type=picker.closest('[data-ma-channel-fields]')?.dataset.maChannelFields;
  summary.textContent=selected.length?selected.slice(0,2).join('、')+(selected.length>2?` 等 ${selected.length} 人`:''):(type==='dingtalk'?'仅发群消息':'请选择');
  summary.title=selected.join('、');
  if(type)monitorAlertsUpdateChannelStatus(type);
  if(type==='http')monitorAlertsRenderChannelPreview(type);
}
function monitorAlertsRuleSection(section){
  const modal=document.getElementById('mo-monitor-alert-rule');
  for(const button of modal.querySelectorAll('[data-ma-rule-section]')){
    button.setAttribute('aria-pressed',String(button.dataset.maRuleSection===section));
  }
  for(const part of modal.querySelectorAll('[data-ma-rule-panel]')){
    part.hidden=part.dataset.maRulePanel!==section;
  }
  modal.querySelector('.md-bd').scrollTop=0;
}
function monitorAlertsSelectChannel(type){
  const modal=document.getElementById('mo-monitor-alert-rule');
  for(const button of modal.querySelectorAll('[data-ma-channel-tab]')){
    button.setAttribute('aria-pressed',String(button.dataset.maChannelTab===type));
  }
  for(const panel of modal.querySelectorAll('[data-ma-channel-panel]')){
    panel.hidden=panel.dataset.maChannelPanel!==type;
  }
}
function monitorAlertsUpdateChannelStatus(type){
  const panel=document.querySelector(`[data-ma-channel-panel="${type}"]`);
  const badge=document.querySelector(`[data-ma-channel-tab="${type}"] small`);
  if(!panel||!badge)return;
  const enabled=panel.querySelector('[data-ma-rule-channel]').checked;
  const select=panel.querySelector('[data-ma-channel-account]');
  const needsPeople=type!=='dingtalk'&&!panel.querySelector('[data-ma-recipient]:checked');
  const needsAccount=!select.value||select.selectedOptions[0]?.dataset.disabled==='true';
  const status=!enabled?'off':needsAccount||needsPeople?'missing':'ready';
  badge.textContent={off:'未启用',missing:'待配置',ready:'已配置'}[status];
  badge.dataset.status=status;
}
function monitorAlertsChannelEnabled(input){
  const panel=input.closest('[data-ma-channel-panel]');
  panel.querySelector('[data-ma-channel-fields]').hidden=!input.checked;
  monitorAlertsUpdateChannelStatus(input.value);
}
function monitorAlertsFocusChannel(type,selector){
  monitorAlertsRuleSection('channels');
  monitorAlertsSelectChannel(type);
  const panel=document.querySelector(`[data-ma-channel-panel="${type}"]`);
  const target=panel?.querySelector(selector);
  target?.focus();
}
function monitorAlertsRefreshRulePreviews(){
  Object.keys(MONITOR_ALERT_CHANNELS).forEach(monitorAlertsRenderChannelPreview);
}
function monitorAlertsOpenExclusions(key){
  const cfg=monitorAlertsCfg();
  if(!cfg||cfg.shared_read_only)return;
  const groups=monitorAlertsGroups(),pool=key==='machine_pool';
  const selected=cfg.dynamic_exclusions?.[key]||[];
  const choices=monitorAlertsExclusionOptions(selected,groups).filter(m=>!pool||m.pool||m.checked);
  opsModal('mo-monitor-alert-group', (pool?'采集机器池':'全部大区机器')+' · 排除设备',
    `<div id="ma-group-exclusions" data-key="${key}" class="ma-exclusions">
      <p class="ops-muted">勾选后，本组的所有告警规则都会跳过这些设备。其他分组和机器池采集不受影响。</p>
      <input class="fi" type="search" aria-label="搜索设备" placeholder="搜索大区、设备名或 IP" oninput="monitorAlertsSearchExcluded(this)">
      <div class="ma-exclusions-list" style="max-height:45vh">${choices.map(monitorAlertsExclusionOption).join('')||'当前分组暂无设备'}</div>
    </div>`,`<button class="btn btn-g" onclick="closeMo('mo-monitor-alert-group')">取消</button>
    <button class="btn btn-p" onclick="monitorAlertsSaveExclusions()">保存排除设置</button>`);
}
function monitorAlertsSearchExcluded(input){
  const q=input.value.trim().toLowerCase();
  input.parentElement.querySelectorAll('label').forEach(label=>label.hidden=!label.textContent.toLowerCase().includes(q));
}
async function monitorAlertsSaveExclusions(){
  const box=document.getElementById('ma-group-exclusions'),cfg=monitorAlertsCfg();
  if(!box||!cfg||cfg.shared_read_only||monitorAlertsState.saving)return;
  const before=cfg.dynamic_exclusions||{},key=box.dataset.key;
  const ids=[...box.querySelectorAll('[data-ma-exclude]:checked')].map(input=>input.value);
  if(ids.length&&ids.length===box.querySelectorAll('[data-ma-exclude]').length){
    if(!await cdpConfirm('已勾选本组全部设备，当前设备将不再触发本组告警。仍要保存吗？',{title:'确认排除全部设备'}))return;
  }
  cfg.dynamic_exclusions={...before,[key]:ids};
  if((await monitorAlertsPersist())?.ok===false){cfg.dynamic_exclusions=before;return}
  closeMo('mo-monitor-alert-group');monitorAlertsRenderAll();toast('ok','已更新动态分组','排除 '+ids.length+' 台设备');
}
function monitorAlertsExclusionOption(item){
  return `<label class="ops-check"><input type="checkbox" data-ma-exclude data-pool="${item.pool}" value="${escH(item.key)}" ${item.checked?'checked':''} onchange="if(this.closest('#ma-exclusions'))monitorAlertsFilterExclusions()">${escH(item.label)}</label>`;
}
function monitorAlertsExclusionOptions(excluded,groups){
  const selected=new Set(excluded.map(String));
  const pool=new Set((groups.find(g=>g.id==='machine_pool')?.machine_ids||[]).map(String));
  const rows=monitorAlertsMachines().map(m=>{
    const key=String(m.id),alias=m.region+':'+m.source.role;
    const checked=selected.has(key)||selected.has(alias);
    selected.delete(key);selected.delete(alias);
    return {key,label:[m.region,m.label,m.host].filter(Boolean).join(' · '),checked,pool:pool.has(key)||pool.has(alias)};
  });
  for(const key of selected)rows.push({key,label:key+' · 暂不在清单',checked:true,pool:false});
  return rows;
}
function monitorAlertsExclusions(base,groups){
  const rows=monitorAlertsExclusionOptions(base.excluded_machine_ids||[],groups);
  return `<details id="ma-exclusions" class="ma-exclusions"><summary>排除设备 <span id="ma-exclusions-count"></span></summary>
    <input class="fi" id="ma-exclusion-search" type="search" placeholder="搜索大区、设备名或 IP" aria-label="搜索排除设备" oninput="monitorAlertsFilterExclusions()">
    <div class="ma-exclusions-list">${rows.map(monitorAlertsExclusionOption).join('')}</div>
    <small class="tc3">勾选的设备仅从本规则的动态分组排除。固定分组仍按成员判断。</small></details>`;
}
function monitorAlertsFilterExclusions(){
  const box=document.getElementById('ma-exclusions');
  if(!box)return;
  const ids=[...document.querySelectorAll('[data-ma-rule-group]:checked')].map(el=>el.value);
  box.hidden=!ids.includes('')&&!ids.includes('machine_pool');
  const search=document.getElementById('ma-exclusion-search').value.trim().toLowerCase();
  let count=0;
  for(const el of box.querySelectorAll('[data-ma-exclude]')){
    if(el.checked)count++;
    const label=el.closest('label');
    label.hidden=(!ids.includes('')&&el.dataset.pool!=='true'&&!el.checked)||!label.textContent.toLowerCase().includes(search);
  }
  document.getElementById('ma-exclusions-count').textContent='已排除 '+count+' 台';
}
function monitorAlertsOpenRule(id='',preset=''){
  const cfg=monitorAlertsCfg(),old=(cfg?.rules||[]).find(r=>r.id===id),groups=monitorAlertsGroups();
  const base=old||monitorAlertsPreset(preset);
  const accountIds={...(base.channel_account_ids||{})};
  const templateIds={...(base.channel_template_ids||{})};
  (base.notify_ways||[]).forEach(way=>{const account=opsmonFindAcc(way.account_id);if(account&&!accountIds[account.type])accountIds[account.type]=account.id});
  Object.keys(MONITOR_ALERT_CHANNELS).forEach(type=>{
    if(!accountIds[type])accountIds[type]=cfg.channel_templates?.[type]?.account_id||'';
    if(type==='inbox'&&!accountIds[type])accountIds[type]='acc_inbox';
    if(!templateIds[type]){
      const way=(base.notify_ways||[]).find(item=>opsmonFindAcc(item.account_id)?.type===type);
      const candidate=way?.template_id||base.template_id||'';
      if(candidate&&opsmonFindTemplate(opsmonTemplateLibrary(),'node',candidate,type))templateIds[type]=candidate;
    }
  });
  const selectedGroupIds=new Set(monitorAlertsRuleGroupIds(base));
  const groupOptions=groups.map(g=>`<label class="ops-check ma-rule-group-option"><input type="checkbox" data-ma-rule-group onchange="monitorAlertsRuleKindUi()" value="${escH(g.id)}" ${selectedGroupIds.has(String(g.id||''))?'checked':''}><span>${escH(g.name)} · ${(g.machine_ids||[]).length} 台</span></label>`).join('');
  const channelTabs=Object.entries(MONITOR_ALERT_CHANNELS).map(([type,meta])=>
    `<button type="button" class="ma-channel-tab" data-ma-channel-tab="${type}" aria-pressed="false" onclick="monitorAlertsSelectChannel(this.dataset.maChannelTab)">
      <span>${workspaceIcon(meta.icon)}${meta.label}</span><small></small></button>`).join('');
  const channelChecks=Object.entries(MONITOR_ALERT_CHANNELS).map(([type,meta])=>{
    const checked=(base.channels||[]).includes(type);
    const way=(base.notify_ways||[]).find(item=>item.account_id===accountIds[type]);
    const selected=new Set(way?.recipient_user_ids||[]);
    if(type==='inbox'&&!old&&getActiveUserId())selected.add(String(getActiveUserId()));
    const accountOptions=monitorAlertsChannelAccountOptions(type,accountIds[type]);
    return `<section class="ma-channel-panel" data-ma-channel-panel="${type}" hidden>
      <div class="ma-channel-panel-head"><strong>${meta.label}</strong><label class="ops-check">
        <input type="checkbox" data-ma-rule-channel value="${type}" ${checked?'checked':''} onchange="monitorAlertsChannelEnabled(this)"> 启用此渠道</label></div>
      <div class="ma-channel-fields" data-ma-channel-fields="${type}" ${checked?'':'hidden'}>
      <label><span class="fl">发送账号</span><select class="fs" data-ma-channel-account="${type}" onchange="monitorAlertsChannelAccountChanged('${type}')">${accountOptions}</select></label>
      ${type==='dingtalk'?`<label class="ops-check"><input type="checkbox" data-ma-ding-all ${way?.ding_at_all===true?'checked':''} onchange="this.closest('[data-ma-channel-fields]').querySelector('.ma-recipient-picker').hidden=this.checked"> @全员</label>`:''}
      ${monitorAlertsRecipientPicker(type,selected)}
      ${type==='dingtalk'?'<small class="tc3">@ 仅在 Markdown 消息中生效。</small>':''}
      ${type==='inbox'?`<label><span class="fl">站内提醒方式</span><select class="fs" id="ma-inbox-priority">${Object.entries(MONITOR_INBOX_LEVELS).map(([level,item])=>`<option value="${level}" ${level===(way?.inbox_priority||'normal')?'selected':''}>${item.description}</option>`).join('')}</select></label>`:''}
      ${type==='http'?'<small class="tc3">接口请求可用 {{recipient_user_ids}} 和 {{recipient_names}} 传递所选通知人。</small>':''}
      <div><label class="fl" for="ma-rule-template-${type}">通知模板</label><div class="ma-channel-template-row"><select class="fs" id="ma-rule-template-${type}" data-ma-channel-template="${type}" onchange="monitorAlertsChannelTemplateChanged('${type}')">${monitorAlertsChannelTemplateOptions(type,templateIds[type]||'')}</select><button type="button" class="btn btn-g btn-xs" data-ma-template-edit="${type}" onclick="monitorAlertsEditChannelTemplate('${type}')" ${templateIds[type]?'':'disabled'}>编辑</button><button type="button" class="btn btn-g btn-xs" onclick="monitorAlertsNewChannelTemplate('${type}')">新增</button></div></div>
      <details class="ma-preview-toggle" ontoggle="if(this.open)monitorAlertsRenderChannelPreview('${type}')"><summary>预览通知</summary><div class="ma-channel-preview" data-ma-channel-preview="${type}"></div></details></div></section>`;
  }).join('');
  opsModal('mo-monitor-alert-rule',old?'编辑告警规则':'新建告警规则',`
    <div class="ma-rule-sections" role="group" aria-label="规则配置">
      <button type="button" data-ma-rule-section="conditions" aria-pressed="true" onclick="monitorAlertsRuleSection('conditions')">规则配置</button>
      <button type="button" data-ma-rule-section="incident" hidden aria-pressed="false" onclick="monitorAlertsRuleSection('incident')">采集异常日志</button>
      <button type="button" data-ma-rule-section="channels" aria-pressed="false" onclick="monitorAlertsRuleSection('channels')">通知渠道</button>
    </div>
    <div data-ma-rule-panel="conditions"><input type="hidden" id="ma-rule-id" value="${escH(old?.id||'')}"><h3 class="ac-rule-section-title">基础配置</h3><div class="frow"><div class="fg"><label class="fl">规则名称 *</label><input class="fi" id="ma-rule-name" value="${escH(base.name||'')}" placeholder="如：分组 1 CPU 持续过高"></div><div class="fg"><label class="fl">告警类型</label><select class="fs" id="ma-rule-type" onchange="monitorAlertsRuleKindUi()"><option value="resource">资源指标</option><option value="heartbeat">节点采集心跳中断</option><option value="docker_service">Docker 服务离线</option><option value="swarm_restart">Swarm 副本数 / 异常重启</option></select></div></div>
    <div class="frow">
      <fieldset class="fg ma-rule-groups"><legend class="fl">监控分组</legend><div class="ma-rule-group-options">${groupOptions}</div><small class="tc3">采集机器池、全部大区机器按大区展示，每台机器独立判断并计时。组合判断仅适用于自定义分组。</small>${monitorAlertsExclusions(base,groups)}</fieldset>
      <fieldset class="fg ma-rule-groups"><legend class="fl">告警快照</legend>
        <div class="ma-rule-group-options">
          <label class="ops-check ma-rule-group-option"><input type="checkbox" id="ma-rule-snapshot-top" ${base.snapshot_top===false?'':'checked'}>进程 Top（CPU、内存）</label>
          <label class="ops-check ma-rule-group-option"><input type="checkbox" id="ma-rule-snapshot-docker" ${base.snapshot_docker===false?'':'checked'}>Docker 容器及用量</label>
          <label class="ops-check ma-rule-group-option"><input type="checkbox" id="ma-email-trend" ${base.email_trend===true?'checked':''} onchange="document.getElementById('ma-trend-window').hidden=!this.checked;monitorAlertsRefreshRulePreviews()">邮件附资源趋势图</label>
          <select id="ma-trend-window" class="fs" aria-label="邮件趋势范围" ${base.email_trend===true?'':'hidden'} onchange="monitorAlertsRefreshRulePreviews()">
            ${Object.entries({'15m':'15 分钟','30m':'30 分钟','1h':'1 小时','6h':'6 小时','24h':'24 小时'}).map(([k,v])=>`<option value="${k}" ${k===(base.email_trend_window||'1h')?'selected':''}>最近 ${v}</option>`).join('')}
          </select>
        </div><small class="tc3">趋势图只读归档，每封最多 4 台。趋势图直接显示在邮件正文中。基础资源摘要始终保存。勾选后随告警归档对应明细，优先复用机器池采样。</small>
      </fieldset>
      <fieldset class="fg ma-rule-groups"><legend class="fl">告警分析</legend>
        <div class="frow">
          <label class="fg"><span class="fl">查询流水线</span>
            <select class="fs" id="ma-rule-analysis-mode" onchange="this.closest('fieldset').querySelector('[data-ma-analysis-pipelines]').hidden=this.value!=='manual'">
              <option value="auto" ${!Array.isArray(base.analysis?.pipelines)?'selected':''}>按告警类型自动匹配</option>
              <option value="manual" ${base.analysis?.pipelines?.length?'selected':''}>手动选择</option>
              <option value="off" ${Array.isArray(base.analysis?.pipelines)&&!base.analysis.pipelines.length?'selected':''}>关闭</option>
            </select>
          </label>
          <label class="fg"><span class="fl">向前查看</span>
            <select class="fs" id="ma-rule-analysis-minutes">${[15,30,60].map(minutes=>
              `<option value="${minutes}" ${Number(base.analysis?.minutes||30)===minutes?'selected':''}>${minutes} 分钟</option>`).join('')}</select>
          </label>
        </div>
        <div data-ma-analysis-pipelines ${base.analysis?.pipelines?.length?'':'hidden'}>
          <div class="ma-rule-group-options">${MONITOR_ANALYSIS_PIPELINES.map(([key,label])=>
            `<label class="ops-check ma-rule-group-option"><input type="checkbox" data-ma-analysis-pipeline value="${key}" ${base.analysis?.pipelines?.includes(key)?'checked':''}>${label}</label>`).join('')}</div>
        </div>
        <small class="tc3">打开告警分析时读取历史曲线、采集记录和告警快照。</small>
      </fieldset>
      <div class="fg" id="ma-rule-aggregate-wrap"><label class="fl" for="ma-rule-aggregate">组合判断</label><select class="fs" id="ma-rule-aggregate"><option value="any">任一机器满足</option><option value="all">全部机器同时满足</option><option value="avg">分组平均值满足</option></select></div>
    </div>
    <h3 class="ac-rule-section-title">触发与恢复</h3>
    <div id="ma-rule-resource">
      <div class="fg"><label class="fl" for="ma-rule-metric">资源指标</label><select class="fs" id="ma-rule-metric"><option value="cpu">CPU 使用率</option><option value="mem">内存使用率</option><option value="disk">根目录磁盘使用率</option><option value="swap">Swap 使用率</option><option value="load1">系统负载（1 分钟）</option></select></div>
      <div class="ma-rule-tier-list" role="group" aria-labelledby="ma-rule-tier-title">
        <strong class="fl" id="ma-rule-tier-title">告警等级</strong>
        ${monitorAlertsResourceLevelFields(base)}
        <p class="ops-muted">资源随采样判断，持续时间设为 0 时单次命中即可触发。缺采会重新计时。同一轮发送满足条件的最高等级，各渠道独立计算冷却时间。未发送原因可在节点告警检查任务日志中查看。</p>
      </div>
    </div>
    <div id="ma-rule-service-settings" hidden>
      <div class="fg"><label class="fl" for="ma-rule-alert-level">告警等级</label>
        <select class="fs" id="ma-rule-alert-level" onchange="monitorAlertsRefreshRulePreviews()">${opsmonAlertLevelOptions(base.alert_level)}</select>
      </div>
      <div class="fg" id="ma-rule-service-wrap"><label class="fl" for="ma-rule-service-name">服务名称 *</label><input class="fi mono" id="ma-rule-service-name" oninput="monitorAlertsRuleKindUi()" value="${escH(base.service_name||'')}" placeholder="Docker: cloud-app；Swarm: qc_cloud-app">
        <div class="xs tc3 mt8">仅允许字母、数字、点、横线和下划线；按容器名 / Compose service 标签或 Swarm 服务名精确匹配。</div>
      </div>
      <div class="frow">
        <div class="fg" id="ma-rule-duration-wrap">${monitorAlertsTimeField('duration','持续时间',Math.max(0,Number(base.duration_sec)||0),base.duration_unit)}</div>
        <div class="fg"><div id="ma-rule-cooldown-wrap">${monitorAlertsTimeField('cooldown','重复通知间隔',Math.max(60,Number(base.cooldown_sec??((base.cooldown_min||30)*60))||1800),base.cooldown_unit)}</div><p class="ops-muted" id="ma-rule-once-note" hidden>持续故障只通知一次，恢复后重新布防。</p></div>
      </div>
      <p class="ops-muted" id="ma-rule-heartbeat-note" hidden>按机器判断，至少 30 秒。建议设为 120 秒。需要机器池曾收到过有效采样。</p>
      <p class="ops-muted" id="ma-rule-service-note">填写 * 自动跟踪机器池中已运行过的独立容器，或检查 Swarm 全部服务的副本数。指定服务名可单独监控。</p>
      <label class="ops-check" id="ma-rule-version-wrap"><input type="checkbox" id="ma-rule-version" ${base.exclude_version_change===false?'':'checked'}> 排除版本发布、镜像或服务 Spec 变更引起的正常重启</label>
    </div>
    <div class="frow">
      <div class="fg">${monitorAlertsTimeField('recovery','恢复确认时间',Number(base.recovery_sec??30),base.recovery_unit||'seconds')}</div>
      <div class="fg ops-muted">连续正常达到设定时间后，收到新的有效采样才通知恢复。异常或缺采会重新计时。默认 30 秒，设为 0 则首次正常即恢复。</div>
    </div>
    </div>
    <div data-ma-rule-panel="incident" hidden>
      <h3>故障现场留存</h3>
      <label class="ops-check"><input type="checkbox" id="ma-log-enabled" onchange="document.getElementById('ma-log-options').hidden=!this.checked" ${base.incident_logs?.enabled?'checked':''}>首次触发时异步采集异常日志</label>
      <div id="ma-log-options" ${base.incident_logs?.enabled?'':'hidden'}>
        <div class="frow">${[['minutes','回看','分钟',[1,3,5],5],['days','保留','天',[1,3,7],7]].map(([key,name,unit,values,def])=>
          `<label class="fg">${name}<select class="fs" id="ma-log-${key}">${values.map(n=>`<option value="${n}" ${n===(base.incident_logs?.[key]??def)?'selected':''}>${n} ${unit}</option>`).join('')}</select></label>`).join('')}</div>
        <p class="ops-muted">仅复用机器池现有连接。每机最多 200 行、256 KB、5 秒，重复提醒不再采集。仅支持 json-file 尾读，其他驱动仅保存退出状态。</p>
        <p class="ops-muted">脱敏摘要加密保存在管理端，恢复后从告警详情查看。未接入外部分析接口，不上传原始日志。</p>
      </div>
    </div>
    <div data-ma-rule-panel="channels" hidden>
      <label class="fg ma-rule-preview-level" hidden><span class="fl">预览告警等级</span>
        <select class="fs" id="ma-rule-preview-level" onchange="monitorAlertsRefreshRulePreviews()"></select>
      </label>
      <div class="ma-channel-tabs" role="group" aria-label="选择通知渠道">${channelTabs}</div>
      ${channelChecks}
    </div>`,`<label class="ops-check ma-rule-enable"><input type="checkbox" id="ma-rule-enabled" ${base.enabled===false?'':'checked'}> 启用规则</label>
    <button type="button" class="btn btn-g" onclick="closeMo('mo-monitor-alert-rule')">取消</button><button type="button" class="btn btn-p" onclick="monitorAlertsSaveRule()">保存规则</button>`);
  const set=(key,value)=>{const el=document.getElementById(key);if(el&&value!=null)el.value=String(value)};set('ma-rule-type',base.type);if(!old&&monitorAlertsState.groupFilter)document.querySelector(`#mo-monitor-alert-rule [data-ma-rule-group][value="${CSS.escape(monitorAlertsState.groupFilter)}"]`)?.click();set('ma-rule-aggregate',base.aggregate);set('ma-rule-metric',base.metric);monitorAlertsRuleKindUi();
  document.querySelectorAll('#mo-monitor-alert-rule .ma-recipient-picker').forEach(monitorAlertsUpdateRecipients);
  const all=document.querySelector('#mo-monitor-alert-rule [data-ma-ding-all]');
  if(all)all.closest('[data-ma-channel-fields]').querySelector('.ma-recipient-picker').hidden=all.checked;
  monitorAlertsSelectChannel((base.channels||[])[0]||'inbox');
}
function monitorAlertsRuleKindUi(){
  const type=document.getElementById('ma-rule-type')?.value||'resource',resource=type==='resource',swarm=type==='swarm_restart';
  const heartbeat=type==='heartbeat';
  const show=(id,on)=>{const el=document.getElementById(id);if(el)el.hidden=!on};
  monitorAlertsFilterExclusions();
  show('ma-rule-resource',resource);
  show('ma-rule-service-settings',!resource);
  const auto=!resource&&!heartbeat&&document.getElementById('ma-rule-service-name')?.value.trim()==='*';
  show('ma-rule-version-wrap',swarm&&!auto);
  show('ma-rule-duration-wrap',!swarm||auto);
  const service=swarm||type==='docker_service';
  show('ma-rule-cooldown-wrap',!service);show('ma-rule-once-note',service);
  const custom=[...document.querySelectorAll('[data-ma-rule-group]:checked')].some(el=>el.value&&el.value!=='machine_pool');
  show('ma-rule-aggregate-wrap',custom&&!swarm&&!heartbeat&&!auto);
  document.querySelector('[data-ma-rule-section="incident"]').hidden=!swarm&&type!=='docker_service';
  show('ma-rule-service-wrap',!heartbeat);
  show('ma-rule-service-note',!heartbeat);
  show('ma-rule-heartbeat-note',heartbeat);
  const aggregate=document.getElementById('ma-rule-aggregate'),average=aggregate?.querySelector('option[value="avg"]');
  if(average){average.hidden=!resource;average.disabled=!resource}if(!resource&&aggregate?.value==='avg')aggregate.value='any';
  monitorAlertsSyncPreviewLevel();
}
function monitorAlertsChannelTemplateOptions(type,selected){
  const rows=opsmonTemplateLibrary().filter(row=>opsmonFindTemplate([row],'node',row.id,type));
  return '<option value="">默认模板</option>'+rows.map(row=>
    `<option value="${escH(row.id)}" ${row.id===selected?'selected':''}>${escH(row.name)}</option>`).join('');
}
function monitorAlertsChannelAccountOptions(type,selected=''){
  const accounts=(ensureOpsMonitorCfg().notify.accounts||[]).filter(account=>account.type===type&&(account.enabled!==false||account.id===selected));
  return `<option value="">请选择${escH(MONITOR_ALERT_CHANNELS[type]?.label||'')}账号</option>`+accounts.map(account=>`<option value="${escH(account.id)}" data-disabled="${account.enabled===false}" ${account.id===selected?'selected':''}>${escH(account.name||account.type)}${account.enabled===false?' · 已停用':''}</option>`).join('');
}
function monitorAlertsChannelAccountChanged(type){
  const template=document.querySelector(`[data-ma-channel-template="${type}"]`),edit=document.querySelector(`[data-ma-template-edit="${type}"]`);
  if(template)template.innerHTML=monitorAlertsChannelTemplateOptions(type,template.value);
  if(edit)edit.disabled=!template?.value;
  monitorAlertsUpdateChannelStatus(type);
  monitorAlertsRenderChannelPreview(type);
}
function monitorAlertsChannelTemplateChanged(type){
  const template=document.querySelector(`[data-ma-channel-template="${type}"]`),edit=document.querySelector(`[data-ma-template-edit="${type}"]`);
  if(edit)edit.disabled=!template?.value;
  monitorAlertsRenderChannelPreview(type);
}
function monitorAlertsRenderChannelPreview(type){
  const box=document.querySelector(`[data-ma-channel-preview="${type}"]`),account=opsmonFindAcc(document.querySelector(`[data-ma-channel-account="${type}"]`)?.value||'');
  if(!box||!box.closest('details')?.open)return;
  if(!account){box.innerHTML='<div class="ma-channel-preview-empty">请选择该通知方式的账号以查看预览。</div>';return}
  if(type==='email'&&!opsmonEmailDesign&&!box.emailDesignPending){
    box.emailDesignPending=true;
    void opsmonLoadEmailDesign().then(()=>{
      box.emailDesignPending=false;
      if(opsmonEmailDesign&&box.isConnected)monitorAlertsRenderChannelPreview(type);
    });
  }
  const selected=document.querySelector(`[data-ma-channel-template="${type}"]`)?.value||'',rows=opsmonTemplateLibrary();
  const rule=(monitorAlertsCfg()?.rules||[]).find(row=>String(row.id)===String(document.getElementById('ma-rule-id')?.value||''));
  const draft={type:document.getElementById('ma-rule-type')?.value||rule?.type,
    group_id:document.querySelector('[data-ma-rule-group]:checked')?.value??rule?.group_id};
  const fallbackId=opsmonCanonicalNodeTemplate(draft,account.type,'');
  const template=opsmonLinkedTemplate(rows,'node',rule?.template_id,selected,account.type)||opsmonFindTemplate(rows,'node',fallbackId,account.type)
    ||{scope:'node',title_tpl:OPSMON_TPL.node.title,body_tpl:OPSMON_TPL.node.body};
  const alertLevel=monitorAlertsRulePreviewLevel();
  const preview={...template,scope:'node',alert_level:alertLevel,
    email_trend:!!document.getElementById('ma-email-trend')?.checked,
    email_trend_window:document.getElementById('ma-trend-window')?.value||'1h'};
  if(type==='http'){
    const people=[...box.closest('[data-ma-channel-fields]').querySelectorAll('[data-ma-recipient]:checked')];
    const vars={...opsmonTemplatePreviewVars(preview),recipient_user_ids:people.map(input=>input.dataset.maRecipient).join(','),
      recipient_names:people.map(input=>input.dataset.name).join('、')};
    preview.http_var_tpls={...template.http_var_tpls,recipient_user_ids:'{{recipient_user_ids}}',recipient_names:'{{recipient_names}}'};
    box.innerHTML=opsmonTemplateChannelPreview(preview,type,vars,account);
    return;
  }
  box.innerHTML=opsmonTemplateChannelPreview(preview,type,undefined,account);
}
function monitorAlertsNewChannelTemplate(type){
  const select=document.querySelector(`[data-ma-channel-template="${type}"]`);
  const account=opsmonFindAcc(document.querySelector(`[data-ma-channel-account="${type}"]`)?.value);
  opsmonOpenTemplateEditor('',{scope:'node',account,channel:type,alertLevel:monitorAlertsRulePreviewLevel(),onSaved:row=>{
    if(select?.isConnected){select.innerHTML=monitorAlertsChannelTemplateOptions(type,row.id);monitorAlertsChannelTemplateChanged(type)}
  }});
}
function monitorAlertsEditChannelTemplate(type){
  const select=document.querySelector(`[data-ma-channel-template="${type}"]`),id=select?.value||'';
  if(!id){toast('info','请先选择通知模板','');return}
  const account=opsmonFindAcc(document.querySelector(`[data-ma-channel-account="${type}"]`)?.value);
  opsmonOpenTemplateEditor(id,{scope:'node',account,channel:type,alertLevel:monitorAlertsRulePreviewLevel(),onSaved:row=>{
    if(select?.isConnected){select.innerHTML=monitorAlertsChannelTemplateOptions(type,row.id);monitorAlertsChannelTemplateChanged(type)}
  }});
}
function monitorAlertsWaysForChannels(channels,ruleId,templateIds={},accountIds={},delivery={}){
  const cfg=monitorAlertsCfg(),accounts=ensureOpsMonitorCfg().notify.accounts||[];
  return channels.map(type=>{
    const tpl=cfg.channel_templates?.[type];
    const selectedId=Object.hasOwn(accountIds,type)?accountIds[type]:(tpl?.account_id||'');
    const account=accounts.find(a=>a.id===selectedId&&a.type===type&&a.enabled!==false);
    if(!account)return null;
    return {id:`maw_${ruleId}_${type}`,account_id:account.id,template_id:templateIds[type]||'',
      title_tpl:tpl?.title_tpl||'',body_tpl:tpl?.body_tpl||'',var_tpls:{},...delivery[type]};
  }).filter(Boolean);
}
function monitorAlertsReadResourceLevels(){
  const levels=[...document.querySelectorAll('[data-ma-rule-tier]:checked')].map(input=>input.value);
  if(!levels.length){
    monitorAlertsRuleSection('conditions');
    toast('warn','请至少启用一个告警等级','');
    return null;
  }
  const rows=[];
  for(const level of levels){
    const key='tier-'+level,label=opsmonAlertLevelLabel(level);
    const thresholdInput=document.getElementById('ma-rule-'+key+'-threshold');
    const threshold=thresholdInput.value.trim()===''?NaN:Number(thresholdInput.value);
    const duration=monitorAlertsReadTiming(key+'-duration',0);
    const cooldown=monitorAlertsReadTiming(key+'-cooldown',30);
    let invalid,message;
    if(!Number.isFinite(threshold)){
      invalid=thresholdInput;message='请填写有效的条件阈值';
    }else if(!(duration.seconds>=0&&duration.seconds<=2147483647)){
      invalid=document.getElementById('ma-rule-'+key+'-duration');message='请填写有效的持续时间';
    }else if(!(cooldown.seconds>=60&&cooldown.seconds<=2147483647)){
      invalid=document.getElementById('ma-rule-'+key+'-cooldown');message='重复通知间隔最短为 1 分钟，且须在有效范围内';
    }
    if(invalid){
      monitorAlertsRuleSection('conditions');
      invalid.focus();
      toast('warn',label,message);
      return null;
    }
    rows.push({alert_level:level,op:document.getElementById('ma-rule-'+key+'-op').value,threshold,
      duration_sec:duration.seconds,duration_unit:duration.unit,cooldown_sec:cooldown.seconds,
      cooldown_unit:cooldown.unit,cooldown_min:Math.ceil(cooldown.seconds/60)});
  }
  return rows;
}
async function monitorAlertsSaveRule(){
  if(monitorAlertsState.saving)return;
  const cfg=monitorAlertsCfg(),id=document.getElementById('ma-rule-id')?.value||'',name=String(document.getElementById('ma-rule-name')?.value||'').trim(),type=document.getElementById('ma-rule-type')?.value||'resource',group_ids=[...document.querySelectorAll('[data-ma-rule-group]:checked')].map(el=>el.value),service_name=String(document.getElementById('ma-rule-service-name')?.value||'').trim(),channels=[...document.querySelectorAll('[data-ma-rule-channel]:checked')].map(el=>el.value);
  if(!group_ids.length){monitorAlertsRuleSection('conditions');toast('warn','请至少选择一个监控分组','');return}
  if(!name){monitorAlertsRuleSection('conditions');document.getElementById('ma-rule-name').focus();toast('warn','请填写规则名称','');return}
  if((type==='docker_service'||type==='swarm_restart')&&service_name!=='*'&&!/^[A-Za-z0-9_.-]{1,128}$/.test(service_name)){
    monitorAlertsRuleSection('conditions');document.getElementById('ma-rule-service-name').focus();
    toast('warn','服务名称格式不正确','只允许字母、数字、点、横线和下划线');return;
  }
  if(!channels.length){monitorAlertsRuleSection('channels');toast('warn','请至少启用一个通知渠道','');return}
  const analysisMode=document.getElementById('ma-rule-analysis-mode')?.value||'auto';
  const analysisPipelines=analysisMode==='manual'?[...document.querySelectorAll('[data-ma-analysis-pipeline]:checked')].map(el=>el.value):[];
  if(analysisMode==='manual'&&!analysisPipelines.length){
    monitorAlertsRuleSection('conditions');
    toast('warn','请至少选择一条分析流水线','');return;
  }
  const analysis={minutes:Number(document.getElementById('ma-rule-analysis-minutes')?.value)||30,
    ...(analysisMode==='auto'?{}:{pipelines:analysisPipelines})};
  let timings,alertLevels;
  if(type==='resource'){
    alertLevels=monitorAlertsReadResourceLevels();
    if(!alertLevels)return;
    timings=alertLevels[0];
  }else{
    const duration=monitorAlertsReadTiming('duration',0),cooldown=monitorAlertsReadTiming('cooldown',30);
    if((type!=='swarm_restart'||service_name==='*')&&!(duration.seconds>=(type==='heartbeat'?30:0)&&duration.seconds<=2147483647)){
      monitorAlertsRuleSection('conditions');toast('warn',type==='heartbeat'?'心跳超时最短为 30 秒':'请填写有效的持续时间','');return;
    }
    if(!['docker_service','swarm_restart'].includes(type)&&!(cooldown.seconds>=60&&cooldown.seconds<=2147483647)){monitorAlertsRuleSection('conditions');toast('warn','请填写有效的重复通知间隔','最短 1 分钟');return}
    timings={alert_level:monitorAlertsRulePreviewLevel(),duration_sec:type==='swarm_restart'&&service_name!=='*'?0:duration.seconds,
      duration_unit:duration.unit,cooldown_sec:cooldown.seconds,cooldown_unit:cooldown.unit,
      cooldown_min:Math.ceil(cooldown.seconds/60)};
  }
  const recovery=monitorAlertsReadTiming('recovery',30);
  if(!(recovery.seconds>=0&&recovery.seconds<=2147483647)){
    monitorAlertsRuleSection('conditions');toast('warn','请填写有效的恢复确认时间','设为 0 可立即恢复');return;
  }
  timings={...timings,recovery_sec:recovery.seconds,recovery_unit:recovery.unit};
  const ruleId=id||opsmonNewId('nr'),old=(cfg.rules||[]).find(r=>r.id===id);
  const row={...old,...timings,id:ruleId,name,type,group_id:group_ids[0],group_ids,aggregate:type==='heartbeat'?'any':document.getElementById('ma-rule-aggregate').value||'any',
    metric:document.getElementById('ma-rule-metric').value||'cpu',service_name:type==='heartbeat'?'':service_name,
    exclude_version_change:document.getElementById('ma-rule-version').checked,channels,
    excluded_machine_ids:group_ids.some(g=>!g||g==='machine_pool')?[...document.querySelectorAll('#ma-exclusions [data-ma-exclude]:checked')].map(el=>el.value):[],
    email_trend:!!document.getElementById('ma-email-trend')?.checked,
    email_trend_window:document.getElementById('ma-trend-window')?.value||'1h',
    snapshot_top:document.getElementById('ma-rule-snapshot-top').checked,
    snapshot_docker:document.getElementById('ma-rule-snapshot-docker').checked,
    incident_logs:{enabled:['swarm_restart','docker_service'].includes(type)&&!!document.getElementById('ma-log-enabled')?.checked,
      minutes:Number(document.getElementById('ma-log-minutes')?.value||5),days:Number(document.getElementById('ma-log-days')?.value||7)},
    analysis,
    enabled:document.getElementById('ma-rule-enabled').checked};
  if(alertLevels)row.alert_levels=alertLevels;
  else delete row.alert_levels;
  delete row.app_base_url;
  row.template_id=String(old?.template_id||'');
  row.channel_account_ids=Object.fromEntries(channels.map(channel=>[
    channel,document.querySelector(`[data-ma-channel-account="${channel}"]`)?.value||''
  ]));
  row.channel_template_ids=Object.fromEntries(channels.map(channel=>[
    channel,document.querySelector(`[data-ma-channel-template="${channel}"]`)?.value||''
  ]));
  const delivery={};
  for(const channel of channels){
    const account=opsmonFindAcc(row.channel_account_ids[channel]);
    const label=MONITOR_ALERT_CHANNELS[channel].label;
    if(!account||account.type!==channel||account.enabled===false){
      monitorAlertsFocusChannel(channel,'[data-ma-channel-account]');
      toast('warn',label+'请选择可用的发送账号','');return;
    }
    const field=document.querySelector(`[data-ma-channel-fields="${channel}"]`);
    const ding=channel==='dingtalk',atAll=ding&&field.querySelector('[data-ma-ding-all]')?.checked===true;
    const people=atAll?[]:[...field.querySelectorAll('[data-ma-recipient]:checked')].map(input=>input.dataset.maRecipient);
    if(!ding&&!people.length){field.querySelector('.ma-recipient-picker').open=true;monitorAlertsFocusChannel(channel,'.ma-recipient-picker input[type="search"]');toast('warn',label+'请选择通知人','');return}
    if(ding&&opsmonDingMissingRecipients(people).length){field.querySelector('.ma-recipient-picker').open=true;monitorAlertsFocusChannel(channel,'.ma-recipient-picker input[type="search"]');toast('warn','所选成员缺少钉钉用户 ID','请完善用户通知偏好，或取消勾选该成员');return}
    delivery[channel]={recipient_user_ids:people};
    if(ding)delivery[channel].ding_at_all=atAll;
    if(channel==='inbox')delivery[channel].inbox_priority=document.getElementById('ma-inbox-priority').value;
  }
  row.notify_ways=monitorAlertsWaysForChannels(channels,ruleId,row.channel_template_ids,row.channel_account_ids,delivery);
  const before=[...cfg.rules],targets=[...cfg.machine_ids];
  const index=before.findIndex(r=>r.id===ruleId);
  if(index>=0)cfg.rules[index]=row;else cfg.rules.push(row);
  monitorAlertsSyncTargets();
  const saved=await monitorAlertsPersist();
  if(saved?.ok===false){cfg.rules=before;cfg.machine_ids=targets;return}
  monitorAlertsState.groupFilter='';
  const filter=document.getElementById('ma-rule-kind-filter');
  if(filter&&filter.value!==row.type)filter.value='';
  closeMo('mo-monitor-alert-rule');
  monitorAlertsSetView('rules');
  monitorAlertsRenderAll();
  toast('ok','组合告警规则已保存',monitorAlertsConditionText(row));
}
async function monitorAlertsToggleRule(id,on){const cfg=monitorAlertsCfg(),rule=(cfg?.rules||[]).find(r=>r.id===id);if(!rule)return;rule.enabled=!!on;await monitorAlertsPersist();monitorAlertsRenderSummary();monitorAlertsRenderRules()}
async function monitorAlertsCloneRule(id){const cfg=monitorAlertsCfg(),rule=(cfg?.rules||[]).find(r=>r.id===id);if(!rule)return;const copy={...structuredClone(rule),id:opsmonNewId('nr'),name:(rule.name||'规则')+' · 副本',enabled:false};copy.notify_ways=(copy.notify_ways||[]).map(way=>({...way,id:opsmonNewId('maw')}));cfg.rules.push(copy);await monitorAlertsPersist();monitorAlertsRenderAll();toast('ok','规则副本已创建','默认处于停用状态')}
async function monitorAlertsDeleteRule(id){const cfg=monitorAlertsCfg(),rule=(cfg?.rules||[]).find(r=>r.id===id);if(!rule||!await cdpConfirm(`删除告警规则“${rule.name}”？`,{title:'删除告警规则',danger:true}))return;cfg.rules=cfg.rules.filter(r=>r.id!==id);if(cfg.runtime_state?.conditions)Object.keys(cfg.runtime_state.conditions).filter(k=>k.startsWith(id+':')).forEach(k=>delete cfg.runtime_state.conditions[k]);await monitorAlertsPersist();monitorAlertsRenderAll()}
function monitorAlertsRecordMachineHref(machine,record){
  const base=monitorAlertsActionBaseUrl();
  if(!base)return '';
  try{
    const previous=new URL(machine?.action_url||base,base).searchParams;
    const region=machine?.action_region||machine?.region||previous.get('ops_region');
    const role=machine?.action_role||machine?.role||previous.get('ops_role');
    const kind=machine?.action_kind||({resource:'resource',heartbeat:'resource',docker_service:'docker',swarm_restart:'swarm'}[record?.kind])||previous.get('ops_kind');
    if(!region||!role||!kind)return '';
    return monitorAlertsActionUrl(kind,region,role);
  }catch(_){return ''}
}

let dsAlertRead=null;
async function dsRefreshAlerts(){
  const page=document.getElementById('page-dashboard');
  if(!page?.classList.contains('active'))return null;
  const user=getActiveUserId();
  if(!user||!canAccess('monitoralerts')||!workspaceHasBackend()){
    dsAlertRead=null;
    return null;
  }
  if(dsAlertRead?.user!==user)dsAlertRead={user,data:null,error:'',pending:null};
  const state=dsAlertRead;
  if(state.pending)return state.pending;
  const current=()=>dsAlertRead===state&&getActiveUserId()===user;
  const alerts=cdpApiCall('get_dashboard_node_alerts',user).then(result=>{
    if(result?.ok!==true)throw Error(result?.error||'无法读取告警明细');
    return result;
  });
  const records=cdpApiCall('list_ops_alert_records',1,8,'',user,{mode:'records'}).then(result=>{
    if(!result?.ok)throw Error(result?.error||'无法读取最近告警');
    if(current()){
      state.records=result;
      state.recordsError='';
      if(page.classList.contains('active'))dsRenderDashboard();
    }
  });
  state.pending=Promise.allSettled([alerts,records]).then(([result,recent])=>{
    if(!current())return null;
    if(recent.status==='rejected')state.recordsError=cdpShortErr(recent.reason);
    if(result.status==='fulfilled')state.data=result.value;
    state.error=result.status==='rejected'?cdpShortErr(result.reason):'';
    return state.recordsError||state.error||null;
  }).finally(()=>{
    state.pending=null;
    if(current()&&page.classList.contains('active'))dsRenderDashboard();
  });
  return state.pending;
}

function dsOpenAlertHistory(){
  if(!canAccess('monitoralerts'))return;
  nav('monitoralerts');
  monitorAlertsSetView('history',false);
}

function monitorAlertsRecordMetricLabel(record){
  return String(record?.metric||record?.service||'监控指标').trim()||'监控指标';
}
function monitorAlertsRecordMetricChip(record,event){
  const source=event&&typeof event==='object'?{...record,...event}:record;
  const recovered=source?.status==='recovered';
  const metric=monitorAlertsRecordMetricLabel(source);
  const value=source?.value?`当前 ${source.value}`:'';
  const threshold=source?.threshold?`阈值 ${source.threshold}`:'';
  return `<div class="ma-alert-chip" data-recovered="${recovered}">
    <span class="ma-alert-chip-label">${escH(metric)}</span>
    ${value?`<span class="ma-alert-chip-value">${escH(value)}</span>`:''}
    ${threshold?`<span class="ma-alert-chip-threshold">${escH(threshold)}</span>`:''}
  </div>`;
}
function dsOpenAlertNodeBoard(targets){
  if(!canAccess('nodeboard'))return;
  const wanted=new Set(targets.map(pair=>JSON.stringify(pair)));
  const matches=nodeBoardCatalog().filter(n=>n.kind==='machine'&&wanted.has(JSON.stringify([n.region,n.source.role])));
  if(!matches.length){toast('warn','节点不可用','请确认该节点仍在当前账号的机器列表中');return}
  nodeBoard.focusUser=opsUser();
  nodeBoard.focusKeys=matches.map(n=>n.key);
  nodeBoard.previewView='';
  nav('nodeboard');
  nodeBoardRender();
}
function nodeBoardClearFocus(){nodeBoard.focusKeys=null;nodeBoardRender()}
function dsAlertClock(value){
  const raw=String(value||'—');
  const m=raw.match(/^(?:\d{4}[-/])?(\d{1,2})[-/](\d{1,2})[ T](\d\d:\d\d(?::\d\d)?)/);
  return m?`<time title="${escH(raw)}"><b>${m[3]}</b><small>${m[1]}月${m[2]}日</small></time>`:`<time>${escH(raw)}</time>`;
}
function dsRecentAlertsHtml(payload,message='暂无最近告警',error=''){
  const items=Array.isArray(payload?.items)?payload.items:[];
  const rows=items.map(record=>{
    const first=record.machines?.[0],count=Number(record.count)||record.machines?.length||0;
    const context=first?`${monitorAlertsMachineName(first)}${count>1?` 等 ${count} 台`:''}`:record.group||'';
    const measurement=[record.value,record.threshold].map(value=>value==null||value==='—'?'':String(value));
    return `<button type="button" class="ds-recent-row" data-level="${escH(record.alert_level||'normal')}" data-recovered="${record.status==='recovered'}" data-id="${escH(record.id)}" onclick="dsOpenAlertRecord(this.dataset.id)">
      ${dsAlertClock(record.at)}
      ${monitorAlertsLevelStatus(record.alert_level,record.status)}
      <span class="ds-recent-main">
        <strong>${escH(record.event||record.name||'监控告警')}</strong>
        <small>${escH(context||record.region||'')}</small>
        <span class="ds-result"><b>${record.status==='recovered'?'已恢复':'触发'}</b>${measurement[0]?` · ${escH(measurement[0])}`:''}${measurement[1]?`　阈值 ${escH(measurement[1])}`:''}</span>
      </span>
    </button>`;
  }).join('');
  const link=typeof canAccess==='function'&&!canAccess('monitoralerts')?'':'<button type="button" class="btn btn-g btn-xs" onclick="dsOpenAlertHistory()">全部告警 →</button>';
  const hint=error?(rows?'刷新失败，以下为上次结果 · ':'读取失败 · ')+error:!rows?message:'';
  return `<section class="ds-recent"><header><h3>最近告警</h3>${link}</header>${hint?`<div class="ds-recent-note" role="status">${escH(hint)}</div>`:''}${rows}</section>`;
}
function dsOpenAlertRecord(id){
  if(!canAccess('monitoralerts')||!/^[A-Za-z0-9_-]{1,160}$/.test(String(id||'')))return;
  nav('monitoralerts');
  monitorAlertsSetView('history',false);
  void monitorAlertsOpenSnapshot(id);
}

function monitorAlertsRenderHistory(){
  const host=document.getElementById('ma-history-list');if(!host||monitorAlertsState.view!=='history')return;
  if(monitorAlertsState.historyUser!==getActiveUserId())monitorAlertsHistoryInvalidate();
  if(monitorAlertsState.historyLoading)return;
  if(monitorAlertsState.historyLoadedAt&&Date.now()-monitorAlertsState.historyLoadedAt<30000)return;
  void monitorAlertsLoadHistory();
}
async function monitorAlertsLoadHistory(){
  const state=monitorAlertsState,user=getActiveUserId();
  const host=document.getElementById('ma-history-list');
  if(!host)return;
  const note=document.getElementById('ma-history-note');
  const userChanged=state.historyUser!==user;
  if(userChanged){
    state.historyUser=user;state.historyKey='';state.historyRecords=[];
    state.historyExpanded.clear();
    state.historyTotal=0;state.historyPages=1;state.historyPage=1;
    if(note)note.textContent='';
    monitorAlertsRenderHistoryPagination();
  }
  const request=++state.historyRequest;
  const {historyPage:page,historyPageSize:size,historyQuery:query}=state;
  const filters=monitorAlertsHistoryFilters();
  const key=JSON.stringify([page,size,query,filters]);
  const isCurrent=()=>request===state.historyRequest&&getActiveUserId()===user;
  state.historyLoading=true;
  if(userChanged||!host.firstElementChild){
    host.innerHTML=typeof acListSkeleton==='function'?acListSkeleton():'<div class="ma-empty">正在读取告警记录</div>';
  }
  try{
    const result=await opsmonApi('list_ops_alert_records',page,size,query,filters);
    if(!isCurrent())return;
    if(result?.ok===false)throw new Error(result.error||'告警记录加载失败');
    const pages=Math.max(1,Number(result?.pages)||1);
    if(page>pages){state.historyPage=pages;return monitorAlertsLoadHistory()}
    const records=Array.isArray(result?.items)?result.items:[];
    const samePage=state.historyKey===key;
    if(filters.center||!samePage||JSON.stringify(records)!==JSON.stringify(state.historyRecords)){
      state.historyExpanded.clear();
      if(filters.center)acPaint(result);
      else if(filters.mode==='history_list')monitorAlertsRenderFlatHistory(host,records);
      else monitorAlertsRenderHistoryRows(records,samePage&&!userChanged);
      if(!samePage)host.scrollTop=0;
    }
    state.historyTotal=Number(result?.total)||0;
    state.historyPages=pages;
    state.historyRecords=records;
    state.historyKey=key;
    state.historyLoadedAt=Date.now();
    const label=`共 ${state.historyTotal} ${filters.mode==="history_list"?"条":"个分组"}`;
    if(note){note.classList?.remove('has-error');if(note.textContent!==label)note.textContent=label;}
    monitorAlertsRenderHistoryPagination();
  }catch(error){
    if(!isCurrent())return;
    if(!state.historyKey){
      host.innerHTML=`<div class="ma-empty">${workspaceIcon('network')}<strong>告警记录读取失败</strong><span>${escH(error?.message||error)}</span></div>`;
    }else{
      const [lastPage,lastSize,lastQuery,lastFilters]=JSON.parse(state.historyKey);
      state.historyPage=lastPage;state.historyPageSize=lastSize;state.historyQuery=lastQuery;
      monitorAlertsSetFilters({...lastFilters,query:lastQuery});
      const sizeInput=document.getElementById('ma-history-page-size');
      if(sizeInput)sizeInput.value=String(state.historyPageSize);
      note?.classList?.add('has-error');if(note)note.textContent=`刷新失败 · ${cdpShortErr(error)}`;
    }
  }finally{if(isCurrent())state.historyLoading=false}
}
function monitorAlertsMachineName(node){
  return [node.region_label||node.region,node.node||node.role].filter(Boolean).join(' / ')||'未知机器';
}
function monitorAlertsPercent(value){
  if(value==null||value==='')return '—';
  const numeric=Number(String(value).replace(/%$/,''));
  return Number.isFinite(numeric)?`${Math.round(numeric*100)/100}%`:'—';
}
function monitorAlertsMachinePercent(stats){
  const memory=stats.mem??(Number(stats.mem_total)>0&&stats.mem_used!=null
    ?Number(stats.mem_used)*100/Number(stats.mem_total):null);
  const disk=stats.disk_pct??(Number(stats.disk_total)>0&&stats.disk_used!=null
    ?Number(stats.disk_used)*100/Number(stats.disk_total):null);
  return {cpu:monitorAlertsPercent(stats.cpu),memory:monitorAlertsPercent(memory),disk:monitorAlertsPercent(disk)};
}
function monitorAlertsMachineMetrics(stats){
  const {cpu,memory,disk}=monitorAlertsMachinePercent(stats||{});
  return `<span class="ma-machine-metrics">${[['CPU',cpu],['内存',memory],['磁盘',disk]].map(([label,value])=>
    `<span>${label} ${monitorAlertsMetricNumber(value)}</span>`).join('')}</span>`;
}
function monitorAlertsMetricNumber(value){
  const [tone]=nodeBoardMetricLevel(Number(String(value).replace(/%$/,'')));
  return `<b class="ma-metric-number" data-tone="${tone}">${escH(value)}</b>`;
}
function monitorAlertsMachinePreview(record,machine=''){
  const machines=record.machines||[];
  const selected=machine?machines.find(node=>JSON.stringify([String(node.region||''),String(node.role||'')])===machine):null;
  const nodes=(selected?[selected,...machines.filter(node=>node!==selected)]:machines).slice(0,4);
  const more=Math.max(0,(Number(record.count)||record.machines?.length||0)-nodes.length);
  return nodes.map(node=>{
    const {memory,cpu,disk}=monitorAlertsMachinePercent(node.stats||{});
    return `<span class="ma-preview-machine"><b>${escH(monitorAlertsMachineName(node))}</b>
      <span class="ma-machine-metrics"><span>内存 ${monitorAlertsMetricNumber(memory)}</span><span>CPU ${monitorAlertsMetricNumber(cpu)}</span><span>磁盘 ${monitorAlertsMetricNumber(disk)}</span></span></span>`;
  }).join('')+
    (more?`<span class="ma-preview-more">另有 ${more} 台</span>`:'');
}
function monitorAlertsEventTime(record){
  return `${record.status==='recovered'?'恢复':'告警'}时间 <time>${escH(record.at||'—')}</time>`;
}
function monitorAlertsLevelStatus(alertLevel,status,showText=false){
  const level=opsmonAlertLevel(alertLevel),recovered=status==='recovered';
  const label=recovered?'已恢复':'告警';
  return `<span class="ma-level-status" data-level="${escH(level)}"><span class="ma-level-mark">${escH(opsmonAlertLevelLabel(level))}</span><span class="ma-state-icon" data-level="${escH(level)}" data-recovered="${recovered}" role="img" aria-label="${label}" title="${label}">${workspaceIcon(recovered?'check':'bell')}${showText?'<span>'+label+'</span>':''}</span></span>`;
}
function monitorAlertsHistoryRecordHtml(record,machine=''){
  const level=opsmonAlertLevel(record.alert_level),recovered=record.status==='recovered';
  const repeats=Number(record.notify_count)>1?`<span class="ma-history-repeat">通知 ${Number(record.notify_count)} 次</span>`:'';
  const machines=record.machines||[];
  const selected=machine&&machines.find(node=>JSON.stringify([String(node.region||''),String(node.role||'')])===machine);
  const preview=(selected?[selected,...machines.filter(node=>node!==selected)]:machines).slice(0,3);
  return `<article class="ma-history-record-item" data-level="${escH(level)}" data-recovered="${recovered}">
    <div class="ma-history-record-row">
      <span class="ma-event-time">${monitorAlertsEventTime(record)}</span>
      ${monitorAlertsLevelStatus(level,record.status,true)}
      <div class="ma-record-summary-main">
        <button type="button" class="ma-record-title-button" data-id="${escH(record.id)}" onclick="monitorAlertsOpenSnapshot(this.dataset.id)">${escH(record.event||record.name||'监控告警')}</button>
        ${monitorAlertsRecordMetricChip(record)}
        ${record.service||repeats?`<small>${escH(record.service==='@docker'?'Docker 状态采集':record.service||'')}${repeats}</small>`:''}
      </div>
      <div class="ma-record-summary-machines">${preview.map(node=>`<span>${escH(monitorAlertsMachineName(node))}</span>`).join('')||'<span class="ma-history-muted">未保存机器摘要</span>'}${Number(record.count)>3?`<small>等 ${Number(record.count)} 台</small>`:''}</div>
      <div class="ma-record-actions">
        <span aria-hidden="true">›</span>
      </div>
    </div>
  </article>`;
}
function monitorAlertsHistoryFilters(){
  if(typeof acFilters==='function')return acFilters();
  const mode=document.getElementById('ma-history-mode')?.value||'history_list';
  const filters={mode};
  for(const name of ['status','level','kind']){
    const input=document.getElementById('ma-history-'+name);
    if(!input)continue;
    input.hidden=mode==='history_groups';
    if(!input.hidden&&input.value)filters[name]=input.value;
  }
  return filters;
}
function monitorAlertsSetFilters(values){
  if(typeof acRestore==='function')return acRestore(values);
  for(const name of ['mode','query','status','level','kind']){
    const input=document.getElementById('ma-history-'+name);
    if(input)input.value=values[name]||'';
  }
  monitorAlertsHistoryFilters();
}
function monitorAlertsResetHistory(){
  monitorAlertsSetFilters({mode:'history_list'});
  monitorAlertsSearchHistory();
}
function monitorAlertsRenderFlatHistory(host,records){
  if(!records.length){
    host.innerHTML='<div class="ma-empty"><strong>暂无匹配的告警记录</strong><button type="button" class="btn btn-s btn-sm" onclick="monitorAlertsResetHistory()">清除筛选</button></div>';
    return;
  }
  host.innerHTML=`<div class="ma-group-log ma-flat-log">
    <div class="ma-history-columns" aria-hidden="true"><span>发生时间</span><span>等级与状态</span><span>告警与触发值</span><span>受影响机器</span><span>操作</span></div>
    ${records.map(record=>monitorAlertsHistoryRecordHtml(record)).join('')}
  </div>`;
}
function monitorAlertsRenderHistoryRows(groups,preserveOpen){
  const host=document.getElementById('ma-history-list');if(!host)return;
  const scrollTop=host.scrollTop;
  const opened=new Map(preserveOpen?[...host.querySelectorAll('.ma-record-group[open]')].map(group=>[group.dataset.group,group.dataset]):[]);
  host.innerHTML=groups.map((group,index)=>`<details class="ma-record-group" data-group="${escH(group.key)}" data-machine="${escH(opened.get(group.key)?.machine||'')}" data-machine-search="${escH(opened.get(group.key)?.machineSearch||'')}" data-machines-expanded="${opened.get(group.key)?.machinesExpanded==='true'}" ${opened.has(group.key)||(!preserveOpen&&index===0)?'open':''} ontoggle="monitorAlertsToggleHistory(this)">
    <summary><div class="ma-group-heading"><strong>${escH(group.name)}</strong>${group.dynamic?'<span class="ma-dynamic">动态聚合 · 单机计时</span>':''}
      ${group.latest_event?`<div class="ma-group-event">${monitorAlertsLevelStatus(group.latest_level,group.latest_status,true)}<span>${escH(group.latest_event)}</span></div>`:''}</div>
      <span class="ma-group-count">${Number(group.count)||0} 条 · 最近 ${escH(group.latest_at||'—')}</span><span class="ma-level-arrow" aria-hidden="true">›</span></summary>
    <div class="ma-group-level-body"></div>
  </details>`).join('')||`<div class="ma-empty">${workspaceIcon('bell')}<strong>没有匹配的告警记录</strong></div>`;
  host.scrollTop=scrollTop;
}
function monitorAlertsToggleHistory(element){
  if(element.open&&element.isConnected&&!element.querySelector('.ma-group-log'))void monitorAlertsLoadGroupHistory(element);
}
function monitorAlertsFilterHistory(button){
  const group=button.closest('.ma-record-group');
  group.dataset.machine=button.dataset.machineKey;
  void monitorAlertsLoadGroupHistory(group);
}
function monitorAlertsMachineFilterHtml(machines,machine,expanded,total,search=''){
  const chip=({key,label})=>`<button type="button" class="ma-machine-chip" aria-pressed="${machine===key}" data-machine-key="${escH(key)}" title="${escH(label)}" onclick="monitorAlertsFilterHistory(this)">${escH(label)}</button>`;
  const selected=machines.find(item=>item.key===machine);
  return `<div class="ma-machine-filter" data-expanded="${expanded}" data-searching="${!!search.trim()}">
    <div class="ma-machine-filter-head"><span>筛选机器</span><span>${machines.length} 台${machine?` · ${Number(total)||0} 条匹配记录`:''}</span>
      ${selected?`<span class="ma-machine-current" title="${escH(selected.label)}">已选 ${escH(selected.label)}</span>`:''}
      <button type="button" class="btn btn-g btn-xs ma-machine-expand" aria-expanded="${expanded}" onclick="monitorAlertsToggleMachineChoices(this)">${expanded?'收起':'展开'}</button></div>
    ${machines.length>6?`<label class="ma-machine-search"><span>查找机器</span><input class="fi" type="search" maxlength="120"
      value="${escH(search)}" placeholder="机器名称或大区" oninput="monitorAlertsSearchMachines(this)"><small aria-live="polite"></small></label>`:''}
    <div class="ma-machine-choices" role="group" aria-label="按机器筛选">${chip({key:'',label:'全部'})}
      <div class="ma-machine-grid">${machines.map(chip).join('')}</div></div>
  </div>`;
}
function monitorAlertsSearchMachines(input){
  const filter=input.closest('.ma-machine-filter'),group=input.closest('.ma-record-group');
  if(!filter||!group)return;
  const value=String(input.value||'').trim().toLocaleLowerCase();
  group.dataset.machineSearch=input.value;
  filter.dataset.searching=String(!!value);
  const buttons=[...filter.querySelectorAll('.ma-machine-grid>button')];
  let matches=0;
  for(const button of buttons){
    const found=!value||button.textContent.toLocaleLowerCase().includes(value);
    button.hidden=!found;if(found)matches++;
  }
  const note=filter.querySelector('.ma-machine-search small');
  if(note)note.textContent=value?`匹配 ${matches} 台`:'';
}
function monitorAlertsToggleMachineChoices(button){
  const group=button.closest('.ma-record-group'),filter=button.closest('.ma-machine-filter');
  const expanded=filter.dataset.expanded!=='true';
  group.dataset.machinesExpanded=filter.dataset.expanded=String(expanded);
  button.setAttribute('aria-expanded',String(expanded));
  button.textContent=expanded?'收起':'展开';
}
async function monitorAlertsLoadGroupHistory(element,page=1,reload=false){
  const body=element.querySelector('.ma-group-level-body');if(!body)return;
  const state=monitorAlertsState,user=getActiveUserId(),query=state.historyQuery;
  const {group,level,machine=''}=element.dataset;
  const key=JSON.stringify([group,level,machine,page,query]);
  if(reload)state.historyExpanded.delete(key);
  let request=state.historyExpanded.get(key);
  if(!request){
    request=opsmonApi('list_ops_alert_records',page,15,query,{mode:'history',group,level,...(machine?{machine}:{})}).then(result=>{
      if(result?.ok!==true)throw Error(result?.error||'历史读取失败');
      return result;
    });
    state.historyExpanded.set(key,request);
    while(state.historyExpanded.size>24)state.historyExpanded.delete(state.historyExpanded.keys().next().value);
    request.catch(()=>{if(state.historyExpanded.get(key)===request)state.historyExpanded.delete(key)});
  }
  const token=Symbol();
  body.historyRequest=token;
  if(!body.firstElementChild)body.innerHTML='<div class="ma-history-muted">正在读取分组记录…</div>';
  const current=()=>getActiveUserId()===user&&state.historyQuery===query&&body.isConnected&&body.historyRequest===token;
  try{
    const result=await request;
    if(!current())return;
    if(page>result.pages)return monitorAlertsLoadGroupHistory(element,result.pages);
    const machines=result.machines||[];
    if(machine&&!machines.some(item=>item.key===machine)){
      delete element.dataset.machine;
      return monitorAlertsLoadGroupHistory(element);
    }
    const rows=(result.items||[]).map(record=>monitorAlertsHistoryRecordHtml(record,machine)).join('');
    const active=body.ownerDocument?.activeElement;
    const focused=active?.matches?.('.ma-machine-chip')&&body.contains(active);
    body.innerHTML=`${monitorAlertsMachineFilterHtml(machines,machine,element.dataset.machinesExpanded==='true',result.total,element.dataset.machineSearch||'')}
      <div class="ma-group-log">${rows?`<div class="ma-history-columns" aria-hidden="true"><span>时间</span><span>等级</span><span>告警与触发值</span><span>受影响机器</span><span>操作</span></div>${rows}`:'<div class="ma-history-muted">暂无历史记录</div>'}</div>
      ${result.pages>1?`<div class="ma-log-pages"><span>第 ${page} / ${result.pages} 页</span>
        <button type="button" class="btn btn-s btn-xs" ${page<=1?'disabled':''} onclick="monitorAlertsLoadGroupHistory(this.closest('details'),${page-1})">上一页</button>
        <button type="button" class="btn btn-s btn-xs" ${page>=result.pages?'disabled':''} onclick="monitorAlertsLoadGroupHistory(this.closest('details'),${page+1})">下一页</button>
      </div>`:''}`;
    const search=element.dataset.machineSearch && body.querySelector('.ma-machine-search input');
    if(search&&search.value)monitorAlertsSearchMachines(search);
    if(focused)body.querySelector('.ma-machine-chip[aria-pressed="true"]')?.focus({preventScroll:true});
  }catch(error){
    if(current())body.innerHTML=`<div class="ma-history-muted">${escH(error.message)} <button class="btn btn-s btn-xs" type="button" onclick="monitorAlertsLoadGroupHistory(this.closest('details'),${page},true)">重试</button></div>`;
  }
}
function monitorAlertsSnapshotTime(value){
  if(!Number(value))return '—';
  return fmtCn(new Date(Number(value)*1000));
}
function monitorAlertsSnapshotSize(value){
  if(value==null||value===''||!Number.isFinite(Number(value)))return '—';
  let size=Number(value);
  const units=['KB','MB','GB','TB'];
  let index=0;
  while(size>=1024&&index<units.length-1){size/=1024;index++}
  return `${Math.round(size*100)/100} ${units[index]}`;
}
function monitorAlertsSnapshotLines(title,rows,open=false){
  if(!rows.length)return '';
  return `<details class="ma-snapshot-panel" ${open?'open':''}><summary><b>${escH(title)}</b><span>${rows.length} 项</span></summary>
    <div class="ma-snapshot-lines">${rows.map(row=>{
      const [primary,secondary,value]=row;
      return `<div class="ma-snapshot-line"><div><strong>${escH(primary??'—')}</strong>${secondary?`<small>${escH(secondary)}</small>`:''}</div><b>${escH(value??'—')}</b></div>`;
    }).join('')}</div></details>`;
}
function monitorAlertsResourceTable(title,headers,rows,open=false,initialSort=''){
  if(!rows.length)return '';
  const sortKey=label=>label==='CPU'?'cpu':label==='系统占比%'?'share':'';
  const sorted=rows.map((row,index)=>({row,index}));
  const sortIndex=headers.findIndex(label=>sortKey(label)===initialSort&&initialSort);
  const numeric=value=>{const match=String(value??'').match(/^\s*([\d.]+)/);return match?Number(match[1]):-Infinity};
  if(sortIndex>=0)sorted.sort((a,b)=>numeric(b.row[sortIndex])-numeric(a.row[sortIndex])||a.index-b.index);
  return `<details class="ma-snapshot-table" ${open?'open':''}><summary><b>${escH(title)}</b><span>${rows.length} 项</span></summary>
    <div class="ma-snapshot-table-scroll"><table><thead><tr>${headers.map(label=>{const key=sortKey(label);return key?`<th scope="col" data-sort-key="${key}" aria-sort="${key===initialSort?'descending':'none'}"><button type="button" class="ma-sort-button" onclick="monitorAlertsSortTable(this)">${escH(label)} <span aria-hidden="true">${key===initialSort?'↓':'↕'}</span></button></th>`:`<th scope="col">${escH(label)}</th>`}).join('')}</tr></thead>
    <tbody>${sorted.map(({row,index})=>`<tr data-original-index="${index}">${row.map((cell,i)=>{
      const val=escH(cell??'—');
      if(title!=='资源概览'||i!==1||!/^\d+(\.\d+)?%$/.test(String(cell)))return `<td>${val}</td>`;
      const n=parseFloat(cell);
      return `<td><div class="ma-use" data-state="${n>=90?'high':n>=70?'warm':'normal'}"><span><i style="width:${Math.min(100,n)}%"></i></span><b>${val}</b></div></td>`;
    }).join('')}</tr>`).join('')}</tbody></table></div></details>`;
}
function monitorAlertsSortTable(button){
  const th=button.closest('th'),table=th?.closest('table');
  if(!table)return;
  const direction=th.getAttribute('aria-sort')==='descending'?'ascending':'descending';
  const column=th.cellIndex,rows=[...table.tBodies[0].rows];
  const value=row=>{const match=row.cells[column]?.textContent.match(/^\s*([\d.]+)/);return match?Number(match[1]):null};
  rows.sort((a,b)=>{const x=value(a),y=value(b);return x==null?(y==null?Number(a.dataset.originalIndex)-Number(b.dataset.originalIndex):1):y==null?-1:(direction==='descending'?y-x:x-y)||Number(a.dataset.originalIndex)-Number(b.dataset.originalIndex)});
  table.tHead.querySelectorAll('[data-sort-key]').forEach(head=>{head.setAttribute('aria-sort',head===th?direction:'none');head.querySelector('span').textContent=head===th?(direction==='descending'?'↓':'↑'):'↕'});
  table.tBodies[0].append(...rows);
}
function monitorAlertsProcessTable(title,items,showCpu,open){
  const rows=items.map(item=>{
    const name=String(item.name||'进程').trim().split(/\s+/)[0];
    const process=[item.workload||name,item.workload&&name!==item.workload?name:'',item.pid!=null?`PID ${item.pid}`:''].filter(Boolean).join(' · ');
    const container=item.container_name||'-';
    const cpu=monitorAlertsPercent(item.cpu)+(item.host_cpu!=null?' · 整机 '+monitorAlertsPercent(item.host_cpu):'');
    return [process,container,...(showCpu?[cpu]:[]),
      monitorAlertsPercent(item.mem),monitorAlertsSnapshotSize(item.rss_kb),item.user||'—'];
  });
  return monitorAlertsResourceTable(title,['进程 / PID','关联容器',...(showCpu?['CPU']:[]),'内存','RSS','用户'],rows,open);
}
function monitorAlertsCpuProcesses(node,open){
  const sample=node.cpu_sample;
  const seconds=Number(sample?.seconds);
  const aligned=sample&&Number.isFinite(seconds)&&seconds>0&&['ok','partial'].includes(sample.status);
  if(!aligned&&!node.cpu_top?.length&&!sample)return '';
  const end=Number(node.sampled_at);
  const window=aligned&&end>seconds?`${monitorAlertsSnapshotTime(end-seconds)} 至 ${monitorAlertsSnapshotTime(end)}`:'';
  const note=aligned
    ?`进程采样 ${window||`${seconds} 秒`} · 进程 CPU 以单核 100% 计，主机 CPU 以全部核心计${sample.status==='partial'?' · 部分进程数据不可用':''}${Number(sample.exited)>0?` · ${Number(sample.exited)} 个进程在采样期间退出`:''}`
    :sample?.status==='unavailable'?'触发窗口内的进程采样不可用，无法据此定位占用来源。':'历史进程排名采用旧版采样口径，可能与主机告警时间不同。';
  return `<div class="ma-snapshot-meta">${escH(note)}</div>`+
    monitorAlertsProcessTable(aligned?'采样窗口 CPU 占用排行':'CPU 占用排行',sample?.status==='unavailable'?[]:node.cpu_top||[],true,open);
}
function monitorAlertsMachineTrigger(node){
  const groupAverage=String(node.alert_event||'').includes('分组平均');
  const hasNodeValue=node.alert_value!=null&&node.alert_value!==''&&!/^\d+\s*台/.test(String(node.alert_value));
  const values=groupAverage?[node.collection_error]:[node.alert_event,
    hasNodeValue?`记录值 ${node.alert_value}`:'',
    node.alert_threshold!=null&&node.alert_threshold!==''?`阈值 ${node.alert_threshold}`:'',node.alert_status,node.collection_error];
  const label=[...new Set(values.filter(Boolean))].join(' · ');
  return label?`<div class="ma-snapshot-trigger">${escH(label)}</div>`:'';
}
function monitorAlertsDockerMemoryKb(value){
  const match=String(value||'').split('/')[0].trim().match(/^([\d.]+)\s*([KMGT]?)(i?B)$/i);
  if(!match)return null;
  const exponent=' KMGT'.indexOf(match[2].toUpperCase()||' ');
  return Number(match[1])*Math.pow(match[3].length===2?1024:1000,exponent)/1024;
}
function monitorAlertsSnapshotNode(node,record,sectionsEnabled,index){
  const stats=node.stats||{}, {cpu,memory,disk}=monitorAlertsMachinePercent(stats);
  const rate=value=>value==null?'—':monFmtBytes(Number(value));
  const capacity=(used,total,format=monitorAlertsSnapshotSize)=>total>0?`${format(used)} / ${format(total)}`:format(used);
  const root=(node.mounts||[]).find(item=>item.mount==='/')||{};
  const linkPct=(bytes,speed)=>bytes==null||!(Number(speed)>0)?'—':monitorAlertsPercent(Number(bytes)*800/Number(speed)/1000000);
  const netRate=rate;
  const interfaces=stats.interfaces||[];
  const single=interfaces.length===1?interfaces[0]:{};
  const netRates=[(stats.net_tx_rate??single.tx_rate)!=null?`⬆ ${netRate(stats.net_tx_rate??single.tx_rate)}`:'',
    (stats.net_rx_rate??single.rx_rate)!=null?`⬇ ${netRate(stats.net_rx_rate??single.rx_rate)}`:''].filter(Boolean).join(' / ');
  const resources=monitorAlertsResourceTable('资源概览',['资源','使用率','用量 / 容量'],[
    ['CPU',cpu,stats.cores?`${stats.cores} 核`:'—'],
    ['内存',memory,capacity(stats.mem_used,stats.mem_total)],
    ['Swap',stats.swap_used!=null&&stats.swap_total>0?monitorAlertsPercent(Number(stats.swap_used)*100/Number(stats.swap_total)):'—',
      capacity(stats.swap_used,stats.swap_total)],
    ['磁盘',disk==='—'?monitorAlertsPercent(root.used_pct):disk,capacity(stats.disk_used??root.used_kb,stats.disk_total??root.total_kb)],
    ['根分区 inode',monitorAlertsPercent(root.inode_pct),capacity(root.inode_used,root.inode_total,n=>n==null?'—':String(n))],
    ['网络','—',netRates||'—'],
  ],true);
  const metric=String(record.metric||'');
  const load=stats.load1??stats.load;
  const overview=[['CPU',cpu,stats.cores?`${stats.cores} 核`:'',/CPU/i],
    ['内存',memory,capacity(stats.mem_used,stats.mem_total),/内存|\bmem\b/i],
    ['磁盘',disk==='—'?monitorAlertsPercent(root.used_pct):disk,capacity(stats.disk_used??root.used_kb,stats.disk_total??root.total_kb),/磁盘|\bdisk\b/i]];
  if(/Swap/i.test(metric))overview.push(['Swap',stats.swap_total>0&&stats.swap_used!=null?monitorAlertsPercent(stats.swap_used*100/stats.swap_total):'—',capacity(stats.swap_used,stats.swap_total),/Swap/i]);
  if(/负载|load1/i.test(metric))overview.push(['系统负载',load??'—','1 分钟',/负载|load1/i]);
  const network=monitorAlertsResourceTable('网卡带宽明细',['网卡','链路速率','入站速率','出站速率','入站占比','出站占比'],
    interfaces.map(item=>[item.name,item.speed_mbps?`${item.speed_mbps} Mbps · ${item.speed_source||'归档'}`:'—',
      netRate(item.rx_rate),netRate(item.tx_rate),linkPct(item.rx_rate,item.speed_mbps),linkPct(item.tx_rate,item.speed_mbps)]));
  const identity=[node.node&&node.role!==node.node?node.role:'',node.ip,stats.hostname,stats.os,stats.timezone].filter(Boolean).join(' · ');
  const href=monitorAlertsRecordMachineHref(node,record);
  const isDisk=/disk|磁盘|inode/i.test(metric),isCpu=/cpu|load|负载/i.test(metric),isMem=/^mem$|内存|swap/i.test(metric);
  const isNetwork=/网络|带宽|net_in|net_out|network/i.test(metric);
  const cpuSection=monitorAlertsCpuProcesses(node,isCpu);
  const memorySection=monitorAlertsProcessTable('内存占用排行',node.procs||[],false,isMem);
  const diskSection=[
    monitorAlertsSnapshotLines('磁盘挂载',(node.mounts||[]).map(item=>[
      item.mount,[item.filesystem||item.device,item.type||item.fs,`${monitorAlertsSnapshotSize(item.used_kb)} / ${monitorAlertsSnapshotSize(item.total_kb)}`,
        item.inode_pct!=null&&`inode ${monitorAlertsPercent(item.inode_pct)}`].filter(Boolean).join(' · '),monitorAlertsPercent(item.used_pct)]),isDisk),
    monitorAlertsSnapshotLines('目录占用排行',(node.disk_top||[]).map(item=>[item.path||item.name,'',monitorAlertsSnapshotSize(item.used_kb)]),isDisk),
    monitorAlertsSnapshotLines('容器日志占用',(node.container_log_top||[]).map(item=>[item.name||item.path,item.name?item.path:'',monitorAlertsSnapshotSize(item.used_kb)]),isDisk)
  ].join('');
  const evidenceSections=[[isCpu,cpuSection],[isMem,memorySection],[isDisk,diskSection],[isNetwork,network]];
  const sections=evidenceSections.filter(([focus])=>focus).map(([,html])=>html).join('');
  const secondary=evidenceSections.filter(([focus])=>!focus).map(([,html])=>html).join('');
  const detailsTime=[node.resources_at&&node.resources_at!==node.sampled_at&&(node.procs?.length||node.cpu_top?.length||node.mounts?.length)?`资源明细 ${monitorAlertsSnapshotTime(node.resources_at)}`:'',
    node.containers_at&&node.containers_at!==node.sampled_at&&node.containers?.length?`Docker ${monitorAlertsSnapshotTime(node.containers_at)}`:'',
    node.disk_top_sampled_at?`目录排行 ${monitorAlertsSnapshotTime(node.disk_top_sampled_at)}`:''].filter(Boolean).join(' · ');
  const extra=[stats.cpu_model,stats.load!=null||stats.load1!=null?`负载 ${stats.load??stats.load1}`:'',
    stats.processes!=null?'进程 '+stats.processes:'',stats.tcp_connections!=null?'TCP 连接 '+stats.tcp_connections:'',
    stats.logged_users!=null?'登录用户 '+stats.logged_users:'',stats.cpu_user!=null?'用户 '+monitorAlertsPercent(stats.cpu_user):'',
    stats.cpu_sys!=null?'系统 '+monitorAlertsPercent(stats.cpu_sys):'',
    stats.mem_psi_some_avg10!=null?`内存压力 PSI（10 秒） ${monitorAlertsPercent(stats.mem_psi_some_avg10)}`:'',
    stats.cpu_iowait!=null?`I/O 等待 ${monitorAlertsPercent(stats.cpu_iowait)}`:'',
    stats.cpu_steal!=null?`CPU Steal ${monitorAlertsPercent(stats.cpu_steal)}`:'',
    stats.uptime!=null?`已运行 ${Math.floor(Number(stats.uptime)/3600)} 小时`:''].filter(Boolean).join(' · ');
  const unavailable=[
    sectionsEnabled?.top&&!node.cpu_top?.length&&!node.procs?.length?'进程明细未归档':'',
    sectionsEnabled?.docker&&!node.containers?.length?'Docker 容器明细未归档':'',
    node.disk_top_error,
    node.deleted_open?.partial&&!node.deleted_open.file_count?'已删除文件扫描范围受限，结果可能不完整':'',
    node.disk_top_timed_out||node.disk_top_limited||node.disk_top_skipped_count?'目录排行仅包含已完成的扫描结果':''
  ].filter(Boolean);
  return `<article class="ma-snapshot-node" data-ma-machine="${index}" data-ma-node-key="${escH(JSON.stringify([node.region,node.role,node.id]))}" data-disk-pending="${!!node.disk_top_pending}" data-level="${escH(opsmonAlertLevel(record.alert_level))}" data-recovered="${record.status==='recovered'}">
    <header><div><h3>${escH(monitorAlertsMachineName(node))}</h3>
      ${identity?`<small>${escH(identity)}</small>`:''}
      ${node.sampled_at?`<small>${node.last_known?'最后有效采样':'采样'} ${escH(monitorAlertsSnapshotTime(node.sampled_at))}</small>`:''}</div>
      ${href?`<a class="btn btn-s btn-xs" href="${escH(href)}" target="_blank" rel="noopener">去运维</a>`:''}
    </header>
    ${monitorAlertsMachineTrigger(node)}
    <dl class="ma-snapshot-kpis">${overview.filter(([label])=>isDisk?label===(/inode/i.test(metric)?'根分区 inode':'磁盘'):isCpu?label===(/负载|load1/i.test(metric)?'系统负载':'CPU'):isMem?label===(/swap/i.test(metric)?'Swap':'内存'):false).map(([label,value,amount,match])=>`<div data-trigger="true"><dt>${label}</dt>
      <dd>${value!=null&&String(value).endsWith('%')?monitorAlertsMetricNumber(value):`<b>${escH(value)}</b>`}${amount&&amount!=='—'?`<small>${escH(amount)}</small>`:''}</dd></div>`).join('')}</dl>
    ${isDisk&&node.deleted_open?.file_count>0?`<div class="ma-snapshot-trigger">已删除但仍被进程持有的文件：${escH(monitorAlertsSnapshotSize(node.deleted_open.allocated_kb))} · ${Number(node.deleted_open.file_count)} 个${node.deleted_open.partial?' · 可见文件下限':''}。可在运维终端用 lsof +L1 定位。</div>`:''}
    ${isDisk&&node.disk_top_error?`<div class="ma-snapshot-warning">目录分析失败 · ${escH(node.disk_top_error)}</div>`:''}
    ${isDisk&&node.disk_top_timed_out?'<div class="ma-snapshot-warning">目录扫描超时，排行可能不完整。</div>':''}
    ${isDisk&&node.disk_top_pending?'<p class="ma-snapshot-hint">后台分析中，可稍后刷新。</p>':''}
    ${isDisk&&node.container_log_partial?'<p class="ma-snapshot-hint">部分容器日志大小未能读取，排行可能不完整。</p>':''}
    ${isDisk&&!node.disk_top_pending&&!node.disk_top?.length&&!node.container_log_top?.length&&!node.disk_top_error?'<p class="ma-snapshot-hint">暂无已归档的目录或容器日志分析。</p>':''}
    ${sections}
    <details class="ma-snapshot-panel ma-snapshot-extra"><summary>其他资源与采样信息</summary>
      ${!isDisk&&node.deleted_open?.file_count>0?`<div class="ma-snapshot-trigger">已删除但仍被进程持有的文件：${escH(monitorAlertsSnapshotSize(node.deleted_open.allocated_kb))} · ${Number(node.deleted_open.file_count)} 个</div>`:''}
      ${extra||detailsTime?`<div class="ma-snapshot-meta">${escH([extra,detailsTime].filter(Boolean).join(' · '))}</div>`:''}
      ${resources}${secondary}
      ${isDisk&&unavailable.length?'<div class="ma-snapshot-meta">'+escH(unavailable.join(' · '))+'</div>':''}
      ${stats.sample_seconds&&interfaces.length?`<div class="ma-snapshot-meta">网络占比按采样速率 ÷ 链路速率计算 · 采样间隔 ${escH(stats.sample_seconds)} 秒</div>`:''}
    </details>
    ${node.details_trimmed?'<div class="ma-snapshot-meta">部分资源明细已按归档上限截取。</div>':''}
    ${unavailable.length&&!isDisk?`<div class="ma-snapshot-meta">${escH(unavailable.join(' · '))}</div>`:''}
    </article>`;
}
function monitorAlertsRunningContainers(nodes,evidence){
  const rows=nodes.flatMap(node=>{
    const stats=node.stats||{},metricsByName=new Map();
    for(const item of node.container_stats||[]){
      for(const key of [item.Name,item.Container,item.ID].filter(Boolean))metricsByName.set(String(key).replace(/^\//,''),item);
    }
    return (node.containers||[]).filter(item=>{
      const state=String(item.State||item.state||'').trim();
      const status=String(item.Status||item.status||'').trim();
      return state?/^running$/i.test(state):/^(up|running)\b/i.test(status)&&!/\(paused\)/i.test(status);
    }).map(item=>{
      const name=String(item.Names||item.Name||item.ID||'-');
      const metrics=metricsByName.get(name.replace(/^\//,''))||metricsByName.get(String(item.ID||''))||{};
      const memoryKb=monitorAlertsDockerMemoryKb(metrics.MemUsage);
      return [name,monitorAlertsMachineName(node),item.Image,item.Status||item.State,metrics.CPUPerc,metrics.MemUsage,metrics.MemPerc,
        memoryKb==null||!(Number(stats.mem_total)>0)?'-':monitorAlertsPercent(memoryKb*100/Number(stats.mem_total)),
        metrics.PIDs,metrics.NetIO,metrics.BlockIO];
    });
  });
  if(rows.length||!Array.isArray(evidence?.containers)||evidence.service==='@docker')return rows;
  return evidence.containers.filter(item=>/^running$/i.test(String(item.state||''))||
    (!item.state&&/^(up|running)\b/i.test(String(item.status||''))&&!/\(paused\)/i.test(item.status))).map(item=>[
      item.name||item.id||'-',item.node||'-',item.image,item.status||item.state,item.cpu,item.mem,item.mem_pct,'-',item.pids,item.net_io,item.block_io
    ]);
}
function monitorAlertsSnapshotContent(result,sort=''){
  const {item:record,snapshot}=result;
  const level=opsmonAlertLevel(record.alert_level), recovered=record.status==='recovered';
  const event=snapshot?.event||record;
  const nodes=snapshot?snapshot.nodes||[]:record.machines||[];
  const cluster=snapshot?.swarm;
  const items=record.deliveries||[];
  const deliveries=items.map(item=>`<details class="ma-history-delivery ${item.ok?'ok':'failed'}"><summary><b>${escH(item.channel_name||item.channel||'通知')}</b>
      <span>${escH(item.account_name||'')}</span><strong>${item.ok?'已发送':'发送失败'}</strong></summary>
      ${item.error?`<p class="ma-history-delivery-error">${escH(item.error)}</p>`:''}
      <div class="ma-history-delivery-title">${escH(item.title||'')}</div><pre>${escH(item.body||'（无正文）')}</pre></details>`).join('');
  const source={...record,...event};
  const title=event.event||record.event||record.name||'监控告警';
  const rule=record.name&&!title.includes(record.name)?record.name:'';
  const failed=items.filter(item=>!item.ok).length;
  const facts=[...(record.group&&nodes.length===1?[['分组',record.group]]:[]),...(record.dynamic_source?[['来源',record.dynamic_source+(record.kind==='swarm_restart'?' · 按服务计时':' · 单机计时')]]:[]),...(event.duration||record.duration?[['触发时长',event.duration||record.duration]]:[]),['受影响机器',`${Number(record.count)||nodes.length||0} 台`]];
  const evidence=snapshot?.service_evidence;
  const containers=monitorAlertsRunningContainers(nodes,evidence),containerView=sort==='cpu'||sort==='share';
  const objectName=name=>name==='@docker'?'Docker 状态采集':name;
  const faultObjects=evidence?`<section class="ma-snapshot-section ma-fault-objects" data-recovered="${recovered}"><h3>${recovered?'恢复对象':'故障对象'}</h3>
    ${evidence.service?`<p><b>${escH(objectName(evidence.service))}</b> · ${escH(evidence.event||'')}</p>`:''}
    <p class="ma-snapshot-hint">${escH([evidence.image,evidence.replicas_text&&'运行 / 期望副本 '+evidence.replicas_text,evidence.update_state&&'更新状态 '+evidence.update_state,evidence.sampled_at&&monitorAlertsSnapshotTime(evidence.sampled_at)].filter(Boolean).join(' · '))}</p>
    ${monitorAlertsResourceTable('服务任务',['任务','节点','当前状态','期望状态','错误'],(evidence.tasks||[]).map(t=>[t.name||t.id,t.node,t.current,t.desired,t.error]),true)}
    ${monitorAlertsResourceTable('关联容器状态',['容器','节点','镜像','状态','重启次数','错误'],(evidence.containers||[]).map(c=>[c.name||c.id,c.node,c.image,c.status||c.state,c.restarts,c.error]),true)}
    </section>`:'';
  const diagnostics=[
    ...nodes.map(node=>({...node.diagnostics,node:monitorAlertsMachineName(node),collection:node.collection_error})),
    ...(cluster?.diagnostics||[])
  ];
  const errorSummary=diagnostics.map(row=>{
    const line=row.error||row.collection||(row.lines||[]).slice().reverse().find(monitorAlertsErrorLine)||
      (/失败|不可用|拒绝|无可用|超时|未找到/.test(row.message||'')?row.message:'');
    return line?[row.node,row.task_id,String(line).slice(0,400)]:null;
  }).find(Boolean);
  return `<div class="ma-snapshot-page">
    <section class="ma-snapshot-hero" data-level="${level}" data-recovered="${recovered}">
      <div class="ma-snapshot-heading">
        <div class="ma-snapshot-state">${monitorAlertsLevelStatus(level,record.status)}</div>
        <h2>${escH(title)}</h2>
        <strong class="ma-focus-name">${escH([nodes.length===1?monitorAlertsMachineName(nodes[0]):record.group,objectName(record.service)].filter(Boolean).join(' · '))}</strong>
        ${rule?`<p>${escH(rule)}</p>`:''}
        <div class="ma-snapshot-time">${monitorAlertsEventTime(record)}${snapshot&&event.at&&event.at!==record.at?`<small>快照归档 ${escH(event.at)}</small>`:''}</div>
      </div>
      <dl class="ma-snapshot-evidence" aria-label="触发指标">
        <div><dt>${escH(monitorAlertsRecordMetricLabel(source))}</dt><dd>${escH(source.value??'—')}</dd><small>${recovered?'恢复值':'告警记录值'}</small></div>
         ${source.threshold&&source.threshold!=='—'?`<div><dt>阈值</dt><dd>${escH(source.threshold)}</dd></div>`:''}
      </dl>
      <dl class="ma-snapshot-facts">${facts.map(([label,value])=>`<div><dt>${label}</dt><dd>${escH(value||'—')}</dd></div>`).join('')}</dl>
    </section>
    ${record.evidence_id?`<section class="ma-incident-preview" data-ma-incident-preview aria-live="polite"><span>正在读取故障日志摘要…</span></section>`:''}
    ${record.note?`<div class="ma-history-note-text"><b>备注</b><span>${escH(record.note)}</span></div>`:''}
    <div class="ma-snapshot-tabs" role="group" aria-label="告警详情视图">
      <button type="button" data-ma-snapshot-view="resources" aria-pressed="true" onclick="monitorAlertsSelectSnapshotView(this)">触发证据</button>
      <button type="button" data-ma-snapshot-view="analysis" data-id="${escH(record.id||'')}" aria-pressed="false" onclick="monitorAlertsSelectSnapshotView(this)">告警分析</button>
      ${record.evidence_id||record.evidence_missing?`<button type="button" data-ma-snapshot-view="incident" data-id="${escH(record.id)}" aria-pressed="false" onclick="monitorAlertsSelectSnapshotView(this)">异常日志</button>`:''}
      <button type="button" data-ma-snapshot-view="deliveries" aria-pressed="false" onclick="monitorAlertsSelectSnapshotView(this)">通知记录${failed?` <span>${failed} 条失败</span>`:''}</button>
    </div>
    <section class="ma-snapshot-section" data-ma-snapshot-panel="incident" aria-live="polite" hidden></section>
    <div data-ma-snapshot-panel="resources">
    ${errorSummary?`<section class="ma-snapshot-warning"><strong>故障信息</strong> · ${escH(errorSummary.filter(Boolean).join(' · '))}</section>`:''}
    ${faultObjects}
    <section class="ma-snapshot-section"><div class="ma-resource-heading"><h3>采样详情</h3>
      <div class="ma-snapshot-tabs ma-resource-tabs" ${!containers.length&&!containerView?'hidden':''} role="group" aria-label="资源类型">
        <button type="button" data-ma-resource-view="machines" aria-pressed="${!containerView}" onclick="monitorAlertsSelectResourceView(this)">机器 · ${nodes.length}</button>
        <button type="button" data-ma-resource-view="containers" aria-pressed="${containerView}" onclick="monitorAlertsSelectResourceView(this)">运行容器 · ${containers.length}</button>
      </div></div>
      ${!snapshot?'<p class="ma-snapshot-hint">这条记录仅保存了告警摘要。没有归档的进程或容器明细无法补回。</p>':''}
      ${result.details_restricted?'<p class="ma-snapshot-hint">部分机器的资源明细超出当前账号的访问范围。</p>':''}
      <div data-ma-resource-panel="machines" ${containerView?'hidden':''}>
      ${nodes.length>1?`<nav class="ma-machine-jump" aria-label="跳到机器">${nodes.map((node,index)=>`<button type="button" class="btn btn-s btn-xs" onclick="this.closest('.ma-snapshot-section').querySelector('[data-ma-machine=&quot;${index}&quot;]').scrollIntoView({block:'start'})">${escH(monitorAlertsMachineName(node))}</button>`).join('')}</nav>`:''}
      ${nodes.map((node,index)=>monitorAlertsSnapshotNode(node,record,snapshot?.sections,index)).join('')||'<p class="ma-snapshot-hint">没有可查看的机器快照。</p>'}
      </div><div data-ma-resource-panel="containers" ${containerView?'':'hidden'}>
      ${monitorAlertsResourceTable('运行中的 Docker 容器',['名称','机器','镜像','运行状态 / 时长','CPU','内存使用','容器内存%','系统占比%','进程数','网络 I/O','磁盘 I/O'],containers,true,sort||'cpu')||'<p class="ma-snapshot-hint">没有已归档的运行中容器。</p>'}
      </div>
    </section>
    ${nodes.some(node=>node.diagnostics)?`<details class="ma-snapshot-section"><summary>Docker 故障诊断</summary>
      ${nodes.filter(node=>node.diagnostics).map(node=>`<h4>${escH(node.role||node.node||'节点')}</h4>
      <pre>${escH([node.diagnostics.message,...(node.diagnostics.lines||[])].filter(Boolean).join('\n'))}</pre>`).join('')}
    </details>`:''}
    ${cluster?.diagnostics?.length?`<details class="ma-snapshot-section"><summary>Swarm 故障诊断</summary>
      ${cluster.diagnostics.map(row=>`<h4>${escH([row.node,row.task_id].filter(Boolean).join(' · '))}</h4>
      <pre>${escH([row.message,...(row.lines||[])].filter(Boolean).join('\n'))}</pre>`).join('')}
    </details>`:''}
    ${cluster&&(cluster.nodes?.length||(!evidence?.tasks?.length&&(cluster.image||cluster.tasks?.length)))?`<section class="ma-snapshot-section"><h3>Swarm 快照</h3>
      <p class="ma-snapshot-hint">${escH([cluster.replicas_text,cluster.image,snapshot._swarm_snapshot_at?monitorAlertsSnapshotTime(snapshot._swarm_snapshot_at):''].filter(Boolean).join(' · '))}</p>
      ${evidence?.tasks?.length?'':monitorAlertsSnapshotLines('服务任务',(cluster.tasks||[]).map(item=>[
        item.Name||item.name,[item.Node||item.node,item.Error||item.error].filter(Boolean).join(' · '),item.CurrentState||item.current]),true)}
      ${monitorAlertsSnapshotLines('集群节点',(cluster.nodes||[]).map(item=>[
        item.Hostname||item.hostname||item.Name||item.name,[item.ManagerStatus||item.role,item.Availability||item.availability].filter(Boolean).join(' · '),item.Status||item.status]))}
    </section>`:''}
    </div>
    <section class="ma-snapshot-section" data-ma-snapshot-panel="analysis" aria-live="polite" hidden></section>
    <section class="ma-snapshot-section" data-ma-snapshot-panel="deliveries" aria-label="通知记录" hidden><div class="ma-history-deliveries">${deliveries||'<span class="ma-history-muted">没有渠道发送结果</span>'}</div></section>
  </div>`;
}
function monitorAlertsSelectResourceView(button){
  const root=button.closest('.ma-snapshot-section'),view=button.dataset.maResourceView;
  if(!root||!['machines','containers'].includes(view))return;
  root.querySelectorAll('[data-ma-resource-view]').forEach(control=>control.setAttribute('aria-pressed',String(control===button)));
  root.querySelectorAll('[data-ma-resource-panel]').forEach(panel=>{panel.hidden=panel.dataset.maResourcePanel!==view});
}
function monitorAlertsAnalysisContent(analysis){
  const pipelines=analysis.pipelines||[];
  if(!analysis.has_nodes)return '<p class="ma-snapshot-meta">没有可供当前账号分析的机器快照。</p>';
  if(!pipelines.length)return '<p class="ma-snapshot-meta">这条记录未启用可匹配的分析流水线。</p>';
  const metrics=analysis.metrics||[];
  const names={cpu:'CPU',memory:'内存',disk:'根分区',swap:'Swap',load1:'系统负载（1 分钟）'};
  const note={empty:'这段时间没有可用的历史采样或采集状态记录。',
    unavailable:'历史数据源不可用，当前展示告警快照中的证据。',
    error:'历史数据读取失败，快照证据仍可查看。'}[analysis.history_status];
  const factList=facts=>facts.map(fact=>`<div class="ma-analysis-fact"><b>${escH(fact.label)}</b><div>
    <span>${escH(fact.value)}</span><small>${escH(fact.source)}${fact.at?' · '+escH(monitorAlertsSnapshotTime(fact.at)):''}</small>
  </div></div>`).join('');
  const trendCell=(row,key)=>{
    const value=row[key],peak=row[key+'_peak'];
    const format=key==='load1'?value=>Math.round(Number(value)*100)/100:monitorAlertsPercent;
    if(peak!=null)return `<span title="归档峰值">${escH(format(peak))}</span>`;
    return value==null?'—':`${escH(format(value))} <small>均值</small>`;
  };
  const trend=node=>node.points.length?`<details class="ma-snapshot-table"><summary><b>归档趋势</b><span>${node.points.length} 个分钟区间</span></summary>
      <div class="ma-snapshot-table-scroll"><table><thead><tr><th scope="col">区间起点</th>${metrics.map(key=>`<th scope="col">${escH(names[key])}</th>`).join('')}</tr></thead>
        <tbody>${node.points.map((point,index)=>{
          const previous=node.points[index-1];
          const gap=previous?Math.round((point.at-previous.at)/60)-1:0;
          return (gap>0?`<tr><td colspan="${metrics.length+1}">中间 ${gap} 分钟无归档数据</td></tr>`:'')+
            `<tr><td>${escH(monitorAlertsSnapshotTime(point.at))}</td>${metrics.map(key=>`<td>${trendCell(point,key)}</td>`).join('')}</tr>`;
        }).join('')}</tbody></table></div></details>`:'';
  return `${analysis.history_status==='snapshot'?'':`<p class="ma-snapshot-meta">查询窗口为告警前 ${Number(analysis.minutes)||30} 分钟。</p>`}
    ${note?`<p class="ma-snapshot-hint">${escH(note)}</p>`:''}
    ${(analysis.machines||[]).map((node,index)=>{
      const identity=[node.node&&node.role!==node.node?node.role:'',node.ip,node.hostname].filter(Boolean).join(' · ');
      const sections=pipelines.map(pipeline=>{
        const evidence=pipeline.nodes[index];
        if(!evidence||!evidence.facts.length&&!evidence.gaps.length)return '';
        return `<section class="ma-analysis-node"><h4>${escH(pipeline.title)}</h4>
          ${factList(evidence.facts)||'<p class="ma-snapshot-meta">这台机器缺少此项归档证据。</p>'}
          ${evidence.gaps.length?`<p class="ma-snapshot-meta">待核实 · ${escH(evidence.gaps.join('、'))}</p>`:''}</section>`;
      }).join('');
      return `<article class="ma-snapshot-node ma-analysis-machine"><header><div><h3>${escH(monitorAlertsMachineName(node))}</h3>
        ${identity?`<small>${escH(identity)}</small>`:''}</div></header>${monitorAlertsMachineTrigger(node)}
        ${sections||'<p class="ma-snapshot-meta">这台机器缺少触发项的归档证据。</p>'}${trend(node)}</article>`;
    }).join('')}
    ${pipelines.filter(pipeline=>pipeline.cluster?.length).map(pipeline=>`<article class="ma-snapshot-node ma-analysis-machine"><header><h3>Swarm 服务与任务</h3></header>
      <div class="ma-analysis-node">${factList(pipeline.cluster)}</div></article>`).join('')}`;
}
function monitorAlertsErrorLine(line){
  return /(?:[\w$]+(?:Exception|Error)\b|\b(?:Exception|Error)\b(?!\s*[=:])|\b(?:fatal|panic|timeout|timed out|failed|no space left on device|permission denied|connection refused|out of memory|oomkilled=true)\b|\b(?:exit(?:code| status)?|code)\s*[=: ]\s*(?!0(?:\D|$))[-+]?\d+\b|退出码\s*[=: ]?\s*(?!0(?:\D|$))[-+]?\d+\b|错误|异常)/i.test(String(line));
}
async function monitorAlertsDiskRefresh(root,id,modal,request,user,attempt=0){
  const current=()=>root?.isConnected&&modal.snapshotRequest===request&&modal.classList.contains('open')&&getActiveUserId()===user;
  if(!current()||attempt>=5)return;
  setTimeout(async()=>{
    if(!current())return;
    try{
      const result=await opsmonApi('get_ops_alert_record',id);
      if(!current())return;
      if(!result?.ok)throw Error(result?.error||'快照读取失败');
      const nodes=result.snapshot?.nodes||[];
      const byKey=new Map(nodes.map(node=>[JSON.stringify([node.region,node.role,node.id]),node]));
      root.querySelectorAll('[data-ma-machine]').forEach(old=>{
        const node=byKey.get(old.dataset.maNodeKey),index=Number(old.dataset.maMachine);
        if(!node){old.remove();return}
        if(!node.disk_top_pending&&old.dataset.diskPending==='true'){
          const template=document.createElement('template');
          template.innerHTML=monitorAlertsSnapshotNode(node,result.item,result.snapshot?.sections,index);
          if(template.content.firstElementChild)old.replaceWith(template.content.firstElementChild);
        }
      });
      if(nodes.some(node=>node.disk_top_pending))void monitorAlertsDiskRefresh(root,id,modal,request,user,attempt+1);
    }catch(error){
      if(current())void monitorAlertsDiskRefresh(root,id,modal,request,user,attempt+1);
    }
  },[4000,7000,10000,15000,20000][attempt]);
}
async function monitorAlertsIncidentPreview(root,id,attempt=0){
  const preview=root.querySelector('[data-ma-incident-preview]');
  const user=getActiveUserId();
  const current=()=>preview?.isConnected&&getActiveUserId()===user&&
    !!document.getElementById('mo-alert-snapshot')?.classList.contains('open');
  if(!current())return;
  try{
    const result=await opsmonApi('get_ops_alert_record',id,{mode:'incident_logs'});
    if(!current())return;
    if(!result?.ok)throw Error(result?.error||'读取失败');
    const doc=result.incident||{},nodes=doc.nodes||[];
    const waiting=nodes.some(n=>String(n.message||'').includes('等待采集'));
    const errors=nodes.flatMap(n=>(n.lines||[]).filter(monitorAlertsErrorLine)
      .map((line,index)=>({name:[n.region,n.role].filter(Boolean).join(' · '),line,index})))
      .sort((a,b)=>(Date.parse(String(b.line).match(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ/)?.[0])||0)-
        (Date.parse(String(a.line).match(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ/)?.[0])||0)||b.index-a.index);
    preview.innerHTML=`<div><strong>故障日志摘要</strong>
      <span>${escH(waiting?'正在采集':errors.length?`发现 ${errors.length} 条错误线索`:doc.message||'暂无错误线索')}</span></div>
      ${errors.slice(0,3).map(item=>`<p><b>${escH(item.name)}</b> ${escH(String(item.line).slice(0,400))}</p>`).join('')}
      <button type="button" class="btn btn-s btn-xs">查看日志</button>`;
    preview.querySelector('button').onclick=()=>root.querySelector('[data-ma-snapshot-view="incident"]')?.click();
    if(waiting&&attempt<4)setTimeout(()=>void monitorAlertsIncidentPreview(root,id,attempt+1),[2500,4000,6500,9000][attempt]);
  }catch(error){
    if(current())preview.innerHTML=`<strong>故障日志读取失败</strong><span>${escH(error.message)}</span>`;
  }
}
async function monitorAlertsIncident(root,id){
  const panel=root.querySelector('[data-ma-snapshot-panel="incident"]'),user=getActiveUserId();
  if(panel.dataset.pending)return;
  panel.dataset.pending='1';
  panel.textContent='正在读取归档…';
  try{
    const result=await opsmonApi('get_ops_alert_record',id,{mode:'incident_logs'});
    if(!panel.isConnected||getActiveUserId()!==user)return;
    if(!result?.ok)throw Error(result?.error||'读取失败');
    const doc=result.incident||{};
    panel.innerHTML=`<div class="ma-log-tools"><b>故障现场 · 脱敏摘要</b>
      <select class="fs" aria-label="日志来源"><option value="">全部来源</option><option>应用</option><option>内核</option><option>Docker</option></select>
      <input type="search" class="fi" placeholder="筛选日志内容" aria-label="筛选日志内容">
      <button class="btn btn-s btn-sm">刷新归档</button></div>
      <p class="ma-snapshot-meta">${escH(doc.message||'')}${doc.expires?' 到期时间 '+escH(monitorAlertsSnapshotTime(doc.expires)):''}</p>
      ${(doc.nodes||[]).map(n=>`<article class="ma-snapshot-node"><h3>${escH(n.region)} · ${escH(n.role)}</h3>
        <p class="ma-snapshot-meta">${escH(n.message)}</p><div class="ma-incident-lines"></div></article>`).join('')}
      ${doc.analysis?`<h3>分析提示</h3><p>${escH(doc.analysis)}</p>`:''}`;
    const filter=()=>{
      const src=panel.querySelector('select').value,term=panel.querySelector('input').value.toLowerCase();
      panel.querySelectorAll('.ma-incident-lines').forEach((host,i)=>{
        const lines=(doc.nodes[i].lines||[]).filter(x=>x.startsWith(src)&&x.toLowerCase().includes(term));
        host.innerHTML=lines.map(line=>{
          const type=['应用','内核','Docker'].find(name=>line.startsWith(name))||'其他';
          const error=/error|fatal|exception|failed|panic|oomkilled=true|错误|异常/i.test(line);
          return `<div class="ma-incident-line" data-source="${type}" data-error="${error}"><span class="ma-log-source">${type}</span><code>${escH(line.slice(type==='其他'?0:type.length).trim())}</code></div>`;
        }).join('')||'<p class="ma-snapshot-meta">暂无匹配的日志</p>';
      });
    };
    panel.querySelector('select').onchange=panel.querySelector('input').oninput=filter;
    panel.querySelector('button').onclick=()=>monitorAlertsIncident(root,id);
    filter();
  }catch(e){panel.textContent='归档读取失败 · '+e.message}
  finally{delete panel.dataset.pending}
}
async function monitorAlertsSelectSnapshotView(button){
  const root=button.closest('.ma-snapshot-page'),view=button.dataset.maSnapshotView;
  for(const control of root.querySelectorAll('[data-ma-snapshot-view]')){
    control.setAttribute('aria-pressed',String(control===button));
  }
  for(const panel of root.querySelectorAll('[data-ma-snapshot-panel]')){
    panel.hidden=panel.dataset.maSnapshotPanel!==view;
  }
  if(view==='incident')return monitorAlertsIncident(root,button.dataset.id);
  if(view!=='analysis')return;
  const panel=root.querySelector('[data-ma-snapshot-panel="analysis"]');
  if(panel.dataset.status)return;
  const user=getActiveUserId();
  const current=()=>panel.isConnected&&getActiveUserId()===user;
  panel.dataset.status='loading';
  panel.innerHTML='<p class="ma-snapshot-meta">正在读取归档证据…</p>';
  try{
    const result=await opsmonApi('get_ops_alert_record',button.dataset.id,{mode:'analysis'});
    if(!current())return;
    if(result?.ok!==true||!result.analysis)throw Error(result?.error||'告警分析读取失败');
    panel.innerHTML=monitorAlertsAnalysisContent(result.analysis);
    panel.dataset.status='loaded';
  }catch(error){
    if(!current())return;
    delete panel.dataset.status;
    panel.innerHTML=`<p class="ma-snapshot-hint">${escH(error.message)}。点击「告警分析」重试。</p>`;
  }
}
async function monitorAlertsOpenSnapshot(id,sort='',full=false){
  if(!full&&typeof acOpen==='function'&&document.getElementById('page-monitoralerts')?.classList.contains('active'))return acOpen(id,'diagnosis',true);
  if(!/^[A-Za-z0-9_-]{1,160}$/.test(String(id||'')))return;
  const user=getActiveUserId(),dialogId='mo-alert-snapshot';
  const footer=`<button type="button" class="btn btn-s" data-id="${escH(id)}" onclick="monitorAlertsCopySnapshot(this.dataset.id)">复制详情链接</button>
    <button type="button" class="btn btn-g" onclick="closeMo('mo-alert-snapshot')">关闭</button>`;
  const modal=opsModal(dialogId,'告警详情','<div class="ma-empty"><strong>正在读取已归档的快照</strong></div>',footer);
  const body=modal.querySelector('.ops-dialog-body');
  const request=Symbol();
  modal.snapshotRequest=request;
  try{
    const result=await opsmonApi('get_ops_alert_record',id);
    if(modal.snapshotRequest!==request)return;
    if(!body.isConnected||getActiveUserId()!==user||!modal.classList.contains('open'))return;
    if(result?.ok!==true)throw Error(result?.error||'快照读取失败');
    body.innerHTML=monitorAlertsSnapshotContent(result,sort);
    if(result.snapshot?.nodes?.some(node=>node.disk_top_pending))void monitorAlertsDiskRefresh(body.querySelector('.ma-snapshot-page'),id,modal,request,user);
    if(result.item.evidence_id)void monitorAlertsIncidentPreview(body.querySelector('.ma-snapshot-page'),id);
    modal.querySelector('.md-ft').insertAdjacentHTML('afterbegin',`
      ${canAct('monitoralerts','update')?`
      <button type="button" class="btn btn-g" data-acl-menu="monitoralerts" data-acl-action="update" data-id="${escH(id)}"
        data-note="${escH(result.item.note||'')}" onclick="monitorAlertsEditRecordNote(this.dataset.id,this.dataset.note)">编辑备注</button>`:''}
      ${canAct('monitoralerts','delete')?`
      <button type="button" class="btn btn-g c-err" data-acl-menu="monitoralerts" data-acl-action="delete" data-id="${escH(id)}"
        onclick="monitorAlertsDeleteRecord(this.dataset.id)">删除记录</button>`:''}`);
  }catch(error){
    if(modal.snapshotRequest===request&&body.isConnected&&getActiveUserId()===user)body.innerHTML=`<div class="ma-empty"><strong>${escH(error.message)}</strong></div>`;
  }
}
async function monitorAlertsCopySnapshot(id){
  const base=monitorAlertsActionUrl('history');if(!base)return;
  const url=new URL(base);
  url.searchParams.set('ops_record',id);
  try{
    await navigator.clipboard.writeText(url.href);
    toast('ok','已复制告警详情链接','');
  }catch(_){
    await cdpPrompt('复制告警详情链接',{title:'告警详情链接',defaultValue:url.href});
  }
}
function monitorAlertsRenderHistoryPagination(){
  if(typeof acPagination==='function')return acPagination();
  const host=document.getElementById('ma-history-pagination');if(!host)return;
  const pages=monitorAlertsState.historyPages||1,page=monitorAlertsState.historyPage,total=monitorAlertsState.historyTotal;
  replaceListHtml(host,`<span>共 ${total} ${monitorAlertsHistoryFilters().mode==="history_list"?"条":"个分组"} · 第 ${Math.min(page,pages)} / ${pages} 页</span><div><button type="button" class="btn btn-s btn-xs" ${page<=1?'disabled':''} onclick="monitorAlertsHistoryPage(-1)">上一页</button><button type="button" class="btn btn-s btn-xs" ${page>=pages?'disabled':''} onclick="monitorAlertsHistoryPage(1)">下一页</button></div>`);
}
function monitorAlertsHistoryInvalidate(){
  const state=monitorAlertsState;
  state.historyRequest++;state.historyLoading=false;state.historyLoadedAt=0;state.historyExpanded.clear();
  state.historyRecords=null;
}
function monitorAlertsSearchHistory(){monitorAlertsState.historyQuery=String(document.getElementById('ma-history-query')?.value||'').trim();monitorAlertsState.historyPage=1;monitorAlertsHistoryInvalidate();monitorAlertsRenderHistory()}
function monitorAlertsHistoryRefresh(){monitorAlertsHistoryInvalidate();monitorAlertsRenderHistory()}
function monitorAlertsPageSizeChange(value){monitorAlertsState.historyPageSize=Math.max(1,Math.min(100,Number(value)||20));monitorAlertsState.historyPage=1;monitorAlertsHistoryInvalidate();monitorAlertsRenderHistory()}
function monitorAlertsHistoryPage(delta){monitorAlertsState.historyPage=Math.max(1,Math.min(monitorAlertsState.historyPages,monitorAlertsState.historyPage+(Number(delta)||0)));monitorAlertsHistoryInvalidate();monitorAlertsRenderHistory()}
async function monitorAlertsEditRecordNote(id,previous=''){
  const note=await cdpPrompt('为这条告警记录添加或修改备注',{title:'编辑告警备注',defaultValue:String(previous),placeholder:'备注内容'});if(note===null)return;
  const result=await opsmonApi('update_ops_alert_record',id,{note});if(result?.ok===false){toast('err','备注保存失败',result.error||'');return}
  void monitorAlertsOpenSnapshot(id);toast('ok','备注已保存','');
}
async function monitorAlertsDeleteRecord(id){
  const user=getActiveUserId();
  if(!await cdpConfirm('删除这条告警事件记录？此操作不可撤销。',{title:'删除告警记录',danger:true})||user!==getActiveUserId())return;
  try{
    const result=await opsmonApi('delete_ops_alert_record',id);
    if(result?.ok!==true)throw Error(result?.error||'删除失败');
    if(user!==getActiveUserId())return;
    if(document.getElementById('mo-alert-snapshot')?.classList.contains('open'))closeMo('mo-alert-snapshot');
    monitorAlertsHistoryInvalidate();if(monitorAlertsState.view==='detail')acBack();else await monitorAlertsLoadHistory();
  }catch(error){if(user===getActiveUserId())toast('err','删除失败',cdpShortErr(error));}
}
function opsDiskRankHtml(path,result,{busy=false,error='',sampledAt=0}={}){
  const crumbs=[{name:'根目录',path:'/'}];
  let prefix='';
  path.split('/').filter(Boolean).forEach(part=>{
    prefix+='/'+part;crumbs.push({name:part,path:prefix});
  });
  const crumbsHtml=crumbs.map((crumb,i)=>`<button type="button" class="mon-disk-crumb ${i===crumbs.length-1?'current':''}" data-disk-open="${escH(crumb.path)}">${escH(crumb.name)}</button>`).join('<span aria-hidden="true">/</span>');
  const ranked=[...(result?.items||[])].filter(item=>item.is_dir!==false).sort((a,b)=>b.used_kb-a.used_kb);
  const largest=ranked[0]?.used_kb||1;
  const rows=ranked.map(item=>`<li><button type="button" class="ops-disk-folder" data-disk-open="${escH(item.path)}"><span title="${escH(item.path)}">${escH(item.path)}</span><strong>${escH(monFmtKiB(item.used_kb))}</strong><i aria-hidden="true" style="--share:${Math.max(0,Math.min(100,item.used_kb/largest*100))}%"></i></button></li>`).join('');
  const skipped=result?.skipped_paths||[];
  const incomplete=[result?.skipped_count?`${result.skipped_count} 个目录未完成`:'',result?.limited?'已达单次扫描范围上限':''].filter(Boolean).join('，');
  const status=busy?'正在扫描目录…':error||result?.error||'';
  return `<div class="ops-disk-tools"><nav class="mon-disk-crumbs" aria-label="当前扫描目录">${crumbsHtml}</nav><button type="button" class="btn btn-s btn-xs" data-disk-scan ${busy?'disabled':''}>${result?'重新扫描':'扫描目录'}</button></div>
    ${status?`<p class="ops-disk-status" role="status">${escH(status)}</p>`:sampledAt?`<p class="ops-disk-status">扫描时间 ${escH(fmtCn(sampledAt))}</p>`:''}
    ${rows?`<ol class="ops-disk-ranking" aria-label="按磁盘占用降序排列">${rows}</ol>`:!busy&&!status?`<p class="ops-disk-status">${result?'当前目录没有已完成扫描的子目录':'扫描后按占用大小显示子目录。'}</p>`:''}
    ${incomplete?`<div class="ops-disk-partial"><p>${escH(incomplete)}。可进入子目录缩小范围。</p>${skipped.map(item=>`<button type="button" class="mon-disk-crumb" data-disk-open="${escH(item)}">${escH(item)}</button>`).join('')}</div>`:''}`;
}
function opsDiskBind(root,open,scan){
  root.querySelectorAll('[data-disk-open]').forEach(button=>{button.onclick=()=>open(button.dataset.diskOpen)});
  const refresh=root.querySelector('[data-disk-scan]');if(refresh)refresh.onclick=scan;
}
function nodeBoardPaintPoolDetail(){
  const modal=document.getElementById('nb-pool-detail');
  if(!modal?.classList.contains('open')||modal.dataset.user!==opsUser())return;
  const sample=nodeBoard.samples.get(modal.dataset.node)||{},stats=sample.stats;
  const status=modal.querySelector('#nb-live-state');
  const busy=modal.dataset.loading==='true'||!!sample.sshPending;
  const message=sample.sshPending?'正在通过 SSH 采集…':sample.error?'SSH 采集异常':busy?'正在读取实时指标…':!stats?'等待采集':'';
  status.innerHTML=[nodeBoardSourceBadge(sample),stats?`<span>${escH((busy||sample.error?'最近成功 ':'采样时间 ')+fmtCn(sample.ts))}</span>`:'',
    message?`<span>${escH(message)}</span>`:''].join(' ');
  status.classList.toggle('nb-live-loading',busy);
  status.dataset.tone=sample.error?'err':stats?'ok':'mute';
  const note=modal.querySelector('#nb-live-note');
  note.textContent=[sample.fallbackReason,sample.error].filter(Boolean).join(' · ');
  const bytes=value=>value==null?'—':monFmtBytes(value)+'/s';
  const rows=stats?[
    nodeBoardMetric('CPU',stats.cpu==null?null:Number(stats.cpu),'负载 '+(stats.load||'—')),
    nodeBoardMetric('内存',nodeBoardPct(stats.mem_used,stats.mem_total),`${monFmtKiB(stats.mem_used)} / ${monFmtKiB(stats.mem_total)}`),
    nodeBoardMetric('根分区',nodeBoardPct(stats.disk_used,stats.disk_total),`${monFmtKiB(stats.disk_used)} / ${monFmtKiB(stats.disk_total)}`),
    nodeBoardMetric('Swap',nodeBoardPct(stats.swap_used,stats.swap_total),`${monFmtKiB(stats.swap_used)} / ${monFmtKiB(stats.swap_total)}`)
  ].join(''):'';
  replaceListHtml(modal.querySelector('#nb-live-metrics'),rows+(stats?`<div class="nb-live-network">网络接收 ${escH(bytes(stats.net_rx_rate))} · 发送 ${escH(bytes(stats.net_tx_rate))}</div>`:''));
}
async function nodeBoardDetail(key){
  const node=nodeBoardCatalog().find(n=>n.key===key);if(!node)return;
  const existing=document.getElementById('nb-pool-detail');
  if(existing?.classList.contains('open')&&existing.dataset.node===key&&existing.dataset.user===opsUser())return;
  clearTimeout(nodeBoard.detailTimer);
  const user=opsUser(),modal=opsModal('nb-pool-detail',`${node.label} · 实时详情`,
    `<p id="nb-live-state" class="ops-muted nb-live-state" role="status"></p><p id="nb-live-note" class="ops-muted nb-live-note"></p>
    <div id="nb-live-metrics" class="nb-metrics nb-live-metrics"></div>`,
    node.kind==='machine'?`<button type="button" class="btn btn-s" ${opsOn('nodeBoardHistory',key)}>查看历史</button>`:'');
  modal.dataset.node=key;modal.dataset.user=user;
  const metrics=modal.querySelector('#nb-live-metrics');
  const current=()=>metrics.isConnected&&modal.classList.contains('open')&&user===opsUser();
  async function load(interactive=false){
    if(!current())return;
    const started=performance.now();
    modal.dataset.loading=String(interactive||!nodeBoard.samples.get(key)?.stats);metrics.setAttribute('aria-busy','true');
    nodeBoardPaintPoolDetail();
    try{
      const reading=node.kind==='machine'&&opsUsesMachinePool(node.source)?(await nodeBoardPoolReadings([node])).get(key):null;
      if(!current())return;
      if(reading?.stats)nodeBoardStoreReading(node,reading);
      else await nodeBoardReadSsh(node,current,{force:interactive,interactive,fallbackReason:reading?.fallbackReason});
    }finally{
      if(current()){
        modal.dataset.loading='false';metrics.removeAttribute('aria-busy');
        nodeBoardPaintPoolDetail();
        nodeBoard.detailTimer=setTimeout(load,Math.max(0,Math.min(nodeBoard.interval||5000,5000)-(performance.now()-started)));
      }
    }
  }
  await load(true);
}

async function opsSwarmRefreshAfterChange(){
  if(swOpsState.snapshotBusy||swOpsState.busy){swOpsState.refreshQueued=opsSwarmScope();return}
  await swOpsRefreshSnapOnly(true);
}
function opsSwarmDrainRefresh(){
  if(!swOpsState.refreshQueued||swOpsState.busy||swOpsState.snapshotBusy)return;
  const scope=swOpsState.refreshQueued;swOpsState.refreshQueued='';
  if(scope===opsSwarmScope()&&swOpsIsPage())swOpsRefreshSnapOnly(true);
}
function opsSwarmSignature(snap){return JSON.stringify([snap.active,snap.state,snap.nodes,snap.services,snap.tasks,snap.networks,snap.warnings])}
function opsSwarmPoolMachine(){return opsUsesMachinePool(true)?getMchById(swOpsState.managerId):null}
async function opsSwarmReadSnapshot(tab,machine,live=false){
  if(machine&&!live){
    const rows=await opsReadMachinePool([{region:machine.region,role:machine.role}],true).catch(()=>null);
    const row=rows?.get(JSON.stringify([machine.region,machine.role]));
    const swarm=row?.swarm,snap=swarm?.snapshot;
    const verified=swOpsState.snap?.local?.node_id;
    if(snap?.ok&&snap.active&&snap.local?.control!==false&&
      Number(swarm.collected_at)*1000>=(swOpsState.verifiedAt||0)&&(!verified||verified===snap.local?.node_id)){
      return {...snap,collected_at:swarm.collected_at,source:'redis'};
    }
  }
  const read=current=>cdpApiCall('ssh_swarm_snapshot',current.connId||current.id,swOpsLiveCfg(current.id));
  if(tab?.connected){
    const result=await read(tab).catch(error=>({ok:false,error:cdpShortErr(error)}));
    if(!opsConnectionLost(result))return result;
  }
  const target=machine||tab?.machine;
  if(!target)return {ok:false,error:'请选择 Manager'};
  return opsWithNodeConnection({kind:'machine',id:target.id},false,read,{lane:'swarm',fresh:!!tab?.connected});
}
function opsSwarmScope(){return [opsUser(),swOpsState.region,swOpsState.managerId,swOpsState.connectSeq].join('|')}
function opsSwarmRestoreInterval(){
  const user=opsUser();if(swOpsState.intervalUser===user)return;swOpsState.intervalUser=user;
  try{const raw=localStorage.getItem('cdp_swarm_interval:'+encodeURIComponent(user)),value=Number(raw);if(raw!==null&&[0,1000,2000,5000,10000,30000].includes(value)){swOpsState.pollMs=value;document.getElementById('sw-auto-intv').value=String(value)}}catch(_){}
}
function opsSaveSwarmInterval(){try{localStorage.setItem('cdp_swarm_interval:'+encodeURIComponent(opsUser()),String(swOpsState.pollMs))}catch(_){}}
function opsSwarmPaintError(){
  const banner=document.getElementById('sw-health-banner');if(!banner)return;
  banner.querySelector('.ops-collection-warning')?.remove();
  const errors=Object.values(swOpsState.nodeStats||{}).filter(v=>v.error).length;
  const messages=[swOpsState.lastErr,swOpsState.snap?.warnings?.join('；'),errors?`${errors} 个节点采集异常，保留上次指标；请检查连接或会话`:null].filter(Boolean);
  if(messages.length){
    banner.style.display='flex';banner.classList.add('warn');
    const notice=document.createElement('span');notice.className='ops-collection-warning';notice.textContent=messages.join(' · ');banner.appendChild(notice);
  }
}
function swNetServices(network){return (swOpsState.snap?.services||[]).filter(s=>(s.networks||[]).some(id=>network.id===id||network.id.startsWith(id)||id.startsWith(network.id)))}
function swSvcIssues(service){
  const tasks=(swOpsState.snap?.tasks||[]).filter(t=>t.service===service.name&&String(t.desired).toLowerCase()!=='shutdown');
  const issues=tasks.filter(t=>t.error||/failed|rejected/i.test(t.current||'')).map(t=>`${t.node||'未分配节点'}：${t.error||t.current}`);
  const rep=String(service.replicas||'').match(/(\d+)\/(\d+)/);
  if(rep&&+rep[1]<+rep[2])issues.unshift(`运行副本不足：${rep[1]} / ${rep[2]}`);
  if(/paused|rollback_paused/i.test(service.update_state||''))issues.unshift(service.update_message||'滚动更新已暂停');
  return issues;
}
function swOpsRenderNetwork(){
  const bd=document.getElementById('sw-net-bd');if(!bd)return;
  document.querySelectorAll('#sw-net-tabs .sw-innertab').forEach(b=>b.classList.toggle('on',b.dataset.tab===swOpsState.netTab));
  const tab=swOpsState.netTab||'flow',services=swOpsState.snap?.services||[],networks=swOpsState.snap?.networks||[];
  const q=String(swOpsState.netQ||'').toLowerCase();
  const tool=document.getElementById('sw-net-toolrow');if(tool)tool.style.display=tab==='probe'?'none':'flex';
  document.getElementById('sw-net-cnt').textContent=`${services.length} 服务 · ${networks.filter(n=>n.driver==='overlay').length} Overlay · ${services.filter(s=>(s.published_ports||[]).length||s.ports).length} 端口发布`;
  document.getElementById('sw-net-foot').textContent=tab==='probe'?'从所选节点发起 DNS 解析与 TCP 握手；结果不代表应用健康':'来源：Manager 实时快照 · 任务 / 端口 / 网络真实关联';
  if(!swOpsState.snap?.active){bd.innerHTML=`<div class="sw-empty">${escH(swOpsIdleReason()||'请先连接 Manager 并刷新')}</div>`;return}
  if(tab==='probe'){swNetRenderProbe(bd);return}
  const warning=swOpsState.snap?.warnings?.length?`<div class="ops-notice">采集不完整：${escH(swOpsState.snap.warnings.join('；'))}</div>`:'';
  if(tab==='networks'){
    const rows=networks.filter(n=>[n.name,n.id,n.driver,n.scope,...(n.subnets||[])].join(' ').toLowerCase().includes(q));
    bd.innerHTML=warning+`<table class="sw-data ops-net-table"><thead><tr><th>网络 / ID</th><th>类型 / 网段</th><th>选项</th><th>关联服务</th><th>本机端点 / Peers</th><th>操作</th></tr></thead><tbody>${rows.map(n=>{
      const linked=swNetServices(n);const removable=n.scope==='swarm'&&!n.ingress&&!linked.length&&!n.local_endpoints&&!['ingress','bridge','host','none','docker_gwbridge'].includes(n.name);
      return `<tr><td><b>${escH(n.name)}</b><small>${escH(n.id.slice(0,12))}</small></td><td>${escH(n.driver)} · ${escH(n.scope)}<small>${escH((n.subnets||[]).join(', ')||'无网段信息')}</small></td><td>${[n.ingress?'Ingress':'',n.attachable?'可挂接':'',n.encrypted?'已加密':'',n.internal?'内部':''].filter(Boolean).map(t=>`<span class="sw-tag mute">${t}</span>`).join('')||'默认'}</td><td>${linked.length?linked.map(s=>`<button class="res" ${opsOn('swNetServiceDetail',s.name)}>${escH(s.name)}</button>`).join(''):'无服务引用'}</td><td>${n.local_endpoints??'—'} / ${n.peers?.length??'—'}<small>仅当前节点可见</small></td><td><button class="sw-act-btn" ${opsOn('swNetDetail',n.id)}>详情</button> <button class="sw-act-btn" ${opsOn('swNetRemove',n.id)} ${removable?'':'disabled title="系统网络或仍被使用"'}>删除</button></td></tr>`;
    }).join('')||'<tr><td colspan="6">无匹配网络；可新建自用 Overlay 网络。</td></tr>'}</tbody></table>`;return;
  }
  const matched=services.filter(s=>[s.name,s.image,s.ports,...(s.networks||[])].join(' ').toLowerCase().includes(q));
  if(tab==='ports'){
    const rows=matched.flatMap(s=>(s.published_ports?.length?s.published_ports:(s.ports?[{legacy:s.ports}]:[])).map(port=>({s,port})));
    bd.innerHTML=warning+`<div class="ops-notice">Ingress 端口通过节点路由网格转发；host 模式仅在实际运行任务的节点监听。UDP 端口需结合协议检查。</div><table class="sw-data ops-net-table"><thead><tr><th>服务</th><th>发布 → 容器</th><th>协议 / 模式</th><th>服务发现 / VIP</th><th>任务位置</th><th>操作</th></tr></thead><tbody>${rows.map(({s,port})=>`<tr><td><b>${escH(s.name)}</b><small>${escH(s.replicas||'—')} 副本</small></td><td class="mono">${escH(port.legacy||port.PublishedPort+' → '+port.TargetPort)}</td><td>${escH(port.Protocol||'—')} / ${escH(port.PublishMode||'ingress')}</td><td>${escH(s.endpoint_mode||'vip')}<small>${escH((s.vips||[]).map(v=>v.Addr).join(', ')||'无 VIP')}</small></td><td>${escH([...new Set((swOpsState.snap.tasks||[]).filter(t=>t.service===s.name&&/^running/i.test(t.current)).map(t=>t.node))].join(', ')||'无 Running 任务')}</td><td><button class="sw-act-btn" ${opsOn('swNetServiceDetail',s.name)}>诊断</button> <button class="sw-act-btn" ${opsOn('swOpsOpenSvcLogs',s.name)}>日志</button></td></tr>`).join('')||'<tr><td colspan="6">没有发布端口的服务</td></tr>'}</tbody></table>`;return;
  }
  bd.innerHTML=warning+`<div class="ops-service-grid">${matched.map(s=>{
    const issues=swSvcIssues(s),linked=networks.filter(n=>(s.networks||[]).includes(n.id));
    return `<article class="ops-service"><header><span>${workspaceIcon('box')}<b>${escH(s.name)}</b></span><span class="sw-tag ${issues.length?'warn':'ok'}">${escH(s.replicas||'—')} 副本</span></header><p class="ops-image" title="${escH(s.image)}">${escH(String(s.image||'').split('@')[0])}</p><div class="ops-relation"><span>端口<br><b>${escH(s.ports||'集群内部访问')}</b></span><i>→</i><span>${escH(s.endpoint_mode||'vip')}<br><b>${escH((s.vips||[]).map(v=>v.Addr).join(', ')||'无 VIP')}</b></span></div><div class="ops-net-chips">${linked.map(n=>`<button ${opsOn('swNetDetail',n.id)}>${workspaceIcon('network')}${escH(n.name)}</button>`).join('')||'<span>未关联自定义网络</span>'}</div><p class="${issues.length?'ops-issue':'ops-muted'}">${escH(issues[0]||'当前副本与任务未发现异常')}</p><footer><button class="btn btn-s btn-xs" ${opsOn('swNetServiceDetail',s.name)}>排障详情</button><button class="btn btn-g btn-xs" ${opsOn('swOpsOpenSvcLogs',s.name)}>日志</button><button class="btn btn-g btn-xs" ${opsOn('swNetWorkload',s.name)}>工作负载</button></footer></article>`;
  }).join('')||'<div class="sw-empty">无匹配服务</div>'}</div>`;
}
function swNetWorkload(name){swOpsSetView('workload');swOpsSelectService(name)}
function swNetServiceDetail(name){
  const s=(swOpsState.snap?.services||[]).find(v=>v.name===name);if(!s)return;
  const issues=swSvcIssues(s),tasks=(swOpsState.snap.tasks||[]).filter(t=>t.service===name);
  const networks=swOpsState.snap.networks||[];
  const body=`<div class="ops-notice">${issues.length?issues.map(escH).join('<br>'):'当前副本与任务未发现异常。连通性和应用健康仍需分别检查。'}</div><dl class="ops-kv"><dt>镜像</dt><dd>${escH(s.image)}</dd><dt>更新状态</dt><dd>${escH([s.update_state,s.update_order,s.update_message].filter(Boolean).join(' · ')||'无滚动更新')}</dd><dt>调度约束</dt><dd>${escH((s.constraints||[]).join('；')||'无')}</dd><dt>服务发现</dt><dd>${escH(s.endpoint_mode||'vip')} · ${escH((s.vips||[]).map(v=>v.Addr).join(', ')||'无 VIP')}</dd><dt>网络</dt><dd>${escH((s.networks||[]).map(id=>networks.find(n=>n.id===id)?.name||id).join(', ')||'无')}</dd><dt>发布端口</dt><dd>${escH(s.ports||'无')}</dd></dl><h4>任务状态与错误（含历史）</h4><div class="ops-inner-table"><table class="sw-data"><thead><tr><th>任务</th><th>节点</th><th>期望 / 当前</th><th>错误</th></tr></thead><tbody>${tasks.map(t=>`<tr><td>${escH(t.name)}</td><td>${escH(t.node||'待调度')}</td><td>${escH(t.desired)} / ${escH(t.current)}</td><td>${escH(t.error||'—')}</td></tr>`).join('')}</tbody></table></div><p class="ops-muted">副本不足：先查任务错误及调度约束；网络不通：核对网络关联、服务发现模式和端口发布模式，再从目标节点执行连通性检查。</p>`;
  opsModal('mo-sw-service-detail','服务排障 · '+name,body,`<button class="btn btn-g" ${opsOn('swOpsOpenSvcLogs',name)}>查看服务日志</button><button class="btn btn-p" ${opsOn('swNetDetailWorkload',name)}>前往工作负载</button>`);
}
function swNetDetailWorkload(name){closeMo('mo-sw-service-detail');swNetWorkload(name)}
function swNetDetail(id){
  const n=swOpsState.snap?.networks?.find(v=>v.id===id);if(!n)return;
  const svcs=swNetServices(n);
  opsModal('mo-sw-network-detail','网络详情 · '+n.name,`<dl class="ops-kv"><dt>ID</dt><dd>${escH(n.id)}</dd><dt>驱动 / 作用域</dt><dd>${escH(n.driver)} / ${escH(n.scope)}</dd><dt>网段</dt><dd>${escH((n.subnets||[]).join(', ')||'无')}</dd><dt>选项</dt><dd>Ingress ${n.ingress?'是':'否'} · 可挂接 ${n.attachable?'是':'否'} · 加密 ${n.encrypted?'是':'否'} · 内部 ${n.internal?'是':'否'}</dd><dt>关联服务</dt><dd>${escH(svcs.map(s=>s.name).join(', ')||'无')}</dd><dt>本机可见端点</dt><dd>${n.local_endpoints??'—'}（并非全群容器总数）</dd><dt>MTU</dt><dd>${escH(n.mtu||'Docker 默认')}</dd></dl><h4>当前节点可见的 Overlay Peers</h4><div class="ops-peer-list">${n.peers?.map(p=>`<span>${escH(p.name)}<b>${escH(p.ip)}</b></span>`).join('')||'<p class="ops-muted">当前节点未返回 Peer 信息</p>'}</div><p class="ops-muted">Overlay 跨机通信还需要节点间 TCP/UDP 7946、UDP 4789；本页的 TCP 检查不能验证 UDP 数据通道。</p>`);
}
function swNetCreateOpen(){
  if(!swOpsState.snap?.active){toast('warn','请先连接 Manager','');return}
  opsModal('mo-sw-network-create','新建 Overlay 网络',`<div class="fg"><label class="fl">网络名称</label><input class="fi" id="sw-net-create-name" placeholder="例如 app_backend" maxlength="63"></div><div class="fg"><label class="fl">IPv4 网段（可选）</label><input class="fi" id="sw-net-create-subnet" placeholder="留空由 Docker 分配，例如 10.40.0.0/24"></div><label class="ops-check"><input type="checkbox" id="sw-net-create-attach">允许独立容器挂接（attachable）</label><label class="ops-check"><input type="checkbox" id="sw-net-create-encrypt">加密 Overlay 数据（Linux，可能增加开销）</label><p class="ops-muted">创建网络不会自动更改现有服务的网络关联。</p><div id="sw-net-create-error" class="ops-issue" role="alert"></div>`,`<button class="btn btn-g" onclick="closeMo('mo-sw-network-create')">取消</button><button class="btn btn-p" id="sw-net-create-submit" onclick="swNetCreate()">确认创建</button>`);
}
async function swNetCreate(){
  const payload={name:document.getElementById('sw-net-create-name').value.trim(),subnet:document.getElementById('sw-net-create-subnet').value.trim(),attachable:document.getElementById('sw-net-create-attach').checked,encrypted:document.getElementById('sw-net-create-encrypt').checked};
  const error=document.getElementById('sw-net-create-error');
  if(!/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$/.test(payload.name)){error.textContent='请填写有效网络名称（字母、数字、点、横线或下划线）';return}
  const tab=opsLookupTab(swOpsState.tabId);if(!tab?.connected){error.textContent='Manager 连接已断开';return}
  const button=document.getElementById('sw-net-create-submit');button.disabled=true;
  try{
    const result=await cdpApiCall('ssh_swarm_network',tab.connId||tab.id,'create',payload,swOpsDeployCfg(tab.id));
    if(!result?.ok){error.textContent=result?.error||'创建失败';return}
    closeMo('mo-sw-network-create');toast('ok','网络已创建',payload.name);await opsSwarmRefreshAfterChange();
  }catch(e){error.textContent=String(e.message||e)}finally{button.disabled=false}
}
async function swNetRemove(id){
  const n=swOpsState.snap?.networks?.find(v=>v.id===id),scope=opsSwarmScope();if(!n)return;
  if(swNetServices(n).length||n.ingress||n.scope!=='swarm'||n.local_endpoints){toast('warn','网络不可删除','系统网络或仍被使用');return}
  const confirmed=await swOpsAskCmd('删除网络',`确认删除未使用的 Overlay 网络「${n.name}」？`,`docker network rm ${id}`,{danger:true,okText:'确认删除'});
  if(!confirmed||scope!==opsSwarmScope())return;
  const tab=opsLookupTab(swOpsState.tabId);if(!tab?.connected)return;
  const result=await cdpApiCall('ssh_swarm_network',tab.connId||tab.id,'remove',{id},swOpsDeployCfg(tab.id));
  toast(result?.ok?'ok':'err',result?.ok?'网络已删除':'删除失败',result?.error||n.name);await opsSwarmRefreshAfterChange();
}
const swProbe={scope:'',source:'',host:'',ports:'2377,7946',result:null,busy:false};
function swNetRenderProbe(root){
  const scope=opsSwarmScope();
  if(swProbe.scope!==scope){swProbe.scope=scope;swProbe.result=null;swProbe.source='';swProbe.host=''}
  if(root.querySelector('#sw-probe-source'))return; // preserve focus, edits and results on 1s refresh
  const machines=getAllMachines().filter(m=>m.region===swOpsState.region);
  root.innerHTML=`<div class="ops-probe"><div class="ops-probe-intro"><span>${workspaceIcon('network')}</span><div><h3>从节点验证连接</h3><p>先解析目标 DNS，再验证 TCP 握手与响应耗时。检查从真实节点发出的网络路径。</p></div></div><div class="ops-probe-form"><label>来源节点<select class="fs" id="sw-probe-source" onchange="swProbe.source=this.value">${machines.map(m=>`<option value="${escH(m.id)}">${escH(m.role)} · ${escH(m.ip)}</option>`).join('')}</select></label><label>目标 IP / 主机名<input class="fi" id="sw-probe-host" placeholder="10.0.0.11 或 service.example.com" value="${escH(swProbe.host)}" oninput="swProbe.host=this.value"></label><label>TCP 端口（最多 8 个）<input class="fi" id="sw-probe-ports" value="${escH(swProbe.ports)}" placeholder="2377,7946" oninput="swProbe.ports=this.value"></label><button class="btn btn-p" id="sw-probe-run" onclick="swNetProbe()">开始检查</button></div><p class="ops-muted">管理面 TCP 2377 · 节点发现 TCP/UDP 7946 · Overlay 数据 UDP 4789。此检查只验证 TCP；服务名需在容器所属网络中解析，宿主机 DNS 结果不能替代容器内测试。</p><div id="sw-probe-result" aria-live="polite"></div></div>`;
  const select=document.getElementById('sw-probe-source');if(machines.some(m=>m.id===swProbe.source))select.value=swProbe.source;else select.value=swOpsState.managerId||machines[0]?.id||'';
  swNetProbePaint();
}
async function swNetProbe(){
  if(swProbe.busy)return;
  const source=document.getElementById('sw-probe-source').value,host=document.getElementById('sw-probe-host').value.trim();
  const ports=document.getElementById('sw-probe-ports').value.split(/[,，\s]+/).filter(Boolean).map(Number);
  if(!host||!/^[a-zA-Z0-9_.:-]{1,253}$/.test(host)||!ports.length||ports.length>8||ports.some(p=>!Number.isInteger(p)||p<1||p>65535)){toast('warn','检查参数','填写有效主机名和 1–8 个 TCP 端口');return}
  swProbe.busy=true;swProbe.result=null;swNetProbePaint();const scope=opsSwarmScope();
  try{
    const tid=await opsEnsureNode({kind:'machine',id:source},true,{lane:'swarm'});const tab=opsLookupTab(tid);if(!tab?.connected)throw Error('来源节点未连接');
    const result=await cdpApiCall('ssh_network_probe',tab.connId||tid,host,ports);
    if(scope!==opsSwarmScope())return;
    swProbe.result={...result,source:getMchById(source)?.role||source,at:fmtAppClock()};
  }catch(e){if(scope===opsSwarmScope())swProbe.result={ok:false,error:String(e.message||e)}}
  finally{swProbe.busy=false;swNetProbePaint()}
}
function swNetProbePaint(){
  const root=document.getElementById('sw-probe-result'),button=document.getElementById('sw-probe-run');if(!root)return;
  if(button){button.disabled=swProbe.busy;button.textContent=swProbe.busy?'检查中…':'开始检查'}
  const r=swProbe.result;
  root.innerHTML=swProbe.busy?'<div class="sw-empty">正在连接来源节点并验证…</div>':!r?'<div class="ops-probe-empty">填写目标后开始检查，失败结果会保留具体原因。</div>':!r.ok?`<div class="ops-issue">${escH(r.error||'检查失败')}</div>`:`<div class="ops-probe-result-head"><b>${escH(r.source)} → ${escH(r.host)}</b><span>${escH((r.addresses||[]).join(', '))} · ${escH(r.at)}</span></div><table class="sw-data"><thead><tr><th>TCP 端口</th><th>结果</th><th>连接耗时</th><th>目标 / 来源地址或原因</th></tr></thead><tbody>${(r.items||[]).map(item=>`<tr><td>${item.port}</td><td><span class="sw-tag ${item.ok?'ok':'warn'}">${item.ok?'可连接':'失败'}</span></td><td>${item.ms}ms</td><td>${escH(item.ok?item.address+' ← '+item.source:item.error)}</td></tr>`).join('')}</tbody></table>`;
}

// Transfer records live in a reusable terminal card, preserving the original controls.
function workspaceOpenTransfers(){
  xferPanelClose();nav('monitor');
  let modal=document.getElementById('mo-ssh-transfers');
  if(!modal){
    workspaceInitFixedPage('xfer');
    const root=document.querySelector('#page-xfer>.xfer-page');
    modal=opsModal('mo-ssh-transfers','SSH 文件传输记录','<div id="ssh-transfer-card"></div>',
      '<button type="button" class="btn btn-g" onclick="xferPollOnce(true)">刷新</button>');
    modal.classList.add('ops-transfer-modal');
    if(root){
      document.getElementById('ssh-transfer-card').appendChild(root);
      const header=root.querySelector?.('.card-hd');
      if(header){const note=document.createElement('p');note.className='ops-transfer-note';note.textContent='点击记录查看完整路径、耗时与错误详情';header.appendChild(note)}
    }
  }else openMo('mo-ssh-transfers');
  const deck=workspaceLayout.decks.get('transfers');if(deck)workspaceApplyDeck(deck);
  rXferPage();
  xferPollOnce(true);
  if(!workspaceState.transferBound){
    workspaceState.transferBound=true;
    window.addEventListener('resize',()=>{if(document.getElementById('mo-ssh-transfers')?.classList.contains('open')){const d=workspaceLayout.decks.get('transfers');if(d)workspaceApplyDeck(d)}});
  }
}

const basRequests={user:'',items:[],selected:new Set(),candidates:[],candidateScope:null,restoreUser:'',restoreBusyUsers:Object.create(null),importingUsers:Object.create(null),historyQuery:''};
let basRequestExpiryTimer=0;
function basIsImporting(user=opsUser()){return!!basRequests.importingUsers[String(user||'')]}
function basSetImporting(user,value){const key=String(user||'');if(!key)return;if(value)basRequests.importingUsers[key]=true;else delete basRequests.importingUsers[key]}
function basCurrentCandidates(){return basRequests.user===opsUser()?basRequests.candidates:[]}
function basResetUserScopedUi(user=''){
  basRequests.user=String(user||'');basRequests.items=[];basRequests.selected.clear();
  basRequests.candidates=[];basRequests.candidateScope=null;basRequests.restoreUser='';basRequests.historyQuery='';
  basUpdateCandidateButton([]);
  ['mo-bas-candidates','mo-bas-requests','mo-workspace-sync'].forEach(id=>closeMo(id));
  basSyncMenuClose(false);basInitAutoSync();
}
let basSyncSelectionMode='recommended';
const BAS_AUTO_SYNC_KEY='cdp_bastion_auto_sync_v1';
const BAS_AUTO_SYNC_INTERVALS=[1,3,5,10,15,30,60];
let basAutoSyncState={enabled:false,autoSyncEnabled:true,intervalMinutes:1,mode:'recommended'};
let basAutoSyncUser='';
let basAutoSyncTimer=null;
let basSyncMenuBound=false;
let basSyncMenuAnchor=null;
function basSyncMenuClose(restoreFocus=false){
  const menu=document.getElementById('bas-sync-menu');
  const button=document.getElementById('bas-sync-btn');
  const settingsButton=document.getElementById('bas-sync-settings-btn');
  if(menu)menu.hidden=true;
  if(button)button.setAttribute('aria-expanded','false');
  if(settingsButton)settingsButton.setAttribute('aria-expanded','false');
  if(restoreFocus)(basSyncMenuAnchor||settingsButton||button)?.focus?.();
  basSyncMenuAnchor=null;
}
function basSyncMenuPosition(x,y){
  const menu=document.getElementById('bas-sync-menu');if(!menu||menu.hidden)return;
  const margin=8,vw=Math.max(320,window.innerWidth||document.documentElement.clientWidth||320),vh=Math.max(240,window.innerHeight||document.documentElement.clientHeight||240);
  const width=menu.offsetWidth||292,height=menu.offsetHeight||260;
  const left=Math.max(margin,Math.min(Number(x)||margin,vw-width-margin));
  const top=Math.max(margin,Math.min(Number(y)||margin,vh-height-margin));
  menu.style.left=Math.round(left)+'px';menu.style.top=Math.round(top)+'px';
}
function basSyncMenuBind(){
  if(basSyncMenuBound)return;basSyncMenuBound=true;
  document.addEventListener('pointerdown',event=>{
    const menu=document.getElementById('bas-sync-menu'),trigger=event.target?.closest?.('#bas-sync-btn,#bas-sync-settings-btn');
    if(!menu||menu.hidden||menu.contains(event.target)||trigger)return;
    basSyncMenuClose(false);
  },true);
  document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!document.getElementById('bas-sync-menu')?.hidden){event.preventDefault();basSyncMenuClose(true)}});
  window.addEventListener('resize',()=>basSyncMenuClose(false));
  window.addEventListener('blur',()=>basSyncMenuClose(false));
}
function basSyncMenuOpen(event){
  event?.preventDefault?.();event?.stopPropagation?.();
  const menu=document.getElementById('bas-sync-menu'),button=document.getElementById('bas-sync-btn');
  if(!menu||!button)return false;
  const anchor=event?.currentTarget?.id?event.currentTarget:button;
  if(!menu.hidden&&basSyncMenuAnchor===anchor){basSyncMenuClose(false);return false}
  basInitAutoSync();basSyncMenuBind();basSyncMenuAnchor=anchor;
  if(menu.parentElement!==document.body)document.body.appendChild(menu);
  menu.hidden=false;button.setAttribute('aria-expanded','true');document.getElementById('bas-sync-settings-btn')?.setAttribute('aria-expanded','true');
  const rect=anchor.getBoundingClientRect();
  const pointer=event?.type==='contextmenu';
  const x=pointer?event.clientX:rect.left;
  const y=pointer?event.clientY:rect.bottom+6;
  basSyncMenuPosition(x,y);
  if(!pointer)setTimeout(()=>menu.querySelector('input:checked,input')?.focus(),0);
  return false;
}
function basSyncButtonKeydown(event){
  if(event.key==='ContextMenu'||(event.shiftKey&&event.key==='F10')||event.key==='ArrowDown'){
    event.preventDefault();basSyncMenuOpen(event);
  }
}
function basAutoSyncStorageKey(user=opsUser()){return `${BAS_AUTO_SYNC_KEY}:${user||'anonymous'}`}
function basReadAutoSync(user){
  let state={enabled:false,autoSyncEnabled:true,intervalMinutes:1,mode:'recommended'};
  try{
    const raw=localStorage.getItem(basAutoSyncStorageKey(user))||sessionStorage.getItem(basAutoSyncStorageKey(user));
    const saved=typeof CFG!=='undefined'?CFG.bastion_auto_sync:null;
    const parsed=saved&&user===opsUser()?saved:raw?JSON.parse(raw):null;
    if(parsed&&typeof parsed==='object'){
      const validMode=['confirmable','recommended'].includes(parsed.mode);
      const interval=Number(parsed.intervalMinutes);
      state={enabled:parsed.enabled===true&&validMode,autoSyncEnabled:parsed.autoSyncEnabled===true,
        intervalMinutes:BAS_AUTO_SYNC_INTERVALS.includes(interval)?interval:1,mode:validMode?parsed.mode:'recommended'};
    }
  }catch(_){ }
  return state;
}
let basAutoSyncSaveChain=Promise.resolve();
function basSaveAutoSync(){
  const user=basAutoSyncUser;
  if(!user||opsUser()!==user)return;
  const settings={...basAutoSyncState};
  const raw=JSON.stringify(settings),key=basAutoSyncStorageKey(user);
  try{localStorage.setItem(key,raw)}catch(_){ }
  try{sessionStorage.setItem(key,raw)}catch(_){ }
  if(!workspaceHasBackend())return;
  basAutoSyncSaveChain=basAutoSyncSaveChain.then(async()=>{
    if(opsUser()!==user)return;
    const result=await cdpApiCall('save_user_prefs',user,{bastion_auto_sync:settings});
    if(!result?.ok)throw Error(result?.error||'保存失败');
    if(opsUser()===user){
      CFG.bastion_auto_sync=settings;
      savedPersonalConfig.bastion_auto_sync={...settings};
    }
  }).catch(error=>{
    if(opsUser()===user)toast('err','同步设置未能保存',cdpShortErr(error));
  });
  return basAutoSyncSaveChain;
}
function basRenderAutoSync(){
  const toggle=document.getElementById('bas-auto-sync'),confirmToggle=document.getElementById('bas-auto-confirm');
  if(toggle){toggle.checked=!!basAutoSyncState.autoSyncEnabled;toggle.setAttribute('aria-checked',String(!!basAutoSyncState.autoSyncEnabled))}
  if(confirmToggle){confirmToggle.checked=!!basAutoSyncState.enabled;confirmToggle.setAttribute('aria-checked',String(!!basAutoSyncState.enabled))}
  const interval=document.getElementById('bas-auto-sync-interval');if(interval)interval.value=String(basAutoSyncState.intervalMinutes||1);
  document.querySelectorAll('input[name="bas-auto-sync-mode"]').forEach(input=>{input.checked=input.value===basAutoSyncState.mode});
  document.getElementById('bas-auto-sync-modes')?.classList.toggle('active',!!(basAutoSyncState.enabled||basAutoSyncState.autoSyncEnabled));
  const button=document.getElementById('bas-sync-btn'),settingsButton=document.getElementById('bas-sync-settings-btn');
  const mode=basAutoSyncState.mode==='confirmable'?'确认全部可导入':'仅确认建议项';
  const status=[];
  if(button){
    button.classList.toggle('auto-on',!!basAutoSyncState.autoSyncEnabled);
    if(basAutoSyncState.autoSyncEnabled)status.push(`每 ${basAutoSyncState.intervalMinutes} 分钟自动同步`);
    if(basAutoSyncState.enabled)status.push('手动同步后自动确认');
    button.title=status.length?`同步 OCI 会话；${status.join('；')} · ${mode}；右侧齿轮可设置`:'手动同步 OCI 会话；右侧齿轮可设置自动同步';
  }
  if(settingsButton){settingsButton.classList.toggle('auto-on',!!basAutoSyncState.autoSyncEnabled);settingsButton.title=basAutoSyncState.autoSyncEnabled?`自动同步已开启 · 每 ${basAutoSyncState.intervalMinutes} 分钟 · ${mode}`:'设置自动同步与同步方式'}
}
function basInitAutoSync(){
  const user=opsUser();
  if(user!==basAutoSyncUser){
    if(basAutoSyncTimer)clearTimeout(basAutoSyncTimer);
    basAutoSyncTimer=null;basAutoSyncUser=user;basAutoSyncState=basReadAutoSync(user);
    if(user&&!CFG.bastion_auto_sync&&(basAutoSyncState.enabled||basAutoSyncState.autoSyncEnabled))basSaveAutoSync();
    basAutoSyncSchedule(true);
  }
  basSyncSelectionMode=basAutoSyncState.mode||'recommended';
  basRenderAutoSync();
}
function basAutoSyncEnabled(automatic=false){basInitAutoSync();return!!((automatic?basAutoSyncState.autoSyncEnabled:basAutoSyncState.enabled)&&basAutoSyncState.mode)}
function basSetAutoSyncMode(mode){
  if(!['confirmable','recommended'].includes(mode))return;
  basAutoSyncState.mode=mode;basSyncSelectionMode=mode;basRenderAutoSync();return basSaveAutoSync();
}
function basToggleAutoSync(enabled){
  basAutoSyncState.autoSyncEnabled=!!enabled;basRenderAutoSync();basAutoSyncSchedule(!!enabled);return basSaveAutoSync();
}
function basToggleAutoConfirm(enabled){basAutoSyncState.enabled=!!enabled;basRenderAutoSync();return basSaveAutoSync()}
function basSetAutoSyncInterval(value){
  const interval=Number(value);if(!BAS_AUTO_SYNC_INTERVALS.includes(interval))return;
  basAutoSyncState.intervalMinutes=interval;basRenderAutoSync();basAutoSyncSchedule();return basSaveAutoSync();
}
function basAutoSyncSchedule(immediate=false){
  if(basAutoSyncTimer){clearTimeout(basAutoSyncTimer);basAutoSyncTimer=null}
  const user=basAutoSyncUser;
  if(!user||user!==opsUser()||!isLoggedIn()||!basAutoSyncState.autoSyncEnabled)return;
  const interval=Math.max(1,Number(basAutoSyncState.intervalMinutes)||1)*60*1000;
  basAutoSyncTimer=setTimeout(async()=>{
    basAutoSyncTimer=null;
    if(user!==opsUser()||!basAutoSyncState.autoSyncEnabled)return;
    if(!isLoggedIn()||!workspaceHasBackend()){basAutoSyncSchedule();return}
    const syncing=typeof workspaceState!=='undefined'&&workspaceState.syncingUsers?.[user];
    if(syncing||basIsImporting(user)){basAutoSyncSchedule();return}
    try{await workspaceSyncSessions(true,{automatic:true,silent:true})}catch(_){ }
    if(user===opsUser())basAutoSyncSchedule();
  },immediate?0:interval);
}
function basCandidateScopeKey(row){return `${String(row?.region||'').trim().toUpperCase()}:${String(row?.role||'').trim().toLowerCase()}`}
function basSetCandidateScope(scope){
  if(scope==null){basRequests.candidateScope=null;return}
  const values=Array.isArray(scope)?scope:[...scope];
  basRequests.candidateScope=new Set(values.map(row=>typeof row==='string'?row:basCandidateScopeKey(row)).filter(Boolean));
}
function basCandidateInScope(row){return !basRequests.candidateScope||basRequests.candidateScope.has(basCandidateScopeKey(row))}
function basUpdateCandidateButton(items){
  basRequests.user=opsUser();basRequests.candidates=(Array.isArray(items)?items:[]).filter(basCandidateInScope);
  const button=document.getElementById('bas-review-sync');
  if(button){button.hidden=!basRequests.candidates.length;button.textContent=`待确认会话 · ${basRequests.candidates.length}`}
}
async function basRestoreCandidates(){
  const user=opsUser();if(!user||!workspaceHasBackend()||basRequests.restoreUser===user||basRequests.restoreBusyUsers[user])return;
  basRequests.restoreBusyUsers[user]=true;
  try{const result=await cdpApiCall('get_unverified_bastion_sessions',user);if(user===opsUser()&&result?.ok){basRequests.restoreUser=user;basUpdateCandidateButton(result.items||[])}}
  catch(_){}finally{delete basRequests.restoreBusyUsers[user]}
}
async function basSyncRemote(){
  if(!isLoggedIn()){requireLoginOrGate();return}
  if(!userHasOci(getActiveUser())){toast('warn','请先绑定 OCI 用户','');return}
  const ids=[...basActiveSel()].filter(id=>getMchById(id)&&!isMchDirect(getMchById(id)));
  if(!ids.length){toast('warn','请先勾选机器','同步远程会按所选机器筛选待确认会话');return}
  const selectedMachines=ids.map(id=>getMchById(id)).filter(Boolean);
  const scope=[...new Set(selectedMachines.map(machine=>basCandidateScopeKey(machine)))];
  const machineTargets=selectedMachines.map(machine=>({region:machine.region,role:machine.role}));
  basSetCandidateScope(scope);
  toast('info','正在同步远程会话',`仅查看所选 ${ids.length} 台机器的待确认会话`);
  await workspaceSyncSessions(true,{candidateScope:scope,machineTargets,openCandidates:true});
}
// 兼容旧入口：按钮已改为“同步远程”，不再从页面触发直接申请。
async function basSubmitCreate(){return basSyncRemote()}
async function basShowApplyHistory(){
  const user=opsUser();basRequests.selected.clear();basRequests.historyQuery='';
  if(basRequestExpiryTimer){clearInterval(basRequestExpiryTimer);basRequestExpiryTimer=0}
  const modal=opsModal('mo-bas-requests','堡垒机申请记录','<div class="sw-empty">读取当前用户记录…</div>');modal.classList.add('bas-record-dialog');
  try{
    const result=await cdpApiCall('get_bastion_requests',user);if(user!==opsUser())return;
    if(!result?.ok)throw Error(result?.error||'读取失败');
    basRequests.user=user;basRequests.items=result.items||[];basRenderApplyHistory();
    let refreshing=false;
    basRequestExpiryTimer=setInterval(async()=>{
      if(!document.getElementById('mo-bas-requests')?.classList.contains('open')){clearInterval(basRequestExpiryTimer);basRequestExpiryTimer=0;return}
      if(refreshing||document.hidden||user!==opsUser())return;
      if(!basRequests.items.some(row=>row.status==='running'))return;
      basRefreshRequestExpiryUi();
      refreshing=true;
      try{
        const latest=await cdpApiCall('get_bastion_requests',user);
        if(!latest?.ok||user!==opsUser()||!document.getElementById('mo-bas-requests')?.classList.contains('open'))return;
        const items=latest.items||[];
        if(JSON.stringify(items)!==JSON.stringify(basRequests.items)){
          const input=document.getElementById('bas-record-query'),focused=document.activeElement===input;
          const selection=focused?[input.selectionStart,input.selectionEnd]:null;
          basRequests.items=items;
          for(const id of basRequests.selected)if(!items.some(r=>r.id===id&&basRequestCanDelete(r)))basRequests.selected.delete(id);
          basRenderApplyHistory();
          if(focused){const next=document.getElementById('bas-record-query');next?.focus();if(selection)next?.setSelectionRange(...selection)}
        }
      }catch(_){ /* Retain the last successful list on a temporary read failure. */ }
      finally{refreshing=false}
    },3000);
  }catch(e){if(user===opsUser())modal.querySelector('.md-bd').innerHTML=`<div class="ops-issue">${escH(e.message||e)}</div>`}
}
function basRequestTimedOut(row,now=Date.now()){
  if(['timed_out','timeout'].includes(String(row?.status||'').toLowerCase()))return true;
  if(String(row?.status||'').toLowerCase()!=='running')return false;
  const at=Date.parse(row?.at||'');
  return !Number.isFinite(at)||now-at>=300000;
}
function basRequestStatus(status){return {running:'申请中',timed_out:'申请超时',timeout:'申请超时',unconfirmed:'待核实',created:'申请成功',reused:'已复用',failed:'失败'}[status]||status}
function basRequestStatusOf(row){return basRequestTimedOut(row)?'timed_out':String(row?.status||'')}
function basRequestCanDelete(row){return basRequestStatusOf(row)!=='running'}
function basRequestOrigin(row){
  return {auto:'自动续期',manual:'手动点击',deploy:'部署触发',system:'系统触发'}[row?.origin]||'来源未知';
}
function basRequestMatches(row){return [row.region,row.role,row.session_name,basRequestOrigin(row),{create:'直接申请',renew:'续期',reuse_or_create:'申请 / 复用'}[row.mode],basRequestStatus(basRequestStatusOf(row)),row.session_id,row.error].join(' ').toLowerCase().includes(basRequests.historyQuery.toLowerCase())}
function basRenderApplyHistory(){
  const root=document.querySelector('#mo-bas-requests .md-bd');if(!root)return;
  root.innerHTML=`<div class="bas-record-actions"><input class="fi" id="bas-record-query" aria-label="筛选申请记录" placeholder="搜索大区、机器、来源或结果" value="${escH(basRequests.historyQuery)}" oninput="basFilterRequestRecords(this.value)"><button class="btn btn-s btn-sm" onclick="basSelectRequestRecords(true)">全选当前结果</button><button class="btn btn-g btn-sm" onclick="basSelectRequestRecords(false)">取消选择</button><button class="btn btn-g btn-sm c-err" id="bas-record-delete" onclick="basDeleteRequestRecords()" ${basRequests.selected.size?'':'disabled'}>删除所选记录</button><button class="btn btn-g btn-sm" onclick="basShowApplyHistory()">刷新</button><span id="bas-record-count">${basRequests.items.length} 条 · 已选 ${basRequests.selected.size} 条</span></div>
  <p class="ops-muted">每次申请或续期单独记录。删除记录不会删除 OCI 会话。</p>
  <div class="bas-record-list">${basRequests.items.map(r=>{
    const status=basRequestStatusOf(r),canDelete=basRequestCanDelete(r),cls=['failed','timed_out','unconfirmed'].includes(status)?'warn':status==='running'?'mute':'ok';
    return `<article class="bas-record-card bas-record-row" data-request-id="${escH(r.id)}" ${basRequestMatches(r)?'':'hidden'}>
      <input type="checkbox" value="${escH(r.id)}" aria-label="选择 ${escH(r.region)} / ${escH(r.role)} 申请记录" ${canDelete?'':'disabled'} ${basRequests.selected.has(r.id)?'checked':''} onchange="basToggleRequestRecord(this)">
      <div class="bas-record-machine"><b>${escH(r.region)} / ${escH(r.role)}</b><small>${escH(r.session_name||'')}</small></div>
      <div class="bas-record-source"><b>${escH(basRequestOrigin(r))}</b><small>${escH(r.mode==='create'?'直接申请':r.mode==='renew'?'续期':'申请 / 复用')}</small></div>
      <div class="bas-record-result"><span class="sw-tag ${cls}" data-request-status>${escH(basRequestStatus(status))}</span>
      ${r.error?`<small class="ops-issue">${escH(r.error)}</small>`:status==='timed_out'?'<small class="ops-issue" data-request-timeout-hint>请同步远程会话核实结果。</small>':''}</div>
      <div class="bas-record-time"><small>${escH(fmt(r.at))}</small>${r.duration_ms!=null?`<small>耗时 ${(Number(r.duration_ms)/1000).toFixed(1)} 秒</small>`:''}${r.expire_time?`<small>到期 ${escH(fmt(r.expire_time))}</small>`:''}</div>
      <button type="button" class="btn btn-g btn-xs c-err" data-request-delete data-request-id="${escH(r.id)}" onclick="basDeleteRequestRecord(this.dataset.requestId)" ${canDelete?'':'disabled'}>删除</button>
    </article>`;
  }).join('')||'<div class="sw-empty">暂无申请记录</div>'}</div>`;
  basUpdateRequestRecordControls();
}
function basRefreshRequestExpiryUi(){
  document.querySelectorAll('#mo-bas-requests .bas-record-card[data-request-id]').forEach(card=>{
    const row=basRequests.items.find(item=>String(item.id)===card.dataset.requestId);if(!row)return;
    const status=basRequestStatusOf(row),canDelete=basRequestCanDelete(row),tag=card.querySelector('[data-request-status]'),check=card.querySelector('input[type="checkbox"]'),button=card.querySelector('[data-request-delete]');
    card.hidden=!basRequestMatches(row);
    if(tag){tag.textContent=basRequestStatus(status);tag.classList.toggle('warn',['failed','timed_out','unconfirmed'].includes(status));tag.classList.toggle('mute',status==='running');tag.classList.toggle('ok',!['failed','timed_out','unconfirmed','running'].includes(status))}
    if(check){check.disabled=!canDelete;if(!canDelete&&check.checked){check.checked=false;basRequests.selected.delete(check.value)}}
    if(button){button.disabled=!canDelete;button.title=canDelete?'':'申请仍在执行，超过 5 分钟后可删除'}
    let hint=card.querySelector('[data-request-timeout-hint]');
    if(status==='timed_out'&&!row.error&&!hint){hint=document.createElement('p');hint.className='ops-issue';hint.dataset.requestTimeoutHint='';hint.textContent='申请超过 5 分钟仍未返回，请同步远程会话核实申请结果。';card.querySelector('.bas-record-result')?.appendChild(hint)}
    else if((status!=='timed_out'||row.error)&&hint)hint.remove();
  });
  basUpdateRequestRecordControls();
}
function basUpdateRequestRecordControls(){
  const button=document.getElementById('bas-record-delete'),count=document.getElementById('bas-record-count');
  if(button)button.disabled=!basRequests.selected.size;
  if(count)count.textContent=`${basRequests.items.length} 条 · 已选 ${basRequests.selected.size} 条`;
}
function basFilterRequestRecords(value){
  basRequests.historyQuery=String(value||'');
  document.querySelectorAll('#mo-bas-requests .bas-record-card').forEach(card=>{const row=basRequests.items.find(r=>r.id===card.dataset.requestId);card.hidden=!row||!basRequestMatches(row)});
}
function basToggleRequestRecord(input){
  if(input.checked)basRequests.selected.add(input.value);else basRequests.selected.delete(input.value);
  basUpdateRequestRecordControls();
}
function basSelectRequestRecords(checked){basRequests.selected=new Set(checked?basRequests.items.filter(r=>basRequestCanDelete(r)&&basRequestMatches(r)).map(r=>r.id):[]);basRenderApplyHistory()}
async function basDeleteRequestRecord(id){return basDeleteRequestRecords([String(id||'')])}
async function basDeleteRequestRecords(overrideIds=null){
  const ids=(Array.isArray(overrideIds)?overrideIds:[...basRequests.selected]).filter(Boolean);if(!ids.length){toast('info','请先选择记录','');return}
  const user=opsUser();
  try{
    const result=await cdpApiCall('delete_bastion_requests',ids,user);if(user!==opsUser())return;
    if(!result?.ok)throw Error(result?.error||'删除失败');
    basRequests.items=result.items||[];basRequests.selected.clear();basRenderApplyHistory();
    if(result.deleted)toast('ok','申请记录已删除',`已删除 ${result.deleted} 条；OCI 会话未受影响`);
    if(result.still_running)toast('info','部分申请仍在执行',`${result.still_running} 条记录暂时保留，可在申请完成或超时后删除`);
  }catch(e){if(user===opsUser())toast('err','删除记录失败',String(e.message||e))}
}
function basUpdateImportButton(){
  const button=document.getElementById('bas-import-candidates');if(!button)return;
  const selected=basRequests.user===opsUser()&&!!document.querySelector?.('#mo-bas-candidates input[data-region]:checked');
  button.disabled=basRequests.user!==opsUser()||basIsImporting()||!selected||!document.getElementById('bas-attest-owner')?.checked;
}
function basSelectConfirmable(checked){
  if(basIsImporting()||basRequests.user!==opsUser())return;
  document.querySelectorAll('#mo-bas-candidates input[data-region]:not(:disabled)').forEach(input=>input.checked=checked);
  basUpdateImportButton();
}
function basSessionExpiry(row){return Date.parse(row?.expire_time||'')||0}
function basSessionIsPersonal(row,user=opsUser()){
  return !!user&&(row?.local_applied_by_id||row?.applied_by_id)===user&&
    (row?.ownership_verified==='created'||!!row?.local_request_id);
}
function basPreferredSession(rows,machine,user=opsUser()){
  const now=Date.now();
  const id=row=>String(row.session_ocid||row.bastion_session_id||row.id||'');
  return rows.filter(row=>((machine.id&&row.bastion_config_id===machine.id)||
      (row.region===machine.region&&row.role===machine.role))&&
    String(row.lifecycle_state||'ACTIVE').toUpperCase()==='ACTIVE'&&!row.invalid_reason&&basSessionExpiry(row)>now)
    .sort((a,b)=>Number(basSessionIsPersonal(b,user))-Number(basSessionIsPersonal(a,user))||
      Number(!!b.preferred_for_machine)-Number(!!a.preferred_for_machine)||
      basSessionExpiry(b)-basSessionExpiry(a)||(id(b)>id(a)?1:id(b)<id(a)?-1:0))[0]||null;
}
function basCandidateRecommendation(candidate){
  const expiry=basSessionExpiry(candidate);
  const current=basCandidateLocalSession(candidate);
  if(basSessionIsPersonal(current))return{tone:'muted',recommended:false,label:'本人会话仍有效'};
  if(current?.preferred_for_machine)return{tone:'muted',recommended:false,label:'当前同步会话仍有效'};
  if(!expiry)return{tone:'muted',recommended:false,label:'有效期未核实'};
  if(expiry<=Date.now())return{tone:'muted',recommended:false,label:'会话已过期'};
  if(expiry>=basSessionExpiry(current))return{tone:'good',recommended:true,label:'建议同步'};
  return{tone:'bad',recommended:false,label:'不建议同步'};
}
async function basAutoSyncHandleResult(result,options={}){
  const user=opsUser();
  const automatic=options.automatic===true;
  if(!basAutoSyncEnabled(automatic))return false;
  if(basIsImporting(user))return false;
  const mode=basAutoSyncState.mode;
  const candidates=Array.isArray(result?.unverified_candidates)?result.unverified_candidates:basCurrentCandidates();
  let cleanupError='';
  let cleared=0;
  const dismissNonimportable=async()=>{
    const response=await cdpApiCall('dismiss_nonimportable_bastion_candidates',user);
    if(user!==opsUser())return null;
    if(!response?.ok)throw Error(response?.error||'清理不可导入会话失败');
    const items=Array.isArray(response.items)?response.items:[];
    basUpdateCandidateButton(items);
    cleared+=Number(response.cleared)||0;
    return items;
  };
  // Auto-confirm mode should not leave candidates that the backend has already
  // determined cannot be imported in the pending-review list.
  try{const remaining=await dismissNonimportable();if(!remaining)return true}
  catch(error){cleanupError=`自动清理不可导入会话失败：${error.message||error}`}
  const selected=candidates.filter(item=>item?.can_confirm&&(mode==='confirmable'||basCandidateRecommendation(item).recommended))
    .sort((a,b)=>basSessionExpiry(b)-basSessionExpiry(a));
  if(!selected.length){
    if(user!==opsUser())return true;
    const modal=document.getElementById('mo-bas-candidates');
    if(modal?.classList.contains('open'))basRenderCandidates(cleared?`自动清理了 ${cleared} 个不可导入项；仅在本地隐藏，不会删除 OCI 会话。`:cleanupError);
    if(cleanupError&&!automatic)toast('warn','自动清理未完成',cleanupError);
    else if(cleared&&!automatic)toast('ok','已清理不可导入会话',`自动清理 ${cleared} 个；仅在本地隐藏，不会删除 OCI 会话。`);
    else if(candidates.length&&!automatic)toast('info','自动确认已完成','当前没有符合所选确认规则的候选会话');
    return true;
  }
  const errors=[],imported=[];
  basSetImporting(user,true);
  try{
    for(const item of selected){
      if(user!==opsUser())return true;
      if(mode==='recommended'&&!basCandidateRecommendation(item).recommended)continue;
      try{
        const response=await cdpApiCall('confirm_bastion_session',item.region,item.id,user,true);
        if(user!==opsUser())return true;
        if(!response?.ok)throw Error(response?.error||'导入失败');
        if(Array.isArray(response.sessions))SESS=response.sessions;
        if(typeof basResolveQueueFromSyncedSessions==='function')basResolveQueueFromSyncedSessions([response.session||{id:item.id,region:item.region}],user,{confirmed:true});
        imported.push(response.session||{id:item.id,region:item.region});
        basUpdateCandidateButton(basCurrentCandidates().filter(row=>!(String(row.id)===String(item.id)&&String(row.region)===String(item.region))));
      }catch(error){errors.push(`${item.region}: ${error.message||error}`)}
    }
    if(user!==opsUser())return true;
    try{
      const latest=await cdpApiCall('get_unverified_bastion_sessions',user);
      if(user===opsUser()&&latest?.ok)basUpdateCandidateButton(latest.items||[]);
    }catch(_){ }
    try{await dismissNonimportable();cleanupError=''}catch(error){cleanupError=`自动清理不可导入会话失败：${error.message||error}`}
    if(user!==opsUser())return true;
    const modal=document.getElementById('mo-bas-candidates');
    if(cleanupError)errors.push(cleanupError);
    if(modal?.classList.contains('open')&&(cleared||cleanupError))basRenderCandidates(cleared?`自动清理了 ${cleared} 个不可导入项；仅在本地隐藏，不会删除 OCI 会话。`:cleanupError);
    if(imported.length&&!automatic&&typeof workspaceRecordManualConfirmation==='function')workspaceRecordManualConfirmation(imported,basCurrentCandidates(),errors,user);
    if(!automatic)toast(errors.length?'warn':'ok',`自动确认完成 · ${imported.length} 个`,errors.length?errors[0]:'已按所选规则自动导入');
  }finally{
    basSetImporting(user,false);
    if(user===opsUser()){rBasContent();updBdgB();updDsSess();rMonMchList();basUpdateImportButton()}
  }
  return true;
}
function basSelectRecommended(){
  if(basIsImporting()||basRequests.user!==opsUser())return;
  document.querySelectorAll('#mo-bas-candidates input[data-region]:not(:disabled)').forEach(input=>{
    const row=basCurrentCandidates().find(item=>String(item.id)===String(input.value)&&String(item.region)===String(input.dataset.region));
    input.checked=!!row&&basCandidateRecommendation(row).recommended;
  });
  basUpdateImportButton();
}
async function basClearNonimportable(){
  if(basIsImporting()||basRequests.user!==opsUser())return;
  const user=opsUser(),button=document.getElementById('bas-clear-unimportable');
  const selected=new Set([...document.querySelectorAll('#mo-bas-candidates input[data-region]:checked')].map(input=>input.dataset.region+':'+input.value));
  const attested=!!document.getElementById('bas-attest-owner')?.checked;
  if(button){button.disabled=true;button.textContent='清理中…'}
  try{
    const result=await cdpApiCall('dismiss_nonimportable_bastion_candidates',user);if(user!==opsUser())return;
    if(!result?.ok)throw Error(result?.error||'清理失败');
    basUpdateCandidateButton(result.items||[]);
    basRenderCandidates(`已清理 ${result.cleared||0} 个不可导入项；仅在本地隐藏，不会删除 OCI 会话。`);
    document.querySelectorAll('#mo-bas-candidates input[data-region]').forEach(input=>{if(selected.has(input.dataset.region+':'+input.value))input.checked=true});
    const attest=document.getElementById('bas-attest-owner');if(attest)attest.checked=attested;basUpdateImportButton();
  }catch(e){if(user===opsUser())toast('err','清理失败',String(e.message||e))}
  finally{if(user===opsUser()&&button?.isConnected){button.disabled=false;button.textContent='清理不可导入'}}
}
async function basClearCandidates(){
  if(basIsImporting()||basRequests.user!==opsUser())return;
  const user=opsUser(),button=document.getElementById('bas-clear-candidates');
  if(button){button.disabled=true;button.textContent='清理中…'}
  try{
    const result=await cdpApiCall('clear_unverified_bastion_sessions',user);if(user!==opsUser())return;
    if(!result?.ok)throw Error(result?.error||'清理失败');
    basUpdateCandidateButton(result.items||[]);
    basRenderCandidates(`已清理 ${result.cleared||0} 个待确认项；仅清除本地列表，不会删除 OCI 会话。下次同步会重新扫描。`);
  }catch(e){if(user===opsUser())toast('err','清理待确认失败',String(e.message||e))}
  finally{if(user===opsUser()&&button?.isConnected){button.disabled=false;button.textContent='清空待确认'}}
}
function basCandidateLocalSession(candidate){
  const rows=typeof SESS!=='undefined'&&Array.isArray(SESS)?SESS:[];
  return basPreferredSession(rows,{region:candidate.region,role:candidate.role});
}
function basCandidateStateHtml(candidate){
  const statusOf=row=>typeof sStatus==='function'?sStatus(row):(new Date(row?.expire_time||0).getTime()>Date.now()?'ok':'dead');
  const invalid=row=>String(row?.lifecycle_state||'').toUpperCase()==='INVALID'||!!row?.invalid_reason;
  const leftOf=row=>invalid(row)?'已失效':statusOf(row)==='dead'?'已过期':typeof sLeft==='function'?sLeft(row):(row?.expire_time?fmt(row.expire_time):'待核验');
  const labelOf=(state,row)=>invalid(row)?'已失效':typeof basBreathLbl==='function'?basBreathLbl(state):({ok:'有效',exp:'即将过期',dead:'已过期'}[state]||state);
  const candidateStatus=candidate.expire_time?statusOf(candidate):'none';
  const candidateText=candidate.expire_time?`${labelOf(candidateStatus,candidate)} · 剩余 ${leftOf(candidate)}`:'有效期未核实';
  const current=basCandidateLocalSession(candidate);
  const currentStatus=current?statusOf(current):'none';
  const currentName=current?String(current.session_name||current.id||'未命名会话'):'';
  const currentText=current?`${labelOf(currentStatus,current)} · 剩余 ${leftOf(current)} · ${currentName}`:'无本地已同步会话';
  const recommendation=basCandidateRecommendation(candidate);
  return`<div class="bas-candidate-state"><span>同步建议</span><strong class="${recommendation.tone}"><span class="bas-candidate-led ${recommendation.tone}" aria-hidden="true"></span>${escH(recommendation.label)}</strong><span>待确认</span><strong class="${candidateStatus}">${escH(candidateText)}</strong><span>本机当前</span><strong class="${currentStatus}">${escH(currentText)}</strong></div>`;
}
function basCandidateKey(candidate){return`${String(candidate?.region||'')}\u0000${String(candidate?.id||'')}`}
function basCandidateDialogSnapshot(modal){
  if(!modal)return null;
  const inputs=[...(modal.querySelectorAll?.('input[data-region]')||[])];
  const active=typeof document!=='undefined'?document.activeElement:null;
  const focusInput=active&&inputs.includes(active)?basCandidateKey({region:active.dataset?.region,id:active.value}):'';
  const body=modal.querySelector?.('.md-bd'),grid=modal.querySelector?.('.bas-record-grid');
  return{
    known:new Set(inputs.map(input=>basCandidateKey({region:input.dataset?.region,id:input.value}))),
    selected:new Set(inputs.filter(input=>input.checked).map(input=>basCandidateKey({region:input.dataset?.region,id:input.value}))),
    attested:modal.querySelector?.('#bas-attest-owner')?.checked!==false,
    bodyScroll:Number(body?.scrollTop)||0,gridScroll:Number(grid?.scrollTop)||0,
    focusInput,focusId:focusInput?'':(modal.contains?.(active)?String(active?.id||''):'')
  };
}
function basRestoreCandidateDialogSnapshot(modal,state){
  if(!modal||!state)return;
  const body=modal.querySelector?.('.md-bd'),grid=modal.querySelector?.('.bas-record-grid');
  if(body)body.scrollTop=state.bodyScroll;if(grid)grid.scrollTop=state.gridScroll;
  let focus=null;
  if(state.focusInput)focus=[...(modal.querySelectorAll?.('input[data-region]')||[])].find(input=>basCandidateKey({region:input.dataset?.region,id:input.value})===state.focusInput);
  else if(state.focusId)focus=modal.querySelector?.(`#${state.focusId}`);
  focus?.focus?.({preventScroll:true});
}
function basRenderCandidates(message=''){
  const existing=document.getElementById('mo-bas-candidates');
  const keepOpen=!!existing?.classList?.contains?.('open');
  const snapshot=keepOpen?basCandidateDialogSnapshot(existing):null;
  const items=basCurrentCandidates(),eligible=items.filter(r=>r.can_confirm),blocked=items.length-eligible.length;
  const mode=basSyncSelectionMode==='confirmable'?'confirmable':'recommended';
  const cardHtml=items.map(r=>{const recommendation=basCandidateRecommendation(r),key=basCandidateKey(r),defaultChecked=r.can_confirm&&(mode==='confirmable'||recommendation.recommended),checked=r.can_confirm&&(snapshot?.known.has(key)?snapshot.selected.has(key):defaultChecked);return`<label class="bas-record-card ${r.can_confirm?'':'bas-candidate-blocked'} ${recommendation.recommended?'bas-candidate-recommended':'bas-candidate-not-recommended'}"><input type="checkbox" value="${escH(r.id)}" data-region="${escH(r.region)}" aria-label="选择 ${escH(r.region)} / ${escH(r.role)} 待确认会话" ${checked?'checked':''} ${r.can_confirm?'':'disabled'} onchange="basUpdateImportButton()"><div><header><b>${escH(r.session_name||r.region+' / '+r.role)}</b><span class="sw-tag ${r.can_confirm?'ok':'warn'}">${r.can_confirm?(r.validation_pending?'导入时核验':'可确认'):'不可导入'}</span></header><p>${escH(r.region)} / ${escH(r.role)} · ${escH(r.ip||'目标未知')}</p>${basCandidateStateHtml(r)}<p>${r.expire_time?'真实到期 '+escH(fmt(r.expire_time)):'有效期未核实'}</p><small>${escH(r.id)}</small>${r.reason?`<p class="ops-issue">${escH(r.reason)}</p>`:''}</div></label>`}).join('');
  const body=`<div class="ops-notice">“尚未确认”表示 OCI 审计尚未核实申请人。这里只显示远程当前有效会话；请只导入本人申请的会话。确认导入时会实时读取详情，并检查有效期、目标机器和密钥。</div><div class="ops-notice bas-owner-warning">非本人申请会话，请及时检查会话有效性，尽量使用本人申请会话</div><div class="bas-candidate-toolbar"><strong>${eligible.length} 个可确认 · 默认${mode==='confirmable'?'全选可确认':'勾选建议同步'}</strong><button type="button" class="btn btn-s btn-sm" onclick="basSelectConfirmable(true)" ${eligible.length?'':'disabled'}>全选可确认</button><button type="button" class="btn btn-s btn-sm" onclick="basSelectRecommended()" ${eligible.length?'':'disabled'}>全选建议勾选</button><button type="button" class="btn btn-g btn-sm" onclick="basSelectConfirmable(false)" ${eligible.length?'':'disabled'}>取消选择</button><button type="button" class="btn btn-g btn-sm" id="bas-clear-unimportable" onclick="basClearNonimportable()" ${blocked?'':'disabled'}>清理不可导入${blocked?' · '+blocked:''}</button><button type="button" class="btn btn-g btn-sm c-err" id="bas-clear-candidates" onclick="basClearCandidates()" ${items.length?'':'disabled'}>清空待确认${items.length?' · '+items.length:''}</button></div><div class="bas-record-grid">${cardHtml||'<div class="sw-empty">暂无待确认的有效会话。需要获取新候选时，请手动同步 OCI 会话。</div>'}</div><div id="bas-candidate-result" role="status" class="ops-issue">${escH(message)}</div>`;
  const footer=`<label class="ops-check"><input type="checkbox" id="bas-attest-owner" ${snapshot?.attested===false?'':'checked'} onchange="basUpdateImportButton()">我确认勾选的会话由本人申请</label><button class="btn btn-g" onclick="closeMo('mo-bas-candidates')">关闭</button><button class="btn btn-p" id="bas-import-candidates" disabled onclick="basImportCandidates()">确认并导入</button>`;
  let modal=existing;
  const bodyHost=keepOpen?modal.querySelector?.('.md-bd'):null,footerHost=keepOpen?modal.querySelector?.('.md-ft'):null;
  if(bodyHost&&footerHost){
    // 同步或导入结果只替换内容区，保留已打开的遮罩和弹窗外壳，避免空白帧与重复入场。
    bodyHost.innerHTML=body;footerHost.innerHTML=footer;basRestoreCandidateDialogSnapshot(modal,snapshot);
  }else modal=opsModal('mo-bas-candidates','手动确认本人会话',body,footer);
  basUpdateImportButton();
  return modal;
}
async function basReviewCandidates(){
  if(basIsImporting())return;
  basSetCandidateScope(null);
  const user=opsUser();
  try{
    const result=await cdpApiCall('get_unverified_bastion_sessions',user);if(user!==opsUser())return;
    if(!result?.ok)throw Error(result?.error||'读取失败');
    basUpdateCandidateButton(result.items||[]);basRequests.restoreUser=user;basRenderCandidates();
  }catch(e){if(user===opsUser())toast('err','无法读取候选会话',String(e.message||e))}
}
async function basImportCandidates(){
  if(basIsImporting()||basRequests.user!==opsUser()||!document.getElementById('bas-attest-owner')?.checked)return;
  const selected=[...document.querySelectorAll('#mo-bas-candidates input[data-region]:checked')].map(input=>({id:input.value,region:input.dataset.region}));
  if(!selected.length){toast('warn','请选择本人申请的会话','');return}
  const expiry=item=>basSessionExpiry(basCurrentCandidates().find(r=>r.id===item.id&&r.region===item.region));
  selected.sort((a,b)=>expiry(b)-expiry(a));
  const user=opsUser(),button=document.getElementById('bas-import-candidates'),errors=[],imported=[];
  basSetImporting(user,true);button.disabled=true;button.textContent='正在核验并导入…';
  document.querySelectorAll('#mo-bas-candidates input').forEach(input=>input.disabled=true);
  try{
    for(const item of selected){
      if(user!==opsUser())return;
      try{
        const result=await cdpApiCall('confirm_bastion_session',item.region,item.id,user,true);if(user!==opsUser())return;
        if(!result?.ok)throw Error(result?.error||'导入失败');
        if(Array.isArray(result.sessions))SESS=result.sessions;
        if(typeof basResolveQueueFromSyncedSessions==='function')basResolveQueueFromSyncedSessions([result.session||{id:item.id,region:item.region}],user,{confirmed:true});
        imported.push(result.session||{id:item.id,region:item.region});
        basUpdateCandidateButton(basCurrentCandidates().filter(r=>!(r.id===item.id&&r.region===item.region)));
      }catch(e){errors.push(`${item.region}: ${e.message||e}`)}
    }
    if(user!==opsUser())return;
    try{const latest=await cdpApiCall('get_unverified_bastion_sessions',user);if(user!==opsUser())return;if(latest?.ok)basUpdateCandidateButton(latest.items||[])}catch(_){}
    rBasContent();updBdgB();updDsSess();rMonMchList();
    workspaceRecordManualConfirmation(imported,basCurrentCandidates(),errors,user);
    if(basCurrentCandidates().length||errors.length)basRenderCandidates(`已导入 ${imported.length} 个；${errors.length?errors.join('；'):'其余会话可继续核对后导入。'}`);
    else closeMo('mo-bas-candidates');
    toast(errors.length?'warn':'ok',`已导入 ${imported.length} 个会话`,errors[0]||'可在会话列表查看到期时间');
  }finally{
    basSetImporting(user,false);
    const currentButton=document.getElementById('bas-import-candidates');
    if(user===opsUser()&&currentButton){currentButton.textContent='确认并导入';document.querySelectorAll('#mo-bas-candidates input').forEach(input=>{const region=input.dataset?.region;const row=basCurrentCandidates().find(r=>r.id===input.value&&r.region===region);input.disabled=!!region&&!row?.can_confirm});basUpdateImportButton()}
  }
}

/* Service baseline comparisons use persisted monitoring data only. */
let monitorAlertsBaselineState=null;
function monitorAlertsBaselineLive(s){
  return !!s&&monitorAlertsBaselineState===s&&s.user===getActiveUserId()&&isAdmin()&&!monitorAlertsCfg()?.shared_read_only;
}
async function monitorAlertsOpenBaseline(id){
  const cfg=monitorAlertsCfg(),rule=(cfg?.rules||[]).find(r=>String(r.id)===String(id));
  if(!isAdmin()||cfg?.shared_read_only||!rule||!['docker_service','swarm_restart'].includes(rule.type)||rule.service_name!=='*')return;
  const s={id:rule.id,user:getActiveUserId(),items:[],index:0,names:new Set(),mode:'fixed',loading:false,saving:false,drafts:new Map()};
  monitorAlertsBaselineState=s;
  opsModal('mo-monitor-baseline','检测服务基准','<div id="ma-baseline-body" class="ma-baseline"></div>',
    '<button type="button" class="btn btn-g" onclick="closeMo(\'mo-monitor-baseline\')">关闭</button>');
  await monitorAlertsLoadBaseline(s);
}
function monitorAlertsBaselineSelect(s,index){
  if(!monitorAlertsBaselineLive(s)||s.saving)return;
  const old=s.items[s.index];
  if(old)s.drafts.set(old.scope,{revision:old.revision,names:new Set(s.names),mode:s.mode});
  s.index=Number(index)||0;
  const item=s.items[s.index],draft=s.drafts.get(item?.scope);
  s.names=new Set(draft&&draft.revision===item?.revision?draft.names:(item?.baseline||[]).map(String));
  s.mode=draft&&draft.revision===item?.revision?draft.mode:item?.mode==='auto'?'auto':'fixed';
}
async function monitorAlertsLoadBaseline(s=monitorAlertsBaselineState){
  if(!monitorAlertsBaselineLive(s)||s.loading||s.saving)return;
  s.loading=true;
  const old=s.items[s.index];
  monitorAlertsPaintBaseline(s);
  try{
    const r=await cdpApiCall('get_node_service_baselines',s.id,s.user);
    if(!monitorAlertsBaselineLive(s))return;
    if(!r?.ok)throw new Error(r?.error||'读取基准失败');
    if(old)s.drafts.set(old.scope,{revision:old.revision,names:new Set(s.names),mode:s.mode});
    s.items=Array.isArray(r.items)?r.items:[];
    const index=s.items.findIndex(item=>item.scope===old?.scope);
    const item=s.items[index>=0?index:0],draft=s.drafts.get(item?.scope);
    if(draft&&draft.revision!==item?.revision)toast('warn','基准已变更','已载入最新基准，请重新检查选择');
    s.index=index>=0?index:0;
    s.names=new Set(draft&&draft.revision===item?.revision?draft.names:(item?.baseline||[]).map(String));
    s.mode=draft&&draft.revision===item?.revision?draft.mode:item?.mode==='auto'?'auto':'fixed';
  }catch(e){if(monitorAlertsBaselineLive(s)){s.items=[];s.index=0;s.names=new Set();toast('err','读取基准失败','请刷新缓存对比后重试')}}
  finally{if(monitorAlertsBaselineLive(s)){s.loading=false;monitorAlertsPaintBaseline(s)}}
}
function monitorAlertsBaselineChange(index){
  const s=monitorAlertsBaselineState;
  if(!monitorAlertsBaselineLive(s)||s.loading||s.saving)return;
  monitorAlertsBaselineSelect(s,index);monitorAlertsPaintBaseline(s);
}
function monitorAlertsBaselineNames(s){
  const item=s.items[s.index];
  return [...new Set([...(item?.baseline||[]),...(item?.excluded||[]),...(item?.current||[]).map(row=>String(row.name)),...s.names])].sort();
}
function monitorAlertsBaselineAction(action,value){
  const s=monitorAlertsBaselineState;
  if(!monitorAlertsBaselineLive(s)||s.loading||s.saving)return;
  const item=s.items[s.index];if(!item)return;
  if(action==='mode'){
    s.mode=value==='auto'?'auto':'fixed';
    if(s.mode==='auto')s.names=new Set(item.automatic||item.baseline);
  }
  if(action==='toggle'){
    if(s.names.has(value))s.names.delete(value);
    else{
      s.names.add(value);
      if(!item.automatic?.includes(value))s.mode='fixed';
    }
  }
  if(action==='remove')s.names.delete(String(value));
  if(action==='current'&&item.available){s.names=new Set((item.current||[]).map(row=>String(row.name)));s.mode='fixed'}
  if(action==='add'){
    const name=String(document.getElementById('ma-baseline-add')?.value||'').trim();
    if(!name)return;
    if(!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$/.test(name)){toast('warn','名称格式无效','仅允许字母、数字、点、横线和下划线');return}
    s.names.add(name);s.mode='fixed';
  }
  monitorAlertsPaintBaseline(s);
}
function monitorAlertsBaselineIndex(action,index){
  const s=monitorAlertsBaselineState;if(!monitorAlertsBaselineLive(s))return;
  const name=monitorAlertsBaselineNames(s)[index];
  if(name!==undefined)monitorAlertsBaselineAction(action,name);
}
function monitorAlertsPaintBaseline(s){
  if(!monitorAlertsBaselineLive(s))return;
  const host=document.getElementById('ma-baseline-body');if(!host)return;
  const item=s.items[s.index],busy=s.loading||s.saving,disabled=busy?'disabled':'';
  const current=new Map((item?.current||[]).map(row=>[String(row.name),row]));
  const original=new Set((item?.baseline||[]).map(String));
  host.innerHTML=`
    <div class="ma-baseline-tools"><label>机器 / 集群 <select class="fs" ${disabled} onchange="monitorAlertsBaselineChange(this.value)">${s.items.map((row,i)=>`<option value="${i}" ${i===s.index?'selected':''}>${escH(row.label||row.scope)}</option>`).join('')}</select></label>
    <button class="btn btn-g" type="button" ${disabled} onclick="monitorAlertsLoadBaseline()">刷新缓存对比</button></div>
    ${busy?`<p class="ops-muted">${s.saving?'正在保存…':'正在读取缓存…'}</p>`:''}
    ${item?`
    <p class="ops-muted">${item.available?'当前缓存可用':escH(item.reason||'当前缓存不可用')}${item.kind==='swarm_restart'&&s.mode==='auto'?(item.sampled?' · 仅对比本机采样记录':' · 等待本机首次有效采样建立基准'):''}</p>
    <div class="ma-baseline-tools"><button class="btn btn-g" type="button" ${busy||!item.available?'disabled':''} onclick="monitorAlertsBaselineAction('current')">按当前列表勾选</button>
    <button class="btn btn-g" type="button" ${disabled} onclick="monitorAlertsBaselineAction('mode','auto')">恢复自动基准</button></div>
    <p class="ma-baseline-note">${s.mode==='auto'?'自动跟踪新增对象。取消勾选可单独排除，恢复自动基准将清除排除名单。':'固定范围只监控所选名称，后续新增对象不会自动加入。'}</p>
    <div class="ma-baseline-list">${monitorAlertsBaselineNames(s).map((name,i)=>{
      const row=current.get(name),missing=item.available&&original.has(name)&&!row,added=item.available&&!!row&&!original.has(name);
      const excluded=s.mode==='auto'&&!s.names.has(name)&&item.automatic?.includes(name);
      const tags=[excluded?'已排除':missing?'缺失':added?'新增':'',row&&row.healthy===false?'异常':''].filter(Boolean);
      return `<div class="ma-baseline-row"><label><input type="checkbox" ${s.names.has(name)?'checked':''} ${disabled} onchange="monitorAlertsBaselineIndex('toggle',${i})"><span>${escH(name)}</span></label><small>${escH([...tags,row?.status||''].filter(Boolean).join(' · '))}</small>
      <button type="button" class="btn btn-g btn-xs" ${busy||!s.names.has(name)?'disabled':''} onclick="monitorAlertsBaselineIndex('remove',${i})">仅移除此项</button></div>`;
    }).join('')||'<p class="ops-muted">暂无对象</p>'}</div>
    <div class="ma-baseline-tools"><input class="fi" id="ma-baseline-add" placeholder="手动输入名称" ${disabled}><button class="btn btn-g" ${disabled} onclick="monitorAlertsBaselineAction('add')">添加</button></div>
    <div class="ma-baseline-tools"><button class="btn btn-p" ${busy?'disabled':''} onclick="monitorAlertsSaveBaseline()">保存${s.mode==='auto'?'自动基准':'固定范围'}</button></div>`:'<p class="ops-muted">暂无可检测范围</p>'}
  `;
}
async function monitorAlertsSaveBaseline(){
  const s=monitorAlertsBaselineState;
  if(!monitorAlertsBaselineLive(s)||s.loading||s.saving||monitorAlertsState.saving)return;
  const item=s.items[s.index];if(!item)return;
  const target=String(item.label||item.scope),count=s.names.size;
  const excluded=(item.automatic||[]).filter(name=>!s.names.has(name));
  const message=s.mode==='auto'?('目标 '+target+'，按自动学习的历史名单检测 '+count+' 项，排除 '+excluded.length+' 项。是否保存？'):('目标 '+target+'，固定 '+count+' 项。后续新增对象不会自动加入，是否保存？');
  if(!await cdpConfirm(message,{title:'保存服务基准'}))return;
  if(!monitorAlertsBaselineLive(s)||s.items[s.index]!==item||s.saving||monitorAlertsState.saving)return;
  s.saving=true;monitorAlertsState.saving=true;monitorAlertsState.writeVersion++;
  monitorAlertsPaintBaseline(s);
  try{
    const r=await cdpApiCall('save_node_monitor',{service_baseline_edit:{rule_id:s.id,scope:item.scope,revision:item.revision,mode:s.mode,names:[...s.names],excluded}},false,s.user);
    if(s.user!==getActiveUserId())return;
    if(!r?.ok||!r.node_alerts)throw new Error(r?.error||'保存失败');
    CFG.ops_monitor.node_alerts=r.node_alerts;
    if(monitorAlertsBaselineLive(s)){closeMo('mo-monitor-baseline');monitorAlertsBaselineState=null;monitorAlertsRenderAll();toast('ok','服务基准已保存','')}
  }catch(e){if(monitorAlertsBaselineLive(s))toast('err','保存基准失败',String(e))}
  finally{monitorAlertsState.saving=false;monitorAlertsState.writeVersion++;if(monitorAlertsBaselineLive(s)){s.saving=false;monitorAlertsPaintBaseline(s)}}
}
