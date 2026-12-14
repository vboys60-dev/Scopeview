"""De-embed 真瀏覽器驗收；由主控執行 browser_check，原生選檔待真人驗證。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np


def deembed_page(c: Any, prep: str, directory: str) -> None:
    """用暫存合成檔走選檔對話框、錯誤處理、兩模式與 mock。"""
    root = Path(directory)
    model, broken, wave = (root / n for n in ('web_model.s2p', 'web_bad.s2p', 'web_source.csv'))
    model.write_text('# Hz S RI R 50\n0 0 0 .5 0 0 0 0 0\n250000000 0 0 .5 0 0 0 0 0\n500000000 0 0 .5 0 0 0 0 0\n', encoding='utf-8')
    broken.write_text('壞檔\n', encoding='utf-8')
    t = np.arange(4096) * 1e-9
    np.savetxt(wave, np.column_stack((t, np.sin(2 * np.pi * 10e6 * t))),
               delimiter=',', header='Time(s),CH1(V)', comments='', fmt='%.17g')

    def state(expr: str) -> Any:
        return c.js(f'(async()=>{{{prep}return {expr}}})()')

    def wait(expr: str) -> None:
        c.wait(f'(async()=>{{{prep}return {expr}}})()')

    def open_file(path: str) -> None:
        old = state('S.state.file?.gen')
        c.js(f'(async()=>{{{prep}S.command("file.open",{{path:{json.dumps(path)}}})}})()')
        wait(f'S.state.file?.gen !== {json.dumps(old)} && !!S.state.channels.length')

    def load(url: str) -> None:
        c.send('Page.navigate', url=url)
        c.wait("!!document.querySelector('[data-tab=analysis]')")
        c.wait("(()=>{const b=document.querySelector('[data-tab=analysis]');if(!b.classList.contains('tab--active'))b.click();return b.classList.contains('tab--active')})()")
        c.pump(1.5)

    def dialog() -> None:
        c.js("[...document.querySelectorAll('.analysis__toolbar > button')].find(e=>e.textContent==='分析 ▾').click()")
        c.js("[...document.querySelectorAll('.analysis__toolbar [role=menuitem]')].find(e=>e.textContent==='De-embed…').click()")
        c.wait("document.querySelector('dialog[open] .dlg__title')?.textContent==='De-embed'")
        assert c.js("document.querySelector('dialog[open]').textContent.includes('只用 S21，假設兩端匹配')")

    def field(name: str, value: Any, prop: str = 'value') -> None:
        c.js(f"document.querySelector('[data-deembed={name}]').{prop}={json.dumps(value)}")

    def apply() -> None:
        c.js("document.querySelector('dialog[open] .btn--primary').click()")

    original_path, original_url = state('S.state.file.path'), c.js('location.href')
    try:
        open_file(str(wave))
        source = state('S.state.channels[0].name')
        dialog()
        assert c.js("document.querySelector('[data-deembed=cap]').value==='20' && document.querySelector('[data-deembed=capped]').checked")
        # --browser 既有 pickPath 用 prompt，驗證路徑從 prompt 回填。
        c.js("[...document.querySelector('dialog[open] .dlg__body').querySelectorAll('button')].find(e=>e.textContent==='選擇 .s2p…').click()")
        c.wait("document.querySelectorAll('dialog[open]').length===2")
        c.js(f"(()=>{{const d=[...document.querySelectorAll('dialog[open]')].at(-1);d.querySelector('input').value={json.dumps(str(model))};d.querySelector('.btn--primary').click()}})()")
        c.wait("document.querySelectorAll('dialog[open]').length===1")
        assert c.js(f"document.querySelector('[data-deembed=path]').value==={json.dumps(str(model))}")
        field('bw', '0'); apply()
        assert c.js("document.querySelector('dialog[open] .dlg__msg').textContent.includes('帶寬')")
        field('bw', ''); field('mode', 'embed'); field('remove_delay', True, 'checked')
        field('capped', False, 'checked')
        c.js("document.querySelector('[data-deembed=capped]').dispatchEvent(new Event('change'))")
        assert c.js("document.querySelector('[data-deembed=cap]').disabled")
        apply(); wait("S.state.channels.some(x=>x.name==='F1')")
        assert state("S.state.channels.find(x=>x.name==='F1').scale > 0")
        assert state("S.state.channels.find(x=>x.name==='F1').derived")
        assert state(f"Math.abs(S.state.channels.find(x=>x.name==='F1').vmax / S.state.channels.find(x=>x.name==={json.dumps(source)}).vmax - .5)<1e-9")
        dialog(); field('a', source); field('path', str(model)); apply()
        wait("S.state.channels.some(x=>x.name==='F2')")
        assert state("S.state.channels.filter(x=>x.derived).length===2")
        before = state('S.state.channels.length')
        dialog(); field('path', str(broken)); apply()
        c.wait("document.querySelector('dialog[open] .dlg__title')?.textContent==='De-embed 運算失敗'")
        assert c.js("document.querySelector('dialog[open]').textContent.includes('S2P')")
        c.js("document.querySelector('dialog[open] .dlg__actions button').click()")
        assert state(f'S.state.channels.length === {before}')
        # 同一入口在 ?mock=1 可用；模擬模型的說明需顯示。
        mock_url = original_url + ('&' if '?' in original_url else '?') + 'mock=1'
        load(mock_url)
        open_file('/mock/source.h5')
        dialog(); field('path', '/mock/model.s2p'); apply()
        wait("S.state.channels.some(x=>x.name==='F1')")
        c.wait("document.querySelector('.toast-host')?.textContent.includes('固定 S21=0.5')")
    finally:
        load(original_url)
        open_file(original_path)


if __name__ == '__main__':
    assert callable(deembed_page)
    print('browser_deembed_checks self-check OK（僅載入；瀏覽器由 browser_check 執行）')
