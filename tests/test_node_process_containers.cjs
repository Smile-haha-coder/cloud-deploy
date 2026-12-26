const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
const start=html.indexOf('function monRtNodeNumber(');
const end=html.indexOf('function monRtNodeFindings(',start);
assert.ok(start>=0&&end>start);
const helpers={};
vm.runInNewContext(html.slice(start,end),helpers);

test('processes resolve unique cached container IDs and reject ambiguous matches',()=>{
  const id='a'.repeat(64), container={ID:id.slice(0,12),Names:'api'};
  assert.equal(helpers.monRtNodeProcessContainer({container_id:id},[container]),container);
  assert.equal(helpers.monRtNodeProcessContainer({container_id:'invalid'},[container]),null);
  assert.equal(helpers.monRtNodeProcessContainer({container_id:id.slice(0,12)},
    [{ID:id},{ID:id.slice(0,12)+'b'.repeat(52)}]),null);
});

test('process search matches cached container names and images',()=>{
  const id='a'.repeat(64), rows=[{pid:1,name:'java',container_id:id},{pid:2,name:'db'}];
  const containers=[{ID:id.slice(0,12),Names:'api',Image:'app:v1'}];
  assert.equal(helpers.monRtNodeProcessRows(rows,'API','pid',containers)[0].pid,1);
  assert.equal(helpers.monRtNodeProcessRows(rows,'app:v1','pid',containers).length,1);
  assert.equal(rows[0].pid,1);
});

test('node process container display uses names only and never exposes IDs',()=>{
  const renderStart=html.indexOf('function monRtRenderNodeProcs(');
  const renderEnd=html.indexOf('function monRtRenderProcs(',renderStart);
  const table={},status={},el={_nodeProcShell:true,querySelector:s=>s==='.nm-proc-table'?table:status};
  const id='a'.repeat(64);
  const ctx={...helpers,monRtSecEl:()=>el,monRtFmtTs:()=>'',monFmtKiB:String,
    escH:v=>String(v).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;'),
    monRtTblInner:(_headers,body)=>body.join(''),monRtState:{nodeProcessView:{query:'',sort:'pid'},ts:{},err:{},
      data:{procs:[{pid:1,container_id:id},{pid:2,container_id:'b'.repeat(64)},
        {pid:3,container_name:'/direct'},{pid:4,container_name:'c'.repeat(12)},
        {pid:5,docker_association:'none'},{pid:6}],
      processContainers:[{id:id.slice(0,12),name:'/api',image:'secret-image'},{ID:'b'.repeat(12)}]}}};
  vm.runInNewContext(html.slice(start,end)+html.slice(renderStart,renderEnd),ctx);
  ctx.monRtRenderNodeProcs();
  assert.match(table.innerHTML,/title="api">api<\/span>/);
  assert.match(table.innerHTML,/title="direct">direct<\/span>/);
  assert.equal((table.innerHTML.match(/容器名称不可用/g)||[]).length,2);
  assert.equal((table.innerHTML.match(/class="nm-proc-assoc">-<\/td>/g)||[]).length,2);
  assert.doesNotMatch(table.innerHTML,/a{12}|b{12}|c{12}|secret-image/);
});
