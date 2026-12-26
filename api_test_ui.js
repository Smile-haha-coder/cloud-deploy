/* Swagger workbench. Server data and response text always cross an escaping boundary. */
'use strict';
(() => {
  const secret = /password|passwd|token|secret|authorization|cookie|(?:private|api|access)[-_]?key|credential/i;
  const safeKey = key => key && !['constructor','prototype','__proto__'].includes(key);
  const json = value => JSON.stringify(value,null,2);
  const clone = value => JSON.parse(JSON.stringify(value));
  const h = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function extract(body, path){
    if(!/^\$(?:\.[\w-]+|\[\d+\])*$/.test(path))throw Error('路径格式示例：$.data.list[0].id');
    for(const key of path.slice(1).match(/[\w-]+/g)||[]){
      if(!safeKey(key)||body==null||!Object.hasOwn(Object(body),key))throw Error('未找到 '+path);
      body=body[key];
    }
    if(body==null)throw Error('提取值为空');
    return typeof body==='object'?JSON.stringify(body):String(body);
  }
  const diff = (old,next) => {
    const byId=new Map(old.map(op=>[op.id,op]));
    let added=0,changed=0;
    for(const op of next){
      if(!byId.has(op.id))added++;
      else if(json(byId.get(op.id))!==json(op))changed++;
      byId.delete(op.id);
    }
    return {added,changed,removed:byId.size};
  };
  function makeDraft(op){
    const params=clone(op.params||[]).map(x=>({...x,on:x.required||x.value!==''}));
    return {url:'{{baseUrl}}'+op.path,method:op.method,params,body:op.body||'',contentType:op.contentType||'',
      auth:'',credential:'',keyName:'X-API-Key',timeout:20,caseIndex:-1};
  }
  const encode = value => encodeURIComponent(value).replace(/%7B%7B([^%]+?)%7D%7D/gi,'{{$1}}');
  const pair = (key,value) => encode(key)+'='+encode(value);
  function requestParts(draft, common){
    let url=draft.url;
    const headers={...common}, form=[],query=[];
    if(draft.auth==='none'){
      for(const name of Object.keys(headers))if(name.toLowerCase()==='authorization')delete headers[name];
    }
    const putHeader=(name,value)=>{
      for(const key of Object.keys(headers))if(key.toLowerCase()===name.toLowerCase())delete headers[key];
      headers[name]=value;
    };
    for(const row of draft.params.filter(r=>r.on && r.name)){
      const value=String(row.value??'');
      if(row.required&&!value&&row.type!=='file')throw Error('请填写 '+row.name);
      if(row.in==='path')url=url.split('{'+row.name+'}').join(encode(value));
      if(row.in==='query')query.push(pair(row.name,value));
      if(row.in==='header'&&safeKey(row.name))putHeader(row.name,value);
      if(row.in==='formData')form.push(row);
      if(row.in==='cookie')throw Error('代理不转发 Cookie，请改用接口令牌');
    }
    if(/\{[^{}]+\}/.test(url.replace(/\{\{[^{}]+\}\}/g,'')))throw Error('请填写路径参数');
    if(query.length)url+=(url.includes('?')?'&':'?')+query.join('&');
    if(draft.auth==='Bearer')putHeader('Authorization','Bearer '+draft.credential);
    if(draft.auth==='Basic')putHeader('Authorization','Basic '+btoa(unescape(encodeURIComponent(draft.credential))));
    if(draft.auth==='API Key'&&safeKey(draft.keyName))putHeader(draft.keyName,draft.credential);
    let body=draft.body;
    if(draft.contentType==='application/x-www-form-urlencoded')body=form.map(r=>pair(r.name,r.value)).join('&');
    if(draft.contentType)putHeader('Content-Type',draft.contentType);
    return {url,method:draft.method,headers,body,form};
  }
  if(typeof module==='object'&&module.exports){module.exports={extract,diff,makeDraft,requestParts,h};return}
  const root=document.getElementById('page-api-test');
  if(!root)return;
  const $=id=>root.querySelector('#at-'+id);
  const option=(value,label,current)=>`<option value="${h(value)}" ${String(value)===String(current)?'selected':''}>${h(label)}</option>`;
  const options=(values,current)=>values.map(v=>option(v,v,current)).join('');
  const btn=(action,label,cls='',perm='read',extra='')=>`<button type="button" data-do="${action}" data-acl-action="${perm}" class="at-btn ${cls}" ${extra}>${label}</button>`;
  const input=(id,value='',placeholder='',type='text')=>`<input id="at-${id}" type="${type}" value="${h(value)}" placeholder="${h(placeholder)}" autocomplete="off">`;
  const area=(id,value,rows=5)=>`<textarea id="at-${id}" rows="${rows}" spellcheck="false">${h(value)}</textarea>`;
  const tabs=(action,items,selected)=>items.map(v=>btn(action,h(v),selected===v?'selected':'','read',`data-value="${h(v)}"`)).join('');
  const readJson=id=>{
    let v;
    try{v=JSON.parse($(id).value||'{}')}catch{throw Error('请检查 JSON 格式')}
    if(!v||Array.isArray(v)||typeof v!=='object')throw Error('请填写 JSON 对象');
    return v;
  };
  const notice=(msg,type='ok')=>toast(type,'接口测试',String(msg));
  let s;
  function reset(){
    s?.controller?.abort();
    s={projects:[],globals:{},runtime:{},session:{},drafts:new Map(),env:0,mode:'全部',query:'',tab:'参数',out:'响应',files:new Map()};
    root.replaceChildren();
  }
  window.apiTestReset=reset;
  reset();
  async function api(path,method='GET',data,signal){
    const context=s;
    const headers=data?{'Content-Type':'application/json'}:{};
    const r=await fetch('/api/v1/api-test/'+path,{method,headers:window.cdpAccountHeaders?.(headers)||headers,
      body:data?JSON.stringify(data):undefined,cache:'no-store',signal});
    if(r.status===401)window.cdpSessionExpired?.();
    if(context!==s)throw Error('登录状态已变更');
    const v=await r.json().catch(()=>({}));
    if(!r.ok||!v.ok)throw Error(v.error||'HTTP '+r.status);
    return v;
  }
  function fail(e){
    const msg=e.name==='AbortError'?'已停止等待，目标服务可能已收到请求':e.message;
    if($('error'))$('error').textContent=msg;
    else notice(msg,'err');
  }
  function dialog(title,content,ok,handler,perm='read'){
    root.querySelector('dialog')?.remove();
    root.insertAdjacentHTML('beforeend',`<dialog><div class="at-line"><strong>${h(title)}</strong><span class="at-grow"></span>${btn('close','✕')}</div>
      <div class="at-dialog-body">${content}</div><div id="at-error"></div>
      <div class="at-line at-end">${btn('close','关闭')}${ok?btn('accept',ok,'primary',perm):''}</div></dialog>`);
    const d=root.querySelector('dialog');
    d.onclose=()=>d.remove();
    s.accept=async()=>{await handler();d.close()};
    d.showModal();
  }
  const env=()=>s.p.envs[s.env];
  const scope=()=>s.p.id+':'+env().name;
  const currentVars=()=>s.session[scope()]||{};
  const config=()=>s.p.configs[s.op.id]||{};
  const invalidate=()=>{s.snap=null;s.result=null;s.out='响应'};
  async function start(){
    if(s.uid===getActiveUserId()&&s.ready)return;
    reset();
    s.uid=getActiveUserId();
    root.innerHTML='<div class="at-empty">正在加载接口项目…</div>';
    const [projects,globals]=await Promise.all([api('projects'),api('globals')]);
    s.projects=projects.items;s.globals=globals.vars;
    await load(s.projects[0]?.id);
    s.ready=true;
  }
  window.apiTestRender=()=>start().catch(e=>{root.textContent=e.message;fail(e)});
  async function load(pid,oid,ci){
    s.p=pid?(await api('projects/'+pid)).item:null;
    s.env=0;s.mode='全部';s.query='';s.drafts.clear();s.files.clear();
    selectOp(s.p?.operations.find(x=>x.id===oid)||s.p?.operations[0],ci);
  }
  function selectOp(op,ci){
    invalidate();
    s.op=op;s.d=null;
    if(op){
      const saved=config().cases?.[ci];
      s.d=saved?{...makeDraft(op),...clone(saved),caseIndex:ci}:s.drafts.get(op.id)||makeDraft(op);
      s.drafts.set(op.id,s.d);
      s.tab=s.d.body&&!s.d.params.some(r=>r.in==='path')?'Body':'参数';
    }
    paint();
  }
  async function save(project=s.p){
    const v=await api('projects'+(project.id?'/'+project.id:''),project.id?'PATCH':'POST',project);
    s.p=v.item;
    const entry={id:s.p.id,title:s.p.title,count:s.p.operations.length};
    const index=s.projects.findIndex(p=>p.id===entry.id);
    if(index<0)s.projects.push(entry);else s.projects[index]=entry;
    if(s.op)s.op=s.p.operations.find(op=>op.id===s.op.id);
    invalidate();
  }
  function paint(){
    const p=s.p;
    root.innerHTML=`<div class="at-work">
      <div class="at-line at-toolbar">
        <strong>接口测试</strong>
        ${p?`<select id="at-project" aria-label="项目">${s.projects.map(x=>option(x.id,x.title,p.id)).join('')}</select>
        <select id="at-env" aria-label="环境">${p.envs.map((x,i)=>option(i,x.name,s.env)).join('')}</select>
        ${btn('settings','环境与变量')}${btn('signature','公共签名')}${btn('sync','同步','', 'update')}`:''}
        <span class="at-grow"></span>${btn('history','历史') }${btn('targets','目标地址') }${btn('import','＋ 导入文档','primary','create')}
      </div>
      ${p?`<div class="at-grid"><aside>
        <div class="at-line">${input('search',s.query,'搜索名称、路径、方法')}</div>
        <div class="at-tabs">${tabs('mode',['全部','收藏'],s.mode)}<small>${p.operations.length} 个接口</small></div>
        <div id="at-tree"></div></aside>
        <div id="at-editor"></div></div>`:`<div class="at-empty"><div class="at-symbol">{ }</div>
        <h2>导入第一份接口文档</h2>
        <p>粘贴 Swagger UI 或 OpenAPI 地址，也可选择本地 JSON / YAML 文件。</p>
        ${btn('import','导入 Swagger','primary','create')}<p>远程导入或发送请求前，请先由管理员配置「目标地址」。</p></div>`}
      </div>`;
    if(p){tree();editor()}
  }
  function tree(){
    const groups=new Map();
    s.p.operations.forEach((op,i)=>{
      const starred=s.p.configs[op.id]?.favorite;
      if(s.mode==='收藏'&&!starred)return;
      if(![op.path,op.method,op.summary,op.tag,op.group].join(' ').toLowerCase().includes(s.query.toLowerCase()))return;
      const name=[op.group,op.tag].filter(Boolean).join(' / ')||'未分组';
      if(!groups.has(name))groups.set(name,[]);
      groups.get(name).push(`<button type="button" class="at-op ${s.op===op?'active':''}" data-do="op" data-value="${i}" title="${h(op.path)}">
        <b data-verb="${h(op.method)}">${h(op.method)}</b><span>${starred?'★ ':''}${h(op.summary||op.path)}<small>${h(op.path)}</small></span></button>`);
    });
    $('tree').innerHTML=[...groups].map(([name,items])=>`<details open><summary>${h(name)} · ${items.length}</summary>${items.join('')}</details>`).join('')||'<p>没有匹配的接口</p>';
    $('tree').querySelector('.active')?.scrollIntoView?.({block:'nearest'});
  }

  function editor(){
    const {op,d}=s;
    if(!op){$('editor').textContent='文档中没有可用的 HTTP 接口';return}
    const c=config();
    $('editor').innerHTML=`<section>
      <div class="at-line">${btn('star',c.favorite?'★':'☆','at-star','update','title="收藏接口"')}
        <strong class="at-grow">${h(op.summary||op.path)}</strong>
        <select id="at-case" aria-label="测试用例">${option(-1,'文档示例',d.caseIndex)}${(c.cases||[]).map((x,i)=>option(i,x.name,d.caseIndex)).join('')}</select>
        ${btn('case','保存用例','','update')}</div>
      ${op.description?`<details><summary>接口说明</summary><p>${h(op.description)}</p></details>`:''}
      <div class="at-line at-address"><select id="at-method" aria-label="请求方法">${options(['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'],d.method)}</select>
        ${input('url',d.url,'{{baseUrl}}/path')}
        ${s.controller?btn('cancel','取消等待'):btn('send','发送 ↗','primary','send')}</div>
      <div class="at-tabs">${tabs('tab',['参数','Headers','Body','Auth','Pre-request','响应提取'],s.tab)}</div>
      <div id="at-fields"></div>
      <div class="at-line at-actions">${btn('reset','恢复示例')}${btn('preview','签名预览')}${btn('curl','复制 cURL')}
        <span class="at-grow"></span><small>超时（秒）</small>${input('timeout',d.timeout,'','number')}</div>
    </section><section id="at-output"></section>`;
    fields();output();
    root.querySelectorAll('input,textarea,select,button[data-do]').forEach(el=>{if(!['cancel','out'].includes(el.dataset.do)&&s.controller)el.disabled=true});
    if(!s.controller)root.querySelectorAll('.at-toolbar button,.at-toolbar select,aside input,aside button').forEach(el=>el.disabled=false);
  }
  function fields(){
    const {d,op,tab}=s;
    let view='';
    if(['参数','Headers'].includes(tab)){
      const header=tab==='Headers';
      view=d.params.map((r,i)=>{
        if((r.in==='header')!==header)return '';
        const label=(r.required?'必填 · ':'')+(r.description||r.type||'值');
        return `<div class="at-row" data-index="${i}" title="${h(label)}">
          <input type="checkbox" data-key="on" ${r.on?'checked':''} ${r.required?'disabled':''} aria-label="启用">
          <select data-key="in" ${header||r.required?'disabled':''}>${options(header?['header']:['query','path','formData','cookie'],r.in)}</select>
          <input data-key="name" placeholder="名称" value="${h(r.name)}" ${r.required?'readonly':''}>
          ${r.type==='file'?`<label>${h(s.files.get(r)?.name||'选择文件')}<input type="file" data-key="file"></label>`:
          `<input data-key="value" type="${secret.test(r.name)?'password':'text'}" value="${h(r.value)}" placeholder="${h(label)}" list="at-choices-${i}" autocomplete="off">
          <datalist id="at-choices-${i}">${options(r.enum||[],'')}</datalist>`}
          ${r.required?'<b title="必填">*</b>':btn('remove','×','','read',`data-value="${i}"`)}</div>`;
      }).join('')+btn('add',header?'＋ 请求头':'＋ 参数');
      if(header)view+='<p>同名参数覆盖公共请求头。鉴权建议使用变量，例如 Bearer {{token}}。</p>';
    }else if(tab==='Body'){
      const types=[...new Set(['','application/json','application/x-www-form-urlencoded','multipart/form-data','text/plain',d.contentType])];
      view=`<div class="at-line"><select id="at-contentType">${types.map(v=>option(v,v||'无 Content-Type',d.contentType)).join('')}</select>${btn('format','格式化 JSON')}</div>`+
        (/form/.test(d.contentType)?'<p>在「参数」中填写 formData 字段及文件。</p>':area('body',d.body,9));
    }else if(tab==='Auth'){
      view=`<div class="at-line"><select id="at-auth">${option('','使用公共请求头',d.auth)}${option('none','不带公共 Authorization',d.auth)}${options(['Bearer','Basic','API Key'],d.auth)}</select>
        ${d.auth==='API Key'?input('keyName',d.keyName):''}
        ${d.auth&&d.auth!=='none'?input('credential',d.credential,d.auth==='Basic'?'用户名:密码':'{{token}} 或临时凭据','password'):''}</div>
        <p>这里填写的凭据仅用于当前请求，不会随用例保存。</p>`;
    }else if(tab==='Pre-request'){
      view=`<label><input type="checkbox" id="at-inherit" ${config().inherit===false?'':'checked'}> 继承公共脚本和签名</label>
        ${area('pre',config().script||'',8)}<div class="at-line">${btn('example','插入示例') }${btn('keep','保存脚本','primary','update')}</div>
        <p>支持受限 JavaScript 和 pm.* 常用接口。密钥通过 pm.environment.get("appSecret") 读取。</p>`;
    }else{
      view=`<p>每行一条规则，例如 token=$.data.accessToken 。仅 2xx 响应生效，提取结果保留在当前环境内存。</p>
      ${area('extract',config().extract||'',5)}${btn('keep','保存规则','primary','update')}`;
    }
    $('fields').innerHTML=view;
  }
  const example=`const timestamp = Date.now().toString();
const nonce = crypto.uuid();
const appId = pm.environment.get("appId");
const secret = pm.environment.get("appSecret");
const sign = crypto.hmacSHA256(appId + timestamp + nonce + pm.request.body.raw, secret);
pm.request.headers.upsert({key:"appId", value:appId});
pm.request.headers.upsert({key:"timestamp", value:timestamp});
pm.request.headers.upsert({key:"nonce", value:nonce});
pm.request.headers.upsert({key:"sign", value:sign});`;
  function output(){
    const {result:r,snap:a,out}=s;
    if(!$('output'))return;
    let value='';
    if(out==='响应'&&r){
      value=r.binary?r.bodyBase64:r.body;
      if(!r.binary)try{value=json(JSON.parse(value))}catch{}
    }
    if(out==='响应头'&&r)value=json(r.headers);
    if(out==='实际请求'&&a)value=json({method:a.method,url:a.url,headers:a.headers,body:a.bodyBase64?'[文件数据]':a.body});
    if(out==='脚本日志'&&a)value=(a.logs||[]).join('\n')||'没有日志';
    if(out==='签名'&&a)value=json({原文:a.signingSource||undefined,签名:a.signature||undefined,请求头:a.headers,地址:a.url});
    if(value&&a&&out!=='响应'){
      const sensitive=[...Object.entries({...s.globals,...s.runtime,...env().vars,...currentVars()}).filter(([k])=>secret.test(k)).map(([,v])=>v),s.d.credential,a.headers?.Authorization];
      for(const v of sensitive)if(v)value=String(value).replaceAll(String(v),'••••••');
    }
    $('output').innerHTML=`<div class="at-line"><div class="at-tabs">${tabs('out',['响应','响应头','实际请求','签名','脚本日志'],out)}</div>
      <span class="at-grow"></span>${r?`<b class="${r.status>=400?'at-bad':'at-good'}">${h(r.status)} ${h(r.statusText)}</b><small>${r.durationMs} ms · ${r.size} B</small>`:''}
      ${btn('expand','⛶','','read','title="放大结果"')}</div>
      <pre>${h(value|| (s.controller?'正在请求…':r?'无内容':'发送请求后在这里查看结果'))}</pre>`;
  }
  function editConfig(){
    if(!Object.hasOwn(s.p.configs,s.op.id))s.p.configs[s.op.id]={};
    return s.p.configs[s.op.id];
  }
  function settings(){
    const p=s.p;
    dialog('项目与环境',`<label>项目名称${input('title',p.title)}</label>
      <label>环境列表 · 每个环境设置 name、baseUrl、vars${area('envs',json(p.envs),8)}</label>
      <div class="at-pair"><label>个人全局变量${area('globals',json(s.globals))}</label>
      <label>项目变量${area('vars',json(p.vars))}</label></div>
      <label>公共请求头 · 例如 {"Authorization":"Bearer {{token}}"}${area('headers',json(p.headers),3)}</label>
      <label>当前环境的临时变量 · 仅保存在本页内存${area('session','{}',3)}</label>
      <p>当前已设置：${h(Object.keys(currentVars()).join('、')||'无')}。密钥、Token 只填在临时变量中，空对象保留已有值。</p>
      <div class="at-line">${btn('sessionOnly','仅应用临时变量')}${btn('clearSession','清除临时变量')}${btn('delete','删除项目','at-bad','delete')}</div>`,
      '保存设置',async()=>{
        const envs=JSON.parse($('envs').value);
        if(!Array.isArray(envs)||!envs.length||envs.some(e=>!e?.name?.trim()||typeof e.baseUrl!=='string'||!e.vars||Array.isArray(e.vars)||typeof e.vars!=='object')||new Set(envs.map(e=>e.name)).size!==envs.length)
          throw Error('环境需包含唯一 name、baseUrl 字符串和 vars 对象');
        const vars=readJson('vars'),globals=readJson('globals'),headers=readJson('headers'),session=readJson('session');
        if([vars,globals,...envs.map(e=>e.vars)].some(map=>Object.entries(map).some(([k,v])=>secret.test(k)&&v)))
          throw Error('请将密钥和 Token 放入临时变量');
        const old=env().name;
        await save({...p,title:$('title').value,envs,vars,headers});
        s.globals=(await api('globals','PATCH',{vars:globals})).vars;
        s.env=Math.max(0,envs.findIndex(e=>e.name===old));
        s.session[scope()]={...currentVars(),...session};
        paint();notice('设置已保存');
      },'update');
  }
  function signing(){
    const a=s.p.sign||{};
    dialog('项目公共签名',`<label>请求前脚本（先执行公共脚本，再执行接口脚本）${area('script',s.p.script||'',7)}</label>
      ${btn('example','插入 HMAC-SHA256 示例')}
      <div class="at-pair"><label>追加签名规则<select id="at-alg">${option('','关闭',a.algorithm)}${options(['MD5','SHA256','HMAC-SHA256','HMAC-SHA1'],a.algorithm)}</select></label>
      <label>输出格式<select id="at-fmt">${options(['hex','upper','base64'],a.format)}</select></label></div>
      <label>签名原文模板${input('source',a.source??'{{method}}{{path}}{{sorted}}{{body}}')}</label>
      <small>支持 {{body}}、{{query}}、{{sorted}}、{{path}}、{{method}} 和环境变量。</small>
      <label>HMAC 密钥变量${input('secret',a.secret||'{{appSecret}}')}</label>
      <div class="at-pair"><label>写入位置<select id="at-target">${options(['header','query','body'],a.target)}</select></label>
      <label>字段名称${input('name',a.name||'sign')}</label></div>`,'保存签名',async()=>{
        const sign={algorithm:$('alg').value,source:$('source').value,secret:$('secret').value,target:$('target').value,name:$('name').value,format:$('fmt').value};
        if(sign.secret&&!/^\{\{[^{}]+\}\}$/.test(sign.secret))throw Error('请填写变量引用，例如 {{appSecret}}');
        await save({...s.p,script:$('script').value,sign});paint();notice('公共签名已保存');
      },'update');
  }
  async function targets(){
    const v=await api('targets');
    dialog('允许访问的目标',`<p>每行填写一个完整来源，例如 https://test.example.com:8443 。文档与接口来源分别配置，仅添加授权的测试服务。</p>
      ${area('targets',v.items.join('\n'),9)}`,isAdmin()?'保存目标':'',async()=>{
      await api('targets','PATCH',{items:$('targets').value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean)});
      notice('目标地址已保存');
    });
    $('targets').readOnly=!isAdmin();
  }
  function importing(sync){
    const old=sync?s.p:null;
    dialog(sync?'同步接口文档':'导入 Swagger / OpenAPI',`<label>文档地址${input('src',old?.url,'https://test.example.com/swagger-ui/index.html')}</label>
      <label>或选择本地文档<input id="at-file" type="file" accept=".json,.yaml,.yml"></label>
      <label>分组（留空导入全部）${input('group',old?.group,'可选')}</label>
      <label>文档鉴权 · 仅本次导入${input('authDoc','','Bearer …','password')}</label>
      <p>支持 Swagger 2.0、OpenAPI 3.x、Knife4j。远程地址需要在「目标地址」中授权。</p>`,
      sync?'检查变更':'解析并导入',async()=>{
        const file=$('file').files[0],group=$('group').value.trim(),url=file?'':$('src').value.trim();
        if(!file&&!url)throw Error('请填写地址或选择文档');
        if(file?.size>8*1024*1024)throw Error('文档不能超过 8 MB');
        const credential=$('authDoc').value;
        const result=await api('import','POST',{url,group,sync,text:file?await file.text():'',headers:credential?{Authorization:credential}:{}});
        if(!result.operations?.length)throw Error('未解析到接口，请检查文档地址或分组');
        const {title,baseUrl='',groups=[],operations}=result;
        if(old){
          const change=diff(old.operations,operations);
          if(!confirm(`新增 ${change.added} · 变更 ${change.changed} · 移除 ${change.removed}。保留原环境、签名和已保存的用例，继续同步？`))return;
        }
        const project=old||{title:title||'新项目',envs:[{name:'测试环境',baseUrl,vars:{}}],vars:{},headers:{},configs:{},script:'',sign:{}};
        const previous=s.op?.id;
        await save({...project,url,baseUrl,group,groups,operations});
        s.env=0;s.query='';s.mode='全部';s.drafts.clear();s.files.clear();
        selectOp(s.p.operations.find(o=>o.id===previous)||s.p.operations[0]);
        notice(`已导入 ${operations.length} 个接口。${(result.warnings||[]).join(' ')}`);
      },sync?'update':'create');
  }

  async function snapshot(){
    if(s.snap)return s.snap;
    const {d,p}=s,c=config(),base=env();
    const parts=requestParts(d,p.headers);
    const inherited=c.inherit!==false;
    const scripts=[inherited?p.script:'',c.script||''];
    const sign=inherited?p.sign:{};
    const environment={...base.vars,baseUrl:base.baseUrl,...currentVars()};
    const globals={...s.globals,...s.runtime};
    const fields={...parts,globals,env:environment,vars:{},scripts,sign};
    fields.globals={...globals,...p.vars};
    const multi=d.contentType==='multipart/form-data';
    if(multi){
      if(scripts.some(v=>v?.trim())||sign?.source?.includes('{{body}}')&&sign?.algorithm||sign?.target==='body'&&sign?.algorithm)
        throw Error('文件请求暂不支持正文签名和前置脚本，请关闭继承或改用请求头签名');
      fields.body=JSON.stringify(parts.form.map(row=>String(row.value??'')));
    }
    const prepared=await window.ApiTestEngine.prepare(fields);
    if(prepared.unresolved?.length)throw Error('变量未定义：'+prepared.unresolved.join('、'));
    if(!/^https?:\/\//i.test(prepared.url))throw Error('请先在「环境与变量」配置 baseUrl');
    if(multi){
      const form=new FormData(),values=JSON.parse(prepared.body);
      for(const [i,row] of parts.form.entries()){
        if(row.type==='file'&&!s.files.has(row))throw Error('请选择文件：'+row.name);
        form.append(row.name,row.type==='file'?s.files.get(row):values[i]);
      }
      const response=new Response(form);
      const bytes=new Uint8Array(await response.arrayBuffer());
      if(bytes.length>10*1024*1024)throw Error('表单不能超过 10 MB');
      let binary='';
      for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
      prepared.bodyBase64=btoa(binary);delete prepared.body;
      prepared.headers['Content-Type']=response.headers.get('Content-Type');
    }
    if(d!==s.d)throw Error('当前接口已切换');
    for(const [k,v] of Object.entries(prepared.env||{}))if(safeKey(k)&&v!==environment[k])s.session[scope()]={...currentVars(),[k]:v};
    for(const [k,v] of Object.entries(prepared.globals||{}))if(safeKey(k)&&v!==fields.globals[k])s.runtime[k]=v;
    s.snap=prepared;
    return prepared;
  }
  function applyExtraction(r){
    if(r.status<200||r.status>=300||!config().extract?.trim())return;
    try{
      const body=JSON.parse(r.body),values={};
      for(const line of config().extract.split(/\r?\n/).filter(x=>x.trim())){
        const [key,path]=line.split('=').map(v=>v.trim());
        if(!safeKey(key)||!path)throw Error('规则应为 变量名=$.字段');
        values[key]=extract(body,path);
      }
      s.session[scope()]={...currentVars(),...values};
      notice('已更新 '+Object.keys(values).join('、'));
    }catch(e){notice('提取失败，原值已保留。'+e.message,'warn')}
  }
  async function send(){
    if(s.controller)return;
    if(s.result)invalidate();
    const a=await snapshot();
    if(s.controller)return;
    if(a.method==='DELETE'&&!confirm('确认向该测试服务发送 DELETE 请求？'))return;
    const controller=s.controller=new AbortController();
    s.out='响应';editor();
    try{
      const {url,method,headers,body,bodyBase64}=a;
      const result=await api('send','POST',{url,method,headers,body,bodyBase64,timeout:Number(s.d.timeout)||20,
        projectId:s.p.id,operationId:s.op.id,caseIndex:s.d.caseIndex},controller.signal);
      if(controller!==s.controller)return;
      s.result=result;applyExtraction(result);
      if(result.historyWarning)notice(result.historyWarning,'warn');
    }catch(e){s.snap=null;throw e}
    finally{if(controller===s.controller){s.controller=null;editor()}}
  }
  async function history(){
    const rows=(await api('history')).items;
    dialog('最近调用 · 仅记录摘要',rows.map((r,i)=>`<div class="at-line"><div class="at-grow"><b>${h(r.method)} · ${h(r.status)}</b> ${h(r.origin)}<small>${h(new Date(r.at).toLocaleString())} · ${h(r.operationId)} · ${h(r.durationMs)} ms</small></div>
      ${btn('restore','载入接口','','read',`data-value="${i}"`)}</div>`).join('')||'<p>还没有调用记录</p>');
    s.rows=rows;
  }
  async function action(key,value){
    if(s.controller&&key!=='cancel'&&key!=='out')return;
    switch(key){
      case 'accept':return s.accept();
      case 'close':return root.querySelector('dialog')?.close();
      case 'import':case 'sync':return importing(key==='sync');
      case 'targets':return targets();
      case 'settings':return settings();
      case 'signature':return signing();
      case 'sessionOnly':
        s.session[scope()]={...currentVars(),...readJson('session')};
        invalidate();paint();notice('临时变量已应用');return;
      case 'clearSession':delete s.session[scope()];s.runtime={};invalidate();paint();return;
      case 'history':return history();
      case 'restore':{
        const row=s.rows[+value];
        await load(row.projectId,row.operationId,row.caseIndex);
        if(s.op?.id!==row.operationId)notice('接口已移除，当前显示项目中的首个接口','warn');
        return;
      }
      case 'delete':
        if(confirm('删除本人的这个测试项目及已保存用例？')){
          await api('projects/'+s.p.id,'DELETE');
          s.projects=s.projects.filter(p=>p.id!==s.p.id);
          await load(s.projects[0]?.id);
        }
        return;
      case 'mode':s.mode=value;paint();return;
      case 'op':selectOp(s.p.operations[+value]);return;
      case 'star':editConfig().favorite=!config().favorite;await save();paint();return;
      case 'tab':s.tab=value;editor();return;
      case 'out':s.out=value;output();return;
      case 'add':s.d.params.push({name:'',in:s.tab==='Headers'?'header':'query',on:true,value:''});invalidate();fields();return;
      case 'remove':s.d.params.splice(+value,1);invalidate();fields();output();return;
      case 'reset':s.drafts.delete(s.op.id);selectOp(s.op);return;
      case 'format':s.d.body=json(JSON.parse(s.d.body));invalidate();fields();return;
      case 'example':{
        const target=$('script')||$('pre');
        target.value+=(target.value?'\n':'')+example;
        target.dispatchEvent(new Event('input',{bubbles:true}));return;
      }
      case 'keep':await save();paint();notice('配置已保存');return;
      case 'case':return dialog('保存用例',`<label>用例名称${input('caseTitle',s.d.name||'')}</label>
          <p>保存参数和正文模板，不保存 Auth 或文件内容。请先将敏感值替换为变量。</p>`,'保存',async()=>{
          const name=$('caseTitle').value.trim();
          if(!name)throw Error('请填写名称');
          const cases=editConfig().cases??=[];
          const i=cases.findIndex(v=>v.name===name);
          if(i>=0&&!confirm('覆盖同名用例？'))return;
          const {params,url,method,body,contentType,timeout}=s.d;
          const index=i<0?cases.length:i;
          cases[index]=clone({name,params,url,method,body,contentType,timeout});
          await save();selectOp(s.op,index);notice('用例已保存');
        },'update');
      case 'preview':if(s.result)invalidate();await snapshot();s.out='签名';output();return;
      case 'curl':{
        const a=await snapshot();
        if(a.bodyBase64)throw Error('文件上传暂不支持复制 cURL');
        if(!confirm('命令包含实际请求参数和鉴权信息，仅在可信环境中使用。确认复制？'))return;
        const quote=v=>"'"+String(v).replaceAll("'","'\\''")+"'";
        const cmd=['curl','-X',quote(a.method),quote(a.url),...Object.entries(a.headers).flatMap(([k,v])=>['-H',quote(k+': '+v)])];
        if(a.body)cmd.push('--data-binary',quote(a.body));
        if(!navigator.clipboard)return dialog('复制 cURL',area('curl',cmd.join(' '),8));
        await navigator.clipboard.writeText(cmd.join(' '));notice('已复制');return;
      }
      case 'send':return send();
      case 'cancel':s.controller?.abort();return;
      case 'expand':return dialog(s.out,`<pre>${h($('output').querySelector('pre').textContent)}</pre>`);
    }
  }
  root.addEventListener('click',async event=>{
    const el=event.target.closest('button[data-do]');
    if(!el||el.disabled)return;
    el.disabled=true;
    try{await action(el.dataset.do,el.dataset.value)}
    catch(e){fail(e)}
    finally{el.disabled=false}
  });
  root.addEventListener('change',async event=>{
    const t=event.target;
    try{
      if(t.id==='at-project')await load(t.value);
      if(t.id==='at-env'){
        for(const draft of s.drafts.values())draft.credential='';
        s.env=+t.value;invalidate();editor();
      }
      if(t.id==='at-case'){s.drafts.delete(s.op.id);selectOp(s.op,+t.value)}
      if(t.id==='at-auth'||t.id==='at-contentType')fields();
    }catch(e){fail(e)}
  });
  root.addEventListener('input',event=>{
    const t=event.target,k=t.id.slice(3);
    if(t.closest('dialog'))return;
    if(k==='search'){s.query=t.value;tree();return}
    if(!s.d)return;
    const value=t.type==='checkbox'?t.checked:t.value;
    if(t.dataset.key){
      const row=s.d.params[+t.closest('[data-index]').dataset.index];
      if(t.dataset.key==='file')s.files.set(row,t.files[0]);
      else row[t.dataset.key]=value;
    }else if(['pre','extract','inherit'].includes(k))editConfig()[k==='pre'?'script':k]=value;
    else if(['url','method','timeout','body','contentType','auth','credential','keyName'].includes(k))s.d[k]=value;
    else return;
    invalidate();output();
  });
})();
