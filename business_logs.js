'use strict';

let businessLogUser = '';
let businessLogServiceRequest = 0;
let businessLogQueryRequest = 0;
const businessLogServiceCache = new Map();
const businessLogCatalogCache = new Map();
let businessLogSource = 'swarm';
let businessLogWatch = null;
let businessLogLastResult = null;
let businessLogTerminalPages = new WeakMap();
let businessLogTerminalView = null;
let businessLogTerminalDrag = null;
let businessLogTerminalPoll = null;

function businessLogElement(name) {
  return document.getElementById('business-log-' + name);
}

function businessLogOpen() {
  const region = businessLogElement('region');
  const uid = getActiveUserId();
  const changedUser = uid !== businessLogUser;
  if (changedUser) {
    businessLogServiceCache.clear();
    businessLogCatalogCache.clear();
    businessLogLastResult = null;
    businessLogStopWatch();
  }
  const selected = changedUser ? '' : region.value;
  businessLogUser = uid;
  region.replaceChildren(new Option('请选择大区', ''), ...getRegions().map(code => (
    new Option(CFG.regions[code]?.name || code, code)
  )));
  region.value = [...region.options].some(option => option.value === selected) ? selected : '';
  if (changedUser || region.value !== selected) {
    businessLogToggleFilters(true);
    businessLogElement('keyword').value = '';
    businessLogLoadSource();
  }
}

function businessLogSessions(region) {
  return sslCertSessionsForMachines(getAllMachines().filter(machine => machine.region === region));
}

function businessLogResetResults(message) {
  businessLogLastResult = null;
  businessLogElement('summary').hidden = true;
  businessLogElement('summary').replaceChildren();
  businessLogElement('count').textContent = '';
  businessLogElement('print').disabled = true;
  businessLogElement('results').innerHTML = `<div class="empty">${escH(message)}</div>`;
}

function businessLogServiceChanged() {
  businessLogStopWatch();
  const region = businessLogElement('region').value;
  const service = businessLogElement('service').value;
  const saved = businessLogServiceCache.get(JSON.stringify([businessLogSource, region]));
  const role = businessLogSource === 'docker' && service ? JSON.parse(service)[0] : '';
  const hosts = role ? [role] : saved?.data.hosts?.[service] || [];
  if (saved) saved.selected = service;
  businessLogUpdateActions();
  businessLogElement('targets').textContent = hosts.length ? '运行节点 ' + hosts.join('、') : '';
}

function businessLogUpdateServices(data, status, selected) {
  const service = businessLogElement('service');
  if (data.source === 'docker') {
    const containers = data.containers || [];
    const issues = data.issues || [];
    const options = containers.map(({role, name}) => new Option(role + ' / ' + name, JSON.stringify([role, name])));
    service.replaceChildren(new Option(containers.length ? '请选择容器' : '未发现 Docker 容器', ''), ...options);
    service.value = options.some(option => option.value === selected) ? selected : '';
    service.disabled = !containers.length;
    status.textContent = containers.length + ' 个容器' + (issues.length ? ' · ' + issues.length + ' 台节点读取失败' : '');
    status.title = issues.map(issue => issue.role + ' · ' + issue.message).join('\n');
    businessLogServiceChanged();
    return;
  }
  const services = data.services || [];
  service.replaceChildren(new Option(services.length ? '请选择服务' : '该大区没有 Swarm 服务', ''),
    ...services.map(name => new Option(name, name)));
  service.value = services.includes(selected) ? selected : '';
  service.disabled = !services.length;
  status.textContent = `${services.length} 个服务 · ${data.source === 'swarm' ? 'Swarm 集群快照' : 'Manager'}`;
  businessLogServiceChanged();
}

async function businessLogLoadServices(force = false) {
  const request = ++businessLogServiceRequest;
  ++businessLogQueryRequest;
  const regionField = businessLogElement('region');
  const region = regionField.value;
  const service = businessLogElement('service');
  const button = businessLogElement('run');
  const status = businessLogElement('service-status');
  const source = businessLogSource;
  const target = source === 'docker' ? '容器' : '服务';
  const cacheKey = JSON.stringify([source, region]);
  const cached = businessLogServiceCache.get(cacheKey);
  const selected = force ? service.value : cached?.selected || '';
  regionField.disabled = false;
  businessLogElement('range').disabled = false;
  for (const field of ['keyword', 'mode', 'limit']) businessLogElement(field).disabled = false;
  businessLogElement('targets').textContent = '';
  businessLogElement('results').setAttribute('aria-busy', 'false');
  service.replaceChildren(new Option(region ? '正在读取' + target + '…' : '请先选择大区', ''));
  service.disabled = button.disabled = true;
  businessLogElement('watch').disabled = true;
  button.textContent = '查询日志';
  status.title = '';
  status.textContent = region ? '正在读取' + target + '…' : '';
  businessLogResetResults('选择大区和' + target + '后查询业务日志');
  if (!region) return;
  if (cached) businessLogUpdateServices(cached.data, status, selected);
  const refresh = document.createElement('button');
  refresh.className = 'btn btn-g btn-xs';
  refresh.type = 'button';
  refresh.textContent = '刷新' + target;
  refresh.addEventListener('click', () => businessLogLoadServices(true));
  if (!force && cached && Date.now() - cached.at < 30000) {
    status.append(refresh);
    return;
  }
  try {
    const data = await cdpApiCall('get_business_log_services', region, businessLogSessions(region), getActiveUserId(), force, source);
    if (request !== businessLogServiceRequest) return;
    if (!data?.ok) throw new Error(data?.error || '读取' + target + '失败');
    businessLogServiceCache.set(cacheKey, {data, at: Date.now(), selected: service.value || selected});
    if (businessLogElement('results').getAttribute('aria-busy') !== 'true') {
      businessLogUpdateServices(data, status, service.value || selected);
    }
  } catch (error) {
    if (request !== businessLogServiceRequest) return;
    if (!cached) service.replaceChildren(new Option('读取' + target + '失败', ''));
    status.textContent = cdpShortErr(error);
  }
  refresh.disabled = businessLogElement('results').getAttribute('aria-busy') === 'true';
  status.append(refresh);
}

function businessLogSetSource(source) {
  if (source === businessLogSource) return;
  businessLogSource = source;
  businessLogToggleFilters(true);
  businessLogElement('filters').dataset.source = source;
  document.querySelectorAll('#business-log-filters [data-business-source]').forEach(field => {
    field.hidden = !field.dataset.businessSource.split(' ').includes(source);
  });
  businessLogElement('service-label').textContent = source === 'docker' ? 'Docker 容器' : 'Swarm 服务';
  for (const name of ['swarm', 'docker', 'file']) {
    const tab = businessLogElement('source-' + name);
    tab.classList.toggle('on', name === source);
    tab.setAttribute('aria-pressed', String(name === source));
  }
  return businessLogLoadSource();
}

function businessLogLoadSource(force = false) {
  businessLogStopWatch();
  businessLogElement('custom').hidden = businessLogSource === 'file' || businessLogElement('range').value !== 'custom';
  businessLogElement('watch-status').textContent = '';
  return businessLogSource === 'file' ? businessLogLoadCatalog(force) : businessLogLoadServices(force);
}

function businessLogToggleFilters(show = businessLogElement('form-body').hidden) {
  businessLogElement('form-body').hidden = !show;
  const button = businessLogElement('toggle');
  button.setAttribute('aria-expanded', String(show));
  button.textContent = show ? '收起筛选' : '展开筛选';
}

function businessLogFileNodes() {
  const region = businessLogElement('region').value;
  const role = businessLogElement('file-node').value;
  return (businessLogCatalogCache.get(region)?.nodes || []).filter(node => !role || node.role === role);
}

async function businessLogLoadCatalog(force = false) {
  const request = ++businessLogServiceRequest;
  ++businessLogQueryRequest;
  const region = businessLogElement('region').value;
  const regionField = businessLogElement('region');
  const nodeField = businessLogElement('file-node');
  const status = businessLogElement('service-status');
  const cached = businessLogCatalogCache.get(region);
  const previousRole = nodeField.value;
  regionField.disabled = false;
  businessLogElement('results').setAttribute('aria-busy', 'false');
  for (const field of ['keyword', 'mode', 'limit']) businessLogElement(field).disabled = false;
  businessLogElement('run').textContent = '查询日志';
  businessLogResetResults('选择服务目录和已有日期后查询日志');

  const fill = nodes => {
    const available = nodes.filter(node => Object.keys(node.services || {}).length);
    nodeField.replaceChildren(new Option('全部节点', ''), ...available.map(node =>
      new Option(node.host === node.role ? node.role : `${node.host} · ${node.role}`, node.role)));
    nodeField.value = available.some(node => node.role === previousRole) ? previousRole : '';
    nodeField.disabled = !available.length;
    businessLogFileServices();
    const errors = nodes.flatMap(node => node.issues.map(issue => node.role + ' · ' + issue));
    const services = new Set(available.flatMap(node => Object.keys(node.services)));
    status.textContent = `${available.length} 个日志节点 · ${services.size} 个服务目录`;
    if (errors.length) {
      const details = document.createElement('details');
      const label = document.createElement('summary');
      label.textContent = `${errors.length} 项目录读取提示`;
      details.append(label, ...errors.map(issue => {
        const line = document.createElement('div');
        line.textContent = issue;
        return line;
      }));
      status.append(details);
    }
  };
  if (!region) {
    fill([]);
    status.textContent = '';
    return;
  }
  if (cached) fill(cached.nodes);
  else {
    fill([]);
    status.textContent = '正在按节点读取日志目录…';
  }
  if (force || !cached || Date.now() - cached.at > 30000) {
    try {
      const data = await cdpApiCall('get_business_file_catalog', region, businessLogSessions(region), getActiveUserId());
      if (request !== businessLogServiceRequest) return;
      if (!data?.ok) throw new Error(data?.error || '读取文件日志目录失败');
      businessLogCatalogCache.set(region, {nodes: data.nodes, at: Date.now()});
      if (!businessLogWatch && businessLogElement('results').getAttribute('aria-busy') !== 'true') fill(data.nodes);
    } catch (error) {
      if (request !== businessLogServiceRequest) return;
      status.textContent = cdpShortErr(error);
    }
  }
  const refresh = document.createElement('button');
  refresh.className = 'btn btn-g btn-xs';
  refresh.type = 'button';
  refresh.textContent = '刷新目录';
  refresh.addEventListener('click', () => businessLogLoadSource(true));
  status.append(refresh);
}

function businessLogFileServices() {
  businessLogStopWatch();
  const field = businessLogElement('file-service');
  const previous = field.value;
  const names = [...new Set(businessLogFileNodes().flatMap(node => Object.keys(node.services || {})))].sort();
  field.replaceChildren(new Option(names.length ? '请选择服务目录' : '暂无服务目录', ''),
    ...names.map(name => new Option(name, name)));
  field.value = names.includes(previous) ? previous : '';
  field.disabled = !names.length;
  businessLogFileDates();
}

function businessLogAvailableDates() {
  const service = businessLogElement('file-service').value;
  return [...new Set(businessLogFileNodes().flatMap(node => node.services?.[service] || []))].sort().reverse();
}

function businessLogFileDates() {
  businessLogStopWatch();
  const start = businessLogElement('file-start');
  const previous = start.value;
  const dates = businessLogAvailableDates();
  start.replaceChildren(...(dates.length ? dates.map(day => new Option(day, day)) : [new Option('请先选择服务', '')]));
  start.value = dates.includes(previous) ? previous : dates[0] || '';
  start.disabled = !dates.length;
  businessLogFileEndDates();
  businessLogElement('targets').textContent = dates.length ? `${dates.length} 个已有日期` : '';
}

function businessLogFileEndDates() {
  businessLogStopWatch();
  const end = businessLogElement('file-end');
  const selected = end.value;
  const min = businessLogElement('file-start').value;
  const dates = businessLogAvailableDates().filter(day => day >= min);
  end.replaceChildren(...(dates.length ? dates.map(day => new Option(day, day)) : [new Option('请先选择服务', '')]));
  end.value = dates.includes(selected) ? selected : dates[0] || '';
  end.disabled = !dates.length;
  businessLogUpdateActions();
}

function businessLogUpdateActions() {
  const files = businessLogSource === 'file';
  const fixed = files ? businessLogElement('file-start-time').value || businessLogElement('file-end-time').value
    : businessLogElement('range').value === 'custom';
  const ready = businessLogElement('region').value && (files
    ? businessLogElement('file-service').value && businessLogElement('file-start').value && businessLogElement('file-end').value
    : businessLogElement('service').value &&
      (!fixed || (businessLogElement('custom-start').value && businessLogElement('custom-end').value)));
  businessLogElement('run').disabled = !ready;
  const watch = businessLogElement('watch');
  watch.disabled = (!ready || !!fixed) && !businessLogWatch;
  watch.title = fixed ? '固定起止时间用于历史查询' : '';
}

