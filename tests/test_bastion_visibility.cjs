'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'index.html'), 'utf8');
function declared(name) {
  const start = html.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `${name} is declared`);
  return html.slice(start, html.indexOf('\n}', start) + 2);
}

test('bastion visibility hides unconfigured and private machines from other users', () => {
  const ctx = {active: 'bob', groups: ['ops-b'], admin: false, CFG: {regions: {}}};
  ctx.getActiveUserId = () => ctx.active;
  ctx.getActiveUser = () => ({group_ids: ctx.groups});
  ctx.isAdmin = () => ctx.admin;
  vm.createContext(ctx);
  for (const fn of ['normalizeMchVisibility', 'normalizeRgnVisibility', 'mchAclIdList', 'canSeeMachine']) vm.runInContext(declared(fn), ctx);

  assert.equal(ctx.canSeeMachine({visibility: 'private', owner_user_id: 'alice'}), false);
  assert.equal(ctx.canSeeMachine({}), false);
  assert.equal(ctx.canSeeMachine({visibility: 'public'}), true);
  assert.equal(ctx.canSeeMachine({visibility: 'user', visibility_user_ids: ['bob']}), true);
  assert.equal(ctx.canSeeMachine({visibility: 'user', visibility_user_ids: ['carol']}), false);
  assert.equal(ctx.canSeeMachine({visibility: 'group', visibility_group_ids: ['ops-a']}), false);
  assert.equal(ctx.canSeeMachine({visibility: 'group', visibility_group_ids: ['ops-b']}), true);
  ctx.admin = true;
  assert.equal(ctx.canSeeMachine({visibility: 'private'}), true);
});

test('session cache fallback filters rows by the current machine visibility scope', () => {
  const ctx = {active: 'bob', groups: ['ops-b'], admin: false, CFG: {regions: {
    AP: {machines: [
      {role: 'private', visibility: 'private', owner_user_id: 'alice'},
      {role: 'public', visibility: 'public'},
    ]},
  }}};
  ctx.getActiveUserId = () => ctx.active;
  ctx.getActiveUser = () => ({group_ids: ctx.groups});
  ctx.isAdmin = () => ctx.admin;
  vm.createContext(ctx);
  for (const fn of ['normalizeMchVisibility', 'normalizeRgnVisibility', 'mchAclIdList', 'canSeeMachine', 'filterSessionsByMachineVisibility']) {
    vm.runInContext(declared(fn), ctx);
  }
  const visible = ctx.filterSessionsByMachineVisibility([
    {id: 'private-session', region: 'AP', role: 'private'},
    {id: 'public-session', region: 'AP', role: 'public'},
    {id: 'missing-machine-session', region: 'EU', role: 'worker'},
  ]);
  assert.deepEqual(Array.from(visible, row => row.id), ['public-session']);
});

test('user and bastion editors expose group membership and explicit visibility scopes', () => {
  assert.match(html, /id="um-user-groups"/);
  assert.match(html, /id="um-group-list-tb"/);
  assert.match(html, /\['user','指定用户'\]/);
  assert.match(html, /\['group','指定用户组'\]/);
  assert.match(html, /\['public','所有用户'\]/);
});

test('a separately owned machine remains private in a shared region until its owner grants access', () => {
  const ctx = {active: 'alice', groups: [], admin: false, CFG: {regions: {
    AP: {owner_user_id: 'alice', visibility: 'public'},
  }}};
  ctx.getActiveUserId = () => ctx.active;
  ctx.getActiveUser = () => ({group_ids: ctx.groups});
  ctx.isAdmin = () => ctx.admin;
  vm.createContext(ctx);
  for (const fn of ['normalizeMchVisibility', 'normalizeRgnVisibility', 'mchAclIdList', 'canSeeMachine']) vm.runInContext(declared(fn), ctx);
  const machine = {region: 'AP', role: 'worker', owner_user_id: 'bob', visibility: 'private'};
  assert.equal(ctx.canSeeMachine(machine, 'AP'), false);
  ctx.active = 'bob';
  assert.equal(ctx.canSeeMachine(machine, 'AP'), true);
  ctx.active = 'alice';
  machine.visibility = 'user';
  machine.visibility_user_ids = ['alice'];
  assert.equal(ctx.canSeeMachine(machine, 'AP'), true);
});
