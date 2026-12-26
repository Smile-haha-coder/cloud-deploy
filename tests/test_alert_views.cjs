'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'..','frontend','ops_ui.js'),'utf8');
function context(){
  const c={escH:v=>String(v??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'),
    opsmonAlertLevel:v=>v||'normal',opsmonAlertLevelLabel:()=> '告警',monitorAlertsActionBaseUrl:()=>'',
    fmtCn:()=>'',monFmtBytes:v=>String(v),workspaceIcon:()=>'',URL};
  vm.createContext(c);vm.runInContext(source,c);return c;
}
test('container resource view includes only running containers and sorts by CPU or host share',()=>{
  const c=context(),nodes=[{region:'CN',role:'worker',stats:{mem_total:400},containers:[
    {Names:'slow',State:'running'},{Names:'fast',Status:'Up 2 hours'},{Names:'dead',State:'exited'}],
    container_stats:[{Name:'slow',CPUPerc:'1%',MemUsage:'100KiB / 400KiB'},{Name:'fast',CPUPerc:'20%',MemUsage:'200KiB / 400KiB'}]}];
  const rows=c.monitorAlertsRunningContainers(nodes);
  assert.equal(rows.length,2);
  const headers=['名称','CPU','系统占比%'],data=[['slow','1%','25%'],['fast','20%','50%']];
  for(const sort of ['cpu','share']){
    const html=c.monitorAlertsResourceTable('容器',headers,data,true,sort);
    assert.ok(html.indexOf('fast')<html.indexOf('slow'));
    assert.match(html,/aria-sort="descending"/);
  }
});
test('snapshot defaults to requested container view and shows fault objects separately',()=>{
  const c=context();
  const html=c.monitorAlertsSnapshotContent({item:{id:'a',kind:'docker_service'},snapshot:{nodes:[],
    service_evidence:{service:'api',containers:[{name:'failed',state:'exited'}],tasks:[]}}},'share');
  assert.match(html,/data-ma-resource-view="containers" aria-pressed="true"/);
  assert.match(html,/data-ma-resource-panel="machines" hidden/);
  assert.match(html,/故障对象[\s\S]*failed/);
  assert.match(html,/没有已归档的运行中容器/);
});
test('missing process container name displays a dash',()=>{
  const c=context(),html=c.monitorAlertsProcessTable('进程',[{name:'java',container_id:'123'}],false,true);
  assert.match(html,/<td>-<\/td>/);
});
test('a grouped alert opens only the affected accessible nodes without replacing saved selection',()=>{
  const c=context(),pages=[];
  Object.assign(c,{canAccess:()=>true,opsUser:()=> 'ops',getSshHosts:()=>[],
    getAllMachines:()=>['a','b','c'].map(role=>({id:role,region:'CN',role})),
    nav:key=>pages.push(key),nodeBoardRender:()=>{}});
  vm.runInContext("nodeBoard.selected=['m:c']",c);
  c.dsOpenAlertNodeBoard([['CN','a'],['CN','b'],['EU','c']]);
  const keys=()=>Array.from(c.nodeBoardKeys(new Map(c.nodeBoardCatalog().map(n=>[n.key,n]))));
  assert.deepEqual(keys(),['m:a','m:b']);
  assert.deepEqual(pages,['nodeboard']);
  c.nodeBoardClearFocus();
  assert.deepEqual(keys(),['m:c']);
});