function businessLogTimeChanged() {
  businessLogStopWatch();
  businessLogElement('custom').hidden = businessLogSource === 'file' || businessLogElement('range').value !== 'custom';
  const start = businessLogElement('file-start-time').value;
  const end = businessLogElement('file-end-time').value;
  businessLogElement('file-clock-label').textContent = start || end
    ? (start || '00:00:00') + ' – ' + (end || '23:59:59') : '时分秒（全天）';
  businessLogUpdateActions();
}

function businessLogRange(read) {
  const range = read('range').value;
  if (range !== 'custom') return range;
  const start = read('custom-start').value, end = read('custom-end').value;
  if (!start || !end || businessLogSeconds(start) > businessLogSeconds(end)) throw new Error('请选择有效的开始和结束时间');
  return {start, end};
}

function businessLogSeconds(value) {
  return value.length === 16 ? value + ':00' : value;
}

function businessLogFileWindow(first, last, start, end) {
  const begin = start ? first + 'T' + start : first;
  const finish = end ? last + 'T' + end : last;
  if ((begin.length === 10 ? begin + 'T00:00:00' : businessLogSeconds(begin)) >
      (finish.length === 10 ? finish + 'T23:59:59' : businessLogSeconds(finish))) throw new Error('开始时间不能晚于结束时间');
  return [begin, finish];
}
function businessLogFilters(keyword, mode) {
  const input = keyword.value;
  const terms = new Set();
  const closingQuotes = {'"': '"', "'": "'", '“': '”', '‘': '’'};
  let term = '', quote = '';
  for (let index = 0; index < input.length; index++) {
    const char = input[index];
    if (quote) {
      if (char === quote) quote = '';
      else if (char === '\\' && (input[index + 1] === quote || input[index + 1] === '\\')) term += input[++index];
      else if (char === '\n' || char === '\r') throw new Error('引号内的关键词请写在同一行');
      else term += char;
    } else if (/[\s,，]/u.test(char)) {
      if (term.trim()) terms.add(term);
      term = '';
    } else if (!term && closingQuotes[char]) {
      quote = closingQuotes[char];
    } else {
      term += char;
    }
  }
  if (quote) throw new Error('请补齐关键词的结束引号');
  if (term.trim()) terms.add(term);
  const keywords = [...terms];
  if (keywords.length > 8 || keywords.some(text => [...text].length > 250)) {
    throw new Error('最多 8 个关键词，每个不超过 250 字');
  }
  return {keywords, mode: mode.value};
}

function businessLogQueryConfig() {
  const region = businessLogElement('region');
  const filters = businessLogFilters(businessLogElement('keyword'), businessLogElement('mode'));
  const limit = Number(businessLogElement('limit').value);
  let method, args;
  const target = [];
  if (businessLogSource === 'file') {
    const service = businessLogElement('file-service').value;
    const first = businessLogElement('file-start').value, last = businessLogElement('file-end').value;
    if (!region.value || !service || !first || !last) return null;
    const roles = businessLogFileNodes().filter(node => node.services?.[service]?.some(day => day >= first && day <= last))
      .map(node => node.role);
    if (!roles.length) return null;
    method = 'query_business_file_logs';
    const endpoints = businessLogFileWindow(first, last, businessLogElement('file-start-time').value,
      businessLogElement('file-end-time').value);
    args = [region.value, service, ...endpoints, filters, roles];
  } else {
    const service = businessLogElement('service').value;
    if (!region.value || !service) return null;
    method = 'query_business_logs';
    if (businessLogSource === 'docker') {
      const [role, name] = JSON.parse(service);
      target.push('docker', role);
      args = [region.value, name, businessLogRange(businessLogElement), filters];
    } else {
      target.push('swarm', '');
      args = [region.value, service, businessLogRange(businessLogElement), filters];
    }
  }
  const key = JSON.stringify([method, getActiveUserId(), ...args, ...target, limit]);
  return {method, args: [...args, businessLogSessions(region.value), getActiveUserId()], key, target, limit,
    label: region.selectedOptions[0]?.textContent || region.value};
}

async function businessLogRun(event) {
  event.preventDefault();
  const button = businessLogElement('run');
  const results = businessLogElement('results');
  if (button.disabled) return;
  let query;
  try {
    query = businessLogQueryConfig();
  } catch (error) {
    toast('warn', '查询条件无效', error.message);
    return;
  }
  if (!query) return;
  businessLogStopWatch();
  businessLogElement('watch-status').textContent = '';
  const request = ++businessLogQueryRequest;
  const controls = [...document.querySelectorAll('#business-log-form select, #business-log-form textarea, #business-log-form input'),
    button, businessLogElement('watch'), businessLogElement('service-status').querySelector('button')]
    .filter(control => control && !control.disabled);
  controls.forEach(control => { control.disabled = true; });
  button.textContent = '查询中…';
  results.setAttribute('aria-busy', 'true');
  businessLogResetResults(businessLogSource === 'file' ? '正在读取所选日期的日志文件…' : '正在定位运行节点并检索日志…');
  try {
    const data = await cdpApiCall(query.method, ...query.args, null, ...query.target, query.limit);
    if (request !== businessLogQueryRequest) return;
    if (!data?.ok) throw new Error(data?.error || '查询失败');
    businessLogLastResult = {key: query.key, data};
    businessLogRender(data, query.label);
    if (data.entries.length) businessLogToggleFilters(false);
  } catch (error) {
    if (request !== businessLogQueryRequest) return;
    businessLogResetResults(cdpShortErr(error));
  } finally {
    if (request === businessLogQueryRequest) {
      controls.forEach(control => { control.disabled = false; });
      businessLogElement('service-status').querySelector('button')?.removeAttribute('disabled');
      button.textContent = '查询日志';
      results.setAttribute('aria-busy', 'false');
      businessLogUpdateActions();
    }
  }
}

function businessLogStopWatch() {
  const active = businessLogWatch;
  if (!active) return;
  clearTimeout(active.timer);
  businessLogWatch = null;
  businessLogElement('watch').textContent = '实时监听';
  businessLogElement('watch').setAttribute('aria-pressed', 'false');
  businessLogElement('watch-status').textContent = '已停止监听';
}

function businessLogToggleWatch() {
  if (businessLogWatch) {
    businessLogStopWatch();
    return;
  }
  let query;
  try {
    query = businessLogQueryConfig();
  } catch (error) {
    toast('warn', '查询条件无效', error.message);
    return;
  }
  if (!query || businessLogElement('watch').disabled) return;
  const saved = businessLogLastResult?.key === query.key ? businessLogLastResult.data : null;
  const state = {key: query.key, positions: {}, rows: saved?.entries || [], matched: 0, failures: 0, timer: 0};
  businessLogWatch = state;
  businessLogElement('watch').textContent = '停止监听';
  businessLogElement('watch').setAttribute('aria-pressed', 'true');
  businessLogElement('watch-status').textContent = '正在定位最新日志…';
  if (!saved) businessLogResetResults('等待新日志…');
  businessLogPoll(state);
}

async function businessLogPoll(state) {
  if (state !== businessLogWatch) return;
  if (document.hidden || !document.getElementById('page-logs')?.classList.contains('active')
      || document.getElementById('log-center-business')?.hidden) {
    businessLogStopWatch();
    return;
  }
  const status = businessLogElement('watch-status');
  try {
    const query = businessLogQueryConfig();
    if (!query || query.key !== state.key) {
      businessLogStopWatch();
      return;
    }
    const data = await cdpApiCall(query.method, ...query.args, state.positions, ...query.target, query.limit);
    if (state !== businessLogWatch) return;
    if (!data?.ok) throw new Error(data?.error || '监听失败');
    state.positions = {...state.positions, ...data.positions};
    state.matched += data.matched;
    state.failures = 0;
    if (data.entries.length || !state.ready || state.partial !== data.partial) {
      state.rows = [...state.rows, ...data.entries].sort((a,b) => a.timestamp - b.timestamp).slice(-query.limit);
      state.ready = true;
      state.partial = data.partial;
      const result = {...data, entries: state.rows, matched: state.matched};
      businessLogLastResult = {key: state.key, data: result};
      businessLogRender(result, query.label, true);
    }
    const stamp = new Date().toLocaleTimeString();
    status.textContent = `监听中 · ${stamp} · 本轮新增 ${data.matched} 条`
      + (data.partial ? ' · 部分节点未完成' : '')
      + (data.nodes.some(node => node.watch_more) ? ' · 剩余内容将在下轮读取' : '');
  } catch (error) {
    if (state !== businessLogWatch) return;
    if (++state.failures >= 3) {
      businessLogStopWatch();
      status.textContent = '监听暂停 · ' + cdpShortErr(error);
      return;
    }
    status.textContent = '监听重试中 · ' + cdpShortErr(error);
  }
  if (state === businessLogWatch) state.timer = setTimeout(() => businessLogPoll(state), 5000);
}

function businessLogRender(data, region, live = false) {
  const {entries, nodes, matched, partial} = data;
  const keywords = data.keywords || [];
  const summary = businessLogElement('summary');
  const results = businessLogElement('results');
  const windowLabel = `${String(data.start || '').replace('T', ' ')} 至 ${String(data.end || '').replace('T', ' ')}`;
  const keywordHtml = keywords.length ? keywords.map(word => `<mark class="loki-keyword-hit">${escH(word)}</mark>`).join(' ') : '全部日志';
  const hostHtml = nodes.map(node => {
    const source = node.container_output ? 'Docker 容器输出' : `${node.days} 天 · ${node.files} 文件`;
    return `<span class="business-log-node" title="${escH(node.directories?.join('\n') || '')}"><strong>${escH(node.host)}</strong> ${source}</span>`;
  }).join('');
  const paths = nodes.flatMap(node => (node.directories || []).map(dir => `<li>${escH(node.host)} · ${escH(dir)}</li>`));
  const issues = nodes.flatMap(node => node.issues.map(issue => `<li>${escH(node.host)} · ${escH(issue)}</li>`));
  const undated = nodes.reduce((total, node) => total + (node.undated || 0), 0);
  const matchMode = keywords.length > 1 ? (data.mode === 'any' ? '任意匹配' : '全部匹配') : '关键词';
  summary.innerHTML = `<div class="business-log-meta"><strong>${escH(region)} · ${escH(data.service)}</strong><span>${matchMode} ${keywordHtml}</span>
    <span class="business-log-timezone" title="${escH(data.timezone)}">${escH(windowLabel)}</span></div>
    <div class="business-log-hosts">${hostHtml}</div>
    ${paths.length ? `<details class="xs tc3"><summary>查看实际日志目录</summary><ul>${paths.join('')}</ul></details>` : ''}
    ${issues.length ? `<div class="business-log-warning"><strong>部分节点或文件查询未完成</strong><ul>${issues.join('')}</ul></div>` : ''}
    ${undated ? `<small class="tc3">${undated} 行命中内容缺少可关联的时间，已跳过</small>` : ''}`;
  summary.hidden = false;
  businessLogElement('count').textContent = `· ${live ? '监听新增' : partial ? '已查部分命中' : '命中'} ${matched} 条 · 显示 ${entries.length} / ${data.limit} 条`;
  results.innerHTML = entries.length ? entries.map(row => {
    const origin = [row.host, row.file ? row.file + (row.line ? ':' + row.line : '') : ''].filter(Boolean).join(' · ');
    return `<div class="loki-entry loki-entry-main" title="${escH(origin)}">${lokiHighlightHtml(row.text, keywords)}</div>`;
  }).join('') : `<div class="empty">${partial ? '已完成的扫描未返回匹配日志' : live ? '等待新日志…' : '所选时间范围内没有匹配日志'}</div>`;
  if (!live) results.scrollTop = 0;
  businessLogElement('print').disabled = !entries.length;
}

function businessLogTerminalField(name) {
  return document.getElementById('mon-business-log-' + name);
}

function businessLogTerminalNewDraft(page, fileMode) {
  const filters = {service: '', keyword: '', mode: 'all', limit: '100', timeout: '300', 'context-before': '0', 'context-after': '0'};
  Object.assign(filters, fileMode ? {range:'15m',amount:'15',unit:'60',start: '', end: '', 'start-time': '', 'end-time': ''} :
    {range: '1h', 'custom-start': '', 'custom-end': ''});
  return {page, fileMode, filters, options:[], coverage:false, catalog: null, refresh: null, refreshError: '', notice: '', result: '',
    downloadResult: null};
}

