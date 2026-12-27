// Server console. All list metrics come from the existing pool or saved samples.
(() => {
  'use strict';
  const root=document.getElementById('page-servers');
  if(!root)return;
  const blank=()=>({area:'',query:'',state:'',access:'',page:1,size:20,collapsed:new Set()});
  let filter=blank(),user,generation=0,timer,clock,lastStatus='';
  const samples=new Map();
  const labels={ready:'可连接',idle:'无会话',err:'连接失败'};
  const canEdit=(...args)=>!!window.serverCanManage?.(...args);
  const editArgs=n=>n.kind==='host'?['ssh',n.id]:['machine',n.region,n.source.role];
  const areaKey=n=>n.kind+':'+n.region;
  const areaName=n=>n.kind==='host'?n.region:CFG.regions[n.region]?.name||n.region;
  const direct=n=>n.kind==='host'||isMchDirect(n.source);
  const role=n=>n.kind==='host'?['','']:({
    manager:['M','Swarm Manager'],worker:['W','Swarm Worker'],
    standalone_swarm:['SW','独立 Swarm'],standalone_docker:['DK','独立 Docker']
  }[String(n.source.deploy_role||'').toLowerCase()]||['—','未参与部署']);
  const whale='<svg viewBox="0 0 32 24" fill="currentColor" aria-hidden="true"><path d="M2 12h23c-1-2-1-4 0-6 2 1 3 2.5 3.4 4.2 1.2-.3 2.5-.2 3.6.4-.8 2-2.7 3-5.1 3C25 20 19 23 12 23 5 23 1 19 1 12z"/><path d="M3 8h4v3H3zm5 0h4v3H8zm5 0h4v3h-4zm5 0h4v3h-4zM8 4h4v3H8zm5 0h4v3h-4zm0-4h4v3h-4z"/><circle cx="7" cy="15.5" r="1.1" fill="white"/></svg>';
  const iconButton=(view,title,icon,extra='')=>'<button type="button" class="srv-icon '+extra+'" data-act="'+view+'" title="'+escH(title)+'" aria-label="'+escH(title)+'">'+icon+'</button>';
  const control=(act,label,cls='')=>'<button type="button" class="srv-btn '+cls+'" data-act="'+act+'">'+escH(label)+'</button>';
  const management=(kind,label)=>canEdit(kind)?control(kind,label):'';
  const metricsAllowed=()=>canAccess('nodeboard')||canAccess('nodemon');

  function metrics(n){
    const entry=samples.get(n.key);
    const local=nodeBoard.user===user?nodeBoard.samples.get(n.key):null;
    const row=local?.stats&&(!entry?.stats||local.ts>entry.ts)?local:entry;
    const values=monitorAlertsMachinePercent(row?.stats||{});
    const hint=row?.ts?'采样 '+new Date(row.ts).toLocaleString():row?.fallbackReason||'暂无采样';
    return [['CPU',values.cpu],['内存',values.memory],['磁盘',values.disk]].map(([label,value])=>{
      const v=Math.min(100,Math.max(0,parseFloat(value)||0));
      return '<td class="srv-meter" data-label="'+label+'" title="'+escH(hint)+'">'+escH(value)+
        (value==='—'?'':'<div><i style="width:'+v+'%;background:var(--'+(v>=90?'err':v>=75?'warn':'acc')+')"></i></div>')+'</td>';
    }).join('');
  }
  function connection(n,status){
    const sess=!direct(n)&&getMchBastionSess(n.source);
    const pct=sess?basSessionLifePercent(sess):0;
    return '<span class="srv-conn-label">'+(direct(n)?'SSH 直连':'堡垒机')+'</span>'+
      '<small class="srv-session '+status.tone+'">'+escH(status.tone==='ready'&&status.left?status.left:labels[status.tone])+'</small>'+
      (sess?'<div class="srv-life" role="meter" aria-label="会话剩余比例" aria-valuemin="0" aria-valuemax="100" aria-valuenow="'+pct+'"><i style="width:'+pct+'%;background:var(--'+(pct<=20?'warn':'acc')+')"></i></div>':'');
  }
  function row(n,status){
    const [mark,roleName]=role(n), label=n.label||n.host, prefix=areaName(n)+' ';
    const name=n.kind==='machine'&&label.startsWith(prefix)?label.slice(prefix.length):label;
    const actions=[
      canAccess('nodemon')&&iconButton('nodemon','节点详情 · '+name,workspaceIcon('activity')),
      canAccess('dkops')&&iconButton('dkops','Docker 运维 · '+name,whale,'docker'),
      n.kind==='machine'&&canAccess('swarm')&&swOpsMachineRole(n.source)==='manager'&&iconButton('swarm','Swarm 集群 · '+name,workspaceIcon('network')),
      canAccess('monitor')&&iconButton('monitor','SSH 终端 · '+name,workspaceIcon('terminal')),
      canEdit(...editArgs(n))&&iconButton('edit','管理机器 · '+name,workspaceIcon('settings'))
    ].filter(Boolean).join('');
    return '<tr class="srv-entry" data-key="'+escH(n.key)+'"><td><div class="srv-id"><i class="srv-light '+status.tone+'" title="'+escH(labels[status.tone])+'"></i>'+
      '<span class="srv-name" title="'+escH(name)+'">'+escH(name)+'</span>'+
      (mark?'<span class="srv-role role-'+escH(mark)+'" title="'+escH(roleName)+'" aria-label="'+escH(roleName)+'">'+escH(mark)+'</span>':'')+'</div></td>'+
      '<td class="srv-ip"><code>'+escH(n.host)+'</code></td><td class="srv-connection">'+connection(n,status)+'</td>'+
      (metricsAllowed()?metrics(n):'')+'<td class="srv-action-cell"><div class="srv-actions">'+(actions||'—')+'</div></td></tr>';
  }
  function candidates(){
    const query=filter.query.trim().toLowerCase();
    return nodeBoardCatalog().filter(n=>(!filter.area||filter.area===areaKey(n))&&
      (!filter.access||(direct(n)?'direct':'bastion')===filter.access)&&
      [n.label,n.host,n.region,areaName(n),n.role].join(' ').toLowerCase().includes(query))
      .map(n=>[n,nmInstanceStatus(n)]);
  }
  function paint(reset=false){
    if(!root.querySelector('.srv-scroll'))return;
    const token=++generation;
    clearTimeout(timer);
    const rows=candidates(), counts={ready:0,idle:0,err:0};
    lastStatus=rows.map(([n,s])=>n.key+':'+s.tone).join('|');
    rows.forEach(([,s])=>{if(s.tone in counts)counts[s.tone]++});
    root.querySelectorAll('[data-filter]').forEach(b=>{
      const value=b.dataset.filter;
      b.setAttribute('aria-pressed',String(value===filter.state));
      b.querySelector('b').textContent=value?counts[value]:rows.length;
    });
    const matches=rows.filter(([,s])=>!filter.state||s.tone===filter.state);
    const max=Math.max(1,Math.ceil(matches.length/filter.size));
    filter.page=Math.max(1,Math.min(max,filter.page));
    const start=(filter.page-1)*filter.size, page=matches.slice(start,start+filter.size);
    const groups=new Map();
    for(const pair of page){
      const [n]=pair,k=areaKey(n);
      if(!groups.has(k))groups.set(k,{name:areaName(n),kind:n.kind,rows:[]});
      groups.get(k).rows.push(pair);
    }
    const cols=metricsAllowed()?7:4;
    const body=[...groups].map(([key,g])=>{
      const closed=filter.collapsed.has(key), all=matches.filter(([n])=>areaKey(n)===key);
      const ready=all.filter(([,s])=>s.tone==='ready').length;
      return '<tbody class="srv-group-body"><tr class="srv-group"><td colspan="'+cols+'"><button type="button" data-group="'+escH(key)+'" aria-expanded="'+String(!closed)+'">'+
        '<span class="srv-chevron">'+(closed?'▸':'▾')+'</span><strong>'+escH(g.name)+'</strong><small>'+escH(g.kind==='host'?'终端文件夹':'大区')+'</small>'+
        '<span class="srv-group-count">'+all.length+' 台 · '+ready+' 台可连接</span></button></td></tr>'+
        (closed?'':g.rows.map(([n,s])=>row(n,s)).join(''))+'</tbody>';
    }).join('');
    const list=root.querySelector('.srv-scroll'),top=reset?0:list.scrollTop;
    list.querySelector('table').innerHTML='<thead><tr><th>机器</th><th>目标 IP</th><th>连接 / 会话</th>'+
      (metricsAllowed()?'<th>CPU</th><th>内存</th><th>磁盘</th>':'')+'<th>操作</th></tr></thead>'+
      (body||'<tbody><tr><td colspan="'+cols+'" class="srv-empty">暂无匹配机器</td></tr></tbody>');
    list.scrollTop=top;
    root.querySelector('.srv-total').textContent='共 '+matches.length+' 台';
    root.querySelector('.srv-index').textContent=filter.page+' / '+max;
    root.querySelector('[data-act=prev]').disabled=filter.page===1;
    root.querySelector('[data-act=next]').disabled=filter.page===max;
    if(!metricsAllowed())return;
    const batch=page.map(([n])=>n).filter(n=>!filter.collapsed.has(areaKey(n))&&n.kind==='machine'&&opsUsesMachinePool(n.source)&&!samples.has(n.key));
    if(!batch.length)return;
    timer=setTimeout(async()=>{
      let readings;
      try{readings=await nodeBoardPoolReadings(batch)}catch(_){return}
      if(token!==generation||user!==opsUser()||!metricsAllowed()||!root.classList.contains('active'))return;
      for(const [key,item] of readings)samples.set(key,item);
      const catalog=new Map(page.map(([n])=>[n.key,n]));
      root.querySelectorAll('tr.srv-entry').forEach(tr=>{
        const n=catalog.get(tr.dataset.key);
        if(!n||!readings.has(n.key))return;
        tr.querySelectorAll('.srv-meter').forEach(td=>td.remove());
        tr.querySelector('.srv-connection').insertAdjacentHTML('afterend',metrics(n));
      });
    },120);
  }
  function render(){
    if(user!==opsUser()){user=opsUser();filter=blank()}
    samples.clear();clearTimeout(clock);
    const groups=new Map();
    for(const n of nodeBoardCatalog()){
      const key=areaKey(n);if(!groups.has(key))groups.set(key,{name:areaName(n),kind:n.kind});
    }
    if(filter.area&&!groups.has(filter.area))filter.area='';
    const groupOptions=kind=>[...groups].filter(([,g])=>g.kind===kind).map(([k,g])=>
      '<option value="'+escH(k)+'" '+(filter.area===k?'selected':'')+'>'+escH(g.name)+'</option>').join('');
    const groupSelect='<select class="fs" data-area aria-label="大区或终端文件夹"><option value="">全部分组</option>'+
      '<optgroup label="大区">'+groupOptions('machine')+'</optgroup><optgroup label="终端文件夹">'+groupOptions('host')+'</optgroup></select>';
    const add=management('addBastion','堡垒机大区')+management('addMachine','大区机器')+
      management('addSSH','SSH 直连')+management('addFolder','终端文件夹');
    root.innerHTML='<header class="srv-heading"><h2>服务器管理</h2><div class="srv-controls">'+management('regions','大区管理')+
      management('folders','终端文件夹')+(add?'<details><summary class="srv-btn primary">＋ 添加 ▾</summary><div>'+add+'</div></details>':'')+'</div></header>'+
      '<div class="srv-tools"><div class="srv-stats" role="group" aria-label="连接状态筛选">'+
      [['','全部机器'],...Object.entries(labels)].map(([k,l])=>'<button type="button" data-filter="'+k+'" aria-pressed="false" class="'+k+'">'+escH(l)+' <b>0</b></button>').join('')+'</div>'+
      '<input class="fi" type="search" aria-label="搜索服务器" placeholder="搜索机器、IP 或角色" value="'+escH(filter.query)+'"></div>'+
      '<section class="srv-card"><div class="srv-filters">'+groupSelect+
      '<select class="fs" data-access aria-label="连接方式"><option value="">全部连接方式</option><option value="direct" '+(filter.access==='direct'?'selected':'')+'>SSH 直连</option><option value="bastion" '+(filter.access==='bastion'?'selected':'')+'>堡垒机</option></select>'+
      '<span class="srv-filter-spacer"></span>'+control('refresh','刷新')+'</div>'+
      '<div class="srv-scroll"><table></table></div><footer class="srv-foot"><span class="srv-total"></span>'+
      '<select class="fs" data-size aria-label="每页条数">'+[10,20,50,100].map(v=>'<option value="'+v+'" '+(v===filter.size?'selected':'')+'>'+v+' / 页</option>').join('')+'</select>'+
      control('prev','上一页')+'<span class="srv-index"></span>'+control('next','下一页')+'</footer></section>';
    paint(true);clock=setTimeout(tick,10000);
  }
  // The status clock only reads the current local session state.
  function tick(){
    if(!root.classList.contains('active')||user!==opsUser())return;
    if(!document.hidden){
      const current=candidates().map(([n,s])=>n.key+':'+s.tone).join('|');
      if(current!==lastStatus){paint();clock=setTimeout(tick,10000);return}
      const catalog=new Map(nodeBoardCatalog().map(n=>[n.key,n]));
      let changed=false;
      root.querySelectorAll('tr.srv-entry').forEach(tr=>{
        const n=catalog.get(tr.dataset.key);
        if(!n){changed=true;return}
        const s=nmInstanceStatus(n);
        if(!tr.querySelector('.srv-light').classList.contains(s.tone)){changed=true;return}
        tr.querySelector('.srv-connection').innerHTML=connection(n,s);
      });
      if(changed)paint();
    }
    clock=setTimeout(tick,10000);
  }
  root.addEventListener('input',e=>{
    if(e.target.type!=='search')return;
    filter.query=e.target.value;filter.page=1;paint(true);
  });
  root.addEventListener('change',e=>{
    if(e.target.matches('[data-area]'))filter.area=e.target.value;
    else if(e.target.matches('[data-access]'))filter.access=e.target.value;
    else if(e.target.matches('[data-size]'))filter.size=Number(e.target.value)||20;
    else return;
    filter.page=1;paint(true);
  });
  root.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b||user!==opsUser())return;
    if(b.hasAttribute('data-filter')){
      filter.state=b.dataset.filter;filter.page=1;paint(true);return;
    }
    if(b.hasAttribute('data-group')){
      const k=b.dataset.group;
      if(filter.collapsed.has(k))filter.collapsed.delete(k);else filter.collapsed.add(k);
      paint();return;
    }
    const act=b.dataset.act;if(!act)return;
    if(act==='prev'||act==='next'){filter.page+=act==='prev'?-1:1;paint(true);return}
    if(act==='refresh'){render();return}
    const key=b.closest('tr.srv-entry')?.dataset.key;
    if(!key){
      if(!canEdit(act))return;
      const folder=act==='addSSH'&&filter.area.startsWith('host:')&&nodeBoardCatalog().find(n=>areaKey(n)===filter.area)?.source.folder;
      const region=act==='addMachine'&&filter.area.startsWith('machine:')&&filter.area.slice(8);
      window.serverManage?.(act,folder||region||undefined);return;
    }
    const n=nodeBoardCatalog().find(n=>n.key===key);if(!n){render();return}
    if(act==='edit'&&canEdit(...editArgs(n))){window.serverManage?.(...editArgs(n));return}
    if(!['nodemon','dkops','swarm','monitor'].includes(act)||!canAccess(act))return;
    if(act==='swarm'&&(n.kind!=='machine'||swOpsMachineRole(n.source)!=='manager'))return;
    window.openServerDrawer?.(key,act);
  });
  document.addEventListener('click',e=>{
    if(!e.target.closest('#page-servers summary'))root.querySelector('details[open]')?.removeAttribute('open');
  });
  window.renderServers=window.refreshServers=render;
})();
