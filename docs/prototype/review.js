const rev=(()=>{
  const q=s=>document.querySelector(s), prefs=new Map();
  const dlg=document.createElement('dialog');
  dlg.id='rvMail';
  dlg.innerHTML=`<div class="rvRow"><strong>邮件预览</strong><select class="fs" aria-label="邮件场景" onchange="rev.mail(this.value)"><option value="cpu">CPU 过高</option><option value="memory">内存过高</option><option value="restart">异常重启</option><option value="heartbeat">心跳中断</option><option value="recovery">服务恢复</option></select>
  <button class="btn btn-s" onclick="rev.size(false)">电脑</button><button class="btn btn-s" onclick="rev.size(true)">手机</button><button class="btn btn-g" style="margin-left:auto" onclick="this.closest('dialog').close()">关闭</button></div>
  <iframe title="模拟告警邮件" sandbox="allow-same-origin"></iframe>`;
  document.body.append(dlg);
  const frame=dlg.querySelector('iframe');
  function mail(k='cpu'){
    dlg.querySelector('select').value=k;
    if(!dlg.open)dlg.showModal();
    frame.onload=()=>frame.contentDocument.addEventListener('click',e=>{
      if(!e.target.closest('a'))return;
      e.preventDefault();dlg.close();
      if(['restart','recovery'].includes(k))archive();
      else monitorAlertsOpenSnapshot(({cpu:'a11',memory:'a9',heartbeat:'a0'})[k]);
    });
    frame.srcdoc=reviewMails[k];
  }
  function setup(){monitorAlertsOpenRule('pool_docker');monitorAlertsRuleSection('logs')}
  function settings(id){
    const p=prefs.get(id)||{on:false,minutes:5,days:7};
    return `<div class="rvBox"><h3>故障现场留存</h3>
    <label class="rvRow"><input type="checkbox" id="rvOn" ${p.on?'checked':''} onchange="document.getElementById('rvOptions').hidden=!this.checked">首次触发时，异步采集异常日志</label>
    <div id="rvOptions" ${p.on?'':'hidden'}>
    <div class="rvRow">回看<select class="fs" id="rvTime">${[1,3,5].map(x=>'<option value="'+x+'" '+(p.minutes==x?'selected':'')+'>'+x+' 分钟</option>').join('')}</select>保留<select class="fs" id="rvDays">${[1,3,7].map(x=>'<option value="'+x+'" '+(p.days==x?'selected':'')+'>'+x+' 天</option>').join('')}</select></div>
    <p>仅限故障实例的容器尾部日志、退出状态及相关内核事件。每次最多 200 行、256 KB、5 秒，达到任一上限即停止。重复提醒不再采集。</p>
    <p>先发送告警。日志脱敏后加密归档，恢复后从详情查看。主机不可达时仅显示已有证据和缺失原因。</p></div>
    <hr><h3>分析扩展</h3><p>未接入 · 默认禁止外发。后续可单独授权分析接口，结果回写告警详情，邮件只通知摘要。</p>
    <small>演示仅暂存日志选项，刷新后清空。已有归档不受影响。</small></div>`;
  }
  function save(){
    if(q('[data-ma-rule-section="logs"]').hidden)return monitorAlertsSaveRule();
    prefs.set(q('#ma-rule-id').value,{on:q('#rvOn').checked,minutes:q('#rvTime').value,days:q('#rvDays').value});
    closeMo('mo-monitor-alert-rule');toast('ok','已暂存日志选项','仅本次原型演示有效');
  }
  async function archive(){
    await monitorAlertsOpenSnapshot('a7');
    q('#mo-alert-snapshot [data-ma-snapshot-view="logs"]')?.click();
  }
  function logs(r){
    return `<div class="rvBox" data-ma-snapshot-panel="logs" hidden>
    <div class="rvRow"><h3>中国大陆 worker1　/　qc_cloud-app.1</h3><span class="rvTag">已脱敏 · 模拟归档</span></div>
    <p>INC-CN-2042　·　12 月 14 日 20:42 触发　·　${r.status==='recovered'?'20:48 已恢复　·　':''}12 月 21 日 20:42 到期</p>
    <div class="rvRow"><select class="fs" aria-label="日志来源" onchange="rev.filter()"><option value="">全部来源</option><option>应用</option><option>内核</option><option>Docker</option></select><input class="fi" placeholder="筛选日志内容" oninput="rev.filter()"></div>
    <pre></pre><div class="rvRow"><button class="btn btn-s" onclick="this.parentElement.nextElementSibling.hidden=false">查看模拟分析</button><button class="btn btn-s" onclick="rev.mail('${r.status==='recovered'?'recovery':'restart'}')">预览通知邮件</button></div>
    <div hidden><h3>疑似容器内存达到上限</h3><p>内核记录显示该容器发生 OOM，Docker 记录退出码 137。现有证据无法区分瞬时负载与内存泄漏。</p><p>建议对照重启前的请求量、堆内存曲线和容器内存上限。此处仅展示示例结果，未调用外部接口。</p></div></div>`;
  }
  function filter(){
    const box=q('#mo-alert-snapshot [data-ma-snapshot-panel="logs"]');
    if(!box)return;
    const src=box.querySelector('select').value,term=box.querySelector('input').value.toLowerCase();
    box.querySelector('pre').textContent=[
      '20:41:51   应用     WARN  GC pause 1.82s · request_id=[已隐藏]',
      '20:41:57   内核     Memory cgroup out of memory: Killed process 455276 (java) · qc_cloud-app.1',
      '20:41:58   Docker   qc_cloud-app.1  die  exitCode=137  OOMKilled=true',
      '20:42:00   Docker   qc_cloud-app.1  restart  count=3'
    ].filter(x=>x.includes(src)&&x.toLowerCase().includes(term)).join('\n')||'没有匹配的日志';
  }
  document.addEventListener('click',e=>{if(e.target.closest('[data-ma-snapshot-view="logs"]'))filter()});
  function sync(){
    const dynamic=[...document.querySelectorAll('[data-ma-rule-group]:checked')].some(x=>['','machine_pool'].includes(x.value));
    if(dynamic){
      q('#ma-rule-aggregate').value='any';
      q('#ma-rule-aggregate-wrap').hidden=true;
    }
  }
  return {sync,mail,size:mobile=>frame.style.width=mobile?'390px':'100%',setup,settings,save,archive,logs,filter};
})();
