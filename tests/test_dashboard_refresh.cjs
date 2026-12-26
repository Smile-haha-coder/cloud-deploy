'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const app = fs.readFileSync(path.join(root, 'frontend', 'index.html'), 'utf8');
const workspace = fs.readFileSync(path.join(root, 'frontend', 'workspace_ui.js'), 'utf8');

function declared(source, name) {
  const marker = `function ${name}(`;
  const start = source.indexOf(marker);
  assert.ok(start >= 0, `${name} exists`);
  const asyncStart = source.slice(Math.max(0, start - 6), start) === 'async ' ? start - 6 : start;
  return source.slice(asyncStart, source.indexOf('\n}', start) + 2);
}

function refreshContext(apiCall) {
  const toasts = [];
  const context = {
    workspaceState: {runtimePromise: null, busy: false, status: null, error: '', lastRuntimeAt: 0, lastRuntimeIssues: []},
    workspaceHasBackend: () => true,
    isLoggedIn: () => true,
    getActiveUserId: () => 'alice',
    cdpApiCall: apiCall,
    cdpShortErr: value => String(value?.message || value || ''),
    opsmonTakeServerSnapshot: snapshot => snapshot,
    CFG: {ops_monitor: {}, global: {}},
    window: {},
    SESS: [],
    _basKaLastRun: null,
    _basKaBePending: 0,
    rBasKeepAliveUI() {},
    updBdgB() {},
    opsmonRenderInboxBadge() {},
    workspaceRenderScheduler() {},
    toast: (...args) => toasts.push(args),
    document: {getElementById: () => null},
    console,
  };
  vm.createContext(context);
  vm.runInContext(declared(workspace, 'workspaceRefreshRuntime'), context);
  context.toasts = toasts;
  return context;
}

test('workbench removes region inventory and keeps three actionable summaries', () => {
  const begin = app.indexOf('id="page-dashboard"');
  const end = app.indexOf('<!-- ====== BASTION', begin);
  const dashboard = app.slice(begin, end);
  assert.doesNotMatch(dashboard, /资源与大区|节点覆盖|id="ds-rgn"|id="s-mch"|id="s-rgn"/);
  assert.equal((dashboard.match(/class="ds-kpi"/g) || []).length, 3);
  assert.match(dashboard, /id="ds-refresh-btn"/);
  assert.match(dashboard, /只刷新状态数据，不发起 SSH 采集/);
});

test('recent alerts render before slow dashboard counters and retain records on a refresh error', async () => {
  const ops = fs.readFileSync(path.join(root,'frontend','ops_ui.js'),'utf8');
  const host = {};
  let finish, fail = false;
  const ctx = vm.createContext({
    getActiveUserId:()=> 'alice', workspaceHasBackend:()=>true, canAccess:()=>true,
    document:{getElementById:id=>id==='page-dashboard'?{classList:{contains:()=>true}}:host},
    replaceListHtml:(el,html)=>{el.html=html}, escH:value=>String(value).replaceAll('<','&lt;'),
    cdpShortErr:error=>error.message, monitorAlertsLevelStatus:()=>'', dsAlertClock:()=>'',
    cdpApiCall:(method,page,size,query,user,view)=>{
      if(method==='get_dashboard_node_alerts')return new Promise(resolve=>{finish=resolve});
      assert.equal(view.mode,'records');
      assert.equal(size,8);
      return Promise.resolve(fail?{ok:false,error:'<offline>'}:{ok:true,items:[
        {id:'b',event:'已恢复',status:'recovered',value:0},{id:'a',event:'<异常>',threshold:'—'}]});
    },
  });
  vm.runInContext('let dsAlertRead=null;\n'+declared(ops,'dsRefreshAlerts')+'\n'+declared(ops,'dsRecentAlertsHtml')+
    '\n'+declared(app,'dsRenderPriority')+'\nfunction dsRenderDashboard(){dsRenderPriority({alertRead:dsAlertRead,alertRecords:dsAlertRead.records})}',ctx);
  const first=ctx.dsRefreshAlerts();
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(host.html,/最近告警[\s\S]*已恢复[\s\S]* · 0[\s\S]*&lt;异常>/);
  assert.doesNotMatch(host.html,/ds-alert-group|ds-focus-switch|阈值 —/);
  finish({ok:true});
  await first;
  fail=true;
  const second=ctx.dsRefreshAlerts();
  finish({ok:true});
  await second;
  assert.match(host.html,/刷新失败[\s\S]*&lt;offline>[\s\S]*已恢复/);
});

