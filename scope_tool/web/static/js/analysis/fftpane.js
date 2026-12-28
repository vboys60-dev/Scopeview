import { createFftMarkerLayer } from './fft_marker_layer.js';
import { fftManualModel } from './fft_manual.js';
import { fftMarkerModel } from './fft_markers.js';
import * as overlay from './fft_overlay.js';
import { getFftState } from './fft_state.js';
// FFT 頻譜窗格：顯示 store.fftResult（由 L5 以 fft job 寫入）；頻譜資料走 /fft 二進位。
// 對數軸、峰值標記、RF 位置（store.rfPos）；RF 操作只發 rf.intent。FFT 參數控制列由 L5 掛在 .analysis__fftbar。
import { linear, logmap, niceTicks, logTicks, tickLabel, envPixels, drawPixels, makeLatest, debounce, createCanvas, drawGrid, plotColors, wheelFactor } from "./plotcore.js";

export const MARGIN = { l: 64, t: 8, r: 24, b: 22 };
/** 視窗夾限：保留跨度並平移入界；不足 minSpan 時擴大，反向／非有限回全頻寬。 */
export function clampView(view, { nyq, minSpan }) {
  if (!view || !(nyq > 0) || !Number.isFinite(nyq)) return null;
  const { f0, f1 } = view;
  if (!Number.isFinite(f0) || !Number.isFinite(f1) || f0 >= f1) return null;
  const width = Math.min(nyq, Math.max(f1 - f0, Math.min(nyq, Math.max(0, minSpan || 0))));
  const start = Math.max(0, Math.min(f0, nyq - width));
  return { f0: start, f1: start + width };
}
/** 四欄聯動：先保住輸入值，再推導另一端；Center 碰邊縮跨度，Span 碰邊移中心。 */
export function applySpanEdit(view, edit, { nyq, minSpan }) {
  if (!(nyq > 0) || !Number.isFinite(nyq)) return null;
  const m = Math.min(nyq, Math.max(0, minSpan || 0)), limit = (v, lo, hi) => Math.max(lo, Math.min(v, hi));
  const v = clampView(view, { nyq, minSpan: m }) ?? { f0: 0, f1: nyq };
  let { f0, f1 } = v;
  const [key, value] = Object.entries(edit)[0] ?? [];
  if (!Number.isFinite(value) || value <= 0) return v;
  if (key === 'start') { f0 = limit(value, 0, nyq - m); f1 = Math.max(f1, f0 + m); }
  if (key === 'stop') { f1 = limit(value, m, nyq); f0 = Math.min(f0, f1 - m); }
  if (key === 'center') {
    const c = limit(value, m / 2, nyq - m / 2), width = Math.min(f1 - f0, 2 * c, 2 * (nyq - c));
    f0 = c - width / 2; f1 = c + width / 2;
  }
  if (key === 'span') {
    const width = limit(value, m, nyq), c = (f0 + f1) / 2;
    f0 = limit(c - width / 2, 0, nyq - width); f1 = f0 + width;
  }
  return { f0, f1 };
}

/** 頻率視窗：log 時下界須 >0（以 df 或 f_max/1e6 為底）。 */
export function freqWindow(res, view, log) {
  let f0 = view?.f0 ?? res.f_min ?? 0, f1 = view?.f1 ?? res.f_max ?? 1;
  if (log) f0 = Math.max(f0, res.df > 0 ? res.df : f1 / 1e6);
  return { f0, f1: Math.max(f1, f0 * 1.0001 + 1e-12) };
}
/** Y 範圍：只看有限值，加 5% 邊界；無資料回 [0,1]。 */
export function yRange(env) {
  let lo = Infinity, hi = -Infinity;
  for (let i = 0; i < env.n; i++) {
    const a = env.lo[i], b = env.hi[i];
    if (a < lo) lo = a;
    if (b > hi) hi = b;
  }
  if (!(lo <= hi)) return [0, 1];
  const pad = (hi - lo || Math.abs(hi) || 1) * 0.05;
  return [lo - pad, hi + pad];
}

