"""InfiniiVision 驅動自檢（入口：python3 -m scope_tool.instruments.infiniivision）。"""
from unittest.mock import patch

import numpy as np
import pyvisa
from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from scope_tool.contracts import CaptureArea, ImageFormat, ScopeError, ScreenshotOptions, Series
from scope_tool.instruments.base import _binary_block
from scope_tool.instruments.infiniivision import (
    _NO_ACQUISITION, HD3Driver, InfiniiVisionDriver, _crop_graticule, _hd3_graticule_box,
)
from scope_tool.instruments.registry import driver_for


def _self_check():
    class _StubResource:
        """記錄收到的所有命令，OPERegister 照舊回 8。"""
        def __init__(self) -> None:
            self.timeout = 5000
            self.commands: list[str] = []
        def write(self, cmd: str) -> None:
            self.commands.append(cmd)
            self.block = _binary_block(np.full(100, 128, dtype="<u2").tobytes() if cmd == ":WAVeform:DATA?" else b"PNG")
        def query(self, cmd: str) -> str:
            self.commands.append(cmd)
            return {
                "*OPC?": "1", ":SYSTem:ERRor?": '+0,"No error"',
                ":OPERegister:CONDition?": "8", ":RSTate?": "STOP",
                ":WAVeform:PREamble?": "1,2,100,1,1e-9,-5e-7,0,0.01,0.0,128",
                ":ACQuire:POINts?": "4000000", ":TIMebase:SCALe?": "0.5",
            }.get(cmd, "1" if cmd.startswith(":CHANnel") else "0")
        def read_bytes(self, count: int) -> bytes:
            data, self.block = self.block[:count], self.block[count:]
            return data
    res = _StubResource()
    driver = InfiniiVisionDriver(res, "TEST-3000G")
    driver.screenshot(ScreenshotOptions(inverted=True))
    assert ":HARDcopy:INKSaver ON" in res.commands
    assert any(":DISPlay:DATA?" in cmd for cmd in res.commands)
    assert res.commands.index(":DISPlay:MESSage:CLEar") < res.commands.index(":DISPlay:DATA? PNG,COLor")
    # Single 等待觸發：*OPC? 不回應，screenshot 不可呼叫它
    class _WaitingTrigger(_StubResource):
        def query(self, cmd: str) -> str:
            if cmd == "*OPC?":
                raise pyvisa.errors.VisaIOError(pyvisa.constants.StatusCode.error_timeout)
            return super().query(cmd)
    waiting = _WaitingTrigger()
    for area in CaptureArea:
        assert InfiniiVisionDriver(waiting, "TEST-3000G").screenshot(ScreenshotOptions(area=area)) == b"PNG"
    assert "*OPC?" not in waiting.commands
    res.commands.clear()
    with patch("scope_tool.instruments.base.time.sleep") as sleep:
        result = driver.capture(["CHAN1", "CHAN2"], 100, retrigger=False)
    sleep.assert_called_once_with(6.0)
    assert res.commands.index(":TIMebase:SCALe?") < res.commands.index(":STOP")
    assert ":RUN" not in res.commands
    assert result.waveforms[0].time is result.waveforms[1].time
    stopped = _StubResource()
    hd3 = HD3Driver(stopped, "HD304MSO")
    hd3.screenshot(ScreenshotOptions())
    assert all("," not in cmd for cmd in stopped.commands if cmd.startswith(":DISPlay:DATA?"))
    assert hd3.max_points() == 100_000_000
    hd3.capture(["CHAN1"], 100, False)
    assert not any(c in stopped.commands for c in (":STOP", ":RUN", ":TIMebase:SCALe?", ":DIGitize"))
    stopped.commands.clear()
    hd3.capture(["CHAN1"], 100, True)
    assert ":DIGitize" in stopped.commands and ":RUN" not in stopped.commands
    class _RunningHD3(_StubResource):
        def query(self, cmd: str) -> str:
            return "RUN" if cmd == ":RSTate?" else super().query(cmd)
    running = _RunningHD3()
    with patch("scope_tool.instruments.base.time.sleep") as sleep:
        HD3Driver(running, "HD304MSO").capture(["CHAN1"], 100, False)
    sleep.assert_called_once_with(6.0)
    assert running.commands.index(":TIMebase:SCALe?") < running.commands.index(":STOP")
    assert ":RUN" not in running.commands
    # 每個通道的 points mode 都要在 points 之前
    for i, cmd in enumerate(res.commands):
        if ":POINts 100" in cmd:
            assert res.commands[i - 2] == ":WAVeform:POINts:MODE RAW"
    assert ":WAVeform:POINts:MODE RAW" in res.commands and ":WAVeform:POINts 100" in res.commands
    assert result.series == Series.INFINIIVISION
    assert len(result.waveforms) == 2 and len(result.waveforms[0].voltage) == 100
    assert all(":DISK:" not in cmd and ":SAVE:" not in cmd for cmd in res.commands)
    assert driver.max_points() == 4_000_000
    # 兩款實測尺寸依表裁切，未知尺寸保留全圖；PNG/BMP 都適用。
    for height, expected in ((512, (642, 400)), (632, (642, 480)), (600, (800, 600))):
        image = QImage(800, height, QImage.Format.Format_RGB32)
        image.fill(0)
        for fmt in ImageFormat:
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.ReadWrite)
            assert image.save(buf, fmt.value)
            assert QImage.fromData(_crop_graticule(bytes(buf.data()), fmt.value)).size() == QSize(*expected)
    # HD3 外框含端點；沒有外框時保留全圖
    image = QImage(1280, 800, QImage.Format.Format_RGB32)
    image.fill(0)
    assert _hd3_graticule_box(image) == (0, 0, 1280, 800)
    painter = QPainter(image)
    painter.setPen(QPen(QColor(40, 40, 40)))
    painter.drawRect(52, 60, 1147, 471)
    painter.end()
    assert _hd3_graticule_box(image) == (52, 60, 1148, 472)
    assert type(driver_for(None, "KEYSIGHT TECHNOLOGIES,HD304MSO,MY1,1")).__name__ == "HD3Driver"
    assert type(driver_for(None, "KEYSIGHT TECHNOLOGIES,DSO-X 3014G,MY1,1")).__name__ == "InfiniiVisionDriver"
    assert type(driver_for(None, "KEYSIGHT TECHNOLOGIES,MSO-X 4154G,MY65060120,07.65.2024120521")).__name__ == "InfiniiVisionDriver"
    class _EmptyPreamble(_StubResource):
        def query(self, cmd: str) -> str:
            return " , , , , , , , , , " if cmd == ":WAVeform:PREamble?" else super().query(cmd)
    for cls in (InfiniiVisionDriver, HD3Driver):
        res = _EmptyPreamble()
        try:
            cls(res, "STUB").capture(["CHAN1"], 100, retrigger=True)
        except ScopeError as exc:
            assert str(exc) == _NO_ACQUISITION
            assert ":WAVeform:DATA?" not in res.commands
        else:
            raise AssertionError("空 PREamble 應該拋出沒有完整採集的 ScopeError")
    print("infiniivision self-check OK")
