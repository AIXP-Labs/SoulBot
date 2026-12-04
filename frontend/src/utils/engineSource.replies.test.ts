import { describe, expect, it } from 'vitest'
import { bindingsByReply, ReplySourceTracker } from './engineSource'
import type { AgentEvent } from '@/types'

const source = (cache_name: string) => ({ source_id: 'package' as const, cache_name, trace_id: `trace-${cache_name}` })
const event = (over: Partial<AgentEvent> = {}) => ({ author: 'agent', invocation_id: 'turn',
  partial: true, content: { parts: [{ text: 'text' }] }, ...over }) as AgentEvent

describe('reply-scoped Host source bindings', () => {
  it('shares reference scope only with the canonical target reply sequence', () => {
    const tracker = new ReplySourceTracker()
    const first = tracker.accept(event({ id: 'first', engine_source: source('1') }))!
    tracker.accept(event({ id: 'first-final', partial: false, engine_source: source('1') }))
    const second = tracker.accept(event({ id: 'second', engine_source: source('1') }))!
    const lateSupplement = tracker.accept(event({ id: 'supplement-first', partial: false, engine_source: source('1'),
      host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn', response_sequence: 1 } }))!
    expect(first.referenceScope).not.toBe(second.referenceScope)
    expect(lateSupplement.referenceScope).toBe(first.referenceScope)
    expect(tracker.accept(event())?.key).toBe(second.key)
  })
  it.each([{ author: 'child' }, { branch: 'parallel.child' }, { invocation_id: 'other' }])('does not share reference scope across %o', other => {
    const tracker = new ReplySourceTracker()
    const first = tracker.accept(event({ engine_source: source('1') }))!
    const foreign = tracker.accept(event({ ...other, engine_source: source('1') }))!
    expect(first.referenceScope).not.toBe(foreign.referenceScope)
  })
  it('keeps consecutive complete replies independent within one invocation', () => {
    const events = ['1', '2'].map(cache => event({ partial: false, engine_source: source(cache) }))
    const bindings = bindingsByReply(events)
    expect(events.map(item => bindings.get(item)?.source?.cache_name)).toEqual(['1', '2'])
    expect(bindings.get(events[0]!)?.key).not.toBe(bindings.get(events[1]!)?.key)
  })
  it.each([{ author: 'child' }, { branch: 'parallel.child' }])('isolates interleaved %o buffers and sources', other => {
    const tracker = new ReplySourceTracker()
    const parent = tracker.accept(event({ engine_source: source('1') }))!
    const child = tracker.accept(event({ ...other, engine_source: source('2') }))!
    expect(parent.source).toEqual(source('1'))
    expect(child.source).toEqual(source('2'))
    expect(tracker.accept(event())?.key).toBe(parent.key)
  })
  it('keeps a genuine conflict sticky inside a reply, then resets at its final boundary', () => {
    const tracker = new ReplySourceTracker()
    tracker.accept(event({ engine_source: source('1') }))
    expect(tracker.accept(event({ engine_source: source('2') }))?.source).toBeNull()
    expect(tracker.accept(event({ partial: false, engine_source: source('1') }))?.source).toBeNull()
    expect(tracker.accept(event({ engine_source: source('2') }))?.source).toEqual(source('2'))
  })
  it('canonical publications cannot change or close the model reply binding', () => {
    const tracker = new ReplySourceTracker()
    const model = tracker.accept(event({ engine_source: source('1') }))!
    const publication = tracker.accept(event({ partial: false, engine_source: source('2'),
      host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn' } }))!
    expect(publication.key).not.toBe(model.key)
    expect(tracker.accept(event())?.source).toEqual(source('1'))
  })
  it.each([true, false])('uses the exact target after an empty final changed local reply boundaries (publication before target: %s)', before => {
    const tracker = new ReplySourceTracker()
    tracker.accept(event({ id: 'empty', partial: false, content: { parts: [{ text: '' }] } }))
    const model = tracker.accept(event({ id: 'chunk', engine_source: source('1') }))!
    const final = event({ id: 'target', partial: false, engine_source: source('1') })
    if (!before) tracker.accept(final)
    const publication = tracker.accept(event({ id: 'supplement', partial: false, engine_source: source('1'),
      host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn', target_event_id: 'target', response_sequence: 1 } }))!
    if (before) tracker.accept(final)
    expect(publication.referenceScope).toBe(model.referenceScope)
  })
  it('does not share scope when a publication targets an already known foreign-author event', () => {
    const tracker = new ReplySourceTracker()
    const parent = tracker.accept(event({ id: 'parent', engine_source: source('1') }))!
    const child = tracker.accept(event({ id: 'child', author: 'Child', partial: false, engine_source: source('1') }))!
    const publication = tracker.accept(event({ id: 'host', partial: false, engine_source: source('1'),
      host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn', response_sequence: 1, target_event_id: 'child' } }))!
    expect(publication.referenceScope).not.toBe(parent.referenceScope)
    expect(publication.referenceScope).not.toBe(child.referenceScope)
  })
  it('projected slices of the same final event retain one reply binding', () => {
    const events = [event({ id: 'raw', partial: false, engine_source: source('1') }),
      event({ id: 'host', partial: false, host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn' }, engine_source: source('1') }),
      event({ id: 'raw', partial: false, engine_source: source('1') })]
    const bindings = bindingsByReply(events)
    expect(bindings.get(events[0]!)?.key).toBe(bindings.get(events[2]!)?.key)
  })
})