test('certificates without a scan result do not count as expiry alerts', () => {
  const domains = [
    {domain: 'unscanned', days_left: null},
    {domain: 'blank', days_left: ''},
    {domain: 'due-today', days_left: 0},
    {domain: 'failed', days_left: null, ok: false},
  ];
  const context = vm.createContext({
    ensureOpsMonitorCfg: () => ({ssl: {domains}}),
    workspaceHasBackend: () => true,
    workspaceState: {status: null, error: ''},
    SESS: [],
    window: {},
  });
  const snapshot = vm.runInContext(declared(app, 'dsDashSnapshot') + '\ndsDashSnapshot()', context);
  assert.deepEqual(Array.from(snapshot.sslHits, row => row.domain), ['due-today', 'failed']);
  assert.equal(snapshot.runtimePending, true);
});

test('automatic runtime refreshes coalesce and never invoke SSH collection', async () => {
  const calls = [];
  let releaseStatus;
  const statusGate = new Promise(resolve => { releaseStatus = resolve; });
  const context = refreshContext(async name => {
    calls.push(name);
    if (name === 'get_scheduler_status') return statusGate;
    if (name === 'get_config') return {ops_monitor: {}, global: {}};
    if (name === 'get_sessions') return [];
    throw new Error(`unexpected API ${name}`);
  });
  const first = context.workspaceRefreshRuntime(false);
  const second = context.workspaceRefreshRuntime(false);
  assert.deepEqual(calls, ['get_scheduler_status']);
  releaseStatus({ok: true, running: true, jobs: {}});
  const [a, b] = await Promise.all([first, second]);
  assert.equal(a.ok, true);
  assert.equal(b.ok, true);
  assert.equal(calls.length, 1);
  assert.ok(calls.every(name => !/ssh|node_stats|swarm/i.test(name)));
});

test('manual refresh waits for an in-flight poll, then performs one fresh read', async () => {
  const calls = [];
  let releaseFirst;
  let statusReads = 0;
  const context = refreshContext(async name => {
    calls.push(name);
    if (name === 'get_scheduler_status') {
      statusReads += 1;
      if (statusReads === 1) return new Promise(resolve => { releaseFirst = resolve; });
      return {ok: true, running: true, jobs: {}};
    }
    if (name === 'get_config') return {ops_monitor: {}, global: {}};
    return [];
  });
  const automatic = context.workspaceRefreshRuntime(false);
  const manual = context.workspaceRefreshRuntime(true, true);
  releaseFirst({ok: true, running: true, jobs: {}});
  await Promise.all([automatic, manual]);
  assert.equal(statusReads, 2);
  assert.deepEqual(calls.sort(), ['get_config', 'get_scheduler_status', 'get_scheduler_status', 'get_sessions'].sort());
  assert.equal(context.toasts.at(-1)[0], 'ok');
});

test('a partial read keeps successful scheduler data and names the failed source', async () => {
  const context = refreshContext(async name => {
    if (name === 'get_scheduler_status') return {ok: true, running: true, jobs: {}};
    if (name === 'get_config') throw new Error('config unavailable');
    return [];
  });
  const result = await context.workspaceRefreshRuntime(true);
  assert.equal(result.ok, false);
  assert.equal(result.partial, true);
  assert.equal(context.workspaceState.status.running, true);
  assert.equal(context.workspaceState.error, '');
  assert.equal(context.workspaceState.lastRuntimeIssues[0].source, 'config');
});

