'use strict';

// Isolated layout regressions. No real settings, credentials or backend are loaded.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const layoutSource = fs.readFileSync(path.join(root, 'frontend', 'workspace_layout.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'frontend', 'index.html'), 'utf8');

function harness(extra = {}) {
  const context = {
    innerWidth: 1280, innerHeight: 720,
    document: {querySelector: () => null},
    requestAnimationFrame: callback => callback(),
    ...extra,
  };
  vm.createContext(context);
  vm.runInContext(layoutSource + '\nthis.layoutState = workspaceLayout;', context);
  return context;
}
function node() {
  const classes = new Set();
  return {
    tagName: 'DIV', attrs: {}, dataset: {}, hidden: false, children: [], parentElement: null,
    append(...items) {items.forEach(item=>this.appendChild(item));},
    appendChild(child) {if(child.parentElement)child.parentElement.removeChild(child); this.children.push(child);child.parentElement=this;return child;},
    removeChild(child) {this.children.splice(this.children.indexOf(child),1);child.parentElement=null;return child;},
    insertBefore(child, before) {if(child.parentElement)child.parentElement.removeChild(child);let index=before?this.children.indexOf(before):this.children.length;this.children.splice(index,0,child);child.parentElement=this;return child;},
    classList: {add(...names) {names.forEach(name=>classes.add(name));}, toggle(name, value) {value ? classes.add(name) : classes.delete(name);}, contains: name => classes.has(name)},
    style: {setProperty() {}},
    setAttribute(name, value) {this.attrs[name] = value;},
  };
}
function deckFixture(context, options = {}) {
  const panels = [node(), node()];
  const deck = {key: 'fixture', root: node(), panels, nav: {...node(), children: [node(), node()]}, index: 0, options};
  context.layoutState.decks.set(deck.key, deck);
  return deck;
}

test('tab selection and the original panel values survive split and compact layouts', () => {
  const context = harness();
  const deck = deckFixture(context, {splitAt: 1600});
  deck.panels[1].draft = {version: '1.2.3', selected: true};
  const originalPanel = deck.panels[1];
  context.workspaceDeckGo(deck.key, 1);
  assert.equal(deck.panels[0].hidden, true);
  assert.equal(deck.panels[1].hidden, false);
  assert.equal(deck.nav.children[1].attrs['aria-selected'], 'true');
  context.innerWidth = 1920;
  context.workspaceApplyDeck(deck);
  assert.equal(deck.nav.hidden, true);
  assert.equal(deck.panels.every(panel => !panel.hidden), true);
  context.innerWidth = 1024;
  context.workspaceApplyDeck(deck);
  assert.equal(deck.index, 1);
  assert.equal(deck.panels[1], originalPanel);
  assert.equal(deck.panels[1].draft.version, '1.2.3');
  assert.equal(deck.nav.hidden, false);
  assert.equal(deck.panels[0].hidden, true);
});

test('compact workflow tabs preserve bounded selection across responsive layouts', () => {
  const context = harness({innerHeight: 600});
  const deck = deckFixture(context, {splitAt: 1200, minHeight: 680, axis: 'rows'});
  context.workspaceDeckGo(deck.key, 99);
  assert.equal(deck.index, 1);
  assert.equal(deck.nav.hidden, false);
  context.innerHeight = 768;
  context.workspaceApplyDeck(deck);
  assert.equal(deck.root.classList.contains('ws-deck-vertical'), true);
  assert.equal(deck.nav.hidden, true);
  context.workspaceDeckGo(deck.key, -4);
  assert.equal(deck.index, 0);
});

function paginationContext() {
  const context = harness({PG: {logRecent: {page: 1, size: 10}}, PG_SIZES: [10, 20, 50, 100]});
  const start = html.indexOf('function pagSlice(');
  vm.runInContext(html.slice(start, html.indexOf('\n}', start) + 2), context);
  return context;
}

test('resizing a window preserves the selected page size and first visible record', () => {
  const context = paginationContext();
  const records = Array.from({length: 37}, (_, id) => ({id}));
  context.PG.logRecent.page = 2;
  const before = context.pagSlice(records, 'logRecent');
  context.innerWidth = 1024;context.innerHeight = 600;
  const after = context.pagSlice(records, 'logRecent');
  assert.equal(after.size, 10);
  assert.equal(after.page, 2);
  assert.equal(after.items[0], before.items[0]);
  context.PG.logRecent.size = 20;
  assert.equal(context.pagSlice(records, 'logRecent').size, 20);
});

test('manual pagination keeps every record reachable and clamps after filtering', () => {
  const context = paginationContext();
  const records = Array.from({length: 37}, (_, id) => ({id}));
  const read = [];
  for (let page = 1; page <= 4; page++) {
    context.PG.logRecent.page = page;
    const result = context.pagSlice(records, 'logRecent');
    assert.equal(result.pages, 4);
    read.push(...result.items);
  }
  assert.deepEqual(read, records);
  assert.equal(context.pagSlice(records.slice(0, 3), 'logRecent').page, 1);
  assert.equal(context.pagSlice([], 'logRecent').page, 1);
});

