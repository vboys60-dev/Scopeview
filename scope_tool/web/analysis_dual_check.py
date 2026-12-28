"""雙來源量測的服務整合自檢：顯示時間、游標、契約、失敗列與 CSV。"""
from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np

from scope_tool.contracts import Waveform
from scope_tool.web.analysis_api import Analysis
from scope_tool.web.analysis_params import validate_params
from scope_tool.web.analysis_util import BadRequest


def _memo_check() -> None:
    import sys
    from contextlib import nullcontext
    from types import FrameType
    from scope_tool.analysis import edge, measure
    from scope_tool.web import analysis_measure as service

    a = Analysis()
    t = np.arange(4000, dtype=float) / 1000 - 2
    v = np.sin(2 * np.pi * 5 * t)
    a._gen = 1
    a._waves = [Waveform("CH1", t, 2 * v + 7), Waveform("CH2", t + .015, v - 13)]
    a._units = {"CH1": "V", "CH2": "V"}
    rows = [dict(channel="CH1", name=n, track=True, all_edges=all_edges, rising=up)
            for n in ("週期", "頻率", "+寬度", "工作週期", "Vtop", "Vmid", "上升邊緣計數")
            for all_edges, up in ((True, True), (False, False))]
    rows += [dict(channel="CH1", name=n, track=True, mode=mode, rising=up)
             for n in ("Vavg", "Vrms(AC)", "Vrms(DC)")
             for mode in ("full", "cycles", "cycle") for up in (True, False)]
    rows += [dict(channel="CH1", channel2="CH2", name=n, track=True,
                  rising=True, rising2=up, edge_num=2, edge_num2=3,
                  edge_level="lower", edge_level2="upper")
             for n in ("延遲", "相位", "電壓比", "Delta Time") for up in (True, False)]
    rows += [dict(channel="CH1", name="Vmax"), dict(channel="deleted", name="Vtop")]
    original = service.shared

    def run(enabled: bool, entries: list, rng: list | None, dx: dict, threshold: str) -> list:
        service.shared = original if enabled else lambda: nullcontext(lambda *arrays: None)
        try:
            result = a.measure(entries, rng, dx, threshold)["results"]
            return [{k: v for k, v in row.items() if k != "revision"} for row in result]
        finally:
            service.shared = original

    for threshold in measure.THRESHOLDS:
        for rng in (None, [-.75, 1.25], [1.25, -.75], [10, 11]):
            for dx in ({}, {"CH1": .04, "CH2": -.025}, {"CH1": 10}):
                cached = run(True, rows, rng, dx, threshold)
                assert cached == run(False, rows, rng, dx, threshold), (threshold, rng, dx)
                if rng is None and not dx:
                    assert all(r["ok"] for r in cached[:-1])
                    assert any(r.get("marks") for r in cached)
    # 同一工作內切換閾值、切片與顯示時間，逐項對照未包裝的原始函式。
    with original() as register:
        for selection in (slice(None), slice(500, 3500)):
            signal = v[selection]
            register(signal)
            for dx in (0, .05):
                times = t[selection] + dx
                register(times)
                assert measure.validate(times, signal) is None
                lv = measure.levels(signal)
                assert lv == measure.levels.__wrapped__(signal)
                for pct in ((10, 50, 90), (20, 50, 80), (20, 60, 80)):
                    thresholds = tuple(lv[3] + (lv[2] - lv[3]) * p / 100 for p in pct)
                    found = edge.edges(times, signal, *thresholds)
                    assert found == edge.edges.__wrapped__(times, signal, *thresholds)
                    assert edge.edges(times, signal, *thresholds) is found
    # 以原始函式的進入次數計數，包含追蹤再次取得同一組邊緣的情況。
    codes = {f.__wrapped__.__code__: n for n, f in
             (("validate", measure.validate), ("levels", measure.levels), ("edges", edge.edges))}
    counts = {}

    def profile(frame: FrameType, event: str, arg: object) -> None:
        if event == "call" and frame.f_code in codes:
            n = codes[frame.f_code]
            counts[n] = counts.get(n, 0) + 1

    selected = [dict(channel="CH1", name=n, track=True) for n in
                ("週期", "頻率", "+寬度", "-寬度", "工作週期", "上升時間", "下降時間", "Vtop")]
    previous = sys.getprofile()
    try:
        sys.setprofile(profile)
        run(True, selected, [-1, 1], {"CH1": .02}, "10/50/90 %")
        assert counts == {"validate": 1, "levels": 1, "edges": 1}, counts
        counts.clear()
        run(False, selected, [-1, 1], {"CH1": .02}, "10/50/90 %")
        assert counts == {"validate": 8, "levels": 16, "edges": 14}, counts
        counts.clear()
        dual = [r for r in rows if r["name"] in ("延遲", "相位", "Delta Time")]
        run(True, dual, [-1, 1], {"CH1": .02, "CH2": -.03}, "10/50/90 %")
        assert counts == {"validate": 2, "levels": 2, "edges": 2}, counts
    finally:
        sys.setprofile(previous)
    # 四通道輪流與交錯量測，逐列統計與追蹤點皆須與關閉快取完全相同。
    a._waves += [Waveform("CH3", t, 3*v+2), Waveform("CH4", t, 4*v-1)]
    a._units.update(CH3="V", CH4="V")
    multi = [dict(channel=ch, name=name, track=True) for ch in
             ("CH1", "CH2", "CH3", "CH4", "CH1", "CH3") for name in ("頻率", "週期")]
    assert run(True, multi, None, {}, "10/50/90 %") == run(False, multi, None, {}, "10/50/90 %")
    print("analysis memo regression self-check OK")


