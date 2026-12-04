/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AIAPStoreView from './AIAPStoreView.vue'

const mounted: { app: App; el: HTMLElement }[] = []
const flush = async () => { for (let i=0;i<30;i++) await Promise.resolve(); await nextTick() }
function json(value:unknown,status=200) {
  const text=JSON.stringify(value), response=new Response(text,{status})
  Object.defineProperty(response,'text',{value:async()=>text})
  return response
}
function click(button:HTMLButtonElement) {
  expect(button).not.toBeNull();expect(button.disabled).toBe(false)
  const event=new MouseEvent('click',{bubbles:true,cancelable:true})
  Object.defineProperty(event,'_vts',{value:Date.now()+1})
  button.dispatchEvent(event)
}
afterEach(()=>{
  for(const row of mounted.splice(0)){row.app.unmount();row.el.remove()}
  vi.clearAllTimers();vi.useRealTimers();vi.restoreAllMocks();vi.unstubAllGlobals()
})
async function fixture() {
  const shown=ref(true), el=document.createElement('div');document.body.append(el)
  const posts:{url:string; body:Record<string,string>; release:(ok?:boolean)=>void}[]=[]
  const repos=['audit/base']
  vi.stubGlobal('alert',vi.fn());vi.stubGlobal('confirm',()=>true)
  vi.stubGlobal('fetch',vi.fn((input:RequestInfo|URL,init?:RequestInit)=>{
    const url=String(input)
    if(init?.method==='POST')return new Promise<Response>(resolve=>{
      const body=JSON.parse(String(init.body))
      posts.push({url,body,release:(ok=true)=>{
        if(ok&&url==='/aiap-store/repos/add')repos.push(body.repo)
        resolve(json(ok?{status:'ok'}:{detail:'synthetic unavailable'},ok?200:503))
      }})
    })
    if(url==='/aiap-store/repos')return Promise.resolve(json([...repos]))
    if(url==='/list-apps')return Promise.resolve(json(['agent-a','agent-b']))
    if(url.startsWith('/apps/'))return Promise.resolve(json({capabilities:{resource_mutation:true}}))
    if(url.startsWith('/aiap-store/programs?'))return Promise.resolve(json([{
      id:'synthetic_aiap',name:'synthetic_aiap',version:'1.0.0',pattern:'',summary:'',tools:[],
      quality_grade:'',trust_level:'',module_count:1,github_url:'#synthetic-aiap',local_version:'',
    }]))
    if(url.startsWith('/aisp-store/skills?'))return Promise.resolve(json([{
      id:'synthetic_aisp',name:'synthetic_aisp',version:'1.0.0',summary:'',protocol:'aisp',risk_level:'',
      when_to_use:[],github_url:'#synthetic-aisp',local_version:'',
    }]))
    throw new Error('UNEXPECTED_CLOSED_AUDIT_FETCH:'+url)
  }))
  const app=createApp({render:()=>h(KeepAlive,null,{default:()=>shown.value?h(AIAPStoreView):h('div','other page')})})
  app.mount(el);mounted.push({app,el})
  await vi.waitFor(()=>expect(el.querySelector('a[href="#synthetic-aiap"]')).not.toBeNull());await flush()
  const hide=async()=>{shown.value=false;await nextTick();await flush()}
  const back=async()=>{shown.value=true;await nextTick();await flush()}
  const input=()=>el.querySelector<HTMLInputElement>('.add-repo-input')!
  const enter=async(value:string)=>{input().value=value;input().dispatchEvent(new Event('input',{bubbles:true}));await nextTick()}
  return {el,posts,hide,back,enter,input,add:()=>el.querySelector<HTMLButtonElement>('.btn-add-repo')!}
}

