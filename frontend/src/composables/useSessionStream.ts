import { onUnmounted, ref, watch } from 'vue'
import type { Ref } from 'vue'
import { sseUrl } from './useApi'
import { SESSION_USER_ID } from '@/stores/session'
import { droppedEventCount } from '@/utils/sessionStreamHub'

export interface SessionStreamEvent {
  /** Stable persisted Agent Event identity; absent on older servers. */
  event_id?: string
  kind?: 'run_changed'
  run_id?: string
  agent: string
  text: string
  /** the five the server forwards (spec §2.8): alpha.105 (doc 259) adds `engine` (a text the host posted outside a turn), `supply_probe`
   *  and `engine_recovery` (texts posted inside a probe / restart re-entry turn) so an open page sees the re-entry live */
  trigger_type: 'scheduled' | 'message' | 'engine' | 'supply_probe' | 'engine_recovery' | 'user'
  timestamp: number
}

export function sessionStreamUrl(appName: string, sessionId: string): string {
  const app = encodeURIComponent(appName)
  const user = encodeURIComponent(SESSION_USER_ID)
  const session = encodeURIComponent(sessionId)
  return sseUrl(`/apps/${app}/users/${user}/sessions/${session}/events/stream`)
}

/**
 * Long-lived SSE connection for out-of-band AI responses on a session
 * (scheduled reminders, heartbeat broadcasts, agent-to-agent calls).
 *
 * The backend publishes AGENT_RESPONSE bus events for every AI reply —
 * both /run_sse triggered and schedule_service triggered. This stream
 * delivers them so the web UI sees scheduled fires without needing a
 * request-bound connection to be kept open.
 */
export function useSessionStream(
  appNameRef: Ref<string | null>,
  sessionIdRef: Ref<string | null>,
  onEvent: (ev: SessionStreamEvent, gapPending?: boolean) => void,
  onGap?: (app: string, session: string) => void,
) {
  const connected = ref(false)
  let es: EventSource | null = null
  let shared: SharedWorker | null = null
  let gapTimer: ReturnType<typeof setTimeout> | null = null

  function queueGap(appName: string, sessionId: string) {
    if (!onGap || gapTimer !== null) return
    gapTimer = setTimeout(() => {
      gapTimer = null
      if (appNameRef.value === appName && sessionIdRef.value === sessionId) onGap(appName, sessionId)
    }, 0)
  }

  function close() {
    if (gapTimer !== null) clearTimeout(gapTimer)
    gapTimer = null
    const previous = shared
    shared = null
    if (previous) {
      previous.onerror = null
      previous.port.onmessage = null
      previous.port.postMessage({ kind: 'unsubscribe' })
      previous.port.close()
    }
    const source = es
    es = null
    connected.value = false
    if (!source) return
    source.onopen = null
    source.onerror = null
    source.onmessage = null
    source.close()
  }

  function open(appName: string, sessionId: string) {
    close()
    if (typeof SharedWorker !== 'undefined') {
      try {
        const worker = new SharedWorker(new URL('../workers/sessionStream.ts', import.meta.url),
          { type: 'module', name: 'soulbot-session-notifications-v1' })
        shared = worker
        worker.onerror = () => {
          if (shared !== worker) return
          const gapPending = gapTimer !== null
          close()
          openLegacy(appName, sessionId)
          if (gapPending) queueGap(appName, sessionId)
        }
        worker.port.onmessage = ({ data }) => {
          if (shared !== worker) return
          if (data?.kind === 'connection') connected.value = data.connected === true
          else if (data?.identity?.app === appName && data.identity.session === sessionId) {
            if (data.identity.user === SESSION_USER_ID
                && (data.kind === 'gap' || (data.kind === 'event' && data.gap === true))) {
              queueGap(appName, sessionId)
            }
            if (data.kind === 'event') onEvent(data.event, gapTimer !== null)
          }
        }
        worker.port.start()
        worker.port.postMessage({ kind: 'subscribe', identity: { app: appName, session: sessionId, user: SESSION_USER_ID },
          url: sseUrl(`/users/${encodeURIComponent(SESSION_USER_ID)}/events/stream`) })
        return
      } catch {
        close() // Unsupported worker policies retain the existing per-session fallback.
      }
    }
    openLegacy(appName, sessionId)
  }

  function openLegacy(appName: string, sessionId: string) {
    const source = new EventSource(sessionStreamUrl(appName, sessionId))
    es = source
    let dropped = 0
    source.onopen = () => {
      if (es !== source) return
      dropped = 0
      connected.value = true
    }
    source.onerror = () => {
      if (es === source) connected.value = false
    }
    source.onmessage = (e) => {
      if (es !== source) return
      try {
        const data: SessionStreamEvent & { dropped_events?: unknown } = JSON.parse(e.data)
        const count = droppedEventCount(data.dropped_events, dropped)
        if (count > dropped) queueGap(appName, sessionId)
        dropped = count
        onEvent(data, gapTimer !== null)
      } catch {
        // skip unparseable lines
      }
    }
  }

  watch([appNameRef, sessionIdRef], ([appName, sessionId]) => {
    if (appName && sessionId) open(appName, sessionId)
    else close()
  }, { immediate: true })

  onUnmounted(close)
  const reopen = () => {
    if (appNameRef.value && sessionIdRef.value) open(appNameRef.value, sessionIdRef.value)
  }
  window.addEventListener('pagehide', close)
  window.addEventListener('pageshow', reopen)
  onUnmounted(() => {
    window.removeEventListener('pagehide', close)
    window.removeEventListener('pageshow', reopen)
  })

  return { connected }
}
