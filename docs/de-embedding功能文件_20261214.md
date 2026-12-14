# De-embedding 功能文件（2026-12-14）

> **狀態（2026-12-14）：改為照建議**（先前一度決定先不做）。授權 `analysis/` 新增 `touchstone.py`、`deembed.py`（1a，不接畫面、不改既有檔）；1b 待 1a 驗證後決定；最大提升上限 20 dB；帶寬限制沿用 Bessel。尚未開工；無法與示波器逐點比對。

狀態：**研究與草案，尚未授權、尚未動程式**。作者：Opus 子代理；與 Codex（gpt-6-astra，推理 low）討論 3 輪。
標記：**〔推論〕** 是由資料推斷、未經原廠證實的說法；**〔本工具〕** 是本工具自訂、手冊沒寫的做法。

## 1. 原理

**用途**：量測點和想看的點之間隔著治具、纜線、PCB 走線或探棒。de-embed 是把這段的影響算掉，「看到 DUT 端的訊號」；embed 是反過來，把一段通道加上去，「模擬訊號經過這段通道後的樣子」。

**轉移函數**（Infiniium Help《Transfer Function Derivation》）：先建兩個電路。量測電路 Hm 是實際接法，模擬電路 Hs 是想要的接法。修正函數 H(f) = Hs/Hm，套用方式是 V_sim(t) = V_meas(t) ⊛ h(t)，h = IFFT(H)。示波器把 h 依取樣率取樣成 FIR，和波形做摺積（《InfiniiSim FIR Filters》）。
- 最簡單的情況是兩端匹配，只看傳輸：de-embed 用 H = 1/S21，embed 用 H = S21（《The Idea of the Transfer Function》）。
- 一般情況還有 S11、S22 失配和多次反射，要用完整的 2-port 網路（T 參數串接）算 Hm、Hs。1/S21 只在匹配時成立。

**S 參數檔**：Touchstone 1.1 格式，副檔名是 `.s1p`、`.s2p`、`.s4p` 等，也支援 CITIfile（《S-Parameter File Formats》）。
- 檔頭寫法是 `# GHz S MA R 50`：頻率單位 Hz/kHz/MHz/GHz，數值格式 MA、DB 或 RI，後面是參考阻抗。`!` 開頭是註解。
- 2-port 每列的順序是 **S11 S21 S12 S22**，21 排在 12 前面，這是常見的坑。
- 4-port 一筆資料可能跨好幾列。InfiniiSim 假設 4-port 檔是一般形式，不是 mixed-mode。
- InfiniiSim 自己存的轉移函數檔是 `.tf2`/`.tf4`。格式叫 ATF A.01.00，是從 Touchstone 1.1 衍生的 ASCII 檔（《Transfer Function File Format》）。

**帶寬限制與雜訊放大**：de-embed 等於補回高頻損耗，|H| 會往上翹。訊號已經沒有能量的頻段只剩雜訊，補了只會把雜訊放大。
- Help 的範例：補償到 9 GHz 時，5 GHz 以上全是雜訊，眼圖變差；改成只補到 5.5 GHz，ISI 降了，雜訊也沒增加（《FIR Filter Bandwidth》）。
- 加損耗（embed）通常不需要帶寬限制。去損耗才需要（《Using the Bandwidth Limit Control》）。
- Response Correction 用來「線性縮放非 DC 頻率的修正量」。Normalize Gain 用來拿掉轉移函數的 DC 增益（《InfiniiSim Setup Dialog Box》）。

**DC 與因果性**：
- InfiniiSim 需要 0 Hz 的值。檔案沒有 DC 點時，它把最低頻那一點複製到 0 Hz，相位設成 0（《Model Information at DC》）。
- 頻寬有限的模型做 IFFT 會出現 Gibbs 現象，脈衝響應看起來有負時間的前衝。只要訊號在模型頻寬外沒有能量，這個前衝就不會出現在結果裡（《Causality》）。
- 有些有損線模型完全不建相位，這種模型嚴重非因果，不能拿來做時域 de-embed。
- 1/S21 本身就帶負延遲，脈衝響應會落在負時間。實作時要讓 h 兩側都有支撐，並把資料補長，否則循環摺積會讓波形從另一端繞回來。

**延遲移除**：
- 「Remove Filter Delay」用來拿掉模型造成的延遲。不同頻率的延遲不同，所以 Help 說這只是群延遲的近似（《InfiniiSim Setup Dialog Box》、《InfiniiSim 2 Port》）。
- 用途是開關 InfiniiSim 時，前後兩條波形能對齊比較。
- 「Include Filter Delay」則照模型實際平移波形。

