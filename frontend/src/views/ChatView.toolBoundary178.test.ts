/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import type { AgentEvent } from '@/types'

const session = { id: 'boundary-session', app_name: 'Agent', user_id: 'default', agent_name: 'Agent',
  last_agent: 'Agent', title: 'tool response boundary', created_at: 1, last_update_time: 2 }
const partial = (id: string, text: string, change: Partial<AgentEvent> = {}): AgentEvent => ({ id, author: 'Agent',
  invocation_id: 'tool-turn', partial: true, content: { parts: [{ text }] }, ...change })
const final = (id: string, text: string, change: Partial<AgentEvent> = {}): AgentEvent => ({ id, author: 'Agent',
  invocation_id: 'tool-turn', content: { parts: [{ text }] }, ...change })
const call: AgentEvent = { id: 'call', author: 'Agent', invocation_id: 'tool-turn', content: { parts: [
  { function_call: { id: 'lookup-1', name: 'lookup', args: { query: 'boundary' } } }] } }
const result: AgentEvent = { id: 'result', author: 'Agent', invocation_id: 'tool-turn', content: { role: 'user', parts: [
  { function_response: { id: 'lookup-1', name: 'lookup', response: { value: 42 } } }] } }
const mounted: Array<{ app: App; element: HTMLElement }> = []
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })

beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Agent'], ['soulbot:lastSession', session.id]])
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

async function render(events: AgentEvent[], historyFails = true) {
  let sent = false
  let detailReadsAfterSend = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'test' }))
    if (url.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(sent ? [{ run_id: 'boundary-run', invocation_id: 'tool-turn',
      status: 'COMPLETED', started_at: 1, ended_at: 4, last_seq: events.length, terminal_seq: events.length,
      canonical_event_id: 'answer-final', finalized_at: 4, error_code: null }] : []))
    if (url.endsWith('/sessions/boundary-session')) {
      if (sent) {
        detailReadsAfterSend++
        if (historyFails) return Promise.resolve(new Response('temporary history failure', { status: 503 }))
        return Promise.resolve(json({ ...session, state: {}, events: events.filter(event => !event.partial) }))
      }
      return Promise.resolve(json({ ...session, state: {}, events: [] }))
    }
    if (url === '/run_sse') {
      sent = true
      return Promise.resolve(new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''),
        { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'boundary-run' } }))
    }
    throw new Error(`Unexpected request ${url}`)
  }))
  const element = document.createElement('div'); document.body.append(element)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(element); mounted.push({ app, element })
  await vi.waitFor(() => expect(element.querySelector('.chat-input')).not.toBeNull())
  const textarea = element.querySelector<HTMLTextAreaElement>('.chat-input')!
  textarea.value = 'tool boundary'; textarea.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  element.querySelector<HTMLFormElement>('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(detailReadsAfterSend).toBeGreaterThan(0))
  if (historyFails) await vi.waitFor(() => expect(element.textContent).toContain('已收到的内容保留'))
  return element
}
function once(element: HTMLElement, text: string) { expect(element.textContent?.split(text)).toHaveLength(2) }

it.each([
  { afterToolPartial: false, historyFails: true },
  { afterToolPartial: true, historyFails: true },
  { afterToolPartial: false, historyFails: false },
])('preserves the 177 final-only reproduction and controls %j', async ({ afterToolPartial, historyFails }) => {
  const events = [partial('preface', 'I will look up the answer.\n'), call, result,
    ...(afterToolPartial ? [partial('answer-partial', 'THE_FINAL_ANSWER_IS_')] : []),
    final('answer-final', 'THE_FINAL_ANSWER_IS_42')]
  const element = await render(events, historyFails)
  once(element, 'THE_FINAL_ANSWER_IS_42')
  expect(element.querySelectorAll('.msg.tool-call')).toHaveLength(1)
  expect(element.querySelectorAll('.msg.tool-response')).toHaveLength(1)
})

it('deduplicates an intentional full-workflow snapshot after tools', async () => {
  const element = await render([partial('preface', 'WORKFLOW_PREFIX\n'), call, result,
    final('answer-final', 'WORKFLOW_PREFIX\nWORKFLOW_TAIL')])
  once(element, 'WORKFLOW_PREFIX'); once(element, 'WORKFLOW_TAIL')
})

