'use strict';

// DOM-free regressions; never load the real configuration or contact a backend.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'frontend', 'index.html'), 'utf8');

test('login lets the browser fill an existing username without replacing user input', async () => {
  const login={value:'Alice'}, password={value:''};
  const nodes={'auth-login':login,'auth-pwd':password,'auth-remember':{checked:true},
    'auth-gate':{classList:{contains:()=>true}}};
  let calls=0, finish;
  const context=vm.createContext({window:{isSecureContext:false},document:{getElementById:id=>nodes[id]},
    navigator:{credentials:{get:()=>{calls++;return new Promise(resolve=>{finish=resolve})}}},console});
  const start=source.indexOf('async function authFillBrowserCredential()');
  vm.runInContext(source.slice(start,source.indexOf('function setAuthErr(',start)),context);
  await context.authFillBrowserCredential();
  assert.equal(calls,0);
  context.window.isSecureContext=true;
  const matching=context.authFillBrowserCredential();
  finish({id:'alice',password:'fixture-pass'});
  await matching;
  assert.equal(login.value,'Alice');
  assert.equal(password.value,'fixture-pass');
  password.value='';
  const edited=context.authFillBrowserCredential();
  login.value='Bob';
  finish({id:'Alice',password:'fixture-pass'});
  await edited;
  assert.equal(password.value,'');
  assert.equal(login.value,'Bob');
  assert.match(source, /<form id="auth-form"[^>]*method="post"[^>]*autocomplete="on"/);
  assert.match(source, /name="password" type="password" autocomplete="current-password"/);
});

test('list refresh keeps the existing rows visible and joins concurrent refreshes', async () => {
  const element = {innerHTML:'',scrollTop:71,scrollLeft:10};
  const attributes = new Map();
  const button = {hidden:false,classList:{toggle(){}},setAttribute:(k,v)=>attributes.set(k,v),addEventListener(){}};
  const context={window:{},document:{addEventListener(){},getElementById:id=>id==='cdp-refresh'?button:null},
    clearTimeout,setTimeout};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root,'frontend','feedback.js'),'utf8'),context);
  const ui=context.window.CdpFeedback;
  ui.html(element,'old rows');
  let finish,calls=0;
  ui.register({users:()=>{calls++;return new Promise(resolve=>{finish=resolve})}});
  const initial=ui.enter('users');
  const manual=ui.refresh('manual');
  assert.equal(initial,manual);
  await Promise.resolve();
  assert.equal(calls,1);
  assert.equal(attributes.get('aria-busy'),'true');
  assert.equal(element.innerHTML,'old rows');
  finish();
  await initial;
  ui.html(element,'updated rows');
  assert.equal(element.scrollTop,71);
  assert.equal(attributes.get('aria-busy'),'false');
});

test('deployment refresh dispatches to the visible list and leaves edit forms alone', () => {
  const calls = [];
  let refresh;
  const context = {
    window: {CdpFeedback: {
      register(views) { refresh = views.deploy; },
      bindActions() {},
    }},
    depActiveView: 'list',
    loadDepHist: force => calls.push(['history', force]),
    rDepJobs: force => calls.push(['queue', force]),
  };
  vm.runInNewContext(fs.readFileSync(path.join(root, 'frontend', 'list_refresh.js'), 'utf8'), context);
  refresh();
  context.depActiveView = 'queue';
  refresh();
  for (const view of ['form', 'auto', 'rollback']) {
    context.depActiveView = view;
    refresh();
  }
  assert.deepEqual(calls, [['history', true], ['queue', true]]);
});

test('SSH view blocks manual refresh and prompts before browser navigation', async () => {
  const handlers = new Map(), unload = new Map(), alerts = [], loads = [];
  const button = {classList:{toggle(){}},setAttribute(){},addEventListener(name,callback){handlers.set('button:'+name,callback);}};
  const window = {addEventListener(name,callback){unload.set(name,callback);},removeEventListener(name){unload.delete(name);}};
  const context = {window, setTimeout, clearTimeout, document:{
    addEventListener(name,callback){handlers.set(name,callback);},
    getElementById:id=>id==='cdp-refresh'?button:null,
  },cdpAlert(message,options){alerts.push({message,options});return Promise.resolve();}};
  vm.runInNewContext(fs.readFileSync(path.join(root,'frontend','feedback.js'),'utf8'),context);
  const ui=window.CdpFeedback;
  ui.register({monitor:reason=>loads.push('monitor:'+reason),logs:reason=>loads.push('logs:'+reason)});
  await ui.enter('monitor');
  await handlers.get('button:click')();
  assert.equal(alerts.length,1);
  assert.match(alerts[0].options.title,/已阻止.*刷新/);
  assert.deepEqual(loads,['monitor:entry']);

  const key = (props = {}) => {
    const event = {key:'F5',preventDefault(){this.blocked=true;},stopImmediatePropagation(){},...props};
    handlers.get('keydown')(event);
    return !!event.blocked;
  };
  assert.equal(key(),true);
  assert.equal(key({key:'R',ctrlKey:true,shiftKey:true}),true);
  assert.equal(key({key:'r',ctrlKey:true,target:{closest:selector=>selector==='.xterm'}}),false);
  assert.equal(alerts.length,3);
  const beforeUnload = {preventDefault(){this.blocked=true;}};
  unload.get('beforeunload')(beforeUnload);
  assert.equal(beforeUnload.blocked,true);

  await ui.enter('logs');
  assert.equal(unload.has('beforeunload'),false);
  assert.equal(key(),false);
  await handlers.get('button:click')();
  assert.deepEqual(loads,['monitor:entry','logs:entry','logs:manual']);
  assert.equal(alerts.length,3);
});

function declared(name) {
  const start = source.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `${name} exists`);
  return source.slice(start, source.indexOf('\n}', start) + 2);
}
function asyncDeclared(name) {
  const start = source.indexOf(`async function ${name}(`);
  assert.ok(start >= 0, `${name} exists`);
  return source.slice(start, source.indexOf('\n}', start) + 2);
}
function normalizeContext(monitor) {
  const context = {
    CFG: {ops_monitor: monitor},
    opsmonNormNotify: value => value || {},
    opsmonNormWays: value => value.notify_ways || [],
    opsmonNormAuto: (value, defaults) => ({...defaults, ...value}),
    opsmonNormSslAlertRules: value => value.alert_rules || [],
    sslCertNormCfg: value => value || {},
    opsmonNewId: prefix => `${prefix}_fixture`,
    opsmonAlertLevel: value => value || 'normal',
    opsmonNormTemplateMap: value => value && typeof value === 'object' ? value : {},
    opsmonCanonicalNodeTemplate: (_rule, _channel, templateId) => templateId || '',
  };
  vm.createContext(context);
  vm.runInContext(declared('monitorAlertNormTemplates'), context);
  vm.runInContext(declared('monitorAlertNormGroups'), context);
  vm.runInContext(declared('ensureOpsMonitorCfg'), context);
  return context;
}

test('web login hydrates the authenticated user before session validation', async () => {
  let hydrated = false;
  const context = {
    CFG: {users: []},
    DEF_CFG: {users: [], global: {}},
    cdpApiCall: async (method, userId) => {
      assert.equal(method, 'get_config');
      assert.equal(userId, 'smile-oci');
      return {users: [{id: 'smile-oci', login: 'smile', role_id: 'admin'}], global: {}};
    },
    migrateUploadCfg() {},
    rememberPersonalConfig() {},
    markCfgHydrated(value) { hydrated = value; },
  };
  vm.createContext(context);
  vm.runInContext(asyncDeclared('hydrateAuthenticatedWebUser'), context);
  await context.hydrateAuthenticatedWebUser({id: 'smile-oci'});
  assert.equal(context.CFG.users[0].id, 'smile-oci');
  assert.equal(hydrated, true);
});

test('web login does not accept config that omits the authenticated user', async () => {
  const context = {
    CFG: {users: []},
    DEF_CFG: {users: [], global: {}},
    cdpApiCall: async () => ({users: [{id: 'someone-else'}]}),
    migrateUploadCfg() {},
    markCfgHydrated() {},
  };
  vm.createContext(context);
  vm.runInContext(asyncDeclared('hydrateAuthenticatedWebUser'), context);
  await assert.rejects(context.hydrateAuthenticatedWebUser({id: 'smile-oci'}), /未找到当前用户/);
});

test('login submits natively so the browser can detect a successful password login', () => {
  const start = source.indexOf('<form id="auth-form"');
  const markup = source.slice(start, source.indexOf('</form>', start));
  assert.match(markup, /<form\b[^>]*method="post"[^>]*action="\/login"/);
  assert.doesNotMatch(markup, /onsubmit=/);
  assert.match(markup, /name="username" autocomplete="username"/);
  assert.match(markup, /name="password" type="password" autocomplete="current-password"/);
  assert.match(markup, /type="submit"/);
});

test('standalone SSH prompts only for a missing credential or a failed saved connection', async () => {
  const target={kind:'host',hostId:'server',label:'fixture'};
  const calls=[];
  let stored={user:'alice',password:'saved',auth_mode:'password'};
  const prompt={user:'alice',password:'corrected',auth_mode:'password',save:true};
  let waits=0;
  const context={CFG:{},_monAuthLastError:'',getActiveUserId:()=> 'alice',
    opsWait:(label,run)=>{waits++;return run()},
    getSshHostById:()=>stored,normalizeMchAuthMode:value=>value,
    monPickPwd:(...values)=>values.find(value=>typeof value==='string'&&value.trim())||'',
    monPromptAuth:async()=>{calls.push('prompt');return prompt},
    monPersistAuth:async()=>calls.push('save')};
  vm.createContext(context);
  for(const name of ['monDirectAuthFields','monResolveDirectAuth'])vm.runInContext(declared(name),context);
  vm.runInContext(asyncDeclared('monConnectWithDirectAuth'),context);
  const connect=async auth=>{calls.push(auth.password);return {ok:true}};
  await context.monConnectWithDirectAuth(target,connect);
  assert.deepEqual(calls.splice(0),['saved']);
  for(const missing of ['user','password']){
    const previous=stored;
    stored={...stored,[missing]:''};
    await context.monConnectWithDirectAuth(target,connect);
    assert.deepEqual(calls.splice(0),['prompt','corrected','save']);
    stored=previous;
  }
  await context.monConnectWithDirectAuth(target,async auth=>{
    calls.push(auth.password);
    return {ok:auth.password==='corrected',error:'denied'};
  });
  assert.deepEqual(calls,['saved','prompt','corrected','save']);
  assert.equal(waits,0);
  await context.monConnectWithDirectAuth(target,connect,true);
  assert.equal(waits,0);
});

