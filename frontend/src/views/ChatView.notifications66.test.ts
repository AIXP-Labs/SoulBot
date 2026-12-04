/** @vitest-environment jsdom */
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'

const callbacks = vi.hoisted(() => ({ deliver: null as null | ((ev: any) => void) }))
vi.mock('@/composables/useSessionStream', async () => {
  const { ref } = await import('vue')
  return { useSessionStream: (_app: unknown, _session: unknown, cb: (ev: any) => void) => {
    callbacks.deliver = cb
    return { connected: ref(false) }
  } }
})
const mounted: Array<{ app: ReturnType<typeof createApp>, el: HTMLElement }> = []
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals(); callbacks.deliver = null
})
const json = (v: unknown) => new Response(JSON.stringify(v))
const first = { agent: 'Soul_Agent', text: 'SCHEDULED_NOTICE_65', trigger_type: 'scheduled', timestamp: 100 }
const second = { ...first, timestamp: 200 }
const session = { id: 'same65', app_name: 'Soul_Agent', user_id: 'default', last_agent: 'Soul_Agent',
  title: 'Synthetic', created_at: 1, last_update_time: 200 }
const count = (el: HTMLElement, text: string) => (el.textContent ?? '').split(text).length - 1
async function fixture(saved = false, failDetail = false, deferCli = false) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'same65']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => values.set(k, v),
    removeItem: (k: string) => values.delete(k),
  } })
  const requests: Array<{ url: string, method: string }> = []
  let cliReleased = false, releaseCli: (() => void) | undefined
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') {
      if (deferCli && !cliReleased) return new Promise<Response>(resolve => { releaseCli = () => { cliReleased = true; resolve(json({ cli_name: 'codex_cli' })) } })
      return Promise.resolve(json({ cli_name: 'codex_cli' }))
    }
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other65' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1') || url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other65')) return Promise.resolve(json({ ...session, id: 'other65', state: {}, events: [{ id: 'other-ready', invocation_id: 'other', author: 'Soul_Agent', content: { parts: [{ text: 'OTHER_SESSION_READY_66' }] } }] }))
    if (url.endsWith('/sessions/same65') && failDetail) return Promise.resolve(new Response('DETAIL_NOT_COMMITTED_66', { status: 503 }))
    if (url.endsWith('/sessions/same65')) return Promise.resolve(json({ ...session, state: {}, events: [{ id: 'ready', invocation_id: 'prior', author: 'Soul_Agent', content: { role: 'model', parts: [{ text: 'READY_SAVED_65' }] } }, ...(saved ? [
      { id: 'notice-one', invocation_id: 'scheduled-one', author: 'Soul_Agent', timestamp: 100,
        content: { role: 'model', parts: [{ text: first.text }] } },
      { id: 'notice-two', invocation_id: 'scheduled-two', author: 'Soul_Agent', timestamp: 200,
        content: { role: 'model', parts: [{ text: second.text }] } },
    ] : [])] }))
    throw new Error('Unmapped synthetic GET ' + url)
  }))
  const app = createApp(ChatView); const pinia = createPinia(); app.use(pinia)
  const el = document.createElement('div'); document.body.append(el); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')?.disabled).toBe(false))
  await vi.waitFor(() => expect(callbacks.deliver).not.toBeNull())
  await vi.waitFor(() => expect(el.textContent).toContain(failDetail ? 'DETAIL_NOT_COMMITTED_66' : 'READY_SAVED_65'))
  return { el, requests, store: useSessionStore(pinia), releaseCli: () => { expect(releaseCli).toBeDefined(); releaseCli!() }, deliver: (ev: typeof first & { event_id?: string }) => callbacks.deliver!(ev) }
}
it('control: two different reminder texts both appear', async () => {
  const v = await fixture(); v.deliver(first); v.deliver({ ...second, text: 'OTHER_NOTICE_65' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(1))
  expect(count(v.el, 'OTHER_NOTICE_65')).toBe(1); expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it('control: identical notification delivered twice is deduplicated', async () => {
  const v = await fixture(); v.deliver(first); v.deliver(first)
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(1))
  expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it('control: persisted independent reminder Events both appear after reopening history', async () => {
  const v = await fixture(true)
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(2))
  expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it('counterexample: distinct scheduled occurrences with identical text must both appear live', async () => {
  const v = await fixture(); v.deliver(first); v.deliver(second)
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(2))
  expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})

it('deduplicates the same reliable ID even after another notification intervenes', async () => {
  const v = await fixture(); v.deliver({ ...first, event_id: 'one66' })
  v.deliver({ ...second, event_id: 'two66', text: 'OTHER_NOTICE_65' })
  v.deliver({ ...first, event_id: 'one66' })
  await vi.waitFor(() => expect(count(v.el, 'OTHER_NOTICE_65')).toBe(1))
  expect(count(v.el, first.text)).toBe(1)
})
it('retains different reliable IDs with identical time and text', async () => {
  const v = await fixture(); v.deliver({ ...first, event_id: 'one66' }); v.deliver({ ...first, event_id: 'two66' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(2))
})
it('retains legacy notifications with a different author', async () => {
  const v = await fixture(); v.deliver(first); v.deliver({ ...first, agent: 'Child' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(2))
})
it('retains legacy notifications with a different trigger', async () => {
  const v = await fixture(); v.deliver(first); v.deliver({ ...first, trigger_type: 'message' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(2))
})
it('seeds only committed history IDs so late delivery does not duplicate stored material', async () => {
  const v = await fixture(true); v.deliver({ ...first, event_id: 'extra66', text: 'OTHER_NOTICE_65' })
  v.deliver({ ...first, event_id: 'notice-one', timestamp: 300 })
  await vi.waitFor(() => expect(count(v.el, 'OTHER_NOTICE_65')).toBe(1))
  expect(count(v.el, first.text)).toBe(2)
})
it('isolates notification identity after switching Session', async () => {
  const v = await fixture(); v.deliver({ ...first, event_id: 'same-wire-id' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(1))
  v.store.selectSession('other65')
  await vi.waitFor(() => expect(count(v.el, 'OTHER_SESSION_READY_66')).toBe(1))
  v.deliver({ ...first, event_id: 'same-wire-id' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(1))
})

it('does not seed IDs from a failed uncommitted history read', async () => {
  const v = await fixture(true, true)
  v.deliver({ ...first, event_id: 'notice-one' })
  await vi.waitFor(() => expect(count(v.el, first.text)).toBe(1))
  expect(v.requests.every(request => request.method === 'GET')).toBe(true)
})

it('binds committed history IDs to its verified app before auxiliary sidebar identity initializes', async () => {
  const v = await fixture(true, false, true)
  expect(v.store.currentApp).toBeNull()
  v.releaseCli()
  await vi.waitFor(() => expect(v.store.currentApp).toBe('Soul_Agent'))
  v.deliver({ ...first, event_id: 'extra66', text: 'OTHER_NOTICE_65' })
  v.deliver({ ...first, event_id: 'notice-one', timestamp: 300 })
  await vi.waitFor(() => expect(count(v.el, 'OTHER_NOTICE_65')).toBe(1))
  expect(count(v.el, first.text)).toBe(2)
})
