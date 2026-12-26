/* Server management uses the existing configuration editors and persistence paths. */
(function(){
  'use strict';
  const permitted = action => typeof isAdmin === 'function' && (isAdmin() || canAct('config',action));
  const regionVisible = region => getRegions().includes(String(region));
  const machineVisible = (region,role) => getAllMachines().some(m=>m.region===region && m.role===role);
  const hosts = () => (CFG.terminal?.ssh_hosts||[]).map((h,i)=>({h,id:h?.id||('ssh_'+i)})).filter(x=>x.h&&String(x.h.host||'').trim());
  const hostExists = id => hosts().some(x=>String(x.id)===String(id));
  function canManage(kind,region,role){
    switch(kind){
      case 'addBastion': case 'addSshRegion': case 'addMachine': case 'addSSH': case 'addFolder': return permitted('create');
      case 'canEditRow': return permitted('update');
      case 'machine': return permitted('update') && regionVisible(region) && (!role || machineVisible(region,role));
      case 'regions': return region ? permitted('update') && regionVisible(region) : canAccessCfgTab('regions');
      case 'ssh': return region ? permitted('update') && hostExists(region) : canAccessCfgTab('terminal');
      case 'folders': return region ? permitted('update') && getSshFolderGroups().some(g=>g.key===region) : canAccessCfgTab('terminal');
      default: return false;
    }
  }
  function notify(){
    try{if(typeof window.renderServers==='function')window.renderServers()}catch(error){console.error('Server list refresh failed',error)}
  }
  function showList(kind){
    if(!canManage(kind))return;
    const titles={regions:'大区与机器',ssh:'SSH 连接',folders:'终端文件夹'};
    const create={regions:'addBastion',ssh:'addSSH',folders:'addFolder'}[kind];
    const items=kind==='regions'
      ?getRegions().map(r=>({key:r,title:getRgnCfg(r)?.name||r,detail:r+' · '+(normalizeRgnType(null,getRgnCfg(r))==='ssh'?'SSH':'堡垒机')}))
      :kind==='ssh'
        ?hosts().map(({h,id})=>({key:id,title:h.name||h.host,detail:h.host+':'+(h.port||22)+' · '+(h.folder||'未分组')}))
        :getSshFolderGroups().filter(g=>g.key!=='__ungrouped__').map(g=>({key:g.key,title:g.label,detail:g.items.length+' 台主机'}));
    const rows=items.map(item=>'<div class="server-edit-row"><div><strong>'+escH(item.title)+'</strong><small>'+escH(item.detail)+'</small></div><div class="server-edit-actions">'+
      (kind==='folders'&&canManage('addSSH')?'<button type="button" class="btn btn-g btn-sm" data-se-action="add-ssh" data-se-key="'+escH(item.key)+'">添加 SSH</button>':'')+
      (canManage(kind,item.key)?'<button type="button" class="btn btn-g btn-sm" data-se-action="edit" data-se-key="'+escH(item.key)+'">'+(kind==='folders'?'重命名':'编辑')+'</button>':'')+
      (permitted('delete')?'<button type="button" class="btn btn-g btn-sm" data-se-action="delete" data-se-key="'+escH(item.key)+'">删除</button>':'')+'</div></div>').join('');
    const modal=opsModal('mo-server-edit-list',titles[kind],'<div class="server-edit-list" id="server-edit-list">'+(rows||'<div class="server-edit-empty">暂无记录</div>')+'</div>',
      '<button type="button" class="btn btn-g" onclick="closeMo(\'mo-server-edit-list\')">关闭</button>'+(kind==='folders'&&canManage('ssh')?'<button type="button" class="btn btn-g" id="server-edit-manage-ssh">管理 SSH 连接</button>':'')+(canManage(create)?'<button type="button" class="btn btn-p" id="server-edit-create">添加</button>':'')+(kind==='regions'&&canManage('addSshRegion')?'<button type="button" class="btn btn-g" id="server-edit-add-ssh-region">添加 SSH 大区</button>':''));
    modal.querySelector('.md')?.classList.add('server-edit-dialog');
    modal.querySelector('#server-edit-manage-ssh')?.addEventListener('click',()=>{closeMo('mo-server-edit-list');showList('ssh')});
    modal.querySelector('#server-edit-create')?.addEventListener('click',()=>{closeMo('mo-server-edit-list');manage(create)});
    modal.querySelector('#server-edit-add-ssh-region')?.addEventListener('click',()=>{closeMo('mo-server-edit-list');manage('addSshRegion')});
    modal.querySelector('#server-edit-list').onclick=async e=>{
      const btn=e.target.closest('button[data-se-action]');if(!btn)return;
      const key=btn.dataset.seKey;
      if(btn.dataset.seAction==='add-ssh'&&kind==='folders'&&canManage('addSSH')){
        closeMo('mo-server-edit-list');manage('addSSH',key);
      }else if(btn.dataset.seAction==='edit'&&canManage(kind,key)){
        closeMo('mo-server-edit-list');
        if(kind==='folders')monAddSshFolderQuick(key);
        else manage(kind,key);
      }else if(btn.dataset.seAction==='delete'&&permitted('delete')){
        if(kind==='folders')await monDeleteSshFolderQuick(key);
        else if(kind==='ssh')await monDeleteSshHostQuick(key);
        else if(kind==='regions')await delRgn(key);
        notify();showList(kind);
      }
    };
  }
  function chooseRegion(){
    const regions=getRegions();
    const modal=opsModal('mo-server-region-choice','选择机器所属大区','<div class="server-edit-list" id="server-region-choices">'+
      (regions.map(r=>'<button type="button" class="server-edit-row btn btn-g" data-region="'+escH(r)+'"><span>'+escH(getRgnCfg(r)?.name||r)+'</span><small>'+escH(r)+'</small></button>').join('')||'<div class="server-edit-empty">请先添加大区</div>')+'</div>',
      '<button type="button" class="btn btn-g" onclick="closeMo(\'mo-server-region-choice\')">取消</button>');
    modal.querySelector('#server-region-choices').onclick=e=>{
      const b=e.target.closest('[data-region]');if(!b)return;
      closeMo('mo-server-region-choice');manage('addMachine',b.dataset.region);
    };
  }
  function focusMachine(role,added){
    requestAnimationFrame(()=>{
      const id=getRgnTypeUi()==='ssh'?'rm-mch-tb-ssh':'rm-mch-tb-bas';
      const rows=[...document.getElementById(id).querySelectorAll('tr')];
      const idx=added?rows.length-1:rgnMachineRows.findIndex(m=>m.role===role);
      const input=rows[idx]?.querySelector('input');
      input?.scrollIntoView({block:'nearest',inline:'nearest'});input?.focus({preventScroll:true});
    });
  }
  function manage(kind,region,role){
    if(!canManage(kind,region,role))return;
    if(kind==='addBastion'){openAddRgn('bastion');return}
    if(kind==='addSshRegion'){openAddRgn('ssh');return}
    if(kind==='addFolder'){monAddSshFolderQuick();return}
    if(kind==='addSSH'){monAddSshHostQuick(region||'');return}
    if(kind==='regions'){if(region)editRgn(region);else showList(kind);return}
    if(kind==='machine'){editRgn(region);focusMachine(role,false);return}
    if(kind==='addMachine'){
      if(!region){chooseRegion();return}
      if(!regionVisible(region))return;
      editRgn(region);addMachineRow();focusMachine('',true);return;
    }
    if(kind==='ssh'){
      if(region){
        const item=hosts().find(x=>String(x.id)===String(region));
        if(item)monAddSshHostQuick(item.h.folder||'',String(region));
      }else showList(kind);
      return;
    }
    if(kind==='folders'){if(region)monAddSshFolderQuick(region);else showList(kind)}
  }
  window.serverCanManage=canManage;
  window.serverManage=manage;
  window.serverEditRefresh=notify;
})();

