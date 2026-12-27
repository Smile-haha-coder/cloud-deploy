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


/* Machine visibility settings. All writes are reauthorized against the current session. */
(function(){
  'use strict';
  const modes=[['private','仅所属用户'],['public','所有用户'],['user','指定用户'],['group','指定用户组']];
  const state={page:0,size:50,saving:false};
  const labels=Object.fromEntries(modes);
  const own=(obj,key)=>Object.prototype.hasOwnProperty.call(obj||{},key);
  const regionMode=r=>normalizeRgnVisibility(r?.visibility||r?.scope);
  const machineMode=m=>normalizeMchVisibility(m?.visibility||m?.scope);
  const owner=x=>String(x?.owner_user_id||x?.owner||'');
  const canManage=()=>isLoggedIn()&&(isAdmin()||canAct('config','update'))&&canAccess('config');
  function regionRows(){
    if(!isLoggedIn()||!canAccess('config'))return [];
    return getRegions().map(code=>({code,data:getRgnCfg(code)})).filter(x=>x.data);
  }
  function findRegion(code){return regionRows().find(r=>r.code===code)?.data}
  function findMachine(code,role){
    const region=findRegion(code);
    const machine=(region?.machines||[]).find(m=>String(m.role)===role);
    return machine&&canSeeMachine(machine,code)?{region,machine}:null;
  }
  function canEditRegion(code){
    const r=findRegion(code),uid=String(getActiveUserId()||'');
    return !!r&&canManage()&&(isAdmin()||owner(r)===uid)&&(r.machines||[]).every(m=>canSeeMachine(m,code));
  }
  function canEditMachine(region,machine,code){
    if(!canManage()||!canSeeMachine(machine,code))return false;
    if(isAdmin())return true;
    const uid=String(getActiveUserId()||''),ro=owner(region),mo=owner(machine);
    if(uid&&(mo===uid||(!mo&&ro===uid)))return true;
    const scope=getActiveUser()?.resource_scope;
    const entry=scope?.enabled===true?scope.regions?.[code]:null;
    return (!ro||!mo)&&!!entry&&(entry.all===true||mchAclIdList(entry.machines).includes(String(machine.role)));
  }
  function names(kind,ids){
    const list=kind==='user'?getUsers():getUserGroups();
    const map=new Map(list.map(x=>[String(x.id),x.name||x.login||String(x.id)]));
    return mchAclIdList(ids).map(id=>map.get(id)||id);
  }
  function describe(mode,source){
    if(mode==='inherit')return '按机器分别设置';
    if(mode==='private'){
      const id=owner(source),name=id&&(getUserById(id)?.name||getUserById(id)?.login||id);
      return name?'仅所属用户 · '+name:labels.private;
    }
    if(mode==='user'||mode==='group'){
      const list=names(mode,mchVisibilityIds(source,mode));
      return labels[mode]+(list.length?' · '+list.join('、'):' · 未选择');
    }
    return labels[mode]||'未配置';
  }
  function effective(region,machine){
    const rm=regionMode(region),mm=machineMode(machine);
    if(machine.visibility_override===true)return {source:'单独指定',text:describe(mm,machine)};
    const separate=owner(region)&&owner(machine)&&owner(region)!==owner(machine);
    if(machine.visibility_override===false&&rm!=='inherit')return {source:'继承大区',text:describe(rm,region)+(separate?' · 含机器限制':'')};
    if(rm==='inherit')return {source:'原有机器配置',text:describe(mm,machine)};
    return {source:separate?'原有规则':'继承大区',text:describe(rm,region)+(separate?' · 含机器限制':'')};
  }
  function bind(){
    const panel=document.getElementById('tc-visibility');
    if(!panel||panel.dataset.svBound)return;
    panel.dataset.svBound='1';
    panel.querySelector('#sv-region').onchange=()=>{state.page=0;paint()};
    panel.querySelector('#sv-search').oninput=()=>{state.page=0;paint()};
    panel.querySelector('#sv-prev').onclick=()=>{state.page=Math.max(0,state.page-1);paint()};
    panel.querySelector('#sv-next').onclick=()=>{state.page++;paint()};
    panel.querySelector('#sv-defaults').onclick=openDefaults;
    panel.querySelector('#sv-rows').onclick=e=>{
      const b=e.target.closest('button[data-sv-edit]');if(b)openEditor('machine',b.dataset.region,b.dataset.role);
    };
  }
  function render(){
    bind();
    const select=document.getElementById('sv-region');if(!select)return;
    const selected=select.value,regions=regionRows();
    select.innerHTML='<option value="">全部大区</option>'+regions.map(r=>'<option value="'+escH(r.code)+'">'+escH(r.data.name||r.code)+'</option>').join('');
    if(regions.some(r=>r.code===selected))select.value=selected;
    const defaults=document.getElementById('sv-defaults');if(defaults)defaults.disabled=!regions.length;
    paint();
  }
  function paint(){
    const body=document.getElementById('sv-rows');if(!body)return;
    const region=document.getElementById('sv-region')?.value||'';
    const q=(document.getElementById('sv-search')?.value||'').trim().toLowerCase();
    const rows=[];
    for(const r of regionRows()){
      if(region&&region!==r.code)continue;
      for(const m of r.data.machines||[]){
        if(!canSeeMachine(m,r.code)||!m.role)continue;
        if(q&&![m.role,m.ip,r.code,r.data.name].join(' ').toLowerCase().includes(q))continue;
        rows.push({r,m});
      }
    }
    const pages=Math.max(1,Math.ceil(rows.length/state.size));
    state.page=Math.min(state.page,pages-1);
    const current=rows.slice(state.page*state.size,(state.page+1)*state.size);
    body.innerHTML=current.map(({r,m})=>{
      const eff=effective(r.data,m);
      return '<tr><td><strong>'+escH(m.role)+'</strong><small>'+escH(m.ip||'—')+'</small></td>'+
        '<td>'+escH(r.data.name||r.code)+'<small>'+escH(r.code)+'</small></td><td>'+escH(eff.source)+'</td><td>'+escH(eff.text)+'</td>'+
        '<td>'+(canEditMachine(r.data,m,r.code)?'<button type="button" class="btn btn-g btn-sm" data-sv-edit data-region="'+escH(r.code)+'" data-role="'+escH(m.role)+'">修改</button>':'—')+'</td></tr>';
    }).join('')||'<tr><td colspan="5" class="sv-empty">没有匹配的机器</td></tr>';
    document.getElementById('sv-count').textContent=rows.length+' 台机器 · '+(state.page+1)+' / '+pages;
    document.getElementById('sv-prev').disabled=state.page===0;
    document.getElementById('sv-next').disabled=state.page>=pages-1;
  }
  function openDefaults(){
    if(!isLoggedIn()||!canAccess('config'))return;
    const rows=regionRows().map(r=>{
      const editable=canEditRegion(r.code);
      return '<div class="sv-default-row"><div><strong>'+escH(r.data.name||r.code)+'</strong><small>'+escH(describe(regionMode(r.data),r.data))+'</small></div>'+
        '<button type="button" class="btn btn-g btn-sm" data-sv-region="'+escH(r.code)+'" '+(editable?'':'disabled title="没有修改此大区范围的权限"')+'>修改</button></div>';
    }).join('');
    const modal=opsModal('mo-sv-defaults','大区默认可见性','<div class="sv-default-list">'+(rows||'<div class="sv-empty">暂无大区</div>')+'</div>',
      '<button type="button" class="btn btn-g" onclick="closeMo(\'mo-sv-defaults\')">关闭</button>');
    modal.querySelector('.md')?.classList.add('sv-dialog');
    modal.querySelector('.sv-default-list').onclick=e=>{
      const b=e.target.closest('[data-sv-region]');if(!b)return;
      if(!canEditRegion(b.dataset.svRegion))return;
      closeMo('mo-sv-defaults');openEditor('region',b.dataset.svRegion);
    };
  }
  function openEditor(kind,code,role){
    if(!canManage())return;
    const region=findRegion(code);
    const found=kind==='machine'?findMachine(code,role):null;
    if(!region||(kind==='region'?!canEditRegion(code):!found||!canEditMachine(region,found.machine,code)))return;
    const target=kind==='region'?region:found.machine;
    const snapshot=JSON.stringify([regionMode(region),mchVisibilityIds(region,'user'),mchVisibilityIds(region,'group'),owner(region),
      target.visibility,target.scope,target.visibility_override,mchVisibilityIds(target,'user'),mchVisibilityIds(target,'group'),owner(target)]);
    const initial=kind==='region'?regionMode(target):
      own(target,'visibility_override')?(target.visibility_override===true?machineMode(target):'inherit'):'legacy';
    const options=kind==='region'?[['inherit','按机器分别设置'],...modes]:
      [['legacy','保留原配置'],['inherit','继承大区'],...modes];
    const display=kind==='region'?(region.name||code):role+' · '+(target.ip||'');
    const modal=opsModal('mo-sv-edit',kind==='region'?'修改大区默认范围':'修改机器可见性',
      '<form id="sv-edit-form" class="sv-form"><strong>'+escH(display)+'</strong>'+
      '<label>可见范围<select class="fs" name="mode">'+options.map(([v,l])=>
        '<option value="'+v+'" '+(v===initial?'selected':'')+(kind==='machine'&&v==='inherit'&&regionMode(region)==='inherit'?' disabled':'')+'>'+escH(l)+'</option>').join('')+'</select></label>'+
      '<div class="sv-picker" id="sv-picker"></div>'+
      (kind==='machine'?'<small>大区默认范围 · '+escH(describe(regionMode(region),region))+'</small>':'')+
      '<div class="sv-error" role="alert" hidden></div></form>',
      '<button type="button" class="btn btn-g" onclick="closeMo(\'mo-sv-edit\')">取消</button>'+
      '<button type="submit" form="sv-edit-form" class="btn btn-p" id="sv-save">保存</button>');
    modal.querySelector('.md')?.classList.add('sv-dialog');
    const form=modal.querySelector('form'),picker=form.querySelector('.sv-picker');
    const selected={user:new Set(mchVisibilityIds(target,'user')),group:new Set(mchVisibilityIds(target,'group'))};
    function paintPicker(){
      const mode=form.elements.mode.value;
      picker.replaceChildren();
      if(mode!=='user'&&mode!=='group')return;
      const list=(mode==='user'?getUsers():getUserGroups()).map(x=>({id:String(x.id||''),name:x.name||x.login||String(x.id||'')})).filter(x=>x.id);
      for(const id of selected[mode])if(!list.some(x=>x.id===id))list.push({id,name:id});
      if(!list.length){picker.textContent='暂无可选对象';return}
      list.forEach(item=>{
        const label=document.createElement('label'),input=document.createElement('input');
        input.type='checkbox';input.checked=selected[mode].has(item.id);
        input.onchange=()=>{if(input.checked)selected[mode].add(item.id);else selected[mode].delete(item.id)};
        label.append(input,document.createTextNode(item.name));picker.appendChild(label);
      });
    }
    form.elements.mode.onchange=paintPicker;paintPicker();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(state.saving||!canManage())return;
      const r=findRegion(code),f=kind==='machine'?findMachine(code,role):null;
      const obj=kind==='region'?r:f?.machine;
      if(!obj||(kind==='region'?!canEditRegion(code):!canEditMachine(r,obj,code)))return;
      const current=JSON.stringify([regionMode(r),mchVisibilityIds(r,'user'),mchVisibilityIds(r,'group'),owner(r),
        obj.visibility,obj.scope,obj.visibility_override,mchVisibilityIds(obj,'user'),mchVisibilityIds(obj,'group'),owner(obj)]);
      const error=form.querySelector('.sv-error');
      const fail=msg=>{error.textContent=msg;error.hidden=false};
      if(current!==snapshot){fail('配置已变更，请关闭后重新打开');return}
      const mode=form.elements.mode.value;
      if(mode==='legacy'){closeMo('mo-sv-edit');return}
      if((mode==='user'||mode==='group')&&!selected[mode].size){fail('请选择至少一个对象');return}
      if(kind==='machine'&&mode==='inherit'&&regionMode(r)==='inherit'){fail('请先设置大区默认范围');return}
      const patch=kind==='machine'&&mode==='inherit'?{visibility_override:false}:{visibility:mode};
      if(kind==='machine'&&mode!=='inherit')patch.visibility_override=true;
      if(mode==='private'&&!owner(obj))patch.owner_user_id=owner(r)||String(getActiveUserId()||'');
      if(mode==='user'||mode==='group')patch[mode==='user'?'visibility_user_ids':'visibility_group_ids']=[...selected[mode]];
      const before=Object.fromEntries(Object.keys(patch).map(k=>[k,{exists:own(obj,k),value:obj[k]}]));
      Object.assign(obj,patch);
      state.saving=true;modal.querySelector('#sv-save').disabled=true;
      try{
        const result=await persistCfg();
        if(!result?.ok)throw new Error(result?.error||'保存失败');
        closeMo('mo-sv-edit');render();
      }catch(err){
        for(const key of Object.keys(patch)){
          if(JSON.stringify(obj[key])!==JSON.stringify(patch[key]))continue;
          if(before[key].exists)obj[key]=before[key].value;else delete obj[key];
        }
        try{_saveCfgLocal()}catch(_){}
        fail(String(err.message||err));
      }finally{state.saving=false;modal.querySelector('#sv-save').disabled=false}
    };
  }
  window.serverVisibilityRender=render;
})();