## 2. 示波器上的做法（MSOS804A／Infiniium）
1. 進入 InfiniiSim：開 Setup → Channel N → InfiniiSim。有兩種方式：用 Setup Wizard 挑預設（加入或移除治具／纜線的插入損耗），或用「Create Transfer Function from Model」手動建 block（S 參數、傳輸線、RLC 等）。也可以直接載入現成的 `.tf2`。
2. 設定延遲、Bandwidth Limit、Response Correction %、Filter Size（Max Time Span 和 Min Frequency Resolution 互為倒數）、Normalize Gain。
3. 另一條路是 Math 的「InfiniiSim 2 Port」，可以套在記憶體波形上，參數一樣有 Max Time Span、Signal Bandwidth、Remove Delay。
4. 授權：D9010DMBA 只能用一個 block；D9020ASIA 是全功能。

參考畫面：![de-embedding 示波器參考](de-embedding_示波器參考_20261214.png)
畫面條件是 20 GSa/s、20 kpts、8.40 GHz，時間刻度 2 ns/格。黃色 m1 是 de-embed 並移除延遲後的波形，綠色 m2 是處理前。綠色的邊緣慢、平台緩升（長尾），黃色的邊緣陡、平台平坦。

**示波器實際用了哪個模型或 S 參數檔，目前不知道。**

## 3. 實測分析（H5參考波形/deembed_after_m1.h5、deembed_before_m2.h5）
方法：只用 numpy；用 `storage/reader.py` 唯讀讀檔。腳本與完整輸出在 scratchpad 的 `deembed_analyze.py`、`deembed_lowf.py`、`deembed_analyze_out.txt`。

**檔案事實**

| 項目 | after（m1） | before（m2） |
|---|---|---|
| 點數 | 521361 | 524273 |
| dt | 1.5625 ps（640 GSa/s） | 同左 |
| 時間範圍 | −407.46～407.16 ns | −409.57～409.61 ns |
| XDispOrigin | −9.6 ns | −10.044375 ns |
| std | 386.2 mV | 276.1 mV |

- 兩檔的時間格錯開 0.64 個取樣點，所以把 after 線性內插到 before 的時間格。640 GSa/s 遠高於 8.4 GHz，線性內插的誤差很小。
- 〔推論〕640 GSa/s 是示波器內插後才存檔的結果，畫面顯示的取樣率是 20 GSa/s。
- 〔推論〕after 少了 2912 點（約 4.55 ns），像是 FIR 處理時裁掉的邊界。

**延遲**
- 互相關的結果：after 比 before 晚 **442.6 ps**，峰值相關係數 0.985。
- 0 V 過零點對得上：before 在 −3.236 ns，after 在 −2.806 ns。
- 兩檔 XDispOrigin 差 444.4 ps，和上面的延遲數字吻合，所以畫面上看起來是對齊的。這只是觀察到的數字，存檔時的機制未知。
- 換句話說，原始時間軸上兩檔仍差約 443 ps。

**H(f) 估計**
- 用 Welch H1 = ⟨A·B*⟩/⟨|B|²⟩：段長 32768 點（51.2 ns，Δf 19.5 MHz）、Hann 窗、50% 重疊、30 段。先扣掉 442.6 ps 的整體延遲。

| 頻帶 | 相干度>0.9 的頻點比例 | \|H\| 中位數（p10–p90） | 殘餘相位 |
|---|---|---|---|
| 10–35 MHz（段長 205 ns） | 相干度 1.000 | ≈ +0.6 dB | — |
| 0.02–0.3 GHz | 100% | +2.2 dB（0.9～3.2，往上爬） | +10° |
| 0.3–1 GHz | 100% | +3.7 dB（3.5～3.9） | +3° |
| 1–5 GHz | 82–100% | +3.4～+3.6 dB | −3～−7° |
| 5–6 GHz | 42% | +3.6 dB | −7° |
| 6–7 GHz | 86% | +3.9 dB（3.4～4.4） | −7° |
| ≥7 GHz | 0% | 不可靠 | — |

