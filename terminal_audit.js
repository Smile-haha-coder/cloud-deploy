let terminalAuditRows=[];
let terminalAuditGeneration=0;
function terminalAuditRender(){
  const query=String(document.getElementById('terminal-audit-query')?.value||'').toLowerCase();
  const rows=terminalAuditRows.filter(r=>[r.actor,r.region,r.machine,r.host,r.command,r.status].some(v=>String(v||'').toLowerCase().includes(query)));
  const tbody=document.getElementById('terminal-audit-rows');
  if(!tbody)return;
  const cell=(tr,value)=>{const td=document.createElement('td');td.textContent=String(value||'—');tr.appendChild(td)};
  tbody.replaceChildren();
  for(const row of rows){
    const tr=document.createElement('tr');
    const d=new Date(row.timestamp);
    cell(tr,Number.isNaN(d.getTime())?row.timestamp:d.toLocaleString());
    cell(tr,row.actor);cell(tr,[row.region,row.machine,row.host].filter(Boolean).join(' / '));
    cell(tr,row.command);cell(tr,row.status);tbody.appendChild(tr);
  }
  document.getElementById('terminal-audit-status').textContent=rows.length+' 条记录';
}
async function terminalAuditLoad(){
  const generation=++terminalAuditGeneration;
  const status=document.getElementById('terminal-audit-status');
  if(status)status.textContent='加载中…';
  try{
    const result=await cdpApiCall('get_terminal_audit');
    if(generation!==terminalAuditGeneration)return;
    if(!result?.ok)throw Error(result?.error||'加载失败');
    terminalAuditRows=result.records||[];
    const form=document.getElementById('terminal-audit-policy');
    form.hidden=!result.can_manage;
    document.getElementById('terminal-audit-enabled').checked=!!result.policy?.enabled;
    document.getElementById('terminal-audit-rules').value=(result.policy?.rules||[]).join('\n');
    terminalAuditRender();
  }catch(e){
    if(generation!==terminalAuditGeneration)return;
    terminalAuditRows=[];
    document.getElementById('terminal-audit-rows')?.replaceChildren();
    if(status)status.textContent=String(e.message||e);
  }
}
async function terminalAuditSave(event){
  event.preventDefault();
  const enabled=document.getElementById('terminal-audit-enabled').checked;
  const rules=document.getElementById('terminal-audit-rules').value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  try{
    const result=await cdpApiCall('save_terminal_audit_policy',{enabled,rules});
    if(!result?.ok)throw Error(result?.error||'保存失败');
    toast('ok','终端限制','已保存');
    await terminalAuditLoad();
  }catch(e){toast('err','保存失败',String(e.message||e))}
}
