/* The worker evaluates only the bundled safe AST interpreter. It never evals source text. */
'use strict';

try {
  importScripts(new URL('./lib/api-test/safe_script.js', self.location.href).href);
} catch (error) {
  self.onmessage = function () { self.postMessage({ ok: false, error: '安全脚本解释器加载失败: ' + String(error && error.message || error) }); };
}

if (self.ApiTestSafeScript) {
  self.onmessage = function (event) {
    const data = event && event.data || {};
    try {
      const context = data.context || {};
      const result = self.ApiTestSafeScript.execute(String(data.source || ''), context, { maxSteps: 20000 });
      self.postMessage({ ok: true, request: result.request, globals: result.globals, env: result.env, vars: result.vars, logs: result.logs });
    } catch (error) {
      self.postMessage({ ok: false, error: String(error && error.message || error) });
    }
  };
}
