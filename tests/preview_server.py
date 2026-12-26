"""Isolated UI fixture: serves sample data only, never loads production configuration."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import json
import mimetypes

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = r'''<script>
window.__CDP_WEB_MODE__=true;
window.__CDP_WEB_BRIDGE__=true;
window.__CDP_MACHINE_POOL__=new URLSearchParams(location.search).get('machinePool')==='yes';
document.documentElement.classList.add('cdp-web-mode');
const previewSessions=[];
const previewConnections=new Map(),previewNetExtra=[],previewNetRemoved=new Set(),previewCandidates=[],previewDismissed=new Set();
const previewSwarmRouting=new URLSearchParams(location.search).get('swarmRouting')==='yes';
const previewDockerMenus=new URLSearchParams(location.search).get('dockerMenus')==='yes';
const previewSshLaunches=[];
const previewStackFiles=new Map([['/opt/stacks/app.yml','services:\n  web:\n    image: nginx:1.27\n']]);
function previewDocker(role,region){
 const control=region==='CN'&&previewSwarmRouting?role==='worker1':role==='manager';
 const containers=previewDockerMenus?[{ID:'a57fa88d22ce',Names:'cloud_api.1.preview',Image:'app:1',Status:'Up 2 hours',State:'running',CreatedAt:'2026-11-26 10:00:00'}]:[];
 return {available:true,version:'27.3.1',containers,images:[],stats:[],
   networks:[{ID:'net-preview',Name:'app_backend',Driver:'overlay',Scope:'swarm'}],
   volumes:[{Name:'service_data',Driver:'local',Scope:'local'}],
   swarm:{active:region!=='CN'||role!=='manager',control,node_id:'n-'+role,nodes:[],services:control?[{Name:'cloud_api',Mode:'replicated',Replicas:'2/2',Image:'app:1'}]:[],stacks:control?[{Name:'cloud'}]:[]}};
}
let previewSyncCalls=0;
let previewRequests=['created','reused','failed','created'].map((status,i)=>({id:'preview-request-'+i,user_id:'preview',region:i%2?'EU':'AP',role:i%2?'worker1':'manager',mode:i%2?'reuse_or_create':'create',status,duration_ms:800+i*235,at:new Date(Date.now()-i*900000).toISOString(),expire_time:new Date(Date.now()+3600000).toISOString(),session_id:'preview-session-'+i,session_name:'cdp-'+(i%2?'EU-worker1':'AP-manager'),error:status==='failed'?'OCI 创建失败（隔离演示）':''}));
let previewActive=0,previewMaxActive=0,previewSnapshotCalls=0;
const previewNodeMetricReads=[];
const previewRowCount=Math.min(120,Math.max(1,Number(new URLSearchParams(location.search).get('rows'))||1));
function previewConfig(){
 const c=JSON.parse(JSON.stringify(DEF_CFG));
 c.users=[{id:'preview',login:'demo',name:'演示用户',password:'',role_id:'admin',enabled:true,user_ocid:'preview-user',tenancy_ocid:'preview-tenancy',fingerprint:'preview',key_file:'preview.pem'}];
 c.roles=[{id:'admin',name:'管理员',perms:['*'],builtin:true}];
 c.global.active_user_id='preview';
 if(previewRowCount>1)c.users.push(...Array.from({length:previewRowCount},(_,i)=>({id:'demo-'+i,login:'operator'+i,name:'演示运维 '+(i+1),password:'',role_id:'ops',enabled:true})));
 const params=new URLSearchParams(location.search);
 if(params.get('nodeboard')==='demo')c.nodeboard={version:2,selected:['m:AP:manager','m:EU:manager','m:NA:manager'],interval:5000,updated_at:1};
 if(params.get('nodeboard')==='fallback')c.nodeboard={version:2,selected:['m:AP:manager','m:AP:worker1','m:EU:manager','m:NA:worker1'],interval:5000,updated_at:2};
 c.theme={preset:params.get('theme')||'cloud',accent:'',font:'clarity'};
 if(params.get('role')==='readonly'){c.users[0].role_id='readonly';c.roles.push({id:'readonly',name:'只读',perms:['dashboard','opsmon','logs']})}
 c.deploy.services=['cloud-api','cloud-web'];
 c.terminal.ssh_hosts=[{id:'preview-build',name:'构建服务器',host:'build.example.invalid',port:22,user:'deploy',auth_mode:'key',key_file:'preview.pem',folder:'发布环境'}];
 c.deploy.oneclick={src_host_id:'preview-build',remote_dir:'/opt/packages',minio_code:'minio_shared'};
 c.upload.minio_configs={minio_shared:{name:'演示 MinIO',endpoint:'storage.example.invalid',bucket:'release',access_key:'preview',secret_key:'preview',secure:true}};
 c.upload.default_minio_code='minio_shared';
 c.ops_monitor.oracle_balance.last_result={ok:true,availableBalance:12840.50,accountBalance:15000,unsettledBillAmt:2159.50,currencyCode:'CNY',company:'演示工作空间',checkedAt:'2026-11-09 19:00:00'};
 c.ops_monitor.ssl.domains=[{id:'ssl-demo',name:'业务网关',host:'api.example.invalid',port:443,enabled:true,days_left:86,expire_at:'2027-02-03 00:00:00',last_check:'2026-11-09 19:00:00',ok:true,status:'正常'}];
 if(params.get('notifyTemplates')==='yes'){
   c.ops_monitor.notify.accounts=[{id:'preview-email',type:'email',name:'运行通知邮件',enabled:true}];
   c.ops_monitor.notify.templates_initialized=true;
   c.ops_monitor.notify.templates=[{
     id:'tpl_ssl_default',scope:'ssl',name:'SSL 到期默认模板',title_tpl:'默认证书告警',
     body_tpl:'{{detail}}',item_tpl:'{{index}} {{host}}',email_layout:'clean',
   }];
   c.ops_monitor.ssl.alert_rules=[
     {id:'ssl-custom',name:'旧版证书告警',scope:'all',alert_days:90,notify_ways:[
       {id:'way-custom',account_id:'preview-email',title_tpl:'旧证书标题',body_tpl:'旧证书正文 {{detail}}',item_tpl:'{{index}} 旧条目 {{host}}'},
     ]},
     {id:'ssl-default',name:'默认证书告警',scope:'all',alert_days:90,notify_ways:[
       {id:'way-default',account_id:'preview-email'},
     ]},
   ];
 }
 c.ops_monitor.ssl_cert={
   mother:{region:'AP',machine_id:'AP:manager',role:'manager',sudo:true},
   container:{name:'acme.sh',fingerprint:'bc42a742f9d1e012'},
   ca_server:'letsencrypt',
   account_email:'ops@example.invalid',
   dns_creds:[{id:'dns_ali',api:'dns_ali',env:{Ali_Key:'demo',Ali_Secret:'demo'}}],
   issues:[
     {id:'iss_prod',name:'生产环境证书',enabled:true,dns_api:'dns_ali',domains:['qamsong.com','*.qamsong.com'],keylength:'ec-256',last_issued_at:'',last_issue_ok:null},
     {id:'iss_pre',name:'预发环境证书',enabled:true,dns_api:'dns_ali',domains:['qamsong.com','*.qamsong.com'],keylength:'ec-256',last_issued_at:'2026-11-25 14:06:16',last_issue_ok:true},
   ],
   issue_history:[
     {id:'ih_pre_1',at:'2026-11-25 14:06:16',issue_id:'iss_pre',name:'预发环境证书',domains:['qamsong.com','*.qamsong.com'],ok:true,cleaned:false,source:'auto',synced_count:7,local_dir:'bin/cache/ssl_issued/qamsong.com',remote_cert_dir:'/acme.sh/qamsong.com_ecc'},
   ],
   replace_jobs:[],
 };
 c.global.bastion_keepalive={enabled:true,start_time:'08:00',end_time:'23:59',renew_minutes:30,machine_ids:['AP:manager'],owner_user_id:'preview'};
 c.global.config_backup.enabled=true;
 c.ops_monitor.oracle_balance.url='';c.ops_monitor.oracle_balance.token='';c.ops_monitor.oracle_balance.auto.enabled=true;
 c.ops_monitor.ssl.auto.enabled=true;
 const regions=[['AP','亚太新加坡','10.0.1'],['EU','欧洲法兰克福','10.0.2'],['NA','北美圣何塞','10.0.3']];
 if(previewSwarmRouting)regions.push(['CN','中国','10.0.4']);
 for(const [code,name,ip] of regions){
   c.regions[code]={name,type:'bastion',bastion_ocid:'preview',bastion_host:'bastion.example.invalid',ssh_user:'ubuntu',key_file:'preview.pem',machines:['manager','worker1','worker2'].map((role,i)=>({role,deploy_role:i===0?'manager':'worker',ip:ip+'.'+(10+i),machine_ocid:'preview-'+code+'-'+role}))};
 }
 if(previewSwarmRouting)c.regions.CN.machines.push({role:'pre',ip:'10.0.4.13'});
 if(params.get('machines')==='many'){
   for(const [code,rd] of Object.entries(c.regions)){
     const ip=rd.machines[0].ip.split('.').slice(0,3).join('.');
     rd.machines.push(...Array.from({length:10},(_,i)=>({role:'worker'+(i+3),deploy_role:'worker',ip:ip+'.'+(i+13),machine_ocid:'preview-'+code+'-extra'+i})));
   }
 }
 if(params.get('uploads')==='dense'){
   for(let i=0;i<15;i++){
     const code=i<3?['AP','EU','NA'][i]:'REGION'+(i+1);
     if(!c.regions[code])c.regions[code]={...c.regions.AP,name:'演示大区 '+(i+1)};
     c.upload.minio_configs['minio-'+(i+1)]={name:'演示 MinIO '+(i+1),endpoint:'storage-'+(i+1)+'.example.invalid',bucket:'release',access_key:'preview',secret_key:'preview',secure:true};
   }
 }
 if(!previewSessions.length){
   const sessions=params.get('ops')==='demo'?['AP','EU','NA'].flatMap(region=>['manager','worker1','worker2'].map(role=>[region,role,7200000])):[['AP','manager',7200000],['AP','worker1',900000],['EU','manager',3600000],['NA','worker1',5400000]];
   if(previewSwarmRouting)for(const role of ['manager','worker1','worker2'])sessions.push(['CN',role,7200000]);
   for(const [region,role,left] of sessions){
     previewSessions.push({id:region+role,region,role,session_name:'cdp-'+region+'-'+role,bastion_config_id:region+':'+role,session_ocid:'preview-'+region+role,create_time:new Date(Date.now()-3600000).toISOString(),expire_time:new Date(Date.now()+left).toISOString(),applied_by:'demo',applied_by_id:'preview',owner_user_id:'preview',local_applied_by:'demo',local_applied_by_id:'preview',local_request_id:'bas_preview_'+region.toLowerCase()+'_'+role,ownership_verified:'created',synced_at:new Date().toISOString(),lifecycle_state:'ACTIVE',source:'oci',ip:c.regions[region].machines.find(m=>m.role===role).ip});
   }
 }
 return c;
}
let previewSaved=null;
let previewMachinePoolSettings={mode:'all',machine_ids:[],revision:0,collection_interval_seconds:60,refresh_interval_seconds:15,
  archive_interval_seconds:30,archive_batch_size:1000};
window.cdpBackend=new Proxy({}, {get:(_,name)=>async (...args)=>{
 if(name==='get_machine_pool_settings'){
   const settings=previewMachinePoolSettings;
   document.documentElement.dataset.previewPoolSettingsReads=String(Number(document.documentElement.dataset.previewPoolSettingsReads||0)+1);
   const latest=new Date().toISOString();
   return {ok:true,settings,running:true,interval_seconds:settings.collection_interval_seconds,
     archive:{state:'running',pending:7,archived_at:latest},items:[
     {id:'1',role:'manager',ip:'10.0.1.10',state:'online',reason:'',attempted_at:latest,sampled_at:latest},
     {id:'2',role:'worker1',ip:'10.0.1.11',state:'disconnected',reason:'连接或采集超时',attempted_at:'2026-11-24T02:00:04Z',sampled_at:'2026-11-24T02:00:01Z'},
     {id:'3',role:'worker2',ip:'10.0.1.12',state:'disconnected',reason:'无有效堡垒机会话'}
   ].map(row=>{
     const enabled=settings.mode==='all'||settings.mode==='selected'&&settings.machine_ids.includes(row.id);
     return {...row,region:'AP',region_name:'亚太新加坡',supported:true,enabled,state:enabled?row.state:'disabled'};
   })};
 }
 if(name==='get_machine_pool_logs'){
   return {ok:true,live_available:true,items:[{attempted_at:'2026-11-24T02:00:04Z',state:'error',
     reason:args[1]?'历史采集超时':'实时采集超时'}]};
 }
 if(name==='save_machine_pool_settings'){
   const value=args[0];
   if(value.revision!==previewMachinePoolSettings.revision)return {ok:false,code:'stale_settings',error:'配置已更新'};
   previewMachinePoolSettings={...value,revision:value.revision+1};
   return {ok:true,settings:previewMachinePoolSettings};
 }
 if(name==='get_machine_pool_snapshots'){
   document.documentElement.dataset.previewPoolReads=String(Number(document.documentElement.dataset.previewPoolReads||0)+1);
   const roles=['manager','worker1','worker2'];
   const snapshot={ok:true,active:true,state:'active',local:{node_id:'pool-manager'},networks:[],
     nodes:roles.map((role,i)=>({id:'pool-'+role,hostname:role,addr:'10.0.1.'+(i+10),role:i?'worker':'manager',manager:!i,status:'ready'})),
     services:[{id:'svc1',name:'cloud_api',replicas:'2/2',image:'app:1',mode:'replicated'}],
     tasks:[{id:'pool-t1',node:'worker1',service:'cloud_api',current:'Running',desired:'Running',image:'app:1'},
            {id:'pool-t2',node:'worker2',service:'cloud_api',current:'Running',desired:'Running',image:'app:1'}]};
   const board=new URLSearchParams(location.search).get('nodeboard');
   const targets=(args[0]||[]).filter(target=>board!=='fallback'||target.region!=='NA');
   return {ok:true,items:targets.map(target=>{
     const ix=roles.indexOf(target.role),sampled_at=Math.floor(Date.now()/1000);
     if(board==='fallback'&&target.region==='EU')return {...target,managed:false,state:'disabled',reason:'机器未启用后台采集'};
     if(board==='fallback'&&target.role==='worker1')return {...target,managed:true,state:'waiting'};
     if(board==='demo'&&target.region==='EU')return {...target,source:'redis',state:'error',reason:'无有效堡垒机会话'};
     const stale=board==='demo'&&target.region==='NA';
     const redisSnapshot=target.region==='CN'&&previewSwarmRouting?
       {...snapshot,ok:false,active:false,error:'过期的 Swarm 状态'}:snapshot;
     return {...target,state:stale?'stale':'ok',source:'redis',reason:stale?'实时采样已过期':'',sampled_at:sampled_at-(stale?45:0),
       ...(args[3]==='docker'?{resources:{docker:previewDocker(target.role,target.region)},resources_at:sampled_at}:{}),
       stats:{cpu:20+ix,mem_total:16*1048576,mem_used:(6+ix)*1048576,disk_total:128*1048576,disk_used:64*1048576,cores:8,hostname:target.role},
       swarm:{collected_at:sampled_at,snapshot:args[1]&&ix===0?redisSnapshot:undefined,usage:{node_id:'pool-'+target.role,
         tasks:ix>0?[{task_id:'pool-t'+ix,service:'cloud_api',memory_bytes:ix*1048576}]:[]}}};
   })};
 }
 if(name==='get_config'){
   document.documentElement.dataset.previewConfigReads=String(Number(document.documentElement.dataset.previewConfigReads||0)+1);
   return previewSaved||previewConfig();
 }
 if(name==='get_sessions')return previewSessions;
 if(name==='ssh_list_dir_direct'){const dir=String(args[1]||'/opt/packages').replace(/\/$/,'');return {ok:true,dirs:[{name:'archive',path:dir+'/archive',mtime:1794240000}],files:Array.from({length:Math.max(8,previewRowCount)},(_,i)=>({name:(i%2?'cloud-web':'cloud-api')+'-prod_2026.11.'+(i+1)+'.tar.gz',path:dir+'/'+(i%2?'cloud-web':'cloud-api')+'-prod_2026.11.'+(i+1)+'.tar.gz',size:10485760+i*1024,mtime:1794240000-i*600}))}}
 if(name==='list_release_versions')return {ok:true,dir:'/cloud/deploy/package/release/'+args[1],manager:'manager',versions:['2026.11.9','2026.11.8'].map(ver=>({ver,file:args[1]+'-prod_'+ver+'.tar.gz'}))};
 if(name==='check_release_images'){const ok=new URLSearchParams(location.search).get('imagecheck')!=='fail';return {ok,image:args[1]+':'+args[2],results:[{role:'worker1',ip:'10.0.1.11',ok,image:args[1]+':'+args[2]}]}}
 if(name==='get_deploy_history')return Array.from({length:previewRowCount},(_,i)=>{const row={id:'demo-release-'+i,kind:'deploy',region:'AP',region_name:'亚太新加坡',start:'2026-11-09T09:30:00Z',end:'2026-11-09T09:36:40Z',phase:'ready',status:'ok',services:{'cloud-api':'2026.11.'+(i+1)},machines:['manager','worker1'],summary:'演示发布记录 '+(i+1)};if(i===0)row.config_compares=[{kind:'swarm',svc:'cloud-api',ver:'2026.11.1',path:'/opt/cloud/swarm.yml',role:'manager',state:'已确认',before:'image: cloud-api:1\\nreplicas: 1\\n',after:'image: cloud-api:2\\nreplicas: 2\\n',before_exists:true,after_exists:true}];return row});
 if(name==='get_upload_history')return previewRowCount>1?Array.from({length:previewRowCount},(_,i)=>({id:'demo-upload-'+i,time:'2026-11-09T09:30:00Z',rgn:'AP',files:[{name:'cloud-api-prod_'+(i+1)+'.tar.gz',size:1048576,url:'https://storage.example.invalid/release/demo-'+i+'.tar.gz',ok:true,status:'done'}]})):[];
 if(name==='get_minio_xfer_history'||name==='get_recent_logs')return [];
 if(name==='ssh_fs_xfer_list')return {ok:true,items:new URLSearchParams(location.search).get('transfers')==='dense'?Array.from({length:18},(_,i)=>({id:'preview-xfer-'+i,kind:i%2?'up':'down',status:i%5===0?'err':'ok',pct:i%5===0?34:100,name:'cloud-api-prod_2026.11.'+(i+1)+'.tar.gz',machine:'AP · worker1',host:'10.0.1.11',region:'AP',role:'worker1',via:'bastion',size:10485760,done:i%5===0?3565158:10485760,src:'/opt/packages/release-'+i+'.tar.gz',dst:'D:/Preview/release-'+i+'.tar.gz',t0:Date.now()-120000-i*300000,t1:Date.now()-60000-i*300000,error:i%5===0?'连接中断（隔离演示）':''})):[]};

 if(name==='get_scheduler_status')return {ok:true,running:true,timezone:'Asia/Shanghai',interval_sec:15,last_tick_at:Date.now()/1000,bastion_pending:0,jobs:{},history:[{job:'opsmon:preview',at:'2026-11-09 18:30:00',ok:true,result:{balance:{ok:true},ssl:{ok:true}}},{job:'config_backup',at:'2026-11-09 18:00:00',ok:true,result:{file:'config_backup_demo.json'}}]};
 if(name==='sync_bastion_sessions'){
   document.documentElement.dataset.previewSyncCalls=String(++previewSyncCalls);
   const mode=new URLSearchParams(location.search).get('sync');
   const regions=(args[0]?[args[0]]:['AP','EU','NA']);
   previewSessions.filter(row=>regions.includes(row.region)).forEach(row=>row.synced_at=new Date().toISOString());
   const issues=mode==='denied'?[{region:regions[0],code:'audit_access',severity:'warning',message:'OCI 审计记录不可读取，暂不能核验未知会话',action:'请管理员确认该堡垒机所在区间的 read audit-events 权限及资源范围。',detail:'403 NotAuthorizedOrNotFound（隔离演示）'}]:[];
   if(mode==='info'||mode==='denied')regions.forEach(region=>issues.push({region,code:'unverified',severity:'info',message:'2 个会话归属尚未确认，未导入',action:'可能由其他人申请或审计记录尚未就绪；无需修改密钥，可稍后重试。'}));
   previewCandidates.splice(0,previewCandidates.length,...((mode==='denied'||mode==='info')?[...regions.map(region=>({id:'preview-unverified-'+region,region,role:'worker2',session_name:'legacy-'+region+'-worker2',ip:'10.0.'+(region==='AP'?1:region==='EU'?2:3)+'.12',can_confirm:true,key_matches:true,create_time:new Date(Date.now()-600000).toISOString(),expire_time:new Date(Date.now()+3600000).toISOString(),session_ttl_in_seconds:4200})),...regions.filter(region=>region==='AP').map(region=>({id:'preview-invalid-'+region,region,role:'worker1',session_name:'旧密钥会话',ip:'10.0.1.11',can_confirm:false,reason:'SSH 公钥与当前大区配置不匹配'}))].filter(item=>!previewDismissed.has(item.region+':'+item.id)):[]));
   const synced=previewSessions.filter(s=>!args[0]||s.region===args[0]);
   return {ok:true,unverified_candidates:previewCandidates.slice(),count:synced.length,sessions:previewSessions,synced_at:new Date().toISOString(),issues,skipped_count:issues.filter(i=>i.code==='unverified').length*2,origin_counts:{local_current_user:synced.length,local_system_user:0,oci_current_user:0,manual:0,cached:0},region_results:regions.map(region=>{const count=previewSessions.filter(row=>row.region===region).length;return{region,ok:true,count,skipped_count:mode==='info'||mode==='denied'?2:0,origin_counts:{local_current_user:count,local_system_user:0,oci_current_user:0,manual:0,cached:0}}})};
 }


 if(name==='ssh_connect'||name==='ssh_connect_direct'){
   const region=name==='ssh_connect'?args[1]:args[9]||'AP',role=name==='ssh_connect'?args[2]:args[10]||'build';
   const interactive=(name==='ssh_connect'?args[7]:args[11])!==false;
   previewConnections.set(args[0],{id:args[0],region,role,interactive,ip:name==='ssh_connect_direct'?args[1]:'10.0.'+(region==='EU'?2:region==='NA'?3:region==='CN'?4:1)+'.'+(role==='manager'?10:role==='worker1'?11:12)});
   previewSshLaunches.push({region,role,interactive});
   document.documentElement.dataset.previewSshLaunches=JSON.stringify(previewSshLaunches);
   document.documentElement.dataset.previewConnections=String(previewConnections.size);
   return {ok:true};
 }
 if(name==='ssh_connections')return [...previewConnections.values()].filter(row=>row.interactive);
 if(name==='ssh_disconnect'){previewConnections.delete(args[0]);return {ok:true}}
 if(name==='ssh_stack_file'){
   const [,action,path,stack,content]=args;
   if(action==='read'){
     if(!previewStackFiles.has(path))return {ok:false,error:'远程文件不存在'};
     return {ok:true,path,content:previewStackFiles.get(path)};
   }
   if(action==='save'){previewStackFiles.set(path,content);return {ok:true,path}}
   if(action==='start'&&!previewStackFiles.has(path))return {ok:false,error:'远程文件不存在'};
   const node=document.documentElement;
   node.dataset.previewStackAction=JSON.stringify({action,path,stack,role:previewConnections.get(args[0])?.role});
   return {ok:true,path,stack};
 }
 if(name==='ssh_send'||name==='ssh_resize'||name==='bastion_set_keepalive')return {ok:true};
 if(name==='ssh_node_stats'){
   const delay=Number(new URLSearchParams(location.search).get('metricsDelay'))||60;
   await new Promise(resolve=>setTimeout(resolve,delay));
   if(new URLSearchParams(location.search).get('metrics')==='fail'&&String(args[0]).includes('worker2'))return {ok:false,error:'节点连接超时（隔离演示）'};
   const connection=previewConnections.get(args[0]);
   const ix=connection?.role==='worker1'?1:connection?.role==='worker2'?2:0;
   if(['overview','swarm_usage','swarm_usage_only'].includes(args[1]))previewNodeMetricReads.push([ix,args[1]]);
   const base={cpu:[28.6,51.2,17.4][ix],mem_total:16*1024*1024,mem_used:(6+ix*2)*1024*1024,swap_total:0,swap_used:0,disk_total:120*1024*1024,disk_used:(42+ix*8)*1024*1024,disk_pct:String((42+ix*8)/1.2),net_rx:4294967296,net_tx:2147483648,net_rx_rate:120000+ix*420000,net_tx_rate:80000+ix*310000,load:'0.35 0.28 0.22',uptime:396000,cores:8,hostname:'cloud-'+(ix?'worker'+ix:'manager'),timezone:'Asia/Shanghai'};
   if(args[1]==='procs')return {ok:true,stats:{procs:[{pid:1234,name:'java',cpu:12.5,mem:18.2,rss_kb:2048000}]},collected_at:Date.now()/1000,duration_ms:delay};
   const legacyUsage=new URLSearchParams(location.search).get('usage')==='legacy';
   if(new URLSearchParams(location.search).get('ops')==='demo')base.mem_total=[8,16,32][ix]*1024*1024;
   if(['swarm_usage','swarm_usage_only'].includes(args[1])){
     if(new URLSearchParams(location.search).get('usage')==='unsupported')return {ok:true,stats:base};
     const role=previewConnections.get(args[0])?.role;
     const tasks=role==='worker1'?[['t1',96],['t4',250],['t6',35]]:role==='worker2'?[['t2',104],['t5',300]]:[];
     const services={t1:'cloud_api',t2:'cloud_api',t4:'cloud_web',t5:'cloud_web',t6:'cloud_cache'};
     const memory_total_bytes=(role==='worker1'?16:role==='worker2'?32:8)*1073741824;
     return {ok:true,stats:{...(legacyUsage||args[1]==='swarm_usage_only'?{}:base),swarm_usage:{
       node_id:legacyUsage&&role!=='worker2'?undefined:'n-'+role,
       memory_total_bytes:legacyUsage?undefined:memory_total_bytes,
       tasks:tasks.map(([task_id,memory])=>({task_id,service:services[task_id],memory_bytes:memory*1048576})),warnings:[]
     }},collected_at:Date.now()/1000,duration_ms:delay};
   }
   if(args[1]==='docker')return {ok:true,stats:{docker:previewDocker(connection?.role,connection?.region)},source:'ssh',collected_at:Date.now()/1000,duration_ms:delay};
   if(args[1]==='disk')return {ok:true,stats:{disk:{root:{mount:'/',filesystem:'/dev/sda1',type:'ext4',total_kb:120*1024*1024,used_kb:(42+ix*8)*1024*1024,avail_kb:(78-ix*8)*1024*1024,used_pct:(42+ix*8)/1.2,inode_pct:31.4},mounts:[{mount:'/',filesystem:'/dev/sda1',type:'ext4',total_kb:120*1024*1024,used_kb:(42+ix*8)*1024*1024,avail_kb:(78-ix*8)*1024*1024,used_pct:(42+ix*8)/1.2,inode_pct:31.4},{mount:'/data',filesystem:'/dev/sdb1',type:'xfs',total_kb:512*1024*1024,used_kb:(180+ix*12)*1024*1024,avail_kb:(332-ix*12)*1024*1024,used_pct:(180+ix*12)/5.12,inode_pct:12.7}],top:[{path:'/var',used_kb:10*1024*1024},{path:'/opt',used_kb:8*1024*1024},{path:'/home',used_kb:5*1024*1024}],top_scope:'/',error:''}},collected_at:Date.now()/1000,duration_ms:delay};
   return {ok:true,stats:base,source:'ssh',collected_at:Date.now()/1000,duration_ms:delay};
 }
 if(name==='ssh_node_disk_top'){
   const path=String(args[1]||'/').replace(/\\/g,'/').replace(/\/+/g,'/')||'/';
   const base=path==='/'?76000000:24000000;
   return {ok:true,stats:{disk_top:{path,parent_used_kb:base,items:[{path:path==='/'?'/var':path+'/data',used_kb:12000000,is_dir:true},{path:path==='/'?'/opt':path+'/logs',used_kb:6000000,is_dir:true}],incomplete:path==='/',skipped_count:path==='/'?1:0,skipped_paths:path==='/'?['/archive']:[],limit:Number(args[2])||12,truncated:false,duration_ms:22}},collected_at:Date.now()/1000,duration_ms:22};
 }
 if(name==='ssh_node_identity'){
   const connection=previewConnections.get(args[0]);return {ok:true,hostname:connection?.role||'manager',ips:[connection?.ip||'10.0.1.10']};
 }
 if(name==='ssh_swarm_snapshot'){
   const connection=previewConnections.get(args[0]),region=connection?.region||'AP',octet=region==='EU'?2:region==='NA'?3:region==='CN'?4:1;
   previewActive++;previewMaxActive=Math.max(previewMaxActive,previewActive);previewSnapshotCalls++;
   document.documentElement.dataset.previewSwarmMaxActive=String(previewMaxActive);
   document.documentElement.dataset.previewSwarmCalls=String(previewSnapshotCalls);
   document.documentElement.dataset.previewSwarmStarted=String(Date.now());
   const delay=Number(new URLSearchParams(location.search).get('swarmDelay'))||90;
   await new Promise(resolve=>setTimeout(resolve,delay));previewActive--;
   const actual=region==='CN'&&previewSwarmRouting?'worker1':'manager';
   if(region==='CN'&&connection?.role!==actual)return {ok:false,active:false,error:'Docker 状态：inactive',source:'ssh'};
   const prefix='10.0.'+octet+'.';
   const networks=[{id:'net-app',name:'app_backend',driver:'overlay',scope:'swarm',attachable:true,encrypted:true,subnets:['10.42.0.0/24'],peers:[{name:'manager',ip:prefix+'10'},{name:'worker1',ip:prefix+'11'}],local_endpoints:2,mtu:'1450'},
     {id:'net-ingress',name:'ingress',driver:'overlay',scope:'swarm',ingress:true,subnets:['10.0.0.0/24'],peers:[],local_endpoints:1},
     {id:'net-unused',name:'staging_tools',driver:'overlay',scope:'swarm',attachable:true,subnets:['10.50.0.0/24'],peers:[],local_endpoints:0},
     {id:'net-bridge',name:'bridge',driver:'bridge',scope:'local',subnets:['172.17.0.0/16'],peers:[],local_endpoints:0},...previewNetExtra].filter(n=>!previewNetRemoved.has(n.id));
   return {ok:true,active:true,state:'active',source:'ssh',collected_at:Date.now()/1000,duration_ms:delay,local:{hostname:actual,node_id:'n-'+actual,addr:prefix+(actual==='manager'?'10':'11'),control:true},
     nodes:['manager','worker1','worker2'].filter(role=>region!=='CN'||role!=='manager').map(role=>{const i=['manager','worker1','worker2'].indexOf(role);return {id:'n-'+role,hostname:role,status:'ready',availability:'active',manager:role===actual,leader:role===actual,role:role===actual?'manager':'worker',addr:prefix+(10+i),engine:'27.3.1',os:'linux',arch:'amd64',labels:{},memory_total_bytes:[8,16,32][i]*1073741824}}),
     services:[{id:'svc-api',name:'cloud_api',mode:'replicated',replicas:'2/3',image:'registry.example.invalid/cloud-api:2026.11.10',ports:'*:8080->8080/tcp',published_ports:[{PublishedPort:8080,TargetPort:8080,Protocol:'tcp',PublishMode:'ingress'}],networks:['net-app'],vips:[{NetworkID:'net-app',Addr:'10.42.0.10/24'}],endpoint_mode:'vip',constraints:['node.role == worker'],update_state:'paused',update_message:'1 task failed to start',update_order:'start-first'},
       {id:'svc-web',name:'cloud_web',mode:'replicated',replicas:'2/2',image:'nginx:1.27',ports:'*:443->443/tcp',published_ports:[{PublishedPort:443,TargetPort:443,Protocol:'tcp',PublishMode:'host'}],networks:['net-app'],vips:[{NetworkID:'net-app',Addr:'10.42.0.11/24'}],endpoint_mode:'vip',constraints:[]},
       {id:'svc-redis',name:'cloud_cache',mode:'replicated',replicas:'1/1',image:'redis:7',ports:'',networks:['net-app'],vips:[{NetworkID:'net-app',Addr:'10.42.0.12/24'}],endpoint_mode:'vip'}],
     tasks:[{id:'t1',name:'cloud_api.1',service:'cloud_api',node:'worker1',desired:'Running',current:'Running 2 hours ago',error:'',image:'cloud-api:2026.11.10'},
       {id:'t2',name:'cloud_api.2',service:'cloud_api',node:'worker2',desired:'Running',current:'Running 2 hours ago',error:'',image:'cloud-api:2026.11.10'},
       {id:'t3',name:'cloud_api.3',service:'cloud_api',node:'worker2',desired:'Running',current:'Rejected 1 minute ago',error:'No such image: cloud-api:2026.11.10',image:'cloud-api:2026.11.10'},
       {id:'t4',name:'cloud_web.1',service:'cloud_web',node:'worker1',desired:'Running',current:'Running 2 hours ago',error:'',image:'nginx:1.27'},
       {id:'t5',name:'cloud_web.2',service:'cloud_web',node:'worker2',desired:'Running',current:'Running 2 hours ago',error:'',image:'nginx:1.27'},
       {id:'t6',name:'cloud_cache.1',service:'cloud_cache',node:'worker1',desired:'Running',current:'Running 2 hours ago',error:'',image:'redis:7'}],networks,warnings:[]};
 }
 if(name==='ssh_swarm_network'){
   if(args[1]==='create'){const payload=args[2];previewNetExtra.push({id:'net-created-'+previewNetExtra.length,name:payload.name,driver:'overlay',scope:'swarm',attachable:payload.attachable,encrypted:payload.encrypted,subnets:[payload.subnet||'10.60.0.0/24'],peers:[],local_endpoints:0})}
   else previewNetRemoved.add(args[2].id);
   return {ok:true,output:'完成（隔离演示）'};
 }
 if(name==='ssh_network_probe')return {ok:true,host:args[1],addresses:['10.0.1.11'],items:args[2].map(port=>({port,ok:port!==7946,ms:port===7946?2001:1.8,address:'10.0.1.11',source:previewConnections.get(args[0])?.ip||'10.0.1.10',error:port===7946?'timed out（隔离演示）':''}))};
 if(name==='ssh_exec')return {ok:true,output:'[隔离演示] 服务日志正常，未执行真实命令。'};

 if(name==='get_bastion_requests')return {ok:true,items:previewRequests};
 if(name==='delete_bastion_requests'){previewRequests=previewRequests.filter(r=>!args[0].includes(r.id)||r.status==='running');return {ok:true,items:previewRequests}}
 if(name==='get_unverified_bastion_sessions')return {ok:true,items:previewCandidates};
 if(name==='dismiss_nonimportable_bastion_candidates'){let cleared=0;for(let i=previewCandidates.length-1;i>=0;i--){if(previewCandidates[i].can_confirm===false){previewDismissed.add(previewCandidates[i].region+':'+previewCandidates[i].id);previewCandidates.splice(i,1);cleared++}}return {ok:true,cleared,items:previewCandidates.slice()}}
 if(name==='confirm_bastion_session'){
   const candidate=previewCandidates.find(c=>c.region===args[0]&&c.id===args[1]);
   if(!candidate||!candidate.can_confirm||args[3]!==true)return {ok:false,error:'请确认本人会话'};
   const row={...candidate,owner_user_id:'preview',applied_by_id:'preview',applied_by:'演示用户',ownership_verified:'manual',preferred_for_machine:true,source:'oci',synced_at:new Date().toISOString(),lifecycle_state:'ACTIVE',session_ocid:candidate.id,bastion_session_id:candidate.id,bastion_config_id:candidate.region+':'+candidate.role,bastion_host:'bastion.example.invalid',ssh_command:'echo DEMO_ONLY'};
   previewCandidates.splice(previewCandidates.indexOf(candidate),1);previewSessions.forEach(s=>{if(s.region===row.region&&s.role===row.role)s.preferred_for_machine=false});previewSessions.push(row);
   return {ok:true,session:row,sessions:previewSessions,unverified_candidates:previewCandidates.slice()};
 }
 if(name==='request_bastion'||name==='create_bastion'){
   document.documentElement.dataset.previewBasOperation=name;
   const [region,role]=args,existing=previewSessions.find(r=>r.region===region&&r.role===role&&new Date(r.expire_time)>new Date()),reused=name==='request_bastion'&&!args[3]&&!!existing;
   const req='preview-bas-'+Date.now(),id='preview-created-'+Date.now();
   const session=reused?{...existing,bastion_session_id:existing.session_ocid}: {id,region,role,machine_name:role,session_name:'cdp-'+region+'-'+role,ip:'10.0.1.10',owner_user_id:'preview',applied_by_id:'preview',applied_by:'demo',local_applied_by_id:'preview',local_applied_by:'demo',local_request_id:req,session_ocid:id,bastion_session_id:id,bastion_config_id:region+':'+role,ownership_verified:'created',lifecycle_state:'ACTIVE',create_time:new Date().toISOString(),expire_time:new Date(Date.now()+10800000).toISOString(),ssh_cmd:'echo DEMO_ONLY',ssh_command:'echo DEMO_ONLY',bastion_host:'bastion.example.invalid'};
   if(!reused)previewSessions.push(session);
   previewRequests.unshift({id:req,user_id:'preview',region,role,mode:name==='create_bastion'?'create':args[3]?'renew':'reuse_or_create',status:reused?'reused':'created',duration_ms:reused?120:1200,at:new Date().toISOString(),session_id:session.session_ocid,session_name:session.session_name,expire_time:session.expire_time});
   const result={ok:true,reused,session,user_id:'preview'};
   if(new URLSearchParams(location.search).get('basInstant')==='1')window.onBastionResult(req,result);else setTimeout(()=>window.onBastionResult(req,result),100);
   return {ok:true,req_id:req,status:'running'};
 }
 if(name==='save_config'){previewSaved=JSON.parse(args[0]);return {ok:true}}
 if(name==='save_bastion_keepalive'){(previewSaved||=previewConfig()).global.bastion_keepalive=args[0];return {ok:true,bastion_keepalive:args[0]}}
 if(name==='get_app_info')return {version:'preview',timezone:'Asia/Shanghai'};
 if(name==='get_logs'||name==='search_logs')return previewRowCount>1?Array.from({length:previewRowCount},(_,i)=>`[2026-11-09 17:30:00] [INFO] [部署] [@preview] 演示操作记录 ${i+1} | ${i%5===0?'发布检查通过：已检查目标机器、镜像与服务状态。'.repeat(12):'发布检查通过'}`):[];
 if(name==='get_log_files'||name==='list_log_files')return {ok:true,items:[],files:[]};
 if(name==='get_log_stats'||name==='get_terminal_log_stats')return {ok:true,files:0,total_mb:0};
 if(name==='list_config_backups')return {ok:true,items:[]};
 if(name==='minio_list_buckets')return {ok:true,buckets:['release','backups']};
 if(name==='minio_list_objects')return {ok:true,objects:[],prefixes:[]};
 if(name==='ssl_cert_list_dir'){
   return {ok:true,path:args[1]||'bin/cache/ssl_issued/qamsong.com',items:[
     {name:'fullchain.cer',is_dir:false,size:4096},
     {name:'qamsong.com.key',is_dir:false,size:241},
     {name:'qamsong.com.cer',is_dir:false,size:2240},
     {name:'ca.cer',is_dir:false,size:1856},
     {name:'qamsong.com.csr',is_dir:false,size:980},
     {name:'qamsong.com.csr.conf',is_dir:false,size:420},
     {name:'qamsong.com.conf',is_dir:false,size:640},
   ]};
 }
 if(name==='check_ssl_expiry'){
   let rows=[];try{rows=JSON.parse(args[0]||'[]')}catch(_){}
   return {ok:true,items:rows.map(r=>({id:r.id,host:r.host,port:r.port||443,ok:true,days_left:89,expire_date:'2027-02-22 23:59:59'}))};
 }
 return {ok:true,items:[]};
}});
document.addEventListener('DOMContentLoaded',()=>{
 if(new URLSearchParams(location.search).get('uploads')==='dense'){
   ulQueue.push(...Array.from({length:12},(_,i)=>({id:'preview-file-'+i,name:'cloud-api-prod_2026.11.'+(i+1)+'.tar.gz',size:10485760,path:'D:/Preview/cloud-api-prod_2026.11.'+(i+1)+'.tar.gz',st:'pend',prog:0})));
 }
 const before='version: "3.8"\nservices:\n  cloud-api:\n    image: registry.example.invalid/cloud-api:v1\n    environment:\n      APP_ENV: production\n      LOG_LEVEL: info\n      OLD_FEATURE: enabled\n    deploy:\n      replicas: 2\n      restart_policy:\n        condition: on-failure\n';
 const after='version: "3.8"\nservices:\n  cloud-api:\n    image: registry.example.invalid/cloud-api:v2\n    environment:\n      APP_ENV: production\n      LOG_LEVEL: debug\n      CACHE_ENABLED: true\n    deploy:\n      replicas: 3\n      restart_policy:\n        condition: on-failure\n';
 if(new URLSearchParams(location.search).get('confirm')==='demo')setTimeout(()=>openSwarmConfirmModal('preview-deploy-0',{
   svc:'cloud-api',ver:'v2',region:'AP',region_name:'亚太新加坡',stage:'stack',timeout:600,
   deadline_ms:Date.now()+600000,confirm_id:'preview-confirm',user_id:'preview',
   files:[{name:'cloud-api-swarm.yml',path:'/demo/swarm.yml',target:'/demo/cloud-api-swarm.yml',
     content:after,original_content:before,original_exists:true,exists:true,required:true}],
 }),1800);
 if(new URLSearchParams(location.search).get('queue')!=='demo')return;
 for(const [i,status] of ['running','ok'].entries()){
   const item={id:'preview-job-'+i,deployId:'preview-deploy-'+i,rgn:i?'EU':'AP',phase:i?'manager':'full',label:i?'EU · cloud-web · 回滚（演示）':'AP · cloud-api · 部署（演示）',status,pct:i?100:62,stepIdx:1,cur:i?'滚动更新检测通过':'Worker 正在构建与检测镜像',steps:[{node:'manager',key:'prepare',name:'准备部署包'},{node:'worker1',key:'build',name:'构建与检测'}],log:[],logText:'隔离演示日志：目标检查完成。',logOpen:false,ts:Date.now(),svcs:['cloud-api'],fromOcd:false};
   if(!i&&new URLSearchParams(location.search).get('diff')==='demo')item.configDiffs=[{key:'preview',kind:'swarm',svc:'cloud-api',ver:'v2',state:'已确认',before,after,before_exists:true,after_exists:true}];
   depJobs.push(item);
 }
});
window.cdpWebSession=async()=>({ok:true,user:{id:'preview',login:'demo',name:'演示用户'},expires_at:Date.now()+86400000});
</script>'''


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == '/api/v1/machines/samples':
            windows = {'15m': (900, 2), '1h': (3600, 30), '6h': (21600, 60), '24h': (86400, 300),
                       '7d': (604800, 1800), '30d': (2592000, 7200)}
            query = parse_qs(parsed.query)
            window = query.get('window', ['15m'])[0]
            duration, bucket = windows.get(window, windows['15m'])
            end = datetime.now(timezone.utc).replace(microsecond=0)
            begin = end - timedelta(seconds=duration)
            if window == 'custom':
                begin, end = (datetime.fromisoformat(query[key][0].replace('Z', '+00:00')) for key in ('start', 'end'))
                duration = int((end - begin).total_seconds())
                bucket = next(bucket for seconds, bucket in windows.values() if duration <= seconds)
            items = [{'sampled_at': (begin + timedelta(seconds=i * bucket)).isoformat(),
                      'cpu_percent': str(25 + i * 17 % 33), 'memory_percent': 55 + i * 7 % 9,
                      'disk_percent': 37 + i * 3 % 4, 'swap_percent': 0, 'load_1': 0.3 + i % 16 / 10}
                     for i in range(2, duration // bucket - 2) if not 0.36 < i * bucket / duration < 0.55]
            body = json.dumps({'ok': True, 'items': items, 'range_start': begin.isoformat(),
                               'range_end': end.isoformat(), 'bucket_seconds': bucket,
                               'archived_through': items[-1]['sampled_at'] if items else None}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        rel = self.path.split('?')[0].lstrip('/') or 'index.html'
        allowed = rel in ('index.html', 'config_diff.js', 'workspace_ui.js', 'workspace_ui.css', 'workspace_layout.js', 'workspace_layout.css', 'console_theme.css', 'ops_ui.js', 'ops_ui.css', 'alert_center.css', 'alert_detail.css', 'alert_rules.css', 'alert_center.js', 'alert_detail.js', 'email_layouts.json', 'logo.ico', 'transport.js', 'tasks.js', 'feedback.js', 'list_refresh.js') or rel.startswith('lib/')
        path = (ROOT / 'frontend' / rel).resolve()
        if not allowed or ROOT not in path.parents or not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        if rel == 'index.html':
            data = data.replace(b'</head>', FIXTURE.encode('utf-8') + b'</head>')
        self.send_response(200)
        self.send_header('Content-Type', (mimetypes.guess_type(rel)[0] or 'application/octet-stream') + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == '__main__':
    import os
    port = int(os.environ.get('PREVIEW_PORT', '18763'))
    print(f'Isolated UI fixture at http://127.0.0.1:{port}', flush=True)
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
