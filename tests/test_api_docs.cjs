'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '../frontend/external-api.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
function fixture() {
  const elements = {};
  const element = id => elements[id] ||= { value: '', textContent: '', type: 'text' };
  const context = vm.createContext({
    location: { origin: 'https://example.test' },
    navigator: { platform: 'Linux' },
    document: { getElementById: element },
    URLSearchParams, File:require('node:buffer').File, JSON, Set, Array, String, Number, Object, RegExp, encodeURIComponent,
  });
  // Omit page startup and network calls.
  const startup = script.lastIndexOf("byId('base-url').textContent");
  assert.ok(startup > 0);
  vm.runInContext(script.slice(0, startup), context);
  const set = (i, value, type = 'text') => Object.assign(element('arg-' + i), { value, type });
  set(0, 'https://example.test/artifact.tar.gz');
  Object.assign(set(1, '', 'file'), { files: [{ name: 'artifact.tar.gz' }] });
  set(2, 'releases');
  set(3, '[{"region":"CN","machine_roles":["worker"]}]');
  set(4, 'api'); set(5, '1.0');
  return { context, element, set };
}
const plain = value => JSON.parse(JSON.stringify(value));
test('publish URL mode produces JSON without hidden file or storage fields', () => {
  const { context: c } = fixture();
  c.DOC.publishMode = 'url';
  const result = c.urlAndBody();
  assert.equal(result.streamMode, false);
  assert.deepEqual(plain(result.body), {
    file_url: 'https://example.test/artifact.tar.gz',
    regions: [{ region: 'CN', machine_roles: ['worker'] }], service: 'api', version: '1.0'
  });
  assert.ok(!('file' in c.getValues()));
  assert.ok(!('business_id' in c.getValues()));
});
test('publish file mode produces multipart without URL', () => {
  const { context: c } = fixture();
  c.DOC.publishMode = 'file';
  const result = c.urlAndBody();
  assert.equal(result.streamMode, true);
  assert.equal(result.form.file.name, 'artifact.tar.gz');
  assert.equal(result.form.business_id, 'releases');
  assert.equal(result.form.regions, '[{"region":"CN","machine_roles":["worker"]}]');
  assert.ok(!('file_url' in result.form));
  assert.ok(!('file_url' in c.getValues()));
});
test('request examples follow selected publish mode', () => {
  const { context: c, element } = fixture();
  element('debug-key').value = 'secret';
  for (const mode of ['url', 'file']) for (const language of ['curl', 'python', 'java']) {
    c.DOC.publishMode = mode;
    c.DOC.code = language;
    c.renderSamples();
    const sample = element('code-sample').textContent;
    assert.match(sample, /deployments\/publish/);
    assert.match(sample, /secret/);
    if (mode === 'url') {
      assert.match(sample, /artifact\.tar\.gz/);
      assert.doesNotMatch(sample, /multipart\/form-data|@\.\/artifact/);
    } else {
      assert.doesNotMatch(sample, /https:\/\/example\.test\/artifact/);
      assert.match(sample, /artifact\.tar\.gz/);
    }
  }
});
test('other endpoints retain their own parameter handling', () => {
  const { context: c, set } = fixture();
  c.DOC.selected = 'status'; set(0, 'dep/a');
  assert.match(c.urlAndBody().url, /deployments\/dep%2Fa$/);
  c.DOC.selected = 'files'; set(0, 'releases'); set(1, '20');
  assert.match(c.urlAndBody().url, /files\?business_id=releases&limit=20$/);
  c.DOC.selected = 'collect'; set(0, 'CN'); set(1, '["worker"]'); set(2, '["overview"]');
  assert.deepEqual(plain(c.urlAndBody().body), { region: 'CN', machine_roles: ['worker'], sections: ['overview'] });
});
