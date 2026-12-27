'use strict';

// Presentation and polling only. All automatic work belongs to AppScheduler.
const workspaceState={timer:null,busy:false,runtimePromise:null,lastRuntimeAt:0,lastRuntimeIssues:[],syncingUsers:Object.create(null),status:null,error:'',lastSync:{},navSearch:false,syncHistory:Object.create(null),syncSelected:0};
const WORKSPACE_SYNC_TIMEOUT_MS=70000;
function workspaceAwaitWithTimeout(promise,timeoutMs=WORKSPACE_SYNC_TIMEOUT_MS,message='会话同步等待超时'){
  return new Promise((resolve,reject)=>{
    let settled=false;
    const timer=setTimeout(()=>{if(!settled){settled=true;reject(new Error(message))}},Math.max(1000,Number(timeoutMs)||WORKSPACE_SYNC_TIMEOUT_MS));
    Promise.resolve(promise).then(value=>{if(!settled){settled=true;clearTimeout(timer);resolve(value)}},error=>{if(!settled){settled=true;clearTimeout(timer);reject(error)}});
  });
}
function workspaceHasBackend(){return !!(HAS_HTTP_BRIDGE||HAS_WEB_API||window.__CDP_WEB_MODE__)}

const WORKSPACE_ICONS={
 server:'<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.01m0 11h.01m4-11h6m-6 11h6"/>',
 home:'<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>',
 cloud:'<path d="M7 18a5 5 0 1 1 1-9.9A6 6 0 0 1 20 10a4 4 0 0 1-1 8z"/>',
 activity:'<path d="M3 12h4l3-8 4 16 3-8h4"/>',
 clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
 calendar:'<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 3v4m10-4v4M3 11h18m-13 4h2m4 0h2m-8 3h2"/>',
 settings:'<path d="m9 3-.6 2.3-2.1 1.2L4 5.8 2 9.2l1.7 1.6v2.4L2 14.8l2 3.4 2.3-.7 2.1 1.2L9 21h4l.6-2.3 2.1-1.2 2.3.7 2-3.4-1.7-1.6v-2.4L20 9.2l-2-3.4-2.3.7-2.1-1.2L13 3z"/><circle cx="11" cy="12" r="3"/>',
 sliders:'<path d="M4 7h4m4 0h8M4 17h8m4 0h4"/><circle cx="10" cy="7" r="2"/><circle cx="14" cy="17" r="2"/>',
 key:'<circle cx="8" cy="8" r="5"/><path d="m11.5 11.5 9 9m-5-5 3-3m-6 0 3-3"/>',
 terminal:'<rect x="3" y="4" width="18" height="16" rx="3"/><path d="m7 9 3 3-3 3m6 0h4"/>',
 folder:'<path d="M3 8V6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8z"/><path d="M3 9h18"/>',
 folderOpen:'<path d="M3 10V6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v2M3 10h18l-2 10H5z"/>',
 rocket:'<path d="M12 5c3-3 6-3 8-3 0 2 0 5-3 8l-6 6-5-5z"/><circle cx="16" cy="6" r="1"/><path d="m6 11-3 1 1-5 6-1m1 10 1 5 5-1 1-6M7 17l-4 4m2-6-3 3m7 1-3 3"/>',
 transfer:'<path d="M4 7h15m-4-4 4 4-4 4M20 17H5m4-4-4 4 4 4"/>',
 chart:'<path d="M4 3v17h17M8 15l4-5 4 2 4-7"/>',
 box:'<path d="m12 3 9 5v9l-9 5-9-5V8zm0 9v10M3 8l9 5 9-5M8 5l9 5"/>',
 network:'<rect x="8" y="2" width="8" height="6" rx="1.5"/><rect x="2" y="16" width="7" height="6" rx="1.5"/><rect x="15" y="16" width="7" height="6" rx="1.5"/><path d="M12 8v4m-7 4v-4h14v4"/>',
 fileCode:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zm0 0v6h6M9 12l-3 3 3 3m6-6 3 3-3 3"/>',
 code:'<path d="m8 5-6 7 6 7m8-14 6 7-6 7m-3-16-2 18"/>',
 bell:'<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/>',
 list:'<rect x="4" y="3" width="16" height="19" rx="2"/><path d="M8 7h8M8 12h8m-8 5h5"/>',
 users:'<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m20 0v-2a4 4 0 0 0-3-3.9"/><circle cx="9" cy="7" r="4"/><path d="M17 3a4 4 0 0 1 0 8"/>',
 user:'<circle cx="12" cy="8" r="4"/><path d="M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2"/>',
 search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
 chevronRight:'<path d="m9 5 7 7-7 7"/>',
 chevronDown:'<path d="m5 9 7 7 7-7"/>',
 panelLeft:'<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M9 3v18m7-12-3 3 3 3"/>',
 menu:'<path d="M4 6h16M4 12h16M4 18h16"/>',
 layers:'<path d="m12 3 10 6-10 6L2 9zm-9 11 9 5 9-5M3 18l9 5 9-5"/>',
 sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
 moon:'<path d="M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10z"/>',
 shield:'<path d="m12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6zm-4 10 3 3 5-6"/>',
 globe:'<circle cx="12" cy="12" r="10"/><ellipse cx="12" cy="12" rx="4" ry="10"/><path d="M2 12h20"/>',
 database:'<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5M3 12a9 3 0 0 0 18 0"/>',
 upload:'<path d="M12 16V3m-5 5 5-5 5 5M3 16v5h18v-5"/>',
 download:'<path d="M12 3v13m-5-5 5 5 5-5M3 16v5h18v-5"/>',
 plus:'<path d="M12 5v14M5 12h14"/>',
 close:'<path d="m6 6 12 12M6 18 18 6"/>',
 refresh:'<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6.1 6.1A8 8 0 0 1 20 12M4 12a8 8 0 0 0 13.9 5.9"/>',
 trash:'<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
 copy:'<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V3H3v13h5"/>',
 maximize:'<path d="M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5"/>',
 minimize:'<path d="M3 8h5V3m13 5h-5V3M8 21v-5H3m13 5v-5h5"/>',
 arrowRight:'<path d="M4 12h16m-6-6 6 6-6 6"/>',
 arrowLeft:'<path d="M20 12H4m6-6-6 6 6 6"/>',
 play:'<path d="m7 3 14 9-14 9z"/>',
 pause:'<path d="M7 4v16m10-16v16"/>',
 check:'<path d="m4 12 5 5L20 5"/>',
 info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10h.01"/>',
 mail:'<rect x="3" y="5" width="18" height="14" rx="3"/><path d="m3 7 9 6 9-6"/>',
 image:'<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="2"/><path d="m4 18 5-5 4 4 3-3 4 4"/>',
 coins:'<circle cx="9" cy="9" r="6"/><path d="M15 8a6 6 0 1 1-7 7m1-9v6m-2-4h4m-4 2h4"/>',
 folderCheck:'<path d="M3 8V5h6l2 2h10v13H3zM8 14l3 3 5-6"/>',
 circle:'<circle cx="12" cy="12" r="8"/>'
};
function workspaceIcon(name,extra=''){
  return `<svg class="ws-icon ${extra}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${WORKSPACE_ICONS[name]||WORKSPACE_ICONS.circle}</svg>`;
}
const WORKSPACE_CATEGORIES={
 resources:{label:'基础设施',pages:['servers','swarm','monitor','bastion']},
 operations:{label:'监控与告警',pages:['nodeboard','monitoralerts','opsmon']},
 automation:{label:'交付与自动化',pages:['deploy','upload','scripts','scheduler']},
 system:{label:'系统管理',pages:['users','logs','external-api','config']}
};
const WORKSPACE_MENU_PARENT={nodemon:'servers',dkops:'servers',milestones:'deploy',xfer:'upload',notify:'monitoralerts','api-test':'external-api'};
function workspaceMenuPage(page){return WORKSPACE_MENU_PARENT[page]||page}
function workspaceCanOpenNav(page){
 if(canAccess(page))return true;
 const alternatives={deploy:['milestones'],monitoralerts:['notify'],'external-api':['api-test']};
 return (alternatives[page]||[]).some(id=>canAccess(id));
}
const workspaceNav={category:'resources',layout:'category',expanded:{},lastPages:{},bound:false,styleMenuBound:false};
const WORKSPACE_PAGE_HISTORY_LIMIT=30;
const workspacePageTabs={tabs:[],history:[],active:'',user:null,bound:false,menu:null};