describe('160 Store hidden completion audit',()=>{
  for(const ok of [true,false]) it(`clears repository reservation after hidden ${ok?'success':'failure'}`,async()=>{
    const f=await fixture();await f.enter('audit/first');click(f.add());await flush();expect(f.posts).toHaveLength(1)
    expect(f.add().disabled).toBe(true);await f.hide();f.posts[0]!.release(ok);await flush();await f.back()
    await f.enter('audit/second');expect(f.posts).toHaveLength(1)
    // Expected: the settled reservation must no longer block another explicit Add.
    expect(f.add().disabled).toBe(false)
  })
  it('clears repository reservation after visible completion (control)',async()=>{
    const f=await fixture();await f.enter('audit/first');click(f.add());await flush()
    f.posts[0]!.release();await flush();await f.enter('audit/second')
    expect(f.add().disabled).toBe(false)
  })
  for(const protocol of ['aiap','aisp'] as const) it(`expires ${protocol} completed install after leaving during its flash`,async()=>{
    const f=await fixture()
    if(protocol==='aisp'){click(f.el.querySelectorAll<HTMLButtonElement>('.store-tab')[1]!);await flush()}
    click(f.el.querySelector<HTMLButtonElement>('.btn-install')!);await nextTick();await flush()
    click(f.el.querySelector<HTMLButtonElement>('.dropdown-item')!);await flush();expect(f.posts).toHaveLength(1)
    vi.useFakeTimers();f.posts[0]!.release();await flush()
    expect(f.el.querySelector('.btn-installed')).not.toBeNull()
    await f.hide();await vi.advanceTimersByTimeAsync(5000);await f.back();await flush()
    // Expected: the 3s completed flash must not permanently disable installing to another Agent.
    expect(f.el.querySelector('.btn-installed')).toBeNull()
    expect(f.el.querySelector<HTMLButtonElement>('.btn-install')?.disabled).toBe(false)
  })
  it('expires install flash while visible (control)',async()=>{
    const f=await fixture();click(f.el.querySelector<HTMLButtonElement>('.btn-install')!);await nextTick();await flush()
    click(f.el.querySelector<HTMLButtonElement>('.dropdown-item')!);await flush();vi.useFakeTimers()
    f.posts[0]!.release();await flush();expect(f.el.querySelector('.btn-installed')).not.toBeNull()
    await vi.advanceTimersByTimeAsync(5000);await flush()
    expect(f.el.querySelector('.btn-installed')).toBeNull()
    expect(f.el.querySelector<HTMLButtonElement>('.btn-install')?.disabled).toBe(false)
  })
})

describe('161 Store retained operation lifetime', () => {
  it('keeps Add locked across return while pending and gives the next request its own lock', async () => {
    const f = await fixture()
    await f.enter('audit/first')
    click(f.add())
    await flush()
    await f.hide()
    await f.back()
    await f.enter('audit/second')
    expect(f.add().disabled).toBe(true)
    f.add().click()
    await flush()
    expect(f.posts).toHaveLength(1)

    await f.hide()
    f.posts[0]!.release(false)
    await flush()
    expect(alert).not.toHaveBeenCalled()
    await f.back()
    expect(f.add().disabled).toBe(false)
    click(f.add())
    await flush()
    expect(f.posts).toHaveLength(2)
    expect(f.posts[1]!.body.repo).toBe('audit/second')
    await f.hide()
    await f.back()
    expect(f.add().disabled).toBe(true)
    f.add().click()
    await flush()
    expect(f.posts).toHaveLength(2)
    f.posts[1]!.release()
    await flush()
    await f.enter('audit/third')
    expect(f.add().disabled).toBe(false)
  })

  for (const protocol of ['aiap', 'aisp'] as const) {
    it(`clears ${protocol} download completion when leaving without replaying the operation`, async () => {
      const f = await fixture()
      if (protocol === 'aisp') {
        click(f.el.querySelectorAll<HTMLButtonElement>('.store-tab')[1]!)
        await flush()
      }
      click(f.el.querySelector<HTMLButtonElement>('.btn-download')!)
      await flush()
      expect(f.posts).toHaveLength(1)
      vi.useFakeTimers()
      f.posts[0]!.release()
      await flush()
      expect(f.el.querySelector('.btn-downloaded')).not.toBeNull()
      await f.hide()
      await f.back()
      expect(f.el.querySelector('.btn-downloaded')).toBeNull()
      expect(f.posts).toHaveLength(1)
      click(f.el.querySelector<HTMLButtonElement>('.btn-download')!)
      await flush()
      expect(f.posts).toHaveLength(2)
      f.posts[1]!.release()
      await flush()
    })

    it(`allows ${protocol} install to a second Agent on a new visit before the old flash expires`, async () => {
      const f = await fixture()
      if (protocol === 'aisp') {
        click(f.el.querySelectorAll<HTMLButtonElement>('.store-tab')[1]!)
        await flush()
      }
      click(f.el.querySelector<HTMLButtonElement>('.btn-install')!)
      await nextTick()
      click(f.el.querySelector<HTMLButtonElement>('.dropdown-item')!)
      await flush()
      vi.useFakeTimers()
      f.posts[0]!.release()
      await flush()
      expect(f.el.querySelector('.btn-installed')).not.toBeNull()
      await vi.advanceTimersByTimeAsync(500)
      await f.hide()
      await f.back()
      expect(f.el.querySelector('.btn-installed')).toBeNull()
      expect(f.posts).toHaveLength(1)
      click(f.el.querySelector<HTMLButtonElement>('.btn-install')!)
      await nextTick()
      click(f.el.querySelectorAll<HTMLButtonElement>('.dropdown-item')[1]!)
      await flush()
      expect(f.posts).toHaveLength(2)
      expect(f.posts[1]!.body.agent_name).toBe('agent-b')
      expect(f.el.querySelector<HTMLButtonElement>('.btn-install')?.disabled).toBe(true)
      await f.hide()
      await f.back()
      expect(f.el.querySelector<HTMLButtonElement>('.btn-install')?.disabled).toBe(true)
      expect(f.posts).toHaveLength(2)
      f.posts[1]!.release()
      await flush()
    })
  }
})
