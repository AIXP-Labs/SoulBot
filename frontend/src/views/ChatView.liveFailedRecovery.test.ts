/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { webcrypto } from 'node:crypto'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent, EngineSource } from '@/types'
import engine from '@/utils/__fixtures__/help20_publication.json'
import visibility from '@/utils/__fixtures__/help24_visibility.json'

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
  journal?: AgentEvent[]
  saved?: AgentEvent[]
  pageSize?: number
  failPage?: number
  deferPage?: number
  failDetail?: boolean
  reload?: boolean
  engineProof?: { source: EngineSource; blocks: typeof engine.blocks }
}

async function fixture(options: Options = {}) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
  const journal = options.journal ?? [first, child, second, failure]
  const saved = options.saved ?? journal.filter(item => !item.partial)
  const terminal = { run_id: 'failed-run', invocation_id: 'one-invocation', status: 'FAILED',
    started_at: 1, ended_at: 2, last_seq: journal.length, terminal_seq: journal.length,
    canonical_event_id: 'rpc-failure', finalized_at: 2, error_code: 'ACP_PROMPT_INTERRUPTED',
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
      return Promise.resolve(json({ ...session, state: {}, events: finished ? [user, ...saved] : [] }))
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
      if (options.engineProof) {
        const query = new URL(url, 'http://fixture.invalid').searchParams
        expect(query.get('source_id')).toBe(options.engineProof.source.source_id)
        expect(query.get('trace_id')).toBe(options.engineProof.source.trace_id)
        return Promise.resolve(json({ etag: 'proof', active: false, run: options.engineProof.source, blocks: options.engineProof.blocks }))
      }
      return Promise.resolve(new Response('No unbound source reads', { status: 404 }))
    }
    throw new Error('Unexpected live recovery request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('.chat-input')).not.toBeNull())
  if (!options.reload) {
    await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')!.disabled).toBe(false))
    const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = 'USER_REQUEST'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
    el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(finishStream).toBeDefined())
    await vi.waitFor(() => expect(el.textContent).toContain('CHILD_SAVED_FINAL'))
  }
  return { el, requests, pages, store: useSessionStore(pinia),
    finish() { expect(finishStream).toBeDefined(); finishStream!() },
    get recoveryPending() { return releaseSnapshot !== undefined },
    get detailReads() { return detailReads },
    release() { expect(releaseSnapshot).toBeDefined(); releaseSnapshot!() },
  }
}

it('keeps the existing failed reload Owner/Child recovery control', async () => {
  const view = await fixture({ reload: true })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_UNFINISHED_TWO'))
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1)
  expect(view.requests.every(row => row.method === 'GET')).toBe(true)
})

it('does not erase already displayed Owner partials after a newly sent Run fails (review50)', async () => {
  const view = await fixture()
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  view.finish(); await vi.waitFor(() => expect(view.detailReads).toBe(2)); await nextTick()
  await vi.waitFor(() => expect(view.pages).toHaveLength(1))
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1); expect(count(view.el, 'RECORDED_RPC_FAILURE')).toBe(1)
  expect(view.requests.filter(row => row.method === 'POST')).toEqual([{ url: '/run_sse', method: 'POST' }])
})

it('keeps live text until every snapshot page is ready and publishes each reply exactly once', async () => {
  const view = await fixture({ pageSize: 2, deferPage: 2 }); view.finish()
  await vi.waitFor(() => expect(view.recoveryPending).toBe(true))
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  view.release()
  await vi.waitFor(() => expect(count(view.el, 'RECORDED_RPC_FAILURE')).toBe(1))
  expect(view.pages).toEqual([{ after: 0, through: null }, { after: 2, through: '4' }])
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1)
})

it.each([0, 2])('retains current live replies if recovery page after=%s fails', async failPage => {
  const view = await fixture({ pageSize: 2, failPage }); view.finish()
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'OWNER_UNFINISHED_TWO')).toBe(1)
  expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1); expect(count(view.el, 'RECORDED_RPC_FAILURE')).toBe(1)
  expect(view.el.textContent).toContain('SNAPSHOT_PAGE_UNAVAILABLE')
  expect(view.requests.filter(row => row.method === 'POST')).toHaveLength(1)
})

it('retains live replies and reports a post-send detail error independently', async () => {
  const view = await fixture({ failDetail: true }); view.finish()
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1); expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1)
  expect(view.el.textContent).toContain('DETAIL_UNAVAILABLE')
})

