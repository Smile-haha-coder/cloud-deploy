'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const html=fs.readFileSync(path.join(__dirname,'..','frontend','ops_ui.js'),'utf8');
const marker='// Local filters use the same cached samples and alert ranks as the board.';
const start=html.indexOf(marker),end=html.indexOf('function nodeBoardRender(){',start);
assert.ok(start>=0&&end>start);
function setup(){
  const entries=[
    {node:{key:'a',label:'Manager',host:'10.0.0.1',region:'CN'},sample:{stats:{}},status:{tone:'ok'},rank:65},
    {node:{key:'b',label:'Worker',region:'EU'},sample:{error:'SSH failed'},status:{tone:'warn'},rank:70},
    {node:{key:'c',label:'Worker 2',region:'CN'},sample:{stats:{}},status:{tone:'ok'},rank:30},
  ];
  const rows=entries.map(({node})=>({dataset:{nodeKey:node.key},hidden:false}));
  const buttons=['all','urgent','attention','sampling'].map(key=>({dataset:{nbFilter:key},attrs:{},
    setAttribute(k,v){this.attrs[k]=v},querySelector(){return this.badge},badge:{textContent:''}}));
  const reset={},sort={setAttribute(k,v){this[k]=v}},empty={},search={value:''};
  const tools={querySelectorAll:()=>buttons,querySelector:()=>reset};
  const grid={querySelectorAll:s=>s==='[data-node-key]'?rows:[]};
  const elements={'nb-grid':grid,'nb-tool-sort':sort,'nb-tool-empty':empty,'nb-tool-search':search};
  let renders=0;
  const context={window:{},nodeBoardRenderStatus(){},document:{getElementById:id=>elements[id],querySelector:()=>tools},
    nodeBoard:{user:'u',region:'',view:'cards',samples:new Map()},nodeBoardIsPage:()=>true,opsUser:()=> 'u',
    nodeBoardCatalog:()=>entries.map(x=>x.node),nodeBoardKeys:()=>entries.map(x=>x.node.key),
    nodeBoardListEntries:()=>entries,nodeBoardRender:()=>renders++};
  vm.createContext(context);
  context.tools=vm.runInContext(html.slice(start,end)+';nodeBoardTools',context);
  context.tools.sync(entries,entries.length,false);
  return {context,rows,buttons,empty,get renders(){return renders}};
}
test('cached filters and search update visibility without rendering or requests',()=>{
  const s=setup();
  s.context.tools.filter('sampling');
  assert.deepEqual(s.rows.map(r=>r.hidden),[true,false,true]);
  s.context.tools.filter('all');
  s.context.tools.search('10.0.0.1');
  assert.deepEqual(s.rows.map(r=>r.hidden),[false,true,true]);
  s.context.tools.reset();
  assert.deepEqual(s.rows.map(r=>r.hidden),[false,false,false]);
  assert.equal(s.renders,0);
});
test('priority shortcut uses existing severity view and restores it',()=>{
  const s=setup();
  s.context.tools.sort();
  assert.equal(s.context.nodeBoard.view,'severity');
  s.context.tools.sort();
  assert.equal(s.context.nodeBoard.view,'cards');
});
