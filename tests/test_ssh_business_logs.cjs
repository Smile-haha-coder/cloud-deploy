'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'frontend/business_logs.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'frontend/index.html'), 'utf8');

function fixture() {
  const elements = new Map(), requests = [], writes = [], timers = new Map(), intervals = new Map(), resizes = [], downloads = [];
  let timerId = 0;
  let now = 0;
  function element(id) {
    if (!elements.has(id)) {
      const styles = new Map();
      elements.set(id, {
        id, value: '', options: [], dataset: {}, attrs: {}, textContent: '', replacements: 0, hidden: true,
        classList: {toggle() {}, add() {}, remove() {}, contains: name => name === 'active'},
        style: {setProperty: (name, value) => styles.set(name, value),
          removeProperty: name => styles.delete(name), getPropertyValue: name => styles.get(name)},
        focus() {}, setAttribute(name, value) {this.attrs[name] = value;}, reset() {},
        setPointerCapture(id) {this.pointer = id;}, hasPointerCapture(id) {return this.pointer === id;},
        releasePointerCapture() {this.pointer = null;},
        append(item) {this.options.push(item);},
        replaceChildren(...children) {
          this.options = children.flatMap(item => item.items || [item]);
          this.value = this.options[0]?.value || '';
          this.replacements++;
        },
      });
    }
    return elements.get(id);
  }
  function Option(label, value) {
    this.label = label;
    this.value = value;
    this.cloneNode = () => new Option(label, value);
  }
  element('business-log-range').options = [new Option('1h', '1h')];
  element('mon-business-log-open').textContent = '日志';
  const divider = element('mon-business-log-divider');
  divider.parentElement = {clientWidth: 1100};
  Object.defineProperty(divider, 'offsetWidth', {get: () => divider.hidden ? 0 : 10});
  const panel = element('mon-business-log-panel');
  panel.getBoundingClientRect = () => ({width: Number.parseFloat(panel.style.getPropertyValue('--mon-log-width')) * 11 || 330});
  const tab = id => ({id, hostId: 'same-host', connected: true});
  const context = vm.createContext({
    monTabs: {a: tab('a'), b: tab('b')}, monActiveTabId: 'a', Option,
    document: {hidden: false, addEventListener() {}, getElementById: element,
      createElement: () => ({setAttribute(){}, append(...items) {this.items = items;}})},
    getComputedStyle: () => ({getPropertyValue: () => '260px'}),
    setTimeout(callback, delay) {timers.set(++timerId, {callback, delay}); return timerId;},
    clearTimeout(id) {timers.delete(id);},
    setInterval(callback) {intervals.set(++timerId, callback); return timerId;},
    clearInterval(id) {intervals.delete(id);},
    performance: {now: () => now}, AbortController,
    getActiveUserId: () => 'user', canAct: () => true, cdpShortErr: error => error.message,
    cdpApiCall(...args) {return new Promise((resolve, reject) => requests.push({args, resolve, reject}));},
    cdpApiRequest(name, args, signal, onBatch) {
      return new Promise((resolve, reject) => requests.push({args: [name, ...args], signal, onBatch, resolve, reject}));
    },
    monTermWrite(...args) {writes.push(args);},
    monQueueTermResize(...args) {resizes.push(args);},
    dlFile(...args) {downloads.push(args);},
  });
  vm.runInContext(source, context);
  const field = name => element('mon-business-log-' + name);
  field('history').showModal = function(){this.open=true;};
  field('history').close = function(){this.open=false;context.businessLogHistoryClosed();};
  const set = (name, value) => {
    const target = field(name);
    target.value = value;
    context.businessLogTerminalRemember({target});
  };
  const switchTab = id => {
    context.monActiveTabId = id;
    context.businessLogTerminalSync();
  };
  const answer = async data => {
    requests.at(-1).resolve({ok: true, ...data});
    await new Promise(setImmediate);
  };
  function advance(milliseconds) {now += milliseconds; for (const callback of intervals.values()) callback();}
  return {context, field, set, switchTab, answer, requests, writes, tab, timers, intervals, advance, resizes, downloads};
}

test('query stays docked and restores the correct SSH card after switching', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  f.set('keyword', 'first-card');
  const pending = c.businessLogTerminalRun({preventDefault() {}});
  assert.equal(f.field('panel').hidden, false);
  assert.equal(f.field('board').hidden, false);
  assert.equal(f.field('board-state').textContent, '查询中');
  assert.equal(f.field('board-target').textContent, 'api');
  assert.match(f.field('board-conditions').textContent, /first-card/);
  assert.equal(f.field('run').disabled, true);
  assert.equal(f.requests.at(-1).args[1], 'a');
  const request = f.requests.at(-1);

  f.switchTab('b');
  assert.equal(f.field('panel').hidden, true);
  assert.equal(f.field('board').hidden, true);
  c.businessLogTerminalOpen();
  await f.answer({services: ['console']});
  f.set('keyword', 'second-card');
  request.resolve({ok: true, service: 'api', entries: [{text: 'first-card result'}], matched: 1});
  await pending;
  assert.equal(f.field('service').value, 'console');
  assert.equal(f.field('keyword').value, 'second-card');
  assert.ok(f.writes.some(([id, text]) => id === 'a' && text.includes('result')));
  assert.ok(f.writes.every(([id]) => id === 'a'));

  f.switchTab('a');
  assert.equal(f.field('panel').hidden, false);
  assert.equal(f.field('keyword').value, 'first-card');
  assert.equal(f.field('board-state').textContent, '查询完成');
  assert.equal(f.field('board-matched').textContent, '1 条');
  assert.equal(f.field('board-total').textContent, '/ 1 条');
  c.businessLogTerminalClose();
  assert.equal(f.field('board').hidden, false);
  c.businessLogTerminalOpen();
  await f.answer({services:['api']});
  const closing = c.businessLogTerminalRun({preventDefault() {}});
  c.businessLogTerminalForget(c.monTabs.a);
  delete c.monTabs.a;
  await f.answer({service: 'api', entries: [{text: 'closed card result'}], matched: 1});
  await closing;
  assert.ok(f.writes.every(([, text]) => !text.includes('closed card result')));
  c.monTabs.newCard = f.tab('newCard');
  f.switchTab('newCard');
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  assert.equal(f.field('keyword').value, '');
});

