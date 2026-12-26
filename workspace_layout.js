'use strict';

// Fixed viewport layouts. Existing controls are moved, never cloned or recreated.
const workspaceLayout={decks:new Map(),prepared:new WeakSet(),queued:false,fitting:false,bound:false};
function wsChildren(root,selector){return root?[...root.children].filter(node=>!selector||node.matches(selector)):[]}
function wsSectionLabel(node,fallback){
  const title=node?.querySelector('.cfg-sec-hd,.card-tt,.dep-step-tt');
  return [...(title?.childNodes||[])].filter(n=>n.nodeType===Node.TEXT_NODE).map(n=>n.textContent).join('').trim()||fallback;
}
function wsGroup(root,nodes,className='ws-layout-group'){
  nodes=nodes.filter(node=>node&&node.parentElement===root);if(!nodes.length)return null;
  const group=document.createElement('div');group.className=className;root.insertBefore(group,nodes[0]);nodes.forEach(node=>group.appendChild(node));return group;
}
function workspaceMakeDeck(root,key,panels,labels,options={}){
  if(!root)return;
  const previous=workspaceLayout.decks.get(key);if(previous?.root===root)return previous;
  panels=panels.filter(node=>node&&node.parentElement===root);if(!panels.length)return null;
  root.classList.add('ws-deck');root.dataset.wsDeck=key;
  const nav=document.createElement('div');nav.className='ws-deck-nav';nav.setAttribute('role','tablist');nav.setAttribute('aria-label',options.name||'内容分区');
  nav.innerHTML=panels.map((panel,i)=>{
    if(!panel.id)panel.id='ws-pane-'+key+'-'+i;
    panel.classList.add('ws-deck-pane');panel.dataset.wsDeckKey=key;panel.dataset.wsDeckIndex=String(i);panel.setAttribute('role','tabpanel');
    return `<button type="button" role="tab" class="ws-deck-tab" id="ws-tab-${key}-${i}" aria-controls="${panel.id}" onclick="workspaceDeckGo('${key}',${i})">${escH(labels[i]||wsSectionLabel(panel,'分区 '+(i+1)))}</button>`;
  }).join('');
  root.insertBefore(nav,root.firstChild);
  const deck={root,key,panels,nav,index:Math.min(previous?.index||0,panels.length-1),options};workspaceLayout.decks.set(key,deck);workspaceApplyDeck(deck);return deck;
}
function workspaceApplyDeck(deck){
  const wide=!!deck.options.splitAt&&innerWidth>=deck.options.splitAt&&innerHeight>=(deck.options.minHeight||0);
  deck.root.classList.toggle('ws-deck-wide',wide);deck.root.classList.toggle('ws-deck-vertical',wide&&deck.options.axis==='rows');deck.nav.hidden=wide;
  deck.root.style.setProperty('--ws-deck-columns',deck.options.columns||'repeat('+deck.panels.length+',minmax(0,1fr))');
  deck.panels.forEach((panel,index)=>{
    panel.hidden=!wide&&index!==deck.index;if(panel.tagName==='DETAILS'&&!panel.hidden)panel.open=true;panel.classList.toggle('ws-pane-current',index===deck.index);
    panel.setAttribute('aria-labelledby','ws-tab-'+deck.key+'-'+index);
    const button=deck.nav.children[index];button.setAttribute('aria-selected',String(index===deck.index));button.tabIndex=index===deck.index?0:-1;
  });
}
function workspaceDeckGo(key,index){
  const deck=workspaceLayout.decks.get(key);if(!deck)return;
  deck.index=Math.max(0,Math.min(deck.panels.length-1,Number(index)||0));workspaceApplyDeck(deck);workspaceScheduleFixedLayout();
}
function workspaceRevealFixedTarget(target){
  if(!target)return;
  const parents=[];for(let node=target;node;node=node.parentElement){if(node.dataset?.wsDeckKey)parents.push(node)}
  parents.reverse().forEach(node=>workspaceDeckGo(node.dataset.wsDeckKey,Number(node.dataset.wsDeckIndex)));
  requestAnimationFrame(()=>{
    for(let node=target.parentElement;node&&!node.classList.contains('page');node=node.parentElement){
      if(!['auto','scroll'].includes(getComputedStyle(node).overflowY))continue;
      const item=target.getBoundingClientRect(),frame=node.getBoundingClientRect();
      if(item.top<frame.top+12||item.bottom>frame.bottom-12)node.scrollTop+=item.top-frame.top-12;
    }
  });
}
function workspaceMakeBoard(root,panels,className=''){
  if(!root)return null;
  root.classList.add('ws-board');if(className)root.classList.add(...className.split(' ').filter(Boolean));
  panels.filter(Boolean).forEach(panel=>panel.classList.add('ws-board-pane'));
  return root;
}
function workspaceScroll(node){node?.classList.add('ws-scroll');return node}
function workspaceBindFixedLayout(){
  if(workspaceLayout.bound)return;workspaceLayout.bound=true;
  document.addEventListener('click',workspaceScheduleFixedLayout);
  document.addEventListener('change',workspaceScheduleFixedLayout);
  document.addEventListener('keydown',event=>{
    const tab=event.target.closest?.('.ws-deck-tab');if(!tab)return;
    const deck=workspaceLayout.decks.get(tab.closest('[data-ws-deck]').dataset.wsDeck);
    if(['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){
      event.preventDefault();let index=event.key==='Home'?0:event.key==='End'?deck.panels.length-1:(deck.index+(event.key==='ArrowRight'?1:-1)+deck.panels.length)%deck.panels.length;
      workspaceDeckGo(deck.key,index);deck.nav.children[index].focus();
    }
  });
  const content=document.querySelector('.content');
  if(content){new MutationObserver(records=>{
    if(records.some(record=>{
      const node=record.target.nodeType===Node.ELEMENT_NODE?record.target:record.target.parentElement;
      return node?.closest('.page.active')&&!node.closest('.ws-deck-nav,.pager,svg,.ws-control-icon,.xterm,pre,.mon-term');
    }))workspaceScheduleFixedLayout();
  }).observe(content,{childList:true,subtree:true})}
  window.addEventListener('resize',workspaceScheduleFixedLayout);
}
function workspaceScheduleFixedLayout(){
  if(workspaceLayout.queued||workspaceLayout.fitting)return;workspaceLayout.queued=true;
  requestAnimationFrame(()=>{workspaceLayout.queued=false;const page=document.querySelector('.page.active');if(page)workspaceFitFixedPage(page)});
}
function workspaceInitFixedPage(pageId){
  workspaceBindFixedLayout();const page=document.getElementById('page-'+pageId);if(!page)return;
  page.classList.add('ws-fixed-page');
  if(!workspaceLayout.prepared.has(page)){
    workspaceLayout.prepared.add(page);
    ({dashboard:wsPrepareDashboard,bastion:wsPrepareBastion,scheduler:wsPrepareScheduler,upload:wsPrepareUpload,deploy:wsPrepareDeploy,scripts:wsPrepareScripts,xfer:wsPrepareTransfers,logs:wsPrepareLogs,users:wsPrepareUsers,config:wsPrepareConfig,opsmon:wsPrepareMonitor})[pageId]?.(page);
  }
  workspaceScheduleFixedLayout();
}
function wsPrepareDashboard(page){page.querySelector('.ds-rgn-sec')?.classList.add('ws-regions-scroll')}
function wsPrepareBastion(page){page.querySelector('.bas-table-card')?.classList.add('ws-data-scroll')}
function wsPrepareScheduler(page){
  page.querySelector('#scheduler-tasks')?.classList.add('ws-scheduler-board');
}
function wsPrepareLogs(page){
  const cards=wsChildren(page,'.card');workspaceMakeDeck(wsGroup(page,cards),'logs',cards,['最近操作','历史检索']);
}
function wsPrepareUsers(page){
  const cards=wsChildren(page,'.card');workspaceMakeBoard(wsGroup(page,cards),cards,'ws-users-board');
}
function wsPrepareScripts(page){
  const grid=wsChildren(page,'div[style*="grid-template-columns"]')[0];if(!grid)return;
  grid.classList.add('ws-script-workspace');const cards=wsChildren(grid,'.card');
  workspaceMakeDeck(grid,'scripts',cards,['脚本列表','脚本编辑'],{splitAt:1100,columns:'minmax(260px,.9fr) minmax(0,1.4fr)'});
}
function wsPrepareTransfers(page){
  const root=page.querySelector('.xfer-page');workspaceMakeDeck(root,'transfers',wsChildren(root,'.card'),['传输列表','传输详情'],{splitAt:1050,columns:'minmax(0,1.8fr) minmax(260px,1fr)'});
}
function workspaceShowTransferDetail(){const deck=workspaceLayout.decks.get('transfers');if(deck&&innerWidth<1050)workspaceDeckGo('transfers',1)}
function wsPrepareUpload(page){
  const form=page.querySelector('#ul-panel-deploy'),cards=wsChildren(form,'.card');workspaceMakeBoard(form,cards,'ws-upload-board');
}
function workspaceMakeReleaseFlow(root,content,queue,actions){
  if(!root||!content)return;
  root.classList.add('ws-release-workspace');content.classList.add('ws-release-content');
  if(actions){actions.classList.add('ws-release-actionbar');root.appendChild(actions)}
  if(queue){
    const tray=document.createElement('section');tray.className='ws-release-queue';tray.open=false;
    const summary=document.createElement('button');summary.type='button';summary.className='ws-release-queue-toggle';
    summary.setAttribute('aria-expanded','false');
    summary.innerHTML='<span>任务队列与执行记录</span><span class="ws-queue-caption">查看记录</span>';
    summary.onclick=()=>{tray.open=!tray.open;tray.classList.toggle('ws-queue-open',tray.open);summary.setAttribute('aria-expanded',String(tray.open))};
    const body=document.createElement('div');body.className='ws-release-queue-content';
    root.insertBefore(tray,queue);tray.append(summary,body);body.appendChild(queue);
  }
}
function workspaceFitReleaseFlows(page){
  page.querySelectorAll('.ws-release-workspace').forEach(root=>{
    if(!root.clientWidth)return;
    const wide=root.clientWidth>=900,queue=root.querySelector(':scope > .ws-release-queue');
    root.classList.toggle('ws-release-wide',wide);
    if(queue&&queue.dataset.wsQueueMode!==(wide?'wide':'compact')){queue.dataset.wsQueueMode=wide?'wide':'compact';queue.open=wide;queue.classList.toggle('ws-queue-open',wide);queue.querySelector('.ws-release-queue-toggle')?.setAttribute('aria-expanded',String(wide))}
  });
}
function workspaceRenderReleaseHeader(view){
  const title=document.querySelector('#page-deploy>.ws-page-intro h2');
  if(title)title.textContent={form:'新建部署',auto:'一键部署',rollback:'执行回滚',queue:'任务队列'}[view]||'应用部署';
}
function wsPrepareDeploy(page){
  const wizard=page.querySelector('#dep-wizard'),steps=wsChildren(wizard,'.dep-step');
  wizard.classList.add('ws-release-custom');
  steps.forEach(step=>step.classList.add('ws-release-section'));
  const confirm=page.querySelector('#dep-step-5-bd');
  const summary=confirm.querySelector('#dep-summ'),preview=confirm.querySelector('#cmd-preview-card'),help=confirm.querySelector('.dep-phase-hint'),actions=wsChildren(confirm,'.fc').at(-1);
  const settings=wsGroup(confirm,wsChildren(confirm).filter(node=>![summary,preview,help,actions].includes(node)),'ws-release-options');
  const details=document.createElement('details');details.className='ws-release-preview';
  const caption=document.createElement('summary');caption.textContent='查看部署命令与执行说明';details.appendChild(caption);details.open=true;confirm.insertBefore(details,preview);details.append(preview,help);confirm.appendChild(details);
  const footer=document.createElement('div');footer.append(summary,actions);
  workspaceMakeReleaseFlow(page.querySelector('#dep-panel-custom > .dep-wiz-layout'),wizard,page.querySelector('#dep-jobs-col'),footer);
  const auto=page.querySelector('.ocd-main'),autoCards=wsChildren(auto,'.card');
  if(autoCards[0]){
    const body=autoCards[0].querySelector('.card-bd'),listHead=body.querySelector('.ocd-list-hd'),list=body.querySelector('#ocd-file-list');
    wsGroup(body,wsChildren(body).filter(node=>![listHead,list].includes(node)),'ws-auto-source');
    wsGroup(body,[listHead,list],'ws-auto-files');body.classList.add('ws-source-workspace');
  }
  const run=page.querySelector('#ocd-run-bar');
  if(autoCards[2]){
    const body=autoCards[2].querySelector('.card-bd');
    const targets=wsGroup(body,[body.querySelector('#ocd-rgns'),body.querySelector('#ocd-rgn-cards')],'ws-auto-targets');
    wsGroup(body,wsChildren(body).filter(node=>![targets,run].includes(node)),'ws-auto-settings');body.classList.add('ws-release-auto-options');
  }
  workspaceMakeReleaseFlow(page.querySelector('.ocd-layout'),auto,page.querySelector('.ocd-side'),run);
  const rb=page.querySelector('.rb-main'),rbSteps=rb.querySelector('.rb-steps');rbSteps.classList.add('ws-release-rollback');
  const rbActions=wsChildren(rbSteps.querySelector('[data-rb-step="4"]'),'.fc').at(-1);
  const rbFooter=document.createElement('div');rbFooter.append(page.querySelector('#rb-run-hint'),rbActions);
  workspaceMakeReleaseFlow(page.querySelector('#dep-view-rollback > .dep-wiz-layout'),rb,page.querySelector('#rb-jobs-col'),rbFooter);
}

function wsPrepareConfig(page){
  const storage=page.querySelector('#tc-ulcfg');
  const storageCards=wsChildren(storage,'.card').filter(node=>!node.classList.contains('ulcfg-dl-card')||!document.body.classList.contains('cdp-web-mode'));
  workspaceMakeDeck(wsGroup(storage,storageCards),'settings-storage',storageCards,
    storageCards.map(node=>node.id==='cfg-minio-card'?'MinIO 存储':node.id==='cfg-upload-presets-card'?'上传目录':'下载设置'));
  const deploy=page.querySelector('#tc-deploy .cfg-narrow'),sections=wsChildren(deploy);
  const resources=wsGroup(deploy,sections.slice(0,3),'ws-deploy-resources ws-scroll');
  const execution=wsGroup(deploy,sections.slice(4,6),'ws-settings-grid ws-scroll');
  sections[3]?.classList.add('cfg-replace-panel');
  workspaceMakeDeck(deploy,'settings-deploy',[resources,sections[3],execution,sections[6]],['集群与服务','替换规则','执行与构建','高级参数']);
  if(sections[6]){sections[6].open=true;workspaceScroll(sections[6].querySelector('.card-bd'))}
  const terminal=page.querySelector('#tc-terminal');
  if(terminal){
    const commandSections=[terminal.querySelector('#cfg-term-commands'),terminal.querySelector('#cfg-term-shortcuts')];
    const commands=workspaceMakeBoard(wsGroup(terminal,commandSections),commandSections,'ws-command-settings');
    const terminalPanels=[terminal.querySelector('#cfg-term-ssh'),commands,terminal.querySelector('#cfg-term-transfer')];
    workspaceMakeDeck(wsGroup(terminal,terminalPanels),'settings-terminal',terminalPanels,['远程 SSH 连接','命令与快捷键','传输设置']);
  }
  const global=page.querySelector('#tc-global'),globalSections=wsChildren(global,'.cfg-sec');
  const general=wsGroup(global,globalSections.slice(0,3),'ws-settings-grid ws-system-general ws-scroll');
  workspaceMakeDeck(wsGroup(global,[general,...globalSections.slice(3)]),'settings-system',[general,...globalSections.slice(3)],['基础与连接','日志管理','自动备份']);
  globalSections[3]?.classList.add('cfg-log-policy');
  const backup=page.querySelector('#glb-en')?.closest('.card-bd');
  if(backup){
    const table=backup.querySelector('.tw'),actions=backup.querySelector('#glb-last-st')?.parentElement;
    const history=wsGroup(backup,[actions,table],'ws-backup-history');
    const settings=wsGroup(backup,wsChildren(backup).filter(node=>node!==history),'ws-backup-settings ws-scroll');
    workspaceMakeBoard(backup,[settings,history],'ws-backup-board');
  }
  page.querySelector('#rg-groups')?.classList.add('ws-scroll');
  page.querySelector('#dc-rgn-deploy')?.classList.add('ws-scroll');
}
function wsPrepareMonitor(page){
  const balance=page.querySelector('#opsmon-pane-balance > .card > .card-bd');
  if(balance){
    const nodes=wsChildren(balance),rules=balance.querySelector('#opsmon-bal-rules-wrap'),at=nodes.indexOf(rules);
    const summary=wsGroup(balance,nodes.slice(0,at),'ws-balance-summary');
    const history=wsGroup(balance,nodes.slice(at+1),'ws-balance-history');
    const settings=wsGroup(balance,[summary,rules],'ws-balance-settings ws-scroll');
    workspaceMakeBoard(balance,[settings,history],'ws-balance-board');
  }
  const ssl=page.querySelector('#opsmon-ssl-sub-monitor > .card > .card-bd');
  if(ssl){
    const rules=ssl.querySelector('#opsmon-ssl-rules-wrap'),list=wsGroup(ssl,wsChildren(ssl).filter(node=>node!==rules),'ws-ssl-list');
    ssl.classList.add('ws-ssl-combined');list.classList.add('ws-content-block');
  }
  const cert=page.querySelector('.sslcert-scroll');cert?.classList.add('ws-cert-board');
}
function workspaceFitFixedPage(page){
  if(workspaceLayout.fitting)return;workspaceLayout.fitting=true;
  try{for(const deck of workspaceLayout.decks.values())if(page.contains(deck.root))workspaceApplyDeck(deck);workspaceFitReleaseFlows(page)}
  finally{workspaceLayout.fitting=false}
}
