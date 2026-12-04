import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { ApiError, api, apiPost, apiDelete } from '@/composables/useApi'
import type { Session, SessionDeletionReport, SessionDetail, SessionRun } from '@/types'
import { getLocalStorage, removeLocalStorage, setLocalStorage } from '@/utils/storage'
import { readRunSnapshot, type RunSnapshotPage } from '@/utils/runSnapshot'

export const SESSION_USER_ID = 'default'
const SESSION_PAGE_SIZE = 100

interface SessionSummaryPage {
  items: Session[]
  next_cursor: string | null
}

/** A caller may transfer its scope lease across this operation's own selection. */
export type SessionSelectionCommit = (sessionId: string | null, commit: () => void) => void

export function sessionDeleteErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.code === 'SESSION_RUN_ACTIVE') {
    return 'This Session is still running. Stop it before deleting.'
  }
  if (error instanceof ApiError && error.code === 'SESSION_HAS_STOPPED_RUN') {   // alpha.104 (doc 256 H5, Q15 甲)
    return 'This session has a stopped engine run. End it first, or confirm ending it together with the delete.'
  }
  return error instanceof Error ? error.message : String(error)
}

function sessionCollectionUrl(appName: string): string {
  const app = encodeURIComponent(appName)
  const user = encodeURIComponent(SESSION_USER_ID)
  return `/apps/${app}/users/${user}/sessions`
}

function sessionResourceUrl(appName: string, sessionId: string): string {
  return `${sessionCollectionUrl(appName)}/${encodeURIComponent(sessionId)}`
}