function businessLogTerminalIsLive(page) {
  return monTabs[page.tab.id] === page.tab && businessLogTerminalPages.get(page.tab) === page &&
    page.user === getActiveUserId();
}

function businessLogTerminalSetOptions(select, placeholder, groups, value, labels = {}) {
  const key = JSON.stringify([placeholder, groups, labels]);
  if (select.dataset.catalogKey !== key) {
    const options = [new Option(placeholder, '')];
    for (const [label, names, prefix] of groups) {
      if (!names.length) continue;
      const items = names.map(name => new Option(Object.hasOwn(labels, name) ? labels[name] : name, prefix + name));
      if (label) {
        const group = document.createElement('optgroup');
        group.label = label;
        group.append(...items);
        options.push(group);
      } else {
        options.push(...items);
      }
    }
    select.replaceChildren(...options);
    select.dataset.catalogKey = key;
  }
  if (select.value !== value) select.value = value;
}

function businessLogTerminalRenderCatalog(draft) {
  const {catalog, fileMode, filters, page} = draft;
  const service = businessLogTerminalField('service');
  const services = catalog?.services || [];
  const containers = catalog?.containers || [];
  const hasOptions = services.length || containers.length;
  const placeholder = hasOptions ? (fileMode ? '请选择服务目录' : '请选择服务或容器') :
    catalog ? (fileMode ? '未发现日志目录' : '未发现服务或容器') :
    draft.refreshError ? '读取失败' : (fileMode ? '等待日志目录' : '等待服务列表');
  const running = new Set(catalog?.running || []);
  const historical = new Set(catalog?.historical || []);
  const groups = fileMode ? [
    ['当前容器', services.filter(name => running.has(name)), ''],
    ['历史容器', services.filter(name => !running.has(name) && historical.has(name)), ''],
    ['未匹配目录', services.filter(name => !running.has(name) && !historical.has(name)), '']
  ] :
    [['Swarm 服务', services, ''], ['当前 Docker 容器', containers.filter(name => running.has(name)), 'docker:'],
      ['历史 Docker 容器', containers.filter(name => !running.has(name)), 'docker:']];
  businessLogTerminalSetOptions(service, placeholder, groups, filters.service, fileMode ? catalog?.labels : undefined);
  service.disabled = !page.tab.connected || !hasOptions;

  if (fileMode) {
    const dates = catalog?.dates?.[filters.service] || [];
    const endings = filters.start ? dates.filter(day => day >= filters.start) : [];
    const start = businessLogTerminalField('start'), end = businessLogTerminalField('end');
    businessLogTerminalSetOptions(start, dates.length ? '请选择开始日期' : '请先选择服务',
      [['', dates, '']], filters.start);
    businessLogTerminalSetOptions(end, endings.length ? '请选择结束日期' : '请先选择开始日期',
      [['', endings, '']], filters.end);
    start.disabled = !page.tab.connected || !dates.length;
    end.disabled = !page.tab.connected || !endings.length;
  }
}

function businessLogRanges(dates) {
  const spans = [];
  for (const day of [...new Set(dates)].sort()) {
    const stamp = Date.parse(day + 'T00:00:00Z');
    if (!Number.isFinite(stamp)) continue;
    const prev = spans[spans.length-1];
    if (prev && stamp === prev.stamp + 86400000) Object.assign(prev, {end:day,stamp});
    else spans.push({start:day,end:day,stamp});
  }
  return spans.reverse();
}

function businessLogRecent(filters) {
  const range = filters.range || '15m';
  const sec = range === 'relative' ? Number(filters.amount)*Number(filters.unit) :
    Number(range.slice(0,-1))*({m:60,h:3600,d:86400})[range.slice(-1)];
  if (!Number.isSafeInteger(sec) || sec < 60 || sec > 2592000 ||
      (range === 'relative' && !Number.isInteger(Number(filters.amount)))) throw Error('请输入 1 分钟至 30 天内的整数时间');
  return {recent:sec};
}

function businessLogToggleCoverage() {
  const draft=businessLogTerminalView;
  if (!draft?.fileMode) return;
  draft.coverage=!draft.coverage;
  businessLogTerminalTools(draft);
}

function businessLogCoverage(draft) {
  const read=businessLogTerminalField, {filters:f,catalog}=draft;
  const info=read('info'), box=read('coverage');
  info.disabled=!f.service;
  info.setAttribute('aria-expanded',String(!!draft.coverage && !!f.service));
  box.hidden=!draft.coverage || !f.service;
  if (box.hidden) return;
  const dates=catalog?.dates?.[f.service] || [];
  const root=catalog?.roots?.[f.service] || (catalog?.root ? catalog.root+'/'+f.service : '');
  const key=JSON.stringify([f.service,dates,root]);
  if (box.dataset.key===key && box._draft===draft) return;
  box.dataset.key=key;
  box._draft=draft;
  const label=document.createElement('strong');
  label.textContent='可用日期 · 点击填入起止日期';
  const path=document.createElement('code');
  path.textContent=root ? root+'/'+(dates[0]||'') : '未识别到挂载目录';
  box.replaceChildren(path,label);
  for (const {start,end} of businessLogRanges(dates)) {
    const pick=document.createElement('button');
    pick.type='button';pick.className='log-span';
    pick.textContent=start===end?start:start+'  –  '+end;
    pick.onclick=()=>{
      if (businessLogTerminalView!==draft || draft.page.watch) return;
      Object.assign(f,{range:'dates',start,end,'start-time':'00:00:00','end-time':'23:59:59'});
      read('range').value='dates';
      read('start-time').value=f['start-time'];
      read('end-time').value=f['end-time'];
      draft.coverage=false;
      businessLogTerminalSync();
    };
    box.append(pick);
  }
  if (!dates.length) label.textContent='没有可用的日期目录';
}

function businessLogOptionKeys(draft) {
  const swarm=!draft.filters.service.startsWith('docker:');
  return ['since',...(swarm?[]:['until']),'timestamps','follow','details',...(swarm?['raw','no-trunc','no-resolve','no-task-ids']:[])];
}
function businessLogAddOption() {
  const d=businessLogTerminalView;
  if (!d || d.fileMode || d.page.watch) return;
  const key=businessLogOptionKeys(d).find(k=>k!=='follow' && !d.options.some(r=>r.key===k));
  if (!key) return;
  d.options.push({key,value:['since','until'].includes(key)?'':true});
  businessLogTerminalTools(d);
  businessLogTerminalField('pairs').lastElementChild?.querySelector('input,select:last-of-type')?.focus();
}

function businessLogToggleFollow() {
  const draft=businessLogTerminalView;
  if (!draft || draft.fileMode || draft.page.watch) return;
  const existing=draft.options.find(row=>row.key==='follow');
  if (existing) draft.options.splice(draft.options.indexOf(existing),1);
  else draft.options.push({key:'follow',value:true});
  businessLogTerminalTools(draft);
  if (draft.page.tab) businessLogTerminalShowStatus(draft);
}

function businessLogDockerArgs(draft) {
  const items=draft.options.map(({key,value})=>({key,value}));
  for (const row of items) {
    if (!businessLogOptionKeys(draft).includes(row.key)) throw Error('当前日志来源不支持 --'+row.key);
    if (['since','until'].includes(row.key) && !/^(?:\d+(?:\.\d+)?(?:ns|us|ms|s|m|h)|\d{4}-\d\d-\d\d(?:T[\d:.]+(?:Z|[+-]\d\d:\d\d)?)?)$/.test(row.value)) {
      throw Error('--'+row.key+' 请输入时间，例如 15m、3h 或 2026-12-18T09:30:00');
    }
  }
  return {docker_options:items};
}

function businessLogCommand(draft) {
  const selected=draft.filters.service;
  if (!selected) return '';
  const container=selected.startsWith('docker:');
  const name=container?selected.slice(7):selected;
  if (!/^[a-z0-9][a-z0-9_.-]*$/i.test(name)) return '';
  const args=['docker','--host','unix:///var/run/docker.sock'];
  if (!container) args.push('service');
  args.push('logs','--tail',String(draft.filters.limit));
  for (const {key,value} of businessLogDockerArgs(draft).docker_options) {
    if (value===true) args.push('--'+key);
    else if (value!==false) args.push('--'+key,value);
  }
  return [...args,name].join(' ');
}

function businessLogShellQuote(value) {
  return "'" + String(value).replace(/'/g, "'\\''") + "'";
}

function businessLogDockerTerminalCommand(draft) {
  const quote = businessLogShellQuote;
  if (!/^[1-9]\d{0,5}$/.test(String(draft.filters.limit))) throw Error('最近条数无效');
  if (draft.options.some(({key,value}) => !['since','until'].includes(key) && typeof value !== 'boolean')) {
    throw Error('Docker 日志开关参数无效');
  }
  let command = businessLogCommand(draft);
  if (!command) return '';
  const filters = businessLogFilters({value:draft.filters.keyword}, {value:draft.filters.mode});
  if (filters.keywords.some(word => /[\x00-\x1f\x7f-\x9f]/.test(word))) {
    throw Error('关键词不能包含终端控制字符');
  }
  if (filters.keywords.length) {
    const patterns = filters.keywords.map(word => 'grep --line-buffered -F -e ' + quote(word));
    if (draft.filters.mode === 'any') {
      command = '(' + command + ' 2>&1) | grep --line-buffered -F ' +
        filters.keywords.map(word => '-e ' + quote(word)).join(' ');
    } else {
      command = '(' + command + ' 2>&1) | ' + patterns.join(' | ');
    }
  }
  return command;
}

function businessLogBoardBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '未知';
  if (bytes < 1024) return bytes + ' B';
  const unit = Math.min(4, Math.floor(Math.log(bytes) / Math.log(1024)));
  return (bytes / 1024 ** unit).toFixed(1) + ' ' + ['B','KB','MB','GB','TB'][unit];
}

function businessLogBoardSearchTime(draft) {
  const f = draft.filters;
  const stamp = date => date.toLocaleString('zh-CN', {hour12:false});
  const now = new Date();
  if (!draft.fileMode) {
    const bounds = Object.fromEntries(draft.options.filter(row => ['since','until'].includes(row.key) && row.value)
      .map(row => [row.key, row.value]));
    const resolve = value => {
      const relative = /^(\d+(?:\.\d+)?)(ns|us|ms|s|m|h)$/.exec(value);
      if (relative) return stamp(new Date(now.getTime() - Number(relative[1]) *
        {ns:0.000001,us:0.001,ms:1,s:1000,m:60000,h:3600000}[relative[2]]));
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? value : stamp(date);
    };
    return bounds.since || bounds.until ? (bounds.since ? resolve(bounds.since) : '日志起点') + ' 至 ' +
      (bounds.until ? resolve(bounds.until) : stamp(now)) : '执行于 ' + stamp(now);
  }
  if (f.range === 'dates') return [f.start + ' ' + (f['start-time'] || '00:00:00'),
    f.end + ' ' + (f['end-time'] || '23:59:59')].join(' 至 ');
  try {
    const seconds = businessLogRecent(f).recent;
    return stamp(new Date(now.getTime() - seconds * 1000)) + ' 至 ' + stamp(now);
  } catch (_) { return '—'; }
}

function businessLogDismissBoard() {
  const page = businessLogTerminalPages.get(monTabs[monActiveTabId]);
  if (!page || page.query || page.watch || page.dockerOutput) return;
  page.logBoard = null;
  businessLogRenderBoard(page);
}

function businessLogRenderBoard(page) {
  const read = businessLogTerminalField, bar = read('board'), board = page?.logBoard;
  const resize = bar.hidden !== !board;
  bar.hidden = !board;
  if (resize && page?.tab && typeof monQueueTermResize === 'function') {
    monQueueTermResize(page.tab.id, {delay:35, forceRemote:false});
  }
  if (!board) return;
  const put = (key, value) => {
    const el = read('board-' + key);
    if (el.textContent !== value) el.textContent = value;
    return el;
  };
  const running = ['查询中','实时监听中','已发送至终端'].includes(board.state);
  read('board-dismiss').hidden = running;
  const state = board.error ? '查询失败' : board.partial ? '部分结果' : board.state;
  put('target', board.target).title = board.target;
  put('conditions', board.conditions).title = [board.conditions, board.searchTime].filter(Boolean).join(' · ');
  put('state', state).dataset.state = board.error || board.partial ? 'error' : running ? 'busy' : 'done';
  read('board-state').title = board.error ? board.state : board.searchTime || '';
  put('time', (board.time || '0.00') + ' 秒');
  const count = board.shown ?? board.matched;
  const pending = running && !board.live;
  put('label', pending ? '查询条数' : board.docker ? '已输出' : '已查询');
  put('matched', String(pending && !count ? board.limit : count ?? 0) + ' 条');
  const total = pending ? (count ? board.limit : null) : board.shown != null ? board.matched : null;
  put('total', total == null ? '' : '/ ' + total + (board.partial ? ' 条（部分）' : ' 条'));
  read('board-volume').hidden = !Number.isFinite(board.bytes);
  put('size', businessLogBoardBytes(board.bytes) + (Number.isFinite(board.files) ? ' · ' + board.files + ' 个文件' : ''));
}