- **形狀**：低頻約 +0.6 dB，0.3 GHz 以上約 +3.5 dB，一直平到 7 GHz；殘餘相位在 ±10° 以內。
- 〔推論〕這比較像在補償 ns 等級的長尾或低頻段損耗，不是典型的「高頻越補越多」的有損線。綠色平台緩升也符合這個解讀。
- **殘餘群延遲**：各頻點在 −19～+28 ps 之間跳動，雜訊大，看不出明確形狀。
- **低頻值**：段長 131072 點和 262144 點算出的 10–35 MHz 增益一致。DC 增益無法從這組資料決定，因為去了均值，而且紀錄只有 815 ns。

**有效頻寬**
- 相干度可信的範圍到約 **7 GHz**。
- 各頻帶每個頻格的平均功率，以 before 0.1–0.5 GHz 為 0 dB：

| 頻帶 | before | after |
|---|---|---|
| 8–9 GHz | −40 dB | −35 dB |
| 9–10 GHz | −44 dB | −72 dB |
| 10–16 GHz | ≈ −43 dB | −80～−86 dB |

- 〔推論〕after 在約 8.4–9 GHz 之後被大幅壓低。可能來自 Bandwidth Limit，或示波器 8.40 GHz 的頻寬設定。
- 相干度低本身不能證明有截止，要和上面的頻帶功率一起看。

**重建誤差**
- 做法：用前半段資料估計 H，在後半段驗證。NRMSE 的定義是 RMS 誤差除以 std(after)，兩端各去掉 2000 點。

| 方法 | NRMSE |
|---|---|
| 只對齊延遲 | 0.320 |
| 對齊延遲＋最佳增益 1.379 | 0.170 |
| 正規化反濾波 D = C*/(\|C\|²+λ)，λ = 1e-3，BW 4 GHz | 0.111 |
| 同上，BW 6 GHz | 0.051 |
| 同上，BW 8.4 GHz（最大提升 10.4 dB；白雜訊在 BW 內放大 1.65 倍） | **0.029** |
| λ = 0.1（BW 8.4 GHz） | 0.174（過度正規化） |
| 直接用 H1，BW 8.4 GHz | **0.027** |
| 單次 FFT 直接相除、不平均（\|H\| 尖峰 +37.7 dB） | **1.20**（完全不能用） |

- C 是 after→before 的 Welch 估計，相干度低於 0.5 的頻點歸零。

**限制**：只有單一一筆紀錄，激勵是一個資料樣式，頻譜有凹陷。5–6 GHz 和 7 GHz 以上的 H 不可靠。重疊的分段彼此不獨立。重建結果吻合只代表「能重現示波器輸出」，不代表物理上的 de-embed 是正確的。

## 4. 本專案可重用的部分
- `analysis/filter.py:17` `_bessel4`：Bessel 低通，可以拿來做帶寬限制。〔本工具〕它補償了 DC 群延遲，不等同原廠的做法。
- `analysis/filter.py:22-36` `_apply`：頻域相乘，兩端用邊值補長，再用 irfft 轉回。這是套用 H 的現成骨架，但補長長度要改成依 h 的雙側支撐決定。
- `analysis/measure.py:54` `uniform_dt`：檢查取樣是否等距。
- `analysis/fft.py:29` `window`、`web/fft_rbw.py`：窗函數與 Welch 分段，第 2 步畫頻率響應時可用。
- `analysis/mathfn.py:14-17`、`:65` `derive`：衍生通道運算的入口。它的 `param` 只能是 float，放不下檔案路徑。
- `web/analysis_api.py:144-170` `math()`：產生 F1、F2… 衍生通道，編號不重用（:161-163）。de-embed 可以照同樣的模式產生 F 通道。衍生通道不進 CSV 匯出（RULES.md:21）。
- `web/analysis_params.py:13-19`、`web/static/api_contract.json:24`（math）、`:166`（catalog.math_ops）：參數檢查由契約驅動，新方法加進契約後就會自動檢查。
- `web/api.py:175`：開檔對話框已有「所有檔案 (*.*)」，可以沿用 `pick_waveform_file`（契約 :8）來選 `.s2p`，不必改 api.py。
- `web/static/js/analysis/toolbar.js:71-91`：Math 對話框，可以照它的樣子做 De-embed 對話框。`static/js/mock_backend.js:188`：mock 要跟著加。
- `storage/reader.py:32` `read_waveform_file`：可以讀 Memory N 的 H5，實測已用過。

## 5. 分階段實作方案

**1a（核心，不接 web，先做）**：
| 檔案 | 內容 | 約行數 |
|---|---|---|
| 新 `analysis/touchstone.py` | 讀 Touchstone 1.1 `.s2p`，回傳 (f, S21)。支援 Hz/kHz/MHz/GHz、MA/DB/RI、`!` 註解、跨列資料、11/21/12/22 順序；遇到壞檔要明確報錯 | ~90（含 `__main__` 自檢） |
| 新 `analysis/deembed.py` | 詳見下方 | ~130（含自檢） |

