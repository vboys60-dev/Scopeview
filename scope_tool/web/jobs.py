"""工作排程、事件環形緩衝、錯誤碼映射。

規則：儀器（VISA）工作一律由專用單一執行緒執行，全域儀器鎖
`acquire(blocking=False)`，搶不到 → BusyError（RPC 同步回 BUSY）。
分析工作另用一條執行緒，不拿儀器鎖、不排在儀器工作後面。
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from scope_tool.contracts import RemoteDesktopError, ScopeError, UnsupportedError

log = logging.getLogger("scope_tool.web")

RING_SIZE = 500
DEDUPE_SIZE = 256


class BusyError(Exception):
    """儀器鎖被佔用。"""


class BadRequestError(ValueError):
    """參數錯誤（映射 BAD_REQUEST）。"""


class StaleError(Exception):
    """gen／revision／spectrum_id 過期（映射 STALE）。L1b 可直接使用。"""

    code = "STALE"


_CODES = {"STALE", "BAD_REQUEST", "BUSY"}


def map_error(exc: BaseException) -> dict[str, Any]:
    """例外 → 契約錯誤物件。判斷順序：REMOTE_DESKTOP 優先於 SCOPE_ERROR。"""
    if isinstance(exc, BusyError):
        return {"code": "BUSY", "message": "儀器忙碌中，請等目前操作完成", "retryable": True}
    if isinstance(exc, RemoteDesktopError):
        return {"code": "REMOTE_DESKTOP", "message": "請關閉遠端桌面連線後重試", "retryable": False}
    if isinstance(exc, UnsupportedError):
        return {"code": "UNSUPPORTED", "message": str(exc), "retryable": False}
    if isinstance(exc, ScopeError):  # 含 ScopeTimeoutError
        return {"code": "SCOPE_ERROR", "message": str(exc), "retryable": False}
    code = getattr(exc, "code", None)  # 鴨子型別：分析層可丟帶 .code 的例外
    if code in _CODES:
        return {"code": code, "message": str(exc), "retryable": code == "BUSY"}
    if isinstance(exc, ValueError):  # 分析層 ValueError
        return {"code": "BAD_REQUEST", "message": str(exc), "retryable": False}
    if isinstance(exc, OSError):  # 檔案系統：權限、磁碟滿、路徑不存在等
        return {"code": "BAD_REQUEST", "message": f"檔案操作失敗：{exc.strerror or exc}", "retryable": False}
    log.exception("未預期錯誤", exc_info=exc)
    return {"code": "UNEXPECTED", "message": f"未預期錯誤：{exc}", "retryable": False}


def json_safe(o: Any) -> Any:
    """遞迴轉成可 JSON 的物件：NaN／Infinity → None，numpy／Path 轉原生型別。"""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, (str, int, bool)) or o is None:
        return o
    if isinstance(o, dict):
        return {str(k): json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    if hasattr(o, "tolist"):  # numpy 純量／陣列
        return json_safe(o.tolist())
    return str(o)  # Path 等


def dumps(o: Any) -> bytes:
    return json.dumps(json_safe(o), ensure_ascii=False, allow_nan=False).encode("utf-8")


class EventBus:
    """事件環形緩衝（500）＋ Condition，供 wait_events long-poll。"""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._ring: deque[dict[str, Any]] = deque(maxlen=RING_SIZE)
        self.seq = 0

    def emit(self, ev: dict[str, Any]) -> dict[str, Any]:
        with self._cv:
            self.seq += 1
            ev = {"seq": self.seq, **json_safe(ev)}
            self._ring.append(ev)
            self._cv.notify_all()
            return ev

    def wait(self, since: int, timeout: float) -> dict[str, Any]:
        """回傳 seq > since 的事件；沒有就等到有或逾時（上限 25 秒）。"""
        deadline = time.monotonic() + max(0.0, min(float(timeout), 25.0))
        with self._cv:
            while self.seq <= since:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cv.wait(left)
            return {"seq": self.seq, "events": [e for e in self._ring if e["seq"] > since]}


class Jobs:
    def __init__(self) -> None:
        self.events = EventBus()
        self._inst_lock = threading.Lock()
        # ponytail: 每類一條執行緒；儀器鎖已保證儀器工作不會排隊，分析工作若多了再改 pool
        self._inst_exec = ThreadPoolExecutor(1, thread_name_prefix="inst")
        self._ana_exec = ThreadPoolExecutor(1, thread_name_prefix="ana")
        self._tbl: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._tbl_lock = threading.Lock()
        self._n = 0
        self._ctx = threading.local()
        self._wk = threading.local()  # 工作執行緒內的「釋放儀器鎖後」鉤子

    @contextmanager
    def request(self, rid: str | None, params: dict[str, Any]) -> Iterator[None]:
        """server 在呼叫方法前綁定本次 request_id 與參數簽章。"""
        self._ctx.rid = rid
        self._ctx.sig = json.dumps(params, sort_keys=True, default=str, ensure_ascii=False)
        try:
            yield
        finally:
            self._ctx.rid = self._ctx.sig = None

    @contextmanager
    def try_lock(self) -> Iterator[None]:
        """非工作型方法暫時借用儀器鎖；搶不到 → BusyError。"""
        if not self._inst_lock.acquire(blocking=False):
            raise BusyError()
        try:
            yield
        finally:
            self._inst_lock.release()

    def after_release(self, fn: Callable[[], None]) -> None:
        """在工作執行緒內呼叫：fn 延到儀器鎖釋放後、job 完成事件之前執行；不在工作內則立即執行。"""
        hooks = getattr(self._wk, "hooks", None)
        hooks.append(fn) if hooks is not None else fn()

    def close(self, fn: Callable[[], None], timeout: float = 3.0) -> bool:
        """結束時：取儀器鎖（逾時放棄）後在儀器執行緒跑 fn 並等收尾。回傳是否成功。"""
        if not self._inst_lock.acquire(timeout=timeout):
            self._inst_exec.shutdown(wait=False, cancel_futures=True)
            self._ana_exec.shutdown(wait=False, cancel_futures=True)
            return False
        completed = False
        try:
            self._inst_exec.submit(fn).result(timeout)
            completed = True
        except Exception:  # noqa: BLE001
            log.exception("結束清理失敗")
        finally:
            # 待真機驗證：VISA 卡住時呼叫端可返回；直譯器結束時仍會等待執行緒。
            self._inst_exec.shutdown(wait=completed, cancel_futures=not completed)
            self._ana_exec.shutdown(wait=False)
            self._inst_lock.release()
        return completed

    @property
    def busy(self) -> bool:
        return self._inst_lock.locked()

    def _trim_done(self) -> None:
        """持有表鎖時，只淘汰最舊的已完成項目；執行中工作必須保留。"""
        for rid, ent in list(self._tbl.items()):
            if len(self._tbl) <= DEDUPE_SIZE:
                break
            if ent["done"] is not None:
                del self._tbl[rid]

    def submit(self, kind: str, fn: Callable[[], Any], *, lock: bool) -> dict[str, Any]:
        """登記並執行一個工作，回 {job} 或（已完成的重送）{job, done}。"""
        rid = getattr(self._ctx, "rid", None)
        sig = getattr(self._ctx, "sig", None)
        with self._tbl_lock:
            sig = f"{kind}|{sig}"  # 去重鍵含方法名＋參數
            ent = self._tbl.get(rid) if rid else None
            if ent is not None:
                if ent["sig"] != sig:
                    raise BadRequestError("同一個 request_id 卻帶了不同方法或參數")
                out = {"job": ent["job"]}
                if ent["done"] is not None:
                    out["done"] = ent["done"]
                return out
            if lock and not self._inst_lock.acquire(blocking=False):
                raise BusyError()  # BUSY 不登記
            self._n += 1
            jid = f"j{self._n}"
            ent = {"sig": sig, "job": jid, "done": None}
            if rid:
                self._tbl[rid] = ent
                self._trim_done()
        (self._inst_exec if lock else self._ana_exec).submit(self._run, rid, jid, kind, fn, lock, ent)
        return {"job": jid}

    def _run(self, rid: str | None, jid: str, kind: str, fn: Callable[[], Any], lock: bool,
             ent: dict[str, Any]) -> None:
        self._wk.hooks = hooks = []
        try:
            done: dict[str, Any] = {"ok": True, "result": json_safe(fn())}
        except BaseException as e:  # noqa: BLE001 — 任何例外都要變成 job 事件
            done = {"ok": False, "error": map_error(e)}
        with self._tbl_lock:
            ent["done"] = done
            # 可重試的失敗（含 BAD_REQUEST）不保留，讓使用者沿用同 id 重送時真的重做
            if rid and not done["ok"] and (done["error"]["retryable"] or done["error"]["code"] == "BAD_REQUEST"):
                self._tbl.pop(rid, None)
            self._trim_done()
        if lock:
            self._inst_lock.release()  # 先放鎖再發事件，前端收到事件即可接著下一個工作
        self._wk.hooks = None
        for h in hooks:  # 例如 driver 事件：鎖已放，但仍早於本工作的 job 事件
            try:
                h()
            except Exception:  # noqa: BLE001
                log.exception("after_release 鉤子失敗")
        self.events.emit({"type": "job", "id": jid, "kind": kind, **done})


if __name__ == "__main__":
    from scope_tool.web.jobs_check import _self_check
    _self_check()
