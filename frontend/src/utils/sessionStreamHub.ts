export interface StreamIdentity { app: string; session: string; user: string }
export interface StreamPort { postMessage(message: unknown): void }
interface Notification {
  app_name: string; session_id: string; user_id: string; cli_name?: string | null
  agent: string; text: string; trigger_type: string; timestamp: number
  dropped_events?: unknown
}

export function droppedEventCount(value: unknown, previous: number): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > previous ? value : previous
}

/** One notification connection for all ports of this origin's SharedWorker. */
export class SessionStreamHub {
  private ports = new Map<StreamPort, StreamIdentity>()
  private source: EventSource | null = null
  private connected = false
  private url: string | null = null
  private createSource: (url: string) => EventSource
  constructor(createSource: (url: string) => EventSource) { this.createSource = createSource }

  diagnostics() {
    return { notification_sources: this.source ? 1 : 0, notification_connected: this.connected,
      notification_subscribers: this.ports.size }
  }

  subscribe(port: StreamPort, identity: StreamIdentity, url: string) {
    if (this.url !== null && this.url !== url) {
      port.postMessage({ kind: 'error', reason: 'STREAM_IDENTITY_CONFLICT' })
      return
    }
    this.ports.set(port, identity)
    if (!this.source) {
      this.url = url
      const source = this.createSource(url)
      this.source = source
      const user = identity.user
      let dropped = 0
      source.onopen = () => {
        if (this.source !== source) return
        dropped = 0
        this.connection(true)
      }
      source.onerror = () => { if (this.source === source) this.connection(false) }
      source.onmessage = event => {
        if (this.source !== source) return
        try {
          const notification: Notification = JSON.parse(event.data)
          const count = notification.user_id === user
            ? droppedEventCount(notification.dropped_events, dropped) : dropped
          const gap = count > dropped
          dropped = count
          this.deliver(notification, gap)
        } catch { /* Malformed events cannot replace state. */ }
      }
    }
    port.postMessage({ kind: 'connection', connected: this.connected })
  }

  unsubscribe(port: StreamPort) {
    this.ports.delete(port)
    if (this.ports.size) return
    const source = this.source
    this.source = null
    this.url = null
    this.connected = false
    if (source) { source.onopen = null; source.onerror = null; source.onmessage = null; source.close() }
  }

  private connection(connected: boolean) {
    this.connected = connected
    for (const port of this.ports.keys()) port.postMessage({ kind: 'connection', connected })
  }

  private deliver(event: Notification, gap: boolean) {
    for (const [port, identity] of this.ports) {
      if (event.user_id !== identity.user) continue
      const matches = event.session_id === identity.session
        && (event.app_name === identity.app || event.app_name === event.cli_name)
      if (matches) {
        port.postMessage({ kind: 'event', identity, event, ...(gap ? { gap } : {}) })
      } else if (gap) {
        // The shared connection can have discarded an event for this other session.
        port.postMessage({ kind: 'gap', identity })
      }
    }
  }
}
