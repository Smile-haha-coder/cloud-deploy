
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
function extract(name,next){
  const a=html.indexOf('function '+name+'(');
  const b=html.indexOf('function '+next+'(',a+1);
  assert.ok(a>=0&&b>a);
  return html.slice(a,b);
}
test('Swarm issues ignore old shutdown tasks and rank rollback and shortage',()=>{
  const ctx={};
  vm.runInNewContext(extract('swOpsParseReplicas','swOpsSvcPlacement')+
    extract('swOpsProblemServices','swOpsSortServices'),ctx);
  const problems=ctx.swOpsProblemServices([
    {service:'failed',current:'Rejected 1s ago',desired:'Running'},
    {service:'old',current:'Failed',desired:'Shutdown'},
    {name:'other.1.id',current:'Failed',desired:'Running'}
  ]);
  assert.ok(problems.has('failed'));
  assert.ok(problems.has('other'));
  assert.ok(!problems.has('old'));
  assert.equal(ctx.swOpsIssueRank({name:'failed',replicas:'2/2'},problems),2);
  assert.equal(ctx.swOpsIssueRank({name:'short',replicas:'1/2'},problems),2);
  assert.equal(ctx.swOpsIssueRank({name:'rollback',update_state:'rollback_paused'},problems),3);
  assert.equal(ctx.swOpsIssueRank({name:'ok',replicas:'2/2'},problems),0);
});
test('Swarm renders only the active view on snapshot updates',()=>{
  const calls=[];
  const ctx={
    swOpsNormView:x=>x,swOpsState:{view:'workload'},
    document:{querySelectorAll:()=>[],getElementById:()=>null}
  };
  for(const name of ['swOpsRenderSummary','swOpsSyncClusterPanes','swOpsDrawTopo',
    'swOpsRenderSideDetail','swOpsRenderNodeTable','swOpsRenderWorkload',
    'swOpsRenderNetwork','swOpsPaintTs','opsSwarmPaintError']){
    ctx[name]=()=>calls.push(name);
  }
  vm.runInNewContext(extract('swOpsRenderBody','swOpsStopPoll'),ctx);
  ctx.swOpsRenderBody();
  assert.ok(calls.includes('swOpsRenderWorkload'));
  assert.ok(!calls.includes('swOpsDrawTopo'));
  assert.ok(!calls.includes('swOpsRenderNodeTable'));
  assert.ok(!calls.includes('swOpsRenderNetwork'));
});

test('Docker abnormal filter and bulk selection use the same visible containers',()=>{
  const ctx={monRtState:{data:{docker:{containers:[
    {Names:'ok',Status:'Up 2 hours (healthy)'},
    {Names:'bad',Status:'Exited (137)'},
    {Names:'retry',Status:'Restarting (1)'},
    {Names:'stopped',Status:'Exited (0)'}
  ]}},selContainers:{ok:true}},dkOpsIsPage:()=>false,dkOpsRender:()=>{}};
  vm.runInNewContext(extract('dkOpsContainerIssue','dkOpsRender'),ctx);
  vm.runInNewContext(extract('nmBoardSelAll','nmBoardToggleSelAll'),ctx);
  ctx.dkOpsToggleIssues();
  assert.equal(Object.keys(ctx.monRtState.selContainers).length,0);
  assert.equal(ctx.dkOpsVisibleContainers().length,2);
  ctx.nmBoardSelAll('c',true);
  assert.deepEqual(Object.keys(ctx.monRtState.selContainers).sort(),['bad','retry']);
});
