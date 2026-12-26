const fs = require('fs');
const s = fs.readFileSync('index.html', 'utf8');
const open = (s.match(/<div\b/gi) || []).length;
const close = (s.match(/<\/div>/gi) || []).length;
console.log({ open, close, diff: open - close });
const ids = ['page-dashboard','page-bastion','page-upload','page-minio','page-deploy','page-logs','page-terminal','page-monitor','page-config'];
for (const id of ids) {
  const n = (s.match(new RegExp('id="' + id + '"', 'g')) || []).length;
  console.log(id, n);
}
// find unclosed around minio: count divs from page-minio start to page-deploy
const a = s.indexOf('id="page-minio"');
const b = s.indexOf('id="page-deploy"');
const chunk = s.slice(a, b);
const o2 = (chunk.match(/<div\b/gi) || []).length;
const c2 = (chunk.match(/<\/div>/gi) || []).length;
console.log('minio-to-deploy divs', { open: o2, close: c2, diff: o2 - c2 });