it('prefers a stored Owner canonical rewrite without duplicating its partial or Child', async () => {
  const view = await fixture({ journal: [first, child, complete, failure] }); view.finish()
  await vi.waitFor(() => expect(view.pages).toHaveLength(1))
  await vi.waitFor(() => expect(count(view.el, 'OWNER_CANONICAL_FINAL')).toBe(1))
  expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(0); expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1)
})

it('preserves a parallel saved reply and an older invocation without covering the default Owner partials', async () => {
  const parallel = { ...complete, id: 'parallel-final', branch: 'parallel.child', content: { parts: [{ text: 'PARALLEL_SAVED_BODY' }] } }
  const older = { ...complete, id: 'older-final', invocation_id: 'older-turn', content: { parts: [{ text: 'OLDER_SAVED_BODY' }] } }
  const view = await fixture({ journal: [first, parallel, child, second, failure], saved: [older, parallel, child, failure] })
  view.finish(); await vi.waitFor(() => expect(count(view.el, 'OLDER_SAVED_BODY')).toBe(1))
  expect(count(view.el, 'PARALLEL_SAVED_BODY')).toBe(1); expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(1)
  expect(count(view.el, 'OWNER_UNFINISHED_TWO')).toBe(1); expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1)
})

it('cannot publish a late recovery after the Session changes', async () => {
  const view = await fixture({ deferPage: 0 }); view.finish()
  await vi.waitFor(() => expect(view.recoveryPending).toBe(true))
  view.store.selectSession('other'); await vi.waitFor(() => expect(view.el.textContent).toContain('OTHER_SESSION_BODY'))
  view.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(count(view.el, 'OTHER_SESSION_BODY')).toBe(1); expect(count(view.el, 'OWNER_UNFINISHED_ONE')).toBe(0)
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})

it('cannot wash a partial/canonical source conflict while recovering the live failure', async () => {
  const source = (cache: string) => ({ source_id: 'owned-package', cache_name: cache, trace_id: `trace-${cache}` })
  const partial = { ...first, engine_source: source('1') }
  const canonical = { ...complete, engine_source: source('2'), content: { parts: [{ text: '⟦engine:2/node.01.Start.v1.txt⟧' }] } }
  const view = await fixture({ journal: [partial, child, canonical, failure] }); view.finish()
  await vi.waitFor(() => expect(view.pages).toHaveLength(1))
  await vi.waitFor(() => expect(view.el.textContent).toContain('来源冲突'))
  expect(view.el.querySelector('.msg.agent .eb-source')).toBeNull()
  expect(view.requests.some(row => row.url.includes('/engine/runs/2/view'))).toBe(false)
})

it.each(['opaque-report', 'open-report'])('post-send failure keeps Host %s placement and source order after a canonical rewrite', async id => {
  vi.stubGlobal('crypto', webcrypto)
  const row = visibility.cases.find(item => item.id === id)!
  const events = structuredClone(row.detail.events) as unknown as AgentEvent[]
  const canonical = events.find(item => !item.host_publication)!
  const supplement = events.find(item => item.host_publication)!
  canonical.invocation_id = 'one-invocation'
  supplement.invocation_id = 'one-invocation'
  supplement.host_publication = { ...supplement.host_publication!, invocation_id: 'one-invocation',
    session_id: 'same', run_id: 'failed-run' }
  const prefix: AgentEvent = { ...canonical, id: 'replaced-live-prefix', partial: true,
    content: { parts: [{ text: 'DISCARDED_STREAM_PREFIX' }] } }
  const raw = JSON.stringify([canonical, supplement])
  const view = await fixture({ journal: [prefix, child, canonical, supplement, failure],
    engineProof: { source: canonical.engine_source!, blocks: engine.blocks } })
  view.finish()
  const sources = () => Array.from(view.el.querySelectorAll('.chat-messages .msg.agent .eb-source'), item =>
    /来源\s+(\S+)/.exec(item.textContent ?? '')?.[1]?.replace('_public/', ''))
  await vi.waitFor(() => expect(sources()).toEqual(row.expected_display_order))
  expect(new Set(sources()).size).toBe(row.expected_display_order.length)
  expect(Array.from(view.el.querySelectorAll('.msg.agent')).filter(item => item.querySelector('.eb-source')))
    .toHaveLength(row.placement === 'independent' ? 2 : 1)
  expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1)
  expect(view.el.textContent).not.toContain('DISCARDED_STREAM_PREFIX')
  expect(JSON.stringify([canonical, supplement])).toBe(raw)
  expect(view.requests.filter(request => request.method === 'POST')).toHaveLength(1)
})
