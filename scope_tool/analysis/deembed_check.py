"""De-embedding 1a 合成驗收與可選 H5 回歸；只用 numpy 做數值計算。"""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import tempfile
from unittest.mock import patch

import numpy as np

from scope_tool.analysis.deembed import MAX_NFFT, apply_h, deembed
from scope_tool.analysis.filter import lowpass
from scope_tool.analysis.measure import uniform_dt
from scope_tool.analysis.touchstone import _write_s2p
from scope_tool.contracts import ScopeError


def _nrmse(actual: np.ndarray, reference: np.ndarray) -> float:
    return float(np.sqrt(np.mean((actual - reference) ** 2)) / np.std(reference))


def _lag(actual: np.ndarray, reference: np.ndarray) -> int:
    """FFT 線性互相關，回傳整數樣本延遲。"""
    n = 1 << (len(actual) + len(reference) - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(actual - actual.mean(), n)
                        * np.fft.rfft(reference - reference.mean(), n).conj(), n)
    i = int(np.argmax(corr))
    return i if i <= n // 2 else i - n


def _allocation_check() -> None:
    """攔截 FFT 頻格、轉換與補長，確認超限輸入在配置前拒絕。"""
    assert MAX_NFFT == 1 << 26
    t = np.arange(33) * 1e-9
    v = np.ones_like(t)
    f = np.linspace(0., 1e-9, 17)
    for delay in (1e9, -1e9):
        h = np.exp(-2j * np.pi * f * delay)
        with ExitStack() as stack:
            guards = [stack.enter_context(patch(target, side_effect=AssertionError("不應配置 FFT")))
                      for target in ("numpy.fft.rfftfreq", "numpy.fft.rfft", "numpy.fft.irfft", "numpy.pad")]
            try:
                apply_h(t, v, f, h)
            except ScopeError as exc:
                assert "記錄太短" in str(exc), str(exc)
            else:
                raise AssertionError("超大延遲應拒絕")
            assert all(guard.call_count == 0 for guard in guards)
    # 縮小上限以使用真實小陣列驗證 4 倍補長及 2 次方進位，不冒 OOM 風險。
    f = np.array([0., .5e9])
    h = np.ones(2, complex)
    with patch("scope_tool.analysis.deembed.MAX_NFFT", 128):
        out, _ = apply_h(t[:32], v[:32], f, h)
        assert np.allclose(out, v[:32])  # nfft 等於上限仍可使用。
        with ExitStack() as stack:
            guards = [stack.enter_context(patch(target, side_effect=AssertionError("不應配置 FFT")))
                      for target in ("numpy.fft.rfftfreq", "numpy.fft.rfft", "numpy.fft.irfft", "numpy.pad")]
            try:
                apply_h(t, v, f, h)
            except ScopeError as exc:
                assert "FFT 點數 256 超過上限 128" in str(exc), str(exc)
            else:
                raise AssertionError("超長 FFT 應拒絕")
            assert all(guard.call_count == 0 for guard in guards)
    print("#5 巨量正負延遲／FFT 超限於配置前拒絕；FFT 上限邊界 OK")


