// 本機標記僅以主檔路徑識別；不保存讀值或 Mem 獨立點。
export const MARKS_PREFIX = 'scope.marks.v1:';
const memory = ch => /^Mem\d+\./.test(ch);
function clean(points) {
  if (!Array.isArray(points)) throw new Error('標記資料必須是陣列');
  const ids = new Set();
  return points.filter(p => p && /^M[1-9]\d*$/.test(p.id) && typeof p.ch === 'string'
    && typeof p.link === 'boolean' && (p.link ? p.id === 'M1' : p.id !== 'M1' && !memory(p.ch))
    && Number.isFinite(p.link ? p.t : p.t_src) && !ids.has(p.id) && ids.add(p.id))
    .map(p => ({ id: p.id, ch: p.ch, ...(p.link ? { t: p.t } : { t_src: p.t_src }), link: p.link,
      note: typeof p.note === 'string' ? p.note : '', ...(p.ref === null || typeof p.ref === 'string' ? { ref: p.ref } : {}) }));
}
function read(file, storage) {
  const raw = (storage ?? globalThis.localStorage).getItem(MARKS_PREFIX + file.path);
  return raw === null ? [] : clean(JSON.parse(raw));
}
const readOr = (file, storage) => { try { return read(file, storage); } catch { return []; } };
/** 已存的最大流水號（含這次沒對上通道的點），避免新點撞號。 */
export const lastSerial = (file, storage) => file?.path ? Math.max(1, ...readOr(file, storage).map(p => Number(p.id.slice(1)))) : 1;
export function loadMarkers(file, channels, ui, storage) {
  if (!file?.path) return [];
  try {
    const saved = read(file, storage), points = saved.filter(p => p.link || channels.some(c => c.name === p.ch));
    if (points.length !== saved.length) ui?.toast?.(`已略過 ${saved.length - points.length} 個來源通道不存在的標記`, 'info');
    return points.map(p => {
      if (p.ref == null || points.some(q => q.id === p.ref)) return p;
      const { ref, ...rest } = p; return rest;
    });
  } catch { ui?.toast?.('無法讀取本機標記，資料可能損毀或儲存不可用', 'error'); return []; }
}
export function saveMarkers(file, points, ui, storage, channels = []) {
  if (!file?.path) return;
  // 通道不在（例如數學通道尚未重建）的舊點保留，不因其他編輯而刪掉。
  const hidden = channels.length ? readOr(file, storage).filter(p => !p.link && !channels.some(c => c.name === p.ch) && !points.some(q => q.id === p.id)) : [];
  try { (storage ?? globalThis.localStorage).setItem(MARKS_PREFIX + file.path, JSON.stringify(clean([...points, ...hidden]))); }
  catch { ui?.toast?.('無法保存本機標記：儲存空間不足或儲存不可用', 'error'); }
}