function businessLogTerminalBoard(draft, update) {
  if (!draft || !update) return;
  const page = draft.page, f = draft.filters;
  if (update.begin || !draft.board) {
    const range = draft.fileMode ? ({'15m':'15 分钟','30m':'30 分钟','1h':'1 小时','3h':'3 小时',
      '5h':'5 小时','12h':'12 小时','24h':'24 小时','3d':'3 天','7d':'7 天'}[f.range] ||
      (f.range === 'relative' ? f.amount + ' ' + ({60:'分钟',3600:'小时',86400:'天'}[f.unit] || '') : '')) : '';
    const searchTime = businessLogBoardSearchTime(draft);
    const keywords = f.keyword.trim();
    const bounds = (draft.options || []).filter(r=>['since','until'].includes(r.key)).map(r=>'--'+r.key+' '+r.value);
    const conditions = [range ? '最近 '+range : f.range === 'dates' ? searchTime : '', ...bounds,
      keywords ? (f.mode === 'any' ? '任意匹配 ' : '全部匹配 ') + keywords : '全部日志'].filter(Boolean).join(' · ');
    draft.board = {target:f.service.replace(/^docker:/,''), conditions, searchTime, limit:f.limit,
      live:update.state === '实时监听中', state:'查询中'};
  }
  Object.assign(draft.board, update);
  page.logBoard = draft.board;
  if (typeof monTabs === 'undefined' || (monTabs[monActiveTabId] === page.tab &&
      (!page.user || (page.user === getActiveUserId() && canAct('logs','read'))))) businessLogRenderBoard(page);
}

function businessLogTerminalSubmit(event) {
  const draft = businessLogTerminalView;
  if (!draft || draft.fileMode) return businessLogTerminalRun(event);
  event.preventDefault();
  if (!draft.page.query && !draft.page.watch && !draft.page.dockerOutput) void businessLogTerminalSendDocker(draft);
}

async function businessLogTerminalSendDocker(draft) {
  const {page} = draft;
  if (!page.tab.connected || monTabs[monActiveTabId] !== page.tab) return;
  let command;
  try { command = businessLogDockerTerminalCommand(draft); }
  catch (error) {
    draft.result = error.message;
    businessLogTerminalShowStatus(draft);
    return;
  }
  if (!command) return;
  if (/[\x00-\x1f\x7f-\x9f]/.test(command)) {
    draft.result = '命令不能包含终端控制字符';
    businessLogTerminalShowStatus(draft);
    return;
  }
  const follow = draft.options.some(row => row.key === 'follow' && row.value);
  const token = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const prefix = '__CDP_LOG_END_';
  const suffix = token + '__';
  const startPrefix = '__CDP_LOG_START_';
  const start = startPrefix + suffix;
  // Split the marker so the echoed command cannot be mistaken for completion.
  // A private OSC keeps the tracking markers out of the visible terminal buffer.
  const marker = "printf '\\n\\033]9271;%s%s\\007\\n' ";
  const finish = marker + businessLogShellQuote(prefix) + ' ' + businessLogShellQuote(suffix);
  const begin = marker + businessLogShellQuote(startPrefix) + ' ' + businessLogShellQuote(suffix);
  command = 'sh -c ' + businessLogShellQuote('trap ' + businessLogShellQuote(finish) + ' EXIT; ' + begin + '; ' + command);
  const output = page.dockerOutput = {draft, terminalCommand:true, token:prefix + suffix, start,
    buffer:'', started:false, count:0, startedAt:performance.now(), timer:null};
  if (follow) page.watch = page.dockerOutput;
  businessLogTerminalBoard(draft, {begin:true, state:follow ? '实时监听中' : '已发送至终端', docker:true,
    matched:0, time:'0.00', error:false});
  output.timer = setInterval(() => {
    if (page.dockerOutput === output) businessLogDockerBoardUpdate(output);
  }, 1000);
  try {
    const tab = page.tab;
    if (HAS_HTTP_BRIDGE) await monSendFast(tab.connId || tab.id, command + '\r', true);
    else monSimTermInput(tab.id, command + '\r');
    if (monTabs[monActiveTabId] === tab) monTermInst[tab.id]?.term.focus();
  } catch (error) {
    if (page.watch?.draft === draft) page.watch = null;
    clearInterval(output.timer);
    page.dockerOutput = null;
    draft.result = '发送失败 · ' + cdpShortErr(error);
    businessLogTerminalBoard(draft, {state:draft.result, error:true});
    businessLogTerminalShowStatus(draft);
    return;
  }
  if (page.dockerOutput !== output) return;
  draft.result = follow ? '已发送至 SSH 终端 · 实时输出中' : '已发送至 SSH 终端';
  businessLogTerminalShowStatus(draft);
  businessLogTerminalTools(draft);
}

function businessLogDockerBoardUpdate(output, state) {
  businessLogTerminalBoard(output.draft, {matched:output.count,
    time:((performance.now() - output.startedAt) / 1000).toFixed(2), ...(state ? {state} : {})});
}

function businessLogDockerTimer(page, enabled) {
  const output = page?.dockerOutput;
  if (!output) return;
  if (!enabled) {
    clearInterval(output.timer);
    output.timer = null;
  } else if (!output.timer) {
    output.timer = setInterval(() => {
      if (page.dockerOutput === output) businessLogDockerBoardUpdate(output);
    }, 1000);
  }
}

function businessLogTerminalOutput(tabId, payload) {
  const tab = monTabs[tabId] || Object.values(monTabs).find(item => item.connId === tabId);
  const page = tab && businessLogTerminalPages.get(tab);
  const watch = page?.dockerOutput;
  if (!watch?.terminalCommand) return payload;
  const lines = (watch.buffer + payload).split('\n');
  watch.buffer = (lines.pop() || '').slice(-65536);
  let done = false;
  for (const line of lines) {
    const plain = line.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '').trim()
      .replace(/^\x1b\]9271;([^\x07]+)\x07$/, '$1');
    if (plain === watch.start) { watch.started = true; continue; }
    if (watch.started && plain === watch.token) { done = true; break; }
    if (watch.started && plain) watch.count++;
  }
  // The per-query timer updates counters once a second, even for high-volume streams.
  // Apply level colors only to this terminal's Docker output.
  const palette = {ERROR:31,FATAL:31,WARN:33,WARNING:33,INFO:36,DEBUG:35,TRACE:90};
  const colored = payload.replace(/\b(ERROR|FATAL|WARN|WARNING|INFO|DEBUG|TRACE)\b/gi,
    level => '\x1b[' + palette[level.toUpperCase()] + 'm● ' + level + '\x1b[0m');
  if (done) {
    clearInterval(watch.timer);
    if (page.watch === watch) page.watch = null;
    page.dockerOutput = null;
    watch.draft.result = 'Docker 日志查询已结束';
    businessLogDockerBoardUpdate(watch, '已结束');
    if (businessLogTerminalView?.page === page) {
      businessLogTerminalShowStatus(watch.draft);
      businessLogTerminalTools(watch.draft);
    }
  }
  return colored;
}

function businessLogTerminalUserInput(tabId) {
  const tab = monTabs[tabId] || Object.values(monTabs).find(item => item.connId === tabId);
  const page = tab && businessLogTerminalPages.get(tab);
  if (!page?.dockerOutput) return;
  // Manual input takes ownership of the terminal. Never interrupt a later command.
  const draft = page.dockerOutput.draft;
  clearInterval(page.dockerOutput.timer);
  if (page.watch === page.dockerOutput) page.watch = null;
  page.dockerOutput = null;
  draft.result = '已交由终端手动控制';
  businessLogTerminalBoard(draft, {state:'手动控制'});
  if (businessLogTerminalView?.page === page) {
    businessLogTerminalShowStatus(draft);
    businessLogTerminalTools(draft);
  }
}

async function businessLogCopyCommand() {
  const command=businessLogCommand(businessLogTerminalView);
  if (!command) return;
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(command);
    else {
      const range=document.createRange(), selection=window.getSelection();
      range.selectNodeContents(businessLogTerminalField('command'));
      selection.removeAllRanges();selection.addRange(range);
      if (!document.execCommand('copy')) throw Error();
      selection.removeAllRanges();
    }
    toast('ok','命令已复制','');
  } catch (_) {toast('warn','复制失败','请选中命令手动复制');}
}

function businessLogTerminalTools(draft) {
  const read=businessLogTerminalField, {fileMode,filters:f,page}=draft;
  const legacy=!fileMode && !draft.catalog?.docker_targets;
  read('range-field').hidden=!fileMode;
  read('timeout-field').hidden=!fileMode;
  read('range').disabled=!fileMode || !!page.watch;
  read('date-fields').hidden=!fileMode || f.range!=='dates';
  read('custom').hidden=!fileMode || f.range!=='relative';
  read('amount').disabled=read('unit').disabled=read('custom').hidden;
  read('info').hidden=!fileMode;
  read('coverage').hidden=true;
  read('context').hidden=!fileMode && !legacy;
  for (const field of ['start-time','end-time']) read(field).disabled=read('date-fields').hidden;
  read('options').hidden=read('preview').hidden=fileMode;
  read('watch').parentElement && (read('watch').parentElement.hidden=!fileMode);
  if (fileMode) {
    // Required fields in a hidden Docker row must not block a local file query.
    const pairs=read('pairs');
    if (pairs._draft) {pairs.replaceChildren();pairs._draft=null;}
    businessLogCoverage(draft);
    return;
  }
  const keys=businessLogOptionKeys(draft);
  draft.options=draft.options.filter(r=>keys.includes(r.key));
  let follow=read('follow-toggle');
  if (!follow) {
    follow=document.createElement('button');
    follow.type='button';follow.id='mon-business-log-follow-toggle';
    follow.className='btn btn-g btn-xs log-follow-toggle';
    follow.textContent='-f 实时';follow.title='查询时持续读取新日志';
    follow.onclick=businessLogToggleFollow;
    read('add').before(follow);
  }
  follow.hidden=false;
  follow.textContent=draft.options.some(row=>row.key==='follow' && row.value===true)?'✓ -f 实时':'-f 实时';
  follow.disabled=!!page.watch || !f.service;
  follow.setAttribute('aria-pressed',String(draft.options.some(row=>row.key==='follow' && row.value===true)));
  const container=read('pairs');
  const sig=JSON.stringify([keys,draft.options.map(r=>r.key),!!page.watch]);
  read('add').disabled=!!page.watch || !keys.some(key=>key!=='follow' && !draft.options.some(row=>row.key===key)) || !f.service;
  if (container._draft!==draft || container.dataset.sig!==sig) {
    container._draft=draft;container.dataset.sig=sig;
    container.replaceChildren();
    for (const item of draft.options.filter(row=>row.key!=='follow')) {
      const line=document.createElement('div'),key=document.createElement('select');
      line.className='log-option-row';
      key.className='fs';key.setAttribute('aria-label','参数名');
      for (const k of keys) if (k!=='follow' && (k===item.key || !draft.options.some(r=>r.key===k))) key.add(new Option('--'+k,k));
      key.value=item.key;
      key.onchange=()=>{
        item.key=key.value;
        item.value=['since','until'].includes(item.key)?'':true;
        businessLogTerminalTools(draft);
      };
      const timed=['since','until'].includes(item.key);
      const value=document.createElement(timed?'input':'select');
      value.className=timed?'fi':'fs';
      value.setAttribute('aria-label','--'+item.key+' 参数值');
      if (timed) {value.placeholder='15m / 1h / 日期';value.maxLength=64;value.required=true;}
      else {value.add(new Option('开启','true'));value.add(new Option('关闭','false'));}
      value.value=String(item.value);
      value.oninput=()=>{item.value=timed?value.value.trim():value.value==='true';businessLogTerminalTools(draft);};
      const remove=document.createElement('button');
      remove.dataset.aclMenu='logs';remove.dataset.aclAction='read';
      remove.type='button';remove.className='btn btn-g btn-xs';remove.textContent='×';
      remove.setAttribute('aria-label','移除 --'+item.key);
      remove.onclick=()=>{draft.options.splice(draft.options.indexOf(item),1);businessLogTerminalTools(draft);};
      remove.disabled=key.disabled=value.disabled=!!page.watch;
      line.append(key,value,remove);container.append(line);
    }
  }
  try {
    const text=businessLogDockerTerminalCommand(draft);
    read('command').textContent=text||'请选择服务或容器';
    read('copy').disabled=!text;
  } catch(error) {read('command').textContent=error.message;read('copy').disabled=true;}
}

