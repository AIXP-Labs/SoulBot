/** @vitest-environment jsdom */
import { createApp, defineComponent, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
beforeEach(() => { vi.useFakeTimers(); Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' }) })
afterEach(async () => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  await nextTick(); vi.useRealTimers(); vi.unstubAllGlobals()
})
const json = (value: unknown) => new Response(JSON.stringify(value))
const session = { id: 'snapshot60', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'snapshot60', created_at: 1, last_update_time: 2 }
const active = { run_id: 'active60', invocation_id: 'inv60', status: 'RUNNING', session_app: 'Soul_Agent',
  session_user: 'default', session_id: session.id, source_channel: 'web', owner_instance_id: 'fixture60',
  started_at: 3, ended_at: null, finalized_at: null, last_seq: 2, terminal_seq: null, canonical_event_id: null,
  error_code: null, functional_status: 'UNVERIFIED', functional_error_code: null }
const old = { id: 'old60', invocation_id: 'old-inv60', author: 'Soul_Agent', partial: false,
  content: { role: 'model', parts: [{ text: 'PREVIOUS_SAVED_BODY_60' }] } }
const partial = (id: number, text: string) => ({ id: 'partial60-' + id, invocation_id: active.invocation_id,
  author: 'Soul_Agent', partial: true, content: { role: 'model', parts: [{ text }] } })

async function fixture(mode: 'healthy' | 'first503' | 'page503' | 'delayed503') {
  const storage = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (k: string) => storage.get(k) ?? null, setItem: (k: string, v: string) => storage.set(k, v), removeItem: (k: string) => storage.delete(k),
  } })
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('EventSource', class { onopen = null; onerror = null; onmessage = null; close() {} })
  const requests: Array<{ url: string; method: string }> = [], errors: string[] = []
  let snapshots = 0, failed = false, failNext = false, release!: () => void
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other60' }]))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.includes('/sessions/other60/active-run')) return Promise.resolve(json(null))
    if (url.includes('/sessions/other60/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other60')) return Promise.resolve(json({ ...session, id: 'other60', state: {},
      events: [{ ...old, content: { role: 'model', parts: [{ text: 'OTHER_SESSION_60' }] } }] }))
    if (url.endsWith('/active-run')) return Promise.resolve(json(active))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([active]))
    if (url.endsWith('/sessions/snapshot60')) return Promise.resolve(json({ ...session, state: {}, events: [old] }))
    if (url.includes('/runs/active60/snapshot?')) {
      snapshots++
      const after = Number(new URL(url, 'http://fixture').searchParams.get('after_seq'))
      if (failNext || !failed && mode !== 'healthy' && (mode !== 'page503' || after === 1)) {
        failNext = false
        failed = true
        if (mode === 'delayed503') return new Promise<Response>(resolve => { release = () => resolve(new Response('ONE_TRANSIENT_SNAPSHOT_503', { status: 503 })) })
        return Promise.resolve(new Response('ONE_TRANSIENT_SNAPSHOT_503', { status: 503 }))
      }
      return Promise.resolve(json({ run: active, through_seq: 2, next_after_seq: after === 0 ? 1 : null,
        events: [{ seq: after + 1, event: partial(after + 1, after === 0 ? 'CURRENT_ACTIVE_' : 'BODY_60') }] }))
    }
    if (url.includes('/runs/active60/events?after_seq=2')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
      init?.signal?.addEventListener('abort', () => { try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* closed */ } }, { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': active.run_id } }))
    throw new Error('Unexpected GET-only fixture request ' + url)
  }))
  const visible = ref(true)
  const Root = defineComponent({ setup: () => () => h(KeepAlive, {}, () => visible.value ? h(ChatView) : h('div')) })
  const pinia = createPinia(), app = createApp(Root), el = document.createElement('div')
  app.config.errorHandler = error => errors.push(String(error)); app.use(pinia)
  document.body.append(el); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(snapshots).toBeGreaterThan(0))
  if (mode !== 'delayed503') await vi.waitFor(() => expect(el.textContent).toContain(mode === 'healthy' ? 'CURRENT_ACTIVE_BODY_60' : 'ONE_TRANSIENT_SNAPSHOT_503'))
  return { el, errors, requests, visible, failNextSnapshot: () => { failNext = true }, store: useSessionStore(pinia), release: () => release(),
    count: (fragment: string) => requests.filter(r => r.url.includes(fragment)).length,
    mutations: () => requests.filter(r => r.method !== 'GET'), oldCount: () => (el.textContent?.split('PREVIOUS_SAVED_BODY_60').length ?? 1) - 1 }
}