function workspacePageTabMeta(page){
  const meta=typeof WORKSPACE_PAGES!=='undefined'?WORKSPACE_PAGES[page]:null;
  const legacy=typeof PAGES!=='undefined'?PAGES[page]:null;
  return{icon:meta?.icon||'layers',title:meta?.title||legacy?.[0]||page,description:meta?.description||legacy?.[1]||''};
}
function workspacePageTabRouteValid(page){
  return !!page&&!!document.getElementById(`page-${page}`)&&!!workspacePageTabMeta(page).title;
}
function workspacePageTabsReset(){
  Object.assign(workspacePageTabs,{tabs:[],history:[],active:'',user:null});
  workspacePageTabsCloseMenu();workspacePageTabsCloseHistory();
}
function workspacePageTabsSyncAccount(){
  const user=typeof getActiveUserId==='function'?String(getActiveUserId()||''):'';
  if(workspacePageTabs.user===user)return;
  workspacePageTabsReset();
  workspacePageTabs.user=user;
  if(user){
    // Remove page history written by older versions for this account.
    try{localStorage.removeItem(`cdp_workspace_page_tabs_v1:${user}`)}catch(_){}
  }
}
function workspacePageTabsIsAllowed(page){
  try{return typeof isLoggedIn!=='function'||!isLoggedIn()||typeof canAccess!=='function'||canAccess(page)}catch(_){return true}
}
function workspacePageTabsVisible(){
  return workspacePageTabs.tabs.filter(row=>workspacePageTabsIsAllowed(row.page));
}
function workspacePageTabsFormatTime(at){
  const d=new Date(Number(at)||Date.now());
  if(Number.isNaN(d.getTime()))return'';
  return d.toLocaleString('zh-CN',{timeZone:APP_TZ,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function workspacePageTabsCloseMenu(){
  const menu=workspacePageTabs.menu;
  if(!menu)return;
  menu.hidden=true;menu.removeAttribute('data-page');
}
function workspacePageTabsCloseHistory(){
  const pop=document.getElementById('ws-page-history'),button=document.getElementById('ws-page-history-toggle');
  if(pop)pop.hidden=true;
  if(button)button.setAttribute('aria-expanded','false');
}
function workspacePageTabsRenderHistory(){
  const pop=document.getElementById('ws-page-history');if(!pop)return;
  const rows=workspacePageTabs.history;
  const body=rows.map((row,index)=>{
    if(!workspacePageTabsIsAllowed(row.page))return '';
    const meta=workspacePageTabMeta(row.page);
    const suffix=row.sub?` · ${row.sub}`:'';
    return `<button type="button" class="ws-page-history-row" data-history-index="${index}" title="${escH(meta.description||meta.title)}"><span class="ws-icon">${WORKSPACE_ICONS[meta.icon]||WORKSPACE_ICONS.layers}</span><span class="ws-page-history-copy"><strong>${escH(meta.title)}${escH(suffix)}</strong><small>${escH(workspacePageTabsFormatTime(row.at))}</small></span></button>`;
  }).join('')||'<div class="ws-page-history-empty">暂无访问历史</div>';
  pop.innerHTML=`<div class="ws-page-history-head"><span>最近访问</span><button type="button" class="ws-page-history-clear" data-history-clear>清空历史</button></div><div class="ws-page-history-list">${body}</div>`;
}
function workspacePageTabsRender(){
  workspacePageTabsSyncAccount();
  const host=document.getElementById('ws-page-tabs');if(!host)return;
  const tabs=workspacePageTabsVisible();
  if(workspacePageTabs.active&&!tabs.some(row=>row.page===workspacePageTabs.active))workspacePageTabs.active=tabs[0]?.page||'';
  host.innerHTML=tabs.map(row=>{
    const meta=workspacePageTabMeta(row.page),active=row.page===workspacePageTabs.active;
    return `<div class="ws-page-tab-item" role="presentation"><button type="button" role="tab" class="ws-page-tab${active?' active':''}" data-page-tab="${escH(row.page)}" aria-selected="${active}" aria-keyshortcuts="Delete" tabindex="${active?0:-1}" title="${escH(meta.description||meta.title)}"><span class="ws-page-tab-icon">${workspaceIcon(meta.icon)}</span><span class="ws-page-tab-label">${escH(meta.title)}</span></button><button type="button" tabindex="-1" class="ws-page-tab-close" data-page-tab-close="${escH(row.page)}" aria-label="关闭 ${escH(meta.title)}" title="关闭页面">×</button></div>`;
  }).join('');
  workspacePageTabsRenderHistory();
  workspaceHydrateIcons(document.getElementById('ws-page-tabbar-shell'));
  workspacePageTabsScrollActive();
}
function workspacePageTabsScrollActive(){
  const host=document.getElementById('ws-page-tabs');if(!host||!workspacePageTabs.active)return;
  const active=[...host.querySelectorAll('[data-page-tab]')].find(tab=>tab.dataset.pageTab===workspacePageTabs.active);
  if(active)requestAnimationFrame(()=>active.scrollIntoView({behavior:'instant',block:'nearest',inline:'nearest'}));
}
function workspacePageTabsNavigate(page,sub){
  workspacePageTabsSyncAccount();
  const route=workspacePageTabs.tabs.find(row=>row.page===page);
  if(!route)return;
  workspacePageTabs.active=page;
  workspacePageTabsCloseMenu();workspacePageTabsCloseHistory();workspacePageTabsRender();
  nav(page,route.sub||undefined);
}
function workspacePageTabsVisit(page,sub,recordHistory=true){
  if(!workspacePageTabRouteValid(page))return;
  workspacePageTabsSyncAccount();
  const normalizedSub=String(sub||'');
  let route=workspacePageTabs.tabs.find(row=>row.page===page);
  if(route)route.sub=normalizedSub;
  else{
    route={page,sub:normalizedSub,openedAt:Date.now()};
    const currentIndex=workspacePageTabs.tabs.findIndex(row=>row.page===workspacePageTabs.active);
    workspacePageTabs.tabs.splice(currentIndex<0?workspacePageTabs.tabs.length:currentIndex+1,0,route);
    while(workspacePageTabs.tabs.length>24){
      const removeIndex=workspacePageTabs.tabs.findIndex(row=>row.page!==page&&row.page!==workspacePageTabs.active);
      workspacePageTabs.tabs.splice(removeIndex<0?0:removeIndex,1);
    }
  }
  workspacePageTabs.active=page;
  if(recordHistory){
    const last=workspacePageTabs.history[0];
    if(!last||last.page!==page||last.sub!==normalizedSub)workspacePageTabs.history.unshift({page,sub:normalizedSub,at:Date.now()});
    workspacePageTabs.history=workspacePageTabs.history.filter((row,index)=>index===0||row.page!==page||row.sub!==normalizedSub).slice(0,WORKSPACE_PAGE_HISTORY_LIMIT);
  }
  workspacePageTabsRender();
}
function workspacePageTabsActivate(page){
  const route=workspacePageTabs.tabs.find(row=>row.page===page);if(!route)return;
  workspacePageTabsNavigate(page,route.sub);
}
function workspacePageTabsSwitch(delta){
  const tabs=workspacePageTabsVisible();if(tabs.length<2)return;
  const index=Math.max(0,tabs.findIndex(row=>row.page===workspacePageTabs.active));
  const next=tabs[(index+Number(delta)+tabs.length)%tabs.length];
  if(next)workspacePageTabsActivate(next.page);
}
function workspacePageTabsRemoveRows(predicate){
  const removed=workspacePageTabs.tabs.filter(predicate);
  workspacePageTabs.tabs=workspacePageTabs.tabs.filter(row=>!predicate(row));
  return removed;
}
function workspacePageTabsClose(page){
  workspacePageTabsSyncAccount();
  const index=workspacePageTabs.tabs.findIndex(row=>row.page===page);if(index<0)return;
  const wasActive=workspacePageTabs.active===page;
  workspacePageTabs.tabs.splice(index,1);
  let next=null;
  if(wasActive){
    next=workspacePageTabs.tabs[index-1]||workspacePageTabs.tabs[index]||null;
    if(!next){next={page:'dashboard',sub:'',openedAt:Date.now()};workspacePageTabs.tabs=[next]}
    workspacePageTabs.active=next.page;
  }
  workspacePageTabsRender();
  if(wasActive&&next)nav(next.page,next.sub||undefined);
}
function workspacePageTabsCloseOthers(page){
  workspacePageTabsSyncAccount();
  const target=workspacePageTabs.tabs.find(row=>row.page===page);if(!target)return;
  workspacePageTabs.tabs=[target];workspacePageTabs.active=page;workspacePageTabsRender();
  if(document.body.dataset.wsRoute!==page)nav(page,target.sub||undefined);
}
function workspacePageTabsCloseSide(page,side){
  workspacePageTabsSyncAccount();
  const index=workspacePageTabs.tabs.findIndex(row=>row.page===page);if(index<0)return;
  const current=workspacePageTabs.active;
  workspacePageTabs.tabs=workspacePageTabs.tabs.filter((row,rowIndex)=>side==='left'?rowIndex>=index:rowIndex<=index);
  if(!workspacePageTabs.tabs.some(row=>row.page===current)){
    const target=workspacePageTabs.tabs[index]||workspacePageTabs.tabs.at(-1)||workspacePageTabs.tabs[0];
    workspacePageTabs.active=target?.page||'';
  }
  workspacePageTabsRender();
  if(workspacePageTabs.active&&workspacePageTabs.active!==current){
    const target=workspacePageTabs.tabs.find(row=>row.page===workspacePageTabs.active);nav(target.page,target.sub||undefined);
  }
}
function workspacePageTabsCloseAll(){
  const target={page:'dashboard',sub:'',openedAt:Date.now()};
  workspacePageTabs.tabs=[target];workspacePageTabs.active='dashboard';workspacePageTabsRender();nav('dashboard');
}
function workspacePageTabsOpenHistory(){
  const pop=document.getElementById('ws-page-history'),button=document.getElementById('ws-page-history-toggle');if(!pop)return;
  const open=pop.hidden;workspacePageTabsCloseMenu();
  if(open){workspacePageTabsRenderHistory();pop.hidden=false;button?.setAttribute('aria-expanded','true')}else workspacePageTabsCloseHistory();
}
function workspacePageTabsShowMenu(event,page){
  event.preventDefault();event.stopPropagation();workspacePageTabsCloseHistory();
  let menu=workspacePageTabs.menu;
  if(!menu){
    menu=document.createElement('div');menu.id='ws-page-tab-menu';menu.className='ws-page-tab-menu';menu.setAttribute('role','menu');menu.hidden=true;
    menu.innerHTML='<button type="button" data-tab-action="close">关闭当前</button><button type="button" data-tab-action="closeOthers">关闭其他</button><button type="button" data-tab-action="closeLeft">关闭左侧</button><button type="button" data-tab-action="closeRight">关闭右侧</button><div class="separator"></div><button type="button" data-tab-action="closeAll" class="danger">关闭全部页面</button><button type="button" data-tab-action="history">查看访问历史</button>';
    menu.addEventListener('click',e=>{
      const action=e.target.closest('[data-tab-action]')?.dataset.tabAction,page=menu.dataset.page;
      workspacePageTabsCloseMenu();if(!action||!page)return;
      if(action==='close')workspacePageTabsClose(page);
      else if(action==='closeOthers')workspacePageTabsCloseOthers(page);
      else if(action==='closeLeft'||action==='closeRight')workspacePageTabsCloseSide(page,action==='closeLeft'?'left':'right');
      else if(action==='closeAll')workspacePageTabsCloseAll();
      else if(action==='history')workspacePageTabsOpenHistory();
    });
    document.body.appendChild(menu);workspacePageTabs.menu=menu;
  }
  menu.dataset.page=page;menu.hidden=false;
  const rect=menu.getBoundingClientRect();
  menu.style.left=Math.max(8,Math.min(event.clientX,innerWidth-rect.width-8))+'px';
  menu.style.top=Math.max(8,Math.min(event.clientY,innerHeight-rect.height-8))+'px';
  menu.querySelector('button')?.focus();
}
function workspacePageTabsKeydown(event){
  if(event.defaultPrevented)return;
  const target=event.target,tag=target?.tagName;
  if(tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT'||target?.isContentEditable)return;
  const mod=event.ctrlKey||event.metaKey;
  if(mod&&(event.key==='Tab'||event.key==='PageDown'||event.key==='PageUp')){
    event.preventDefault();workspacePageTabsSwitch(event.shiftKey||event.key==='PageUp'?-1:1);return;
  }
  if(mod&&!event.shiftKey&&!event.altKey&&/^\d$/.test(event.key)){
    const index=Number(event.key)-1,tab=workspacePageTabsVisible()[index];
    if(tab){event.preventDefault();workspacePageTabsActivate(tab.page)}
  }
}
function workspaceInitPageTabs(){
  if(workspacePageTabs.bound)return;
  workspacePageTabs.bound=true;workspacePageTabsSyncAccount();
  const host=document.getElementById('ws-page-tabs'),history=document.getElementById('ws-page-history'),historyButton=document.getElementById('ws-page-history-toggle');
  if(host){
    const scroll=host.closest?.('.ws-page-tabs-scroll');
    scroll?.addEventListener('wheel',event=>{
      if(event.ctrlKey||event.shiftKey||event.deltaX||!event.deltaY||scroll.scrollWidth<=scroll.clientWidth)return;
      const before=scroll.scrollLeft;
      scroll.scrollLeft+=event.deltaY*(event.deltaMode===1?16:event.deltaMode===2?scroll.clientWidth:1);
      if(before!==scroll.scrollLeft)event.preventDefault();
    },{passive:false});
    host.addEventListener('click',event=>{
      const close=event.target.closest('[data-page-tab-close]');
      const tab=event.target.closest('[data-page-tab]');
      if(close)workspacePageTabsClose(close.dataset.pageTabClose);
      else if(tab)workspacePageTabsActivate(tab.dataset.pageTab);
      else return;
      host.querySelector('[aria-selected="true"]')?.focus({preventScroll:true});
    });
    host.addEventListener('keydown',event=>{
      const tab=event.target.closest('[data-page-tab]');
      if(!tab||event.ctrlKey||event.metaKey||event.altKey)return;
      const tabs=[...host.querySelectorAll('[data-page-tab]')];
      const index=tabs.indexOf(tab);
      switch(event.key){
        case 'ArrowLeft': workspacePageTabsActivate(tabs[(index+tabs.length-1)%tabs.length].dataset.pageTab); break;
        case 'ArrowRight': workspacePageTabsActivate(tabs[(index+1)%tabs.length].dataset.pageTab); break;
        case 'Home': workspacePageTabsActivate(tabs[0].dataset.pageTab); break;
        case 'End': workspacePageTabsActivate(tabs.at(-1).dataset.pageTab); break;
        case 'Delete': workspacePageTabsClose(tab.dataset.pageTab); break;
        default: return;
      }
      event.preventDefault();
      host.querySelector('[aria-selected="true"]')?.focus({preventScroll:true});
    });
    host.addEventListener('contextmenu',event=>{const tab=event.target.closest('[data-page-tab]');if(tab)workspacePageTabsShowMenu(event,tab.dataset.pageTab)})
  }
  historyButton?.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();workspacePageTabsOpenHistory()});
  history?.addEventListener('click',event=>{
    const clear=event.target.closest('[data-history-clear]');
    if(clear){workspacePageTabs.history=[];workspacePageTabsRenderHistory();return}
    const row=event.target.closest('[data-history-index]');if(!row)return;
    const route=workspacePageTabs.history[Number(row.dataset.historyIndex)];if(!route||!workspacePageTabsIsAllowed(route.page))return;
    workspacePageTabsCloseHistory();nav(route.page,route.sub||undefined);
  });
  document.addEventListener('mousedown',event=>{
    if(workspacePageTabs.menu&&!workspacePageTabs.menu.hidden&&!event.target.closest('#ws-page-tab-menu'))workspacePageTabsCloseMenu();
    if(history&&!history.hidden&&!event.target.closest('#ws-page-history,#ws-page-history-toggle'))workspacePageTabsCloseHistory();
  });
  document.addEventListener('keydown',workspacePageTabsKeydown);
  workspacePageTabsRender();
}
function workspaceInitNav(){
  if(!workspaceNav.bound){
    let saved={};try{const parsed=JSON.parse(localStorage.getItem('cdp_material_nav_v1')||'{}');if(parsed&&typeof parsed==='object'&&!Array.isArray(parsed))saved=parsed}catch(_){}
    workspaceNav.category=WORKSPACE_CATEGORIES[saved.category]?saved.category:'resources';
    workspaceNav.layout=['flat','tree'].includes(saved.layout)?saved.layout:'category';
    workspaceNav.expanded=saved.expanded&&typeof saved.expanded==='object'?saved.expanded:{resources:true};
    workspaceNav.lastPages=saved.lastPages&&typeof saved.lastPages==='object'&&!Array.isArray(saved.lastPages)?saved.lastPages:{};
    document.body.classList.toggle('ws-nav-compact',!!saved.compact);
    document.body.classList.toggle('ws-nav-flat',workspaceNav.layout==='flat');
    document.body.classList.remove('sb-dock');
    document.addEventListener('keydown',event=>{
      if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){
        event.preventDefault();workspaceFocusSearch();
      }
      if(event.key==='Escape'){
        const styleMenu=document.getElementById('ws-nav-style-menu');if(styleMenu&&!styleMenu.hidden)return;
        if(document.getElementById('ws-nav-query')===document.activeElement){document.getElementById('ws-nav-query').value='';workspaceFilterNav('');}
        workspaceCloseMobileNav();
      }
    });
    window.matchMedia('(max-width:860px)').addEventListener('change',event=>{
      if(!event.matches&&document.body.classList.contains('ws-nav-mobile-open'))workspaceCloseMobileNav();
      workspaceNavSync(false);
    });
    workspaceNav.bound=true;
  }
  workspaceBindNavTooltips();
  workspaceBindNavStyleMenu();
  workspaceHydrateIcons(document.querySelector('.sidebar'));
  workspaceHydrateIcons(document.getElementById('ws-nav-style-menu'));
  workspaceNavSync();workspaceInitPageTabs();workspaceInitPresentation();
}
function workspaceSaveNav(){
  try{localStorage.setItem('cdp_material_nav_v1',JSON.stringify({category:workspaceNav.category,layout:workspaceNav.layout,expanded:workspaceNav.expanded,lastPages:workspaceNav.lastPages,compact:document.body.classList.contains('ws-nav-compact')}))}catch(_){}
}
function workspaceSelectCategory(category){
  const config=WORKSPACE_CATEGORIES[category];if(!config)return;
  if(workspaceNav.layout==='tree'){
    workspaceNav.expanded[category]=!workspaceNav.expanded[category];
    workspaceSaveNav();workspaceNavSync(false);return;
  }
  workspaceNav.category=category;
  workspaceSaveNav();
  // 一级菜单只负责展开对应的二级菜单，不改变当前页面。
  workspaceNavSync(false);
}
function workspaceGo(page,sub){
  const search=document.getElementById('ws-nav-query');if(search)search.value='';
  workspaceState.navSearch=false;workspaceCloseMobileNav();
  if(!canAccess(page)){
    const alternatives={deploy:'milestones',monitoralerts:'notify','external-api':'api-test'};
    const alternative=alternatives[page];if(alternative&&canAccess(alternative)){nav(alternative);return}
  }
  nav(page,sub);
}
function workspaceRenderTree(active,query){
  const fixed=document.querySelector('.ws-nav-fixed');if(!fixed)return;
  let tree=document.getElementById('ws-nav-tree');
  if(workspaceNav.layout!=='tree'){if(tree)tree.hidden=true;return}
  if(!tree){tree=document.createElement('div');tree.id='ws-nav-tree';tree.className='ws-nav-tree';fixed.append(tree)}
  tree.hidden=false;
  const focused=document.activeElement?.closest?.('[data-tree-category]')?.dataset.treeCategory;
  const html=Object.entries(WORKSPACE_CATEGORIES).map(([key,category])=>{
    const pages=category.pages.filter(page=>workspaceCanOpenNav(page)&&isLoggedIn()&&
      (!query||[workspacePageTabMeta(page).title,workspaceSearchAliases(page)].join(' ').toLowerCase().includes(query)));
    if(!pages.length)return '';
    const expanded=!!query||!!workspaceNav.expanded[key];
    return `<div class="ws-tree-group"><button type="button" class="ws-domain" data-tree-category="${key}" aria-expanded="${expanded}" onclick="workspaceSelectCategory('${key}')">
      ${workspaceIcon(({resources:'cloud',operations:'activity',automation:'clock',system:'settings'})[key])}<span>${escH(category.label)}</span><span class="ws-tree-arrow">${workspaceIcon('chevronRight')}</span></button>
      <div class="ws-tree-children" ${expanded?'':'hidden'}>${pages.map(page=>{
        const meta=workspacePageTabMeta(page);
        return `<button type="button" class="ni ${page===active?'active':''}" ${page===active?'aria-current="page"':''} data-tree-page="${page}" onclick="workspaceGo('${page}'${page==='opsmon'?",'digest'":''})">
          <span class="ni-ic">${workspaceIcon(meta.icon)}</span><span class="ni-copy"><span class="ni-lb">${escH(meta.title)}</span></span></button>`;
      }).join('')}</div></div>`;
  }).join('');
  if(tree.innerHTML!==html){tree.innerHTML=html;if(focused)tree.querySelector(`[data-tree-category="${focused}"]`)?.focus()}
}
function workspaceNavSync(openActive=true){
  workspaceHideNavTooltip();
  const compact=workspaceNavIsCompact();
  workspaceUpdateNavToggle();
  const active=workspaceMenuPage(document.body.dataset.wsRoute||document.querySelector('.page.active')?.id?.replace('page-','')||'dashboard');
  const activeCategory=Object.keys(WORKSPACE_CATEGORIES).find(key=>WORKSPACE_CATEGORIES[key].pages.includes(active));
  if(openActive&&activeCategory){workspaceNav.category=activeCategory;workspaceNav.lastPages[activeCategory]=active;workspaceSaveNav()}
  if(!WORKSPACE_CATEGORIES[workspaceNav.category]?.pages.some(page=>workspaceCanOpenNav(page))){
    workspaceNav.category=Object.keys(WORKSPACE_CATEGORIES).find(key=>WORKSPACE_CATEGORIES[key].pages.some(page=>workspaceCanOpenNav(page)))||'resources';
  }
  const query=(document.getElementById('ws-nav-query')?.value||'').trim().toLowerCase();
  let matches=0;
  document.querySelectorAll('.sidebar .ni[data-nav]').forEach(item=>{
    const page=item.dataset.nav;const allowed=isLoggedIn()&&workspaceCanOpenNav(page);
    const text=item.textContent+' '+workspaceSearchAliases(page);
    item.hidden=!allowed||!!query&&!text.toLowerCase().includes(query);
    item.classList.toggle('active',page===active);
    const label=item.querySelector('.ni-lb')?.textContent||'';
    item.dataset.wsTooltip=label;item.title=compact?'':label;
    item.setAttribute('aria-label',label);
    if(page===active)item.setAttribute('aria-current','page');else item.removeAttribute('aria-current');
    if(!item.hidden)matches++;
  });
  document.querySelectorAll('.ws-menu-section[data-category]').forEach(section=>{
    const category=section.dataset.category;
    const allowed=WORKSPACE_CATEGORIES[category].pages.some(page=>workspaceCanOpenNav(page));
    const hasMatch=[...section.querySelectorAll('.ni[data-nav]')].some(item=>!item.hidden);
    section.hidden=!allowed||!hasMatch||(!query&&workspaceNav.layout!=='flat'&&category!==workspaceNav.category);
    const button=document.querySelector(`.ws-domain[data-domain="${category}"]`);
    if(button){button.hidden=!allowed;button.setAttribute('aria-pressed',String(category===workspaceNav.category));button.dataset.wsTooltip=WORKSPACE_CATEGORIES[category].label;button.title=compact?'':button.dataset.wsTooltip;button.setAttribute('aria-label',button.dataset.wsTooltip)}
  });
  const context=document.querySelector('.ws-context-nav');
  if(context){
    context.hidden=!context.querySelector('.ws-menu-section:not([hidden])');
    const group=query||workspaceNav.layout==='flat'?'':workspaceNav.category;
    if(group&&group!==workspaceNav.visibleGroup)context.scrollTop=0;
    workspaceNav.visibleGroup=group;
  }
  document.body.classList.toggle('ws-nav-flat',workspaceNav.layout==='flat');
  document.body.classList.toggle('ws-nav-tree',workspaceNav.layout==='tree');
  workspaceRenderTree(active,query);
  const navLabel=document.querySelector('.ws-domain-label');if(navLabel)navLabel.textContent=workspaceNav.layout==='flat'?'功能导航':'工作空间';
  const empty=document.getElementById('ws-nav-empty');if(empty)empty.hidden=!query||matches>0;
  document.body.classList.toggle('ws-searching',!!query);
  const breadcrumb=document.getElementById('ws-crumbs');
  if(breadcrumb)breadcrumb.innerHTML=`CloudDeploy <span>/</span> ${escH(activeCategory?WORKSPACE_CATEGORIES[activeCategory].label:'工作空间')}`;
}
function workspaceSearchAliases(page){
  return {
    servers:'servers nodemon dkops docker 机器 大区 Docker 节点详情 节点监控 可见性 SSH 文件夹 容器 CPU 内存 磁盘 进程',
    bastion:'oci ssh session 堡垒机 会话',monitor:'ssh shell terminal 终端',
    deploy:'deploy milestones release rollback 发布 回滚 版本 一键部署 里程碑 milestone 附加更新 ddl dml mysql nacos',
    upload:'upload xfer transfer minio s3 bucket 上传 下载 存储 浏览 文件 传输记录',
    monitoralerts:'monitoralerts notify 监控 告警 报警 docker swarm cpu 抑制 维护窗口 通知设置 邮件 钉钉 webhook 站内信 模板 分组',
    'external-api':'external-api api-test api-docs 接口管理 接口测试 Swagger 文档 API 调试',
    swarm:'集群 服务 堆栈 工作负载',scripts:'script cron 脚本 定时',
    opsmon:'报警 简讯 余额 费用 ssl 域名 证书 通知 邮件 钉钉',
    scheduler:'后端 定时 任务 备份',users:'账号 角色 权限 oci',
    config:'配置 大区 机器 存储 下载 终端 外观 主题 系统'
  }[page]||'';
}
function workspaceFocusSearch(){
  if(window.matchMedia('(max-width:860px)').matches)workspaceOpenMobileNav();
  else if(document.body.classList.contains('ws-nav-compact')){
    workspaceSetNavCompact(false);
  }
  document.getElementById('ws-nav-query')?.focus();
}
function workspaceFilterNav(value){workspaceState.navSearch=!!String(value||'').trim();workspaceNavSync(false)}
function workspaceOpenMobileNav(){
  document.body.classList.add('ws-nav-mobile-open');
  const backdrop=document.querySelector('.ws-mobile-backdrop');if(backdrop)backdrop.hidden=false;
  workspaceUpdateNavToggle();
  document.querySelector('.sidebar .ws-nav-close')?.focus({preventScroll:true});
}
function workspaceCloseMobileNav(){
  const wasOpen=document.body.classList.contains('ws-nav-mobile-open');
  const restore=wasOpen&&document.activeElement?.closest('.sidebar,.ws-mobile-backdrop');
  document.body.classList.remove('ws-nav-mobile-open');
  const backdrop=document.querySelector('.ws-mobile-backdrop');if(backdrop)backdrop.hidden=true;
  workspaceUpdateNavToggle();
  if(restore)document.querySelector('.ws-top-nav-toggle')?.focus({preventScroll:true});
}
function workspaceCompactNav(){
  workspaceHideNavTooltip();
  if(window.matchMedia('(max-width:860px)').matches){
    if(document.body.classList.contains('ws-nav-mobile-open'))workspaceCloseMobileNav();else workspaceOpenMobileNav();return;
  }
  workspaceSetNavCompact(!document.body.classList.contains('ws-nav-compact'));
}
function workspaceSetNavLayout(layout){
  if(!['flat','category','tree'].includes(layout))return;
  workspaceHideNavTooltip();workspaceNav.layout=layout;
  document.body.classList.toggle('ws-nav-flat',layout==='flat');
  workspaceSaveNav();workspaceNavSync(false);workspaceUpdateNavStyleMenu();
  window.dispatchEvent(new Event('resize'));
}
function workspaceUpdateNavStyleMenu(){
  const menu=document.getElementById('ws-nav-style-menu');
  menu?.querySelectorAll('[data-nav-layout]').forEach(item=>item.setAttribute('aria-checked',String(item.dataset.navLayout===workspaceNav.layout)));
}
function workspaceShowNavStyleMenu(event){
  event?.preventDefault?.();event?.stopPropagation?.();
  const menu=document.getElementById('ws-nav-style-menu');if(!menu)return false;
  workspaceUpdateNavStyleMenu();menu.hidden=false;
  const target=event?.currentTarget?.closest?.('.sidebar,.ws-top-nav-toggle');
  const rect=target?.getBoundingClientRect?.();
  const x=Number(event?.clientX)>0?Number(event.clientX):(rect?.left||12);
  const y=Number(event?.clientY)>0?Number(event.clientY):(rect?.bottom||72);
  const width=menu.offsetWidth||230,height=menu.offsetHeight||150,pad=8;
  menu.style.left=Math.max(pad,Math.min(x,window.innerWidth-width-pad))+'px';
  menu.style.top=Math.max(pad,Math.min(y,window.innerHeight-height-pad))+'px';
  menu.querySelector('[aria-checked="true"]')?.focus({preventScroll:true});
  return false;
}
function workspaceBindNavStyleMenu(){
  if(workspaceNav.styleMenuBound)return;
  const sidebar=document.querySelector('.sidebar'),menu=document.getElementById('ws-nav-style-menu');if(!sidebar||!menu)return;
  sidebar.addEventListener('contextmenu',event=>workspaceShowNavStyleMenu(event));
  menu.addEventListener('click',event=>{
    const item=event.target.closest('[data-nav-layout]');if(!item)return;
    workspaceSetNavLayout(item.dataset.navLayout);menu.hidden=true;
  });
  document.addEventListener('pointerdown',event=>{if(!menu.hidden&&!menu.contains(event.target))menu.hidden=true});
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&!menu.hidden){menu.hidden=true;return}
    if((event.key==='ContextMenu'||event.shiftKey&&event.key==='F10')&&event.target.closest?.('.sidebar,.ws-top-nav-toggle'))workspaceShowNavStyleMenu(event);
  });
  window.addEventListener('resize',()=>{if(!menu.hidden)menu.hidden=true});
  workspaceNav.styleMenuBound=true;
}
function workspaceSetNavCompact(compact){
  // CSS clips a fixed text canvas; this listener only refits terminal/page content.
  const sidebar=document.querySelector('.sidebar');
  clearTimeout(workspaceNav.motionTimer);
  if(workspaceNav.motionEnd)sidebar?.removeEventListener('transitionend',workspaceNav.motionEnd);
  document.body.classList.remove('ws-nav-changing');
  document.body.classList.toggle('ws-nav-compact',!!compact);
  workspaceSaveNav();workspaceNavSync(false);
  const finish=event=>{
    if(event&&(event.target!==sidebar||event.propertyName!=='width'))return;
    clearTimeout(workspaceNav.motionTimer);
    sidebar?.removeEventListener('transitionend',finish);workspaceNav.motionEnd=null;
    window.dispatchEvent(new Event('resize'));
  };
  if(sidebar&&!window.matchMedia('(prefers-reduced-motion:reduce)').matches){
    workspaceNav.motionEnd=finish;sidebar.addEventListener('transitionend',finish);
    workspaceNav.motionTimer=setTimeout(finish,420);
  }else finish();
}

