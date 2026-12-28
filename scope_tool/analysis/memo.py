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


def once(fn: Callable | None = None, *, limit: int | None = None) -> Callable:
    """以函式、陣列身分與完整參數為鍵；可限制該函式保留的最近鍵數。"""
    if fn is None:
        return lambda wrapped: once(wrapped, limit=limit)
    if limit is not None and limit < 1:
        raise ValueError("快取份數須為正整數")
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
        if key in cache:
            # dict 的插入順序即使用順序；命中時移至末尾。
            cache[key] = cache.pop(key)
        else:
            if limit is not None:
                old = [k for k in cache if k[0] is fn]
                # 計算新結果前釋放舊結果，避免峰值同時包含三組邊緣。
                for k in old[:max(0, len(old) - limit + 1)]:
                    del cache[k]
            cache[key] = fn(*args, **kwargs)
        return cache[key]

    return call


def retain(fn: Callable, *items: np.ndarray) -> None:
    """釋放該函式中不屬於目前來源的結果；其他前處理快取維持不變。"""
    state = _state.get()
    if state is None:
        return
    cache = state[1]
    allowed = {id(a) for a in items}
    original = fn.__wrapped__
    for key in list(cache):
        if key[0] is original and any(value[0] is np.ndarray and value[1] not in allowed
                                     for _, value in key[1]):
            del cache[key]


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
    # 淘汰必須發生在下一組計算前；命中更新順序，不影響其他函式的結果。
    refs, active = [], []

    @once(limit=2)
    def bounded(a: np.ndarray, key: int = 0) -> np.ndarray:
        active.append(sum(ref() is not None for ref in refs))
        out = a.copy()
        refs.append(weakref.ref(out))
        return out

    with shared() as register:
        register(a, b)
        bounded(a)
        bounded(b)
        bounded(a)
        bounded(a, 1)
        assert refs[0]() is not None and refs[1]() is None and active == [0, 1, 1]
        retained = other(a)
        retain(bounded, b)
        assert all(ref() is None for ref in refs) and other(a) is retained
        bounded(b)
        assert active[-1] == 0
    print("memo self-check OK")


if __name__ == "__main__":
    _self_check()
