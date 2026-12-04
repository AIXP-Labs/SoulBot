/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { SessionRun } from '@/types'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value))
const tick = async () => { await nextTick(); await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() }

async function fixture(emptyAfterTurn: boolean, gate: 'cli' | 'sessions' | 'create' = 'cli') {
  const local = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => local.get(key) ?? null, setItem: (key: string, value: string) => local.set(key, value),
    removeItem: (key: string) => local.delete(key),
  } })
  vi.stubGlobal('SharedWorker', undefined); vi.stubGlobal('EventSource', class { close() {} })
  const session = (id: string) => ({ id, app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: id, created_at: 1, last_update_time: 2 })
  const final = { id: 'saved-final', author: 'Owner', invocation_id: 'inv-A', partial: false,
    content: { role: 'model', parts: [{ text: 'COMPLETED_SEND_BODY_132' }] }, timestamp: 2 }
  const terminal: SessionRun = { run_id: 'finished-rid', session_app: 'Owner', session_user: 'default', session_id: 'A',
    invocation_id: 'inv-A', source_channel: 'web', owner_instance_id: 'closed-fixture', status: 'COMPLETED',
    started_at: 1, ended_at: 2, last_seq: 1, terminal_seq: 1, canonical_event_id: final.id, finalized_at: 2,
    error_code: null, functional_status: 'PASS', functional_error_code: null }
  let sent = false, auxiliaryGated = false, created = false, visibleNow = true
  let releaseCli!: (response: Response) => void
  const requests: Array<{ url: string; method: string; visible: boolean }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method, visible: visibleNow })
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') {
      if (sent && !auxiliaryGated && gate === 'cli') {
        auxiliaryGated = true
        return new Promise<Response>(resolve => { releaseCli = resolve })
      }
      return Promise.resolve(json({ cli_name: 'codex_cli' }))
    }
    if (url.split('?')[0]!.endsWith('/sessions') && method === 'POST') {
      created = true
      if (gate === 'create' && !auxiliaryGated) {
        auxiliaryGated = true
        return new Promise<Response>(resolve => { releaseCli = resolve })
      }
      return Promise.resolve(json(session('HIDDEN_CREATED')))
    }
    if (url.split('?')[0]!.endsWith('/sessions')) {
      if (sent && gate === 'sessions' && !auxiliaryGated) {
        auxiliaryGated = true
        return new Promise<Response>(resolve => { releaseCli = resolve })
      }
      return Promise.resolve(json(created ? [session('HIDDEN_CREATED')]
        : sent && emptyAfterTurn ? [] : [session('A')]))
    }
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(sent ? [terminal] : []))
    if (/\/sessions\/(A|HIDDEN_CREATED)$/.test(url)) return Promise.resolve(json({ ...session(url.split('/').at(-1)!),
      state: {}, events: sent ? [final] : [] }))
    if (url === '/run_sse' && method === 'POST') {
      sent = true
      return Promise.resolve(new Response(`id: 1\ndata: ${JSON.stringify(final)}\n\n`,
        { headers: { 'X-SoulBot-Run-Id': terminal.run_id, 'Content-Type': 'text/event-stream' } }))
    }
    throw new Error('Unexpected closed fixture request ' + method + ' ' + url)
  }))
  const visible = ref(true), pinia = createPinia(), el = document.createElement('div')
  const app = createApp({ render: () => h(KeepAlive, null, { default: () => visible.value ? h(ChatView) : h('div', 'AWAY_132') }) })
  document.body.append(el); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(requests.filter(row => row.url === '/cli-info').length).toBeGreaterThanOrEqual(2))
  await vi.waitFor(() => expect(el.querySelector('.session-item')?.textContent).toContain('A'))
  await vi.waitFor(() => expect(el.textContent).not.toContain('正在加载已保存的记录'))
  await tick()
  const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'explicit synthetic request'; input.dispatchEvent(new Event('input', { bubbles: true })); await tick()
  el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(releaseCli).toBeTypeOf('function'))
  if (gate !== 'create') expect(el.textContent).toContain('COMPLETED_SEND_BODY_132')
  expect(el.querySelector('[data-testid="btn-stop"]')).toBeNull()
  return { el, requests, store: useSessionStore(pinia),
    async leave() { visibleNow = false; visible.value = false; await tick(); expect(el.textContent).toBe('AWAY_132') },
    async returnToChat() { visibleNow = true; visible.value = true; await tick() },
    async release() { releaseCli(json(gate === 'sessions' ? [] : gate === 'create' ? session('HIDDEN_CREATED') : { cli_name: 'codex_cli' })); await tick(); await tick(); await tick() },
    get created() { return created },
  }
}