test('refresh keeps identical options and preserves an existing selection on a list change', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services: ['api'], containers: ['worker']});
  f.set('service', 'api');
  const select = f.field('service');
  const replacements = select.replacements;
  void c.businessLogTerminalRefresh();
  assert.equal(select.disabled, false);
  await f.answer({services: ['api'], containers: ['worker']});
  assert.equal(select.replacements, replacements);
  void c.businessLogTerminalRefresh();
  f.set('service', 'docker:worker');
  await f.answer({services: ['api', 'console'], containers: ['worker']});
  assert.equal(select.value, 'docker:worker');
  const failed = c.businessLogTerminalRefresh();
  f.requests.at(-1).reject(new Error('network error'));
  await failed;
  assert.equal(select.value, 'docker:worker');
  assert.match(f.field('catalog-status').textContent, /已保留上次列表/);
  void c.businessLogTerminalRefresh();
  await f.answer({services: ['api']});
  assert.equal(select.value, '');
  assert.match(f.field('catalog-status').textContent, /请重新选择/);
});

test('file catalog keeps its own filters and does not discard dates after a partial scan', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalOpen(true);
  await f.answer({services: ['api'], dates: {api: ['2026-12-03', '2026-12-04']}});
  assert.equal(f.field('start').value, '2026-12-04');
  f.set('start', '2026-12-03');
  f.set('keyword', 'file error');
  void c.businessLogTerminalRefresh();
  await f.answer({services: [], dates: {}, timed_out: true});
  assert.equal(f.field('start').value, '2026-12-03');
  c.businessLogTerminalOpen(false);
  await f.answer({services: ['console']});
  assert.equal(f.field('keyword').value, '');
  c.businessLogTerminalClose();
  c.businessLogTerminalOpen(true);
  await f.answer({services: ['api'], dates: {api: ['2026-12-04']}});
  assert.equal(f.field('keyword').value, 'file error');
  assert.equal(f.field('start').value, '');
  assert.equal(f.field('run').disabled, true);
});

test('reconnecting the same card retains its filters and ignores a stale refresh', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  f.set('keyword', 'connection error');
  const stale = c.businessLogTerminalRefresh();
  const oldRequest = f.requests.at(-1);
  c.monTabs.a.connected = false;
  c.businessLogTerminalDisconnected(c.monTabs.a);
  c.businessLogTerminalSync();
  assert.equal(f.field('run').disabled, true);
  assert.equal(f.field('panel').hidden, false);
  c.monTabs.a.connected = true;
  c.businessLogTerminalSync();
  await f.answer({services: ['api', 'console']});
  oldRequest.resolve({ok: true, services: ['old-service']});
  await stale;
  assert.equal(f.field('keyword').value, 'connection error');
  assert.equal(f.field('service').value, 'api');
  assert.equal(f.field('run').disabled, false);
});

test('collapse and expand restore each card width and the splitter keeps both panes usable', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalToggle();
  await f.answer({services: ['api']});
  assert.equal(f.field('open').hidden, false);
  assert.equal(f.field('open').textContent, '日志');
  assert.equal(f.field('open').attrs['aria-expanded'], 'true');
  const divider = f.field('divider'), panel = f.field('panel');
  const event = {button: 0, pointerId: 7, currentTarget: divider, preventDefault() {}};
  c.businessLogTerminalResizeStart({...event, clientX: 760});
  c.businessLogTerminalResizeMove({...event, clientX: 580});
  c.businessLogTerminalResizeStop();
  const saved = panel.style.getPropertyValue('--mon-log-width');
  assert.equal(Math.round(panel.getBoundingClientRect().width), 510);
  assert.equal(divider.attrs['aria-valuenow'], '46');
  assert.equal(divider.pointer, null);
  assert.equal(f.resizes.at(-1)[0], 'a');

  c.businessLogTerminalToggle();
  assert.equal(panel.hidden, true);
  assert.equal(divider.hidden, true);
  assert.equal(f.field('open').textContent, '日志');
  assert.equal(f.field('open').attrs['aria-expanded'], 'false');
  c.businessLogTerminalToggle();
  await f.answer({services: ['api']});
  assert.equal(panel.hidden, false);
  assert.equal(panel.style.getPropertyValue('--mon-log-width'), saved);

  f.switchTab('b');
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  assert.equal(panel.style.getPropertyValue('--mon-log-width'), undefined);
  c.businessLogTerminalResizeKey({...event, key: 'End'});
  assert.equal(Math.round(panel.getBoundingClientRect().width), 830);
  c.businessLogTerminalResizeKey({...event, key: 'Home'});
  assert.equal(Math.round(panel.getBoundingClientRect().width), 260);
  c.businessLogTerminalResizeDefault();
  assert.equal(panel.style.getPropertyValue('--mon-log-width'), undefined);
  f.switchTab('a');
  assert.equal(panel.style.getPropertyValue('--mon-log-width'), saved);
});

