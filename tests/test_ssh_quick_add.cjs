'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(require('node:path').join(__dirname,'../frontend/index.html'),'utf8');
function part(start,end){return html.slice(html.indexOf(start),html.indexOf(end,html.indexOf(start)))}
function setup(){
  const fields={'msf-save':{},'msf-name':{value:'Prod'},'msf-old':{value:''},'mon-targets-cats':{}};
  const calls=[],toasts=[];
  const ctx={fields,calls,toasts,document:{getElementById:id=>fields[id],querySelector:()=>null},
    CFG:{terminal:{ssh_hosts:[{id:'test',host:'example',password:'private'}]}},getActiveUserId:()=>'alice',
    HAS_HTTP_BRIDGE:true,cdpApiCall:async(...args)=>{calls.push(args);return {ok:true,ssh_folders:['Prod']}},
    toast:(...args)=>toasts.push(args),sshFolderRows:[],monTabs:{a:{mode:'picker'}},monActiveTabId:'a',
    monSshFolderOpen:{},monCatOpen:{},monIsPickerTab:t=>t.mode==='picker',monBindSidebarCtx(){},
    closeMo(){},rSshFolderChips(){},addLog(){},getAllMachines:()=>[],monGetRegionsByType:()=>[],escH:String};
  vm.createContext(ctx);
  vm.runInContext(part('function getSshFolderGroups()', 'function monSshFolderKey(')+
    part('async function savSshFolderQuick()', 'function msAuthUi(')+
    part('function rMonSidebarCats(', 'function rMonMchList('),ctx);
  return ctx;
}
test('quick folder add sends a single name and exposes empty group with add-host shortcut',async()=>{
  const c=setup();
  await Promise.all([c.savSshFolderQuick(),c.savSshFolderQuick()]);
  assert.deepEqual(JSON.parse(JSON.stringify(c.calls)),[['save_user_prefs','alice',{ssh_folder_add:'Prod'}]]);
  assert.equal(c.CFG.terminal.ssh_hosts[0].password,'private');
  assert.match(c.fields['mon-targets-cats'].innerHTML,/Prod[\s\S]*0 台[\s\S]*添加机器/);
  assert.equal(c.toasts[0][0],'ok');
  await c.savSshFolderQuick();
  assert.equal(c.calls.length,1);
});
test('failed write and account changes do not apply pending folders',async()=>{
  const c=setup();
  c.cdpApiCall=async()=>({ok:false,error:'offline'});
  await c.savSshFolderQuick();
  assert.equal(c.fields['msf-save'].disabled,false);
  assert.equal(c.fields['msf-name'].readOnly,false);
  assert.equal(c.sshFolderRows.length,0);
  c.cdpApiCall=async()=>{c.getActiveUserId=()=>'bob';return {ok:true,ssh_folders:['Prod']}};
  await c.savSshFolderQuick();
  assert.equal(c.CFG.terminal.ssh_folders,undefined);
});
