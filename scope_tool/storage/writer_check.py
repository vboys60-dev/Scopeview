"""writer 自檢（入口：python3 -m scope_tool.storage.writer）。"""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np

from scope_tool.contracts import WaveformFormat
from scope_tool.storage.writer import _atomic, _unique_names, timestamped, write_waveform


def _check_hdf5_oserror(tmpdir: Path) -> None:
    """h5py 寫入或關檔時丟 RuntimeError（磁碟滿等）→ 外層收到 OSError，且無殘檔。"""
    from scope_tool.instruments.fake import FakeDriver

    result = FakeDriver().capture(["CHAN1"], 10, retrigger=False)
    close = h5py.File.__exit__

    def fail_write(*args, **kwargs):
        raise RuntimeError("磁碟已滿")

    def fail_close(self, *args):
        close(self, *args)
        raise RuntimeError("關檔失敗")

    for target, name, boom in [(h5py.Group, "create_dataset", fail_write), (h5py.File, "__exit__", fail_close)]:
        out = tmpdir / name
        with patch.object(target, name, boom):
            try:
                write_waveform(out, "full", result, WaveformFormat.HDF5)
            except OSError:
                pass
            except RuntimeError as e:
                raise AssertionError(f"{name}：應轉成 OSError，實際 RuntimeError（{e}）") from e
            else:
                raise AssertionError(f"{name}：應拋 OSError")
        assert not list(out.iterdir()), f"{name}：有殘檔 {list(out.iterdir())}"


def _check_tmp_untouched(tmpdir: Path) -> None:
    """既存的 .tmp 檔不被覆寫或刪除（寫入成功與失敗都一樣）。"""
    def fail(tmp: Path) -> None:
        tmp.write_bytes(b"half")
        raise RuntimeError("中斷")

    plain = tmpdir / "plain"
    plain.write_bytes(b"")
    for stem, write in [("ok.bin", lambda t: t.write_bytes(b"new")), ("fail.bin", fail)]:
        old = tmpdir / f"{stem}.tmp"
        old.write_bytes(b"keep")
        path = tmpdir / stem
        path.write_bytes(b"")
        try:
            _atomic(path, write)
        except RuntimeError:
            assert stem == "fail.bin" and not path.exists()
        else:
            assert path.read_bytes() == b"new"
            assert path.stat().st_mode == plain.stat().st_mode, "暫存檔改變了成品權限"
        assert old.exists() and old.read_bytes() == b"keep", f"{old.name} 被動到"
    assert len(list(tmpdir.glob("*.tmp"))) == 2, "暫存檔未清乾淨"


def _check_cleanup_independent(tmpdir: Path) -> None:
    """暫存檔與佔位空檔任一清理失敗，另一個仍要清掉，且原始例外不被遮蓋。"""
    unlink = Path.unlink
    for broken in ("tmp", "placeholder"):
        out = tmpdir / broken
        out.mkdir()
        path = out / "a.bin"
        path.write_bytes(b"")

        def flaky(self: Path, *args, **kwargs):
            if (self != path) == (broken == "tmp"):
                raise PermissionError("清不掉")
            unlink(self, *args, **kwargs)

        def fail(tmp: Path) -> None:
            tmp.write_bytes(b"half")
            raise RuntimeError("原始錯誤")

        with patch.object(Path, "unlink", flaky):
            try:
                _atomic(path, fail)
            except RuntimeError:
                pass
            except OSError as e:
                raise AssertionError(f"{broken}：原始例外被清理錯誤遮蓋（{e}）") from e
        left = list(out.iterdir())
        assert len(left) == 1 and (left[0] == path) == (broken == "placeholder"), f"{broken}：{left}"


def _check_unique_names(tmpdir: Path) -> None:
    """補後綴後仍不得撞名。"""
    for names in (["A", "A", "A_2"], ["A_2", "A", "A", "A"], ["CHAN1", "CH1", "CH1"]):
        out = _unique_names(names, "CH{n}")
        assert len(set(out)) == len(names), f"{names} → {out}"
    assert _unique_names(["A", "A", "A"], "CH{n}") == ["A", "A_2", "A_3"]


_CHECKS = (_check_hdf5_oserror, _check_tmp_untouched, _check_cleanup_independent, _check_unique_names)


