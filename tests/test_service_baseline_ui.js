
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('frontend/ops_ui.js','utf8').split('/* Service baseline comparisons use persisted monitoring data only. */')[1];
assert.ok(source);
let user='admin',response,confirmText,call,closed=false;
const host={innerHTML:''};
const cfg={rules:[{id:'rule',type:'docker_service',service_name:'*'}]};
const item={scope:'opaque:[]/a',label:'机器 A',baseline:['old','gone'],current:[{name:'old',status:'停止',healthy:false},{name:'new',status:'运行',healthy:true}],available:true,mode:'fixed',revision:'r1'};
const context=vm.createContext({
  document:{getElementById:id=>id==='ma-baseline-body'?host:null},
  getActiveUserId:()=>user,isAdmin:()=>true,monitorAlertsCfg:()=>cfg,
  monitorAlertsState:{saving:false,writeVersion:0},CFG:{ops_monitor:{}},
  escH:s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),
  opsModal:()=>{},closeMo:()=>{closed=true},toast:()=>{},monitorAlertsRenderAll:()=>{},
  cdpConfirm:async text=>{confirmText=text;return true},
  cdpApiCall:async (...args)=>{call=args;if(response instanceof Error)throw response;return response}
});
vm.runInContext(source,context);
const run=s=>vm.runInContext(s,context);
(async()=>{
  response={ok:true,items:[structuredClone(item)]};
  await run("monitorAlertsOpenBaseline('rule')");
  assert.match(host.innerHTML,/缺失/);
  assert.match(host.innerHTML,/新增/);
  assert.match(host.innerHTML,/异常/);
  run("monitorAlertsBaselineAction('current')");
  assert.deepEqual(Array.from(run('monitorAlertsBaselineState.names')).sort(),['new','old']);
  run("monitorAlertsBaselineAction('remove','old')");
  assert.deepEqual(Array.from(run('monitorAlertsBaselineState.names')),['new']);
  response={ok:true,items:[{...item,available:false,current:[],reason:'缓存不可用'}]};
  await run('monitorAlertsLoadBaseline()');
  assert.doesNotMatch(host.innerHTML,/缺失/);
  assert.match(host.innerHTML,/按当前列表勾选/);
  run("monitorAlertsBaselineAction('current')");
  assert.deepEqual(Array.from(run('monitorAlertsBaselineState.names')),['new']);
  response=new Error('offline');
  await run('monitorAlertsLoadBaseline()');
  assert.equal(run('monitorAlertsBaselineState.items.length'),0);
  assert.doesNotMatch(host.innerHTML,/仅移除此项/);
  response={ok:true,items:[structuredClone(item)]};
  await run('monitorAlertsLoadBaseline()');
  run("monitorAlertsBaselineAction('mode','auto')");
  response={ok:true,node_alerts:{rules:[]}};
  await run('monitorAlertsSaveBaseline()');
  assert.match(confirmText,/机器 A/);
  assert.match(confirmText,/历史名单/);
  assert.equal(call[0],'save_node_monitor');
  assert.equal(call[1].service_baseline_edit.scope,item.scope);
  assert.equal(call[1].service_baseline_edit.mode,'auto');
  assert.equal(call[2],false);
  assert.equal(call[3],'admin');
  assert.equal(context.CFG.ops_monitor.node_alerts.rules.length,0);
  assert.ok(closed);
  response={ok:true,items:[structuredClone(item)]};
  await run("monitorAlertsOpenBaseline('rule')");
  user='other';
  const previous=host.innerHTML;
  await run('monitorAlertsLoadBaseline()');
  assert.equal(host.innerHTML,previous);
  console.log('Service baseline UI tests passed');
})().catch(e=>{console.error(e);process.exitCode=1});
