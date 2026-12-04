import { defineStore } from 'pinia'
import { shallowReactive } from 'vue'

import { api, apiPost } from '@/composables/useApi'
import { SESSION_USER_ID } from '@/stores/session'
import type { EngineRunSummary, EngineRunView, EngineSelector } from '@/types'

export interface EngineEndScope {
  userId: string
  appName: string
  sessionId: string
  cacheName: string
  sourceId: string | null
  traceId: string | null
}

type EndStoppedResult = { status: string; cache_name: string; stop_id: string | null; run_state: string | null }
export interface EngineEndOperation {
  id: number
  key: string
  promise: Promise<EndStoppedResult>
}
export type EngineEndSettlement = { operation: EngineEndOperation } & (
  { status: 'fulfilled' } | { status: 'rejected'; error: unknown }
)

/** The actual UI user and every source component participate; a bare cache never aliases a qualified one. */
export function stoppedEndKey(scope: EngineEndScope): string {
  return JSON.stringify([scope.userId, scope.appName, scope.sessionId,
    scope.cacheName, scope.sourceId, scope.traceId])
}

// Execute Engine B-mode view store (04 series doc 09 §2.2): thin, stateless wrappers over the
// read-only /engine routes. View state stays with the consumer; only pending exact reads can be observed.
function engineRunsUrl(appName: string, sessionId: string): string {
  const app = encodeURIComponent(appName)
  const user = encodeURIComponent(SESSION_USER_ID)
  const session = encodeURIComponent(sessionId)
  return `/apps/${app}/users/${user}/sessions/${session}/engine/runs`
}

function engineUrl(appName: string, sessionId: string): string {
  return engineRunsUrl(appName, sessionId).replace(/\/runs$/, '')
}

export const useEngineStore = defineStore('engine', () => {
  // Only in-flight actions survive a component/navigation change. No settled
  // history, errors, or response bodies accumulate in this registry.
  const pendingViews = new Map<string, { signal: AbortSignal; request: Promise<EngineRunView> }>()
  const pendingEnds = shallowReactive(new Map<string, EngineEndOperation>())
  const endListeners = new Map<string, Set<(event: EngineEndSettlement) => void>>()
  let nextEndId = 0

  function pendingStoppedEnd(scope: EngineEndScope): EngineEndOperation | null {
    return pendingEnds.get(stoppedEndKey(scope)) ?? null
  }

  function subscribeStoppedEnd(scope: EngineEndScope, listener: (event: EngineEndSettlement) => void): () => void {
    const key = stoppedEndKey(scope)
    let listeners = endListeners.get(key)
    if (!listeners) { listeners = new Set(); endListeners.set(key, listeners) }
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
      if (!listeners.size && endListeners.get(key) === listeners) endListeners.delete(key)
    }
  }

  function trackStoppedEnd(scope: EngineEndScope, action: () => Promise<EndStoppedResult>): EngineEndOperation {
    const key = stoppedEndKey(scope)
    const existing = pendingEnds.get(key)
    if (existing) return existing
    const operation = { id: ++nextEndId, key, promise: Promise.resolve().then(action) }
    pendingEnds.set(key, operation)
    const settle = (event: EngineEndSettlement) => {
      if (pendingEnds.get(key) !== operation) return
      pendingEnds.delete(key)
      for (const listener of [...(endListeners.get(key) ?? [])]) {
        // A view notification must never change the native action's outcome or
        // prevent other mounted observers from reconciling their own state.
        try { listener(event) } catch { /* The caller still owns the original promise. */ }
      }
    }
    void operation.promise.then(
      () => settle({ operation, status: 'fulfilled' }),
      error => settle({ operation, status: 'rejected', error }),
    )
    return operation
  }
  async function listRuns(appName: string, sessionId: string, limit = 20, signal?: AbortSignal): Promise<EngineRunSummary[]> {
    return api<EngineRunSummary[]>(`${engineRunsUrl(appName, sessionId)}?limit=${limit}`, { signal })
  }

  function viewIdentity(app: string, session: string, cache: string, source?: EngineSelector): string | null {
    return source?.source_id && source.trace_id
      ? JSON.stringify([SESSION_USER_ID, app, session, cache, source.source_id, source.trace_id])
      : null
  }

  function pendingView(app: string, session: string, cache: string, source?: EngineSelector): Promise<EngineRunView> | undefined {
    const key = viewIdentity(app, session, cache, source)
    const entry = key ? pendingViews.get(key) : undefined
    if (entry && !entry.signal.aborted) return entry.request.then(view => {
      entry.signal.throwIfAborted()
      return view
    })
  }

  async function getView(
    appName: string,
    sessionId: string,
    cacheName: string,
    since: string | null,
    signal?: AbortSignal,
    source?: EngineSelector,
  ): Promise<EngineRunView> {
    const params = new URLSearchParams()
    if (since) params.set('since', since)
    if (source?.source_id) params.set('source_id', source.source_id)
    if (source?.trace_id) params.set('trace_id', source.trace_id)
    const query = params.size ? `?${params}` : ''
    const request = api<EngineRunView>(`${engineRunsUrl(appName, sessionId)}/${encodeURIComponent(cacheName)}/view${query}`, { signal })
    const key = viewIdentity(appName, sessionId, cacheName, source)
    // The EngineView keeps ownership of its transport. Chat observes only a pending exact view.
    if (!key || !signal || signal.aborted) return request
    const entry = { signal, request }
    pendingViews.set(key, entry)
    try {
      return await request
    } finally {
      if (pendingViews.get(key) === entry) pendingViews.delete(key)
    }
  }

  /** alpha.104 (doc 255 final_plan Q15 甲, doc 256 H5): the one write the Web UI may do on a stopped engine run - end it (by the
   *  human); the session's newest run must be stopped and no host run may be active (409 codes in ApiError.code) */
  async function endStoppedRun(
    appName: string,
    sessionId: string,
  ): Promise<EndStoppedResult> {
    return apiPost(`${engineUrl(appName, sessionId)}/stopped/end`, {})
  }

  return { listRuns, getView, pendingView, endStoppedRun, pendingStoppedEnd, subscribeStoppedEnd, trackStoppedEnd }
})