def _self_check() -> None:
    for check in _CHECKS:
        with tempfile.TemporaryDirectory() as tmp:
            check(Path(tmp))
    assert _unique_names(["CHAN1", "SDA1", "Channel 2", "CH1", "SCL1"], "CH{n}") == ["CHAN1", "SDA1", "CH2", "CH1", "SCL1"]
    from scope_tool.instruments.fake import FakeDriver

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        driver = FakeDriver()

        # 多執行緒同秒搶同名 → 路徑全部不同（原子佔檔名）
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(8) as ex:
            ps = list(ex.map(lambda _: timestamped(tmpdir, "race", "csv"), range(40)))
        assert len(set(ps)) == 40, "timestamped 撞名"

        # 驗收條件 1: 連寫兩次同名 → 兩個不同檔名，第一個檔沒被覆蓋
        result1 = driver.capture(["CHAN1", "CHAN2"], 100, retrigger=False)
        file1 = write_waveform(tmpdir, "test", result1, WaveformFormat.CSV)
        file2 = write_waveform(tmpdir, "test", result1, WaveformFormat.CSV)

        assert file1 != file2, f"檔名應不同：{file1} vs {file2}"
        assert file1.exists(), f"第一個檔應存在：{file1}"
        assert file2.exists(), f"第二個檔應存在：{file2}"

        # 驗收條件 2: CSV 內容首列是 Time(s),CH1(V),CH2(V)，列數 = 點數 + 1
        with open(file1) as f:
            lines = f.readlines()
        assert lines[0].strip() == "Time(s),CH1(V),CH2(V)", \
            f"CSV 欄位名錯誤：{lines[0]}"
        assert len(lines) == 101, \
            f"CSV 列數應為 101（100 筆資料 + 1 欄位名），實際 {len(lines)}"

        # 驗收條件 3: HDF5 結構
        result3 = driver.capture(["CHAN1", "CHAN2"], 50, retrigger=False)
        hdf5_file = write_waveform(tmpdir, "test_hdf5", result3,
                                   WaveformFormat.HDF5)

        with h5py.File(hdf5_file, 'r') as f:
            assert "/Waveforms/Channel 1/Channel 1Data" in f, \
                "HDF5 路徑 /Waveforms/Channel 1/Channel 1Data 不存在"
            data = f["/Waveforms/Channel 1/Channel 1Data"][:]
            assert data.dtype == np.float64  # 模擬波形不是整數碼值，保留電壓
            assert len(data) == 50, \
                f"波形長度應為 50，實際 {len(data)}"

            attrs = f["/Waveforms/Channel 1"].attrs
            required_attrs = ['NumPoints', 'XInc', 'XOrg', 'YInc', 'YOrg',
                            'YReference']
            for attr in required_attrs:
                assert attr in attrs, f"HDF5 attrs 缺少 {attr}"

        # 整數碼值寫入後，讀回電壓不得損失精度
        from scope_tool.contracts import Preamble, Waveform
        from scope_tool.storage.reader import read_waveform_file

        # CSV 時間軸在大偏移與小間隔下，誤差仍須小於取樣間隔的十分之一
        precision_pre = Preamble.parse("1,2,100,1,1e-11,-5e-4,0,0.01,0,0")
        precision_waveform = Waveform.from_raw("CHAN1", precision_pre, np.arange(100))
        result1.waveforms = [precision_waveform]
        precision_file = write_waveform(tmpdir, "precision", result1, WaveformFormat.CSV)
        assert np.max(np.abs(read_waveform_file(precision_file)[0].time
                             - precision_waveform.time)) < precision_pre.x_increment / 10

        pre = Preamble.parse("1,2,5,1,1e-9,2e-9,3,0.01,0.125,128")
        raw = np.array([0, 1, 128, 32768, 65535], dtype=np.uint16)
        result3.waveforms = [Waveform.from_raw("CHAN1", pre, raw)]
        integer_file = write_waveform(tmpdir, "integer", result3, WaveformFormat.HDF5)
        with h5py.File(integer_file, "r") as f:
            stored = f["Waveforms/Channel 1/Channel 1Data"]
            assert stored.dtype == np.uint16 and np.array_equal(stored[:], raw)
        restored = read_waveform_file(integer_file)[0]
        # 非零 XReference 必須併入時間起點。
        assert np.allclose(restored.time, result3.waveforms[0].time, rtol=0, atol=1e-20)
        assert np.max(np.abs(restored.voltage - result3.waveforms[0].voltage)) < 1e-12
        result3.waveforms = [Waveform("CHAN1", restored.time, restored.voltage)]
        float_file = write_waveform(tmpdir, "float", result3, WaveformFormat.HDF5)
        with h5py.File(float_file, "r") as f:
            assert f["Waveforms/Channel 1/Channel 1Data"].dtype == np.float64
            assert f["Waveforms/Channel 1"].attrs["NumPoints"] == len(restored.time)
        # 無前導參數的 float64 波形仍能讀回時間與電壓。
        float_restored = read_waveform_file(float_file)[0]
        assert np.allclose(float_restored.time, restored.time, rtol=0, atol=1e-20)
        assert np.array_equal(float_restored.voltage, restored.voltage)

        # 驗收條件 4: native_file 有值時，寫出來的位元組與傳入的完全相同
        result4 = driver.capture(["CHAN1"], 10, retrigger=False)
        native_content = b"test native hdf5 content here"
        result4.native_file = native_content
        native_file = write_waveform(tmpdir, "native_test", result4,
                                     WaveformFormat.HDF5)
        written_bytes = native_file.read_bytes()

        assert written_bytes == native_content, \
            f"native_file 位元組不符：期望 {len(native_content)} 字節，" \
            f"得到 {len(written_bytes)} 字節"

    print("writer self-check OK")
