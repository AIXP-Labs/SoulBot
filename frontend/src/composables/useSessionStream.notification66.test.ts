/** @vitest-environment jsdom */
import { createApp, defineComponent, nextTick, ref } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { useSessionStream, type SessionStreamEvent } from './useSessionStream'

const apps: ReturnType<typeof createApp>[] = []
afterEach(() => { apps.splice(0).forEach(app => app.unmount()); vi.unstubAllGlobals() })
const payload: SessionStreamEvent = { event_id: 'persisted66', agent: 'Owner', text: 'raw body', timestamp: 100, trigger_type: 'scheduled' }
it('preserves optional event_id in the legacy EventSource path and rejects a stale Session callback', async () => {
  const sources: Array<{ onmessage: ((event: MessageEvent) => void) | null }> = []
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('EventSource', class { onmessage = null; onopen = null; onerror = null; close() {} constructor() { sources.push(this) } })
  const received: SessionStreamEvent[] = [], session = ref('A')
  const app = createApp(defineComponent({ setup() { useSessionStream(ref('Owner'), session, ev => received.push(ev)); return () => null } }))
  apps.push(app); app.mount(document.createElement('div'))
  const old = sources[0]!.onmessage!
  old(new MessageEvent('message', { data: JSON.stringify(payload) }))
  session.value = 'B'; await nextTick()
  old(new MessageEvent('message', { data: JSON.stringify({ ...payload, event_id: 'stale' }) }))
  sources[1]!.onmessage!(new MessageEvent('message', { data: JSON.stringify({ ...payload, event_id: undefined }) }))
  expect(received).toEqual([payload, { ...payload, event_id: undefined }])
})
it('preserves event identity through SharedWorker messages with exact Session ownership', () => {
  const workers: Array<{ port: { onmessage: ((event: { data: unknown }) => void) | null } }> = []
  vi.stubGlobal('SharedWorker', class {
    port = { onmessage: null, start() {}, close() {}, postMessage() {} }; onerror = null
    constructor() { workers.push(this) }
  })
  const received: SessionStreamEvent[] = []
  const app = createApp(defineComponent({ setup() { useSessionStream(ref('Owner'), ref('A'), ev => received.push(ev)); return () => null } }))
  apps.push(app); app.mount(document.createElement('div'))
  workers[0]!.port.onmessage!({ data: { kind: 'event', identity: { app: 'Owner', session: 'other' }, event: payload } })
  workers[0]!.port.onmessage!({ data: { kind: 'event', identity: { app: 'Owner', session: 'A' }, event: payload } })
  expect(received).toEqual([payload])
})