function workspaceUpdateNavToggle(){
  const compact=workspaceNavIsCompact();
  document.querySelectorAll('.ws-top-nav-toggle').forEach(button=>{
    button.setAttribute('aria-label',compact?'展开导航':'收起导航');button.setAttribute('aria-expanded',String(!compact));button.title=(compact?'展开导航':'收起导航')+'；右键切换菜单样式';
  });
  workspaceUpdateNavStyleMenu();
}
function workspaceNavIsCompact(){
  return !document.body.classList.contains('ws-nav-mobile-open')&&(document.body.classList.contains('ws-nav-compact')||window.matchMedia('(max-width:860px)').matches);
}
function workspaceNavTipPosition(rect,size,viewport){
  return {left:Math.max(8,Math.min(rect.right+12,viewport.width-size.width-8)),
    top:Math.max(8,Math.min(rect.top+(rect.height-size.height)/2,viewport.height-size.height-8))};
}
function workspaceHideNavTooltip(){
  if(workspaceNav.tooltip)workspaceNav.tooltip.hidden=true;
  const owner=workspaceNav.tooltipOwner;
  if(owner){
    const tokens=(owner.getAttribute('aria-describedby')||'').split(/\s+/).filter(token=>token&&token!=='ws-nav-tooltip');
    if(tokens.length)owner.setAttribute('aria-describedby',tokens.join(' '));else owner.removeAttribute('aria-describedby');
    if(workspaceNav.tooltipTitle)owner.title=workspaceNav.tooltipTitle;
  }
  workspaceNav.tooltipOwner=null;workspaceNav.tooltipTitle='';
}
function workspaceShowNavTooltip(owner){
  if(!owner||!workspaceNavIsCompact()){workspaceHideNavTooltip();return}
  const label=owner.dataset.wsTooltip||owner.getAttribute('aria-label')||owner.title;
  if(!label)return;
  workspaceHideNavTooltip();
  let tip=workspaceNav.tooltip;
  if(!tip){tip=document.createElement('div');tip.id='ws-nav-tooltip';tip.className='ws-nav-tooltip';tip.setAttribute('role','tooltip');document.body.appendChild(tip);workspaceNav.tooltip=tip}
  workspaceNav.tooltipOwner=owner;workspaceNav.tooltipTitle=owner.title||'';owner.removeAttribute('title');
  tip.textContent=label;tip.hidden=false;
  const pos=workspaceNavTipPosition(owner.getBoundingClientRect(),tip.getBoundingClientRect(),{width:innerWidth,height:innerHeight});
  tip.style.left=pos.left+'px';tip.style.top=pos.top+'px';
  const tokens=(owner.getAttribute('aria-describedby')||'').split(/\s+/).filter(Boolean);tokens.push(tip.id);owner.setAttribute('aria-describedby',[...new Set(tokens)].join(' '));
}
function workspaceBindNavTooltips(){
  if(workspaceNav.tooltipsBound)return;workspaceNav.tooltipsBound=true;
  const sidebar=document.querySelector('.sidebar');if(!sidebar)return;
  const selector='.ni[data-nav],.ws-domain,.ws-search-trigger,#theme-ind';
  sidebar.addEventListener('pointerover',event=>{const item=event.target.closest(selector);if(item&&item!==workspaceNav.tooltipOwner)workspaceShowNavTooltip(item)});
  sidebar.addEventListener('pointerout',event=>{const item=event.target.closest(selector);if(item&&!item.contains(event.relatedTarget))workspaceHideNavTooltip()});
  sidebar.addEventListener('focusin',event=>{const item=event.target.closest(selector);if(item)workspaceShowNavTooltip(item)});
  sidebar.addEventListener('focusout',workspaceHideNavTooltip);
  document.addEventListener('click',workspaceHideNavTooltip,true);
  document.addEventListener('scroll',workspaceHideNavTooltip,true);
  document.addEventListener('keydown',event=>{if(event.key==='Escape')workspaceHideNavTooltip()});
  window.addEventListener('resize',workspaceHideNavTooltip);
}