test('the visible SSH service panel refreshes directly and pauses while hidden', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  const [[id, timer]] = f.timers;
  assert.equal(timer.delay, 10000);
  f.timers.delete(id);
  const poll = timer.callback();
  assert.deepEqual(f.requests.at(-1).args, ['get_terminal_business_log_services', 'a', 'user']);
  await f.answer({services: ['api', 'console']});
  await poll;
  assert.equal(f.field('service').value, 'api');
  assert.equal(f.timers.size, 1);
  c.document.hidden = true;
  c.businessLogTerminalScheduleRefresh();
  assert.equal(f.timers.size, 0);
  c.document.hidden = false;
  c.businessLogTerminalScheduleRefresh();
  assert.equal(f.timers.size, 1);
  c.businessLogTerminalToggle();
  assert.equal(f.timers.size, 0);
  c.businessLogTerminalOpen(true);
  await f.answer({services: [], dates: {}});
  assert.equal(f.timers.size, 0);
});

test('SSH resource refresh bypasses cached samples while node monitoring keeps its own reader', async () => {
  const start = html.indexOf('async function monRtRefresh(');
  const end = html.indexOf('async function monRtRefreshAll(', start);
  const calls = [];
  const ok = {ok: true, stats: {}};
  const context = vm.createContext({
    monRtState: {fetching: {}, err: {}, ts: {}}, monRtPollActive: () => true,
    monRtCurTabId: () => 'a', opsUser: () => 'user', opsLookupTab: () => ({id: 'a', connected: true}),
    monRtIsPage: () => context.nodePage, dkOpsIsPage: () => false, monRtDeployCfg: () => ({extra: 'kept'}),
    HAS_HTTP_BRIDGE: true, monRtRenderAll() {}, monRtApplyStats() {},
    cdpApiCall(...args) {calls.push(args); return Promise.resolve(ok);},
    opsReadTargetStats(...args) {calls.push(['inventory', ...args.slice(0, 4)]); return Promise.resolve(ok);},
  });
  vm.runInContext(html.slice(start, end), context);
  assert.equal(await context.monRtRefresh('overview', false), true);
  assert.equal(await context.monRtRefresh('docker', true), true);
  assert.equal(await context.monRtRefresh('disk_top', false), true);
  context.nodePage = true;
  assert.equal(await context.monRtRefresh('overview', false), true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    ['ssh_node_stats', 'a', 'overview', {extra: 'kept', _ssh_only: true, _live: true}],
    ['ssh_node_stats', 'a', 'docker', {extra: 'kept', _ssh_only: true, _live: true}],
    ['ssh_node_disk_top', 'a', '/', 12, {extra: 'kept'}, true],
    ['inventory', 'a', 'overview', false, false],
  ]);
});

test('the log entry follows file and preset tools in the SSH toolbar', () => {
  const start = html.indexOf('id="mon-terminal-pane"');
  const terminal = html.slice(start, html.indexOf('<!-- /mon-main -->', start));
  assert.match(terminal, /class="mon-terminal-workspace"[\s\S]*<aside[^>]+id="mon-business-log-panel"/);
  assert.match(terminal, /id="mon-help-bar"[\s\S]*<div class="mon-help-tools">\s*<button[^>]+id="mon-fs-help-btn"[^>]*>[^<]*<\/button>\s*<button[^>]+id="mon-preset-help-btn"[^>]*>[^<]*<\/button>\s*<button[^>]+id="mon-business-log-open"[^>]*><span[^>]+data-ws-icon="list"[^>]*><\/span>日志<\/button>/);
  assert.doesNotMatch(terminal, /id="mon-business-log-bar"/);
  assert.equal(terminal.match(/id="mon-business-log-open"/g)?.length, 1);
  assert.equal(html.match(/id="mon-business-log-form"/g)?.length, 1);
  const presets = html.slice(html.indexOf('function monRenderPresetCards('), html.indexOf('function monGetTabPlainText('));
  assert.doesNotMatch(presets, /businessLogTerminalOpen|查询业务日志|文件日志检索/);
  for (const script of html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) new vm.Script(script[1]);
});

test('business keywords split on spaces and both commas while quoted phrases stay whole', () => {
  const {context} = fixture();
  const parse = value => Array.from(context.businessLogFilters({value}, {value: 'all'}).keywords);
  assert.deepEqual(parse(`ERROR retry,worker1，"连接失败，正在重试" 'x, y'\n“内存 告警” ERROR can't`),
    ['ERROR', 'retry', 'worker1', '连接失败，正在重试', 'x, y', '内存 告警', "can't"]);
  assert.deepEqual(parse(`' 前后空格 ' "引号\\"测试"`), [' 前后空格 ', '引号"测试']);
  assert.throws(() => parse('"未结束'), /结束引号/);
  assert.throws(() => parse('"不能\n跨行"'), /同一行/);
  assert.throws(() => parse('a b c d e f g h i'), /最多 8 个/);
});

