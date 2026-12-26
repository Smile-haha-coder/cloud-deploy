const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
const block=(from,to)=>html.slice(html.indexOf(from),html.indexOf(to,html.indexOf(from)));
const ctx=vm.createContext({});
vm.runInContext(block('function swOpsParseReplicas(','function swOpsSvcPlacement(')+
  block('function swOpsTaskIsStarting(','function swOpsTaskIsLive(')+
  block('function swRestartTasks(','function swRestartPaint('),ctx);
const old={id:'a',service:'api',current:'Running',desired:'Running'};
const next={...old,id:'b'};
const run=()=>({name:'api',serviceId:'one',version:10,state:'completed',ids:new Set(['a'])});
function snap(state,tasks,version=11,replicas='1/1'){
  return {ok:true,tasks,services:[{id:'one',name:'api',spec_version:version,replicas,update_state:state}]};
}
test('restart waits for new tasks and the old instance to exit',()=>{
  const r=run();
  assert.equal(ctx.swRestartObserve(r,snap('completed',[old],10)).label,'已提交，等待新快照');
  assert.equal(ctx.swRestartObserve(r,snap('updating',[old,{...next,current:'Preparing'}])).starting,1);
  assert.equal(ctx.swRestartObserve(r,snap('completed',[old,next])).done,undefined);
  assert.equal(ctx.swRestartObserve(r,snap('completed',[next],12,'1/2')).done,undefined);
  assert.equal(ctx.swRestartObserve(r,snap('completed',[next],13)).label,'重启完成');
});
test('paused, rollback and missing snapshots never appear as success',()=>{
  for(const state of ['paused','rollback_started','rollback_paused','rollback_completed']){
    assert.equal(ctx.swRestartObserve(run(),snap(state,[next])).tone,'err');
  }
  assert.equal(ctx.swRestartObserve(run(),null).done,undefined);
});
test('image column precedes version in workload header and rows',()=>{
  assert.match(html,/<th>镜像<\/th>\s*<th class="ver">版本/);
  assert.match(html,/img\.name\)\}<\/td>\s*<td class="ver">/);
});

test('restart board follows job acknowledgement and stays scoped to the manager',async()=>{
  const host={querySelectorAll:()=>[]};
  const state={managerId:'m1',region:'cn',snap:snap('completed',[old],10),snapTs:Date.now(),pollMs:2000};
  const jobs={};
  const ui=vm.createContext({document:{getElementById:()=>host},swOpsState:state,opsUser:()=>'alice',
    swJobStore:jobs,dkOpsProg:{},swOpsRunJob:async()=>({ok:true,job_id:'job'}),escH:String,
    swOpsTaskIsStarting:ctx.swOpsTaskIsStarting,swOpsParseReplicas:ctx.swOpsParseReplicas});
  vm.runInContext(block('const swRestartRuns=','async function swOpsSvcOp('),ui);
  await ui.swRestartStart('api',state.snap.services[0]);
  assert.match(host.innerHTML,/正在提交/);
  jobs.job={done:true,ok_flag:true};
  ui.swRestartPaint();
  assert.match(host.innerHTML,/等待新快照/);
  state.managerId='m2';
  ui.swRestartPaint();
  assert.equal(host.hidden,true);
  state.managerId='m1';
  state.snap=snap('completed',[next]);
  ui.swRestartPaint();
  assert.match(host.innerHTML,/重启完成/);
  state.snap=snap('updating',[old]);
  ui.swRestartPaint();
  assert.match(host.innerHTML,/重启完成/);
});
