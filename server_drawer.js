// Keep one instance of each operations page, including its terminal and event handlers.
(()=>{
  'use strict';
  const titles={nodemon:'节点详情',dkops:'Docker 运维',swarm:'Swarm 集群',monitor:'SSH 终端'};
  let current=null;
  const byId=id=>document.getElementById(id);
  window.serverDrawerTarget=()=>current&&{key:current.key,view:current.view};
  function allowed(node,view){
    return Object.hasOwn(titles,view)&&canAccess(view)&&(view!=='swarm'||
      (node.kind==='machine'&&swOpsMachineRole(node.source)==='manager'));
  }
  function unmount(c){
    if(c.view==='swarm')window.swarmDrawerClose();
    if(c.view==='dkops')dkLogWinClose();
    if(c.view==='nodemon'||c.view==='dkops'){
      monRtState.pageActive=false;
      monStopRtPoll();
      monRtInvalidateFetches();
    }
    c.page.classList.remove('active','sd-pending');
    c.marker.replaceWith(c.page);
    if(c.view==='monitor'&&monTabs[c.previous]&&opsUser()===c.user)monSetActiveTab(c.previous);
  }
  function close(){
    const c=current;
    if(!c)return;
    current=null;
    c.observer.disconnect();
    document.removeEventListener('keydown',onKey);
    unmount(c);
    c.root.remove();
    c.background.forEach(el=>el.inert=false);
    if(c.trigger?.isConnected)c.trigger.focus({preventScroll:true});
  }
  function onKey(e){
    if(!current||e.defaultPrevented||e.key!=='Escape'||e.isComposing)return;
    if(!current.root.contains(e.target)&&e.target!==document.body)return;
    if(document.querySelector('.mo.open,.modal.show,.modal.open,.overlay.show,dialog[open]'))return;
    e.preventDefault();close();
  }
  async function terminal(c,n){
    const message=c.root.querySelector('.sd-message');
    message.textContent='正在连接…';
    const opts={activate:false,background:true};
    const missing=n.kind==='machine'&&!isMchDirect(n.source)&&!getMchBastionSess(n.source);
    let id;
    try{
      if(!missing)id=await (n.kind==='machine'?monConnectMach(n.id,undefined,opts):monConnectDirect(n.id,undefined,opts));
    }catch(err){console.warn('SSH 连接失败',err)}
    if(current!==c)return;
    if(opsUser()!==c.user||!canAccess('monitor')||!opsTargetTab(c.key))return close();
    if(!id||!monTabs[id]?.connected||opsTabTargetKey(monTabs[id])!==c.key){
      message.textContent=missing?'暂无有效堡垒机会话':'SSH 连接失败';
      const retry=document.createElement('button');
      retry.className='btn';retry.textContent='重试';retry.onclick=()=>current===c&&open(c.key,c.view,true);
      message.append(retry);
      return;
    }
    message.remove();
    monSetActiveTab(id);
    c.page.classList.remove('sd-pending');
    rMonitor();
    monQueueTermResize(id,{delay:60});
  }
  function open(key,view,retry=false){
    const n=nodeBoardCatalog().find(item=>item.key===key);
    const page=byId('page-'+view),list=byId('page-servers');
    if(!list?.classList.contains('active')||!n||!page||!canAccess('servers')||!allowed(n,view))return;
    if((monRtState.dkOpsBusy||monRtState.dkOpsRefreshRequired)&&
       (view==='nodemon'||(view==='dkops'&&monRtState.dkTabId!==key))){
      toast('info','Docker 操作进行中','请等待操作完成');return;
    }
    if(!retry&&current?.key===key&&current.view===view)return;
    const previous=current;
    const trigger=previous?.trigger||document.activeElement;
    const root=previous?.root||document.createElement('div');
    if(!previous)root.className='sd-shade';
    const area=n.kind==='machine'?opsRegionHeading(n.region):n.region;
    const regionName=n.kind==='machine'?CFG.regions?.[n.region]?.name:'';
    const label=regionName&&n.label.startsWith(regionName+' ')?n.label.slice(regionName.length+1):n.label;
    const machineHtml=`<span>${escH(area)}</span><b>${escH(label)}</b><code>${escH(n.host||'—')}</code>`;
    const navHtml=Object.keys(titles).filter(v=>allowed(n,v)).map(v=>
        `<button type="button" data-view="${v}" aria-pressed="${v===view}">${titles[v]}</button>`).join('');
    if(!previous)root.innerHTML=`<aside role="dialog" aria-modal="true" aria-labelledby="sd-title" class="sd-panel">
      <header><strong id="sd-title">${titles[view]}</strong><button type="button" aria-label="关闭抽屉">×</button></header>
      <div class="sd-machine">${machineHtml}</div>
      <nav aria-label="机器操作">${navHtml}</nav>
      <div class="sd-stage"><div role="status" class="sd-message"></div></div></aside>`;
    if(previous){
      // Keep the backdrop and panel mounted to avoid replaying their entrance animation.
      current=null;
      unmount(previous);
      root.querySelector('#sd-title').textContent=titles[view];
      root.querySelector('.sd-machine').innerHTML=machineHtml;
      root.querySelector('.sd-panel>nav').innerHTML=navHtml;
      root.querySelector('.sd-stage').innerHTML='<div role="status" class="sd-message"></div>';
    }
    const marker=document.createComment('server operations page');
    const observer=previous?.observer||new MutationObserver(()=>{
      if(current&&(!list.classList.contains('active')||opsUser()!==current.user))close();
    });
    const background=previous?.background||[document.querySelector('.main'),byId('ws-sidebar')].filter(el=>el&&!el.inert);
    const c=current={root,key,view,page,marker,observer,background,trigger,user:opsUser(),previous:previous?previous.previous:monActiveTabId};
    page.before(marker);
    root.querySelector('.sd-stage').append(page);
    if(!previous)document.body.append(root);
    root.onclick=e=>{
      if(e.target===root||e.target.closest('.sd-panel>header>button'))return close();
      const v=e.target.closest('.sd-panel>nav>button')?.dataset.view;
      if(v&&current&&v!==current.view)open(current.key,v);
    };
    if(!previous){
      document.addEventListener('keydown',onKey);
      observer.observe(list,{attributes:true,attributeFilter:['class']});
      root.querySelector('header button').focus();
      background.forEach(el=>el.inert=true);
    }
    page.classList.add('active');
    if(view==='monitor'){
      page.classList.add('sd-pending');
      return terminal(c,n);
    }
    if(view==='swarm'){
      monRtState.view='swarm';
      return window.swarmDrawerOpen(n.region,n.source.role);
    }
    if(view==='nodemon')return rNodeMon(key);
    if(monRtState.dkTabId!==key)dkOpsResetInstance(key);
    rDkOps(false);
  }
  window.openServerDrawer=open;
  window.closeServerDrawer=close;
  window.serverDrawerNavigate=p=>{
    if(!current)return false;
    if(Object.hasOwn(titles,p)){
      if(current.view!==p)open(current.key,p);
      return true;
    }
    close();return false;
  };
})();
