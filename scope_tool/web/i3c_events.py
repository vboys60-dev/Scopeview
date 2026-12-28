from __future__ import annotations

"""合併兩線邊沿與保留整個 SCL 低期間；不推測缺失的轉換。"""
from collections.abc import Iterator
import numpy as np
from scope_tool.web.logic import Edges

# SDA 早於 SCL 下降緣在此之內視為同時、排在下降之後（tCAS≥38.4 ns）。
# ponytail: 取樣間隔 >2 ns 時同一區間內先後仍是猜測，需要時改 max(2ns, 2×dt) 由 prepare 傳入。
SKEW = 2e-9


def _interrupted(i: int, lines: np.ndarray, vals: np.ndarray, sync: np.ndarray) -> bool:
    """HDR 資料也可能像 Sr；位址八位尚未收完又遇 S／P 時，不將它拆為新交易。"""
    high, bits = True, 0
    while i < len(lines) and not sync[i] and vals[i] >= 0 and bits < 8:
        if lines[i] == 0:
            high = vals[i] == 1
            bits += int(high)
        elif high:
            return True
        i += 1
    return False


def events(scl: Edges, sda: Edges, end: float) -> Iterator[tuple]:
    """產生 bit／start／stop／low／gap／pattern／ambiguous 事件。"""
    times = np.r_[scl.time, sda.time]
    lines = np.r_[np.zeros(len(scl.time), dtype=np.int8), np.ones(len(sda.time), dtype=np.int8)]
    vals, sync = np.r_[scl.value, sda.value], np.r_[scl.resync, sda.resync]
    key = times.copy()
    fall = scl.time[(scl.value == 0) & ~scl.resync]
    j = np.searchsorted(fall, sda.time)
    nxt = fall[np.minimum(j, len(fall) - 1)] if len(fall) else sda.time
    early = (j < len(fall)) & (nxt - sda.time <= SKEW)
    key[len(scl.time):][early] = nxt[early]
    order = np.argsort(key, kind='stable')
    order = order[times[order] <= end]
    times, lines, vals, sync = times[order], lines[order], vals[order], sync[order]
    c = d = -1
    k = n = 0
    low_start = end
    setup = False
    i = 0
    while i < len(times):
        tm, line, val, rs = float(times[i]), int(lines[i]), int(vals[i]), bool(sync[i])
        if i + 1 < len(times) and times[i + 1] == tm and lines[i + 1] != line:
            if not rs and not sync[i + 1]:
                yield ('ambiguous', tm)
        i += 1
        if val < 0 or rs:
            if val < 0:
                yield ('gap', tm)
            if line == 0:
                c = val
            else:
                d = val
            k = n = 0
            if c == 0:
                low_start, setup = tm, d == 1
            continue
        if line == 0:
            c = val
            if c == 0:
                yield ('low', tm)
                low_start, k, n, setup = tm, 0, 0, d == 1
            elif d >= 0:
                if k >= 2:
                    tail = []
                    j = i
                    while j < len(times) and lines[j] == 1 and not sync[j] and vals[j] >= 0:
                        tail.append((float(times[j]), int(vals[j])))
                        j += 1
                        if tail[-1][1] == 1:
                            break
                    stop = next((t for t, v in tail if v == 1), None)
                    sr = any(v == 0 for _, v in tail)
                    if sr and stop is None and not _interrupted(j, lines, vals, sync):
                        # 保留下降緣交給下一輪發出 start，樣式也截止於同一時間。
                        j = i
                        tail.clear()
                    finish = stop if stop is not None else (float(times[j]) if j < len(times) else end)
                    yield ('pattern', low_start, finish, k, n, d, sr, stop is not None, False)
                    if tail:
                        d = tail[-1][1]
                    i = j
                else:
                    yield ('bit', tm, d)
                k = n = 0
        else:
            old, d = d, val
            if c == 0:
                yield ('activity', tm)
                if not setup and d == 1:
                    setup = True
                elif setup:
                    n += 1
                    k += d == 0
            elif c == 1 and old >= 0:
                yield ('start' if d == 0 else 'stop', tm)
    if c == 0 and k >= 2:
        yield ('pattern', low_start, end, k, n, d, False, False, True)


if __name__ == '__main__':
    e = Edges(np.array([0., 1., 2.]), np.array([1, 0, 1]),
              np.array([True, False, False]), [], 1, 0, False)
    a = list(events(e, e, 3.))
    assert any(x[0] == 'ambiguous' for x in a)
    def ed(t, v): return Edges(np.array(t), np.array(v, dtype=np.int8), np.array([True]+[False]*(len(t)-1)), [], 1, 0, False)
    scl = ed([0,100e-9,200e-9],[1,0,1])
    assert list(events(scl, ed([0,50e-9,99.94e-9],[1,0,1]), 3e-7)) == [('start',50e-9),('low',100e-9),('activity',99.94e-9),('bit',200e-9,1)]
    assert [x[0] for x in events(scl, ed([0,50e-9,97e-9],[1,0,1]), 3e-7)] == ['start','stop','low','bit']
    print('web.i3c_events self-check OK')
