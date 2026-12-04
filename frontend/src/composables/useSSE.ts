import { onUnmounted, ref } from 'vue'
import { sseUrl } from './useApi'
import type { AgentEvent } from '@/types'
import { sharedRunResponse } from '../utils/sharedRunStream'

/** alpha.104 (04 series doc 255 final_plan §4.1 H6 / doc 256 H6, Q8): how long a Stop pressed before the run id arrived keeps the
 *  request open waiting for `X-SoulBot-Run-Id`; after that the request is aborted locally and the stop is reported as uncertain */
export const STOP_WAIT_FOR_RUN_ID_MS = 10_000

/** Observation identity only; a snapshot never owns or cancels a request. */
export interface StopTarget {
  appName: string
  userId: string
  sessionId: string
  runId: string | null
  observationEpoch: number
}

/** A cancellation receipt belongs to the request that learned this exact target. */
export type StopOutcome =
  | { status: 'stopped'; target: Readonly<StopTarget> }
  | { status: 'uncertain'; target: Readonly<StopTarget> | null }
  | { status: 'failed'; target: Readonly<StopTarget & { runId: string }>; error: Error }

function isTerminalAgentEvent(event: AgentEvent): boolean {
  if (event.host_publication) return false
  if (event.partial || event.internal || event.synthetic) return false
  if (event.error_code) return true
  if (event.actions?.skip_summarization) return true
  const parts = event.content?.parts ?? []
  return parts.length > 0 && parts.every(
    part => !part.function_call && !part.function_response,
  )
}

