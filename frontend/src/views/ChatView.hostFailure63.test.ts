/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})
const json = (value: unknown) => new Response(JSON.stringify(value))
const event = (id: string, author: string, text: string, partial = false): AgentEvent => ({
  id, author, invocation_id: 'one-invocation', partial, content: { role: 'model', parts: [{ text }] },
})
const first = event('owner-p1', 'Soul_Agent', 'OWNER_UNFINISHED_ONE\n', true)
const child = event('child-final', 'Child', 'CHILD_SAVED_FINAL')
const second = event('owner-p2', 'Soul_Agent', 'OWNER_UNFINISHED_TWO\n', true)
const complete = event('owner-final', 'Soul_Agent', 'OWNER_CANONICAL_FINAL')
const failure: AgentEvent = { id: 'rpc-failure', author: 'Soul_Agent', invocation_id: 'one-invocation',
  error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'RECORDED_RPC_FAILURE' }
const user: AgentEvent = { id: 'user-request', author: 'user', invocation_id: 'one-invocation',
  content: { role: 'user', parts: [{ text: 'USER_REQUEST' }] } }
const session = { id: 'same', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'same', created_at: 1, last_update_time: 2 }
const count = (el: HTMLElement, text: string) => (el.textContent ?? '').split(text).length - 1
interface Options {
  liveReady?: string
  errorCode?: 'ACP_PROMPT_INTERRUPTED' | 'RUN_FAILED' | 'RUN_ENDED_WITHOUT_FINAL' | 'UNRELATED_FAILURE'
  journal?: AgentEvent[]
  saved?: AgentEvent[]
  pageSize?: number
  failPage?: number
  deferPage?: number
  failDetail?: boolean
  reload?: boolean
}

async function fixture(options: Options = {}) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('EventSource', class { close() {} })
  const code = options.errorCode ?? 'ACP_PROMPT_INTERRUPTED'
  const hostFailure = code !== 'ACP_PROMPT_INTERRUPTED'
  const finalError = { ...failure, author: hostFailure ? 'system' : failure.author, error_code: code }
  const previous = { ...complete, id: 'previous-final62', invocation_id: 'previous-inv62', content: { role: 'model', parts: [{ text: 'PREVIOUS_SAVED_FINAL62' }] } }
  const journal = options.journal ?? [first, second, finalError]
  const saved = [previous, ...(options.saved ?? (hostFailure ? [] : [finalError]))]
  const terminal = { run_id: 'failed-run', invocation_id: 'one-invocation', status: 'FAILED',
    started_at: 1, ended_at: 2, last_seq: journal.length, terminal_seq: journal.length,
    canonical_event_id: 'rpc-failure', finalized_at: 2, error_code: code,
    functional_status: 'UNVERIFIED', functional_error_code: null }
  let finished = options.reload ?? false, detailReads = 0
  let finishStream: (() => void) | undefined, releaseSnapshot: (() => void) | undefined
  const requests: Array<{ url: string; method: string }> = []
  const pages: Array<{ after: number; through: string | null }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.includes('/sessions/other/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, id: 'other', state: {},
      events: [event('other-final', 'Soul_Agent', 'OTHER_SESSION_BODY')] }))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(finished ? [terminal] : []))
    if (url.endsWith('/sessions/same')) {
      detailReads++
      if (finished && options.failDetail) return Promise.resolve(new Response('DETAIL_UNAVAILABLE', { status: 503 }))
      return Promise.resolve(json({ ...session, state: {}, events: finished ? [user, ...saved] : [previous] }))
    }
    if (url.includes('/snapshot?')) {
      const query = new URL(url, 'http://fixture.invalid').searchParams
      const after = Number(query.get('after_seq')), through = query.get('through_seq')
      pages.push({ after, through })
      const end = Math.min(journal.length, after + (options.pageSize ?? journal.length))
      const response = () => options.failPage === after
        ? new Response('SNAPSHOT_PAGE_UNAVAILABLE', { status: 503 })
        : json({ run: terminal, through_seq: journal.length, next_after_seq: end < journal.length ? end : null,
          events: journal.slice(after, end).map((item, index) => ({ seq: after + index + 1, event: item })) })
      if (options.deferPage === after) return new Promise<Response>(resolve => { releaseSnapshot = () => resolve(response()) })
      return Promise.resolve(response())
    }
    if (url === '/run_sse') return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        const push = (item: AgentEvent, index: number) => controller.enqueue(new TextEncoder().encode(
          `id: ${index + 1}\ndata: ${JSON.stringify(item)}\n\n`))
        journal.slice(0, -1).forEach(push)
        finishStream = () => { finished = true; push(journal[journal.length - 1]!, journal.length - 1); controller.close() }
        init?.signal?.addEventListener('abort', () => {
          try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ }
        }, { once: true })
      },
    }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'failed-run' } }))
    if (url.includes('/engine/runs/')) {
      return Promise.resolve(new Response('No unbound source reads', { status: 404 }))
    }
    throw new Error('Unexpected live recovery request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('.chat-input')).not.toBeNull())
  if (!options.reload) {
    await vi.waitFor(() => expect(count(el, 'PREVIOUS_SAVED_FINAL62')).toBe(1))
    await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')!.disabled).toBe(false))
    const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = 'USER_REQUEST'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
    el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(finishStream).toBeDefined())
    await vi.waitFor(() => expect(el.textContent).toContain(options.liveReady ?? 'OWNER_UNFINISHED_TWO'))
  }
  return { el, requests, pages, store: useSessionStore(pinia),
    finish() { expect(finishStream).toBeDefined(); finishStream!() },
    get recoveryPending() { return releaseSnapshot !== undefined },
    get detailReads() { return detailReads },
    release() { expect(releaseSnapshot).toBeDefined(); releaseSnapshot!() },
  }
}


