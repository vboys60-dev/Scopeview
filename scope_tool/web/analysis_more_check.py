"""Web 額外量測、來源競態、快照失效與匯出原子寫入的回歸檢查。"""
from __future__ import annotations

import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Callable
from unittest.mock import patch

import numpy as np
from scope_tool.analysis.measure import MEASUREMENTS
from scope_tool.analysis.measure_extra import EXTRA
from scope_tool.contracts import ScopeError, Waveform
from scope_tool.web.analysis_api import Analysis, fft_bytes
from scope_tool.web.analysis_util import BadRequest, StaleError
from scope_tool.web.analysis_params import validate_params
from scope_tool.web.i3c_synth import Bus, write_csv


def _raises(kind: type[Exception], fn: Callable) -> Exception:
    try:
        fn()
    except kind as exc:
        return exc
    raise AssertionError(f"應拋出 {kind.__name__}")


def _spectrum(a: Analysis, source: str, rbw: float | None = None) -> dict:
    return a.fft(source, None, {}, "Hanning", "dBV", 50., 3, -80., "Decreasing Magnitude", rbw)


def _decode(a: Analysis, source: str) -> dict:
    result = a.decode("i3c", {"scl": source, "sda": "CHAN2"}, {"scl": None, "sda": None}, {})
    assert result["ok"], result
    return result


