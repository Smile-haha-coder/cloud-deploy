const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const context = vm.createContext({canAct:()=>true});
vm.runInContext(fs.readFileSync('frontend/alert_detail.js','utf8'),context);
const record = {id:'42',kind:'resource',metric:'CPU',event:'CPU 使用率过高',value:'92%',threshold:'90%',
  alert_level:'critical',status:'alert',at:'2026-12-23 13:00:00',count:1};
test('diagnosis uses archived values and escapes user-controlled text',()=>{
  const html=context.acRenderDetail({...record,event:'<script>alert(1)</script>'},{
    nodes:[{node:'worker1',cpu_top:[{name:'java',pid:123,container_name:'cloud-app',cpu:91,rss_kb:1024}]}]
  });
  assert.match(html,/&lt;script&gt;/);
  assert.doesNotMatch(html,/<script>/);
  assert.match(html,/cloud-app/);
  assert.match(html,/data-acd-trend/);
  assert.match(html,/acAction\('ack'/);
});
test('recovered alert has no acknowledgment or mute action',()=>{
  const html=context.acRenderDetail({...record,status:'recovered'});
  assert.match(html,/已恢复/);
  assert.doesNotMatch(html,/acAction\(/);
});
test('timeline and notifications use recorded events',()=>{
  const r={...record,actions:[{action:'ack',actor:'operator',at:123}],deliveries:[{ok:false,channel:'mail',error:'timeout'}]};
  assert.match(context.acRenderDetail(r,null,'timeline'),/operator/);
  assert.match(context.acRenderDetail(r,null,'notifications'),/timeout/);
});
test('service and heartbeat show specific evidence',()=>{
  assert.match(context.acRenderDetail({...record,kind:'swarm_restart'},{
    service_evidence:{tasks:[{name:'svc.1',error:'failed'}]}
  }),/svc.1/);
  assert.match(context.acRenderDetail({...record,kind:'heartbeat'}),/连接诊断/);
});
test('chart uses only archived points and handles missing data',()=>{
  assert.match(context.acDetailTrendChart({machines:[]},'cpu','90%','CPU'),/没有该指标/);
  const html=context.acDetailTrendChart({machines:[{node:'worker',points:[{at:1000,cpu:80},{at:1060,cpu:95}]}]},'cpu','90%','CPU');
  assert.match(html,/<svg/);
  assert.match(html,/2 个归档区间/);
});
test('suppression and maintenance state and reason are visible in detail and timeline',()=>{
  const r={...record,disposition:{state:'maintenance',reason:'例行维护',at:1700000000000}};
  assert.match(context.acRenderDetail(r),/维护静默/);
  const timeline=context.acRenderDetail(r,null,'timeline');
  assert.match(timeline,/维护窗口静默/);
  assert.match(timeline,/例行维护/);
  assert.match(context.acRenderDetail({...r,disposition:{...r.disposition,state:'suppressed'}}),/已抑制/);
});
test('mute and unmute actions include actor and expiration in timeline',()=>{
  const html=context.acRenderDetail({...record,actions:[
    {action:'mute',at:1700000000000,until:1700003600000,actor:'admin',reason:'排查'},
    {action:'unmute',at:1700003700000,actor:'admin'}
  ]},null,'timeline');
  assert.match(html,/静默至/);
  assert.match(html,/解除静默/);
  assert.match(html,/排查/);
});
test('restricted snapshot explains unavailable details',()=>{
  assert.match(context.acRenderDetail(record,null,'diagnosis',true),/超出当前账号访问范围/);
  assert.doesNotMatch(context.acRenderDetail(record,null,'diagnosis',false),/超出当前账号访问范围/);
});
