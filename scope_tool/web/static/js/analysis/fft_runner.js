// FFT 工作排程與峰快取接線；沿用既有契約，不更動頻譜後端。
import { fftMarkerModel } from './fft_markers.js';
const num = Number.isFinite;
export const rangeOf = (st) => (st.rangeMode === "cursors" && num(st.cursors.x1) && num(st.cursors.x2) ? [st.cursors.x1, st.cursors.x2] : null);
const dxOf = (chs) => Object.fromEntries(chs.map((c) => [c.name, c.time_offset || 0]));
/** FFT 參數；阻抗 Ω 缺或 ≤0 回 null。 */
export function fftParams(st, p, catalog) {
  const imp = (catalog.fft_impedances ?? [])[p.imp]?.[1] ?? p.manualR;
  if (!(imp > 0) || !st.file || !p.source) return null;
  return { source: p.source, range: rangeOf(st), dx: dxOf(st.channels), window: p.window, unit: p.unit, r_ohm: imp, peak_count: p.peakCount, peak_level: p.peakLevel, peak_sort: p.peakSort, rbw: p.unit === 'Phase' ? null : p.rbw ?? (rangeOf(st) ? null : p.autoRbw) ?? null, vbw: p.unit === 'Phase' ? null : p.vbw ?? null, phase_ref: p.unit === 'Phase' ? p.phaseRef ?? null : null, unwrap: p.unit === 'Phase' ? !!p.unwrap : false };
}

/** FFT 控制器（不碰 DOM）：參數或範圍變動 → 防抖 → bridge.job("fft")；過期結果丟棄；結果帶 peak_level 供 cursors.js 的 RF 使用。 */
export function createFft({ store, bridge }, catalog, p, { delay = 150, onError = () => {}, onReset = () => {}, onBusy = () => {} } = {}) {
  const markers = fftMarkerModel({ store }, p); markers.bind(p);
  let dirty = true, pending = false;
  let token = 0, timer = null, lastGen = store.get().file?.gen;
  // 最多 1 件在途（busy）；queued＝完成後要再送；manual＝待送中含使用者手動觸發。
  let busy = false, queued = false, manual = false;
  /** manual＝使用者手動觸發（可用 modal）；自動重跑失敗只 toast 並在 FFT 窗格顯示原因，不擋畫面。 */
  async function run(fromUser = false) {
    clearTimeout(timer); timer = null;
    manual ||= fromUser;
    if (busy) { token++; queued = pending = true; return; } // 在途結果作廢，完成後以最新狀態送
    const byUser = manual; manual = false;
    const my = ++token, st = store.get(), gen = st.file?.gen, raw = p.on ? fftParams(st, p, catalog) : null;
    if (raw) markers.resistance(raw.r_ohm);
    const args = raw ? markers.request(raw) : null;
    if (!args) { pending = false; store.set({ fftResult: null, rfPos: null }, "program"); return onBusy(); }
    dirty = false; pending = busy = true;
    try {
      const r = await bridge.job("fft", args);
      if (my !== token || store.get().file?.gen !== gen || (r.gen !== undefined && r.gen !== gen)) { if (my === token) markers.cancel(); return; }
      markers.accept(r, args);
      pending = false;
      store.set({ fftResult: { ...r, requestMeta: { source: args.source, range: args.range, dx: args.dx }, peak_level: markers.state().level }, ...(r.unit === "°" ? { rfPos: null } : {}) }, "program"); // Phase 無 RF
    } catch (e) { if (my === token) { markers.fail(); onError(e, byUser); store.set({ fftResult: { ok: false, reason: e.message, spectrum_id: null, peaks: [] } }, "program"); } }
    finally {
      busy = false;
      if (queued) { queued = false; await run(); }
      else if (my === token) { pending = false; onBusy(); }
    }
  }
  const supersede = () => { if (pending || timer) dirty = true; token++; pending = queued = false; clearTimeout(timer); timer = null; markers.cancel(); };
  const invalidate = () => { supersede(); manual = false; };
  // 重新排程保留待送的手動旗標；FFT 已關閉就一併清掉。
  const schedule = (wait = delay) => { dirty = true; supersede(); if (p.on) timer = setTimeout(() => run(false), wait); else manual = false; onBusy(); };
  const ensure = () => { if (p.on && !pending && !timer && (dirty || !store.get().fftResult)) schedule(); };
  let markerSig = JSON.stringify([markers.state().level, markers.state().unit]);
  store.on(['fftMarker'], () => {
    const s = markers.state(), next = JSON.stringify([s.level, s.unit]);
    if (next === markerSig) return;
    markerSig = next;
    const args = fftParams(store.get(), p, catalog);
    if (args && markers.needs(args)) schedule();
  });
  const signature = st => JSON.stringify([st.file?.gen, st.dataRev, st.rangeMode, st.cursors.x1, st.cursors.x2, dxOf(st.channels)]);
  let sig = signature(store.get()), gateSig = JSON.stringify(rangeOf(store.get()));
  store.on(["file", "dataRev", "rangeMode", "cursors", "channels"], (st) => {
    if ((st.file?.gen) !== lastGen) { // 開新檔或關檔：FFT 勾選重置為關閉，進行中的 job 失效
      lastGen = st.file?.gen; p.on = false; invalidate(); dirty = true; store.set({ fftResult: null, rfPos: null }, "program"); onReset();
    }
    const gate = JSON.stringify(rangeOf(st));
    if (gate !== gateSig) { gateSig = gate; p.autoRbw = null; }
    const s = signature(st);
    if (s === sig) return;
    sig = s;
    schedule();
  });
  return { run, schedule, invalidate, ensure, get dirty() { return dirty || pending; } };
}

