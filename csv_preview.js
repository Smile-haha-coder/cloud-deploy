/* CSV parsing for local previews. Values are always kept as strings. */
function cdpCsvParse(text) {
  'use strict';
  const maxCells = 200000;
  const source = String(text ?? '').replace(/^\uFEFF/, '');
  if (!source) return [];
  const rows = [];
  let row = [], cells = 0, start = 0, state = 'start', parts = [];

  function addCell(value) {
    if (++cells > maxCells) throw new Error('CSV 单元格数量不能超过 20 万');
    row.push(value);
  }
  function addRow() {
    rows.push(row);
    row = [];
  }
  function finishCell(end) {
    if (state === 'afterQuote') addCell(parts.join(''));
    else addCell(source.slice(start, end));
    parts = [];
    state = 'start';
  }

  for (let i = 0; i < source.length; i++) {
    const ch = source[i];
    if (state === 'quoted') {
      if (ch === '"') {
        parts.push(source.slice(start, i));
        if (source[i + 1] === '"') {
          parts.push('"');
          start = ++i + 1;
        } else {
          state = 'afterQuote';
        }
      }
      continue;
    }
    if (ch === ',' || ch === '\r' || ch === '\n') {
      finishCell(i);
      if (ch !== ',') {
        addRow();
        if (ch === '\r' && source[i + 1] === '\n') i++;
      }
      start = i + 1;
    } else if (state === 'afterQuote') {
      throw new Error('CSV 引号后的字符无效');
    } else if (ch === '"') {
      if (state !== 'start') throw new Error('CSV 字段中的引号格式错误');
      state = 'quoted';
      start = i + 1;
    } else {
      state = 'plain';
    }
  }
  if (state === 'quoted') throw new Error('CSV 引号未闭合');
  // A record separator at EOF already completed the last row.
  if (start < source.length || state === 'afterQuote' || row.length) {
    finishCell(source.length);
    addRow();
  }
  return rows;
}

if (typeof module === 'object' && module.exports) module.exports = {cdpCsvParse};
