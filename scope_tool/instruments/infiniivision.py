"""Keysight InfiniiVision 3000G/3000X/4000X 與 HD3 系列驅動。

只支援波形直讀，不支援存檔轉取（檔案只能寫面板USB，PC無法取回）。
"""

from __future__ import annotations
import datetime as _dt
import numpy as np
from PySide6.QtGui import QImage

from scope_tool.contracts import (
    CaptureArea,
    CaptureResult,
    ScopeError,
    ScopeTimeoutError,
    ImageFormat,
    Preamble,
    ScreenshotOptions,
    Series,
    Waveform,
)
from scope_tool.instruments.base import SCPIDriver, _waveform_from_raw
from scope_tool.instruments.registry import register


# 真機量測（DSO-X 3014G，800×512 截圖）：格線 10×8 格，x 16..657、y 52..451。
# 真機量測（MSO-X 4154G，800×632 截圖）：x 16..657、y 92..571。
# ponytail: 僅裁實測的 3014G（800×512）與 4154G（800×632）；其他尺寸回全圖，支援前須重測。
_GRAT_BOX = {(800, 512): (16, 52, 642, 400), (800, 632): (16, 92, 642, 480)}  # x, y, w, h
_NO_ACQUISITION = (
    "儀器目前沒有完整的採集可讀（可能在等待觸發 Single/Normal，"
    "或剛 RUN 就 STOP）。請先觸發一次，或切到 Auto 觸發再試。"
)


def _crop_graticule(img: bytes, fmt: str) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect
    from PySide6.QtGui import QImage

    qimg = QImage.fromData(img)
    box = _GRAT_BOX.get((qimg.width(), qimg.height()))
    if qimg.isNull() or box is None:
        return img
    ba = QByteArray()  # 必須持有參照，否則 QBuffer 指到已釋放的記憶體 → segfault
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    qimg.copy(QRect(*box)).save(buf, fmt)
    buf.close()
    return bytes(ba)


def _hd3_graticule_box(qimg: QImage) -> tuple[int, int, int, int]:
    """依 #282828 外框偵測格線區；找不到可靠的上下邊就回全圖。"""
    full = (0, 0, qimg.width(), qimg.height())
    if qimg.isNull():
        return full
    rgb = qimg.convertToFormat(QImage.Format.Format_RGB888)
    pixels = np.frombuffer(rgb.constBits(), dtype=np.uint8).reshape(rgb.height(), rgb.bytesPerLine())
    pixels = pixels[:, :rgb.width() * 3].reshape(rgb.height(), rgb.width(), 3)
    border = np.all(pixels == 40, axis=2)
    rows = np.flatnonzero(border.sum(axis=1) >= rgb.width() / 2)
    if len(rows) < 2 or rows[-1] - rows[0] < 10:
        return full
    top, bottom = int(rows[0]), int(rows[-1])
    xs = np.flatnonzero(border[top])
    return (int(xs[0]), top, int(xs[-1] - xs[0] + 1), bottom - top + 1)


def _transform_hd3(img: bytes, fmt: str, opts: ScreenshotOptions) -> bytes:
    """先依原色裁切，再反相，共用一次影像編碼。"""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    qimg = QImage.fromData(img)
    if qimg.isNull() or (opts.area is CaptureArea.FULL and not opts.inverted):
        return img
    if opts.area is CaptureArea.GRATICULE:
        qimg = qimg.copy(*_hd3_graticule_box(qimg))
    if opts.inverted:
        qimg.invertPixels()
    ba = QByteArray()  # 必須持有參照，否則 QBuffer 指到已釋放的記憶體 → segfault
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    qimg.save(buf, fmt)
    buf.close()
    return bytes(ba)


