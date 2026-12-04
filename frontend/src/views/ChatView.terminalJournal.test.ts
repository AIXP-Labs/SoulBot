/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, type App } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import type { AgentEvent } from '@/types'

const session = { id: 'terminal-session', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'terminal journal', created_at: 1, last_update_time: 2 }
const user: AgentEvent = { id: 'user', author: 'user', invocation_id: 'terminal-turn', content: { parts: [{ text: 'MY_REQUEST' }] } }
const call: AgentEvent = { id: 'call', author: 'Soul_Agent', invocation_id: 'terminal-turn',
  content: { parts: [{ function_call: { id: 'lookup', name: 'lookup', args: { value: 42 } } }] } }
const result: AgentEvent = { id: 'result', author: 'Soul_Agent', invocation_id: 'terminal-turn',
  actions: { skip_summarization: true }, content: { role: 'user', parts: [{ text: 'DURABLE_B',
    function_response: { id: 'lookup', name: 'lookup', response: { nested: { full: 42 } } } }] } }
const partial = (id: string, text: string): AgentEvent => ({ id, author: 'Soul_Agent', invocation_id: 'terminal-turn',
  partial: true, content: { parts: [{ text }] } })
const journal = [partial('p1', 'DURABLE_A'), call, result, partial('p2', 'DURABLE_C_🧪')]
const mounted: Array<{ app: App; element: HTMLDivElement }> = []
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })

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

function setup(status: 'CANCELLED' | 'INTERRUPTED', options: { activeRace?: boolean; snapshotChange?: Record<string, unknown>;
  events?: AgentEvent[]; saved?: AgentEvent[]; through?: number } = {}) {
  const events = options.events ?? journal
  const run = { run_id: 'terminal-run', session_app: 'cli_namespace', session_user: 'default', session_id: session.id,
    invocation_id: 'terminal-turn', status, started_at: 1, ended_at: 5, last_seq: events.length,
    terminal_seq: null, canonical_event_id: null, finalized_at: null,
    error_code: status === 'CANCELLED' ? 'RUN_CANCELLED' : 'RUNTIME_INTERRUPTED' }
  let snapshots = 0
  const fetcher = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET')
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'cli_namespace' }))
    if (url.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(options.activeRace ? { ...run, status: 'RUNNING' } : null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run]))
    if (url.endsWith('/sessions/terminal-session')) return Promise.resolve(json({ ...session, state: {},
      events: [user, ...(options.saved ?? [call, result])] }))
    if (url.includes('/snapshot?after_seq=0')) {
      snapshots++
      return Promise.resolve(json({ run: { ...run, ...options.snapshotChange }, through_seq: options.through ?? events.length,
        next_after_seq: null, events: events.slice(0, options.through).map((event, index) => ({ seq: index + 1, event })) }))
    }
    throw new Error(`Unexpected observer or execution request: ${url}`)
  })
  vi.stubGlobal('fetch', fetcher)
  const element = document.createElement('div'); document.body.append(element)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(element); mounted.push({ app, element })
  return { element, snapshots: () => snapshots, fetcher }
}

it.each(['CANCELLED', 'INTERRUPTED'] as const)('restores %s partials and real typed tool objects on refresh without resuming', async status => {
  const { element, snapshots } = setup(status)
  await vi.waitFor(() => expect(element.textContent).toContain('DURABLE_C_🧪'))
  for (const marker of ['DURABLE_A', 'DURABLE_B', 'DURABLE_C_🧪']) expect(element.textContent?.split(marker)).toHaveLength(2)
  expect(element.querySelectorAll('.msg.tool-call')).toHaveLength(1)
  expect(element.querySelectorAll('.msg.tool-response')).toHaveLength(1)
  expect(JSON.parse(element.querySelector('.msg.tool-response .tool-detail')?.textContent ?? '')).toEqual({ nested: { full: 42 } })
  expect(element.textContent).toContain(status === 'CANCELLED' ? 'Run stopped' : 'Run interrupted')
  expect(element.textContent).not.toContain('FINAL173_ONCE')
  expect(snapshots()).toBe(1)
})

it.each(['CANCELLED', 'INTERRUPTED'] as const)('handles RUNNING to %s snapshot race with saved data and no new SSE execution', async status => {
  const { element, snapshots } = setup(status, { activeRace: true })
  await vi.waitFor(() => expect(element.textContent).toContain('DURABLE_C_🧪'))
  expect(element.textContent?.split('DURABLE_A')).toHaveLength(2)
  expect(element.querySelectorAll('.msg.tool-response')).toHaveLength(1)
  expect(snapshots()).toBe(1)
})

it('retains saved canonical once alongside later durable partials instead of manufacturing completion', async () => {
  const canonical: AgentEvent = { id: 'canonical', author: 'Soul_Agent', invocation_id: 'terminal-turn',
    content: { parts: [{ text: 'CANONICAL FULL_ONCE' }] } }
  const { element } = setup('CANCELLED', { saved: [canonical], events: [partial('prefix', 'CANONICAL '), canonical,
    partial('tail', 'TAIL_AFTER_FINAL')] })
  await vi.waitFor(() => expect(element.textContent).toContain('TAIL_AFTER_FINAL'))
  expect(element.textContent?.split('CANONICAL')).toHaveLength(2)
  expect(element.textContent?.split('FULL_ONCE')).toHaveLength(2)
  expect(element.textContent).toContain('Run stopped')
})

it.each([
  { run_id: 'foreign-run' }, { session_id: 'foreign-session' }, { session_user: 'foreign-user' }, { session_app: 'foreign-namespace' },
])('refuses terminal journal identity mismatch %j without projecting foreign body', async snapshotChange => {
  const { element, snapshots } = setup('INTERRUPTED', { snapshotChange,
    events: [partial('foreign', 'FOREIGN_BODY_MUST_NOT_RENDER')] })
  await vi.waitFor(() => expect(snapshots()).toBe(1))
  await vi.waitFor(() => expect(element.textContent).toContain('Incomplete terminal Run snapshot'))
  await vi.waitFor(() => expect(element.textContent).toContain('MY_REQUEST'))
  expect(element.textContent).not.toContain('FOREIGN_BODY_MUST_NOT_RENDER')
})

it('refuses a terminal snapshot below the committed watermark without replacing saved canonical', async () => {
  const saved: AgentEvent = { id: 'saved', author: 'Soul_Agent', invocation_id: 'older-turn',
    content: { parts: [{ text: 'SAVED_CANONICAL_STAYS' }] } }
  const { element, snapshots } = setup('INTERRUPTED', { saved: [saved], through: 1 })
  await vi.waitFor(() => expect(snapshots()).toBe(1))
  await vi.waitFor(() => expect(element.textContent).toContain('Incomplete terminal Run snapshot'))
  await vi.waitFor(() => expect(element.textContent).toContain('SAVED_CANONICAL_STAYS'))
  expect(element.textContent).not.toContain('DURABLE_A')
})