test('log center passes the chosen result limit to Docker and keeps that many live rows', async () => {
  const f = fixture();
  const c = f.context;
  const field = name => c.document.getElementById('business-log-' + name);
  c.document.getElementById('log-center-business').hidden = false;
  field('region').value = 'CN';
  field('region').selectedOptions = [];
  field('service').value = '["worker1","api"]';
  field('mode').value = 'all';
  field('range').value = '1h';
  field('limit').value = '50';
  c.businessLogSessions = () => [];
  c.businessLogRender = () => {};
  vm.runInContext("businessLogSource='docker'; businessLogWatch={key:businessLogQueryConfig().key,positions:{},matched:0,rows:Array.from({length:50},(_,timestamp)=>({timestamp}))}; this.watchState=businessLogWatch;", c);
  const poll = c.businessLogPoll(c.watchState);
  assert.deepEqual(f.requests.at(-1).args.slice(-3), ['docker', 'worker1', 50]);
  await f.answer({entries: [{timestamp: 50}], nodes: [], matched: 1, positions: {}, limit: 50});
  await poll;
  assert.equal(c.watchState.rows.length, 50);
  assert.equal(c.watchState.rows[0].timestamp, 1);
  assert.equal(c.watchState.rows.at(-1).timestamp, 50);
});

test('Loki renders a timestamp before the original line and opens its untouched source data', () => {
  const row = {timestamp_ns: '1767590100123456789', line: '  ERROR </details><script>\n  continuation', labels: {host: 'worker1'}};
  const result = {entries: [row]};
  const body = {querySelectorAll: () => [], innerHTML: ''};
  const context = vm.createContext({result, document: {getElementById: id => id === 'loki-results' ? body : null}});
  const section = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
  vm.runInContext('const _lokiQueryTerms = ["error"], _lokiLogResult = result;\n' +
    section('function escH(s)', '\n') + '\n' + section('function lokiEscHtml(', 'async function lokiRunQuery(') +
    section('function lokiLocalNeedle(', 'function lokiResetFilters(') + '\nlokiRenderResults(result,3600);', context);
  assert.match(body.innerHTML, /<time[^>]*>[^<]*\.123<\/time>[\s\S]*<mark[^>]*>ERROR<\/mark> &lt;\/details&gt;&lt;script&gt;/);
  assert.match(body.innerHTML, /<details[^>]*data-row="0"[^>]*>[\s\S]*查看源数据/);
  assert.doesNotMatch(body.innerHTML, /<script>/);
  const pre = {textContent: ''};
  context.lokiShowRecordSource({open: true, dataset: {row: '0'}, querySelector: () => pre});
  assert.deepEqual(JSON.parse(pre.textContent), row);
});

test('SSH log watching advances its cursor and continues while its panel is collapsed', async () => {
  const f = fixture();
  const c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({containers: ['api']});
  f.set('keyword', 'error[42]');
  c.businessLogTerminalWatchToggle(true);
  assert.equal(f.field('watch').checked, true);
  assert.equal(f.field('run').disabled, true);
  assert.equal(f.requests.at(-1).args[8], 'docker');
  assert.equal(f.requests.at(-1).args[9].positions, null);
  assert.equal(f.requests.at(-1).args[9].tail, true);
  assert.deepEqual(f.writes, []);
  await f.answer({positions: {'1:2': 50}, entries: [{text: 'initial line'}], matched: 1});
  assert.deepEqual(f.writes, [['a', '\r\ninitial line\r\n']]);

  c.businessLogTerminalToggle();
  assert.equal(f.field('panel').hidden, true);
  const [timerId, timer] = [...f.timers].find(([, entry]) => entry.delay === 2000);
  f.timers.delete(timerId);
  const poll = timer.callback();
  assert.equal(f.requests.at(-1).args[9].positions['1:2'], 50);
  assert.equal(f.requests.at(-1).args[9].tail, false);
  await f.answer({positions: {'1:2': 72}, entries: [{text: 'new ERROR[42]'}], keywords: ['error[42]'], matched: 1});
  await poll;
  assert.deepEqual(f.writes.at(-1), ['a', 'new \x1b[1;38;2;41;29;5;48;2;255;218;120mERROR[42]\x1b[0m\r\n']);

  c.businessLogTerminalToggle();
  await f.answer({containers: ['api']});
  c.businessLogTerminalDownloadCurrent();
  assert.equal(f.downloads[0][0], 'initial line\r\nnew ERROR[42]\r\n');
  c.businessLogTerminalWatchToggle(false);
  assert.equal(f.field('watch').checked, false);
  assert.ok([...f.timers.values()].every(entry => entry.delay !== 2000));
  c.businessLogTerminalWatchToggle(true);
  await f.answer({positions: {'1:2': 72}, entries: [], matched: 0});
  c.businessLogTerminalToggle();
  const [nextId, next] = [...f.timers].find(([, entry]) => entry.delay === 2000);
  f.timers.delete(nextId);
  const late = next.callback();
  c.businessLogTerminalForget(c.monTabs.a);
  delete c.monTabs.a;
  await f.answer({positions: {'1:2': 94}, entries: [{text: 'closed card output'}], matched: 1});
  await late;
  assert.ok(f.writes.every(([, text]) => !text.includes('closed card output')));
  assert.equal(f.timers.size, 0);
});

test('SSH log downloads preserve original output and export all matches with the current filters', async () => {
  const f = fixture(), c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({containers: ['api']});
  f.set('keyword', 'needle');
  const query = c.businessLogTerminalRun({preventDefault() {}});
  await f.answer({service: 'api', entries: [{text: '  needle\n    continuation'}], matched: 1});
  await query;
  const writeCount = f.writes.length;
  c.businessLogTerminalDownloadCurrent();
  assert.equal(f.downloads[0][0], '  needle\r\n    continuation\r\n');
  assert.match(f.downloads[0][1], /-当前结果\.log$/);
  const exportAll = c.businessLogTerminalRun({preventDefault() {}}, true);
  assert.equal(f.requests.at(-1).args[4].keywords[0], 'needle');
  assert.deepEqual(f.requests.at(-1).args.slice(7), [null, 'docker', null, true]);
  await f.answer({entries: [{text: 'older needle'}, {text: 'newer needle'}], matched: 2});
  await exportAll;
  assert.deepEqual(f.writes.length, writeCount);
  assert.equal(f.downloads[1][0], 'older needle\r\nnewer needle\r\n');
  assert.match(f.downloads[1][1], /-全部匹配\.log$/);

  const partial = c.businessLogTerminalRun({preventDefault() {}}, true);
  await f.answer({entries: [{text: 'newer needle'}], matched: 12, output_limited: true});
  await partial;
  assert.match(f.downloads[2][1], /-部分结果\.log$/);
  assert.match(f.field('status').textContent, /部分匹配结果/);
});

