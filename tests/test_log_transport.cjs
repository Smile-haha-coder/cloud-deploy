'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

function bridge(chunks) {
  const window = {cdpRequestAccount: () => 'test'};
  const context = vm.createContext({
    window, location:{origin:'http://local'}, document:{documentElement:{classList:{add(){}}}},
    ReadableStream, TextDecoder, setTimeout(){},
    fetch:async (url, options) => {
      if (url.endsWith('/session')) return {status:401};
      assert.equal(options.headers.Accept, 'application/x-ndjson');
      assert.equal(options.headers['X-CDP-Account'], 'test');
      return new Response(new ReadableStream({start(controller){
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      }}), {headers:{'Content-Type':'application/x-ndjson; charset=utf-8'}});
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../frontend/transport.js'),'utf8'), context);
  return callback => window.cdpWebRpcWithSignal('query_terminal_business_logs', [], new AbortController().signal, callback);
}

test('SSH streams across UTF-8 boundaries and accepts a final line without newline', async () => {
  const data = Buffer.from('{"entries":[{"text":"服务"}]}\n{"ok":true,"result":{"matched":9}}');
  const events = [];
  const result = await bridge([...data].map(byte => Uint8Array.of(byte)))(e => events.push(e));
  assert.equal(events[0].entries[0].text,'服务');
  assert.equal(result.matched,9);
});

test('SSH fails closed on incomplete streams and remote errors', async () => {
  await assert.rejects(bridge([Buffer.from('{"entries":[]}\n')])(()=>{}), /日志流中断/);
  await assert.rejects(bridge([Buffer.from('{"ok":false,"error":"读取失败"}\n')])(()=>{}), /读取失败/);
});
