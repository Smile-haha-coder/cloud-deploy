(function(){
  const root = document.getElementById('cdp-assistant');
  const field = name => document.getElementById('assistant-' + name);
  const launcher = field('launcher'), panel = field('panel'), input = field('input');
  const messages = field('messages'), send = field('send'), progress = field('progress');
  const settings = field('settings'), toggle = field('enabled'), margin = 12, gap = 10;
  let userId = '';
  let pending = null;
  let lastNode = null;
  let preferences = {};
  let drag = null;
  let suppressClick = false;

  function storageKey(){
    return 'cdp_assistant:' + encodeURIComponent(userId);
  }

  function loadPreferences(){
    try{
      const stored = JSON.parse(localStorage.getItem(storageKey()) || '{}');
      const position = stored?.position;
      return {enabled:stored?.enabled===true,
        position:Number.isFinite(position?.x)&&Number.isFinite(position?.y)?position:null};
    }catch(_){
      return {};
    }
  }

  function persist(){
    try{localStorage.setItem(storageKey(), JSON.stringify(preferences));}catch(_){}
  }

  function clamp(value, low, high){
    return Math.min(Math.max(low, high), Math.max(low, value));
  }

  function launcherTravel(){
    return {x:Math.max(0, innerWidth-launcher.offsetWidth-2*margin),
      y:Math.max(0, innerHeight-launcher.offsetHeight-2*margin)};
  }

  function placeLauncher(){
    const position = preferences.position;
    const travel = launcherTravel();
    root.style.left = position ? `${margin+clamp(position.x,0,1)*travel.x}px` : '';
    root.style.top = position ? `${margin+clamp(position.y,0,1)*travel.y}px` : '';
    root.style.right = position ? 'auto' : '';
    root.style.bottom = position ? 'auto' : '';
    placePanel();
  }

  function placePanel(){
    if(panel.hidden || root.hidden)return;
    const anchor = launcher.getBoundingClientRect();
    const above = anchor.top-margin-gap, below = innerHeight-anchor.bottom-margin-gap;
    const openAbove = above >= Math.min(550, innerHeight*.6) || above >= below;
    panel.style.maxHeight = `${Math.max(0,openAbove?above:below)}px`;
    panel.style.left = `${clamp(anchor.right-panel.offsetWidth, margin, innerWidth-panel.offsetWidth-margin)}px`;
    panel.style.top = `${openAbove?anchor.top-gap-panel.offsetHeight:anchor.bottom+gap}px`;
  }

  function open(on, focus=true){
    if(!userId && on)return;
    panel.hidden = !on;
    launcher.setAttribute('aria-expanded', String(on));
    if(on){
      placePanel();
      messages.scrollTop = messages.scrollHeight;
      if(focus)input.focus();
    }else if(focus){
      launcher.focus();
    }
  }

  function addMessage(text, isUser, actions=[]){
    const entry = document.createElement('div');
    entry.className = 'assistant-entry' + (isUser ? ' is-user' : '');
    const body = document.createElement('p');
    const speaker = document.createElement('span');
    speaker.className = 'assistant-speaker';
    speaker.textContent = isUser ? '你：' : '小维：';
    body.append(speaker, document.createTextNode(text));
    entry.append(body);
    if(actions.length){
      const group = document.createElement('div');
      group.className = 'assistant-actions';
      for(const action of actions){
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = action.label;
        if(action.command)button.dataset.assistantPrompt = action.command;
        else if(action.page){
          button.dataset.assistantOpen = action.page;
          if(action.node){
            button.dataset.region = action.node.region;
            button.dataset.role = action.node.role;
          }
        }
        else continue;
        group.append(button);
      }
      entry.append(group);
    }
    messages.append(entry);
    while(messages.childElementCount > 40)messages.firstElementChild.remove();
    messages.scrollTop = messages.scrollHeight;
  }

  function navigate(page,node){
    if(!page || !canAccess(page))return;
    if(page === 'nodemon' && node?.region && node.role){
      const machine = getAllMachines().find(item => item.region===node.region && item.role===node.role);
      if(!machine || !monOpenNodeMonitorPage('m:' + machine.id)){
        toast('warn','节点不可用','请确认该节点在当前账号的可见范围内');
        return;
      }
    }else{
      workspaceGo(page);
    }
    open(false, false);
  }

  function session(id){
    id = window.__CDP_WEB_MODE__ ? String(id || '') : '';
    if(userId !== id){
      userId = id;
      lastNode = null;
      preferences = id ? loadPreferences() : {};
      drag = null;
      pending?.abort();
      pending = null;
      send.disabled = false;
      progress.textContent = '';
      input.value = '';
      messages.replaceChildren();
      open(false, false);
      if(id)addMessage('你好，我是小维。可以帮你查节点资源、Swarm 服务、部署和告警，也能打开功能页。你想看什么？', false);
    }
    settings.hidden = !id;
    toggle.checked = preferences.enabled===true;
    root.hidden = !id || !toggle.checked;
    if(!root.hidden)placeLauncher();
    root.querySelectorAll('[data-assistant-page]').forEach(el => {el.hidden = !id || !canAccess(el.dataset.assistantPage)});
  }

  async function submit(value){
    const command = value.trim();
    if(!command || command.length > 300 || pending || !userId)return;
    const controller = new AbortController();
    const account = userId;
    pending = controller;
    send.disabled = true;
    progress.textContent = '正在查询…';
    addMessage(command, true);
    try{
      const response = await fetch('/api/v1/assistant', {
        method:'POST', signal:controller.signal, cache:'no-store',
        headers:cdpAccountHeaders({'Content-Type':'application/json'}),
        body:JSON.stringify({message:command}),
      });
      if(account !== userId || pending !== controller)return;
      if(response.status === 401){
        window.cdpSessionExpired?.();
        return;
      }
      const data = await response.json();
      if(account !== userId || pending !== controller)return;
      if(!response.ok || !data.ok)throw Error(data.error || '查询失败');
      const node = data.actions?.find(action => action.page==='nodemon' && action.node)?.node;
      if(node)lastNode = node;
      addMessage(data.text, false, data.actions);
      navigate(data.open_page,lastNode);
    }catch(error){
      if(pending === controller && error.name !== 'AbortError'){
        addMessage(cdpShortErr(error), false, [{label:'重试', command}]);
      }
    }finally{
      if(pending === controller){
        send.disabled = false;
        progress.textContent = '';
        pending = null;
      }
    }
  }

  toggle.addEventListener('change', () => {
    if(!userId)return;
    preferences.enabled = toggle.checked;
    persist();
    if(!preferences.enabled)open(false, false);
    session(userId);
  });
  launcher.addEventListener('pointerdown', event => {
    if(!event.isPrimary || event.button!==0)return;
    suppressClick = false;
    const anchor = launcher.getBoundingClientRect();
    drag = {id:event.pointerId, x:event.clientX, y:event.clientY, left:anchor.left, top:anchor.top,
      position:preferences.position, moved:false};
    launcher.setPointerCapture(event.pointerId);
  });
  launcher.addEventListener('pointermove', event => {
    if(drag?.id!==event.pointerId)return;
    const dx = event.clientX-drag.x, dy = event.clientY-drag.y;
    if(!drag.moved && Math.hypot(dx,dy)<6)return;
    drag.moved = true;
    const travel = launcherTravel();
    preferences.position = {x:clamp(drag.left+dx-margin,0,travel.x)/(travel.x||1),
      y:clamp(drag.top+dy-margin,0,travel.y)/(travel.y||1)};
    placeLauncher();
  });
  launcher.addEventListener('pointerup', event => {
    if(drag?.id!==event.pointerId)return;
    suppressClick = drag.moved;
    if(drag.moved)persist();
    drag = null;
  });
  launcher.addEventListener('lostpointercapture', event => {
    if(drag?.id!==event.pointerId)return;
    preferences.position = drag.position;
    drag = null;
    placeLauncher();
  });
  window.addEventListener('resize', () => {if(!root.hidden)placeLauncher()});
  launcher.addEventListener('click', event => {
    if(suppressClick && event.detail!==0){
      suppressClick = false;
      return;
    }
    open(panel.hidden);
  });
  field('close').addEventListener('click', () => open(false));
  panel.addEventListener('keydown', event => {
    if(event.key !== 'Escape')return;
    event.preventDefault();
    event.stopPropagation();
    open(false);
  });
  panel.addEventListener('click', event => {
    const button = event.target.closest('button');
    if(button?.dataset.assistantPrompt)submit(button.dataset.assistantPrompt);
    if(button?.dataset.assistantOpen){
      const {assistantOpen,region,role} = button.dataset;
      navigate(assistantOpen,region&&role?{region,role}:lastNode);
    }
  });
  field('form').addEventListener('submit', event => {
    event.preventDefault();
    if(pending || !input.value.trim())return;
    submit(input.value);
    input.value = '';
    input.focus();
  });
  window.CdpAssistant = {session};
  session(document.getElementById('auth-gate').classList.contains('show') ? '' : getActiveUserId());
})();
