import { expect, it } from 'vitest'
import { toolActivityRows, type ActivityMessage, type ToolActivityGroup } from './toolActivities'
import { toolMessages } from './toolMessages'
import type { AgentEvent } from '@/types'

const call: ActivityMessage = { type: 'tool-call', author: 'AgentA', text: '', toolName: 'lookup',
  toolPayload: { original: ['argument', 42] }, toolId: 'call-1', eventId: 'event-1', invocationId: 'turn-1', branch: null }
const reply: ActivityMessage = { ...call, type: 'tool-response', eventId: 'event-2', toolPayload: { value: 'original result' } }
const context = { scope: 'session-1', activeInvocationId: 'turn-1' }
function group(rows: ActivityMessage[], c: { scope: string; activeInvocationId?: string } = context) {
  const projected = toolActivityRows(rows, c)
  expect(projected).toHaveLength(1)
  expect(projected[0]?.kind).toBe('tools')
  return projected[0] as ToolActivityGroup
}

it('pairs exact owned call/response and retains every original object and raw order', () => {
  const input = [call, reply]
  const before = JSON.stringify(input)
  const result = group(input)
  expect(result.counts).toEqual({ returned: 1, error: 0, running: 0, unconfirmed: 0 })
  expect(result.activities).toEqual([{ state: 'returned', indices: [0, 1] }])
  expect(result.rows.map(row => row.message)).toEqual(input)
  expect(result.rows[0]?.message).toBe(call)
  expect(result.rows[1]?.message.toolPayload).toBe(reply.toolPayload)
  expect(JSON.stringify(input)).toBe(before)
})

it('groups consecutive returned operations while keeping their interleaved original event order', () => {
  const input = [call, { ...call, toolId: 'call-2' }, { ...reply, toolId: 'call-2' }, reply]
  const result = group(input)
  expect(result.counts.returned).toBe(2)
  expect(result.rows.map(row => row.message)).toEqual(input)
  expect(result.activities.map(item => item.indices)).toEqual([[0, 3], [1, 2]])
})

it.each([{ author: 'AgentB' }, { branch: 'parallel' }, { invocationId: 'turn-2' },
  { toolName: 'other_tool' }, { toolId: 'call-2' }])('does not pair identity mismatch %j', change => {
  const result = group([call, { ...reply, ...change }])
  expect(result.activities).toHaveLength(2)
  expect(result.counts.returned).toBe(0)
  expect(result.counts.unconfirmed).toBe(1)
  expect(result.activities[0]?.indices).toEqual([0])
  expect(result.activities[1]?.indices).toEqual([1])
})

it.each(['toolId', 'invocationId', 'author', 'toolName'] as const)('does not guess when %s is missing', key => {
  const result = group([{ ...call, [key]: undefined }, { ...reply, [key]: undefined }] as ActivityMessage[])
  expect(result.activities).toHaveLength(2)
  expect(result.counts.returned).toBe(0)
})

it('does not pair ambiguous repeated IDs or reversed response/call order', () => {
  expect(group([call, { ...call }, reply]).activities).toHaveLength(3)
  expect(group([reply, call]).activities).toHaveLength(2)
  expect(group([call, { ...call }, reply]).counts.returned).toBe(0)
  expect(group([reply, call]).counts.returned).toBe(0)
})

it('does not count orphan normal responses as returned operations, while explicit errors stay visible', () => {
  expect(group([reply]).counts).toEqual({ returned: 0, error: 0, running: 0, unconfirmed: 1 })
  expect(group([{ ...reply, toolPayload: { error: 'TIMEOUT' } }]).counts.error).toBe(1)
})

it('does not treat the actual toolMessages unknown-author display placeholder as identity', () => {
  const original = { id: 'pipeline-event', invocation_id: 'pipeline-turn', content: { parts: [
    { function_call: { id: 'pipeline-call', name: 'lookup', args: { exact: 42 } } },
    { function_response: { id: 'pipeline-call', name: 'lookup', response: { value: 42 } } },
  ] } }
  // Intentional persisted/raw-input negative: author is absent despite the current TS contract.
  const raw = toolMessages(original as unknown as AgentEvent, new Set())
  expect(raw.map(row => row.author)).toEqual(['?', '?'])
  const projected = group(raw)
  expect(projected.counts.returned).toBe(0)
  expect(projected.counts.unconfirmed).toBe(2)
  expect(projected.rows.map(row => row.message)).toEqual(raw)
  const known = toolMessages({ ...original, author: 'KnownAgent' }, new Set())
  expect(group(known).counts.returned).toBe(1)
})

it.each(['toolId', 'invocationId', 'author', 'toolName'] as const)('rejects non-string or empty %s without coercion', key => {
  for (const value of [1, true, {}, [], '']) {
    const rows = [{ ...call, [key]: value }, { ...reply, [key]: value }] as unknown as ActivityMessage[]
    expect(group(rows).counts.returned).toBe(0)
  }
})

it('does not pair invalid container scope or branch types, or trim raw identities', () => {
  expect(group([call, reply], { scope: '', activeInvocationId: undefined }).counts.returned).toBe(0)
  expect(group([{ ...call, branch: {} }, { ...reply, branch: {} }] as unknown as ActivityMessage[]).counts.returned).toBe(0)
  expect(group([call, { ...reply, toolId: 'call-1 ' }]).counts.returned).toBe(0)
})

it('never moves or pairs tools across ordinary text, final replies or user messages', () => {
  for (const type of ['agent', 'user', 'error']) {
    const middle = { type, author: 'AgentA', text: 'UNTOUCHED_FINAL_AND_SOURCE' }
    const output = toolActivityRows([call, middle, reply], context)
    expect(output.map(row => row.kind)).toEqual(['tools', 'message', 'tools'])
    expect(output[1]).toMatchObject({ index: 1, message: middle })
    if (output[1]?.kind === 'message') expect(output[1].message).toBe(middle)
  }
})

it('marks only the known active invocation pending, and terminal or historical missing results unconfirmed', () => {
  expect(group([call]).counts.running).toBe(1)
  expect(group([call], { scope: 'session-1', activeInvocationId: 'another-turn' }).counts.unconfirmed).toBe(1)
  expect(group([call], { scope: 'session-1', activeInvocationId: undefined }).counts.unconfirmed).toBe(1)
})

it('uses explicit framework errors and labels arbitrary results returned, never business success', () => {
  for (const payload of [{ error: 'TIMEOUT' }, { isError: true, content: [] }]) {
    expect(group([call, { ...reply, toolPayload: payload }]).counts.error).toBe(1)
  }
  for (const payload of [null, { value: 42 }, { success: true }, { status: 'COMMITTED' }, { nested: { error: 'ordinary data' } }]) {
    expect(group([call, { ...reply, toolPayload: payload }]).counts.returned).toBe(1)
  }
})

it('changes display keys with session scope without changing original IDs or payloads', () => {
  expect(group([call, reply], { scope: 'other-session', activeInvocationId: undefined }).key).not.toBe(group([call, reply]).key)
  expect(call.toolId).toBe('call-1')
})
