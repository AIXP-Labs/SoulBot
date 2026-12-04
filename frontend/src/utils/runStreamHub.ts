export interface RunPort { postMessage(message: unknown): void }
interface Subscriber { port: RunPort; after: number; catchup?: AbortController }
interface WireEvent { seq: number; data: string }
interface Group {
  controller: AbortController; subscribers: Map<RunPort, Subscriber>
  events: (WireEvent & { bytes: number })[]; bytes: number; last: number; ended: boolean; error?: string
}
export const RUN_REPLAY_EVENTS = 256
export const RUN_REPLAY_BYTES = 2 * 1024 * 1024

const cursorUrl = (url: string, after: number) => `${url}${url.includes('?') ? '&' : '?'}after_seq=${after}`

/** Stream one journal without retaining its body. Returning false cancels only
 *  this observation GET; it never changes the Host run. */
async function readEvents(response: Response, signal: AbortSignal, accept: (event: WireEvent) => boolean) {
  if (!response.ok || !response.body) throw new Error(`Run observer HTTP ${response.status}`)
  const reader = response.body.getReader(), decoder = new TextDecoder()
  let buffer = '', seq = 0
  const line = (value: string) => {
    if (value.startsWith('id:')) seq = Number(value.slice(3).trim())
    else if (value.startsWith('data:') && Number.isSafeInteger(seq) && seq > 0) {
      const event = { seq, data: value.slice(5).trim() }
      seq = 0
      return accept(event)
    }
    return true
  }
  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read()
      if (signal.aborted) return
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
      const lines = buffer.split('\n'); buffer = lines.pop() || ''
      for (const value of lines) if (!line(value.replace(/\r$/, ''))) return
      if (done) { if (buffer) line(buffer.replace(/\r$/, '')); return }
    }
  } finally { await reader.cancel().catch(() => {}) }
}

/** Read-only journal subscriptions share one fetch; the POST owner stays separate. */
export class RunStreamHub {
  private groups = new Map<string, Group>()
  private request: typeof fetch
  constructor(request: typeof fetch) { this.request = request }

  diagnostics() {
    const groups = [...this.groups.values()]
    return { active_observer_fetches: groups.filter(group => !group.ended).length,
      observer_subscribers: groups.reduce((sum, group) => sum + group.subscribers.size, 0),
      ended_observer_groups: groups.filter(group => group.ended).length,
      replay_events: groups.reduce((sum, group) => sum + group.events.length, 0),
      replay_bytes: groups.reduce((sum, group) => sum + group.bytes, 0),
      catchup_fetches: groups.reduce((sum, group) => sum + [...group.subscribers.values()].filter(subscriber => subscriber.catchup).length, 0) }
  }

  subscribe(port: RunPort, url: string, after: number) {
    this.unsubscribe(port)
    let group = this.groups.get(url)
    if (!group) {
      group = { controller: new AbortController(), subscribers: new Map(), events: [], bytes: 0, last: after, ended: false }
      this.groups.set(url, group)
      void this.read(url, group, after)
    }
    const subscriber = { port, after }
    group.subscribers.set(port, subscriber)
    if (after < this.floor(group)) void this.catchUp(url, group, subscriber)
    else this.replay(group, subscriber)
  }

  unsubscribe(port: RunPort) {
    for (const [url, group] of this.groups) {
      const subscriber = group.subscribers.get(port)
      if (!subscriber) continue
      subscriber.catchup?.abort()
      group.subscribers.delete(port)
      if (group.subscribers.size) continue
      group.controller.abort() // detaches only an observer; never sends cancel to the host.
      this.groups.delete(url)
    }
  }

  private floor(group: Group) { return group.events[0] ? group.events[0].seq - 1 : group.last }

  private deliver(subscriber: Subscriber, event: WireEvent) {
    if (event.seq <= subscriber.after) return
    if (event.seq !== subscriber.after + 1) throw new Error('Run observer sequence gap')
    subscriber.after = event.seq
    subscriber.port.postMessage({ kind: 'run_event', seq: event.seq, data: event.data })
  }

  private replay(group: Group, subscriber: Subscriber) {
    for (const event of group.events) this.deliver(subscriber, event)
    if (group.ended) subscriber.port.postMessage({ kind: 'run_end', error: group.error })
  }

  private async catchUp(url: string, group: Group, subscriber: Subscriber) {
    const controller = new AbortController()
    subscriber.catchup = controller
    const owns = () => group.subscribers.get(subscriber.port) === subscriber && !controller.signal.aborted
    try {
      const response = await this.request(cursorUrl(url, subscriber.after), { signal: controller.signal })
      await readEvents(response, controller.signal, event => {
        if (!owns()) return false
        this.deliver(subscriber, event)
        // If the live window moved during catch-up, keep consuming this one GET
        // until it covers the missing prefix. Do not allocate a second backlog.
        if (subscriber.after >= this.floor(group)) {
          subscriber.catchup = undefined
          this.replay(group, subscriber)
          controller.abort()
          return false
        }
        return true
      })
      if (owns()) {
        this.unsubscribe(subscriber.port)
        subscriber.port.postMessage({ kind: 'run_end', error: 'Run catch-up ended before its journal window' })
      }
    } catch (error) {
      if (owns()) {
        // The proxy receives run_end asynchronously. Isolate this stale cursor
        // now, so another tab's next live event cannot poison the shared group.
        this.unsubscribe(subscriber.port)
        subscriber.port.postMessage({ kind: 'run_end', error: error instanceof Error ? error.message : String(error) })
      }
    } finally {
      if (subscriber.catchup === controller) subscriber.catchup = undefined
    }
  }

  private async read(url: string, group: Group, after: number) {
    try {
      const response = await this.request(cursorUrl(url, after), { signal: group.controller.signal })
      await readEvents(response, group.controller.signal, event => {
        if (event.seq <= group.last) return true
        if (event.seq !== group.last + 1) throw new Error('Run observer sequence gap')
        group.last = event.seq
        const bytes = new TextEncoder().encode(event.data).byteLength
        group.events.push({ ...event, bytes }); group.bytes += bytes
        while (group.events.length > RUN_REPLAY_EVENTS || group.bytes > RUN_REPLAY_BYTES) group.bytes -= group.events.shift()!.bytes
        for (const subscriber of group.subscribers.values()) if (!subscriber.catchup) this.deliver(subscriber, event)
        return true
      })
    } catch (error) {
      if (!group.controller.signal.aborted) group.error = error instanceof Error ? error.message : String(error)
    } finally {
      group.ended = true
      for (const subscriber of group.subscribers.values()) if (!subscriber.catchup) subscriber.port.postMessage({ kind: 'run_end', error: group.error })
    }
  }
}
