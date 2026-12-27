(function(){
'use strict';
var state={region:'',rows:new Map(),request:0,detail:0,mode:'list',machine:null,signature:'',user:'',drawer:null};
function el(id){return document.getElementById(id)}
function esc(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function page(){return el('page-swarm')}
function regionName(key){return CFG.regions&&CFG.regions[key]&&CFG.regions[key].name||key}
function managers(){
  return swOpsManagers('').filter(function(m){return !!m.region&&!!m.role});
}
function key(m){return JSON.stringify([m.region,m.role])}
function fleetActive(){return !!(page()&&page().classList.contains('active')&&state.mode==='list'&&page().classList.contains('sf-list-open'))}
function countInfo(row){
  var snap=row&&row.swarm&&row.swarm.snapshot;
  if(!snap||!snap.ok||!snap.active)return {tone:'muted',label:'待采集',nodes:'—',services:'—',replicas:'—'};
  var nodes=Array.isArray(snap.nodes)?snap.nodes:[],svcs=Array.isArray(snap.services)?snap.services:[];
  var ready=nodes.filter(function(n){return String(n.status||'').toLowerCase()==='ready'}).length;
  var running=0,desired=0,unknown=false,unhealthy=false;
  svcs.forEach(function(s){
    var m=String(s.replicas||'').match(/^\s*(\d+)\s*\/\s*(\d+)/);
    if(!m){unknown=true;return}
    running+=Number(m[1]);desired+=Number(m[2]);
    if(Number(m[1])<Number(m[2]))unhealthy=true;
  });
  var active=String(snap.state||'active').toLowerCase()==='active';
  var bad=!active||ready!==nodes.length||unhealthy;
  return {tone:bad?'warn':'ok',label:bad?'异常':'正常',nodes:ready+' / '+nodes.length,services:String(svcs.length),replicas:unknown?'—':running+' / '+desired};
}
function ensure(){
  var p=page();if(!p)return null;
  var list=el('swarm-fleet');
  if(!list){
    list=document.createElement('section');list.id='swarm-fleet';list.className='sf-fleet';
    list.innerHTML='<div class="sf-head"><h2>Swarm 集群</h2><div class="sf-tools"><label>大区 <select id="sf-region"></select></label><button type="button" class="sf-refresh" id="sf-refresh">刷新</button></div></div><div class="sf-table-wrap"><table class="sf-table"><thead><tr><th>Manager / IP</th><th>大区</th><th>集群类型</th><th>Swarm 状态</th><th>节点就绪</th><th>服务</th><th>运行副本</th><th>操作</th></tr></thead><tbody id="sf-rows"></tbody></table></div><div class="sf-foot" id="sf-foot" aria-live="polite"></div>';
    p.insertBefore(list,p.firstChild);
    el('sf-region').addEventListener('change',function(e){state.region=e.target.value;paint()});
    el('sf-refresh').addEventListener('click',function(){read(true)});
    list.addEventListener('click',function(e){
      var button=e.target.closest('button[data-sf-action]');
      if(!button)return;
      var m=managers().find(function(item){return item.id===button.dataset.id});
      if(m)open(m.region,m.role,button.dataset.sfAction);
    });
    var back=document.createElement('div');back.className='sf-detail-bar';back.id='sf-detail-bar';
    back.innerHTML='<button type="button" id="sf-back">‹ 返回集群列表</button><span id="sf-detail-name"></span>';
    p.insertBefore(back,p.firstChild);
    el('sf-back').addEventListener('click',function(){render()});
  }
  return list;
}
function paint(){
  if(!ensure())return; if(state.user!==opsUser()){state.user=opsUser();state.rows=new Map();state.signature='';state.error=''}
  var all=managers(),regions=[...new Set(all.map(function(m){return m.region}))];
  if(state.region&&!regions.includes(state.region))state.region='';
  var select=el('sf-region'),options='<option value="">全部大区</option>'+regions.map(function(r){return '<option value="'+esc(r)+'">'+esc(regionName(r))+'</option>'}).join('');
  if(select.innerHTML!==options)select.innerHTML=options;
  select.value=state.region;
  var filtered=all.filter(function(m){return !state.region||m.region===state.region});
  var html=filtered.map(function(m){
    var row=state.rows.get(key(m)),info=countInfo(row);
    var stand=m.deploy_role==='standalone_swarm'||m.role==='standalone_swarm';
    return '<tr><td><strong>'+esc(m.name||m.role)+'</strong><small>'+esc(m.ip||'—')+'</small></td><td>'+esc(regionName(m.region))+'</td><td>'+ (stand?'独立 Swarm':'Manager')+'</td><td><span class="sf-pill '+info.tone+'">'+esc(info.label)+'</span></td><td>'+info.nodes+'</td><td>'+info.services+'</td><td>'+info.replicas+'</td><td class="sf-actions"><button type="button" data-sf-action="cluster" data-id="'+esc(m.id)+'">集群详情</button><button type="button" data-sf-action="services" data-id="'+esc(m.id)+'">服务</button></td></tr>';
  }).join('')||'<tr><td colspan="8" class="sf-empty">暂无 Swarm Manager</td></tr>';
  if(state.signature!==html){el('sf-rows').innerHTML=html;state.signature=html}
  el('sf-foot').textContent=filtered.length+' 个 Manager · '+(state.error||'使用已采集的集群数据');
}
async function read(manual){
  var ticket=++state.request,all=managers(),user=opsUser();
  if(manual&&el('sf-refresh'))el('sf-refresh').disabled=true;
  try{
    var next=new Map();
    for(var i=0;i<all.length;i+=400){
      var rows=await opsReadMachinePool(all.slice(i,i+400).map(function(m){return {region:m.region,role:m.role}}),true);
      rows.forEach(function(v,k){next.set(k,v)});
    }
    if(ticket!==state.request||user!==opsUser()||state.mode!=='list')return;
    state.rows=next;state.error='';
  }catch(e){
    if(ticket!==state.request||user!==opsUser())return;
    state.error='缓存读取失败 · '+String(e.message||e);
  }finally{
    if(ticket===state.request&&el('sf-refresh'))el('sf-refresh').disabled=false;
    if(state.mode==='list'&&ticket===state.request)paint();
  }
}
function render(){
  if(state.drawer){if(drawerValid(state.drawer.machine))return false;drawerClose()}
  if(!ensure())return; if(state.user!==opsUser()){state.user=opsUser();state.rows=new Map();state.signature='';state.error=''}
  state.mode='list';state.detail++;state.machine=null;state.request++;
  page().classList.add('sf-list-open');page().classList.remove('sf-detail-open');
  if(typeof swOpsStopPoll==='function')swOpsStopPoll();
  paint();read(false);
}
function drawerValid(m){
  var target=typeof window.serverDrawerTarget==='function'?window.serverDrawerTarget():null;
  return !!(m&&page()?.classList.contains('active')&&target?.view==='swarm'&&target.key==='m:'+m.id);
}
function drawerClose(){
  var saved=state.drawer;if(!saved)return false;
  state.detail++;state.request++;
  if(typeof swOpsStopPoll==='function')swOpsStopPoll();
  if(typeof swOpsStopClock==='function')swOpsStopClock();
  var seq=Math.max(Number(swOpsState.connectSeq)||0,Number(saved.sw.connectSeq)||0)+1;
  Object.assign(swOpsState,saved.sw,{connectSeq:seq,connecting:false,busy:false,snapshotBusy:false,
    statsBusy:false,pollTimer:null,clockTimer:null,statsQueued:null});
  state.mode=saved.mode;state.machine=saved.previousMachine;state.drawer=null;
  var p=page();
  if(p){
    p.classList.remove('sf-drawer-open','sf-list-open','sf-detail-open');
    if(saved.listClass)p.classList.add('sf-list-open');
    if(saved.detailClass)p.classList.add('sf-detail-open');
  }
  var refresh=el('sw-refresh-btn');if(refresh)refresh.onclick=saved.refresh;
  return true;
}
function drawerOpen(region,role){
  var m=managers().find(function(x){return x.region===region&&(x.role===role||x.id===role)});
  if(!drawerValid(m))return Promise.resolve(false);
  if(state.drawer&&state.drawer.machine.id!==m.id)drawerClose();
  if(!state.drawer){
    if(typeof swOpsStopPoll==='function')swOpsStopPoll();
    if(typeof swOpsStopClock==='function')swOpsStopClock();
    var p=page();
    state.drawer={machine:m,sw:Object.assign({},swOpsState),mode:state.mode,previousMachine:state.machine,
      listClass:p.classList.contains('sf-list-open'),detailClass:p.classList.contains('sf-detail-open'),
      refresh:el('sw-refresh-btn')?.onclick||null};
  }
  return open(m.region,m.role,'cluster',true);
}
async function open(region,role,view,drawer=false){
  var m=managers().find(function(x){return x.region===region&&(x.role===role||x.id===role)});
  if(!m)return false;
  if(drawer){if(!state.drawer||state.drawer.machine.id!==m.id||!drawerValid(m))return false}
  else{
    if(state.drawer)return false;
    if(!page()?.classList.contains('active')&&typeof nav==='function')nav('swarm');
  }
  if(!ensure())return false;
  var ticket=++state.detail,user=opsUser();
  var current=function(){return ticket===state.detail&&state.mode==='detail'&&user===opsUser()&&
    page()?.classList.contains('active')&&(!drawer||state.drawer?.machine.id===m.id&&drawerValid(m))};
  state.mode='detail';state.machine=m;state.request++;
  page().classList.remove('sf-list-open');page().classList.add('sf-detail-open');
  if(drawer)page().classList.add('sf-drawer-open');
  el('sf-detail-name').textContent=regionName(m.region)+' · '+(m.name||m.role)+' · '+(m.ip||'');
  if(typeof swOpsStopPoll==='function')swOpsStopPoll();
  var s=swOpsState;
  s.connectSeq++;s.region=m.region;s.managerId=m.id;s.detectedManagerId=m.id;s.tabId=null;
  s.connecting=false;s.snap=null;s.snapTs=0;s.statsTs=0;s.nodeStats={};s.nodeStatsScope='';
  s.serviceUsage=null;s.serviceUsageDetail='';s.selSvc='';s.selNodeId='';s.filterNodeId='';s.cellNodeId='';
  s.identByMach={};s.identIndex={};s.bindMap={};s.lastErr='';s.connErr='';
  s.view=view==='services'?'workload':view==='net'?'net':'cluster';s.wlTab='services';s.clusterTab='topo';s.verifiedAt=0;
  var cached=state.rows.get(key(m));
  if(cached?.swarm?.snapshot?.ok){
    s.snap=cached.swarm.snapshot;s.snapTs=Number(cached.swarm.collected_at)*1000||0;
  }
  swOpsShowConnErr('');swOpsFillSelectors();swOpsRenderBody(); var refresh=el('sw-refresh-btn');if(refresh)refresh.onclick=function(){
    return open(m.region,m.role,s.view==='workload'?'services':s.view==='net'?'net':'cluster',drawer);
  };
  // Opening a row explicitly connects only its selected Manager, never other nodes.
  try{
    var tabId=await opsEnsureNode({kind:'machine',id:m.id},false,{lane:'swarm',retry:true});
    if(!current())return false;
    var tab=opsLookupTab(tabId);
    if(!tab?.connected)throw Error('Manager 连接失败');
    s.tabId=tab.id;s.lastConnOk=true;
    var snap=await cdpApiCall('ssh_swarm_snapshot',tab.connId||tab.id,swOpsLiveCfg(tab.id));
    if(!current())return false;
    if(!snap?.ok||!snap.active||snap.local?.control===false)throw Error(snap?.error||'未检测到活跃的 Swarm Manager');
    s.snap=snap;s.snapTs=Number(snap.collected_at)*1000||Date.now();s.verifiedAt=s.snapTs;
    s.signature=opsSwarmSignature(snap);s.snapshotMs=Number(snap.duration_ms)||0;
    swOpsRebuildBindMap(snap.nodes||[],m.region);
    swOpsShowConnErr('');swOpsFillSelectors();swOpsRenderBody();
    await cachedStats();
  }catch(e){
    if(current()){s.lastErr=String(e.message||e);swOpsShowConnErr(s.lastErr);swOpsRenderBody()}
  }
  return true;
}
async function cachedStats(){
  if(state.drawer&&!drawerValid(state.drawer.machine))return;
  var ticket=state.detail,s=swOpsState,scope=opsSwarmScope(),nodes=s.snap?.nodes||[];
  var targets=new Map();
  nodes.forEach(function(n){
    var m=n.id===s.snap?.local?.node_id?state.machine:swOpsMatchNode(n,s.region);
    if(m)targets.set(m.id,{machine:m,node:n});
  });
  if(!targets.size)return;
  try{
    var rows=await opsReadMachinePool([...targets.values()].map(function(t){return {region:t.machine.region,role:t.machine.role}}),true);
    if(ticket!==state.detail||state.mode!=='detail'||scope!==opsSwarmScope()||
      state.drawer&&!drawerValid(state.drawer.machine))return;
    var byTask=new Map(),oldest=Infinity;
    targets.forEach(function(t,id){
      var row=rows.get(key(t.machine)),stats=row&&row.stats;
      if(row?.state==='ok'&&stats){
        var mt=Number(stats.mem_total),dt=Number(stats.disk_total),ts=Number(row.sampled_at)*1000||0;
        s.nodeStats[id]={...stats,mem_pct:mt?stats.mem_used*100/mt:0,disk_pct:dt?stats.disk_used*100/dt:parseFloat(stats.disk_pct),ts:ts,source:'redis',error:'',retryAt:0};
        if(ts)oldest=Math.min(oldest,ts);
      }
      var usage=row?.swarm?.usage;
      if(usage?.node_id===t.node.id)(usage.tasks||[]).forEach(function(task){
        var bytes=Number(task.memory_bytes);
        if(task.task_id&&Number.isFinite(bytes)&&bytes>=0)byTask.set(String(task.task_id),{service:task.service,memory_bytes:bytes,nodeId:t.node.id});
      });
    });
    s.nodeStatsScope=scope;s.statsTs=Number.isFinite(oldest)?oldest:0;
    s.serviceUsage={scope:swOpsServiceUsageScope(),targetKey:'',loading:false,nextAt:0,byTask:byTask,issues:new Map()};
    swOpsRenderBody();
  }catch(_){}
}
window.renderSwarmFleet=render;
window.swarmFleetActive=fleetActive;
window.openSwarmMachine=open;
window.swarmDrawerOpen=drawerOpen;
window.swarmDrawerClose=drawerClose;
// Route older shortcuts through the selected Manager instead of the multi-node discovery flow.
var legacyConnect=window.swOpsAutoConnect;
if(typeof legacyConnect==='function')window.swOpsAutoConnect=function(){
  if(page()?.classList.contains('active')&&(page().classList.contains('sf-list-open')||page().classList.contains('sf-detail-open'))){
    var m=managers().find(function(x){return x.id===swOpsState.managerId});
    if(state.drawer)return drawerOpen(state.drawer.machine.region,state.drawer.machine.role);
    return m?open(m.region,m.role,swOpsState.view==='workload'?'services':'cluster'):Promise.resolve(false);
  }
  return legacyConnect.apply(this,arguments);
};
if(typeof window.dkOpsOpenSwarm==='function')window.dkOpsOpenSwarm=function(){
  var machine=opsTargetTab(monRtState.dkTabId)?.machine;
  nav('swarm');
  if(machine){state.region=machine.region;paint()}
};
// Legacy view switches must never fall back to connecting every node for metrics.
var legacyStats=window.swOpsRefreshNodeStats;
if(typeof legacyStats==='function')window.swOpsRefreshNodeStats=function(){
  return state.mode==='detail'&&page()?.classList.contains('sf-detail-open')?cachedStats():legacyStats.apply(this,arguments);
};
})();