function workspaceLatestSession(machine){
  if(!machine)return null;
  return getMchBastionSess(machine)||SESS.filter(s=>s.bastion_config_id===machine.id||(s.region===machine.region&&s.role===machine.role))
    .sort((a,b)=>basSessionExpiry(b)-basSessionExpiry(a))[0]||null;
}
function workspaceRenderRegionFilter(){
  const select=document.getElementById('bas-f-rgn');if(!select)return;
  const html='<option value="">全部大区</option>'+getBastionFolders().map(r=>`<option value="${escH(r)}">${escH(r)} · ${escH(basRgnLabel(r))}</option>`).join('');
  if(select.innerHTML!==html){select.innerHTML=html;select.value=basActiveRgn||''}
}
function workspaceRenderBasMetrics(){
  const host=document.getElementById('bas-metrics');if(!host)return;
  const machines=getBasRgnMachines(basActiveRgn);
  const counts={ok:0,exp:0,none:0,dead:0,queued:0};
  for(const machine of machines)counts[basMchBreathSt(machine)]++;
  const metrics=[
    ['', '全部机器',machines.length,'当前大区范围','acc'],
    ['live','有效会话',counts.ok+counts.exp,'包含即将过期的会话','ok'],
    ['exp','即将过期',counts.exp,'剩余不足 30 分钟','warn'],
    ['pending','待处理',counts.none+counts.dead,'未申请或已失效','muted'],
  ];
  const select=document.getElementById('bas-f-st');
  if(!host.childElementCount){
    host.innerHTML=metrics.map(([state,label,,detail,tone])=>
      `<button type="button" class="ws-metric ${tone}" data-state="${state}" title="${detail}"><span>${label}</span><strong></strong></button>`).join('');
    host.onclick=event=>{
      const button=event.target.closest('button[data-state]');
      if(!button)return;
      select.value=select.value===button.dataset.state?'':button.dataset.state;
      rBasContent();
    };
  }
  metrics.forEach(([state,,count],i)=>{
    const button=host.children[i];
    button.setAttribute('aria-pressed',String(select.value===state));
    button.querySelector('strong').textContent=count;
  });
}
function workspaceMaybeSyncSessions(){workspaceRenderSyncIndicator();if(typeof basRestoreCandidates==='function')basRestoreCandidates()}

