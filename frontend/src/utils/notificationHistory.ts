import { toRaw } from 'vue'
import type { NotificationIdentity } from './notificationTracker'

export interface NotificationCoverage { id: string; author?: string }
interface NotificationMaterial { scope: string; id?: string; author: string }

/** Metadata follows the visible message's lifetime; it owns no body/event log. */
export class NotificationHistory<T extends object> {
  private readonly material = new WeakMap<object, Readonly<NotificationMaterial>>()

  record(message: T, scope: string, event: NotificationIdentity) {
    this.material.set(toRaw(message), Object.freeze({ scope,
      id: typeof event.event_id === 'string' && event.event_id.length ? event.event_id : undefined,
      author: event.agent,
    }))
  }

  current(scope: string, messages: readonly T[]): T[] {
    return messages.filter(message => this.material.get(toRaw(message))?.scope === scope)
  }

  private covered(scope: string, current: readonly T[], coverage: Iterable<NotificationCoverage>) {
    // Index only already visible notifications, not every historical Event.
    // All temporary references disappear when this synchronous merge ends.
    const candidates = new Map<string, Array<{ message: object; author: string }>>()
    for (const message of current) {
      const raw = toRaw(message), meta = this.material.get(raw)
      if (meta?.scope !== scope || !meta.id) continue
      const group = candidates.get(meta.id) ?? []
      group.push({ message: raw, author: meta.author }); candidates.set(meta.id, group)
    }
    const result = new Set<object>()
    for (const item of coverage) {
      for (const candidate of candidates.get(item.id) ?? []) {
        if (candidate.author === (item.author ?? '')) result.add(candidate.message)
      }
    }
    return result
  }

  merge(scope: string, current: readonly T[], stored: readonly T[], coverage: Iterable<NotificationCoverage>): T[] {
    const covered = this.covered(scope, current, coverage)
    return [...stored, ...current.filter(message => {
      const raw = toRaw(message)
      return this.material.get(raw)?.scope === scope && !covered.has(raw)
    })]
  }

  retire(scope: string, current: readonly T[], coverage: Iterable<NotificationCoverage>) {
    const covered = this.covered(scope, current, coverage), removed: number[] = []
    const messages = current.filter((message, index) => {
      if (!covered.has(toRaw(message))) return true
      removed.push(index); return false
    })
    return { messages, removed }
  }
}