test('SSH query supports -C, keeps separate context fields, and prints the result count last', async () => {
  const f = fixture(), c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  f.set('keyword', '"database timeout" -C 10');
  let query = c.businessLogTerminalRun({preventDefault() {}});
  assert.deepEqual(Array.from(f.requests.at(-1).args[11]), [10, 10]);
  assert.deepEqual(Array.from(f.requests.at(-1).args[4].keywords), ['database timeout']);
  await f.answer({service: 'api', entries: [{text: 'context\ndatabase timeout'}], matched: 1, limit: 200});
  await query;
  assert.doesNotMatch(f.writes.map(row=>row[1]).join(''), /─|查询结束|关键词 ·|本次查询条数/);
  assert.equal(f.field('board-matched').textContent, '1 条');
  assert.equal(f.field('board-total').textContent, '/ 1 条');
  f.set('keyword', 'error');
  f.set('context-before', '3');
  f.set('context-after', '7');
  query = c.businessLogTerminalRun({preventDefault() {}});
  assert.deepEqual(Array.from(f.requests.at(-1).args[11]), [3, 7]);
  await f.answer({service: 'api', entries: [], matched: 0, limit: 200});
  await query;
});

test('SSH log clear removes the active screen and scrollback without modifying another terminal', () => {
  const writes = [], active = {term: {write: value => writes.push(value), focus() {}}};
  const other = {term: {write() {assert.fail('another terminal was cleared');}}};
  const buffer = {a: ['old output'], b: ['other output']};
  const context = vm.createContext({monActiveTabId: 'a', monTermInst: {a: active, b: other}, _monOutBuf: buffer,
    monFindState: {matches: ['a']}, monFindHLClear() {}, monFindUpdateStatus() {}});
  assert.match(html, /onclick="monClrActive\(true\)">清屏/);
  const start = html.indexOf('function monClrActive(');
  vm.runInContext(html.slice(start, html.indexOf('\n}', start) + 2) + '\nmonClrActive(true);', context);
  assert.deepEqual(writes, ['\x1b[2J\x1b[3J\x1b[H']);
  assert.deepEqual(buffer, {b: ['other output']});
});

test('SSH query stop aborts the request, clears the timer, and ignores delayed results', async () => {
  const f = fixture(), c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services: ['api']});
  const pending = c.businessLogTerminalRun({preventDefault() {}});
  const request = f.requests.at(-1);
  assert.equal(f.field('query-controls').hidden, false);
  f.advance(3200);
  assert.equal(f.field('board-time').textContent, '3.20 秒');
  c.businessLogTerminalStopQuery();
  assert.equal(request.signal.aborted, true);
  assert.equal(f.field('query-controls').hidden, true);
  assert.equal(f.field('status').textContent, '查询已停止');
  assert.equal(f.intervals.size, 0);
  const next = c.businessLogTerminalRun({preventDefault() {}});
  request.resolve({ok: true, service: 'api', entries: [{text: 'late stopped result'}]});
  await pending;
  assert.equal(f.field('query-controls').hidden, false);
  await f.answer({service: 'api', entries: [], matched: 0});
  await next;
  assert.ok(f.writes.every(([, text]) => !text.includes('late stopped result')));
  assert.equal(f.intervals.size, 0);
});

test('Loki query timer is cleared on stop and a replacement query owns the results', async () => {
  const elements = new Map(), pending = [], timers = new Map(), rendered = [];
  let now = 0, nextTimer = 0;
  const element = id => {
    if (!elements.has(id)) elements.set(id, {textContent: '', hidden: true});
    return elements.get(id);
  };
  const ctx = vm.createContext({document: {getElementById: element}, AbortController, performance: {now: () => now},
    setInterval(fn) {timers.set(++nextTimer, fn); return nextTimer;}, clearInterval(id) {timers.delete(id);},
    lokiBuildQuery: () => ({query: '{service="api"}', terms: []}), getActiveUserId: () => 'user',
    lokiRenderConditionSummary() {}, lokiRenderResults(value) {rendered.push(value);},
    cdpApiRequest(name, args, signal, onBatch) {return new Promise(resolve => pending.push({signal, resolve}));},
    _lokiRunningQuery: null, _lokiLogResult: null, _lokiLogQuery: '', _lokiQueryTerms: [], _lokiLogSeconds: 0});
  const start = html.indexOf('function lokiFinishQuery(');
  vm.runInContext(html.slice(start, html.indexOf('function lokiLocalNeedle(', start)), ctx);
  const first = ctx.lokiRunQuery();
  now = 2300;
  for (const tick of timers.values()) tick();
  assert.equal(element('loki-query-elapsed').textContent, '2 秒');
  ctx.lokiStopQuery();
  assert.equal(pending[0].signal.aborted, true);
  assert.equal(timers.size, 0);
  assert.equal(element('loki-result-summary').textContent, '查询已停止');
  const second = ctx.lokiRunQuery();
  pending[0].resolve({ok: true, marker: 'obsolete'});
  await first;
  assert.equal(element('loki-query-progress').hidden, false);
  pending[1].resolve({ok: true, marker: 'current'});
  await second;
  assert.equal(rendered.length, 1);
  assert.equal(rendered[0].marker, 'current');
  assert.equal(element('loki-query-progress').hidden, true);
  assert.equal(timers.size, 0);
});