def _state_check(source: Path, out: Path) -> None:
    for change in ("衍生", "移除槽", "換槽"):
        for secondary in (False, True):
            a = Analysis()
            a.open_waveform(str(source))
            if change == "衍生":
                channel = a.math("絕對值", "CHAN1", None, 0)["name"]
            else:
                a.add_waveform(str(source), "Mem1", [])
                channel = "Mem1.CHAN1"
            entry = (dict(channel="CHAN1", channel2=channel, name="電壓比") if secondary else
                     dict(channel=channel, name="Vmax"))
            m = a.measure([entry], None, {}, "10/50/90 %")
            sid, did = _spectrum(a, channel)["spectrum_id"], _decode(a, channel)["decode_id"]
            old = a._snap, a._spec, a._dec
            unrelated = a.math("反相", "CHAN2", None, 0)["name"]
            a.remove_channel(unrelated)
            assert all(x is y for x, y in zip(old, (a._snap, a._spec, a._dec)))
            if change == "衍生":
                a.remove_channel(channel)
            elif change == "移除槽":
                a.remove_slot("Mem1")
            else:
                a.add_waveform(str(source), "Mem1", [])
            assert a._snap is a._spec is a._dec is None
            for operation in (
                    lambda: a.export_measurements(m["results"], m["gen"], m["revision"], str(out)),
                    lambda: a.fft_track_rf(sid, 0, 0, -80),
                    lambda: fft_bytes(a, sid, 0, 1e8, 100, False),
                    lambda: a.decode_frames(did), lambda: a.decode_bits(did, 0, 1),
                    lambda: a.export_decode(did, str(out))):
                _raises(StaleError, operation)
    # 一般 FFT 與 Welch 的 ScopeError 都必須清掉前一次成功的頻譜。
    a = Analysis()
    a.open_waveform(str(source))
    original = a._waves[0]
    bad_time = original.time.copy()
    bad_time[len(bad_time) // 2:] += 1e-7
    for rbw in (None, 5e6):
        sid = _spectrum(a, "CHAN1")["spectrum_id"]
        with a._lock:
            a._waves[0] = Waveform("CHAN1", bad_time, original.voltage)
        _raises(ScopeError, lambda: _spectrum(a, "CHAN1", rbw))
        assert a._spec is None
        _raises(StaleError, lambda: fft_bytes(a, sid, 0, 1e8, 100, False))
        with a._lock:
            a._waves[0] = original


def _race_check(source: Path) -> None:
    from scope_tool.web import analysis_api, i3c_decode

    # 真正跨執行緒暫停核心計算，同世代替換來源後才允許計算返回。
    for operation in ("單來源", "雙來源 A", "雙來源 B", "deembed", "解碼"):
        for change in ("換槽", "移除衍生"):
            a = Analysis()
            a.open_waveform(str(source))
            a.add_waveform(str(source), "Mem1", [])
            ch = "Mem1.CHAN1" if change == "換槽" else a.math("絕對值", "CHAN1", None, 0)["name"]
            if operation == "deembed":
                target, real = "scope_tool.web.analysis_api.derive_deembed", None
                run = lambda: a.deembed(ch, "假網路.s2p", "embed", None, False, None)
            elif operation == "解碼":
                target, real = "scope_tool.web.i3c_decode.run", i3c_decode.run
                run = lambda: _decode(a, ch)
            else:
                target, real = "scope_tool.web.analysis_api.mathfn.derive", analysis_api.mathfn.derive
                left, right = ("CHAN1", ch) if operation == "雙來源 B" else (ch, "CHAN2")
                run = lambda: a.math("反相" if operation == "單來源" else "加", left, right, 0)
            entered, resume = Event(), Event()
            def interrupted(*args: object, **kwargs: object) -> object:
                result = real(*args, **kwargs) if real else (args[1].copy(), {"limited_bands_hz": []})
                entered.set()
                assert resume.wait(5), "來源變更未完成"
                return result
            gen, next_f = a._gen, a._next_f
            with patch(target, side_effect=interrupted), ThreadPoolExecutor(1) as pool:
                future = pool.submit(run)
                try:
                    assert entered.wait(5), operation
                    if change == "換槽":
                        a.add_waveform(str(source), "Mem1", [])
                    else:
                        a.remove_channel(ch)
                    expected = list(a._waves)
                finally:
                    resume.set()
                _raises(StaleError, lambda: future.result(timeout=5))
            assert a._gen == gen and a._next_f == next_f and a._dec is None
            assert len(a._waves) == len(expected) and all(x is y for x, y in zip(a._waves, expected))
    # 無關槽位變更不應拒絕仍有效的來源。
    a = Analysis()
    a.open_waveform(str(source))
    real = analysis_api.mathfn.derive
    def unrelated(*args: object, **kwargs: object) -> tuple:
        result = real(*args, **kwargs)
        a.add_waveform(str(source), "Mem2", [])
        return result
    with patch("scope_tool.web.analysis_api.mathfn.derive", side_effect=unrelated):
        assert a.math("反相", "CHAN1", None, 0)["name"] == "F1"


def _atomic_check(source: Path, out: Path) -> None:
    a = Analysis()
    a.open_waveform(str(source))
    m = a.measure([dict(channel="CHAN1", name="Vmax")], None, {}, "10/50/90 %")
    did = _decode(a, "CHAN1")["decode_id"]
    exports = (lambda: a.export_measurements(m["results"], m["gen"], m["revision"], str(out)),
               lambda: a.export_decode(did, str(out)), lambda: a.export_report("<html>報告</html>", str(out)))
    opened = Path.open
    for export in exports:
        for stage in ("開啟", "部分寫入", "更名"):
            before = {p: p.read_bytes() for p in out.iterdir()}
            def broken_open(path: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
                if path.suffix == ".tmp" and mode == "w":
                    if stage == "部分寫入":
                        with opened(path, mode, *args, **kwargs) as stream:
                            stream.write("部分內容")
                    raise OSError("模擬寫入失敗")
                return opened(path, mode, *args, **kwargs)
            def broken_replace(src: Path, dst: Path) -> None:
                assert src.stat().st_size > 0 and dst.stat().st_size == 0
                raise OSError("模擬更名失敗")
            manager = (patch("scope_tool.storage.writer.os.replace", side_effect=broken_replace) if stage == "更名"
                       else patch.object(Path, "open", broken_open))
            with manager:
                _raises(ScopeError, export)
            assert {p: p.read_bytes() for p in out.iterdir()} == before, stage
        p = Path(export()["path"])
        assert p.stat().st_size > 0 and not list(out.glob("*.tmp"))
    # 非 I/O 的序列化例外也不得遺留 timestamped 佔位或暫存檔。
    before = set(out.iterdir())
    for export in exports[:2]:
        with patch("csv.writer", side_effect=ValueError("模擬序列化失敗")):
            _raises(ValueError, export)
        assert set(out.iterdir()) == before


def _row_identity_check(source: Path, out: Path) -> None:
    a = Analysis()
    a.open_waveform(str(source))
    m = a.measure([dict(channel="CHAN1", name="Vmax"), dict(channel="CHAN1", channel2="CHAN9", name="電壓比")],
                  None, {}, "10/50/90 %")
    good = m["results"]
    assert good[0]["ok"] and not good[1]["ok"]  # 後端正常回傳的失敗列仍可匯出
    assert Path(a.export_measurements(good, m["gen"], m["revision"], str(out))["path"]).exists()
    forged = [[{}, {}], good[::-1], [good[0], None]]
    for i, key, value in ((0, "channel", "CHAN2"), (1, "channel2", "CHAN2"), (0, "name", "Vmin"),
                          (0, "ok", False), (1, "ok", True), (0, "revision", None), (1, "revision", m["revision"] - 1)):
        rows = [dict(r) for r in good]
        rows[i][key] = value
        forged.append(rows)
    for rows in forged:
        _raises(StaleError, lambda: a.export_measurements(rows, m["gen"], m["revision"], str(out)))


def _backend_check() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source, out = root / "匯流排.csv", root / "匯出"
        out.mkdir()
        write_csv(source, Bus().start().header(0x30).byte_w(0xA5).stop().target_reset().render())
        _state_check(source, out)
        _race_check(source)
        _atomic_check(source, out)
        _row_identity_check(source, out)


def _self_check() -> None:
    t = np.arange(401, dtype=float)
    v = np.r_[np.tile(np.r_[np.zeros(20), np.full(20, 2.)], 10), 0.]
    a = Analysis()
    a._gen, a._units, a._waves = 1, {"A": "V"}, [Waveform("A", t, v)]
    assert not set(EXTRA) & set(MEASUREMENTS)
    for threshold in ("10/50/90 %", "20/50/80 %"):
        for name, expected in zip(EXTRA, (1, 10, 10, 10, 9)):
            for all_edges in (True, False):
                row = a.measure([dict(channel="A", name=name, all_edges=all_edges)], None, {}, threshold)["results"][0]
                assert row["ok"] and row["stats"]["current"] == expected, row
                assert row["unit"] == ("V" if name == "Vmid" else "")
        row = a.measure([dict(channel="A", name="+脈衝計數")], [21., 61.], {}, threshold)["results"][0]
        assert row["ok"] and row["stats"]["current"] == 0, row
    a._waves = [Waveform("A", t, v), Waveform("B", t, np.roll(v, 3))]
    entry = dict(channel="A", channel2="B", name="Delta Time", rising=True, edge_num=2, edge_num2=2)
    def result(e=entry, rng=None, dx=None):
        return a.measure([e], rng, dx or {}, "10/50/90 %")["results"][0]
    assert abs(result()["stats"]["current"] - 3) < 1e-10
    assert abs(result({**entry, "edge_level":"lower", "edge_level2":"upper"})["stats"]["current"] - 3.8) < 1e-10
    assert result(dx={"B": -5})["stats"]["current"] == -2
    assert "EDGE_NOT_FOUND" in result({**entry, "edge_num":100})["reason"]
    assert abs(result({**entry, "edge_num":1, "edge_num2":1}, [20., 200.])["stats"]["current"] + 37) < 1e-10
    for bad in (0, 65535, 1.5, True):
        try:
            result({**entry, "edge_num":bad})
            raise AssertionError(bad)
        except BadRequest:
            pass
    for key, value in (("edge_level", "bad"), ("edge_num", 1.5)):
        try:
            validate_params("measure", dict(entries=[{**entry, key:value}], range=None, dx={}, threshold="10/50/90 %"))
            raise AssertionError(value)
        except BadRequest:
            pass
    for name in list(MEASUREMENTS) + list(EXTRA) + ["延遲", "相位", "電壓比", "Delta Time"]:
        e = dict(channel="A", name=name, rising=True, track=True)
        if name in ("延遲", "相位", "電壓比", "Delta Time"):
            e["channel2"] = "B"
        row = result(e, dx={"A": 2, "B": -1})
        assert row["ok"], (name, row)
        points = row["marks"]
        if name == "電壓比" or "計數" in name:
            assert points is None
        else:
            assert points and all(len(p) == 3 and p[2] in ("A", "B") for p in points), (name, points)
            if name == "Delta Time":
                assert abs(points[0][0] - 21.5) < 1e-12 and abs(points[1][0] - 21.5) < 1e-12, points
            if name == "Vmax":
                assert points == [[22., 2., "A"]], points
    for mode in ("full", "cycles", "cycle"):
        row = result(dict(channel="A", name="Vavg", mode=mode, rising=True, track=True), dx={"A":2})
        assert row["ok"] and len(row["marks"]) == 2, row
    try:
        result(dict(channel="A", name="Vmax", track="yes"))
        raise AssertionError("track must be boolean")
    except BadRequest:
        pass
    a._waves = [Waveform("A", t, np.zeros_like(t))]
    for name in EXTRA:
        row = a.measure([dict(channel="A", name=name)], None, {}, "10/50/90 %")["results"][0]
        assert not row["ok"] and "TOP_EQ_BASE" in row["reason"], row
    _backend_check()
    print("analysis_more_check self-check OK")


if __name__ == "__main__":
    _self_check()
