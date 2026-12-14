// 前端保存目前頻率視窗的頻譜快照，供兩個 FFT 窗格共用。
import { fmt } from '../fmt.js';
import { chLabel } from './alias.js';
export const list = [];
const listeners = new Set(), colors = ['#ff5ca8', '#39d9ff', '#ffb347', '#b68cff'];
let serial = 0, epoch = 0, bound = null, off = null, generation;
const notify = () => { for (const fn of listeners) fn(); };
export function clear() { epoch++; list.length = 0; notify(); }
export function on(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export function visible(unit) { return unit === '°' ? [] : list.filter(item => item.unit === unit); }
export function bind(ctx) {
  if (bound === ctx.store) return;
  off?.(); clear(); bound = ctx.store; generation = bound.get().file?.gen;
  off = bound.on(['file'], st => {
    if (!st.file || st.file.gen !== generation) { generation = st.file?.gen; clear(); }
  });
}
export async function pin(ctx) {
  bind(ctx);
  const st = ctx.store.get(), r = st.fftResult, gen = st.file?.gen, version = epoch;
  if (!st.file || !r?.ok || !r.spectrum_id || ctx.fftRunner?.dirty) return;
  const view = st.fftView ?? { f0: r.f_min, f1: r.f_max };
  const start = Math.max(r.f_min, view.f0), end = Math.min(r.f_max, view.f1), f0 = Math.max(r.df, start), common = { id: r.spectrum_id, f1: end, px: 16384 };
  if (!(f0 > 0) || !(f0 < end)) throw new Error('頻譜頻率範圍無法建立對數快照');
  // ponytail: 疊圖快照每個頻率軸最多擷取 16384 px，放大時解析度受此上限限制。
  const n = serial++, meta = r.requestMeta;
  const [lin, log] = await Promise.all([
    ctx.bridge.fetchSpectrum({ ...common, f0: start, log: false }),
    ctx.bridge.fetchSpectrum({ ...common, f0, log: true }),
  ]);
  if (version !== epoch || bound !== ctx.store || ctx.store.get().file?.gen !== gen) return;
  const src = meta?.source ?? '', dx = meta?.dx?.[src];
  const label = [`疊圖 ${n + 1}`, chLabel(st.channels, src), meta?.range ? meta.range.map(x => fmt(x, 's', 5)).join('～') : '全部', dx ? `dx ${fmt(dx, 's', 5)}` : '', `RBW ${fmt(r.rbw, 'Hz', 4)}`].filter(Boolean).join('｜');
  const clip = (e, a) => { const ids = Array.from({ length: e.n }, (_, i) => i).filter(i => e.x[i] >= a && e.x[i] <= end); return { ...e, n: ids.length, x: ids.map(i => e.x[i]), lo: ids.map(i => e.lo[i]), hi: ids.map(i => e.hi[i]) }; };
  list.push({ order: n, label, color: colors[n % colors.length], unit: r.unit, lin: clip(lin, start), log: clip(log, f0), f0: start, f1: end });
  list.sort((a, b) => a.order - b.order);
  if (list.length > 4) list.shift();
  notify();
}
