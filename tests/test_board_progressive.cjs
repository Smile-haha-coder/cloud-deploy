'use strict';
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const test=require('node:test');
async function run(file){
  const src=fs.readFileSync(file,'utf8');
  const fn=name=>{
    const start=src.indexOf('async function '+name+'(');
    return src.slice(start,src.indexOf('\n}',start)+2);
  };
  const nodes=Array.from({length:20},(_,i)=>({key:String(i),kind:i<16?'machine':'ssh'}));
  const state={user:'u',samples:new Map(),interval:10000},events=[];
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const start=performance.now();
  const paint=(type,count)=>events.push([type,count,Math.round(performance.now()-start)]);
  const ctx={performance,document:{hidden:false},nodeBoard:state,opsUser:()=>state.user,nodeBoardIsPage:()=>true,
    nodeBoardCatalog:()=>nodes,nodeBoardKeys:()=>nodes.map(n=>n.key),opsUsesMachinePool:()=>true,
    nodeBoardPoolReadings:async pooled=>{await sleep(20);return new Map(pooled.map(n=>[n.key,{stats:{}}]))},
    nodeBoardStoreReading:(n,r)=>state.samples.set(n.key,r),nodeBoardReadSsh:async n=>{
      await sleep([30,45,70,230][Number(n.key)-16]);state.samples.set(n.key,{stats:{}});
    },nodeBoardPaintReady:rows=>paint('patch',rows.size),nodeBoardRender:()=>paint('full',nodes.length),
    nodeBoardSchedule(){},nodeBoardPersistSamples(){},requestAnimationFrame:fn=>setTimeout(fn,10),cancelAnimationFrame:clearTimeout};
  vm.runInNewContext(fn('opsPool')+'\n'+fn('nodeBoardRefresh'),ctx);
  await ctx.nodeBoardRefresh();
  return events;
}
test('cached nodes and fast SSH results paint before the last node',async()=>{
  if(process.env.CDP_BOARD_BASELINE)console.log('baseline',await run(process.env.CDP_BOARD_BASELINE));
  const events=await run(require.resolve('../frontend/ops_ui.js'));
  console.log('progressive',events);
  assert.equal(events[0][1],16);
  assert.ok(events.some(([type,count])=>type==='patch'&&count<4));
  assert.equal(events.filter(([type])=>type==='full').length,1);
  assert.equal(events.at(-1)[0],'full');
});
