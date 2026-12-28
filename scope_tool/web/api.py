"""Api：前端可呼叫的後端方法（契約 owner=Api）。VISA 呼叫一律包在 `jobs.submit` 的函式內，
由儀器執行緒執行；公開方法須等於 api_contract.json（contract_check），輔助方法以底線開頭。"""

from __future__ import annotations

import json
import logging
import re
import sys
import tempfile
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any

from scope_tool import config as config_mod
from scope_tool.contracts import (CaptureArea, FoundInstrument, ImageFormat, ScopeDriver, ScopeError,
                                  ScreenshotOptions, Series, WaveformFormat)
from scope_tool.web.jobs import BadRequestError, Jobs

for _m in ("infiniivision", "infiniium"):  # 註冊 driver；缺相依時略過（同 ui/main_window）
    try:
        __import__(f"scope_tool.instruments.{_m}")
    except Exception:  # noqa: BLE001
        pass

# 凍結 exe（PyInstaller）時資源在 _MEIPASS 下；datas 目的路徑須為 scope_tool/web/static
STATIC = (Path(getattr(sys, "_MEIPASS")) / "scope_tool" / "web" / "static") if hasattr(sys, "_MEIPASS") \
    else Path(__file__).parent / "static"
CONTRACT_PATH = STATIC / "api_contract.json"
_PATH_KEYS, _NAME_KEYS = ("screenshot_dir", "waveform_dir"), ("screenshot_name", "waveform_name")
_IP_RE = re.compile(r"^[\w.\-:]+$")
log = logging.getLogger(__name__)


def _path(s: str) -> Path:
    return Path(s).expanduser()

def _asdict(f: FoundInstrument) -> dict[str, str]: return dict(resource=f.resource, source=f.source, label=f.label)


def _check_writable(d: Path) -> None:
    """碰儀器前先確認資料夾能建立並寫入，失敗給可讀訊息。"""
    try:
        d.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=d):
            pass
    except OSError as e:
        raise BadRequestError(f"資料夾無法寫入：{d}（{e.strerror or e}）") from None


def _write_or_temp(out: Path, base: str, write) -> Path:
    """寫入失敗（例如寫到一半被拔除）時改存系統暫存目錄，避免已擷取的資料遺失。"""
    try:
        return write(out, base)
    except OSError as e:
        log.warning("寫入 %s 失敗，改存暫存目錄：%s", out, e)
        return write(Path(tempfile.gettempdir()) / "scope_tool", "scope_tool_recovered")


def _enum(cls: Any, value: Any, what: str) -> Any:
    try:
        return cls(value)
    except ValueError:
        raise BadRequestError(f"{what} 不合法：{value!r}") from None


def _check_cfg(k: str, v: Any) -> None:
    """依 Config 欄位型別驗值，拒絕 null 等會寫壞設定的值。"""
    d = config_mod.DEFAULTS[k]
    ok = (isinstance(v, bool) if isinstance(d, bool) else
          isinstance(v, int) and not isinstance(v, bool) and v > 0 if isinstance(d, int) else
          isinstance(v, list) and all(isinstance(x, str) and x for x in v) if isinstance(d, list) else
          isinstance(v, dict) and all(isinstance(a, str) and isinstance(b, str) for a, b in v.items())
          if isinstance(d, dict) else isinstance(v, str) and (v != "" or k == "last_resource"))
    if not ok:
        raise BadRequestError(f"設定 {k} 的值型別不合法：{v!r}")
    enum = {"image_format": ImageFormat, "area": CaptureArea, "waveform_format": WaveformFormat}.get(k)
    _enum(enum, v, k) if enum else _filename(v) if k in _NAME_KEYS else None


def _filename(name: str, fallback: str | None = None) -> str:
    if not isinstance(name, str) or not name or name in (".", "..") or len(name) > 200 or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        if fallback is not None: return fallback
        raise BadRequestError(f'檔名不合法：{name!r}（不可含 < > : " / \\ | ? * 或控制字元，長度上限 200）')
    return name


