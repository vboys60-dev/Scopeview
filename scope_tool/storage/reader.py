"""波形檔案讀取器。支援 CSV 與 HDF5 格式。"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import replace
from pathlib import Path

import h5py
import numpy as np

from scope_tool.contracts import ScopeError, Waveform


def read_file_info(path: Path) -> dict[str, str]:
    """直接讀取 HDF5 的工具資訊，不載入波形或整個檔案。"""
    if path.suffix.lower() not in (".h5", ".hdf5"):
        return {}
    try:
        with h5py.File(path, "r") as hf:
            if "ScopeTool" not in hf:
                return {}
            attrs = hf["ScopeTool"].attrs
            return {key: attrs[key].decode() if isinstance(attrs[key], bytes) else str(attrs[key])
                    for key in ("Model", "Series", "CapturedAt") if key in attrs}
    except Exception as e:
        raise ScopeError(f"讀取 HDF5 檔案資訊時發生錯誤：{e}") from e


def read_waveform_file(path: Path) -> list[Waveform]:
    """從檔案讀取波形。支援 .csv、.h5、.hdf5、.bin（Keysight AG10）格式。"""
    suffix = path.suffix.lower()
    if suffix == ".bin":
        return _read_bin(path)
    if suffix == ".csv":
        return _read_csv(path)
    elif suffix in (".h5", ".hdf5"):
        with path.open("rb") as fh:  # 直讀不整檔讀入；不傳字串路徑（Windows 中文路徑、HDF5 檔案鎖）
            return read_waveform_bytes(fh)
    raise ScopeError(f"不支援的檔案格式：{suffix}。請使用 .csv、.h5 / .hdf5 或 .bin 檔案。")


def read_waveform_bytes(data: bytes | io.BufferedReader) -> list[Waveform]:
    """從 HDF5 位元組或已開啟的二進位檔讀取波形。給 T3（存檔轉取）使用。"""
    try:
        with h5py.File(data if hasattr(data, "read") else io.BytesIO(data), "r") as hf:
            return _extract_waveforms(hf)
    except ScopeError:
        raise
    except Exception as e:
        raise ScopeError(f"讀取 HDF5 資料時發生錯誤：{e}")


def _read_bin(path: Path) -> list[Waveform]:
    """BIN 以通道標籤當通道名（SDA1、TX1…）；標籤重複時加 #2、#3 以維持唯一。"""
    from scope_tool.storage.bin_reader import read_bin_file
    seen: dict[str, int] = {}
    waves = []
    for label, w in read_bin_file(path):
        seen[label] = seen.get(label, 0) + 1
        if seen[label] > 1:
            w = replace(w, channel=f"{label}#{seen[label]}")
        waves.append(w)
    return waves


def _read_csv(path: Path) -> list[Waveform]:
    """讀取本工具格式的 CSV 檔案。格式：Time(s),CH1(V),CH2(V),... """
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header or header[0] != "Time(s)":
                raise ScopeError("不支援示波器面板匯出的 CSV，請用本工具擷取。")

            channels = header[1:]
            if not channels or not all(col.endswith("(V)") for col in channels):
                raise ScopeError("不支援示波器面板匯出的 CSV，請用本工具擷取。")

            rows = list(reader)
            if not rows:
                raise ScopeError("CSV 檔案無資料列。")

            # 逐行讀資料
            time_list, volt_dict = [], {col: [] for col in channels}
            for row_idx, row in enumerate(rows, 2):
                if len(row) != len(header):
                    raise ScopeError(f"CSV 第 {row_idx} 列欄位數不符。")
                try:
                    time_list.append(float(row[0]))
                    for col_idx, col in enumerate(channels, 1):
                        volt_dict[col].append(float(row[col_idx]))
                except ValueError as e:
                    raise ScopeError(f"CSV 第 {row_idx} 列資料格式錯誤：{e}")

            time = np.array(time_list, dtype=np.float64)
            return [Waveform(
                channel=f"CHAN{col[2:-3]}" if re.fullmatch(r"CH[0-9]+\(V\)", col) else col[:-3],
                time=time,
                voltage=np.array(volt_dict[col], dtype=np.float64),
                preamble=None
            ) for col in channels]

    except ScopeError:
        raise
    except Exception as e:
        raise ScopeError(f"讀取 CSV 檔案時發生錯誤：{e}")


def _extract_waveforms(hf: h5py.File) -> list[Waveform]:
    """從已開啟的 HDF5 檔案提取波形。結構：/Waveforms/Channel N/Channel NData。"""
    if "Waveforms" not in hf:
        raise ScopeError("HDF5 檔案缺少 /Waveforms 群組。")

    waveforms, axes = [], {}
    for ch_key in sorted(hf["Waveforms"].keys()):
        # 資料集名稱：舊檔／本工具為 "Channel 1Data"；X6000A 面板存檔為 "Channel 1 Data"（多一個空格）
        data_key = next((k for k in (f"{ch_key}Data", f"{ch_key} Data") if k in hf["Waveforms"][ch_key]), None)
        if data_key is None:
            continue

        dataset = hf["Waveforms"][ch_key][data_key]
        # 契約/Keysight 原生：attrs 在 group 上；退回 dataset attrs 容忍舊檔
        attrs = hf["Waveforms"][ch_key].attrs
        if "XInc" not in attrs:
            attrs = dataset.attrs

        if "XInc" not in attrs or "XOrg" not in attrs:
            raise ScopeError(f"HDF5 {data_key} 缺少時間軸參數。")

        voltage = np.array(dataset, dtype=np.float64)
        if np.issubdtype(dataset.dtype, np.integer) and all(
                key in attrs for key in ("YInc", "YOrg")):
            # 本工具的原始碼值須扣參考值；MXR254B 原生 H5INt 實測不扣。
            if "ScopeTool" in hf:
                voltage -= float(attrs.get("YReference", 0.0))
            voltage = voltage * float(attrs["YInc"]) + float(attrs["YOrg"])
        x_inc = float(attrs["XInc"])
        x_org = float(attrs["XOrg"])
        key = (len(voltage), x_inc, x_org)
        if key not in axes:  # 同軸通道共用一份唯讀時間軸，任何模組不得原地修改
            axes[key] = np.arange(len(voltage), dtype=np.float64) * x_inc + x_org
            axes[key].flags.writeable = False

        # 通道名正規化：Channel N → CHANN
        ch_name = f"CHAN{ch_key[8:].strip()}" if ch_key.startswith("Channel ") else ch_key

        waveforms.append(Waveform(
            channel=ch_name,
            time=axes[key],
            voltage=voltage,
            preamble=None
        ))

    if not waveforms:
        raise ScopeError("HDF5 檔案中找不到波形資料。")
    return waveforms


if __name__ == "__main__":
    from scope_tool.storage.reader_check import _self_check; _self_check()
