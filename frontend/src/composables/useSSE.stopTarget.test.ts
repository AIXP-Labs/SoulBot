/** @vitest-environment jsdom */
import { createApp, defineComponent } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { useSSE } from './useSSE'

afterEach(() => vi.unstubAllGlobals())

it('snapshots the complete transport identity and upgrades only the current observation Run id', async () => {
  const replies: Array<(response: Response) => void> = []
  vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => new Promise<Response>((resolve, reject) => {
    replies.push(resolve)
    init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
  })))
  let sse!: ReturnType<typeof useSSE>
  const app = createApp(defineComponent({ setup() { sse = useSSE(); return () => null } }))
  app.mount(document.createElement('div'))
  expect(sse.stopTarget()).toBeNull()
  const first = sse.sendMessage('App-A', 'user-A', 'same-session', 'one', () => {})
  const a = sse.stopTarget()!
  expect(a).toMatchObject({ appName: 'App-A', userId: 'user-A', sessionId: 'same-session', runId: null })
  ;(a as { appName: string }).appName = 'caller-mutated-copy'
  expect(sse.stopTarget()!.appName).toBe('App-A')
  const second = sse.sendMessage('App-B', 'user-B', 'same-session', 'two', () => {})
  const b = sse.stopTarget()!
  expect(b).toMatchObject({ appName: 'App-B', userId: 'user-B', sessionId: 'same-session', runId: null })
  expect(b.observationEpoch).toBeGreaterThan(a.observationEpoch)
  replies[1]!(new Response(new ReadableStream<Uint8Array>({ start(controller) {
    // Unmount/cancel closes the observation even though there is no provider.
    const request = (fetch as ReturnType<typeof vi.fn>).mock.calls[1]![1] as RequestInit
    request.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
  } }), { headers: { 'X-SoulBot-Run-Id': 'shared-run-id' } }))
  await vi.waitFor(() => expect(sse.stopTarget()!.runId).toBe('shared-run-id'))
  expect(sse.stopTarget()).toEqual({ ...b, runId: 'shared-run-id' })
  expect(b.runId).toBeNull()
  app.unmount(); await Promise.all([first, second])
  expect(sse.stopTarget()).toBeNull()
})
