// S21 匹配模型對話框；衍生通道沿用 Math 的套色與自動刻度。
import { MOCK } from '../bridge.js';
import { chLabel } from './alias.js';

export function deembedParams({ a, path, mode, bw, remove_delay, capped, cap }, fmt) {
  if (!path.trim().toLowerCase().endsWith('.s2p')) throw new Error('請選擇 .s2p 檔');
  const bandwidth = bw.trim() ? fmt.parseSI(bw) : null, boost = capped ? Number(cap) : null;
  if (bandwidth !== null && (!Number.isFinite(bandwidth) || bandwidth <= 0)) throw new Error('帶寬必須是正的有限值（Hz）');
  if (capped && (!cap.trim() || !Number.isFinite(boost) || boost < 0)) throw new Error('提升上限必須是非負有限 dB');
  return { a, path: path.trim(), mode, bw: bandwidth, remove_delay, max_boost_db: boost };
}

export async function openDeembed(ctx, modal, applyChannel) {
  const { store, bridge, ui, fmt, scales } = ctx, st = store.get();
  const h = (tag, text) => { const e = document.createElement(tag); if (text) e.textContent = text; return e; };
  const spec = await modal('De-embed', body => {
    const input = (name, value = '') => { const e = h('input'); e.className = 'input'; e.dataset.deembed = name; e.value = value; return e; };
    const select = (name, options) => { const e = h('select'); e.className = 'select'; e.dataset.deembed = name; options.forEach(([v, t]) => e.append(new Option(t, v))); return e; };
    const check = (name, checked) => { const e = input(name); e.type = 'checkbox'; e.checked = checked; return e; };
    const field = (title, ...controls) => { const e = h('label', title + ' '); e.className = 'field'; e.append(...controls); body.append(e); };
    const a = select('a', st.channels.map(c => [c.name, chLabel(st.channels, c.name)])); a.value = st.selected ?? st.channels[0]?.name;
    const path = input('path'), pick = h('button', '選擇 .s2p…'); pick.type = 'button'; pick.className = 'btn';
    pick.onclick = async () => {
      try { const p = await ui.pickPath(ctx, 'file', path.value || null); if (p) path.value = p; }
      catch (e) { ui.showError(e, '選檔失敗'); }
    };
    const mode = select('mode', [['deembed', 'De-embed（移除治具）'], ['embed', 'Embed（加入治具）']]);
    const bw = input('bw'), delay = check('remove_delay', false), capped = check('capped', true), cap = input('cap', '20');
    bw.placeholder = '自動（如 1G、200M）'; capped.onchange = () => { cap.disabled = !capped.checked; };
    body.append(h('p', '只用 S21，假設兩端匹配'));
    field('來源通道', a); field('.s2p 檔', path, pick); field('模式', mode); field('帶寬限制 Hz（空白＝自動）', bw);
    field('移除延遲', delay); field('啟用最大提升上限', capped); field('最大提升上限 dB', cap);
    body.append(h('p', '自動：De-embed 取模型最高頻與 Nyquist 較小值；Embed 不限頻。提升觸及上限時會提示頻帶。原生選檔請選「所有檔案」。'));
    return () => deembedParams({ a: a.value, path: path.value, mode: mode.value, bw: bw.value,
      remove_delay: delay.checked, capped: capped.checked, cap: cap.value }, fmt);
  });
  if (!spec) return;
  try {
    const { limited_bands_hz: limited = [], ...result } = await bridge.job('deembed', spec);
    applyChannel(store, result, ctx.appState?.catalog?.channel_colors ?? ['#F0E442'], scales);
    if (limited.length) ui.toast(`提升觸及 ${spec.max_boost_db} dB 上限：${limited.map(([lo, hi]) => `${fmt.fmt(lo, 'Hz')}–${fmt.fmt(hi, 'Hz')}`).join('、')}`, 'info', 10000);
    if (MOCK) ui.toast('模擬 De-embed：固定 S21=0.5，不讀取實際檔案', 'info', 6000);
  } catch (e) { ui.showError(e, 'De-embed 運算失敗'); }
}
