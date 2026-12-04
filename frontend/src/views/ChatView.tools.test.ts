/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, type App } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import type { AgentEvent } from '@/types'

const session = { id: 'tools-session', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'tool projection', created_at: 1, last_update_time: 2 }
const call: AgentEvent = { id: 'call-event', author: 'Soul_Agent', invocation_id: 'tools-turn', timestamp: 2,
  content: { role: 'model', parts: [{ function_call: { id: 'lookup-id', name: 'lookup', args: { nested: { left: 17, right: 25 } } } }] } }
const result: AgentEvent = { id: 'result-event', author: 'Soul_Agent', invocation_id: 'tools-turn', timestamp: 3,
  content: { role: 'user', parts: [{ function_response: { id: 'lookup-id', name: 'lookup', response: { value: 42, nested: ['complete', '<img src=x onerror=alert(1)>'] } } }] } }
const final: AgentEvent = { id: 'final', author: 'Soul_Agent', invocation_id: 'tools-turn', timestamp: 4,
  content: { parts: [{ text: 'prefix final answer' }] } }
const tools = [call, { ...call, id: 'call-alias' }, result, result]
const mounted: Array<{ app: App; element: HTMLDivElement }> = []

function json(value: unknown) { return new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } }) }
function mount() {
  const element = document.createElement('div'); document.body.append(element)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(element)
  mounted.push({ app, element }); return element
}
function checkCards(element: HTMLElement, calls = 1, responses = 1) {
  expect(element.querySelectorAll('.msg.tool-call')).toHaveLength(calls)
  expect(element.querySelectorAll('.msg.tool-response')).toHaveLength(responses)
  expect(element.querySelector('.msg.tool-call .tool-detail')?.textContent).toContain('"left": 17')
  const text = element.querySelector('.msg.tool-response .tool-detail')?.textContent ?? ''
  expect(JSON.parse(text)).toEqual({ value: 42, nested: ['complete', '<img src=x onerror=alert(1)>'] })
  expect(element.querySelector('.msg.tool-response img')).toBeNull()
  const cards = [...element.querySelectorAll('.msg.tool-call, .msg.tool-response')]
  expect(cards[0]?.classList.contains('tool-call')).toBe(true)
  expect(cards[1]?.classList.contains('tool-response')).toBe(true)
}

beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key), clear: () => values.clear(), key: () => null,
    get length() { return values.size },
  } })
  vi.stubGlobal('EventSource', class { onopen = null; onerror = null; onmessage = null; close() {} })
})
afterEach(() => {
  for (const item of mounted.splice(0)) { item.app.unmount(); item.element.remove() }
  vi.unstubAllGlobals()
})

it('restores typed tool objects once on history refresh without merging owners, branches or invocations', async () => {
  const variants = [
    { ...call, id: 'branch-event', branch: 'parallel' },
    { ...call, id: 'author-event', author: 'Other_Agent' },
    { ...call, id: 'turn-event', invocation_id: 'another-turn' },
  ]
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'test' }))
    if (url.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/tools-session')) return Promise.resolve(json({ ...session, state: {}, events: [...tools, ...variants, final] }))
    throw new Error(`Unexpected fetch: ${url}`)
  }))
  const first = mount()
  await vi.waitFor(() => checkCards(first, 4))
  expect(first.querySelector('.msg.tool-call .tool-summary')?.textContent).toContain('lookup')
  mounted[0]!.app.unmount(); mounted[0]!.element.remove(); mounted.shift()
  const refreshed = mount()
  await vi.waitFor(() => checkCards(refreshed, 4))
})

it('renders active snapshot and live tool events once while final replay keeps its partial prefix once', async () => {
  const run = { run_id: 'tool-run', invocation_id: 'tools-turn', status: 'RUNNING', started_at: 1, last_seq: 4,
    terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null }
  let finished = false
  let finishLive: (() => void) | undefined
  let closeLive: (() => void) | undefined
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'test' }))
    if (url.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(finished ? null : run))
    if (url.endsWith('/sessions/tools-session')) return Promise.resolve(json({ ...session, state: {},
      events: finished ? [call, result, final] : [] }))
    if (url.includes('/snapshot?after_seq=0')) return Promise.resolve(json({ run, through_seq: 4, next_after_seq: null,
      events: [{ seq: 1, event: { ...final, id: 'partial', partial: true, content: { parts: [{ text: 'prefix ' }] } } },
        ...[call, result, call].map((event, index) => ({ seq: index + 2, event }))] }))
    if (url.includes('/events?after_seq=4')) {
      const encoder = new TextEncoder()
      const mixed = { ...result, id: 'mixed-event', actions: { skip_summarization: true },
        content: { role: 'user', parts: [{ text: 'prefix middle ',
          functionResponse: { id: 'mixed-tool', name: 'mixed_lookup', response: { message: 'complete' } } }] } }
      return Promise.resolve(new Response(new ReadableStream({ start(controller) {
        const send = (event: AgentEvent) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
        for (const event of [call, result, mixed]) send(event)
        finishLive = () => send({ ...final, content: { parts: [{ text: 'prefix middle final answer' }] } })
        closeLive = () => controller.close()
      } }), { headers: { 'Content-Type': 'text/event-stream' } }))
    }
    if (url.endsWith('/runs?limit=1')) { finished = true; return Promise.resolve(json([{ ...run, status: 'COMPLETED', ended_at: 4,
      last_seq: 7, terminal_seq: 7, finalized_at: 4, canonical_event_id: 'final' }])) }
    throw new Error(`Unexpected fetch: ${url}`)
  }))
  const element = mount()
  await vi.waitFor(() => checkCards(element, 1, 2))
  expect(element.textContent).toContain('mixed_lookup')
  expect(element.textContent?.match(/prefix/g)).toHaveLength(1)
  expect(element.textContent?.match(/middle/g)).toHaveLength(1)
  finishLive!()
  await vi.waitFor(() => expect(element.textContent).toContain('final answer'))
  checkCards(element, 1, 2)
  expect(element.textContent?.match(/prefix/g)).toHaveLength(1)
  expect(element.textContent?.match(/middle/g)).toHaveLength(1)
  closeLive!()
})

it('materializes failed journal tool results once when saved history and snapshot overlap', async () => {
  const failure: AgentEvent = { id: 'error', author: 'Soul_Agent', invocation_id: 'tools-turn',
    error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'synthetic transport interruption' }
  const run = { run_id: 'failed-tools', invocation_id: 'tools-turn', status: 'FAILED', started_at: 1, ended_at: 4,
    last_seq: 6, terminal_seq: 6, canonical_event_id: 'error', finalized_at: 4, error_code: 'ACP_PROMPT_INTERRUPTED' }
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'test' }))
    if (url.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run]))
    if (url.endsWith('/sessions/tools-session')) return Promise.resolve(json({ ...session, state: {}, events: [call, result, failure] }))
    if (url.includes('/snapshot?after_seq=0')) return Promise.resolve(json({ run, through_seq: 6, next_after_seq: null,
      events: [{ ...final, id: 'partial', partial: true, content: { parts: [{ text: 'failed prefix' }] } },
        ...tools, failure].map((event, index) => ({ seq: index + 1, event })) }))
    throw new Error(`Unexpected fetch: ${url}`)
  }))
  const element = mount()
  await vi.waitFor(() => checkCards(element))
  expect(element.textContent?.match(/failed prefix/g)).toHaveLength(1)
  expect(element.textContent).toContain('synthetic transport interruption')
})