it('keeps a healthy initial snapshot paginated and observed exactly once', async () => {
  const v = await fixture('healthy'); await vi.advanceTimersByTimeAsync(16000)
  expect(v.count('/snapshot?')).toBe(2); expect(v.count('/events?')).toBe(1)
  expect(v.oldCount()).toBe(1); expect(v.el.querySelector('[data-testid="btn-stop"]')).not.toBeNull()
  expect(v.mutations()).toEqual([]); expect(v.errors).toEqual([])
})
it.each(['first503', 'page503'] as const)('retries pre-observer %s via bounded same-id fallback without execution replay (review59)', async mode => {
  const v = await fixture(mode); expect(v.oldCount()).toBe(1)
  expect(v.count('/events?')).toBe(0); expect(v.el.textContent).not.toContain('CURRENT_ACTIVE_')
  await vi.advanceTimersByTimeAsync(16000)
  expect(v.el.textContent).toContain('CURRENT_ACTIVE_BODY_60'); expect(v.count('/events?')).toBe(1)
  expect(v.count('/snapshot?')).toBe(mode === 'first503' ? 3 : 4); expect(v.oldCount()).toBe(1)
  expect(v.el.querySelector('[data-testid="btn-stop"]')).not.toBeNull()
  expect(v.mutations()).toEqual([]); expect(v.errors).toEqual([])
})
it('retains explicit foreground recovery before the fallback deadline', async () => {
  const v = await fixture('first503'); document.dispatchEvent(new Event('visibilitychange'))
  await vi.waitFor(() => expect(v.el.textContent).toContain('CURRENT_ACTIVE_BODY_60'))
  expect(v.count('/events?')).toBe(1); expect(v.oldCount()).toBe(1); expect(v.mutations()).toEqual([])
})
it('cannot apply a late snapshot failure or retry it into a different Session', async () => {
  const v = await fixture('delayed503'); v.store.selectSession('other60')
  await vi.waitFor(() => expect(v.el.textContent).toContain('OTHER_SESSION_60'))
  v.release(); await vi.advanceTimersByTimeAsync(16000)
  expect(v.el.textContent).not.toContain('ONE_TRANSIENT_SNAPSHOT_503'); expect(v.el.textContent).not.toContain('CURRENT_ACTIVE_')
  expect(v.count('/runs/active60/snapshot?')).toBe(1); expect(v.count('/runs/active60/events?')).toBe(0)
  expect(v.mutations()).toEqual([]); expect(v.errors).toEqual([])
})
it('retries re-entry snapshot failure even when the kept-alive component previously observed the same Run id', async () => {
  const v = await fixture('healthy'); expect(v.count('/events?')).toBe(1)
  v.visible.value = false; await nextTick()
  v.failNextSnapshot(); v.visible.value = true; await nextTick()
  await vi.waitFor(() => expect(v.el.textContent).toContain('ONE_TRANSIENT_SNAPSHOT_503'))
  await vi.advanceTimersByTimeAsync(16000)
  expect(v.el.textContent).toContain('CURRENT_ACTIVE_BODY_60'); expect(v.count('/events?')).toBe(2)
  expect(v.oldCount()).toBe(1); expect(v.mutations()).toEqual([]); expect(v.errors).toEqual([])
})
