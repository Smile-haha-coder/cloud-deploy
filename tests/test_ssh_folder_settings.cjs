'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync('frontend/index.html','utf8');
const body=source.slice(source.indexOf('function rSshFolderChips(){'),source.indexOf('function sshFolderOptions('));
function setup(admin=true){
  const host={innerHTML:''},input={value:''};
  const form={elements:{folder:{value:'',focus(){},select(){}}}};
  const c={sshFolderRows:['prod','test'],sshHostRows:[{folder:'prod'},{folder:'prod'},{folder:''}],
    isAdmin:()=>admin,canAct:()=>false,escH:s=>String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;'),
    document:{getElementById:id=>id==='ssh-fold-chips'?host:input},getActiveUserId:()=> 'alice',
    cfgMarkDirty(){c.dirty=true},rSshHostRows(){c.renders=(c.renders||0)+1;c.rSshFolderChips()},
    opsModal(){return {querySelector:()=>form}},closeMo(){c.closed=true},toast(){c.warning=true}};
  vm.createContext(c);vm.runInContext(body,c);
  return {c,host,input,form};
}
test('folder list shows counts and quick host actions with permission checks',()=>{
  const {c,host}=setup();c.rSshFolderChips();
  assert.match(host.innerHTML,/prod[\s\S]*?2 台主机/);
  assert.match(host.innerHTML,/cfgOpenSettingEditor\('ssh',-1/);
  assert.match(host.innerHTML,/未分组/);
  const restricted=setup(false);restricted.c.rSshFolderChips();
  assert.doesNotMatch(restricted.host.innerHTML,/onclick=/);
});
test('renaming and removing folders preserve hosts in the settings draft',()=>{
  const {c,form}=setup();
  c.renameSshFolderSetting(0);
  form.elements.folder.value='production';
  form.onsubmit({preventDefault(){}});
  assert.equal(c.sshFolderRows[0],'production');
  assert.equal(c.sshHostRows[0].folder,'production');
  assert.equal(c.dirty,true);
  c.rmSshFolder(0);
  assert.equal(c.sshHostRows.length,3);
  assert.equal(c.sshHostRows[0].folder,'');
});
test('folder creation rejects reserved and duplicate names without rerendering all hosts',()=>{
  const {c,input}=setup();
  input.value='prod';c.addSshFolder();assert.equal(c.warning,true);
  input.value='未分组';c.addSshFolder();assert.equal(c.sshFolderRows.length,2);
  input.value='new';c.addSshFolder();assert.equal(c.sshFolderRows[2],'new');
  assert.equal(c.renders,undefined);assert.equal(c.dirty,true);
});
