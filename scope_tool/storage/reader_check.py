"""reader 自檢（入口：python3 -m scope_tool.storage.reader）。"""

from __future__ import annotations

import csv
from pathlib import Path

import h5py
import numpy as np

from scope_tool.contracts import ScopeError
from scope_tool.storage.reader import read_file_info, read_waveform_bytes, read_waveform_file


def _self_check() -> None:
    """自我檢查。寫測試檔讀回驗證。"""
    import tempfile
    import shutil

    tmpdir = Path(tempfile.gettempdir()) / "scope_tool_reader_test"
    tmpdir.mkdir(exist_ok=True)

    try:
        # 測試 0：BIN 走 .bin 分派，通道名＝標籤（資料檔不存在則略過）
        real = Path(__file__).resolve().parents[2] / "X6000A-解碼" / "I2C" / "x6000i2c1.bin"
        if real.exists():
            assert [w.channel for w in read_waveform_file(real)] == ["SDA1", "SCL1"]

        real_h5 = real.parent / "x6000i2c2.h5"  # 資料集名 "Channel 1 Data"（含空格）
        if real_h5.exists():
            assert [w.channel for w in read_waveform_file(real_h5)] == ["CHAN1", "CHAN3"]

        # 測試 1：CSV
        csv_file = tmpdir / "test.csv"
        with open(csv_file, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["Time(s)", "CH1(V)", "CH2(V)"])
            writer.writerow([0.0, 1.0, 2.0])
            writer.writerow([1e-6, 1.1, 2.1])
            writer.writerow([2e-6, 1.2, 2.2])

        wf = read_waveform_file(csv_file)
        assert len(wf) == 2, f"CSV：通道數錯誤 {len(wf)}"
        assert [waveform.channel for waveform in wf] == ["CHAN1", "CHAN2"]
        assert len(wf[0].time) == 3, f"CSV：點數錯誤"
        assert abs(wf[0].time[0] - 0.0) < 1e-12 and abs(wf[0].time[-1] - 2e-6) < 1e-12
        assert abs(wf[0].voltage[0] - 1.0) < 1e-12

        # UTF-8 BOM 不應成為時間欄名的一部分。
        bom_file = tmpdir / "bom.csv"
        bom_file.write_bytes(b"\xef\xbb\xbf" + csv_file.read_bytes())
        bom = read_waveform_file(bom_file)
        assert [w.channel for w in bom] == [w.channel for w in wf]
        assert all(np.array_equal(a.time, b.time) and np.array_equal(a.voltage, b.voltage)
                   for a, b in zip(bom, wf))

        # 測試 2：HDF5（含 /ScopeTool）
        h5_file = tmpdir / "test.h5"
        with h5py.File(h5_file, "w") as hf:
            hf.create_group("ScopeTool").attrs["Model"] = "DSO-X 3014G"
            wf_group = hf.create_group("Waveforms")

            for ch_num in [1, 2]:
                ch_group = wf_group.create_group(f"Channel {ch_num}")
                data = ch_group.create_dataset(
                    f"Channel {ch_num}Data",
                    data=np.array([1.0 + ch_num*0.1*i for i in range(3)], dtype=np.float64)
                )
                data.attrs["XInc"] = 1e-6
                data.attrs["XOrg"] = 0.0
                data.attrs["YInc"] = 0.1
                data.attrs["YOrg"] = float(ch_num)
                data.attrs["YReference"] = 0
                data.attrs["NumPoints"] = 3

        assert read_file_info(h5_file)["Model"] == "DSO-X 3014G"
        wf = read_waveform_file(h5_file)
        assert len(wf) == 2
        assert len(wf[0].time) == 3
        assert abs(wf[0].time[0] - 0.0) < 1e-12 and abs(wf[0].time[-1] - 2e-6) < 1e-12

        assert wf[0].time is wf[1].time and not wf[0].time.flags.writeable
        assert np.array_equal(wf[0].time, np.arange(3, dtype=np.float64) * 1e-6 + 0.0)
        with h5py.File(h5_file, "a") as hf:  # 軸不同不共用；順便驗中文檔名
            hf["Waveforms/Channel 2/Channel 2Data"].attrs["XOrg"] = 1e-3
        zh = read_waveform_file(Path(shutil.copy(h5_file, tmpdir / "中文波形.h5")))
        assert zh[0].time is not zh[1].time and not zh[1].time.flags.writeable
        assert np.array_equal(zh[1].time, np.arange(3, dtype=np.float64) * 1e-6 + 1e-3)

        # 測試 3：HDF5 無 /ScopeTool
        h5_no_scope = tmpdir / "test_no_scope.h5"
        with h5py.File(h5_no_scope, "w") as hf:
            wf_group = hf.create_group("Waveforms")
            ch_group = wf_group.create_group("Channel 1")
            data = ch_group.create_dataset("Channel 1Data", data=np.array([1.0, 1.1, 1.2], dtype=np.float64))
            data.attrs.update({"XInc": 1e-6, "XOrg": 0.0, "YInc": 0.1, "YOrg": 1.0, "YReference": 0, "NumPoints": 3})

        assert read_file_info(h5_no_scope) == {}
        assert read_file_info(csv_file) == {}
        wf = read_waveform_file(h5_no_scope)
        assert len(wf) == 1, "應能容忍缺 /ScopeTool"

        # 原生整數 H5 也要依 attrs 換算電壓
        with h5py.File(h5_no_scope, "a") as hf:
            group = hf["Waveforms/Channel 1"]
            del group["Channel 1Data"]
            group.create_dataset("Channel 1Data", data=np.array([-2, 0, 2], dtype=np.int16))
            group.attrs.update({"XInc": 1e-6, "XOrg": 0.0, "YInc": 0.1, "YOrg": 1.0, "YReference": 1})
        assert np.max(np.abs(read_waveform_file(h5_no_scope)[0].voltage - [0.8, 1.0, 1.2])) < 1e-12
        # 本工具的整數檔缺 YReference 時，預設為零。
        with h5py.File(h5_no_scope, "a") as hf:
            hf.create_group("ScopeTool")
            del hf["Waveforms/Channel 1"].attrs["YReference"]
        assert np.max(np.abs(read_waveform_file(h5_no_scope)[0].voltage - [0.8, 1.0, 1.2])) < 1e-12

        # 測試 4：不支援的格式 .txt
        txt_file = tmpdir / "test.txt"
        txt_file.write_text("text")
        try:
            read_waveform_file(txt_file)
            raise AssertionError("應拋 ScopeError")
        except ScopeError as e:
            assert "不支援的檔案格式" in str(e)

        # 測試 5：示波器面板 CSV
        scope_csv = tmpdir / "scope.csv"
        with open(scope_csv, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([["Time", "CH1", "CH2"], [0.0, 1.0, 2.0]])
        try:
            read_waveform_file(scope_csv)
            raise AssertionError("應拋 ScopeError")
        except ScopeError as e:
            assert "不支援示波器面板匯出" in str(e)

        # 測試 6：bytes 與 file 一致
        h5_bytes = h5_file.read_bytes()
        wf_bytes = read_waveform_bytes(h5_bytes)
        wf_file = read_waveform_file(h5_file)
        assert len(wf_bytes) == len(wf_file)
        for wb, wf in zip(wf_bytes, wf_file):
            assert np.allclose(wb.time, wf.time)
            assert np.allclose(wb.voltage, wf.voltage)

        print("reader self-check OK")

    finally:
        if tmpdir.exists():
            shutil.rmtree(tmpdir)
