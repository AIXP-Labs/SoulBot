import { describe, expect, it } from 'vitest'
import { bindingsByInvocation, selectorFor, runKey } from './engineSource'
import { mergeRefBlocks, refKey } from './refBlocks'
import type { AgentEvent, EngineBlock } from '@/types'

describe('read-only Engine source identity', () => {
  it('keeps same-cache same-file originals in separate namespaces', () => {
    const file = 'node.02.Start.v1.txt'
    const old = { source_id: 'directory', trace_id: 'old' }
    const next = { source_id: 'package', trace_id: 'new' }
    const block = (text: string) => ({ file, text, sha256: text, kind: 'node' }) as EngineBlock
    const map = mergeRefBlocks(new Map(), '1', [block('OLD ORIGINAL')], old)!
    const both = mergeRefBlocks(map, '1', [block('NEW ORIGINAL')], next)!
    expect(both.get(refKey('1', file, old))?.text).toBe('OLD ORIGINAL')
    expect(both.get(refKey('1', file, next))?.text).toBe('NEW ORIGINAL')
    expect(both.has(refKey('1', file))).toBe(false)
  })
  it('only applies a message binding to its exact cache', () => {
    const origin = { cache_name: '1', source_id: 'package', trace_id: 'trace-new' }
    expect(selectorFor('1', origin)).toEqual({ source_id: 'package', trace_id: 'trace-new' })
    expect(selectorFor('2', origin)).toBeUndefined()
    expect(runKey({ cache_name: '1', source_id: 'package', trace_id: 'trace-new' }))
      .not.toBe(runKey({ cache_name: '1', source_id: 'directory', trace_id: 'trace-old' }))
  })
  it('recovers legacy trace only from structured Host outcome, not model prose', () => {
    const events = [
      { invocation_id: 'old', internal: true, actions: { state_delta: {
        __soulbot_engine_functional_outcome__: { cache_name: '1', trace_id: 'trace-old', functional_status: 'PASS', functional_error_code: null, provenance_owner: 'execute_engine_after_agent_callback' },
      } } },
      { invocation_id: 'fake', author: 'model', content: { parts: [{ text: 'trace_id: trace-new' }] } },
    ] as unknown as AgentEvent[]
    const bound = bindingsByInvocation(events)
    expect(bound.get('old')).toEqual({ cache_name: '1', trace_id: 'trace-old' })
    expect(bound.has('fake')).toBe(false)
  })
  it('never guesses when one invocation has conflicting structured identities', () => {
    const events = ['old', 'new'].map(trace_id => ({ author: 'agent', invocation_id: 'same',
      engine_source: { cache_name: '1', source_id: 'package', trace_id } })) as AgentEvent[]
    expect(bindingsByInvocation(events).get('same')).toBeNull()
  })
})
