"""單次量測工作共用前處理；只快取明確登記且工作期間不變的陣列。

edges() 回傳結果在 shared() 內為共用物件，呼叫端不得原地修改。
未登記的暫時切片不會被快取持有；Qt／FFT 等未開 shared() 的呼叫維持原樣。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature
from typing import Any, Callable, Iterator

import numpy as np

_state: ContextVar[tuple[dict[int, np.ndarray], dict] | None] = ContextVar("measure_memo", default=None)


@contextmanager
def shared() -> Iterator[Callable[..., None]]:
    """建立獨立工作範圍，回傳陣列登記函式；巢狀範圍離開時還原外層。"""
    arrays, cache = {}, {}

    def register(*items: np.ndarray) -> None:
        arrays.update((id(a), a) for a in items)

    token = _state.set((arrays, cache))
    try:
        yield register
    finally:
        cache.clear()
        arrays.clear()
        _state.reset(token)


def once(fn: Callable) -> Callable:
    """以函式、陣列身分與完整參數為鍵；例外與未登記陣列均不快取。"""
    sig = signature(fn)

    @wraps(fn)
    def call(*args: Any, **kwargs: Any) -> Any:
        state = _state.get()
        if state is None:
            return fn(*args, **kwargs)
        arrays, cache = state
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        items = bound.arguments.items()
        if any(isinstance(v, np.ndarray) and arrays.get(id(v)) is not v for _, v in items):
            return fn(*args, **kwargs)
        key = (fn, tuple((k, (np.ndarray, id(v)) if isinstance(v, np.ndarray) else (type(v), v))
                         for k, v in items))
        try:
            hash(key)
        except TypeError:
            return fn(*args, **kwargs)
        if key not in cache:
            cache[key] = fn(*args, **kwargs)
        return cache[key]

    return call


def _self_check() -> None:
    import gc
    import weakref

    calls = []

    @once
    def calculate(a: np.ndarray, lo: float = .1, mid: float = .5, hi: float = .9,
                  rng: tuple = (0, 1), dx: float = 0) -> object:
        calls.append((id(a), lo, mid, hi, rng, dx))
        if lo < 0:
            raise ValueError("閾值錯誤")
        return object()

    @once
    def other(a: np.ndarray, lo: float = .1, mid: float = .5, hi: float = .9,
              rng: tuple = (0, 1), dx: float = 0) -> object:
        return object()

    a, b = np.arange(10.), np.arange(10.)
    assert calculate(a) is not calculate(a)
    with shared() as register:
        register(a, b)
        first = calculate(a)
        assert calculate(a) is first and calculate(a, lo=.1, dx=0) is first
        for kwargs in ({"lo": .2}, {"mid": .6}, {"hi": .8}, {"rng": (1, 2)}, {"dx": .01}):
            changed = calculate(a, **kwargs)
            assert changed is not first and calculate(a, **kwargs) is changed
        assert calculate(b) is not first and other(a) is not first
        before = len(calls)
        for _ in range(2):
            try:
                calculate(a, lo=-1)
                raise AssertionError("應拋例外")
            except ValueError:
                pass
        assert len(calls) == before + 2
        temp = a[1:]
        ref = weakref.ref(temp)
        assert calculate(temp) is not calculate(temp)
        del temp
        gc.collect()
        assert ref() is None, "未登記切片不得被工作快取持有"
        outer = _state.get()
        with shared() as inner_register:
            inner_register(a)
            assert calculate(a) is not first
        assert _state.get() is outer and calculate(a) is first
    assert _state.get() is None and outer == ({}, {})
    with shared() as register:
        register(a)
        assert calculate(a) is not first
    try:
        with shared() as register:
            register(a)
            calculate(a)
            failed = _state.get()
            raise ValueError("工作失敗")
    except ValueError:
        pass
    assert _state.get() is None and failed == ({}, {})
    # 各執行緒可同時分析相同陣列，仍各有獨立工作快取。
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)

    def threaded() -> object:
        with shared() as register:
            register(a)
            barrier.wait(timeout=5)
            result = calculate(a)
            assert calculate(a) is result
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: threaded(), range(2)))
    assert results[0] is not results[1] and _state.get() is None
    print("memo self-check OK")


if __name__ == "__main__":
    _self_check()
