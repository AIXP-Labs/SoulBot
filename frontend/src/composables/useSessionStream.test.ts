/** @vitest-environment jsdom */

import { createApp, defineComponent, nextTick, ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { sessionStreamUrl, useSessionStream } from './useSessionStream'

class MockEventSource {
  static instances: MockEventSource[] = []

  readonly url: string
  onopen: ((event: Event) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent<string>) => void) | null = null
  close = vi.fn()

  constructor(url: string | URL) {
    this.url = String(url)
    MockEventSource.instances.push(this)
  }
}

afterEach(() => {
  MockEventSource.instances = []
  vi.unstubAllGlobals()
})

describe('sessionStreamUrl', () => {
  it('includes the complete encoded session identity', () => {
    expect(sessionStreamUrl('agent name', 'space ?#%')).toBe(
      '/apps/agent%20name/users/default/sessions/space%20%3F%23%25/events/stream',
    )
  })
})

describe('useSessionStream connection ownership', () => {
  it('pagehide releases the notification connection and pageshow reopens exactly once', () => {
    vi.stubGlobal('SharedWorker', undefined)
    vi.stubGlobal('EventSource', MockEventSource)
    const app = createApp(defineComponent({ setup() {
      useSessionStream(ref('agent'), ref('s1'), () => {})
      return () => null
    } }))
    app.mount(document.createElement('div'))
    expect(MockEventSource.instances).toHaveLength(1)
    window.dispatchEvent(new Event('pagehide'))
    expect(MockEventSource.instances[0]!.close).toHaveBeenCalledOnce()
    window.dispatchEvent(new Event('pageshow'))
    expect(MockEventSource.instances).toHaveLength(2)
    app.unmount()
    window.dispatchEvent(new Event('pageshow'))
    expect(MockEventSource.instances).toHaveLength(2)
  })
  it('uses the shared user stream and falls back after an asynchronous worker load failure', () => {
    vi.stubGlobal('EventSource', MockEventSource)
    const workers: Array<{ port: { onmessage: ((e: { data: unknown }) => void) | null, postMessage: ReturnType<typeof vi.fn>, close: ReturnType<typeof vi.fn>, start: ReturnType<typeof vi.fn> }, onerror: (() => void) | null }> = []
    vi.stubGlobal('SharedWorker', class {
      port = { onmessage: null, postMessage: vi.fn(), close: vi.fn(), start: vi.fn() }
      onerror = null
      constructor() { workers.push(this) }
    })
    const app = createApp(defineComponent({ setup() {
      useSessionStream(ref('agent'), ref('s1'), () => {})
      return () => null
    } }))
    app.mount(document.createElement('div'))
    expect(MockEventSource.instances).toHaveLength(0)
    expect(workers[0]!.port.postMessage).toHaveBeenCalledWith(expect.objectContaining({
      kind: 'subscribe', url: '/users/default/events/stream',
    }))
    workers[0]!.onerror?.()
    expect(workers[0]!.port.close).toHaveBeenCalledOnce()
    expect(MockEventSource.instances[0]!.url).toBe('/apps/agent/users/default/sessions/s1/events/stream')
    app.unmount()
    expect(MockEventSource.instances[0]!.close).toHaveBeenCalledOnce()
  })
  it('ignores a late callback from the connection closed on session switch', async () => {
    vi.stubGlobal('EventSource', MockEventSource)
    const appName = ref<string | null>('agent')
    const sessionId = ref<string | null>('first')
    const received: string[] = []
    const app = createApp(defineComponent({
      setup() {
        useSessionStream(appName, sessionId, event => received.push(event.text))
        return () => null
      },
    }))
    app.mount(document.createElement('div'))
    const first = MockEventSource.instances[0]!
    const staleHandler = first.onmessage

    sessionId.value = 'second'
    await nextTick()
    const second = MockEventSource.instances[1]!
    staleHandler?.(new MessageEvent('message', {
      data: JSON.stringify({ text: 'stale' }),
    }))
    second.onmessage?.(new MessageEvent('message', {
      data: JSON.stringify({ text: 'current' }),
    }))

    expect(first.close).toHaveBeenCalledOnce()
    expect(received).toEqual(['current'])
    app.unmount()
  })

  it('invalidates queued callbacks when the owning component unmounts', () => {
    vi.stubGlobal('EventSource', MockEventSource)
    const appName = ref<string | null>('agent')
    const sessionId = ref<string | null>('session')
    const received: string[] = []
    let connected: ReturnType<typeof useSessionStream>['connected'] | undefined
    const app = createApp(defineComponent({
      setup() {
        connected = useSessionStream(
          appName,
          sessionId,
          event => received.push(event.text),
        ).connected
        return () => null
      },
    }))
    app.mount(document.createElement('div'))
    const source = MockEventSource.instances[0]!
    const staleOpen = source.onopen
    const staleMessage = source.onmessage

    app.unmount()
    staleOpen?.(new Event('open'))
    staleMessage?.(new MessageEvent('message', {
      data: JSON.stringify({ text: 'stale' }),
    }))

    expect(source.close).toHaveBeenCalledOnce()
    expect(connected?.value).toBe(false)
    expect(received).toEqual([])
  })
})
