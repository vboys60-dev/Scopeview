"""波形與截圖寫檔。永不覆蓋，檔名帶時間戳。"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from contextlib import suppress
from pathlib import Path
from secrets import token_hex

import h5py
import numpy as np

from scope_tool.contracts import (
    CaptureResult,
    ImageFormat,
    WaveformFormat,
)


_CH_RE = re.compile(r"(?:CHAN|CH|Channel ?)(\d+)")


def _unique_names(channels: list[str], fmt: str) -> list[str]:
    """通道名 → 輸出名。僅 CHAN1／CH1／Channel 1 這類完整符合者轉成 fmt（含 {n}）；
    SDA1 等其他名稱原樣保留。轉換後撞名者改回原名，仍撞名再接 _2、_3。"""
    out = []
    for c in channels:
        m = _CH_RE.fullmatch(c)
        out.append(fmt.format(n=m.group(1)) if m else c)
    for i, c in enumerate(channels):
        if out.count(out[i]) > 1:
            out[i] = c
    return _dedupe(out, "_")


def _dedupe(names: list[str], sep: str) -> list[str]:
    """第二個起的同名者接 sep2、sep3…，後綴避開清單內既有名稱；首個保留原名。"""
    taken, seen, out = set(names), set(), []
    for name in names:
        if name in seen:
            n = 2
            while f"{name}{sep}{n}" in taken:
                n += 1
            name = f"{name}{sep}{n}"
            taken.add(name)
        seen.add(name)
        out.append(name)
    return out


def _channel_to_csv_header(channel: str) -> str:
    """CHAN1 或 CH1 → CH1；其他名稱原樣。"""
    return _unique_names([channel], "CH{n}")[0]


def _channel_to_hdf5_name(channel: str) -> str:
    """CHAN1 → Channel 1；其他名稱原樣。"""
    return _unique_names([channel], "Channel {n}")[0]


def _atomic(path: Path, write) -> Path:
    """先寫同目錄的隨機名暫存檔再 os.replace；失敗時清掉暫存檔與 timestamped 佔位的空檔。"""
    created = [path]
    try:
        tmp = path.with_name(f"{token_hex(8)}.tmp")
        tmp.open("x").close()  # 獨占建立，不碰既有檔；權限照 umask（mkstemp 會變 0600）
        created.append(tmp)
        write(tmp)
        os.replace(tmp, path)
    except BaseException:
        for leftover in created:
            with suppress(OSError):  # 各自清理，不遮蓋原始例外
                leftover.unlink(missing_ok=True)
        raise
    return path


def timestamped(directory: Path, name: str, ext: str) -> Path:
    """產生時間戳檔名並原子建立空檔，同秒撞名就接 _2、_3，永不覆蓋。

    格式：{name}_{YYYYMMDD}_{HHMMSS}.{ext}
    若檔案已存在，改為 {name}_{YYYYMMDD}_{HHMMSS}_2.{ext} 等。
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)

    now = dt.datetime.now()
    date_str = now.strftime("%Y%m%d")
    time_str = now.strftime("%H%M%S")

    base = f"{name}_{date_str}_{time_str}"
    # "x" 原子佔檔名（建立空檔），避免檢查與開檔之間被別的執行緒搶走
    counter = 1
    while True:
        filepath = directory / (f"{base}.{ext}" if counter == 1 else f"{base}_{counter}.{ext}")
        try:
            filepath.open("x").close()
            return filepath
        except FileExistsError:
            counter += 1


def write_screenshot(directory: Path, name: str, data: bytes,
                     fmt: ImageFormat) -> Path:
    """寫圖片檔。

    Args:
        directory: 輸出目錄
        name: 檔名前綴
        data: 影像原始位元組
        fmt: 圖片格式（PNG 或 BMP）

    Returns:
        寫出的檔案路徑
    """
    filepath = timestamped(directory, name, fmt.value.lower())
    return _atomic(filepath, lambda t: t.write_bytes(data))


