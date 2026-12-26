const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const html=require('node:fs').readFileSync('frontend/index.html','utf8');
const source=html.slice(html.indexOf('const nmAttempts='),html.indexOf('function nmFillInstSwitch('));

function fixture(){
  const direct={key:'h:direct',kind:'host'},machine={key:'m:ssh',kind:'machine',source:{direct:true}};
  const bastion={key:'m:mgr',kind:'machine',source:{}};
  const c=vm.createContext({
    monRtState:{nmTabId:direct.key},nodeBoardCatalog:()=>[direct,machine,bastion],
    opsConnectionSlot:key=>c.user+key,user:'admin',isMchDirect:m=>m.direct,
    getMchBastionSess:()=>c.session,sLeft:()=> '12m 30s',
    nmFillInstSwitch(){},monRtRenderInstList(){},monRtIsPage:()=>true,
    opsEnsureNode:async()=>{throw Error('unavailable')}
  });
  vm.runInContext(source,c);
  return {c,direct,machine,bastion};
}

test('node picker separates availability from manual connection failures',async()=>{
  const {c,direct,machine,bastion}=fixture();
  assert.equal(c.nmInstanceStatus(direct).label,'可连接');
  assert.equal(c.nmInstanceStatus(machine).tone,'ready');
  await c.nmConnectSelected();
  assert.equal(c.nmInstanceStatus(direct).tone,'err');
  assert.equal(c.nmInstanceStatus(machine).tone,'ready');
  c.user='other';
  assert.equal(c.nmInstanceStatus(direct).tone,'ready');
  c.user='admin';
  c.opsEnsureNode=async()=> 'ok';
  await c.nmConnectSelected();
  assert.equal(c.nmInstanceStatus(direct).tone,'ready');
  assert.equal(c.nmInstanceStatus(bastion).tone,'idle');
});

test('only a valid bastion session enables a connection and exposes remaining time',async()=>{
  const {c,bastion}=fixture();
  c.monRtState.nmTabId=bastion.key;
  let calls=0;
  c.opsEnsureNode=async()=>{calls++;throw Error('failed')};
  await c.nmConnectSelected();
  assert.equal(calls,0);
  c.session={id:'a'};
  assert.equal(c.nmInstanceStatus(bastion).left,'剩余 12m 30s');
  await c.nmConnectSelected();
  assert.equal(c.nmInstanceStatus(bastion).tone,'err');
  c.session={id:'b'};
  assert.equal(c.nmInstanceStatus(bastion).tone,'ready');
  c.session=null;
  assert.equal(c.nmInstanceStatus(bastion).tone,'idle');
  assert.equal(c.nmInstanceStatus(bastion).left,'');
});
