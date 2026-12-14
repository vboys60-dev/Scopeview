// 只使用記憶體 storage；驗換檔順序、錯誤、M1、Mem 與過期讀值。
import assert from 'node:assert/strict';
import { createStore } from './store.js';
import { markerModel } from './markers.js';
import { MARKS_PREFIX, loadMarkers, saveMarkers } from './marker_store.js';
const data = new Map(), messages = [], writes = [];
const storage = { getItem: k => data.get(k) ?? null, setItem(k, v) { writes.push(k); data.set(k, v); } };
globalThis.localStorage = storage;
const ui = { toast: t => messages.push(t) }, file = { path: '/temporary/a.h5', gen: 1 };
const channels = ['CH1', 'CH2'].map(name => ({ name, t0: 0, t1: 10, time_offset: 0, unit: 'V' }));
const points = [
  { id: 'M1', ch: '已移除', t: 3, link: true, note: '連動' },
  { id: 'M8', ch: 'CH1', t_src: 4, link: false, note: '完整註記', ref: 'M9', value: 999 },
  { id: 'M9', ch: 'CH2', t_src: 5, link: false, note: '', ref: null },
  { id: 'M10', ch: 'Mem1.CH1', t_src: 1, link: false, note: '' },
];
saveMarkers(file, points, ui);
assert.equal(JSON.parse(data.get(MARKS_PREFIX + file.path)).length, 3);
assert.ok(!data.get(MARKS_PREFIX + file.path).includes('value'));
let restored = loadMarkers(file, [channels[0]], ui);
assert.deepEqual(restored.map(p => p.id), ['M1', 'M8']);
assert.ok(!('ref' in restored[1])); assert.equal(messages.length, 1);
assert.deepEqual(loadMarkers(file, channels, ui)[2].ref, null);
const denied = { getItem() { throw Error('禁止讀'); }, setItem() { throw Error('禁止寫'); } };
const beforeNoPath = messages.length;
assert.deepEqual(loadMarkers({}, channels, ui, denied), []); saveMarkers(null, points, ui, denied);
assert.equal(messages.length, beforeNoPath);
for (const raw of ['{', '{}', 'null']) {
  data.set(MARKS_PREFIX + '/bad', raw);
  assert.deepEqual(loadMarkers({ path: '/bad' }, channels, ui), []);
}
loadMarkers(file, channels, ui, denied); saveMarkers(file, points, ui, denied);
assert.match(messages.at(-1), /儲存空間不足/);
saveMarkers(file, points, ui);
const store = createStore(), calls = [];
const bridge = { async call(name, p) {
  calls.push(name);
  return name === 'cursor_readout' ? { t1: p.t1 } : { available: true, position: { x1: p.x1, y1: p.x1 * 2 } };
} };
const model = markerModel({ store, bridge, ui });
// 分批更新：file 通知時仍是舊通道，必須等新檔的通道全到齊。
store.set({ file: { ...file, channels }, channels: [channels[0]], opening: true });
assert.deepEqual(store.get().markerTable, []);
const savedBefore = data.get(MARKS_PREFIX + file.path), writesBefore = writes.length;
store.set({ opening: false }); assert.deepEqual(store.get().markerTable, []);
assert.equal(data.get(MARKS_PREFIX + file.path), savedBefore);
store.set({ channels });
assert.deepEqual(store.get().markerTable.map(p => p.id), ['M1', 'M8', 'M9']);
assert.equal(writes.length, writesBefore, '還原不可寫掉原資料');
await model.refresh();
assert.equal(model.rows().find(p => p.id === 'M8').value, 8);
assert.ok(model.add({ ch: 'CH1', t: 6 })); assert.equal(store.get().markerTable.at(-1).id, 'M10');
model.note({ id: 'M10', note: '新註記' }); model.ref({ id: 'M10', ref: 'M8' });
const savedA = data.get(MARKS_PREFIX + file.path);
store.set({ file: { path: '/temporary/b.h5', gen: 2, channels }, channels });
assert.deepEqual(store.get().markerTable, []);
assert.equal(data.get(MARKS_PREFIX + file.path), savedA);
model.add({ ch: 'CH2', t: 2 });
store.set({ file: { ...file, gen: 3, channels }, channels }); await model.refresh();
assert.equal(store.get().markerTable.at(-1).note, '新註記');
assert.equal(model.rows().find(p => p.id === 'M10').value, 12);
model.remove('M8'); assert.ok(!store.get().markerTable.at(-1).ref);
store.set({ file: null, channels: [] });
store.set({ file: { ...file, gen: 4, channels }, channels });
assert.ok(!store.get().markerTable.some(p => p.id === 'M8'));
// 模擬重建前端模型，仍還原註記；沒有 path 不接觸 storage。
const again = createStore(); again.set({ file, channels });
const reopened = markerModel({ store: again, bridge, ui }); await reopened.refresh();
assert.equal(reopened.rows().find(p => p.id === 'M10').note, '新註記');
assert.ok(messages.every(t => !t.includes('undefined')));
console.log('marker_store self-check OK');

{ // 對不到通道的舊點在其他編輯後仍保留，流水號不撞。
  const { saveMarkers, lastSerial, MARKS_PREFIX } = await import('./marker_store.js');
  const data = new Map(), storage = { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v) };
  const file = { path: '/x.h5' }, pt = (id, ch) => ({ id, ch, t_src: 0, link: false, note: '' });
  saveMarkers(file, [pt('M2', 'CHAN1'), pt('M3', 'F1')], null, storage);
  saveMarkers(file, [pt('M4', 'CHAN1')], null, storage, [{ name: 'CHAN1' }]);
  const ids = JSON.parse(data.get(MARKS_PREFIX + file.path)).map(p => p.id);
  if (ids.join() !== 'M4,M3' || lastSerial(file, storage) !== 4) throw new Error('隱藏通道標記遺失或撞號 ' + ids);
  console.log('marker_store 隱藏通道保留 OK');
}
