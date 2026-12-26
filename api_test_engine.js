(function (root, factory) {
  const api = factory(root);
  if (root) root.ApiTestEngine = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function (root) {
  'use strict';

  const engineScriptUrl = (typeof document !== 'undefined' && document.currentScript && document.currentScript.src) || '';
  let safeScriptLoad;
  function safeScript() {
    if (root && root.ApiTestSafeScript) return Promise.resolve(root.ApiTestSafeScript);
    if (typeof require === 'function') {
      try { return Promise.resolve(require('./lib/api-test/safe_script.js')); } catch (_) { /* browser */ }
    }
    if (!safeScriptLoad && typeof document !== 'undefined') {
      safeScriptLoad = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = new URL('./lib/api-test/safe_script.js', engineScriptUrl || document.baseURI).href;
        script.onload = () => root.ApiTestSafeScript ? resolve(root.ApiTestSafeScript) : reject(new Error('安全脚本解释器未加载'));
        script.onerror = () => reject(new Error('无法加载安全脚本解释器'));
        document.head.appendChild(script);
      });
    }
    return safeScriptLoad || Promise.reject(new Error('安全脚本解释器不可用'));
  }

  function plainCopy(value) {
    const out = Object.create(null);
    if (value && typeof value === 'object') for (const [key, item] of Object.entries(value)) out[key] = item;
    return out;
  }
  function stringify(value) {
    if (value == null) return '';
    return typeof value === 'string' ? value : (typeof value === 'object' ? JSON.stringify(value) : String(value));
  }
  function getVariable(key, state) {
    if (Object.prototype.hasOwnProperty.call(state.vars, key)) return state.vars[key];
    if (Object.prototype.hasOwnProperty.call(state.env, key)) return state.env[key];
    if (Object.prototype.hasOwnProperty.call(state.globals, key)) return state.globals[key];
    return undefined;
  }
  function makeDynamicValues() {
    const now = Date.now();
    const nonceBytes = new Uint8Array(16);
    if (root && root.crypto && root.crypto.getRandomValues) root.crypto.getRandomValues(nonceBytes);
    else for (let i = 0; i < nonceBytes.length; i++) nonceBytes[i] = Math.floor(Math.random() * 256);
    const nonce = Array.from(nonceBytes, b => b.toString(16).padStart(2, '0')).join('');
    return {
      '$timestamp': String(Math.floor(now / 1000)),
      '$timestampMs': String(now),
      '$uuid': null,
      '$nonce': nonce,
      '$randomInt': String(Math.floor(Math.random() * 1000001)),
      '$datetime': new Date(now).toISOString()
    };
  }
  function template(value, state, extras, dynamics, unresolved) {
    return String(value == null ? '' : value).replace(/\{\{\s*([^{}]+?)\s*\}\}/g, (whole, raw) => {
      const name = String(raw).trim();
      if (extras && Object.prototype.hasOwnProperty.call(extras, name)) return stringify(extras[name]);
      if (name[0] === '$' && Object.prototype.hasOwnProperty.call(dynamics, name)) {
        if (name === '$uuid' && dynamics[name] == null) dynamics[name] = safeScriptSyncCryptoUuid();
        return String(dynamics[name]);
      }
      const found = getVariable(name, state);
      if (found === undefined) { if (unresolved) unresolved.add(name); return whole; }
      return stringify(found);
    });
  }
  function templateUrl(value, state, dynamics, unresolved) {
    const input = String(value == null ? '' : value);
    let authorityEnd = -1;
    const scheme = /^[a-z][a-z0-9+.-]*:\/\//i.exec(input);
    if (scheme) { const slash = input.indexOf('/', scheme[0].length); const query = input.indexOf('?', scheme[0].length); const hash = input.indexOf('#', scheme[0].length); const candidates = [slash, query, hash].filter(n => n >= 0); authorityEnd = candidates.length ? Math.min(...candidates) : input.length; }
    return input.replace(/\{\{\s*([^{}]+?)\s*\}\}/g, (whole, raw, offset) => {
      const name = String(raw).trim();
      let replacement;
      if (name[0] === '$' && Object.prototype.hasOwnProperty.call(dynamics, name)) {
        if (name === '$uuid' && dynamics[name] == null) dynamics[name] = safeScriptSyncCryptoUuid();
        replacement = String(dynamics[name]);
      } else {
        const found = getVariable(name, state);
        if (found === undefined) { if (unresolved) unresolved.add(name); return whole; }
        replacement = stringify(found);
      }
      if (name === 'baseUrl' && offset === input.search(/\{\{\s*baseUrl\s*\}\}/)) return replacement;
      if (authorityEnd >= 0 && offset < authorityEnd) return replacement;
      return encodeURIComponent(replacement);
    });
  }
  let uuidProvider = null;
  function safeScriptSyncCryptoUuid() {
    if (uuidProvider) return uuidProvider();
    if (root && root.ApiTestSafeScript) return root.ApiTestSafeScript.crypto.uuid();
    if (typeof require === 'function') { try { return require('./lib/api-test/safe_script.js').crypto.uuid(); } catch (_) { /* load later */ } }
    const bytes = new Uint8Array(16); if (root && root.crypto && root.crypto.getRandomValues) root.crypto.getRandomValues(bytes); else for (let i=0;i<16;i++)bytes[i]=Math.random()*256|0;
    bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;const h=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');return h.slice(0,8)+'-'+h.slice(8,12)+'-'+h.slice(12,16)+'-'+h.slice(16,20)+'-'+h.slice(20);
  }
  function headerSet(headers, name, value) {
    const low = String(name).toLowerCase();
    for (const existing of Object.keys(headers)) if (existing.toLowerCase() === low) delete headers[existing];
    headers[String(name)] = String(value);
  }
  function headerGet(headers, name) {
    const low = String(name).toLowerCase();
    const key = Object.keys(headers).find(k => k.toLowerCase() === low);
    return key == null ? '' : String(headers[key]);
  }
  function parseUrl(url) {
    const input = String(url || '');
    let parsed;
    try { parsed = new URL(input, 'http://api-test.invalid'); }
    catch (_) { throw new Error('请求 URL 无效'); }
    return { input, parsed, absolute: /^[a-z][a-z0-9+.-]*:\/\//i.test(input) };
  }
  function urlParts(url) {
    const { input, parsed } = parseUrl(url);
    const query = parsed.search ? parsed.search.slice(1) : '';
    const entries = Array.from(parsed.searchParams.entries()).sort((a,b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0);
    const sorted = entries.map(([k,v]) => encodeURIComponent(k) + '=' + encodeURIComponent(v)).join('&');
    return { query, sorted, path: parsed.pathname || '/', parsed, input };
  }
  function setQuery(url, key, value) {
    const info = parseUrl(url);
    const query = info.parsed.search.slice(1).split('&').filter(Boolean)
      .filter(pair => !new URLSearchParams(pair).has(String(key)));
    query.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
    return info.input.split(/[?#]/)[0] + '?' + query.join('&') + info.parsed.hash;
  }
  function setBodyField(body, name, value, headers) {
    const contentType = headerGet(headers, 'content-type').toLowerCase();
    const raw = String(body == null ? '' : body);
    if (!raw.trim() || contentType.includes('application/json') || /^[\[{]/.test(raw.trim())) {
      let object = Object.create(null);
      if (raw.trim()) {
        try { object = JSON.parse(raw); } catch (e) { throw new Error('body 签名目标要求有效 JSON 或表单编码'); }
      }
      if (!object || typeof object !== 'object' || Array.isArray(object)) throw new Error('body 签名目标要求 JSON 对象');
      object[String(name)] = String(value);
      if (!headerGet(headers, 'content-type')) headerSet(headers, 'Content-Type', 'application/json');
      return JSON.stringify(object);
    }
    if (contentType.includes('application/x-www-form-urlencoded')) {
      const params = new URLSearchParams(raw); params.set(String(name), String(value)); return params.toString();
    }
    throw new Error('body 签名目标只支持 JSON 对象和 application/x-www-form-urlencoded');
  }
  function syncRequestIn(state) {
    state.request = { url: state.url, method: state.method, headers: state.headers, body: state.body };
  }
  function syncRequestOut(state) {
    const request = state.request || {};
    state.url = String(request.url == null ? state.url : request.url);
    state.method = String(request.method || state.method).toUpperCase();
    state.headers = plainCopy(request.headers || state.headers);
    state.body = request.body == null ? '' : String(request.body);
  }
  async function runScript(source, state, timeoutMs) {
    if (!source || !String(source).trim()) return;
    syncRequestIn(state);
    const canWorker = typeof Worker !== 'undefined' && engineScriptUrl;
    if (!canWorker) {
      if (typeof document !== 'undefined') throw new Error('浏览器无法启动隔离脚本，请检查 Worker 支持');
      const interpreter = await safeScript();
      interpreter.execute(String(source), state, { maxSteps: 20000 });
      syncRequestOut(state);
      return;
    }
    const workerUrl = new URL('./api_test_worker.js', engineScriptUrl).href;
    await new Promise((resolve, reject) => {
      let worker;
      try { worker = new Worker(workerUrl); } catch (_) {
        reject(new Error('无法启动前置脚本 Worker'));
        return;
      }
      const timer = setTimeout(() => { worker.terminate(); reject(new Error('pre 脚本执行超时')); }, Math.max(100, Math.min(5000, Number(timeoutMs) || 1000)));
      worker.onmessage = event => {
        clearTimeout(timer); worker.terminate();
        const result = event.data || {};
        if (!result.ok) reject(new Error(result.error || 'pre 脚本执行失败'));
        else { state.request = result.request || state.request; state.globals = result.globals || state.globals; state.env = result.env || state.env; state.vars = result.vars || state.vars; state.logs = result.logs || state.logs; syncRequestOut(state); resolve(); }
      };
      worker.onerror = event => { clearTimeout(timer); worker.terminate(); reject(new Error(event.message || 'pre 脚本 Worker 出错')); };
      worker.postMessage({ source: String(source), context: { request: state.request, globals: state.globals, env: state.env, vars: state.vars, logs: state.logs } });
    });
  }

  async function prepare(input) {
    const opts = input || {};
    const state = {
      url: String(opts.url || ''), method: String(opts.method || 'GET').toUpperCase(),
      headers: plainCopy(opts.headers), body: opts.body == null ? '' : String(opts.body),
      globals: plainCopy(opts.globals), env: plainCopy(opts.env), vars: plainCopy(opts.vars), logs: []
    };
    const dynamics = makeDynamicValues();
    const unresolved = new Set();
    const resolveFields = () => {
      state.url = templateUrl(state.url, state, dynamics, unresolved);
      state.body = template(state.body, state, null, dynamics, unresolved);
      for (const key of Object.keys(state.headers)) state.headers[key] = template(state.headers[key], state, null, dynamics, unresolved);
      syncRequestIn(state);
    };
    resolveFields();
    for (const script of Array.isArray(opts.scripts) ? opts.scripts : []) {
      await runScript(String(script || ''), state, opts.scriptTimeoutMs);
      unresolved.clear();
      resolveFields();
    }
    const sign = opts.sign || {};
    const algorithm = String(sign.algorithm || '').toUpperCase();
    let signature = '';
    let signingSource = '';
    if (algorithm) {
      if (!['MD5','SHA256','HMAC-SHA256','HMAC-SHA1'].includes(algorithm)) throw new Error('签名算法仅支持 MD5、SHA256、HMAC-SHA256、HMAC-SHA1');
      const parts = urlParts(state.url);
      const extras = { body: state.body, query: parts.query, sorted: parts.sorted, path: parts.path, method: state.method };
      signingSource = template(String(sign.source || ''), state, extras, dynamics, unresolved);
      const secret = ['HMAC-SHA256','HMAC-SHA1'].includes(algorithm) ? template(String(sign.secret || ''), state, extras, dynamics, unresolved) : '';
      if (algorithm.startsWith('HMAC-') && !secret) throw new Error('HMAC 密钥未设置');
      const interpreter = await safeScript();
      const format = String(sign.format || 'hex').toLowerCase();
      if (algorithm === 'MD5' || algorithm === 'SHA256') signature = interpreter.crypto.hash(algorithm, signingSource, format);
      else signature = interpreter.crypto.hmac(algorithm === 'HMAC-SHA256' ? 'SHA256' : 'SHA1', signingSource, secret, format);
      const name = String(sign.name || 'X-Signature');
      const target = String(sign.target || 'header').toLowerCase();
      if (target === 'header') headerSet(state.headers, name, signature);
      else if (target === 'query') state.url = setQuery(state.url, name, signature);
      else if (target === 'body') state.body = setBodyField(state.body, name, signature, state.headers);
      else throw new Error('签名目标仅支持 header、query、body');
    }
    return {
      url: state.url, method: state.method, headers: state.headers, body: state.body,
      globals: state.globals, env: state.env, vars: state.vars, logs: state.logs,
      signature, signingSource, unresolved: Array.from(unresolved)
    };
  }
  return { prepare };
});
