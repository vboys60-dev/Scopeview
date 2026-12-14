"""de-embedding Web API／RPC 自檢；不綁 localhost，合成檔只放暫存目錄。"""
from __future__ import annotations

import json
import logging
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scope_tool.analysis.deembed import deembed
from scope_tool.contracts import Waveform
from scope_tool.web.analysis_api import Analysis
from scope_tool.web.jobs import Jobs
from scope_tool.web.server import Server


def _self_check() -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'network.s2p'
        f = np.linspace(0, 500e6, 257)
        path.write_text('# Hz S RI R 50\n' + ''.join(
            f'{x:.17g} 0 0 .01 0 0 0 0 0\n' for x in f), encoding='utf-8')
        t = np.arange(4096) * 1e-9
        v = np.sin(2 * np.pi * 10e6 * t)
        csv = Path(directory) / 'source.csv'
        np.savetxt(csv, np.column_stack((t, v)), delimiter=',',
                   header='Time(s),CH1(V)', comments='', fmt='%.17g')
        a = Analysis()
        source = a.open_waveform(str(csv))['channels'][0]['name']
        args = dict(a=source, path=str(path), mode='deembed', bw=None,
                    remove_delay=False, max_boost_db=20.)
        # 真正 RPC 分派與 job 事件，只省略 Server 建構時的 socket 綁定。
        jobs = Jobs()
        srv = Server.__new__(Server)
        srv.analysis, srv.api, srv.jobs = a, None, jobs
        srv.methods = json.loads((Path(__file__).parent / 'static/api_contract.json').read_text())['methods']

        def rpc(params: dict) -> dict:
            seq = jobs.events.wait(0, 0)['seq']
            reply = srv.rpc('deembed', params)
            if not reply['ok']:
                return reply
            jid = reply['result']['job']
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                ev = jobs.events.wait(seq, .1)
                seq = ev['seq']
                for event in ev['events']:
                    if event.get('id') == jid:
                        return event
            raise AssertionError('deembed job 未完成')

        class Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                messages.append(record.getMessage())

        messages: list[str] = []
        logger, handler = logging.getLogger('scope_tool.web'), Capture()
        logger.addHandler(handler)
        try:
            r = rpc(args)
            assert r['ok'] and r['result']['name'] == 'F1', r
            assert r['result']['derived'] and r['result']['gen'] == a._gen
            assert r['result']['limited_bands_hz'], r
            expected, _ = deembed(t, v, path, 'deembed', max_boost_db=20.)
            assert np.max(abs(a._waves[-1].voltage - expected)) <= 1e-9
            assert any('F1' in m and 'Hz' in m and '500000000' in m for m in messages), messages
            # null BW 不傳給核心、null 上限明確關閉；兩模式與數值 BW 都逐點比較。
            for mode, bw, cap in [('deembed', None, None), ('embed', None, None),
                                  ('deembed', 100e6, 20.), ('embed', 100e6, 20.)]:
                p = dict(args, mode=mode, bw=bw, max_boost_db=cap, remove_delay=True)
                r = rpc(p)
                assert r['ok'], r
                opts = {} if bw is None else {'bw': bw}
                expected, _ = deembed(t, v, path, mode, remove_delay=True, max_boost_db=cap, **opts)
                assert np.max(abs(a._waves[-1].voltage - expected)) <= 1e-9
            # 配號與 Math 共用、跳過已有名稱且刪除後不重用。
            a._waves.append(Waveform('F6', t, v)); a._units['F6'] = 'V'
            assert a.math('反相', source, None, 0)['name'] == 'F7'
            assert rpc(args)['result']['name'] == 'F8'
            a.remove_channel('F8')
            assert rpc(args)['result']['name'] == 'F9'
            broken = Path(directory) / 'broken.s2p'
            broken.write_text('不是 S 參數\n', encoding='utf-8')
            r = rpc(dict(args, path=str(broken)))
            assert not r['ok'] and r['error']['code'] == 'SCOPE_ERROR' and r['error']['message'], r
            for key, value in [('bw', 0), ('bw', -1), ('bw', float('inf')),
                               ('bw', float('nan')), ('bw', True), ('mode', 'bad'),
                               ('max_boost_db', -1), ('max_boost_db', float('inf'))]:
                r = rpc(dict(args, **{key: value}))
                assert not r['ok'] and r['error']['code'] == 'BAD_REQUEST', r
            # 核心非等距／太短錯誤經 API 保留 ScopeError。
            original = a._waves[0]
            for time_axis, voltage in [(np.array([0., 1e-9, 3e-9]), v[:3]), (t[:1], v[:1])]:
                a._waves[0] = Waveform(source, time_axis, voltage)
                r = rpc(args)
                assert not r['ok'] and r['error']['code'] == 'SCOPE_ERROR', r
            a._waves[0] = original
            # 延遲長過紀錄 → 脈衝支撐拒絕，不只是 validate 的點數檢查。
            delayed = Path(directory) / 'delay.s2p'
            freq = np.linspace(0, 500e6, 8193)
            h = np.exp(-2j * np.pi * freq * 100e-9)
            delayed.write_text('# Hz S RI R 50\n' + ''.join(
                f'{x:.17g} 0 0 {z.real:.17g} {z.imag:.17g} 0 0 0 0\n' for x, z in zip(freq, h)))
            a._waves[0] = Waveform(source, t[:32], v[:32])
            r = rpc(dict(args, path=str(delayed), mode='embed'))
            assert not r['ok'] and '記錄太短' in r['error']['message'], r
            a._waves[0] = original
            count = len(a._waves)
            real = deembed

            def changed(*pos, **kw):
                result = real(*pos, **kw)
                a.close_waveform()
                return result

            with patch('scope_tool.web.analysis_api.derive_deembed', changed):
                r = rpc(args)
            assert not r['ok'] and r['error']['code'] == 'STALE' and not a._waves, r
            assert count > 0
        finally:
            logger.removeHandler(handler)
            jobs.close(lambda: None)
    print('deembed_web self-check OK（RPC job／核心差 ≤1e-9／錯誤／配號／STALE／觸限 log）')


if __name__ == '__main__':
    _self_check()