test('Loki filter controls follow the source permission instead of log CRUD permissions', () => {
  const role = {perms: ['logs'], actions: {logs: ['log_sources_configured', 'loki']}};
  const ctx = vm.createContext({getActiveRole: () => role, canAccess: menu => menu === 'logs',
    roleDirectPermSet: item => new Set(item.perms), roleEffectivePermSet: item => new Set(item.perms)});
  const start = html.indexOf('const ROLE_ACTIONS=');
  vm.runInContext(html.slice(start, html.indexOf('function ensureActiveUser(', start)), ctx);
  const button = (text, action) => ({textContent: text, hidden: false, dataset: {aclAction: action},
    closest: () => ({id: 'page-logs'}), getAttribute: () => null, setAttribute() {}, removeAttribute() {}});
  const actions = ['lokiAddLabelCondition', 'lokiAddLineCondition', 'lokiResetFilters', 'lokiStopQuery'];
  const markup = html.slice(html.indexOf('id="log-center-application"'), html.indexOf('id="log-center-business"'));
  for (const handler of actions) {
    const match = Array.from(markup.matchAll(/<button\b([^>]*)>([^<]*)<\/button>/g))
      .find(([, attrs]) => attrs.includes(`onclick="${handler}(`));
    assert.ok(match);
    const control = button(match[2], match[1].match(/data-acl-action="([^"]+)"/)?.[1]);
    assert.equal(ctx.aclControlAction(control), 'loki');
    ctx.aclApplyControl(control);
    assert.equal(control.hidden, false);
    role.actions.logs = ['log_sources_configured'];
    ctx.aclApplyControl(control);
    assert.equal(control.hidden, true);
    role.actions.logs.push('loki');
  }
  const destructive = button('删除日志');
  ctx.aclApplyControl(destructive);
  assert.equal(destructive.hidden, true);
});

test('local ranges deduplicate dates and preserve gaps across months', () => {
  const {context:c}=fixture();
  const ranges=c.businessLogRanges(['2026-12-18','2026-11-01','2026-10-31','2026-10-31','2026-12-17']);
  assert.deepEqual(Array.from(ranges,x=>[x.start,x.end]),[['2026-12-17','2026-12-18'],['2026-10-31','2026-11-01']]);
  for(const [range,sec] of Object.entries({'15m':900,'30m':1800,'1h':3600,'3h':10800,'5h':18000,
    '12h':43200,'24h':86400,'3d':259200,'7d':604800}))assert.equal(c.businessLogRecent({range}).recent,sec);
  assert.throws(()=>c.businessLogRecent({range:'relative',amount:31,unit:86400}));
});
test('local file export receives all batches and retains completed records after timeout',async()=>{
  const f=fixture(),c=f.context;
  c.businessLogTerminalToggle();
  await f.answer({services:['app'],dates:{app:['2026-12-18']}});
  f.set('range','24h');
  const download=()=>c.businessLogTerminalRun({preventDefault(){}},true);
  let task=download();
  const first=f.requests.at(-1);
  assert.equal(first.args[12],300);
  first.onBatch({entries:Array.from({length:120},(_,i)=>({text:'line '+i}))});
  first.onBatch({entries:[{text:'last\n  detail'}]});
  assert.match(f.field('status').textContent,/121/);
  await f.answer({entries:[],matched:121});await task;
  assert.match(f.downloads[0][0],/line 119\r\nlast\r\n  detail\r\n$/);
  assert.match(f.downloads[0][1],/全部匹配/);
  f.set('timeout','0');
  await download();
  assert.match(f.field('status').textContent,/下载超时/);
  assert.equal(f.requests.at(-1),first);
  f.set('timeout','600');
  task=download();
  const second=f.requests.at(-1);
  assert.equal(second.args[12],600);
  second.onBatch({entries:[{text:'partial'}]});
  second.reject(new Error('远端查询超时'));await task;
  assert.match(f.downloads[1][1],/部分结果/);
  assert.equal(f.downloads[1][0],'partial\r\n');
  assert.equal(f.writes.length,0);
});

test('local log picker displays mapped directories and sends the exact selected key',async()=>{
  const f=fixture(),c=f.context;
  c.businessLogTerminalToggle();
  const labels={'dns-boss':'dns-boss · 业务日志（cloud-dns）','dns-boss-gc':'dns-boss · GC 日志'};
  await f.answer({services:Object.keys(labels),running:Object.keys(labels),labels,dates:{}});
  assert.deepEqual(f.field('service').options.slice(1).map(o=>o.label),Object.values(labels));
  for(const key of Object.keys(labels)){
    f.set('service',key);
    const pending=c.businessLogTerminalRun({preventDefault(){}});
    assert.equal(f.requests.at(-1).args[2],key);
    await f.answer({entries:[],service:key});await pending;
  }
});

