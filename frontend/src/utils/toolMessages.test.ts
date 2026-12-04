import { expect, it } from 'vitest'
import type { AgentEvent } from '@/types'
import { canonicalToolEvent, toolMessages } from './toolMessages'

const call = { id: 'tool-1', name: 'lookup', args: { nested: { full: 42 } } }
const result = { id: 'tool-1', name: 'lookup', response: { value: [42, null, { complete: true }] } }
const event: AgentEvent = { id: 'event-1', invocation_id: 'turn-1', author: 'AgentA', branch: null,
  content: { parts: [{ function_call: call }, { function_response: result }] } }

it('retains real payload objects and event ownership in multi-part order', () => {
  const rows = toolMessages(event, new Set())
  expect(rows.map(row => row.type)).toEqual(['tool-call', 'tool-response'])
  expect(rows[0]?.toolPayload).toBe(call.args)
  expect(rows[1]?.toolPayload).toBe(result.response)
  expect(rows[0]).toMatchObject({ author: 'AgentA', invocationId: 'turn-1', branch: null,
    toolId: 'tool-1', eventId: 'event-1', toolName: 'lookup' })
})

it('deduplicates by scoped event or tool id without merging parallel owners or another history', () => {
  const seen = new Set<string>()
  expect(toolMessages(event, seen)).toHaveLength(2)
  expect(toolMessages(event, seen)).toHaveLength(0)
  expect(toolMessages({ ...event, id: 'another-event' }, seen)).toHaveLength(0)
  for (const change of [{ branch: 'parallel' }, { invocation_id: 'another-turn' }, { author: 'AgentB' }]) {
    expect(toolMessages({ ...event, ...change }, seen)).toHaveLength(2)
  }
  expect(toolMessages(event, new Set())).toHaveLength(2)
})

it('supports camel aliases with snake precedence while retaining mixed text', () => {
  const mixed: AgentEvent = { ...event, content: { parts: [{ text: 'visible', functionCall: call,
    functionResponse: result, function_call: { ...call, name: 'canonical' } }] } }
  const normalized = canonicalToolEvent(mixed)
  expect(normalized.content?.parts?.[0]?.text).toBe('visible')
  expect(toolMessages(normalized, new Set()).map(row => row.toolName)).toEqual(['canonical', 'lookup'])
})

it('uses event-part identity when tool id is missing and preserves distinct unidentified calls', () => {
  const missing: AgentEvent = { ...event, content: { parts: [
    { function_call: { name: 'lookup', args: { value: 1 } } },
    { function_call: { name: 'lookup', args: { value: 2 } } },
  ] } }
  const seen = new Set<string>()
  expect(toolMessages(missing, seen)).toHaveLength(2)
  expect(toolMessages(missing, seen)).toHaveLength(0)
  expect(toolMessages({ ...missing, id: undefined }, seen)).toHaveLength(2)
  expect(toolMessages({ ...missing, id: undefined }, seen)).toHaveLength(2)
})

it('displays agent-authored user-role responses from the actual tool contract including mixed skip-summarization', () => {
  const actual: AgentEvent = { ...event, actions: { skip_summarization: true }, content: { role: 'user',
    parts: [{ text: 'tool continuation', functionResponse: result }] } }
  const rows = toolMessages(canonicalToolEvent(actual), new Set())
  expect(rows).toHaveLength(1)
  expect(rows[0]?.type).toBe('tool-response')
  expect(rows[0]?.toolPayload).toBe(result.response)
})

it('excludes true user authors, partial, internal and synthetic tool-shaped material', () => {
  for (const change of [{ author: 'user' }, { partial: true }, { internal: true }, { synthetic: true }]) {
    expect(toolMessages({ ...event, ...change }, new Set())).toEqual([])
  }
})
