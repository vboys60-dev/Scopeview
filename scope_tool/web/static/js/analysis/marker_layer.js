// 圖上只做投影／命中與拖曳預覽，放開才送模型吸附。
import { createMarkerMenu, markerMenuItems } from './marker_menu.js';
import { markerModel } from './markers.js';
import { linear, nearestDist } from './plotcore.js';
import { rowOf } from './grids.js';
import { fmt } from '../fmt.js';
const inside = (r, x, y) => x >= r.l && x <= r.l + r.w && y >= r.t && y <= r.t + r.h;
export function markerPoints(model, state, r) {
  const X = linear(state.view.t0, state.view.t1, r.l, r.l + r.w);
  return model.rows().filter(p => p.channel.visible && Number.isFinite(p.value)).map(p => { const row = rowOf(r, p.channel.name); return { ...p,
    x: X(p.t), y: row.t + (5 - p.value / p.channel.scale - p.channel.position) * row.h / 10,
  }; }).filter(p => inside(rowOf(r, p.channel.name), p.x, p.y));
}
export function hitMarker(points, x, y) {
  return points.map(p => ({ p, d: Math.hypot(p.x - x, p.y - y) })).filter(p => p.d <= 6).sort((a, b) => a.d - b.d)[0]?.p ?? null;
}
export function nearestChannel(channels, cache, x, y, selected, r) {
  const hits = channels.filter(c => c.visible && (!r?.at || r.at(y).names.includes(c.name)) && cache.get(c.name)?.px).map(c => ({ name: c.name, d: nearestDist(cache.get(c.name).px, x, y, 8) })).filter(c => Number.isFinite(c.d)).sort((a, b) => a.d - b.d);
  return hits[0]?.name ?? selected;
}
/** 框以 CSS 像素配置；右上、左上、右下、左下，放不下才沿用短標籤。 */
export function markerCallout(p, row, measure) {
  const max = Math.min(220, row.w - 24, Math.max(p.x - row.l, row.l + row.w - p.x) - 14), h = 40, gap = 12, pad = 6;
  const shorten = text => {
    const chars = [...text];
    while (chars.length && measure(chars.join('') + '…') > max - 2 * pad) chars.pop();
    return measure(text) <= max - 2 * pad ? text : chars.join('') + '…';
  };
  if (max < 30 || row.h < h + gap) return null;
  const lines = [shorten(p.note || p.id), shorten(fmt(p.value, p.channel.unit))];
  const w = Math.max(...lines.map(measure)) + 2 * pad;
  for (const above of [true, false]) for (const right of [true, false]) {
    const x = right ? p.x + gap : p.x - gap - w, y = above ? p.y - gap - h : p.y + gap;
    if (x >= row.l + 2 && x + w <= row.l + row.w - 2 && y >= row.t + 2 && y + h <= row.t + row.h - 2)
      return { x, y, w, h, lines, endX: right ? x : x + w, endY: above ? y + h : y };
  }
  return null;
}
export function createMarkerLayer(canvas, ctx, geometry, cache, draw) {
  let drag = null; // 拖曳中的標記跟著滑鼠任意移動，放開才吸附到曲線取樣點
  const { store } = ctx, model = markerModel(ctx), menu = createMarkerMenu();
  const points = () => markerPoints(model, store.get(), geometry());
  const time = x => { const r = geometry(), v = store.get().view; return linear(v.t0, v.t1, r.l, r.l + r.w).inv(x); };
  const context = e => {
    const b = canvas.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
    if (!inside(geometry(), x, y) || !store.get().file) return;
    e.preventDefault();
    const st = store.get(), ch = nearestChannel(st.channels, cache, x, y, st.selected, geometry());
    menu.open(e.clientX, e.clientY, markerMenuItems(st, ch, time(x), hitMarker(points(), x, y), model));
  };
  canvas.addEventListener('contextmenu', context);
  const off = model.on(draw), offFile = store.on(['file'], menu.close);
  return {
    hit: (x, y) => hitMarker(points(), x, y),
    hover(x, y) { const p = hitMarker(points(), x, y); model.hover(p?.key ?? null); return p; },
    begin(p) { model.select(p.key, false); return p; },
    move(p, x, y) { const r = geometry(); drag = { key: p.key, x: Math.min(r.l + r.w, Math.max(r.l, x)), y: Math.min(r.t + r.h, Math.max(r.t, y)) }; model.preview(p.id, time(x)); },
    end(p, x, commit) { drag = null; model.preview(null); if (commit) model.move({ id: p.id, t: time(x) }); else model.refresh(); },
    remove() { const p = model.rows().find(p => p.key === model.selected); if (p) model.remove(p.id); },
    draw(g) {
      g.save(); g.setLineDash([]); g.font = '12.5px sans-serif'; g.textAlign = 'left'; g.textBaseline = 'bottom';
      for (const q of points()) {
        const p = drag?.key === q.key ? { ...q, x: drag.x, y: drag.y } : q;
        const active = model.selected === p.key || model.hovered === p.key;
        g.strokeStyle = p.channel.color; g.fillStyle = active ? '#fff' : p.channel.color; g.lineWidth = active ? 3 : 1;
        g.beginPath(); g.arc(p.x, p.y, active ? 6 : 4, 0, 2 * Math.PI); g.fill(); g.stroke();
        const box = markerCallout(p, rowOf(geometry(), p.channel.name), text => g.measureText(text).width);
        if (box) {
          g.beginPath(); g.moveTo(p.x, p.y); g.lineTo(box.endX, box.endY); g.stroke();
          g.fillStyle = '#18202b'; g.fillRect(box.x, box.y, box.w, box.h); g.strokeRect(box.x, box.y, box.w, box.h);
          g.fillStyle = active ? '#fff' : p.channel.color;
          box.lines.forEach((line, i) => g.fillText(line, box.x + 6, box.y + 17 + i * 17));
        } else g.fillText(`${p.id}${p.note ? ' ' + [...p.note].slice(0, 12).join('') : ''}`, p.x + 8, p.y - 5);
      }
      g.restore();
    },
    dispose() { menu.close(); offFile(); off(); canvas.removeEventListener?.('contextmenu', context); },
  };
}
