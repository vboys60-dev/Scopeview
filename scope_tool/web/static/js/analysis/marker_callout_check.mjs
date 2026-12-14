// 框幾何直接驗產品函式；canvas 像素及事件另由瀏覽器驗收。
import assert from 'node:assert/strict';
import { markerCallout, createMarkerLayer } from './marker_layer.js';
import { gridRows } from './grids.js';
import { createStore } from './store.js';
import { markerModel } from './markers.js';
const measure = text => [...text].length * 7;
for (const n of [1, 4]) for (const row of gridRows({ l: 84, t: 8, w: 650, h: 600 }, { n, assign: {} }, [])) {
  for (const fx of [0, 0.5, 1]) for (const fy of [0, 0.5, 1]) {
    const p = { id: 'M2', x: row.l + row.w * fx, y: row.t + row.h * fy, note: '很長的完整註記'.repeat(100), value: .003, channel: { unit: 'A' } };
    const b = markerCallout(p, row, measure);
    assert.ok(b); assert.ok(b.x >= row.l && b.y >= row.t && b.x + b.w <= row.l + row.w && b.y + b.h <= row.t + row.h);
    assert.ok(b.w <= 220); assert.ok(b.lines[0].endsWith('…')); assert.equal(b.lines[1], '3 mA');
  }
}
const p = { id: 'M2', x: 50, y: 50, note: '', value: 2, channel: { unit: 'V' } };
assert.equal(markerCallout(p, { l: 0, t: 0, w: 30, h: 25 }, measure), null);
const box = markerCallout({ ...p, x: 100, y: 100 }, { l: 0, t: 0, w: 400, h: 200 }, measure);
assert.equal(box.lines[0], 'M2'); assert.equal(box.lines[1], '2 V');
assert.ok(box.x > 100 && box.y < 100);
// 呼叫真正 draw，驗框／引線／完整單位、選取加粗及放不下時的舊標籤。
const store = createStore(), texts = [], boxes = [], widths = [];
store.set({ file: { gen: 1 }, channels: [{ name: 'CH1', visible: true, scale: 1, position: 0, unit: 'A', color: '#fc0', t0: 0, t1: 1 }], view: { t0: 0, t1: 1 } });
const ctx = { store, bridge: { async call(n, p) { return { available: true, position: { x1: p.x1, y1: .003 } }; } } };
const model = markerModel(ctx);
let row = { l: 0, t: 0, w: 400, h: 200 }, lines = 0;
const canvas = { addEventListener() {}, removeEventListener() {} };
const layer = createMarkerLayer(canvas, ctx, () => row, new Map(), () => {});
const g = { save() {}, restore() {}, setLineDash() {}, beginPath() {}, arc() {}, fill() {}, moveTo() {},
  lineTo() { lines++; }, stroke() { widths.push(this.lineWidth); }, fillText(t) { texts.push(t); },
  fillRect() {}, strokeRect(...r) { boxes.push(r); widths.push(this.lineWidth); }, measureText: t => ({ width: measure(t) }) };
model.add({ ch: 'CH1', t: .5 }); await model.refresh();
model.note({ id: 'M2', note: '長註記'.repeat(100) }); layer.draw(g);
assert.equal(boxes.length, 1); assert.equal(lines, 1); assert.equal(texts.at(-1), '3 mA'); assert.ok(texts[0].endsWith('…'));
model.select('M2:CH1', false); layer.draw(g); assert.equal(widths.at(-1), 3);
row = { l: 0, t: 0, w: 30, h: 25 }; layer.draw(g);
assert.equal(boxes.length, 2); assert.equal(texts.at(-1), 'M2 ' + [...'長註記'.repeat(100)].slice(0, 12).join(''));
store.set({ file: null, channels: [] }); layer.dispose();
console.log('marker_callout self-check OK');
