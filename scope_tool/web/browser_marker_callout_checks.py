"""P1／P2：真 canvas 像素、提示、換檔保存與啟動設定；不開 pywebview、不連儀器。"""
from __future__ import annotations

import contextlib
import errno
import io
import json
import socket
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scope_tool.web.browser_check import Cdp


def app_checks() -> None:
    """以暫存家目錄與假的 webview 驗 main；不得觸及真實設定或 profile。"""
    from scope_tool.web import app
    calls: dict = {}

    class Event:
        def __iadd__(self, fn: object) -> Event:
            return self

    window = SimpleNamespace(events=SimpleNamespace(closing=Event()))
    api = SimpleNamespace(_attach_window=lambda w: None, _shutdown=lambda: None)
    fake = SimpleNamespace(settings={}, create_window=lambda *a, **kw: window,
                           start=lambda **kw: calls.update(kw))
    # 模擬作業系統的 EADDRINUSE；自檢不需本機 socket 權限。
    fallback = SimpleNamespace(port=54321, url='http://127.0.0.1:54321/?k=test',
                               start=lambda: None, stop=lambda: None)
    with tempfile.TemporaryDirectory() as directory:
        def fake_server(*a, port: int, **kw) -> SimpleNamespace:
            if port:
                raise OSError(errno.EACCES, '保留埠')
            return SimpleNamespace(url=fallback.url)

        for listening, side, ports in [(True, fake_server, [0]), (False, fake_server, [app.FIXED_PORT, 0])]:
            with patch.object(app, '_listening', return_value=listening), patch.object(app, 'Server', side_effect=side) as server:
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    srv = app._server(api, None, app.Jobs())
                assert 'marks_ephemeral=1' in srv.url and '本次標記不會保留' in err.getvalue()
                assert [call.kwargs['port'] for call in server.call_args_list] == ports
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            probe.listen()
            assert app._listening(probe.getsockname()[1])
        with patch.object(app, 'Api', return_value=api), patch.object(app, '_analysis', return_value=None), \
                patch.object(app.Path, 'home', return_value=Path(directory)), patch.dict('sys.modules', webview=fake), \
                patch.object(app, '_listening', return_value=False), patch.object(app, 'Server', return_value=fallback) as server:
            app.main([])
            assert server.call_args.kwargs['port'] == app.FIXED_PORT
        assert calls == {'private_mode': False, 'storage_path': str(Path(directory) / '.scope_tool_webview')}, calls
        assert Path(calls['storage_path']).is_dir()


