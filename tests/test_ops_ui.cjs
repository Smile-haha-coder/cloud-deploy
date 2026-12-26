'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.resolve(__dirname,'..'),source=fs.readFileSync(path.join(root,'frontend', 'ops_ui.js'),'utf8'),app=fs.readFileSync(path.join(root,'frontend', 'index.html'),'utf8');
function run(context={}){vm.createContext(context);vm.runInContext(source,context);return context}
function declared(name){const start=app.indexOf('function '+name+'(');return app.slice(app.slice(start-6,start)==='async '?start-6:start,app.indexOf('\n}',start)+2)}

test('CPU evidence distinguishes simultaneous, missing and legacy process samples',()=>{
  const c=run({escH:String,fmtCn:d=>String(d.getTime()/1000)});
  const node={sampled_at:1002,cpu_top:[{name:'worker',pid:7,cpu:1900,host_cpu:95,container_name:'orders'}]};
  assert.match(c.monitorAlertsCpuProcesses(node,true),/旧版/);
  node.cpu_sample={seconds:2,status:'partial',exited:1};
  const html=c.monitorAlertsCpuProcesses(node,true);
  assert.match(html,/1000 至 1002/);
  assert.match(html,/1 个进程/);
  assert.match(html,/orders[\s\S]*1900% · 整机 95%/);
  node.cpu_sample.status='unavailable';
  assert.doesNotMatch(c.monitorAlertsCpuProcesses(node,true),/worker|orders/);
});
test('alert history loads group headers before individual records',async()=>{
  const calls=[],list={innerHTML:'',scrollTop:0,firstElementChild:null},note={textContent:''},pager={};
  const groups=[{key:'cn',name:'中国',count:2,latest_at:'10:30',latest_level:'critical',latest_event:'磁盘达到阈值'}];
  const c=run({
    escH:value=>String(value??''),getActiveUserId:()=>'viewer',opsmonAlertLevel:value=>value||'normal',
    opsmonAlertLevelLabel:()=>'紧急告警',workspaceIcon:()=>'',replaceListHtml:(host,html)=>{host.innerHTML=html},
    document:{getElementById:id=>id==='ma-history-mode'?{value:'history_groups'}:id==='ma-history-list'?list:id==='ma-history-note'?note:id==='ma-history-pagination'?pager:null},
    opsmonApi:async(...args)=>{calls.push(args);return {ok:true,items:groups,total:1,pages:1}},
  });
  await c.monitorAlertsLoadHistory();
  assert.equal(calls[0][0],'list_ops_alert_records');
  assert.equal(calls[0][4].mode,'history_groups');
  assert.equal(calls.length,1);
  assert.match(list.innerHTML,/<details[^>]+data-group="cn"/);
  assert.match(list.innerHTML,/2 条 · 最近 10:30/);
  assert.match(list.innerHTML,/紧急告警[\s\S]*data-level="critical"[\s\S]*aria-label="告警"[\s\S]*磁盘达到阈值/);
  assert.match(note.textContent,/1 个分组/);
});
test('alert history expands separate records and opens the archived detail on demand',async()=>{
  const calls=[],body={innerHTML:'',firstElementChild:null,isConnected:true};
  const panel={open:true,isConnected:true,dataset:{group:'cn'},querySelector:()=>body};
  const modal={querySelector:selector=>selector==='.ops-dialog-body'?body:{insertAdjacentHTML(){}},
    classList:{contains:()=>true}};
  const escH=value=>String(value??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;');
  const event={id:'alert-1',name:'CPU 告警',event:'CPU 超阈值',group:'中国',
    status:'alert',metric:'CPU 使用率',value:'93%',threshold:'70%',count:1,at:'2026/12/11 15:50:02',
    machines:[{role:'worker1',stats:{cpu:93,mem_used:200,mem_total:400,disk_pct:80}}]};
  const c=run({escH,getActiveUserId:()=> 'viewer',opsmonAlertLevel:()=> 'critical',
    opsmonAlertLevelLabel:()=> '紧急告警',fmtCn:()=> '15:50:02',monFmtBytes:bytes=>bytes+' B/s',
    monitorAlertsActionBaseUrl:()=>'',canAct:()=>false,URL,opsModal:()=>modal,workspaceIcon:()=>'',
    opsmonApi:async(...args)=>{
      calls.push(args);
      return args[0]==='list_ops_alert_records'?{ok:true,items:[event,{...event,id:'alert-2',value:'97%'}],pages:1}:
        {ok:true,item:event,snapshot:{event,nodes:[{region:'CN',role:'worker1',
          stats:{cpu:93,mem_total:400,mem_used:200,net_rx_rate:125000,
            interfaces:[{name:'eth0',rx_rate:125000,tx_rate:10000,speed_mbps:100}]},
          deleted_open:{allocated_kb:2048,file_count:1,partial:true},
          cpu_top:[{pid:1,name:'<unsafe>',docker_association:'none'}],containers:[{Names:'cloud-app',State:'running'}],
          container_stats:[{Name:'cloud-app',MemUsage:'100KiB / 400KiB',MemPerc:'25%'}],
          procs:[{pid:2,name:'java',workload:'api.jar',cpu:93,mem:21,rss_kb:2048,container_name:'cloud-app'}]}]}};
    }});
  await c.monitorAlertsLoadGroupHistory(panel);
  assert.match(body.innerHTML,/data-id="alert-1"[^>]*onclick="monitorAlertsOpenSnapshot/);
  assert.match(body.innerHTML,/data-id="alert-2"[^>]*onclick="monitorAlertsOpenSnapshot/);
  assert.match(body.innerHTML,/告警与触发值[\s\S]*受影响机器/);
  assert.match(body.innerHTML,/<time>2026\/12\/11 15:50:02<\/time>[\s\S]*?ma-level-status[\s\S]*?CPU 超阈值/);
  assert.doesNotMatch(body.innerHTML,/monitorAlertsDeleteRecord/);
  c.canAct=()=>true;
  assert.doesNotMatch(c.monitorAlertsHistoryRecordHtml(event),/monitorAlertsDeleteRecord/);
  c.canAct=()=>false;
  assert.match(body.innerHTML,/worker1/);
  await c.monitorAlertsLoadGroupHistory(panel);
  assert.equal(calls.length,1);
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0])),['list_ops_alert_records',1,15,'',{mode:'history',group:'cn'}]);
  // Supply the modal at the browser boundary. The actual code still fetches
  // the immutable archive, renders escaped text, and never asks for SSH.
  c.opsModal=()=>modal;
  await c.monitorAlertsOpenSnapshot(event.id);
  assert.deepEqual(calls[1],['get_ops_alert_record','alert-1']);
  assert.match(body.innerHTML,/CPU 占用排行/);
  assert.match(body.innerHTML,/<h2>CPU 超阈值<\/h2>[\s\S]*<dd>93%<\/dd>[\s\S]*<dd>70%<\/dd>/);
  assert.match(body.innerHTML,/data-trigger="true"><dt>CPU<\/dt>/);
  assert.match(body.innerHTML,/data-ma-snapshot-panel="deliveries"[^>]+hidden/);
  assert.match(body.innerHTML,/api\.jar · java · PID 2<\/td><td>cloud-app<\/td><td>21%<\/td><td>2 MB/);
  assert.match(body.innerHTML,/<\/td><td>-<\/td>/);
  assert.match(body.innerHTML,/200 KB \/ 400 KB/);
  assert.doesNotMatch(body.innerHTML,/可用 \/ 速率/);
  assert.match(body.innerHTML,/Docker 容器/);
  assert.match(body.innerHTML,/网卡带宽明细/);
  assert.match(body.innerHTML,/已删除但仍被进程持有的文件：2 MB/);
  assert.match(body.innerHTML,/容器内存%.*系统占比%/s);
  assert.match(body.innerHTML,/100KiB \/ 400KiB/);
  assert.match(body.innerHTML,/50%/);
  assert.match(body.innerHTML,/&lt;unsafe>/);
  assert.doesNotMatch(body.innerHTML,/<unsafe>/);
});
test('group machine selection reloads page one and retains the selected machine in the record preview',async()=>{
  const calls=[],body={innerHTML:'',firstElementChild:null,isConnected:true};
  const group={dataset:{group:'cn'},querySelector:()=>body};
  const target='["CN","pass"]';
  const first={region:'CN',role:'worker1',node:'Worker 1'},selected={region:'CN',role:'pass',node:'Pass'};
  const machines=Array.from({length:6},(_,index)=>({key:`worker-${index+1}`,label:`Worker ${index+1}`})).concat({key:target,label:'Pass'});
  const c=run({escH:value=>String(value??'').replace(/"/g,'&quot;'),getActiveUserId:()=>'viewer',
    opsmonAlertLevel:()=> 'critical',opsmonAlertLevelLabel:()=> '紧急告警',workspaceIcon:name=>`<svg data-icon="${name}"></svg>`,
    opsmonApi:async(...args)=>{calls.push(args);return {ok:true,pages:1,total:1,machines,
      items:[{id:'r',event:'CPU 超阈值',status:'recovered',machines:[first,selected]}]}}});
  await c.monitorAlertsLoadGroupHistory(group);
  assert.match(body.innerHTML,/筛选机器/);
  assert.match(body.innerHTML,/data-expanded="false"[\s\S]*7 台[\s\S]*aria-expanded="false"[\s\S]*?展开[\s\S]*data-machine-key=""[^>]*>全部<\/button>[\s\S]*ma-machine-grid/);
  const filter={dataset:{expanded:'false'}};
  const toggle={closest:selector=>selector==='.ma-record-group'?group:filter,setAttribute(){}};
  c.monitorAlertsToggleMachineChoices(toggle);
  assert.equal(group.dataset.machinesExpanded,'true');
  assert.equal(toggle.textContent,'收起');
  assert.equal(calls.length,1);
  c.monitorAlertsFilterHistory({dataset:{machineKey:target},closest:()=>group});
  await c.monitorAlertsLoadGroupHistory(group);
  assert.equal(calls.length,2);
  assert.equal(calls[1][1],1);
  assert.equal(calls[1][4].machine,target);
  assert.match(body.innerHTML,/data-expanded="true"[\s\S]*aria-pressed="true" data-machine-key="\[&quot;CN&quot;,&quot;pass&quot;\]"/);
  assert.match(body.innerHTML,/CN \/ Pass[\s\S]*CN \/ Worker 1/);
  assert.match(body.innerHTML,/紧急告警[\s\S]*aria-label="已恢复"[^>]*><svg data-icon="check"/);
  c.monitorAlertsFilterHistory({dataset:{machineKey:''},closest:()=>group});
  await c.monitorAlertsLoadGroupHistory(group);
  assert.match(body.innerHTML,/aria-pressed="true" data-machine-key=""[^>]*>全部<\/button>/);
  const recent=c.dsRecentAlertsHtml({items:[{id:'r',event:'CPU 超阈值',machines:[selected]}]});
  assert.match(recent,/最近告警[\s\S]*全部告警[\s\S]*CPU 超阈值/);
  assert.doesNotMatch(recent,/ma-alert-chip/);
});
test('alert analysis loads on demand with only the record id and renders gaps',async()=>{
  const calls=[],panel={dataset:{maSnapshotPanel:'analysis'},isConnected:true,innerHTML:''};
  const resources={dataset:{maSnapshotPanel:'resources'}};
  const button={dataset:{maSnapshotView:'analysis',id:'alert-1'},setAttribute(){},closest:()=>root};
  const root={querySelector:()=>panel,querySelectorAll:selector=>selector.includes('view')?[button]:[panel,resources]};
  const c=run({escH:value=>String(value??'').replace(/</g,'&lt;'),getActiveUserId:()=>'viewer',fmtCn:()=> '20:00',
    opsmonApi:async(...args)=>{
      calls.push(args);
      return {ok:true,analysis:{minutes:30,has_nodes:true,history_status:'available',
        pipelines:[{title:'CPU 异常',nodes:[{facts:[{label:'CPU 峰值',value:'97%',source:'归档采样'}],gaps:['进程排行']},
          {facts:[{label:'CPU 峰值',value:'92%',source:'归档采样'}],gaps:[]}]}],metrics:['cpu'],
        machines:[{region:'CN',node:'p2p',ip:'10.1.0.1',points:[{at:600,cpu_peak:97},{at:780,cpu:84}]},
          {region:'CN',node:'worker2',ip:'10.1.0.2',points:[]}]}};
    }});
  await c.monitorAlertsSelectSnapshotView(button);
  await c.monitorAlertsSelectSnapshotView(button);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[['get_ops_alert_record','alert-1',{mode:'analysis'}]]);
  assert.equal(resources.hidden,true);
  assert.equal(panel.hidden,false);
  assert.match(panel.innerHTML,/CPU 峰值/);
  assert.match(panel.innerHTML,/待核实 · 进程排行/);
  assert.match(panel.innerHTML,/中间 2 分钟无归档数据/);
  assert.match(panel.innerHTML,/84% <small>均值/);
  const machines=[...panel.innerHTML.matchAll(/<article class="ma-snapshot-node ma-analysis-machine">([\s\S]*?)<\/article>/g)];
  assert.equal(machines.length,2);
  assert.match(machines[0][1],/10\.1\.0\.1[\s\S]*97%/);
  assert.match(machines[1][1],/10\.1\.0\.2[\s\S]*92%/);
  assert.doesNotMatch(panel.innerHTML,/<th[^>]*>(内存|根分区)<\/th>/);
});
test('deleting a list record waits for confirmation and refreshes the grouped archive',async()=>{
  const calls=[];
  let confirm=false;
  const c=run({getActiveUserId:()=>'viewer',cdpConfirm:async()=>confirm,document:{getElementById:()=>null},
    opsmonApi:async(...args)=>{calls.push(args);return {ok:true}},toast(){}});
  c.monitorAlertsLoadHistory=async()=>calls.push(['refresh']);
  await c.monitorAlertsDeleteRecord('alert-1');
  assert.deepEqual(calls,[]);
  confirm=true;
  await c.monitorAlertsDeleteRecord('alert-1');
  assert.deepEqual(calls,[['delete_ops_alert_record','alert-1'],['refresh']]);
});
test('node monitor opens the requested node and starts its first refresh',()=>{
  const calls=[], remembered=[], interval={value:''};
  const c=vm.createContext({
    monRtState:{nmTabId:'m:na:worker2',intervalMs:0},
    monTabs:{terminal:{machineId:'na:manager'}},monActiveTabId:'terminal',
    document:{getElementById:()=>interval},
    opsTabTargetKey:tab=>'m:'+tab.machineId,
    nodeBoardCatalog:()=>['manager','worker1','worker2'].map(role=>({key:'m:na:'+role})),
    opsTargetTab:key=>({id:key}),nmApplySideCollapse(){},monRtRenderInstList(){},nmUpdateOpsSub(){},
    monRtInvalidateFetches:()=>calls.push('invalidate'),monRtResetData:()=>calls.push('reset'),
    monRtRenderAll:tab=>calls.push(tab.id),monRtRefreshAll:manual=>calls.push(['refresh',manual]),
    monStartRtPoll:()=>calls.push('poll'),
    nmOpenNodeHistory:()=>{},
    nmRememberInstance:key=>remembered.push(key),
  });
  vm.runInContext(declared('rNodeMon'),c);
  c.rNodeMon('m:na:worker1');
  assert.equal(c.monRtState.nmTabId,'m:na:worker1');
  assert.deepEqual(remembered,['m:na:worker1']);
  assert.equal(interval.value,'0');
  assert.deepEqual(calls,['invalidate','reset','m:na:worker1',['refresh',false],'poll']);
  c.rNodeMon();
  assert.equal(c.monRtState.nmTabId,'m:na:worker1');
});

