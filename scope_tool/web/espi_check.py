from __future__ import annotations

"""eSPI 真值、邊界、整合及變異檢查。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import sys
import types
import numpy as np
from scope_tool.web import espi_decode as dec
from scope_tool.web.espi_table import crc8, command
from scope_tool.web.espi_synth import bus, edges, fixture
from scope_tool.web.logic import Edges, prepare, to_edges
from scope_tool.web.spi_check import repeat


def check(module: types.ModuleType = dec) -> None:
    cases = [([0x25], [8,15,3], 0), ([0x21,0,4], [8,1,2,3,4,15,3], 0),
             ([0x22,0,4,1,2,3,4], [8,15,3], 0), ([4,0,2,0x55], [8,15,3], 0),
             ([4,3,1,2,3,4,5,6,7,8], [8,15,3], 0), ([0x25], [8,15,3], 2),
             ([0x25], [1,15,3], 0), ([0x25], [0xff], 0),
             ([0x4b,0,0,0x10,0], [8,1,2,3,4,15,3], 0), ([0x40,3,0xfd], [1,15,3], 0)]
    for cmd, response, waits in cases:
        b = bus(cmd, response, waits)
        r = module.run(edges(b), t1=b['end'])
        f = r['frames'][0]
        assert f['fields'][0]['value'] == cmd[0]
        assert len([x for x in f['fields'] if x['kind'] == 'wait']) == waits
        assert ('defer' in f['reasons']) == (response[0] == 1)
        assert ('no_response' in f['reasons']) == (response[0] == 0xff)
        assert not set(f['reasons']) & {'crc_cmd', 'crc_resp', 'incomplete'}
        if response[0] != 0xff:
            assert [x['value'] for x in f['fields'] if x['kind'] == 'status'] == [15,3]
        assert np.all(np.diff(r['bits_t']) > 0)
        assert all(f['t0'] <= x['t0'] <= x['t1'] <= f['t1'] for x in f['fields'])
    b = bus([0x40, 3, 0xfd], [8, 0, 15, 3], 1)
    f = module.run(edges(b), t1=b['end'])['frames'][0]
    assert [(x['kind'], x['value']) for x in f['fields'][-5:]] == [('resp', 8), ('data', 0), ('status', 15), ('status', 3), ('crc', 0x7a)]
    b = bus([0x25], [8,15,3])
    combined = dict(b, trans=b['trans'] + [(t+b['end']+3e-6, k, v) for t,k,v in b['trans']], end=2*b['end']+3e-6)
    e = edges(combined)
    e['cs'] = e['cs']._replace(value=e['cs'].value.copy())
    e['cs'].value[0] = 0
    r = module.run(e, t1=combined['end'])
    assert 'truncated' in r['frames'][0]['reasons'] and r['truncated']
    f = r['frames'][1]
    assert 'incomplete' not in f['reasons']
    assert [x['value'] for x in f['fields'] if x['kind'] == 'status'] == [15,3]
    assert any(x['kind'] == 'crc' for x in f['fields'])
    for lane, expected, cutoff in [('io0', 'crc_cmd', 11e-6), ('io1', 'crc_resp', 50e-6)]:
        b = bus([0x25], [8,15,3])
        e = edges(b)
        v = e[lane].value.copy()
        ix = int(np.searchsorted(e[lane].time, cutoff))
        if ix >= len(v):
            ix = len(v)-1
        v[ix:] = 1-v[ix:]
        e[lane] = e[lane]._replace(value=v)
        assert expected in module.run(e, t1=b['end'])['frames'][0]['reasons']
    b = bus([0xff,0xff], [], reset=True)
    assert module.run(edges(b), t1=b['end'])['frames'][0]['kind'] == 'reset'
    b = bus([0x30], [8,15,3])
    assert 'unknown_opcode' in module.run(edges(b), t1=b['end'])['frames'][0]['reasons']
    b = bus([0x25], [8,15,3])
    assert module.run(edges(b), t1=b['end'], max_fields=1)['truncated']
    assert module.run(edges(b), t1=12e-6)['truncated']


def unknown_checks(module: types.ModuleType = dec) -> None:
    b = bus([0x25], [8,15,3])
    combined = dict(b, trans=b['trans'] + [(t+b['end']+3e-6, k, v) for t,k,v in b['trans']], end=2*b['end']+3e-6)
    for fault in ('clk_nan', 'clk_value', 'clk_unknown', 'cs_nan', 'cs_resync'):
        e = edges(combined)
        lane = 'clk' if fault.startswith('clk') else 'cs'
        cutoff, resume = 5e-6, 7e-6
        if fault.endswith('nan'):
            t = np.arange(0, combined['end'], 1e-8)
            ix = np.searchsorted(e[lane].time, t, side='right') - 1
            v = e[lane].value[ix].astype(float)
            v[(t >= cutoff) & (t < resume)] = np.nan
            e[lane] = to_edges(t, v, .3, .7)
            assert any(e[lane].value < 0) and e[lane].unknown
        elif fault == 'cs_resync':
            cs = e['cs']; i = np.searchsorted(cs.time, resume)
            e['cs'] = cs._replace(time=np.insert(cs.time, i, resume), value=np.insert(cs.value, i, 0),
                                    resync=np.insert(cs.resync, i, True))
            cutoff = resume
        elif fault == 'clk_value':
            clk = e['clk']; i = np.searchsorted(clk.time, cutoff)
            e['clk'] = clk._replace(time=np.insert(clk.time, i, cutoff), value=np.insert(clk.value, i, -1),
                                      resync=np.insert(clk.resync, i, False))
        else:
            e['clk'] = e['clk']._replace(unknown=[(cutoff, resume)])
        r = module.run(e, t1=combined['end'])
        f = r['frames'][0]
        assert r['truncated'] and 'truncated' in f['reasons'], (fault, f)
        assert f['t1'] <= cutoff + 1e-8
        assert all(x['t1'] < cutoff + 1e-8 for x in f['fields'])
        assert not any(x['kind'] in ('resp', 'status') for x in f['fields'])
        assert all('truncated' in x['reasons'] for x in r['frames'][:-1]), fault
        good = r['frames'][-1]
        assert good['status'] == 'ok' and good['fields'][0]['value'] == 0x25, (fault, good)
        assert [x['value'] for x in good['fields'] if x['kind'] == 'status'] == [15,3]


def integration() -> None:
    from scope_tool.web.analysis_api import Analysis
    with TemporaryDirectory() as d:
        p = Path(d) / 'espi.csv'
        f = fixture(p)
        api = Analysis()
        api.open_waveform(str(p))
        summary = api.decode('espi', f['channels'], dict.fromkeys(f['channels']), f['options'])
        assert summary['ok'], summary
        frames = api.decode_frames(summary['decode_id'])['frames']
        assert 1 < len(frames) < 2000 and {'cmd'} <= {x['kind'] for x in frames}


def performance() -> None:
    t = np.arange(10_000_000, dtype=float) / 1e7
    v = np.tile(np.r_[np.zeros(5000), np.ones(5000)], 1000)
    waves = {k:v for k in ('cs','clk','io0','io1')}
    start = perf_counter()
    e, _, end, error = prepare(t, waves, {k:(.3,.7) for k in waves}, require_edges=False)
    assert not error
    dec.run(e, t1=end)
    elapsed = perf_counter()-start
    print(f'10M 點×4：{elapsed:.3f} 秒')
    assert elapsed <= 15


def many_transactions() -> None:
    b = bus([0x25], [8,15,3])
    e = repeat(edges(b), 32_000, b['end'])
    # 只留前 8 個時脈的 io（opcode），讓耗時集中在交易切割。
    e['clk'] = e['clk']._replace(value=np.where(np.arange(len(e['clk'].time)) % (len(e['clk'].time)//32_000) > 16,
                                                0, e['clk'].value).astype(np.int8))
    start = perf_counter()
    r = dec.run(e)
    elapsed = perf_counter() - start
    print(f'32k 筆交易：{elapsed:.3f} 秒')
    assert elapsed < 3  # 舊版逐筆遮罩約 5 秒以上
    assert len(r['frames']) == 32_000
    assert all(f['fields'][0]['value'] == 0x25 and len(f['fields']) == 1 for f in r['frames'])


def boundary_checks() -> None:
    def edge(times: list, vals: list, unknown: list = []) -> Edges:
        return Edges(np.array(times, dtype=float), np.array(vals, dtype=np.int8),
                     np.arange(len(times)) == 0, unknown, 32, 0, False)
    clk = list(range(25)), [0] + [1, 0]*12  # 上升緣在奇數秒
    io = dict(io0=edge([0, 7, 11], [0, 1, 0]), io1=edge([0], [0]))  # opcode 0x30（未知），其餘位元成為 data
    def decode(cs: Edges, t1: float, lost: int | None = None) -> dict:
        vals = list(clk[1])
        if lost is not None:
            vals[lost] = -1
        return dec.run(dict(io, cs=cs, clk=edge(clk[0], vals)), t1=t1)['frames'][0]
    closed = edge([0, 3, 19], [1, 0, 1])
    for cs, t1, nbits, cut in [(closed, 24, [8], False), (edge([0, 3], [1, 0]), 19, [8, 1], True),
                               (edge([0, 3, 19, 23], [1, 0, -1, 1], [(19, 23)]), 24, [8], True)]:
        f = decode(cs, t1)
        assert [x['nbits'] for x in f['fields']] == nbits and f['fields'][0]['t0'] == 3
        assert ('truncated' in f['reasons']) == cut
    f = decode(closed, 24, lost=19)  # 缺樣恰在交易終點：不算本筆
    assert 'truncated' not in f['reasons'] and f['t1'] == 19
    f = decode(closed, 24, lost=3)  # 缺樣恰在交易起點：整筆不可解
    assert 'truncated' in f['reasons'] and not f['fields'] and f['t1'] == 3


def mutations() -> None:
    source = Path(dec.__file__).read_text(encoding='utf-8')
    for old, new in [("not halt", "not truncated"), ("pos += 2", "pos += 1"), ("clk.value == 1", "clk.value == 0"),
                     ("response[-3] | response[-2] << 8", "response[-2] | response[-3] << 8"),
                     ("crc8(response[:-1])", "crc8([15, 15] + response[:-1])"),
                     ("if gaps:", "if False:"), ("value < 0))", "False))"),
                     ("bool(resync)", "False"), ("if resync and start is not None:", "if False:")]:
        assert old in source
        mutant = types.ModuleType('mutant')
        exec(compile(source.replace(old, new), str(dec.__file__), 'exec'), mutant.__dict__)
        try:
            if old == 'clk.value == 1':
                b = bus([0x25], [8,15,3])
                e = edges(b)
                for lane in ('io0', 'io1'):
                    times = e[lane].time.copy()
                    times[1:] -= .3e-6
                    e[lane] = e[lane]._replace(time=times)
                assert mutant.run(e, t1=b['end'])['frames'][0]['fields'][0]['value'] == 0x25
            elif old.startswith('response[-3]'):
                b = bus([0x25], [8,0,0x40])
                assert 'reserved_bit' in mutant.run(edges(b), t1=b['end'])['frames'][0]['reasons']
            else:
                check(mutant)
                unknown_checks(mutant)
        except AssertionError:
            continue
        raise AssertionError(f'變異未被偵測：{old}')
    assert crc8(b'123456789') == 0xf4
    def wrong_crc(data: bytes) -> int:
        c = 0xff
        for b in data:
            c ^= b
            for _ in range(8):
                c = ((c << 1) ^ (7 if c & 128 else 0)) & 255
        return c
    assert wrong_crc(b'123456789') != 0xf4


if __name__ == '__main__':
    assert [crc8(x) for x in (b'123456789', bytes.fromhex('25'), bytes.fromhex('21 00 04'), bytes.fromhex('08 0F 03'))] == [0xf4,0xfb,0x34,0x9b]
    assert command([0x42])[0] == '' and command([0x40])[1] == 4
    check()
    unknown_checks()
    integration()
    performance()
    boundary_checks()
    many_transactions()
    if '--mutations' in sys.argv:
        mutations()
    print('web.espi_check self-check OK')
