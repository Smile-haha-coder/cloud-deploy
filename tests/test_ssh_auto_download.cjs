'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm');
const html=require('node:fs').readFileSync(require('node:path').join(__dirname,'../frontend/index.html'),'utf8');
function setup(){
  const clicks=[];
  const ctx={clicks,xferJobs:[],xferPanelOpen:false,xferHiddenIds:new Set(),xferPaintBtns(){},xferEnsurePoll(){},
    document:{body:{appendChild(){}},getElementById:()=>null,createElement:()=>({
      style:{},click(){clicks.push(this.href)},remove(){}
    })}};
  vm.runInNewContext(html.slice(html.indexOf('function xferIsActive('),html.indexOf('function xferEnsurePoll(')),ctx);
  return ctx;
}
const item={kind:'down',id:'abc123',status:'ok',download_ready:true};
test('ready download starts immediately and history never triggers another download',()=>{
  const c=setup();
  c.xferMerge([{...item,id:'historical'}],'replace');
  c.xferAcceptDownload(item);
  c.xferMerge([item],'replace');
  assert.deepEqual(c.clicks,['/api/ssh/transfers/abc123/download']);
});
test('delayed batch starts once per ready item and skips failed or stopped transfers',()=>{
  const c=setup();
  for(const id of ['one','two','three','four'])c.xferAcceptDownload({id,kind:'down',status:'run'});
  assert.equal(c.clicks.length,0);
  const result=[{...item,id:'one'},{...item,id:'two',direct_download:true},
    {...item,id:'three',status:'stop'},{...item,id:'four',status:'err'}];
  c.xferMerge(result,'replace');
  c.xferMerge(result,'replace');
  assert.deepEqual(c.clicks,['/api/ssh/transfers/one/download','/api/ssh/transfers/two/download']);
});