def _self_check() -> None:
    from scope_tool.web.analysis_current_check import api_check
    api_check(True)
    _memo_check()
    a = Analysis()
    t = np.arange(4000, dtype=float) / 1000
    v = np.tile(np.r_[np.zeros(100), np.ones(100)], 20)
    a._gen = 1
    a._waves = [Waveform("CH1", t, v*2+7), Waveform("CH2", t+.05, v-13)]
    a._units = {"CH1": "V", "CH2": "V"}
    entries = [dict(channel="CH1", channel2="CH2", name=n, rising=True) for n in ("延遲", "相位", "電壓比")]

    def run(rows: list = entries, rng: list | None = None, dx: dict | None = None) -> dict:
        return a.measure(rows, rng, dx or {}, "10/50/90 %")

    batch = run()
    for row, value, unit in zip(batch["results"], (.05, 90, 6.020599913279624), ("s", "°", "dB")):
        assert row["ok"] and row["channel2"] == "CH2" and row["unit"] == unit
        assert np.isclose(row["stats"]["current"], value)
    assert np.isclose(run(dx={"CH1": .02, "CH2": .03})["results"][0]["stats"]["current"], .06)
    assert np.isclose(run(dx={"CH1": .1})["results"][0]["stats"]["current"], -.05)
    cursor = run(rng=[.06, .95])
    assert cursor["results"][0]["stats"]["count"] == 5
    assert cursor["results"][1]["stats"]["count"] == 4
    rev = run(rng=[.95, .06])
    assert [r["stats"] for r in cursor["results"]] == [r["stats"] for r in rev["results"]]
    # 各來源各切各自時間／dx；空來源與已刪除均為具名失敗。
    for dx, reason in (({"CH2": 10}, "來源 2"), ({"CH1": 10}, "來源 1：所選範圍內沒有資料")):
        assert all(reason in r["reason"] and not r["ok"] for r in run(rng=[0, 1], dx=dx)["results"])
    for ch in ("CH1", "CH2"):
        missing = [dict(e, **{ "channel" if ch == "CH1" else "channel2": "deleted" }) for e in entries]
        assert all(r["reason"] == "來源通道已刪除" for r in run(missing)["results"])
    missing = [dict(e, channel2="deleted") for e in entries]
    assert all(r["reason"] == "來源通道已刪除" for r in run(missing, [0, 1], {"CH1": 10})["results"])
    for n in ("延遲", "相位", "電壓比"):
        params = dict(entries=[dict(channel="CH1", name=n, rising=True)], range=None, dx={}, threshold="10/50/90 %")
        for fn in (lambda: validate_params("measure", params), lambda: a.measure(**params)):
            try:
                fn()
                raise AssertionError("缺少 channel2 應回 BAD_REQUEST")
            except BadRequest:
                pass
    for field, value in (("channel2", None), ("channel2", 2), ("rising2", None), ("rising2", 1)):
        try:
            validate_params("measure", dict(entries=[dict(entries[0], **{field:value})], range=None, dx={}, threshold="10/50/90 %"))
            raise AssertionError("可選欄型別仍須驗證")
        except BadRequest:
            pass
    single = run([dict(channel="CH1", name="Vmax", rising=True, channel2="deleted", rising2=False)])["results"][0]
    assert single["ok"] and "channel2" not in single
    # CSV 使用後端快照，來源 2 併入量測標籤，與畫面相同。
    with tempfile.TemporaryDirectory() as tmp:
        batch = run([dict(entries[0], rising2=False), *entries[1:]])
        dest = a.export_measurements(batch["results"], 1, batch["revision"], tmp)
        text = Path(dest["path"]).read_text(encoding="utf-8-sig")
        for label in ("Delay(CH1→CH2 ↑↓)", "Phase(CH1→CH2 ↑↑)", "Gain(CH1→CH2)"):
            assert label in text
    print("analysis_dual self-check OK")


