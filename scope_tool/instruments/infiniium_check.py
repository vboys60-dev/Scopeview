"""Infiniium 驅動自檢（入口：python3 -m scope_tool.instruments.infiniium）。"""
from __future__ import annotations

from io import BytesIO
from unittest.mock import patch

import h5py
import numpy as np

from scope_tool.contracts import RemoteDesktopError, ScopeError, ScreenshotOptions
from scope_tool.instruments.base import _binary_block
from scope_tool.instruments.infiniium import InfiniiumDriver


def _self_check() -> None:
    # 原生 H5INt：YReference = 1 仍應直接乘比例再加偏移。
    raw = np.array([-2, 0, 2], dtype=np.int16)
    h5_buffer = BytesIO()
    with h5py.File(h5_buffer, "w") as hf:
        hf.create_dataset("FileType", data=b"Keysight Waveform")
        hf.create_group("Frame")
        group = hf.create_group("Waveforms/Channel 1")
        group.create_dataset("Channel 1Data", data=raw)
        group.attrs.update({"XOrg": 0.0, "XInc": 1e-9, "YOrg": 1.0,
                            "YInc": 0.1, "YReference": 1})
    native_bytes = h5_buffer.getvalue()

    class _StubResource:
        """測試用假 resource，記錄所有命令。"""

        def __init__(self) -> None:
            self.timeout = 5000
            self.commands: list[str] = []

        def write(self, cmd: str) -> None:
            self.commands.append(cmd)
            self.block = _binary_block(native_bytes)

        def query(self, cmd: str) -> str:
            self.commands.append(cmd)
            if cmd == "*OPC?":
                return "1"
            if cmd == ":SYSTem:ERRor?":
                return "+0,\"No error\""
            if cmd == ":OPERegister:CONDition?":
                return "0"
            if cmd.startswith(":CHANnel"):
                return "1" if cmd in (":CHANnel1:DISPlay?", ":CHANnel2:DISPlay?") else "0"
            if cmd == ":TIMebase:SCALe?":
                return "0.5"
            if cmd == ":WAVeform:POINts?":
                return "3"
            return "0"

        def read_bytes(self, count: int) -> bytes:
            data, self.block = self.block[:count], self.block[count:]
            return data

    # 驗收 1：超過上限時拒絕擷取，不能先存檔。
    res = _StubResource()
    d = InfiniiumDriver(res, "TEST-MXR")
    try:
        d.capture(["CHAN1"], 2, False)
    except ScopeError as exc:
        assert "3 點" in str(exc) and "2 點" in str(exc)
        assert "請調高點數或在示波器降低記憶體深度" in str(exc)
    else:
        raise AssertionError("超過上限應拋 ScopeError")
    assert not any(":DISK:SAVE" in c for c in res.commands)
    assert res.timeout == 5000

    for query, check in (
        (":WAVeform:POINts?", lambda driver: driver.capture(["CHAN1"], 3, False)),
        (":ACQuire:POINts:MAXimum?", InfiniiumDriver.max_points),
    ):
        for reply in ("", "非數字", "NaN", "Inf"):
            invalid = _StubResource()
            original = invalid.query
            with patch.object(invalid, "query", side_effect=lambda cmd: reply if cmd == query else original(cmd)) as mock:
                try:
                    check(InfiniiumDriver(invalid, "TEST-MXR"))
                except ScopeError as exc:
                    assert query in str(exc) and repr(reply) in str(exc)
                else:
                    raise AssertionError(f"{query} 回覆 {reply!r} 應拋 ScopeError")
            mock.assert_any_call(query)
            assert not any(c.startswith(":DISK:") for c in invalid.commands)
            assert invalid.timeout == 5000
    with patch.object(res, "query", return_value="4.0E6"):
        assert d.max_points() == 4_000_000
    with patch.object(res, "query", side_effect=OSError("模擬不支援查詢")):
        assert d.max_points() == 4_000_000

    # 驗收 2：低點數也走存檔轉取，並正確解析原生整數波形。
    result = d.capture(["CHAN1"], 3, False)
    assert result.native_file == native_bytes
    assert np.array_equal(result.waveforms[0].voltage, raw * 0.1 + 1.0)
    assert not any(c in res.commands for c in (":STOP", ":RUN", ":TIMebase:SCALe?"))
    disk_cmds = [c for c in res.commands if ":DISK:" in c]
    assert len(disk_cmds) == 3
    assert ":DISK:SAVE" in disk_cmds[0] and ":DISK:GETFILE?" in disk_cmds[1]
    assert ":DISK:DELete" in disk_cmds[2]
    save_idx = res.commands.index(disk_cmds[0])
    assert res.commands[save_idx + 1] == "*OPC?"

    # 驗收 3：RUN 中等待後 STOP，再存檔，且不送 RUN。
    class _RunningResource(_StubResource):
        def query(self, cmd: str) -> str:
            if cmd == ":OPERegister:CONDition?":
                self.commands.append(cmd)
                return "8"
            return super().query(cmd)
    running = _RunningResource()
    with patch("scope_tool.instruments.base.time.sleep") as sleep:
        InfiniiumDriver(running, "TEST").capture(["CHAN1"], 1000, False)
    sleep.assert_called_once_with(6.0)
    assert running.commands.index(":TIMebase:SCALe?") < running.commands.index(":STOP")
    assert ":RUN" not in running.commands
    assert running.commands.index(":STOP") < running.commands.index(":WAVeform:POINts?")
    assert any(":DISK:SAVE" in c for c in running.commands)

    # 驗收 4：GETFILE 失敗時 DELETE 仍執行，順序正確。
    class _FailingStubResource(_StubResource):
        def write(self, cmd: str) -> None:
            super().write(cmd)
            if ":DISK:GETFILE?" in cmd:
                raise RuntimeError("模擬 GETFILE 失敗")

    res2 = _FailingStubResource()
    d2 = InfiniiumDriver(res2, "TEST-EXR")

    try:
        d2.capture(["CHAN1"], 200_000, False)
    except ScopeError as exc:
        assert "模擬 GETFILE 失敗" in str(exc)
    else:
        raise AssertionError("GETFILE 失敗應拋 ScopeError")

    save_idx = next((i for i, c in enumerate(res2.commands) if ":DISK:SAVE" in c), -1)
    get_idx = next((i for i, c in enumerate(res2.commands) if ":DISK:GETFILE?" in c), -1)
    del_idx = next((i for i, c in enumerate(res2.commands) if ":DISK:DELete" in c), -1)

    assert save_idx >= 0, "未找到 SAVE 命令"
    assert get_idx >= 0, "未找到 GETFILE 命令"
    assert del_idx >= 0, "未找到 DELETE 命令（finally 應保證執行）"
    assert save_idx < get_idx < del_idx, (
        f"命令順序錯誤：SAVE={save_idx}, GET={get_idx}, DEL={del_idx}"
    )

    # 驗收 5：開頭的舊錯誤被 *CLS 清掉、不阻斷；截圖失敗後才查佇列，273 轉 RemoteDesktopError。
    class _Error273Resource(_StubResource):
        fail = True

        def __init__(self) -> None:
            super().__init__()
            self.error = '-113,"Undefined header"'  # 舊錯誤

        def write(self, cmd: str) -> None:
            super().write(cmd)
            if cmd == "*CLS":
                self.error = '+0,"No error"'
            elif self.fail and (":DISPlay:DATA?" in cmd or ":DISK:GETFILE?" in cmd):
                self.error = '273,"Remote desktop connection"'
                self.block = b""  # 沒有資料可讀

        def query(self, cmd: str) -> str:
            if cmd == ":SYSTem:ERRor?":
                self.commands.append(cmd)
                return self.error
            return super().query(cmd)

        def clear(self) -> None:
            pass

    stale = _Error273Resource()
    stale.fail = False
    assert InfiniiumDriver(stale, "TEST").screenshot(ScreenshotOptions()) == native_bytes
    assert stale.commands[0] == "*CLS" and ":SYSTem:ERRor?" not in stale.commands

    for action, failed_cmd in (
        (lambda d: d.screenshot(ScreenshotOptions()), ":DISPlay:DATA?"),
        (lambda d: d.capture(["CHAN1"], 3, False), ":DISK:GETFILE?"),
    ):
        res3 = _Error273Resource()
        try:
            action(InfiniiumDriver(res3, "TEST-EXR"))
        except RemoteDesktopError:
            pass
        else:
            raise AssertionError("應該拋 RemoteDesktopError")
        assert res3.commands[0] == "*CLS"
        failed = next(i for i, c in enumerate(res3.commands) if failed_cmd in c)
        assert res3.commands.index(":SYSTem:ERRor?", failed) > failed

    # 佇列沒有錯誤、或連佇列都查不到時，照拋原本的讀取錯誤。
    class _NoBlock(_StubResource):
        def write(self, cmd: str) -> None:
            super().write(cmd)
            self.block = b""

    class _DeadQueue(_NoBlock):
        def query(self, cmd: str) -> str:
            if cmd == ":SYSTem:ERRor?":
                raise RuntimeError("佇列查詢失敗")
            return super().query(cmd)

    for cls in (_NoBlock, _DeadQueue):
        try:
            InfiniiumDriver(cls(), "TEST").screenshot(ScreenshotOptions())
        except ScopeError as exc:
            assert ":DISPlay:DATA?" in str(exc)
        else:
            raise AssertionError("沒有資料應拋 ScopeError")

    # 驗收 6：路徑字串含單個反斜線，未被跳脫。
    assert "\\" in disk_cmds[0], f"路徑字串應含單個反斜線：{disk_cmds[0]}"

    # 驗收 7：存檔被拒要報出儀器錯誤、不取檔，並清掉錯誤佇列。
    class _SaveRejectedResource(_StubResource):
        def query(self, cmd: str) -> str:
            if cmd == ":SYSTem:ERRor?" and any(":DISK:SAVE" in c for c in self.commands):
                self.commands.append(cmd)
                return '-221,"Settings conflict"'
            return super().query(cmd)

    res4 = _SaveRejectedResource()
    try:
        InfiniiumDriver(res4, "TEST-S").capture(["CHAN1"], 3, False)
    except ScopeError as exc:
        assert "-221" in str(exc)
    else:
        raise AssertionError("存檔被拒應拋 ScopeError")
    assert not any(":DISK:GETFILE?" in c for c in res4.commands)
    assert any(":DISK:DELete" in c for c in res4.commands) and "*CLS" in res4.commands

    print("\ninfiniium self-check OK")
