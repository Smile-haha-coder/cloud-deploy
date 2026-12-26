'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../frontend/index.html'),'utf8');
const code=html.slice(html.indexOf('function dkOpsScope('),html.indexOf('function dkOpsIntervalChange('));
function sample(){
  return {available:true,containers:[{ID:'abc',Names:'api',State:'running'}],images:[],volumes:[],networks:[],stats:[]};
}
function setup(){
  const state={dkTabId:'a',data:{},err:{},ts:{}};
  const c={monRtState:state,opsUser:()=>'user',opsTargetTab:()=>true,dkOpsIsPage:()=>true,
    HAS_HTTP_BRIDGE:true,opsUsesMachinePool:()=>true,nodeBoardCatalog:()=>[{key:'a',kind:'machine',region:'CN',source:{role:'pre'}}],
    dkOpsSetLoading(){},dkOpsRenderInstanceStatus(){},nmFillSpecRow(){},dkOpsRender(){c.renders++},
    monRtApplyStats(section,stats){state.data[section]=section==='overview'?stats:stats.docker},
    row:{state:'ok',managed:true,resources_at:10,stats:{cpu:1},resources:{docker:sample()}},
    opsReadMachinePool:async()=>{c.calls++;return new Map([['["CN","pre"]',c.row]])},
    opsReadTargetStats:async()=>{c.live++;return {ok:true,stats:{docker:sample()},collected_at:20}},
    calls:0,live:0,renders:0,document:{querySelectorAll:()=>[],getElementById:()=>null}};
  vm.runInNewContext(code,c);
  return c;
}
test('Docker coalesces ticks, keeps the last good view on failure and accepts verified empty results',async()=>{
  const c=setup(),s=c.monRtState,refresh=()=>c.dkOpsRefresh(false);
  await Promise.all([refresh(),refresh(),refresh()]);
  assert.equal(c.calls,1);assert.equal(c.renders,1);assert.equal(s.data.overview.cpu,1);
  const good=s.data.docker;
  await refresh();assert.equal(c.renders,1);
  for(const partial of [{available:false},{containers:[],warnings:['containers: timeout']},{containers_verified:false},{containers:[]},{images:null}]){
    c.row.resources_at++;c.row.resources.docker={...sample(),...partial};s.dkRetryAt=0;
    assert.equal(await refresh(),false);assert.ok(s.err.docker);assert.equal(s.data.docker,good);
    const calls=c.calls;await refresh();assert.equal(c.calls,calls);
  }
  assert.equal(c.live,0);assert.equal(c.renders,1);
  c.row.resources_at++;c.row.resources.docker={...sample(),containers:[],containers_verified:true};s.dkRetryAt=0;
  assert.equal(await refresh(),true);assert.equal(s.data.docker.containers.length,0);assert.equal(s.err.docker,'');
});
test('Docker manual request queues once and older pool snapshots cannot undo a live result',async()=>{
  const c=setup();
  await Promise.all([c.dkOpsRefresh(false),c.dkOpsRefresh(true),c.dkOpsRefresh(true)]);
  assert.equal(c.live,2); // live docker plus overview
  assert.equal(c.monRtState.ts.docker,20000);
  assert.equal(await c.dkOpsRefresh(false),false);assert.equal(c.renders,2);
});
test('Docker ignores late responses after a switch or a local operation',async()=>{
  for(const change of [{dkTabId:'b'},{dkOpsPending:{command:'restart'}},{dkOpsBusy:true}]){
    const c=setup(),p=c.dkOpsRefresh(false);
    Object.assign(c.monRtState,change);
    assert.equal(await p,false);assert.equal(c.renders,0);assert.equal(c.monRtState.data.docker,undefined);
  }
});
test('Docker updates cells without replacing stable container rows',()=>{
  const c=setup(),cells=Array.from({length:7},()=>({textContent:''}));
  c.document.querySelectorAll=()=>[{cells,dataset:{containerId:'abc'}}];
  const next=sample();next.stats=[{ID:'abc',CPUPerc:'30%',MemPerc:'20%'}];
  assert.equal(c.dkOpsPatchTable(sample(),next),true);
  assert.equal(cells[4].textContent,'30%');assert.equal(cells[5].textContent,'20%');
  next.containers[0].ID='other';assert.equal(c.dkOpsPatchTable(sample(),next),false);
});
test('Docker image deletion stays locked until a successful live refresh',async()=>{
  const c=setup(),s=c.monRtState;
  assert.match(html,/monRtState\.dkOpsBusy=false;\s*monRtState\.dkOpsRefreshRequired=true;[\s\S]{0,180}await dkOpsRefresh\(true,true\)/);
  s.dkOpsRefreshRequired=true;
  assert.equal(await c.dkOpsRefresh(false),false);
  const live=c.opsReadTargetStats;
  c.opsReadTargetStats=async()=>({ok:false});
  assert.equal(await c.dkOpsRefresh(true,true),false);
  assert.equal(s.dkOpsRefreshRequired,true);
  c.opsReadTargetStats=live;
  assert.equal(await c.dkOpsRefresh(true,true),true);
  assert.equal(s.dkOpsRefreshRequired,false);
});

