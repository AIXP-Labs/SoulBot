import { describe, expect, it } from 'vitest'
import { RECENT_PARTIAL_IDS, ReplySourceTracker } from './engineSource'
import type { AgentEvent } from '@/types'

const source = (cache_name = '2') => ({ source_id: 'package' as const, cache_name, trace_id: `trace-${cache_name}` })
const event = (id: string, overrides: Partial<AgentEvent> = {}): AgentEvent => ({ id, author: 'Owner', invocation_id: 'run-a',
  partial: true, content: { parts: [{ text: 'delta' }] }, ...overrides })
const supplement = (target: string, overrides: Partial<AgentEvent> = {}) => event('host', { partial: false, engine_source: source(),
  host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'run-a', target_event_id: target, response_sequence: 1 }, ...overrides })

describe('bounded partial aliases with stable canonical targets', () => {
  it('retains at most 256 partial aliases through 100,000 distinct ids and upgrades a same-id final', () => {
    const tracker = new ReplySourceTracker()
    const first = tracker.accept(event('chunk-0', { engine_source: source() }))!
    for (let i = 1; i < 100_000; i++) expect(tracker.accept(event(`chunk-${i}`))?.key).toBe(first.key)
    expect(tracker.diagnostics()).toEqual({ stable_ids: 0, recent_partial_ids: 256, streams: 1 })
    const final = tracker.accept(event('chunk-99999', { partial: false }))!
    expect(final).toBe(first)
    expect(final.finished).toBe(true)
    expect(tracker.diagnostics()).toEqual({ stable_ids: 1, recent_partial_ids: 255, streams: 1 })
  })

  it('preserves exact late Host targets across newer replies and a full alias-window eviction', () => {
    const tracker = new ReplySourceTracker()
    const old = tracker.accept(event('canonical-a', { partial: false, engine_source: source() }))!
    const current = tracker.accept(event('new-0', { engine_source: source('3') }))!
    for (let i = 1; i <= RECENT_PARTIAL_IDS; i++) tracker.accept(event(`new-${i}`))
    const host = tracker.accept(supplement('canonical-a'))!
    expect(host.referenceScope).toBe(old.referenceScope)
    expect(host.referenceScope).not.toBe(current.referenceScope)
    expect(tracker.accept(event('still-current'))).toBe(current)
    expect(current.source).toEqual(source('3'))
    expect(tracker.accept(event('canonical-a', { partial: false }))).toBe(old)
  })

  it('recognizes an old reply duplicate inside the window without moving the active reply', () => {
    const tracker = new ReplySourceTracker()
    const old = tracker.accept(event('recent-a', { engine_source: source() }))!
    tracker.accept(event('final-a', { partial: false }))
    const current = tracker.accept(event('recent-b', { engine_source: source('3') }))!
    expect(tracker.accept(event('recent-a'))).toBe(old)
    expect(tracker.accept(event('new-b'))).toBe(current)
    expect(tracker.diagnostics().recent_partial_ids).toBe(3)
  })

  it('treats an evicted partial id with a new transport seq as a new scoped delta and keeps source conflict closed', () => {
    const tracker = new ReplySourceTracker()
    const old = tracker.accept(event('evicted', { engine_source: source() }))!
    tracker.accept(event('final-a', { partial: false }))
    const current = tracker.accept(event('new-0', { engine_source: source('3') }))!
    for (let i = 1; i <= RECENT_PARTIAL_IDS; i++) tracker.accept(event(`new-${i}`))
    const replay = tracker.accept(event('evicted', { engine_source: source() }))!
    expect(replay).toBe(current)
    expect(replay).not.toBe(old)
    expect(replay.source).toBeNull()
    expect(tracker.accept(event('next', { engine_source: source('3') }))?.source).toBeNull()
    expect(tracker.diagnostics().recent_partial_ids).toBe(256)
  })

  it.each([{ author: 'Child' }, { branch: 'parallel.child' }, { invocation_id: 'run-b' }])('does not accept a current or colliding-id binding from another %o scope', foreign => {
    const tracker = new ReplySourceTracker()
    const owner = tracker.accept(event('shared-id', { engine_source: source() }))!
    const child = tracker.accept(event('shared-id', { ...foreign, engine_source: source('3') }))!
    expect(child).not.toBe(owner)
    expect(child.source).toEqual(source('3'))
    expect(tracker.accept(event('shared-id'))).toBe(owner)
    expect(tracker.accept(event('foreign-next', foreign))).toBe(child)
    tracker.accept(event('foreign-final', { ...foreign, partial: false }))
    const host = tracker.accept(supplement('foreign-final'))!
    expect(host.referenceScope).not.toBe(owner.referenceScope)
    expect(host.referenceScope).not.toBe(child.referenceScope)
  })

  it('retains a canonical id after later partials use that same id and isolates a new run tracker', () => {
    const tracker = new ReplySourceTracker()
    const canonical = tracker.accept(event('canonical', { partial: false, engine_source: source() }))!
    for (let i = 0; i < 1000; i++) tracker.accept(event('canonical'))
    expect(tracker.diagnostics()).toEqual({ stable_ids: 1, recent_partial_ids: 0, streams: 1 })
    expect(tracker.accept(supplement('canonical'))?.referenceScope).toBe(canonical.referenceScope)
    expect(new ReplySourceTracker().diagnostics()).toEqual({ stable_ids: 0, recent_partial_ids: 0, streams: 0 })
  })
})
