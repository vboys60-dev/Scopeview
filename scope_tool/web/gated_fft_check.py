"""Gated FFT 離線自檢；實機檔不存在時略過比對。"""
from __future__ import annotations

from pathlib import Path
import numpy as np
from scope_tool.contracts import Waveform
from scope_tool.web.analysis_api import Analysis
from scope_tool.web.fft_rbw import video_smooth
from scope_tool.storage.reader import read_waveform_file


def check() -> None:
    n, dt = 216000, 1e-10
    t = np.arange(n) * dt
    a = Analysis()
    a._gen, a._waves, a._units = 1, [Waveform('CH', t, np.sin(2 * np.pi * 1e8 * t))], {'CH': 'V'}
    kw = dict(source='CH', range=None, dx={}, window='Hanning', unit='dBm', r_ohm=50., peak_count=5, peak_level=-100., peak_sort='Decreasing Magnitude')
    r = a.fft(**kw)
    assert r['n'] == n and r['effective_n'] != n and r['rbw'] == r['enbw'] and abs(r['rbw'] - 69444.44) < 1
    raw = a._spec['mag'].copy()
    smooth = a.fft(**kw, vbw=10000.)
    expected, applied = video_smooth(raw, r['enbw'], 10000., r['df'])
    assert applied == smooth['vbw'] and np.allclose(a._spec['mag'], expected)
    w = a.fft(**kw, rbw=1e6)
    assert w['segments'] > 1 and w['rbw'] == w['enbw']
    phase = a.fft(**{**kw, 'unit': 'Phase'})
    assert phase['unit'] == '°' and phase['peaks'] == [] and phase['rbw'] == phase['enbw']
    path = Path('H5參考波形/gatedfft_m1.h5')
    if path.exists():
        wave = read_waveform_file(path)[0]
        a._waves, a._units = [wave], {wave.channel: 'V'}
        r = a.fft(**{**kw, 'source': wave.channel, 'range': [0., 21.6e-6], 'peak_count': 100, 'peak_level': -100.})
        for freq, db in [(2.5504e9, -22.604), (2.5512e9, -36.443), (2.5493e9, -41.794), (2.5496e9, -41.869), (2.5489e9, -43.047)]:
            peak = min(r['peaks'], key=lambda p: abs(p['x'] - freq))
            assert abs(peak['x'] - freq) < 1e5 and abs(peak['y'] - db) <= .01, (freq, peak)
        print('實機檔離線比對 OK')
    else:
        print('實機檔不存在，略過離線比對')


if __name__ == '__main__':
    check()
    print('gated_fft_check self-check OK')
