'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {cdpCsvParse} = require('../frontend/csv_preview.js');

test('parses BOM, CRLF, quoted separators and escaped quotes without conversion', () => {
  assert.deepEqual(cdpCsvParse('\uFEFFid,name,note\r\n12345678901234567890,"a,b","one\r\ntwo ""quoted"""\r\n'), [
    ['id', 'name', 'note'], ['12345678901234567890', 'a,b', 'one\r\ntwo "quoted"']
  ]);
});

test('preserves empty cells and records without adding a row for a final newline', () => {
  assert.deepEqual(cdpCsvParse(''), []);
  assert.deepEqual(cdpCsvParse('a,,\n\n,\n'), [['a', '', ''], [''], ['', '']]);
  assert.deepEqual(cdpCsvParse('a,'), [['a', '']]);
  assert.deepEqual(cdpCsvParse('""'), [['']]);
  assert.deepEqual(cdpCsvParse('a\rb'), [['a'], ['b']]);
});

test('reports malformed quotes and enforces the cell limit', () => {
  assert.throws(() => cdpCsvParse('a,"unfinished'), /引号未闭合/);
  assert.throws(() => cdpCsvParse('a"b'), /引号格式错误/);
  assert.throws(() => cdpCsvParse('"a"b'), /引号后的字符无效/);
  assert.equal(cdpCsvParse(','.repeat(199999))[0].length, 200000);
  assert.throws(() => cdpCsvParse(','.repeat(200000)), /20 万/);
});

test('exposes the parser as a browser global', () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(require.resolve('../frontend/csv_preview.js'), 'utf8'), context);
  assert.equal(context.cdpCsvParse('a,b')[0][1], 'b');
});
