/* Request feedback and incremental refresh for the current view. */
window.CdpFeedback = (() => {
  const controls = new WeakMap();
  const rendered = new WeakMap();
  const lists = new Map();
  const layouts = new Map();
  const actions = 'button, [role="button"], a[onclick], input[type="submit"], input[onchange], select[onchange]';
  let gesture = null;
  let active = '';
  let mutationTimer;
  let refreshSkeleton = null;

  function clearSkeleton() {
    if (!refreshSkeleton) return;
    clearTimeout(refreshSkeleton.timer);
    clearTimeout(refreshSkeleton.repositionTimer);
    refreshSkeleton.elements.forEach(element => element.remove());
    refreshSkeleton = null;
  }

  function visibleRect(element) {
    const box = element.getBoundingClientRect();
    let left = Math.max(0, box.left), top = Math.max(0, box.top);
    let right = Math.min(window.innerWidth, box.right), bottom = Math.min(window.innerHeight, box.bottom);
    for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      const clipX = /(auto|scroll|hidden|clip)/.test(style.overflowX);
      const clipY = /(auto|scroll|hidden|clip)/.test(style.overflowY);
      if (!clipX && !clipY) continue;
      const bounds = parent.getBoundingClientRect();
      if (clipX) { left = Math.max(left, bounds.left); right = Math.min(right, bounds.right); }
      if (clipY) { top = Math.max(top, bounds.top); bottom = Math.min(bottom, bounds.bottom); }
    }
    return right - left >= 12 && bottom - top >= 8 ? {left, top, right, bottom} : null;
  }

  function drawSkeleton(state) {
    state.elements.forEach(element => element.remove());
    state.elements = [];
    const page = document.getElementById('page-' + state.key);
    if (!page) return;
    if (state.key === 'monitoralerts' && (page.dataset.alertView === 'detail' || page.querySelector('.ac-loading-list'))) return;
    const configured = layouts.get(state.key) || [];
    const seen = new Set();
    const add = (item, kind, override, cells) => {
      if ((!override && seen.has(item)) || state.elements.length >= 90) return;
      seen.add(item);
      const rect = override || visibleRect(item);
      if (!rect) return;
      const overlay = document.createElement('div');
      overlay.className = 'cdp-layout-skeleton cdp-layout-skeleton-' + kind;
      overlay.setAttribute('aria-hidden', 'true');
      Object.assign(overlay.style, {left:rect.left+'px', top:rect.top+'px',
        width:(rect.right-rect.left)+'px', height:(rect.bottom-rect.top)+'px'});
      const bar = (x, y, width, height) => {
        if (width < 5 || height < 4) return;
        const line = document.createElement('span');
        line.className = 'cdp-layout-skeleton-bar';
        Object.assign(line.style, {left:x+'px', top:y+'px', width:width+'px', height:height+'px'});
        overlay.appendChild(line);
      };
      if (kind === 'row' || kind === 'columns') {
        for (const cell of kind === 'row' ? (cells || item.cells || []) : item.children) {
          const bounds = cell.getBoundingClientRect();
          const x = Math.max(bounds.left + 10, rect.left + 3);
          const end = Math.min(bounds.right - 10, rect.right - 3);
          const y = (rect.bottom - rect.top - 10) / 2;
          bar(x - rect.left, y, Math.min(120, (end - x) * .7), 10);
        }
      } else {
        const width = rect.right - rect.left, height = rect.bottom - rect.top;
        const pad = Math.min(14, width * .08);
        bar(pad, Math.min(15, height * .18), Math.min(135, (width - pad*2) * .58), 11);
        if (height > 42) bar(pad, Math.min(39, height * .48), (width - pad*2) * .8, 8);
        if (height > 76) bar(pad, Math.min(62, height * .75), (width - pad*2) * .55, 8);
      }
      document.body.appendChild(overlay);
      state.elements.push(overlay);
    };
    for (const {selector, kind, direct} of [{selector:'table > tbody', kind:'rows'}, ...configured]) {
      for (const container of page.querySelectorAll(selector)) {
        if (!container.getClientRects().length) continue;
        const items = direct ? [container] : kind === 'rows' ? container.rows || [] : container.children;
        if (kind === 'rows') {
          const table = container.closest('table'), headers = table?.tHead?.rows;
          const empty = !items.length || (items.length === 1 && items[0].cells?.length === 1 &&
            (items[0].cells[0].colSpan > 1 || items[0].matches('.empty, .ma-empty')));
          let bounds = empty && container.parentElement ? visibleRect(container.parentElement) : null;
          if (empty) {
            // Use the table's scrolling viewport when the body has no rows.
            // This leaves the toolbar and the pager outside the placeholders.
            for (let parent=container.parentElement?.parentElement; parent && parent!==page; parent=parent.parentElement) {
              if (/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) {
                bounds = visibleRect(parent) || bounds;
                break;
              }
            }
          }
          if (empty && headers?.length && bounds) {
            const header = headers[headers.length-1];
            const start = Math.max(bounds.top, items[0]?.getBoundingClientRect().top ?? header.getBoundingClientRect().bottom);
            for (let i=0; i<4 && start+i*38 < bounds.bottom-8; i++) {
              add(header, 'row', {left:bounds.left, right:bounds.right, top:start+i*38,
                bottom:Math.min(bounds.bottom,start+(i+1)*38)}, header.cells);
            }
            continue;
          }
          // Table rows are ordered vertically. Start at the first visible row
          // so large paged tables do not force a layout read for every row.
          const viewport = visibleRect(container);
          if (!viewport) continue;
          let low = 0, high = items.length;
          while (low < high) {
            const middle = (low + high) >> 1;
            if (items[middle].getBoundingClientRect().bottom <= viewport.top) low = middle + 1;
            else high = middle;
          }
          for (let i=low; i<items.length && state.elements.length<90; i++) {
            const item=items[i];
            if (item.getBoundingClientRect().top >= viewport.bottom) break;
            if (!item.matches('[hidden], .empty, .ma-empty, .ac-rule-empty')) add(item, 'row');
          }
          continue;
        }
        for (const item of items) {
          if (item.matches('[hidden], .empty, .ma-empty, .ac-rule-empty')) continue;
          add(item, kind === 'rows' ? 'row' : kind || 'card');
        }
      }
    }
  }

  function showSkeleton(key) {
    // The node board progressively paints individual nodes while refreshing.
    // It must remain visible throughout the request.
    if (key === 'nodeboard' || key === 'monitor') return null;
    clearSkeleton();
    const state = refreshSkeleton = {key, timer:null, repositionTimer:null, elements:[]};
    state.timer = setTimeout(() => {
      if (refreshSkeleton !== state || active !== key) return;
      drawSkeleton(state);
    }, 180);
    return state;
  }

  function repositionSkeleton() {
    const state = refreshSkeleton;
    if (!state || !state.elements.length) return;
    // Avoid repeated layout measurements while the user is scrolling.
    state.elements.forEach(element => { element.style.visibility = 'hidden'; });
    clearTimeout(state.repositionTimer);
    state.repositionTimer = setTimeout(() => {
      state.repositionTimer = null;
      if (refreshSkeleton === state) drawSkeleton(state);
    }, 100);
  }
  document.addEventListener('scroll', repositionSkeleton, {capture:true, passive:true});
  window.addEventListener('resize', repositionSkeleton, {passive:true});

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
    // Navigation keeps the page's cached content visible while its data is
    // revalidated. Covering existing rows here makes every menu click look
    // like the entire workspace has been cleared.
    const skeleton = reason === 'manual' && key === active && key !== 'monitor' ? showSkeleton(key) : null;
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

  function registerLayouts(items) {
    for (const [key, value] of Object.entries(items)) layouts.set(key, value);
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

  return {run, observe, bindActions, register, registerLayouts, enter, refresh, invalidate, html};
})();
