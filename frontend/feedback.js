/* Request feedback and incremental refresh for the current view. */
window.CdpFeedback = (() => {
  const controls = new WeakMap();
  const rendered = new WeakMap();
  const lists = new Map();
  const actions = 'button, [role="button"], a[onclick], input[type="submit"], input[onchange], select[onchange]';
  let gesture = null;
  let active = '';
  let mutationTimer;
  let refreshSkeleton = null;

  function clearSkeleton() {
    if (!refreshSkeleton) return;
    clearTimeout(refreshSkeleton.timer);
    refreshSkeleton.element?.remove();
    refreshSkeleton = null;
  }

  function showSkeleton(key) {
    clearSkeleton();
    const state = refreshSkeleton = {key, timer:null, element:null};
    state.timer = setTimeout(() => {
      if (refreshSkeleton !== state || active !== key) return;
      const page = document.getElementById('page-' + key);
      const rect = page?.getBoundingClientRect();
      if (!rect || rect.width < 1 || rect.height < 1) return;
      const element = document.createElement('div');
      element.className = 'cdp-refresh-skeleton';
      if (key === 'nodeboard') element.dataset.board = 'true';
      element.setAttribute('aria-hidden', 'true');
      Object.assign(element.style, {left:rect.left+'px', top:rect.top+'px',
        width:rect.width+'px', height:Math.min(rect.height, 230)+'px'});
      element.innerHTML = '<div class="cdp-skeleton-heading"></div>' +
        '<div class="cdp-skeleton-row"></div>'.repeat(3);
      document.body.appendChild(element);
      state.element = element;
    }, 180);
    return state;
  }

  function controlFor(event) {
    return event?.target?.closest?.(actions) || null;
  }

  document.addEventListener('click', event => {
    const control = controlFor(event);
    if (!control) return;
    if (controls.has(control)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    gesture = control;
    setTimeout(() => { if (gesture === control) gesture = null; }, 0);
  }, true);

  function busy(control) {
    const initial = controls.get(control) || {busy:control.getAttribute('aria-busy'),
      disabled:control.getAttribute('aria-disabled'), count:0};
    initial.count++;
    controls.set(control, initial);
    control.classList.add('cdp-waiting');
    control.setAttribute('aria-busy', 'true');
    control.setAttribute('aria-disabled', 'true');
    return () => {
      if (controls.get(control) !== initial || --initial.count > 0) return;
      controls.delete(control);
      control.classList.remove('cdp-waiting');
      for (const [attribute, value] of [['aria-busy', initial.busy], ['aria-disabled', initial.disabled]]) {
        if (value === null) control.removeAttribute(attribute);
        else control.setAttribute(attribute, value);
      }
    };
  }

  function run(control, work) {
    if (!control) return work();
    if (controls.has(control)) return;
    const done = busy(control);
    try {
      return Promise.resolve(work()).finally(done);
    } catch (error) {
      done();
      throw error;
    }
  }

  function observe(request) {
    const control = gesture;
    return control ? request.finally(busy(control)) : request;
  }

  function bindActions(names) {
    for (const name of names) {
      const handler = window[name];
      if (typeof handler !== 'function') continue;
      window[name] = function (...args) {
        const control = controlFor(window.event) || gesture;
        const work = () => handler.apply(this, args);
        return controls.has(control) ? work() : run(control, work);
      };
    }
  }

  function warnSshRefresh() {
    if (document.getElementById('cdp-dlg')?.classList.contains('open')) return;
    const focused = document.activeElement;
    void cdpAlert('刷新可能中断 SSH 会话和正在进行的操作。', {
      title: '已阻止 SSH 终端刷新', kind: 'warn', okText: '知道了',
    }).then(() => {
      if (active === 'monitor' && focused?.isConnected) focused.focus({preventScroll:true});
    });
    document.getElementById('cdp-dlg-ok')?.focus({preventScroll:true});
  }

  function warnSshBeforeUnload(event) {
    event.preventDefault();
    event.returnValue = true;
  }

  document.addEventListener('keydown', event => {
    if (active !== 'monitor' || event.altKey) return;
    const reload = event.key === 'F5' || ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'r');
    if (!reload) return;
    // Ctrl+R in xterm is the shell's reverse history search.
    if (event.ctrlKey && !event.metaKey && !event.shiftKey && event.key.toLowerCase() === 'r' &&
        event.target?.closest?.('.xterm')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!event.repeat) warnSshRefresh();
  }, true);

  function paint() {
    const button = document.getElementById('cdp-refresh');
    if (!button) return;
    const view = lists.get(active);
    const refreshing = !!view?.pending;
    button.hidden = !view;
    button.classList.toggle('cdp-refreshing', refreshing);
    button.setAttribute('aria-busy', String(refreshing));
    button.setAttribute('aria-disabled', String(refreshing));
    const label = active === 'monitor' ? 'SSH 终端刷新已禁用' : '刷新当前列表';
    button.title = label;
    button.setAttribute('aria-label', label);
    const status = document.getElementById('cdp-refresh-status');
    if (status) status.textContent = refreshing ? '正在刷新' : '';
  }

  function refresh(reason = 'manual', key = active) {
    if (reason === 'manual' && key === 'monitor' && active === 'monitor') {
      warnSshRefresh();
      return Promise.resolve();
    }
    const view = lists.get(key);
    if (!view) return Promise.resolve();
    if (view.pending) {
      if (reason === 'mutation') view.trailing = true;
      return view.pending;
    }
    const skeleton = (reason === 'manual' || reason === 'entry') && key === active && key !== 'monitor' ? showSkeleton(key) : null;
    const pending = Promise.resolve().then(() => view.load(reason)).then(result => {
      if(result?.ok === false && !result.skipped && !result.stale) throw Error(result.error || '未能读取最新数据');
    }).catch(error => {
      if (active === key && reason === 'manual') toast('err', '刷新失败', cdpShortErr(error));
    }).finally(() => {
      if (skeleton && refreshSkeleton === skeleton) clearSkeleton();
      view.pending = null;
      paint();
      if (view.trailing && active === key) {
        view.trailing = false;
        refresh('mutation', key);
      } else view.trailing = false;
    });
    view.pending = pending;
    paint();
    return pending;
  }

  function enter(key) {
    if (active !== key) {
      clearSkeleton();
      if (active === 'monitor') window.removeEventListener('beforeunload', warnSshBeforeUnload);
      if (key === 'monitor') window.addEventListener('beforeunload', warnSshBeforeUnload);
    }
    active = key;
    clearTimeout(mutationTimer);
    paint();
    return refresh('entry', key);
  }

  function invalidate(keys) {
    if (!keys.includes(active)) return;
    const key = active;
    clearTimeout(mutationTimer);
    mutationTimer = setTimeout(() => { if (active === key) refresh('mutation', key); }, 160);
  }

  function register(views) {
    for (const [key, load] of Object.entries(views)) lists.set(key, {load, pending:null, trailing:false});
    const button = document.getElementById('cdp-refresh');
    button?.addEventListener('click', () => refresh('manual'));
  }

  function html(element, markup) {
    if (!element) return;
    const last = rendered.get(element);
    const scrollTop = element.scrollTop;
    const scrollLeft = element.scrollLeft;
    if (last?.markup === markup && element.innerHTML === last.dom) return;
    element.innerHTML = markup;
    rendered.set(element, {markup, dom:element.innerHTML});
    element.scrollTop = scrollTop;
    element.scrollLeft = scrollLeft;
  }

  return {run, observe, bindActions, register, enter, refresh, invalidate, html};
})();