export function mount(el, ctx) {
  const { store, bridge, ui } = ctx;
  el.innerHTML = '<div class="analysis__fftbar"><label class="check"><input type="checkbox" data-log> 對數頻率</label>'
    + '<button class="btn btn--small" data-pin type="button">📌 疊加</button><button class="btn btn--small" data-clear-overlay type="button">清除疊圖</button>'
    + '<span data-rf class="row"><button class="btn btn--small" data-d="-1" type="button">◀ 上一峰</button>'
    + '<button class="btn btn--small" data-d="0" type="button">吸附</button>'
    + '<button class="btn btn--small" data-d="1" type="button">下一峰 ▶</button></span>'
    + '<button class="btn btn--small" data-add-marker type="button">＋ Marker</button><button class="btn btn--small" data-clear-marker title="清除全部手動 Marker" aria-label="清除全部手動 Marker" type="button">清除</button>'
    + '<span class="muted" data-status></span></div><div class="analysis__fftplot"></div>';
  const host = el.querySelector(".analysis__fftplot"), status = el.querySelector("[data-status]");
  const logBox = el.querySelector("[data-log]");
  let env = null, resId = null, rect = { l: 0, t: 0, w: 1, h: 1 }, drag = null, yr = [0, 1];
  const latest = makeLatest();
  const cv = createCanvas(host, (w, h) => {
    rect = { l: MARGIN.l, t: MARGIN.t, w: Math.max(1, w - MARGIN.l - MARGIN.r), h: Math.max(1, h - MARGIN.t - MARGIN.b) };
    draw(); fetchSoon();
  });
  const { canvas, ctx: g } = cv;
  const res = () => { const r = store.get().fftResult; return r?.ok && r.spectrum_id ? r : null; };
  const log = () => logBox.checked;
  const win = () => freqWindow(res() ?? {}, store.get().fftView, log());
  const Fmap = () => { const w = win(); return (log() ? logmap : linear)(w.f0, w.f1, rect.l, rect.l + rect.w); };
  const Ymap = () => linear(yr[1], yr[0], rect.t, rect.t + rect.h);

  const fftState = getFftState(ctx), overlayCtx = { ...ctx, fftRunner: fftState.runner };
  overlay.bind(ctx);
  const markers = fftMarkerModel(ctx), manual = fftManualModel(ctx);
  const baseline = createFftMarkerLayer(canvas, ctx, () => rect, Ymap, res, draw, Fmap);

  function draw() {
    const [w, h] = cv.size();
    if (!w || !h) return;
    const col = plotColors(), r = res();
    g.fillStyle = col.bg; g.fillRect(0, 0, w, h);
    if (!r) { g.fillStyle = col.text; g.font = "12px sans-serif"; g.fillText("尚無頻譜（開啟 FFT 後顯示）", rect.l + 8, rect.t + 18); return; }
    const shown = overlay.visible(r.unit), fw0 = win();
    const visibleEnv = e => { const indices = Array.from({ length: e.n }, (_, i) => i).filter(i => e.x[i] >= fw0.f0 && e.x[i] <= fw0.f1); return { n: indices.length, lo: indices.map(i => e.lo[i]), hi: indices.map(i => e.hi[i]) }; };
    const envelopes = [env, ...shown.map(item => log() ? item.log : item.lin)].filter(Boolean).map(visibleEnv);
    if (envelopes.length) yr = yRange({ n: envelopes.reduce((n, e) => n + e.n, 0),
      lo: envelopes.flatMap(e => Array.from(e.lo)), hi: envelopes.flatMap(e => Array.from(e.hi)) });
    else yr = [0, 1];
    const unit = r.unit, yt = niceTicks(yr[0], yr[1], 6);
    g.font = "12px sans-serif"; // 左邊界隨 Y 刻度文字寬度加寬（Vrms 等長單位不被裁切）
    const l = Math.max(MARGIN.l, Math.ceil(Math.max(...yt.map((v) => g.measureText(tickLabel(v, unit)).width))) + 10);
    if (l !== rect.l) rect = { ...rect, l, w: Math.max(1, w - l - MARGIN.r) };
    const fw = win(), F = Fmap(), Y = Ymap();
    const ft = log() ? logTicks(fw.f0, fw.f1) : niceTicks(fw.f0, fw.f1);
    drawGrid(g, rect, ft.map((v) => ({ p: F(v), label: tickLabel(v, "Hz") })), yt.map((v) => ({ p: Y(v), label: tickLabel(v, unit) })), col);
    g.save(); g.beginPath(); g.rect(rect.l, rect.t, rect.w, rect.h); g.clip();
    // ponytail: 疊圖快照的解析度上限為 16384 px，放大後不會增加細節。
    g.save(); g.globalAlpha = 0.55;
    for (const item of shown) drawPixels(g, envPixels(log() ? item.log : item.lin, F, Y), item.color);
    g.restore();
    if (env) drawPixels(g, envPixels(env, F, Y), col.fft);
    g.font = "10px sans-serif"; g.textAlign = "left";
    shown.forEach((item, i) => { g.fillStyle = item.color; g.fillText(item.label, rect.l + 6, rect.t + 12 + i * 12); });
    g.fillStyle = col.peak; g.font = "10px sans-serif"; g.textAlign = "center";
    baseline.draw(g);
    for (const p of markers.rows()) { // 峰值：向下三角形＋頻率
      if (p.x < fw.f0 || p.x > fw.f1) continue;
      const x = F(p.x), y = Y(p.y);
      g.beginPath(); g.moveTo(x - 4, y - 12); g.lineTo(x + 4, y - 12); g.lineTo(x, y - 4); g.fill();
      const tx = tickLabel(p.x, "Hz"), hw = g.measureText(tx).width / 2;
      g.fillText(tx, Math.min(Math.max(x, rect.l + hw), rect.l + rect.w - hw), y - 15); // 貼邊的峰標籤不被裁切
    }
    const rf = store.get().rfPos;
    if (rf && rf.x >= fw.f0 && rf.x <= fw.f1) {
      const x = Math.round(F(rf.x)) + 0.5;
      g.strokeStyle = g.fillStyle = "#ffffff"; g.setLineDash([4, 3]);
      g.beginPath(); g.moveTo(x, rect.t); g.lineTo(x, rect.t + rect.h); g.stroke(); g.setLineDash([]);
      g.textAlign = "left"; g.fillText(`RF ${tickLabel(rf.x, "Hz")}${rf.y == null ? "" : "  " + tickLabel(rf.y, unit)}`, x + 4, rect.t + 12);
    }
    g.restore();
  }

  function fetchNow() {
    const r = res();
    if (!r || rect.w < 2 || store.get().opening) return; // 開檔中伺服器端頻譜將被換掉，不重取（避免 409）
    const fw = win(), req = latest.begin(), px = Math.min(16384, Math.round(rect.w)), id = r.spectrum_id;
    bridge.fetchSpectrum({ id, f0: fw.f0, f1: fw.f1, px, log: log(), signal: req.signal })
      .then((e) => { if (req.ok()) { env = e; yr = yRange(e); draw(); } })
      .catch((e) => {
        if (e?.name === "AbortError" || e?.code === "STALE" || !req.ok()) return; // 頻譜已被新結果取代
        ui.toast(`讀取頻譜失敗：${e.message}`, "error");
      });
  }
  const fetchSoon = debounce(fetchNow, 200);
  const bounds = () => ({ nyq: res()?.f_max, minSpan: 10 * (res()?.df || 0) });
  const setView = (v, origin = 'user') => store.set({ fftView: clampView(v, bounds()) }, origin);
  const refreshAll = () => {
    const r = res();
    status.textContent = r ? `RBW ${tickLabel(r.rbw, "Hz")}（${r.segments ?? 1} 段）｜VBW ${r.vbw == null ? "Auto（不平滑）" : tickLabel(r.vbw, "Hz")}｜${r.window}｜${r.unit}` : store.get().fftResult?.reason ?? "";
    const hidden = r ? overlay.list.length - overlay.visible(r.unit).length : 0;
    if (hidden) status.textContent += `｜${hidden} 條疊圖因單位不同或相位模式隱藏`;
    status.title = status.textContent;
    el.querySelector('[data-pin]').disabled = !r || fftState.runner.dirty;
    el.querySelector('[data-clear-overlay]').disabled = !overlay.list.length;
    if ((r?.spectrum_id ?? null) !== resId) { resId = r?.spectrum_id ?? null; env = null; if (r) setView(store.get().fftView, 'program'); latest.cancel(); if (r) fetchNow(); }
    markerBtns();
  };
  const markerBtns = () => {
    const r = res(), add = el.querySelector('[data-add-marker]'); add.disabled = !r || r.unit === '°';
    add.title = r?.unit === '°' ? 'Phase 模式不支援手動 Marker' : `手動 Marker ${manual.points().length}/10`;
    el.querySelector('[data-clear-marker]').disabled = !manual.points().length;
    draw();
  };
  const offManual = store.on(['fftMarker'], markerBtns);
  const offOverlay = overlay.on(refreshAll), offFftState = fftState.subscribe(refreshAll);
  el.querySelector('[data-pin]').addEventListener('click', () => overlay.pin(overlayCtx).catch(e => ui.toast(`疊圖失敗：${e.message}`, 'error')));
  el.querySelector('[data-clear-overlay]').addEventListener('click', overlay.clear);
  const offResult = store.on(["fftResult"], refreshAll);
  const offView = store.on(['fftView'], () => { env = null; latest.cancel(); draw(); fetchSoon(); });
  const offRf = store.on(["rfPos"], () => {
    const rf = store.get().rfPos, v = store.get().fftView, r = res();
    if (r && v && Number.isFinite(rf?.x) && (rf.x < v.f0 || rf.x > v.f1)) {
      // 跳峰保留跨度；靠邊時平移入界，避免 Center 欄的縮跨度語意。
      const half = (v.f1 - v.f0) / 2;
      setView({ f0: rf.x - half, f1: rf.x + half }, 'program');
    }
    draw();
  });
  const offOpening = store.on(["opening"], () => { if (!store.get().opening) fetchSoon(); }); // 開檔取消時補取被略過的請求
  logBox.addEventListener("change", () => { env = null; fetchSoon(); draw(); });

  // RF：按鈕與點擊都只發 rf.intent。x 為目前 RF（無則視窗中心）。
  const rfX = () => store.get().rfPos?.x ?? (win().f0 + win().f1) / 2;
  el.querySelector("[data-rf]").addEventListener("click", (e) => {
    const d = e.target.closest("[data-d]");
    if (d && res()) store.command("rf.intent", { direction: Number(d.dataset.d), x: rfX() });
  });
  el.querySelector('[data-add-marker]').addEventListener('click', async () => { try { const reason = await manual.add(rfX()); if (reason) ui.toast(reason, 'warning'); } catch (e) { ui.toast(`手動 Marker 失敗：${e.message}`, 'error'); } });
  el.querySelector('[data-clear-marker]').addEventListener('click', manual.clear);
  const lx = (e) => e.clientX - canvas.getBoundingClientRect().left;
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || !res() || baseline.owns() || baseline.hit(e)) return;
    drag = { x: lx(e), view: win(), moved: false };
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const x = lx(e);
    if (Math.abs(x - drag.x) > 3) drag.moved = true;
    if (!drag.moved) return;
    const w = drag.view, F = (log() ? logmap : linear)(w.f0, w.f1, rect.l, rect.l + rect.w);
    const a = F.inv(rect.l - (x - drag.x)), b = F.inv(rect.l + rect.w - (x - drag.x));
    if (Number.isFinite(a) && Number.isFinite(b)) setView({ f0: a, f1: b });
  });
  canvas.addEventListener("pointerup", (e) => {
    if (drag && !drag.moved && res()) store.command("rf.intent", { direction: 0, x: Fmap().inv(lx(e)) }); // 點擊＝吸附最近頻格
    drag = null;
  });
  canvas.addEventListener("dblclick", () => setView(null));
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    if (!res()) return;
    const f = wheelFactor(e, rect.h);
    if (f === 1) return;
    const w = win(), F = Fmap(), a = F.inv(Math.min(Math.max(lx(e), rect.l), rect.l + rect.w));
    if (log()) setView({ f0: a * (w.f0 / a) ** f, f1: a * (w.f1 / a) ** f });
    else setView({ f0: a - (a - w.f0) * f, f1: a + (w.f1 - a) * f });
  }, { passive: false });
  const cancelPan = () => { drag = null; };
  canvas.addEventListener('pointercancel', cancelPan);
  canvas.addEventListener('lostpointercapture', cancelPan);
  refreshAll();
  return { draw, dispose() { offManual(); offOverlay(); offFftState(); offResult(); offView(); offRf(); offOpening(); baseline.dispose(); cv.dispose(); latest.cancel(); fetchSoon.cancel(); } };
}