function workspaceBastionRows(machines){
  const groups=new Map(),regions=getBastionFolders();
  machines.forEach(machine=>{if(!groups.has(machine.region))groups.set(machine.region,[]);groups.get(machine.region).push(machine)});
  return [...groups].map(([region,items])=>{
    const tone=basRgnTone(region,Math.max(0,regions.indexOf(region)));
    const valid=items.filter(m=>['ok','exp'].includes(basMchBreathSt(m))).length;
    const label=basRgnLabel(region);
    const heading=`<tr class="ws-bas-region" data-region="${escH(region)}" style="--ws-region-color:${escH(tone.accent)}"><td colspan="7"><div class="ws-bas-region-bar"><span class="ws-bas-region-code">${escH(region)}</span><strong>${escH(label===region?'大区 '+region:label)}</strong><span class="ws-bas-region-count">${items.length} 台机器 · ${valid} 台有有效会话</span></div></td></tr>`;
    return heading+items.map(m=>basMchRowHtml(m,{regionColor:tone.accent})).join('');
  }).join('');
}
function workspaceSyncOriginSummary(counts){
  const c=counts&&typeof counts==='object'?counts:{};
  return [
    ['本机当前用户',Number(c.local_current_user)||0],
    ['本机其他系统用户',Number(c.local_system_user)||0],
    ['OCI 当前用户',Number(c.oci_current_user)||0],
    ['手动确认',Number(c.manual)||0],
    ['本地缓存',Number(c.cached)||0],
  ].filter(([,count])=>count>0).map(([label,count])=>`${label} ${count}`).join(' · ');
}
function workspaceSessionSyncSummary(result){
  const issues=Array.isArray(result.issues)?result.issues:[
    ...(result.warnings||[]).map(message=>({severity:'warning',message})),
    ...(result.errors||[]).map(message=>({severity:'error',message}))
  ];
  const invalidated=Number(result.invalidated_count)||0;
  if(invalidated&&!issues.some(issue=>issue.code==='local_remote_mismatch'))issues.push({code:'local_remote_mismatch',severity:'warning',message:`${invalidated} 个本地会话无法与远程会话目录安全匹配，已标记失效`,action:'请检查会话状态并重新申请本人会话。'});
  if(!result.ok&&!issues.length)issues.push({severity:'error',message:result.error||'会话同步失败',action:'检查配置或连接后重新同步。'});
  const attention=issues.filter(issue=>['warning','error'].includes(issue.severity));
  const regions=(result.region_results||[]).filter(r=>r.ok).map(r=>r.region);
  const skipped=Number(result.skipped_count)||0;
  const pending=Number(result.unverified_count)||((result.unverified_candidates||[]).length||0);
  const rejected=Math.max(0,skipped-pending);
  const manual=result.source==='manual_confirmation';
  const origins=workspaceSyncOriginSummary(result.origin_counts);
  const summary=manual?`已手动确认并导入 ${Number(result.count)||0} 个有效会话${skipped?' · 仍有 '+skipped+' 个待确认':''}`:result.ok?`已同步 ${Number(result.count)||0} 个可复用有效会话${regions.length?' · '+regions.join(' / '):''}${origins?' · '+origins:''}${pending?' · '+pending+' 个待确认导入':''}${rejected?' · '+rejected+' 个校验不通过，已跳过':''}${invalidated?' · '+invalidated+' 个本地会话已失效':''}`:'同步失败，保留现有缓存';
  return {issues,attention,tone:attention.length?'warn':'ok',summary,
    hint:manual?'已更新机器当前使用的会话；到期时间沿用 OCI 真实有效期。此前的同步结果保留为历史记录。':Array.isArray(result.unverified_candidates)&&result.unverified_candidates.length?'本机申请记录和 OCI 归属均无法确认的会话，才会进入「待确认会话」。请核对后手动导入。':attention.length?'有 '+attention.length+' 项需要检查，请查看各大区原因与处理方法。':skipped?'无需处理；已同步本机可识别或 OCI 归属可确认且配置匹配的会话。':'本机申请会区分当前用户与其他系统用户；有效期以 OCI 真实数据为准。'};
}
function workspaceSyncHistory(uid=getActiveUserId()){
  if(!uid)return [];
  if(!workspaceState.syncHistory[uid]){
    try{const saved=JSON.parse(sessionStorage.getItem('cdp_bastion_sync_history_v1:'+uid)||'[]');workspaceState.syncHistory[uid]=Array.isArray(saved)?saved.filter(row=>row&&typeof row==='object'&&typeof row.at==='string'&&Array.isArray(row.issues)&&Array.isArray(row.regions)).slice(0,20):[]}
    catch(_){workspaceState.syncHistory[uid]=[]}
  }
  return workspaceState.syncHistory[uid];
}
function workspaceSyncRecord(result,region=''){
  const info=workspaceSessionSyncSummary(result);
  return {at:result.synced_at||new Date().toISOString(),region:String(region||''),ok:!!result.ok,tone:info.tone,source:String(result.source||'sync'),
    summary:info.summary,hint:info.hint,count:Number(result.count)||0,skipped:Number(result.skipped_count)||0,pendingCount:Number(result.unverified_count)||((result.unverified_candidates||[]).length||0),expiredCount:Number(result.expired_count)||0,invalidatedCount:Number(result.invalidated_count)||0,durationMs:Number(result.duration_ms)||0,timedOut:!!result.timed_out,
    originCounts:Object.fromEntries(Object.entries(result.origin_counts||{}).map(([key,value])=>[String(key),Number(value)||0])),
    invalidatedSessions:(result.invalidated_sessions||[]).map(row=>({id:String(row.id||''),region:String(row.region||''),role:String(row.role||''),sessionName:String(row.session_name||''),expireTime:String(row.expire_time||''),reason:String(row.invalid_reason||'远程同步未匹配到该本地会话')})),
    issues:info.issues.map(issue=>({code:String(issue.code||''),region:String(issue.region||''),severity:String(issue.severity||'info'),message:String(issue.message||''),action:String(issue.action||''),detail:String(issue.detail||'')})),
    regions:(result.region_results||[]).map(row=>({region:String(row.region||''),ok:!!row.ok,count:Number(row.count)||0,skipped:Number(row.skipped_count)||0,pendingCount:Number(row.unverified_count)||0,expiredCount:Number(row.expired_count)||0,invalidatedCount:Number(row.invalidated_count)||0,durationMs:Number(row.duration_ms)||0,timedOut:!!row.timed_out,
      originCounts:Object.fromEntries(Object.entries(row.origin_counts||{}).map(([key,value])=>[String(key),Number(value)||0]))}))};
}
function workspaceRenderSyncIndicator(state=''){
  const button=document.getElementById('bas-sync-note');if(!button)return;
  const latest=workspaceSyncHistory()[0];
  const activeUid=String(getActiveUserId()||'');
  const tone=state||(workspaceState.syncingUsers[activeUid]?'running':latest?(latest.ok?latest.tone:'error'):'idle');
  const label=tone==='running'?'正在同步 OCI 会话，点击查看记录':latest?`${latest.source==='manual_confirmation'?'手动确认完成':latest.ok?'同步完成':'同步失败'} · ${latest.summary} · 点击查看同步记录`:'尚无同步记录，点击查看';
  button.className='ws-sync-orb '+tone;button.title=label;button.setAttribute('aria-label',label);
  button.innerHTML='<span class="ws-sync-orb-core" aria-hidden="true"></span>';
}
function workspaceRenderSyncNotice(result,uid=getActiveUserId(),region=''){
  const info=workspaceSessionSyncSummary(result),record=workspaceSyncRecord(result,region);
  if(uid){
    const history=workspaceSyncHistory(uid);history.unshift(record);history.splice(20);
    try{sessionStorage.setItem('cdp_bastion_sync_history_v1:'+uid,JSON.stringify(history))}catch(_){}
  }
  workspaceRenderSyncIndicator();
  if(document.getElementById('mo-workspace-sync')?.classList.contains('open'))workspaceRenderSyncHistory(0);
  return info;
}
function workspaceRenderSyncHistory(index=0){
  const host=document.getElementById('workspace-sync-history');if(!host)return;
  const restoreFocus=host.contains?.(document.activeElement);
  const history=workspaceSyncHistory();index=Math.max(0,Math.min(history.length-1,Number(index)||0));workspaceState.syncSelected=index;
  const record=history[index];
  if(!record){host.innerHTML='<div class="empty"><div class="empty-tx">暂无同步记录</div><div class="empty-sb">同步 OCI 会话后，可在这里查看各大区结果与处理说明。</div></div>';return}
  const manual=record.source==='manual_confirmation';
  const invalidated=Array.isArray(record.invalidatedSessions)?record.invalidatedSessions:[];
  const ownerWarning=record.ok&&!manual?'<div class="ws-sync-owner-warning" role="note">非本人申请会话，请及时检查会话有效性，尽量使用本人申请会话</div>':'';
  const invalidatedHtml=invalidated.length?`<section class="ws-sync-invalidated" aria-label="已失效的本地会话"><h4>本地未匹配会话已失效 · ${invalidated.length}</h4>${invalidated.map(row=>`<div class="ws-sync-invalidated-item"><div><strong>${escH(row.sessionName||row.id||'未命名会话')}</strong><span>${escH([row.region,row.role].filter(Boolean).join(' / ')||'未知机器')}</span></div><p>${escH(row.reason||'远程同步未匹配到该本地会话')}</p></div>`).join('')}</section>`:'';
  const runs=history.map((row,i)=>`<button type="button" class="ws-sync-run ${i===index?'active':''}" aria-pressed="${i===index}" onclick="workspaceRenderSyncHistory(${i})"><span class="ws-sync-run-dot ${row.ok?row.tone:'error'}"></span><span><strong>${escH(fmt(row.at))}</strong><small>${escH(row.region||'全部大区')} · ${row.source==='manual_confirmation'?'已导入 '+row.count+' 个':row.ok?'已同步 '+row.count+' 个':'同步失败'}</small></span></button>`).join('');
  const rejected=Math.max(0,(Number(record.skipped)||0)-(Number(record.pendingCount)||0));
  const stats=`<div class="ws-sync-record-stats"><div><span>${manual?'本次导入':'可复用有效会话'}</span><strong>${record.count}</strong></div>${manual?`<div><span>仍待确认</span><strong>${record.skipped}</strong></div>`:`<div><span>待确认</span><strong>${Number(record.pendingCount)||0}</strong></div><div><span>已跳过</span><strong>${rejected}</strong></div><div><span>已失效</span><strong>${Number(record.invalidatedCount)||0}</strong></div>`}</div>`;
  const regions=record.regions.length?`<div class="ws-sync-regions">${record.regions.map(row=>{const origin=workspaceSyncOriginSummary(row.originCounts),rejected=Math.max(0,row.skipped-row.pendingCount),elapsed=row.durationMs?' · '+(row.durationMs/1000).toFixed(1)+' 秒':'';return`<div><strong>${escH(row.region)}</strong><span>${row.ok?(manual?row.count+' 个已导入'+' · '+row.skipped+' 个待确认':row.count+' 个已同步'+(origin?' · '+origin:'')+(row.pendingCount?' · '+row.pendingCount+' 个待确认':'')+(rejected?' · '+rejected+' 个已跳过':'')+(row.invalidatedCount?' · '+row.invalidatedCount+' 个已失效':'')):(row.timedOut?'同步超时，保留缓存':'同步失败，保留缓存')}${elapsed}</span></div>`}).join('')}</div>`:'';
  const issues=record.issues.map(issue=>`<article class="ws-sync-issue ${['warning','error'].includes(issue.severity)?'needs-action':''}"><div>${issue.region?`<b>${escH(issue.region)}</b>`:''}<strong>${escH(issue.message)}</strong></div>${issue.action?`<p>${escH(issue.action)}</p>`:''}${issue.detail?`<details class="ws-sync-technical"><summary>技术详情</summary><pre>${escH(issue.detail)}</pre></details>`:''}</article>`).join('')||`<div class="ws-sync-clear">${manual?(record.skipped?'已完成所选会话导入，其余候选可从「查看待确认会话」继续核对。':'本次所选会话已导入并更新为当前使用。'):'会话已按真实有效期核验，无需处理。'}</div>`;
  host.innerHTML=`<nav class="ws-sync-runs" aria-label="同步记录">${runs}</nav><section class="ws-sync-record"><div class="ws-sync-record-heading"><span class="ws-sync-run-dot ${record.ok?record.tone:'error'}"></span><h3>${manual?'手动确认结果':record.ok?'同步结果':'同步未完成'}</h3><span>${escH(record.region||'全部大区')}${record.durationMs?' · '+(record.durationMs/1000).toFixed(1)+' 秒':''}</span></div><p>${escH(record.summary)}</p>${ownerWarning}${stats}<p class="xs tc3">${escH(record.hint)}</p>${regions}${invalidatedHtml}<div class="ws-sync-record-issues">${issues}</div></section>`;
  if(restoreFocus)host.querySelector('.ws-sync-run.active')?.focus();
}
function workspaceRecordManualConfirmation(imported,remaining,errors=[],uid=getActiveUserId()){
  if(!imported.length||uid!==getActiveUserId())return;
  const regions=[...new Set([...imported,...remaining].map(row=>row.region))];
  return workspaceRenderSyncNotice({ok:true,source:'manual_confirmation',count:imported.length,
    skipped_count:remaining.length,unverified_candidates:remaining,
    region_results:regions.map(region=>({region,ok:true,count:imported.filter(r=>r.region===region).length,skipped_count:remaining.filter(r=>r.region===region).length})),
    issues:errors.map(message=>({severity:'warning',code:'manual_import',message}))},uid,regions.join(' / '));
}
function workspaceCloseSyncHistory(){closeMo('mo-workspace-sync');document.getElementById('bas-sync-note')?.focus()}
function workspaceShowSyncHistory(){
  let modal=document.getElementById('mo-workspace-sync');
  if(!modal){
    modal=document.createElement('div');modal.id='mo-workspace-sync';modal.className='mo';modal.setAttribute('role','dialog');modal.setAttribute('aria-modal','true');modal.setAttribute('aria-labelledby','workspace-sync-title');
    modal.innerHTML='<div class="md ws-sync-dialog"><div class="md-hd"><div><div class="md-ttl" id="workspace-sync-title">会话同步记录</div><div class="xs tc3">保留当前账号最近 20 次同步与手动确认结果（历史状态）</div></div><button type="button" class="btn btn-g btn-sm" aria-label="关闭同步记录" onclick="workspaceCloseSyncHistory()">✕</button></div><div class="md-bd" id="workspace-sync-history"></div></div>';
    modal.addEventListener('keydown',event=>{
      if(event.key==='Escape'){event.preventDefault();workspaceCloseSyncHistory();return}
      if(event.key==='Tab'){
        const buttons=[...modal.querySelectorAll('button')],first=buttons[0],last=buttons.at(-1);
        if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus()}
        else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus()}
      }
    });
    document.body.appendChild(modal);
  }
  workspaceRenderSyncHistory(0);
  if(!modal.querySelector('.bas-review-link')){const button=document.createElement('button');button.className='btn btn-s btn-sm bas-review-link';button.textContent='查看待确认会话';button.onclick=()=>basReviewCandidates();modal.querySelector('.md-hd').insertBefore(button,modal.querySelector('[aria-label="关闭同步记录"]'))}
  openMo(modal.id);modal.querySelector('[aria-label="关闭同步记录"]').focus();
}
function workspaceShowSyncOutcome(force,result,autoHandled=false,options={}){
  if(!force||options.silent)return;
  if(autoHandled)return;
  const candidates=Array.isArray(result?.unverified_candidates)?result.unverified_candidates:[];
  const candidateModal=typeof document==='undefined'?null:document.getElementById('mo-bas-candidates');
  if(candidateModal?.classList.contains('open')&&typeof basRenderCandidates==='function'){
    const message=result?.ok?'同步完成，待确认列表已更新。':`同步失败：${cdpShortErr(result?.error||'未能读取 OCI 会话')}`;
    basRenderCandidates(message);
  }
  else if(result?.ok&&(candidates.length||options.openCandidates)&&typeof basRenderCandidates==='function')basRenderCandidates(candidates.length?'':(result?.error||'本次所选机器没有新的待确认远程会话。'));
  else workspaceShowSyncHistory();
}
async function workspaceSyncSessions(force=false,options={}){
  const uid=getActiveUserId();if(!uid)return;
  if(workspaceState.syncingUsers[uid])return;
  if(typeof basSetCandidateScope==='function')basSetCandidateScope(options.candidateScope??null);
  const region=basActiveRgn||'',key=`${uid}:${region}`;
  if(!workspaceHasBackend()){
    if(force){const result={ok:false,error:'请启动 Web 服务后再同步。'};workspaceRenderSyncNotice(result,uid,region);workspaceShowSyncOutcome(force,result,false,options)}
    else workspaceRenderSyncIndicator();
    return;
  }
  workspaceState.syncingUsers[uid]=true;workspaceRenderSyncIndicator('running');
  const button=document.getElementById('bas-sync-btn'),syncStarted=Date.now();
  const paintProgress=()=>{if(getActiveUserId()===uid&&button&&button.isConnected!==false){const seconds=Math.max(0,Math.floor((Date.now()-syncStarted)/1000));button.disabled=true;button.textContent=`正在同步 · ${seconds}s`;button.title='正在读取 OCI 会话；单次同步最长约 1 分钟'}};
  paintProgress();const progressTimer=setInterval(paintProgress,1000);
  try{
    const result=await workspaceAwaitWithTimeout(
      cdpApiCall('sync_bastion_sessions',region,uid,force,
        Array.isArray(options.machineTargets)?options.machineTargets:null),WORKSPACE_SYNC_TIMEOUT_MS,
      '同步超过 70 秒，已停止等待。请检查 VPN/代理；后端会在时限内自行结束。'
    );
    if(getActiveUserId()!==uid)return;
    if(!result||typeof result!=='object')throw new Error('会话同步返回异常');
    if(result.ok)workspaceState.lastSync[key]=Date.now();
    if(Array.isArray(result.sessions))SESS=basMergeRecentApplyResults(result.sessions,syncStarted);
    if(result.ok&&typeof basResolveQueueFromSyncedSessions==='function'){
      if(Array.isArray(result.sessions))basResolveQueueFromSyncedSessions(result.sessions,uid);
      if(Array.isArray(result.unverified_candidates))basResolveQueueFromSyncedSessions(result.unverified_candidates,uid,{pendingCandidates:true});
    }
    basUpdateCandidateButton(result.unverified_candidates||[]);
    workspaceRenderSyncNotice(result,uid,region);
    let autoHandled=false;
    if(result.ok&&typeof basAutoSyncHandleResult==='function')autoHandled=await basAutoSyncHandleResult(result,options);
    if(getActiveUserId()!==uid)return;
    rBasFolders();rBasContent();updBdgB();updDsSess();rMonMchList();
    workspaceShowSyncOutcome(force,result,autoHandled,options);
    return result;
  }catch(error){
    if(getActiveUserId()===uid){const result={ok:false,error:cdpShortErr(error)};workspaceRenderSyncNotice(result,uid,region);workspaceShowSyncOutcome(force,result,false,options);return result}
  }finally{
    clearInterval(progressTimer);delete workspaceState.syncingUsers[uid];
    if(getActiveUserId()===uid&&button){button.disabled=false;button.textContent='↻ 同步 OCI 会话';if(typeof basRenderAutoSync==='function')basRenderAutoSync();else button.title='手动同步 OCI 会话；点击右侧设置自动同步'}
    workspaceRenderSyncIndicator();
  }
}