class Api:
    def __init__(self, jobs: Jobs, cfg: dict[str, Any] | None = None, persist: bool = True) -> None:
        self._jobs = jobs
        self._cfg = cfg if cfg is not None else config_mod.load()
        self._cfg.update({k: _filename(self._cfg[k], config_mod.DEFAULTS[k]) for k in _NAME_KEYS})
        self._persist = persist
        self._drv: ScopeDriver | None = None
        self._window: Any = None
        self._shot: tuple[int, bytes] | None = None  # (序號, 位元組)
        self._shot_n = 0
        self._lock = threading.Lock()  # 保護 _cfg／_shot
        self._catalog: dict[str, Any] | None = None

    def _attach_window(self, window: Any) -> None:
        self._window = window

    def _shutdown(self) -> None:
        """程式結束：VISA 關閉交給儀器執行緒（取儀器鎖，3 秒逾時放棄），主執行緒不碰 VISA。"""
        def work() -> None:
            d, self._drv = self._drv, None
            if d is not None and d.res is not None:
                d.res.close()
        self._save()
        self._jobs.close(work, 3.0)

    def _save(self, cfg: dict[str, Any] | None = None, strict: bool = False) -> None:
        if self._persist:
            config_mod.save(self._cfg if cfg is None else cfg, strict)

    def _config_view(self) -> dict[str, Any]:
        c = json.loads(json.dumps(self._cfg))
        for k in _PATH_KEYS:  # 前端不自行展開 ~，一律回絕對路徑
            c[k] = str(_path(c[k]).absolute())
        return c

    def _emit_driver(self) -> None:
        """發 driver 事件（取當下快照）；在工作內則延到儀器鎖釋放後、job 完成事件前。"""
        d = self._drv
        ev = {"type": "driver", "connected": d is not None, "model": d and d.model,
              "series": d and d.series.value}
        self._jobs.after_release(lambda: self._jobs.events.emit(ev))

    def _need_drv(self) -> ScopeDriver:
        if self._drv is None:
            raise ScopeError("尚未連線儀器")
        return self._drv
    def _close_old(self) -> None:
        old, self._drv = self._drv, None
        if old is not None:
            try:
                if old.res is not None:
                    old.res.close()
            except Exception:  # noqa: BLE001
                pass
            self._emit_driver()

    def get_state(self) -> dict[str, Any]:
        self._catalog = self._catalog or json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["catalog"]
        d = self._drv
        return {"config": self._config_view(), "connected": d is not None,
                "model": d.model if d else None, "series": d.series.value if d else None,
                "catalog": self._catalog, "native_dialogs": self._window is not None,
                "seq": self._jobs.events.seq}

    def save_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        bad = set(patch) - set(config_mod.DEFAULTS)
        if bad:
            raise BadRequestError(f"未知的設定鍵：{sorted(bad)}")
        for k, v in patch.items():
            _check_cfg(k, v)
        with self._lock:
            new = {**self._cfg, **{k: str(_path(v)) if k in _PATH_KEYS else v for k, v in patch.items()}}
            self._save(new, strict=True)  # 寫失敗拋 OSError（→ 前端錯誤），記憶體設定不變
            self._cfg = new
        return self._config_view()

    def _pick(self, kind: str, initial: str | None) -> str | None:
        """原生對話框；視窗未建立（--browser）時回 None（前端應已改走 ui.prompt）。"""
        w = self._window
        if w is None:
            return None
        import webview
        fd = getattr(webview, "FileDialog", None)
        mode = (fd.FOLDER if kind == "folder" else fd.OPEN) if fd else \
            (webview.FOLDER_DIALOG if kind == "folder" else webview.OPEN_DIALOG)
        types = () if kind == "folder" else ("波形檔 (*.h5;*.hdf5;*.csv;*.bin)", "所有檔案 (*.*)")
        r = w.create_file_dialog(mode, directory=str(_path(initial)) if initial else "", file_types=types)
        return str(r[0]) if r else None

    def pick_folder(self, initial: str | None) -> str | None:
        return self._pick("folder", initial)

    def pick_waveform_file(self, initial: str | None) -> str | None:
        return self._pick("file", initial)

    def search(self) -> dict[str, Any]:
        def work() -> list[dict[str, str]]:
            from scope_tool.instruments import discovery
            return [_asdict(f) for f in discovery.find_all(list(self._cfg.get("manual_resources", [])))]
        return self._jobs.submit("search", work, lock=True)

    def add_manual_ip(self, ip: str) -> list[dict[str, str]]:
        ip = ip.strip()
        if not _IP_RE.match(ip):
            raise BadRequestError(f"IP 格式不合法：{ip!r}")
        with self._lock:
            m = list(self._cfg.get("manual_resources", []))
            if ip not in m:
                m.append(ip)
            self._cfg["manual_resources"] = m
            self._save()
        from scope_tool.instruments import discovery
        return [_asdict(f) for f in discovery._manual_list(m)]

    def connect(self, resource: str, series_override: str | None) -> dict[str, Any]:
        override = _enum(Series, series_override, "series_override") if series_override else None
        def work() -> dict[str, str]:
            try:
                import pyvisa
            except ImportError as e:
                raise ScopeError(f"找不到 pyvisa：{e}") from e
            from scope_tool.instruments import registry
            self._close_old()  # 先關舊連線再連
            try:
                res = pyvisa.ResourceManager().open_resource(resource)
            except Exception as e:  # noqa: BLE001 — pyvisa 例外轉 ScopeError，訊息含原因
                raise ScopeError(f"無法開啟 {resource}：{e}") from e
            try:
                try:
                    res.timeout = 5000  # 待真機驗證：設定失敗時關閉已開啟的資源。
                    idn = res.query("*IDN?")
                except Exception as e:  # noqa: BLE001
                    raise ScopeError(f"無法初始化 {resource}（設定 VISA timeout 或查詢 *IDN?）：{e}") from e
                model = registry.parse_idn(idn)[1]
                with self._lock:
                    saved = self._cfg.get("series_overrides", {}).get(model)
                ov = override if override is not None else Series(saved) if saved else None
                d = registry.driver_for(res, idn, override=ov)
            except Exception:
                with suppress(Exception):
                    res.close()
                raise
            with self._lock:
                if override is not None:  # 成功連線才回寫手選系列
                    self._cfg.setdefault("series_overrides", {})[d.model] = override.value
                self._cfg["last_resource"] = resource
                self._save()
            self._drv = d
            self._emit_driver()  # driver 事件早於本工作的 job 事件
            return {"model": d.model, "series": d.series.value}
        return self._jobs.submit("connect", work, lock=True)

    def connect_fake(self) -> dict[str, str]:
        from scope_tool.instruments.fake import FakeDriver
        with self._jobs.try_lock():  # 非工作型，但不可與進行中的儀器工作交錯
            if self._drv is not None and self._drv.res is not None:
                raise ScopeError("請先斷線真機再切換到模擬儀器")
            self._close_old()
            self._drv = FakeDriver()
            self._emit_driver()
        return {"model": self._drv.model, "series": self._drv.series.value}

    def disconnect(self) -> dict[str, Any]:
        def work() -> None:
            self._close_old()
        return self._jobs.submit("disconnect", work, lock=True)

    def capture_info(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            d = self._need_drv()
            return {"channels": d.channels(), "max_points": d.max_points()}
        return self._jobs.submit("capture_info", work, lock=True)

    def screenshot(self, directory: str, name: str, image_format: str, inverted: bool,
                   area: str) -> dict[str, Any]:
        from scope_tool.storage import writer
        fmt = _enum(ImageFormat, image_format, "image_format")
        opts = ScreenshotOptions(fmt, bool(inverted), _enum(CaptureArea, area, "area"))
        out, base = _path(directory), _filename(name)
        _check_writable(out)

        def work() -> dict[str, Any]:
            d = self._need_drv()
            data = d.screenshot(opts)
            path = _write_or_temp(out, base, lambda o, n: writer.write_screenshot(o, n, data, fmt))
            with self._lock:
                self._shot_n += 1
                self._shot = (self._shot_n, data)
                return {"path": str(path), "preview": self._shot_n}
        return self._jobs.submit("screenshot", work, lock=True)

    def capture(self, directory: str, name: str, channels: list[str], points: int,
                retrigger: bool) -> dict[str, Any]:
        from scope_tool.storage import writer
        if not channels or not all(isinstance(c, str) and re.fullmatch(r"CHAN[1-8]", c) for c in channels) \
                or len(set(channels)) != len(channels):
            raise BadRequestError("channels 必須是非空、不重複的 CHAN1–CHAN8 清單")
        if isinstance(points, bool) or not isinstance(points, int) or points <= 0:
            raise BadRequestError("points 必須是正整數")
        out, base = _path(directory), _filename(name)
        _check_writable(out)

        def work() -> dict[str, Any]:
            d = self._need_drv()
            result = d.capture(list(channels), points, bool(retrigger))
            path = _write_or_temp(out, base, lambda o, n: writer.write_waveform(o, n, result, WaveformFormat.HDF5))  # 規則：擷取一律 HDF5
            return {"path": str(path), "requested": points,
                    "got_points": min(len(w.voltage) for w in result.waveforms)}
        return self._jobs.submit("capture", work, lock=True)

    def _last_screenshot(self) -> bytes | None:  # 供 server 使用
        return self._shot[1] if self._shot else None


def contract_check() -> str:
    """Api（與 analysis_api.Analysis，若已存在）的公開方法與參數名須等於契約。"""
    import inspect
    methods = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["methods"]
    classes: dict[str, Any] = {"Api": Api}
    note = ""
    try:
        from scope_tool.web.analysis_api import Analysis
        classes["Analysis"] = Analysis
    except ImportError:
        note = "（analysis_api 尚未存在，僅檢查 Api）"
    for owner, cls in classes.items():
        want = {n: [p["name"] for p in m["params"]] for n, m in methods.items() if m["owner"] == owner}
        got = {n: [p for p in inspect.signature(f).parameters if p != "self"]
               for n, f in inspect.getmembers(cls, inspect.isfunction) if not n.startswith("_")}
        assert set(got) == set(want), (owner, sorted(set(got) ^ set(want)))
        for n in want:
            assert got[n] == want[n], (owner, n, got[n], want[n])
    return "contract check OK" + note

if __name__ == "__main__":
    from scope_tool.web.server_http_check import _connect_check
    _connect_check(Api)
    print(contract_check())
