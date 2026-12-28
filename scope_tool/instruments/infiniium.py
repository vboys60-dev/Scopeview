from __future__ import annotations

import datetime
from io import BytesIO
from contextlib import contextmanager
from typing import ClassVar, Iterator

import h5py
import numpy as np

from scope_tool.contracts import (
    CaptureResult,
    ScopeError,
    ScopeTimeoutError,
    ScreenshotOptions,
    Series,
    Waveform,
)
from scope_tool.instruments.base import SCPIDriver
from scope_tool.instruments.registry import register


class InfiniiumDriver(SCPIDriver):
    """Keysight Infiniium (EXR/MXR/S) 系列示波器驅動。

    一律以存檔轉取擷取完整記錄，points 僅作為點數上限。
    存檔轉取、H5INt 換算、截圖與 max_points 已在 MXR254B（韌體 11.51）驗證。
    """

    series: ClassVar[Series] = Series.INFINIIUM
    # MSO9/DSO9 = 9000A 系列，沿用 EXR 命令（待真機驗證）
    model_prefixes: ClassVar[tuple[str, ...]] = ("EXR", "MXR", "DSOS", "MSOS", "MSO9", "DSO9")

    @contextmanager
    def _queued_errors(self) -> Iterator[None]:
        """區塊失敗後才查錯誤佇列：有儀器錯誤就改拋它，否則照拋原例外。

        # 待真機驗證
        """
        try:
            yield
        except ScopeError as exc:
            if isinstance(exc, ScopeTimeoutError):
                self._clear()  # 丟掉逾時查詢的殘留回應，免得被當成錯誤碼
            try:
                with self._timeout(5000):
                    self._check_error()
            except ScopeError as queued:
                if queued.__cause__ is None:  # 有 __cause__ 代表連佇列都查不到
                    raise queued from exc
            raise

    def screenshot(self, opts: ScreenshotOptions) -> bytes:
        """擷取示波器螢幕，直接回傳 PNG/BMP 位元組。

        命令：:DISPlay:DATA? <format>,<screen_mode>,<compression>,<inversion>
        逾時：15 秒；已在 MXR254B 驗證。
        先 *CLS 清舊錯誤，讀取失敗後才查錯誤佇列。
        # 待真機驗證：上述錯誤處理順序、Error 273 的實際觸發條件與訊息
        """
        self._write_nowait("*CLS")

        img_fmt = opts.image_format.value
        area = "SCReen" if opts.area.value == "full" else "GRATicule"
        inversion = "INVert" if opts.inverted else "NORMal"

        cmd = f":DISPlay:DATA? {img_fmt},{area},ON,{inversion}"

        with self._queued_errors(), self._timeout(15000):
            data = self._query_binary(cmd, "B")
        return data.astype(np.uint8).tobytes()

    def max_points(self) -> int:
        """查詢硬體最大可取點數。

        :ACQuire:POINts:MAXimum? 已在 MXR254B 驗證。
        # 待真機驗證：無效點數回覆的錯誤處理。
        """
        cmd = ":ACQuire:POINts:MAXimum?"
        try:
            resp = self._query(cmd)
        except ScopeError:
            return 4_000_000
        return self._parse_int(cmd, resp, allow_float=True)

    def capture(
        self, channels: list[str], points: int, retrigger: bool
    ) -> CaptureResult:
        """擷取波形。逾時 60 秒。

        一律存檔轉取完整記錄；目前記錄超過 points 上限時拒絕擷取。
        RUN 中先等 10×時基 + 1 秒再 STOP，擷取後維持 STOP（待真機驗證）。
        存檔轉取已在 MXR254B 驗證。
        開頭 *CLS 清舊錯誤，存檔／取檔失敗後才查錯誤佇列（待真機驗證）。
        """
        self._write_nowait("*CLS")

        with self._timeout(60000):
            self._prepare_capture(retrigger)
            cmd = ":WAVeform:POINts?"
            record_points = self._parse_int(cmd, self._query(cmd), allow_float=True)  # 待真機驗證
            if record_points > points:
                raise ScopeError(
                    f"目前記錄 {record_points} 點，超過設定的 {points} 點；"
                    "請調高點數或在示波器降低記憶體深度。"
                )
            return self._capture_disk(channels, points, retrigger)

    def _capture_disk(
        self, channels: list[str], points: int, retrigger: bool
    ) -> CaptureResult:
        """存檔轉取完整記錄，已在 MXR254B 驗證。

        三步驟：
        1. :DISK:SAVE:WAVeform ALL → 示波器本機寫檔 + *OPC?
        2. :DISK:GETFILE? → 取回位元組
        3. :DISK:DELete（finally 塊保證執行）
        """
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        remote_path = rf"C:\Users\Public\Documents\Infiniium\st_{ts}.h5"

        file_bytes = None
        try:
            with self._timeout(60000):
                cmd_save = f':DISK:SAVE:WAVeform ALL,"{remote_path}",H5INt,ON'
                with self._queued_errors():
                    self._write(cmd_save)
                # 存檔被拒（例如 MSOS804A 回 -221）時沒有檔案，要在取檔前報出原因
                self._check_error()

                cmd_get = f':DISK:GETFILE? "{remote_path}"'
                with self._queued_errors():
                    file_data = self._query_binary(cmd_get, "B")
                file_bytes = np.asarray(file_data).astype(np.uint8).tobytes()
        finally:
            cmd_del = f':DISK:DELete "{remote_path}"'
            try:
                self._write(cmd_del)
                if file_bytes is None:
                    self._write("*CLS")  # 失敗時清掉錯誤佇列（含刪不到檔的 -256）
            except Exception:
                pass

        waveforms = self._parse_h5_bytes(file_bytes, channels)

        return CaptureResult(
            waveforms=waveforms,
            model=self.model,
            series=self.series,
            captured_at=datetime.datetime.now().isoformat(),
            native_file=file_bytes,
        )

    def _parse_h5_bytes(self, data: bytes, channels: list[str]) -> list[Waveform]:
        """從 HDF5 位元組（記憶體）直接解析波形。

        Infiniium H5 結構：
        /Waveforms/Channel N/Channel NData（資料集）
        該 group 的 attrs：NumPoints, XInc, XOrg, YInc, YOrg, YReference

        H5INt 格式為 int16，需用公式轉成電壓：
        V = RawValue * YInc + YOrg
        MXR254B 實測：即使 YReference = 1 也不讀取或扣除，否則會差 1 LSB。
        """
        try:
            with h5py.File(BytesIO(data), "r") as h5:
                waveforms: list[Waveform] = []
                for ch in channels:
                    ch_num = ch.replace("CHAN", "")
                    ch_group = h5[f"Waveforms/Channel {ch_num}"]

                    raw = np.array(ch_group[f"Channel {ch_num}Data"])
                    x_org = float(ch_group.attrs["XOrg"])
                    x_inc = float(ch_group.attrs["XInc"])
                    y_org = float(ch_group.attrs["YOrg"])
                    y_inc = float(ch_group.attrs["YInc"])

                    time_axis = x_org + np.arange(len(raw), dtype=np.float64) * x_inc

                    if np.issubdtype(raw.dtype, np.floating):
                        voltage_axis = raw.astype(np.float64)
                    else:
                        voltage_axis = (
                            raw.astype(np.float64) * y_inc + y_org
                        )

                    wf = Waveform(channel=ch, time=time_axis, voltage=voltage_axis)
                    waveforms.append(wf)

                return waveforms
        except Exception as exc:
            raise ScopeError(f"解析 HDF5 檔案失敗：{exc}") from exc


# 註冊此驅動
register(InfiniiumDriver)


if __name__ == "__main__":
    from scope_tool.instruments.infiniium_check import _self_check; _self_check()
