'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
const css=fs.readFileSync('frontend/workspace_layout.css','utf8');
test('custom pagination offers page sizes alongside navigation',()=>{
  const ctx=vm.createContext({});
  const start=html.indexOf('function pagerWindow('),end=html.indexOf('function pagerHtml(',start);
  vm.runInContext('const PG_SIZES=[10,20,50,100];\n'+html.slice(start,end),ctx);
  const result=ctx.buildPagerHtml(2,4,35,n=>'go('+n+')','jump()',{size:10,sizeChange:'resize(this.value)'});
  assert.match(result,/pager-size-sel[\s\S]*resize\(this.value\)/);
  assert.match(result,/value="100"/);
  assert.match(result,/下页/);
});
test('paginated table rows scroll independently of controls',()=>{
  assert.match(css,/\.tw ~ :is\(\.pager,div\[id\$="pager"\]\)/);
  assert.match(css,/overscroll-behavior:contain; scrollbar-gutter:stable/);
});