test('runtime refresh preserves SSL cert replace jobs during concurrent save and re-renders active cert board', async () => {
  let resolveStaleGetConfig;
  let certBoardRendered = 0;
  const staleServerConfig = {
    ops_monitor: {ssl: {domains: []}, ssl_cert: {replace_jobs: []}},
    global: {},
  };
  const context = refreshContext(async name => {
    if (name === 'get_scheduler_status') return {ok: true, running: true, jobs: {}};
    if (name === 'get_config') return new Promise(resolve => { resolveStaleGetConfig = resolve; });
    return [];
  });
  context._sslCertCfgSaveVersion = 1;
  context._opsmonSavingCount = 0;
  context._sslCertCfgSaving = false;
  context._sslCertReplaceEditor = null;
  context._cfgDirty = false;
  context._opsmonView = 'ssl';
  context._opsmonSslSub = 'cert';
  context._sslCertSortMode = '';
  context.CFG.ops_monitor = {
    ssl: {domains: []},
    ssl_cert: {replace_jobs: [{id: 'rj_new', name: '预发环境证书替换'}]},
  };
  context.document = {
    getElementById: id => id === 'page-opsmon' ? {classList: {contains: cls => cls === 'active'}} : null,
  };
  context.opsmonRenderBalance = () => {};
  context.opsmonRenderSslTable = () => {};
  context.opsmonRenderDigest = () => {};
  context.opsmonRenderAutoChips = () => {};
  context.sslCertRenderRunPage = () => { certBoardRendered += 1; };
  vm.runInContext(declared(app, 'opsmonMergeSslRuntime'), context);
  vm.runInContext(declared(app, 'opsmonTakeServerSnapshot'), context);

  const poll = context.workspaceRefreshRuntime(true);
  // Simulate user saving a replacement task while the earlier get_config was in flight:
  context._sslCertCfgSaveVersion = 2;
  resolveStaleGetConfig(staleServerConfig);
  await poll;

  assert.equal(context.CFG.ops_monitor.ssl_cert.replace_jobs.length, 1);
  assert.equal(context.CFG.ops_monitor.ssl_cert.replace_jobs[0].id, 'rj_new');
  assert.equal(certBoardRendered, 1);
});

test('SSL cert file classifier sorts certificate chains and private keys first and auto-matches mappings', () => {
  const escH = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  const ctx = vm.createContext({escH});
  for (const fn of ['sslCertClassifyFile', 'sslCertSortFiles', 'sslCertSuggestLocalFile', 'sslCertFileSelectHtml']) {
    vm.runInContext(declared(app, fn), ctx);
  }
  const raw = ['qamsong.com.conf', 'qamsong.com.csr', 'ca.cer', 'qamsong.com.key', 'qamsong.com.cer', 'fullchain.cer'];
  const sorted = Array.from(ctx.sslCertSortFiles(raw));
  assert.deepEqual(sorted.slice(0, 4), ['fullchain.cer', 'qamsong.com.key', 'qamsong.com.cer', 'ca.cer']);
  assert.equal(ctx.sslCertSuggestLocalFile(raw, '/etc/nginx/ssl/fullchain.pem', 0), 'fullchain.cer');
  assert.equal(ctx.sslCertSuggestLocalFile(raw, '/etc/nginx/ssl/privkey.pem', 1), 'qamsong.com.key');
  const selectHtml = ctx.sslCertFileSelectHtml(raw, 'fullchain.cer', '选择源文件');
  assert.match(selectHtml, /value="fullchain\.cer" selected>fullchain\.cer（证书链）/);
  assert.match(selectHtml, /value="qamsong\.com\.key" >qamsong\.com\.key（私钥）/);
});

