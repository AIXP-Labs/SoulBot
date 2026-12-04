/** @vitest-environment jsdom */
import { createApp, ref } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useRunDiscovery } from './useRunDiscovery'

let app: ReturnType<typeof createApp>
beforeEach(() => vi.useFakeTimers())
afterEach(() => { app?.unmount(); vi.useRealTimers() })
function mount() {
  const identity = ref<readonly [string | null, string | null]>(['app', 's'])
  const ready = ref(true), connected = ref(true), observed = ref<string | null>('old')
  const latest = vi.fn(async () => 'new'), discover = vi.fn(async () => {})
  let control!: ReturnType<typeof useRunDiscovery>
  app = createApp({ setup() {
    control = useRunDiscovery(identity, ready, observed, latest, discover, undefined, connected)
    return () => null
  } })
  app.mount(document.createElement('div'))
  return { identity, ready, latest, discover, control }
}
it('registration notification does not depend on the first model message', async () => {
  const h = mount()
  h.control.invalidate('new')
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledOnce()
  await vi.advanceTimersByTimeAsync(60000)
  expect(h.latest).toHaveBeenCalledOnce()
})
it('duplicate registration is deduplicated but persistence updates still refresh', async () => {
  const h = mount()
  h.control.invalidate('new'); h.control.invalidate('new')
  await vi.advanceTimersByTimeAsync(0)
  expect(h.latest).toHaveBeenCalledOnce()
  h.control.invalidate()
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledTimes(2)
})
it('a busy page retains registration and a new identity resets deduplication', async () => {
  const h = mount()
  h.ready.value = false
  h.control.invalidate('new'); h.control.invalidate('new')
  expect(h.latest).not.toHaveBeenCalled()
  h.ready.value = true
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledOnce()
  h.identity.value = ['app', 's2']
  h.control.invalidate('new')
  await vi.advanceTimersByTimeAsync(0)
  expect(h.discover).toHaveBeenCalledTimes(2)
})