class InfiniiVisionDriver(SCPIDriver):
    """InfiniiVision 3000G/3000X/4000X 示波器的 SCPI 驅動。

    實作接口：screenshot、capture、max_points。
    """

    series = Series.INFINIIVISION
    model_prefixes = ("MSO-X 3", "DSO-X 3", "MSOX3", "DSOX3", "MSO-X 4", "DSO-X 4", "MSOX4", "DSOX4",
                      "MSO-X 6", "DSO-X 6", "MSOX6", "DSOX6")

    def screenshot(self, opts: ScreenshotOptions) -> bytes:
        """擷取示波器螢幕。timeout 15 秒。

        # :HARDcopy:AREA GRAT 真機不支援，不送；格線區在 driver 內裁切
        INKSaver／MESSage:CLEar 不等 *OPC?：Single 等待觸發時 *OPC? 不回應。  # 待真機驗證
        """
        with self._timeout(15000):
            # 設定墨粉節省（INKSaver）
            mode = "ON" if opts.inverted else "OFF"
            self._write_nowait(f":HARDcopy:INKSaver {mode}")
            # 4154G 實測：清除上次截圖後約 5 秒的遠端操作完成提示，避免連續截圖拍到提示框。
            self._write_nowait(":DISPlay:MESSage:CLEar")
            # 真機驗證（DSO-X 3014G）：:HARDcopy:AREA GRAT 回 -221 Settings conflict，
            # 一律回整個螢幕，格線區在這裡裁切。
            # 4154G 實測調色盤參數會保留，每次截圖明確指定彩色，避免沿用灰階。
            fmt = opts.image_format.value
            data = self._query_binary(f":DISPlay:DATA? {fmt},COLor", datatype="B")
            img = data.astype(np.uint8).tobytes()
            if opts.area is CaptureArea.GRATICULE:
                img = _crop_graticule(img, fmt)
            return img

    def capture(
        self, channels: list[str], points: int, retrigger: bool
    ) -> CaptureResult:
        """擷取波形。timeout 60 秒，RUN 中先等完整記錄，擷取後維持 STOP。"""
        with self._timeout(60000):
            self._write_nowait("*CLS")  # 不等 *OPC?：Single 等待觸發時會卡住
            self._prepare_capture(retrigger)

            # 逐通道讀取波形
            waveforms: list[Waveform] = []
            for ch_name in channels:
                ch_num = ch_name[4]  # "CHAN1" → "1"
                self._write(f":WAVeform:SOURce CHANnel{ch_num}")
                self._write(":WAVeform:FORMat WORD")
                self._write(":WAVeform:UNSigned 1")
                self._write(":WAVeform:BYTeorder LSBFirst")
                self._write(":WAVeform:POINts:MODE RAW")
                self._write(f":WAVeform:POINts {points}")

                # 讀取前導參數與波形資料
                # 真機驗證：沒有完整採集時，3000G 可能逾時，HD3 回十個空欄位
                with self._timeout(5000):
                    try:
                        pre_str = self._query(":WAVeform:PREamble?")
                    except ScopeTimeoutError as exc:
                        self._clear()
                        raise ScopeError(_NO_ACQUISITION) from exc
                if not "".join(pre_str.replace(",", "").split()):
                    raise ScopeError(_NO_ACQUISITION)
                pre = Preamble.parse(pre_str)

                raw_data = self._query_binary(":WAVeform:DATA?", datatype="H")
                waveform = _waveform_from_raw(ch_name, pre, raw_data, waveforms[-1] if waveforms else None)
                waveforms.append(waveform)

            self._check_error()

        return CaptureResult(
            waveforms=waveforms,
            model=self.model,
            series=self.series,
            captured_at=_dt.datetime.now().isoformat(timespec="seconds"),
            scpi_settings={
                "FORMAT": "WORD",
                "POINTS": str(points),
                "CHANNELS": ",".join(channels),
                "RETRIGGER": str(retrigger),
            },
        )

    def max_points(self) -> int:
        """查詢最大可取點數。"""
        # 真機驗證：沒有 :ACQuire:POINts:MAXimum?（-113 且逾時）。DSO-X 3014G 要 4M 點實際
        # 只回 1M（= 目前記憶體深度，隨時基/通道數變動），所以不查、固定 4M，儀器自己截斷。
        return 4_000_000


class HD3Driver(InfiniiVisionDriver):
    """HD3 使用 RSTate 查狀態，截圖裁切與反相由本機處理。

    # 待真機驗證：整合後的擷取流程；命令依 HD304MSO USB 實測結果。
    """

    model_prefixes = ("HD3",)

    def max_points(self) -> int:
        """HD3 記憶體 100M 點；儀器會取成 100M 的整數分之一。"""
        return 100_000_000

    def _is_running(self) -> bool:
        return self._query(":RSTate?") != "STOP"

    def screenshot(self, opts: ScreenshotOptions) -> bytes:
        """擷取全圖後裁切、反相；HD3 不支援 INKSaver。"""
        with self._timeout(15000):
            fmt = opts.image_format.value
            data = self._query_binary(f":DISPlay:DATA? {fmt}", datatype="B")
            return _transform_hd3(data.astype(np.uint8).tobytes(), fmt, opts)


# 註冊此驅動
register(InfiniiVisionDriver)
register(HD3Driver)

if __name__ == "__main__":
    from scope_tool.instruments.infiniivision_check import _self_check; _self_check()
