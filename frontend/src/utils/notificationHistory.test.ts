import { reactive } from 'vue'
import { expect, it } from 'vitest'
import { NotificationHistory } from './notificationHistory'
import { NotificationTracker, NOTIFICATION_ID_LIMIT, NOTIFICATION_KEY_BYTES } from './notificationTracker'

const event = { event_id: 'one', agent: 'Owner', trigger_type: 'scheduled', timestamp: 1, text: 'notice' }
type Message = { text: string; source?: { trace: string } }
it('preserves the existing notification object missing from an older history, without copying source/body', () => {
  const projection = new NotificationHistory<Message>(), notice = { text: 'notice' }, stored = { text: 'saved' }
  projection.record(notice, 'A', event)
  expect(projection.merge('A', [notice], [stored], [])).toEqual([stored, notice])
  expect(projection.merge('A', [notice], [stored], [])[1]).toBe(notice)
  expect(notice).toEqual({ text: 'notice' })
})
it('prefers committed exact-ID/author material and never transfers the OOB body or source', () => {
  const projection = new NotificationHistory<Message>(), notice = { text: 'notice' }
  const stored = { text: 'canonical', source: { trace: 'verified' } }
  projection.record(notice, 'A', event)
  const result = projection.merge('A', [notice], [stored], [{ id: 'one', author: 'Owner' }])
  expect(result).toEqual([stored]); expect(result[0]).toBe(stored)
  expect(result[0]!.source).toEqual({ trace: 'verified' }); expect(notice).not.toHaveProperty('source')
})
it('does not carry another app/user/Session/epoch notification into a replacement', () => {
  const projection = new NotificationHistory<Message>(), notice = { text: 'notice' }
  projection.record(notice, 'A/user/session/epoch1', event)
  for (const scope of ['B/user/session/epoch1', 'A/other/session/epoch1', 'A/user/other/epoch1', 'A/user/session/epoch2']) {
    expect(projection.merge(scope, [notice], [], [])).toEqual([])
    expect(projection.current(scope, [notice])).toEqual([])
  }
})
it('does not treat another author or another Event ID as coverage', () => {
  const projection = new NotificationHistory<Message>(), notice = { text: 'notice' }
  projection.record(notice, 'A', event)
  expect(projection.merge('A', [notice], [], [{ id: 'one', author: 'Child' }, { id: 'other', author: 'Owner' }])).toEqual([notice])
})
it('does not infer exact REST identity for legacy same-text material', () => {
  const projection = new NotificationHistory<Message>(), notice = { text: 'same' }, stored = { text: 'same' }
  projection.record(notice, 'A', { ...event, event_id: undefined })
  expect(projection.merge('A', [notice], [stored], [{ id: 'unknown', author: 'Owner' }])).toEqual([stored, notice])
})
it('keeps immutable metadata across reactive wrappers and later mutation of the delivery object', () => {
  const projection = new NotificationHistory<Message>(), raw = { text: 'notice' }, delivered = { ...event }
  projection.record(raw, 'A', delivered); delivered.event_id = 'changed'; delivered.agent = 'Child'
  expect(projection.merge('A', [reactive(raw)], [], [{ id: 'one', author: 'Owner' }])).toEqual([])
})
it('returns exact removed indices for managed renderer ownership while retaining unrelated rows', () => {
  const projection = new NotificationHistory<Message>(), a = { text: 'a' }, b = { text: 'b' }, canonical = { text: 'canonical' }
  projection.record(a, 'A', event); projection.record(b, 'A', { ...event, event_id: 'two' })
  const result = projection.retire('A', [a, canonical, b], [{ id: 'one', author: 'Owner' }, { id: 'two', author: 'Owner' }])
  expect(result.removed).toEqual([0, 2]); expect(result.messages).toEqual([canonical]); expect(result.messages[0]).toBe(canonical)
})
it('merges 100000 visible notifications without a second body log and keeps the independent tracker bounds', () => {
  const projection = new NotificationHistory<Message>(), tracker = new NotificationTracker(), current: Message[] = []
  for (let index = 0; index < 100000; index++) {
    const notice = { text: 'shared body' }, delivery = { ...event, event_id: `id-${index}` }
    projection.record(notice, 'A', delivery); current.push(notice); tracker.accept('A', delivery)
  }
  const canonical = { text: 'canonical' }
  const result = projection.merge('A', current, [canonical], [{ id: 'id-99999', author: 'Owner' }])
  expect(result).toHaveLength(100000); expect(result[1]).toBe(current[0]); expect(result[99999]).toBe(current[99998])
  expect(tracker.diagnostics().entries).toBe(NOTIFICATION_ID_LIMIT)
  expect(tracker.diagnostics().keyBytes).toBeLessThanOrEqual(NOTIFICATION_KEY_BYTES)
  expect(current[0]).toEqual({ text: 'shared body' })
})
