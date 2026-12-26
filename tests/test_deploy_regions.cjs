'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'index.html'), 'utf8');
function asyncDeclaration(name) {
  const start = html.indexOf(`async function ${name}(`);
  assert.ok(start >= 0, `${name} exists`);
  return html.slice(start, html.indexOf('\n}', start) + 2);
}

test('one-click deployment starts other regions while one is running and reports independent failures', async () => {
  let finishAP;
  const calls = [], notifications = [];
  const machines = [
    {id: 'AP:manager', region: 'AP', role: 'manager', deploy_role: 'manager'},
    {id: 'EU:manager', region: 'EU', role: 'manager', deploy_role: 'manager'},
  ];
  const ctx = {
    ocdState: {busy: false, regions: new Set(['AP', 'EU']), machines: new Set(machines.map(m => m.id))},
    document: {getElementById: () => ({checked: false})},
    ocdSelectedPkgs: () => [{path: 'pkg', service: 'svc', version: '1.0', name: 'svc.tar.gz'}],
    ocdSelectedMinioCode: () => 'storage', getAllMachines: () => machines,
    depRoleIsStandalone: () => false, depAssertBastionSessions: () => true,
    // Four unrelated tasks must not prevent either region from starting.
    ocdTaskFp: () => 'fp', ocdSameTaskRunning: () => false, depRunningCount: () => 4,
    depQueueSlotCount: () => 0, DEP_JOB_MAX: 4, uid: () => 'tester',
    ocdUpdRunBtn() {}, ocdOpenXferMo() {}, ocdXferLine() {}, ocdXferProgress() {}, ocdLog() {},
    ocdSaveMotherCfg: async () => {},
    ocdEnsureUploaded: async (progress, packages) => {packages[0].url = 'https://storage/pkg'; return {};},
    depCollectDeployOpts: () => ({confirm_swarm: true}),
    doDeploy: async (phase, services, role, opts) => {
      calls.push({phase, services: Array.from(services), opts});
      if (opts.region === 'AP') return new Promise(resolve => {finishAP = resolve;});
      return false;
    },
    ocdXferDone: (ok, message) => notifications.push({ok, message}),
    toast() {}, ocdSyncJobList() {}, console, setTimeout,
  };
  if(ctx.testBridge)ctx.window={...(ctx.window||{}),cdpBackend:ctx.testBridge.api};
  vm.createContext(ctx);
  vm.runInContext(asyncDeclaration('ocdRunAll'), ctx);
  const run = ctx.ocdRunAll();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls.map(c => c.opts.region).sort(), ['AP', 'EU']);
  assert.deepEqual(Array.from(calls.find(c => c.opts.region === 'AP').opts.machineIds), ['AP:manager']);
  assert.deepEqual(Array.from(calls.find(c => c.opts.region === 'EU').opts.machineIds), ['EU:manager']);
  assert.equal(calls[0].opts.pkgUrls.svc, 'https://storage/pkg');
  assert.equal(ctx.ocdState.busy, true);
  finishAP(true);
  await run;
  assert.equal(ctx.ocdState.busy, false);
  assert.equal(notifications[0].ok, false);
  assert.match(notifications[0].message, /部分完成 1\/2/);
});

test('direct transfers use a separate remote path for each deployment run', async () => {
  const paths = [];
  const ctx = {
    ocdSelectedPkgs: () => [{service: 'svc', name: 'pkg.tar.gz', path: 'pkg'}],
    ocdState: {machines: new Set(['AP:m'])},
    getAllMachines: () => [{id: 'AP:m', region: 'AP', role: 'm', deploy_role: 'manager'}],
    depSortMachines: items => items, depRoleIsStandalone: () => false,
    depBuildMachineSessions: () => ({}), depPkgName: () => 'pkg.tar.gz',
    HAS_HTTP_BRIDGE: true, ocdLog() {}, ocdXferLine() {},
    testBridge: {api: {ssh_put_file: async (region, role, local, remote) => {
      paths.push(remote); return {ok: true};
    }}},
  };
  if(ctx.testBridge)ctx.window={...(ctx.window||{}),cdpBackend:ctx.testBridge.api};
  vm.createContext(ctx);
  vm.runInContext(asyncDeclaration('ocdPushDirect'), ctx);
  const first = await ctx.ocdPushDirect('AP', {pkg: '/local/pkg'}, null, null, null, 'run1');
  const second = await ctx.ocdPushDirect('AP', {pkg: '/local/pkg'}, null, null, null, 'run2');
  assert.notEqual(first.svc, second.svc);
  assert.deepEqual(paths, ['/tmp/cdp_deploy/run1/pkg.tar.gz', '/tmp/cdp_deploy/run2/pkg.tar.gz']);
});

