(function(){
  const field = name => document.getElementById('ding-bot-' + name);
  const statusLabels = {
    disabled:'机器人已停用',
    connecting:'正在连接钉钉 Stream',
    connected:'钉钉 Stream 已连接',
    retrying:'连接中断或注册失败，正在重试',
    secret_missing:'请在服务端配置 AppSecret，然后重新保存',
    dependency_missing:'缺少运行依赖，请安装新版 Web 依赖后重新保存',
  };
  let revision = null;
  let requestId = 0;
  let saving = false;

  async function request(method, body){
    const headers = cdpAccountHeaders(body ? {'Content-Type':'application/json'} : {});
    const response = await fetch('/api/v1/integrations/dingtalk', {
      method, headers, cache:'no-store', body:body ? JSON.stringify(body) : undefined,
    });
    const data = await response.json();
    if(!response.ok || !data.ok)throw Error(data.error || '读取钉钉设置失败');
    return data;
  }

  function renderStatus(data){
    field('status').textContent = statusLabels[data.status] || '连接状态未知';
    if(data.status === 'connected' && !(data.region_codes.length && data.conversation_ids.length && Object.keys(data.members).length)){
      field('status').textContent += ' · 待配置查询授权';
    }
    const seen = data.discovered;
    field('discovery').hidden = !seen;
    field('discovery').textContent = seen
      ? `最近绑定请求 · 群「${seen.group_title}」 ${seen.conversation_id} · 成员「${seen.sender}」 ${seen.staff_id}`
      : '';
  }

  function renderSettings(data){
    revision = data.revision;
    field('enabled').checked = data.enabled;
    field('key').value = data.app_key;
    field('corp').value = data.corp_id;
    field('groups').value = data.conversation_ids.join('\n');
    field('regions').value = data.region_codes.join('\n');
    field('region-list').textContent = data.available_regions.length ? '可选大区 · ' + data.available_regions.join('、') : '尚未配置大区';
    field('members').value = Object.entries(data.members).map(([staff, login]) => `${staff} = ${login}`).join('\n');
    field('fields').disabled = false;
  }

  window.dingBotLoad = async function(statusOnly=false){
    if(!canAccessCfgTab('dingtalk') || saving)return;
    const current = ++requestId;
    const refreshOnly = statusOnly && revision !== null;
    if(!refreshOnly){
      revision = null;
      field('fields').disabled = true;
      field('discovery').hidden = true;
    }
    field('status').textContent = '正在读取连接状态…';
    try{
      const data = await request('GET');
      if(current !== requestId || !canAccessCfgTab('dingtalk'))return;
      if(!refreshOnly)renderSettings(data);
      renderStatus(data);
    }catch(error){
      if(current === requestId)field('status').textContent = cdpShortErr(error);
    }
  };

  window.dingBotSave = async function(){
    if(!canAccessCfgTab('dingtalk') || saving || revision === null)return;
    const lines = name => field(name).value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    const members = Object.create(null);
    for(const line of lines('members')){
      const binding = line.match(/^([^\s=]+)\s*=\s*(\S+)$/);
      if(!binding || Object.prototype.hasOwnProperty.call(members, binding[1])){
        toast('warn','成员绑定格式无效','每行填写一个成员 ID 和系统登录名，同一成员仅填一行。');
        return;
      }
      members[binding[1]] = binding[2];
    }
    const body = {
      revision, enabled:field('enabled').checked, app_key:field('key').value.trim(),
      corp_id:field('corp').value.trim(), conversation_ids:lines('groups'), region_codes:lines('regions'), members,
    };
    requestId++;
    saving = true;
    field('fields').disabled = true;
    try{
      const data = await request('PATCH', body);
      if(canAccessCfgTab('dingtalk')){
        renderSettings(data);
        renderStatus(data);
        toast('ok','钉钉数据源已保存','');
      }
    }catch(error){
      toast('err','钉钉数据源保存失败',cdpShortErr(error));
    }finally{
      saving = false;
      field('fields').disabled = !canAccessCfgTab('dingtalk');
    }
  };
})();
