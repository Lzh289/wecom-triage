/* Execute the real scripts with a small form DOM; no npm/runtime dependencies. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const web = path.join(__dirname, '..', 'wecom_triage', 'web');
const decode = s => String(s).replace(/&quot;/g, '"').replace(/&#39;/g, "'")
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');

class Element {
  constructor(attrs = '') {
    this.attrs = attrs;
    this.dataset = {};
    this.events = {};
    this.style = {};
    for (const match of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) {
      const [, name, value] = match;
      if (name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = decode(value);
      else this[name] = decode(value);
    }
    this.value ??= '';
    this.checked = /\bchecked\b/.test(attrs);
  }
  addEventListener(name, fn) { (this.events[name] ??= []).push(fn); }
  emit(name, target = this) { return Promise.all((this.events[name] || []).map(fn => fn({target}))); }
  closest(selector) {
    return selector === '[data-del-label]' && this.dataset.delLabel !== undefined ? this : null;
  }
  set innerHTML(html) {
    this.html = html;
    if (this.tag === 'select') {
      const options = [...html.matchAll(/<option([^>]*)>(.*?)<\/option>/gs)];
      const selected = options.find(m => /\bselected\b/.test(m[1])) || options[0];
      this.value = selected ? decode(selected[1].match(/value="([^"]*)"/)?.[1] ?? selected[2]) : '';
    } else if (this.parse) this.parse(html);
  }
  get innerHTML() { return this.html || ''; }
}

function environment() {
  const elements = new Map();
  const groups = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Element(`id="${id}"`));
    return elements.get(id);
  };
  const parse = (owner, html) => {
    const parsed = [];
    for (const match of html.matchAll(/<(input|select|textarea)\b([^>]*)(?:>([\s\S]*?)<\/\1>|>)/g)) {
      const [, tag, attrs, content] = match;
      const el = new Element(attrs);
      el.tag = tag;
      if (tag === 'select') el.innerHTML = content || '';
      if (tag === 'textarea') el.value = decode(content || '');
      if (el.id) elements.set(el.id, el);
      parsed.push(el);
    }
    groups.set(owner, parsed);
  };
  for (const id of ['form', 'label-rows', 'assign-rows']) get(id).parse = html => parse(id, html);
  const document = {
    getElementById: get,
    querySelectorAll(selector) {
      const all = [...groups.values()].flat();
      if (selector === '[data-lb="name"]') return all.filter(e => e.dataset.lb === 'name');
      const key = selector === '[data-lb]' ? 'lb' : 'assign';
      return all.filter(e => e.dataset[key] !== undefined);
    },
    addEventListener() {},
  };
  const intervals = [];
  const requests = [];
  let payload = {config: {
    version: 2, sensitivity: 'balanced', tiers: {p0: 91, p1: 71, p2: 41},
    labels: {Old: {base: 50, sla_minutes: 60, notify: 'always', muted: true},
             New: {base: 80, sla_minutes: 30, notify: 'silent'}},
    default_label: 'Old', assignments: {a: 'Old'}, tag_mapping: {tag: 'Old'},
    quiet_hours: {enabled: true, from: '22:30', to: '08:00', except_labels: ['Old']},
    group_defaults: {}, keywords: {}, staleness: {},
  }, known_sessions: [{username: 'a', name: 'A'}], sessions: [], collecting: true};
  const ctx = vm.createContext({document, location: {search: ''}, URLSearchParams,
    setTimeout: () => 1, clearTimeout() {}, setInterval: fn => { intervals.push(fn); },
    playIntro() {}, renderColumns() {}, toast() {},
    esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;'),
    api: async (url, body) => {
      requests.push({url, body});
      return JSON.parse(JSON.stringify(payload));
    },
  });
  const html = fs.readFileSync(path.join(web, 'setup.html'), 'utf8');
  vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], ctx);
  return {ctx, document, get, intervals, requests, payload};
}

async function run() {
  let passed = 0;
  async function test(name, fn) {
    await fn();
    passed++;
    console.log('ok - ' + name);
  }
  const boot = async () => {
    const env = environment();
    await new Promise(resolve => setImmediate(resolve));
    return env;
  };
  const read = env => JSON.parse(vm.runInContext('JSON.stringify(collectConfig())', env.ctx));

  await test('unsaved assignment survives adding a label', async () => {
    const e = await boot();
    const select = e.document.querySelectorAll('[data-assign]')[0];
    select.value = 'New';
    await e.get('form').emit('change', select);
    await e.get('form').emit('click', new Element('id="btn-add-label"'));
    assert.equal(read(e).assignments.a, 'New');
  });
  await test('renaming migrates assignments, default, tag mapping and quiet exceptions', async () => {
    const e = await boot();
    const input = e.document.querySelectorAll('[data-lb="name"]')[0];
    input.value = 'Renamed';
    await e.get('form').emit('input', input);
    const cfg = read(e);
    assert.equal(cfg.assignments.a, 'Renamed');
    assert.equal(cfg.default_label, 'Renamed');
    assert.equal(cfg.tag_mapping.tag, 'Renamed');
    assert.deepEqual(cfg.quiet_hours.except_labels, ['Renamed']);
    assert.equal(cfg.labels.Renamed.notify, 'always');
  });
  await test('deleting default label removes stale references', async () => {
    const e = await boot();
    await e.get('form').emit('click', new Element('data-del-label="0"'));
    const cfg = read(e);
    assert.equal(cfg.default_label, 'New');
    assert.deepEqual(cfg.assignments, {});
    assert.deepEqual(cfg.tag_mapping, {});
    assert.deepEqual(cfg.quiet_hours.except_labels, []);
    assert.equal(cfg.labels.Old, undefined);
  });
  await test('sensitivity change selects preset while untouched custom tiers survive', async () => {
    const e = await boot();
    assert.equal(read(e).tiers.p0, 91);
    const select = e.get('f-sensitivity');
    select.value = 'strict';
    await e.get('form').emit('change', select);
    assert.equal(read(e).tiers, undefined);
    assert.equal(read(e).sensitivity, 'strict');
  });
  await test('unmute and clearing assignments are explicit replacements', async () => {
    const e = await boot();
    const checkbox = e.document.querySelectorAll('[data-lb]').find(el => el.dataset.lb === 'muted');
    checkbox.checked = false;
    await e.get('form').emit('input', checkbox);
    e.document.querySelectorAll('[data-assign]')[0].value = '';
    await vm.runInContext('doPreview()', e.ctx);
    const req = e.requests.at(-1);
    assert.equal(req.body.mode, 'replace');
    assert.equal(req.body.config.labels.Old.muted, false);
    assert.equal(req.body.config.labels.Old.notify, 'always');
    assert.equal(Object.keys(req.body.config.assignments).length, 0);
  });
  await test('background collection adds sessions without discarding form edits', async () => {
    const e = await boot();
    e.document.querySelectorAll('[data-assign]')[0].value = 'New';
    e.get('f-group-base').value = '17';
    e.payload.known_sessions.push({username: 'b', name: 'B'});
    await e.intervals[0]();
    assert.equal(e.document.querySelectorAll('[data-assign]').length, 2);
    assert.equal(read(e).assignments.a, 'New');
    assert.equal(read(e).group_defaults.base, 17);
  });
  await test('blank and duplicate names fail before saving', async () => {
    const e = await boot();
    const input = e.document.querySelectorAll('[data-lb="name"]')[0];
    input.value = '';
    assert.throws(() => read(e));
    input.value = 'New';
    assert.throws(() => read(e));
  });
  await test('shared HTTP helper bootstraps token for concurrent mutations', async () => {
    const calls = [];
    const ctx = vm.createContext({fetch: async (url, options) => {
      calls.push({url, options});
      return {ok: true, json: async () => url === '/api/bootstrap' ? {token: 'token'} : {ok: true}};
    }});
    vm.runInContext(fs.readFileSync(path.join(web, 'common.js'), 'utf8'), ctx);
    await vm.runInContext('Promise.all([api("/api/config", {}), api("/api/handle", {})])', ctx);
    assert.equal(calls.filter(c => c.url === '/api/bootstrap').length, 1);
    assert.equal(calls[1].options.headers['X-Triage-Token'], 'token');
    assert.equal(calls[2].options.headers['Content-Type'], 'application/json');
  });
  console.log(`${passed} frontend regressions passed`);
}

run().catch(error => { console.error(error); process.exitCode = 1; });