test('SSL cert replace board renders file mapping pill, target machine and single-line expiry badge', () => {
  const tb = {innerHTML: ''}, cnt = {textContent: ''};
  const escH = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  const ctx = vm.createContext({
    escH,
    _sslCertSortMode: '',
    document: {getElementById: id => id === 'sslcert-replace-tb' ? tb : (id === 'sslcert-replace-cnt' ? cnt : null)},
    getAllMachines: () => [{id: 'm_cn_pre', region: 'CN', role: '预发中国', ip: '10.0.0.2'}],
    ensureOpsMonitorCfg: () => ({
      ssl_cert: {
        issue_history: [{id: 'ih_1', name: '预发环境证书', ok: true, cleaned: false, local_dir: 'bin/cache/ssl_issued/qamsong.com'}],
        replace_jobs: [{
          id: 'rj_1',
          name: '预发环境证书替换',
          issue_hist_id: 'ih_1',
          source_dir: 'bin/cache/ssl_issued/qamsong.com',
          check_domain: 'pre-apis-cn-hangzhou.qamsong.com',
          check_port: 443,
          mappings: [
            {local: 'fullchain.cer', remote: '/etc/nginx/ssl/fullchain.pem'},
            {local: 'qamsong.com.key', remote: '/etc/nginx/ssl/privkey.pem'},
          ],
          targets: [{region: 'CN', machine_id: 'm_cn_pre', role: '预发中国'}],
          restart_nginx: true,
          emqx_refresh: {service: 'mqtt_emqx'},
          post_https: {url: 'https://ops.example.invalid/refresh'},
          expiry: {checked_at: '2026-11-25 14:20:00', ok: true, expire_at_ms: Date.now()+89*86400000+60000},
        }],
      },
    }),
    fmtCn: date => date.toISOString(),
  });
  for (const fn of ['sslCertNormPathKey', 'sslCertResolveReplaceSource', 'sslCertReplaceCheckSig', 'sslCertIsFileVerified', 'sslCertFileCheckBadgeHtml', 'sslCertMapSummaryHtml', 'sslCertExpiryTimestamp', 'sslCertExpiryCountdown', 'sslCertExpiryCellHtml', 'sslCertRenderReplaceJobs']) {
    vm.runInContext(declared(app, fn), ctx);
  }
  ctx.sslCertRenderReplaceJobs();
  assert.equal(cnt.textContent, '1');
  assert.match(tb.innerHTML, /预发环境证书替换/);
  assert.match(tb.innerHTML, /2 项 · fullchain\.cer 等/);
  assert.match(tb.innerHTML, />待检测</);
  assert.match(tb.innerHTML, />检测<\/button>/);
  assert.match(tb.innerHTML, /sslcert-btn-locked[^\n]* disabled>替换/);
  assert.match(tb.innerHTML, /popover>\s*<button[^\n]*>测有效期<\/button>/);
  assert.match(tb.innerHTML, /CN \/ 预发中国/);
  assert.match(tb.innerHTML, /剩余 89 天/);
  assert.match(tb.innerHTML, />重载 Nginx<.*>调用 HTTPS</);
  assert.match(tb.innerHTML, />刷新 EMQX · Swarm</);
  assert.doesNotMatch(tb.innerHTML, /<div class="xs tc3"/);
});

