const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const source=fs.readFileSync('frontend/ops_ui.js','utf8');
function context(){
  const root={innerHTML:''}, ctx=vm.createContext({
    document:{querySelector:()=>root,getElementById:()=>null},
    escH:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;'),fmt:v=>v,root
  });
  vm.runInContext(source.slice(source.indexOf('function basRequestTimedOut('),
    source.indexOf('function basRefreshRequestExpiryUi()'))+
    'let basRequests={items:[],selected:new Set(),historyQuery:""};function basUpdateRequestRecordControls(){}',ctx);
  return ctx;
}
test('each request displays source and result separately',()=>{
  const ctx=context();
  vm.runInContext(`basRequests.items=[
    {id:'1',region:'EU',role:'worker',origin:'auto',mode:'renew',status:'failed',error:'timeout'},
    {id:'2',region:'EU',role:'worker',origin:'manual',mode:'reuse_or_create',status:'reused'},
    {id:'3',region:'EU',role:'worker',status:'created'}
  ];basRenderApplyHistory();`,ctx);
  assert.equal((ctx.root.innerHTML.match(/class="bas-record-card bas-record-row"/g)||[]).length,3);
  for(const text of ['自动续期','手动点击','来源未知','失败','已复用','申请成功','timeout'])assert.ok(ctx.root.innerHTML.includes(text));
  assert.equal(vm.runInContext("basRequestMatches({origin:'auto'})",ctx),true);
});
