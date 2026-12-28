from __future__ import annotations

"""HDR-DDR 合成波形、獨立真值及變異自檢；未經外部驗證。"""
import sys
from scope_tool.web import i3c_hdr
from scope_tool.web.i3c_synth import Bus
from scope_tool.web.i3c_vectors import run

# 手寫逐位真值：寫入 cmd 0x1210、data 0x1234，CRC5＝0x05。
TRUTH = '01' '0001001000010000' '11' '10' '0001001000110100' '00' '01' '1100' '00101'


def independent_parity(value: int) -> tuple[int, int]:
    digits = f'{value:016b}'
    return sum(map(int, digits[::2])) % 2, 1 ^ (sum(map(int, digits[1::2])) % 2)


def independent_crc(payloads: list[int], initial: int = 31, pres: list[int] | None = None) -> int:
    stream = ''.join((f'{pres[i]:02b}' if pres is not None else '') + f'{v:016b}'
                     for i, v in enumerate(payloads))
    dividend = (initial << len(stream)) ^ (int(stream or '0', 2) << 5)
    for bit in range(len(stream) + 4, 4, -1):
        if dividend & (1 << bit):
            dividend ^= 0x25 << (bit - 5)
    return dividend


def encoded(pre: int, value: int) -> str:
    p1, p0 = independent_parity(value)
    return f'{pre:02b}{value:016b}{p1}{p0}'


def inspect(words: list[tuple[int, int]], values: list[tuple[str, int]], reasons: list[str],
            bits: str | None = None, addr: int | None = 8, rw: int | None = 0) -> dict:
    r = run(Bus().hdr_ddr(words, bits=bits))
    f = next(x for x in r['frames'] if x['kind'] == 'hdr')
    assert (f['addr'], f['rw']) == (addr, rw), f
    assert [(x['kind'], x['value']) for x in f['fields']] == values, f
    assert f['reasons'] == reasons, f
    if 'hdr_parity' in reasons or 'hdr_crc' in reasons or ('hdr_preamble' in reasons and any(x['kind'] == 'hdr_crc' for x in f['fields'])):
        assert any(not x['ok'] for x in f['fields']), f
    return r


def vectors() -> None:
    cmd, data = 0x1210, 0x1234
    assert independent_parity(cmd) == (1, 1) and independent_parity(data) == (0, 0)
    assert independent_crc([cmd, data]) == 5
    words = [(1, cmd), (2, data)]
    fields = [('hdr_cmd', cmd), ('hdr_data', data), ('hdr_crc', 5)]
    bus = Bus().hdr_ddr(words)
    t_rise = bus.truth[-1][4]
    start = next(i for i, x in enumerate(bus.trans) if x[1:] == ('scl', 0) and x[0] > t_rise)
    level = [v for _, line, v in bus.trans[:start] if line == 'sda'][-1]
    emitted = ''
    for _, line, value in bus.trans[start:]:
        if line == 'sda':
            level = value
        else:
            emitted += str(level)
    assert emitted.startswith(TRUTH), emitted
    r = inspect(words, fields, [])
    f = r['frames'][1]
    sampled = ''.join(str(int(v)) for t, v in zip(r['bits_t'], r['bits_v']) if f['t0'] < t < f['t1'])
    assert sampled.startswith(TRUTH), (sampled, TRUTH)
    assert TRUTH == encoded(1, cmd) + encoded(2, data) + '01110000101'
    multi = [(1, cmd), (2, data), (3, 0xABCD)]
    vals = [('hdr_cmd', cmd), ('hdr_data', data), ('hdr_data', 0xABCD),
            ('hdr_crc', independent_crc([cmd, data, 0xABCD]))]
    inspect(multi, vals, [])
    read = 0x9210
    inspect([(1, read), (2, data)], [('hdr_cmd', read), ('hdr_data', data),
            ('hdr_crc', independent_crc([read, data]))], [], rw=1)
    inspect([(1, cmd), (3, data)], fields[:2], ['hdr_nack'])
    inspect([(1, cmd), (2, data), (2, 0xABCD)], vals[:3], [])
    raw = TRUTH + '00'
    flip = lambda s, i: s[:i] + str(1 - int(s[i])) + s[i + 1:]
    inspect(words, fields, ['hdr_parity'], bits=flip(raw, 19))
    inspect(words, fields[:2] + [('hdr_crc', 4)], ['hdr_crc'], bits=flip(raw, 50))
    inspect(words, fields, ['hdr_preamble'], bits=flip(raw, 42))
    inspect(words, [], ['hdr_preamble'], bits='10' + raw[2:], addr=None, rw=None)
    inspect(words, fields[:1], ['hdr_preamble'], bits=raw[:20] + '00' + raw[22:])
    inspect(words, fields[:1], ['truncated'], bits=raw[:27])
    for limit in (3, 4, 5):  # 開場 SDR 兩欄也計入全域上限；CRC 也不得超額。
        capped = run(Bus().hdr_ddr(multi), max_fields=limit)
        hdr = capped['frames'][-1]
        assert capped['truncated'] and capped['warnings'] and 'truncated' in hdr['reasons']
        assert sum(len(x['fields']) for x in capped['frames']) == limit
        assert [(x['kind'], x['value']) for x in hdr['fields']] == vals[:limit - 2]
        assert capped['t1'] == hdr['t1'] == hdr['fields'][-1]['t1']
        assert all(t <= capped['t1'] for t in capped['bits_t'])
    capped = run(Bus().hdr_ddr(words).hdr_ddr(words), max_fields=8)
    assert capped['truncated'] and sum(len(f['fields']) for f in capped['frames']) == 8
    assert [len(f['fields']) for f in capped['frames'] if f['kind'] == 'hdr'] == [3, 1]
    f = run(Bus().hdr(mode=1))['frames'][1]
    assert not f['fields'] and '未解碼' in f['label']


