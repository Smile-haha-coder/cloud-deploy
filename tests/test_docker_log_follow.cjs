
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
function section(a,b){const start=html.indexOf(a),end=html.indexOf(b,start+a.length);assert.ok(start>=0&&end>start);return html.slice(start,end);}
function setup(fetch){
  const elements={'dk-log-follow-chk':{checked:true},'dk-log-stop':{style:{}},'dk-log-run':{disabled:false}};
  const w={container:'app',seq:0,filters:[],pre:{innerHTML:''}};
  const logs=[],timers=[];
  const ctx={dkLogWin:w,document:{getElementById:id=>elements[id]},setTimeout:fn=>{timers.push(fn);return timers.length},
    clearTimeout(){},dkLogWinEnsure:()=>w,dkLogWinCommitNewFilter(){},dkOpsLogLines:()=>100,
    dkLogWinBuildCmd:(n,f)=>'docker logs --tail '+n+(f?' -f':''),dkLogWinFetchOnce:fetch,
    dkLogWinSetStatus:t=>logs.push(t),dkLogWinAppend:t=>logs.push(t),
    dkLogWinFollowOutput:(_,t)=>t||'',dkLogStripAnsi:t=>t||'',dkLogWinFilterText:t=>t,
    filtersHintEmpty:()=>'(empty)',fmtAppClock:()=>'',toast(){}};
  vm.runInNewContext(section('function dkLogWinStopFollow(','async function dkLogWinFetchOnce(')+
    section('function dkLogWinSchedule(','async function dkLogWinRun(')+
    section('async function dkLogWinRun(','function filtersHintEmpty(')+
    section('async function dkLogWinPollTick(','function dkOpsTeeLogOutput('),ctx);
  return {ctx,w,elements,logs,timers};
}
test('following survives a failed poll and preserves the checked setting',async()=>{
  let count=0;
  const {ctx,w,elements,timers,logs}=setup(async()=>++count===1?{ok:true,output:'first'}:{ok:false,error:'offline'});
  await ctx.dkLogWinRun();
  assert.equal(elements['dk-log-follow-chk'].checked,true);
  assert.equal(w.following,true);
  assert.equal(timers.length,1);
  await ctx.dkLogWinPollTick(w.seq);
  assert.equal(w.following,true);
  assert.equal(timers.length,2);
  assert.ok(logs.some(x=>x.includes('等待重试')));
  ctx.dkLogWinStopFollow();
  assert.equal(w.following,false);
  assert.equal(elements['dk-log-follow-chk'].checked,false);
});
test('stopping during an in-flight read ignores the old result',async()=>{
  let resolve;
  const pending=new Promise(r=>resolve=r);
  const {ctx,w,logs}=setup(()=>pending);
  const run=ctx.dkLogWinRun();
  ctx.dkLogWinStopFollow();
  resolve({ok:true,output:'stale'});
  await run;
  assert.equal(w.following,false);
  assert.ok(!logs.includes('stale'));
});
test('incremental commands request all since the cursor and only follow when selected',()=>{
  const ctx={dkLogWin:{container:'app',kind:'service'},dkOpsDockerToken:s=>s};
  vm.runInNewContext(section('function dkLogWinBuildCmd(','function dkLogWinFilterText('),ctx);
  assert.match(ctx.dkLogWinBuildCmd(100,true,''),/--tail 100.*-f/);
  assert.match(ctx.dkLogWinBuildCmd(100,false,'2026-12-18T00:00:00Z'),/--tail all.*--since/);
  assert.doesNotMatch(ctx.dkLogWinBuildCmd(100,false,''),/ -f/);
});