test('SSL cert issues remove enable checkboxes and same-domain cert dirs show independent folders and bindings', () => {
  const issuesTb = {innerHTML: ''}, histTb = {innerHTML: ''}, cnt1 = {textContent: ''}, cnt2 = {textContent: ''};
  const escH = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  let startedDraft = null;
  const cfg = {
    ssl_cert: {
      issues: [
        {id: 'iss_prod', name: '生产环境证书', enabled: false, dns_api: 'dns_ali', domains: ['qamsong.com', '*.qamsong.com'], keylength: 'ec-256', last_issued_at: '2026-11-25 15:10:00'},
        {id: 'iss_pre', name: '预发环境证书', enabled: true, dns_api: 'dns_ali', domains: ['qamsong.com', '*.qamsong.com'], keylength: 'ec-256', last_issued_at: '2026-11-25 14:06:16'},
      ],
      issue_history: [
        {id: 'ih_prod', at: '2026-11-25 15:10:00', name: '生产环境证书', domains: ['qamsong.com', '*.qamsong.com'], ok: true, cleaned: false, source: 'auto', synced_count: 7, local_dir: 'bin/cache/ssl_issued/qamsong.com_20261125_151000_a1b2'},
        {id: 'ih_pre', at: '2026-11-25 14:06:16', name: '预发环境证书', domains: ['qamsong.com', '*.qamsong.com'], ok: true, cleaned: false, source: 'auto', synced_count: 7, local_dir: 'bin/cache/ssl_issued/qamsong.com'},
      ],
      replace_jobs: [
        {id: 'rj_pre', name: '预发环境证书替换', issue_hist_id: 'ih_pre'},
      ],
    },
  };
  // Reverse history order so bound ih_pre is first, verifying QuickAdd picks unbound ih_prod!
  cfg.ssl_cert.issue_history.reverse();
  const ctx = vm.createContext({
    escH,
    Date,
    _sslCertSortMode: '',
    sslCertBusyGuard: () => false,
    sslCertSortGuard: () => false,
    sslCertStartReplaceEditor: (draft) => { startedDraft = draft; },
    document: {
      getElementById: id => ({
        'sslcert-issues-tb': issuesTb,
        'sslcert-issues-cnt': cnt1,
        'sslcert-issue-hist-tb': histTb,
        'sslcert-hist-cnt': cnt2,
      }[id] || null),
    },
    ensureOpsMonitorCfg: () => cfg,
  });
  for (const fn of ['sslCertDomChipsHtml', 'sslCertDirLeaf', 'sslCertReplaceSourceLabel', 'sslCertBoundJobsForHist', 'sslCertUsableIssueHist', 'sslCertRenderIssues', 'sslCertRenderIssueHist', 'sslCertQuickAddReplace']) {
    vm.runInContext(declared(app, fn), ctx);
  }
  ctx.sslCertRenderIssues();
  ctx.sslCertRenderIssueHist();
  ctx.sslCertQuickAddReplace();

  assert.doesNotMatch(issuesTb.innerHTML, /type="checkbox"|sslCertToggleIssue/);
  assert.match(histTb.innerHTML, /qamsong\.com_20261125_151000_a1b2/);
  assert.match(histTb.innerHTML, /已绑定 1 项/);
  assert.match(histTb.innerHTML, /未绑定/);
  const prod = cfg.ssl_cert.issue_history.find(row => row.id === 'ih_prod');
  assert.equal(ctx.sslCertReplaceSourceLabel(prod),
    '生产环境证书 · qamsong.com、*.qamsong.com · 2026-11-25 15:10:00');
  assert.equal(ctx.sslCertReplaceSourceLabel({local_dir: 'bin/cache/ssl_issued/history'}), '未命名证书');
  assert.equal(startedDraft.issue_hist_id, 'ih_prod');
  assert.equal(startedDraft.name, '生产环境证书替换');
});

test('EMQX template uses the existing Swarm mount and waits for explicit targets', () => {
  let draft;
  const ctx = vm.createContext({
    sslCertBusyGuard: () => false,
    sslCertSortGuard: () => false,
    sslCertUsableIssueHist: () => [{id: 'unrelated', domains: ['wrong.example.invalid']}],
    sslCertStartReplaceEditor: job => { draft = job; },
  });
  vm.runInContext(declared(app, 'sslCertQuickAddReplace'), ctx);
  ctx.sslCertQuickAddReplace('', true);
  assert.equal(draft.check_port, 8883);
  assert.equal(draft.restart_nginx, false);
  assert.equal(draft.issue_hist_id, '');
  assert.equal(draft.emqx_refresh.runtime, 'docker');
  assert.equal(draft.emqx_refresh.service, '');
  assert.equal(draft.emqx_refresh.container_dir, '/opt/emqx/data/mqtt-tls');
  assert.deepEqual(Array.from(draft.emqx_refresh.verify_ports), [8883, 8884]);
  assert.deepEqual(Array.from(draft.mappings, map => map.remote), [
    '/cloud/docker/emqx5.8.6/data/mqtt-tls/current/fullchain.pem',
    '/cloud/docker/emqx5.8.6/data/mqtt-tls/current/privkey.pem',
  ]);
});

