const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('frontend/business_logs.js', 'utf8');
const elements = new Map();
const context = vm.createContext({
  performance: require('node:perf_hooks').performance,
  setInterval() { return 1; },
  clearInterval() {},
  document: {
    addEventListener() {},
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, {textContent:'', dataset:{}});
      return elements.get(id);
    }
  }
});
vm.runInContext(source, context);
const run = expression => vm.runInContext(expression, context);
assert.equal(run("businessLogTerminalNewDraft({}, false).options.length"), 0);
const command = run(`businessLogDockerTerminalCommand({
  filters:{service:'docker:app',limit:'100',keyword:'"failed login",timeout',mode:'any'},
  options:[{key:'follow',value:true}]
})`);
assert.match(command, /docker --host unix:\/\/\/var\/run\/docker.sock logs --tail 100 --follow app/);
assert.match(command, /grep --line-buffered -F -e 'failed login' -e 'timeout'/);
assert.doesNotMatch(command, /awk /);
assert.equal(run(`businessLogDockerTerminalCommand({
  filters:{service:'bad;touch',limit:'100',keyword:'',mode:'all'},options:[]
})`), '');
context.input = {filters:{service:'app',limit:'100',keyword:'bad\x1bword',mode:'all'},options:[]};
assert.throws(() => run('businessLogDockerTerminalCommand(input)'), /控制字符/);
context.input.filters.limit = '100;invalid';
assert.throws(() => run('businessLogDockerTerminalCommand(input)'), /条数无效/);
context.input.filters.limit = '100';
context.input.filters.keyword = "\"it's down\"";
const quoted = run('businessLogDockerTerminalCommand(input)');
assert.ok(quoted.includes("it'\\''s down"));
run(`businessLogTerminalView = businessLogTerminalNewDraft({}, true);
businessLogTerminalView.filters.service = 'app';
businessLogTerminalBoard(businessLogTerminalView, {bytes:2048,files:2,matched:17,time:'1.20',state:'查询完成'});`);
assert.equal(elements.get('mon-business-log-board-size').textContent, '2.0 KB · 2 个文件');
assert.equal(elements.get('mon-business-log-board-matched').textContent, '17 条');
assert.equal(elements.get('mon-business-log-board-time').textContent, '1.20 秒');
console.log('SSH 日志终端测试通过');

async function testTerminalOwnership() {
  const sent = [];
  context.monTabs = {a:{id:'a',connected:true},b:{id:'b',connected:true}};
  context.monActiveTabId = 'a';
  context.monTermInst = {};
  context.HAS_HTTP_BRIDGE = true;
  context.monSendFast = async (...args) => { sent.push(args); };
  run("businessLogTerminalShowStatus = () => {}; businessLogTerminalTools = () => {}");
  run(`var page = {tab:monTabs.a}; var draft = businessLogTerminalNewDraft(page, false);
    draft.filters.service = 'docker:app'; draft.options = [{key:'follow',value:true}];
    businessLogTerminalView = draft; businessLogTerminalPages.set(monTabs.a, page);`);
  await run('businessLogTerminalSendDocker(draft)');
  assert.equal(sent.length, 1);
  assert.equal(sent[0][0], 'a');
  assert.equal(sent[0][2], true);
  assert.doesNotMatch(sent[0][1].slice(0, -1), /[\x00-\x1f\x7f-\x9f]/);
  const output = run('page.dockerOutput');
  context.output = output;
  run("businessLogTerminalOutput('a', 'echoed command ' + output.start.slice(0, 6) + '\\r\\n\\x1b]9271;' + output.start.slice(0, 10))");
  run("businessLogTerminalOutput('a', output.start.slice(10) + '\\x07\\r\\nINFO first\\r\\nWARN second\\r\\n')");
  assert.equal(output.count, 2);
  run("businessLogTerminalOutput('a', '\\x1b]9271;' + output.token.slice(0, 8))");
  run("businessLogTerminalOutput('a', output.token.slice(8) + '\\x07\\r\\n')");
  assert.equal(output.count, 2);
  assert.equal(elements.get('mon-business-log-board-matched').textContent, '2 条');
  assert.equal(run('page.dockerOutput'), null);
  assert.equal(run('page.watch'), null);
  await run('businessLogTerminalSendDocker(draft)');
  run("businessLogTerminalUserInput('a'); businessLogTerminalStopWatch(page)");
  assert.equal(sent.length, 2);
  assert.equal(run('page.watch'), null);
  await run('businessLogTerminalSendDocker(draft)');
  context.monActiveTabId = 'b';
  run('businessLogTerminalStopWatch(page)');
  assert.equal(sent.length, 4);
  assert.equal(sent[3][0], 'a');
  assert.equal(sent[3][1], '\x03');
  assert.equal(run('page.dockerOutput'), null);
}
testTerminalOwnership().catch(error => { console.error(error); process.exitCode = 1; });
