import { expect, it } from 'vitest'
import { NotificationTracker, NOTIFICATION_ID_LIMIT, NOTIFICATION_KEY_BYTES } from './notificationTracker'

const notice = { agent: 'Owner', trigger_type: 'scheduled', timestamp: 100, text: 'same' }
it('uses event identity even when payload time/text change, without conflating distinct IDs', () => {
  const seen = new NotificationTracker()
  expect(seen.accept('scope', { ...notice, event_id: 'one' })).toBe(true)
  expect(seen.accept('scope', { ...notice, event_id: 'two' })).toBe(true)
  expect(seen.accept('scope', { ...notice, timestamp: 200, text: 'changed', event_id: 'one' })).toBe(false)
})
it('isolates app, actual user, Session, and history epoch scopes', () => {
  const seen = new NotificationTracker()
  for (const scope of [['A', 'u', 's', 1], ['B', 'u', 's', 1], ['B', 'v', 's', 1], ['B', 'v', 't', 1], ['B', 'v', 't', 2]]) {
    const key = JSON.stringify(scope)
    expect(seen.accept(key, { ...notice, event_id: 'one' })).toBe(true)
    expect(seen.accept(key, { ...notice, event_id: 'one' })).toBe(false)
  }
})
it('deduplicates complete legacy tuples while preserving every changed field', () => {
  const seen = new NotificationTracker()
  expect(seen.accept('scope', notice)).toBe(true)
  expect(seen.accept('scope', notice)).toBe(false)
  for (const changed of [{ agent: 'Child' }, { trigger_type: 'message' }, { timestamp: 200 }, { text: 'other' }]) {
    expect(seen.accept('scope', { ...notice, ...changed })).toBe(true)
  }
})
it('does not use missing or nonfinite legacy time as proof for hiding output', () => {
  const seen = new NotificationTracker()
  for (const timestamp of [undefined, NaN, Infinity]) {
    expect(seen.accept('scope', { ...notice, timestamp: timestamp as number })).toBe(true)
    expect(seen.accept('scope', { ...notice, timestamp: timestamp as number })).toBe(true)
  }
  expect(seen.diagnostics()).toEqual({ entries: 0, keyBytes: 0 })
})
it('shows oversized legacy and ID keys without retaining them', () => {
  const seen = new NotificationTracker(), huge = 'x'.repeat(NOTIFICATION_KEY_BYTES)
  for (const event of [{ ...notice, text: huge }, { ...notice, event_id: huge }]) {
    expect(seen.accept('scope', event)).toBe(true)
    expect(seen.accept('scope', event)).toBe(true)
  }
  expect(seen.diagnostics()).toEqual({ entries: 0, keyBytes: 0 })
})
it('accepts 100000 distinct IDs with a bounded recent window and explicit eviction semantics', () => {
  const seen = new NotificationTracker()
  for (let index = 0; index < 100000; index++) {
    expect(seen.accept('scope', { ...notice, event_id: `event-${index}` })).toBe(true)
  }
  expect(seen.diagnostics().entries).toBe(NOTIFICATION_ID_LIMIT)
  expect(seen.diagnostics().keyBytes).toBeLessThanOrEqual(NOTIFICATION_KEY_BYTES)
  expect(seen.accept('scope', { ...notice, event_id: 'event-99999' })).toBe(false)
  expect(seen.accept('scope', { ...notice, event_id: 'event-0' })).toBe(true)
})
it('bounds legacy body keys by bytes as well as item count under 100000 occurrences', () => {
  const seen = new NotificationTracker()
  for (let index = 0; index < 100000; index++) {
    expect(seen.accept('scope', { ...notice, timestamp: index, text: 'x'.repeat(1024) })).toBe(true)
  }
  expect(seen.diagnostics().entries).toBeLessThan(NOTIFICATION_ID_LIMIT)
  expect(seen.diagnostics().keyBytes).toBeLessThanOrEqual(NOTIFICATION_KEY_BYTES)
})
it('streams large committed histories through the same bounded ID window', () => {
  const seen = new NotificationTracker()
  function* history() { for (let index = 0; index < 100000; index++) yield `saved-${index}` }
  seen.seed('scope', history())
  expect(seen.diagnostics().entries).toBe(NOTIFICATION_ID_LIMIT)
  expect(seen.diagnostics().keyBytes).toBeLessThanOrEqual(NOTIFICATION_KEY_BYTES)
  expect(seen.accept('scope', { ...notice, event_id: 'saved-99999' })).toBe(false)
  expect(seen.accept('scope', { ...notice, event_id: 'saved-0' })).toBe(true)
})
