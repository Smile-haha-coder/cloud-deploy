const fs = require('fs');
const s = fs.readFileSync('index.html', 'utf8');
const re = /<script(?![^>]*\bsrc\b)[^>]*>([\s\S]*?)<\/script>/gi;
const blocks = [];
let m;
while ((m = re.exec(s))) blocks.push(m[1]);
const code = blocks.sort((a, b) => b.length - a.length)[0];
console.log('blocks', blocks.length, 'main', code.length);

const els = new Map();
function makeEl(id) {
  if (els.has(id)) return els.get(id);
  const o = {
    id,
    style: {},
    classList: {
      _s: new Set(),
      add(...a) { a.forEach(x => o.classList._s.add(x)); },
      remove(...a) { a.forEach(x => o.classList._s.delete(x)); },
      toggle(c, f) {
        if (f === undefined) {
          if (o.classList._s.has(c)) o.classList._s.delete(c);
          else o.classList._s.add(c);
        } else if (f) o.classList._s.add(c);
        else o.classList._s.delete(c);
      },
      contains(c) { return o.classList._s.has(c); },
    },
    innerHTML: '',
    textContent: '',
    value: '',
    dataset: {},
    disabled: false,
    setAttribute() {},
    getAttribute() { return null; },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    appendChild() {},
    removeChild() {},
    closest() { return null; },
  };
  els.set(id, o);
  return o;
}

global.window = global;
global.window.addEventListener = function () {};
global.window.removeEventListener = function () {};
global.document = {
  getElementById: makeEl,
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  documentElement: { style: { setProperty() {} } },
  body: {
    classList: {
      contains() { return false; },
      add() {},
      remove() {},
      toggle() {},
    },
  },
  createElement() {
    return { style: {}, appendChild() {}, removeChild() {}, value: '', focus() {}, select() {} };
  },
  execCommand() { return true; },
};
global.localStorage = { getItem() { return null; }, setItem() {} };
global.navigator = { clipboard: null };
global.requestAnimationFrame = (f) => setTimeout(f, 0);
global.CSS = { escape: (x) => String(x) };
global.HTMLElement = function () {};

try {
  // eslint-disable-next-line no-new-func
  new Function(code)();
  console.log('EXEC_OK');
  console.log('typeof nav', typeof global.nav || typeof nav);
} catch (e) {
  console.log('EXEC_ERR');
  console.log(e && e.stack ? e.stack : e);
}