def address_cut() -> None:
    words = [(1, 0x1210), (2, 0x1234)] + [(3, 0x1234)] * 11
    targets = [(0x0123456789AB, 6, 0x44)]
    r = run(Bus().hdr_ddr(words).entdaa(targets), max_fields=9)
    assert r['truncated'] and not r['addresses'], (r['t1'], r['addresses'])
    # 截點之前已指派，截點之後才重設或觀察到另一個位址。
    b = Bus().entdaa(targets).hdr_ddr(words).ccc(6).start().header(9).stop()
    r = run(b, max_fields=14)
    assert r['truncated'] and [a['da'] for a in r['addresses']] == [8], r['addresses']
    a = r['addresses'][0]
    assert a['t_from'] <= r['t1'] and a['t_to'] is None and a['note'] is None
    b = Bus().start().header(9).stop().hdr_ddr(words).start().header(10).stop()
    r = run(b, max_fields=9)
    assert [a['da'] for a in r['addresses']] == [9], r['addresses']
    # RSTDAA 前後的同號觀察紀錄分屬不同區間，僅第一次在截點內。
    b = Bus().start().header(9).stop().ccc(6).hdr_ddr(words).start().header(9).stop()
    r = run(b, max_fields=9)
    assert len(r['addresses']) == 1 and r['addresses'][0]['note'] == 'RSTDAA', r['addresses']


def mutations() -> None:
    parity, crc, words = i3c_hdr.parity, i3c_hdr.crc5, i3c_hdr.words
    variants = [
        ('P0 未反相', 'parity', lambda v: (parity(v)[0], parity(v)[1] ^ 1)),
        ('CRC 初值為零', 'crc5', lambda values: independent_crc(values, initial=0)),
        ('CRC 含前導碼', 'crc5', lambda values: independent_crc(values, pres=[1] + [2] * (len(values) - 1))),
        ('僅取上升沿', 'words', lambda f, bits, max_fields: words(f, bits[1::2], max_fields)),
        ('忽略欄位上限', 'words', lambda f, bits, max_fields: words(f, bits)),
    ]
    for name, attr, replacement in variants:
        original = getattr(i3c_hdr, attr)
        setattr(i3c_hdr, attr, replacement)
        try:
            try:
                vectors()
            except AssertionError:
                print(f'變異 {name}：已偵測')
            else:
                raise AssertionError(f'未偵測變異：{name}')
        finally:
            setattr(i3c_hdr, attr, original)


if __name__ == '__main__':
    address_cut()
    vectors()
    if '--mutations' in sys.argv:
        mutations()
    print('web.i3c_hdr_check self-check OK')
