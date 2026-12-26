'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const Engine = require('../frontend/api_test_engine.js');
const Safe = require('../frontend/lib/api-test/safe_script.js');

test('pure script crypto implements MD5, SHA-256, and both HMAC algorithms', () => {
  assert.equal(Safe.crypto.hash('MD5', 'abc', 'hex'), '900150983cd24fb0d6963f7d28e17f72');
  assert.equal(Safe.crypto.hash('SHA256', 'abc', 'hex'), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  const message = 'The quick brown fox jumps over the lazy dog';
  assert.equal(Safe.crypto.hmac('SHA1', message, 'key', 'hex'), 'de7c9b85b8b78aa6bc8a7a36f70a90701c9db4d9');
  assert.equal(Safe.crypto.hmac('SHA256', message, 'key', 'hex'), 'f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8');
});

test('prepare substitutes variables, lets env override globals, runs safe pre scripts, and signs final request', async () => {
  const result = await Engine.prepare({
    url: '{{baseUrl}}/items/{{item}}?q={{query}}', method: 'post',
    headers: { 'Content-Type': 'application/json', 'X-Token': '{{token}}' },
    body: '{"item":"{{item}}"}',
    globals: { baseUrl: 'https://example.test', item: 'global item', query: 'a b', token: 'global token' },
    env: { item: 'env/item', token: 'environment token' }, vars: {},
    scripts: [
      'pm.globals.set("ran", true); pm.environment.set("token", "script token");',
      'pm.variables.set("local", "ready"); pm.request.body.raw = pm.request.body.raw + "!"; pm.request.headers.upsert("X-Run", pm.variables.get("local")); console.log("pre", pm.environment.get("token"));'
    ],
    sign: { algorithm: 'HMAC-SHA256', source: '{{method}}|{{path}}|{{sorted}}|{{body}}', secret: '{{token}}', target: 'header', name: 'X-Sign', format: 'upper' }
  });
  assert.equal(result.url, 'https://example.test/items/env%2Fitem?q=a%20b');
  assert.equal(result.method, 'POST');
  assert.equal(result.body, '{"item":"env/item"}!');
  assert.equal(result.headers['X-Token'], 'environment token');
  assert.equal(result.headers['X-Run'], 'ready');
  assert.equal(result.globals.ran, true);
  assert.equal(result.env.token, 'script token');
  assert.equal(result.logs[0], 'pre script token');
  assert.equal(result.signingSource, 'POST|/items/env%2Fitem|q=a%20b|{"item":"env/item"}!');
  assert.equal(result.signature, Safe.crypto.hmac('SHA256', result.signingSource, 'script token', 'upper'));
  assert.equal(result.headers['X-Sign'], result.signature);
});

test('signing can append query or JSON body fields and does not require a secret for plain hashes', async () => {
  const query = await Engine.prepare({ url: '/v1?x=1', method: 'GET', sign: { algorithm: 'MD5', source: '{{query}}', secret: '{{missing}}', target: 'query', name: 'sig' } });
  assert.equal(query.signature, Safe.crypto.hash('MD5', 'x=1', 'hex'));
  assert.match(query.url, /(?:\?|&)sig=([a-f0-9]{32})/);
  assert.equal(query.unresolved.includes('missing'), false);

  const body = await Engine.prepare({ url: '/v1', method: 'POST', body: '{"a":1}', headers: { 'Content-Type': 'application/json' }, sign: { algorithm: 'SHA256', source: '{{body}}', target: 'body', name: 'signature' } });
  assert.equal(JSON.parse(body.body).signature, body.signature);
});

test('script interpreter blocks ambient browser APIs and unsupported control flow', () => {
  assert.throws(() => Safe.execute('fetch("https://example.test")', { request: {} }), /不允许|未定义|只允许/);
  assert.throws(() => Safe.execute('while (true) { }', { request: {} }), /不支持|语法|未定义|只允许/);
  assert.throws(() => Safe.execute('pm.request.body.raw.constructor', { request: { body: '' } }), /不允许/);
});