test('EMQX detection fills the matching task without overwriting manual settings or applying stale results', async () => {
  const fields = Object.fromEntries([
    'emqx-service', 'emqx-dir', 'emqx-runtime', 'detect-status', 'target', 'emqx', 'emqx-wrap',
    'nginx', 'nginx-cmd-wrap',
  ].map(name => [name, {value: '', checked: false, hidden: true}]));
  fields.target.value = 'manager';
  fields.nginx.checked = true;
  const editor = {
    user: 'alice', isNew: true, detectRequest: 0,
    job: {mappings: [
      {remote: '/host/tls/current/fullchain.pem'}, {remote: '/host/tls/current/privkey.pem'},
    ]},
  };
  const replies = [];
  const ctx = vm.createContext({
    _sslCertReplaceEditor: editor,
    getActiveUserId: () => 'alice',
    getMchById: id => ({id, region: 'CN', role: 'manager'}),
    sslCertSessionsForMachines: () => '{}',
    sslCertApi: (...args) => new Promise(resolve => replies.push({resolve, args})),
  });
  for (const fn of ['sslCertSyncEmqxRuntime', 'sslCertEmqxRemotePaths', 'sslCertDetectReplaceEmqx']) {
    vm.runInContext(declared(app, fn), ctx);
  }
  const box = {querySelector: selector => fields[selector.replace('#sslcert-one-', '')]};
  const first = ctx.sslCertDetectReplaceEmqx(editor, box);
  fields.target.value = 'manager-2';
  const second = ctx.sslCertDetectReplaceEmqx(editor, box);
  replies[1].resolve({ok: true, runtime: 'docker', service: 'prod_emqx', container_dir: '/opt/emqx/data/tls'});
  await second;
  replies[0].resolve({ok: true, runtime: 'swarm', service: 'old_emqx', container_dir: '/wrong'});
  await first;
  assert.equal(replies[1].args[1].machine_id, 'manager-2');
  assert.equal(fields['emqx-runtime'].value, 'docker');
  assert.equal(fields['emqx-service'].value, 'prod_emqx');
  assert.equal(fields['emqx-dir'].value, '/opt/emqx/data/tls');
  assert.equal(fields.emqx.checked, true);
  assert.equal(fields.nginx.checked, false);
  editor.emqxManual = true;
  fields['emqx-service'].value = 'manual_emqx';
  await ctx.sslCertDetectReplaceEmqx(editor, box);
  assert.equal(replies.length, 2);
  assert.equal(fields['emqx-service'].value, 'manual_emqx');
});