export function useSSE() {
  const isStreaming = ref(false)
  const error = ref<string | null>(null)
  const activity = ref<AgentEvent['activity'] | null>(null)
  const lastActivityAt = ref<number | null>(null)
  const activeRunId = ref<string | null>(null)
  // Control identity survives an unavailable observer; this is not proof of execution status.
  const runState = ref<'running' | 'unknown' | null>(null)
  /** alpha.104 (Q8): Stop was pressed before the run id arrived; rendering is suppressed, the request stays open */
  const stopPending = ref(false)
  let activeController: AbortController | null = null
  let activeIdentity: { appName: string, userId: string, sessionId: string } | null = null
  let requestEpoch = 0
  let pendingStop: {
    phase: 'waiting' | 'cancelling'
    promise: Promise<StopOutcome>
    resolve: (outcome: StopOutcome) => void
    timer: ReturnType<typeof setTimeout>
  } | null = null

  function stopTarget(): Readonly<StopTarget> | null {
    const runId = activeRunId.value
    return activeIdentity ? { ...activeIdentity, runId, observationEpoch: requestEpoch } : null
  }

  /** resolve-once helper (alpha.104): every path that ends a pending stop goes through it */
  function settlePendingStop(outcome: StopOutcome): void {
    const pending = pendingStop
    if (!pending) return
    pendingStop = null
    clearTimeout(pending.timer)
    stopPending.value = false
    pending.resolve(outcome)
  }

  function abandonPendingStop(): void {
    // A sent cancel still owns its receipt and the caller's pending slot after
    // leaving the observer. Only an abandoned header wait settles uncertain.
    if (pendingStop?.phase === 'waiting') {
      settlePendingStop({ status: 'uncertain', target: stopTarget() })
    } else {
      pendingStop = null
      stopPending.value = false
    }
  }

  function cancel() {
    abandonPendingStop()
    requestEpoch += 1
    const controller = activeController
    activeController = null
    if (controller && !controller.signal.aborted) controller.abort()
    activeRunId.value = null
    runState.value = null
    activeIdentity = null
    isStreaming.value = false
    error.value = null
    activity.value = null
    lastActivityAt.value = null
  }

  /** Retire only the captured observer after the caller confirms Host terminal evidence. */
  function retireObservation(target: Readonly<StopTarget>): boolean {
    const current = stopTarget()
    if (!current || current.observationEpoch !== target.observationEpoch
      || current.runId !== target.runId || current.appName !== target.appName
      || current.userId !== target.userId || current.sessionId !== target.sessionId) return false
    cancel()
    return true
  }

  function beginRequest(
    identity: { appName: string, userId: string, sessionId: string },
    runId: string | null,
  ) {
    abandonPendingStop()
    const epoch = ++requestEpoch
    if (activeController && !activeController.signal.aborted) {
      activeController.abort()
    }
    const controller = new AbortController()
    activeController = controller
    activeIdentity = identity
    activeRunId.value = runId
    runState.value = runId ? 'running' : null
    isStreaming.value = true
    error.value = null
    activity.value = null
    lastActivityAt.value = Date.now()
    return { epoch, controller }
  }

  /** the cancel POST for a known run id: true on 2xx, throws otherwise (the caller reports the failure, doc 256 H6) */
  async function postCancel(
    identity: { appName: string, userId: string, sessionId: string },
    runId: string,
  ): Promise<boolean> {
    const app = encodeURIComponent(identity.appName)
    const user = encodeURIComponent(identity.userId)
    const session = encodeURIComponent(identity.sessionId)
    const run = encodeURIComponent(runId)
    const url = `/apps/${app}/users/${user}/sessions/${session}/runs/${run}/cancel`
    const response = await fetch(sseUrl(url), { method: 'POST' })
    if (!response.ok) throw new Error(`Server error ${response.status}`)
    return true
  }

  async function consumeStream(
    responsePromise: Promise<Response>,
    epoch: number,
    controller: AbortController,
    onEvent: (event: AgentEvent) => void,
    initialSeq = 0,
    reconnectAttempt = 0,
    previouslyRunning = false,
  ): Promise<boolean> {
    const ownsRequest = () => (
      epoch === requestEpoch
      && activeController === controller
      && !controller.signal.aborted
    )

    let lastSeq = initialSeq
    let knownRunning = previouslyRunning
    let retireTarget = false
    const resumeObservation = async (): Promise<boolean | null> => {
      const identity = activeIdentity
      const runId = activeRunId.value
      if (!identity || !runId || !ownsRequest()) return null
      const base = `/apps/${encodeURIComponent(identity.appName)}/users/${encodeURIComponent(identity.userId)}/sessions/${encodeURIComponent(identity.sessionId)}`
      try {
        // An outage or an empty active-run result does not retire a known Run.
        // Only explicit Host terminal metadata or a changed identity can do so.
        runState.value = 'unknown'
        const response = await fetch(sseUrl(`${base}/active-run`), { signal: controller.signal })
        if (!ownsRequest()) return false
        const active = response.ok ? await response.json() : null
        if (!ownsRequest()) return false
        if (active?.run_id && active.run_id !== runId) {
          retireTarget = true
          knownRunning = false
          return null
        }
        const running = active?.run_id === runId && ['STARTING', 'RUNNING'].includes(active.status)
        if (active?.run_id === runId && ['COMPLETED', 'FAILED', 'CANCELLED', 'INTERRUPTED'].includes(active.status)) {
          retireTarget = true
          knownRunning = false
          return null
        }
        // The terminal row can advance after active-run was read, or active-run
        // can already be empty. A missing row is still uncertainty, not idle.
        try {
          const latestResponse = await fetch(sseUrl(`${base}/runs?limit=1`), { signal: controller.signal })
          if (!ownsRequest()) return false
          if (latestResponse.ok) {
            const rows = await latestResponse.json()
            if (!ownsRequest()) return false
            const latest = Array.isArray(rows) ? rows[0] : null
            if (latest?.run_id && (latest.run_id !== runId
              || ['COMPLETED', 'FAILED', 'CANCELLED', 'INTERRUPTED'].includes(latest.status))) {
              retireTarget = true
              knownRunning = false
              return null
            }
          }
        } catch { /* Exact healthy active-run proof remains sufficient to observe. */ }
        if (!ownsRequest()) return false
        knownRunning = !!running
        if (!knownRunning) return null
        runState.value = 'running'
        if (!ownsRequest()) return false
        if (reconnectAttempt >= 3) return null
        error.value = '连接中断，正在恢复同一运行…'
        await new Promise<void>(resolve => {
          const done = () => { clearTimeout(timer); controller.signal.removeEventListener('abort', done); resolve() }
          const timer = setTimeout(done, 250 * 2 ** reconnectAttempt)
          controller.signal.addEventListener('abort', done, { once: true })
          if (controller.signal.aborted) done()
        })
        if (!ownsRequest()) return false
        return consumeStream(fetch(sseUrl(`${base}/runs/${encodeURIComponent(runId)}/events?after_seq=${lastSeq}`), {
          signal: controller.signal,
        }), epoch, controller, onEvent, lastSeq, reconnectAttempt + 1, true)
      } catch {
        if (ownsRequest()) { knownRunning = false; runState.value = 'unknown' }
        return null // Preserve the transport error and received text; never replay execution.
      }
    }
    try {
      const resp = await responsePromise
      if (!resp.ok) {
        const text = await resp.text()
        throw new Error(`Server error ${resp.status}: ${text}`)
      }
      const responseRunId = resp.headers.get('X-SoulBot-Run-Id')
      if (responseRunId && ownsRequest()) activeRunId.value = responseRunId
      if (responseRunId && ownsRequest() && pendingStop) {
        // alpha.104 (Q8): Stop was pressed before this header arrived - cancel on the server now, then abort locally
        const pending = pendingStop
        const target = Object.freeze({ ...activeIdentity!, runId: responseRunId, observationEpoch: epoch })
        pending.phase = 'cancelling'
        clearTimeout(pending.timer)
        stopPending.value = false                          // nothing of this request renders anyway: it returns below
        let outcome: StopOutcome
        try {
          await postCancel(target, target.runId)
          outcome = { status: 'stopped', target }
        } catch (cause) {
          outcome = { status: 'failed', target, error: cause instanceof Error ? cause : new Error(String(cause)) }
        }
        if (pendingStop === pending) pendingStop = null
        if (ownsRequest()) {                              // a late result must neither abort nor report errors into a newer request
          cancel()
          if (outcome.status === 'failed') error.value = outcome.error.message
        }
        pending.resolve(outcome)
        return false
      }
      if (!resp.body) throw new Error('Server returned an empty SSE response')

      const reader = resp.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let receivedEvent = false
      let receivedFinalEvent = false
      let pendingId: number | null = null

      const dispatchData = (data: string) => {
        if (pendingId !== null && pendingId <= lastSeq) return
        try {
          const event: AgentEvent = JSON.parse(data)
          if (pendingId !== null) lastSeq = pendingId
          receivedEvent = true
          if (isTerminalAgentEvent(event)) receivedFinalEvent = true
          if (ownsRequest() && !stopPending.value) {   // alpha.104: rendering stops while a stop waits for the run id; the request stays open
            if (reconnectAttempt) error.value = null
            lastActivityAt.value = Date.now()
            if (event.activity) activity.value = event.activity
            onEvent(event)
          }
        } catch {
          // A fully malformed stream is reported as empty below.
        } finally {
          pendingId = null
        }
      }

      const processLine = (line: string) => {
        if (line.startsWith('id:')) {
          const value = Number.parseInt(line.substring(3).trim(), 10)
          pendingId = Number.isFinite(value) ? value : null
          return
        }
        if (!line.startsWith('data:')) return
        const data = line.substring(5).trim()
        if (data) dispatchData(data)
      }

      while (true) {
        const { done, value } = await reader.read()
        if (!ownsRequest()) return false
        if (done) {
          buffer += decoder.decode()
          break
        }
        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        for (const line of lines) processLine(line.replace(/\r$/, ''))
      }
      if (buffer) processLine(buffer.replace(/\r$/, ''))

      if (ownsRequest()) {
        if (!receivedFinalEvent) error.value = receivedEvent
          ? 'Agent stream ended without a final response.'
          : 'Agent stream ended without a response.'
        // A child reply can be final while the owning Host run is still running.
        // Check that run even when a final was seen; only observation GETs retry.
        const recovered = await resumeObservation()
        if (recovered !== null) return recovered
        if (knownRunning && !error.value) error.value = 'Agent stream ended before the Host run completed.'
      }
      return ownsRequest()
    } catch (cause: unknown) {
      if (!ownsRequest() || controller.signal.aborted) return false
      error.value = cause instanceof Error ? cause.message : String(cause)
      const recovered = await resumeObservation()
      if (recovered !== null) return recovered
      return true
    } finally {
      if (epoch === requestEpoch && activeController === controller) {
        settlePendingStop({ status: 'uncertain', target: stopTarget() }) // stream ended before a Run id arrived
        activeController = null
        if (activeIdentity && activeRunId.value && !retireTarget && !controller.signal.aborted) {
          if (runState.value === 'running') {
            error.value = '自动重连已暂停；可停止运行或恢复观察。'
          } else {
            runState.value = 'unknown'
            if (!error.value) error.value = '连接已中断；运行状态未确认。'
          }
        } else {
          activeRunId.value = null
          activeIdentity = null
          runState.value = null
        }
        isStreaming.value = false
        activity.value = null
        lastActivityAt.value = null
      }
    }
  }

  async function sendMessage(
    appName: string,
    userId: string,
    sessionId: string,
    message: string,
    onEvent: (event: AgentEvent) => void,
  ): Promise<boolean> {
    const { epoch, controller } = beginRequest(
      { appName, userId, sessionId },
      null,
    )
    return consumeStream(
      fetch(sseUrl('/run_sse'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          app_name: appName,
          user_id: userId,
          session_id: sessionId,
          new_message: { role: 'user', parts: [{ text: message }] },
          streaming: true,
        }),
      }),
      epoch,
      controller,
      onEvent,
    )
  }

  async function attachRun(
    appName: string,
    userId: string,
    sessionId: string,
    runId: string,
    onEvent: (event: AgentEvent) => void,
    afterSeq = 0,
  ): Promise<boolean> {
    const { epoch, controller } = beginRequest(
      { appName, userId, sessionId },
      runId,
    )
    const app = encodeURIComponent(appName)
    const user = encodeURIComponent(userId)
    const session = encodeURIComponent(sessionId)
    const run = encodeURIComponent(runId)
    const url = `/apps/${app}/users/${user}/sessions/${session}/runs/${run}/events`
    return consumeStream(
      sharedRunResponse(sseUrl(url), afterSeq, controller.signal) ?? fetch(sseUrl(`${url}?after_seq=${afterSeq}`), {
        signal: controller.signal,
      }),
      epoch,
      controller,
      onEvent,
      afterSeq,
    )
  }

  /** Explicit retry only: use the captured target without changing any observer. */
  async function cancelTarget(target: Readonly<StopTarget>): Promise<boolean> {
    if (!target.runId) throw new Error('Cannot retry Stop without a known run id')
    return postCancel(target, target.runId)
  }

  async function stopRunOutcome(): Promise<StopOutcome> {
    const identity = activeIdentity
    const runId = activeRunId.value
    const epoch = requestEpoch
    const controller = activeController
    if (!identity) {
      cancel()
      return { status: 'uncertain', target: null }
    }
    // Header arrival migrates the same pending action; it never starts a second POST.
    if (pendingStop) return pendingStop.promise
    if (runId) {
      const target = Object.freeze({ ...identity, runId, observationEpoch: epoch })
      try {
        await postCancel(identity, runId)
        return { status: 'stopped', target }
      } catch (cause) {
        return { status: 'failed', target, error: cause instanceof Error ? cause : new Error(String(cause)) }
      } finally {
        // The same epoch may already have paused its observer while this POST
        // was pending; a later request always advances the epoch.
        if (epoch === requestEpoch && (activeController === controller || activeController === null)
          && activeIdentity === identity && activeRunId.value === runId) cancel()
      }
    }
    // alpha.104 (Q8): no run id yet - the server could not be told, so the request stays open (rendering suppressed) and the
    // cancel POST goes out from consumeStream when X-SoulBot-Run-Id arrives; the promise resolves once that POST is answered
    stopPending.value = true
    let resolve!: (outcome: StopOutcome) => void
    const promise = new Promise<StopOutcome>(r => { resolve = r })
    const timer = setTimeout(() => {
      if (!pendingStop) return
      settlePendingStop({ status: 'uncertain', target: stopTarget() })
      cancel()
      error.value = 'Stop was requested before the run id arrived; the server run may still be running.'   // after cancel(), which resets it
    }, STOP_WAIT_FOR_RUN_ID_MS)
    pendingStop = { phase: 'waiting', promise, resolve, timer }
    return promise
  }

  /** Preserve the legacy boolean API; detailed receipts are opt-in for callers. */
  async function stopRun(): Promise<boolean> {
    const knownAtPress = activeRunId.value !== null
    const outcome = await stopRunOutcome()
    if (outcome.status === 'failed' && knownAtPress) throw outcome.error
    return outcome.status === 'stopped'
  }

  onUnmounted(cancel)

  return {
    isStreaming,
    stopPending,
    error,
    activity,
    lastActivityAt,
    activeRunId,
    runState,
    stopTarget,
    sendMessage,
    attachRun,
    stopRun,
    stopRunOutcome,
    cancelTarget,
    retireObservation,
    cancel,
  }
}
