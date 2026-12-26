const fs = require('fs');
const s = fs.readFileSync('index.html', 'utf8');
const re = /<script(?![^>]*\bsrc\b)[^>]*>([\s\S]*?)<\/script>/gi;
const blocks = [];
let m;
while ((m = re.exec(s))) blocks.push(m[1]);
const code = blocks.sort((a, b) => b.length - a.length)[0];

// Instrument: wrap in try per-statement is hard; instead run and find line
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
    checked: false,
    setAttribute() {},
    getAttribute() { return null; },
    addEventListener() {},
    removeEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    appendChild() {},
    removeChild() {},
    closest() { return null; },
    focus() {},
    click() {},
  };
  els.set(id, o);
  return o;
}

global.window = global;
global.window.addEventListener = function () {};
global.window.removeEventListener = function () {};
global.document = {
  getElementById: makeEl,
  querySelector() { return makeEl('qs'); },
  querySelectorAll() { return []; },
  addEventListener() {},
  removeEventListener() {},
  documentElement: { style: { setProperty() {} }, classList: { add() {}, remove() {}, contains() { return false; } } },
  body: {
    classList: {
      contains() { return false; },
      add() {},
      remove() {},
      toggle() {},
    },
    appendChild() {},
    style: {},
  },
  createElement() {
    return makeEl('el' + Math.random());
  },
  execCommand() { return true; },
};
global.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
global.sessionStorage = { getItem() { return null; }, setItem() {} };
global.navigator = { clipboard: null, userAgent: 'node' };
global.requestAnimationFrame = (f) => setTimeout(f, 0);
global.CSS = { escape: (x) => String(x) };
global.getComputedStyle = () => new Proxy({}, { get: () => '' });
global.MutationObserver = function () { this.observe = function () {}; };
global.ResizeObserver = function () { this.observe = function () {}; };
global.Terminal = function () { this.open = function () {}; this.loadAddon = function () {}; this.write = function () {}; this.onData = function () {}; this.dispose = function () {}; };
global.FitAddon = { FitAddon: function () { this.fit = function () {}; } };
global.SearchAddon = { SearchAddon: function () {} };

try {
  new Function(code)();
  console.log('EXEC_OK');
  console.log('nav', typeof nav);
  console.log('moMkWin', typeof moMkWin);
  console.log('uid', typeof uid);
  console.log('rMinio', typeof rMinio);
  console.log('initApp', typeof initApp);
} catch (e) {
  console.log('EXEC_ERR', e.message);
  console.log(e.stack);
}