`analysis/deembed.py` 要做的事：
- `apply_h(t, v, f, H)`：內部入口，給測試和以後的 .tf2 用。
- `deembed(t, v, s2p, mode, bw, remove_delay, max_boost_db)`：
  - de-embed 用 H = 1/S21，embed 用 H = S21。
  - 頻率低於 fmin：複製最低點，相位設 0（和 InfiniiSim 一樣）。
  - 頻率高於 fmax：用餘弦漸降到 0。
  - 內插到 rfft 頻格：幅度在 dB 上線性內插；相位先去掉延遲、展開後線性內插，再把延遲加回。
  - remove_delay：在 BW 內以 |S21|² 加權，擬合相位斜率後扣掉。
  - 帶寬限制：乘上 `_bessel4(fc)`。fc 預設取「S 參數最高頻率」和 Nyquist 兩者較小的那個。
  - 最大提升上限：預設 20 dB，可調也可關掉。觸限時回報是哪些頻帶。〔本工具〕
  - 補長長度取 |h| 累積能量 99.9% 的雙側支撐。

`analysis/*` 目前凍結，新增檔案要先在 RULES.md 登記授權。這兩個檔都只用 numpy，各自 ≤300 行。

**1a 驗收（自檢印 OK、exit 0）**：
1. 解析：同一個網路分別用 MA、DB、RI × Hz、GHz 寫成 6 種檔案，讀出的 S21 彼此差距 ≤1e-9。
2. 往返：已知 RC 或有損線的 S21，先 embed（不加帶寬限制），再 de-embed（BW = fc）。和「原波形經同一個 `_bessel4(fc)`」的基準比，兩端各去掉 10%，NRMSE（分母用基準的 std）≤1e-3，延遲誤差 ≤ dt。
3. 純延遲的 S21：開 remove_delay 後波形不動，關掉時平移量等於模型延遲，誤差 ≤ dt。
4. 深凹陷（|S21| 有 −40 dB 的點）：要觸發提升上限，並回報觸限的頻帶。這個案例不要求通過第 2 點的門檻。
5. 壞檔：欄數不符、頻率不是遞增、缺 `#` 行，都要丟出 ScopeError。
6. 實機回歸（只在本機跑）：用 before 前半段估出 H，交給 `apply_h` 套在後半段，和 after 比 NRMSE ≤0.03（目前量到 0.027–0.029）。H5 不進 git，檔案不存在就跳過。

**1b（接 web，第一個能用的版本）**：
- 契約新增方法 `deembed(a, path, mode, bw, remove_delay, max_boost_db) → ChannelInfo`，不塞進 math 的 float `param`。要改 `api_contract.json`、`docs/web-api契約.md`、`mock_backend.js`、`l0_check` 類的自檢。
- `web/analysis_api.py` 約加 35 行（217 → ~252），產生 F 通道。
- `toolbar.js`「分析 ▾」加「De-embed…」對話框，約 35 行（157 → ~192）。內容是選檔、模式、BW、移除延遲、上限。
- 更新 `docs/離線分析功能規格.md`。
- 驗收：e2e 開 before 檔 → 用合成的 `.s2p` 產生 F1 → F1 和 1a 自檢的結果一致（≤1e-9）；瀏覽器驗收由主控執行；Node 自檢全部 OK。

**第 2 步（需要才做）**：
- 讀 `.tf2`：需要使用者從示波器存一個樣本來核對欄位。
- Response Correction %：〔本工具解讀〕採 H_rc = 1 + p·(H−1)，只作用在非 DC 頻率。
- Normalize Gain：除以 H(0)。
- Max Time Span：把 h 截短並加窗。
- 頻率響應／步階響應圖。
- 用前後兩個通道估 H 的工具，可以拿實機前後對照來校驗。
- 約 150–250 行。

**第 3 步（可能不做）**：完整 2-port 失配（S11/S22、T 參數串接）、`.s4p` 差動與 mixed-mode、探棒負載。

