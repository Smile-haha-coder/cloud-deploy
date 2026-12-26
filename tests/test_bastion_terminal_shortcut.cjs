const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
const start=html.indexOf('function basTerminalAvailable(');
const end=html.indexOf('function basMchRowHtml(',start);
assert.ok(start>=0&&end>start);
function fixture(){
  const machine={id:'m1'},session={session_ocid:'s1',bastion_host:'host',status:'ok'};
  const calls=[],ctx=vm.createContext({
    canAccess:()=>true,getMchById:id=>id===machine.id?machine:null,
    basLiveSessForMch:()=>session,basSessionInvalid:s=>!!s.invalid,sStatus:s=>s.status,
    escH:s=>String(s),toast:(...args)=>calls.push(['toast',...args]),
    nav:p=>calls.push(['nav',p]),document:{getElementById:()=>({classList:{contains:()=>true}})},
    monActiveTabId:'',monTabs:{},
    monNewPickerTab:()=>{ctx.monActiveTabId='tab1';ctx.monTabs.tab1={mode:'picker'}},
    monIsPickerTab:t=>t?.mode==='picker',
    monCloseTab:id=>calls.push(['close',id]),
    monConnectMach:async (...args)=>{calls.push(['connect',...args]);return 'tab1'}
  });
  vm.runInContext(html.slice(start,end),ctx);
  return {machine,session,ctx,calls};
}
test('terminal action only appears for an available selected session with SSH permission',()=>{
  const f=fixture();
  assert.match(f.ctx.basTerminalAction(f.machine,f.session),/data-session="s1"/);
  f.session.status='dead';
  assert.equal(f.ctx.basTerminalAction(f.machine,f.session),'');
  f.session.status='exp';f.session.invalid=true;
  assert.equal(f.ctx.basTerminalAction(f.machine,f.session),'');
  f.session.invalid=false;f.ctx.canAccess=()=>false;
  assert.equal(f.ctx.basTerminalAction(f.machine,f.session),'');
});
test('shortcut opens SSH page and a new tab for the selected session',async()=>{
  const f=fixture();
  await f.ctx.basOpenTerminal('m1','s1');
  assert.deepEqual(f.calls[0],['nav','monitor']);
  assert.equal(f.calls[1][0],'connect');
  assert.equal(f.calls[1][1],'m1');
  assert.equal(f.calls[1][2],'tab1');
  assert.equal(f.calls[1][3].forceNew,true);
  assert.equal(f.calls[1][3].expectedSessionId,'s1');
});
test('changed session and missing permission never connect',async()=>{
  const f=fixture();
  await f.ctx.basOpenTerminal('m1','old');
  f.ctx.canAccess=()=>false;
  await f.ctx.basOpenTerminal('m1','s1');
  assert.ok(f.calls.every(x=>x[0]==='toast'));
});
test('SSH connection verifies session again and can create a fresh tab',()=>{
  const raw=html.slice(html.indexOf('async function monConnectMachRaw('),html.indexOf('async function monConnectDirectRaw('));
  assert.doesNotMatch(raw,/opsWait\(/);
  assert.match(raw,/expectedSessionId&&getMchBastionSess\(m\)\?\.session_ocid!==opts.expectedSessionId/);
  assert.match(raw,/opts\?\.forceNew\?null:Object.values\(monTabs\).find\(matchExisting\)/);
});

test('a new terminal is independent of in-flight connections for the same machine',async()=>{
  const ops=fs.readFileSync('frontend/ops_ui.js','utf8');
  const ctx=vm.createContext({opsUser:()=>'qa',monTabs:{},monActiveTabId:null,monConnectMachRaw:async(id,tab)=>tab});
  vm.runInContext('const opsConnections=new Map();'+ops.slice(ops.indexOf('async function opsJoinConnection('),ops.indexOf('async function monConnectDirect(')),ctx);
  const ids=await Promise.all([ctx.monConnectMach('m1','existing'),ctx.monConnectMach('m1','new',{forceNew:true})]);
  assert.deepEqual(ids,['existing','new']);
});
test('a slow SSH connection leaves the newer terminal active',async()=>{
  const ops=fs.readFileSync('frontend/ops_ui.js','utf8');
  let finish;
  const ctx=vm.createContext({opsUser:()=>'qa',monTabs:{},monActiveTabId:null,
    monSetActiveTab(id){ctx.monActiveTabId=id},
    async monConnectMachRaw(id){
      ctx.monSetActiveTab(id);
      if(id==='slow')await new Promise(resolve=>finish=resolve);
      ctx.monTabs[id]={connected:true};
      return id;
    }});
  vm.runInContext('const opsConnections=new Map();'+ops.slice(ops.indexOf('async function opsJoinConnection('),ops.indexOf('async function monConnectDirect(')),ctx);
  const first=ctx.monConnectMach('slow');
  await Promise.resolve();
  await ctx.monConnectMach('fast');
  finish();
  await first;
  assert.equal(ctx.monActiveTabId,'fast');
});
test('session search combines status, IP and case-insensitive session name',()=>{
  const fields={'bas-query':{value:''},'bas-f-st':{value:'live'}};
  const ctx=vm.createContext({document:{getElementById:id=>fields[id]},basMchBreathSt:m=>m.st,
    basLiveSessForMch:m=>m.session,workspaceLatestSession:()=>null,basSessionDisplayName:s=>s.name});
  vm.runInContext(html.slice(html.indexOf('function basFilterMch('),html.indexOf('function rBastion(')),ctx);
  const rows=[{st:'ok',ip:'192.0.2.1'},{st:'exp',session:{name:'QA-A'}},{st:'dead'},{st:'none'},{st:'queued'}];
  assert.deepEqual(ctx.basFilterMch(rows),rows.slice(0,2));
  fields['bas-query'].value='qa-a';
  assert.deepEqual(ctx.basFilterMch(rows),[rows[1]]);
  fields['bas-query'].value='192.';
  assert.deepEqual(ctx.basFilterMch(rows),[rows[0]]);
  fields['bas-query'].value='';
  fields['bas-f-st'].value='pending';
  assert.deepEqual(ctx.basFilterMch(rows),rows.slice(2,4));
});