function workspaceInitRuntime(){
  if(!workspaceHasBackend()){workspaceRenderScheduler();return}
  if(!workspaceState.timer){
    workspaceState.timer=setInterval(()=>{
      if(document.hidden||!isLoggedIn())return;
      if(document.getElementById('page-dashboard')?.classList.contains('active')){
        dsRefreshNodeAttention();
        dsRefreshAlerts();
      }
      if(['dashboard','scheduler','monitoralerts','bastion','opsmon'].some(page=>document.getElementById('page-'+page)?.classList.contains('active'))){
        workspaceRefreshRuntime();
      }
    },15000);
    document.addEventListener('visibilitychange',()=>{
      if(!document.hidden&&isLoggedIn()){
        dsRefreshNodeAttention();
        dsRefreshAlerts();
      }
    });
    workspaceRefreshRuntime();
  }
}
async function workspaceRefreshRuntime(feedback=false,forceFresh=false){
  if(workspaceState.runtimePromise){
    if(!forceFresh)return workspaceState.runtimePromise;
    try{await workspaceState.runtimePromise}catch(_){/* 下一次读取会给出完整结果 */}
    return workspaceRefreshRuntime(feedback,false);
  }
  if(!workspaceHasBackend()){
    workspaceState.status=null;workspaceState.error='';workspaceState.lastRuntimeIssues=[];
    workspaceRenderScheduler();
    return {ok:false,offline:true,issues:[]};
  }
  if(!isLoggedIn())return {ok:false,skipped:true,issues:[]};
  const uid=getActiveUserId();workspaceState.busy=true;
  const active=page=>document.getElementById('page-'+page)?.classList.contains('active');
  const readConfig=feedback||forceFresh||active('monitoralerts')||active('opsmon');
  const readSessions=feedback||forceFresh||active('bastion');
  const alertWrite=typeof monitorAlertsState!=='undefined'?monitorAlertsState.writeVersion:null;
  const certSaveVersion=typeof _sslCertCfgSaveVersion!=='undefined'?_sslCertCfgSaveVersion:0;
  const run=(async()=>{
    const issues=[];
    try{
      const [statusResult,configResult,sessionResult]=await Promise.allSettled([
        cdpApiCall('get_scheduler_status',uid),
        readConfig?cdpApiCall('get_config',uid):null,
        readSessions?cdpApiCall('get_sessions',uid):null
      ]);
      if(getActiveUserId()!==uid)return {ok:false,stale:true,issues:[]};

      if(statusResult.status==='fulfilled'&&statusResult.value?.ok){
        workspaceState.status=statusResult.value;workspaceState.error='';
      }else{
        const message=cdpShortErr(statusResult.status==='rejected'?statusResult.reason:(statusResult.value?.error||'无法读取调度状态'));
        workspaceState.error=message;issues.push({source:'scheduler',message});
      }

      if(configResult.status==='fulfilled'&&configResult.value&&configResult.value.ok!==false){
        const config=configResult.value;
        const keepCertConfig=(typeof sslCertIsBusy==='function'&&sslCertIsBusy())||
          (typeof _opsmonSavingCount!=='undefined'&&_opsmonSavingCount>0)||
          (typeof _sslCertCfgSaving!=='undefined'&&_sslCertCfgSaving)||
          (typeof _sslCertReplaceEditor!=='undefined'&&!!_sslCertReplaceEditor?.saving)||
          (typeof _sslCertCfgSaveVersion!=='undefined'&&certSaveVersion!==_sslCertCfgSaveVersion);
        if(typeof _cfgDirty==='undefined'||!_cfgDirty){
          if(config.ops_monitor){
            if(typeof monitorAlertsState!=='undefined'&&(monitorAlertsState.saving||monitorAlertsState.writeVersion!==alertWrite)){
              config.ops_monitor.node_alerts=CFG.ops_monitor?.node_alerts;
            }
            CFG.ops_monitor=opsmonTakeServerSnapshot(config.ops_monitor,false,keepCertConfig);
            if(typeof ensureOpsMonitorCfg==='function')ensureOpsMonitorCfg();
            if(!keepCertConfig&&typeof savedPersonalConfig==='object'&&savedPersonalConfig){
              try{savedPersonalConfig.ops_monitor=structuredClone(CFG.ops_monitor)}catch(_){}
            }
            window._opsmonLastBal=CFG.ops_monitor?.oracle_balance?.last_result||window._opsmonLastBal;
          }
          if(config.global?.config_backup)CFG.global.config_backup=config.global.config_backup;
        }else if(config.ops_monitor){
          opsmonTakeServerSnapshot(config.ops_monitor,true,keepCertConfig);
        }
      }else if(readConfig){
        issues.push({source:'config',message:cdpShortErr(configResult.status==='rejected'?configResult.reason:(configResult.value?.error||'配置读取失败'))});
      }

      if(sessionResult.status==='fulfilled'&&Array.isArray(sessionResult.value))SESS=sessionResult.value;
      else if(readSessions)issues.push({source:'sessions',message:cdpShortErr(sessionResult.status==='rejected'?sessionResult.reason:(sessionResult.value?.error||'会话读取失败'))});

      workspaceState.lastRuntimeAt=Date.now();workspaceState.lastRuntimeIssues=issues;
      _basKaLastRun=workspaceState.status||{};_basKaBePending=workspaceState.status?.bastion_pending||0;
      try{rBasKeepAliveUI();updBdgB()}catch(_){/* 单个视图异常不影响状态读取 */}
      if(active('monitoralerts')&&typeof rMonitorAlerts==='function')try{rMonitorAlerts({restoreView:false})}catch(_){}
      if(document.getElementById('page-bastion')?.classList.contains('active'))try{rBasContent()}catch(_){}
      if(document.getElementById('page-opsmon')?.classList.contains('active'))try{
        opsmonRenderBalance(window._opsmonLastBal);opsmonRenderSslTable();opsmonRenderDigest();opsmonRenderAutoChips();
        if(typeof _opsmonView!=='undefined'&&_opsmonView==='ssl'&&typeof _opsmonSslSub!=='undefined'&&_opsmonSslSub==='cert'&&!(typeof _sslCertSortMode!=='undefined'&&_sslCertSortMode)&&typeof sslCertRenderRunPage==='function'){
          sslCertRenderRunPage();
        }
      }catch(_){}
      try{opsmonRenderInboxBadge()}catch(_){}

      const requestCount=1+Number(!!readConfig)+Number(!!readSessions);
      const result={ok:issues.length===0,partial:issues.length>0&&issues.length<requestCount,issues,updatedAt:workspaceState.lastRuntimeAt};
      if(feedback){
        if(result.ok)toast('ok','状态已更新','仅刷新状态数据，未发起 SSH 采集');
        else if(workspaceState.error)toast('err','调度状态读取失败',workspaceState.error);
        else toast('warn','部分状态未更新',issues.map(item=>item.message).join('；'));
      }
      return result;
    }catch(error){
      const message=cdpShortErr(error);workspaceState.error=message;
      workspaceState.lastRuntimeAt=Date.now();workspaceState.lastRuntimeIssues=[{source:'ui',message}];
      if(feedback)toast('err','读取失败',message);
      return {ok:false,partial:false,issues:workspaceState.lastRuntimeIssues,updatedAt:workspaceState.lastRuntimeAt};
    }
  })();
  workspaceState.runtimePromise=run;
  try{return await run}
  finally{
    if(workspaceState.runtimePromise===run)workspaceState.runtimePromise=null;
    workspaceState.busy=false;workspaceRenderScheduler();
    if(document.getElementById('page-dashboard')?.classList.contains('active')&&typeof dsRenderDashboard==='function')try{dsRenderDashboard()}catch(_){/* 工作台刷新失败不影响后台轮询 */}
  }
}