export const useSessionStore = defineStore('session', () => {
  const sessions = ref<Session[]>([])
  const currentSessionId = ref<string | null>(getLocalStorage('soulbot:lastSession'))
  const currentApp = ref<string | null>(null)
  const nextSessionsCursor = ref<string | null>(null)
  const loadingMoreSessions = ref(false)
  let operationEpoch = 0
  let activeReadController: AbortController | null = null
  let moreRequest: { epoch: number; cursor: string; controller: AbortController } | null = null

  function invalidatePagination() {
    moreRequest?.controller.abort()
    moreRequest = null
    loadingMoreSessions.value = false
    nextSessionsCursor.value = null
  }

  interface OperationLease {
    epoch: number
    signal: AbortSignal
  }

  const currentSession = computed(() =>
    sessions.value.find(s => s.id === currentSessionId.value) ?? null
  )

  function ownsOperation(appName: string, epoch: number): boolean {
    return currentApp.value === appName && operationEpoch === epoch
  }

  function beginOperation(appName: string): OperationLease {
    invalidatePagination()
    activeReadController?.abort()
    const controller = new AbortController()
    activeReadController = controller
    const previousApp = currentApp.value
    const storedAgent = getLocalStorage('soulbot:lastAgent') || ''
    operationEpoch += 1
    currentApp.value = appName

    if (
      (previousApp !== null && previousApp !== appName)
      || (storedAgent && storedAgent !== appName)
    ) {
      sessions.value = []
      selectSession(null)
    }
    if (appName) {
      setLocalStorage('soulbot:lastAgent', appName)
    }

    return { epoch: operationEpoch, signal: controller.signal }
  }

  function clearSessions() {
    invalidatePagination()
    activeReadController?.abort()
    activeReadController = null
    operationEpoch += 1
    currentApp.value = null
    sessions.value = []
    selectSession(null)
  }

  function cancelPendingReads() {
    invalidatePagination()
    activeReadController?.abort()
    activeReadController = null
    operationEpoch += 1
  }

  async function refreshCliIdentity(
    appName: string,
    epoch: number,
    signal: AbortSignal,
    ownsRequest: () => boolean = () => true,
    select: (sessionId: string | null) => void = selectSession,
  ): Promise<boolean> {
    try {
      const info = await api<{ cli_name: string }>('/cli-info', { signal })
      if (!ownsOperation(appName, epoch) || !ownsRequest()) return false
      const currentCli = info.cli_name || ''
      const storedCli = getLocalStorage('soulbot:lastCli') || ''
      if (storedCli && storedCli !== currentCli) {
        select(null)
      }
      if (currentCli) {
        setLocalStorage('soulbot:lastCli', currentCli)
      }
    } catch {
      // /cli-info unavailable — best-effort, skip
    }
    return ownsOperation(appName, epoch) && ownsRequest()
  }

  function commitSessions(loaded: Session[], select: (sessionId: string | null) => void = selectSession, complete = true) {
    sessions.value = loaded
    // An incomplete first page cannot prove an older selected Session is gone.
    if (complete && currentSessionId.value && !loaded.some(s => s.id === currentSessionId.value)) {
      select(null)
    }
    if (!currentSessionId.value && loaded.length > 0) {
      select(loaded[0]?.id ?? null)
    }
  }

  async function readSessionPage(appName: string, signal: AbortSignal, cursor?: string): Promise<SessionSummaryPage> {
    const query = `?limit=${SESSION_PAGE_SIZE}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`
    const value = await api<SessionSummaryPage | Session[]>(`${sessionCollectionUrl(appName)}${query}`, { signal })
    // Compatibility with an older Host that ignores the new optional query.
    if (Array.isArray(value)) return { items: value, next_cursor: null }
    if (!value || !Array.isArray(value.items) || !(value.next_cursor === null || typeof value.next_cursor === 'string')) {
      throw new Error('Invalid Session page response')
    }
    return value
  }

  async function loadMoreSessions(appName: string, ownsRequest: () => boolean = () => true) {
    const cursor = nextSessionsCursor.value
    if (!ownsRequest() || currentApp.value !== appName || !cursor || moreRequest) return
    const request = { epoch: operationEpoch, cursor, controller: new AbortController() }
    moreRequest = request
    loadingMoreSessions.value = true
    try {
      const page = await readSessionPage(appName, request.controller.signal, cursor)
      if (!ownsRequest() || !ownsOperation(appName, request.epoch) || moreRequest !== request || nextSessionsCursor.value !== cursor) return
      if (page.next_cursor === cursor) throw new Error('Session cursor did not advance')
      const seen = new Set(sessions.value.map(session => session.id))
      const appended = page.items.filter(session => {
        if (seen.has(session.id)) return false
        seen.add(session.id)
        return true
      })
      nextSessionsCursor.value = page.next_cursor
      commitSessions([...sessions.value, ...appended], selectSession, page.next_cursor === null)
    } catch (error) {
      if (!ownsRequest() || request.controller.signal.aborted || !ownsOperation(appName, request.epoch) || moreRequest !== request) return
      throw error
    } finally {
      if (moreRequest === request) {
        moreRequest = null
        loadingMoreSessions.value = false
      }
    }
  }

  async function refreshSessions(
    appName: string,
    epoch: number,
    autoCreate: boolean,
    signal: AbortSignal,
    ownsRequest: () => boolean = () => true,
    select: (sessionId: string | null) => void = selectSession,
  ): Promise<void> {
    if (!ownsOperation(appName, epoch) || !ownsRequest()) return
    const collectionUrl = sessionCollectionUrl(appName)
    const page = await readSessionPage(appName, signal)
    if (!ownsOperation(appName, epoch) || !ownsRequest()) return

    nextSessionsCursor.value = page.next_cursor
    commitSessions(page.items, select, page.next_cursor === null)
    if (!autoCreate || page.items.length > 0 || page.next_cursor || !ownsRequest()) return

    const created = await apiPost<Session>(collectionUrl, {})
    if (!ownsOperation(appName, epoch) || !ownsRequest()) return
    select(created.id)

    const refreshed = await readSessionPage(appName, signal)
    if (!ownsOperation(appName, epoch) || !ownsRequest()) return
    nextSessionsCursor.value = refreshed.next_cursor
    commitSessions(refreshed.items, select, refreshed.next_cursor === null)
  }

  async function loadSessions(appName: string, ownsRequest: () => boolean = () => true, onSelectionCommit?: SessionSelectionCommit) {
    if (!ownsRequest()) return
    const { epoch, signal } = beginOperation(appName)
    const select = (sessionId: string | null) => {
      if (onSelectionCommit) onSelectionCommit(sessionId, () => selectSession(sessionId))
      else selectSession(sessionId)
    }
    try {
      if (!await refreshCliIdentity(appName, epoch, signal, ownsRequest, select)) return
      await refreshSessions(appName, epoch, true, signal, ownsRequest, select)
    } catch (error) {
      if (!ownsRequest() || signal.aborted && !ownsOperation(appName, epoch)) return
      throw error
    }
  }

  async function createSession(appName: string): Promise<Session> {
    const { epoch, signal } = beginOperation(appName)
    const session = await apiPost<Session>(sessionCollectionUrl(appName), {})
    if (!ownsOperation(appName, epoch)) return session

    selectSession(session.id)
    await refreshSessions(appName, epoch, false, signal)
    return session
  }

  /** `options.endStopped` (alpha.104, doc 256 H5 / Q15 甲): the human confirmed ending the session's stopped engine run together
   *  with the delete; without it the server answers 409 `SESSION_HAS_STOPPED_RUN` for such a session */
  async function deleteSession(
    appName: string,
    sessionId: string,
    options?: { endStopped?: boolean },
  ): Promise<SessionDeletionReport | undefined> {
    const reports = await deleteSessions(appName, [sessionId], options)
    return reports[0]
  }

  async function deleteSessions(
    appName: string,
    sessionIds: string[],
    options?: { endStopped?: boolean },
  ): Promise<SessionDeletionReport[]> {
    const uniqueIds = [...new Set(sessionIds)]
    if (uniqueIds.length === 0) return []

    const query = options?.endStopped ? '?end_stopped=true' : ''
    const { epoch, signal } = beginOperation(appName)
    const results = await Promise.allSettled(
      uniqueIds.map(sessionId => apiDelete<SessionDeletionReport>(
        `${sessionResourceUrl(appName, sessionId)}${query}`,
      )),
    )
    const deleteFailure = results.find(
      (result): result is PromiseRejectedResult => result.status === 'rejected',
    )
    let refreshFailure: unknown
    if (ownsOperation(appName, epoch)) {
      try {
        await refreshSessions(appName, epoch, true, signal)
      } catch (error) {
        if (!signal.aborted || ownsOperation(appName, epoch)) {
          refreshFailure = error
        }
      }
    }

    if (deleteFailure) throw deleteFailure.reason
    if (refreshFailure) throw refreshFailure
    return results.flatMap(result => result.status === 'fulfilled' ? [result.value] : [])
  }

  async function getSessionDetail(
    appName: string,
    sessionId: string,
    signal?: AbortSignal,
  ): Promise<SessionDetail> {
    return api<SessionDetail>(sessionResourceUrl(appName, sessionId), { signal })
  }

  async function getActiveRun(
    appName: string,
    sessionId: string,
    signal?: AbortSignal,
  ): Promise<SessionRun | null> {
    return api<SessionRun | null>(
      `${sessionResourceUrl(appName, sessionId)}/active-run`,
      { signal },
    )
  }

  async function listSessionRuns(
    appName: string,
    sessionId: string,
    limit = 50,
    signal?: AbortSignal,
  ): Promise<SessionRun[]> {
    return api<SessionRun[]>(
      `${sessionResourceUrl(appName, sessionId)}/runs?limit=${limit}`,
      { signal },
    )
  }

  function selectSession(sessionId: string | null) {
    currentSessionId.value = sessionId
    if (sessionId) {
      setLocalStorage('soulbot:lastSession', sessionId)
    } else {
      removeLocalStorage('soulbot:lastSession')
    }
  }

  async function getRunSnapshot(appName: string, sessionId: string, runId: string, signal?: AbortSignal) {
    const url = `${sessionResourceUrl(appName, sessionId)}/runs/${encodeURIComponent(runId)}/snapshot`
    return readRunSnapshot((after, through) => api<RunSnapshotPage>(
      `${url}?after_seq=${after}${through === undefined ? '' : `&through_seq=${through}`}`,
      { signal },
    ))
  }

  return {
    sessions,
    currentSessionId,
    currentApp,
    currentSession,
    nextSessionsCursor,
    loadingMoreSessions,
    loadMoreSessions,
    clearSessions,
    cancelPendingReads,
    loadSessions,
    createSession,
    deleteSession,
    deleteSessions,
    getSessionDetail,
    getActiveRun,
    listSessionRuns,
    getRunSnapshot,
    selectSession,
  }
})