def _benchmark() -> None:
    """可選大資料驗收；每種模式使用全新子程序，避免峰值 RSS 與配置器互相污染。"""
    import json
    import os
    import resource
    import subprocess
    import sys
    import time
    from contextlib import nullcontext
    from scope_tool.web import analysis_measure as service

    case = os.environ.get("SCOPE_MEMO_BENCH_CASE")
    if case:
        channels, enabled = case.split(":")
        n = int(channels)
        t = np.arange(10_000_000, dtype=float) * 1e-9
        a = Analysis()
        a._gen = 1
        # 每週期 40 點；四通道共用擷取時間軸，各自擁有電壓陣列。
        a._waves = [Waveform(f"CH{i+1}", t, np.sin(np.arange(t.size, dtype=float) * (2*np.pi/40) + i*.1))
                    for i in range(n)]
        a._units = {w.channel: "V" for w in a._waves}
        names = ("週期", "頻率", "+寬度", "-寬度", "工作週期", "上升時間", "下降時間", "Vtop")
        track = n == 1 or os.environ.get("SCOPE_MEMO_BENCH_TRACK", "1") == "1"
        rows = [dict(channel=w.channel, name=name, track=track) for w in a._waves
                for name in (names if n == 1 else ("頻率",))]
        if enabled == "0":
            service.shared = lambda: nullcontext(lambda *arrays: None)
        start = time.perf_counter()
        result = a.measure(rows, None, {}, "10/50/90 %")["results"]
        elapsed = time.perf_counter() - start
        assert all(r["ok"] for r in result), result
        # macOS 的 ru_maxrss 為位元組；其他 Unix 為 KiB。
        mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
        print(json.dumps(dict(case=case, seconds=elapsed, peak_mb=mb,
                              stats=[r["stats"] for r in result]), ensure_ascii=False))
        return
    results = {}
    for n in (4, 1):
        for enabled in (0, 1):
            key = f"{n}:{enabled}"
            env = dict(os.environ, SCOPE_MEMO_BENCH_CASE=key)
            child = subprocess.run([sys.executable, "-B", "-m", "scope_tool.web.analysis_dual_check"],
                                   env=env, capture_output=True, text=True, check=True, timeout=240)
            results[key] = json.loads(child.stdout)
    ratio = results["4:1"]["peak_mb"] / results["4:0"]["peak_mb"]
    speed = results["1:0"]["seconds"] / results["1:1"]["seconds"]
    report = dict(results=results, memory_ratio=ratio, speedup=speed,
                  four_channel_track=os.environ.get("SCOPE_MEMO_BENCH_TRACK", "1") == "1")
    if os.environ.get("SCOPE_MEMO_BENCH_REPORT"):
        Path(os.environ["SCOPE_MEMO_BENCH_REPORT"]).write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"四通道峰值比={ratio:.3f}；單通道八項加速={speed:.2f} 倍", flush=True)
    assert all(results[f"{n}:0"]["stats"] == results[f"{n}:1"]["stats"] for n in (1, 4))
    assert ratio <= 1.10, f"四通道峰值比 {ratio:.3f} 超過 110%"
    assert speed >= 5, f"單通道八項加速 {speed:.2f} 倍不足 5 倍"
    print("analysis memo performance self-check OK")


if __name__ == "__main__":
    import os
    if os.environ.get("SCOPE_MEMO_BENCH"):
        _benchmark()
    else:
        _self_check()