// Same four review62 shapes plus the other official Host failure contract.
it.each(['ACP_PROMPT_INTERRUPTED', 'RUN_FAILED', 'RUN_ENDED_WITHOUT_FINAL'] as const)('restores recorded Owner journal on reload after %s', async errorCode => {
  const v = await fixture({ reload: true, errorCode })
  await vi.waitFor(() => expect(v.el.textContent).toContain('OWNER_UNFINISHED_TWO'))
  expect(count(v.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(v.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  expect(count(v.el, 'PREVIOUS_SAVED_FINAL62')).toBe(1); expect(v.el.textContent).toContain('Run failed.')
  expect(v.pages).toHaveLength(1); expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it.each(['ACP_PROMPT_INTERRUPTED', 'RUN_FAILED', 'RUN_ENDED_WITHOUT_FINAL'] as const)('does not erase received Owner journal at Send settlement after %s', async errorCode => {
  const v = await fixture({ errorCode })
  expect(count(v.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(v.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  v.finish(); await vi.waitFor(() => expect(v.pages).toHaveLength(1))
  await vi.waitFor(() => expect(count(v.el, 'PREVIOUS_SAVED_FINAL62')).toBe(1))
  expect(count(v.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(v.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  expect(v.el.textContent).toContain('Run failed.')
  expect(v.requests.filter(r => r.method === 'POST')).toEqual([{ url: '/run_sse', method: 'POST' }])
})
it.each([0, 2])('keeps received Host-failed body when journal page after=%s cannot be read', async failPage => {
  const v = await fixture({ errorCode: 'RUN_FAILED', pageSize: 2, failPage }); v.finish()
  await vi.waitFor(() => expect(v.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(v.el.textContent).toContain('SNAPSHOT_PAGE_UNAVAILABLE')
  expect(count(v.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(v.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  expect(count(v.el, 'PREVIOUS_SAVED_FINAL62')).toBe(1)
  expect(v.requests.filter(r => r.method === 'POST')).toHaveLength(1)
})
it('prefers saved exact Owner canonical over its partials for a Host exception', async () => {
  const host: AgentEvent = { ...failure, author: 'system', error_code: 'RUN_FAILED' }
  const v = await fixture({ errorCode: 'RUN_FAILED', liveReady: 'OWNER_UNFINISHED_ONE', journal: [first, complete, host], saved: [complete] }); v.finish()
  await vi.waitFor(() => expect(v.pages).toHaveLength(1))
  await vi.waitFor(() => expect(count(v.el, 'OWNER_CANONICAL_FINAL')).toBe(1))
  expect(count(v.el, 'OWNER_UNFINISHED_ONE')).toBe(0); expect(count(v.el, 'PREVIOUS_SAVED_FINAL62')).toBe(1)
})
it('does not publish delayed Host-failed replay into another Session', async () => {
  const v = await fixture({ errorCode: 'RUN_FAILED', deferPage: 0 }); v.finish()
  await vi.waitFor(() => expect(v.recoveryPending).toBe(true))
  v.store.selectSession('other'); await vi.waitFor(() => expect(v.el.textContent).toContain('OTHER_SESSION_BODY'))
  v.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(count(v.el, 'OTHER_SESSION_BODY')).toBe(1); expect(count(v.el, 'OWNER_UNFINISHED_ONE')).toBe(0)
  expect(v.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})
it('keeps partial/canonical source conflicts fail-closed on the new Host failure path', async () => {
  const source = (cache: string) => ({ source_id: 'owned-package', cache_name: cache, trace_id: `trace-${cache}` })
  const prefix = { ...first, engine_source: source('1') }
  const canonical = { ...complete, engine_source: source('2'), content: { parts: [{ text: '⟦engine:2/node.01.Start.v1.txt⟧' }] } }
  const host = { ...failure, author: 'system', error_code: 'RUN_FAILED' }
  const v = await fixture({ errorCode: 'RUN_FAILED', liveReady: 'OWNER_UNFINISHED_ONE', journal: [prefix, canonical, host], saved: [canonical] }); v.finish()
  await vi.waitFor(() => expect(v.pages).toHaveLength(1))
  await vi.waitFor(() => expect(v.el.textContent).toContain('来源冲突'))
  expect(v.el.querySelector('.msg.agent .eb-source')).toBeNull()
  expect(v.requests.some(r => r.url.includes('/engine/runs/2/view'))).toBe(false)
})
it('does not turn an unrelated FAILED metadata code into an automatic journal merge', async () => {
  const v = await fixture({ reload: true, errorCode: 'UNRELATED_FAILURE', saved: [complete] })
  await vi.waitFor(() => expect(v.el.textContent).toContain('OWNER_CANONICAL_FINAL'))
  expect(v.pages).toHaveLength(0); expect(count(v.el, 'OWNER_CANONICAL_FINAL')).toBe(1)
  expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
