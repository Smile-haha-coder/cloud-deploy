const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('manual refresh displays and removes its skeleton, including on navigation', async () => {
  let timer, resolve, removed = 0, appended = 0;
  const button = {classList:{toggle(){}}, setAttribute(){}, addEventListener(){}};
  const document = {
    addEventListener(){},
    getElementById(id) {
      if (id === 'cdp-refresh') return button;
      if (id.startsWith('page-')) return {getBoundingClientRect:()=>({left:0,top:0,width:800,height:500})};
      return null;
    },
    createElement(){return {style:{}, setAttribute(){}, remove(){removed++}}},
    body:{appendChild(){appended++}},
  };
  const context = vm.createContext({document, window:{addEventListener(){},removeEventListener(){}},
    setTimeout(fn){timer=fn;return 1}, clearTimeout(){}});
  vm.runInContext(fs.readFileSync('frontend/feedback.js','utf8'), context);
  const feedback = context.window.CdpFeedback;
  feedback.register({bastion:()=>new Promise(done=>{resolve=done}), dashboard:()=>Promise.resolve()});
  const entry = feedback.enter('bastion');
  await Promise.resolve();
  resolve();
  await entry;
  const pending = feedback.refresh();
  timer();
  assert.equal(appended, 1);
  await feedback.enter('dashboard');
  assert.equal(removed, 1);
  resolve();
  await pending;
  assert.equal(removed, 1);
});