function businessLogTerminalSync() {
  const tab = monTabs[monActiveTabId];
  const page = businessLogTerminalPages.get(tab);
  const panel = businessLogTerminalField('panel');
  const divider = businessLogTerminalField('divider');
  const opener = businessLogTerminalField('open');
  const allowed = canAct('logs', 'read');
  const visible = allowed && !!page?.open && page.user === getActiveUserId();
  const previous = businessLogTerminalView?.page;
  businessLogRenderBoard(allowed && tab?.connected && page?.user === getActiveUserId() ? page : null);
  if (previous && previous !== page) businessLogDockerTimer(previous, false);
  if (page?.dockerOutput) businessLogDockerTimer(page, true);
  const visibilityChanged = panel.hidden !== !visible;
  if (businessLogTerminalDrag && (!visible || businessLogTerminalDrag.page !== page)) businessLogTerminalResizeStop();
  opener.hidden = !allowed || !tab?.connected;
  opener.setAttribute('aria-expanded', String(visible));
  panel.hidden = !visible;
  divider.hidden = !visible;
  if (visibilityChanged && tab) monQueueTermResize(tab.id, {delay: 35, forceRemote: false});
  if (!visible) {
    businessLogTerminalView = null;
    businessLogHistoryRender(null);
    businessLogTerminalScheduleRefresh();
    return;
  }
  const draft = page.drafts[page.fileMode ? 'file' : 'service'];
  if (businessLogTerminalView !== draft) {
    businessLogTerminalView = draft;
    businessLogHistoryPrune(page);
    businessLogHistoryRender(page);
    businessLogTerminalRenderWidth(page);
    const range = businessLogTerminalField('range');
    if (!range.options.length) {
      range.replaceChildren(...Array.from(businessLogElement('range').options, option => option.cloneNode(true)));
    }
    for (const field of ['keyword', 'mode', 'limit', 'timeout', 'range', 'amount', 'unit', 'start-time', 'end-time',
      'context-before', 'context-after']) {
      businessLogTerminalField(field).value = draft.filters[field] || (field === 'range' ? '1h' : '');
    }
    businessLogTerminalField('service-label').textContent = draft.fileMode ? '本机服务目录' : '本机服务或容器';
    businessLogTerminalField('host').textContent = tab.machine?.role || tab.label || tab.prompt || '';
    for (const mode of ['service', 'file']) {
      const button = businessLogTerminalField('mode-' + mode);
      const selected = (mode === 'file') === draft.fileMode;
      button.classList.toggle('on', selected);
      button.setAttribute('aria-pressed', String(selected));
    }
  }
  businessLogTerminalRenderCatalog(draft);
  businessLogTerminalTools(draft);
  businessLogTerminalShowStatus(draft);
  if (page.refreshOnConnect && tab.connected) {
    page.refreshOnConnect = false;
    void businessLogTerminalRefresh(draft);
  }
  businessLogTerminalScheduleRefresh();
}

function businessLogTerminalRenderWidth(page) {
  const panel = businessLogTerminalField('panel');
  if (page.widthRatio == null) panel.style.removeProperty('--mon-log-width');
  else panel.style.setProperty('--mon-log-width', (page.widthRatio * 100) + '%');
}

function businessLogTerminalResizeInfo(divider) {
  const workspace = divider.parentElement;
  if (!divider.offsetWidth) return null;
  const style = getComputedStyle(workspace);
  const available = workspace.clientWidth;
  const min = Number.parseFloat(style.getPropertyValue('--mon-log-min'));
  const max = available - divider.offsetWidth - Number.parseFloat(style.getPropertyValue('--mon-term-min'));
  if (max <= min) return null;
  return {available, min, max, width: businessLogTerminalField('panel').getBoundingClientRect().width};
}

function businessLogTerminalResizeAria(divider, info, width = info.width) {
  const percent = pixels => Math.round(100 * pixels / info.available);
  divider.setAttribute('aria-valuemin', String(percent(info.min)));
  divider.setAttribute('aria-valuemax', String(percent(info.max)));
  divider.setAttribute('aria-valuenow', String(percent(width)));
  divider.setAttribute('aria-valuetext', '日志面板宽度 ' + percent(width) + '%');
}

function businessLogTerminalResizeFocus() {
  const divider = businessLogTerminalField('divider');
  const info = businessLogTerminalResizeInfo(divider);
  if (info) businessLogTerminalResizeAria(divider, info);
}

function businessLogTerminalResizeApply(page, divider, info, requestedWidth) {
  const width = Math.max(info.min, Math.min(info.max, requestedWidth));
  page.widthRatio = width / info.available;
  businessLogTerminalRenderWidth(page);
  businessLogTerminalResizeAria(divider, info, width);
}

function businessLogTerminalResizeStart(event) {
  const page = businessLogTerminalView?.page;
  const divider = event.currentTarget;
  if (!page || event.button !== 0 || businessLogTerminalDrag) return;
  const info = businessLogTerminalResizeInfo(divider);
  if (!info) return;
  event.preventDefault();
  divider.setPointerCapture(event.pointerId);
  divider.classList.add('is-dragging');
  businessLogTerminalDrag = {page, divider, info, pointerId: event.pointerId, startX: event.clientX};
}

function businessLogTerminalResizeMove(event) {
  const drag = businessLogTerminalDrag;
  if (!drag || drag.pointerId !== event.pointerId || businessLogTerminalView?.page !== drag.page) return;
  businessLogTerminalResizeApply(drag.page, drag.divider, drag.info, drag.info.width + drag.startX - event.clientX);
}

function businessLogTerminalResizeStop() {
  const drag = businessLogTerminalDrag;
  if (!drag) return;
  businessLogTerminalDrag = null;
  drag.divider.classList.remove('is-dragging');
  if (drag.divider.hasPointerCapture(drag.pointerId)) drag.divider.releasePointerCapture(drag.pointerId);
  monQueueTermResize(drag.page.tab.id, {delay: 35, forceRemote: false});
}