test('local SSH queries start with hidden dates and send only the selected time window', async () => {
  const f=fixture(),c=f.context;
  c.businessLogTerminalToggle();
  await f.answer({services:['app','app'],dates:{app:['2026-12-18']},running:['app'],historical:['app']});
  assert.equal(f.field('service').value,'app');
  assert.equal(f.field('range').value,'15m');
  assert.equal(f.field('date-fields').hidden,true);
  f.set('range','relative');f.set('amount','42');f.set('unit','60');
  const pending=c.businessLogTerminalRun({preventDefault(){}});
  assert.equal(f.requests.at(-1).args[7].recent,2520);
  await f.answer({entries:[],service:'app'});await pending;
});
test('Docker command has no implicit time filters and validates options by target', async () => {
  const f=fixture(),c=f.context;
  c.businessLogTerminalOpen(false);
  await f.answer({docker_targets:[{source:'swarm',name:'qc_app',running:true}]});
  assert.equal(f.field('command').textContent,'docker --host unix:///var/run/docker.sock service logs --tail 100 qc_app');
  const draft={filters:{service:'docker:app',limit:200}, options:[{key:'until',value:'30m'}]};
  assert.match(c.businessLogCommand(draft),/docker.sock logs --tail 200 --until 30m app$/);
  draft.filters.service='qc_app';
  assert.throws(()=>c.businessLogCommand(draft));
  draft.options=[{key:'since',value:'1m;bad'}];
  assert.throws(()=>c.businessLogCommand(draft));
  assert.doesNotMatch(c.businessLogTerminalText({command:'docker logs',entries:[],service:'app'}),/挂载|undefined/);
});
test('Docker follow appends bursts, retries with its cursor and stops only on request',async()=>{
  const f=fixture(),c=f.context;
  c.businessLogTerminalOpen(false);
  await f.answer({docker_targets:[{source:'swarm',name:'qc_dns-boss',running:true}]});
  c.businessLogToggleFollow();
  assert.equal(f.field('run').textContent,'开始监听');
  await c.businessLogTerminalRun({preventDefault(){}});
  assert.equal(f.field('stop-watch').hidden,false);
  const positions={timestamp:'2026-12-22T12:00:01Z',count:1};
  await f.answer({positions,entries:Array.from({length:350},(_,i)=>({text:'log-'+i})),matched:350,truncated:true,watch_more:true});
  assert.match(f.writes.at(-1)[1],/log-349/);
  assert.doesNotMatch(f.field('status').textContent,/上限/);
  c.businessLogTerminalDownloadCurrent();
  assert.equal(f.downloads[0][0].trim().split('\r\n').length,100);
  for(const delay of [500,2000,4000,8000]){
    const [id,timer]=[...f.timers].find(([,t])=>t.delay===delay);
    f.timers.delete(id);
    const pending=timer.callback();
    assert.equal(f.requests.at(-1).args[9].positions.timestamp,positions.timestamp);
    await f.answer(delay===8000?{positions,entries:[{text:'resumed'}],matched:1}:{ok:false,error:'timeout'});
    await pending;
  }
  assert.match(f.writes.at(-1)[1],/resumed/);
  c.businessLogTerminalWatchToggle(false);
  assert.equal(f.field('stop-watch').hidden,true);
  assert.equal(f.field('run').hidden,false);
  assert.ok([...f.timers.values()].every(t=>t.delay!==2000));
});

test('SSH file operations leave other tabs accessible', () => {
  const calls=[],ctx={cdpApiRequest(name){return name},opsWait(label,run){calls.push(label);return run()}};
  vm.runInNewContext(html.slice(html.indexOf('function cdpApiCall('),html.indexOf('async function cdpApiRequest(')),ctx);
  for(const name of ['ssh_fs_home','ssh_fs_list','ssh_fs_write','ssh_fs_read','ssh_fs_xfer_upload','ssh_fs_delete'])assert.equal(ctx.cdpApiCall(name),name);
  ctx.cdpApiCall('ssh_fs_root','id','list');
  ctx.cdpApiCall('ssh_fs_root','id','write');
  assert.equal(calls.length,0);
});

test('SSH streams once, reports real totals and replays isolated history without RPC', async () => {
  const f = fixture(), c = f.context;
  let clears = 0, scrolls = 0, bottoms = 0;
  c.monClrActive = () => clears++;
  c.monTermInst = {a:{term:{write(text, done){f.writes.push(['a',text]);done?.();},scrollToTop(){scrolls++;},scrollToBottom(){bottoms++;}}}};
  c.businessLogTerminalOpen();
  await f.answer({services:['api']});
  const pending = c.businessLogTerminalRun({preventDefault() {}});
  const req = f.requests.at(-1);
  const entries = Array.from({length:100}, (_, i) => ({text:'match-' + i + '!'}));
  req.onBatch({entries:entries.slice(0, 1)});
  assert.match(f.writes.at(-1)[1], /match-0!/);
  req.onBatch({entries:entries.slice(1)});
  f.advance(1250);
  await f.answer({service:'api', entries, matched:675, limit:100});
  await pending;
  const text = f.writes.map(row => row[1]).join('');
  assert.equal(text.match(/match-\d+!/g).length,100);
  assert.doesNotMatch(text,/查询结果|关键词 ·|本次查询条数|─/);
  assert.equal(f.field('board-matched').textContent,'100 条');
  assert.equal(f.field('board-total').textContent,'/ 675 条');
  assert.equal(f.field('board-time').textContent,'1.25 秒');
  assert.equal(scrolls,0);
  assert.ok(bottoms>0);
  assert.equal(clears,1);
  f.switchTab('b');
  assert.equal(f.field('history-count').textContent,'0');
  f.switchTab('a');
  assert.equal(f.field('history-count').textContent,'1');
  const count = f.requests.length;
  c.businessLogHistoryOpen();
  f.field('history-list').options[0].onclick();
  assert.match(f.field('history-text').textContent,/match-99!/);
  assert.equal(scrolls,0);
  assert.ok(bottoms>0);
  c.businessLogHistoryReplay();
  assert.equal(f.field('history').open,false);
  assert.equal(f.requests.length,count);
  assert.equal(scrolls,1);
  assert.match(f.writes.at(-1)[1],/match-99!/);
  const second = c.businessLogTerminalRun({preventDefault() {}});
  await f.answer({service:'api', entries:[], matched:0, matched_partial:true});
  await second;
  assert.equal(clears,2);
  assert.equal(f.field('history-count').textContent,'1');
  assert.equal(f.field('board-state').textContent,'部分结果');
});

