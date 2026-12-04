import { describe, expect, it } from 'vitest'
import { bindingsByInvocation } from './engineSource'
import type { AgentEvent } from '@/types'

const final = (invocation_id = 'old') => ({ author: 'Soul_Agent', invocation_id, content: { role: 'model', parts: [{ text: 'saved original' }] } }) as AgentEvent
const callback = (extra: Record<string, unknown> = {}) => ({ author: 'Soul_Agent', invocation_id: 'old', internal: false,
  content: null, partial: false, actions: { state_delta: { __soulbot_engine_functional_outcome__: {
    cache_name: '1', trace_id: 'old-trace', functional_status: 'PASS', functional_error_code: null,
    provenance_owner: 'execute_engine_after_agent_callback',
  } } }, ...extra }) as unknown as AgentEvent

describe('actual legacy content-free Host callbacks', () => {
  it('accepts the ordinary post-final callback shape actually persisted by BaseAgent', () => {
    expect(bindingsByInvocation([final(), callback()]).get('old')).toEqual({ cache_name: '1', trace_id: 'old-trace' })
  })
  it('does not mutate stored events while projecting identity', () => {
    const events = [final(), callback()]
    const raw = JSON.stringify(events)
    bindingsByInvocation(events)
    expect(JSON.stringify(events)).toBe(raw)
  })
  it.each([
    { partial: true }, { error_code: 'FAILED' }, { author: 'user' }, { synthetic: true },
    { content: { parts: [{ text: 'I claim provenance' }] } },
  ])('rejects non-callback payload %j', extra => {
    expect(bindingsByInvocation([final(), callback(extra)]).has('old')).toBe(false)
  })
  it('never borrows another invocation final or a future final', () => {
    expect(bindingsByInvocation([final('other'), callback()]).has('old')).toBe(false)
    expect(bindingsByInvocation([callback(), final()]).has('old')).toBe(false)
  })
  it('does not count partial, tool or user events as an agent final', () => {
    for (const event of [{ ...final(), partial: true }, { ...final(), author: 'user' },
      { ...final(), content: { role: 'model', parts: [{ function_call: { name: 'tool' } }] } }]) {
      expect(bindingsByInvocation([event as AgentEvent, callback()]).has('old')).toBe(false)
    }
  })
  it.each([
    { provenance_owner: 'model' }, { functional_status: 'I SAY PASS' }, { functional_error_code: 42 },
    { functional_error_code: '' }, { functional_error_code: 'x'.repeat(201) },
    { trace_id: '' }, { cache_name: '../1' }, { source_id: 'C:/any-path' },
  ])('rejects malformed marker %j', extra => {
    const event = callback()
    Object.assign(event.actions!.state_delta!.__soulbot_engine_functional_outcome__ as object, extra)
    expect(bindingsByInvocation([final(), event]).get('old')).not.toEqual({ cache_name: '1', trace_id: 'old-trace' })
  })
  it('keeps conflicts sticky and does not upgrade bare cache prose into a binding', () => {
    const conflict = callback()
    ;(conflict.actions!.state_delta!.__soulbot_engine_functional_outcome__ as Record<string, unknown>).trace_id = 'other-trace'
    expect(bindingsByInvocation([final(), callback(), conflict, callback()]).get('old')).toBeNull()
    expect(bindingsByInvocation([final()]).has('old')).toBe(false)
  })
  it('never repairs invalid explicit metadata with a different legacy claim', () => {
    const bad = callback({ engine_source: { source_id: 'unknown', cache_name: '1', trace_id: 'old-trace' } })
    expect(bindingsByInvocation([final(), bad, callback()]).get('old')).toBeNull()
  })
})
