// Database editor shared by the unified script list, including SSH folder targets.
window.DatabaseCron = (() => {
  const modalId = 'db-cron-editor';
  let permissions = new Set();

  function request(action, payload = {}) {
    return cdpApiCall('database_cron_ops', action, payload, getActiveUserId())
      .catch(error => ({ok: false, error: error.message || String(error)}));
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
    const canChooseTarget = editable && (!job || !job.install_attempted || permissions.has('delete'));
    const targets = [];
    const selected = job || {};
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
    const modal = opsModal(modalId, job ? (editable ? '编辑数据库脚本' : '查看数据库脚本') : '新建数据库脚本',
      '<form id="db-cron-form"><fieldset class="db-cron-form-fields"' + locked + '>' +
      '<label class="fg">任务名称<input class="fi" name="name" maxlength="80" value="' + escH(draft.name || '') + '" required></label>' +
      '<label class="fg">目标机器' + machineInput + (job?.install_attempted ? '<span class="ops-muted">'+(canChooseTarget ? '更换目标前将清理并核验原机器任务，保存后需要重新下发。' : '已下发任务更换目标需要删除权限。')+'</span>' : '') + '</label>' +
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
    modal.classList.add('sm-db-drawer');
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
    let deleteToken = '';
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
          if (!permissions.has('delete')) return;
          if (!deleteToken) {
            if (!await cdpConfirm('修改目标机器将清理原机器上的 cron 和脚本，保存后需重新下发。继续？',
                {title:'修改目标机器',danger:true})) return;
            submit.disabled = true;
            error.hidden = true;
            const prepared = await request('delete_prepare', {id: job.id});
            submit.disabled = false;
            if (!prepared.ok || !prepared.remote_verified || !prepared.delete_token) {
              error.textContent = prepared.error || '原机器任务清理核验失败';
              error.hidden = false;
              return;
            }
            deleteToken = prepared.delete_token;
          }
          payload.retarget = true;
          payload.delete_token = deleteToken;
        }
      }
      delete payload.target;
      submit.disabled = true;
      error.hidden = true;
      const response = await request('save', payload);
      submit.disabled = false;
      if (!response.ok) {
        if (deleteToken && /令牌|过期|核验/.test(response.error || '')) deleteToken = '';
        error.textContent = response.error || '保存失败';
        error.hidden = false;
        return;
      }
      if (form.isConnected) closeMo(modalId);
      document.dispatchEvent(new CustomEvent('script-manager-changed'));
    });
  }

  function chooseSource(job, candidates, action) {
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
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const source = form.elements.source.value;
      if (account !== getActiveUserId() || !candidates.includes(source) || form.dataset.submitting) return;
      form.dataset.submitting = '1';
      const result = await request(action, {id: job.id, source_hint: source});
      delete form.dataset.submitting;
      if (account !== getActiveUserId()) return;
      if (!result.ok) return toast('err', '下发失败', result.error || '');
      closeMo(id);
      document.dispatchEvent(new CustomEvent('script-manager-changed'));
    });
  }

  async function openJob(id, allowed = []) {
    permissions = new Set(allowed);
    const uid = getActiveUserId();
    const response = await request('get', {id});
    if (uid !== getActiveUserId()) return;
    if (!response.ok) return toast('err', '读取任务失败', response.error || '');
    open(response.item);
  }
  function openNew(allowed = []) {
    permissions = new Set(allowed);
    if (permissions.has('create')) open();
  }
  return {openJob, openNew, chooseSource};
})();