test('combining panels moves original controls with edited values and handlers intact', () => {
  let creates = 0;
  const context = harness({document: {createElement: () => {creates++;return node();}}});
  const root = node(), first = node(), second = node(), trailing = node();
  const onChange = () => 'original handler';
  first.value='edited release';first.onchange=onChange;second.checked=true;
  root.appendChild(first);root.appendChild(second);root.appendChild(trailing);
  const combined = context.wsGroup(root, [first, second], 'combined');
  assert.equal(creates, 1);
  assert.deepEqual(root.children, [combined, trailing]);
  assert.deepEqual(combined.children, [first, second]);
  assert.equal(first.value, 'edited release');
  assert.equal(first.onchange, onChange);
  assert.equal(second.checked, true);
});

test('a combined board shows related panels together without recreating their controls', () => {
  const context = harness({document: {createElement: () => {throw new Error('must preserve controls');}}});
  const root = node(), source = node(), files = node();
  root.appendChild(source);root.appendChild(files);
  const result = context.workspaceMakeBoard(root, [source, files], 'source-and-files');
  assert.equal(result, root);
  assert.deepEqual(root.children, [source, files]);
  assert.equal(source.hidden, false);
  assert.equal(files.hidden, false);
  assert.equal(root.classList.contains('ws-board'), true);
});

test('configuration deep links open their parent sections and scroll only an inner pane', () => {
  const context = harness({getComputedStyle: item => ({overflowY: item.overflow || 'hidden'})});
  const outer = deckFixture(context), inner = deckFixture(context);
  context.layoutState.decks.clear();outer.key='outer';inner.key='inner';
  context.layoutState.decks.set('outer',outer);context.layoutState.decks.set('inner',inner);
  const page=node();page.classList.add('page');page.scrollTop=0;
  outer.panels[1].dataset={wsDeckKey:'outer',wsDeckIndex:'1'};outer.panels[1].parentElement=page;
  inner.panels[1].dataset={wsDeckKey:'inner',wsDeckIndex:'1'};inner.panels[1].parentElement=outer.panels[1];
  const scroller=node();scroller.parentElement=inner.panels[1];scroller.overflow='auto';scroller.scrollTop=0;
  scroller.getBoundingClientRect=()=>({top:10,bottom:100});
  const target=node();target.parentElement=scroller;target.getBoundingClientRect=()=>({top:180,bottom:202});
  context.workspaceRevealFixedTarget(target);
  assert.equal(outer.index,1);assert.equal(inner.index,1);
  assert.equal(scroller.scrollTop,158);
  assert.equal(page.scrollTop,0);
});

test('Web packaging and HTML include both fixed-layout resources', () => {
  const spec = fs.readFileSync(path.join(root, 'pack_web.py'), 'utf8');
  for (const file of ['workspace_layout.js', 'workspace_layout.css']) {
    assert.ok(html.includes(file), file + ' is loaded');
    assert.ok(spec.includes(file), file + ' is packaged');
  }
});

test('release flow keeps original fields and actions together without introducing step tabs',()=>{
  const context=harness({document:{createElement:tag=>{const n=node();n.tagName=tag.toUpperCase();return n;}}});
  const root=node(),content=node(),queue=node(),footer=node(),version=node(),run=node();
  root.append(content,queue);content.append(version,run);footer.append(run);
  version.value='2026.11.10';run.onclick=()=>true;
  const originalHandler=run.onclick;
  context.workspaceMakeReleaseFlow(root,content,queue,footer);
  assert.equal(version.parentElement,content);assert.equal(version.value,'2026.11.10');
  assert.equal(run.parentElement,footer);assert.equal(run.onclick,originalHandler);
  assert.equal(footer.parentElement,root);assert.equal(content.hidden,false);
  assert.equal(root.children[1].tagName,'SECTION');assert.equal(queue.parentElement.parentElement,root.children[1]);
  const toggle=root.children[1].children[0];toggle.onclick();
  assert.equal(root.children[1].open,true);assert.equal(toggle.attrs['aria-expanded'],'true');
  assert.equal(context.layoutState.decks.size,0);
});
test('compact release queues preserve manual expansion and keep the form in place on resize',()=>{
  const context=harness(),root=node(),queue=node(),toggle=node();
  queue.querySelector=()=>toggle;root.querySelector=()=>queue;root.clientWidth=960;
  const page={querySelectorAll:()=>[root]};
  context.workspaceFitReleaseFlows(page);assert.equal(queue.open,true);assert.equal(root.classList.contains('ws-release-wide'),true);
  assert.equal(toggle.attrs['aria-expanded'],'true');
  root.clientWidth=780;context.workspaceFitReleaseFlows(page);assert.equal(queue.open,false);
  queue.open=true;context.workspaceFitReleaseFlows(page);assert.equal(queue.open,true);
  assert.equal(root.classList.contains('ws-release-wide'),false);
});
