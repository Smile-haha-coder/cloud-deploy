'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'..','frontend','ops_ui.js'),'utf8');
function context(){
  const c={escH:v=>String(v??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'),
    opsmonAlertLevel:v=>v||'normal',opsmonAlertLevelLabel:()=> '告警',fmtCn:()=>'',monFmtBytes:String,URL,
    workspaceIcon:()=>'',monitorAlertsActionBaseUrl:()=>''};
  vm.createContext(c);vm.runInContext(source,c);return c;
}
test('latest archived failure precedes folded diagnostics and ordinary capture messages',()=>{
  const html=context().monitorAlertsSnapshotContent({item:{id:'x',kind:'docker_service'},snapshot:{
    nodes:[{role:'worker',diagnostics:{message:'采集完成',lines:['ERROR older','NullPointerException <api>']}}]}});
  assert.match(html,/故障信息[\s\S]*NullPointerException &lt;api>[\s\S]*<details class="ma-snapshot-section"><summary>Docker 故障诊断/);
  assert.doesNotMatch(html,/故障信息<\/strong>[^<]*采集完成/);
});
test('disk alert focuses on mounts, container logs and pending analysis',()=>{
  const c=context();
  const html=c.monitorAlertsSnapshotNode({role:'worker',stats:{disk_used:90,disk_total:100},
    mounts:[{mount:'/',used_pct:90}],disk_top:[{path:'/data',used_kb:2048}],
    container_log_top:[{name:'api',path:'/var/lib/docker/containers/api',used_kb:1024}],disk_top_pending:true},
    {metric:'disk'},null,0);
  assert.match(html,/data-trigger="true"><dt>磁盘/);
  assert.match(html,/容器日志占用/);
  assert.match(html,/后台分析中，可稍后刷新/);
  assert.match(html,/其他资源与采样信息/);
  assert.doesNotMatch(html,/data-trigger="true"><dt>CPU/);
});
test('CPU alert keeps unrelated resources collapsed and errors visible',()=>{
  const c=context();
  const html=c.monitorAlertsSnapshotContent({item:{id:'x',metric:'cpu'},snapshot:{
    nodes:[{role:'worker',stats:{cpu:95},collection_error:'采集失败'}]}});
  assert.match(html,/故障信息[\s\S]*采集失败/);
  assert.match(html,/data-trigger="true"><dt>CPU/);
  assert.match(html,/<details class="ma-snapshot-panel ma-snapshot-extra"><summary>/);
});