test('Docker refresh patches the correct container after severity sorting',()=>{
  const c=setup(),take=(id)=>({dataset:{containerId:id},cells:Array.from({length:7},()=>({textContent:''}))});
  const a=take('abc'),b=take('def');
  c.document.querySelectorAll=()=>[b,a];
  const prev=sample();prev.containers.push({ID:'def',Names:'worker',Status:'Exited (137)'});
  const next={...prev,stats:[{ID:'abc',CPUPerc:'12%'},{ID:'def',CPUPerc:'1%'}]};
  assert.equal(c.dkOpsPatchTable(prev,next),true);
  assert.equal(a.cells[4].textContent,'12%');
  assert.equal(b.cells[4].textContent,'1%');
  c.monRtState.dkFilters={sort:'cpu'};
  assert.equal(c.dkOpsPatchTable(prev,next),false);
});
test('container triage identifies unhealthy up containers, filters by image and sorts measured usage',()=>{
  const c=setup();
  vm.runInNewContext(html.slice(html.indexOf('function dkOpsImageCreatedTs('),html.indexOf('function dkOpsImageSortNewest(')),c);
  vm.runInNewContext(html.slice(html.indexOf('function dkOpsContainerIssue('),html.indexOf('function dkOpsRender(refresh')),c);
  const dk=sample();c.monRtState.data.docker=dk;
  dk.containers.push({ID:'bad',Names:'worker',Image:'qc/app:v2',Status:'Up 2 hours (unhealthy)'},{ID:'off',Names:'done',Status:'Exited (0)'});
  c.dkOpsRender=()=>{};
  c.dkOpsFilter('state','issue');c.dkOpsFilter('search','worker v2');
  assert.equal(c.dkOpsVisibleContainers()[0].ID,'bad');
  c.dkOpsFilter('reset');
  c.dkOpsFilter('sort','mem');
  assert.deepEqual(Array.from(c.dkOpsContainerRows({bad:{MemPerc:'9%'},abc:{MemPerc:'50%'}}),r=>r.cId),['abc','bad','off']);
  assert.equal(dk.containers[0].ID,'abc');
});

test('containers default to creation time across offsets, with issues only filtered on request',()=>{
  const c=setup(),s=c.monRtState;
  const section=(start,end)=>html.slice(html.indexOf('function '+start+'('),html.indexOf('function '+end+'('));
  vm.runInNewContext(section('dkOpsImageCreatedTs','dkOpsImageSortNewest')+section('dkOpsContainerIssue','dkOpsRender'),c);
  s.data.docker={containers:[
    {ID:'bad',Status:'Exited (137)',CreatedAt:'2026-12-20 17:20:01 +0800 CST'},
    {ID:'none',Status:'Up 5 hours'},
    {ID:'new',Status:'Up 1 hour',CreatedAt:'2026-12-20 10:20:01 +0000 UTC'}]};
  const ids=()=>Array.from(c.dkOpsContainerRows({}),r=>r.cId);
  assert.deepEqual(ids(),['new','bad','none']);
  c.dkOpsFilter('sort','oldest');
  assert.deepEqual(ids(),['bad','new','none']);
  c.dkOpsFilter('state','issue');
  assert.deepEqual(ids(),['bad']);
  c.dkOpsFilter('reset');
  assert.deepEqual(ids(),['new','bad','none']);
});
test('Docker recent instances are deduplicated by account and removal keeps the active instance',()=>{
  const c=setup(),store=new Map();
  c.localStorage={getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)};
  vm.runInNewContext(html.slice(html.indexOf('function dkOpsRecentKeys('),html.indexOf('function dkOpsRenderInstList(')),c);
  c.dkOpsRenderInstList=()=>{};
  for(const key of ['a','b','a'])c.dkOpsRememberInstance(key);
  assert.deepEqual([...c.dkOpsRecentKeys()],['b','a']);
  c.dkOpsRemoveRecent('a');
  assert.equal(c.monRtState.dkTabId,'a');
  c.opsUser=()=> 'other';
  assert.deepEqual([...c.dkOpsRecentKeys()],[]);
  c.opsUser=()=> 'user';
  assert.deepEqual([...c.dkOpsRecentKeys()],['b']);
});