test('Web transport shares identical in-flight submissions and leaves terminal input intact', async () => {
  const sent=[];
  const replies=[];
  const transport=fs.readFileSync(path.join(root,'frontend','transport.js'),'utf8');
  const context={window:{},location:{origin:'http://fixture.invalid'},
    document:{documentElement:{classList:{add(){}}}},setTimeout(){},structuredClone,
    fetch:async (url,options)=>{
      if(url.endsWith('/api/auth/session'))return {status:401};
      sent.push(JSON.parse(options.body));
      return new Promise(resolve=>replies.push(()=>resolve({ok:true,status:200,
        text:async()=>JSON.stringify({ok:true,result:{ok:true}})})));
    }};
  vm.createContext(context);
  vm.runInContext(transport,context);
  const api=context.window.cdpBackend;
  const requests=[api.deploy('A'),api.deploy('A'),api.deploy('B'),api.ssh_send('terminal','x'),api.ssh_send('terminal','x')];
  assert.deepEqual(sent.map(row=>row.method),['deploy','deploy','ssh_send','ssh_send']);
  replies.forEach(reply=>reply());
  await Promise.all(requests);
  const later=api.deploy('A');
  assert.equal(sent.length,5);
  replies.at(-1)();
  await later;
});

test('navigation fallback selects the first explicitly allowed page when dashboard is denied',()=>{
  const pages=new Set(['dashboard','bastion','deploy']);
  const context={NAV_FALLBACK_ORDER:['dashboard','bastion','deploy'],document:{getElementById:id=>pages.has(id.replace('page-',''))?{}:null},
    canAccess:id=>id==='bastion'||id==='deploy',isAdmin:()=>false};
  vm.createContext(context);vm.runInContext(declared('firstAccessiblePage'),context);
  assert.equal(context.firstAccessiblePage(),'bastion');
});

test('explicit user resource scope filters machines by region before legacy visibility',()=>{
  const user={id:'alice',resource_scope:{enabled:true,regions:{AP:{all:false,machines:['manager']}}}};
  const context={CFG:{regions:{AP:{},EU:{}}},getActiveUserId:()=> 'alice',getActiveUser:()=>user,isAdmin:()=>false,
    normalizeRgnVisibility:value=>value||'inherit',normalizeMchVisibility:value=>value||'private',
    mchAclIdList:value=>Array.isArray(value)?value:[]};
  vm.createContext(context);vm.runInContext(declared('canSeeMachine'),context);
  assert.equal(context.canSeeMachine({role:'manager',region:'AP',visibility:'public'},'AP'),true);
  assert.equal(context.canSeeMachine({role:'worker',region:'AP',visibility:'public'},'AP'),false);
  assert.equal(context.canSeeMachine({role:'manager',region:'EU',visibility:'public'},'EU'),false);
});

test('configuration categories follow assigned feature menus and keep global settings admin-only',()=>{
  const context={CFG_TAB_FEATURES:{regions:['bastion','deploy'],deploy:['deploy'],ulcfg:['upload'],terminal:['bastion'],global:['config'],theme:[]},
    isLoggedIn:()=>true,isAdmin:()=>false,canAccess:id=>id==='config'||id==='bastion'};
  vm.createContext(context);vm.runInContext(declared('canAccessCfgTab'),context);
  assert.equal(context.canAccessCfgTab('regions'),true);
  assert.equal(context.canAccessCfgTab('terminal'),true);
  assert.equal(context.canAccessCfgTab('deploy'),false);
  assert.equal(context.canAccessCfgTab('ulcfg'),false);
  assert.equal(context.canAccessCfgTab('global'),false);
  assert.equal(context.canAccessCfgTab('theme'),true);
});

test('opening an already-open modal does not reparent it or replay its open state',()=>{
  const classes=new Set(),style={};let parent=null,appendCount=0,addCount=0;
  const modal={style,classList:{contains:value=>classes.has(value),add:value=>{addCount++;classes.add(value)}},get parentElement(){return parent}};
  const context={document:{getElementById:()=>modal,body:{appendChild:node=>{appendCount++;parent=context.document.body}},querySelectorAll:()=>classes.has('open')?[modal]:[]},
    getComputedStyle:node=>({zIndex:node.style.zIndex||'1000'})};
  vm.createContext(context);vm.runInContext(declared('openMo'),context);
  context.openMo('fixture');context.openMo('fixture');
  assert.equal(appendCount,1);assert.equal(addCount,1);assert.equal(modal.style.zIndex,'1001');
});

test('menu actions preserve full CRUD for old roles and honor explicit action limits',()=>{
  const context={ROLE_ACTIONS:[{id:'read'},{id:'create'},{id:'update'},{id:'delete'}],
    roleEffectivePermSet:role=>new Set(role.perms.includes('*')?['deploy']:role.perms),
    roleDirectPermSet:role=>new Set(role.perms)};
  vm.createContext(context);vm.runInContext(declared('roleActionsForMenu')+'\n'+declared('roleMenuActionIds'),context);
  assert.deepEqual(Array.from(context.roleMenuActionIds({perms:['deploy']},'deploy')),['read','create','update','delete']);
  assert.deepEqual(Array.from(context.roleMenuActionIds({perms:['deploy'],actions:{deploy:['create']}},'deploy')),['read','create']);
  assert.deepEqual(Array.from(context.roleMenuActionIds({perms:['bastion']},'deploy')),[]);
});

test('CRUD button inference does not mistake history navigation for creating',()=>{
  const context={ROLE_ACTIONS:[{id:'read'},{id:'create'},{id:'update'},{id:'delete'}]};
  vm.createContext(context);vm.runInContext(declared('aclControlAction'),context);
  const button=text=>({textContent:text,title:'',dataset:{},getAttribute:()=>null});
  assert.equal(context.aclControlAction(button('申请记录')),'');
  assert.equal(context.aclControlAction(button('+ 申请机器')),'create');
  assert.equal(context.aclControlAction(button('删除记录')),'delete');
});

