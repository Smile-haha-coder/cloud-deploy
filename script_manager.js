'use strict';
// The catalogue reads persisted metadata. Remote operations only run after an explicit action.
window.ScriptManager=(()=>{
 const state={uid:'',shell:[],db:[],permissions:[],targets:[],records:[],filtered:[],query:'',type:'',status:'',page:1,size:20,seq:0,ready:false,drawer:null,compares:new Map()};
 const e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const el=id=>document.getElementById(id);
 const allow=a=>typeof canAct==='function'&&canAct('scripts',a);
 const labelType=t=>({shell:'Shell',python:'Python',database:'数据库脚本'}[t]||t);
 const kindOf=f=>/\.py$/i.test(f.name||'')?'python':'shell';
 const date=v=>{
   if(!v)return '—';
   const stamp=String(v).match(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:_|$)/);
   if(stamp)return stamp[1]+'-'+stamp[2]+'-'+stamp[3]+' '+stamp[4]+':'+stamp[5]+':'+stamp[6];
   const n=Number(v),d=new Date(Number.isFinite(n)?(n<1e12?n*1000:n):v);
   return Number.isNaN(d.getTime())?'—':fmtCn(d);
 };
 const cronExpression=line=>{
   const words=String(line||'').trim().split(/\s+/);
   if(!words[0])return '';
   return words[0][0]==='@'?words[0]:words.slice(0,5).join(' ');
 };
 const formatPlan=cron=>{
   const lines=Array.isArray(cron)?cron:typeof cron==='string'?cron.split('\n'):[];
   const expressions=[...new Set(lines.map(cronExpression).filter(Boolean))];
   return expressions.length?expressions.slice(0,2).join(' · ')+(expressions.length>2?' +'+(expressions.length-2):''):'仅手动';
 };
 const bytes=n=>{n=Number(n)||0;return n>=1073741824?(n/1073741824).toFixed(1)+' GB':n>=1048576?(n/1048576).toFixed(1)+' MB':n>=1024?(n/1024).toFixed(1)+' KB':n+' B'};
 const btn=(label,act,extra='',cls='')=>'<button type="button" class="sm-btn '+cls+'" data-sm-act="'+act+'" '+extra+'>'+e(label)+'</button>';
 const badge=(text,tone='muted')=>'<span class="sm-badge '+tone+'">'+e(text)+'</span>';
 const msg=(text,kind='warn')=>toast(kind,text,'');
 const dbCall=async(action,payload={})=>{try{return await cdpApiCall('database_cron_ops',action,payload,getActiveUserId())}catch(err){return {ok:false,error:String(err.message||err)}}};
 async function shellCall(target,action,name='',content='',kind='script'){
   const uid=getActiveUserId();
   if(action==='inventory')try{return await cdpApiCall('monitor_script_ops','','','inventory','','','script','{}','{}',uid)}catch(err){return {ok:false,error:String(err.message||err)}}
   const ms=getAllMachines().filter(m=>m.region===target?.region&&m.role===target?.role);
   if(!ms.length)return {ok:false,error:'未找到目标机器'};
   try{
     if(typeof depAssertBastionSessions==='function'&&!depAssertBastionSessions(ms))return {ok:false,error:'机器会话未就绪'};
     const auth=typeof depCollectMachineAuth==='function'?depCollectMachineAuth(target.region,ms):{ok:true,auth:{}};
     if(auth?.ok===false)return {ok:false,error:auth.error||'机器认证未就绪'};
     const sessions=typeof depBuildMachineSessions==='function'?depBuildMachineSessions(ms):{};
     return await cdpApiCall('monitor_script_ops',target.region,target.role,action,name,content,kind,JSON.stringify(sessions),JSON.stringify(auth?.auth||{}),uid);
   }catch(err){return {ok:false,error:String(err.message||err)}}
 }
 function init(){
   const host=el('script-manager');if(!host)return false;
   const create=host.querySelector('[data-sm-act="new"]');if(create)create.hidden=!allow('create');
   if(!state.ready){
     host.innerHTML='<header class="sm-heading sh"><div><h2>脚本管理</h2></div><div class="sm-actions">'+btn('刷新列表','refresh')+btn('＋ 新建脚本','new',allow('create')?'':'hidden','primary')+'</div></header>'+
       '<section class="sm-panel"><div class="sm-toolbar"><input type="search" class="fi" id="sm-query" placeholder="搜索脚本名称、机器或数据库" aria-label="搜索脚本">'+
       '<select class="fs" id="sm-type" aria-label="脚本类型"><option value="">全部类型</option><option value="shell">Shell</option><option value="python">Python</option><option value="database">数据库脚本</option></select>'+
       '<select class="fs" id="sm-status" aria-label="运行状态"><option value="">全部状态</option><option value="running">运行中</option><option value="submitted">已提交</option><option value="success">成功</option><option value="failed">失败</option><option value="paused">已暂停</option><option value="unknown">未执行</option></select>'+
       '<span class="sm-spacer"></span>'+btn('刷新机器目录','target-refresh')+(allow('update')?btn('批量同步','bulk'):'')+'</div>'+
       '<div class="sm-scroll"><table class="sm-table"><thead><tr><th>脚本名称</th><th>类型</th><th>执行目标</th><th>执行计划</th><th>运行状态</th><th>最近执行</th><th>同步状态</th><th>操作</th></tr></thead><tbody id="sm-rows"></tbody></table></div>'+
       '<footer class="sm-pager" id="sm-pager"></footer></section>';
     host.addEventListener('input',ev=>{if(ev.target.id==='sm-query'){state.query=ev.target.value;state.page=1;renderRows()}});
     host.addEventListener('change',ev=>{
       if(ev.target.id==='sm-type')state.type=ev.target.value;
       else if(ev.target.id==='sm-status')state.status=ev.target.value;
       else if(ev.target.id==='sm-size')state.size=Number(ev.target.value)||20;
       else return;
       state.page=1;renderRows();
     });
     host.addEventListener('click',ev=>{const b=ev.target.closest('[data-sm-act]');if(b)void action(b.dataset.smAct,b)});
     document.addEventListener('script-manager-changed',()=>{void refreshActive()});
     state.ready=true;
   }
   return true;
 }
 function normalize(shell,db){
   const rows=[];
   for(const group of shell||[])for(const f of group.files||[]){
     const target={region:group.region,role:group.role};
     const last=f.last_exit??f.state?.exit_code;
     const run=f.status==='running'||f.running===true||f.state?.running===true;
     const status=run?'running':f.status==='failed'?'failed':f.status==='success'?'success':last==null?'unknown':Number(last)===0?'success':'failed';
     rows.push({key:'s:'+group.region+'/'+group.role+'/'+f.name,type:kindOf(f),name:f.name,target,
       targetLabel:group.region+' / '+group.role,plan:formatPlan(f.cron),status,
       time:f.last_run||f.state?.finished_at,pending:f.cleanup_pending,sync:f.cleanup_pending?'待确认删除':state.compares.get('s:'+group.region+'/'+group.role+'/'+f.name)||f.sync_status||(!f.managed?'仅远端':!f.source?'仅托管':'待比对'),file:f});
   }
   for(const j of db||[]){
     const s=j.state||{}, status=s.status==='submitted'?'submitted':s.status==='running'?'running':s.status==='disabled'?'paused':s.status==='failed'||(s.finished_at&&s.exit_code!=null&&Number(s.exit_code)!==0)?'failed':s.finished_at?'success':j.enabled?'unknown':'paused';
     rows.push({key:'d:'+j.id,type:'database',name:j.name,target:j,targetLabel:j.target_label||[j.region,j.role].filter(Boolean).join(' / '),
       plan:j.enabled?(j.clocks||[j.clock]).filter(Boolean).join('、')||'仅手动':'仅手动',status,time:s.finished_at,pending:j.cleanup_pending,
       sync:j.cleanup_pending?'待确认删除':j.draft?'有待下发修改':j.enabled?'已下发':j.install_attempted?'已停用':'待下发',job:j});
   }
   return rows;
 }
 function renderRows(){
   const host=el('sm-rows');if(!host)return;
   const q=state.query.trim().toLowerCase();
   state.records=normalize(state.shell,state.db);
   state.filtered=state.records.filter(r=>(!state.type||r.type===state.type)&&(!state.status||r.status===state.status)&&
      (!q||[r.name,r.targetLabel,r.job?.database,r.file?.source].join(' ').toLowerCase().includes(q)));
   const max=Math.max(1,Math.ceil(state.filtered.length/state.size));state.page=Math.min(state.page,max);
   const start=(state.page-1)*state.size, list=state.filtered.slice(start,start+state.size);
   const labels={running:['运行中','info'],submitted:['已提交','info'],success:['成功','good'],failed:['失败','bad'],paused:['已暂停','muted'],unknown:['未执行','muted']};
   host.innerHTML=list.map((r,i)=>{
     const [name,tone]=labels[r.status];const idx=start+i;
     return '<tr><td>'+btn(r.name,'detail','data-index="'+idx+'"','link')+'</td><td>'+e(labelType(r.type))+'</td><td>'+e(r.targetLabel)+'</td><td class="sm-plan">'+e(r.plan)+'</td><td>'+badge(name,tone)+'</td><td>'+e(date(r.time))+'</td><td>'+e(r.sync)+'</td><td><div class="sm-row">'+
       (r.pending?(permitted(r,'delete')?btn('继续删除','delete','data-index="'+idx+'"','danger'):''):['running','submitted'].includes(r.status)?btn('查看进度','logs','data-index="'+idx+'"'):permitted(r,'update')?btn('执行一次','run','data-index="'+idx+'"'):'')+btn('更多 ▾','more','data-index="'+idx+'"','')+'</div></td></tr>';
   }).join('')||'<tr><td colspan="8" class="sm-empty">暂无脚本。可新建脚本或刷新机器目录。</td></tr>';
   const pager=el('sm-pager');pager.innerHTML='<span>共 '+state.filtered.length+' 条</span><span class="sm-spacer"></span>'+
      '<select id="sm-size" class="fs" aria-label="每页条数">'+[10,20,50,100].map(n=>'<option '+(n===state.size?'selected':'')+'>'+n+'</option>').join('')+'</select>'+
      btn('上一页','prev',state.page<=1?'disabled':'')+'<span>'+state.page+' / '+max+'</span>'+btn('下一页','next',state.page>=max?'disabled':'');
 }
 async function refreshActive(){
   if(!init())return;
   const uid=getActiveUserId(),seq=++state.seq;
   if(state.uid!==uid){state.uid=uid;state.shell=[];state.db=[];state.permissions=[];state.compares.clear();state.page=1;closeDrawer();renderRows()}
   const results=await Promise.all([shellCall(null,'inventory'),dbCall('list')]);
   if(seq!==state.seq||uid!==getActiveUserId())return;
   const [sh,db]=results;
   if(sh?.ok)state.shell=sh.items||[];
   if(db?.ok){state.db=db.items||[];state.permissions=db.permissions||[]}
   renderRows();
   if(!sh?.ok||!db?.ok)msg((!sh?.ok?sh?.error:db?.error)||'脚本列表读取失败','err');
 }
 async function refreshTarget(region,role){
   const response=await shellCall({region,role},'list');
   if(!response?.ok){msg(response?.error||'机器目录刷新失败','err');return false}
   await refreshActive();return true;
 }
 function renderPage(){if(init())return refreshActive()}
 function drawer(title,body,record){
   let overlay=el('sm-overlay');
   if(!overlay){
     overlay=document.createElement('div');overlay.id='sm-overlay';overlay.className='sm-overlay';
     overlay.innerHTML='<aside class="sm-drawer" role="dialog" aria-modal="true" aria-labelledby="sm-drawer-title"><header><h2 id="sm-drawer-title"></h2>'+btn('关闭','close')+'</header><div class="sm-drawer-body"></div></aside>';
     document.body.appendChild(overlay);
     overlay.addEventListener('click',ev=>{if(ev.target===overlay)closeDrawer();const b=ev.target.closest('[data-sm-act]');if(b)void action(b.dataset.smAct,b)});
     overlay.addEventListener('submit',ev=>{ev.preventDefault();void submit(ev.target)});
     document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!overlay.hidden)closeDrawer()});
   }
   state.drawer=record||null;overlay.hidden=false;
   el('sm-drawer-title').textContent=title;overlay.querySelector('.sm-drawer-body').innerHTML=body;
   overlay.querySelector('button')?.focus({preventScroll:true});
 }
 function closeDrawer(){const o=el('sm-overlay');if(o)o.hidden=true;state.drawer=null}
 function targetOptions(){
   state.targets=getAllMachines().map(m=>({region:m.region,role:m.role,ip:m.ip,id:m.id}));
   return '<option value="">请选择机器</option>'+state.targets.map((m,i)=>'<option value="'+i+'">'+e(m.region+' / '+m.role+(m.ip?' · '+m.ip:''))+'</option>').join('');
 }
 function chooseTarget(bulk=false){
   drawer(bulk?'批量同步 cron 脚本':'刷新机器目录','<form data-sm-form="'+(bulk?'bulk':'target')+'"><label>目标机器<select class="fs" name="target" required>'+targetOptions()+'</select></label><p class="sm-muted">选择机器后读取该机器的脚本目录。</p><button class="sm-btn primary" type="submit">'+(bulk?'同步脚本':'读取目录')+'</button></form>');
 }
 function newForm(){
   drawer('新建脚本','<form data-sm-form="new"><label>脚本类型<select class="fs" name="type"><option value="shell">Shell</option><option value="python">Python</option><option value="database">数据库脚本</option></select></label><label>目标机器<select class="fs" name="target">'+targetOptions()+'</select></label>'+
     '<label>脚本名称<input class="fi" name="name" placeholder="job.sh" maxlength="100"></label>'+
     '<label>脚本内容<textarea class="fi sm-code" name="content" rows="13" spellcheck="false">#!/usr/bin/env bash\nset -euo pipefail\n</textarea></label>'+
     '<button class="sm-btn primary" type="submit">继续</button></form>');
   const form=el('sm-overlay').querySelector('form');
   form.elements.type.addEventListener('change',()=>{
     const type=form.elements.type.value,db=type==='database';
     for(const key of ['target','name','content'])form.elements[key].closest('label').hidden=db;
     form.elements.target.required=!db;form.elements.name.required=!db;
     if(!db)form.elements.content.value=type==='python'?'#!/usr/bin/env python3\n':'#!/usr/bin/env bash\nset -euo pipefail\n';
     form.elements.name.placeholder=type==='python'?'job.py':'job.sh';
   });
   form.elements.target.required=true;form.elements.name.required=true;
 }

 const permitted=(r,a)=>r?.type==='database'?state.permissions.includes(a):allow(a);
 const current=r=>!!r&&state.uid===getActiveUserId();
 const loading=(title,r)=>drawer(title,'<p class="sm-muted" role="status">读取中…</p>',r);
 const error=(res,fallback)=>msg(res?.error||fallback,'err');
 async function detail(r){
   if(r.type!=='database'&&!r.file.managed){
     drawer('脚本详情 · '+r.name,'<dl class="sm-facts"><dt>目标</dt><dd>'+e(r.targetLabel)+'</dd><dt>源路径</dt><dd>'+e(r.file.source)+'</dd><dt>执行计划</dt><dd>'+e(r.plan)+'</dd></dl><p>该脚本尚未同步到托管目录。</p>'+(permitted(r,'update')?btn('同步到托管目录','sync','','primary'):''),r);return;
   }
   loading('脚本详情',r);
   const res=r.type==='database'?await dbCall('get',{id:r.job.id}):await shellCall(r.target,'status',r.name);
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'读取详情失败');closeDrawer();return}
   const info=r.type==='database'?res.item:res.status||{};
   const facts=[['类型',labelType(r.type)],['执行目标',r.targetLabel],['执行计划',r.plan],
     ['最近执行',date(r.time)],['同步状态',r.sync]];
   if(r.type==='database')facts.push(['数据库',r.job.database]);
   else if(info.last_exit!=null)facts.push(['退出码',info.last_exit]);
   const body='<dl class="sm-facts">'+facts.map(([k,v])=>'<dt>'+e(k)+'</dt><dd>'+e(v??'—')+'</dd>').join('')+'</dl>'+
     '<div class="sm-row">'+btn(permitted(r,'update')?'编辑':'查看配置','edit',r.type==='database'||permitted(r,'update')?'':'disabled')+btn('定时执行','plan')+btn('运行日志','logs')+btn('成果物','artifacts')+btn('比对同步','compare')+'</div>'+
     (r.type==='database'?'':btn('查看脚本内容','source'));
   drawer('脚本详情 · '+r.name,body,r);
 }
 function more(r){
   const tiles=[['detail','脚本详情'],['plan','定时执行'],['logs','运行日志'],['artifacts','成果物'],['compare','比对同步'],['check','核验状态']];
   if(permitted(r,'update')&&(r.type==='database'||r.file.managed))tiles.push(['edit','编辑脚本']);
   if(permitted(r,'delete')&&(r.type==='database'||r.file.managed)&&!['running','submitted'].includes(r.status))tiles.push(['delete','删除脚本']);
   drawer('更多操作 · '+r.name,'<div class="sm-tiles">'+tiles.map(([a,t])=>btn(t,a,'',a==='delete'?'danger':'')).join('')+'</div>',r);
 }
 async function edit(r){
   if(r.type==='database'&&permitted(r,'read')){closeDrawer();return window.DatabaseCron?.openJob(r.job.id,state.permissions)}
   if(!permitted(r,'update'))return;
   loading('编辑脚本',r);
   const res=await shellCall(r.target,'read',r.name,'','script');
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'读取脚本失败');closeDrawer();return}
   drawer('编辑 · '+r.name,'<form data-sm-form="edit"><label>脚本内容<textarea class="fi sm-code" name="content" rows="18" spellcheck="false">'+e(res.content)+'</textarea></label><button type="submit" class="sm-btn primary">保存</button></form>',r);
 }
 async function plan(r){
   if(r.type!=='database'&&!r.file.managed){drawer('定时执行 · '+r.name,'<p>请先同步到托管目录。</p>'+(permitted(r,'update')?btn('同步到托管目录','sync','','primary'):''),r);return}
   if(r.type==='database'){
     drawer('定时执行 · '+r.name,'<p>当前计划：'+e(r.plan)+'</p><div class="sm-row">'+
       (permitted(r,'update')?btn('编辑时间','edit')+btn(r.job.enabled?'停用计划':'下发计划',r.job.enabled?'pause':'apply'):'')+'</div>',r);
     return;
   }
   loading('定时执行',r);
   const res=await shellCall(r.target,'status',r.name);
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'读取状态失败');closeDrawer();return}
   const cron=res.status?.plan_cron||res.status?.cron||'';
   drawer('定时执行 · '+r.name,'<form data-sm-form="plan"><label>cron 表达式<input class="fi mono" name="cron" required maxlength="100" placeholder="0 2 * * *" value="'+e(cronExpression(Array.isArray(cron)?cron[0]:cron))+'"></label>'+
     '<label>参数（每行一个）<textarea class="fi sm-code" name="args" rows="3">'+e((Array.isArray(res.status?.args)?res.status.args:[]).join('\n'))+'</textarea></label>'+(res.status?.args===null?'<p class="sm-muted">原计划参数无法自动解析，请核对并填写参数。</p>':'')+'<div class="sm-row">'+
     (permitted(r,'update')?'<button class="sm-btn primary" type="submit">保存计划</button>'+btn('停用计划','unschedule'):'')+'</div></form>',r);
 }
 async function compare(r){
   if(r.type!=='database'&&(!r.file.managed||!r.file.source)){
     const text=!r.file.managed?'脚本仅存在于源路径，需先同步到托管目录。':'托管脚本未关联源文件，无法比对。';
     drawer('比对同步 · '+r.name,'<p>'+e(text)+'</p><p class="sm-muted">'+e(r.file.source||'无源路径')+'</p>'+
       (!r.file.managed&&permitted(r,'update')?btn('同步到托管目录','sync','','primary'):''),r);return;
   }
   loading('比对同步',r);
   const res=r.type==='database'?await dbCall('compare',{id:r.job.id}):await shellCall(r.target,'compare',r.name);
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'比对失败');closeDrawer();return}
   if(r.type==='database'){
     drawer('比对同步 · '+r.name,dbCompareHtml(res.comparison)+
       (permitted(r,'update')?btn('同步配置','sync-db','','primary'):''),r);return;
   }
   const source=res.source_content,managed=res.managed_content;
   state.compares.set(r.key,res.equal?'一致':'有差异');renderRows();
   const controls=permitted(r,'update')&&res.source?btn('源文件 → 托管','pull'):'';
   drawer('比对同步 · '+r.name,badge(res.equal?'一致':'有差异',res.equal?'good':'warn')+
     '<p class="sm-muted">'+e(res.source||'无源文件')+'</p><div class="sm-diff"><section><h3>源文件</h3><pre>'+diffMarkup(source,managed,0)+'</pre></section><section><h3>托管版本</h3><pre>'+diffMarkup(source,managed,1)+'</pre></section></div><div class="sm-row">'+
     controls+(permitted(r,'create')&&res.source?btn('托管 → 源文件','push'):'')+
     (!r.file.managed&&permitted(r,'update')?btn('同步到托管目录','sync'):'')+(r.file.managed&&res.source&&permitted(r,'update')?btn('重链 cron','relink'):'')+'</div>',r);
 }
 async function logs(r){
   loading('运行日志',r);
   const res=r.type==='database'?await dbCall('logs',{id:r.job.id,limit:4000}):await shellCall(r.target,'artifacts',r.name);
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'读取日志失败');closeDrawer();return}
   if(r.type==='database'){
     return dbLogView(r,res);
   }
   artifactList(r,res,'logs');
 }
 async function artifacts(r){
   loading('成果物',r);
   const res=r.type==='database'?await dbCall('artifacts',{id:r.job.id}):await shellCall(r.target,'artifacts',r.name);
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'读取成果物失败');closeDrawer();return}
   artifactList(r,res,'data');
 }
 function artifactEntries(r,res,kind){
   const root='/cloud/deploy/monitor/';
   if(r.type==='database')return (res.items||[]).map(x=>({...x,kind:'data'}));
   if(kind==='logs')return (res.logs||[]).map(x=>({...x,kind:'log',path:root+'log/'+r.name+'/'+x.name}));
   return [...(res.data||[]).map(x=>({...x,kind:'data',path:root+'data/'+r.name+'/'+x.name})),
     ...(res.results||[]).filter(x=>x.name!=='last.exit').map(x=>({...x,kind:'result',path:root+'result/'+r.name+'/'+x.name}))];
 }
 function artifactList(r,res,kind){
   const items=artifactEntries(r,res,kind);
   state.artifacts=items;state.artifactKind=kind;
   const body=items.map((x,i)=>'<div class="sm-artifact"><span><b>'+e(x.name)+'</b><small>'+e(bytes(x.size))+' · '+e(date(x.mtime||x.modified_at))+'</small></span>'+
     (r.type==='database'&&kind==='data'?btn('打开目录','directory','data-art="'+i+'"') :btn('查看','artifact','data-art="'+i+'"'))+'</div>').join('');
   drawer((kind==='logs'?'运行日志':'成果物')+' · '+r.name,body||'<p class="sm-muted">暂无记录</p>',r);
 }
 async function artifact(r,i){
   const item=state.artifacts?.[i];if(!item)return;
   const res=await shellCall(r.target,'read',r.name,item.name,item.kind||(state.artifactKind==='logs'?'log':'data'));
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'读取文件失败');return}
   if(res.binary){
     drawer(item.name,'<p>二进制文件 · '+e(bytes(res.size))+'</p><p class="sm-muted">在 SSH 文件管理器中查看。</p>'+btn('打开所在目录','directory','data-art="'+i+'"'),r);return;
   }
   drawer(item.name,(res.truncated?'<p class="sm-muted">内容已截断</p>':'')+'<pre class="sm-console">'+e(res.content||'')+'</pre>',r);
 }
 async function directory(r,i){
   if(!canAccess('monitor'))return msg('当前角色没有 SSH 终端访问权限');
   const item=state.artifacts?.[i];if(!item)return;
   const path=item.path||item.name||'';if(!path.startsWith('/'))return msg('未返回文件目录');
   const dir=path.slice(0,path.lastIndexOf('/'))||'/';
   closeDrawer();nav('monitor');
   try{
     const target=r.target,m=target.ssh_host_id?null:getAllMachines().find(x=>x.region===target.region&&x.role===target.role);
     const tab=target.ssh_host_id?await monConnectDirect(target.ssh_host_id):m?await monConnectMach(m.id):null;
     if(tab&&monTabs[tab]?.connected){monSetActiveTab(tab);await monFsOpenDir(dir)}
     else msg('SSH 连接未就绪');
   }catch(err){error(err,'打开目录失败')}
 }
 async function run(r){
   if(!permitted(r,'update'))return;
   if(r.type!=='database'&&!r.file.managed){drawer('执行一次 · '+r.name,'<p>请先同步到托管目录。</p>'+btn('同步到托管目录','sync','','primary'),r);return}
   if(r.type==='database'){
     if(!await cdpConfirm('使用已下发的配置执行一次？',{title:'执行一次'}))return;
     const res=await dbCall('run',{id:r.job.id});if(!res?.ok)return error(res,'执行失败');
     closeDrawer();return refreshActive();
   }
   drawer('执行一次 · '+r.name,'<form data-sm-form="run"><label>参数<input class="fi" name="args" placeholder="可留空"></label><button type="submit" class="sm-btn primary">确认执行</button></form>',r);
 }
 async function remove(r){
   if(!permitted(r,'delete')||(r.type!=='database'&&!r.file.managed))return;
   if(['running','submitted'].includes(r.status))return msg('脚本执行中，请结束后删除');
   state.proof=null;
   drawer('删除脚本 · '+r.name,'<div class="sm-step"><b>第 1 步 · 清理远端</b><p>移除远端任务与托管脚本，保留源文件和历史记录。</p>'+
     btn('确认清理远端','remove-remote','','danger')+'</div><div class="sm-step"><b>第 2 步 · 删除本系统配置</b><p>远端核验完成后可继续。</p>'+btn('删除本系统配置','forget','disabled','danger')+'</div>',r);
 }
 async function removeRemote(r){
   if(!permitted(r,'delete')||['running','submitted'].includes(r.status))return;
   if(!await cdpConfirm('清理 '+r.name+' 的远端托管脚本及定时任务？',{title:'清理远端',danger:true}))return;
   const res=r.type==='database'?await dbCall('delete_prepare',{id:r.job.id}):await shellCall(r.target,'remove_remote',r.name);
   if(!current(r)||state.drawer!==r)return;
   const proof=res?.delete_token||res?.receipt;
   if(!res?.ok||!(res.remote_verified||res.verified)||!proof){error(res,'远端清理未通过核验，系统配置已保留');return}
   state.proof=proof;
   void refreshActive();
   drawer('删除脚本 · '+r.name,'<div class="sm-step">'+badge('远端已核验','good')+'<p>远端清理完成。确认删除本系统配置？</p>'+btn('确认删除本系统配置','forget','','danger')+'</div>',r);
 }
 async function forget(r){
   if(!state.proof||!permitted(r,'delete'))return;
   if(!await cdpConfirm('删除 '+r.name+' 的本系统配置？',{title:'删除配置',danger:true}))return;
   const res=r.type==='database'?await dbCall('delete',{id:r.job.id,delete_token:state.proof}):await shellCall(r.target,'delete',r.name,state.proof);
   if(!res?.ok)return error(res,'删除配置失败');
   state.proof=null;closeDrawer();await refreshActive();
 }
 async function mutate(r,op){
   if(!permitted(r,op==='push'?'create':'update'))return;
   const labels={push:'将托管版本覆盖写回源文件？',pull:'将源文件覆盖到托管版本？',sync:'将源文件同步到托管目录？',
     'sync-db':'同步数据库任务配置并保留启停状态？',relink:'将源文件的 cron 指向托管脚本？',unschedule:'停用此脚本的定时计划？',apply:'下发当前任务配置？',pause:'停用此任务的远端 cron？'};
   if(!await cdpConfirm(labels[op],{title:'确认操作',danger:['push','pull','pause','unschedule'].includes(op)}))return;
   const res=r.type==='database'?await dbCall(op==='sync-db'?'sync':op,{id:r.job.id}):
      await shellCall(r.target,op,op==='sync'?'':r.name,op==='sync'?r.file.source||'':'');
   if(!current(r))return;
   if(!res?.ok && r.type==='database' && ['apply','sync-db'].includes(op) && res.source_candidates?.length>1){
     closeDrawer();
     return window.DatabaseCron.chooseSource(r.job,res.source_candidates,op==='apply'?'apply':'sync');
   }
   if(!res?.ok)return error(res,'操作失败');
   if(['push','pull','sync'].includes(op))state.compares.set(r.key,'一致');
   closeDrawer();
   if(r.type!=='database')await refreshTarget(r.target.region,r.target.role);else await refreshActive();
 }
 async function action(act,b){
   if(act==='close'){closeDrawer();return}
   if(act==='refresh')return refreshActive();
   if(act==='target-refresh'){chooseTarget();return}
   if(act==='bulk'){chooseTarget(true);return}
   if(act==='new'){newForm();return}
   if(act==='prev'||act==='next'){state.page+=act==='prev'?-1:1;renderRows();return}
   const r=b.dataset.index!=null?state.filtered[Number(b.dataset.index)]:state.drawer;
   if(!current(r))return;
   if(act==='more')return more(r);
   if(act==='check')return check(r);
   if(act==='db-log')return dbLog(r,Number(b.dataset.log));
   if(act==='detail')return detail(r);
   if(act==='edit')return edit(r);
   if(act==='plan')return plan(r);
   if(act==='compare')return compare(r);
   if(act==='logs')return logs(r);
   if(act==='artifacts')return artifacts(r);
   if(act==='artifact')return artifact(r,Number(b.dataset.art));
   if(act==='directory')return directory(r,Number(b.dataset.art));
   if(act==='run')return run(r);
   if(act==='delete')return remove(r);
   if(act==='remove-remote')return removeRemote(r);
   if(act==='forget')return forget(r);
   if(act==='source'){
     const res=await shellCall(r.target,'read',r.name,'','script');
     if(res?.ok&&current(r))drawer('脚本内容 · '+r.name,'<pre class="sm-console">'+e(res.content||'')+'</pre>',r);else error(res,'读取失败');
     return;
   }
   if(['push','pull','sync','unschedule','apply','pause','relink','sync-db'].includes(act))return mutate(r,act);
 }

 async function submit(form){
   const mode=form.dataset.smForm,fields=new FormData(form),r=state.drawer;
   if(mode==='bulk'){
     const target=state.targets[Number(fields.get('target'))];if(!target||!allow('update'))return;
     if(!await cdpConfirm('同步该机器 crontab 中的脚本到托管目录？源文件和 cron 保持不变。',{title:'批量同步'}))return;
     const res=await shellCall(target,'sync_all');if(!res?.ok)return error(res,'同步失败');
     closeDrawer();await refreshTarget(target.region,target.role);return;
   }
   if(mode==='target'){
     const target=state.targets[Number(fields.get('target'))];if(!target)return;
     const submitButton=form.querySelector('[type=submit]');submitButton.disabled=true;
     const ok=await refreshTarget(target.region,target.role);submitButton.disabled=false;
     if(ok)closeDrawer();return;
   }
   if(mode==='new'){
     const type=fields.get('type');
     if(!allow('create'))return;
     if(type==='database'){closeDrawer();window.DatabaseCron?.openNew(state.permissions);return}
     const target=state.targets[Number(fields.get('target'))];if(!target)return;
     let name=String(fields.get('name')||'').trim();
     if(!name)return;
     if(!/\.(sh|bash|py)$/i.test(name))name+=type==='python'?'.py':'.sh';
     if(!/^[A-Za-z0-9._-]+$/.test(name)||name==='.'||name==='..')return msg('脚本名称只能包含字母、数字、点、下划线和中划线');
     if((type==='python'&&!/\.py$/i.test(name))||(type==='shell'&&/\.py$/i.test(name)))return msg('脚本扩展名与类型不一致');
     const res=await shellCall(target,'create',name,String(fields.get('content')||''),'script');
     if(!res?.ok)return error(res,'保存失败');
     closeDrawer();await refreshTarget(target.region,target.role);return;
   }
   if(!current(r))return;
   let op,content='';
   if(mode==='edit'&&permitted(r,'update')){op='save';content=String(fields.get('content')||'')}
   else if(mode==='run'&&permitted(r,'update')){op='run';content=String(fields.get('args')||'')}
   else if(mode==='plan'&&permitted(r,'update')){
     const cron=String(fields.get('cron')||'').trim();
     if(cron.split(/\s+/).length!==5)return msg('请填写五段 cron 表达式');
     op='schedule';content=JSON.stringify({cron,args:String(fields.get('args')||'').split('\n').map(x=>x.trim()).filter(Boolean)});
   }else return;
   const button=form.querySelector('[type=submit]');if(button)button.disabled=true;
   const res=await shellCall(r.target,op,r.name,content);
   if(button)button.disabled=false;
   if(!res?.ok)return error(res,'操作失败');
   closeDrawer();await refreshTarget(r.target.region,r.target.role);
 }
 
 function dbCompareHtml(comparison){
   const c=comparison||{}, labels={in_sync:'配置一致',drift:'配置有差异',draft:'待下发',unknown:'无法核验'};
   const tone={in_sync:'good',drift:'warn',draft:'muted',unknown:'bad'};
   return '<div class="sm-step">'+badge(labels[c.status]||'无法核验',tone[c.status]||'muted')+
     (c.checked_at?'<p>核验时间 '+e(date(c.checked_at))+'</p>':'')+
     (Array.isArray(c.details)?'<ul>'+c.details.map(x=>'<li>'+e(x)+'</li>').join('')+'</ul>':'')+'</div>';
 }
 function diffMarkup(left,right,side){
   const a=String(left??'').split('\n').slice(0,300),b=String(right??'').split('\n').slice(0,300);
   const dp=Array.from({length:a.length+1},()=>new Uint16Array(b.length+1));
   for(let i=a.length-1;i>=0;i--)for(let j=b.length-1;j>=0;j--)dp[i][j]=a[i]===b[j]?dp[i+1][j+1]+1:Math.max(dp[i+1][j],dp[i][j+1]);
   const sameA=new Set(),sameB=new Set();let i=0,j=0;
   while(i<a.length&&j<b.length){
     if(a[i]===b[j]){sameA.add(i++);sameB.add(j++)}
     else if(dp[i+1][j]>=dp[i][j+1])i++;else j++;
   }
   const lines=side?b:a,same=side?sameB:sameA;
   return lines.map((line,k)=>'<span class="sm-diff-line '+(same.has(k)?'':'changed')+'">'+e(line||' ')+'</span>').join('\n');
 }
 function dbLogView(r,res){
   const entries=res.entries||[];state.dbLogs=entries;
   const text=Array.isArray(res.lines)?res.lines.join('\n'):res.text||'';
   drawer('运行日志 · '+r.name,'<div class="sm-artifacts">'+entries.map((x,i)=>btn(x.name,'db-log','data-log="'+i+'"')).join('')+'</div>'+
     (res.truncated?'<p class="sm-muted">仅显示日志尾部</p>':'')+'<pre class="sm-console">'+e(text||'暂无日志')+'</pre>'+btn('刷新日志','logs'),r);
 }
 async function dbLog(r,i){
   const entry=state.dbLogs?.[i];if(!entry)return;
   const res=await dbCall('logs',{id:r.job.id,name:entry.name,limit:4000});
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok)return error(res,'读取日志失败');
   dbLogView(r,res);
 }
 async function check(r){
   loading('核验状态',r);
   const res=r.type==='database'?await dbCall('check',{id:r.job.id}):await shellCall(r.target,'status',r.name);
   if(!current(r)||state.drawer!==r)return;
   if(!res?.ok){error(res,'核验失败');closeDrawer();return}
   const v=r.type==='database'?res.item?.state||{}:res.status||{};
   const names={healthy:'成功',running:'运行中',submitted:'已提交',failed:'失败',disabled:'已停用',waiting:'等待执行',
     overdue:'执行超期',missing:'缺少定时任务',changed:'配置有差异',daemon:'调度服务不可用',unknown:'无法核验'};
   const info=[['状态',names[v.status]|| (v.running?'运行中':v.last_exit==null?'未执行':v.last_exit===0?'成功':'失败')],
     ['执行计划',r.type==='database'?r.plan:formatPlan(v.cron)],['最近执行',date(v.finished_at||v.last_run)],['退出码',v.exit_code??v.last_exit??'—']];
   drawer('核验状态 · '+r.name,'<dl class="sm-facts">'+info.map(([k,val])=>'<dt>'+e(k)+'</dt><dd>'+e(val)+'</dd>').join('')+'</dl>'+btn('刷新状态','check'),r);
   await refreshActive();
 }
 return {renderPage,refreshActive,refreshTarget,normalize,formatPlan,date,artifactEntries,diffMarkup};
})();
