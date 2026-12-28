"""匹配雙埠的 S21 embed／de-embed；完整失配與原廠模型待真機驗證。"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from scope_tool.analysis.filter import _bessel4
from scope_tool.analysis.measure import uniform_dt, validate
from scope_tool.analysis.touchstone import read_s2p
from scope_tool.contracts import ScopeError


MAX_NFFT = 1 << 26


def _phase(f: np.ndarray, h: np.ndarray) -> tuple[np.ndarray, float]:
    """鄰點主值估線性延遲，先扣除再展相；相鄰真相位差須小於 π。"""
    slope = float(np.median(np.angle(h[1:] * h[:-1].conj()) / np.diff(f)))
    return np.unwrap(np.angle(h * np.exp(-1j * slope * f))), slope


def _bands(f: np.ndarray, db: np.ndarray, cap: float | None) -> list[tuple[float, float]]:
    """以分段線性 dB 的交點回報觸限頻帶，頻帶單位 Hz。"""
    if cap is None:
        return []
    result = []
    for i in range(len(f) - 1):
        a, b = float(f[i]), float(f[i + 1])
        x, y = db[i], db[i + 1]
        if max(x, y) <= cap:
            continue
        if min(x, y) <= cap:
            cross = a + (b - a) * (cap - x) / (y - x)
            if x <= cap:
                a = cross
            else:
                b = cross
        if result and result[-1][1] == a:
            result[-1] = (result[-1][0], float(b))
        else:
            result.append((float(a), float(b)))
    return result


def apply_h(t: np.ndarray, v: np.ndarray, f: np.ndarray, H: np.ndarray, *,
            bw: float | None = None, remove_delay: bool = False,
            max_boost_db: float | None = 20, weight: np.ndarray | None = None
            ) -> tuple[np.ndarray, dict]:
    """頻域套用 H；None 關閉 BW／提升上限。info 延遲為秒、頻帶為 Hz。

    雙側支撐取能量左右各 0.05% 分位點；任一補長超過原長即拒絕。
    DC、Nyquist 取實數；兩端以邊值補長，不截短脈衝響應。
    """
    if np.ndim(t) != 1 or np.ndim(v) != 1:
        raise ScopeError("時間與電壓必須是一維陣列。")
    validate(t, v)
    dt = uniform_dt(t)
    nyquist = .5 / dt
    f, H = np.asarray(f, dtype=float), np.asarray(H, dtype=complex)
    if (f.ndim != 1 or H.shape != f.shape or len(f) < 2
            or not np.all(np.isfinite(f)) or not np.all(np.isfinite(H))
            or f[0] < 0 or f[-1] <= 0 or np.any(np.diff(f) <= 0)):
        raise ScopeError("H 須有至少兩個有限值，頻率非負且嚴格遞增。")
    if bw is not None and (not np.isfinite(bw) or not 0 < bw <= nyquist):
        raise ScopeError("帶寬必須介於 0 與 Nyquist 之間（可含 Nyquist）。")
    if max_boost_db is not None and (not np.isfinite(max_boost_db) or max_boost_db < 0):
        raise ScopeError("提升上限須為非負有限 dB 或 None。")
    mag = np.maximum(abs(H), 1e-6)
    db = 20 * np.log10(mag)
    residual, slope = _phase(f, H)
    phase = residual + slope * f
    removed = 0.
    if remove_delay:
        w = (mag / mag.max()) ** 2 if weight is None else np.asarray(weight, dtype=float)
        if w.shape != f.shape or not np.all(np.isfinite(w)) or np.any(w < 0):
            raise ScopeError("延遲權重須與 H 同形、非負且有限。")
        use = (f <= (min(f[-1], nyquist) if bw is None else bw)) & (w > 0)
        if np.count_nonzero(use) < 2:
            raise ScopeError("帶寬內至少需要兩個正權重頻點以擬合延遲。")
        x, y, w = f[use] / f[-1], phase[use], w[use] / w[use].max()
        x = x - np.average(x, weights=w)
        fit = float(np.sum(w * x * (y - np.average(y, weights=w))) / np.sum(w * x * x) / f[-1])
        removed = -fit / (2 * np.pi)
        slope -= fit
    if f[0] > 0:
        # 補 DC 後連同最低點內插，避免 fmin 處相位跳變。
        f = np.r_[0., f]
        db = np.r_[db[0], db]
        residual = np.r_[0., residual]
    bands = _bands(f, db, max_boost_db)
    # 四倍以上 FFT 格避免雙側支撐在探測時繞回原記錄。
    delay_samples = int(np.ceil(abs(slope) / (2 * np.pi * dt)))
    if delay_samples > len(v):
        raise ScopeError("記錄太短，估計延遲超過原長，請取更長記錄。")
    nfft = 1 << (4 * max(len(v), delay_samples) - 1).bit_length()
    if nfft > MAX_NFFT:
        raise ScopeError(f"FFT 點數 {nfft} 超過上限 {MAX_NFFT}，請縮短記錄或降低取樣率。")
    grid = np.fft.rfftfreq(nfft, dt)
    gain_db = np.interp(grid, f, db)
    if max_boost_db is not None:
        gain_db = np.minimum(gain_db, max_boost_db)
    with np.errstate(over="ignore", invalid="ignore"):
        response = 10 ** (gain_db / 20) * np.exp(1j * (np.interp(grid, f, residual) + slope * grid))
    end = min(1.1 * f[-1], nyquist)
    high = grid > f[-1]
    if end > f[-1]:
        response[high] *= .5 * (1 + np.cos(np.pi * np.clip(
            (grid[high] - f[-1]) / (end - f[-1]), 0, 1)))
    else:
        response[high] = 0
    if bw is not None:
        response *= _bessel4(grid, bw)
    response[0] = response[0].real
    response[-1] = response[-1].real
    if not np.all(np.isfinite(response)):
        raise ScopeError("轉移函數超過浮點可表示範圍。")
    impulse = np.fft.fftshift(np.fft.irfft(response, nfft))
    scale = np.max(abs(impulse))
    energy = np.cumsum((impulse / scale) ** 2) if scale else np.zeros(nfft)
    lo, hi = (np.searchsorted(energy, energy[-1] * np.array([.0005, .9995]))
              if scale else (nfft // 2, nfft // 2))
    left, right = max(0, int(hi) - nfft // 2), max(0, nfft // 2 - int(lo))
    if max(left, right) > len(v):
        raise ScopeError("記錄太短，雙側脈衝支撐超過原長，請取更長記錄。")
    # 剩餘空間也用邊值填滿，保持探測與實際運算完全相同的頻格。
    pad_left = left + (nfft - len(v) - left - right) // 2
    x = np.pad(v, (pad_left, nfft - len(v) - pad_left), mode="edge")
    with np.errstate(over="ignore", invalid="ignore"):
        out = np.fft.irfft(np.fft.rfft(x) * response, nfft)[pad_left:pad_left + len(v)]
    if not np.all(np.isfinite(out)):
        raise ScopeError("輸出超過浮點可表示範圍。")
    return out, {"removed_delay_s": removed, "limited_bands_hz": bands,
                 "support_samples": (left, right), "padding_samples": (pad_left, nfft - len(v) - pad_left)}


def deembed(t: np.ndarray, v: np.ndarray, s2p_path: str | Path, mode: str,
            **opts) -> tuple[np.ndarray, dict]:
    """匹配模型：deembed 用 1/S21（先夾 -120 dB），embed 用 S21。"""
    if mode not in ("deembed", "embed"):
        raise ScopeError("模式須為 deembed 或 embed。")
    validate(t, v)
    f, s = read_s2p(s2p_path)
    if mode == "deembed":
        h = np.exp(-1j * np.angle(s)) / np.maximum(abs(s), 1e-6)
        opts.setdefault("bw", min(float(f[-1]), .5 / uniform_dt(t)))
        opts.setdefault("weight", (abs(s) / max(float(abs(s).max()), 1e-6)) ** 2)
    else:
        h = s
    return apply_h(t, v, f, h, **opts)


def _self_check() -> None:
    from scope_tool.analysis.deembed_check import synthetic_check
    synthetic_check()
    print("analysis.deembed self-check OK")


if __name__ == "__main__":
    _self_check()