async function workspaceRefreshDashboard(feedback=true){
  const button=document.getElementById('ds-refresh-btn'),label=document.getElementById('ds-refresh-label');
  if(button)button.disabled=true;
  if(label)label.textContent='刷新中…';
  try{
    const [runtime,nodeError,alertError]=await Promise.all([workspaceRefreshRuntime(false,true),dsRefreshNodeAttention(),dsRefreshAlerts()]);
    const issues=[...(runtime.issues||[])];
    if(nodeError)issues.push({source:'nodes',message:nodeError});
    if(alertError)issues.push({source:'alerts',message:alertError});
    const result={...runtime,ok:runtime.ok&&!nodeError&&!alertError,partial:runtime.partial||!!(runtime.ok&&(nodeError||alertError)),issues};
    if(feedback){
      if(result.ok)toast('ok','状态已更新','');
      else if(issues.length)toast(result.partial?'warn':'err','状态读取异常',issues.map(item=>item.message).join(' · '));
    }
    return result;
  }
  finally{if(button)button.disabled=false;if(label)label.textContent='刷新'}
}
function workspaceTaskRows(){
  const mon=ensureOpsMonitorCfg(),global=CFG.global||{};
  const alerts=mon.alerts_enabled!==false;
  const keepalive=basKaSavedPolicy()||{};
  return [
    {kind:'balance',name:'费用余额检查',icon:'¥',desc:'检查费用余额，并按预警规则发送通知',auto:mon.oracle_balance.auto||{},enabled:alerts&&mon.oracle_balance.enabled!==false&&!!mon.oracle_balance.auto?.enabled,allowed:canAccess('opsmon'),scope:'当前用户',job:`opsmon:${getActiveUserId()}`},
    {kind:'ssl',name:'SSL 到期检查',icon:'♧',desc:'检查证书有效期、连接异常与到期阈值',auto:mon.ssl.auto||{},enabled:alerts&&mon.ssl.enabled!==false&&!!mon.ssl.auto?.enabled,allowed:canAccess('opsmon'),scope:'当前用户',job:`opsmon:${getActiveUserId()}`},
    {kind:'node',name:'监控告警',icon:'activity',desc:'持续判断资源、Docker 服务与 Swarm 重启事件',auto:mon.node_alerts?.auto||{},enabled:(mon.node_alerts?.shared_monitor||alerts)&&mon.node_alerts?.enabled!==false&&!!mon.node_alerts?.auto?.enabled,allowed:canAccess('monitoralerts'),scope:mon.node_alerts?.shared_monitor?'公共监控':'当前用户',readOnly:!!mon.node_alerts?.shared_read_only,job:`opsmon:${getActiveUserId()}`},
    {kind:'bastion',name:'堡垒机自动续期',icon:'⌘',desc:'在生效时段内申请缺失会话、提前续期',auto:keepalive,enabled:!!keepalive.enabled,allowed:canAccess('bastion'),scope:'当前用户',job:'bastion'},
    {kind:'config_backup',name:'配置自动备份',icon:'▣',desc:'按计划备份配置及用户偏好，保留历史版本',auto:global.config_backup||{},enabled:!!global.config_backup?.enabled,allowed:canAccess('config'),scope:'系统任务',job:'config_backup'}
  ].filter(row=>row.allowed);
}
function workspaceSchedulerRecordView(record){
  const result=record?.result||{};
  const names={config_backup:'配置自动备份',bastion:'堡垒机续期检查'};
  const name=record?.job?.includes(':')&&result.node?'余额 / SSL / 节点检查':(names[record?.job]||'余额 / SSL 检查');
  const detail=record?.error||result.error||[
    result.balance?'余额 '+(result.balance.ok?'成功':'失败'):'',
    result.ssl?'SSL '+(result.ssl.ok?'成功':'失败'):'',
    result.node?`节点 ${result.node.alerts||0} 告警`:'',
    result.queued!==undefined?`入队 ${result.queued} 台`:'',
    result.file||'',
  ].filter(Boolean).join(' · ')||'已完成';
  return{name,detail,at:record?.at||'—',ok:record?.ok!==false};
}
function workspaceRenderSchedulerHistory(status){
  const records=Array.isArray(status?.history)?status.history:[],views=records.map(workspaceSchedulerRecordView);
  const history=document.getElementById('scheduler-history');
  if(history)history.innerHTML=views.map(view=>`<tr><td><strong>${escH(view.name)}</strong></td><td>${escH(view.at)}</td><td><span class="ws-result ${view.ok?'':'fail'}">${view.ok?'成功':'失败'}</span></td><td class="tc3">${escH(view.detail)}</td></tr>`).join('')||'<tr><td colspan="4"><div class="empty" style="padding:32px"><div class="empty-tx">暂无执行记录</div><div class="empty-sb">启用计划后，执行结果会显示在这里。</div></div></td></tr>';
  const success=views.filter(view=>view.ok).length,failed=views.length-success,latest=views[0];
  const summary=document.getElementById('scheduler-history-summary');
  if(summary)summary.innerHTML=`<div><span>记录总数</span><strong>${views.length}</strong></div><div class="ok"><span>执行成功</span><strong>${success}</strong></div><div class="${failed?'fail':''}"><span>执行失败</span><strong>${failed}</strong></div><div><span>最近运行</span><strong class="sm">${escH(latest?.at||'尚未执行')}</strong></div>`;
  const caption=document.getElementById('scheduler-history-caption');
  if(caption)caption.textContent=`当前服务进程 · ${views.length} 条记录 · 当前用户的预警及共享维护任务`;
  const dock=document.getElementById('scheduler-history-dock'),dockSub=document.getElementById('scheduler-history-dock-sub'),dockCount=document.getElementById('scheduler-history-dock-count');
  if(dock){dock.classList.toggle('fail',!!latest&&!latest.ok);dock.classList.toggle('empty',!latest)}
  if(dockSub)dockSub.textContent=latest?`${latest.name} · ${latest.at} · ${latest.ok?'成功':'失败'}`:'暂无记录，点击查看详情';
  if(dockCount)dockCount.textContent=String(views.length);
}
function workspaceSetRecordRect(panel,{left,top,width,height}){
  const margin=8;
  const maxWidth=window.innerWidth-2*margin,maxHeight=window.innerHeight-2*margin;
  width=Math.min(maxWidth,Math.max(Math.min(320,maxWidth),width));
  height=Math.min(maxHeight,Math.max(Math.min(250,maxHeight),height));
  left=Math.max(margin,Math.min(window.innerWidth-width-margin,left));
  top=Math.max(margin,Math.min(window.innerHeight-height-margin,top));
  panel.dataset.recordPlaced='';
  Object.assign(panel.style,{left:`${left}px`,top:`${top}px`,width:`${width}px`,height:`${height}px`});
}
function workspaceOpenRecordWindow(id,opener,onDock){
  const modal=document.getElementById(id),panel=modal.querySelector('.ws-record-window');
  if(modal.classList.contains('open'))return;
  modal.recordDock=()=>{onDock?.();opener?.focus()};
  delete panel.dataset.recordPlaced;
  panel.removeAttribute('style');
  if(panel.classList.contains('is-maximized'))workspaceToggleRecordWindow(id);
  if(!panel.dataset.recordBound){
    panel.dataset.recordBound='1';
    for(const handle of panel.querySelectorAll('[data-record-move],[data-record-resize]')){
      let drag=null;
      const resize=handle.hasAttribute('data-record-resize');
      handle.addEventListener('pointerdown',event=>{
        if(event.button!==0||!event.isPrimary||panel.classList.contains('is-maximized')||event.target.closest('button'))return;
        event.preventDefault();
        drag={rect:panel.getBoundingClientRect(),x:event.clientX,y:event.clientY};
        panel.dataset.recordDragging='';
        handle.setPointerCapture(event.pointerId);
      });
      handle.addEventListener('pointermove',event=>{
        if(!drag||!handle.hasPointerCapture(event.pointerId))return;
        const {left,top,width,height}=drag.rect,dx=event.clientX-drag.x,dy=event.clientY-drag.y;
        const rect=resize?{left,top,width:Math.min(window.innerWidth-left-8,width+dx),height:Math.min(window.innerHeight-top-8,height+dy)}:
          {left:left+dx,top:top+dy,width,height};
        workspaceSetRecordRect(panel,rect);
      });
      handle.addEventListener('lostpointercapture',()=>{drag=null;delete panel.dataset.recordDragging});
    }
    window.addEventListener('resize',()=>{
      if(modal.classList.contains('open')&&panel.hasAttribute('data-record-placed')&&!panel.classList.contains('is-maximized')){
        workspaceSetRecordRect(panel,panel.getBoundingClientRect());
      }
    });
    modal.addEventListener('keydown',event=>{
      if(event.key!=='Escape')return;
      event.stopPropagation();
      workspaceDockRecordWindow(id);
    });
  }
  openMo(id);
  modal.querySelector('[data-record-dock]').focus();
}
function workspaceToggleRecordWindow(id){
  const panel=document.querySelector(`#${id} .ws-record-window`);
  const max=panel.classList.toggle('is-maximized');
  const button=panel.querySelector('[data-record-maximize]');
  button.textContent=max?'还原':'最大化';
  if(!max&&panel.hasAttribute('data-record-placed'))workspaceSetRecordRect(panel,panel.getBoundingClientRect());
}
function workspaceDockRecordWindow(id){
  const modal=document.getElementById(id);
  closeMo(id);
  modal.recordDock?.();
  modal.recordDock=null;
}
function workspaceOpenSchedulerHistory(){
  workspaceRenderSchedulerHistory(workspaceState.status);
  workspaceOpenRecordWindow('mo-scheduler-history',document.getElementById('scheduler-history-dock'));
  workspaceHydrateIcons(document.getElementById('mo-scheduler-history'));
}
function workspaceRenderScheduler(){
  const engine=document.getElementById('scheduler-engine');const host=document.getElementById('scheduler-tasks');if(!engine||!host)return;
  const status=workspaceState.status;const running=!!status?.running&&!workspaceState.error;
  engine.classList.toggle('online',running);
  engine.innerHTML=`<span class="ws-status-dot"></span><div><strong>${running?'后端调度运行中':workspaceState.error?'无法连接后端':workspaceHasBackend()?'后端调度未运行':'本地预览 · 无后台执行'}</strong><span>${escH(workspaceState.error||(running?`${status.timezone||APP_TZ||'应用时区'} · 每 ${status.interval_sec} 秒检查 · 最近心跳 ${status.last_tick_at?fmt(new Date(status.last_tick_at*1000).toISOString()):'等待首轮检查'}`:'启动 Web 服务后，已启用任务会自动执行。'))}</span></div><span class="ws-engine-tag">${running?'BACKEND':'OFFLINE'}</span>`;
  host.innerHTML=workspaceTaskRows().map(row=>{
    const state=status?.jobs?.[row.job];const busy=!!state?.running||(row.kind==='bastion'&&status?.bastion_worker);
    const last=row.auto.last_run_ms?fmt(new Date(row.auto.last_run_ms).toISOString()):state?.last_run?.at||'尚未执行';
    const schedule=row.kind==='bastion'?`${row.auto.start_time||'00:00'}–${row.auto.end_time||'23:59'} · 提前 ${row.auto.renew_minutes||30} 分钟`:(row.kind==='config_backup'?glbSummary(row.auto):opsmonAutoSummary(row.auto));
    return `<article class="ws-task"><div class="ws-task-top"><span class="ws-task-icon">${workspaceIcon({balance:'coins',ssl:'shield',node:'activity',bastion:'key',config_backup:'folderCheck'}[row.kind])}</span><span class="ws-task-state ${busy?'busy':row.enabled?'on':''}">${busy?'执行中':row.enabled?'已启用':'未启用'}</span></div><h3>${row.name}</h3><p>${row.desc}</p><dl><div><dt>计划</dt><dd>${escH(schedule)}</dd></div><div><dt>最近执行</dt><dd>${escH(last)}</dd></div><div><dt>范围</dt><dd>${row.scope}</dd></div></dl><div class="ws-task-actions"><button type="button" class="btn btn-s btn-sm" onclick="workspaceEditTask('${row.kind}')">配置计划</button><button type="button" class="btn btn-g btn-sm" onclick="workspaceRunTask('${row.kind}')" ${!running||busy||!row.enabled?'disabled':''}>立即检查</button></div></article>`;
  }).join('');
  workspaceRenderSchedulerHistory(status);
  if(typeof TaskPage!=='undefined')TaskPage.refresh();
}
function workspaceEditTask(kind){
  if(kind==='balance'){nav('opsmon','balance');opsmonOpenBalAutoCfg()}
  else if(kind==='ssl'){nav('opsmon','ssl');opsmonOpenSslAutoCfg()}
  else if(kind==='node'){nav('monitoralerts')}
  else if(kind==='bastion'){nav('bastion');openBasKaModal()}
  else{nav('config');cfgTab('global');setTimeout(()=>workspaceRevealFixedTarget(document.getElementById('glb-en')),50)}
}
async function workspaceRunTask(kind){
  if(!workspaceTaskRows().some(row=>row.kind===kind&&row.enabled&&!row.readOnly))return;
  try{
    const result=await cdpApiCall('scheduler_run_job',kind,getActiveUserId());
    if(!result?.ok)throw new Error(result?.error||'任务提交失败');
    toast('info',result.already_running?'任务正在执行':'已提交后端',kind==='bastion'?'将按生效时段和续期阈值检查':'执行结果会自动更新');
    await workspaceRefreshRuntime();
  }catch(error){toast('err','提交失败',cdpShortErr(error))}
}

function workspaceMachineSessions(machine){
  if(!machine)return [];
  const now=Date.now();
  return SESS.filter(row=>(row.bastion_config_id===machine.id||(row.region===machine.region&&row.role===machine.role))
      &&(!row.expire_time||!(Date.parse(row.expire_time)<=now)))
    .sort((a,b)=>Number(sStatus(b)!=='dead')-Number(sStatus(a)!=='dead')||Number(!!b.preferred_for_machine)-Number(!!a.preferred_for_machine)||(new Date(b.expire_time).getTime()||0)-(new Date(a.expire_time).getTime()||0));
}
function workspaceShowMachineSessions(machineId){
  const machine=getMchById(machineId);if(!machine)return;
  let modal=document.getElementById('mo-workspace-sessions');
  if(!modal){modal=document.createElement('div');modal.id='mo-workspace-sessions';modal.className='mo';document.body.appendChild(modal)}
  const rows=workspaceMachineSessions(machine),preferred=getMchBastionSess(machine),preferredId=String(preferred?.id||'');
  const expired=rows.filter(row=>typeof basSessionInvalid==='function'&&basSessionInvalid(row)||sStatus(row)==='dead').length;
  modal.innerHTML=`<div class="md lg" style="max-width:900px"><div class="md-hd"><div><div class="md-ttl">${escH(machine.region)} / ${escH(machine.role)} · 已申请会话</div><div class="xs tc3">有效 ${rows.length-expired} · 已失效 ${expired}</div></div><div class="fc g8"><button type="button" class="btn btn-g btn-sm" onclick="closeMo('mo-workspace-sessions')" aria-label="关闭会话列表">✕</button></div></div><div class="md-bd"><p class="xs tc3 mb12">在这里切换连接优先使用的生效会话；点击“详情”只查看会话信息。</p><div class="tbl-wrap"><table class="tbl"><thead><tr><th>会话名称 / ID</th><th style="width:190px">状态</th><th>真实到期时间</th><th style="width:190px">操作</th></tr></thead><tbody>${rows.map(row=>{const isPreferred=preferredId===String(row.id),canSwitch=!isPreferred&&sStatus(row)!=='dead'&&!basSessionInvalid(row),canDelete=typeof basCanDeleteSession==='function'&&basCanDeleteSession(row);return`<tr><td title="${escH(row.session_ocid||row.id)}"><strong class="bas-list-name">${escH(basSessionDisplayName(row))}</strong><small class="mono bas-list-id">${escH(String(row.session_ocid||row.id).slice(-24))}</small>${isPreferred?'<div class="c-ok xs">当前生效会话</div>':''}</td><td>${basSessionProgressHtml(row,true)}</td><td class="sm">${escH(fmt(row.expire_time))}</td><td><div class="fc g4"><button type="button" class="btn btn-g btn-xs" onclick='closeMo("mo-workspace-sessions");showSessDetail(${JSON.stringify(row.id)})'>详情</button>${isPreferred?'<span class="xs c-ok">已生效</span>':canSwitch?`<button type="button" class="btn btn-s btn-xs" onclick='workspaceSetEffectiveSession(${JSON.stringify(row.id)},${JSON.stringify(machineId)})'>设为生效</button>`:''}<button type="button" class="btn btn-g btn-xs c-err" ${canDelete?'':'disabled title="非本人申请会话，禁止删除"'} onclick='workspaceDeleteListedSession(${JSON.stringify(row.id)},${JSON.stringify(machineId)})'>删除</button></div></td></tr>`}).join('')||'<tr><td colspan="4"><div class="empty">暂无已申请会话，请先同步 OCI。</div></td></tr>'}</tbody></table></div></div></div>`;
  openMo('mo-workspace-sessions');
}
async function workspaceSetEffectiveSession(sessionId,machineId){
  const target=SESS.find(row=>String(row.id)===String(sessionId));
  const machine=getMchById(machineId)||sessToMachine(target);
  if(!target||!machine)return;
  if(sStatus(target)==='dead'||basSessionInvalid(target)){toast('warn','无法设为生效','该会话已过期或失效');return}
  const sameMachine=row=>row.bastion_config_id===machine.id||(row.region===machine.region&&row.role===machine.role);
  SESS=SESS.map(row=>sameMachine(row)?{...row,preferred_for_machine:String(row.id)===String(target.id)}:row);
  await persistSess();
  rBasContent();updBdgB();updDsSess();rMonMchList();
  workspaceShowMachineSessions(machineId);
  toast('ok','已切换生效会话',basSessionDisplayName(target));
}
async function workspaceDeleteListedSession(sessionId,machineId){
  closeMo('mo-workspace-sessions');await delSess(sessionId);workspaceShowMachineSessions(machineId);
}

