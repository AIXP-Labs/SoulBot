import { describe, expect, it } from 'vitest'
import { readRunSnapshot, type RunSnapshotPage } from './runSnapshot'
import type { SessionRun } from '@/types'

const run = { run_id: 'r1', last_seq: 6, status: 'RUNNING' } as SessionRun
function page(seqs: number[], through: number, next: number | null): RunSnapshotPage {
  return { run, through_seq: through, next_after_seq: next,
    events: seqs.map(seq => ({ seq, event: { author: 'agent', partial: true, content: { parts: [{ text: `raw-${seq}` }] } } })) }
}
describe('a139 committed run snapshot', () => {
  it('pins the first high-water mark through paging and never advertises an unread cursor', async () => {
    const calls: unknown[] = []
    const result = await readRunSnapshot(async (after, through) => {
      calls.push([after, through])
      return after === 0 ? page([1, 2], 3, 2) : page([3], 3, null)
    })
    expect(calls).toEqual([[0, undefined], [2, 3]])
    expect(result.events.map(x => x.seq)).toEqual([1, 2, 3])
    expect(result.through_seq).toBe(3)
    expect(result.events[2]!.event.content!.parts![0]!.text).toBe('raw-3')
  })
  it('accepts an empty, actually committed prefix', async () => {
    expect((await readRunSnapshot(async () => page([], 0, null))).through_seq).toBe(0)
  })
  it.each([page([2], 2, null), page([1], 2, null), page([], 3, 0), page([1], 0, null)])('rejects gaps and false cursors', async value => {
    await expect(readRunSnapshot(async () => value)).rejects.toThrow()
  })
  it('propagates cancellation and does not continue reading', async () => {
    await expect(readRunSnapshot(async () => { throw new DOMException('cancelled', 'AbortError') })).rejects.toThrow('cancelled')
  })
})
