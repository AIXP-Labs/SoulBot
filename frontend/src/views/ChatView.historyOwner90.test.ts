/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import { useAgentStore } from '@/stores/agent'
const mounted: { app: App; el: HTMLElement }[] = []
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const flush = async () => { await nextTick(); await new Promise(r => setTimeout(r, 0)); await nextTick() }
afterEach(async () => { Source.all = []; for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; await flush(); vi.unstubAllGlobals() })
class Source {
  onopen: ((event: unknown) => void) | null = null
  onerror: ((event: unknown) => void) | null = null
  onmessage: ((event: unknown) => void) | null = null
  static all: Source[] = []
  closed = false
  constructor() { Source.all.push(this); queueMicrotask(() => { if (!this.closed) this.onopen?.({}) }) }
  close() { this.closed = true }
}
async function fixture(ignoreAbort = false) {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (k: string) => values.get(k) ?? null, setItem: (k: string,v: string) => values.set(k,v), removeItem: (k: string) => values.delete(k),
  } })
  vi.stubGlobal('EventSource', Source); vi.stubGlobal('SharedWorker', undefined)
  const session = (id: string, app = 'Owner') => ({ id, app_name: app, user_id: 'default', agent_name: app, last_agent: app, title: `${id} scope`, created_at: 1, last_update_time: 2 })
  const detail = (id: string, after = false, app = 'Owner') => ({ ...session(id, app), state: {}, events: [
    { id: `old_${id}`, invocation_id: `old_${id}`, author: 'Owner', partial: false, content: { role: 'model', parts: [{ text: `${app === 'Owner' ? '' : app + '_'}${id}_ONLY_SAVED_BODY` }] }, timestamp: 1 },
    ...(after ? [{ id: `new_user_${id}`, invocation_id: `new_${id}`, author: 'user', content: { role: 'user', parts: [{ text: `NEW_REQUEST_${id}` }] }, timestamp: 2 },
      { id: `final_${id}`, invocation_id: `new_${id}`, author: 'Owner', content: { role: 'model', parts: [{ text: `${id}_NEW_FINAL` }] }, timestamp: 3 }] : []),
  ] })
  const calls: { url: string; method: string; body: unknown }[] = []
  const gates: { sid: string; aborted: boolean; release: () => void; fail: () => void }[] = []
  let gateTarget: string | null = null, gated = false, sent = false, sendSession: string | null = null, metadataFailure = false
  let terminalProofNeeded = false
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : null })
    if (url === '/list-apps') return Promise.resolve(json(['Owner','Other']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: '' }))
    if (url === '/dev-ui/') return Promise.resolve(new Response('<script type="module" src="/dev-ui/assets/audit.js"></script>'))
    if (url.split('?')[0]!.endsWith('/sessions')) { const app = url.split('/')[2]!; return Promise.resolve(json([session('A',app),session('B',app)])) }
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    const match = /\/apps\/([^/]+)\/users\/default\/sessions\/([AB])$/.exec(url)
    if (match) {
      const app = match[1]!, id = match[2]!
      if ((gateTarget === id || gateTarget === `${app}/${id}`) && !gated) {
        gated = true
        return new Promise<Response>((resolve, reject) => {
          const row = { sid: id, aborted: false, release: () => resolve(json(detail(id,sent && sendSession === id,app))), fail: () => resolve(new Response('detail temporarily unavailable',{status:503})) }; gates.push(row)
          init?.signal?.addEventListener('abort', () => { row.aborted = true; if (!ignoreAbort) reject(new DOMException('Aborted','AbortError')) }, { once: true })
        })
      }
      return Promise.resolve(json(detail(id,sent && sendSession === id,app)))
    }
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) {
      if (terminalProofNeeded) {
        terminalProofNeeded = false
        return Promise.resolve(json([{ run_id: `run_${sendSession}`, invocation_id: `new_${sendSession}`, status: 'COMPLETED', functional_status: 'PASS' }]))
      }
      return Promise.resolve(metadataFailure ? new Response('metadata temporarily unavailable',{status:503}) : json([]))
    }
    if (url === '/run_sse' && method === 'POST') {
      const body = JSON.parse(String(init!.body)); sendSession = body.session_id; sent = true; metadataFailure = true; terminalProofNeeded = true
      const event = { id: `final_${sendSession}`, author: 'Owner', invocation_id: `new_${sendSession}`, partial:false,
        content:{role:'model',parts:[{text:`${sendSession}_NEW_FINAL`}]},timestamp:3 }
      return Promise.resolve(new Response(`id: 1
data: ${JSON.stringify(event)}

`, { headers:{'X-SoulBot-Run-Id':`run_${sendSession}`,'Content-Type':'text/event-stream'} }))
    }
    throw new Error(`Unexpected closed-fixture request ${method} ${url}`)
  }))
  const shown = ref(true), pinia = createPinia(), el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(KeepAlive,null,{default:()=>shown.value?h(ChatView):h('div','other page')}) });app.use(pinia);app.mount(el);mounted.push({app,el})
  const store = useSessionStore(pinia), agents = useAgentStore(pinia)
  await vi.waitFor(() => expect(el.textContent).toContain('A_ONLY_SAVED_BODY'))
  return { el,calls,gates,store,agents,
    notify: (text:string,event_id='oob_B') => { [...Source.all].reverse().find(x=>!x.closed)?.onmessage?.({data:JSON.stringify({event_id,agent:'Owner',text,trigger_type:'scheduled',timestamp:4})}) },
    unmount: () => { app.unmount();el.remove();mounted.splice(mounted.findIndex(x=>x.app===app),1) },
    gate: (id:string)=>{gateTarget=id;gated=false},
    send: async () => {
      const id = store.currentSessionId!, input = el.querySelector<HTMLTextAreaElement>('[data-testid="chat-input"]')!
      input.value=`NEW_REQUEST_${id}`; input.dispatchEvent(new Event('input',{bubbles:true})); await nextTick()
      const button=el.querySelector<HTMLButtonElement>('.btn-send')!;const enabled=!button.disabled
      button.click()
      await vi.waitFor(()=>expect(el.textContent).toContain(`${id}_NEW_FINAL`))
      await vi.waitFor(()=>expect(el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
      await flush();return {enabled,dispatchSession:sendSession}
    },
    refreshView: async () => { shown.value=false;await flush();shown.value=true;await flush() },
    recover: async () => { metadataFailure=false;shown.value=false;await flush();shown.value=true;await flush() },
  }
}
const snap = (el:HTMLElement) => ({ text:el.textContent, messages:Array.from(el.querySelectorAll('.msg'),n=>({class:n.className,text:n.textContent})),
  status:el.querySelector('[data-testid="status-bar"]')?.textContent,notice:el.querySelector('[data-testid="history-refresh-error"]')?.textContent,
  oldA:el.textContent?.includes('A_ONLY_SAVED_BODY')??false,oldB:el.textContent?.includes('B_ONLY_SAVED_BODY')??false })
it('control: B history completes before Send, metadata error preserves B only',async()=>{
 const f=await fixture();f.store.selectSession('B');await vi.waitFor(()=>expect(f.el.textContent).toContain('B_ONLY_SAVED_BODY'))
 const send=await f.send();const after=snap(f.el);
 expect(after.oldA).toBe(false);expect(after.oldB).toBe(true);expect(send.enabled).toBe(true)
})
it('control: delayed B history without Send replaces the transient old A body',async()=>{
 const f=await fixture();f.gate('B');f.store.selectSession('B');await vi.waitFor(()=>expect(f.gates).toHaveLength(1));const pending=snap(f.el)
 f.gates[0]!.release();await vi.waitFor(()=>expect(f.el.textContent).toContain('B_ONLY_SAVED_BODY'));const after=snap(f.el)
 expect(after.oldA).toBe(false);expect(f.calls.every(c=>c.method==='GET')).toBe(true)
})
it('Send during B initial history must not retain A after B final and metadata503',async()=>{
 const f=await fixture();f.gate('B');f.store.selectSession('B');await vi.waitFor(()=>expect(f.gates).toHaveLength(1));const pending=snap(f.el)
 const send=await f.send();const after=snap(f.el);f.gates[0]!.release();await flush();const afterOldReply=snap(f.el)
 await f.recover();await vi.waitFor(()=>expect(f.el.textContent).toContain('B_ONLY_SAVED_BODY'));const recovery=snap(f.el)
 expect(send.enabled).toBe(true);expect(f.gates[0]!.aborted).toBe(true);expect(send.dispatchSession).toBe('B');expect(after.text).toContain('B_NEW_FINAL')
 expect(f.calls.filter(c=>c.method==='POST')).toHaveLength(1)
 expect(JSON.stringify(f.calls.find(c=>c.method==='POST')!.body)).not.toContain('A_ONLY_SAVED_BODY')
 expect(recovery.oldA).toBe(false)
 expect(after.oldA).toBe(false)
})
it('control: same-A KeepAlive refresh interrupted by Send preserves legitimate A history',async()=>{
 const f=await fixture();f.gate('A');await f.refreshView();await vi.waitFor(()=>expect(f.gates).toHaveLength(1))
 const send=await f.send();const after=snap(f.el)
 expect(after.oldA).toBe(true);expect(after.text).toContain('A_NEW_FINAL');expect(send.dispatchSession).toBe('A')
})

it('new-scope pending history hides A immediately while preserving one B OOB notification through Send', async () => {
 const f = await fixture(); f.gate('B'); f.store.selectSession('B')
 await vi.waitFor(() => expect(f.gates).toHaveLength(1))
 expect(snap(f.el).oldA).toBe(false)
 f.notify('B_OOB_NOTICE'); f.notify('B_OOB_NOTICE'); await flush()
 await f.send()
 expect(f.el.textContent?.split('B_OOB_NOTICE')).toHaveLength(2)
 expect(snap(f.el).oldA).toBe(false)
 expect(f.calls.filter(c => c.method === 'POST')).toHaveLength(1)
})

it('ABA navigation rejects a late B history response even when the transport ignores abort', async () => {
 const f = await fixture(true); f.gate('B'); f.store.selectSession('B')
 await vi.waitFor(() => expect(f.gates).toHaveLength(1))
 f.store.selectSession('A'); await vi.waitFor(() => expect(snap(f.el).oldA).toBe(true))
 f.gates[0]!.release(); await flush()
 expect(f.gates[0]!.aborted).toBe(true); expect(snap(f.el).oldA).toBe(true); expect(snap(f.el).oldB).toBe(false)
 expect(f.calls.every(c => c.method === 'GET')).toBe(true)
})

it('late same-A refresh cannot join B Send after the Session identity changes', async () => {
 const f = await fixture(true); f.gate('A'); await f.refreshView()
 await vi.waitFor(() => expect(f.gates).toHaveLength(1))
 f.gate('B'); f.store.selectSession('B'); await vi.waitFor(() => expect(f.gates).toHaveLength(2))
 await f.send(); f.gates[0]!.release(); f.gates[1]!.release(); await flush()
 expect(snap(f.el).oldA).toBe(false); expect(f.el.textContent).toContain('B_NEW_FINAL')
 expect(f.calls.filter(c => c.method === 'POST')).toHaveLength(1)
})

it('KeepAlive re-entry of B cannot restore the preceding A body after its first B read is aborted', async () => {
 const f = await fixture(true); f.gate('B'); f.store.selectSession('B')
 await vi.waitFor(() => expect(f.gates).toHaveLength(1))
 f.gate('B'); await f.refreshView(); await vi.waitFor(() => expect(f.gates).toHaveLength(2))
 await f.send(); f.gates.forEach(g => g.release()); await flush()
 expect(snap(f.el).oldA).toBe(false); expect(f.el.textContent).toContain('B_NEW_FINAL')
})

it('a failed first B detail request leaves no A body before a later B Send', async () => {
 const f = await fixture(); f.gate('B'); f.store.selectSession('B')
 await vi.waitFor(() => expect(f.gates).toHaveLength(1)); f.gates[0]!.fail()
 await vi.waitFor(() => expect(f.el.textContent).toContain('detail temporarily unavailable'))
 await f.send()
 expect(snap(f.el).oldA).toBe(false); expect(f.el.textContent).toContain('B_NEW_FINAL')
})

it('a second B Send retains the first B live final when neither metadata reconciliation succeeded', async () => {
 const f = await fixture(); f.gate('B'); f.store.selectSession('B')
 await vi.waitFor(() => expect(f.gates).toHaveLength(1)); await f.send()
 await f.send()
 expect(snap(f.el).oldA).toBe(false)
 expect(Array.from(f.el.querySelectorAll('.msg')).filter(n => n.textContent?.includes('B_NEW_FINAL'))).toHaveLength(2)
 expect(f.calls.filter(c => c.method === 'POST')).toHaveLength(2)
})

it('same SID in a different App does not inherit the prior App body', async () => {
 const f = await fixture(); f.gate('Other/A'); f.agents.selectAgent('Other')
 await f.store.loadSessions('Other'); await vi.waitFor(() => expect(f.gates).toHaveLength(1))
 await f.send()
 expect(f.el.textContent).not.toContain('A_ONLY_SAVED_BODY')
 const post = f.calls.find(c => c.method === 'POST')!
 expect(post.body).toMatchObject({ app_name: 'Other', session_id: 'A', new_message: { parts: [{ text: 'NEW_REQUEST_A' }] } })
})

it('unmount aborts a pending new-scope read without creating a Send or a replacement view', async () => {
 const f = await fixture(true); f.gate('B'); f.store.selectSession('B')
 await vi.waitFor(() => expect(f.gates).toHaveLength(1)); f.unmount()
 f.gates[0]!.release(); await flush()
 expect(f.gates[0]!.aborted).toBe(true)
 expect(f.calls.every(c => c.method === 'GET')).toBe(true)
 expect(document.querySelector('[data-testid="chat-input"]')).toBeNull()
})
