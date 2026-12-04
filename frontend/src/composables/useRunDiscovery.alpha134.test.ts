/** @vitest-environment jsdom */
import { createApp, ref } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useRunDiscovery } from './useRunDiscovery'

let app: ReturnType<typeof createApp>
beforeEach(() => vi.useFakeTimers())
afterEach(() => { app?.unmount(); vi.useRealTimers() })
function mount() {
  const connected = ref(true), ready = ref(true)
  const identity = ref<readonly [string | null, string | null]>(['app', 's'])
  const observed = ref<string | null>('old')
  const latest = vi.fn(async () => 'old'), discover = vi.fn(async () => {})
  let control!: ReturnType<typeof useRunDiscovery>
  app = createApp({ setup() {
    control = useRunDiscovery(identity, ready, observed, latest, discover, undefined, connected)
    return () => null
  } })
  app.mount(document.createElement('div'))
  return { connected, ready, identity, observed, latest, discover, control }
}
it('healthy ended page has no periodic run-list reads for 60 seconds', async () => {
  const h = mount()
  await vi.advanceTimersByTimeAsync(60000)
  expect(h.latest).not.toHaveBeenCalled()
})
it('notification discovers a fast completed run and same-id persistence update', async () => {
  const h = mount()
  h.latest.mockResolvedValue('new')
  h.control.invalidate()
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledOnce()
  h.observed.value = 'new'
  h.control.invalidate()
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledTimes(2)
})
it('holds notification during local execution and catches it when ready', async () => {
  const h = mount()
  h.ready.value = false
  h.control.invalidate()
  expect(h.latest).not.toHaveBeenCalled()
  h.ready.value = true
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledOnce()
})
it('fallback is backed off; reconnection does one checkpoint and stops the timer', async () => {
  const h = mount()
  h.connected.value = false
  await vi.advanceTimersByTimeAsync(60000)
  expect(h.latest.mock.calls.length).toBeLessThanOrEqual(5)
  h.latest.mockClear()
  h.connected.value = true
  await vi.advanceTimersByTimeAsync(60000)
  expect(h.latest).toHaveBeenCalledOnce()
})
it('pending notification cannot cross session identity', async () => {
  const h = mount()
  let resolve!: (id: string) => void
  h.latest.mockImplementation(() => new Promise<string>(done => { resolve = done }))
  h.control.invalidate()
  h.identity.value = ['app', 'other']
  resolve('old-page-run')
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).not.toHaveBeenCalled()
})
