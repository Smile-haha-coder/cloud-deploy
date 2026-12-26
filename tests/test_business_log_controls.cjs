
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('frontend/business_logs.js','utf8');
function slice(a,b){const start=source.indexOf('function '+a+'('),end=source.indexOf('function '+b+'(',start+1);assert.ok(start>=0&&end>start);return source.slice(start,end);}
test('Docker follow toggles without running a query and preserves other options',()=>{
  const draft={fileMode:false,page:{watch:false},options:[{key:'timestamps',value:true}]};
  let redraws=0;
  const ctx={businessLogTerminalView:draft,businessLogTerminalTools:()=>redraws++};
  vm.runInNewContext(slice('businessLogToggleFollow','businessLogDockerArgs'),ctx);
  ctx.businessLogToggleFollow();
  assert.equal(draft.options.find(r=>r.key==='follow').value,true);
  ctx.businessLogToggleFollow();
  assert.equal(draft.options.length,1);
  assert.equal(draft.options[0].key,'timestamps');
  assert.equal(redraws,2);
  draft.page.watch=true;ctx.businessLogToggleFollow();assert.equal(redraws,2);
});
test('Selecting an available date range fills the full day',()=>{
  const fields=Object.fromEntries(['info','coverage','range','start-time','end-time'].map(k=>[k,{value:'',setAttribute(){}}]));
  fields.coverage.dataset={};fields.coverage.replaceChildren=()=>{};fields.coverage.append=b=>fields.pick=b;
  const draft={filters:{service:'app'},catalog:{dates:{app:['2026-12-18']}},coverage:true,page:{}};
  const ctx={businessLogTerminalView:draft,businessLogTerminalField:k=>fields[k],
    businessLogRanges:()=>[{start:'2026-12-18',end:'2026-12-18'}],businessLogTerminalSync(){},
    document:{createElement:()=>({})}};
  vm.runInNewContext(slice('businessLogCoverage','businessLogOptionKeys'),ctx);
  ctx.businessLogCoverage(draft);fields.pick.onclick();
  assert.equal(fields['start-time'].value,'00:00:00');
  assert.equal(fields['end-time'].value,'23:59:59');
  assert.equal(draft.filters['start-time'],'00:00:00');
  assert.equal(draft.coverage,false);
});

