# De-embedding 1a 實作計畫（2026-12-14）

狀態：**只有計畫，尚未開工、未動程式**。原理、實測數據與討論紀錄見 `de-embedding功能文件_20261214.md`。

## 範圍
做：讀 `.s2p`、de-embed／embed 核心，各帶自檢。
不做：畫面、契約、Web、Qt、`.tf2`、`.s4p`、完整 2-port 失配。既有檔案一律不改（`RULES.md` 登記除外）。

## 已定事項
- 在凍結目錄 `scope_tool/analysis/` 新增兩個檔；只用 numpy；各 ≤300 行。
- 最大提升上限預設 20 dB，可調可關。
- 帶寬限制重用 `filter._bessel4`。
- 1b（Web）等 1a 驗證後再決定。

## 步驟
依序做，每步自檢通過才進下一步。

### 0. 授權登記
`RULES.md` 檔尾登記：新增 `analysis/touchstone.py`、`analysis/deembed.py`。

### 1. `analysis/touchstone.py`（約 90 行）
`read_s2p(path) -> (f_hz, s21)`
- Touchstone 1.1：`#` 行的 Hz／kHz／MHz／GHz、MA／DB／RI、參考阻抗；`!` 註解；資料跨列；欄序 11、21、12、22。
- 缺 `#` 行、欄數不符、頻率非遞增、非有限值 → `ScopeError`。

自檢：同一網路寫成 MA／DB／RI × Hz／GHz 共 6 檔，S21 差 ≤1e-9；三種壞檔各丟 `ScopeError`。

### 2. `analysis/deembed.py` 的 `apply_h`（內部入口）
`apply_h(t, v, f, H, *, bw=None, remove_delay=False, max_boost_db=20)`
- 用 `validate`、`uniform_dt`（`analysis/measure.py`）。
- 低於 fmin：幅度沿用最低點、相位 0。高於 fmax：餘弦漸降到 0。
- 內插到 rfft 頻格：幅度在 dB 上線性；相位先去延遲、展開、內插、再加回。
- 提升超過上限就截住，回傳觸限頻帶。
- `remove_delay`：BW 內以 |S21|² 加權擬合相位斜率後扣掉。
- 帶寬限制：`_bessel4`，預設 fc＝min(S 參數最高頻, Nyquist)。
- 兩端補長取 |h| 累積能量 99.9% 的雙側支撐；紀錄太短 → `ScopeError`。
- 回傳 `(v_out, info)`，info 含移除的延遲與觸限頻帶。

### 3. `deembed(t, v, s2p_path, mode, **opts)`
`mode="deembed"` 用 1/S21，`"embed"` 用 S21；接 `read_s2p` 和 `apply_h`。|S21| 趨近 0 由上限處理，不得出現 inf／NaN。

## 驗收
| # | 項目 | 門檻 |
|---|---|---|
| 1 | 6 種檔案格式 | S21 差 ≤1e-9 |
| 2 | 已知有損模型：embed 後再 de-embed，和經同一 Bessel 的原波形比（兩端各去 10%） | NRMSE ≤1e-3，延遲誤差 ≤dt |
| 3 | 純延遲 S21 | 移除延遲開：波形不動；關：平移＝模型延遲，誤差 ≤dt |
| 4 | 含 -40 dB 凹陷 | 觸限並回報頻帶，輸出有限 |
| 5 | 壞檔 | `ScopeError` |
| 6 | 實機回歸：before 前半段估 H，套到後半段，比 after | NRMSE ≤0.03；檔案不存在就跳過 |

指令：`/opt/anaconda3/bin/python3 -B -m scope_tool.analysis.touchstone`、`… -m scope_tool.analysis.deembed`，皆印 OK。
另跑 `git diff --stat`，確認既有 `.py` 沒有變動。

第 6 項的資料：`H5參考波形/deembed_before_m2.h5`、`deembed_after_m1.h5`（不進 git）。兩檔長度不同（524273／521361 點），要先依時間軸取重疊段。

## 風險與限制
- 示波器用的模型不明，無法逐點比對；第 6 項只是回歸門檻，不代表物理正確。
- 1/S21 只在兩端匹配時成立。
- 目前沒有使用者的實際 `.s2p`，格式相容性只由合成檔驗證。

## 分工
依 `HANDOFF.md` 慣例：Codex（`gpt-6.1-terra`，medium）寫，Claude 驗收。
