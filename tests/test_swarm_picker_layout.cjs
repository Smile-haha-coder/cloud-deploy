const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
test('recent Managers are account scoped, permission filtered and opened by ID',()=>{
 const start=html.indexOf('function swOpsRecentIds(');
 const end=html.indexOf("document.addEventListener('click',event=>",start);
 const storage=new Map(),calls=[],els={'sw-recent':{},'sw-region':{},'sw-recent-list':{}};
 let user='alice';
 const ctx=vm.createContext({opsUser:()=>user,localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},
  getAllMachines:()=>[{id:'a',region:'cn',name:'pass',role:'manager'}],
  document:{getElementById:id=>els[id]},CFG:{regions:{}},swOpsState:{},escH:String,opsOn:()=>'',
  swOpsRegionChange:id=>calls.push(id)});
 vm.runInContext(html.slice(start,end),ctx);
 ctx.swOpsRememberManager('a');ctx.swOpsRememberManager('removed');ctx.swOpsRenderRecent();
 assert.match(els['sw-recent-list'].innerHTML,/pass/);
 assert.doesNotMatch(els['sw-recent-list'].innerHTML,/removed/);
 user='bob';ctx.swOpsChooseRecent('a');assert.deepEqual(calls,[]);
 user='alice';ctx.swOpsChooseRecent('a');assert.deepEqual(calls,['a']);
 assert.equal(els['sw-region'].value,'cn');
 ctx.swOpsRememberManager('a',true);assert.doesNotMatch(els['sw-recent-list'].innerHTML,/pass/);
});
test('Swarm uses shared pickers and retains backing selects',()=>{
 for(const id of ['sw-region','sw-machine']){
  assert.match(html,new RegExp('id="'+id+'-pick"'));
  assert.match(html,new RegExp('<select id="'+id+'" hidden'));
 }
});
test('shared picker changes original select and calls the existing handler',()=>{
 const start=html.indexOf('function swOpsRenderPickers(');
 const end=html.indexOf('function swOpsRegionChange(',start);
 const pickers={},calls=[];
 const ctx=vm.createContext({opsFillRegionPicker:(id,spec)=>{pickers[id]=spec},swOpsState:{region:''},
  swOpsRegionChange:()=>calls.push('region'),swOpsMachineChange:()=>calls.push('machine')});
 vm.runInContext(html.slice(start,end),ctx);
 const region={value:'',options:[{value:'',textContent:'请选择'},{value:'ap',textContent:'亚太'}]};
 const machine={value:'',options:[]};
 ctx.swOpsRenderPickers(region,machine);
 assert.equal(pickers['sw-region-pick'].activeKey,'');
 pickers['sw-region-pick'].onSelect('ap');
 assert.equal(region.value,'ap');
 assert.deepEqual(calls,['region']);
 assert.equal(pickers['sw-machine-pick'].nodes.length,0);
});
test('alert tabs live in the persistent header',()=>{
 const head=html.slice(html.indexOf('<div class="ma-head">'),html.indexOf('<div class="ma-summary"'));
 assert.match(head,/role="tablist"/);
 assert.match(head,/data-ma-view="history"/);
 assert.match(head,/data-ma-view="rules"/);
});
