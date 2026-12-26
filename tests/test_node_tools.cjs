
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
function helpers(){
  const a=html.indexOf('function monRtNodeNumber('),b=html.indexOf('function monRtRenderNodeFindings(',a);
  assert.ok(a>=0&&b>a);
  const context={};vm.runInNewContext(html.slice(a,b),context);return context;
}
test('process search and sorting operate on cached rows without mutating them',()=>{
  const h=helpers(),rows=[{name:'java',pid:12,cpu:30,rss_kb:80},{name:'nginx',pid:21,cpu:5,rss_kb:100},{name:'java',pid:3,rss_kb:40}];
  assert.equal(h.monRtNodeProcessRows(rows,'JAVA','cpu').length,2);
  assert.equal(h.monRtNodeProcessRows(rows,'','rss_kb')[0].pid,21);
  assert.equal(h.monRtNodeProcessRows(rows,'','cpu')[2].pid,3);
  assert.equal(rows[0].pid,12);
  assert.equal(h.monRtNodeProcessRows(rows,'21','pid')[0].name,'nginx');
});
test('diagnostics use available metrics and label missing process samples',()=>{
  const h=helpers();
  assert.equal(h.monRtNodeFindings(null,[]).length,0);
  const f=h.monRtNodeFindings({cpu:96,mem_total:100,mem_used:90,disk_pct:'87%',load:'5 2 1',cores:4},[]);
  assert.equal(f.length,4);
  assert.equal(f[0].level,'err');
  assert.match(f[0].detail,/暂无进程采样/);
  assert.equal(f[2].kind,'disk');
});

