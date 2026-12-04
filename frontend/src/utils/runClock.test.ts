// 04 series doc 176: the bottom bar's run total. Facts of the isolated alpha.83 yijing run (doc 175 §4.1): started
// 16:42:11.908Z, ended 16:57:22.720Z, wall 910,812 ms, gate waiting 10,595 ms.
import { describe, expect, it } from 'vitest'

import { runTookSeconds, runTotalSeconds, type RunClock } from './runClock'

const START = '2026-09-21T16:42:11.908Z'
const clock = (over: Partial<RunClock> = {}): RunClock => ({ startedAt: START, humanWaitMs: 0, wallMs: null, clockOffsetMs: 0, ...over })
const at = (iso: string) => Date.parse(iso)

describe('runTotalSeconds', () => {
  it('counts from the run start, not from the start of this turn', () => {
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'RUNNING', clock())).toBe(300)
  })

  it('leaves out the time the run waited for gate answers', () => {
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'RUNNING', clock({ humanWaitMs: 10_595 }))).toBe(289)
  })

  it('corrects a client clock that differs from the server clock', () => {
    // this client runs 90 s behind the server: its "now" is 90 s early, the offset puts it back
    expect(runTotalSeconds(at('2026-09-21T16:45:41.908Z'), 'RUNNING', clock({ clockOffsetMs: 90_000 }))).toBe(300)
  })

  it('shows nothing for a run that is not running, without a start, or with an unreadable start', () => {
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'COMPLETED', clock())).toBeNull()   // no stale total from the run before
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'WAITING_USER', clock())).toBeNull()
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'RUNNING', null)).toBeNull()
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'RUNNING', clock({ startedAt: null }))).toBeNull()
    expect(runTotalSeconds(at('2026-09-21T16:47:11.908Z'), 'RUNNING', clock({ startedAt: 'yesterday' }))).toBeNull()
  })

  it('never goes negative', () => {
    expect(runTotalSeconds(at('2026-09-21T16:42:00.000Z'), 'RUNNING', clock())).toBe(0)
  })
})

describe('runTookSeconds', () => {
  it('is the closing wall time without the gate waiting - the engine\'s own accounting basis', () => {
    expect(runTookSeconds(clock({ wallMs: 910_812, humanWaitMs: 10_595 }))).toBe(900)
    expect(runTookSeconds(clock())).toBeNull()
    expect(runTookSeconds(null)).toBeNull()
  })
})