function businessLogTerminalResizeKey(event) {
  const page = businessLogTerminalView?.page;
  if (!page || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const divider = event.currentTarget;
  const info = businessLogTerminalResizeInfo(divider);
  if (!info) return;
  event.preventDefault();
  const width = {ArrowLeft: info.width + 24, ArrowRight: info.width - 24, Home: info.min, End: info.max};
  businessLogTerminalResizeApply(page, divider, info, width[event.key]);
  monQueueTermResize(page.tab.id, {delay: 35, forceRemote: false});
}

function businessLogTerminalResizeDefault() {
  const page = businessLogTerminalView?.page;
  if (!page) return;
  page.widthRatio = null;
  businessLogTerminalRenderWidth(page);
  businessLogTerminalResizeFocus();
  monQueueTermResize(page.tab.id, {delay: 35, forceRemote: false});
}

function businessLogTerminalScheduleRefresh() {
  const draft = businessLogTerminalView;
  const active = draft && !draft.fileMode && draft.page.tab.connected && !document.hidden &&
    document.getElementById('page-monitor')?.classList.contains('active');
  if (active && businessLogTerminalPoll?.draft === draft) return;
  if (businessLogTerminalPoll) clearTimeout(businessLogTerminalPoll.timer);
  businessLogTerminalPoll = null;
  if (!active) return;
  const poll = {draft, timer: setTimeout(async () => {
    if (businessLogTerminalPoll !== poll) return;
    if (!draft.page.query && !draft.page.watch) await businessLogTerminalRefresh(draft);
    if (businessLogTerminalPoll === poll) {
      businessLogTerminalPoll = null;
      businessLogTerminalScheduleRefresh();
    }
  }, 10000)};
  businessLogTerminalPoll = poll;
}

document.addEventListener('visibilitychange', businessLogTerminalScheduleRefresh);

function businessLogTerminalShowStatus(draft) {
  const {page, filters} = draft;
  const connected = page.tab.connected;
  const canQuery = filters.service && (!draft.fileMode || filters.range!=='dates' || (filters.start && filters.end));
  const watching = page.watch?.draft === draft;
  const watch = businessLogTerminalField('watch');
  watch.checked = watching;
  watch.disabled = !connected || !!page.query || (!watching && !filters.service);
  for (const field of ['keyword', 'mode', 'limit', 'context-before', 'context-after']) {
    businessLogTerminalField(field).disabled = watching ||
      (field.startsWith('context-') && businessLogTerminalField('context').hidden);
  }
  businessLogTerminalField('service').disabled = watching || !connected ||
    !(draft.catalog?.services.length || draft.catalog?.containers.length);
  const run = businessLogTerminalField('run');
  const dockerFollow = !draft.fileMode &&
    draft.options.some(row => row.key === 'follow' && row.value === true);
  businessLogTerminalField('stop-watch').hidden = !(watching && dockerFollow);
  run.textContent = dockerFollow ? '开始监听' : '在终端查询';
  run.disabled = !connected || !canQuery || !!page.query || watching || !!page.dockerOutput;
  run.hidden = !!page.query || (watching && dockerFollow);
  businessLogTerminalField('query-controls').hidden = !page.query;
  businessLogTerminalField('download-current').disabled = !draft.downloadResult?.lines.length;
  businessLogTerminalField('download-all').disabled = run.disabled;
  businessLogTerminalField('timeout').disabled = !!page.query?.exportAll;
  const refresh = businessLogTerminalField('refresh');
  refresh.disabled = !connected || !!draft.refresh;
  refresh.setAttribute('aria-busy', String(!!draft.refresh));
  const catalogMessage = !connected ? (page.tab.connStatus === 'connecting' ? '正在连接 SSH…' : 'SSH 已断开') :
    draft.refreshError || [draft.notice, ...(draft.catalog?.notes || [])].filter(Boolean).join(' · ') ||
    (!draft.catalog && draft.refresh ? '正在读取列表…' : '');
  const queryMessage = page.query ? page.query.progress || (page.query.exportAll ? '正在准备下载…' : '查询结果将输出到此终端') : draft.result;
  for (const [id, message] of [['catalog-status', catalogMessage], ['status', queryMessage]]) {
    const target = businessLogTerminalField(id);
    if (target.textContent !== message) target.textContent = message;
  }
}

function businessLogTerminalRemember(event) {
  const draft = businessLogTerminalView;
  if (!draft || !businessLogTerminalIsLive(draft.page)) return;
  const field = event.target.id.replace(/^mon-business-log-/, '');
  if (!Object.hasOwn(draft.filters, field)) return;
  const filters = draft.filters;
  filters[field] = event.target.value;
  if (field === 'service') {
    draft.coverage=false;
    const first = draft.catalog?.dates?.[filters.service]?.[0] || '';
    if (draft.fileMode) filters.start = filters.end = first;
    draft.notice = '';
  } else if (field === 'start' || field === 'end') {
    if(draft.fileMode){filters.range='dates';businessLogTerminalField('range').value='dates';}
    if (field === 'start' && (!filters.end || filters.end < filters.start)) filters.end = filters.start;
    if (filters.start && filters.end) draft.notice = '';
  }
  draft.result = '';
  if (['service', 'start', 'end', 'range'].includes(field)) businessLogTerminalSync();
  else { businessLogTerminalShowStatus(draft); businessLogTerminalTools(draft); }
}

function businessLogTerminalClose() {
  const page = businessLogTerminalView?.page;
  if (page) page.open = false;
  businessLogTerminalSync();
  if (page?.tab.connected) businessLogTerminalField('open').focus({preventScroll: true});
}

function businessLogTerminalToggle() {
  if (businessLogTerminalView) businessLogTerminalClose();
  else businessLogTerminalOpen(businessLogTerminalPages.has(monTabs[monActiveTabId]) ? undefined : true);
}

function businessLogTerminalForget(tab) {
  const page = businessLogTerminalPages.get(tab);
  businessLogTerminalStopQuery(page, false);
  businessLogTerminalStopWatch(page);
  clearInterval(page?.dockerOutput?.timer);
  if (page) page.dockerOutput = null;
  clearTimeout(page?.historyTimer);
  businessLogTerminalPages.delete(tab);
  if (businessLogTerminalView?.page.tab === tab) {
    businessLogTerminalView = null;
    businessLogHistoryRender(null);
  }
}

function businessLogTerminalReset() {
  for (const tab of Object.values(monTabs)) {
    const page = businessLogTerminalPages.get(tab);
    businessLogTerminalStopQuery(page, false);
    businessLogTerminalStopWatch(page);
    clearInterval(page?.dockerOutput?.timer);
    if (page) page.dockerOutput = null;
    clearTimeout(page?.historyTimer);
  }
  businessLogTerminalPages = new WeakMap();
  businessLogTerminalView = null;
  businessLogTerminalField('form').reset();
  for(const id of ['coverage','pairs','command']){
    const el=businessLogTerminalField(id);
    el.replaceChildren();el._draft=null;delete el.dataset.key;
  }
  for (const name of ['service', 'start', 'end']) {
    const field = businessLogTerminalField(name);
    field.replaceChildren();
    delete field.dataset.catalogKey;
  }
  businessLogTerminalSync();
}

function businessLogTerminalDisconnected(tab) {
  const page = businessLogTerminalPages.get(tab);
  if (!page) return;
  businessLogTerminalStopWatch(page);
  clearInterval(page.dockerOutput?.timer);
  page.dockerOutput = null;
  businessLogTerminalStopQuery(page, false);
  page.refreshOnConnect = true;
  for (const draft of Object.values(page.drafts)) {
    draft.refresh = null;
    draft.refreshError = '';
    draft.result = '';
  }
}

function businessLogTerminalOpen(fileMode) {
  const tab = monTabs[monActiveTabId];
  let page = businessLogTerminalPages.get(tab);
  const user = getActiveUserId();
  if (!canAct('logs', 'read') || (!tab?.connected && !(page?.open && page.user === user))) {
    toast('warn', '请先连接 SSH 并确认日志查看权限', '');
    return;
  }
  if (!page || page.user !== user) {
    page = {tab, user, open: false, fileMode: false, drafts: {}, query: null, refreshOnConnect: false};
    page.drafts.service = businessLogTerminalNewDraft(page, false);
    page.drafts.file = businessLogTerminalNewDraft(page, true);
    businessLogTerminalPages.set(tab, page);
  }
  if (typeof fileMode === 'boolean' && page.fileMode !== fileMode) {
    businessLogTerminalStopWatch(page, '已切换日志来源，监听已停止');
    page.fileMode = fileMode;
  }
  page.open = true;
  businessLogTerminalSync();
  void businessLogTerminalRefresh();
}

async function businessLogTerminalRefresh(draft = businessLogTerminalView) {
  if (!draft || draft.refresh) return;
  const {page, fileMode, filters} = draft;
  const {tab, user} = page;
  if (!tab.connected || !businessLogTerminalIsLive(page)) return;
  const request = {};
  draft.refresh = request;
  if (businessLogTerminalView === draft) businessLogTerminalShowStatus(draft);
  const current = () => draft.refresh === request && tab.connected && businessLogTerminalIsLive(page);
  try {
    const data = await cdpApiCall('get_terminal_business_log_services', tab.connId || tab.id, user,
      ...(fileMode ? [true] : []));
    if (!current()) return;
    if (!data?.ok) throw new Error(data?.error || '读取列表失败');
    draft.refreshError = '';

    const previous = draft.catalog;
    const targets = !fileMode && Array.isArray(data.docker_targets) ? data.docker_targets : null;
    let services = [...new Set(targets ? targets.filter(t=>t.source==='swarm').map(t=>t.name) : data.services || [])];
    const containers = fileMode ? [] : [...new Set(targets ? targets.filter(t=>t.source==='docker').map(t=>t.name) : data.containers || [])];
    const notes = fileMode ? [...(data.timed_out ? ['目录扫描未完成'] : []), ...(data.issues || [])] : [];
    const dates = {...(data.dates || {})};
    if (fileMode && previous && notes.length) {
      services = [...new Set([...previous.services, ...services])].sort();
      for (const service of services) {
        dates[service] = [...new Set([...(previous.dates[service] || []), ...(dates[service] || [])])];
      }
    }
    for (const service of Object.keys(dates)) dates[service] = [...dates[service]].sort().reverse();
    draft.catalog = {services, containers, dates, notes, root: data.root || '',
      roots: {...(notes.length ? previous?.roots : {}), ...data.roots},
      labels: {...(notes.length ? previous?.labels : {}), ...data.labels}, docker_targets:targets,
      running: targets ? targets.filter(t=>t.running && t.source==='docker').map(t=>t.name) : data.running,
      historical: data.historical};

    const options = [...services, ...containers.map(name => 'docker:' + name)];
    if (filters.service && !options.includes(filters.service)) {
      if (page.watch?.draft === draft) businessLogTerminalStopWatch(page, '所选服务已移除，监听已停止');
      filters.service = '';
      if (fileMode) filters.start = filters.end = '';
      draft.notice = '所选服务已不在列表，请重新选择';
    } else if (!previous && !filters.service && options.length === 1) {
      filters.service = options[0];
      if (fileMode) filters.start = filters.end = dates[filters.service]?.[0] || '';
    } else if (fileMode && filters.service) {
      const available = dates[filters.service] || [];
      if ((filters.start && !available.includes(filters.start)) || (filters.end && !available.includes(filters.end))) {
        if (!available.includes(filters.start)) filters.start = '';
        if (!available.includes(filters.end)) filters.end = '';
        draft.notice = '所选日期已不可用，请重新选择';
      }
    }
  } catch (error) {
    if (current()) {
      draft.refreshError = (draft.catalog ? '刷新失败，已保留上次列表 · ' : '读取失败 · ') + cdpShortErr(error);
    }
  } finally {
    if (draft.refresh === request) {
      draft.refresh = null;
      if (businessLogTerminalView === draft) businessLogTerminalSync();
    }
  }
}

// Only the retention preference is stored. Log text belongs to its SSH tab.
const businessLogRetentionPrefs = new Map();
function businessLogRetention(user) {
  if (!businessLogRetentionPrefs.has(user)) {
    let minutes = 0;
    try { minutes = Number(localStorage.getItem('cdp.logRetention.' + user)); } catch {}
    businessLogRetentionPrefs.set(user, Number.isSafeInteger(minutes) && minutes > 0 && minutes <= 43200 ? minutes : 1440);
  }
  return businessLogRetentionPrefs.get(user);
}

function businessLogHistoryPrune(page) {
  clearTimeout(page.historyTimer);
  const lifetime = businessLogRetention(page.user) * 60000;
  const now = Date.now();
  page.history = (page.history || []).filter(row => row.created + lifetime > now);
  if (page.history.length) {
    const delay = page.history[page.history.length - 1].created + lifetime - now;
    page.historyTimer = setTimeout(() => {
      if (businessLogTerminalPages.get(page.tab) !== page) return;
      businessLogHistoryPrune(page);
      if (businessLogTerminalView?.page === page) businessLogHistoryRender(page);
    }, Math.min(delay, 2147483647));
  }
}

function businessLogHistorySave(event) {
  event.preventDefault();
  const page = businessLogTerminalView?.page;
  if (!page || !businessLogTerminalIsLive(page)) return;
  const read = businessLogTerminalField;
  const amount = Number(read('retention').value), unit = Number(read('unit-history').value);
  const minutes = amount * unit;
  if (![1,60,1440].includes(unit) || !Number.isInteger(amount) || amount < 1 || minutes > 43200) {
    read('history-note').textContent = '请输入正整数，保留时间最长为 30 天。';
    return;
  }
  businessLogRetentionPrefs.set(page.user, minutes);
  let message = '已保存';
  try { localStorage.setItem('cdp.logRetention.' + page.user, String(minutes)); }
  catch { message = '已应用，浏览器未允许保存偏好'; }
  for (const tab of Object.values(monTabs)) {
    const other = businessLogTerminalPages.get(tab);
    if (other?.user === page.user) businessLogHistoryPrune(other);
  }
  businessLogHistoryRender(page);
  read('history-note').textContent = message + ' · 从查询结束时起算，到期自动移除。';
}

function businessLogHistoryOpen() {
  const page = businessLogTerminalView?.page;
  if (!page || !businessLogTerminalIsLive(page) || !canAct('logs','read')) return;
  const read = businessLogTerminalField;
  const minutes = businessLogRetention(page.user);
  const unit = minutes % 1440 === 0 ? 1440 : minutes % 60 === 0 ? 60 : 1;
  read('retention').value = String(minutes / unit);
  read('unit-history').value = String(unit);
  read('history-note').textContent = '从查询结束时起算，最长 30 天。缩短时间会立即移除已过期记录。';
  businessLogHistoryPrune(page);
  const dialog = read('history');
  dialog._page = page;
  if (!dialog.open) dialog.showModal();
  businessLogHistoryRender(page);
}

function businessLogConsoleWrap(button) {
  const enabled = businessLogTerminalField('history-text').classList.toggle('wrap');
  button.setAttribute('aria-pressed', String(enabled));
}

function businessLogConsoleExpand(expanded) {
  const read = businessLogTerminalField;
  const dialog = read('history'), button = read('console-expand');
  const active = dialog.classList.toggle('expanded', expanded ?? !dialog.classList.contains('expanded'));
  button.textContent = active ? '还原' : '放大';
  button.setAttribute('aria-pressed', String(active));
}

async function businessLogConsoleCopy(button) {
  const read = businessLogTerminalField, item = read('history')._item;
  if (!item?.text) return;
  let result = '已复制';
  try {
    await navigator.clipboard.writeText(item.text.replace(/\x1b\[[0-9;]*m/g, ''));
  } catch {
    result = '复制失败，请手动选择';
  }
  if (read('history')._item !== item) return;
  button.textContent = result;
  clearTimeout(button._reset);
  button._reset = setTimeout(() => { button.textContent = '复制全文'; }, 1800);
}

// Index offsets only. A large result never needs a second full-size string or DOM tree.
function businessLogConsoleOffsets(text) {
  const offsets = [0], size = 128 * 1024;
  let start = 0;
  while (start + size < text.length) {
    const middle = start + size / 2;
    let end = middle + text.slice(middle, start + size).lastIndexOf('\n') + 1;
    if (end === middle) {
      end = start + size;
      if (/[\uDC00-\uDFFF]/.test(text[end])) end--;
      const escape = end - 12 + text.slice(end - 12, end).lastIndexOf('\x1b');
      if (escape >= end - 12 && !text.slice(escape, end).includes('m')) end = escape;
    }
    offsets.push(end);
    start = end;
  }
  return offsets;
}

function businessLogConsolePage(direction) {
  const read = businessLogTerminalField, dialog = read('history');
  const item = dialog._item, view = read('history-text');
  const offsets = dialog._offsets || [0], last = offsets.length - 1;
  const index = direction === 'last' ? last : direction === 'first' ? 0 :
    Math.max(0, Math.min(last, (dialog._index || 0) + direction));
  dialog._index = index;
  const text = item?.text || '';
  const block = text.slice(offsets[index], offsets[index + 1]);
  read('console-title').textContent = item?.title || '日志预览';
  read('console-copy').disabled = !text;
  read('console-copy').textContent = '复制全文';
  read('console-prev').hidden = read('console-next').hidden = !last;
  read('console-prev').disabled = !index;
  read('console-next').disabled = index === last;
  read('console-status').textContent = '只读' + (last ? ' · 第 ' + (index + 1) + ' / ' + offsets.length + ' 段' : '');
  if (!block || !document.createDocumentFragment) {
    view.textContent = !item ? '' : !text ? '此记录的正文缓存已释放' : block.replace(/\x1b\[[0-9;]*m/g, '');
  } else {
    const fragment = document.createDocumentFragment();
    const tokens = /\x1b\[[0-9;]*m|\b(?:ERROR|FATAL|WARN(?:ING)?|INFO)\b|^─[─ ]*|^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?/gim;
    const prefix = text.slice(Math.max(0, offsets[index] - 550), offsets[index]);
    let from = 0, count = 0;
    let highlight = prefix.lastIndexOf('\x1b[1;30;103m') > prefix.lastIndexOf('\x1b[0m');
    const append = (value, style) => {
      if (!value) return;
      if (!highlight && !style) return fragment.append(value);
      const node = document.createElement(highlight ? 'mark' : 'span');
      node.className = style || '';
      node.textContent = value;
      fragment.append(node);
    };
    for (const match of block.matchAll(tokens)) {
      append(block.slice(from, match.index));
      const token = match[0];
      if (token.startsWith('\x1b')) highlight = token === '\x1b[1;30;103m';
      else append(token, /^(error|fatal)$/i.test(token) ? 'level-error' : /^warn/i.test(token) ? 'level-warn' :
        /^info$/i.test(token) ? 'level-info' : 'log-meta');
      from = match.index + token.length;
      if (++count >= 4000) break;
    }
    append(block.slice(from).replace(/\x1b\[[0-9;]*m/g, ''));
    view.replaceChildren(fragment);
  }
  view.scrollLeft = 0;
  view.scrollTop = direction === 'last' ? view.scrollHeight : 0;
}

function businessLogHistoryClosed() {
  const dialog = businessLogTerminalField('history');
  if (dialog.open) return;
  dialog._page = dialog._item = dialog._offsets = null;
  businessLogConsoleExpand(false);
  businessLogTerminalField('console-title').textContent = '日志预览';
  businessLogTerminalField('history-list').replaceChildren();
  businessLogTerminalField('history-text').textContent = '';
}

function businessLogHistoryReplay() {
  const dialog = businessLogTerminalField('history');
  const page = dialog._page, item = dialog._item;
  if (!dialog.open || !page || page !== businessLogTerminalView?.page || page.query || page.watch ||
      !businessLogTerminalIsLive(page) || !canAct('logs','read')) return;
  businessLogHistoryPrune(page);
  if (!item?.text || !page.history.includes(item)) return businessLogHistoryRender(page);
  page.logBoard = item.board;
  businessLogRenderBoard(page);
  businessLogWriteResult(page, '\x1b[2J\x1b[3J\x1b[H' + item.text, true);
  dialog.close();
}

function businessLogHistoryRender(page) {
  const read = businessLogTerminalField, dialog = read('history');
  const history = page?.history || [];
  read('history-count').textContent = String(history.length);
  if (!dialog.open) return;
  if (!page || dialog._page !== page) {
    dialog.close();
    businessLogHistoryClosed();
    return;
  }
  const list = read('history-list'), preview = read('history-text');
  list.replaceChildren();
  if (!history.length) list.textContent = '本标签页暂无查询记录';
  const selected = history.includes(dialog._item) ? dialog._item : history[0];
  if (dialog._item !== selected || !dialog._offsets || dialog._length !== selected?.text.length) {
    dialog._item = selected;
    dialog._length = selected?.text.length;
    dialog._offsets = businessLogConsoleOffsets(selected?.text || '');
    businessLogConsolePage('first');
  }
  read('replay').disabled = !!(page.query || page.watch || !selected?.text);
  for (const item of history) {
    const button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('aria-pressed', String(item === selected));
    const label = document.createElement('span'), detail = document.createElement('span');
    label.textContent = item.title;
    const keywords = document.createElement('span');
    keywords.className = 'log-history-keywords';
    keywords.textContent = '关键词  ' + (item.keywords || '未筛选');
    detail.textContent = item.summary + (item.text ? '' : ' · 缓存已释放');
    button.title = [label, keywords, detail].map(el => el.textContent).join('\n');
    button.append(label, keywords, detail);
    button.onclick = () => {
      dialog._item = item;
      dialog._offsets = null;
      businessLogHistoryRender(page);
      preview.scrollTop = 0;
      list.querySelector?.('[aria-pressed=true]')?.focus({preventScroll:true});
    };
    list.append(button);
  }
}

function businessLogRecord(state, text, summary) {
  const page = state.draft.page;
  if (!state.hasLogs) {
    // Re-enable replay even when this query produced no history entry.
    if (businessLogTerminalView?.page === page) businessLogHistoryRender(page);
    return;
  }
  const history = page.history ||= [];
  history.unshift({board:{...state.draft.board}, title:state.title, keywords:state.keywords, text, summary, created:Date.now()});
  history.length = Math.min(30, history.length);
  let remaining = 8 * 1024 * 1024;
  for (const row of history) {
    if (row.text.length > remaining) row.text = '';
    remaining -= row.text.length;
  }
  businessLogHistoryPrune(page);
  if (businessLogTerminalView?.page === page) businessLogHistoryRender(page);
}

// Style only the terminal write. Keep downloads and cached results independent of the active theme.
function businessLogTerminalStyle(text) {
  const bg = typeof monGetConsoleTheme === 'function' ? monGetConsoleTheme().background : '#0d1117';
  const rgb = /^#([0-9a-f]{6})$/i.exec(bg)?.[1];
  const light = rgb && [0, 2, 4].reduce((sum, n, i) =>
    sum + parseInt(rgb.slice(n, n + 2), 16) * [0.299, 0.587, 0.114][i], 0) > 150;
  const palette = light ?
    {meta:'82;103;127', info:'0;90;157', warn:'145;78;0', error:'182;36;41', debug:'117;60;158', success:'0;107;82'} :
    {meta:'135;162;185', info:'115;204;255', warn:'255;204;120', error:'255;145;138', debug:'202;158;255', success:'102;223;188'};
  const paint = (value, color) => '\x1b[38;2;' + palette[color] + 'm' + value + '\x1b[0m';
  // Preserve generated keyword highlights as a single token, including matches on level names.
  return text.replace(/\x1b\[1;30;103m[^\x1b]*\x1b\[0m|^─[─ 查询结束]*|^(?:查询结果|关键词 ·|正在查询(?:本地|Docker)日志|日志目录|日志来源|文件日志|业务日志|Docker 日志|全部匹配|任意匹配|读取异常|查询失败|查询已停止|未找到所选服务目录|本次查询条数[^\r\n\x1b]*|监听 · 已输出[^\r\n\x1b]*)|\b(?:ERROR|FATAL|WARN(?:ING)?|INFO|DEBUG|TRACE)\b|\b\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:\d\d)?/gim, token => {
    if (token.startsWith('\x1b')) return token.replace('\x1b[1;30;103m', '\x1b[1;38;2;41;29;5;48;2;255;218;120m');
    if (/^(ERROR|FATAL)$/i.test(token)) return paint(token + ' ●', 'error');
    if (/^(WARN|WARNING)$/i.test(token)) return paint(token + ' ●', 'warn');
    if (/^(DEBUG|TRACE)$/i.test(token)) return paint(token + ' ●', 'debug');
    if (/^INFO$/i.test(token)) return paint(token + ' ●', 'info');
    if (/^(读取异常|查询失败)/i.test(token)) return paint(token, 'error');
    if (/^(查询已停止|未找到)/i.test(token) || token.includes('非完整总数')) return paint(token, 'warn');
    if (/^(本次查询条数|监听 · 已输出|查询结果|正在查询)/.test(token)) return paint(token, 'success');
    return paint(token, /^(INFO|日志|文件日志|业务日志|Docker|全部匹配|任意匹配)/i.test(token) ? 'info' : 'meta');
  });
}

function businessLogWriteResult(page, text, top = false) {
  const id = page.tab.id;
  text = businessLogTerminalStyle(text);
  const term = typeof monTermInst !== 'undefined' && monTermInst[id]?.term;
  if (!term) return monTermWrite(id, text);
  // xterm parses asynchronously. Scroll only after the final queued write.
  term.write(text, () => top ? term.scrollToTop() : term.scrollToBottom());
}

function businessLogStartResult(state, service) {
  const {draft} = state;
  state.title = [new Date().toLocaleTimeString('zh-CN', {hour12:false}),
    draft.fileMode ? '本地' : 'Docker', service].join(' · ');
  state.keywords = state.filters.keywords.join(' · ');
  state.hasLogs = false;
  state.startedAt = performance.now();
  state.output = '';
  draft.downloadResult = null;
  businessLogHistoryRender(draft.page);
  if (typeof monClrActive === 'function') monClrActive(true);
}

function businessLogElapsed(state) {
  return ((performance.now() - state.startedAt) / 1000).toFixed(2) + ' 秒';
}

function businessLogFinish(request, summary) {
  const footer = summary + ' · 耗时 ' + businessLogElapsed(request);
  businessLogRecord(request, request.output, footer);
}

function businessLogTerminalText(data, live = false) {
  const safe = value => String(value ?? '')
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, '')
    .replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, '');
  const highlight = text => '\x1b[1;30;103m' + text + '\x1b[0m';
  const words = (data.keywords || []).map(safe).filter(Boolean);
  const pattern = words.length ? new RegExp([...words].sort((a, b) => b.length - a.length)
    .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'giu') : null;
  const entries = data.entries.map(row => {
    const text = safe(row.text);
    return pattern ? text.replace(pattern, highlight) : text;
  }).filter(text => live || text.length);
  return entries.length ? entries.join('\n').replace(/\n/g, '\r\n') + '\r\n' : '';
}

function businessLogTerminalDownload(service, lines, suffix) {
  const name = service.replace(/[^a-zA-Z0-9_.-]/g, '_');
  const date = new Date().toISOString().slice(0, 19).replace(/:/g, '-');
  const text = lines.join('\n').replace(/\r?\n/g, '\r\n') + '\r\n';
  dlFile(text, `${name}-${date}-${suffix}.log`, 'text/plain;charset=utf-8');
}

function businessLogTerminalDownloadCurrent() {
  const result = businessLogTerminalView?.downloadResult;
  if (result?.lines.length) businessLogTerminalDownload(result.service, result.lines, '当前结果');
}

function businessLogTerminalStopWatch(page, message = '') {
  const state = page?.watch;
  if (!state) return;
  if (state.terminalCommand) {
    page.watch = null;
    clearInterval(page.dockerOutput?.timer);
    businessLogDockerBoardUpdate(state, '已停止');
    page.dockerOutput = null;
    const tab = page.tab;
    if (tab.connected) {
      if (HAS_HTTP_BRIDGE) monSendFast(tab.connId || tab.id, '\x03').catch(() => {});
      else monSimTermInput(tab.id, '\x03');
    }
    state.draft.result = message || '已发送中断信号';
    if (businessLogTerminalView?.page === page) {
      businessLogTerminalShowStatus(state.draft);
      businessLogTerminalTools(state.draft);
    }
    return;
  }
  clearTimeout(state.timer);
  page.watch = null;
  const lines = state.draft.downloadResult?.lines || [];
  const summary = '监听 · 已输出 ' + state.count + ' 条 · 保留 ' + lines.length + ' 条 · 耗时 ' + businessLogElapsed(state);
  const text = businessLogTerminalText({entries:lines.map(text => ({text})), keywords:state.filters.keywords}, true);
  state.hasLogs = !!text.trim();
  businessLogTerminalBoard(state.draft, {state:'已停止', matched:state.count, time:businessLogElapsed(state).replace(' 秒','')});
  businessLogRecord(state, text, summary);
  if (message) state.draft.result = message;
  if (businessLogTerminalView?.page === page) {businessLogTerminalShowStatus(businessLogTerminalView);businessLogTerminalTools(businessLogTerminalView);}
}

function businessLogTerminalQueryFilters() {
  const read = businessLogTerminalField;
  const keyword = read('keyword').value;
  if (businessLogTerminalView?.catalog?.docker_targets) return {filters:businessLogFilters({value:keyword},read('mode')),context:[0,0]};
  const option = keyword.match(/^\s*-C\s*(\d+)(?=\s|$)|(?:^|\s)-C\s*(\d+)\s*$/);
  const context = option ? Array(2).fill(Number(option[1] ?? option[2])) :
    ['context-before', 'context-after'].map(field => Number(read(field).value));
  if (context.some(lines => !Number.isInteger(lines) || lines < 0 || lines > 50)) throw new Error('前后文分别支持 0–50 行');
  const value = option ? keyword.slice(0, option.index) + ' ' + keyword.slice(option.index + option[0].length) : keyword;
  return {filters: businessLogFilters({value}, read('mode')), context};
}

function businessLogTerminalWatchToggle(checked) {
  const draft = businessLogTerminalView;
  const page = draft?.page;
  if (!page || !businessLogTerminalIsLive(page)) return;
  if (!checked) {
    businessLogTerminalStopWatch(page, '已停止监听');
    return;
  }
  const selected = draft.filters.service;
  if (!selected || !page.tab.connected || page.query || page.watch) {
    businessLogTerminalShowStatus(draft);
    return;
  }
  let filters;
  try {
    ({filters} = businessLogTerminalQueryFilters());
  } catch (error) {
    draft.result = error.message;
    businessLogTerminalShowStatus(draft);
    return;
  }
  const docker = !draft.fileMode && selected.startsWith('docker:');
  const service = docker ? selected.slice('docker:'.length) : selected;
  if (!draft.fileMode && draft.filters.range === 'custom') {
    draft.result = '实时跟踪请选择相对时间范围';
    businessLogTerminalShowStatus(draft);
    return;
  }
  const state = {draft, service, source: docker ? 'docker' : 'swarm', filters,
    range: draft.fileMode ? '24h' : draft.catalog?.docker_targets ? businessLogDockerArgs(draft) : draft.filters.range,
    limit: Number(draft.filters.limit), positions: null, count: 0, failures: 0, timer: 0};
  page.watch = state;
  businessLogTerminalBoard(draft, {begin:true, state:'实时监听中', matched:0, time:'0.00', error:false});
  businessLogStartResult(state, service);
  businessLogTerminalTools(draft);
  draft.downloadResult = {service, lines: []};
  draft.result = '正在定位新日志…';
  businessLogTerminalShowStatus(draft);
  void businessLogTerminalWatchPoll(state);
}

async function businessLogTerminalWatchPoll(state) {
  const {draft} = state;
  const {page, fileMode} = draft;
  const {tab, user} = page;
  const current = () => page.watch === state && tab.connected && businessLogTerminalIsLive(page);
  if (!current()) return;
  let delay = 2000;
  try {
    const initial = state.positions == null;
    const data = await cdpApiCall('query_terminal_business_logs', tab.connId || tab.id, state.service, state.range,
      state.filters, user, state.limit, null, state.source, {file_mode: fileMode, positions: state.positions, tail: initial});
    if (!current()) return;
    if (!data?.ok) throw new Error(data?.error || '读取日志失败');
    businessLogTerminalBoard(draft, {state:'实时监听中', matched:state.count + data.entries.length,
      bytes:data.scope_bytes, files:data.scope_files, time:businessLogElapsed(state).replace(' 秒',''), error:false});
    const issue = (data.errors || [])[0] || (data.timed_out ? '本轮读取达到时限' : '');
    if (issue && !Object.keys(data.positions || {}).length && !data.entries.length) throw new Error(issue);
    state.positions = issue ? {...state.positions, ...data.positions} : data.positions;
    state.failures = 0;
    if (data.entries.length) {
      monTermWrite(tab.id, (state.count ? '' : '\r\n') + businessLogTerminalStyle(businessLogTerminalText(data, true)));
      state.count += data.entries.length;
      const lines = draft.downloadResult.lines.concat(data.entries.map(row => row.text)).slice(-state.limit);
      let size = 0, first = lines.length;
      while (first && (size += lines[first - 1].length) <= 6 * 1024 * 1024) first--;
      draft.downloadResult.lines = lines.slice(first);
    }
    const limited = data.truncated || data.output_limited || (!initial && data.matched > data.entries.length);
    draft.result = (state.count ? '监听中 · 已输出 ' + state.count + ' 条' : '监听中 · 等待新日志') +
      (issue ? ' · ' + issue : data.watch_more ? ' · 正在继续读取' : limited ? ' · 本轮仅返回部分日志' : '');
    if (data.watch_more) delay = 500;
  } catch (error) {
    if (!current()) return;
    const message = cdpShortErr(error).replace(/[\x00-\x1f\x7f-\x9f]/g, ' ');
    state.failures++;
    if (state.range?.docker_options) {
      // Keep the last successful cursor during temporary Docker/SSH errors.
      delay = Math.min(30000, 2000 * 2 ** Math.min(state.failures - 1, 4));
    } else if (state.failures >= 3) {
      businessLogTerminalStopWatch(page, '监听已暂停 · ' + message);
      return;
    }
    draft.result = '监听重试中 · ' + delay / 1000 + ' 秒后重试 · ' + message;
  }
  if (businessLogTerminalView === draft) businessLogTerminalShowStatus(draft);
  if (current()) state.timer = setTimeout(() => businessLogTerminalWatchPoll(state), delay);
}

function businessLogTerminalStopQuery(page = businessLogTerminalView?.page, announce = true) {
  const request = page?.query;
  if (!request) return;
  page.query = null;
  clearInterval(request.timer);
  clearTimeout(request.paintTimer);
  request.paint?.();
  request.controller.abort();
  businessLogTerminalBoard(request.draft, {state:'查询已停止',
    time:((performance.now() - request.startedAt) / 1000).toFixed(2)});
  if (!announce) { if (businessLogTerminalView?.page === page) businessLogHistoryRender(page); return; }
  request.draft.result = request.exportAll ? '下载已停止' : '查询已停止';
  if (!request.exportAll) businessLogFinish(request, '查询已停止');
  else if (businessLogTerminalView?.page === page) businessLogHistoryRender(page);
  if (businessLogTerminalView?.page === page) businessLogTerminalShowStatus(businessLogTerminalView);
}

async function businessLogTerminalRun(event, exportAll = false) {
  event.preventDefault();
  const draft = businessLogTerminalView;
  if (!draft || !businessLogTerminalIsLive(draft.page)) return;
  const {page, fileMode} = draft;
  const {tab, user} = page;
  if (!tab.connected || page.query || page.watch) return;
  const selected = businessLogTerminalField('service').value;
  if (!selected) return;
  const source = !fileMode && selected.startsWith('docker:') ? 'docker' : 'swarm';
  const service = source === 'docker' ? selected.slice('docker:'.length) : selected;
  let range = '', fileRange = null;
  const limit = Number(businessLogTerminalField('limit').value);
  let filters, context;
  let downloadTimeout;
  try {
    if (fileMode && exportAll) {
      const value = businessLogTerminalField('timeout').value.trim() || '300';
      if (!/^\d+$/.test(value) || Number(value) < 1 || Number(value) > 3600)
        throw new Error('下载超时请输入 1–3600 之间的整数秒');
      downloadTimeout = Number(value);
    }
    if (fileMode && draft.filters.range!=='dates') {
      fileRange=businessLogRecent(draft.filters);
    } else if (fileMode) {
      const first = businessLogTerminalField('start').value, last = businessLogTerminalField('end').value;
      if (!first || !last) throw new Error('请选择已有的起止日期');
      fileRange = businessLogFileWindow(first, last, businessLogTerminalField('start-time').value,
        businessLogTerminalField('end-time').value);
    } else {
      range = draft.catalog?.docker_targets ? businessLogDockerArgs(draft) : businessLogRange(businessLogTerminalField);
      if (!exportAll && range.docker_options?.some(r=>r.key==='follow' && r.value)) {
        businessLogTerminalWatchToggle(true);
        return;
      }
    }
    ({filters, context} = businessLogTerminalQueryFilters());
  } catch (error) {
    draft.result = error.message;
    businessLogTerminalShowStatus(draft);
    return;
  }
  const id = tab.id;
  const request = {draft, filters, exportAll, controller: new AbortController(), startedAt: performance.now(), timer: null};
  const current = () => page.query === request && tab.connected && businessLogTerminalIsLive(page);
  page.query = request;
  businessLogTerminalBoard(draft, {begin:true, state:'查询中', error:false, matched:null, time:'0.00', bytes:null, files:null});
  request.timer = setInterval(() => {
    businessLogTerminalBoard(draft, {time:((performance.now() - request.startedAt) / 1000).toFixed(2)});
  }, 250);
  draft.result = '';
  businessLogTerminalShowStatus(draft);
  const emit = text => {
    request.output += text;
    businessLogWriteResult(page, text);
  };
  let streamed = 0;
  // The scanner walks from EOF to keep the latest N. Reverse batches for
  // chronological reading, coalescing prepends instead of repainting per row.
  const batches = [];
  const paint = () => {
    clearTimeout(request.paintTimer);
    request.paintTimer = null;
    if (!request.dirty) return;
    request.dirty = false;
    const ordered = batches.slice().reverse().join('');
    if (!request.painted) emit(ordered);
    else {
      request.output = ordered;
      businessLogWriteResult(page, '\x1b[2J\x1b[3J\x1b[H' + request.output);
    }
    request.painted = true;
  };
  const downloadParts = [];
  let received = 0;
  const onDownload = batch => {
    if (!current() || !batch.entries?.length) return;
    downloadParts.push(batch.entries.map(row => row.text).join('\n'));
    received += batch.entries.length;
    request.progress = '正在下载 · 已接收 ' + received + ' 条';
    if (businessLogTerminalView === draft) businessLogTerminalShowStatus(draft);
  };
  const onBatch = batch => {
    if (!current() || !batch.entries?.length || streamed >= limit) return;
    const entries = batch.entries.slice(0, limit - streamed);
    streamed += entries.length;
    businessLogTerminalBoard(draft, {shown:streamed});
    const newestFirst = batch.entry_order === 'desc';
    const chunk = businessLogTerminalText({entries:newestFirst ? entries.reverse() : entries, keywords:filters.keywords}, true);
    if (chunk.trim()) request.hasLogs = true;
    if (newestFirst) {
      batches.push(chunk);
      request.dirty = true;
      request.paint = paint;
      if (!request.painted || streamed >= limit) paint();
      else if (!request.paintTimer) request.paintTimer = setTimeout(() => { if (current()) paint(); }, 200);
    } else emit(chunk);
    request.progress = '已输出 ' + streamed + ' 条 · ' +
      (streamed >= limit ? '正在统计匹配总数…' : '继续查找…');
    if (businessLogTerminalView === draft) businessLogTerminalShowStatus(draft);
  };
  if (!exportAll) businessLogStartResult(request, service);
  try {
    const options = exportAll && fileMode ? [fileRange, source, null, true, null, downloadTimeout] :
      exportAll ? [fileRange, source, null, true] :
      context.some(Boolean) ? [fileRange, source, null, false, context] :
        source === 'docker' ? [null, source] : fileRange ? [fileRange] : [];
    const data = await cdpApiRequest('query_terminal_business_logs', [tab.connId || id, service, range, filters, user, limit,
      ...options], request.controller.signal, exportAll ? (fileMode ? onDownload : undefined) : onBatch);
    if (!current()) return;
    if (!data?.ok) throw new Error(data?.error || '查询失败');
    businessLogTerminalBoard(draft, {state:exportAll ? '下载完成' : '查询完成',
      bytes:data.scope_bytes, files:data.scope_files, matched:data.matched ?? data.entries.length,
      shown:received + data.entries.length,
      ...(data.start && data.end ? {searchTime:String(data.start).replace('T',' ') + ' 至 ' + String(data.end).replace('T',' ')} : {}),
      partial:!!(data.matched_partial || data.truncated || data.timed_out || data.output_limited || data.errors?.length || data.oversized),
      time:((performance.now() - request.startedAt) / 1000).toFixed(2)});
    paint();
    const lines = data.entries.map(row => row.text);
    if (exportAll) {
      const count = received + lines.length;
      const partial = data.truncated || data.timed_out || data.output_limited || data.errors?.length || data.oversized || data.matched > count;
      if (lines.length) downloadParts.push(lines.join('\n'));
      if (count) businessLogTerminalDownload(service, downloadParts, partial ? '部分结果' : '全部匹配');
      const reason = data.timed_out ? '扫描超时' : data.output_limited ? '达到单次下载大小限制' :
        data.oversized ? '包含超长日志' : '读取不完整';
      draft.result = partial ? `${count ? '已下载部分匹配结果 ' + count + ' 条' : '未取得可下载日志'} · ${reason}，可缩短时间范围后重试` :
        count ? `已下载 ${count} 条` : '当前条件没有匹配日志';
    } else {
      draft.downloadResult = {service, lines: lines.filter(Boolean)};
      if (!request.hasLogs) request.hasLogs = lines.some(line => String(line ?? '').trim());
      const partial = data.matched_partial || data.truncated || data.timed_out || data.errors?.length || data.oversized;
      const total = Number.isInteger(data.matched) ? data.matched : lines.length;
      const scope = data.command ? 'Docker 命令返回范围内匹配' : '匹配总数';
      request.summary = '本次查询条数 ' + lines.length + ' / ' + total +
        (partial ? ' 条（已扫描部分，非完整总数）' : ' 条（' + scope + '）');
      const pending = data.entries.slice(streamed);
      if (pending.length) emit(businessLogTerminalText({...data, entries:pending}, true));
      draft.result = data.errors?.[0] || (partial ? '仅返回已扫描部分' : '');
    }
  } catch (error) {
    if (!current()) return;
    const message = cdpShortErr(error).replace(/[\x00-\x1f\x7f-\x9f]/g, ' ');
    businessLogTerminalBoard(draft, {state:message, error:true,
      time:((performance.now() - request.startedAt) / 1000).toFixed(2)});
    if (exportAll && received && /超时|timeout|日志流中断/i.test(message)) {
      businessLogTerminalDownload(service, downloadParts, '部分结果');
      draft.result = '已下载部分匹配结果 ' + received + ' 条 · ' + message;
    } else draft.result = (exportAll ? '下载失败 · ' : '查询失败 · ') + message;
    if (!exportAll) request.summary = draft.result;
  } finally {
    clearInterval(request.timer);
    if (current()) {
      paint();
      page.query = null;
      if (!exportAll) businessLogFinish(request, request.summary);
      else if (businessLogTerminalView?.page === page) businessLogHistoryRender(page);
      if (businessLogTerminalView?.page === page) businessLogTerminalShowStatus(businessLogTerminalView);
    }
  }
}

function businessLogPrint() {
  const report = businessLogElement('report').cloneNode(true);
  report.id = 'business-log-print-copy';
  report.querySelector('button').remove();
  report.querySelector('.card-tt').firstChild.textContent = '业务日志查询结果 ';
  report.querySelectorAll('[id]').forEach(element => element.removeAttribute('id'));
  document.getElementById(report.id)?.remove();
  document.body.append(report);
  window.addEventListener('afterprint', () => report.remove(), {once: true});
  window.print();
}