test('node monitor reads fresh snapshots without SSH and reuses the current terminal for additional metrics',async()=>{
  const key='m:na:worker1',node={key,kind:'machine',region:'na',id:'na:worker1',source:{role:'worker1'}};
  const chosenTab={id:'chosen',connId:'ssh-worker1',connected:true};
  const calls=[];
  let poolRow={state:'ok',source:'mysql',sampled_at:1780000000,stats:{cpu:42}};
  const c=vm.createContext({
    monRtState:{diskPath:'/'},monTabs:{chosen:chosenTab,other:{connected:true}},
    nodeBoardCatalog:()=>[node],opsUsesMachinePool:()=>true,
    opsReadMachinePool:async()=>new Map([[JSON.stringify(['na','worker1']),poolRow]]),
    monFindTabByMachine:id=>id===node.id?'chosen':'other',
    monTabDeployCfg:()=>({}),opsConnectionLost:result=>result.error==='closed',
    opsReadLiveOverview:async tab=>{calls.push(tab.connId);return {ok:true,stats:{cpu:9}}},
    cdpApiCall:async(method,connection)=>{calls.push(connection);return {ok:true,stats:{procs:[]}}},
    opsWithNodeConnection:async(item,interactive)=>{calls.push([item.id,interactive]);return {ok:true}},
  });
  vm.runInContext(declared('opsReadTargetStats'),c);
  const overview=await c.opsReadTargetStats(key,'overview',false);
  assert.equal(overview.source,'mysql');
  assert.equal(overview.stats.cpu,42);
  assert.deepEqual(calls,[]);
  await c.opsReadTargetStats(key,'procs',false);
  assert.deepEqual(calls,['ssh-worker1']);
  poolRow={...poolRow,state:'stale'};
  await c.opsReadTargetStats(key,'overview',false);
  assert.deepEqual(calls,['ssh-worker1','ssh-worker1']);
  chosenTab.connected=false;
  await c.opsReadTargetStats(key,'overview',true);
  assert.deepEqual(calls.at(-1),['na:worker1',true]);
  const skipped=await c.opsReadTargetStats(key,'overview',false,false,()=>false);
  assert.equal(skipped.ok,false);
  assert.equal(calls.length,3);
});

test('node monitor renders available metrics and collection errors without a terminal connection',()=>{
  const card={classList:{toggle(){}},innerHTML:''};
  let page=true;
  const c=vm.createContext({
    monRtState:{data:{overview:{source:'mysql',cpu:42}},err:{},fetching:{},ts:{overview:10}},
    monRtSecEl:()=>card,monRtIsPage:()=>page,monFmtKiB:String,monFmtUptime:String,
    monRtFmtTs:String,opsMetricSourceLabel:source=>source==='mysql'?'MySQL 快照':'',
    monRtCard:(name,value)=>name+value,monRtNetCard:()=>'',monRtSecHd:(_,text)=>text,escH:String,
  });
  vm.runInContext(declared('monRtRenderOverview'),c);
  c.monRtRenderOverview({id:'m:node'});
  assert.match(card.innerHTML,/MySQL 快照/);
  assert.match(card.innerHTML,/42\.0%/);
  c.monRtState.data.overview=null;
  c.monRtState.err.overview='缺少有效堡垒机会话';
  c.monRtRenderOverview({id:'m:node'});
  assert.match(card.innerHTML,/缺少有效堡垒机会话/);
  page=false;
  c.monRtRenderOverview({id:'terminal'});
  assert.match(card.innerHTML,/连接已断开/);
});