test('one-click MinIO uploads give each run a distinct object prefix', async () => {
  const prefixes = [];
  const ctx = {
    document: {getElementById: () => ({value: 'builder'})},
    ocdState: {packages: {}}, window: {}, HAS_HTTP_BRIDGE: true,
    getSshHostById: () => ({name: 'builder'}), ocdCurrentUserId: () => 'alice',
    getDeployPreset: () => ({path: '/releases/'}), ocdBucketFor: () => 'bucket',
    ocdLog() {}, ocdXferLine() {}, gProgShow() {}, ocdRecordUpload() {}, ocdRenderPkgs() {}, ocdRenderRgnCards() {},
    testBridge: {api: {
      ssh_fetch_file_direct: async () => ({ok: true, local_path: '/stage/pkg.tar.gz'}),
      minio_upload: async (code, entries, prefix) => {prefixes.push(prefix); return {ok: true, upload_id: 'u'};},
    }},
    waitUpload: async () => [{ok: true, file: 'pkg.tar.gz', url: 'https://storage/pkg'}],
  };
  if(ctx.testBridge)ctx.window={...(ctx.window||{}),cdpBackend:ctx.testBridge.api};
  vm.createContext(ctx);
  vm.runInContext(html.slice(html.indexOf('function ocdSourceHost('),html.indexOf('function ocdFillSrcHosts(')),ctx);
  vm.runInContext(asyncDeclaration('ocdEnsureUploaded'), ctx);
  const packages = () => [{service: 'svc', version: '1', name: 'pkg.tar.gz', path: '/remote/pkg.tar.gz'}];
  await ctx.ocdEnsureUploaded(null, packages(), 'store', 'run1');
  await ctx.ocdEnsureUploaded(null, packages(), 'store', 'run2');
  assert.deepEqual(prefixes, ['releases/cdp_deploy/run1', 'releases/cdp_deploy/run2']);
});

test('pending confirmations can switch regions without losing edits or the original deadline', () => {
  const opened = [];
  const deadline = Date.now() + 60000;
  const ctx = {
    _swarmCfm: {deployId: 'ap-id', confirmId: 'ap-confirm', deadline, timer: 0, closed: false,
      data: {region: 'AP'}, activeFile: 'stack.yml', files: [{name: 'stack.yml', content: 'old'}]},
    _swarmConfirmPending: [{deployId: 'eu-id', data: {region: 'EU', confirm_id: 'eu-confirm', deadline_ms: deadline}}],
    document: {getElementById: id => id === 'swarm-cfm-ta' ? {value: 'edited'} : {classList: {remove() {}}}},
    openSwarmConfirmModal: (id, data) => opened.push({id, data}), clearInterval,
  };
  if(ctx.testBridge)ctx.window={...(ctx.window||{}),cdpBackend:ctx.testBridge.api};
  vm.createContext(ctx);
  for (const fn of ['swarmCfmActive', 'swarmCfmSaveActive', 'swarmConfirmSwitch']) {
    const start = html.indexOf(`function ${fn}(`);
    assert.ok(start >= 0);
    const end = fn === 'swarmCfmActive' ? html.indexOf('\n', start) : html.indexOf('\n}', start) + 2;
    vm.runInContext(html.slice(start, end), ctx);
  }
  ctx.swarmConfirmSwitch(0);
  assert.equal(opened[0].id, 'eu-id');
  assert.equal(ctx._swarmConfirmPending[0].deployId, 'ap-id');
  assert.equal(ctx._swarmConfirmPending[0].data.files[0].content, 'edited');
  assert.equal(ctx._swarmConfirmPending[0].data.deadline_ms, deadline);
  assert.equal(ctx._swarmConfirmPending[0].data.confirm_id, 'ap-confirm');
});

test('one-click sources include region machines without a deploy role and preserve terminal entries',()=>{
  const sel={value:'',options:[]};
  const ctx={document:{getElementById:()=>sel},ocdCfg:()=>({}),escH:String,
    getAllMachines:()=>[{region:'CN',role:'build',name:'Builder',ip:'example',id:'CN:build'}],
    getSshFolderGroups:()=>[{label:'folder',items:[{h:{host:'terminal'},hid:'legacy'}]}],
    isMchDirect:()=>true,depBuildMachineSessions:()=>({}),getSshHostById:id=>id==='legacy'?{host:'terminal'}:null};
  vm.createContext(ctx);
  vm.runInContext(html.slice(html.indexOf('function ocdSourceHost('),html.indexOf('function ocdConfiguredMinios(')),ctx);
  ctx.ocdFillSrcHosts();
  assert.match(sel.innerHTML,/region:\/\/CN%3Abuild/);
  assert.match(sel.innerHTML,/legacy/);
  assert.equal(ctx.ocdSourceHost('region://CN%3Abuild').source.role,'build');
  assert.equal(ctx.ocdSourceHost('region://CN%3Ahidden'),null);
  assert.equal(ctx.ocdSourceHost('legacy').source,'legacy');
});
