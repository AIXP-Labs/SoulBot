/** @vitest-environment jsdom */
import { createApp, nextTick, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value))
type Outcome = 'list-503' | 'list-network' | 'detail-503' | 'success' | 'initial-503'

async function mountRestore(outcome: Outcome) {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'synthetic']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'synthetic', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: 'synthetic restored run', created_at: 1, last_update_time: 2 }
  const old = { id: 'prior', author: 'Owner', invocation_id: 'prior', content: { parts: [{ text: 'PRIOR_SAVED_BODY' }] } }
  const canonical = { id: 'canonical', author: 'Owner', invocation_id: 'current', partial: false, content: { parts: [{ text: 'RECEIVED_FINAL_BODY' }] } }
  const run = { run_id: 'restored', invocation_id: 'current', status: 'RUNNING', last_seq: 0, started_at: 1 }
  let activeReads = 0, finalized = false, detailReads = 0, controller!: ReadableStreamDefaultController<Uint8Array>
  let releaseMetadata: (() => void) | undefined
  let streamClosed = false, terminalProofSent = false
  const requests: { url: string; method: string }[] = []
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, state: {}, events: [{ ...old, content: { parts: [{ text: 'OTHER_SESSION_BODY' }] } }] }))
    if (url.includes('/sessions/other/active-run')) return Promise.resolve(json(null))
    if (url.includes('/sessions/other/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/synthetic')) {
      detailReads++
      if (outcome === 'initial-503' || finalized && outcome === 'detail-503') return Promise.resolve(new Response('detail unavailable', { status: 503 }))
      return Promise.resolve(json({ ...session, state: {}, events: [old, { id: 'request', author: 'user', invocation_id: 'current', content: { parts: [{ text: 'current request' }] } }, ...(finalized ? [canonical] : [])] }))
    }
    if (url.endsWith('/active-run')) return Promise.resolve(json(++activeReads <= 2 ? run : null))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run, through_seq: 0, events: [], next_after_seq: null }))
    if (url.endsWith('/events?after_seq=0')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) { controller = value } })))
    if (url.endsWith('/runs?limit=1') && streamClosed && !terminalProofSent) {
      terminalProofSent = true
      return Promise.resolve(json([{ ...run, status: 'COMPLETED', functional_status: 'PASS' }]))
    }
    if (url.endsWith('/runs?limit=1')) return new Promise<Response>((resolve, reject) => { releaseMetadata = () => {
      finalized = true
      if (outcome === 'list-network') reject(new TypeError('synthetic connection failure'))
      else resolve(outcome === 'list-503' ? new Response('metadata unavailable', { status: 503 }) : json([{ ...run, status: 'COMPLETED', functional_status: 'PASS' }]))
    } })
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    throw new Error('Unexpected synthetic GET ' + url)
  }))
  const el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia(), app = createApp(ChatView); app.use(pinia); app.mount(el); mounted.push({ app, el })
  const finish = async () => {
    await vi.waitFor(() => expect(controller).toBeDefined())
    streamClosed = true
    controller.enqueue(new TextEncoder().encode(`id: 1\ndata: ${JSON.stringify(canonical)}\n\n`)); controller.close()
    await vi.waitFor(() => expect(releaseMetadata).toBeDefined())
    expect(el.textContent).toContain('RECEIVED_FINAL_BODY')
  }
  return { el, finish, release: () => releaseMetadata!(), store: useSessionStore(pinia), requests, detailReads: () => detailReads }
}

it.each(['list-503', 'list-network', 'detail-503'] as const)('retains saved history and restored final body after a late %s', async outcome => {
  const view = await mountRestore(outcome); await view.finish(); view.release()
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]') ?? view.el.querySelector('.msg.error')).not.toBeNull())
  expect(view.el.textContent).toContain('PRIOR_SAVED_BODY')
  expect(view.el.textContent).toContain('RECEIVED_FINAL_BODY')
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull()
  expect(view.el.querySelector('.msg.error')).toBeNull()
  expect(view.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
  expect(view.requests.every(row => row.method === 'GET')).toBe(true)
})

it('still uses fixed completed history after successful metadata reads', async () => {
  const view = await mountRestore('success'); await view.finish(); view.release()
  await vi.waitFor(() => expect(view.detailReads()).toBeGreaterThan(1))
  expect(view.el.textContent).toContain('PRIOR_SAVED_BODY'); expect(view.el.textContent).toContain('RECEIVED_FINAL_BODY')
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})

it('reports a genuine initial history read failure instead of an empty successful chat', async () => {
  const view = await mountRestore('initial-503')
  await vi.waitFor(() => expect(view.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})

it('does not leak a late postprocessing error into the next session', async () => {
  const view = await mountRestore('list-503'); await view.finish(); view.store.selectSession('other')
  await vi.waitFor(() => expect(view.el.textContent).toContain('OTHER_SESSION_BODY'))
  view.release(); await nextTick()
  expect(view.el.textContent).toContain('OTHER_SESSION_BODY')
  expect(view.el.textContent).not.toContain('RECEIVED_FINAL_BODY')
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})
