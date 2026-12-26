// Offline transport for the review copy only. No credentials, production data or live calls.
(() => {
  'use strict';
  const pages = 'dashboard bastion monitor deploy milestones upload nodeboard monitoralerts nodemon dkops swarm scripts opsmon notify scheduler logs users external-api config'.split(' ');
  const user = {id:'prototype',login:'admin',name:'演示管理员',role_id:'admin',enabled:true};
  const regions = {};
  const machines = [];
  for (const [code,name] of Object.entries({CN:'中国大陆',AP:'亚太-新加坡',NA:'北美-圣何塞',EU:'欧洲-法兰克福'})) {
    const roles = ['manager','worker1','worker2'];
    if (code==='CN') roles.push('预发中国','pass','worker3','worker4','worker5');
    const rows = roles.map((role,i)=>{
      const id = String(100+machines.length);
      const row = {id,role,ip:'192.0.2.'+(machines.length+1),deploy_role:i===0?'manager':role.startsWith('worker')?'worker':'standalone_swarm',conn_type:code==='CN'?'direct':'bastion',owner_user_id:user.id,visibility:'public',enabled:true};
      machines.push({...row,region:code,label:name+' '+role,key:JSON.stringify([code,role])});
      return row;
    });
    regions[code]={name,bastion_host:code==='CN'?'':'bastion.example.invalid',type:code==='CN'?'ssh':'bastion',machines:rows,owner_user_id:user.id,visibility:'public',ssh_user:'ops'};
  }
  const groups=Object.entries(regions).map(([id,r])=>({id,name:r.name,machine_ids:r.machines.map(m=>id+':'+m.role),enabled:true}));
  const now=Date.parse('2026-12-14T20:42:00+08:00'),iso=ms=>new Date(ms).toISOString();
  const services=['dns-boss','nginx','redis','nacos','mysql','kafka-map'];
  const versions=['1.2.7_release','1.20.2','6.0','v2.0.3','8.0.11','latest'];
  const containers=services.map((s,i)=>({ID:'c0de1200000'+i,Names:'qc_'+s+'.1',Image:s+':'+versions[i],Status:i?'Up 3 weeks':'Up 44 hours (healthy)',State:'running',CreatedAt:iso(now-86400000*(i?21:2)),Ports:['8080','80','6379','8848','3306','9000'][i]+'/tcp'}));
  const stats=containers.map((c,i)=>({ID:c.ID,Name:c.Names,CPUPerc:[28.6,18.45,2.14,.46,4.85,.08][i]+'%',MemPerc:[79.04,7.11,2.78,90.60,17.38,6.59][i]+'%',MemUsage:['1.976GiB / 2.5GiB','72.85MiB / 1GiB','56.99MiB / 2GiB','927.7MiB / 1GiB','711.8MiB / 4GiB','506.4MiB / 7.5GiB'][i],NetIO:'32MB / 8MB',BlockIO:'24MB / 60MB',PIDs:38+i}));
  function sample(m) {
    const i=Number(m.id)-100;
    return {...monRtMockSection('overview'),hostname:m.role,cpu:[11.3,3.8,4.6,35.2,98][i]??(i*17%60),mem_used:Math.round(16384000*([57.1,73.5,60.8,75.7,94][i]??(i*7%48+30))/100),disk_pct:[43.4,23.5,51.9,67.5,71][i]??42,disk_total:200000000,disk_used:([43.4,23.5,51.9,67.5,71][i]??42)*2000000};
  }
  function resources(m) {
    const docker=monRtMockSection('docker').docker;
    const swarm={active:true,control:m.role==='manager',state:'active',nodes:regions[m.region].machines.slice(0,3).map((x,i)=>({ID:'node'+i,Hostname:x.role,Status:'Ready',Availability:'Active',ManagerStatus:i?'':'Leader',EngineVersion:'24.0.5'})),services:containers.map((c,i)=>({ID:'svc'+i,Name:'qc_'+services[i],Mode:'replicated',Replicas:'1/1',Image:c.Image})),stacks:[{Name:'qc',Services:6}]};
    Object.assign(docker,{containers,stats,swarm,images:services.map((s,i)=>({Repository:s,Tag:versions[i],Size:(98+i*42)+'MB',ID:'sha256:abcd0000000'+i,CreatedAt:containers[i].CreatedAt})),networks:[{Name:'qc_default',Driver:'overlay',Scope:'swarm',ID:'ac1255010021'}],volumes:[{Name:'mysql-data',Driver:'local',Scope:'local'}]});
    const procs=[{pid:2144377,name:'java',workload:'dns-boss.jar',container_name:containers[0].Names,cpu:28.6,mem:12.4,rss_kb:2071986},{pid:455276,name:'java',workload:'nacos-server.jar',container_name:containers[3].Names,cpu:.46,mem:5.7,rss_kb:949965},{pid:3848572,name:'node',docker_association:'none',cpu:3.2,mem:3.4,rss_kb:557056}];
    return {docker,procs,disk:monRtMockSection('disk').disk,swarm};
  }
  const alerts=[
    [1,'采集心跳中断','采集心跳','180 秒','120 秒','critical'],
    [4,'CPU 使用率过高','CPU 使用率','98%','90%','critical'],
    [1,'内存使用率过高','内存使用率','73.5%','70%','important'],
    [3,'磁盘使用率过高','磁盘使用率','67.5%','65%','important'],
    [9,'内存使用率过高','内存使用率','82%','80%','important'],
    [11,'CPU 使用率已恢复','CPU 使用率','7%','85%','important'],
    [14,'磁盘使用率过高','磁盘使用率','81%','80%','important']
  ].map(([idx,event,metric,value,threshold,level,other],i)=>{
    const m=machines[idx],group=regions[m.region].name;
    return {id:'a'+i,group,group_id:m.region,group_key:m.region,name:event,event,metric,value,threshold,level,alert_level:level,notify_count:1,status:i===5?'recovered':'alert',at:new Date(i===0?now+180000:now-(i+1)*360000).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}),count:other?2:1,ids:other?[idx,other]:[idx]};
  });
  for(const e of alerts)e.source='全部机器';
  alerts.unshift(...[
    [1,'20:48:00','Docker 服务已恢复','服务状态','运行中','',true],
    [1,'20:42:00','Docker 服务异常重启','5 分钟重启','3 次','2 次',true],
    [1,'20:40:00','内存使用率过高','内存使用率','94%','90%'],
    [2,'20:38:42','CPU 使用率过高','CPU 使用率','96%','90%'],
    [1,'20:38:00','CPU 使用率过高','CPU 使用率','98.2%','90%']
  ].map(([idx,t,event,metric,value,threshold,log],i)=>({...alerts[1],id:'a'+(7+i),ids:[idx],at:'2026-12-14 '+t,event,name:event,metric,value,threshold,log,source:'采集机器池',service:log?'qc_cloud-app.1':'',status:i?'alert':'recovered'})));
  alerts.sort((a,b)=>b.at.localeCompare(a.at));
  function node(i){
    const m=machines[i],r=resources(m);
    return {region:m.region,role:m.role,machine_id:m.id,name:m.label,label:m.label,stats:sample(m),containers,container_stats:stats,procs:r.procs,cpu_top:r.procs};
  }
  function record(e){
    const rows=e.ids.map(i=>{
      const row=node(i);
      const stamp=Date.parse(e.at.replace(' ','T')+'+08:00')/1000;
      if(i===1){
        const cpu={a11:98.2,a7:22.5}[e.id]??67.4;
        Object.assign(row.stats,{cpu,mem_total:7864320,mem_used:Math.round(7864320*(['a7','a11'].includes(e.id)?0.74:0.94)),disk_total:206569472,disk_pct:71,disk_used:146664325});
        row.containers=containers.slice(0,1).map(c=>({...c,Names:'qc_cloud-app.1',Image:'cloud-app-prod:3.6.3',Status:e.id==='a8'?'Restarting':'Up'}));
        row.container_stats=[{...stats[0],Name:'qc_cloud-app.1',CPUPerc:e.id==='a7'?'17.6%':'166.2%',MemPerc:'85.3%',MemUsage:'1.28GiB / 1.5GiB'}];
      }
      row.last_known=e.id==='a0';
      row.sampled_at=stamp-(row.last_known?180:0);
      if(e.metric==='CPU 使用率')row.stats.cpu=parseFloat(e.value);
      if(e.metric==='内存使用率')row.stats.mem_used=Math.round(row.stats.mem_total*parseFloat(e.value)/100);
      if(e.metric==='磁盘使用率'){
        row.stats.disk_pct=parseFloat(e.value);
        row.stats.disk_used=row.stats.disk_total*row.stats.disk_pct/100;
      }
      return row;
    });
    return {...e,machines:rows,deliveries:[{channel_name:'钉钉',account_name:'运维组',title:e.event,body:e.group+' · '+e.metric+' '+e.value,ok:true}]};
  }
  function history(args){
    const f=args.find(x=>x?.mode)||{};
    let rows=alerts.filter(e=>(!f.group||e.group_key===f.group)&&(!f.machine||e.ids.some(i=>machines[i].key===f.machine))&&(!f.level||f.level==='all'||e.level===f.level)&&(!args[2]||[e.group,e.event,...e.ids.map(i=>machines[i].label)].join(' ').includes(args[2])));
    let items=rows.map(record);
    if(f.mode==='history_groups')items=groups.flatMap(g=>{
      const list=rows.filter(e=>e.group_key===g.id),e=list[0];
      return e?[{key:g.id,name:g.name,count:list.length,latest_at:e.at,latest_level:e.level,latest_event:e.event,latest_status:e.status,latest:record(e)}]:[];
    });
    return {ok:true,items:items.slice(0,args[1]||15),machines:machines.filter(m=>m.region===f.group),total:items.length,pages:1,page:1};
  }
  function config(){
    const cfg=structuredClone(DEF_CFG);
    Object.assign(cfg,{users:[user],roles:[{id:'admin',name:'管理员',perms:['*']}],regions,nodeboard_groups:groups,nodeboard:{view:'list',interval:5000,selected:machines.map(m=>'m:'+m.region+':'+m.role)}});
    cfg.ops_monitor??={};
    cfg.ops_monitor.node_alerts={...cfg.ops_monitor.node_alerts,groups:[{id:'machine_pool',name:'采集机器池',machine_ids:machines.map(m=>m.region+':'+m.role),enabled:true},...groups],enabled:true,rules:[{"channels": ["inbox"], "channel_account_ids": {"inbox": "acc_inbox"}, "channel_template_ids": {"inbox": "tpl_shared_inbox"}, "notify_ways": [{"account_id": "acc_inbox", "template_id": "tpl_shared_inbox", "id": "pool_cpu_0"}], "id": "pool_cpu", "name": "CPU 使用率过高", "type": "resource", "enabled": true, "machine_id": "", "group_id": "machine_pool", "group_ids": ["machine_pool"], "aggregate": "any", "metric": "cpu", "service_name": "", "snapshot_top": true, "snapshot_docker": true, "analysis": {"mode": "auto"}, "duration_sec": 60, "duration_unit": "seconds", "cooldown_min": 360, "cooldown_sec": 21600, "cooldown_unit": "minutes", "alert_level": "normal", "threshold": 80, "op": "gte", "alert_levels": [{"alert_level": "normal", "threshold": 80, "op": "gte", "duration_sec": 60, "duration_unit": "seconds", "cooldown_min": 360, "cooldown_sec": 21600, "cooldown_unit": "minutes"}, {"alert_level": "important", "threshold": 90, "op": "gte", "duration_sec": 30, "duration_unit": "seconds", "cooldown_min": 60, "cooldown_sec": 3600, "cooldown_unit": "minutes"}, {"alert_level": "critical", "threshold": 95, "op": "gte", "duration_sec": 0, "duration_unit": "seconds", "cooldown_min": 10, "cooldown_sec": 600, "cooldown_unit": "minutes"}]}, {"channels": ["inbox"], "channel_account_ids": {"inbox": "acc_inbox"}, "channel_template_ids": {"inbox": "tpl_shared_inbox"}, "notify_ways": [{"account_id": "acc_inbox", "template_id": "tpl_shared_inbox", "id": "pool_disk_0"}], "id": "pool_disk", "name": "磁盘使用率过高", "type": "resource", "enabled": true, "machine_id": "", "group_id": "machine_pool", "group_ids": ["machine_pool"], "aggregate": "any", "metric": "disk", "service_name": "", "snapshot_top": true, "snapshot_docker": true, "analysis": {"mode": "auto"}, "duration_sec": 60, "duration_unit": "seconds", "cooldown_min": 360, "cooldown_sec": 21600, "cooldown_unit": "minutes", "alert_level": "normal", "threshold": 70, "op": "gte", "alert_levels": [{"alert_level": "normal", "threshold": 70, "op": "gte", "duration_sec": 60, "duration_unit": "seconds", "cooldown_min": 360, "cooldown_sec": 21600, "cooldown_unit": "minutes"}, {"alert_level": "important", "threshold": 80, "op": "gte", "duration_sec": 30, "duration_unit": "seconds", "cooldown_min": 60, "cooldown_sec": 3600, "cooldown_unit": "minutes"}, {"alert_level": "critical", "threshold": 90, "op": "gte", "duration_sec": 0, "duration_unit": "seconds", "cooldown_min": 10, "cooldown_sec": 600, "cooldown_unit": "minutes"}]}, {"channels": ["inbox"], "channel_account_ids": {"inbox": "acc_inbox"}, "channel_template_ids": {"inbox": "tpl_shared_inbox"}, "notify_ways": [{"account_id": "acc_inbox", "template_id": "tpl_shared_inbox", "id": "pool_mem_0"}], "id": "pool_mem", "name": "内存使用率过高", "type": "resource", "enabled": true, "machine_id": "", "group_id": "machine_pool", "group_ids": ["machine_pool"], "aggregate": "any", "metric": "mem", "service_name": "", "snapshot_top": true, "snapshot_docker": true, "analysis": {"mode": "auto"}, "duration_sec": 30, "duration_unit": "seconds", "cooldown_min": 360, "cooldown_sec": 21600, "cooldown_unit": "minutes", "alert_level": "normal", "threshold": 70, "op": "gte", "alert_levels": [{"alert_level": "normal", "threshold": 70, "op": "gte", "duration_sec": 30, "duration_unit": "seconds", "cooldown_min": 360, "cooldown_sec": 21600, "cooldown_unit": "minutes"}, {"alert_level": "important", "threshold": 80, "op": "gte", "duration_sec": 10, "duration_unit": "seconds", "cooldown_min": 60, "cooldown_sec": 3600, "cooldown_unit": "minutes"}, {"alert_level": "critical", "threshold": 90, "op": "gte", "duration_sec": 0, "duration_unit": "seconds", "cooldown_min": 10, "cooldown_sec": 600, "cooldown_unit": "minutes"}]}, {"channels": ["inbox"], "channel_account_ids": {"inbox": "acc_inbox"}, "channel_template_ids": {"inbox": "tpl_shared_inbox"}, "notify_ways": [{"account_id": "acc_inbox", "template_id": "tpl_shared_inbox", "id": "pool_heartbeat_0"}], "id": "pool_heartbeat", "name": "节点失联 · 采集心跳中断", "type": "heartbeat", "enabled": true, "machine_id": "", "group_id": "machine_pool", "group_ids": ["machine_pool"], "aggregate": "any", "metric": "", "service_name": "", "snapshot_top": true, "snapshot_docker": true, "analysis": {"mode": "auto"}, "duration_sec": 180, "duration_unit": "seconds", "cooldown_min": 30, "cooldown_sec": 1800, "cooldown_unit": "minutes", "alert_level": "critical", "threshold": 0, "op": "gte"}, {"channels": ["inbox"], "channel_account_ids": {"inbox": "acc_inbox"}, "channel_template_ids": {"inbox": "tpl_shared_inbox"}, "notify_ways": [{"account_id": "acc_inbox", "template_id": "tpl_shared_inbox", "id": "pool_docker_0"}], "id": "pool_docker", "name": "Docker 服务宕机", "type": "docker_service", "enabled": true, "machine_id": "", "group_id": "machine_pool", "group_ids": ["machine_pool"], "aggregate": "any", "metric": "", "service_name": "*", "snapshot_top": true, "snapshot_docker": true, "analysis": {"mode": "auto"}, "duration_sec": 120, "duration_unit": "seconds", "cooldown_min": 30, "cooldown_sec": 1800, "cooldown_unit": "minutes", "alert_level": "critical", "threshold": 0, "op": "gte"}, {"channels": ["inbox"], "channel_account_ids": {"inbox": "acc_inbox"}, "channel_template_ids": {"inbox": "tpl_shared_inbox"}, "notify_ways": [{"account_id": "acc_inbox", "template_id": "tpl_shared_inbox", "id": "pool_replicas_0"}], "id": "pool_replicas", "name": "Swarm 副本数异常", "type": "swarm_restart", "enabled": true, "machine_id": "", "group_id": "machine_pool", "group_ids": ["machine_pool"], "aggregate": "any", "metric": "", "service_name": "*", "snapshot_top": true, "snapshot_docker": true, "analysis": {"mode": "auto"}, "duration_sec": 120, "duration_unit": "seconds", "cooldown_min": 30, "cooldown_sec": 1800, "cooldown_unit": "minutes", "alert_level": "critical", "threshold": 0, "op": "gte"}]};
    return cfg;
  }
  const deployments=services.slice(0,4).map((svc,i)=>({
    id:'demo-'+i,region:'CN',region_name:'中国大陆',kind:'deploy',phase:'full',status:'ok',services:{[svc]:versions[i]},
    start:iso(now-(i+1)*3600000-90000),end:iso(now-(i+1)*3600000),summary:'滚动更新已收敛',machines:['manager','worker1','worker2']
  }));
  const milestones=deployments.map((d,i)=>({svc:services[i],latest_ver:versions[i],latest_end:d.end,versions:[
    {ver:versions[i],end:d.end,release_id:d.id,release_region:'CN',regions:[{region:'CN',end:d.end,status:'ok'}],common_changes:[]}
  ]}));
  const blocked={ok:false,error:'离线原型仅预览，此操作未执行'};
  async function rpc(name,args=[]){
    switch(name){
      case 'get_dashboard_node_alerts':return {ok:true,alerts:alerts.filter(e=>e.status!=='recovered').map(e=>({...record(e),rule_name:e.name,trigger_count:1})),errors:[]};
      case 'get_config':return config();
      case 'get_app_info':return {timezone:'Asia/Shanghai',version:'原型'};
      case 'web_auth_login':return {ok:true,user};
      case 'web_auth_logout':return {ok:true};
      case 'dismiss_nonimportable_bastion_candidates':case 'save_user_prefs':case 'sync_bastion_sessions':return {ok:true,items:[],sessions:[]};
      case 'get_sessions':case 'get_minio_xfer_history':return [];
      case 'get_logs':return deployments.map((d,i)=>JSON.stringify({v:2,level:'INFO',time:d.end,module:'部署',actor:user.name,actor_id:user.id,action:'发布 '+services[i],detail:d.summary,result:'成功'}));
      case 'get_deploy_history':return structuredClone(deployments);
      case 'list_milestone_overview':return {ok:true,services:structuredClone(milestones),kinds:[]};
      case 'get_upload_history':return deployments.map((d,i)=>({id:d.id,time:d.start,minio_code:'HK',bkt:'release',files:[{name:services[i]+'-'+versions[i]+'.tar.gz',size:135000000+i*1000000,ok:true}]}));
      case 'get_machine_pool_snapshots':return {ok:true,items:machines.map(m=>({...m,managed:true,state:'ok',source:'redis',sampled_at:Date.now()/1000,stats:sample(m),resources:resources(m),swarm:{collected_at:Date.now()/1000,snapshot:{ok:true,...resources(m).swarm,local:{node_id:"node0",control:true},tasks:[],networks:[]}}}))};
      case 'list_ops_alert_records':return history(args);
      case 'get_ops_alert_record':{
        const e=alerts.find(x=>x.id===args[0]);
        if(!e)return blocked;
        const item=record(e);
        const analysis={has_nodes:true,history_status:'snapshot',machines:item.machines.map(x=>({...x,points:[]})),
          pipelines:[{title:e.event,nodes:item.machines.map(x=>({
            facts:[{label:e.metric,value:e.value,source:'模拟告警记录'}, {label:'阈值',value:e.threshold,source:'规则配置'}],
            gaps:x.last_known?['心跳中断后无采样，需核对系统日志']:[] }))}]};
        return {ok:true,item,analysis,snapshot:{event:item,nodes:item.machines}};
      }
      case 'delete_ops_alert_record':{
        const i=alerts.findIndex(e=>e.id===args[0]);if(i>=0)alerts.splice(i,1);
        return {ok:i>=0};
      }
      case 'ssh_node_stats':return {ok:true,stats:monRtMockSection(args[1])};
      case 'ssh_node_disk_top':return {ok:true,stats:monRtMockSection('disk_top')};
      default:return /^(get_|list_|query_|read_)/.test(name)?{ok:true,items:[],total:0,pages:1}:blocked;
    }
  }
  window.__CDP_WEB_MODE__=window.__CDP_MACHINE_POOL__=true;
  document.documentElement.classList.add('cdp-web-mode');
  window.cdpWebSession=async()=>({user});
  window.cdpWebRpcWithSignal = rpc;
  window.cdpBackend=new Proxy({}, {get:(_,name)=>(...args)=>rpc(name,args)});
  window.open=()=>null;
  window.cdpAccountHeaders=(headers={})=>headers;
  window.fetch=async (input,options={})=>{
    const u=new URL(String(input),'https://offline.invalid');
    if(options.method&&options.method!=='GET')return Response.json(blocked,{status:403});
    if(u.pathname.endsWith('/email_layouts.json'))return Response.json(EMAIL_LAYOUTS);
    if(u.pathname.endsWith('/jobs'))return Response.json({ok:true,items:['余额检查','证书巡检','配置备份'].map((task_name,i)=>({id:String(i+1),task_name,schedule_type:'daily',enabled:true,next_run_at:iso(now+3600000*(i+1)),managed:true}))});
    if(u.pathname.startsWith('/api/v1/jobs/runs'))return Response.json({ok:true,items:[]});
    if(u.pathname.startsWith('/api/v1/integrations/')){
      const apps=[{id:'demo',name:'运维集成',enabled:true,user_id:user.id,capabilities:['collect','files']}];
      return Response.json({ok:true,items:u.pathname.endsWith('/apps')?apps:[],item:{configured:false},total:0});
    }
    if(u.pathname.endsWith('/machines/samples')){
      const q=u.searchParams,end=Date.parse(q.get('end'))||now,start=Date.parse(q.get('start'))||end-60000*({'15m':15,'6h':360,'24h':1440,'7d':10080,'30d':43200}[q.get('window')]||60);
      const items=Array.from({length:121},(_,i)=>({sampled_at:iso(start+i*(end-start)/120),cpu_percent:12+7*Math.sin(i*.47)+((i%29===0)?45:0),memory_percent:57+Math.sin(i/8),disk_percent:43.4,swap_percent:7,load_1:.5}));
      return Response.json({ok:true,items,range_start:iso(start),range_end:iso(end),archived_through:iso(end),bucket_seconds:(end-start)/120000});
    }
    return Response.json(blocked,{status:403});
  };
  document.addEventListener('click',e=>{
    const link=e.target.closest?.('a[href]');
    if(link&&!link.getAttribute('href').startsWith('#')&&!link.href.startsWith('blob:'))e.preventDefault();
  },true);
  document.addEventListener('DOMContentLoaded',async()=>{
    while(document.documentElement.classList.contains('app-booting'))await new Promise(resolve=>setTimeout(resolve,25));
    const hash=location.hash.slice(1);
    const page=pages.includes(hash)?hash:pages[parseInt(hash,10)];
    if(page)nav(page);
    else if(!hash||hash==='archive')nav('monitoralerts');
    if(hash==='archive')setTimeout(()=>rev.archive(),300);
    installReview();
  });
  function installReview(){
    const root=document.createElement('div');
    document.body.append(root);
    const shadow=root.attachShadow({mode:'open'});
    shadow.innerHTML=`<style>
    button,textarea,select{font:13px system-ui;color:#274267;background:white;border:1px solid #cad7eb;border-radius:6px;padding:7px;cursor:pointer}
    #badge{position:fixed;right:0;top:46%;z-index:2147483640;writing-mode:vertical-rl;letter-spacing:2px;font-size:11px;padding:6px 2px;background:#eff5ff;color:#2457bf}
    dialog{margin:auto;border:1px solid #dde6ef;border-radius:12px;width:min(460px,90vw);font:14px system-ui;color:#23334f;padding:20px}
    dialog::backdrop{background:#18274955}textarea{width:100%;box-sizing:border-box;margin:12px 0;cursor:text}button:hover,#save{background:#255cdc;color:white}#map{max-height:220px;overflow:auto;display:grid;grid-template-columns:1fr 1fr;gap:5px;margin-top:10px}h3{margin-top:0}small{display:block;color:#647899;margin:10px 0}
    </style><button id="badge" title="离线原型 · Alt + R">原型评审</button><dialog>
    <h3></h3><small>离线演示 · 所有机器和记录均为模拟数据。请勿输入真实凭据。</small>
    <select><option>待评审</option><option>需调整</option><option>已确认</option></select>
    <textarea rows="4" placeholder="记录当前页面的调整意见"></textarea>
    <button id="save">保存意见</button> <button id="export">导出全部意见</button> <button id="close">返回</button>
    <details><summary style="cursor:pointer;margin-top:16px">全部页面</summary><div id="map"></div></details></dialog>`;
    const el=s=>shadow.querySelector(s),dlg=el('dialog');
    let notes={},current=0;
    try{notes=JSON.parse(localStorage.cloudPrototype01||'{}')}catch{}
    const title=i=>workspacePageTabMeta(pages[i]).title;
    function show(){
      current=Math.max(0,pages.indexOf(document.querySelector('.page.active')?.id.slice(5)));
      el('h3').textContent=title(current)+' · 原型评审';
      el('select').value=notes[current]?.status||'待评审';
      el('textarea').value=notes[current]?.text||'';
      el('#map').replaceChildren(...pages.map((p,i)=>{
        const btn=document.createElement('button');btn.textContent=title(i)+' · '+(notes[i]?.status||'待评审');
        btn.onclick=()=>{dlg.close();nav(p)};
        return btn;
      }));
      dlg.showModal();
    }
    el('#badge').onclick=show;
    el('#close').onclick=()=>dlg.close();
    el('#save').onclick=()=>{
      notes[current]={status:el('select').value,text:el('textarea').value};
      try{localStorage.cloudPrototype01=JSON.stringify(notes)}catch{alert('当前浏览器禁止保存，请导出意见');return}
      dlg.close();
    };
    el('#export').onclick=()=>{
      const a=document.createElement('a');
      a.href=URL.createObjectURL(new Blob([pages.map((p,i)=>'## '+title(i)+'　'+(notes[i]?.status||'待评审')+'\n'+(notes[i]?.text||'')).join('\n\n')],{type:'text/plain;charset=utf-8'}));
      a.download='CloudDeploy-原型评审.md';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1500);
    };
    window.addEventListener('keydown',e=>{if(e.altKey&&e.code==='KeyR'){e.preventDefault();if(dlg.open)dlg.close();else show()}});
  }
})();