test('legacy alert channels keep separate content and stable shared template references after a reload',()=>{
  const snapshot={
    node_alerts:{rules:[]},oracle_balance:{alert_rules:[]},
    notify:{templates_initialized:true,accounts:[{id:'mail',name:'邮件',type:'email'}],templates:[
      {id:'tpl_ssl_default',scope:'ssl',name:'默认模板',title_tpl:'默认标题',email_layout:'clean'},
    ]},
    ssl:{alert_rules:[
      {id:'custom',name:'旧告警',notify_ways:[{id:'w1',account_id:'mail',title_tpl:'原有标题',body_tpl:'原有正文',item_tpl:'旧条目'}]},
      {id:'default',name:'默认告警',notify_ways:[{id:'w2',account_id:'mail'}]},
    ]},
  };
  const c=vm.createContext({snapshot,OPSMON_RETIRED_TEMPLATE_IDS:new Set(),
    opsmonSnapshotTemplateLibrary(){},opsmonResourceImageTemplateLibrary(){},
    opsmonTemplateItemMap:row=>({inbox:row.item_tpl||'',email:row.email_item_tpl||row.item_tpl||''}),
    opsmonNodeAlertDefaultTemplates:()=>[],opsmonDefaultSnapshotTemplateIds:()=>({}),
    opsmonNormTemplateMap:value=>value||{},opsmonDingTemplateMigrationTypes:{},
    opsmonDingMsgType:value=>value||'markdown',opsmonTemplateScopeMeta:()=>({label:'SSL'}),
    opsmonMilestoneDefaultTemplates:()=>[],
    OPSMON_TPL:{
    node:{title:'节点',body:'节点正文'},balance:{title:'余额',body:'余额正文'},ssl:{title:'SSL',body:'证书正文'},
  },OPSMON_SSL_ITEM_TPL:'证书条目',OPSMON_SSL_ITEM_TPL_LEGACY:'旧证书条目',OPSMON_SSL_BODY_LEGACY:'旧证书正文'});
  const helpers=['opsmonAlertRules','opsmonTemplateDefaults','opsmonTemplateLibrary','opsmonTemplateMatchesScope',
    'opsmonFindTemplate','opsmonLinkedTemplate'].map(declared).join('\n');
  const outcome=vm.runInContext(helpers+`
    let CFG={ops_monitor:JSON.parse(JSON.stringify(snapshot))};
    const ensureOpsMonitorCfg=()=>CFG.ops_monitor;
    const opsmonWayTemplate=(scope,ruleId,wayId)=>{
      const rows=opsmonTemplateLibrary();
      const rule=opsmonAlertRules(ensureOpsMonitorCfg(),scope).find(item=>item.id===ruleId)||{};
      const way=(rule.notify_ways||[]).find(item=>item.id===wayId)||{};
      return rows.find(row=>row.id===way.template_id)||rows.find(row=>row.id==='tpl_'+scope+'_default')||{};
    };
    const first=opsmonWayTemplate('ssl','custom','w1');
    CFG={ops_monitor:JSON.parse(JSON.stringify(snapshot))};
    const afterReload=opsmonWayTemplate('ssl','custom','w1');
    const fallback=opsmonWayTemplate('ssl','default','w2');
    afterReload.email_layout='navy';
    const fromLibrary=opsmonTemplateLibrary().find(row=>row.id===first.id);
    [first.id===afterReload.id,fromLibrary===afterReload,fromLibrary.title_tpl,fromLibrary.body_tpl,
      fromLibrary.item_tpl,fromLibrary.email_layout,fallback.email_layout,
      opsmonTemplateLibrary().filter(row=>row.id===first.id).length];
  `,c);
  assert.deepEqual(Array.from(outcome),[true,true,'原有标题','原有正文','旧条目','navy','clean',1]);
});
test('Docker displays the active SSH transport and its actual bastion session lifetime',()=>{
  const c=run({
    getActiveUserId:()=> 'operator',isMchDirect:()=>false,SESS:[],
    getMchBastionSess:()=>({id:'preferred',expire_time:new Date(Date.now()+7200000).toISOString()}),
  });
  const result=vm.runInContext(['sStatus','sLeft','dkOpsInstanceStatus'].map(name=>
    name==='dkOpsInstanceStatus'?declared(name):app.split('\n').find(line=>line.startsWith('function '+name+'('))
  ).join('\n')+`
    const machine={kind:'machine',key:'m:AP:manager',source:{}};
    const direct={kind:'host',key:'h:build',source:{}};
    const slot=opsConnectionSlot(machine.key);
    const status=()=>dkOpsInstanceStatus(machine).label;
    const unopened=status();
    opsConnections.set('background:'+slot,Promise.resolve());
    const connecting=status();
    opsConnections.delete('background:'+slot);
    const session={id:'connected',expire_time:new Date(Date.now()+900000).toISOString()};
    opsManagedConnections.set(slot,{connected:true,usedAt:Date.now(),bastionSession:session});
    const connected=dkOpsInstanceStatus(machine);
    SESS.push({...session,expire_time:new Date(Date.now()-1000).toISOString()});
    [unopened,connecting,connected.label,connected.tone,status(),dkOpsInstanceStatus(direct).label];
  `,c);
  assert.match(result[0],/^SSH 未连接 · 剩余 [12]h/);
  assert.match(result[1],/^SSH 连接中 · 剩余 [12]h/);
  assert.match(result[2],/^SSH 已连接 · 剩余 1[45]m/);
  assert.equal(result[3],'warn');
  assert.equal(result[4],'SSH 已连接 · 会话已失效');
  assert.equal(result[5],'SSH 未连接');
});
test('Swarm bootstrap candidates exclude unrelated nodes in the same region',()=>{
  const c=vm.createContext({getAllMachines:()=>[
    {id:'CN:manager',region:'CN',role:'manager',deploy_role:'manager'},
    {id:'CN:w1',region:'CN',role:'w1',deploy_role:'worker'},
    {id:'CN:worker2',region:'CN',role:'worker2',deploy_role:''},
    {id:'CN:pre',region:'CN',role:'pre',deploy_role:''},
    {id:'EU:worker1',region:'EU',role:'worker1',deploy_role:'worker'},
  ]});
  const code=['swOpsMachineRole','swOpsManagers','swOpsWorkers'].map(declared).join('\n');
  const result=vm.runInContext(code+"\n[...swOpsManagers('CN'),...swOpsWorkers('CN')].map(row=>row.id)",c);
  assert.deepEqual(Array.from(result),['CN:manager','CN:w1','CN:worker2']);
});
test('Swarm memory totals count running replicas once and use verified node identities',()=>{
  const c=vm.createContext({swOpsNodeLabel:node=>node.hostname,fmtSz:value=>value+'B'});
  const code=['swOpsSumServiceUsage','swOpsSortServices'].map(declared).join('\n');
  const result=vm.runInContext(code+`
    const task=(id,service,current='Running now')=>({id,service,current,node:id==='2'?'worker2':'worker1'});
    const nodes=[
      {id:'n1',hostname:'worker1'},{id:'n2',hostname:'worker2'},
      {id:'n3',hostname:'worker2'},{id:'n4',hostname:'worker4'}
    ];
    const usage=swOpsSumServiceUsage(
      [task('1','api'),task('2','api'),task('2','api'),task('3','web'),task('4','unknown'),
       task('5','api','Shutdown now'),task('6','cache')],new Map([
        ['1',{memory_bytes:1024}],['2',{service:'api',nodeId:'n2',memory_bytes:2048}],
        ['3',{memory_bytes:8192}],['5',{memory_bytes:99999}],
        ['7',{service:'web',nodeId:'n3',memory_bytes:0}]
      ]),nodes);
    const names=[{name:'unknown'},{name:'api'},{name:'web'}];
    const {nodes:placements,...api}=usage.get('api');
    [api,[...placements.values()].map(row=>row.nodeId),
      [...usage.get('web').nodes.values()].map(row=>[row.nodeId,row.bytes]),
      ...['descending','ascending'].map(sort=>swOpsSortServices(names,usage,sort).map(r=>r.name))]
  `,c);
  assert.deepEqual(JSON.parse(JSON.stringify(result)),[
    {expected:2,bytes:3072,count:2},['n1','n2'],[['n1',8192],['n3',0]],
    ['web','api','unknown'],['api','web','unknown']
  ]);
});
test('Swarm service node headers use topology metrics and existing snapshot capacity',()=>{
  const c=vm.createContext({fmtSz:value=>value+'B',opsSwarmScope:()=> 'current',
    swOpsMatchNode:()=>({id:'machine-worker'}),
    swOpsState:{nodeStatsScope:'current',managerId:'machine-manager',snap:{local:{node_id:'manager'}},
      nodeStats:{'machine-manager':{mem_used:16,mem_total:32},'machine-worker':{mem_used:4,mem_total:32}}}});
  const code=['swOpsNodeMemory','swOpsNodeMetrics'].map(declared).join('\n');
  const values=vm.runInContext(code+`
    const manager={id:'manager'},worker={id:'worker',memory_total_bytes:32768};
    const header=node=>swOpsNodeMemory(node,swOpsNodeMetrics(node)).value;
    const current=[header(manager),header(worker)];
    swOpsState.nodeStatsScope='old';
    [...current,header(worker)];
  `,c);
  assert.deepEqual(Array.from(values),['16384B / 32768B（50.0%）','4096B / 32768B（12.5%）','— / 32768B（—）']);
});
test('Swarm task memory supplements incomplete Redis samples with verified SSH measurements',async()=>{
  let calls=0;
  const c=vm.createContext({
    swOpsDeployCfg:()=>({}),
    opsWithNodeConnection:(_node,_interactive,read)=>read({id:'ops'}),
    cdpApiCall:async(_method,_conn,section)=>{
      calls++;
      assert.equal(section,'swarm_usage_only');
      return {ok:true,stats:{swarm_usage:{node_id:'worker',tasks:[{task_id:'new',memory_bytes:128}]}}};
    },
    cdpShortErr:error=>error.message,
  });
  vm.runInContext(['swOpsTaskMemoryReadings','swOpsReadTaskMemory'].map(declared).join('\n'),c);
  const cached={node_id:'worker',tasks:[{task_id:'old',memory_bytes:'64'},{task_id:'new'}]};
  const merged=await c.swOpsReadTaskMemory('CN:worker',{id:'worker'},['old','new'],cached,false);
  assert.equal(merged.issue,'');
  assert.deepEqual(Array.from(merged.readings.values(),row=>row.memory_bytes),[64,128]);
  const recovered=await c.swOpsReadTaskMemory('CN:worker',{id:'worker'},['new'],{...cached,node_id:'different'},false);
  assert.equal(recovered.readings.has('old'),false);
  assert.equal(recovered.readings.get('new').memory_bytes,128);
  const usable=await c.swOpsReadTaskMemory('CN:worker',{id:'worker'},['old'],{...cached,tasks:[cached.tasks[0]]},false);
  assert.equal(usable.readings.get('old').memory_bytes,64);
  assert.equal(calls,2);
});
test('Swarm memory header cycles through descending, ascending and original service order',()=>{
  const c=vm.createContext({
    swOpsState:{svcSort:''},
    swOpsRenderServices:()=>{}
  });
  const code=['swOpsSortServices','swOpsSetSvcSort','swOpsSvcUsageHeading'].map(declared).join('\n');
  const result=vm.runInContext(code+`
    const services=[{name:'unknown'},{name:'small'},{name:'large'}];
    const usage=new Map([['small',{count:1,bytes:5}],['large',{count:1,bytes:10}]]);
    const snapshot=()=>({
      order:swOpsSortServices(services,usage,swOpsState.svcSort).map(row=>row.name),
      memory:swOpsSvcUsageHeading()
    });
    const states=[snapshot()];
    for(let i=0;i<3;i++){swOpsSetSvcSort();states.push(snapshot())}
    states;
  `,c);
  const [initial,desc,asc,cleared]=JSON.parse(JSON.stringify(result));
  assert.doesNotMatch(initial.memory,/[↕↓↑]|aria-sort/);
  assert.deepEqual(desc.order,['large','small','unknown']);
  assert.match(desc.memory,/aria-sort="descending".*↓/);
  assert.deepEqual(asc.order,['small','large','unknown']);
  assert.match(asc.memory,/aria-sort="ascending".*↑/);
  assert.deepEqual(cleared,initial);
});
test('node board ranks fresh resource readings independently of stored alerts',()=>{
  const c=run({escH:value=>String(value??''),fmtCn:()=> '14:20',monFmtKiB:value=>String(value)});
  const entries=vm.runInContext(`
    nodeBoard.samples.set('m:ap',{stats:{cpu:52,mem_used:4000,mem_total:8000,disk_used:0,disk_total:20000},ts:Date.now(),source:'redis'});
    nodeBoard.samples.set('m:eu',{stats:{cpu:97},ts:Date.now()-120000,source:'redis'});
    nodeBoard.samples.set('m:na',{stats:{cpu:92},ts:Date.now(),source:'redis'});
    nodeBoard.samples.set('m:cn',{error:'采集失败'});
    const nodes=[['ap','AP'],['eu','EU'],['na','NA'],['cn','CN']].map(([id,region])=>
      ({key:'m:'+id,label:id,region,role:'worker',source:{role:'worker'},missing:id==='cn'}));
    nodeBoardListEntries(nodes,[{level:'critical',event:'节点采集心跳中断',machines:[{region:'AP',role:'worker'}]}])
  `,c);
  const urgent=c.nodeBoardListHtml(entries,true),regional=c.nodeBoardListHtml(entries,false);
  const keys=html=>Array.from(html.matchAll(/data-node-key="([^"]+)"/g),item=>item[1]);
  assert.deepEqual(keys(urgent),['m:na','m:ap','m:eu','m:cn']);
  assert.deepEqual(keys(regional),['m:ap','m:eu','m:na','m:cn']);
  assert.doesNotMatch(urgent,/紧急告警/);
  assert.match(urgent,/CPU 紧急提示/);
  vm.runInContext("nodeBoard.samples.set('m:na',{stats:{cpu:0.9,mem_used:346,mem_total:1000,disk_pct:32.2},ts:Date.now(),source:'redis'})",c);
  const updated=vm.runInContext('nodeBoardListEntries(nodes)',c);
  assert.equal(updated[2].mark,null);
  assert.deepEqual(keys(c.nodeBoardListHtml(updated,true)),['m:ap','m:na','m:eu','m:cn']);
  assert.match(urgent,/nb-metric-compact/);
  assert.deepEqual([...urgent.matchAll(/<small class="nb-metric-amount">([^<]+)<\/small>/g)].map(match=>match[1]),
    ['已用 4000 / 8000','已用 0 / 20000']);
  assert.equal(c.nodeBoardNormalize({view:'severity'}).view,'severity');
});
test('node selection cache is per user, deduplicated and contains identifiers only',()=>{
  const data=new Map();const c=run({localStorage:{getItem:k=>data.get(k),setItem:(k,v)=>data.set(k,v)},getActiveUserId:()=> 'one'});
  data.set(c.nodeBoardKey('one'),JSON.stringify({selected:['m:AP:manager','m:AP:manager','h:host','bad',null],interval:1000}));
  assert.deepEqual(JSON.parse(JSON.stringify(c.nodeBoardRead('one'))),{version:2,selected:['m:AP:manager','h:host'],interval:1000,view:'cards',region:'',updated_at:0,needsSync:true,source:'local'});
  assert.equal(c.nodeBoardRead('two').selected.length,0);
  vm.runInContext("nodeBoard.user='one';nodeBoard.selected=['m:AP:manager'];nodeBoard.interval=2000;nodeBoard.view='list';nodeBoard.region='AP';nodeBoardSave()",c);
  const saved=JSON.parse(data.get(c.nodeBoardKey('one')));
  assert.deepEqual(Object.keys(saved).sort(),['interval','pending','region','selected','updated_at','version','view']);
  assert.equal(saved.pending,true);assert.equal(saved.view,'list');assert.equal(saved.region,'AP');assert.equal(saved.stats,undefined);
});
test('account dashboard preferences override confirmed local data while pending offline edits resync',async()=>{
  const data=new Map(),calls=[];let scheduled=null;
  const c=run({CFG:{nodeboard:{version:2,selected:['m:EU:manager'],interval:10000,view:'cards',region:'EU',updated_at:100}},
    localStorage:{getItem:k=>data.get(k),setItem:(k,v)=>data.set(k,v)},getActiveUserId:()=> 'one',
    setTimeout:fn=>(scheduled=fn,1),clearTimeout:()=>{},cdpApiCall:async(...args)=>{calls.push(args);return{ok:true,prefs:{...JSON.parse(args[2]),updated_at:200}}}});
  data.set(c.nodeBoardKey('one'),JSON.stringify({version:2,selected:['m:AP:worker'],interval:1000,view:'list',region:'AP',updated_at:50,pending:false}));
  assert.deepEqual(Array.from(c.nodeBoardRead('one').selected),['m:EU:manager']);
  data.set(c.nodeBoardKey('one'),JSON.stringify({version:2,selected:['m:AP:worker'],interval:1000,view:'list',region:'AP',updated_at:150,pending:true}));
  assert.deepEqual(Array.from(c.nodeBoardRead('one').selected),['m:AP:worker']);
  vm.runInContext("nodeBoard.user='one';nodeBoard.selected=['m:AP:worker'];nodeBoard.interval=1000;nodeBoard.view='list';nodeBoard.region='AP';nodeBoardSave()",c);
  await scheduled();
  assert.equal(calls.length,1);assert.equal(calls[0][0],'save_nodeboard_prefs');assert.equal(calls[0][1],'one');
  const saved=JSON.parse(data.get(c.nodeBoardKey('one')));assert.equal(saved.pending,false);assert.equal(saved.updated_at,200);
  assert.equal(c.CFG.nodeboard.region,'AP');assert.equal(c.CFG.nodeboard.stats,undefined);
});
test('a late dashboard save cannot overwrite the next active user',async()=>{
  const data=new Map();let scheduled,resolveSave,active='one';
  const c=run({CFG:{nodeboard:{}},localStorage:{getItem:k=>data.get(k),setItem:(k,v)=>data.set(k,v)},
    getActiveUserId:()=>active,setTimeout:fn=>(scheduled=fn,1),clearTimeout:()=>{},
    cdpApiCall:()=>new Promise(resolve=>{resolveSave=resolve})});
  vm.runInContext("nodeBoard.user='one';nodeBoard.selected=['m:AP:worker'];nodeBoardSave()",c);
  const pending=scheduled();active='two';c.CFG.nodeboard={version:2,selected:['m:EU:manager'],interval:5000,view:'cards',region:'EU',updated_at:300};
  resolveSave({ok:true,prefs:{version:2,selected:['m:AP:worker'],interval:5000,view:'cards',region:'AP',updated_at:200}});
  await pending;
  assert.deepEqual(Array.from(c.CFG.nodeboard.selected),['m:EU:manager']);
  assert.equal(JSON.parse(data.get(c.nodeBoardKey('one'))).pending,false);
});
test('corrupt storage and unsupported poll intervals recover without failing the page',()=>{
  const c=run({localStorage:{getItem:()=>'{bad'}});
  assert.equal(c.nodeBoardRead('demo').interval,5000);assert.equal(c.nodeBoardRead('demo').selected.length,0);
});
test('pool limits concurrent SSH work and reaches all targets',async()=>{
  const c=run();let active=0,maximum=0,done=0;
  await c.opsPool(Array.from({length:17},(_,i)=>i),4,async()=>{active++;maximum=Math.max(maximum,active);await new Promise(r=>setTimeout(r,2));active--;done++});
  assert.equal(done,17);assert.equal(maximum,4);
});
test('concurrent connection requests reuse one pending connection',async()=>{
  const c=run({getActiveUserId:()=> 'one',monTabs:{demo:{connected:true}},monSetActiveTab:()=>{}});let count=0;
  const loader=async()=>{count++;await new Promise(r=>setTimeout(r,10));return 'demo'};
  assert.deepEqual(await Promise.all([c.opsJoinConnection('a',loader,false),c.opsJoinConnection('a',loader,false)]),['demo','demo']);assert.equal(count,1);
});
test('node dashboards reuse one overview in flight and isolate cached metrics by account',async()=>{
  let calls=0,resolve,user='alice';
  const tab={id:'tab1',connId:'session1'};
  const c=run({getActiveUserId:()=>user,opsUser:()=>user,cdpApiCall:()=>{calls++;return new Promise(r=>resolve=r)}});
  const first=c.opsReadLiveOverview(tab,{});
  assert.equal(c.opsReadLiveOverview(tab,{}),first);
  const sample={ok:true,stats:{mem_total:1024},collected_at:5};
  resolve(sample);
  assert.equal(await first,sample);
  assert.equal(calls,1);
  user='bob';
  const second=c.opsReadLiveOverview(tab,{});
  assert.equal(calls,2);
  resolve({ok:true,stats:{mem_total:2048}});
  assert.notEqual(await second,sample);
});
test('terminal batches input arriving during a request and preserves Unicode and order',async()=>{
  const calls=[];const c=run({window:{cdpBackend:{ssh_send:async(id,text)=>{calls.push(text);await new Promise(r=>setTimeout(r,1));return {ok:true}}}},toast:()=>assert.fail('should not fail')});
  const huge='a'.repeat(16383)+'🟢'+'中'.repeat(18000);
  await Promise.all([c.monSendFast('demo','first'),c.monSendFast('demo',huge),c.monSendFast('demo','last')]);
  assert.equal(calls.join(''),'first'+huge+'last');assert.ok(calls.length<6);
  calls.forEach(chunk=>assert.ok(!/[\uD800-\uDBFF]$/.test(chunk)));
});
test('slow Swarm polling coalesces overlapping ticks and rejects switched regions',async()=>{
  let resolve,calls=0,renders=0;
  const c={monTabs:{ap:{connected:true,id:'ap'}},swOpsState:{region:'AP',tabId:'ap'},getActiveUserId:()=> 'one',swOpsDeployCfg:()=>({}),cdpApiCall:()=>{calls++;return new Promise(r=>resolve=r)},swOpsRenderBody:()=>renders++,swOpsRenderSummary:()=>{},opsSwarmPaintError:()=>{},swOpsPaintTs:()=>{},opsSwarmDrainRefresh:()=>{},swOpsRebuildBindMap:()=>{}};
  run(c);vm.runInContext(declared('swOpsRefreshSnapOnly'),c);
  c.swOpsLiveCfg=()=>({_live:true});
  const pending=c.swOpsRefreshSnapOnly();await c.swOpsRefreshSnapOnly();assert.equal(calls,1);
  c.swOpsState.region='EU';resolve({ok:true,nodes:[],services:[]});await pending;
  assert.equal(renders,0);assert.equal(c.swOpsState.snap,undefined);assert.equal(c.swOpsState.snapshotBusy,false);
});
test('Docker worker uses services and overlay networks only from its verified Manager',async()=>{
  const c=vm.createContext({
    swOpsState:{detectedManagerId:''},getMchById:()=>null,
    swOpsManagers:()=>[{id:'CN:other'},{id:'CN:actual'}],
    opsWithNodeConnection:async node=>node.id==='CN:other'
      ?{ok:true,active:true,nodes:[{id:'other-worker'}],services:[{name:'unrelated'}]}
      :{ok:true,active:true,nodes:[{id:'docker-worker'}],services:[{name:'cloud_api'}],
        networks:[{id:'local',scope:'swarm'},{id:'overlay',name:'app_backend',scope:'swarm',driver:'overlay'}]},
  });
  vm.runInContext(declared('dkOpsReadWorkerServices'),c);
  const read=await c.dkOpsReadWorkerServices({region:'CN',id:'CN:worker2'},{
    stats:{docker:{networks:[{ID:'local',Name:'bridge'}],swarm:{active:true,node_id:'docker-worker'}}},
  });
  const docker=read.stats.docker;
  assert.equal(docker.swarm.managerKey,'m:CN:actual');
  assert.deepEqual(Array.from(docker.swarm.services,service=>service.Name),['cloud_api']);
  assert.deepEqual(Array.from(docker.networks,network=>network.ID),['local','overlay']);
  assert.equal(docker.networks[1].ViaManager,true);
});
test('manual node stats refresh also respects its existing in-flight read',async()=>{
  const c={swOpsState:{statsBusy:true},opsSwarmScope:()=> 'a'};vm.createContext(c);vm.runInContext(declared('swOpsRefreshNodeStats'),c);
  await c.swOpsRefreshNodeStats(true);assert.equal(c.swOpsState.statsBusy,true);
});
test('node dashboard queues a manual refresh that arrives during collection',async()=>{
  const notices=[];const c=run({getActiveUserId:()=> 'one',toast:(...args)=>notices.push(args)});
  c.nodeBoardIsPage=()=>true;c.nodeBoardRenderStatus=()=>{};
  vm.runInContext('nodeBoard.busy=true;nodeBoard.refreshQueued=false',c);
  await c.nodeBoardRefresh(true);
  assert.equal(vm.runInContext('nodeBoard.refreshQueued',c),true);
  assert.equal(notices[0][1],'已加入刷新队列');
});
test('node dashboard distinguishes a connected SSH metric failure from connection failure',async()=>{
  const c=run({
    getActiveUserId:()=> 'one',document:{hidden:false,getElementById:()=>null},performance:{now:()=>10},
    monTabs:{tab1:{connected:true,connId:'conn1'}},monTabDeployCfg:()=>({}),
    cdpApiCall:async()=>({ok:false,error:'invalid metrics'}),cdpShortErr:error=>String(error.message||error),toast:()=>{},setTimeout:fn=>{fn();return 1},clearTimeout:()=>{},
  });
  c.nodeBoardIsPage=()=>true;
  c.nodeBoardCatalog=()=>[{key:'m:one',kind:'machine',id:'one',label:'worker'}];
  c.opsEnsureNode=async()=> 'tab1';
  c.nodeBoardRenderStatus=()=>{};c.nodeBoardPersistSamples=()=>{};c.nodeBoardRender=()=>{};c.nodeBoardSchedule=()=>{};
  vm.runInContext("nodeBoard.user='one';nodeBoard.selected=['m:one'];nodeBoard.interval=0;nodeBoard.busy=false",c);
  await c.nodeBoardRefresh(true);
  const sample=vm.runInContext("nodeBoard.samples.get('m:one')",c);
  assert.equal(sample.errorStage,'collect');
  assert.match(sample.error,/SSH 已连接，指标采集失败：invalid metrics/);
});
test('node monitor manual interval stops polling instead of falling back to 1 second',()=>{
  const selected={value:'0'},other={value:'1000'};
  const c={document:{getElementById:id=>id==='mon-pg-intv'?selected:other},monRtIsPage:()=>true,monRtState:{},monStartRtPoll:()=>{}};
  vm.createContext(c);vm.runInContext(declared('monRtIntvChange'),c);c.monRtIntvChange();
  assert.equal(c.monRtState.intervalMs,0);assert.equal(other.value,'0');
});
test('dashboard uses Redis when available and labels SSH fallback for disabled, missing and archived readings',async()=>{
  const requests=[], connections=[];
  const nodes=['redis','disabled','missing','archive'].map(role=>({key:'m:A:'+role,kind:'machine',id:'A:'+role,region:'A',source:{role}}));
  const timestamp=Math.floor(Date.now()/1000);
  const redis={region:'A',role:'redis',state:'ok',sampled_at:timestamp,stats:{cpu:32},source:'redis'};
  let rows=[redis,{region:'A',role:'disabled',managed:false,state:'disabled',reason:'机器未启用后台采集'},
    {region:'A',role:'archive',state:'ok',sampled_at:timestamp,stats:{cpu:10},source:'mysql'}];
  const c=run({
    window:{__CDP_MACHINE_POOL__:true},CFG:{nodeboard_groups:[{id:'g',machine_ids:nodes.map(node=>node.id)}]},
    getActiveUserId:()=> 'one',document:{hidden:false,getElementById:()=>null},performance:{now:()=>10},
    monTabs:Object.fromEntries(nodes.map(node=>[node.id,{connected:true,connId:node.id}])),monTabDeployCfg:()=>({}),
    cdpApiCall:async(name,...args)=>{requests.push([name,...args]);return name==='get_machine_pool_snapshots'?
      {ok:true,items:rows}:{ok:true,stats:{cpu:52},collected_at:timestamp+1,source:'ssh'};},
  });
  c.nodeBoardIsPage=()=>true;
  c.nodeBoardCatalog=()=>nodes;
  c.opsEnsureNode=async node=>{connections.push(node.id);return node.id};
  c.nodeBoardRenderStatus=()=>{};c.nodeBoardPersistSamples=()=>{};c.nodeBoardRender=()=>{};c.nodeBoardSchedule=()=>{};
  vm.runInContext("nodeBoard.user='one';nodeBoard.group='g';nodeBoard.interval=0",c);
  await c.nodeBoardRefresh(true);
  assert.deepEqual(requests.map(call=>call[0]),['get_machine_pool_snapshots','ssh_node_stats','ssh_node_stats','ssh_node_stats']);
  assert.deepEqual(connections,['A:disabled','A:missing','A:archive']);
  const readings=vm.runInContext('nodeBoard.samples',c);
  assert.equal(readings.get('m:A:redis').source,'redis');
  assert.equal(readings.get('m:A:disabled').fallbackReason,'机器未启用后台采集');
  assert.equal(readings.get('m:A:missing').fallbackReason,'机器池没有此节点的采样');
  assert.equal(readings.get('m:A:archive').fallbackReason,'Redis 暂无实时采样');
  for(const node of nodes.slice(1)){
    assert.equal(readings.get(node.key).source,'ssh');
    assert.equal(readings.get(node.key).stats.cpu,52);
  }
  rows=nodes.map(node=>({...redis,role:node.source.role}));
  await c.nodeBoardRefresh(true);
  assert.equal(connections.length,3);
  for(const node of nodes)assert.equal(readings.get(node.key).source,'redis');
});
test('node monitor keeps disk scans out of status polling and expands one directory at a time',()=>{
  assert.match(app,/ssh_node_disk_top/);
  assert.match(source,/data-disk-open/);
  assert.doesNotMatch(declared('monRtRefreshAll'),/disk_top/);
  const start=app.indexOf('function monStartRtPoll'),end=app.indexOf('\nfunction monRtIntvChange',start);
  const poll=app.slice(start,end);
  assert.match(poll,/monRtRefresh\('overview',false\)/);
  assert.doesNotMatch(poll,/monRtRefresh\(['"]disk/);
  assert.match(app,/monRtState\.fetching\.disk_top/);
});
test('node history uses the whole requested axis, breaks gaps, and accepts numeric database strings',()=>{
  const c=run({escH:String,fmtCn:at=>new Date(at).toISOString()});
  const data={range_start:'2026-11-25T01:00:00Z',range_end:'2026-11-25T01:15:00Z',bucket_seconds:2,
    items:[{sampled_at:'2026-11-25T01:01:00Z',cpu_percent:'22.4'},{sampled_at:'2026-11-25T01:01:02Z',cpu_percent:24},
      {sampled_at:'2026-11-25T01:04:09Z',cpu_percent:35}]};
  const points=c.nodeBoardHistoryPoints(data.items);
  assert.equal(c.nodeBoardHistoryCoverage(points,2000).length,2);
  const out=c.nodeBoardHistoryRender(data,points);
  assert.match(out,/01:00:00\.000Z.*01:15:00\.000Z/);
  assert.match(out,/最低 <b>22\.4%/);
  assert.match(out,/nb-history-line" d="M40\.00[^" ]*? [^" ]+L[^" ]+ [^" ]+ M/);
  assert.doesNotMatch(out,/<table|最近\s*3\s*条/);
});
test('node history keeps a short 99% peak alongside the bucket average',()=>{
  const c=run({escH:String,fmtCn:at=>new Date(at).toISOString()});
  const data={range_start:'2026-11-25T07:00:00Z',range_end:'2026-11-25T08:00:00Z',bucket_seconds:30,sample_seconds:2,
    items:[{sampled_at:'2026-11-25T07:50:00Z',cpu_percent:28.5,cpu_percent_min:14,cpu_percent_max:99}]};
  const out=c.nodeBoardHistoryRender(data,c.nodeBoardHistoryPoints(data.items));
  assert.match(out,/平均 <b>28\.5%/);
  assert.match(out,/最低 <b>14\.0%/);
  assert.match(out,/峰值 <b>99\.0%/);
  assert.match(out,/nb-history-peak-dot/);
  delete data.items[0].cpu_percent_max;
  assert.match(c.nodeBoardHistoryRender(data,c.nodeBoardHistoryPoints(data.items)),/峰值 <b>—/);
});
test('node history submits and refreshes fixed custom bounds in the chart timezone',async()=>{
  const fields=Object.fromEntries(['#nb-history-window','#nb-history-form','.nb-history-custom','#nb-history-start',
    '#nb-history-end','#nb-history-timezone','#nb-history-validation','#nb-history-refresh','#nb-history-scroll',
    '#nb-history-status','#nb-history-samples'].map(key=>[key,{
      value:'',isConnected:true,scrollTop:0,addEventListener(type,fn){this[type]=fn},
      setAttribute(){},removeAttribute(){},querySelectorAll:()=>[],focus(){},classList:{toggle(){}},
    }]));
  const range=fields['#nb-history-window'],start=fields['#nb-history-start'],end=fields['#nb-history-end'];
  range.value='1h';
  fields['#nb-history-form'].querySelector=selector=>fields[selector];
  const requests=[];
  const c=run({APP_TZ:'Asia/Shanghai',getActiveUserId:()=>'',escH:String,fmtCn:at=>new Date(at).toISOString(),
    URLSearchParams,window:{},toast(_level,_title,message){assert.fail(message)},cdpShortErr:String,
    fetch:async url=>{requests.push(url);return {ok:true,json:async()=>({ok:true,items:[],
      range_start:'2026-12-10T12:30:00Z',range_end:'2026-12-10T13:30:00Z'})}},
  });
  c.opsModal=()=>({querySelector:selector=>fields[selector],classList:{contains:()=>true}});
  c.replaceListHtml=()=>{};
  c.nodeBoardCatalog=()=>[{key:'cn',kind:'machine',region:'CN',source:{role:'manager'}}];
  await c.nodeBoardHistory('cn');
  range.value='custom';range.change();
  assert.equal(start.value,'2026-12-10T20:30:00');
  assert.equal(end.value,'2026-12-10T21:30:00');
  const submit=()=>fields['#nb-history-form'].submit({preventDefault(){}});
  end.value='2026-12-10T20:29:00';submit();
  assert.equal(requests.length,1);
  assert.match(fields['#nb-history-validation'].textContent,/结束时间须晚于开始时间/);
  end.value='2026-12-10T21:25:00';submit();
  await Promise.resolve();await Promise.resolve();submit();
  assert.equal(requests[1],requests[2]);
  const query=new URLSearchParams(requests[1].split('?')[1]);
  assert.equal(query.get('start'),'2026-12-10T12:30:00.000Z');
  assert.equal(query.get('end'),'2026-12-10T13:25:00.000Z');
  await c.nodeBoardHistory('cn',{from:Date.parse('2026-12-10T12:00:00Z'),to:Date.parse('2026-12-10T12:15:00Z')});
  assert.equal(requests.length,4);
  const trend=new URLSearchParams(requests[3].split('?')[1]);
  assert.equal(trend.get('window'),'custom');
  assert.equal(trend.get('start'),'2026-12-10T12:00:00.000Z');
  assert.equal(trend.get('end'),'2026-12-10T12:15:00.000Z');
  // Reuse the renderer on the monitor page without opening the board dialog.
  c.opsModal=()=>assert.fail('unexpected modal');
  c.monRtState={nmTabId:'cn'};
  const mount={querySelector:selector=>fields[selector.replace('#nm-history-','#nb-history-')]};
  range.value='15m';
  c.replaceListHtml=(el,html)=>{el.innerHTML=html};
  await c.nodeBoardHistory('cn',null,mount);
  assert.match(mount.innerHTML,/id="nm-history-window"/);
  assert.doesNotMatch(mount.innerHTML,/id="nb-history-/);
  assert.match(fields['#nb-history-samples'].innerHTML,/暂无归档数据/);
  assert.match(requests.at(-1),/^\/api\/v1\/machines\/samples\?.*window=15m/);
});
test('directory analysis orders completed folders and exposes incomplete paths for drill-down',()=>{
  const c=run({escH:String,monFmtKiB:n=>n+' KiB',fmtCn:String});
  const out=c.opsDiskRankHtml('/',{items:[{path:'/small',used_kb:2},{path:'/large',used_kb:12}],incomplete:true,
    skipped_count:1,skipped_paths:['/slow']});
  assert.ok(out.indexOf('/large')<out.indexOf('/small'));
  assert.match(out,/按磁盘占用降序排列/);
  assert.match(out,/data-disk-open="\/slow"/);
});
test('manual mode still refreshes after a network mutation during an active read',async()=>{
  let reads=0;
  const c=run({swOpsState:{region:'AP',tabId:'demo',snapshotBusy:true},getActiveUserId:()=> 'one',swOpsIsPage:()=>true,swOpsRefreshSnapOnly:async()=>reads++});
  await c.opsSwarmRefreshAfterChange();assert.equal(reads,0);
  c.swOpsState.snapshotBusy=false;c.opsSwarmDrainRefresh();assert.equal(reads,1);assert.equal(c.swOpsState.refreshQueued,'');
});
test('restored 1 second and manual intervals update the model before selector initialization',()=>{
  for(const interval of [1000,0]){
    const select={value:'10000'},state={pollMs:10000};
    const c=run({getActiveUserId:()=> 'one',localStorage:{getItem:()=>String(interval)},document:{getElementById:()=>select},swOpsState:state});
    c.opsSwarmRestoreInterval();assert.equal(state.pollMs,interval);assert.equal(select.value,String(interval));
  }
});
test('service diagnostics expose replica shortage, paused updates and real task errors',()=>{
  const c=run({swOpsState:{snap:{tasks:[{service:'api',node:'worker1',desired:'Running',current:'Rejected',error:'No such image'},{service:'api',desired:'Shutdown',current:'Failed',error:'old error'}]}}});
  const issues=c.swSvcIssues({name:'api',replicas:'1/3',update_state:'paused'});
  assert.equal(issues.length,3);assert.ok(issues.some(v=>v.includes('No such image')));assert.ok(!issues.some(v=>v.includes('old error')));
});
test('network relationship and HTML action attributes escape remote names',()=>{
  const escH=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const c=run({escH,swOpsState:{snap:{services:[{name:'api',networks:['network123']}]}}});
  assert.equal(c.swNetServices({id:'network123'}).length,1);
  assert.ok(!c.opsOn('swNetServiceDetail','x" onfocus="alert(1)').includes(' onfocus="'));
});
test('menu permissions are exact and bundles all assets',()=>{
  assert.match(app,/const ROLE_DERIVED_RULES=\[\]/);
  assert.match(app,/function roleEffectivePermSet\(role\)/);
  const c={MENU_PERMS:[{id:'dashboard'},{id:'nodemon'},{id:'nodeboard'},{id:'dkops'},{id:'swarm'}],ROLE_DERIVED_RULES:[]};
  vm.createContext(c);
  vm.runInContext(`${declared('roleDirectPermSet')}\n${declared('roleEffectivePermSet')}`,c);
  const effective=Array.from(c.roleEffectivePermSet({perms:['nodemon','dkops']}));
  assert.deepEqual(effective.sort(),['dkops','nodemon']);
  const spec=fs.readFileSync(path.join(root,'pack_web.py'),'utf8');
  for(const file of ['ops_ui.js','ops_ui.css']){assert.ok(app.includes(file));assert.ok(spec.includes(file))}
  assert.ok(spec.includes("'ops_collectors.py'"));
  new vm.Script(source);
});
test('Bastion discovery is manual and the direct-create endpoint stays separate',()=>{
  const ui=fs.readFileSync(path.join(root,'frontend', 'workspace_ui.js'),'utf8');
  const begin=ui.indexOf('function workspaceMaybeSyncSessions(){'),end=ui.indexOf('\nfunction ',begin+1);
  assert.ok(!ui.slice(begin,end).includes('workspaceSyncSessions('));
  assert.match(app,/opts\.createOnly\?window\.cdpBackend\.create_bastion/);
  assert.ok(app.includes("createOnly:task.source==='create'&&!replacing"));
});
test('Bastion batch update deletes only owned sessions and remote sync scopes pending candidates',()=>{
  assert.match(app,/id="btn-bas-create" onclick="basSyncRemote\(\)"[^>]*>同步远程</);
  assert.match(declared('basBatchApplyOrRenew'),/basEnqueue\(ids,'create',\{replaceByMachId\}\)/);
  assert.doesNotMatch(declared('basBatchApplyOrRenew'),/basRemoveOwnedSessionForUpdate\(/);
  assert.match(declared('basBatchApplyOrRenew'),/basCanDeleteSession\(row\.sess\)/);
  assert.match(source,/function basSetCandidateScope\(scope\)/);
  assert.match(source,/workspaceSyncSessions\(true,\{candidateScope:scope,machineTargets,openCandidates:true\}\)/);
});
test('Bastion queue submits renewals without deleting the active session first',async()=>{
  const limit=Number(app.match(/const BAS_APPLY_CONCURRENCY = (\d+);/)[1]);
  const tasks=Array.from({length:limit+1},(_,index)=>({
    userId:'alice',status:'pending',source:'create',machine:{role:String(index),region:'AP'},
    previousSession:index===0?{id:'existing'}:null,
  }));
  const applied=new Map();
  const modes=new Map();
  const context=vm.createContext({
    bastionQueue:tasks,bastionQueueRunning:0,BAS_APPLY_CONCURRENCY:limit,
    getActiveUserId:()=> 'alice',basQueueUserId:task=>task.userId,
    basTryApplyLock:()=>true,basClearApplyLock(){},
    basApplyOne:(machine,opts)=>new Promise(resolve=>{modes.set(machine.role,opts);applied.set(machine.role,resolve)}),
    rBasQueueUI(){},updBasBtns(){},basShowProg(){},rBasGlobalProg(){},basHideProg(){},basPruneFinishedQueue(){},
    basUpdateProg(){},rSessTb(){},updBdgB(){},updDsSess(){},rMonMchList(){},toast(){},addLog(){},setTimeout(){},
  });
  vm.runInContext(declared('basRunQueueTask')+'\n'+declared('basPumpQueue'),context);
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  await context.basPumpQueue();
  await tick();
  assert.equal(context.bastionQueueRunning,limit);
  assert.equal(applied.size,limit);
  assert.equal(modes.get('0').renew,true);
  assert.equal(modes.get('0').createOnly,false);
  assert.equal(modes.get('1').createOnly,true);
  assert.equal(tasks[limit].status,'pending');
  applied.get('1')({ok:false,error:'test completion'});
  await tick();
  assert.equal(tasks[limit].status,'running');
  assert.ok(applied.has(String(limit)));
  assert.equal(tasks[0].status,'running');
  for(const complete of applied.values())complete({ok:false,error:'test cleanup'});
  await tick();
  assert.equal(context.bastionQueueRunning,0);
});
test('Bastion auto-confirm menu defaults to the recommended mode and stays inside the viewport',()=>{
  const data=new Map(),menu={hidden:false,offsetWidth:292,offsetHeight:260,style:{}};
  const storage={getItem:key=>data.get(key)||null,setItem:(key,value)=>data.set(key,value)};
  const c=run({localStorage:storage,sessionStorage:storage,window:{innerWidth:500,innerHeight:400},document:{documentElement:{clientWidth:500,clientHeight:400},getElementById:id=>id==='bas-sync-menu'?menu:null}});
  assert.deepEqual(JSON.parse(JSON.stringify(c.basReadAutoSync('alice'))),
    {enabled:false,autoSyncEnabled:true,intervalMinutes:1,mode:'recommended'});
  data.set('cdp_bastion_auto_sync_v1:alice',JSON.stringify({enabled:true,mode:'unsupported'}));
  assert.deepEqual(JSON.parse(JSON.stringify(c.basReadAutoSync('alice'))),
    {enabled:false,autoSyncEnabled:false,intervalMinutes:1,mode:'recommended'});
  c.basSyncMenuPosition(498,398);
  assert.equal(menu.style.left,'200px');assert.equal(menu.style.top,'132px');
});
test('transfers are reached from the terminal card and have no standalone navigation item',()=>{
  assert.ok(!/<button[^>]*data-nav="xfer"/.test(app));
  assert.match(app,/id="mon-xfer-btn" onclick="workspaceOpenTransfers\(\)"/);
  const helpStart=app.indexOf('id="mon-help-bar"');
  const helpBar=app.slice(helpStart,app.indexOf('id="mon-business-log-divider"',helpStart));
  assert.ok(helpBar.includes('id="mon-xfer-btn"'));
  assert.ok(helpBar.indexOf('id="mon-xfer-btn"')<helpBar.indexOf('monSendCtrlC()'));
  assert.ok(!app.includes('id="mon-xfer-fs-btn"'));
  assert.ok(!app.includes('id="app-fs-xfer-btn"'));
  assert.ok(source.includes("document.querySelector('#page-xfer>.xfer-page')"));
});
test('SSH transfer rows open details, allow selecting active jobs, and delete stops before removing',()=>{
  const page=declared('rXferPage'),stop=declared('xferStop'),del=declared('xferDelete'),ctx=declared('xferRecordCtx');
  assert.match(page,/xferShowDetail\('\$\{escH\(x\.id\)\}'\)/);
  assert.match(page,/xferRecordCtx\(event,'\$\{escH\(x\.id\)\}'\)/);
  assert.doesNotMatch(page,/xferStopAndDelete/);
  assert.doesNotMatch(page,/xferSel\[x\.id\].*disabled/);
  assert.match(page,/xfer-empty-state/);
  assert.match(stop,/ssh_fs_xfer_cancel/);
  assert.doesNotMatch(stop,/xferHiddenIds\.add|xferJobs=xferJobs\.filter/);
  assert.match(del,/ssh_fs_xfer_delete/);
  assert.match(ctx,/停止传输/);assert.match(ctx,/删除/);
  assert.match(app,/删除（先停止）/);
});

test('reopening the SSH transfer card reuses the same controls and binds resize once',()=>{
  let modal=null,moves=0,renders=0,layouts=0,bindings=0,polls=0;const visits=[];
  const root={input:{value:'keep-selection'}},container={appendChild(node){assert.equal(node,root);moves++}};
  const deck={key:'transfers'};
  const c=run({document:{getElementById:id=>id==='mo-ssh-transfers'?modal:id==='ssh-transfer-card'?container:null,querySelector:()=>root},
    xferPanelClose:()=>{},nav:page=>visits.push(page),workspaceInitFixedPage:()=>{},openMo:()=>{},rXferPage:()=>renders++,xferPollOnce:()=>polls++,
    workspaceLayout:{decks:new Map([['transfers',deck]])},workspaceApplyDeck:value=>{assert.equal(value,deck);layouts++},
    workspaceState:{},window:{addEventListener:()=>bindings++}});
  c.opsModal=()=>modal={classList:{add:()=>{},contains:()=>true}};
  c.workspaceOpenTransfers();c.workspaceOpenTransfers();
  assert.equal(moves,1);assert.equal(root.input.value,'keep-selection');assert.equal(renders,2);assert.equal(layouts,2);assert.equal(bindings,1);
  assert.deepEqual(visits,['monitor','monitor']);
  assert.equal(polls,2);
});

test('fast Bastion callback arriving before request ID is returned resolves immediately',async()=>{
  let timerCount=0;
  const result={ok:true,reused:true,user_id:'alice',session:{id:'remote'}};
  const c={bastionResultWaiters:{},bastionEarlyResults:new Map(),bastionSyncedMachineResults:new Map(),bastionSubmissions:0,bastionSubmissionUsers:Object.create(null),
    getActiveUserId:()=> 'alice',HAS_HTTP_BRIDGE:true,basTouchApplyLock:()=>{},
    setTimeout:()=>{timerCount++;return 1},clearTimeout:()=>{},
    testBridge:{api:{request_bastion:async()=>{await c.bastionResultCb('fast',result);return {ok:true,req_id:'fast'}}}}};
  c.window={cdpBackend:c.testBridge.api};
  vm.createContext(c);
  for(const name of ['basMachineResultKey','basWaitForResult','bastionResultCb','basApplyOne'])vm.runInContext(declared(name),c);
  const received=await c.basApplyOne({region:'AP',role:'manager'},{skipLock:true});
  assert.equal(received,result);assert.equal(timerCount,0);assert.equal(c.bastionEarlyResults.size,0);assert.equal(Object.keys(c.bastionResultWaiters).length,0);
});
test('registered Bastion callbacks clear their timeout and ignore another account',async()=>{
  let cleared=0;
  const c={bastionResultWaiters:{},bastionEarlyResults:new Map(),bastionSyncedMachineResults:new Map(),bastionSubmissions:0,getActiveUserId:()=> 'alice',setTimeout:()=>7,clearTimeout:id=>{assert.equal(id,7);cleared++}};
  vm.createContext(c);for(const name of ['basMachineResultKey','basWaitForResult','bastionResultCb'])vm.runInContext(declared(name),c);
  const pending=c.basWaitForResult('normal',{},'alice');
  await c.bastionResultCb('normal',{ok:true,user_id:'bob'});assert.ok(c.bastionResultWaiters.normal);assert.equal(cleared,0);
  const result={ok:true,user_id:'alice'};await c.bastionResultCb('normal',result);
  assert.equal(await pending,result);assert.equal(cleared,1);
});
test('missing Bastion callbacks recover the exact completed request for the signed-in owner',async()=>{
  const timers=new Map(),calls=[];
  let sequence=0;
  let reportedWrongOwner=false;
  const c={bastionResultWaiters:{},bastionEarlyResults:new Map(),bastionSyncedMachineResults:new Map(),
    getActiveUserId:()=> 'alice',setTimeout:fn=>{timers.set(++sequence,fn);return sequence},clearTimeout:id=>timers.delete(id),
    cdpApiCall:async(...args)=>{
      calls.push(args);
      const id=args[1];
      const wrong=id==='second'&&!reportedWrongOwner;
      if(wrong)reportedWrongOwner=true;
      return {status:'done',result:{ok:true,user_id:wrong?'bob':'alice',req_id:id,session:{id:'owned-'+id}}};
    }};
  vm.createContext(c);for(const name of ['basMachineResultKey','basWaitForResult','bastionResultCb'])vm.runInContext(declared(name),c);
  const first=c.basWaitForResult('first',{region:'AP',role:'manager'},'alice');
  const second=c.basWaitForResult('second',{region:'AP',role:'worker1'},'alice');
  const third=c.basWaitForResult('third',{region:'AP',role:'worker2'},'alice');
  await c.bastionResultCb('first',{ok:true,user_id:'alice',session:{id:'owned-first'}});
  assert.equal((await first).session.id,'owned-first');
  await timers.get(2)();
  assert.ok(c.bastionResultWaiters.second);
  await timers.get(3)();
  assert.equal((await third).session.id,'owned-third');
  await timers.get(4)();
  assert.equal((await second).session.id,'owned-second');
  assert.deepEqual(calls,['second','third','second'].map(id=>['get_bastion_request_result',id,'alice']));
});
test('restoring pending candidate labels reads local state without full OCI sync',async()=>{
  const calls=[];
  const c=run({getActiveUserId:()=> 'alice',workspaceHasBackend:()=>true,document:{getElementById:()=>null},cdpApiCall:async name=>{calls.push(name);return {ok:true,items:[{id:'pending'}]}}});
  await c.basRestoreCandidates();await c.basRestoreCandidates();
  assert.deepEqual(calls,['get_unverified_bastion_sessions']);
});
test('manual import removes successful candidates even when another candidate fails',async()=>{
  const selected=[{value:'good',dataset:{region:'AP'}},{value:'bad',dataset:{region:'EU'}}],attest={checked:true},button={};
  let recorded=null,rendered='';
  const c=run({SESS:[],getActiveUserId:()=> 'alice',document:{getElementById:id=>id==='bas-attest-owner'?attest:id==='bas-import-candidates'?button:null,querySelectorAll:selector=>selector.includes(':checked')?selected:[...selected,attest]},
    cdpApiCall:async(name,region,id)=>name==='get_unverified_bastion_sessions'?{ok:true,items:[{id:'bad',region:'EU',can_confirm:true}]}:id==='good'?{ok:true,session:{id:'good',region:'AP'},sessions:[{id:'good'}]}:{ok:false,error:'expired'},
    rBasContent:()=>{},updBdgB:()=>{},updDsSess:()=>{},rMonMchList:()=>{},toast:()=>{},workspaceRecordManualConfirmation:(...args)=>recorded=args});
  c.basRenderCandidates=message=>rendered=message;
  vm.runInContext("basRequests.user='alice';basRequests.candidates=[{id:'good',region:'AP',can_confirm:true},{id:'bad',region:'EU',can_confirm:true}]",c);
  await c.basImportCandidates();
  assert.equal(recorded[0].length,1);assert.equal(recorded[1].length,1);assert.equal(recorded[2].length,1);assert.ok(rendered.includes('已导入 1 个'));
  assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(basRequests.candidates.map(r=>r.id))',c)),['bad']);
  assert.equal(vm.runInContext("!!basRequests.importingUsers['alice']",c),false);
});
test('personal session outranks the pinned fallback and a pinned fallback outranks a longer TTL until expiry',()=>{
  const long={id:'long',region:'AP',role:'manager',expire_time:new Date(Date.now()+7200000).toISOString()},manual={id:'manual',region:'AP',role:'manager',preferred_for_machine:true,expire_time:new Date(Date.now()+3600000).toISOString()};
  const owned={...manual,id:'owned',preferred_for_machine:false,ownership_verified:'created',local_applied_by_id:'alice',expire_time:new Date(Date.now()+5000).toISOString()};
  const c=run({SESS:[long,manual,owned],getActiveUserId:()=> 'alice'});
  vm.runInContext(declared('getMchBastionSess'),c);
  const machine={region:'AP',role:'manager'};
  assert.equal(c.getMchBastionSess(machine).id,'owned');
  assert.equal(c.basCandidateRecommendation(long).label,'本人会话仍有效');
  owned.expire_time=new Date(Date.now()-1000).toISOString();
  assert.equal(c.getMchBastionSess(machine).id,'manual');
  assert.equal(c.basCandidateRecommendation(long).recommended,false);
  manual.expire_time=owned.expire_time;
  assert.equal(c.getMchBastionSess(machine).id,'long');
});

test('Bastion candidate dialog names sessions, selects only eligible rows and exposes cleanup',()=>{
  let html='';const inputs=[{checked:false,disabled:false},{checked:false,disabled:true}],button={disabled:true},attest={checked:true};
  const future=new Date(Date.now()+3600000).toISOString(),currentFuture=new Date(Date.now()+1800000).toISOString();
  const c=run({SESS:[{id:'current',region:'AP',role:'manager',session_name:'当前本机会话',expire_time:currentFuture}],escH:value=>String(value),fmt:()=> '2026/11/10 18:00',
    sStatus:row=>new Date(row.expire_time)>Date.now()?'ok':'dead',sLeft:row=>row.id==='current'?'30m 0s':'1h 0m',basBreathLbl:state=>({ok:'有效',dead:'已过期'}[state]||state),document:{
    getElementById:id=>id==='bas-import-candidates'?button:id==='bas-attest-owner'?attest:null,
    querySelector:()=>inputs.find(input=>input.checked&&!input.disabled)||null,
    querySelectorAll:()=>inputs.filter(input=>!input.disabled)}});
  c.opsModal=(id,title,body)=>{html=body;return {}};
  vm.runInContext(`basRequests.candidates=[{id:'good',region:'AP',role:'manager',session_name:'OCI production manager',can_confirm:true,validation_pending:true,expire_time:'${future}'},{id:'bad',region:'EU',role:'worker',can_confirm:false,reason:'密钥不匹配'}]`,c);
  c.basRenderCandidates();
  assert.ok(html.includes('OCI production manager'));assert.ok(html.includes('全选可确认'));assert.ok(html.includes('清理不可导入 · 1'));
  assert.ok(html.includes('待确认会话'));assert.ok(html.includes('本机当前'));assert.ok(html.includes('剩余 1h 0m'));assert.ok(html.includes('当前本机会话'));
  assert.ok(html.includes('非本人申请会话，请及时检查会话有效性，尽量使用本人申请会话'));
  assert.ok(html.includes('这里只显示远程当前有效会话'));assert.ok(html.includes('导入时核验'));
  c.basSelectConfirmable(true);assert.equal(inputs[0].checked,true);assert.equal(inputs[1].checked,false);assert.equal(button.disabled,false);
  c.basSelectConfirmable(false);assert.equal(button.disabled,true);
});
test('an open Bastion candidate dialog updates in place without reopening or losing review state',()=>{
  let bodyHtml='',footerHtml='',opens=0;
  const oldInput={value:'keep',dataset:{region:'AP'},checked:true},oldAttest={checked:false};
  const body={scrollTop:41},grid={scrollTop:27},footer={};
  Object.defineProperty(body,'innerHTML',{set:value=>{bodyHtml=value}});Object.defineProperty(footer,'innerHTML',{set:value=>{footerHtml=value}});
  const modal={classList:{contains:name=>name==='open'},contains:()=>false,setAttribute:()=>{},querySelector:selector=>({'.md-bd':body,'.md-ft':footer,'.bas-record-grid':grid,'#bas-attest-owner':oldAttest}[selector]||null),querySelectorAll:selector=>selector==='input[data-region]'?[oldInput]:[]};
  const button={disabled:true},currentAttest={checked:false};
  const document={activeElement:null,getElementById:id=>id==='mo-bas-candidates'?modal:id==='bas-import-candidates'?button:id==='bas-attest-owner'?currentAttest:null,querySelector:()=>oldInput,querySelectorAll:()=>[oldInput]};
  const c=run({SESS:[],document,escH:value=>String(value),fmt:value=>String(value)});c.opsModal=()=>{opens++;return modal};
  vm.runInContext("basRequests.candidates=[{id:'keep',region:'AP',role:'worker',session_name:'本人会话',can_confirm:true}]",c);
  c.basRenderCandidates('同步失败：OCI 暂时不可用');
  assert.equal(opens,0);assert.equal(body.scrollTop,41);assert.equal(grid.scrollTop,27);
  assert.match(bodyHtml,/value="keep"[^>]*checked/);assert.ok(bodyHtml.includes('同步失败：OCI 暂时不可用'));
  assert.ok(!/id="bas-attest-owner" checked/.test(footerHtml));
});
test('remote-mismatch sessions are labelled invalid even before their original expiry',()=>{
  const c={sStatus:()=> 'dead',sLeft:()=> '1h 0m',basBreathLbl:()=> '已过期'};
  vm.createContext(c);for(const name of ['basSessionInvalid','basSessionStateLabel','basSessionRemaining'])vm.runInContext(declared(name),c);
  const row={lifecycle_state:'INVALID',invalid_reason:'远程同步未匹配到该本地会话',expire_time:new Date(Date.now()+3600000).toISOString()};
  assert.equal(c.basSessionStateLabel(row),'已失效');assert.equal(c.basSessionRemaining(row),'已失效');
});
test('Bastion rows keep only detail and delete actions without applicant or local request id clutter',()=>{
  const rowSource=declared('basMchRowHtml');
  assert.ok(rowSource.includes('showSessDetail('));assert.ok(rowSource.includes('delSess('));
  assert.ok(!rowSource.includes('cpSess('));assert.ok(!rowSource.includes('renewSess('));assert.ok(!rowSource.includes('basApplyOneMch('));
  assert.ok(!rowSource.includes('申请人 '));assert.ok(!rowSource.includes('本机 ID'));assert.ok(rowSource.includes('basSessionProgressHtml'));
  const c={getActiveUserId:()=> 'aaa',getUserById:id=>id==='bbb'?{login:'bbb'}:null};
  vm.createContext(c);vm.runInContext(declared('basSessionInvalid'),c);vm.runInContext(declared('basSessionSourceMeta'),c);
  const meta=c.basSessionSourceMeta({ownership_verified:'created',local_request_id:'bas_123',local_applied_by_id:'bbb',synced_at:'now'});
  assert.ok(meta.text.includes('本机申请'));assert.ok(meta.text.includes('本系统用户 bbb'));assert.ok(meta.text.includes('已同步'));assert.ok(!meta.text.includes('手动确认'));
  const css=fs.readFileSync(path.join(root,'frontend', 'workspace_ui.css'),'utf8');
  assert.match(css,/\.ws-bastion \.bas-mch-tbl th\{[^}]*position:static/);
  const layout=fs.readFileSync(path.join(root,'frontend', 'workspace_layout.css'),'utf8');
  assert.match(layout,/\.bas-mch-tbl \.ws-bas-region>td \{[^}]*position:static;[^}]*top:auto/);
  assert.match(app,/\.bas-list-tbl tr\.bas-rgn-hd td\{[^}]*position:static;top:auto/);
});
test('clearing nonimportable candidates calls local cleanup and keeps eligible rows',async()=>{
  const calls=[],review={hidden:false,textContent:''},clear={disabled:false,textContent:'',isConnected:false};let message='';
  const c=run({getActiveUserId:()=> 'alice',document:{getElementById:id=>id==='bas-review-sync'?review:id==='bas-clear-unimportable'?clear:null,querySelectorAll:()=>[]},
    cdpApiCall:async(name,user)=>{calls.push([name,user]);return {ok:true,cleared:1,items:[{id:'good',region:'AP',can_confirm:true}]}},toast:()=>assert.fail('unexpected error')});
  c.basRenderCandidates=text=>message=text;
  vm.runInContext("basRequests.user='alice';basRequests.candidates=[{id:'bad',region:'AP',can_confirm:false},{id:'good',region:'AP',can_confirm:true}]",c);
  await c.basClearNonimportable();
  assert.deepEqual(calls,[['dismiss_nonimportable_bastion_candidates','alice']]);
  assert.ok(message.includes('已清理 1 个'));assert.equal(review.textContent,'待确认会话 · 1');
  assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(basRequests.candidates.map(r=>r.id))',c)),['good']);
});
test('Bastion auto-confirm preferences do not trigger or schedule OCI sync',()=>{
  const values=new Map();let syncs=0,intervals=0;
  const storage={getItem:key=>values.get(key)||null,setItem:(key,value)=>values.set(key,value)};
  const c=run({opsUser:()=> 'alice',localStorage:storage,sessionStorage:storage,
    document:{getElementById:()=>null,querySelectorAll:()=>[]},workspaceState:{syncing:false},
    workspaceSyncSessions:()=>{syncs++},setInterval:()=>{intervals++;return intervals}});
  c.basInitAutoSync();c.basToggleAutoSync(true);c.basSetAutoSyncMode('confirmable');
  assert.equal(syncs,0);assert.equal(intervals,0);
});


test('monitor recent machines follow access order and remain account-local',()=>{
  let user='a';
  const store=new Map(),c=vm.createContext({monRtState:{},opsUser:()=>user,
    localStorage:{getItem:key=>store.get(key),setItem:(key,value)=>store.set(key,value)}});
  for(const name of ['nmRecentKeys','nmRememberInstance'])vm.runInContext(declared(name),c);
  for(const key of ['m:a','m:b','m:a'])c.nmRememberInstance(key);
  assert.deepEqual([...c.nmRecentKeys()],['m:a','m:b']);
  user='b';
  assert.deepEqual([...c.nmRecentKeys()],[]);
  user='a';
  c.nmRememberInstance('m:a',true);
  assert.deepEqual([...c.nmRecentKeys()],['m:b']);
});
test('monitor mounts archive charts inline and discards the previous node on switch',()=>{
  const opened=[],panel={append(el){this.child=el},insertAdjacentHTML(_,html){this.innerHTML+=html}};
  const state={nmTabId:'m:a'};
  const c=vm.createContext({monRtState:state,monRtIsPage:()=>true,
    document:{getElementById:id=>id==='nm-trends'?panel:null,createElement:()=>({})},
    nodeBoardHistory:(key,range,root)=>{assert.equal(root,panel.child);opened.push(key)}});
  vm.runInContext(declared('nmOpenNodeHistory'),c);
  state.nmTabId='h:direct';
  c.nmOpenNodeHistory('h:direct');
  assert.match(panel.innerHTML,/没有节点归档/);
  c.nmOpenNodeHistory('m:a');
  state.nmTabId='m:b';
  c.nmOpenNodeHistory('m:b');
  assert.deepEqual(opened,['m:b']);
  assert.doesNotMatch(panel.innerHTML,/没有节点归档/);
});

test('flat alert history filters the full archive and shows rows immediately',async()=>{
  const calls=[],list={},note={};
  const fields={'ma-history-list':list,'ma-history-note':note,'ma-history-status':{value:'recovered'},
    'ma-history-level':{value:'critical'},'ma-history-kind':{value:'resource'}};
  const c=run({document:{getElementById:id=>fields[id]},getActiveUserId:()=> 'viewer',
    workspaceIcon:()=>'',escH:String,opsmonAlertLevel:()=> 'critical',opsmonAlertLevelLabel:()=> '紧急',
    opsmonApi:async(...args)=>{calls.push(args);return {items:[{id:'e1',event:'CPU 92%',status:'recovered',at:'2026-12-21 09:13:21'}],total:1,pages:1}}});
  await c.monitorAlertsLoadHistory();
  assert.deepEqual({...calls[0][4]},{mode:'history_list',status:'recovered',level:'critical',kind:'resource'});
  assert.match(list.innerHTML,/ma-flat-log[\s\S]*CPU 92%/);
  assert.doesNotMatch(list.innerHTML,/ma-record-group/);
  assert.equal(note.textContent,'共 1 条');
});