test('history retention prunes old results across tabs, persists only minutes and closes on switch', async () => {
  const f = fixture(), c = f.context;
  let now = 1000000;
  c.Date = class extends Date {static now(){return now;}};
  const prefs = new Map();
  c.localStorage = {getItem:k=>prefs.get(k), setItem:(k,v)=>prefs.set(k,v)};
  c.businessLogTerminalOpen();
  await f.answer({services:['api']});
  const pending = c.businessLogTerminalRun({preventDefault() {}});
  await f.answer({service:'api',entries:[{text:'private log'}],matched:1});
  await pending;
  c.businessLogHistoryOpen();
  assert.equal(f.field('unit-history').value,'1440');
  assert.match(f.field('history-text').textContent,/private log/);
  f.field('retention').value='99';
  c.businessLogHistorySave({preventDefault(){}});
  assert.equal(prefs.size,0);
  f.field('unit-history').value='1';
  f.field('retention').value='2';
  c.businessLogHistorySave({preventDefault(){}});
  assert.deepEqual([...prefs.values()],['2']);
  const timer = [...f.timers.values()].find(t=>t.delay===120000);
  now+=120001;
  timer.callback();
  assert.equal(f.field('history-count').textContent,'0');
  assert.equal(f.field('history-text').textContent,'');
  assert.equal(f.field('replay').disabled,true);
  f.switchTab('b');
  assert.equal(f.field('history').open,false);
});

test('console segments preserve UTF-16, complete highlight tokens and final newlines', () => {
  const c = fixture().context, size = 128 * 1024;
  for (const text of ['中'.repeat(size-1)+'🚀end', 'a'.repeat(size-3)+'\x1b[1;30;103m命中\x1b[0m',
                      'b'.repeat(size)+'\n','line\n'.repeat(80000)]) {
    const offsets = Array.from(c.businessLogConsoleOffsets(text));
    const pages = offsets.map((start,i)=>text.slice(start,offsets[i+1]));
    assert.equal(pages.join(''),text);
    assert.ok(pages.every(page=>page.length && page.length<=size));
    assert.ok(pages.every(page=>!/^[\uDC00-\uDFFF]|\x1b[^\x1bm]*$/.test(page)));
  }
});

test('SSH terminal styles preserve highlights and keep empty lookups out of history', async () => {
  const f = fixture(), c = f.context;
  c.businessLogTerminalOpen();
  await f.answer({services:['api']});
  const run = () => c.businessLogTerminalRun({preventDefault() {}});
  const empty = run();
  await f.answer({service:'api',entries:[],matched:0});
  await empty;
  assert.equal(f.field('history-count').textContent,'0');
  c.businessLogTerminalWatchToggle(true);
  await f.answer({entries:[],matched:0,positions:{}});
  c.businessLogTerminalWatchToggle(false);
  assert.equal(f.field('history-count').textContent,'0');
  f.set('keyword','"read timeout" ERROR -C 2');
  const pending = run();
  f.set('keyword','changed');
  const entries = [{text:'2026-12-21 10:30:01.022 WARN ERROR read timeout'}];
  f.requests.at(-1).onBatch({entries});
  const chunk = f.writes.at(-1)[1];
  assert.match(chunk,/\x1b\[38;2;135;162;185m2026/);
  assert.match(chunk,/\x1b\[38;2;255;204;120mWARN/);
  assert.match(chunk,/\x1b\[1;38;2;41;29;5;48;2;255;218;120mERROR\x1b\[0m/);
  await f.answer({service:'api',entries,matched:1});
  await pending;
  c.businessLogHistoryOpen();
  const item = f.field('history-list').options[0];
  assert.equal(item.items[1].textContent,'关键词  read timeout · ERROR');
  assert.doesNotMatch(f.field('history-text').textContent,/\x1b/);
});

test('SSH backward batches paint immediately, then keep chronological history and footer', async () => {
  const f=fixture(),c=f.context;
  c.businessLogTerminalOpen(true);
  await f.answer({services:['api']});
  const pending=c.businessLogTerminalRun({preventDefault(){}});
  const req=f.requests.at(-1);
  const entries=['11:10:12 123','11:10:12 224','11:10:12 323','11:10:13 003'].map(text=>({text}));
  req.onBatch({entry_order:'desc',entries:entries.slice(2).reverse()});
  assert.match(f.writes.at(-1)[1],/323\r\n11:10:13 003/);
  req.onBatch({entry_order:'desc',entries:entries.slice(0,2).reverse()});
  await f.answer({entries,service:'api',matched:675,file_mode:true,entry_order:'asc'});
  await pending;
  c.businessLogHistoryOpen();
  const view=f.field('history-text').textContent;
  assert.match(view,/123\r\n11:10:12 224\r\n11:10:12 323\r\n11:10:13 003/);
  assert.doesNotMatch(view,/查询结果|查询结束|─/);
  assert.equal(view.match(/11:10:/g).length,4);
});