def synthetic_check() -> None:
    _allocation_check()
    dt, fc, delay = 1e-11, 4e9, 37e-11
    t = np.arange(32768) * dt
    f = np.linspace(0., .5 / dt, 32769)
    # 已知單極有損通道，含傳播延遲；非週期多脈衝覆蓋多個頻帶。
    v = sum(a * np.exp(-.5 * ((t - c) / w) ** 2) for a, c, w in (
        (1., 80e-9, .18e-9), (-.7, 130e-9, .3e-9), (.5, 220e-9, .12e-9)))
    s = np.exp(-2j * np.pi * f * delay) / (1 + 1j * f / fc)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model.s2p"
        _write_s2p(path, f, s)
        embedded, _ = deembed(t, v, path, "embed")
        restored, _ = deembed(t, embedded, path, "deembed", bw=fc)
        reference = lowpass(t, v, fc)
        cut = slice(len(t) // 10, -len(t) // 10)
        error, lag = _nrmse(restored[cut], reference[cut]), _lag(restored[cut], reference[cut])
        print(f"#2 往返 NRMSE={error:.9g}；延遲誤差={lag * dt:.9g} s（dt={dt:.9g} s）")
        assert error <= 1e-3 and abs(lag) <= 1, (error, lag)
        # 正負延遲都驗證，包含 de-embed 的非因果支撐。
        for sign in (1, -1):
            pure = np.exp(-2j * np.pi * f * delay * sign)
            on, info = apply_h(t, v, f, pure, bw=None, remove_delay=True)
            off, _ = apply_h(t, v, f, pure, bw=None)
            measured = _lag(off, v) * dt
            unchanged = _nrmse(on, v)
            print(f"#3 純延遲 {sign:+d}：開 NRMSE={unchanged:.9g}；關平移={measured:.9g} s")
            assert unchanged <= 1e-9 and abs(measured - sign * delay) <= dt
            assert abs(info["removed_delay_s"] - sign * delay) <= dt
        notch = 1 - .99 * np.exp(-.5 * ((f - 6e9) / .3e9) ** 2)
        _write_s2p(path, f, notch.astype(complex))
        out, info = deembed(t, v, path, "deembed", bw=None)
        bands = info["limited_bands_hz"]
        print(f"#4 -40 dB 凹陷：觸限頻帶={bands} Hz；輸出有限={bool(np.all(np.isfinite(out)))}")
        assert bands and bands[0][0] < 6e9 < bands[0][1] and np.all(np.isfinite(out))
        _write_s2p(path, f, np.zeros_like(f, dtype=complex))
        assert np.all(np.isfinite(deembed(t, v, path, "deembed", bw=None, max_boost_db=None)[0]))
        _write_s2p(path, f, s)
        default, _ = deembed(t, v, path, "deembed")
        explicit, _ = deembed(t, v, path, "deembed", bw=.5 / dt)
        assert np.array_equal(default, explicit)
    # 無 DC 的最低點保持連續內插；深度低於下限、頻帶外漸降都應有限。
    assert np.all(np.isfinite(apply_h(t, v, f[1:], s[1:])[0]))
    # 窄帶高斯波包驗證缺 DC 的相位橋接、帶外餘弦漸降與提升上限。
    envelope = np.exp(-.5 * ((t - 160e-9) / 8e-9) ** 2)
    model_f = np.array([2e9, 4e9, 8e9])
    model_h = np.full(3, -1j)
    probe = envelope * np.cos(2 * np.pi * 1e9 * t)
    output, _ = apply_h(t, probe, model_f, model_h)
    shifted = t - 1 / (8e9)
    expected = np.exp(-.5 * ((shifted - 160e-9) / 8e-9) ** 2) * np.cos(2 * np.pi * 1e9 * shifted)
    assert _nrmse(output, expected) < 1e-3
    for freq, gain in ((8.4e9, .5), (9e9, 0.)):
        probe = envelope * np.cos(2 * np.pi * freq * t)
        output, _ = apply_h(t, probe, model_f, np.ones(3, complex))
        if gain == .5:
            # 線性餘弦漸降作用於波包的每個頻率，含包絡的一階導數項。
            derivative = -(t - 160e-9) / (8e-9) ** 2 * envelope
            expected = .5 * probe - np.pi / (2 * .8e9) / (2 * np.pi) * derivative * np.sin(2 * np.pi * freq * t)
        else:
            expected = np.zeros_like(t)
        assert np.sqrt(np.mean((output - expected) ** 2) / np.mean(probe ** 2)) < .003
    for cap, gain in ((20, 10.), (None, 100.)):
        output, info = apply_h(t, v, f, np.full_like(f, 100., dtype=complex), max_boost_db=cap)
        assert _nrmse(output, gain * v) < 1e-9
        assert bool(info["limited_bands_hz"]) == (cap is not None)
    for bad in (lambda: apply_h(t[:8], v[:8], f, np.exp(-2j * np.pi * f * 100 * dt)),
                lambda: apply_h(t, v, f, s, bw=0),
                lambda: apply_h(t, v, f, s, remove_delay=True, weight=-np.ones_like(f)),
                lambda: apply_h(t, v, f[::-1], s),
                lambda: apply_h(t, v, f, s, max_boost_db=np.inf),
                lambda: apply_h(t, v, f, s * np.nan)):
        try:
            bad()
            raise AssertionError("無效輸入或過短記錄應拒絕")
        except ScopeError:
            pass


def _welch_h1(before: np.ndarray, after: np.ndarray, dt: float) -> tuple[np.ndarray, np.ndarray]:
    """32768 點 Hann 窗、50% 重疊；僅使用訓練半段估 H1。"""
    n = 32768
    window = np.hanning(n)
    cross, power = np.zeros(n // 2 + 1, complex), np.zeros(n // 2 + 1)
    count = 0
    for start in range(0, len(before) - n + 1, n // 2):
        b, a = before[start:start + n], after[start:start + n]
        b = np.fft.rfft((b - b.mean()) * window)
        a = np.fft.rfft((a - a.mean()) * window)
        cross += a * b.conj()
        power += abs(b) ** 2
        count += 1
    if not count:
        raise ScopeError("實機訓練資料不足一個 Welch 區段。")
    h = np.divide(cross, power, out=np.zeros_like(cross), where=power > 0)
    return np.fft.rfftfreq(n, dt), h


def real_check() -> float | None:
    root = Path(__file__).resolve().parents[2] / "H5參考波形"
    paths = [root / "deembed_before_m2.h5", root / "deembed_after_m1.h5"]
    if not all(path.exists() for path in paths):
        print("#6 SKIP：實機 H5 資料檔不存在")
        return None
    # 沿用唯讀 reader；h5py 只由既有儲存模組使用。
    from scope_tool.storage.reader import read_waveform_file
    before, after = [read_waveform_file(path)[0] for path in paths]
    dt = uniform_dt(before.time)
    assert abs(uniform_dt(after.time) / dt - 1) < 1e-9
    use = (before.time >= max(before.time[0], after.time[0])) & (
        before.time <= min(before.time[-1], after.time[-1]))
    t, b = before.time[use], before.voltage[use]
    a = np.interp(t, after.time, after.voltage)
    half = len(t) // 2
    f, h = _welch_h1(b[:half], a[:half], dt)
    # H1 已包含儀器的延遲與頻率響應，不另外移除延遲或重複加 Bessel。
    # 使用完整 Welch 頻格，避免任意裁掉量測到的響應。
    predicted, info = apply_h(t[half:], b[half:], f, h, bw=None)
    error = _nrmse(predicted[2000:-2000], a[half:][2000:-2000])
    print(f"#6 實機 NRMSE={error:.9g}（門檻 <=0.03）；重疊={len(t)} 點；訓練={half} 點")
    print(f"#6 觸限頻帶={info['limited_bands_hz']} Hz")
    return error


def _self_check() -> None:
    from scope_tool.analysis.touchstone import _self_check as touchstone_check
    touchstone_check()
    synthetic_check()
    error = real_check()
    assert error is None or error <= .03, f"#6 NRMSE={error:.9g} 超過 0.03"
    print("analysis.deembed_check self-check OK")


if __name__ == "__main__":
    _self_check()