def callout_pixels(c: Cdp) -> None:
    """實際繪圖層：DPR 1／2、1／4 格，每格四角與四邊，驗框內像素與引線。"""
    for dpr in (1, 2):
        c.send('Emulation.setDeviceMetricsOverride', width=1400, height=900, deviceScaleFactor=dpr, mobile=False)
        result = c.js("""(async()=>{
          const {createStore}=await import('/js/analysis/store.js'),{createMarkerLayer,markerCallout}=await import('/js/analysis/marker_layer.js');
          const {withGrids}=await import('/js/analysis/grids.js');
          const cv=document.createElement('canvas'),d=devicePixelRatio;cv.width=800*d;cv.height=640*d;
          const g=cv.getContext('2d');g.scale(d,d);g.font='12.5px sans-serif';const store=createStore();
          const channels=Array.from({length:4},(_,i)=>({name:'CH'+i,visible:true,unit:'A',color:'#ffcc00',scale:1,position:0,t0:0,t1:1,time_offset:0}));
          store.set({file:{gen:1},channels,view:{t0:0,t1:1}});
          let rect,frames=0;const layer=createMarkerLayer(cv,{store,bridge:{call:async(n,p)=>({available:true,position:{x1:p.x1,y1:1}})}},()=>rect,new Map(),()=>{});
          const {markerModel}=await import('/js/analysis/markers.js'),model=markerModel({store});
          try {for(const n of [1,4])for(const fx of [0,.5,1])for(const fy of [0,.5,1]){
            store.set({channels:channels.map(ch=>({...ch,position:4-fy*10}))});
            rect=withGrids({l:84,t:8,w:700,h:620},{n,assign:{}},store.get().channels);
            store.set({markerTable:channels.slice(0,n).map((ch,i)=>({id:'M'+(i+2),ch:ch.name,t_src:fx,link:false,note:'很長的完整註記'.repeat(40)}))});
            await model.refresh();g.clearRect(0,0,800,640);const boxes=[],stroke=g.strokeRect;
            g.strokeRect=function(x,y,w,h){boxes.push({x,y,w,h});stroke.call(this,x,y,w,h)};
            try{layer.draw(g)}finally{g.strokeRect=stroke}
            if(boxes.length!==n)throw Error('框數不符 '+boxes.length+'/'+n);
            for(let i=0;i<n;i++){
              const b=boxes[i],row=rect.of(channels[i].name);
              if(b.x<row.l||b.y<row.t||b.x+b.w>row.l+row.w||b.y+b.h>row.t+row.h)throw Error('框超出格');
              const rgba=Array.from(g.getImageData(Math.floor((b.x+3)*d),Math.floor((b.y+3)*d),1,1).data);
              if(rgba.join(',')!=='24,32,43,255')throw Error('框內像素不符 '+rgba);
              const p={x:row.l+row.w*fx,y:row.t+row.h*fy,note:'很長的完整註記'.repeat(40),value:1,channel:channels[i]},b2=markerCallout(p,row,t=>g.measureText(t).width);
              const x=(p.x+b2.endX)/2,y=(p.y+b2.endY)/2;
              const ink=g.getImageData(Math.floor(x*d)-1,Math.floor(y*d)-1,3,3).data;
              if(!Array.from(ink).some((v,j)=>j%4===3&&v>0))throw Error('缺少引線像素');
            }frames++;
          }return frames;}finally{store.set({file:null,channels:[]});layer.dispose()}
        })()""")
        assert result == 18, result