## 6. 限制
- 第一步只支援 2-port 的 S21，前提是兩端匹配。治具失配時結果會有偏差，這點要在畫面上標明。
- 頻帶外沒辦法補回來：凹陷頻點和超出 BW 的頻段，就算提升也不會恢復資訊，只會放大雜訊。
- 濾波是頻域循環摺積，兩端靠補長吸收暫態。紀錄太短時應拒絕處理，規則同 `filter.py:30-33`。
- 和示波器的結果無法逐點相同：FIR 長度、帶寬限制濾波器的形狀、Remove Delay 用的群延遲近似，原廠都沒有公開。實機只能做到 NRMSE 約 3% 的等級。

## 7. Opus 與 Codex 的共識與分歧
**共識**：
- H1 估計方法正確。低頻約 +0.6 dB 有兩種段長的結果支持，但 DC 值未知。
- 延遲的方向已用過零點交叉驗證。XDispOrigin 只記錄為觀察到的數字。
- 先拆 1a（核心＋自檢）再做 1b（web）。
- de-embed 用獨立的契約方法，不擠進 math。
- 最大提升上限預設 20 dB、可調可關。
- 高頻端用漸降，不硬歸零。補長取雙側支撐。
- 往返驗收要和「同一個 Bessel 濾過的基準」比。
- 實機 ≤0.03 只當回歸門檻，不代表物理上正確。
- Response Correction 的公式標為「本工具解讀」。
- 1/S21 只在匹配時成立。

**曾有分歧、已收斂**：
- Codex 原本要求頻帶功率要「校正頻寬」。我的算法是每頻格的平均，本來就和頻寬無關，Codex 已撤回。但它提醒：要跨段長比較絕對 PSD 時，仍需做窗能量正規化（本文只做相對比較）。
- Codex 原本建議把 remove_delay 延到後面做。我說明 1/S21 本來就有負時間支撐、補長也得處理這件事，而且 demo 畫面用的就是 Remove Delay。Codex 同意留在 1a，但強調移除延遲不等於消除負時間支撐。
- Codex 第 1 輪主張第一步先讀三欄 Hz/Re/Im 的轉移函數 CSV（選項 b）。我主張讀 `.s2p`，因為這是使用者手上最常見的檔案。後來折衷：三欄格式只作 `apply_h` 的內部測試入口，不放進 UI。

**查證**：
- Codex 說的「Touchstone 2-port 順序 21 在 12 前」、「Normalize 是除以 DC 增益」，和規格及 Help 原文相符。
- Codex 引用的外部連結（IBIS Touchstone 1.1、Keysight 手冊 PDF）沒有實際打開核對。本文的定義一律以本機 Infiniium Help 為準。

## 8. 需使用者決定
1. 是否授權在 `analysis/` 新增 `touchstone.py` 和 `deembed.py`（`analysis/*` 目前凍結），並先做 1a。
2. 1b 要不要做：會新增契約方法 `deembed`。契約 version 維持 2 只做追加，還是升版？
3. 最大提升上限預設 20 dB 是否可以，還是預設關閉、與 InfiniiSim 一致？
4. 帶寬限制用 Bessel 4 階（重用現有程式），還是改用陡一點的濾波器去貼近畫面上 8.4 GHz 的硬截止〔推論〕？
5. 能不能從示波器存一份這次 demo 用的 `.tf2` 或 `.s2p`，順便記下 Filter Size 和 Bandwidth Limit 的設定？有了這些才能做「同一個模型」的逐點比對，也才能進行第 2 步的 `.tf2` 讀取。

## 附錄：示波器設定檔（2026-12-14 補充）

來源：`edmb.h5`＋`edmb.set`（Infiniium 06.74 XML；設定檔留存 `H5參考波形/deembed_setup.set`，不追蹤）。

- `edmb.h5` 的 Memory 1／2 與 `deembed_after_m1.h5`／`deembed_before_m2.h5` 逐點相同，上文實測不必重做。
- CH1 設定：`DeembeddingState`＝`dmbd2P`（2-port），`DeembeddingBwLimit`＝off（類型 brickWall，欄位值 13 GHz），`XferFnDelay`＝on，`XferFnPercent`＝100，`TimeSpan`＝10 ns，`Resolution`＝100 MHz，`PortExtraction`＝sParamDiff，`NormalizeGain`＝off。
- `DeembeddingXferFn2File`＝`DoNothing.tf2`。設定檔裡沒有找到可重現這組波形的模型或 S 參數。
- 推論：`m1`／`m2` 是 demo 預存的記憶體波形，不是用目前的通道設定即時算出；因此這些欄位值不能當成產生 `m1` 的條件。
- 影響：仍無法和示波器逐點比對模型；1a 的驗收維持合成向量＋本組波形回歸。
