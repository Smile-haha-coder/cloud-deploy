'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const diff = require('../frontend/config_diff.js');
const html = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'index.html'), 'utf8');

function declared(name){
  const start=html.indexOf(`function ${name}(`);
  assert.ok(start>=0,`${name} exists`);
  return html.slice(start,html.indexOf('\n}',start)+2);
}

test('line comparison separates additions, removals and changes and keeps both line numbers',()=>{
  const before='services:\n  image: app:v1\n  keep: yes\n  obsolete: true\n';
  const after='services:\n  image: app:v2\n  keep: yes\n  timeout: 60\n';
  const result=diff.compare(before,after);
  assert.deepEqual(result.stats,{added:1,removed:1,modified:1});
  const changed=result.rows.find(row=>row.kind==='change');
  assert.equal(changed.left,'  image: app:v1');
  assert.equal(changed.right,'  image: app:v2');
  assert.equal(changed.leftNo,2);assert.equal(changed.rightNo,2);
  assert.equal(result.rows.find(row=>row.kind==='remove').left,'  obsolete: true');
  assert.equal(result.rows.find(row=>row.kind==='add').right,'  timeout: 60');
});

test('empty files, newline-only changes and Windows line endings are represented correctly',()=>{
  assert.deepEqual(diff.compare('', '').stats,{added:0,removed:0,modified:0});
  assert.deepEqual(diff.compare('', 'created: true\n').stats,{added:1,removed:0,modified:0});
  assert.deepEqual(diff.compare('a\r\nb\r\n', 'a\nb\n').stats,{added:0,removed:0,modified:0});
  const eof=diff.compare('a\n','a');
  assert.equal(eof.stats.modified,1);
  assert.match(diff.render(eof,false),/文件末尾无换行/);
});

test('change-only rendering keeps nearby context, folds unchanged lines and escapes remote text',()=>{
  const lines=Array.from({length:20},(_,i)=>`setting${i}: value`);
  const edited=[...lines];edited[10]='setting10: <script>alert("x")</script>';
  const result=diff.compare(lines.join('\n'),edited.join('\n'));
  const output=diff.render(result,true);
  assert.match(output,/已折叠/);
  assert.match(output,/&lt;script&gt;/);
  assert.doesNotMatch(output,/<script>/);
  assert.match(output,/setting9: value/);
  assert.doesNotMatch(output,/setting0: value/);
});

test('large repetitive files stay bounded and retain both sides without truncation',()=>{
  const before=Array(1300).fill('same repeated entry');
  const after=Array(1300).fill('another repeated entry');
  const result=diff.compare(before.join('\n'),after.join('\n'));
  assert.equal(result.approximate,true);
  assert.equal(result.rows.filter(row=>row.left!==null).length,1300);
  assert.equal(result.rows.filter(row=>row.right!==null).length,1300);
});

test('comparison updates remain isolated by task and replace the preview with confirmed content',()=>{
  const ctx={document:{getElementById:()=>null},_depConfigDiffJobId:'',depTouchQueue(){},depRenderConfigDiff(){}};
  vm.createContext(ctx);vm.runInContext(declared('depStoreConfigDiff'),ctx);
  const a={id:'a'},b={id:'b'};
  ctx.depStoreConfigDiff(a,{kind:'swarm',svc:'api',path:'/a',before:'old-a',after:'preview'});
  ctx.depStoreConfigDiff(b,{kind:'swarm',svc:'api',path:'/a',before:'old-b',after:'b'});
  ctx.depStoreConfigDiff(a,{kind:'swarm',svc:'api',path:'/a',before:'old-a',after:'confirmed',state:'已确认'});
  assert.equal(a.configDiffs.length,1);
  assert.equal(a.configDiffs[0].after,'confirmed');
  assert.equal(b.configDiffs[0].before,'old-b');
});

test('confirmation comparison uses the original package and the current edited content',()=>{
  const seen=[];
  const file={name:'swarm.yml',content:'edited',original_content:'original',
    original_available:true,original_exists:true,exists:true};
  const ctx={_swarmCfm:{data:{stage:'stack'}},swarmCfmActive:()=>file,depConfigDiffMarkup:(entry,only)=>{seen.push({entry,only});return 'diff'},
    document:{getElementById:id=>id==='swarm-cfm-diff-content'?ctx.host:{checked:true}},host:{}};
  vm.createContext(ctx);vm.runInContext(declared('swarmCfmRenderDiff'),ctx);
  ctx.swarmCfmRenderDiff();
  assert.equal(seen[0].entry.before,'original');
  assert.equal(seen[0].entry.after,'edited');
  assert.equal(seen[0].entry.draft,true);assert.equal(seen[0].entry.kind,'swarm');
  assert.equal(seen[0].only,true);assert.equal(ctx.host.innerHTML,'diff');
});

test('preview explains its source, image pinning and an unavailable baseline',()=>{
  const escape=s=>String(s??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  const ctx={CdpConfigDiff:diff,escH:escape};
  vm.createContext(ctx);vm.runInContext(declared('depConfigDiffMarkup'),ctx);
  const result=ctx.depConfigDiffMarkup({before:'image: v1\n',after:'image: v2\n',kind:'swarm',draft:true},false);
  assert.match(result,/待确认配置/);
  assert.match(result,/目标镜像按部署版本固定/);
  assert.match(result,/对比基准是部署包/);
  assert.match(ctx.depConfigDiffMarkup({original_available:false},true),/未提供部署包原配置/);
  const absent=ctx.depConfigDiffMarkup({before:'',after:'',before_exists:false,after_exists:false},true);
  assert.match(absent,/均没有此配置文件/);
});

test('browser and Web package include the comparison module',()=>{
  const root=path.join(__dirname,'..');
  assert.match(html,/<script src="config_diff\.js"><\/script>/);
  assert.match(fs.readFileSync(path.join(root,'pack_web.py'),'utf8'),/'frontend\/config_diff\.js'/);
});
