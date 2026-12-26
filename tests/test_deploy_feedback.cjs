const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const html=require('node:fs').readFileSync(require('node:path').join(__dirname,'../frontend/index.html'),'utf8');
function section(start,end){
  const a=html.indexOf(start),b=html.indexOf(end,a+1);
  assert.ok(a>=0&&b>a);
  return html.slice(a,b);
}
test('partial curl rows and late percentages never rewind the same download',()=>{
  const c=vm.createContext({depOverlayShowsJob:()=>false,depPatchDownloadFields(){},depSyncSidebar(){}});
  vm.runInContext(section('function depParseCurlBar','function depOverlayShowsJob')+
    section('function depShowDownloadProgress','function depRollPct'),c);
  const job={status:'running',pct:2,steps:[{},{}]};
  const tick=row=>c.depShowDownloadProgress(job,c.depFoldDownloadBar(row).progress);
  tick('########            40.8%');
  assert.equal(job._dl.pct,40);
  tick('################  ');
  assert.equal(job._dl.pct,40);
  tick('####                20.0%');
  assert.equal(job._dl.pct,40);
  tick('################### 99.9%');
  assert.equal(job._dl.pct,99);
  const pct=job.pct;
  c.depRememberDownloadName(job,'__CDP_LOG__ 下载 other.tar.gz');
  tick('##                  10.0%');
  assert.equal(job._dl.pct,10);
  assert.equal(job.pct,pct);
});
test('upload click restores dialog and deployment links only to its own batch',()=>{
  let target,modal,sidebar;
  const c=vm.createContext({ocdState:{busy:true,batchId:'A',batchSize:2},_ocdTaskPct:10,_ocdTaskStep:'上传',
    depJobs:[{id:'other',status:'running',batchId:'B',pct:90}],
    document:{getElementById:()=>({})},openMo:id=>target=id,closeMo(){},depOpenQueueJob:id=>target=id,
    ocdPaintProgress:p=>modal=p,depTaskPaint:p=>sidebar=p});
  vm.runInContext(section('function depProgClick','function depMilestones')+
    section('function depSyncSidebar','function depJobReceiveSsh')+
    section('function ocdBatchJobs','function ocdOpenXferMo'),c);
  c.depProgClick();
  assert.equal(target,'mo-ocd-xfer');
  c.depSyncSidebar();
  assert.equal(sidebar,10);
  c.depJobs.push({batchId:'A',status:'ok',pct:100},{batchId:'A',status:'running',pct:50,id:'active'});
  c.depSyncSidebar();
  assert.equal(modal,88);
  assert.equal(modal,sidebar);
  c.ocdViewQueue();
  assert.equal(target,'active');
});
test('foreground operations close after the last request, including errors, and ignore transfer polling',async()=>{
  let finish;
  const label={},box={hidden:true,querySelector:()=>label};
  const c=vm.createContext({document:{getElementById:()=>box},
    cdpApiRequest:name=>name==='ssh_read_text'?new Promise(resolve=>finish=resolve):Promise.resolve()});
  vm.runInContext(section('const opsPending=new Map()','async function cdpApiRequest'),c);
  const read=c.cdpApiCall('ssh_read_text');
  assert.equal(box.hidden,false);
  await assert.rejects(c.opsWait('Docker',async()=>{throw Error('offline')}));
  assert.match(label.textContent,/处理服务配置/);
  finish();
  await read;
  assert.equal(box.hidden,true);
  const poll=c.cdpApiCall('ssh_fs_xfer_list');
  assert.equal(box.hidden,true);
  await poll;
});
