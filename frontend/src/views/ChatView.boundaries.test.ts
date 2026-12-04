/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import type { AgentEvent } from '@/types'

const session = { id: 'boundaries', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'boundaries', created_at: 1, last_update_time: 2 }
const source = (cache_name: string) => ({ source_id: 'package', cache_name, trace_id: `trace-${cache_name}` })
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const mounted: Array<{ app: App; el: HTMLElement }> = []
beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
})
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})

async function mount(mode: 'race' | 'history' | 'turns' | 'stream' | 'snapshot-completed' | 'attach-completed' | 'snapshot-failed' | 'snapshot-cancelled' | 'attach-failed', historyEvents?: AgentEvent[]) {
  let activeReads = 0, detailReads = 0
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const saved = ['1', '2'].map(cache => ({ author: 'Soul_Agent', invocation_id: 'turn', engine_source: source(cache),
    content: { parts: [{ text: `⟦engine:${cache}/final_answer.txt⟧` }] } }))
  const run = { run_id: 'run', invocation_id: 'turn', status: 'COMPLETED', last_seq: 5, functional_status: 'PASS' }
  const snapshotMode = mode.startsWith('snapshot-') || mode.startsWith('attach-')
  const terminalStatus = mode.endsWith('failed') ? 'FAILED' : mode.endsWith('cancelled') ? 'CANCELLED' : 'COMPLETED'
  const durableText = terminalStatus === 'FAILED' ? 'REAL-FAILURE-DETAIL' : terminalStatus === 'CANCELLED' ? 'STOPPED-OUTPUT-RETAINED' : 'SNAPSHOT-DURABLE-FINAL'
  const request = vi.fn((input: RequestInfo | URL): Promise<Response> => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json((mode === 'race' && ++activeReads === 1)
      || (snapshotMode && ++activeReads <= 2) ? { ...run, status: 'RUNNING' } : null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(mode === 'stream' ? [] : [{ ...run, status: terminalStatus }]))
    if (url.endsWith(`/sessions/${session.id}`)) {
      detailReads++
      return Promise.resolve(json({ ...session, state: {}, events: mode === 'history' ? historyEvents ?? saved : mode === 'turns'
        ? [saved[0], { author: 'user', invocation_id: 'next', content: { parts: [{ text: 'next' }] } }, { ...saved[0], invocation_id: 'next' }]
        : (mode === 'race' || snapshotMode) && detailReads > 1
        ? [{ author: 'Soul_Agent', invocation_id: 'turn', content: { parts: [{ text: snapshotMode ? durableText : 'RACE-FINAL-ANSWER' }] } }] : [] }))
    }
    if (snapshotMode && url.includes('/snapshot?')) return Promise.resolve(json({
      run: { ...run, status: mode.startsWith('attach-') ? 'RUNNING' : terminalStatus }, through_seq: 1, next_after_seq: null,
      events: [{ seq: 1, event: { author: 'Soul_Agent', invocation_id: 'turn', content: { parts: [{ text: durableText }] } } }],
    }))
    if (snapshotMode && url.endsWith('/events?after_seq=1')) return mode === 'attach-failed'
      ? Promise.reject(new Error('REAL-TRANSPORT-FAILURE')) : Promise.resolve(new Response(''))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.includes('/engine/runs/')) {
      const cache = /\/runs\/(\d+)\/view/.exec(url)![1]!
      return Promise.resolve(json({ etag: cache, active: false, run: source(cache), blocks: [{ kind: 'final',
        file: '_public/final_answer.txt', text: fx.final, sha256: cache.repeat(64), mtime: '2026-11-05T00:00:00Z' }] }))
    }
    if (url === '/run_sse') return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) { controller = value } }),
      { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'run' } }))
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('.chat-input')).not.toBeNull())
  const submit = async () => {
    const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = 'once'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
    el.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(controller).toBeDefined())
  }
  return { el, request, submit, reads: () => detailReads,
    emit: (event: unknown) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`)),
    fail: () => controller.error(new Error('Synthetic connection interruption')) }
}

describe('saved/live boundary recovery', () => {
  it.each(['snapshot-completed', 'attach-completed'] as const)('does not report an empty observer as failure after %s', async mode => {
    const view = await mount(mode)
    await vi.waitFor(() => expect(view.reads()).toBe(2))
    await vi.waitFor(() => expect(view.el.textContent).toContain('SNAPSHOT-DURABLE-FINAL'))
    expect(view.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
    expect(view.el.querySelector('[data-testid="btn-stop"]')).toBeNull()
    expect(view.el.querySelectorAll('.msg.agent')).toHaveLength(1)
    expect(view.request.mock.calls.filter(([url]) => String(url).includes('/events?'))).toHaveLength(mode === 'snapshot-completed' ? 0 : 1)
    expect(view.request.mock.calls.some(([url]) => String(url) === '/run_sse')).toBe(false)
  })
  it.each(['snapshot-failed', 'snapshot-cancelled', 'attach-failed'] as const)('retains real failure or cancellation output after %s', async mode => {
    const view = await mount(mode)
    await vi.waitFor(() => expect(view.reads()).toBe(2))
    expect(view.el.textContent).toContain(mode === 'snapshot-cancelled' ? 'STOPPED-OUTPUT-RETAINED' : 'REAL-FAILURE-DETAIL')
    expect(view.el.querySelector('[data-testid="status-bar"]')?.textContent).toContain(mode === 'snapshot-cancelled' ? 'Run stopped' : 'Run failed')
    if (mode === 'attach-failed') expect(view.el.querySelector('[data-testid="stream-connection-error"]')?.textContent).toContain('REAL-TRANSPORT-FAILURE')
    else expect(view.request.mock.calls.some(([url]) => String(url).includes('/events?'))).toBe(false)
    expect(view.request.mock.calls.some(([url]) => String(url) === '/run_sse')).toBe(false)
  })
  it('re-reads fixed history when a run completes between detail and active-run reads', async () => {
    const view = await mount('race')
    await vi.waitFor(() => expect(view.el.textContent).toContain('RACE-FINAL-ANSWER'))
    expect(view.reads()).toBe(2)
    expect(view.request.mock.calls.some(([url]) => String(url).includes('/events?'))).toBe(false)
    expect(view.request.mock.calls.some(([url]) => String(url) === '/run_sse')).toBe(false)
  })
  it('renders consecutive complete replies from separate caches without a false conflict', async () => {
    const { el, request } = await mount('history')
    await vi.waitFor(() => expect(el.querySelectorAll('.msg.agent .eb-source')).toHaveLength(2))
    expect(el.textContent).not.toContain('来源冲突')
    for (const cache of ['1', '2']) expect(request.mock.calls.some(([url]) => String(url).includes(`/runs/${cache}/view?source_id=package&trace_id=trace-${cache}`))).toBe(true)
  })
  it('does not hide a repeated source card after a new user invocation', async () => {
    const { el } = await mount('turns')
    await vi.waitFor(() => expect(el.querySelectorAll('.msg.agent .eb-source')).toHaveLength(2))
  })
  it.each([{ author: 'Child' }, { branch: 'parallel.child' }, { invocation_id: 'other' }, {}])(
    'retains repeated authoritative cards in a distinct saved reply %o', async other => {
      const event: AgentEvent = { author: 'Soul_Agent', invocation_id: 'turn', engine_source: source('1'),
        content: { parts: [{ text: '⟦engine:1/final_answer.txt⟧' }] } }
      const { el } = await mount('history', [{ ...event, id: 'first' }, { ...event, ...other, id: 'second' }])
      await vi.waitFor(() => expect(el.querySelectorAll('.msg.agent .eb-source')).toHaveLength(2))
      expect(el.textContent).not.toContain('来源冲突')
    })
  it.each([{ author: 'Child' }, { branch: 'parallel.child' }, { invocation_id: 'other' }, {}])(
    'retains repeated authoritative cards in a distinct live reply %o', async other => {
      const view = await mount('stream'); await view.submit()
      const event: AgentEvent = { author: 'Soul_Agent', invocation_id: 'turn', engine_source: source('1'),
        content: { parts: [{ text: '⟦engine:1/final_answer.txt⟧' }] } }
      view.emit({ ...event, id: 'first' }); view.emit({ ...event, ...other, id: 'second' })
      await vi.waitFor(() => expect(view.el.querySelectorAll('.msg.agent .eb-source')).toHaveLength(2))
      expect(view.el.textContent).not.toContain('来源冲突')
    })
  it('keeps existing text and displays a connection failure after the observer ends', async () => {
    const view = await mount('stream'); await view.submit()
    view.emit({ author: 'Soul_Agent', invocation_id: 'turn', partial: true, content: { parts: [{ text: 'RETAINED-PARTIAL' }] } })
    await vi.waitFor(() => expect(view.el.textContent).toContain('RETAINED-PARTIAL'))
    view.fail()
    await vi.waitFor(() => expect(view.el.querySelector('[data-testid="stream-connection-error"]')?.textContent).toContain('Synthetic connection interruption'))
    expect(view.el.textContent).toContain('RETAINED-PARTIAL')
    expect(view.request.mock.calls.filter(([url]) => String(url) === '/run_sse')).toHaveLength(1)
  })
  it('keeps interleaved authors in independent live source namespaces', async () => {
    const view = await mount('stream'); await view.submit()
    for (const [author, cache] of [['Soul_Agent', '1'], ['Child', '2']]) view.emit({ author, invocation_id: 'turn',
      partial: true, engine_source: source(cache!), content: { parts: [{ text: `⟦engine:${cache}/final_answer.txt⟧` }] } })
    await vi.waitFor(() => expect(view.el.querySelectorAll('.msg.agent .eb-source')).toHaveLength(2))
    expect(view.el.textContent).not.toContain('来源冲突')
    expect(view.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(2)
  })
  it('still blocks a true source change inside the same live reply', async () => {
    const view = await mount('stream'); await view.submit()
    for (const cache of ['1', '2']) view.emit({ author: 'Soul_Agent', invocation_id: 'turn', partial: true,
      engine_source: source(cache), content: { parts: [{ text: `⟦engine:${cache}/final_answer.txt⟧` }] } })
    await vi.waitFor(() => expect(view.el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('来源冲突'))
    expect(view.el.querySelector('.msg.agent .eb-source')).toBeNull()
  })
  it('deduplicates compatible canonical and model references within the same live turn', async () => {
    const view = await mount('stream'); await view.submit()
    view.emit({ author: 'Soul_Agent', invocation_id: 'turn', engine_source: source('1'),
      host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn' },
      content: { parts: [{ text: '⟦engine:1/final_answer.txt⟧' }] } })
    view.emit({ author: 'Soul_Agent', invocation_id: 'turn', partial: true, engine_source: source('1'),
      content: { parts: [{ text: '⟦engine:1/final_answer.txt⟧' }] } })
    await vi.waitFor(() => expect(view.el.querySelectorAll('.msg.agent .eb-source')).toHaveLength(1))
    expect(view.el.textContent).not.toContain('来源冲突')
  })
})
