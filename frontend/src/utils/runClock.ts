// 04 series doc 176: the run clock behind the chat's bottom bar ("[3/8] Start · 执行中 · 38 s · 总 12m 05s").
// The total is the engine's own basis for a run's duration: wall time since the run started, without the time the run
// waited for the human at gates (the closing accounting reports wall_ms and human_wait_ms apart for the same reason).

export interface RunClock {
  /** run start, ISO time of the SERVER clock */
  startedAt: string | null
  /** time spent waiting for gate answers so far (ms) */
  humanWaitMs: number
  /** closing wall time (ms); null while the run is open */
  wallMs: number | null
  /** server clock minus this client's clock (ms), measured on the latest view response */
  clockOffsetMs: number
}

/** Seconds the RUNNING run has taken so far; null when there is no open run to time (no stale total from an earlier run). */
export function runTotalSeconds(now: number, runState: string | null, clock: RunClock | null): number | null {
  if (runState !== 'RUNNING' || !clock?.startedAt) return null
  const started = Date.parse(clock.startedAt)
  if (Number.isNaN(started)) return null
  return Math.max(0, Math.floor((now + clock.clockOffsetMs - started - clock.humanWaitMs) / 1000))
}

/** Seconds a finished run took, on the same basis; null while the run is open. */
export function runTookSeconds(clock: RunClock | null): number | null {
  if (clock?.wallMs == null) return null
  return Math.max(0, Math.floor((clock.wallMs - clock.humanWaitMs) / 1000))
}
