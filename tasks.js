/* Persistent task definitions, queue status and execution history. */
const TaskPage = (() => {
  const labels = {balance:'费用余额', ssl:'证书到期', node:'节点告警', bastion:'堡垒机保活', config_backup:'配置备份', database_cron:'数据库脚本巡检'};
  const statuses = {queued:'等待执行',running:'运行中',succeeded:'成功',failed:'失败',skipped:'已跳过',cancelled:'已取消',interrupted:'进程中断'};
  const modes = {manual:'手动',interval:'按间隔',daily:'每天',weekly:'每周',monthly:'每月'};
  let pending = null;
  let definitions = [];
  let view = 'queue';
  const displayDate = value => value ? fmtCn(value) : '—';
  const isActive = () => document.getElementById('page-scheduler')?.classList.contains('active');
  const requests = new Map();

  function request(path = '', method = 'GET', body) {
    const content = body ? JSON.stringify(body) : undefined;
    const key = JSON.stringify([path, method, content]);
    if (requests.has(key)) return requests.get(key);
    const pendingRequest = fetch('/api/v1/jobs' + path, {
      method, credentials:'same-origin',
      headers:window.cdpAccountHeaders(content?{'Content-Type':'application/json'}:{}),
      ...(content ? {body:content} : {}),
    }).then(async response => {
      if (response.status === 401) window.cdpSessionExpired?.();
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error(result.error || '任务接口不可用');
      return result;
    }).finally(() => {
      requests.delete(key);
    });
    requests.set(key, pendingRequest);
    return pendingRequest;
  }

  function mount() {
    const after = document.getElementById('scheduler-tasks');
    if (!after || document.getElementById('persistent-task-panel')) return;
    const panel = document.createElement('section');
    panel.className = 'card';
    panel.id = 'persistent-task-panel';
    panel.innerHTML = `<div class="card-hd"><strong>任务队列</strong><div class="fc g8">
      <button class="btn btn-g btn-xs" data-task-view="queue">运行队列</button>
      <button class="btn btn-g btn-xs" data-task-view="history">运行历史</button>
      <button class="btn btn-g btn-xs" data-task-view="plans">任务计划</button>
      <button class="btn btn-p btn-xs" data-task-action="create">新建任务</button>
    </div></div><div class="tbl-wrap" id="persistent-task-content" aria-live="polite"></div>`;
    after.after(panel);
    panel.addEventListener('click', event => {
      const button = event.target.closest('button[data-task-view],button[data-task-action]');
      if (!button || button.disabled) return;
      if (button.dataset.taskView) {
        view = button.dataset.taskView;
        refresh();
        return;
      }
      const {taskAction:action, taskId:id} = button.dataset;
      const item = definitions.find(row => row.id === id);
      const operations = {create:() => edit(), edit:() => edit(item), run:() => request('/' + id + '/run','POST'),
        delete:async () => {if (await cdpConfirm('删除该任务并取消尚未执行的运行记录？', {title:'删除任务'})) await request('/' + id,'DELETE')},
        cancel:() => request('/runs/' + id,'DELETE'), detail:() => details(id)};
      window.CdpFeedback.run(button, () => Promise.resolve().then(() => operations[action]?.()).then(refresh)
        .catch(error => toast('err','任务操作失败',error.message)));
    });
  }

  async function refresh() {
    if (!isActive()) return;
    mount();
    const host = document.getElementById('persistent-task-content');
    if (!host) return;
    const requestedView = view;
    if (pending?.view === requestedView) return pending.promise;
    const load = (async () => {
      try {
        const [tasks, runs] = await Promise.all([request('?limit=150'), request('/runs?limit=150')]);
        if (view !== requestedView || !isActive()) return;
        definitions = tasks.items;
        const taskById = new Map(definitions.map(item => [item.id,item]));
        const action = (kind, id, text) => `<button class="btn btn-g btn-xs" data-task-action="${kind}" data-task-id="${escH(id)}">${text}</button>`;
        if (view === 'plans') {
          const rows = definitions.map(task => `<tr><td>${escH(task.task_name)}</td><td>${escH(modes[task.schedule_type] || task.schedule_type)}</td><td>${task.enabled ? '启用' : '停用'}</td><td>${escH(displayDate(task.next_run_at))}</td><td>
            ${action('run',task.id,'立即运行')}${task.managed ? '' : action('edit',task.id,'编辑') + action('delete',task.id,'删除')}</td></tr>`);
          table(host, ['任务','计划','状态','下次运行','操作'],rows);
        } else {
          const rows = runs.items.filter(row => view === 'history' || ['queued','running'].includes(row.status_code));
          table(host, ['任务','状态','入队时间','开始时间','结束时间','操作'], rows.map(run => `<tr>
            <td>${escH(taskById.get(run.task_id)?.task_name || labels[run.task_type] || run.task_type)}</td>
            <td>${escH(statuses[run.status_code] || run.status_code)}</td><td>${escH(displayDate(run.enqueued_at))}</td><td>${escH(displayDate(run.started_at))}</td><td>${escH(displayDate(run.finished_at))}</td>
            <td>${action('detail',run.id,'日志与结果')}${run.status_code === 'queued' ? action('cancel',run.id,'取消') : ''}</td></tr>`));
        }
      } catch (error) {
        if (view === requestedView && !host.hasChildNodes()) host.textContent = error.message;
        return {ok:false,error:error.message};
      }
    })();
    pending = {view:requestedView,promise:load};
    try {return await load} finally {if (pending?.promise === load) pending = null}
  }

  function table(host, head, rows) {
    window.CdpFeedback.html(host, `<table class="tbl"><thead><tr>${head.map(item=>`<th>${item}</th>`).join('')}</tr></thead>
      <tbody>${rows.join('') || `<tr><td colspan="${head.length}">暂无记录</td></tr>`}</tbody></table>`);
  }

  function edit(task = {}) {
    const kindOptions = Object.entries(labels).filter(([kind]) => kind !== 'database_cron' && (isAdmin() || ['balance','ssl'].includes(kind)));
    const options = (values, selected) => values.map(([key,label]) =>
      `<option value="${key}"${key === selected ? ' selected' : ''}>${label}</option>`).join('');
    opsModal('task-definition-modal',task.id ? '编辑自动化任务' : '新建自动化任务', `
      <form id="task-definition-form">
        <div class="fg"><label class="fl" for="task-name">任务名称</label><input class="fi" id="task-name" maxlength="255" required value="${escH(task.task_name || '')}"></div>
        <div class="frow"><div class="fg"><label class="fl" for="task-kind">任务类型</label><select class="fs" id="task-kind">${options(kindOptions,task.task_type)}</select></div>
        <div class="fg"><label class="fl" for="task-mode">运行计划</label><select class="fs" id="task-mode">${options(Object.entries(modes),task.schedule_type)}</select></div></div>
        <div class="frow"><div class="fg"><label class="fl" for="task-interval">间隔（分钟）</label><input class="fi" type="number" id="task-interval" min="1" value="${Math.max(1,(task.interval_seconds || 300)/60)}"></div>
        <div class="fg"><label class="fl" for="task-time">计划时间</label><input class="fi" type="time" id="task-time" value="${String(task.schedule_hour ?? 9).padStart(2,'0')}:${String(task.schedule_minute ?? 0).padStart(2,'0')}"></div></div>
        <div class="frow"><div class="fg"><label class="fl" for="task-weekday">星期（0 为周日）</label><input class="fi" type="number" id="task-weekday" min="0" max="6" value="${task.schedule_weekday ?? 1}"></div>
        <div class="fg"><label class="fl" for="task-day">日期（1 至 31）</label><input class="fi" type="number" id="task-day" min="1" max="31" value="${task.schedule_day ?? 1}"></div></div>
        <label><input type="checkbox" id="task-enabled"${task.enabled === 0 ? '' : ' checked'}> 启用</label>
      </form>`, `<button type="submit" form="task-definition-form" class="btn btn-p">保存</button>`);
    const form = document.getElementById('task-definition-form');
    const input = key => form.querySelector('#task-' + key);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = document.querySelector('[form="task-definition-form"]');
      if (button.disabled) return;
      button.disabled = true;
      const [hour,minute] = input('time').value.split(':').map(Number);
      try {
        await request(task.id ? '/' + task.id : '', task.id ? 'PATCH' : 'POST',{
          task_name:input('name').value,task_type:input('kind').value,schedule_type:input('mode').value,
          enabled:input('enabled').checked,interval_seconds:Number(input('interval').value)*60,
          schedule_hour:hour,schedule_minute:minute,schedule_weekday:Number(input('weekday').value),
          schedule_day:Number(input('day').value),timezone_name:task.timezone_name || getAppTimezoneId(),
        });
        closeMo('task-definition-modal');
        view = 'plans';
        refresh();
      } catch (error) {toast('err','保存任务失败',error.message)}
      finally {button.disabled = false}
    });
  }

  async function details(id) {
    const {run,logs} = await request('/runs/' + id + '/logs');
    const lines = logs.map(row => `${displayDate(row.logged_at)}  [${row.level_code}] ${row.message}`).join('\n');
    opsModal('task-run-modal','运行日志与结果', `<div class="fg"><strong>${escH(statuses[run.status_code] || run.status_code)}</strong></div>
      <pre class="mono" style="white-space:pre-wrap">${escH(lines || '暂无日志')}</pre>
      <pre class="mono" style="white-space:pre-wrap">${escH(JSON.stringify(run.result || {},null,2))}</pre>`,
      '<button class="btn btn-g" onclick="closeMo(\'task-run-modal\')">关闭</button>');
  }

  return {refresh};
})();
