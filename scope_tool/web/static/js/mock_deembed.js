// mock 固定匹配 S21=0.5；展示操作流程，不讀取磁碟、不代替 numpy 核心。
export function mockDeembed(p, source, bad, fail) {
  if (!['deembed', 'embed'].includes(p.mode)) bad('模式須為 deembed 或 embed');
  if (typeof p.remove_delay !== 'boolean') bad('remove_delay 必須為布林值');
  for (const [k, minimum] of [['bw', Number.MIN_VALUE], ['max_boost_db', 0]]) {
    if (p[k] !== null && (typeof p[k] !== 'number' || !Number.isFinite(p[k]) || p[k] < minimum)) bad(`${k} 無效`);
  }
  if (typeof p.path !== 'string' || !p.path.toLowerCase().endsWith('.s2p')) fail('請選擇 .s2p 檔');
  if (source.t.length < 2 || !source.v.every(Number.isFinite)) fail('波形資料不足或含非有限值');
  const gain = p.mode === 'embed' ? .5 : Math.min(2, p.max_boost_db === null ? Infinity : 10 ** (p.max_boost_db / 20));
  return { t: source.t, v: Float64Array.from(source.v, x => x * gain), unit: source.unit, derived: true };
}
