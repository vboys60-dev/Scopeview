// 真橋接 mock job、對話框參數、套色與世代的 de-embedding 自檢。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { makeBridge } from '../bridge.js';
import { createMock } from '../mock_backend.js';
import { deembedParams, openDeembed } from './deembed_dialog.js';
import { applyMathChannel } from './toolbar.js';
import { createStore } from './store.js';
import * as fmt from '../fmt.js';
import * as scales from './scales.js';

const contract = JSON.parse(readFileSync(new URL('../../api_contract.json', import.meta.url)));
assert.equal(contract.version, 2);
const spec = contract.methods.deembed;
assert.equal(spec.job, true); assert.equal(spec.returns, 'DeembedResult'); assert.equal(spec.lock, false);
assert.deepEqual(spec.params.map(p => p.name), ['a', 'path', 'mode', 'bw', 'remove_delay', 'max_boost_db']);
const base = { a: 'CHAN1', path: ' /tmp/model.s2p ', mode: 'deembed', bw: '', remove_delay: false, capped: true, cap: '20' };
const params = deembedParams(base, fmt);
assert.deepEqual(params, { a: 'CHAN1', path: '/tmp/model.s2p', mode: 'deembed', bw: null, remove_delay: false, max_boost_db: 20 });
assert.equal(deembedParams({ ...base, capped: false, cap: 'bad' }, fmt).max_boost_db, null);
assert.equal(deembedParams({ ...base, bw: '200M' }, fmt).bw, 200e6);
for (const bw of ['0', '-1', 'Infinity', 'NaN']) assert.throws(() => deembedParams({ ...base, bw }, fmt));
for (const cap of ['', '-1', 'Infinity']) assert.throws(() => deembedParams({ ...base, cap }, fmt));
assert.throws(() => deembedParams({ ...base, path: 'a.csv' }, fmt));
const m = createMock({ eventFirst: true }), b = makeBridge(m, true);
const file = await b.job('open_waveform', { path: '/mock/main.h5' });
let r = await b.job('deembed', params);
assert.equal(r.name, 'F1'); assert.equal(r.gen, file.gen); assert.equal(r.unit, 'V'); assert.equal(r.derived, true);
assert.equal(r.vmax, file.channels[0].vmax * 2);
await b.job('math', { op: '反相', a: 'CHAN1', b: null, param: 0 });
r = await b.job('deembed', { ...params, mode: 'embed', max_boost_db: null });
assert.equal(r.name, 'F3'); assert.equal(r.vmax, file.channels[0].vmax * .5);
await b.call('remove_channel', { name: r.name });
assert.equal((await b.job('deembed', { ...params, max_boost_db: 0 })).name, 'F4');
for (const patch of [{ bw: 0 }, { bw: Infinity }, { bw: true }, { mode: 'bad' }, { max_boost_db: -1 }, { path: 'bad.csv' }]) {
  await assert.rejects(b.job('deembed', { ...params, ...patch }));
}
const slow = createMock({ delay: 15 }), bs = makeBridge(slow, true);
await bs.job('open_waveform', { path: '/a.h5' });
const pending = bs.job('deembed', params); await bs.call('close_waveform', {});
await assert.rejects(pending, e => e.code === 'STALE');
const store = createStore(); store.set({ file, channels: [] });
applyMathChannel(store, r, ['#abc'], scales);
assert.equal(store.get().channels.length, 1);
const channel = store.get().channels[0];
assert.deepEqual([channel.scale, channel.position], scales.autoScale(r.vmin, r.vmax, r.unit));
assert.equal(channel.color, '#abc');
applyMathChannel(store, { ...r, gen: r.gen + 1, name: 'F5' }, ['#def'], scales);
assert.equal(store.get().channels.length, 1);
// 建立真對話框內容，走既有 pickPath、job 與 applyMathChannel。
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.value = ''; }
  append(...nodes) { this.children.push(...nodes); }
}
globalThis.document = { createElement: tag => new Element(tag) };
globalThis.Option = class { constructor(text, value) { this.textContent = text; this.value = value; } };
const body = new Element('div'), calls = [], errors = [];
const ctx = { store, fmt, scales, appState: { native_dialogs: true, catalog: { channel_colors: ['#123'] } },
  bridge: { job: async (name, p) => { calls.push([name, p]); return { ...r, name: 'F10' }; } },
  ui: { pickPath: async (...a) => { calls.push(['pick', ...a.slice(1)]); return '/tmp/test.s2p'; }, showError: e => errors.push(e) } };
const flatten = e => [e, ...e.children.flatMap(n => n instanceof Element ? flatten(n) : [n])];
await openDeembed(ctx, async (_title, build) => {
  const get = build(body), nodes = flatten(body), field = n => nodes.find(e => e.dataset?.deembed === n);
  assert.ok(nodes.some(e => e.textContent === '只用 S21，假設兩端匹配'));
  assert.equal(field('cap').value, '20'); assert.equal(field('capped').checked, true);
  await nodes.find(e => e.tag === 'button').onclick();
  assert.equal(field('path').value, '/tmp/test.s2p');
  field('mode').value = 'embed'; field('capped').checked = false; field('capped').onchange();
  assert.equal(field('cap').disabled, true); field('bw').value = '10M';
  return get();
}, applyMathChannel);
assert.deepEqual(errors, []); assert.equal(calls[0][0], 'pick');
assert.deepEqual(calls[1], ['deembed', { a: 'F3', path: '/tmp/test.s2p', mode: 'embed', bw: 10e6, remove_delay: false, max_boost_db: null }]);
assert.equal(store.get().channels.at(-1).name, 'F10');
console.log('deembed self-check OK');
process.exit(0);
