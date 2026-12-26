'use strict';
(() => {
  const state={items:[],regions:[],services:[],storageConfigs:[],users:[],logs:[],total:0,docsEnabled:true,alertPushKey:{},loading:false,view:'apps'};
  const h=value=>escH(value==null?'':String(value));
  const labelStatus=value=>({success:'成功',running:'运行中',partial:'部分成功',failed:'失败',cancelled:'已取消',unauthorized:'认证失败'})[value]||value||'未知';
  async function request(path,method='GET',body){
    const response=await fetch('/api/v1/integrations/'+path,{method,headers:window.cdpAccountHeaders?.(body?{'Content-Type':'application/json'}:{}),body:body?JSON.stringify(body):undefined,cache:'no-store'});
    if(response.status===401)window.cdpSessionExpired?.();
    const data=await response.json().catch(()=>({}));
    if(!response.ok||!data.ok)throw Error(data.error||`HTTP ${response.status}`);
    return data;
  }
  function byId(id){return document.getElementById(id)}
  function apiStatus(value){return `<span class="um-external-state ${h(value)}">${h(labelStatus(value))}</span>`}
  function renderApps(){
    const tb=byId('external-api-apps');if(!tb)return;
    const rows=state.items||[];
    const displayRows=state.alertPushKey?.configured?rows.concat([{_alertPush:true,id:'__ding_alert_details__',name:'钉钉告警详情应用',key_prefix:state.alertPushKey.key_prefix,enabled:state.alertPushKey.enabled,key_rotated_at:state.alertPushKey.key_rotated_at}]):rows;
    if(!displayRows.length){tb.innerHTML='<tr><td colspan="7"><div class="empty" style="padding:18px">暂无应用。点击“添加应用”可创建接口应用或钉钉告警详情应用。</div></td></tr>';return}
    tb.innerHTML=displayRows.map(row=>{
      if(row._alertPush){const status=row.enabled?'<span class="chip g">启用</span>':'<span class="chip r">停用</span>';return `<tr><td><strong>${h(row.name)}</strong><div class="xs tc3 mono">${h(row.key_prefix||'')}</div></td><td>系统签名</td><td class="xs">告警详情短链接<br>有效期：7 天</td><td>钉钉告警详情</td><td class="xs">${h(row.key_rotated_at||'—')}</td><td>${status}</td><td><button type="button" class="btn btn-g btn-xs" onclick="externalApiManageAlertPushApp()">应用设置</button><button type="button" class="btn btn-g btn-xs c-err" onclick="externalApiDeleteAlertPushApp()">删除</button></td></tr>`}
      const owner=state.users.find(item=>item.id===row.owner_user_id);
      const scopes=`大区：${(row.allowed_regions||[]).join('、')}<br>服务：${(row.allowed_services||[]).join('、')}`;
      const endpoints=(row.endpoints||[]).map(item=>({publish:'一键发布',collect:'资源采集',files:'文件与存储'}[item]||item)).join('、')||'—';
      const status=row.enabled===false?'<span class="chip r">停用</span>':'<span class="chip g">启用</span>';
      return `<tr><td><strong>${h(row.name)}</strong><div class="xs tc3 mono">${h(row.key_prefix||'')}</div></td><td>${h(owner?.name||owner?.login||row.owner_user_id||'—')}<div class="xs tc3">${h(owner?.login||'')}</div></td><td class="xs">${scopes}${row.allowed_storage_business_ids?.length?`<br>文件存储：${h(row.allowed_storage_business_ids.join('、'))}`:''}${row.allowed_publish_storage_business_ids?.length?`<br>发布中转：${h(row.allowed_publish_storage_business_ids.join('、'))}`:''}<br>限流：${Number(row.rate_limit_per_minute||0)>0?`${h(row.rate_limit_per_minute)} 次/分钟`:'不限'}</td><td>${h(endpoints)}</td><td class="xs">${h(row.last_used_at||'尚无调用')}</td><td>${status}</td><td><div class="fc g4 fw"><button class="btn btn-g btn-xs" onclick="externalApiManageKey('${h(row.id)}')">密钥管理</button><button class="btn btn-g btn-xs" onclick="externalApiOpenApp('${h(row.id)}')">编辑应用</button><button class="btn btn-g btn-xs c-err" onclick="externalApiDelete('${h(row.id)}')">删除</button></div></td></tr>`;
    }).join('');
    const filter=byId('external-api-filter-app');
    if(filter){const previous=filter.value;filter.innerHTML='<option value="">全部应用</option>'+rows.map(row=>`<option value="${h(row.id)}">${h(row.name)}</option>`).join('');if(rows.some(row=>row.id===previous))filter.value=previous}
  }
  function renderLogs(){
    const root=byId('external-api-logs'),summary=byId('external-api-log-summary');if(!root)return;
    const logs=state.logs||[];
    if(summary)summary.textContent=`匹配 ${state.total||0} 次调用 · 当前显示 ${logs.length} 条 · 最多保留 1,200 次`;
    if(!logs.length){root.innerHTML='<div class="tc3" style="padding:16px">没有符合条件的调用记录</div>';return}
    root.innerHTML=logs.map((row,index)=>{
      const validations=(row.validation||[]).map(item=>`${item.ok?'通过':'未通过'} · ${item.name||''} · ${item.message||''}`).join('\n')||'无校验明细';
      const pretty=value=>JSON.stringify(value??{},null,2);
      return `<details class="um-external-log"><summary>${apiStatus(row.status)}<strong>${h(row.app_name||'未知应用')}</strong><span>${h(row.endpoint)}</span><span class="mono">${h(row.request_id)}</span><span>${h(row.started_at)}</span><span>${h(row.duration_ms)} ms</span><span>HTTP ${h(row.http_status)}</span></summary><div class="um-external-log-body"><section><strong>调用来源</strong><pre>应用：${h(row.app_name)}\n来源 IP：${h(row.caller_ip)}\n请求 ID：${h(row.request_id)}\n接口：${h(row.endpoint)}\n开始：${h(row.started_at)}\n耗时：${h(row.duration_ms)} ms\nHTTP：${h(row.http_status)}</pre></section><section><strong>校验过程</strong><pre>${h(validations)}</pre></section><section><strong>脱敏入参</strong><pre>${h(pretty(row.request))}</pre></section><section><strong>出参与执行结果</strong><pre>${h(pretty(row.response))}</pre></section></div></details>`;
    }).join('');
  }
  async function loadApps(){
    if(!isAdmin())return;
    const tb=byId('external-api-apps');if(tb)tb.innerHTML='<tr><td colspan="7" class="tc3">正在加载接口应用…</td></tr>';
    try{const [data,keyData]=await Promise.all([request('apps'),request('alert-push-key')]);state.items=data.items||[];state.regions=data.regions||[];state.services=data.services||[];state.storageConfigs=data.storage_configs||[];state.docsEnabled=data.docs_enabled!==false;state.alertPushKey=keyData.item||{};state.users=(data.users||[]).filter(row=>row.enabled);renderApps();renderDocsToggle()}
    catch(error){if(tb)tb.innerHTML=`<tr><td colspan="7" class="c-err">读取失败：${h(error.message)}</td></tr>`}
  }
  async function loadLogs(){
    if(!isAdmin())return;
    const root=byId('external-api-logs');if(root)root.innerHTML='<div class="tc3">正在检索调用记录…</div>';
    const params=new URLSearchParams({limit:'50'});
    for(const [name,id] of [['app_id','external-api-filter-app'],['endpoint','external-api-filter-endpoint'],['status','external-api-filter-status'],['q','external-api-filter-q']]){const value=String(byId(id)?.value||'').trim();if(value)params.set(name,value)}
    try{const data=await request('calls?'+params.toString());state.logs=data.items||[];state.total=data.total||0;renderLogs()}
    catch(error){if(root)root.innerHTML=`<div class="c-err">检索失败：${h(error.message)}</div>`}
  }
  function setView(view,refresh=true){
    state.view=view==='logs'?'logs':'apps';
    for(const name of ['apps','logs']){
      const active=state.view===name,tab=byId(`external-api-tab-${name}`),panel=byId(`external-api-panel-${name}`);
      if(tab){tab.classList.toggle('on',active);tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1}
      if(panel)panel.hidden=!active;
    }
    if(refresh&&state.view==='logs')void loadLogs();
  }
  function tabKeydown(event){
    const tabs=[...event.currentTarget.querySelectorAll('[role="tab"]')],index=tabs.indexOf(event.target);
    if(index<0)return;
    const target={ArrowLeft:(index+tabs.length-1)%tabs.length,ArrowRight:(index+1)%tabs.length,Home:0,End:tabs.length-1}[event.key];
    if(target==null)return;
    event.preventDefault();tabs[target].focus();setView(tabs[target].id.endsWith('-logs')?'logs':'apps');
  }
  async function render(){
    if(!isAdmin())return;
    await loadApps();setView(state.view,false);if(state.view==='logs')await loadLogs();
  }
  function renderDocsToggle(){const el=byId('external-api-docs-toggle');if(!el)return;el.textContent=state.docsEnabled?'文档已开放':'文档已关闭';el.classList.toggle('btn-p',state.docsEnabled);el.classList.toggle('btn-g',!state.docsEnabled);el.title=state.docsEnabled?'点击关闭免登录 /api-docs':'点击开放免登录 /api-docs'}
  async function toggleDocs(){try{const data=await request('docs','PATCH',{enabled:!state.docsEnabled});state.docsEnabled=data.enabled!==false;renderDocsToggle();toast('ok',state.docsEnabled?'接口文档已开放':'接口文档已关闭',state.docsEnabled?'/api-docs 可免登录查看':'/api-docs 将返回 404')}catch(error){toast('err','文档开关更新失败',error.message)}}
  function checkedOptions(name,items,selected,kind='value'){
    return `<div class="um-external-picker">${items.map(item=>{const value=String(typeof item==='string'?item:(item[kind]??item.code??item.id??''));const title=typeof item==='string'?item:(item.name||item.login||value);return `<label><input type="checkbox" data-external-scope="${h(name)}" value="${h(value)}" ${selected.includes(value)?'checked':''}>${h(title)}${typeof item==='object'&&item.login&&item.name?` · ${h(item.login)}`:''}</label>`}).join('')}</div>`;
  }
  function openApp(id=''){
    if(!isAdmin()){toast('warn','无权管理接口应用','仅管理员可以颁发外部接口密钥');return}
    const old=state.items.find(row=>row.id===id)||{};
    const regions=state.regions||[],services=state.services||[],users=state.users||[];
    const regionBlock=regions.length?checkedOptions('region',regions,old.allowed_regions||[],'code'):`<input class="fi" id="external-api-region-text" placeholder="大区编码，逗号分隔">`;
    const serviceBlock=services.length?checkedOptions('service',services,old.allowed_services||[],'value'):`<input class="fi" id="external-api-service-text" placeholder="服务编码，逗号分隔，例如 cloud-app,cloud-boss">`;
    const userBlock=checkedOptions('notify',users,old.notify_user_ids||[],'id');
    const storageBlock=checkedOptions('storage',state.storageConfigs||[],old.allowed_storage_business_ids||[],'code');
    const publishStorageBlock=checkedOptions('publish-storage',state.storageConfigs||[],old.allowed_publish_storage_business_ids||[],'code');
    const rateLimit=Number.isFinite(Number(old.rate_limit_per_minute))?Number(old.rate_limit_per_minute):0;
    const kindPicker=!id?`<div class="fg"><label class="fl">应用类型 *</label><select class="fs" id="external-api-kind" onchange="externalApiToggleAppKind()"><option value="api">外部接口应用</option><option value="alert_push">钉钉告警详情应用</option></select><div class="um-external-help" id="external-api-kind-help">开放采集、发布或文件接口，并绑定执行账号与授权范围。</div></div>`:'';
    const standardFields=`<div class="fg"><label class="fl">应用名称 *</label><input class="fi" id="external-api-name" maxlength="120" value="${h(old.name||'')}" placeholder="如：CloudDeploy CI 发布流水线"></div><div class="fg"><label class="fl">执行账号 *</label><select class="fs" id="external-api-owner"><option value="">请选择账号</option>${users.map(user=>`<option value="${h(user.id)}" ${old.owner_user_id===user.id?'selected':''}>${h(user.name||user.login)} · ${h(user.login||user.id)}</option>`).join('')}</select><div class="um-external-help">外部调用以此账号身份校验系统权限、机器可见范围和 SSH 配置；无会话时由管理员代为申请。</div></div><div class="fg"><label class="fl">允许的大区 *</label>${regionBlock}</div><div class="fg"><label class="fl">发布服务范围</label>${serviceBlock}<div class="um-external-help">仅启用“一键发布服务”时需要选择。</div></div><div class="fg"><label class="fl">开放接口能力 *</label><div class="um-external-picker"><label><input type="checkbox" id="external-api-publish" ${(old.endpoints||[]).includes('publish')?'checked':''}>一键发布服务</label><label><input type="checkbox" id="external-api-collect" ${(old.endpoints||[]).includes('collect')?'checked':''}>采集服务器资源</label><label><input type="checkbox" id="external-api-files" ${(old.endpoints||[]).includes('files')?'checked':''}>文件与存储</label></div></div><div class="fg"><label class="fl">发布中转存储业务标识</label>${publishStorageBlock}<div class="um-external-help">可选。选择后，发布接口可以接收 multipart 文件流并中转到这些 bucket；不选时仍可用 file_url。</div></div><div class="fg"><label class="fl">文件 API 可用存储业务标识</label>${storageBlock}<div class="um-external-help">启用文件与存储能力时至少选一个；应用只能上传、查看和删除自己上传到这些存储配置中的对象。</div></div><div class="fg"><label class="fl">每分钟调用上限</label><input class="fi" id="external-api-rate-limit" type="number" min="0" max="100000" step="1" value="${h(rateLimit)}"><div class="um-external-help">0 表示不限制；仅在填写正整数时限制每个来源 IP 的每分钟调用数。</div></div><div class="fg"><label class="fl">发布完成后通知人员</label>${userBlock}<div class="um-external-help">任务完成、失败或取消后，通过站内信通知所选用户。</div></div><div class="fg"><label><input type="checkbox" id="external-api-enabled" ${old.enabled===false?'':'checked'}> 启用此应用密钥</label></div>`;
    const body=`${kindPicker}<div id="external-api-standard-fields">${standardFields}</div>`;
    const footer=`<button class="btn btn-g" onclick="closeMo('mo-external-api-app')">取消</button><button class="btn btn-p" id="external-api-app-submit" onclick="externalApiSaveApp('${h(id)}')">${id?'保存':'创建应用并签发密钥'}</button>`;
    opsModal('mo-external-api-app',id?'编辑接口应用':'创建接口应用',body,footer);
    toggleAppKind();
  }
  function toggleAppKind(){
    const kind=byId('external-api-kind')?.value||'api',alertMode=kind==='alert_push',fields=byId('external-api-standard-fields'),help=byId('external-api-kind-help'),submit=byId('external-api-app-submit');
    if(fields)fields.style.display=alertMode?'none':'';
    if(help)help.textContent=alertMode?(state.alertPushKey?.configured?'钉钉告警详情应用已存在，请从应用列表打开设置。':'为钉钉告警消息签发短期详情链接；密钥仅显示一次。'): '开放采集、发布或文件接口，并绑定执行账号与授权范围。';
    if(submit)submit.textContent=alertMode?(state.alertPushKey?.configured?'打开现有应用':'新增告警详情应用并签发密钥'):'创建应用并签发密钥';
  }
  function selections(name){return [...document.querySelectorAll(`#mo-external-api-app [data-external-scope="${name}"]:checked`)].map(input=>input.value)}
  async function saveApp(id){
    const kind=byId('external-api-kind')?.value||'api';
    if(!id&&kind==='alert_push'){
      closeMo('mo-external-api-app');
      if(state.alertPushKey?.configured){manageAlertPushApp();return}
      await createAlertPushApp();return;
    }
    const name=String(byId('external-api-name')?.value||'').trim(),owner=String(byId('external-api-owner')?.value||'');
    const regions=byId('external-api-region-text')?String(byId('external-api-region-text').value||'').split(/[,，;；\s]+/).filter(Boolean):selections('region');
    const services=byId('external-api-service-text')?String(byId('external-api-service-text').value||'').split(/[,，;；\s]+/).filter(Boolean):selections('service');
    const endpoints=[...(byId('external-api-publish')?.checked?['publish']:[]),...(byId('external-api-collect')?.checked?['collect']:[]),...(byId('external-api-files')?.checked?['files']:[])];
    const rateLimit=Number(byId('external-api-rate-limit')?.value||0);
    const body={name,owner_user_id:owner,allowed_regions:regions,allowed_services:services,allowed_storage_business_ids:selections('storage'),allowed_publish_storage_business_ids:selections('publish-storage'),rate_limit_per_minute:rateLimit,endpoints,notify_user_ids:selections('notify'),enabled:!!byId('external-api-enabled')?.checked};
    if(!name||!owner||!endpoints.length||((endpoints.includes('publish')||endpoints.includes('collect'))&&!regions.length)||(endpoints.includes('publish')&&!services.length)||(endpoints.includes('files')&&!body.allowed_storage_business_ids.length)||!Number.isInteger(rateLimit)||rateLimit<0||rateLimit>100000){toast('warn','请补齐必填配置','请检查应用、接口授权和每分钟调用上限；0 表示不限流');return}
    try{const data=await request(id?`apps/${encodeURIComponent(id)}`:'apps',id?'PATCH':'POST',body);closeMo('mo-external-api-app');await loadApps();if(data.item?.issued_key)showKey(data.item.issued_key,data.item.name);else toast('ok','接口应用已保存',name)}
    catch(error){toast('err','保存失败',error.message)}
  }
  function showKey(key,name){
    const body=`<p>应用「${h(name)}」的密钥仅本次可见。请立即复制并保存到密钥管理系统。</p><textarea class="fi um-external-key" id="external-api-issued-key" readonly>${h(key)}</textarea><p class="um-external-help">密钥不会再次返回列表或日志。遗失后请轮换密钥。</p>`;
    opsModal('mo-external-api-issued','新接口密钥',body,`<button class="btn btn-g" onclick="closeMo('mo-external-api-issued')">关闭</button><button class="btn btn-p" onclick="externalApiCopyKey()">复制密钥</button>`);
    byId('external-api-issued-key')?.select();
  }
  async function copyKey(){try{await navigator.clipboard.writeText(byId('external-api-issued-key')?.value||'');toast('ok','密钥已复制','请妥善保存')}catch(_){byId('external-api-issued-key')?.select();toast('info','请手动复制','浏览器未开放剪贴板权限')}}
  async function rotate(id){
    const row=state.items.find(item=>item.id===id);if(!row||!confirm(`确定轮换「${row.name}」的密钥？旧密钥会立即失效。`))return;
    try{const data=await request(`apps/${encodeURIComponent(id)}/rotate`,'POST',{});await loadApps();showKey(data.item.issued_key,data.item.name)}catch(error){toast('err','轮换失败',error.message)}
  }
  async function createAlertPushApp(){
    try{const data=await request('alert-push-key/rotate','POST',{});state.alertPushKey={configured:true,enabled:true,key_prefix:data.item?.key_prefix||'',key_rotated_at:data.item?.key_rotated_at||''};renderApps();showAlertPushKey(data.item?.issued_key||'');toast('ok','钉钉告警详情应用已创建','请保存本次显示的签名密钥')}
    catch(error){toast('err','应用创建失败',error.message)}
  }
  async function rotateAlertPushKey(){
    if(!state.alertPushKey?.configured){await createAlertPushApp();return}
    if(!confirm('确定轮换钉钉告警详情应用的密钥？已发出的详情链接会立即失效。'))return;
    try{const data=await request('alert-push-key/rotate','POST',{});state.alertPushKey={configured:true,enabled:true,key_prefix:data.item?.key_prefix||'',key_rotated_at:data.item?.key_rotated_at||''};renderApps();showAlertPushKey(data.item?.issued_key||'');toast('ok','应用密钥已轮换','旧详情链接已撤销；请保存本次显示的密钥')}
    catch(error){toast('err','密钥轮换失败',error.message)}
  }
  function showAlertPushKey(key){
    const body=`<div class="um-external-note"><strong>仅显示这一次</strong><span>这是钉钉告警详情应用的签名密钥，服务器只保存其摘要。请复制并妥善保管；轮换会立即撤销旧详情链接。</span></div><textarea class="fi um-external-key" id="external-api-issued-key" readonly>${h(key)}</textarea>`;
    opsModal('mo-external-api-issued','钉钉告警详情应用密钥',body,`<button class="btn btn-g" onclick="closeMo('mo-external-api-issued')">关闭</button><button class="btn btn-p" onclick="externalApiCopyKey()">复制密钥</button>`);
    byId('external-api-issued-key')?.select();
  }
  function manageAlertPushApp(){
    const key=state.alertPushKey||{},enabled=key.enabled===true;
    const body=`<div class="um-external-key-card"><div><span class="xs tc3">应用</span><strong>钉钉告警详情应用</strong></div><div><span class="xs tc3">密钥前缀</span><code>${h(key.key_prefix||'未生成')}</code></div><div><span class="xs tc3">当前状态</span>${enabled?'<span class="chip g">启用中</span>':'<span class="chip r">已停用</span>'}</div><div><span class="xs tc3">最近轮换</span><span>${h(key.key_rotated_at||'—')}</span></div></div><div class="um-external-note"><strong>用途</strong><span>为钉钉告警卡片签发有效期 7 天的详情链接。停用会阻止详情页访问；轮换会立即撤销已发出的旧链接。</span></div>`;
    const footer=`<button class="btn btn-g" onclick="closeMo('mo-external-api-key-manager')">关闭</button><button class="btn ${enabled?'btn-g c-err':'btn-s'}" onclick="externalApiSetAlertPushEnabled(${enabled?'false':'true'})">${enabled?'停用应用':'启用应用'}</button><button class="btn btn-p" onclick="closeMo('mo-external-api-key-manager');externalApiRotateAlertPushKey()">轮换并签发新密钥</button>`;
    opsModal('mo-external-api-key-manager','钉钉告警详情应用',body,footer);
  }
  async function setAlertPushEnabled(enabled){
    try{const data=await request('alert-push-key','PATCH',{enabled});state.alertPushKey=data.item||{};renderApps();manageAlertPushApp();toast('ok',enabled?'应用已启用':'应用已停用',enabled?'未过期的详情链接可以继续访问':'当前所有详情链接会被拒绝')}
    catch(error){toast('err','密钥状态更新失败',error.message)}
  }
  async function deleteAlertPushApp(){
    if(!state.alertPushKey?.configured||!confirm('删除钉钉告警详情应用？所有已发送的告警详情链接会立即失效。'))return;
    try{
      const data=await request('alert-push-key','DELETE');
      state.alertPushKey=data.item||{};
      renderApps();
      toast('ok','钉钉告警详情应用已删除','');
    }catch(error){toast('err','删除失败',error.message)}
  }
  function manageKey(id){
    const row=state.items.find(item=>item.id===id);if(!row)return;
    const enabled=row.enabled!==false;
    const rotated=row.key_rotated_at||'旧应用未记录';
    const body=`<div class="um-external-key-card"><div><span class="xs tc3">应用</span><strong>${h(row.name)}</strong></div><div><span class="xs tc3">密钥前缀</span><code>${h(row.key_prefix||'不可用')}</code></div><div><span class="xs tc3">当前状态</span>${enabled?'<span class="chip g">启用中</span>':'<span class="chip r">已停用</span>'}</div><div><span class="xs tc3">最近轮换</span><span>${h(rotated)}</span></div><div><span class="xs tc3">最近调用</span><span>${h(row.last_used_at||'尚无调用')}</span></div></div><div class="um-external-note"><strong>密钥安全</strong><span>密钥为 32 位大小写字母和数字，只在创建或轮换后显示一次。遗失时请轮换；轮换后旧密钥立即失效。停用会立即拒绝此应用的全部外部请求。</span></div>`;
    const footer=`<button class="btn btn-g" onclick="closeMo('mo-external-api-key-manager')">关闭</button><button class="btn btn-g" onclick="closeMo('mo-external-api-key-manager');externalApiOpenApp('${h(row.id)}')">编辑应用配置</button><button class="btn ${enabled?'btn-g c-err':'btn-s'}" onclick="externalApiSetKeyStatus('${h(row.id)}',${enabled?'false':'true'})">${enabled?'立即停用':'重新启用'}</button><button class="btn btn-p" onclick="closeMo('mo-external-api-key-manager');externalApiRotate('${h(row.id)}')">轮换并签发新密钥</button>`;
    opsModal('mo-external-api-key-manager','应用密钥管理',body,footer);
  }
  async function setKeyStatus(id,enabled){
    const row=state.items.find(item=>item.id===id);if(!row)return;
    if(!enabled&&!confirm(`立即停用「${row.name}」？该应用当前密钥会马上失效，后续请求将被拒绝。`))return;
    try{await request(`apps/${encodeURIComponent(id)}/key-status`,'PATCH',{enabled});await loadApps();manageKey(id);toast('ok',enabled?'应用密钥已启用':'应用密钥已停用',row.name)}catch(error){toast('err','密钥状态更新失败',error.message)}
  }
  async function remove(id){
    const row=state.items.find(item=>item.id===id);if(!row||!confirm(`确定删除接口应用「${row.name}」？其密钥立即失效，历史调用日志保留。`))return;
    try{await request(`apps/${encodeURIComponent(id)}`,'DELETE');await loadApps();toast('ok','接口应用已删除',row.name)}catch(error){toast('err','删除失败',error.message)}
  }
  window.externalApiRender=render;window.externalApiLoadLogs=loadLogs;window.externalApiSetView=setView;window.externalApiTabKeydown=tabKeydown;window.externalApiOpenApp=openApp;window.externalApiSaveApp=saveApp;window.externalApiToggleAppKind=toggleAppKind;window.externalApiRotate=rotate;window.externalApiManageKey=manageKey;window.externalApiManageAlertPushApp=manageAlertPushApp;window.externalApiSetKeyStatus=setKeyStatus;window.externalApiDelete=remove;window.externalApiCopyKey=copyKey;window.externalApiToggleDocs=toggleDocs;window.externalApiRotateAlertPushKey=rotateAlertPushKey;window.externalApiSetAlertPushEnabled=setAlertPushEnabled;window.externalApiDeleteAlertPushApp=deleteAlertPushApp;
})();
