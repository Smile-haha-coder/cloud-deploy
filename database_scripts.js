window.DatabaseCron = (() => {
  const page = document.getElementById('page-scripts');
  const rows = document.getElementById('db-cron-rows');
  const panel = document.getElementById('db-cron-panel');
  const refresh = document.getElementById('db-cron-refresh');
  const create = document.getElementById('db-cron-create');
  const modalId = 'db-cron-editor';
  const schedule = {
    draft: ['待下发', 'idle'], disabled: ['已停用', 'idle'], waiting: ['已下发', 'good'],
    unconfirmed: ['下发待确认', 'idle'],
    healthy: ['调度正常', 'good'], running: ['执行中', 'good'], failed: ['调度正常', 'good'],
    overdue: ['执行超期', 'bad'], missing: ['cron 已丢失', 'bad'], changed: ['cron 配置不一致', 'bad'],
    daemon: ['cron 服务已停止', 'bad'], files: ['脚本或连接配置不可用', 'bad'],
    backup_dir: ['备份目录不可写', 'bad'], source_unavailable: ['备份数据库无法访问', 'bad'],
    unknown: ['无法核验', 'idle'],
  };
  let view = 'shell';
  let jobs = [];
  let permissions = new Set();
  let loading = false;
  let loadedUid = '';
  const busy = new Set();

  function request(action, payload = {}) {
    return cdpApiCall('database_cron_ops', action, payload, getActiveUserId())
      .catch(error => ({ok: false, error: error.message || String(error)}));
  }

  function time(seconds) {
    return seconds ? escH(fmtCn(new Date(seconds * 1000))) : '—';
  }

  function targetLabel(job) {
    return job.target_label || (job.region + ' / ' + job.role);
  }

  function times(job) {
    return job.clocks?.length ? job.clocks : [job.clock || '02:00'];
  }

  function sourceLabel(source) {
    return source === 'local' ? '本机 MySQL' : source?.startsWith('docker:') ? 'Docker / ' + source.slice(7) : '';
  }

  function button(action, label, disabled) {
    return '<button class="btn btn-g btn-xs' + (action === 'delete' ? ' c-err' : '') +
      '" type="button" data-job-action="' + action + '"' + (disabled ? ' disabled' : '') + '>' + label + '</button>';
  }

  function render() {
    create.hidden = !permissions.has('create');
    rows.innerHTML = jobs.map(job => {
      const state = job.state || {};
      const status = state.status || 'draft';
      const [label, tone] = schedule[status] || schedule.unknown;
      const disabled = busy.has(job.id);
      const buttons = [button('edit', permissions.has('update') ? '编辑' : '查看', disabled)];
      if (permissions.has('update')) {
        if ((!job.enabled || job.draft) || ['missing', 'changed', 'files', 'backup_dir', 'source_unavailable'].includes(status)) {
          buttons.push(button('apply', job.enabled ? '重新下发' : '下发', disabled));
        }
        if (job.enabled) buttons.push(button('pause', '停用', disabled));
      }
      if (job.enabled) buttons.push(button('check', disabled ? '处理中…' : '同步状态', disabled));
      if (job.backup_directory_ready) buttons.push(button('directory', '打开备份目录', disabled));
      if (permissions.has('delete') && job.install_attempted) buttons.push(button('manual_cleanup', '手动清理命令', disabled));
      if (permissions.has('delete')) buttons.push(button('delete', '删除', disabled));
      const runTime = state.finished_at ? time(state.finished_at) : '';
      const result = runTime ? (state.exit_code === 0 ? '<span class="c-ok">成功</span>' :
        '<span class="c-err">' + (state.exit_code === 124 ? '超时' : '失败') +
        ' · 退出码 ' + escH(state.exit_code) + '</span>') : '暂无记录';
      const backup = job.kind === 'backup';
      const mode = backup ? '全量备份' + (job.exclude_count ? ' · 排除 ' + escH(job.exclude_count) + ' 张表' : '') : 'SQL 脚本';
      return '<tr data-job-id="' + escH(job.id) + '"><td><strong>' + escH(job.name) + '</strong><small>' +
        escH(job.database) + ' · ' + mode + (job.retain_count ? ' · 保留 ' + escH(job.retain_count) + ' 份' : '') +
        (job.draft ? ' · 有待下发修改' : '') + '</small>' +
        (backup ? '<small class="db-cron-destination" title="' + escH(job.backup_destination) + '">' + escH(job.backup_destination) + '</small>' : '') +
        '</td><td>' + escH(targetLabel(job)) + (job.backup_source ? '<small>' + escH(sourceLabel(job.backup_source)) + '</small>' : '') +
        '</td><td class="mono db-cron-times">' + times(job).map(clock => '<span>' + escH(clock) + '</span>').join('') +
        '</td><td><span class="db-cron-status ' + tone + '">' + label + '</span>' +
        (state.detail ? '<small class="db-cron-reason">' + escH(state.detail) + '</small>' : '') +
        '</td><td>' + result + (runTime ? '<small>' + runTime + '</small>' : '') +
        '</td><td>' + time(state.checked_at) + '</td><td><div class="db-cron-actions">' + buttons.join('') + '</div></td></tr>';
    }).join('') || '<tr><td colspan="7" class="db-cron-empty">暂无数据库定时脚本</td></tr>';
  }

  async function load() {
    const uid = getActiveUserId();
    if (loading) return;
    if (loadedUid !== uid) {
      jobs = [];
      permissions = new Set();
      loadedUid = uid;
      render();
    }
    loading = true;
    refresh.disabled = true;
    if (!jobs.length) rows.innerHTML = '<tr><td colspan="7" class="db-cron-empty">正在读取任务…</td></tr>';
    try {
      const response = await request('list');
      if (uid !== getActiveUserId()) return;
      if (!response.ok) {
        if (!jobs.length) rows.innerHTML = '<tr><td colspan="7" class="db-cron-empty">' +
          escH(response.error || '读取任务失败') + '</td></tr>';
        else toast('err', '读取任务失败', response.error || '');
        return;
      }
      jobs = response.items || [];
      permissions = new Set(response.permissions || []);
      const hour = String(response.daily_check_hour).padStart(2, '0');
      document.getElementById('db-cron-summary').textContent =
        'MySQL / MariaDB · 执行使用服务器时间 · 每天 ' + hour + ':00（应用时区）同步 · 异常发站内信';
      render();
    } finally {
      loading = false;
      refresh.disabled = false;
      if (uid !== getActiveUserId() && view === 'database') load();
    }
  }

  function show(tab) {
    view = tab;
    const database = view === 'database';
    panel.hidden = !database;
    page.querySelectorAll('[data-db-cron-shell]').forEach(section => { section.hidden = database; });
    page.querySelectorAll('[data-db-cron-tab]').forEach(el => {
      const active = el.dataset.dbCronTab === view;
      el.classList.toggle('on', active);
      el.setAttribute('aria-pressed', String(active));
    });
    if (database) load();
  }

  function timeInput(clock, editable) {
    return '<div class="db-cron-time"><input class="fi" type="time" name="clocks" aria-label="执行时间" value="' +
      escH(clock) + '" required>' + (editable ?
      '<button class="btn btn-g btn-xs" type="button" data-time-remove aria-label="移除此时间">×</button>' : '') + '</div>';
  }

  function open(job = null) {
    const draft = job ? {...job, ...job.draft} : {kind: 'backup', clock: '02:00', max_minutes: 60};
    const account = getActiveUserId();
    const editable = permissions.has(job ? 'update' : 'create');
    const locked = editable ? '' : ' disabled';
    const canChooseTarget = editable;
    const targets = [];
    const selected = job || {region: msMachine().rgn, role: msMachine().role};
    const group = (label, entries) => entries.length ? '<optgroup label="' + escH(label) + '">' +
      entries.map(({label, value, selected}) => {
        const index = targets.push(value) - 1;
        return '<option value="' + index + '"' + (selected ? ' selected' : '') + '>' + escH(label) + '</option>';
      }).join('') + '</optgroup>' : '';
    const regionOptions = group('大区机器', getAllMachines().map(m => ({
      label: m.region + ' / ' + m.role + (m.ip ? ' · ' + m.ip : ''),
      value: {region: m.region, role: m.role},
      selected: !selected.ssh_host_id && m.region === selected.region && m.role === selected.role,
    })));
    const terminalOptions = getSshFolderGroups().map(folder => group('SSH 终端 · ' + folder.label,
      folder.items.map(({h, hid}) => ({
        label: (h.name || h.host) + (h.name && h.name !== h.host ? ' · ' + h.host : '') + ':' + (h.port || 22),
        value: {ssh_host_id: hid}, selected: hid === selected.ssh_host_id,
      })))).join('');
    const machineInput = canChooseTarget
      ? '<select class="fs" name="target" required><option value="">请选择机器</option>' + regionOptions + terminalOptions + '</select>'
      : '<input class="fi" value="' + escH(targetLabel(job)) + '" readonly>';
    const kind = draft.kind || 'sql';
    const modal = opsModal(modalId, job ? (editable ? '编辑数据库定时脚本' : '查看数据库定时脚本') : '新建数据库定时脚本',
      '<form id="db-cron-form"><fieldset class="db-cron-form-fields"' + locked + '>' +
      '<label class="fg">任务名称<input class="fi" name="name" maxlength="80" value="' + escH(draft.name || '') + '" required></label>' +
      '<label class="fg">目标机器' + machineInput + '</label>' +
      '<label class="fg">任务类型<select class="fs" name="kind"><option value="backup"' + (kind === 'backup' ? ' selected' : '') +
      '>全量备份</option><option value="sql"' + (kind === 'sql' ? ' selected' : '') + '>执行 SQL</option></select></label>' +
      '<label class="fg">数据库名<input class="fi" name="database" maxlength="64" value="' + escH(draft.database || '') + '" required></label>' +
      '<label class="fg db-cron-sql" data-cron-fields="sql">连接配置文件<input class="fi mono" name="defaults" maxlength="250" value="' +
      escH(draft.defaults || '') + '" placeholder="/home/ubuntu/.my.cnf" required></label>' +
      '<div class="fg db-cron-sql"><div class="fc g8">每天执行（服务器时间）' +
      (editable ? '<button class="btn btn-g btn-xs" type="button" data-time-add>＋ 添加时间</button>' : '') + '</div>' +
      '<div class="db-cron-time-inputs">' + times(draft).map(clock => timeInput(clock, editable)).join('') + '</div></div>' +
      '<label class="fg">最长执行（分钟）<input class="fi" type="number" min="1" max="240" name="max_minutes" value="' +
      escH(draft.max_minutes) + '" required></label>' +
      '<label class="fg" data-cron-fields="backup">保留份数<input class="fi" type="number" min="1" max="365" name="retain_count" value="' +
      escH(draft.retain_count ?? 7) + '" required></label>' +
      '<label class="fg db-cron-sql" data-cron-fields="backup">数据库来源<input class="fi" name="source_hint" maxlength="135" value="' +
      escH(draft.source_hint || '') + '" placeholder="自动识别本机或 Docker">' +
      '<span class="ops-muted">可直接填 Docker 容器名，填 local 仅检查本机，留空自动识别。</span></label>' +
      '<label class="fg db-cron-sql" data-cron-fields="backup">备份目录<input class="fi mono" name="backup_dir" maxlength="250" value="' +
      escH(draft.backup_dir || '') + '" placeholder="留空使用系统备份目录"></label>' +
      '<label class="fg db-cron-sql" data-cron-fields="backup">排除的表<textarea class="fi mono" name="exclude_tables" rows="5" ' +
      'spellcheck="false" placeholder="每行一个表名，如 app_log&#10;留空备份库内全部表">' +
      escH((draft.exclude_tables || []).join('\n')) + '</textarea>' +
      '<span class="ops-muted">排除的表不会写入结构或数据。备份文件名为 数据库名-YYYYMMDD-HHMMSS.sql.gz（UTC）。</span></label>' +
      '<label class="fg db-cron-sql" data-cron-fields="sql">SQL<textarea class="fi mono" name="sql" rows="12" spellcheck="false" required placeholder="SELECT 1;">' +
      escH(draft.sql || '') + '</textarea></label></fieldset>' +
      (editable ? '<div class="db-cron-connection"><button class="btn btn-s btn-sm" type="button" data-test-db>测试连接</button>' +
      '<div id="db-cron-test-result" role="status" aria-live="polite"></div></div>' : '') +
      '<p class="ops-muted db-cron-help" data-cron-fields="backup">下发时使用目标机器或容器里的已有凭据验证备份权限。每次备份完成后，按份数清理本任务最早生成的备份。</p>' +
      '<p class="c-err" id="db-cron-form-error" role="alert" hidden></p></form>',
      '<button class="btn btn-g" type="button" onclick="closeMo(\'' + modalId + '\')">' + (editable ? '取消' : '关闭') + '</button>' +
      (editable ? '<button class="btn btn-p" type="submit" form="db-cron-form">保存草稿</button>' : ''));
    const form = modal.querySelector('form');
    const setMode = () => {
      form.querySelectorAll('[data-cron-fields]').forEach(field => {
        field.hidden = field.dataset.cronFields !== form.elements.kind.value;
        field.querySelectorAll('input, textarea').forEach(input => { input.disabled = field.hidden; });
      });
    };
    form.elements.kind.addEventListener('change', setMode);
    setMode();
    if (!editable) return;
    const timeList = form.querySelector('.db-cron-time-inputs');
    const addTime = form.querySelector('[data-time-add]');
    const refreshTimeControls = () => {
      addTime.disabled = timeList.children.length >= 24;
      timeList.querySelectorAll('[data-time-remove]').forEach(button => { button.disabled = timeList.children.length === 1; });
    };
    addTime.addEventListener('click', () => {
      timeList.insertAdjacentHTML('beforeend', timeInput('', true));
      timeList.lastElementChild.querySelector('input').focus();
      refreshTimeControls();
    });
    timeList.addEventListener('click', event => {
      const button = event.target.closest('[data-time-remove]');
      if (button && timeList.children.length > 1) button.closest('.db-cron-time').remove();
      refreshTimeControls();
    });
    refreshTimeControls();
    const submit = modal.querySelector('[type=submit]');
    const error = modal.querySelector('#db-cron-form-error');
    const testButton = form.querySelector('[data-test-db]');
    const testResult = form.querySelector('#db-cron-test-result');
    const selectedTarget = () => {
      if (!canChooseTarget) return {};
      const value = form.elements.target.value;
      return value === '' ? undefined : targets[Number(value)];
    };
    let testVersion = 0;
    form.addEventListener('input', event => {
      if (['target', 'kind', 'database', 'defaults', 'source_hint', 'exclude_tables'].includes(event.target.name)) {
        testVersion++;
        testResult.textContent = '';
      }
    });
    testButton.addEventListener('click', async () => {
      if (account !== getActiveUserId()) return;
      const target = selectedTarget();
      if (!target) { form.elements.target.reportValidity(); return; }
      if (!form.elements.database.reportValidity()) return;
      const kind = form.elements.kind.value;
      if (kind === 'sql' && !form.elements.defaults.reportValidity()) return;
      const version = ++testVersion;
      const fields = new FormData(form);
      const payload = {...target, id: job?.id || '', kind, database: fields.get('database'),
        source_hint: fields.get('source_hint'), exclude_tables: fields.get('exclude_tables')};
      if (kind === 'sql') payload.defaults = fields.get('defaults');
      testButton.disabled = true;
      testButton.textContent = '测试中…';
      testResult.className = 'ops-muted';
      testResult.textContent = '正在检查目标数据库';
      try {
        const response = await request('test_connection', payload);
        if (version !== testVersion || account !== getActiveUserId() || !form.isConnected) return;
        testResult.className = response.ok ? 'c-ok' : 'c-err';
        testResult.textContent = response.ok
          ? (kind === 'backup' ? '连接正常，备份权限预检通过' : '连接正常，SELECT 1 成功') +
            (response.backup_source ? ' · ' + sourceLabel(response.backup_source) : '')
          : response.error || '连接测试失败';
        if (!response.ok && response.source_candidates?.length > 1) {
          const choices = document.createElement('select');
          choices.className = 'fs sm';
          choices.setAttribute('aria-label', '选择要测试的数据库实例');
          choices.innerHTML = '<option value="">选择要测试的实例</option>' + response.source_candidates.map(source =>
            '<option value="' + escH(source) + '">' + escH(sourceLabel(source) || source) + '</option>').join('');
          choices.addEventListener('change', () => {
            if (!choices.value) return;
            form.elements.source_hint.value = choices.value;
            testButton.click();
          });
          testResult.append(choices);
        }
      } finally {
        testButton.disabled = false;
        testButton.textContent = '测试连接';
      }
    });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (account !== getActiveUserId()) return;
      const fields = new FormData(form);
      const payload = {...Object.fromEntries(fields), clocks: fields.getAll('clocks')};
      if (job) payload.id = job.id;
      if (canChooseTarget) {
        const target = selectedTarget();
        if (!target) return;
        Object.assign(payload, {ssh_host_id:'',region:'',role:''}, target);
        const changed = job && ['ssh_host_id','region','role'].some(key => (payload[key] || '') !== (job[key] || ''));
        if (changed && job.install_attempted) {
          if (!await cdpConfirm('修改目标机器将清理原机器上的 cron 和脚本，保存后需重新下发。继续？',
              {title:'修改目标机器',danger:true})) return;
          payload.retarget = true;
        }
      }
      delete payload.target;
      submit.disabled = true;
      error.hidden = true;
      const response = await request('save', payload);
      submit.disabled = false;
      if (!response.ok) {
        error.textContent = response.error || '保存失败';
        error.hidden = false;
        return;
      }
      if (form.isConnected) closeMo(modalId);
      toast('ok', '草稿已保存', '');
      load();
    });
  }

  function chooseSource(job, candidates) {
    const id = 'db-cron-source-picker';
    const account = getActiveUserId();
    const options = candidates.map(source => '<option value="' + escH(source) + '">' +
      escH(sourceLabel(source) || source) + '</option>').join('');
    const modal = opsModal(id, '选择备份来源',
      '<form id="db-cron-source-form"><p class="ops-muted">以下实例均可访问该任务的数据库。</p>' +
      '<label class="fg">数据库实例<select class="fs" name="source" required><option value="">请选择实例</option>' +
      options + '</select></label></form>',
      '<button class="btn btn-g" type="button" onclick="closeMo(\'' + id + '\')">取消</button>' +
      '<button class="btn btn-p" form="db-cron-source-form" type="submit">下发</button>');
    const form = modal.querySelector('form');
    form.addEventListener('submit', event => {
      event.preventDefault();
      const source = form.elements.source.value;
      if (account !== getActiveUserId() || !candidates.includes(source) || busy.has(job.id)) return;
      closeMo(id);
      perform('apply', job, source);
    });
  }

  async function operate(action, job) {
    if (action === 'manual_cleanup') {
      const account = getActiveUserId();
      const response = await request(action, {id: job.id});
      if (account !== getActiveUserId()) return;
      if (!response.ok) return toast('err','无法生成命令',response.error || '');
      const copy = await cdpConfirm('请核实原机器 ' + targetLabel(job) + '。该命令会删除此任务的 cron 和脚本目录，运行中会拒绝清理。平台不会自动执行。\n' + response.manual_command,
        {title:'手动清理命令',okText:'复制命令'});
      if (copy && account === getActiveUserId()) await clipWrite(response.manual_command);
      return;
    }
    if (action === 'directory') {
      if (!canAccess('monitor')) return toast('warn', '无法打开备份目录', '当前角色没有 SSH 终端访问权限');
      const account = getActiveUserId();
      const result = await request('directory', {id: job.id});
      if (getActiveUserId() !== account) return;
      if (!result.ok) return toast('warn', '无法打开备份目录', result.error || '');
      const machine = job.ssh_host_id ? null : getAllMachines().find(m => m.region === job.region && m.role === job.role);
      if (!job.ssh_host_id && !machine) return toast('warn', '无法打开备份目录', '未找到对应机器');
      nav('monitor');
      try {
        const tab = job.ssh_host_id ? await monConnectDirect(job.ssh_host_id) : await monConnectMach(machine.id);
        if (!tab || getActiveUserId() !== account) return;
        if (!monTabs[tab]?.connected) return toast('warn', '无法打开备份目录', 'SSH 连接未就绪');
        monSetActiveTab(tab);
        await monFsOpenDir(result.path);
      } catch (error) {
        toast('warn', '无法打开备份目录', cdpShortErr(error));
      }
      return;
    }
    if (action === 'edit') {
      const uid = getActiveUserId();
      const response = await request('get', {id: job.id});
      if (uid !== getActiveUserId()) return;
      if (response.ok) open(response.item);
      else toast('err', '读取任务失败', response.error || '');
      return;
    }
    const account = getActiveUserId();
    const draft = job.draft || job;
    const confirmation = {
      apply: '将「' + draft.name + '」下发到 ' + targetLabel(job) + '，每天 ' + times(draft).join('、') + '（服务器时间）执行？',
      pause: '停用「' + job.name + '」的远端 cron？',
      delete: '删除「' + job.name + '」及其远端脚本与计划？',
    }[action];
    if (confirmation && !await cdpConfirm(confirmation, {title: action === 'apply' ? '下发' : action === 'pause' ? '停用' : '删除',
      danger: action === 'delete'})) return;
    if (account === getActiveUserId()) return perform(action, job);
  }

  async function perform(action, job, source) {
    if (busy.has(job.id)) return;
    busy.add(job.id);
    render();
    const uid = getActiveUserId();
    const response = await request(action, {id: job.id, ...(source ? {source_hint: source} : {})});
    busy.delete(job.id);
    if (uid !== getActiveUserId()) return;
    if (response.item) jobs = jobs.map(item => item.id === job.id ? response.item : item);
    if (action === 'delete' && response.ok) jobs = jobs.filter(item => item.id !== job.id);
    render();
    if (action === 'apply' && !response.ok && response.source_candidates?.length > 1) {
      chooseSource(response.item || job, response.source_candidates);
      return;
    }
    const label = {apply: '下发', pause: '停用', delete: '删除', check: '同步状态'}[action];
    if (!response.ok && response.manual_command) {
      const copy = await cdpConfirm('目标机器不可用。请在原机器执行以下命令清理 cron 和脚本。\n' + response.manual_command,
        {title:'手动清理命令',okText:'复制命令'});
      if (copy) await clipWrite(response.manual_command);
      if (action === 'delete' && await cdpConfirm('已完成远端清理，或确认无需清理？删除本地任务记录后无法恢复。',
          {title:'删除本地记录',danger:true})) {
        const forgotten = await request('forget',{id:job.id,confirmed:true});
        if (forgotten.ok) { jobs = jobs.filter(item => item.id !== job.id); render(); }
        else toast('err','删除失败',forgotten.error || '');
      }
      return;
    }
    if (!response.ok) toast('err', label + '失败', response.error || '');
    else if (action !== 'check') toast('ok', label + '成功', '');
  }

  if (page) {
    page.querySelectorAll('[data-db-cron-tab]').forEach(el => el.addEventListener('click', () => show(el.dataset.dbCronTab)));
    refresh.addEventListener('click', load);
    create.addEventListener('click', () => open());
    rows.addEventListener('click', event => {
      const button = event.target.closest('[data-job-action]');
      const job = button && jobs.find(item => item.id === button.closest('tr').dataset.jobId);
      if (job) operate(button.dataset.jobAction, job);
    });
  }
  return {renderPage: () => { if (view === 'database') return load(); },
          refreshActive: () => view === 'database' ? load() : document.getElementById('ms-mch')?.value ? scriptRefresh() : undefined};
})();
