/** @vitest-environment jsdom */
import { createApp, h, nextTick, reactive, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import EngineView from './EngineView.vue'
import { useEngineStore } from '@/stores/engine'
import type { EngineRunSummary, EngineRunView } from '@/types'
const mounted:{app:App,el:HTMLElement}[]=[]
afterEach(()=>{for(const x of mounted.splice(0)){x.app.unmount();x.el.remove()}vi.restoreAllMocks();vi.useRealTimers()})
const settle=async()=>{for(let i=0;i<8;i++){await new Promise(r=>setTimeout(r,5));await nextTick()}}
function deferred<T>(){let resolve!:(v:T)=>void,reject!:(error:Error)=>void;const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no});return{promise,resolve,reject}}
async function fixture(){
 const pinia=createPinia(),store=useEngineStore(pinia),ended=new Set<string>(),op=deferred<{status:string,cache_name:string,stop_id:null,run_state:string}>()
 const summary=(s:string)=>({cache_name:s==='A'?'1':'2',source_id:'package',trace_id:'trace-'+s,session_id:s,
 run_state:ended.has(s)?'ABANDONED':'INTERRUPTED',functional_execution_status:'PARTIAL',stopped:!ended.has(s),status:'running',
 program:{name:'Run'+s},current:{name:'Node'+s,visit:1},read_only:false,
 termination:ended.has(s)?{kind:'human_termination',by:'human',at:'2026-11-06T00:00:00Z'}:undefined,
 counts:{catalog:1,completed:0,sub_nodes:0,anomalies:0,degraded:0,failed:0}}) as EngineRunSummary
 const list=vi.spyOn(store,'listRuns').mockImplementation(async(_app,s)=>[summary(s)])
 vi.spyOn(store,'getView').mockImplementation(async(_app,s)=>({etag:s+(ended.has(s)?'-ended':'-stopped'),unchanged:false,active:false,run:summary(s),blocks:[],catalog:[]}) as EngineRunView)
 const mutation=vi.spyOn(store,'endStoppedRun').mockImplementation(()=>op.promise)
 const props=reactive({appName:'Owner',sessionId:'A',active:false})
 const mountView=async()=>{const el=document.createElement('div');document.body.append(el);const component=vi.fn();const app=createApp({render:()=>h(EngineView,{...props,ref:component})});app.use(pinia);app.mount(el);const item={app,el};mounted.push(item);await settle();return{...item,component,unmount(){app.unmount();el.remove();mounted.splice(mounted.indexOf(item),1)}}}
 const begin=async(el:HTMLElement)=>{(el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).click();await nextTick();(el.querySelector('.modal-card .btn-danger') as HTMLButtonElement).click();await settle()}
 const finish=async()=>{ended.add('A');op.resolve({status:'ended',cache_name:'1',stop_id:null,run_state:'ABANDONED'});await settle()}
 const fail=async()=>{op.reject(new Error('CURRENT_A_END_FAILURE'));await settle()};return{props,list,mutation,mountView,begin,finish,fail}
}
const waitBeyondPolls=async()=>{vi.useFakeTimers();await vi.advanceTimersByTimeAsync(6500);vi.useRealTimers()}
const headline=(el:HTMLElement)=>el.querySelector('[data-testid="engine-headline"]')?.textContent??''
it('control: same mounted A refreshes after its end completes',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);await f.finish();
 
 expect(headline(v.el)).toContain('ABANDONED');expect(headline(v.el)).not.toContain('已停止（可续跑）')
})
it('counterexample: A to B to A must refresh pending end completion in the returning A',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);f.props.sessionId='B';await settle();f.props.sessionId='A';await settle();const reads=f.list.mock.calls.length;await f.finish();await waitBeyondPolls();
 
 expect(f.list.mock.calls.length).toBeGreaterThan(reads);expect(headline(v.el)).toContain('ABANDONED')
})
it('counterexample: remounted A must refresh when the previous instance native end completes',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);v.unmount();const fresh=await f.mountView();const reads=f.list.mock.calls.length;await f.finish();await waitBeyondPolls();
 
 expect(f.list.mock.calls.length).toBeGreaterThan(reads);expect(headline(fresh.el)).toContain('ABANDONED')
})
it('control: returning after end completion reads current authoritative end state',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);f.props.sessionId='B';await settle();await f.finish();f.props.sessionId='A';await settle();
 
 expect(headline(v.el)).toContain('ABANDONED')
})

it('control: explicit refresh stays idempotent after returning A has automatically reconciled',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);f.props.sessionId='B';await settle();f.props.sessionId='A';await settle();await f.finish();const stale=headline(v.el);const instance=v.component.mock.calls.at(-1)![0] as {refresh:()=>Promise<void>};await instance.refresh();await settle();
 expect(stale).toContain('ABANDONED');expect(headline(v.el)).toBe(stale);expect(f.mutation).toHaveBeenCalledTimes(1)
})

it('retains pending ownership when A returns before its native end settles',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);f.props.sessionId='B';await settle();f.props.sessionId='A';await settle();
 expect((v.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(true);expect(f.mutation).toHaveBeenCalledTimes(1);await f.finish();expect(headline(v.el)).toContain('ABANDONED')
})
it('retains pending ownership in a new A component without sending another action',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);v.unmount();const fresh=await f.mountView();
 expect((fresh.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(true);expect(f.mutation).toHaveBeenCalledTimes(1);await f.finish();expect(headline(fresh.el)).toContain('ABANDONED')
})
it('delivers a pending end error to the returning matching A, then permits explicit retry',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);f.props.sessionId='B';await settle();f.props.sessionId='A';await settle();await f.fail();
 expect(v.el.querySelector('.engine-error')?.textContent).toContain('CURRENT_A_END_FAILURE');expect((v.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false);expect(f.mutation).toHaveBeenCalledTimes(1)
})
it('delivers a pending end error to a matching remounted A only',async()=>{
 const f=await fixture(),v=await f.mountView();await f.begin(v.el);v.unmount();const fresh=await f.mountView();await f.fail();
 expect(fresh.el.querySelector('.engine-error')?.textContent).toContain('CURRENT_A_END_FAILURE');expect((fresh.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false);expect(f.mutation).toHaveBeenCalledTimes(1)
})
