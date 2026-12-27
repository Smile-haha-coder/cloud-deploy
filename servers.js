// Server inventory. Keep connection credentials in the existing catalog only.
(() => {
  const root = document.getElementById('page-servers');
  const blank = () => ({area:'', query:'', state:'', page:1, size:20});
  let filter = blank(), user, generation = 0, timer;
  const samples = new Map();
  const canEdit = (...args) => !!window.serverCanManage?.(...args);
  const editArgs = n => n.kind === 'host' ? ['ssh', n.id] : ['machine', n.region, n.source.role];
  const areaKey = n => n.kind + ':' + n.region;
  const areaName = n => n.kind === 'host' ? n.region : CFG.regions[n.region]?.name || n.region;
  const labels = {ready:'可连接',idle:'无会话',err:'连接失败'};
  const button = (action, label, cls='') => `<button type="button" class="btn btn-s ${cls}" data-act="${action}">${escH(label)}</button>`;
  const management = (kind, label) => canEdit(kind) ? button(kind,label) : '';
  const metricsAllowed = () => canAccess('nodeboard') || canAccess('nodemon');

  function scope(n) {
    if (n.kind === 'host') return '仅本人';
    const m = n.source, rd = CFG.regions[n.region] || {};
    if (normalizeRgnVisibility(rd.visibility) !== 'inherit' &&
        !(m.owner_user_id && rd.owner_user_id && m.owner_user_id !== rd.owner_user_id)) return '继承大区配置';
    const ids = m.visibility === 'group' ? m.visibility_group_ids : m.visibility_user_ids;
    const count = ['group','user'].includes(m.visibility) ? ' ' + mchAclIdList(ids).length + ' 个' : '';
    return mchVisibilityLabel(m.visibility) + count;
  }

  function metrics(n) {
    const entry = samples.get(n.key);
    const local = nodeBoard.user === user ? nodeBoard.samples.get(n.key) : null;
    const row = local?.stats && (!entry?.stats || local.ts > entry.ts) ? local : entry;
    const values = monitorAlertsMachinePercent(row?.stats || {});
    const hint = row?.ts ? '采样 ' + new Date(row.ts).toLocaleString() : row?.fallbackReason || '暂无采样';
    return [values.cpu,values.memory,values.disk].map(value => {
      const v = Math.min(100,Math.max(0,parseFloat(value)||0));
      return `<td class="srv-meter" title="${escH(hint)}">${value}${value==='—'?'':`<div><i style="width:${v}%;background:var(--${v>=90?'err':v>=75?'warn':'acc'})"></i></div>`}</td>`;
    }).join('');
  }

  function iconAction(action, title, icon) {
    return `<button type="button" class="srv-icon" data-act="${action}" aria-label="${title}" title="${title}">${workspaceIcon(icon)}</button>`;
  }
  function connection(n, status) {
    const sess = n.kind==='machine' && !isMchDirect(n.source) && getMchBastionSess(n.source);
    const text = status.left && status.tone==='ready' ? status.left : labels[status.tone];
    const pct = sess ? basSessionLifePercent(sess) : 0;
    const bar = sess ? `<div class="srv-life" role="meter" aria-label="会话剩余比例" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><i style="width:${pct}%;background:var(--${pct<=20?'warn':'acc'})"></i></div>` : '';
    return `<small class="${status.tone}">${escH(text)}</small>${bar}`;
  }

  // Use the local session clock. Never poll a host to update a countdown.
  let clock;
  function tick() {
    if(!root.classList.contains('active') || user!==opsUser())return;
    if(!document.hidden){
      const catalog=new Map(nodeBoardCatalog().map(n=>[n.key,n]));
      for(const tr of root.querySelectorAll('tr[data-key]')){
        const n=catalog.get(tr.dataset.key);
        if(!n){render();return;}
        const status=nmInstanceStatus(n);
        if(!tr.querySelector('.srv-light').classList.contains(status.tone)){paint();break;}
        if(n.kind==='machine' && !isMchDirect(n.source))tr.querySelector('.srv-session').innerHTML=connection(n,status);
      }
    }
    clock=setTimeout(tick,10000);
  }

  function row(n, status) {
    const host = n.kind === 'host', edit = canEdit('canEditRow');
    const type = host || isMchDirect(n.source) ? 'SSH 直连' : '堡垒机';
    const role = host ? '—' : depRoleLabel(n.source.deploy_role);
    const label = host ? n.label : n.source.role || n.label;
    const name = canAccess('nodemon') ? button('detail',label,'srv-name') : escH(label);
    const actions = [
      canAccess('nodemon') && iconAction('detail','节点详情','activity'),
      canAccess('dkops') && iconAction('docker','Docker 运维','box'),
      !host && canAccess('swarm') && swOpsMachineRole(n.source)==='manager' && iconAction('cluster','Swarm 集群','network'),
      canAccess('monitor') && button('terminal','SSH'),
      edit && button('edit','管理')
    ].filter(Boolean).join('');
    return `<tr data-key="${escH(n.key)}">
      <td><div class="srv-id"><i class="srv-light ${status.tone}"></i><div>${name}<small>${escH(n.host)}</small></div></div></td>
      <td>${escH(areaName(n))}<small>${host?'终端文件夹':escH(n.region)}</small></td>
      <td>${type}<div class="srv-session">${connection(n,status)}</div></td>
      <td class="srv-role">${escH(role)}</td>${metricsAllowed()?metrics(n):''}
      <td class="srv-scope">${edit ? button('edit',scope(n)) : escH(scope(n))}</td>
      <td><div class="srv-actions">${actions||'—'}</div></td></tr>`;
  }

  function paint(reset=false) {
    const token = ++generation;
    clearTimeout(timer);
    const query = filter.query.trim().toLowerCase();
    const rows = nodeBoardCatalog().filter(n => (!filter.area || filter.area===areaKey(n)) &&
      [n.label,n.host,n.region,areaName(n),n.role].join(' ').toLowerCase().includes(query))
      .map(n=>[n,nmInstanceStatus(n)]);
    const matches = rows.filter(([,status])=>!filter.state || status.tone===filter.state);
    const max = Math.max(1,Math.ceil(matches.length/filter.size));
    filter.page = Math.min(max,Math.max(1,filter.page));
    const start = (filter.page-1)*filter.size;
    const shown = matches.slice(start,start+filter.size);
    const list = root.querySelector('.srv-scroll');
    if(reset) list.scrollTop=0;
    for(const opt of root.querySelector('[data-state]').options) {
      opt.textContent = (labels[opt.value]||'全部状态')+' · '+(opt.value?rows.filter(([,s])=>s.tone===opt.value).length:rows.length);
    }
    const body = list.querySelector('tbody');
    body.innerHTML = shown.map(([n,status])=>row(n,status)).join('') || '<tr><td colspan="9" class="srv-empty">暂无匹配机器</td></tr>';
    root.querySelector('.srv-total').textContent = '共 '+matches.length+' 台';
    root.querySelector('.srv-index').textContent = filter.page+' / '+max;
    root.querySelector('[data-act=prev]').disabled = filter.page===1;
    root.querySelector('[data-act=next]').disabled = filter.page===max;
    if(!metricsAllowed()) return;
    const batch = shown.map(([n])=>n).filter(n=>n.kind==='machine' && opsUsesMachinePool(n.source) && !samples.has(n.key));
    if(!batch.length) return;
    timer = setTimeout(async()=>{
      const readings = await nodeBoardPoolReadings(batch);
      if(token!==generation || user!==opsUser() || !metricsAllowed() || !root.classList.contains('active')) return;
      for(const [key,item] of readings) samples.set(key,item);
      shown.forEach(([n],i)=>{
        if(!readings.has(n.key))return;
        const tr = body.rows[i];
        tr.querySelectorAll('.srv-meter').forEach(cell=>cell.remove());
        tr.querySelector('.srv-role').insertAdjacentHTML('afterend',metrics(n));
      });
    },120);
  }

  function render() {
    if(user!==opsUser()) { user=opsUser(); filter=blank(); }
    samples.clear();
    clearTimeout(clock);
    clock=setTimeout(tick,10000);
    const groups = new Map();
    for(const n of nodeBoardCatalog()){
      const key=areaKey(n);
      if(!groups.has(key)) groups.set(key,{name:areaName(n),count:0});
      groups.get(key).count++;
    }
    if(!groups.has(filter.area)) filter.area='';
    const area = (id,label) => `<button data-area="${escH(id)}" aria-pressed="${id===filter.area}">${escH(label)}</button>`;
    const add = management('addBastion','堡垒机')+management('addMachine','大区机器')+management('addSSH','SSH 直连')+management('addFolder','终端文件夹');
    root.innerHTML = `<div class="srv-tools">
      <input class="fi" type="search" aria-label="搜索服务器" placeholder="搜索机器、大区、IP" value="${escH(filter.query)}">
      <select class="fs" data-state aria-label="连接状态">${['',...Object.keys(labels)].map(v=>`<option value="${v}" ${filter.state===v?'selected':''}></option>`).join('')}</select>
      <div class="srv-controls">${management('regions','大区管理')}${management('folders','终端文件夹')}
      ${add?`<details><summary class="btn btn-s btn-p">＋ 添加 ▾</summary><div>${add}</div></details>`:''}</div></div>
      <div class="srv-card"><div class="srv-areas">${area('','全部机器')}${[...groups].map(([k,g])=>area(k,g.name+' · '+g.count)).join('')}</div>
      <div class="srv-scroll"><table><thead><tr><th>机器 / IP</th><th>大区 / 文件夹</th><th>连接方式</th><th class="srv-role">部署角色</th>
      ${metricsAllowed()?'<th class="srv-meter">CPU</th><th class="srv-meter">内存</th><th class="srv-meter">磁盘</th>':''}
      <th class="srv-scope">可见性</th><th>操作</th></tr></thead><tbody></tbody></table></div>
      <div class="srv-foot"><span class="srv-total"></span><select class="fs" aria-label="每页条数">${[10,20,50,100].map(v=>`<option value="${v}" ${v===filter.size?'selected':''}>${v} / 页</option>`).join('')}</select>
      ${button('prev','上一页')}<span class="srv-index"></span>${button('next','下一页')}</div></div>`;
    paint();
    root.querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest',inline:'nearest'});
  }

  root.addEventListener('input',e=>{
    if(e.target.type!=='search')return;
    filter.query=e.target.value;
    filter.page=1;
    paint(true);
  });
  root.addEventListener('change',e=>{
    if(e.target.matches('[data-state]'))filter.state=e.target.value;
    else if(e.target.matches('select'))filter.size=Number(e.target.value);
    else return;
    filter.page=1;
    paint(true);
  });
  document.addEventListener('click',e=>{
    if(!e.target.closest('#page-servers summary'))root.querySelector('details[open]')?.removeAttribute('open');
  });
  root.addEventListener('click',e=>{
    const el=e.target.closest('button');
    if(!el || user!==opsUser()) return;
    if(el.hasAttribute('data-area')){
      filter.area=el.dataset.area;
      filter.page=1;
      root.querySelectorAll('[data-area]').forEach(b=>b.setAttribute('aria-pressed',b===el));
      paint(true);
      return;
    }
    const act=el.dataset.act;
    if(act==='prev'||act==='next'){
      filter.page+=act==='prev'?-1:1;
      paint(true);
      return;
    }
    const key=el.closest('tr')?.dataset.key;
    if(!key){
      if(!canEdit(act))return;
      const selectedFolder=act==='addSSH' && filter.area.startsWith('host:') &&
        nodeBoardCatalog().find(item=>areaKey(item)===filter.area)?.source.folder;
      const selectedRegion=act==='addMachine' && filter.area.startsWith('machine:') && filter.area.slice(8);
      window.serverManage(act,selectedFolder || selectedRegion || undefined);
      return;
    }
    const n=nodeBoardCatalog().find(n=>n.key===key);
    if(!n)return render();
    if(act==='edit' && canEdit(...editArgs(n)))window.serverManage(...editArgs(n));
    if(act==='detail' && canAccess('nodemon'))nav('nodemon',undefined,{nodeMonitorTarget:key});
    if(act==='docker' && canAccess('dkops')){monRtState.dkTabId=key;nav('dkops');}
    if(act==='terminal' && canAccess('monitor'))nodeBoardTerminal(key);
    if(act==='cluster' && canAccess('swarm'))window.openSwarmMachine(n.region,n.source.role);
  });
  window.renderServers=window.refreshServers=render;
})();
