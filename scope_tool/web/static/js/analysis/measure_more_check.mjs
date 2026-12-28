import assert from 'node:assert/strict';
import { dualResult } from '../mock_measure2.js';
import { singleResult } from '../mock_measure.js';
import { CATALOG } from '../mock_catalog.js';
import { fmt } from '../fmt.js';
const names = ['Vmid','上升邊緣計數','下降邊緣計數','+脈衝計數','-脈衝計數'];
const t = Float64Array.from({length:401}, (_, i) => i);
const v = Float64Array.from(t, (_, i) => i % 40 >= 20 ? 2 : 0);
const meas = { Vmin: a => Math.min(...a), Vmax: a => Math.max(...a) };
for (const pct of [[10,50,90], [20,50,80]]) for (const [i,name] of names.entries()) {
  const item = CATALOG.measurements.find(m => m.name === name);
  assert.ok(item && item.unit === (i ? '' : '{u}'));
  for (const all_edges of [true, false]) {
    const r = singleResult({name, all_edges}, t, v, pct, {}, meas, 0);
    assert.equal(r.stats.current, [1,10,10,10,9][i]);
    assert.equal(r.stats.count, 1);
  }
  assert.match(singleResult({name}, t, new Float64Array(t.length), pct, {}, meas, 0).reason, /TOP_EQ_BASE/);
}
const data = { A:{t,v}, B:{t,v:Float64Array.from(v, (_, i) => v[(i+v.length-3)%v.length])} };
const entry = {name:'Delta Time', channel:'A', channel2:'B', rising:true, rising2:true, edge_num:2, edge_num2:2};
const delta = (e=entry, range=null, dx={}) => dualResult(e, data, range, dx, [10,50,90], {});
assert.equal(delta().stats.current, 3);
assert.ok(Math.abs(delta({...entry,edge_level:'lower',edge_level2:'upper'}).stats.current-3.8)<1e-10);
assert.equal(delta(entry,null,{B:-5}).stats.current,-2);
assert.match(delta({...entry,edge_num:100}).reason,/EDGE_NOT_FOUND/);
assert.equal(delta({...entry,edge_num:1,edge_num2:1},[20,200]).stats.current,-37);
assert.equal(fmt(1234567, ''), '1234570');
const tracked = delta({...entry,track:true},null,{A:2,B:-1});
assert.deepEqual(tracked.marks.map(p => p[2]), ['A','B']);
assert.equal(tracked.marks[1][0]-tracked.marks[0][0], tracked.stats.current);
const single = singleResult({name:'週期',channel:'A',rising:true,track:true},t,v,[10,50,90],{},meas,2);
assert.equal(single.marks.length,2);
assert.equal(single.marks[1][0]-single.marks[0][0],single.stats.current);
assert.equal(singleResult({name:'上升邊緣計數',channel:'A',track:true},t,v,[10,50,90],{},meas,0).marks,null);
const { createStore } = await import('./store.js');
const { createMeasure } = await import('./measure.js');
const { rowState, exportable } = await import('./results.js');
const { createController } = await import('./cursors.js');
const { createFft } = await import('./fft_runner.js');
const { alignSlot } = await import('./slots.js');
const store = createStore(), jobs = [], calls = [];
const channels = [{name:'A',unit:'V',visible:true,scale:2,position:1,t0:0,t1:10}, {name:'B',unit:'V',visible:true,scale:4,position:-1,t0:0,t1:10}];
const bridge = { job: async (_m, p) => { jobs.push(p); return {gen:1,revision:jobs.length,results:p.entries.map(e => ({ok:true,marks:e.track ? [[2,4,'A'],[4,8,'B']] : null}))}; }, call: async (...a) => { calls.push(a); return {}; } };
store.set({file:{gen:1},channels,view:{t0:0,t1:10},cursors:{x1:1,x2:9,y1:0,y2:0}},'program');
const measure = createMeasure({store,bridge,appState:{}},{delay:1});
const ctl = createController({store,bridge},{delay:1});
const wait = () => new Promise(resolve => setTimeout(resolve,20));
measure.add('one','A',true); measure.add('two','A',true); await wait();
store.set({markerMode:'Track Measurements'},'user'); await wait();
assert.equal(store.get().measurements[0].track,true);
assert.deepEqual(store.get().markerResult.points.map(p => [p.x,p.y]),[[2,3],[4,1]]);
assert.equal(ctl.readout.dx,2); assert.equal(ctl.readout.dy,4);
measure.track(store.get().measurements[1].id); await wait();
assert.equal(store.get().measurements[1].track,true); assert.equal(jobs.at(-1).entries[1].track,true);
store.set({rangeMode:'cursors'},'user'); await wait();
store.set({cursors:{...store.get().cursors,x1:2.5}},'user'); await wait();
const stable = jobs.length; await wait(); assert.equal(jobs.length,stable); assert.equal(calls.length,0);
store.set({channels:channels.map(c => c.name === 'B' ? {...c,unit:'A'} : c)},'user'); await wait(); assert.equal(ctl.readout.dy,null);
store.set({markerMode:null},'user'); assert.equal(store.get().markerResult,null); assert.ok(store.get().measurements.every(e => !e.track));
console.log('measure_more_check self-check OK');
// 單一在途工作合併：以手動 resolve／reject 的假後端控制完成時機。
const pendingBridge = () => { const sent = []; return { sent, job: (method, args) => new Promise((resolve, reject) => sent.push({ method, args, resolve, reject })), call: async () => ({}) }; };
const reply = (value) => ({ gen:1, revision:1, results:[{ ok:true, stats:{ current:value } }] });
{
  const s = createStore(), b = pendingBridge(), toasts = [];
  s.set({file:{gen:1,channels:[{name:'A'}]},channels:[{name:'A'},{name:'Mem1.A'}],slots:[{slot:'Mem1',channels:['Mem1.A']}]},'program');
  const m = createMeasure({store:s,bridge:b,appState:{}},{delay:1});
  const row = () => s.get().measurements[0].result;
  const change = async (...values) => { for (const threshold of values) { s.set({threshold},'user'); await wait(); } };
  m.add('Vmax','A',true); await wait();
  await change('t1','t2','t3'); assert.equal(b.sent.length,1,'最多 1 件在途');
  b.sent[0].resolve(reply(1)); await wait();
  assert.equal(b.sent.length,2); assert.equal(b.sent[1].args.threshold,'t3'); assert.equal(row(),null,'過期結果不寫入');
  b.sent[1].resolve(reply(2)); await wait(); assert.equal(row().stats.current,2); assert.equal(b.sent.length,2);
  await change('t4','t5'); b.sent[2].reject(new Error('boom')); await wait();
  assert.equal(b.sent.length,4,'失敗後放行'); assert.equal(b.sent[3].args.threshold,'t5');
  b.sent[3].reject(new Error('boom')); await wait(); assert.equal(row().reason,'boom','不卡在「…」');
  const failed = () => { const st = s.get(); assert.equal(rowState(st.measurements[0],st.file),'fail'); assert.equal(exportable(st.measurements,st.file),null,'RPC 失敗不得匯出舊快照'); };
  failed();
  await change('t6'); assert.equal(b.sent.length,5);
  // 對齊主檔直接送 measure，不受面板在途限制，也不影響面板結果
  const align = alignSlot({store:s,bridge:b,ui:{toast:t => toasts.push(t)}},'Mem1.A');
  assert.equal(b.sent.length,6); assert.equal(b.sent[5].args.entries[0].name,'Delta Time');
  b.sent[5].resolve(reply(0.5)); await align; assert.deepEqual(toasts,[]); assert.equal(row(),null);
  b.sent[4].resolve(reply(6)); await wait(); assert.equal(row().stats.current,6); assert.equal(b.sent.length,6);
  // 清空／換檔：待送作廢，之後新增仍可送出
  for (const drop of [() => m.clear(), () => s.set({file:{gen:2},measurements:[]},'program'), () => s.set({file:null},'program')]) {
    s.set({file:{gen:1}},'program'); m.clear(); m.add('Vmax','A',true); await wait();
    const n = b.sent.length; await change(`u${n}`); drop(); b.sent.at(-1).resolve(reply(0)); await wait();
    assert.equal(b.sent.length,n,'不送舊工作');
  }
}
{
  const s = createStore(), b = pendingBridge(), errors = [], p = {on:true,source:'A',imp:0,manualR:50,window:'Hanning'};
  s.set({file:{gen:1},channels:[{name:'A'}]},'program');
  const f = createFft({store:s,bridge:b},{},p,{delay:1,onError:(e,manual) => errors.push([e.message,manual])});
  const ok = (i) => b.sent[i].resolve({ok:true,gen:1,unit:'dBm',spectrum_id:`s${i}`,peaks:[]});
  const change = async (...revs) => { for (const dataRev of revs) { s.set({dataRev},'user'); await wait(); } };
  f.run(); await change(1,2); assert.equal(b.sent.length,1,'最多 1 件在途'); assert.ok(f.dirty);
  b.sent[0].reject(new Error('old')); await wait();
  assert.equal(b.sent.length,2,'失敗後放行'); assert.deepEqual(errors,[]);
  ok(1); await wait(); assert.equal(s.get().fftResult.spectrum_id,'s1'); assert.equal(f.dirty,false);
  // 合併待送期間有手動觸發就維持手動（其後的自動變更不洗掉）
  await change(3); f.run(true); f.run(); await change(4); assert.equal(b.sent.length,3);
  ok(2); await wait(); assert.equal(b.sent.length,4);
  b.sent[3].reject(new Error('new')); await wait(); assert.deepEqual(errors,[['new',true]]);
  await change(5); b.sent[4].reject(new Error('auto')); await wait(); assert.deepEqual(errors.at(-1),['auto',false]);
  // 關 FFT／換檔：待送作廢（含手動旗標）
  for (const [i, drop] of [() => { p.on = false; f.invalidate(); }, () => { p.on = false; s.set({dataRev:99},'user'); }, () => s.set({file:{gen:2}},'program')].entries()) {
    s.set({file:{gen:1}},'program'); await wait(); p.on = true; f.run();
    const n = b.sent.length; f.run(true); await change(10 + i); drop(); ok(n - 1); await wait();
    assert.equal(b.sent.length,n,'不送舊工作');
    p.on = true; f.ensure(); await wait(); assert.equal(b.sent.length,n + 1,'重開後可送');
    b.sent[n].reject(new Error('after')); await wait(); assert.deepEqual(errors.at(-1),['after',false]);
  }
}
{
  const s = createStore(), b = pendingBridge();
  s.set({file:{gen:1},channels:[{name:'A'}]},'program');
  const m = createMeasure({store:s,bridge:b,appState:{}},{delay:1});
  m.add('Vmax','A',true); await wait(); b.sent[0].resolve(reply(1)); await wait();
  m.add('Vmin','A',true); await wait(); b.sent[1].resolve(reply(1)); await wait(); // 回應缺第二列
  const st = s.get();
  assert.equal(rowState(st.measurements[1],st.file),'fail'); assert.equal(st.measurements[1].result.reason,'沒有結果');
  assert.equal(exportable(st.measurements,st.file),null,'缺結果不得匯出');
}
console.log('single in-flight self-check OK');