def marker_callouts(c: Cdp, prep: str, directory: str) -> None:
    """接入 browser_check；以暫存波形驗主圖提示／報告 PNG 與真正開檔還原。"""
    app_checks()
    size = c.js('({w:innerWidth,h:innerHeight,dpr:devicePixelRatio})')
    original = c.js('(async()=>{' + prep + 'return {path:S.state.file.path,grids:S.state.grids}})()')
    source = Path(directory) / 'ui_marks_20261214_000001.csv'
    other = Path(directory) / 'ui_marks_20261214_000002.csv'
    contents = 'Time(s),CH1(V)\n' + ''.join(f'{i/100},0.003\n' for i in range(101))
    source.write_text(contents, encoding='utf-8')
    other.write_text(contents, encoding='utf-8')

    def state(code: str):
        return c.js('(async()=>{' + prep + code + '})()')

    def open_file(path: str) -> None:
        gen = state('return S.state.file?.gen??null')
        state(f"S.command('file.open',{{path:{json.dumps(path)}}})")
        c.wait('(async()=>{' + prep + f'return S.state.file?.gen!=={json.dumps(gen)}&&!S.state.opening' + '})()', 30)
        c.wait("document.querySelector('.analysis__main canvas').dataset.pending!=='1'", 30)

    try:
        callout_pixels(c)
        c.send('Emulation.setDeviceMetricsOverride', width=1400, height=900, deviceScaleFactor=1, mobile=False)
        state("S.command('tab.select','analysis');S.command('fft.visible',false);S.set({grids:{n:1,assign:{}}})")
        open_file(str(source))
        state("S.command('marker.add',{ch:'CHAN1',t:.5});S.command('marker.note',{id:'M2',note:'完整註記'.repeat(30)})")
        c.wait('(async()=>{' + prep + "const {markerModel}=await import('/js/analysis/markers.js');return markerModel({store:S}).rows()[0]?.value===.003})()")
        before = state('return S.state.markerTable')
        point = state("""const {markerModel}=await import('/js/analysis/markers.js'),{markerPoints}=await import('/js/analysis/marker_layer.js');
          const cv=document.querySelector('.analysis__main canvas'),r=cv.getBoundingClientRect(),p=markerPoints(markerModel({store:S}),S.state,cv.gridRect())[0];
          return {x:r.left+p.x,y:r.top+p.y};""")
        c.mouse('mouseMoved', point['x'], point['y'])
        assert c.js("document.querySelector('.analysis__main canvas').title") == '完整註記' * 30
        # 把手提示由 gestures 先寫，mainplot 不可洗掉。
        handle = state("""const {channelHandles}=await import('/js/analysis/handles.js');const cv=document.querySelector('.analysis__main canvas'),r=cv.getBoundingClientRect(),h=channelHandles(S.state.channels,cv.gridRect())[0];return {x:r.left+h.x+h.w/2,y:r.top+h.y+h.h/2,title:h.title};""")
        c.mouse('mouseMoved', handle['x'], handle['y'])
        assert c.js("document.querySelector('.analysis__main canvas').title") == handle['title']
        c.mouse('mouseMoved', 1, 1)
        assert c.js("document.querySelector('.analysis__main canvas').title") == ''
        report = state("""const {collectReport,buildReport}=await import('/js/analysis/report.js'),fmt=await import('/js/fmt.js');
          const cv=document.querySelector('.analysis__main canvas'),g=cv.getContext('2d'),boxes=[],stroke=g.strokeRect;
          g.strokeRect=function(x,y,w,h){boxes.push({x,y,w,h});return stroke.call(this,x,y,w,h)};
          try{S.updateChannel('CHAN1',{color:'#ffcc00'});const r=await collectReport({store:S,fmt},document.querySelector('.analysis'),{title:'標記驗收',dut:'',note:'',invert:false});
            const img=new Image();img.src=r.sections[0].img;await img.decode();const copy=document.createElement('canvas');copy.width=img.width;copy.height=img.height;copy.getContext('2d').drawImage(img,0,0);
            const b=boxes.at(-1),d=cv.width/cv.clientWidth,rgba=Array.from(copy.getContext('2d').getImageData(Math.floor((b.x+3)*d),Math.floor((b.y+3)*d),1,1).data);
            return {rgba,html:buildReport(r).includes(r.sections[0].img),boxes:boxes.length};
          }finally{g.strokeRect=stroke}""")
        assert report['boxes'] > 0 and report['html'] and report['rgba'] == [24, 32, 43, 255], report
        open_file(str(other))
        assert state('return S.state.markerTable') == []
        open_file(str(source))
        c.wait('(async()=>{' + prep + "const {markerModel}=await import('/js/analysis/markers.js');return markerModel({store:S}).rows()[0]?.value===.003})()")
        assert state('return S.state.markerTable') == before
        # 換頁重建前端模型（同一暫存 profile），不涉及 pywebview。
        c.send('Page.reload')
        c.wait("!!document.querySelector('.analysis__main canvas')")
        state("S.command('tab.select','analysis')")
        open_file(str(source))
        assert state('return S.state.markerTable') == before
        # 隨機埠退回時的畫面提示（查詢旗標由 app._server 產生）。
        c.send('Page.navigate', url=state("return location.href+'&marks_ephemeral=1'"))
        c.wait("document.querySelector('[data-marks-warning]')?.textContent.includes('本次標記不會保留')")
    finally:
        c.send('Emulation.setDeviceMetricsOverride', width=size['w'], height=size['h'], deviceScaleFactor=size['dpr'], mobile=False)
        state("S.command('tab.select','analysis')")
        open_file(original['path'])
        state('S.set({grids:' + json.dumps(original['grids']) + '})')
        c.js("document.querySelector('[data-marks-warning]')?.remove();history.replaceState(null,'',location.href.replace('&marks_ephemeral=1',''))")


if __name__ == '__main__':
    app_checks()
    print('browser_marker_callout_checks self-check OK（啟動設定；像素與保存由 browser_check 執行）')