it('control: active post-Send empty Session collection still auto-creates normally', async () => {
  const f = await fixture(true); await f.release()
  await vi.waitFor(() => expect(f.created).toBe(true))
  expect(f.store.currentSessionId).toBe('HIDDEN_CREATED')
  expect(f.requests.filter(row => row.method === 'POST' && row.url.split('?')[0]!.endsWith('/sessions'))).toHaveLength(1)
})

it('control: hidden post-Send read with existing Session has no extra mutation', async () => {
  const f = await fixture(false); await f.leave(); await f.release()
  expect(f.created).toBe(false); expect(f.store.currentSessionId).toBe('A')
  expect(f.requests.filter(row => row.method === 'POST')).toEqual([{ url: '/run_sse', method: 'POST', visible: true }])
})

it('canary: expired KeepAlive post-Send caller must not auto-create or select a hidden Session', async () => {
  const f = await fixture(true); await f.leave(); await f.release()
  const observed = { created: f.created, selected: f.store.currentSessionId, visibleBody: f.el.textContent,
    hiddenPosts: f.requests.filter(row => row.method === 'POST' && !row.visible), requests: f.requests }
  console.log('REVIEW132_AUXILIARY_LEASE', JSON.stringify(observed))
  expect(observed.hiddenPosts).toEqual([])
  expect(f.created).toBe(false)
  expect(f.store.currentSessionId).not.toBe('HIDDEN_CREATED')
})

it('expires the old post-Send caller after leaving and returning to the same identity', async () => {
  const f = await fixture(true); await f.leave(); await f.returnToChat(); await f.release()
  expect(f.created).toBe(false)
  expect(f.store.currentSessionId).toBe('A')
  expect(f.requests.filter(row => row.method === 'POST')).toEqual([{ url: '/run_sse', method: 'POST', visible: true }])
})

it('expires the old post-Send caller after a synchronous Session ABA', async () => {
  const f = await fixture(true)
  f.store.selectSession('B'); f.store.selectSession('A')
  await f.release()
  expect(f.created).toBe(false)
  expect(f.store.currentSessionId).toBe('A')
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(1)
})

it('does not commit an empty collection returned after the caller becomes hidden', async () => {
  const f = await fixture(true, 'sessions'); await f.leave(); await f.release()
  expect(f.created).toBe(false)
  expect(f.store.currentSessionId).toBe('A')
  expect(f.store.sessions.map(session => session.id)).toEqual(['A'])
})

it('does not select a created Session when its already-sent POST returns after hiding', async () => {
  const f = await fixture(true, 'create')
  expect(f.created).toBe(true)
  expect(f.store.currentSessionId).toBeNull()
  await f.leave(); await f.release()
  expect(f.store.currentSessionId).toBeNull()
  expect(f.requests.filter(row => row.method === 'POST' && row.url.split('?')[0]!.endsWith('/sessions'))).toEqual([
    { url: '/apps/Owner/users/default/sessions', method: 'POST', visible: true },
  ])
})

it('allows another shared-store consumer to create normally after the old caller expires', async () => {
  const f = await fixture(true); await f.leave()
  await f.store.loadSessions('Owner')
  expect(f.created).toBe(true)
  expect(f.store.currentSessionId).toBe('HIDDEN_CREATED')
  await f.release()
  expect(f.store.currentSessionId).toBe('HIDDEN_CREATED')
  expect(f.requests.filter(row => row.method === 'POST' && row.url.split('?')[0]!.endsWith('/sessions'))).toHaveLength(1)
})