it('retains the unseen tail of a full-workflow snapshot after post-tool partials', async () => {
  const element = await render([partial('preface', 'WORKFLOW_BEFORE\n'), call, result,
    partial('after-tool', 'WORKFLOW_AFTER\n'), final('answer-final', 'WORKFLOW_BEFORE\nWORKFLOW_AFTER\nUNSEEN_TAIL')])
  once(element, 'WORKFLOW_BEFORE'); once(element, 'WORKFLOW_AFTER'); once(element, 'UNSEEN_TAIL')
})

it('retains a full-workflow tail across two distinct tool phases', async () => {
  const call2: AgentEvent = { ...call, id: 'call2', content: { parts: [{ function_call: { id: 'lookup-2', name: 'lookup', args: {} } }] } }
  const result2: AgentEvent = { ...result, id: 'result2', content: { role: 'user', parts: [
    { function_response: { id: 'lookup-2', name: 'lookup', response: { value: 43 } } }] } }
  const element = await render([partial('p1', 'ROUND_ONE\n'), call, result, partial('p2', 'ROUND_TWO\n'), call2, result2,
    partial('p3', 'ROUND_THREE\n'), final('answer-final', 'ROUND_ONE\nROUND_TWO\nROUND_THREE\nFINAL_TAIL')])
  for (const marker of ['ROUND_ONE', 'ROUND_TWO', 'ROUND_THREE', 'FINAL_TAIL']) once(element, marker)
  expect(element.querySelectorAll('.msg.tool-response')).toHaveLength(2)
})

it('keeps a full-workflow replay aligned when the new model begins with typed reasoning', async () => {
  const thought: AgentEvent = { id: 'new-thought', author: 'Agent', invocation_id: 'tool-turn', partial: true,
    reasoning: { source: 'provider', update_type: 'agent_thought_chunk', sequence: 0, text: 'POST_TOOL_THOUGHT', truncated: false } }
  const element = await render([partial('preface', 'WORKFLOW_OLD\n'), call, result, thought,
    final('answer-final', 'WORKFLOW_OLD\nREASONED_FINAL_TAIL')])
  once(element, 'WORKFLOW_OLD'); once(element, 'POST_TOOL_THOUGHT'); once(element, 'REASONED_FINAL_TAIL')
})

it.each([false, true])('does not duplicate a post-tool canonical event replay with partial=%s', async hasPartial => {
  const answer = final('answer-final', 'NEW_MODEL_FINAL')
  const element = await render([partial('preface', 'OLD_MODEL_PREFIX\n'), call, result,
    ...(hasPartial ? [partial('answer-partial', 'NEW_MODEL_')] : []), answer, answer])
  once(element, 'NEW_MODEL_FINAL')
})

it('keeps the ordinary no-tool rewritten-snapshot rule', async () => {
  const element = await render([partial('raw', 'RAW_STREAM_PRESERVED'), final('rewrite', 'REWRITTEN_MUST_NOT_REPLACE_RAW')])
  once(element, 'RAW_STREAM_PRESERVED')
  expect(element.textContent).not.toContain('REWRITTEN_MUST_NOT_REPLACE_RAW')
})

it.each([{ author: 'OtherAgent' }, { branch: 'parallel' }, { invocation_id: 'other-turn' }])(
  'consumes a tool boundary only in its invocation, author and branch %j', async other => {
    const element = await render([partial('other-raw', 'OTHER_RAW_PRESERVED', other),
      partial('owner-raw', 'OWNER_RAW_PRESERVED'), call, result,
      final('other-rewrite', 'FOREIGN_REWRITE_MUST_NOT_RENDER', other), final('owner-final', 'OWNER_NEXT_FINAL')])
    once(element, 'OTHER_RAW_PRESERVED'); once(element, 'OWNER_NEXT_FINAL')
    expect(element.textContent).not.toContain('FOREIGN_REWRITE_MUST_NOT_RENDER')
  })

it('retains independent mixed user-role tool text and the next model final', async () => {
  const mixed: AgentEvent = { ...result, content: { role: 'user', parts: [{ text: 'TOOL_DISPLAY_BODY',
    functionResponse: { id: 'lookup-1', name: 'lookup', response: { nested: { full: 42 } } } }] } }
  const element = await render([partial('preface', 'PREAMBLE_KEPT'), call, mixed, final('answer-final', 'ANSWER_AFTER_MIXED')])
  once(element, 'TOOL_DISPLAY_BODY'); once(element, 'ANSWER_AFTER_MIXED')
  expect(JSON.parse(element.querySelector('.msg.tool-response .tool-detail')?.textContent ?? '')).toEqual({ nested: { full: 42 } })
})