test('refresh keeps the application shell hidden until authorization has hydrated',()=>{
  assert.match(source,/<html lang="zh-CN" class="app-booting">/);
  assert.match(source,/html\.app-booting body>\.sidebar,html\.app-booting body>\.main/);
  assert.match(source,/if\(!requireLoginOrGate\(\)\)\{[\s\S]*?classList\.remove\('app-booting'\)/);
});

test('an early Web bridge waits for workspace scripts and starts only once after DOM readiness',()=>{
  const marker=source.indexOf('// Web 应用初始化');
  const start=source.indexOf('(function(){',marker),end=source.indexOf('</script>',start);
  assert.ok(marker>=0&&start>marker&&end>start);
  const winEvents=new Map(),domEvents=new Map(),timers=[];
  let dependenciesReady=false,starts=0;
  const bridge={api:{}};
  const context={
    window:{__CDP_WEB_MODE__:true,cdpBackend:bridge.api,addEventListener:(name,callback)=>winEvents.set(name,callback)},
    document:{readyState:'loading',addEventListener:(name,callback)=>domEvents.set(name,callback)},
    cdpBackend:bridge.api,HAS_WEB_API:false,HAS_HTTP_BRIDGE:false,console,
    setTimeout:callback=>timers.push(callback),
    initApp(){assert.equal(dependenciesReady,true);starts++;},
  };
  vm.createContext(context);vm.runInContext(source.slice(start,end),context);
  winEvents.get('cdp-web-ready')();
  assert.equal(starts,0);
  dependenciesReady=true;context.document.readyState='interactive';
  domEvents.get('DOMContentLoaded')();
  assert.equal(starts,1);assert.equal(timers.length,0);
  winEvents.get('cdp-web-ready')();
  assert.equal(starts,1);
});

test('web dialogs avoid entrance flicker and expensive blurred backdrops',()=>{
  const transport=fs.readFileSync(path.join(root,'frontend','transport.js'),'utf8');
  const css=fs.readFileSync(path.join(root,'frontend', 'ops_ui.css'),'utf8');
  assert.match(transport,/document\.documentElement\.classList\.add\('cdp-web-mode'\)/);
  assert.match(css,/html\.cdp-web-mode \.mo \.md,[\s\S]*?animation:none!important;\s*transition:none!important;/);
  assert.match(css,/html\.cdp-web-mode \.mo,[\s\S]*?backdrop-filter:none!important;\s*-webkit-backdrop-filter:none!important;/);
});

test('common upload presets default an omitted bucket to test while locked deploy storage remains required',()=>{
  const CFG={upload:{minio_configs:{},presets:[]},regions:{}};
  const uploadPresetRows=[
    {id:'deploy-default',minio_code:'',bucket:'deploy',path:'/deploy/packages',remark:'部署目录',locked:true},
    {id:'common',minio_code:'',bucket:'',path:'/common',remark:'常用目录',locked:false},
  ];
  const context={CFG,uploadPresetRows,ulcfgMinioRows:[],ensureUploadCfg(){},ensureDefaultUploadPresets(){},
    uid:()=> 'fixture',hasMinioConfigured:()=>false,
    document:{querySelector:()=>null,getElementById:id=>id==='ulcfg-minio-default'?{value:''}:id==='ulcfg-dl-dir'?{value:''}:null}};
  vm.createContext(context);vm.runInContext(declared('collectUploadCfg'),context);
  assert.equal(context.collectUploadCfg().ok,true);assert.equal(CFG.upload.presets[1].bucket,'test');
});

test('balance results survive repeated form normalization and a save round trip', () => {
  const balance = {ok: true, availableBalance: 12840.5, checkedAt: '2026-11-09 19:00:00'};
  const context = normalizeContext({oracle_balance: {
    enabled: true, last_result: balance, last_run: '2026-11-09 19:00:00',
    history: [{at: '2026-11-09 19:00:00', ok: true}],
    auto: {enabled: true, interval_min: 60},
  }});
  for (let i = 0; i < 4; i++) context.ensureOpsMonitorCfg();
  const saved = JSON.parse(JSON.stringify(context.CFG.ops_monitor));
  assert.deepEqual(saved.oracle_balance.last_result, balance);
  assert.equal(saved.oracle_balance.last_run, '2026-11-09 19:00:00');
  assert.equal(saved.oracle_balance.history.length, 1);
  assert.equal(saved.oracle_balance.auto.enabled, true);
});

test('SSL runtime fields and domain results survive rendering normalization', () => {
  const domain = {id: 'domain-1', host: 'example.invalid', ok: true, days_left: 86};
  const context = normalizeContext({ssl: {
    last_run: '2026-11-09 19:00:00', last_result: {ok: true}, domains: [domain],
  }});
  context.ensureOpsMonitorCfg();
  context.ensureOpsMonitorCfg();
  assert.equal(context.CFG.ops_monitor.ssl.last_run, '2026-11-09 19:00:00');
  assert.equal(context.CFG.ops_monitor.ssl.last_result.ok, true);
  assert.equal(context.CFG.ops_monitor.ssl.domains[0], domain);
  assert.equal(domain.days_left, 86);
});

test('legacy MinIO area config migrates into independent shared storage entries', () => {
  const context = {
    CFG: {
      regions: {
        AP: {name: '亚太', minio: {endpoint: 'https://ap.storage.invalid', bucket: 'release'}},
        EU: {minio: {endpoint: 'https://eu.storage.invalid', access_key: 'eu-ak'}},
      },
      upload: {
        regions: {AP: {secret_key: 'ap-sk'}},
        presets: [
          {id: 'deploy-default', region: 'AP', bucket: 'release', path: '/deploy'},
          {id: 'eu-path', region: 'EU', bucket: 'eu-files', path: '/shared'},
        ],
      },
    },
    ensureDefaultUploadPresets() {},
    ensureDeployPipelineCfg() {},
  };
  vm.createContext(context);
  for (const name of ['ensureUploadCfg', 'migrateUploadCfg', 'getUploadMinio', 'getDefaultMinioCode', 'getDefaultUploadMinio', 'getMoNavCodes']) {
    vm.runInContext(declared(name), context);
  }
  context.migrateUploadCfg();
  assert.deepEqual(JSON.parse(JSON.stringify(context.CFG.upload.minio_configs)), {
    AP: {endpoint: 'https://ap.storage.invalid', bucket: 'release', name: 'MinIO AP', secret_key: 'ap-sk'},
    EU: {endpoint: 'https://eu.storage.invalid', access_key: 'eu-ak', name: 'MinIO EU'},
  });
  assert.equal(context.CFG.upload.default_minio_code, 'AP');
  assert.equal(context.CFG.regions.AP.minio, undefined);
  assert.equal(context.CFG.upload.regions, undefined);
  assert.equal(context.CFG.upload.presets[0].minio_code, '');
  assert.equal(context.CFG.upload.presets[0].region, undefined);
  assert.equal(context.CFG.upload.presets[1].minio_code, 'EU');
  assert.deepEqual(Array.from(context.getMoNavCodes()), ['AP', 'EU']);
  assert.equal(context.getDefaultUploadMinio().endpoint, 'https://ap.storage.invalid');
  assert.equal(context.getUploadMinio('EU').endpoint, 'https://eu.storage.invalid');
});

test('uploads to the same shared MinIO object are reused across area targets', () => {
  const context = {getDefaultMinioCode: () => 'shared-prod'};
  vm.createContext(context);
  vm.runInContext(declared('ulSharedUploadKey'), context);
  const task = {fileId: 'file-1', minio_code: 'shared-prod', ep: 'https://store.invalid', bucket: 'release', path: '/deploy/', fileName: 'app.tgz'};
  const ap = {...task, region: 'AP'};
  const eu = {...task, region: 'EU'};
  assert.equal(context.ulSharedUploadKey(ap), context.ulSharedUploadKey(eu));
  assert.notEqual(context.ulSharedUploadKey(ap), context.ulSharedUploadKey({...eu, bucket: 'archive'}));
});

test('monitor alerts normalize groups, mixed event rules and independent channel templates', () => {
  const context = normalizeContext({
    notify: {accounts: [
      {id: 'mail-1', type: 'email', name: 'Ops mail', enabled: true},
      {id: 'ding-1', type: 'dingtalk', name: 'Ops ding', enabled: true},
    ]},
    node_alerts: {
      auto: {enabled: true, interval_min: 1},
      groups: [{id: 'g1', name: '分组 1', machine_ids: ['m1', 'm2', 'm1']}],
      channel_templates: {email: {account_id: 'mail-1', title_tpl: '邮件 {{name}}'}},
      rules: [
        {id: 'cpu', name: 'CPU', type: 'resource', group_id: 'g1', metric: 'cpu', aggregate: 'all', threshold: 70, duration_sec: 180, channels: ['dingtalk']},
        {id: 'docker', name: 'Docker', type: 'docker_service', service_name: 'cloud-app', duration_sec: 300, channels: ['email']},
        {id: 'swarm', name: 'Swarm', type: 'swarm_restart', service_name: 'qc_cloud-app', exclude_version_change: true, channels: ['dingtalk']},
      ],
    },
  });
  const cfg = context.ensureOpsMonitorCfg().node_alerts;
  assert.deepEqual(Array.from(cfg.groups[0].machine_ids), ['m1', 'm2']);
  assert.deepEqual(Array.from(cfg.rules.map(rule => rule.type)), ['resource', 'docker_service', 'swarm_restart']);
  assert.equal(cfg.rules[0].aggregate, 'all');
  assert.equal(cfg.rules[0].duration_sec, 180);
  assert.equal(cfg.rules[1].service_name, 'cloud-app');
  assert.equal(cfg.channel_templates.email.account_id, 'mail-1');
  assert.equal(cfg.channel_templates.dingtalk.account_id, 'ding-1');
  assert.match(cfg.channel_templates.http.body_tpl, /\"event\"/);
});

test('monitor alerts own all rule configuration outside the node dashboard', () => {
  const dashboard = source.slice(source.indexOf('id="page-nodeboard"'), source.indexOf('id="page-monitoralerts"'));
  const alertPage = source.slice(source.indexOf('id="page-monitoralerts"'), source.indexOf('id="page-nodemon"'));
  assert.doesNotMatch(dashboard, /nodeBoardAlertOpen|nb-alert-strip/);
  assert.match(alertPage, /规则与分组/);
  const notify = source.slice(source.indexOf('id="page-notify"'), source.indexOf('<!-- ====== USERS'));
  assert.match(notify, /通知模板/);
  assert.match(alertPage, /告警记录/);
  assert.match(alertPage, /Docker 服务离线/);
  assert.match(alertPage, /Swarm 异常重启/);
  const opsCss = fs.readFileSync(path.join(root, 'frontend', 'ops_ui.css'), 'utf8');
  assert.match(opsCss, /#page-monitoralerts \{[^}]*overflow:hidden/);
  assert.match(opsCss, /\.ma-rule-list \{[^}]*overflow:auto/);
  assert.match(opsCss, /\.ma-template-grid \{[^}]*overflow:auto/);
  assert.match(opsCss, /\.ma-history-list \{[^}]*overflow:auto/);
  const opsScript = fs.readFileSync(path.join(root, 'frontend', 'ops_ui.js'), 'utf8');
  assert.doesNotMatch(opsScript, /nodeBoardAlert(?:Open|Render|RuleOpen|RuleSave|RuleDelete|Save)/);
});

test('monitor alerts are reachable from every operations navigation surface', () => {
  const workspace = fs.readFileSync(path.join(root, 'frontend', 'workspace_ui.js'), 'utf8');
  assert.match(source, /data-nav="monitoralerts"[^>]*onclick="workspaceGo\('monitoralerts'\)"/);
  assert.match(source, /\{id:'monitoralerts',ic:'bell',label:'监控告警'\}/);
  assert.match(workspace, /operations:\{label:'监控与运维',pages:\['nodeboard','monitoralerts','nodemon'/);
  assert.match(workspace, /monitoralerts:\{icon:'bell',title:'监控告警'/);
});

test('notification settings expose three tabs and table-based account and template views', () => {
  const pane = source.slice(source.indexOf('id="page-notify"'), source.indexOf('<!-- ====== USERS'));
  assert.deepEqual([...pane.matchAll(/data-notify-view="([^"]+)"/g)].map(match=>match[1]),['accounts','templates','logs']);
  assert.doesNotMatch(pane, /opsmon-notify-summary|通知总控/);
  assert.match(pane, /<tbody id="opsmon-acc-list"/);
  assert.match(pane, /<tbody id="opsmon-template-list"/);
  assert.match(pane, /id="notify-panel-logs"[^>]+hidden/);
  assert.match(source, /function opsmonRenderTemplateManager\(\)/);
  const css = fs.readFileSync(path.join(root, 'frontend', 'ops_ui.css'), 'utf8');
  assert.match(css, /#page-notify #opsmon-pane-notify>\.card\[hidden\]/);
  assert.match(css, /\.notify-table-scroll[^}]*overflow:auto/);
});

test('DingTalk accounts support every custom robot message family and preserve card settings', () => {
  const context={opsmonNewId:()=> 'acc_fixture'};vm.createContext(context);
  for(const name of ['opsmonDingMsgType','opsmonDingMsgTypeLabel','opsmonNormDingRows','opsmonDingRowsText','opsmonDingExamplePayload','opsmonDingDocsSpec','opsmonNormAcc'])vm.runInContext(declared(name),context);
  for(const type of ['text','link','markdown','actionCard','feedCard']){
    const account=context.opsmonNormAcc({type:'dingtalk',ding_msg_type:type},0);
    assert.equal(account.ding_msg_type,type);
    assert.equal(context.opsmonDingExamplePayload(type).msgtype,type);
    assert.equal(context.opsmonDingDocsSpec(type).type,type);
  }
  const action=context.opsmonNormAcc({type:'dingtalk',ding_msg_type:'actionCard',ding_message_url:'https://ops.example/alert',ding_btn_orientation:'1',ding_action_buttons:'查看节点|https://ops.example/nodes\n任务队列|https://ops.example/jobs'},0);
  assert.equal(action.ding_action_buttons.length,2);assert.equal(action.ding_btn_orientation,'1');
  const feed=context.opsmonNormAcc({type:'dingtalk',ding_msg_type:'feedCard',ding_feed_links:[{title:'看板',messageURL:'https://ops.example',picURL:'https://ops.example/p.png'}]},0);
  assert.deepEqual(JSON.parse(JSON.stringify(feed.ding_feed_links)),[{title:'看板',url:'https://ops.example',pic_url:'https://ops.example/p.png'}]);
  for(const value of ['text','link','markdown','actionCard','feedCard'])assert.match(source,new RegExp(`<option value="${value}"`));
  assert.match(source,/id="opsmon-template-ding-msg-type"/);assert.match(source,/id="opsmon-acc-ding-action-buttons"/);assert.match(source,/id="opsmon-acc-ding-feed-links"/);
  assert.match(source,/FeedCard 附加卡片/);assert.match(source,/!row\.pic_url/);
});

test('DingTalk integration has an in-app calling guide with examples and parameter details', () => {
  assert.match(source,/钉钉通知 · 接入说明与调用文档/);
  assert.match(source,/id="ding-doc-start"/);
  assert.match(source,/id="ding-doc-fields"/);
  assert.match(source,/id="ding-doc-types"/);
  assert.match(source,/id="ding-doc-call"/);
  assert.match(source,/id="ding-doc-errors"/);
  assert.match(source,/function opsmonCopyDingExample\(value\)/);
  assert.match(source,/自定义机器人接入 ↗/);
  assert.match(source,/timestamp \+ "\\\\n" \+ secret/);
  const css=fs.readFileSync(path.join(root,'frontend', 'ops_ui.css'),'utf8');
  assert.match(css,/#mo-opsmon-ding-docs \.ops-dialog[^}]*height:min\(860px,94vh\)/);
  assert.match(css,/\.opsmon-ding-doc-main[^}]*overflow:auto/);
});

test('scheduler and certificate logs use movable record windows with dock controls', () => {
  const scheduler = source.slice(source.indexOf('id="page-scheduler"'), source.indexOf('<!-- ====== UPLOAD'));
  assert.match(scheduler, /id="scheduler-history-dock"/);
  assert.doesNotMatch(scheduler, /card ws-history/);
  assert.match(source, /id="mo-scheduler-history"/);
  assert.match(source, /id="mo-sslcert-log"/);
  assert.match(source, /workspaceDockRecordWindow\('mo-scheduler-history'\)/);
  assert.match(source, /workspaceDockRecordWindow\('mo-sslcert-log'\)/);
  const workspace = fs.readFileSync(path.join(root, 'frontend', 'workspace_ui.js'), 'utf8');
  assert.match(workspace, /function workspaceOpenSchedulerHistory\(\)/);
  assert.match(workspace, /function workspaceOpenRecordWindow\(id,opener,onDock\)/);
  const css = fs.readFileSync(path.join(root, 'frontend', 'workspace_layout.css'), 'utf8');
  assert.match(css, /#page-scheduler #scheduler-tasks\.ws-scheduler-board[^}]*overflow:auto/);
  assert.match(css, /grid-auto-rows:minmax\(220px,max-content\)/);
  assert.match(css, /\.ws-record-window\.is-maximized[^}]*inset:8px/);
});

test('settings tabs keep the visible panel and accessible selection in sync', () => {
  const tabs = ['regions', 'theme'].map(key => ({
    dataset: {cfgTab: key}, attrs: {}, active: key === 'regions',
    setAttribute(key, value) { this.attrs[key] = value; },
    classList: {toggle() {}},
  }));
  const panels = Object.fromEntries(['regions', 'theme'].map(key => {
    const panel = {active: key === 'regions'};
    panel.classList = {remove() {panel.active = false;}, add() {panel.active = true;}};
    return [`tc-${key}`, panel];
  }));
  const context = {canAccessCfgTab:()=>true,applyCfgTabPermissions:()=>{},_cfgAutoSaveTimer:0,document: {
    getElementById: id => panels[id],
    querySelectorAll: selector => selector.includes('.tab') ? tabs : Object.values(panels),
  }};
  vm.createContext(context);
  vm.runInContext(declared('cfgTab'), context);
  context.cfgTab('theme');
  assert.equal(tabs[1].attrs['aria-selected'], 'true');
  assert.equal(tabs[0].attrs['aria-selected'], 'false');
  assert.equal(panels['tc-theme'].active, true);
  assert.equal(panels['tc-regions'].active, false);
  context.cfgTab('unknown');
  assert.equal(tabs[0].attrs['aria-selected'], 'true');
  assert.equal(panels['tc-regions'].active, true);
});

test('full-screen navigation forwards its target without referencing another scope', () => {
  const visits = [];
  let renders = 0;
  const context = {nav: page => visits.push(page), appFsDockOpen: true,
    appFsRenderDockItems: () => {renders++;}};
  vm.createContext(context);
  vm.runInContext(declared('appFsNav'), context);
  context.appFsNav('xfer');
  assert.deepEqual(visits, ['xfer']);
  assert.equal(renders, 1);
});

test('all inline application scripts and the presentation bundle parse', () => {
  let count = 0;
  for (const match of source.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
    if (/\bsrc\s*=/.test(match[1])) continue;
    new vm.Script(match[2], {filename: `index-inline-${++count}.js`});
  }
  assert.ok(count > 0);
  for (const file of ['workspace_ui.js', 'workspace_layout.js']) {
    new vm.Script(fs.readFileSync(path.join(root, 'frontend', file), 'utf8'), {filename: file});
  }
});

test('milestones scroll within the fixed page and render latest plus current regional versions', () => {
  const milestoneCss = source.slice(source.indexOf('/* ── Release milestones'), source.indexOf('</style>', source.indexOf('/* ── Release milestones')));
  assert.match(milestoneCss, /\.ms-page\{[^}]*height:100%[^}]*min-height:0[^}]*overflow:hidden/);
  assert.match(milestoneCss, /\.ms-list\{[^}]*flex:1[^}]*min-height:0[^}]*overflow-y:auto/);
  const milestoneStart = source.indexOf('function msRender(){', source.indexOf('const milestoneState='));
  const renderer = source.slice(milestoneStart, source.indexOf('\n}', milestoneStart) + 2);
  assert.match(renderer, /\.slice\(0,1\)/);
  assert.match(source, /所有大区通用/);
  assert.match(source, /最新发布/);
});

function themeRuntime() {
  const start = source.indexOf('const THEME_FONTS=');
  const end = source.indexOf('function loginFirstPaint()', start);
  assert.ok(start >= 0 && end > start, 'theme runtime exists');
  const values = new Map();
  const context = {
    document: {
      documentElement: {style: {setProperty(name, value) { values.set(name, value); }}, dataset: {}},
      getElementById: () => null,
    },
    console,
  };
  vm.createContext(context);
  vm.runInContext(source.slice(start, end) + '\n;globalThis.__THEMES=THEMES;globalThis.__THEME_FONTS=THEME_FONTS;', context);
  context.__values = values;
  return context;
}
function contrastRatio(a, b) {
  const luminance = hex => {
    const rgb = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map(value => value <= .03928 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
    return .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
  };
  const [x, y] = [luminance(a), luminance(b)];
  return (Math.max(x, y) + .05) / (Math.min(x, y) + .05);
}
test('application themes are a focused high-contrast preset system with complete typography colors', () => {
  const context = themeRuntime();
  const classic = Object.entries(context.__THEMES).filter(([,theme]) => !theme.series);
  assert.deepEqual(classic.map(([key]) => key), ['cloud', 'aqua', 'ivory', 'arctic', 'jade', 'amber', 'obsidian', 'navy', 'pine', 'graphite', 'royal', 'cobalt']);
  assert.equal(classic.filter(([,theme]) => theme.mode === 'light').length, 6);
  assert.equal(classic.filter(([,theme]) => theme.mode === 'dark').length, 6);
  const required = ['--bg0', '--bg1', '--bg2', '--bg3', '--bd', '--bd2', '--t1', '--t2', '--t3', '--acc', '--acc-h', '--ok', '--warn', '--err', '--pur', '--cyan'];
  for (const [key, theme] of Object.entries(context.__THEMES)) {
    assert.equal(theme.font, 'clarity', `${key} has an explicit UI font`);
    for (const variable of required) assert.match(theme.vars[variable] || '', /^#[0-9A-F]{6}$/i, `${key} ${variable}`);
    assert.ok(contrastRatio(theme.vars['--t1'], theme.vars['--bg1']) >= 7, `${key} primary text is crisp`);
    assert.ok(contrastRatio(theme.vars['--t2'], theme.vars['--bg1']) >= 4.5, `${key} secondary text is readable`);
    assert.ok(contrastRatio(theme.vars['--t3'], theme.vars['--bg1']) >= 4.5, `${key} helper text stays readable`);
    for (const variable of ['--acc', '--ok', '--warn', '--err', '--cyan']) {
      assert.ok(contrastRatio(theme.vars[variable], theme.vars['--bg1']) >= 4.5, `${key} ${variable} operation color stays readable`);
    }
  }
  assert.match(context.__THEME_FONTS.clarity.stack, /Microsoft YaHei UI/);
  assert.match(context.__THEME_FONTS.system.stack, /system-ui/);
  assert.match(source, /<option value="system">跟随系统/);
});
test('retired artwork presets map to the matching light or dark workspace', () => {
  const context=themeRuntime();
  for(const id of ['cyber-neon','pixel-arcade'])assert.equal(context.resolveThemePreset(id),'obsidian');
  for(const id of ['macaron','rainbow-prism','cartoon-pop','ink-wash','sakura'])assert.equal(context.resolveThemePreset(id),'cloud');
  assert.doesNotMatch(source,/风格主题|data-theme-art/);
});
test('switching themes and resetting colors preserve the selected UI font', () => {
  const context = themeRuntime();
  const font = {value: 'system'}, previewName = {textContent: ''}, saved = new Map();
  context.CFG = {theme: {preset: 'cloud', font: 'clarity'}};
  context.getActiveUserId = () => 'alice';
  context.localStorage = {setItem: (key,value) => saved.set(key,value), getItem: key => saved.get(key)};
  context.document.querySelectorAll = () => [];
  context.document.getElementById = id => ({'theme-font':font,'theme-active-name':previewName})[id]||null;
  const start = source.indexOf('function rTheme()');
  const end = source.indexOf('// ================================================================', start);
  assert.ok(start >= 0 && end > start);
  vm.runInContext(source.slice(start,end),context);
  context.themeFontInput(font.value);
  for (const preset of ['obsidian','ivory','cloud']) {
    context.selectTheme(preset);
    context.resetThemeCustom();
    assert.equal(font.value,'system');
    assert.equal(context.CFG.theme.font,'system');
    assert.equal(context.__values.get('--ws-font'),context.__THEME_FONTS.system.stack);
    assert.equal(context.themeReadLocal('alice').font,'system');
    assert.equal(previewName.textContent,context.__THEMES[preset].name);
  }
});

test('bastion quick switch updates only enabled and keeps the last confirmed policy on failure', async () => {
  const policy = {enabled:true,start_time:'09:00',end_time:'18:00',renew_minutes:20,machine_ids:['cn:m']};
  const calls = [];
  let fail = true, modalOpened = false;
  const context = {
    CFG:{bastion_keepalive:policy},basKaState:policy,basKaSaving:false,
    savedPersonalConfig:{},structuredClone,
    getActiveUserId:()=> 'alice', workspaceHasBackend:()=>true,
    basKaCfg:()=>({enabled:context.CFG.bastion_keepalive.enabled,machineIds:context.CFG.bastion_keepalive.machine_ids}),
    cdpApiCall:async (method,change,uid)=>{
      assert.equal(context.basKaSaving,true);
      calls.push([method,{...change},uid]);
      return fail?{ok:false}:{ok:true,bastion_keepalive:{...policy,...change}};
    },
    openBasKaModal:()=>{modalOpened=true}, rBasKeepAliveUI(){},
    _syncBasKaFromCfg(){}, initBasKeepAlive(){}, _saveCfgLocal(){}, toast(){}, cdpShortErr:String,
  };
  vm.createContext(context);
  vm.runInContext(asyncDeclared('_saveBasKaState')+'\n'+asyncDeclared('basKaToggle'),context);
  await context.basKaToggle();
  assert.equal(context.CFG.bastion_keepalive,policy);
  assert.equal(context.basKaSaving,false);
  fail=false;
  await context.basKaToggle();
  assert.deepEqual(calls,Array(2).fill(['save_bastion_keepalive',{enabled:false},'alice']));
  assert.deepEqual(context.CFG.bastion_keepalive,{...policy,enabled:false});
  assert.deepEqual(context.savedPersonalConfig.bastion_keepalive,{...policy,enabled:false});
  context.CFG.bastion_keepalive.machine_ids=[];
  await context.basKaToggle();
  assert.equal(modalOpened,true);
  assert.equal(calls.length,2);
});

test('bastion keepalive login restores the current account policy without re-enabling a disabled policy', async () => {
  let uid='alice';
  const alice={owner_user_id:'alice',enabled:true,machine_ids:['AP:manager'],start_time:'07:00',end_time:'21:00',renew_minutes:25};
  const bob={owner_user_id:'bob',enabled:false,machine_ids:['EU:worker1']};
  const policies={alice,bob};
  const legacy=JSON.stringify({owner_user_id:'bob',enabled:true,machine_ids:['AP:manager']});
  let runtimeUpdates=0,writes=0;
  const context={
    CFG:{},DEF_CFG:{},USER_CONFIG_KEYS:['bastion_keepalive'],HAS_HTTP_BRIDGE:true,window:{},
    getActiveUserId:()=>uid,cdpApiCall:async()=>({bastion_keepalive:policies[uid]}),
    localStorage:{getItem:()=>legacy,removeItem(){}},BAS_KA_STORE:'test',
    initBasKeepAlive:()=>{runtimeUpdates++},_saveBasKaState:()=>{writes++;return Promise.resolve({ok:true})},
    loadSessFromStore:async()=>[],loadUlHistFromStore:async()=>[],moXferLoad:async()=>[],
    opsmonRefreshInbox:async()=>{},
  };
  vm.createContext(context);
  vm.runInContext(['basKaSavedPolicy','_syncBasKaFromCfg','_loadBasKaState'].map(declared).join('\n')+
    '\n'+asyncDeclared('reloadUserScopedData'),context);
  await context.reloadUserScopedData();
  assert.equal(context.basKaState.enabled,true);
  assert.deepEqual([...context.basKaSel],alice.machine_ids);
  assert.equal(context.basKaState.start_time,'07:00');
  assert.equal(context.basKaState.end_time,'21:00');
  assert.equal(context.basKaState.renew_minutes,25);
  uid='bob';
  await context.reloadUserScopedData();
  assert.equal(context.basKaState.enabled,false);
  assert.deepEqual([...context.basKaSel],bob.machine_ids);
  uid='alice';
  await context.reloadUserScopedData();
  assert.equal(context.basKaState.enabled,true);
  assert.equal(runtimeUpdates,3);
  assert.equal(writes,0);
});

test('region row toggles its machine list without replacing the row contents', () => {
  const body = {hidden:true};
  let open=false;
  const toggle = {textContent:'中国大陆',setAttribute(name,value){this[name]=value}};
  const group = {classList:{toggle(){return open=!open}},querySelector:selector=>selector==='.rg-group-bd'?body:toggle};
  const context = {document:{getElementById:id=>id==='rgg-CN'?group:null}};
  vm.createContext(context);
  vm.runInContext(declared('togRgn'),context);
  assert.match(source, /class="rg-row-toggle"[^>]*aria-expanded="\$\{open\}"[^>]*onclick="togRgn/);
  context.togRgn('CN');
  assert.equal(body.hidden,false);
  assert.equal(toggle['aria-expanded'],'true');
  assert.equal(toggle.textContent,'中国大陆');
  context.togRgn('CN');
  assert.equal(body.hidden,true);
  assert.equal(toggle['aria-expanded'],'false');
});

test('terminal themes match the same focused high-contrast preset system', () => {
  const start = source.indexOf('const CONSOLE_THEME_PRESETS=');
  const end = source.indexOf('function monGetShortcuts', start);
  assert.ok(start >= 0 && end > start, 'console theme presets exist');
  const context = {};
  vm.createContext(context);
  vm.runInContext(source.slice(start, end) + '\n;globalThis.__PRESETS=CONSOLE_THEME_PRESETS;', context);
  const presets = context.__PRESETS;
  assert.deepEqual(Array.from(Object.keys(presets)), ['cloud', 'aqua', 'ivory', 'arctic', 'jade', 'amber', 'obsidian', 'navy', 'pine', 'graphite', 'royal', 'cobalt']);
  assert.equal(Object.values(presets).filter(theme => theme.mode === 'light').length, 6);
  assert.equal(Object.values(presets).filter(theme => theme.mode === 'dark').length, 6);
  for (const [key, theme] of Object.entries(presets)) {
    for (const field of ['bg', 'fg', 'cursor', 'prompt', 'user']) {
      assert.match(theme[field] || '', /^#[0-9A-F]{6}$/i, `${key} ${field}`);
    }
    assert.match(theme.selection || '', /^rgba\(\d+,\d+,\d+,\.\d+\)$/i, `${key} selection`);
    assert.ok(contrastRatio(theme.fg, theme.bg) >= 7, `${key} terminal text is crisp`);
    assert.ok(contrastRatio(theme.prompt, theme.bg) >= 4.5, `${key} prompt is readable`);
    assert.ok(contrastRatio(theme.user, theme.bg) >= 4.5, `${key} user label is readable`);
  }
});
test('legacy theme choices migrate and custom font and text colors apply together', () => {
  const context = themeRuntime();
  assert.equal(context.resolveThemePreset('material_light'), 'cloud');
  assert.equal(context.resolveThemePreset('tokyo_night'), 'obsidian');
  const normalized = context.normalizeThemeConfig({preset: 'material_dark', font: 'modern', text_secondary: '#CCDDEE'});
  assert.equal(normalized.preset, 'obsidian');
  context.applyTheme(normalized.preset, '#336699', {...normalized, text_primary: '#FAFAFA'});
  assert.equal(context.document.documentElement.dataset.uiTheme, 'dark');
  assert.equal(context.document.documentElement.dataset.themePreset, 'obsidian');
  assert.equal(context.__values.get('--acc'), '#336699');
  assert.equal(context.__values.get('--t1'), '#FAFAFA');
  assert.equal(context.__values.get('--t2'), '#CCDDEE');
  assert.match(context.__values.get('--ws-font'), /Segoe UI Variable Text/);
});

test('login startup uses warm white for empty, stale dark, or malformed theme records', () => {
  const context=themeRuntime(),cache=new Map();
  context.localStorage={getItem:key=>cache.get(key)||null};
  assert.equal(context.themeReadLoginStartup().preset,'amber');
  cache.set('cdp_login_theme',JSON.stringify({preset:'obsidian'}));
  cache.set('cdp_theme',JSON.stringify({preset:'material_dark'}));
  assert.equal(context.themeReadLoginStartup().preset,'amber');
  cache.set('cdp_theme','{broken');
  cache.set(context.themeLocalKey('expired-user'),JSON.stringify({preset:'navy'}));
  assert.equal(context.themeReadLoginStartup('expired-user').preset,'amber');
  cache.set('cdp_login_theme',JSON.stringify({preset:'ivory',accent:'#795A37'}));
  assert.equal(context.themeReadLoginStartup('expired-user').preset,'ivory');
  assert.equal(context.themeReadLoginStartup('expired-user').accent,'#795A37');
  cache.set(context.themeLocalKey('expired-user'),'{broken');
  assert.equal(context.themeReadLoginStartup('expired-user').preset,'ivory');
});

test('saving a dark workspace theme preserves the last light login appearance', () => {
  const context=themeRuntime(),cache=new Map([['cdp_login_theme',JSON.stringify({preset:'ivory'})]]);
  context.localStorage={getItem:key=>cache.get(key)||null,setItem:(key,value)=>cache.set(key,value)};
  context.themeRememberLocal({preset:'obsidian'},'alice');
  assert.equal(JSON.parse(cache.get(context.themeLocalKey('alice'))).preset,'obsidian');
  assert.equal(JSON.parse(cache.get('cdp_login_theme')).preset,'ivory');
  assert.equal(context.themeReadLoginStartup('alice').preset,'ivory');
  context.themeRememberLocal({preset:'amber'},'alice');
  assert.equal(JSON.parse(cache.get('cdp_login_theme')).preset,'amber');
});

test('login startup remains warm white when browser storage is unavailable', () => {
  const context=themeRuntime();
  context.localStorage={getItem(){throw new Error('storage blocked')}};
  assert.equal(context.themeReadLoginStartup('alice').preset,'amber');
});

test('upload targets show ten complete rows per page and keep later targets reachable', () => {
  const table = {innerHTML: ''}, pager = {innerHTML: ''};
  const regions = Array.from({length: 15}, (_, index) => `R${String(index + 1).padStart(2, '0')}`);
  const rows = Object.fromEntries(regions.map(region => [region, {enabled: true, bucket: 'release', path: '/deploy'}]));
  const context = {
    PG: {ulTarget: {page: 1, size: 10}}, PG_SIZES: [10, 20, 50, 100], ulTargetRows: rows, ulCustomMode: false,
    document: {getElementById: id => id === 'ul-target-tb' ? table : id === 'ul-target-pager' ? pager : null},
    _ulKind: value => value, _ensureUploadRows() {}, uploadTargetCodes: () => regions,
    getUploadMinio: code => ({endpoint: `https://${code}.storage.invalid`}),
    getMoNavName: code => `存储 ${code}`, ulIsFormLocked: () => false,
    escH: value => String(value), rcol: () => '#2468A2',
    buildPagerHtml: (page, pages, total) => `page=${page};pages=${pages};total=${total}`,
    ulUpdateTargetAllCheckbox() {}, ulOnTargetSelectionChanged() {}, ulSyncFormLockUi() {},
  };
  vm.createContext(context);
  vm.runInContext(declared('pagSlice'), context);
  vm.runInContext(declared('pagerHtml'), context);
  vm.runInContext(declared('rUlTargets'), context);
  context.rUlTargets('ul');
  assert.equal((table.innerHTML.match(/<tr>/g) || []).length, 10);
  assert.ok(table.innerHTML.includes('R01.storage.invalid'));
  assert.equal(pager.innerHTML, 'page=1;pages=2;total=15');
  context.PG.ulTarget.page = 2;
  context.rUlTargets('ul');
  assert.equal((table.innerHTML.match(/<tr>/g) || []).length, 5);
  assert.ok(table.innerHTML.includes('R15.storage.invalid'));
  assert.equal(pager.innerHTML, 'page=2;pages=2;total=15');
  const layoutCss = fs.readFileSync(path.join(root, 'frontend', 'workspace_layout.css'), 'utf8');
  assert.match(layoutCss, /\.ul-target-card \{[^}]*max-height:none/);
  assert.match(layoutCss, /\.ul-target-tbl th:nth-child\(4\) \{ width:auto; \}/);
  assert.match(layoutCss, /\.ul-target-tbl th:nth-child\(5\) \{ width:190px; \}/);
});

test('new upload submits each configured MinIO code and bucket without using deployment regions', () => {
  const stores={primary:{endpoint:'https://primary.invalid',bucket:'release'},
    archive:{endpoint:'https://archive.invalid',bucket:'artifacts'}};
  const context={CFG:{upload:{minio_configs:stores},regions:{legacy:{}}},
    ulTargetRows:{legacy:{enabled:true,bucket:'old'}},ulCustomMode:false,
    _ulKind:()=> 'deploy',getDeployPreset:()=>({bucket:'test',path:'/deploy'}),
    getUploadMinio:code=>stores[code],getMoNavName:code=>code};
  context._uploadRowStore=()=>context.ulTargetRows;
  vm.createContext(context);
  for(const name of ['uploadTargetCodes','_ensureUploadRows','getSelectedUploadTargets'])vm.runInContext(declared(name),context);
  const targets=context.getSelectedUploadTargets('ul');
  assert.deepEqual(Array.from(targets,t=>[t.minio_code,t.bucket,t.ep]),[
    ['primary','release','https://primary.invalid'],['archive','artifacts','https://archive.invalid'],
  ]);
  assert.equal(Object.hasOwn(context.ulTargetRows,'legacy'),false);
});

test('a new alert stays in the saved payload when its channel helpers normalize configuration', async () => {
  const context=normalizeContext({node_alerts:{shared_monitor:true,rules:[],machine_ids:[]}});
  const fields={'ma-rule-name':{value:'CPU test'},'ma-rule-kind-filter':{value:'swarm_restart'},
    'ma-rule-type':{value:'docker_service'},'ma-rule-id':{value:''},'ma-rule-group':{value:''},
    'ma-rule-service-name':{value:'cloud-app',focus(){}},
    'ma-rule-duration':{value:'1.5'},'ma-rule-duration-unit':{value:'minutes'},
    'ma-rule-recovery':{value:'1.5'},'ma-rule-recovery-unit':{value:'minutes'},
    'ma-rule-cooldown':{value:'2'},'ma-rule-cooldown-unit':{value:'minutes'},
    'ma-rule-aggregate':{value:'any'},'ma-rule-metric':{value:'cpu'},
    'ma-rule-version':{checked:true},'ma-rule-enabled':{checked:true},
    'ma-rule-snapshot-top':{checked:false},'ma-rule-snapshot-docker':{checked:true},
    'ma-rule-analysis-mode':{value:'manual'},'ma-rule-analysis-minutes':{value:'60'},
    'ma-inbox-priority':{value:'normal'}};
  let payload;
  const channelField={querySelectorAll:()=>[{dataset:{maRecipient:'alice'}}],querySelector:()=>({open:false,focus(){}}),value:'inbox'};
  Object.assign(context,{document:{getElementById:id=>fields[id],
    querySelectorAll:selector=>selector==='[data-ma-analysis-pipeline]:checked'?[{value:'service'},{value:'heartbeat'}]:[{value:'inbox'}],
    querySelector:()=>channelField},
    monitorAlertsRulePreviewLevel:()=>'normal',monitorAlertsFocusChannel(){},monitorAlertsConditionText:()=>'',
    opsmonFindAcc:()=>({id:'acc',type:'inbox',enabled:true}),
    MONITOR_ALERT_CHANNELS:{inbox:{label:'站内信'}},opsmonDingMissingRecipients:()=>[],
    monitorAlertsState:{saving:false,groupFilter:'another-group'},
    monitorAlertsCfg:()=>context.ensureOpsMonitorCfg().node_alerts,
    monitorAlertsWaysForChannels:()=>{context.ensureOpsMonitorCfg();return []},
    monitorAlertsSyncTargets:()=>context.ensureOpsMonitorCfg(),
    monitorAlertsPersist:async()=>{payload=context.ensureOpsMonitorCfg().node_alerts;return {ok:true}},
    closeMo(){},monitorAlertsSetView(){},monitorAlertsRenderAll(){},toast(){}});
  const ops=fs.readFileSync(path.join(root,'frontend','ops_ui.js'),'utf8');
  const start=ops.indexOf('async function monitorAlertsSaveRule(');
  const timing=ops.indexOf('function monitorAlertsReadTiming(');
  vm.runInContext(ops.slice(timing,ops.indexOf('\n}',timing)+2),context);
  vm.runInContext(ops.slice(start,ops.indexOf('\n}',start)+2),context);
  await context.monitorAlertsSaveRule();
  assert.equal(payload.rules[0].name,'CPU test');
  assert.equal(payload.rules[0].duration_sec,90);
  assert.equal(payload.rules[0].recovery_sec,90);
  assert.equal(payload.rules[0].recovery_unit,'minutes');
  assert.equal(payload.rules[0].cooldown_sec,120);
  assert.equal(payload.rules[0].cooldown_unit,'minutes');
  assert.equal(payload.rules[0].snapshot_top,false);
  assert.equal(payload.rules[0].snapshot_docker,true);
  assert.equal(JSON.stringify(payload.rules[0].analysis),'{"minutes":60,"pipelines":["service","heartbeat"]}');
  assert.equal(context.monitorAlertsState.groupFilter,'');
  assert.equal(fields['ma-rule-kind-filter'].value,'');
});

test('multi-region deploy previews render non-shrinking expandable command details', () => {
  const box = {innerHTML: ''};
  const machines = ['manager', 'worker1', 'worker2'].map((role, index) => ({id: role, role, region: 'AP', deploy_role: index ? 'worker' : 'manager', ip: `10.0.0.${index + 1}`}));
  const context = {
    document: {getElementById: id => id === 'ocd-rgn-cards' ? box : null},
    ocdState: {regions: new Set(['AP']), machines: new Set(machines.map(machine => machine.id)), collapsedRegions: new Set()},
    depSortMachines: value => value, depRoleShort: value => value, getAllMachines: () => machines, depMchSessionOk: () => true,
    isMchDirect: () => false, ocdMchCmdText: machine => `# ${machine.role}\nfull command`,
    getRgnCfg: () => ({name: '亚太-新加坡'}), escH: value => String(value), ocdUpdRunBtn() {},
  };
  vm.createContext(context);
  vm.runInContext(declared('ocdRenderRgnCards'), context);
  context.ocdRenderRgnCards();
  assert.ok(box.innerHTML.startsWith('<details class="ocd-rgn-card" open'));
  assert.equal((box.innerHTML.match(/class="ocd-mch-cmd sel"/g) || []).length, 3);
  assert.ok(box.innerHTML.includes('展开命令'));
  assert.ok(box.innerHTML.includes('收起命令'));
  context.ocdState.collapsedRegions.add('AP');
  context.ocdRenderRgnCards();
  assert.ok(box.innerHTML.startsWith('<details class="ocd-rgn-card" ontoggle='));
  const layoutCss = fs.readFileSync(path.join(root, 'frontend', 'workspace_layout.css'), 'utf8');
  const uiCss = fs.readFileSync(path.join(root, 'frontend', 'workspace_ui.css'), 'utf8');
  assert.match(layoutCss, /#page-deploy \.ws-release-auto-options #ocd-rgn-cards \{[^}]*max-height:none/);
  assert.match(uiCss, /\.ocd-rgn-card \{[^}]*flex:0 0 auto/);
});

const workspaceSource=fs.readFileSync(path.join(root,'frontend', 'workspace_ui.js'),'utf8');
function workspaceDeclared(name){
  const start=workspaceSource.indexOf(`function ${name}(`);
  assert.ok(start>=0,`${name} exists`);
  return workspaceSource.slice(start,workspaceSource.indexOf('\n}',start)+2);
}
test('opening a first-level menu keeps the current page',()=>{
  const calls={save:0,sync:0,navigated:[]};
  const context={
    WORKSPACE_CATEGORIES:{system:{pages:['users','config']}},
    workspaceNav:{category:'resources',lastPages:{system:'users'}},
    workspaceSaveNav:()=>{calls.save++},
    workspaceNavSync:openActive=>{calls.sync++;assert.equal(openActive,false)},
    workspaceGo:page=>calls.navigated.push(page),
  };
  vm.createContext(context);
  vm.runInContext(workspaceDeclared('workspaceSelectCategory'),context);
  context.workspaceSelectCategory('system');
  assert.equal(context.workspaceNav.category,'system');
  assert.equal(calls.save,1);
  assert.equal(calls.sync,1);
  assert.deepEqual(calls.navigated,[]);
});
function sessionUiContext(){
  const context={workspaceState:{syncHistory:Object.create(null),syncingUsers:Object.create(null),syncSelected:0},getActiveUserId:()=>'alice',sessionStorage:{getItem:()=>null,setItem:()=>{}},getBastionFolders:()=>['AP','EU','NA'],basRgnTone:region=>({accent:{AP:'#258',EU:'#284',NA:'#628'}[region]}),
    basRgnLabel:region=>({AP:'亚太新加坡',EU:'欧洲法兰克福',NA:'北美圣何塞'}[region]),
    basMchBreathSt:m=>m.active?'ok':'none',sStatus:row=>row.expired?'dead':'ok',
    basMchRowHtml:(m,opts)=>`<tr class="ws-bas-machine" data-id="${m.id}" style="color:${opts.regionColor}"></tr>`,
    escH:value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))};
  vm.createContext(context);
  for(const name of ['workspaceBastionRows','workspaceSyncOriginSummary','workspaceSessionSyncSummary','workspaceSyncHistory','workspaceSyncRecord','workspaceRenderSyncIndicator','workspaceRenderSyncNotice','workspaceRenderSyncHistory','workspaceShowSyncOutcome'])vm.runInContext(workspaceDeclared(name),context);
  return context;
}
test('continuous bastion rows render all 37 machines with stable region bands',()=>{
  const context=sessionUiContext();
  const machines=Array.from({length:37},(_,i)=>({id:'machine-'+i,region:['AP','EU','NA'][i%3],active:i%2===0}));
  const html=context.workspaceBastionRows(machines);
  assert.equal((html.match(/class="ws-bas-machine"/g)||[]).length,37);
  assert.equal((html.match(/class="ws-bas-region"/g)||[]).length,3);
  for(const machine of machines)assert.ok(html.includes(`data-id="${machine.id}"`));
  assert.ok(html.includes('13 台机器 · 7 台有有效会话'));
  const filtered=context.workspaceBastionRows(machines.filter(m=>m.region==='EU'));
  assert.ok(filtered.includes('color:#284'));
  assert.equal((filtered.match(/class="ws-bas-region"/g)||[]).length,1);
});
test('informational ownership skips are not presented as a sync failure',()=>{
  const context=sessionUiContext();
  const result=context.workspaceSessionSyncSummary({ok:true,count:4,skipped_count:3,issues:[{severity:'info',code:'unverified',message:'跳过 3 个会话'}],region_results:[{region:'AP',ok:true}]});
  assert.equal(result.tone,'ok');assert.equal(result.attention.length,0);
  assert.ok(result.summary.includes('4 个可复用有效会话'));
  assert.ok(result.hint.includes('无需处理'));
});
test('sync summary distinguishes local current-user and other-system-user sessions',()=>{
  const context=sessionUiContext();
  const result=context.workspaceSessionSyncSummary({ok:true,count:3,issues:[],region_results:[{region:'NA',ok:true}],origin_counts:{local_current_user:1,local_system_user:1,oci_current_user:1}});
  assert.ok(result.summary.includes('本机当前用户 1'));
  assert.ok(result.summary.includes('本机其他系统用户 1'));
  assert.ok(result.summary.includes('OCI 当前用户 1'));
});
test('sync permission errors have actionable details and preserve cache feedback',()=>{
  const context=sessionUiContext();
  const result=context.workspaceSessionSyncSummary({ok:false,error:'denied',issues:[{severity:'warning',code:'audit_access',message:'审计不可读取',action:'请管理员确认 read audit-events'}]});
  assert.equal(result.tone,'warn');assert.equal(result.attention.length,1);
  assert.ok(result.summary.includes('保留现有缓存'));
  assert.ok(result.issues[0].action.includes('read audit-events'));
  assert.equal(context.workspaceSessionSyncSummary({ok:false,error:'network'}).tone,'warn');
});
test('sync results use a compact accessible status orb with details in history',()=>{
  const context=sessionUiContext();
  const button={setAttribute(name,value){this[name]=value;}};
  context.document={getElementById:id=>id==='bas-sync-note'?button:null};context.fmt=value=>value;
  context.workspaceRenderSyncNotice({ok:true,count:1,issues:[{region:'AP',severity:'warning',message:'Audit denied'}]});
  assert.equal(button.className,'ws-sync-orb warn');
  assert.ok(button['aria-label'].includes('点击查看同步记录'));
  assert.ok(!button.innerHTML.includes('Audit denied'));
  assert.ok(!button.innerHTML.includes('<details'));
  context.workspaceRenderSyncIndicator('running');assert.equal(button.className,'ws-sync-orb running');
});
test('sync history is scoped per account, bounded at 20 and excludes session credentials',()=>{
  const context=sessionUiContext(),saved=new Map();
  context.sessionStorage={getItem:key=>saved.get(key)||null,setItem:(key,value)=>saved.set(key,value)};
  context.document={getElementById:()=>null};
  for(let i=0;i<24;i++)context.workspaceRenderSyncNotice({ok:true,count:i,issues:[],sessions:[{ssh_cmd:'private'}]},'alice','AP');
  context.workspaceRenderSyncNotice({ok:false,error:'offline'},'bob','EU');
  assert.equal(context.workspaceSyncHistory('alice').length,20);
  assert.equal(context.workspaceSyncHistory('alice')[0].count,23);
  assert.equal(context.workspaceSyncHistory('bob').length,1);
  const data=saved.get('cdp_bastion_sync_history_v1:alice');
  assert.ok(!data.includes('private'));assert.ok(!data.includes('ssh_cmd'));
  context.workspaceState.syncHistory=Object.create(null);
  assert.equal(context.workspaceSyncHistory('alice').length,20);
  context.workspaceState.syncHistory=Object.create(null);context.sessionStorage.getItem=()=>'{broken';
  assert.equal(context.workspaceSyncHistory('alice').length,0);
});
test('history details escape remote OCI error content',()=>{
  const context=sessionUiContext();
  const host={};context.document={getElementById:()=>host};context.fmt=value=>value;
  context.workspaceState.syncHistory.alice=[context.workspaceSyncRecord({ok:true,count:1,issues:[{region:'<AP>',severity:'warning',message:'<script>x</script>',action:'read audit-events',detail:'<error>'}]},'AP')];
  context.workspaceRenderSyncHistory();
  assert.ok(host.innerHTML.includes('&lt;script&gt;'));
  assert.ok(!host.innerHTML.includes('<script>'));
  assert.ok(host.innerHTML.includes('read audit-events'));
  assert.ok(host.innerHTML.includes('同步结果'));
});
test('successful sync warns about ownership and lists local sessions invalidated by remote comparison',()=>{
  const context=sessionUiContext(),host={};context.document={getElementById:()=>host};context.fmt=value=>value;
  const record=context.workspaceSyncRecord({ok:true,count:2,invalidated_count:1,issues:[],
    invalidated_sessions:[{id:'sid-missing',region:'NA',role:'worker',session_name:'NA <worker>',invalid_reason:'远程同步未匹配到该本地会话',ssh_cmd:'private'}],
    region_results:[{region:'NA',ok:true,count:2,skipped_count:0,invalidated_count:1}]},'NA');
  assert.equal(record.invalidatedCount,1);assert.ok(!JSON.stringify(record).includes('private'));assert.ok(!JSON.stringify(record).includes('ssh_cmd'));
  context.workspaceState.syncHistory.alice=[record];context.workspaceRenderSyncHistory();
  assert.ok(host.innerHTML.includes('非本人申请会话，请及时检查会话有效性，尽量使用本人申请会话'));
  assert.ok(host.innerHTML.includes('本地未匹配会话已失效 · 1'));assert.ok(host.innerHTML.includes('NA &lt;worker&gt;'));
  assert.ok(host.innerHTML.includes('远程同步未匹配到该本地会话'));assert.ok(host.innerHTML.includes('1 个已失效'));
});
test('explicit sync opens confirmation before history when import candidates exist',()=>{
  const context=sessionUiContext();let confirmations=0,histories=0;
  context.basRenderCandidates=()=>confirmations++;context.workspaceShowSyncHistory=()=>histories++;
  context.workspaceShowSyncOutcome(true,{ok:true,unverified_candidates:[{id:'candidate'}]});
  assert.equal(confirmations,1);assert.equal(histories,0);
  context.workspaceShowSyncOutcome(true,{ok:true,unverified_candidates:[]});
  assert.equal(confirmations,1);assert.equal(histories,1);
  context.workspaceShowSyncOutcome(false,{ok:true,unverified_candidates:[{id:'candidate'}]});
  assert.equal(confirmations,1);assert.equal(histories,1);
});
test('a sync error refreshes an already open confirmation dialog instead of stacking another modal',()=>{
  const context=sessionUiContext();let message='',histories=0;
  context.document={getElementById:id=>id==='mo-bas-candidates'?{classList:{contains:name=>name==='open'}}:null};
  context.cdpShortErr=value=>String(value);
  context.basRenderCandidates=value=>message=value;context.workspaceShowSyncHistory=()=>histories++;
  context.workspaceShowSyncOutcome(true,{ok:false,error:'OCI audit denied'});
  assert.equal(histories,0);assert.ok(message.includes('同步失败'));assert.ok(message.includes('OCI audit denied'));
});
test('session sync wait has a UI deadline and ignores a late backend completion',async()=>{
  let timerCallback,cleared=0;
  const context={setTimeout:fn=>{timerCallback=fn;return 7},clearTimeout:id=>{if(id===7)cleared++}};
  vm.createContext(context);vm.runInContext(workspaceDeclared('workspaceAwaitWithTimeout'),context);
  let finish;
  const backend=new Promise(resolve=>{finish=resolve});
  const waiting=context.workspaceAwaitWithTimeout(backend,1000,'同步超时');
  timerCallback();
  await assert.rejects(waiting,/同步超时/);
  finish({ok:true});await Promise.resolve();
  assert.equal(cleared,0);
  assert.ok(workspaceSource.includes('WORKSPACE_SYNC_TIMEOUT_MS=70000'));
  assert.ok(workspaceSource.includes('正在同步 · ${seconds}s'));
});


test('deployment history can open the shared queue view without entering a deployment form',()=>{
  const views=Object.fromEntries(['list','form','auto','rollback','queue'].map(name=>['dep-view-'+name,{style:{}}]));
  let renders=0,title='';
  const context={document:{getElementById:id=>views[id]},sessionStorage:{setItem(){}},depActiveView:'list',
    depInitTimeoutFields(){},rDepJobs:full=>{assert.equal(full,true);renders++;},workspaceRenderReleaseHeader:view=>{title=view;}};
  vm.createContext(context);vm.runInContext(declared('depShowView'),context);context.depShowView('queue');
  assert.equal(context.depActiveView,'queue');assert.equal(views['dep-view-queue'].style.display,'');
  for(const name of ['list','form','auto','rollback'])assert.equal(views['dep-view-'+name].style.display,'none');
  assert.equal(renders,1);assert.equal(title,'queue');
});
test('dedicated queue renders the original jobs and receives live card patches',()=>{
  const hosts=Object.fromEntries(['dep-job-list','rb-job-list','dep-queue-list','dep-queue-summary'].map(id=>[id,{}]));
  const filled=[];let selector='',patched=0;
  const context={depJobs:[{id:'a',status:'running'},{id:'b',status:'ok'}],
    document:{getElementById:id=>hosts[id],querySelectorAll:query=>{selector=query;return [{}];}},
    _depFillJobList:(host,empty,full)=>filled.push({host,full}),ocdSyncJobList(){},depPatchOneJobCard:()=>{patched++;},
    depQueueSlotCount:()=>1,DEP_JOB_MAX:8};
  vm.createContext(context);
  for(const name of ['rDepJobs','depPatchJobCard'])vm.runInContext(declared(name),context);
  context.rDepJobs(true);
  assert.equal(filled.length,3);assert.equal(filled[0].host,hosts['dep-queue-list']);assert.equal(filled[0].full,true);
  assert.ok(hosts['dep-queue-summary'].textContent.includes('1 个进行中'));
  assert.equal(context.depPatchJobCard(context.depJobs[0]),true);
  assert.ok(selector.includes('#dep-queue-list'));assert.equal(patched,1);
});
test('compact deployment cards open the matching job in the shared queue without hijacking action buttons',()=>{
  const calls=[],events={};let focused=0,scrolled=0,terminal=0;
  const card={getAttribute:()=> 'job-1',focus:()=>focused++,scrollIntoView:()=>scrolled++};
  const side={id:'dep-job-list',addEventListener:(type,fn)=>events[type]=fn};
  const queue={querySelectorAll:()=>[card]};
  const context={document:{getElementById:()=>queue},nav:(...args)=>calls.push(args),
    requestAnimationFrame:fn=>fn(),depOpenJobOverlay:()=>terminal++};
  vm.createContext(context);
  for(const name of ['depOpenQueueJob','_depBindJobListClicks'])vm.runInContext(declared(name),context);
  context._depBindJobListClicks(side);
  events.click({target:{closest:selector=>selector.startsWith('[data-dep-go')?card:null}});
  assert.deepEqual(calls,[['deploy','queue']]);assert.equal(focused,1);assert.equal(scrolled,1);
  const button={dataset:{depAct:'term'},closest:()=>card};
  events.click({target:{closest:selector=>selector==='[data-dep-act]'?button:card},preventDefault(){},stopPropagation(){}});
  assert.equal(terminal,1);assert.equal(calls.length,1);
  events.keydown({key:'Enter',target:{closest:()=>null},preventDefault(){}});
  assert.equal(calls.length,1);
  assert.match(source,/id="dep-prog-pill" role="button" tabindex="0" onclick="depProgClick\(\)"/);
  assert.match(source,/function depProgClick\(\)\{[\s\S]*?nav\('deploy','queue'\)/);
});
test('rollback preview follows the directory and package returned by version listing',()=>{
  const context={rbState:{svc:'cloud-api',ver:'v9',dir:'/remote/releases',versions:[{ver:'v9',file:'archive_v9.tar.gz'}]},
    depPkgName:()=> 'fallback.tar.gz',depMgrReleaseDir:()=> '/fallback',depStackName:()=> 'stack',depImageRef:()=> 'image:v9',
    rbSelectedMachines:()=>[{deploy_role:'worker'},{deploy_role:'worker'}],rbTargetMode:()=>'cluster'};
  vm.createContext(context);vm.runInContext(declared('rbPreviewCmd'),context);
  const cmd=context.rbPreviewCmd();
  assert.ok(cmd.includes('/remote/releases/archive_v9'));
  assert.ok(cmd.includes('docker stack deploy -c cloud-api-swarm.yml stack'));
  assert.ok(!cmd.includes('/fallback'));
});
test('compact navigation tooltip placement stays inside the viewport near the bottom edge',()=>{
  const context={};vm.createContext(context);vm.runInContext(workspaceDeclared('workspaceNavTipPosition'),context);
  const place=context.workspaceNavTipPosition({right:90,top:590,height:40},{width:140,height:32},{width:1024,height:600});
  assert.equal(place.left,102);assert.equal(place.top,560);
  const narrow=context.workspaceNavTipPosition({right:300,top:-20,height:10},{width:190,height:40},{width:320,height:200});
  assert.equal(narrow.left,122);assert.equal(narrow.top,8);
});
test('hiding navigation labels removes only the tooltip accessibility reference',()=>{
  const attrs={'aria-describedby':'help ws-nav-tooltip'};
  const owner={title:'',getAttribute:key=>attrs[key],setAttribute:(key,value)=>{attrs[key]=value;},removeAttribute:key=>{delete attrs[key];}};
  const state={tooltip:{hidden:false},tooltipOwner:owner,tooltipTitle:'应用部署'};
  const context={workspaceNav:state};vm.createContext(context);vm.runInContext(workspaceDeclared('workspaceHideNavTooltip'),context);
  context.workspaceHideNavTooltip();assert.equal(state.tooltip.hidden,true);assert.equal(attrs['aria-describedby'],'help');assert.equal(owner.title,'应用部署');assert.equal(state.tooltipOwner,null);
});

function drawerMotionContext(reduced=false){
  const classes=new Set(),listeners=new Set(),timers=new Map();let timerId=0,resizes=0;
  const sidebar={addEventListener:(_,fn)=>listeners.add(fn),removeEventListener:(_,fn)=>listeners.delete(fn)};
  const context={workspaceNav:{},workspaceSaveNav:()=>{},workspaceNavSync:()=>{},
    document:{body:{classList:{remove:v=>classes.delete(v),contains:v=>classes.has(v),toggle:(v,on)=>{on?classes.add(v):classes.delete(v);return on}}},querySelector:()=>sidebar},
    window:{matchMedia:()=>({matches:reduced}),dispatchEvent:()=>resizes++},Event:class Event{},
    setTimeout:fn=>{timers.set(++timerId,fn);return timerId},clearTimeout:id=>timers.delete(id)};
  vm.createContext(context);vm.runInContext(workspaceDeclared('workspaceSetNavCompact'),context);
  return {context,sidebar,classes,listeners,timers,resizes:()=>resizes};
}
test('rapid drawer reversal leaves one completion listener and ignores child transitions',()=>{
  const d=drawerMotionContext();
  d.context.workspaceSetNavCompact(true);d.context.workspaceSetNavCompact(false);d.context.workspaceSetNavCompact(true);
  assert.equal(d.listeners.size,1);assert.equal(d.timers.size,1);assert.ok(d.classes.has('ws-nav-compact'));
  const finish=[...d.listeners][0];
  finish({target:{},propertyName:'width'});finish({target:d.sidebar,propertyName:'opacity'});
  assert.equal(d.resizes(),0);assert.equal(d.listeners.size,1);
  finish({target:d.sidebar,propertyName:'width'});
  assert.equal(d.resizes(),1);assert.equal(d.listeners.size,0);assert.equal(d.timers.size,0);
  assert.ok(!d.classes.has('ws-nav-changing'));
});
test('drawer fallback and reduced motion both refit without leaving pending listeners',()=>{
  const d=drawerMotionContext();d.context.workspaceSetNavCompact(false);[...d.timers.values()][0]();
  assert.equal(d.resizes(),1);assert.equal(d.listeners.size,0);
  const reduced=drawerMotionContext(true);reduced.context.workspaceSetNavCompact(true);
  assert.equal(reduced.resizes(),1);assert.equal(reduced.timers.size,0);assert.equal(reduced.listeners.size,0);
});

test('manual confirmation records a new current result without rewriting the original audit failure',()=>{
  const c=sessionUiContext();c.getActiveUserId=()=> 'alice';c.document={getElementById:()=>null};
  vm.runInContext(workspaceDeclared('workspaceRecordManualConfirmation'),c);
  c.workspaceRenderSyncNotice({ok:true,count:0,skipped_count:1,issues:[{severity:'warning',message:'Audit denied'}]},'alice','AP');
  c.workspaceRecordManualConfirmation([{id:'sid',region:'AP'}],[],[],'alice');
  const history=c.workspaceSyncHistory('alice');assert.equal(history.length,2);
  assert.equal(history[0].source,'manual_confirmation');assert.ok(history[0].summary.includes('已手动确认并导入 1 个'));assert.equal(history[0].skipped,0);
  assert.equal(history[1].issues[0].message,'Audit denied');assert.equal(history[0].tone,'ok');
});
test('manual confirmation history describes only effective imported sessions',()=>{
  const c=sessionUiContext();c.document={getElementById:()=>null};vm.runInContext(workspaceDeclared('workspaceRecordManualConfirmation'),c);
  c.workspaceRecordManualConfirmation([{id:'expired',region:'AP',expired:true}],[],[],'alice');
  const record=c.workspaceSyncHistory('alice')[0];assert.equal(record.expiredCount,0);
  assert.ok(record.summary.includes('1 个有效会话'));assert.ok(!record.summary.includes('已过期'));
});

test('bastion queue details open from the left progress pill and show parallel progress',()=>{
  assert.ok(!source.includes('id="bas-taskbar"'));
  assert.doesNotMatch(source,/\.bas-taskbar(?:\{|\.)/);
  assert.match(source,/id="bas-prog-pill"[^>]*aria-controls="bas-queue-preview"[^>]*onmouseenter="basQueuePreviewOpen\(this\)"/);
  assert.match(source,/id="bas-queue-preview"[^>]*hidden/);
  assert.match(source,/\.bas-queue-preview\{[\s\S]*?position:fixed/);
  assert.ok(source.includes('已处理 ${st.done} / ${st.total}'));
  assert.ok(source.includes('完成 ${st.done} · 执行中 ${st.running} · 等待 ${st.pending}'));
  assert.ok(source.includes('第 ${ordinal} / ${st.total}'));
  assert.ok(declared('rBasQueueUI').includes('const items=basUserQueue()'));
  const body=declared('basPruneFinishedQueue');assert.ok(body.includes('if(basQueueActive())return'));
  assert.ok(!body.includes("filter(t=>t.status==='pending'||t.status==='running')"));
});

test('Bastion automatic confirmation settings live in the manual sync context menu',()=>{
  assert.match(source,/id="bas-sync-btn"[^>]*oncontextmenu="return basSyncMenuOpen\(event\)"[^>]*aria-controls="bas-sync-menu"/);
  const menu=source.slice(source.indexOf('id="bas-sync-menu"'),source.indexOf('id="bas-review-sync"'));
  assert.ok(menu.includes('id="bas-auto-sync"'));
  assert.equal((menu.match(/name="bas-auto-sync-mode"/g)||[]).length,2);
  assert.ok(menu.includes('自动确认'));assert.ok(menu.includes('仅影响手动触发的同步'));
  assert.ok(menu.includes('确认全部可导入'));assert.ok(menu.includes('仅确认建议项'));
  assert.ok(menu.includes('自动同步仅在当前账号已登录且服务可用时运行'));
  assert.doesNotMatch(menu,/每\s*5\s*分钟/);
  assert.doesNotMatch(menu,/bas-auto-sync-control/);
});

test('Bastion sync identity omits the redundant machine role prefix',()=>{
  const body=declared('basSessionSyncIdentityHtml');
  assert.ok(body.includes("identity.system?'本系统':'其他来源'"));
  assert.ok(body.includes("identity.owner?'本人申请':'非本人申请'"));
  assert.ok(!body.includes('角色 '));
  assert.ok(!body.includes('identity.role'));
});

test('saved login palette is applied synchronously before the first body element', () => {
  const theme=source.match(/<script id="theme-bootstrap">([\s\S]+?)<\/script>/);
  assert.ok(theme && theme.index < source.indexOf('<body'));
  const values=new Map(), context={
    document:{body:null,documentElement:{dataset:{},style:{setProperty:(k,v)=>values.set(k,v)}}},
    sessionStorage:{getItem:()=>null},
    localStorage:{getItem:key=>key==='cdp_login_theme'?JSON.stringify({preset:'aqua',accent:'#102030'}):null},
  };
  vm.runInNewContext(theme[1],context);
  assert.equal(context.document.documentElement.dataset.themePreset,'aqua');
  assert.equal(values.get('--acc'),'#102030');
  assert.equal(values.get('--bg0'),'#F0F6F6');
});

test('built-in secondary text maintains contrast on page and card backgrounds', () => {
  const context=themeRuntime();
  for(const [key,theme] of Object.entries(context.__THEMES)){
    context.applyTheme(key);
    for(const surface of ['--bg0','--bg1','--bg2']){
      for(const token of ['--t2','--t3']){
        assert.ok(contrastRatio(context.__values.get(token),theme.vars[surface])>=4.5,key+' '+token+' '+surface);
      }
    }
  }
});

test('New UI is a separate final group with light and dark filters and per-user persistence',()=>{
  const c=themeRuntime(), panel={innerHTML:''},filter={value:''},data=new Map();
  c.document.getElementById=id=>({'theme-presets':panel,'theme-appearance-filter':filter})[id]||null;
  c.localStorage={setItem:(k,v)=>data.set(k,v),getItem:k=>data.get(k)};
  c.escH=String;
  c.renderAppThemePresets('clear-day');
  assert.deepEqual(Array.from(panel.innerHTML.matchAll(/data-theme-group="([^"]+)"/g),m=>m[1]),['light','dark','clear']);
  assert.match(panel.innerHTML,/New UI/);
  for(const [mode,count] of [['clear',6],['light',4],['dark',2]]){
    filter.value=mode;c.renderAppThemePresets('clear-night');
    assert.equal((panel.innerHTML.match(/class="clear-swatch"/g)||[]).length,count);
  }
  for(const preset of ['clear-day','clear-sea','clear-night','clear-frost','clear-linen','clear-fjord']){
    c.applyTheme(preset);c.themeRememberLocal({preset},'qa');
    assert.equal(c.themeReadLocal('qa').preset,preset);
    assert.equal(c.document.documentElement.dataset.uiFamily,'clear');
  }
  c.applyTheme('cloud');
  assert.equal(c.document.documentElement.dataset.uiFamily,'classic');
});

test('New UI component sheet follows base styles and leaves classic themes untouched',()=>{
  const styles=fs.readFileSync(require('node:path').join(__dirname,'../frontend/clear_ui.css'),'utf8');
  assert.ok(source.indexOf('rel="stylesheet" href="clear_ui.css"')>source.indexOf('rel="stylesheet" href="ops_focus.css"'));
  for(const c of ['.sidebar','.ws-page-tab','.ds-kpi-v','.btn-p','.md-bd','.cdp-dlg-box','.pager','.toast','.auth-shell','#assistant-panel','::picker(select)','focus-visible','prefers-reduced-motion','prefers-reduced-transparency']){
    assert.ok(styles.includes(c),c);
  }
  const rules=styles.replace(/\/\*[\s\S]*?\*\//g,'').matchAll(/(?:^|[{}])\s*([^@{}\s][^{}]*)\{/g);
  for(const [,selector] of rules)assert.match(selector,/^(?:html|:root)\[data-(?:ui-family=clear|theme-preset=clear-)/);
});
