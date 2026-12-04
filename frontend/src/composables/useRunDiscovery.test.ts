/** @vitest-environment jsdom */
import { createApp, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useRunDiscovery } from './useRunDiscovery'

let app: ReturnType<typeof createApp>
beforeEach(() => vi.useFakeTimers())
afterEach(() => { app?.unmount(); vi.useRealTimers() })
function mount(latest = vi.fn(async () => 'new')) {
  const identity = ref<readonly [string | null, string | null]>(['app', 'session'])
  const ready = ref(true), observed = ref<string | null>('old')
  const discover = vi.fn(async () => { observed.value = 'new' })
  app = createApp({ setup() { useRunDiscovery(identity, ready, observed, latest, discover); return () => null } })
  app.mount(document.createElement('div'))
  return { identity, ready, observed, discover, latest }
}
describe('same-session spectator discovery', () => {
  it('processes a later status notification for the same already observed run', async () => {
    const identity = ref<readonly [string | null, string | null]>(['app', 'session'])
    const ready = ref(true), observed = ref<string | null>('same-run')
    const discover = vi.fn(async () => {})
    let discovery!: ReturnType<typeof useRunDiscovery>
    app = createApp({ setup() {
      discovery = useRunDiscovery(identity, ready, observed, async () => 'same-run', discover, undefined, ref(true))
      return () => null
    } })
    app.mount(document.createElement('div'))
    discovery.invalidate('same-run')
    await vi.waitFor(() => expect(discover).toHaveBeenCalledTimes(1))
    discovery.invalidate('same-run')
    await vi.waitFor(() => expect(discover).toHaveBeenCalledTimes(2))
  })
  it('remembers the active run before readiness returns or completion metadata arrives', async () => {
    const identity = ref<readonly [string | null, string | null]>(['app', 'session'])
    const ready = ref(false), observed = ref<string | null>('old'), active = ref<string | null>(null)
    const latest = vi.fn(async () => 'local'), discover = vi.fn(async () => {})
    app = createApp({ setup() { useRunDiscovery(identity, ready, observed, latest, discover, active); return () => null } })
    app.mount(document.createElement('div'))
    active.value = 'local'
    expect(observed.value).toBe('local')
    active.value = null
    ready.value = true
    await vi.advanceTimersByTimeAsync(10000)
    expect(discover).not.toHaveBeenCalled()
    latest.mockResolvedValue('other-page')
    await vi.advanceTimersByTimeAsync(2000)
    expect(discover).toHaveBeenCalledExactlyOnceWith('app', 'session')
  })
  it('discovers a new invocation in two seconds, once, including a quickly finished one', async () => {
    const h = mount()
    await vi.advanceTimersByTimeAsync(4000)
    expect(h.discover).toHaveBeenCalledExactlyOnceWith('app', 'session')
    expect(h.latest).toHaveBeenCalledTimes(2)
  })
  it('does not attach while a local stream or history load owns the view', async () => {
    const h = mount()
    h.ready.value = false
    await vi.advanceTimersByTimeAsync(4000)
    expect(h.latest).not.toHaveBeenCalled()
  })
  it('rejects a stale response after switching sessions and aborts the pending read', async () => {
    let finish!: (id: string) => void
    const latest = vi.fn(() => new Promise<string>(resolve => { finish = resolve }))
    const h = mount(latest)
    await vi.advanceTimersByTimeAsync(2000)
    h.identity.value = ['app', 'other']
    finish('new')
    await Promise.resolve()
    expect(h.discover).not.toHaveBeenCalled()
  })
  it('keeps the current chat on read failure and stops polling on unmount', async () => {
    const h = mount(vi.fn(async () => { throw new Error('offline') }))
    await vi.advanceTimersByTimeAsync(2000)
    expect(h.discover).not.toHaveBeenCalled()
    app.unmount()
    await vi.advanceTimersByTimeAsync(4000)
    expect(h.latest).toHaveBeenCalledTimes(1)
  })
})
