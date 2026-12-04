/** @vitest-environment jsdom */
import { createApp } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { useSSE, type StopTarget } from './useSSE'

let app: ReturnType<typeof createApp> | undefined
afterEach(() => { app?.unmount(); vi.unstubAllGlobals() })
function mount() {
  let stream!: ReturnType<typeof useSSE>
  app = createApp({ setup() { stream = useSSE(); return () => null } })
  app.mount(document.createElement('div'))
  return stream
}
const target: Readonly<StopTarget> = { appName: 'OriginalAgent', userId: 'default', sessionId: 'original-session', runId: 'original-run', observationEpoch: 1 }

it('cancels only the explicitly captured known target after local observation is gone', async () => {
  const request = vi.fn(async () => new Response('{}'))
  vi.stubGlobal('fetch', request)
  const stream = mount()
  expect(stream.cancelTarget).toBeTypeOf('function')
  expect(await stream.cancelTarget(target)).toBe(true)
  expect(request).toHaveBeenCalledExactlyOnceWith('/apps/OriginalAgent/users/default/sessions/original-session/runs/original-run/cancel', { method: 'POST' })
  expect(stream.stopTarget()).toBeNull(); expect(stream.isStreaming.value).toBe(false)
})

it('refuses a retry for an unknown Run id without making a request', async () => {
  const request = vi.fn()
  vi.stubGlobal('fetch', request)
  const stream = mount()
  expect(stream.cancelTarget).toBeTypeOf('function')
  await expect(stream.cancelTarget({ ...target, runId: null })).rejects.toThrow()
  expect(request).not.toHaveBeenCalled()
})

it('does not abort a newer observer when a captured earlier-target cancellation completes', async () => {
  let signal: AbortSignal | null | undefined
  const request = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (String(url).endsWith('/cancel')) return new Response('{}')
    signal = init?.signal
    return new Response(new ReadableStream<Uint8Array>({ start(controller) {
      signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
    } }), { headers: { 'X-SoulBot-Run-Id': 'new-run' } })
  })
  vi.stubGlobal('fetch', request)
  const stream = mount()
  const pending = stream.attachRun('NewAgent', 'default', 'new-session', 'new-run', () => {})
  await vi.waitFor(() => expect(signal).toBeDefined())
  expect(stream.cancelTarget).toBeTypeOf('function')
  await stream.cancelTarget(target)
  expect(stream.activeRunId.value).toBe('new-run'); expect(stream.isStreaming.value).toBe(true); expect(signal?.aborted).toBe(false)
  app!.unmount(); app = undefined; expect(await pending).toBe(false)
})
