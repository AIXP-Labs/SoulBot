/** @vitest-environment jsdom */
import { createApp,type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach,expect,it,vi } from 'vitest'
import fixture from './fixtures/zeroEventRunRecords.json'
import ChatView from './ChatView.vue'
const mounted:{app:App,el:HTMLElement}[]=[]
afterEach(()=>{for(const v of mounted.splice(0)){v.app.unmount();v.el.remove()}vi.unstubAllGlobals()})
const json=(v:unknown)=>new Response(JSON.stringify(v))
it.each(fixture.rows)('latest $status with last_seq=$last_seq keeps terminal metadata after reload',(run)=>new Promise<void>(async(resolve,reject)=>{
 try{
 const values=new Map([['soulbot:lastAgent','Owner'],['soulbot:lastSession','same']])
 Object.defineProperty(window,'localStorage',{configurable:true,value:{getItem:(k:string)=>values.get(k)??null,setItem:(k:string,v:string)=>values.set(k,v),removeItem:(k:string)=>values.delete(k)}})
 vi.stubGlobal('EventSource',class{close(){}})
 const session={id:'same',app_name:'Owner',user_id:'default',agent_name:'Owner',last_agent:'Owner',title:'two runs same session',created_at:1,last_update_time:2}
 const events=[{id:'A-user',author:'user',invocation_id:'A-inv',content:{parts:[{text:'PRIOR_A_REQUEST'}]}},{id:'A-final',author:'Owner',invocation_id:'A-inv',partial:false,content:{parts:[{text:'PRIOR_A_COMPLETE_BODY'}]}},{id:'B-user',author:'user',invocation_id:run.invocation_id,content:{parts:[{text:'LATEST_B_REQUEST_NO_REPLY'}]}}]
 const requests:{url:string,method:string}[]=[]
 vi.stubGlobal('fetch',vi.fn((input:string,init?:RequestInit)=>{const url=String(input),method=init?.method??'GET';requests.push({url,method});if(method!=='GET')throw Error('No writes allowed in probe')
 if(url==='/list-apps')return Promise.resolve(json(['Owner']))
 if(url==='/cli-info')return Promise.resolve(json({cli_name:'codex_cli'}))
 if(url.split('?')[0]!.endsWith('/sessions'))return Promise.resolve(json([session]))
 if(url.endsWith('/active-run'))return Promise.resolve(json(null))
 if(url.includes('/engine/runs?'))return Promise.resolve(json([]))
 if(url.endsWith('/runs?limit=1'))return Promise.resolve(json([run]))
 if(url.endsWith('/sessions/same'))return Promise.resolve(json({...session,state:{},events}))
 throw Error('Unexpected synthetic GET '+url)
 }))
 const pinia=createPinia(),el=document.createElement('div');document.body.append(el);const app=createApp(ChatView);app.use(pinia);app.mount(el);mounted.push({app,el})
 await vi.waitFor(()=>expect(el.textContent).toContain('PRIOR_A_COMPLETE_BODY'))
 expect(el.querySelector('.run-recovery-status')?.textContent ?? '').toContain(run.status==='FAILED'?'Run failed.':run.status==='CANCELLED'?'Run stopped':'Run interrupted')
 expect(requests.every(r=>r.method==='GET')).toBe(true);resolve()
 }catch(e){reject(e)}
}))
