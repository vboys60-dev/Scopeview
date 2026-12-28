from __future__ import annotations

"""工作排程與去重表的自我檢查。"""
import threading
import time
from typing import Any

from scope_tool.contracts import RemoteDesktopError, ScopeError, UnsupportedError
from scope_tool.web.jobs import (Jobs, BusyError, BadRequestError, StaleError,
                                 DEDUPE_SIZE, RING_SIZE, map_error)


def _self_check() -> None:
    j = Jobs()
    gate = threading.Event()
    with j.request("a", {"x": 1}):
        r = j.submit("t", lambda: {"v": float("nan")}, lock=False)
    assert set(r) == {"job"}
    ev = j.events.wait(0, 2)["events"][0]
    assert ev["type"] == "job" and ev["ok"] and ev["result"] == {"v": None}, ev
    with j.request("a", {"x": 1}):
        r2 = j.submit("t", lambda: 1 / 0, lock=False)
    assert r2["job"] == r["job"] and r2["done"]["ok"], r2
    try:
        with j.request("a", {"x": 2}):
            j.submit("t", lambda: 1, lock=False)
        raise AssertionError("應拋 BadRequestError")
    except BadRequestError:
        pass
    with j.request("b", {}):
        rb = j.submit("slow", lambda: gate.wait(5) and "ok", lock=True)
    with j.request("c", {}):
        try:
            j.submit("x", lambda: 1, lock=True)
            raise AssertionError("應 BUSY")
        except BusyError:
            pass
    assert "c" not in j._tbl
    with j.request("b", {}):
        assert j.submit("slow", lambda: 0, lock=True) == {"job": rb["job"]}
    gate.set()
    seen = j.events.wait(1, 3)["events"]
    assert any(e["id"] == rb["job"] and e["result"] == "ok" for e in seen), seen
    assert not j.busy
    assert map_error(RemoteDesktopError("x"))["code"] == "REMOTE_DESKTOP"
    assert map_error(UnsupportedError("x"))["code"] == "UNSUPPORTED"
    assert map_error(ScopeError("x"))["code"] == "SCOPE_ERROR"
    assert map_error(StaleError("x"))["code"] == "STALE"
    assert map_error(ValueError("x"))["code"] == "BAD_REQUEST"
    assert map_error(KeyError("x"))["message"].startswith("未預期錯誤：")
    with j.request("d", {}):
        j.submit("t", lambda: (_ for _ in ()).throw(BusyError()), lock=False)
    time.sleep(0.3)
    assert "d" not in j._tbl
    for i in range(DEDUPE_SIZE + 5):
        with j.request(f"r{i}", {}):
            j.submit("t", lambda: 1, lock=False)
    j._ana_exec.submit(lambda: None).result(3)
    assert len(j._tbl) <= DEDUPE_SIZE
    # 儀器與分析工作都仍執行中，300 筆新請求不得擠掉原 request_id。
    gate.clear()
    entered = threading.Event()
    def slow() -> bool:
        entered.set()
        return gate.wait(10)
    try:
        with j.request("running-inst", {}):
            inst = j.submit("slow", slow, lock=True)
        assert entered.wait(3)
        entered.clear()
        with j.request("running-ana", {}):
            ana = j.submit("slow", slow, lock=False)
        assert entered.wait(3)
        for i in range(300):
            with j.request(f"new{i}", {}):
                j.submit("t", lambda: 1, lock=False)
        for rid, original, lock in (("running-inst", inst, True), ("running-ana", ana, False)):
            with j.request(rid, {}):
                assert j.submit("slow", lambda: 0, lock=lock) == original
        assert len(j._tbl) > DEDUPE_SIZE
    finally:
        gate.set()
    j._inst_exec.submit(lambda: None).result(3)
    j._ana_exec.submit(lambda: None).result(3)
    assert len(j._tbl) <= DEDUPE_SIZE
    # 同 id 不同方法 → BAD_REQUEST；job 內 BAD_REQUEST 不留在去重表
    with j.request("m", {}):
        j.submit("search", lambda: 1, lock=False)
    try:
        with j.request("m", {}):
            j.submit("disconnect", lambda: 1, lock=False)
        raise AssertionError("同 id 不同方法應 BAD_REQUEST")
    except BadRequestError:
        pass
    with j.request("v", {}):
        j.submit("t", lambda: (_ for _ in ()).throw(ValueError("x")), lock=False)
    time.sleep(0.3)
    assert "v" not in j._tbl
    # after_release：鎖已放、早於 job 事件；非工作內立即執行
    order: list[Any] = []
    j.after_release(lambda: order.append("now"))
    with j.request("h", {}):
        j.submit("hk", lambda: j.after_release(lambda: order.append(("hook", j.busy))), lock=True)
    time.sleep(0.3)
    assert order == ["now", ("hook", False)], order
    assert j.close(lambda: order.append("closed"), 1.0) and order[-1] == "closed" and not j.busy
    j2 = Jobs()
    j2._inst_lock.acquire()
    assert j2.close(lambda: None, 0.2) is False
    j3 = Jobs()
    release = threading.Event()
    closed = threading.Event()
    results = []

    def blocked_close() -> None:
        results.append(j3.close(lambda: release.wait(5), 0.05))
        closed.set()

    closer = threading.Thread(target=blocked_close, daemon=True)
    closer.start()
    try:
        assert closed.wait(1), "VISA 清理逾時後仍在等待儀器執行緒"
        assert results == [False] and not j3.busy
    finally:
        release.set()
        closer.join(2)
    # 事件環形緩衝與 long-poll 逾時
    for _ in range(RING_SIZE + 10):
        j.events.emit({"type": "driver"})
    assert len(j.events.wait(0, 0)["events"]) == RING_SIZE
    time.sleep(0.5)
    t0 = time.monotonic()
    assert j.events.wait(j.events.seq, 0.2)["events"] == [] and time.monotonic() - t0 >= 0.15
    print("jobs self-check OK")


if __name__ == "__main__":
    _self_check()
