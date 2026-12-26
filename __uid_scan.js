const fs = require('fs');
const s = fs.readFileSync('index.html', 'utf8');
const uidPos = s.indexOf('const uid=');
const before = s.slice(0, uidPos);
const lines = before.split(/\n/);
console.log('lines before uid:', lines.length);
lines.forEach((l, i) => {
  if (!/\buid\s*\(/.test(l)) return;
  if (/const uid\s*=/.test(l)) return;
  console.log(i + 1, l.trim().slice(0, 140));
});
// also check escH used at top-level before definition
const escPos = s.indexOf('function escH');
const beforeEsc = s.slice(0, escPos);
beforeEsc.split(/\n/).forEach((l, i) => {
  if (/escH\s*\(/.test(l) && !/function escH/.test(l) && !/^\s*\/\//.test(l) && !/function |=>/.test(l) && /^(let|const|var|moState|[a-z])/.test(l.trim())) {
    // top-level call only
  }
});
// Find any immediate invocation errors - search for patterns at column 0 that aren't function/let/const/comment
console.log('--- top-level statements containing escH before def (non-function) ---');
beforeEsc.split(/\n/).forEach((l, i) => {
  if (!/escH\s*\(/.test(l)) return;
  const t = l.trim();
  if (t.startsWith('function') || t.startsWith('//') || t.startsWith('*') || t.startsWith('return') || t.includes('=>') || t.startsWith('if') || t.startsWith('else') || t.startsWith('const ') || t.startsWith('let ') || t.includes('innerHTML') || t.includes('map(') || t.includes('${')) return;
  // likely inside function body if indented
  if (l.startsWith(' ') || l.startsWith('\t')) return;
  console.log(i + 1, t.slice(0, 140));
});