def write_waveform(directory: Path, name: str, result: CaptureResult,
                   fmt: WaveformFormat) -> Path:
    """寫波形檔。

    若 result.native_file 不為 None 且 fmt 為 HDF5，
    則直接寫原始位元組（不重組）；
    否則依格式規格寫 CSV 或 HDF5。

    Args:
        directory: 輸出目錄
        name: 檔名前綴
        result: 波形擷取結果
        fmt: 波形格式（CSV 或 HDF5）

    Returns:
        寫出的檔案路徑
    """
    # 直接寫原生位元組（若有）
    if result.native_file is not None and fmt == WaveformFormat.HDF5:
        filepath = timestamped(directory, name, "h5")
        return _atomic(filepath, lambda t: t.write_bytes(result.native_file))

    # 寫 CSV
    if fmt == WaveformFormat.CSV:
        from scope_tool.storage import csv_export

        return csv_export.export_csv(directory, name, result.waveforms)

    # 寫 HDF5
    filepath = timestamped(directory, name, "h5")
    return _atomic(filepath, lambda t: _write_hdf5(t, result))


def _write_hdf5(filepath: Path, result: CaptureResult) -> None:
    """寫 HDF5：Keysight 原生格式相容。

    結構：
      /Waveforms/Channel 1/Channel 1Data   ← 原始整數 uint16；無法還原整數時存 float64 電壓
        attrs: NumPoints, XInc, XOrg, YInc, YOrg, YReference
      /ScopeTool                           ← 本工具自訂
        attrs: Model, Series, CapturedAt, SCPI (JSON 字串)
    """
    try:
        with h5py.File(filepath, 'w') as f:
            _fill_hdf5(f, result)
    except RuntimeError as e:  # h5py 磁碟滿／I/O 錯誤（含關檔時）→ OSError，呼叫端才能改存暫存目錄
        raise OSError(f"寫入 HDF5 失敗：{e}") from e


def _fill_hdf5(f: h5py.File, result: CaptureResult) -> None:
    waveforms_group = f.create_group('Waveforms')

    names = _unique_names([w.channel for w in result.waveforms], "Channel {n}")
    for wf, ch_name in zip(result.waveforms, names):
        ch_group = waveforms_group.create_group(ch_name)

        # 有前導參數且能還原原始碼值時，存 uint16 節省空間
        data = wf.voltage.astype(np.float64, copy=False)
        if wf.preamble and data.size:
            pre = wf.preamble
            raw = (data - pre.y_origin) / pre.y_increment + pre.y_reference
            rounded = np.rint(raw)
            if np.max(np.abs(raw - rounded)) < 1e-3 and np.min(rounded) >= 0 and np.max(rounded) <= 65535:
                data = rounded.astype(np.uint16)
        ch_group.create_dataset(f"{ch_name}Data", data=data)

        # 寫 attrs（六個必要欄位）
        if wf.preamble:
            ch_group.attrs['NumPoints'] = wf.preamble.points
            ch_group.attrs['XInc'] = wf.preamble.x_increment
            ch_group.attrs['XOrg'] = wf.preamble.x_origin - wf.preamble.x_reference * wf.preamble.x_increment
            ch_group.attrs['YInc'] = wf.preamble.y_increment
            ch_group.attrs['YOrg'] = wf.preamble.y_origin
            ch_group.attrs['YReference'] = wf.preamble.y_reference
        elif len(wf.time) > 1:
            ch_group.attrs['NumPoints'] = len(wf.time)
            ch_group.attrs['XInc'] = (wf.time[-1] - wf.time[0]) / (len(wf.time) - 1)
            ch_group.attrs['XOrg'] = wf.time[0]

    # 寫 /ScopeTool 群組
    scopetool_group = f.create_group('ScopeTool')
    scopetool_group.attrs['Model'] = result.model
    scopetool_group.attrs['Series'] = result.series.value
    scopetool_group.attrs['CapturedAt'] = result.captured_at
    scopetool_group.attrs['SCPI'] = json.dumps(result.scpi_settings)


if __name__ == "__main__":
    from scope_tool.storage.writer_check import _self_check; _self_check()
