/** Bounded display deduplication; never authorizes or retries execution. */
export const NOTIFICATION_ID_LIMIT = 256
export const NOTIFICATION_KEY_BYTES = 256 * 1024

export interface NotificationIdentity {
  event_id?: string
  agent: string
  trigger_type: string
  timestamp: number
  text: string
}

export class NotificationTracker {
  private scope: string | null = null
  private readonly recent = new Map<string, number>()
  private bytes = 0

  private useScope(scope: string) {
    if (scope === this.scope) return
    this.scope = scope
    this.recent.clear()
    this.bytes = 0
  }

  private remember(key: string): boolean {
    if (this.recent.has(key)) return false
    // Count retained UTF-16 key storage, including the legacy text. An oversized
    // identity remains visible, without retaining another unbounded body copy.
    const cost = key.length * 2
    if (cost > NOTIFICATION_KEY_BYTES) return true
    while (this.recent.size >= NOTIFICATION_ID_LIMIT || this.bytes + cost > NOTIFICATION_KEY_BYTES) {
      const first = this.recent.entries().next().value
      if (!first) break
      this.recent.delete(first[0])
      this.bytes -= first[1]
    }
    this.recent.set(key, cost)
    this.bytes += cost
    return true
  }

  accept(scope: string, event: NotificationIdentity): boolean {
    this.useScope(scope)
    if (typeof event.event_id === 'string' && event.event_id.length) {
      return this.remember(JSON.stringify(['event', event.event_id]))
    }
    // Old servers have no exact REST/SSE correlation. Preserve distinct times,
    // authors and triggers; absent/invalid time cannot safely justify hiding.
    if (!Number.isFinite(event.timestamp)) return true
    return this.remember(JSON.stringify(['legacy', event.agent, event.trigger_type, event.timestamp, event.text]))
  }

  seed(scope: string, displayedEventIds: Iterable<string>) {
    this.useScope(scope)
    for (const id of displayedEventIds) {
      if (typeof id === 'string' && id.length) this.remember(JSON.stringify(['event', id]))
    }
  }

  diagnostics() { return { entries: this.recent.size, keyBytes: this.bytes } }
}