const WORKSPACE_PAGES={
 servers:{icon:'server',title:'服务器管理'},
 dashboard:{icon:'home',title:'工作台',description:'从资源连接到应用交付，让日常运维井然有序。'},
 bastion:{icon:'key',title:'堡垒机会话',description:'统一管理各大区的连接会话，优先复用本人已申请的有效会话。'},
 upload:{icon:'folder',title:'文件与存储',description:'管理文件上传、对象存储与传输记录。'},
  deploy:{icon:'rocket',title:'应用部署',description:'从发布准备到上线回滚，集中管理每一次应用交付。'},
  milestones:{icon:'layers',title:'版本里程碑',description:'按服务查看发布历史、附加更新项和回滚前变更记录。'},
 scripts:{icon:'fileCode',title:'脚本管理',description:'编辑运维脚本，查看远端定时任务、执行日志与结果。'},
 logs:{icon:'list',title:'操作日志',description:'追踪操作过程，按条件检索历史记录。'},
 xfer:{icon:'transfer',title:'传输记录',description:'查看上传与下载进度，追踪文件来源和目的位置。'},
 monitor:{icon:'terminal',title:'SSH 终端'},
 nodeboard:{icon:'activity',title:'节点大看板'},
 monitoralerts:{icon:'bell',title:'监控告警',description:'按分组组合资源、Docker 与 Swarm 条件，并提交后台检查与告警记录。'},
 nodemon:{icon:'chart',title:'节点监控'},
 dkops:{icon:'box',title:'Docker 运维'},
 swarm:{icon:'network',title:'Swarm 集群'},
  opsmon:{icon:'bell',title:'预警中心',description:'关注费用余额与证书有效期，统一管理预警和通知。'},
  notify:{icon:'mail',title:'通知设置',description:'独立管理发送账号、通知模板、发送策略与重要任务通知记录。'},
 scheduler:{icon:'calendar',title:'定时任务',description:'按计划执行检查和维护，集中查看后端任务状态。'},
 users:{icon:'users',title:'用户与权限',description:'管理用户账号、菜单权限和 OCI 身份绑定。'},
 'api-test':{icon:'network',title:'接口测试',description:'导入 Swagger 文档，配置环境变量和签名，调试业务接口。'},
 'external-api':{icon:'network',title:'接口管理',description:'管理外部应用接入、接口授权、发布后动作和调用链路日志。'},
 config:{icon:'sliders',title:'系统设置'}
};

const WORKSPACE_EMOJI_ICONS={
 '🗑️':'trash','🗑':'trash','📦':'box','🔌':'network','←':'arrowLeft','⟳':'refresh','📈':'chart','⏪':'arrowLeft','📌':'folderCheck','📊':'chart','🔑':'key','📁':'folder','📂':'folderOpen','🚀':'rocket','📡':'activity','💻':'terminal','🖥️':'server','🐳':'box','🕸️':'network','🕸':'network','📜':'fileCode','🚨':'bell','📋':'list','👥':'users','👤':'user','⚙️':'settings','⚙':'settings','🗺️':'globe','🗄️':'database','🎨':'sliders','🛡️':'shield','🔍':'search','🔎':'search','🔄':'refresh','↻':'refresh','📤':'upload','📥':'download','⇅':'transfer','⛶':'maximize','🗗':'minimize','📩':'mail','✕':'close','＋':'plus'
};
function workspaceHydrateIcons(root){
  if(!root)return;
  const items=[...(root.matches?.('[data-ws-icon]')?[root]:[]),...root.querySelectorAll('[data-ws-icon]')];
  items.forEach(item=>{if(item.dataset.wsIconReady===item.dataset.wsIcon)return;item.innerHTML=workspaceIcon(item.dataset.wsIcon);item.dataset.wsIconReady=item.dataset.wsIcon});
}
function workspaceDecorateControl(element){
  if(element.closest('.xterm,pre,code,.mon-term,.mon-term-out')||element.querySelector('.ws-icon'))return;
  const node=[...element.childNodes].find(child=>child.nodeType===Node.TEXT_NODE&&child.textContent.trim());
  if(!node)return;
  const text=node.textContent.trimStart();
  const entry=Object.entries(WORKSPACE_EMOJI_ICONS).find(([emoji])=>text.startsWith(emoji));
  const add=!entry&&/^\+\s*[^+]/.test(text);
  if(!entry&&!add)return;
  const name=entry?entry[1]:'plus';
  const symbol=entry?entry[0]:'+';
  node.textContent=text.slice(symbol.length).trimStart();
  if(!element.textContent.trim()&&element.matches('button,[role="button"]')&&!element.hasAttribute('aria-label')){
    element.setAttribute('aria-label',element.title||({close:'关闭',trash:'删除',refresh:'刷新',maximize:'全屏',minimize:'取消全屏',plus:'添加'}[name])||'操作');
  }
  const wrapper=document.createElement('span');wrapper.className='ws-control-icon';wrapper.innerHTML=workspaceIcon(name);
  element.insertBefore(wrapper,node);
}
function workspaceDecorate(root=document){
  if(!root||root.nodeType!==Node.ELEMENT_NODE&&root.nodeType!==Node.DOCUMENT_NODE)return;
  workspaceHydrateIcons(root);
  const selector='.btn,.tab,.card-tt,.sh-tt,.cfg-sec-hd,.ds-panel-tt,.empty-ic,.mon-targets-tt,.mon-welcome-ic,.dz-ic,.mo-rgn-ico,.mo-win-empty .ic,.rb-banner-ic';
  if(root.matches?.(selector))workspaceDecorateControl(root);
  root.querySelectorAll(selector).forEach(workspaceDecorateControl);
  root.querySelectorAll('.tab[role="tab"]').forEach(tab=>tab.setAttribute('aria-selected',String(tab.classList.contains('active'))));
}
function workspaceInitPresentation(){
  if(workspaceState.presentationBound)return;
  workspaceState.presentationBound=true;
  workspaceDecorate(document);
  document.querySelectorAll('#cfg-tabs-el [role="tab"]').forEach(tab=>tab.addEventListener('keydown',event=>{
    const tabs=[...document.querySelectorAll('#cfg-tabs-el [role="tab"]')];
    if(event.key==='Enter'||event.key===' '){event.preventDefault();tab.click()}
    if(event.key==='ArrowLeft'||event.key==='ArrowRight'){
      event.preventDefault();const index=(tabs.indexOf(tab)+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;tabs[index].focus();tabs[index].click();
    }
  }));
  const pending=new Set();let scheduled=false;
  const observer=new MutationObserver(records=>{
    for(const record of records){
      const element=record.target.nodeType===Node.ELEMENT_NODE?record.target:record.target.parentElement;
      if(!element||element.closest('.xterm,pre,code,.mon-term,.mon-term-out,[data-ws-icon],.ws-control-icon'))continue;
      const control=element.closest('.btn,.tab,.card-tt,.sh-tt,.cfg-sec-hd');
      if(control)pending.add(control);
      for(const node of record.addedNodes){if(node.nodeType===Node.ELEMENT_NODE&&!node.matches('svg,.ws-control-icon'))pending.add(node)}
    }
    if(!pending.size||scheduled)return;
    scheduled=true;requestAnimationFrame(()=>{
      scheduled=false;
      const roots=[...pending].filter(node=>{
        if(!node.isConnected)return false;
        for(let p=node.parentElement;p;p=p.parentElement)if(pending.has(p))return false;
        return true;
      });
      pending.clear();
      roots.forEach(workspaceDecorate);
    });
  });
  observer.observe(document.body,{childList:true,subtree:true});
  const content=document.querySelector('.content');
  if(content){workspaceState.contentObserver=new ResizeObserver(workspaceFitPanels);workspaceState.contentObserver.observe(content)}
  window.addEventListener('resize',workspaceFitPanels);
}
function workspaceFitPanels(){
  const content=document.querySelector('.content'),page=document.querySelector('.page.active');if(!content||!page)return;
  const style=getComputedStyle(content),related=document.getElementById('workspace-related-nav');
  const navHeight=related&&!related.hidden?related.offsetHeight+parseFloat(getComputedStyle(related).marginBottom||0):0;
  const available=Math.max(320,content.clientHeight-parseFloat(style.paddingTop)-parseFloat(style.paddingBottom)-navHeight);
  page.style.setProperty('--ws-workheight',available+'px');
  if(typeof workspaceFitFixedPage==='function')workspaceFitFixedPage(page);
}
function workspaceRenderRelatedNav(pageId){
  const host=document.querySelector('.content');if(!host)return;
  let navEl=document.getElementById('workspace-related-nav');
  const groups=[
    [['deploy','应用部署'],['milestones','版本里程碑']],
    [['upload','文件与存储'],['xfer','传输记录']],
    [['monitoralerts','监控告警'],['notify','通知设置']],
    [['external-api','接口管理'],['api-test','接口测试'],['api-docs','接口文档']]
  ];
  const group=groups.find(items=>items.some(([id])=>id===pageId));
  const links=group?.filter(([id])=>id==='api-docs'?canAccess('external-api'):id==='xfer'?canAccess('monitor'):canAccess(id))||[];
  if(links.length<2){if(navEl)navEl.hidden=true;return}
  if(!navEl){navEl=document.createElement('nav');navEl.id='workspace-related-nav';navEl.className='ws-related-nav';navEl.setAttribute('aria-label','相关功能');host.prepend(navEl)}
  navEl.hidden=false;
  navEl.innerHTML=links.map(([id,label])=>'<button type="button" class="ws-related-link'+(id===pageId?' active':'')+'" '+(id===pageId?'aria-current="page" ':'')+'data-related="'+id+'">'+escH(label)+'</button>').join('');
  navEl.querySelectorAll('button').forEach(button=>button.onclick=()=>{
    const id=button.dataset.related;
    if(id==='api-docs'){window.open('/api-docs','_blank','noopener');return}
    if(id==='xfer'){workspaceOpenTransfers();return}
    nav(id);
  });
}
function workspaceEnhancePage(pageId){
  workspaceRenderRelatedNav(pageId);
  const page=document.getElementById('page-'+pageId),meta=WORKSPACE_PAGES[pageId];if(!page||!meta)return;
  document.querySelector('.content')?.setAttribute('data-workspace-page',pageId);
  const compact=['servers','scripts','monitor','nodeboard','monitoralerts','nodemon','dkops','swarm','config'].includes(pageId);
  if(!compact&&!page.querySelector(':scope > .ws-page-intro,:scope > .sh,.ds-hero,.ws-bastion > .ws-page-intro,.ws-script-head')){
    const header=document.createElement('div');header.className='ws-page-intro';
    header.innerHTML=`<div class="ws-page-copy"><div class="ws-eyebrow">${workspaceIcon(meta.icon)}<span>${escH(Object.values(WORKSPACE_CATEGORIES).find(category=>category.pages.includes(pageId))?.label||'工作空间')}</span></div><h2>${escH(meta.title)}</h2></div>`;
    page.prepend(header);
  }
  // The original dashboard and session headers keep their controls and data bindings.
  page.querySelectorAll('.ws-eyebrow').forEach(label=>{if(!label.querySelector('.ws-icon'))label.innerHTML=workspaceIcon(meta.icon)+`<span>${escH(Object.values(WORKSPACE_CATEGORIES).find(category=>category.pages.includes(pageId))?.label||'工作空间')}</span>`});
  if(pageId==='dashboard'){
    const heading=page.querySelector('.ds-hero-tt');if(heading)heading.textContent='运维概览';
    const icons=['bell','clock','key'];page.querySelectorAll('.ds-kpi').forEach((card,index)=>{
      if(!card.querySelector('.ws-kpi-icon')){const icon=document.createElement('span');icon.className='ws-kpi-icon';icon.innerHTML=workspaceIcon(icons[index]||'chart');card.prepend(icon)}
    });
  }
  if(pageId==='deploy'&&typeof workspaceRenderReleaseHeader==='function')workspaceRenderReleaseHeader(depActiveView);
  page.querySelectorAll('textarea').forEach(area=>{if(!area.getAttribute('aria-label'))area.setAttribute('aria-label',area.placeholder||'编辑内容')});
  workspaceDecorate(page);workspaceDecorate(document.querySelector('.topbar'));workspaceNavSync();
  if(typeof workspaceInitFixedPage==='function')workspaceInitFixedPage(pageId);
  requestAnimationFrame(workspaceFitPanels);
}