test('SSL cert re-issue replaces existing directory in-place and replace execution requires file verification', async () => {
  const escH = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  const replaceTb = {innerHTML: ''}, replaceCnt = {textContent: ''};
  const toasts = [];
  const apiCalls = [];
  const persisted = [];
  let listDirectory;
  let diskFiles = [{name: 'fullchain.cer', is_dir: false, size: 2048}]; // missing key initially
  const cfg = {
    ssl_cert: {
      issues: [
        {id: 'iss_prod', name: '生产环境证书', domains: ['qamsong.com', '*.qamsong.com']},
        {id: 'iss_pre', name: '预发环境证书', domains: ['qamsong.com', '*.qamsong.com']},
      ],
      issue_history: [],
      replace_jobs: [],
    },
  };
  const ctx = vm.createContext({
    escH,
    Date,
    Math,
    Map,
    JSON,
    Number,
    String,
    Boolean,
    Array,
    _sslCertSortMode: '',
    _sslCertReplaceFileCache: new Map(),
    _opsmonSavingCount: 0,
    _sslCertCfgSaveVersion: 0,
    CFG: {ops_monitor: cfg},
    opsmonNormNotify: () => ({}),
    opsmonNormAuto: (_, defaults) => defaults,
    opsmonNormSslAlertRules: () => [],
    opsmonTemplateLibrary: () => [],
    _sslCertCfgSaveVersion: 0,
    monitorAlertNormGroups: () => [],
    monitorAlertNormTemplates: () => [],
    opsmonNowStr: () => '2026-11-25 16:00:00',
    persistCfg: async () => {
      persisted.push(JSON.parse(JSON.stringify(cfg.ssl_cert.replace_jobs)));
      return {ok: true};
    },
    sslCertRenderRunPage: () => { ctx.sslCertRenderReplaceJobs(); },
    sslCertBusyGuard: () => false,
    sslCertSortGuard: () => false,
    sslCertBusyShow: () => {},
    sslCertBusyUpdate: () => {},
    sslCertBusyHide: () => {},
    sslCertLog: () => {},
    sslCertOpenReplaceOne: () => {},
    sslCertSessionsForMachines: () => ({}),
    sslCertCheckReplaceExpiry: async () => {},
    cdpShortErr: s => String(s || ''),
    getActiveUserId: () => 'u_admin',
    getAllMachines: () => [{id: 'm_cn_prod', region: 'CN', role: '正式中国', ip: '10.0.0.8'}],
    toast: (lv, ttl, msg) => toasts.push({lv, ttl, msg}),
    sslCertApi: async (method, arg1) => {
      apiCalls.push({method, arg1});
      if (method === 'ssl_cert_list_dir') {
        if (listDirectory) return listDirectory();
        return {ok: true, path: arg1, items: diskFiles};
      }
      if (method === 'ssl_cert_replace') {
        return {ok: true, source_dir: 'bin/cache/ssl_issued/qamsong.com_iss_prod', results: [{ok: true, region: 'CN', machine_id: 'm_cn_prod', uploads: []}]};
      }
      return {ok: true};
    },
    document: {
      getElementById: id => ({
        'sslcert-replace-tb': replaceTb,
        'sslcert-replace-cnt': replaceCnt,
      }[id] || null),
    },
  });
  for (const fn of [
    'ensureOpsMonitorCfg', 'sslCertNormCfg', 'opsmonPersist',
    'sslCertNormPathKey', 'sslCertClassifyFile', 'sslCertSortFiles',
    'sslCertResolveReplaceSource', 'sslCertReplaceCheckSig', 'sslCertIsFileVerified',
    'sslCertFileCheckBadgeHtml', 'sslCertMapSummaryHtml', 'sslCertExpiryTimestamp', 'sslCertExpiryCountdown', 'sslCertExpiryCellHtml',
    'sslCertPushIssueHist', 'sslCertVerifyReplaceFiles', 'sslCertVerifyAllReplaceFiles', 'sslCertRenderReplaceJobs', 'sslCertRunReplace',
  ]) {
    vm.runInContext(declared(app, fn), ctx);
  }

  // 1) First force-issue of iss_prod -> creates new directory record
  const firstRes = await ctx.sslCertPushIssueHist({
    ok: true, issue_id: 'iss_prod', name: '生产环境证书', domains: ['qamsong.com', '*.qamsong.com'],
    issued_at: '2026-11-25 15:30:00', local_dir: 'bin/cache/ssl_issued/qamsong.com_iss_prod', synced: ['fullchain.cer', 'qamsong.com.key'],
  }, true);
  assert.equal(firstRes.updatedExisting, false);
  assert.equal(cfg.ssl_cert.issue_history.length, 1);
  const prodHistId = cfg.ssl_cert.issue_history[0].id;

  // Bind a replace job to prodHistId
  cfg.ssl_cert.replace_jobs.push({
    id: 'rj_prod',
    name: '生产环境证书替换',
    issue_hist_id: prodHistId,
    source_dir: 'bin/cache/ssl_issued/qamsong.com_iss_prod',
    check_domain: 'apis.qamsong.com',
    check_port: 443,
    mappings: [
      {local: 'fullchain.cer', remote: '/etc/nginx/ssl/fullchain.pem'},
      {local: 'qamsong.com.key', remote: '/etc/nginx/ssl/privkey.pem'},
    ],
    targets: [{region: 'CN', machine_id: 'm_cn_prod', role: '正式中国'}],
    restart_nginx: true,
    file_check: {checked_at: '', ok: false, sig: '', matched: 0, total: 2, missing: [], error: '', reissued_pending: false},
  });

  // 2) Attempting sslCertRunReplace without file check MUST be blocked!
  await ctx.sslCertRunReplace('rj_prod');
  assert.equal(apiCalls.some(c => c.method === 'ssl_cert_replace'), false);
  assert.match(toasts.at(-1).ttl, /未检测源文件，无法执行替换/);

  // 3) Check files when qamsong.com.key is missing -> fails & stays locked
  const failCheck = await ctx.sslCertVerifyReplaceFiles('rj_prod');
  assert.equal(failCheck.ok, false);
  assert.deepEqual([...failCheck.missing], ['qamsong.com.key']);
  assert.match(replaceTb.innerHTML, /文件缺失/);
  await ctx.sslCertRunReplace('rj_prod');
  assert.equal(apiCalls.some(c => c.method === 'ssl_cert_replace'), false);

  // 4) Batch check persists all results and unlocks only the passing task.
  diskFiles = [
    {name: 'fullchain.cer', is_dir: false, size: 2048},
    {name: 'qamsong.com.key', is_dir: false, size: 320},
  ];
  const otherJob = {...cfg.ssl_cert.replace_jobs[0], id: 'rj_missing', mappings: [{local: 'missing.cer', remote: '/etc/nginx/ssl/missing.pem'}]};
  cfg.ssl_cert.replace_jobs.push(otherJob);
  const beforeBatch = persisted.length;
  await ctx.sslCertVerifyAllReplaceFiles();
  assert.equal(persisted.length, beforeBatch + 1);
  assert.deepEqual(persisted.at(-1).map(row => row.file_check.ok), [true, false]);
  assert.equal(ctx.sslCertIsFileVerified(cfg.ssl_cert.replace_jobs[0]), true);
  assert.match(replaceTb.innerHTML, /可替换 \(2\/2\)/);
  assert.equal((replaceTb.innerHTML.match(/sslcert-btn-locked/g)||[]).length, 1);
  assert.match(toasts.at(-1).ttl, /通过 1 项 · 未通过 1 项/);
  cfg.ssl_cert.replace_jobs.pop();

  await ctx.sslCertRunReplace('rj_prod');
  assert.equal(apiCalls.filter(c => c.method === 'ssl_cert_replace').length, 1);
  assert.equal(persisted.at(-1)[0].last_replace_ok, true);

  // 5) Re-force-issue of iss_prod -> updates SAME ih_... & local_dir in-place, and locks rj_prod back to 重签待检!
  const secondRes = await ctx.sslCertPushIssueHist({
    ok: true, issue_id: 'iss_prod', name: '生产环境证书', domains: ['qamsong.com', '*.qamsong.com'],
    issued_at: '2026-11-25 16:05:00', local_dir: 'bin/cache/ssl_issued/qamsong.com_iss_prod', synced: ['fullchain.cer', 'qamsong.com.key'],
  }, true);
  assert.equal(secondRes.updatedExisting, true);
  assert.equal(secondRes.affectedJobs, 1);
  assert.equal(cfg.ssl_cert.issue_history.length, 1);
  assert.equal(cfg.ssl_cert.issue_history[0].id, prodHistId);
  assert.equal(cfg.ssl_cert.issue_history[0].local_dir, 'bin/cache/ssl_issued/qamsong.com_iss_prod');
  assert.equal(ctx.sslCertIsFileVerified(cfg.ssl_cert.replace_jobs[0]), false);
  assert.match(replaceTb.innerHTML, /重签待检/);
  assert.match(replaceTb.innerHTML, /sslcert-btn-locked/);

  // Blocked again until user clicks 检测文件 after re-issuance!
  await ctx.sslCertRunReplace('rj_prod');
  assert.equal(apiCalls.filter(c => c.method === 'ssl_cert_replace').length, 1);

  // Click 检测文件 again -> unlocked & executes!
  await ctx.sslCertVerifyReplaceFiles('rj_prod');
  await ctx.sslCertRunReplace('rj_prod');
  assert.equal(apiCalls.filter(c => c.method === 'ssl_cert_replace').length, 2);

  // 6) Different config (iss_pre, same domain) -> creates a brand new directory entry without touching iss_prod!
  const preRes = await ctx.sslCertPushIssueHist({
    ok: true, issue_id: 'iss_pre', name: '预发环境证书', domains: ['qamsong.com', '*.qamsong.com'],
    issued_at: '2026-11-25 16:10:00', local_dir: 'bin/cache/ssl_issued/qamsong.com_iss_pre', synced: ['fullchain.cer', 'qamsong.com.key'],
  }, true);
  assert.equal(preRes.updatedExisting, false);
  assert.equal(cfg.ssl_cert.issue_history.length, 2);

  // An in-flight result from a different source mapping cannot unlock the edited job.
  let completeLookup;
  listDirectory = () => new Promise(resolve => { completeLookup = resolve; });
  const pending = ctx.sslCertVerifyReplaceFiles('rj_prod');
  ctx.ensureOpsMonitorCfg().ssl_cert.replace_jobs[0].mappings[0].local = 'changed.cer';
  completeLookup({ok: true, items: diskFiles});
  assert.equal(await pending, null);
  assert.equal(ctx.sslCertIsFileVerified(cfg.ssl_cert.replace_jobs[0]), false);
});

