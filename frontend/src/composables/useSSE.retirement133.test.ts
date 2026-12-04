/** @vitest-environment jsdom */
import { createApp } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { useSSE, type StopTarget } from './useSSE'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
afterEach(() => {
  for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }
  vi.unstubAllGlobals()
})

function fixture() {
  vi.stubGlobal('SharedWorker', undefined)
  const streams: ReadableStreamDefaultController<Uint8Array>[] = []
  const requests: Array<{ url: string; method: string }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url.includes('/events?')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        streams.push(controller)
        init?.signal?.addEventListener('abort', () => {
          try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* settled */ }
        }, { once: true })
      },
    }), { headers: { 'X-SoulBot-Run-Id': 'same-rid' } }))
    if (url.endsWith('/active-run') || url.endsWith('/runs?limit=1')) return Promise.resolve(new Response('{}', { status: 503 }))
    throw new Error('Unexpected retirement fixture request ' + url)
  }))
  let observer!: ReturnType<typeof useSSE>
  const app = createApp({ setup() { observer = useSSE(); return () => null } })
  const el = document.createElement('div'); document.body.append(el); app.mount(el); mounted.push({ app, el })
  const attach = () => observer.attachRun('Owner', 'default', 'A', 'same-rid', () => {})
  return { observer, streams, requests, attach }
}

it('retires the exact captured paused observation without sending an action', async () => {
  const f = fixture(); const pending = f.attach()
  await vi.waitFor(() => expect(f.streams).toHaveLength(1))
  const target = f.observer.stopTarget()!
  f.streams[0]!.error(new TypeError('closed synthetic observer'))
  await pending
  expect(f.observer.runState.value).toBe('unknown')
  expect(f.observer.retireObservation(target)).toBe(true)
  expect(f.observer.stopTarget()).toBeNull()
  expect(f.observer.activeRunId.value).toBeNull()
  expect(f.requests.every(row => row.method === 'GET')).toBe(true)
})

it('does not retire a newer observation with the same Run and scope after an observation ABA', async () => {
  const f = fixture(); const oldPending = f.attach()
  await vi.waitFor(() => expect(f.streams).toHaveLength(1))
  const old = f.observer.stopTarget()!
  f.observer.cancel()
  const nextPending = f.attach()
  await vi.waitFor(() => expect(f.streams).toHaveLength(2))
  expect(f.observer.stopTarget()!.observationEpoch).not.toBe(old.observationEpoch)
  expect(f.observer.retireObservation(old)).toBe(false)
  expect(f.observer.activeRunId.value).toBe('same-rid')
  expect(f.observer.isStreaming.value).toBe(true)
  f.observer.cancel(); await Promise.all([oldPending, nextPending])
})

it.each(['runId', 'appName', 'userId', 'sessionId'] as const)('rejects a captured terminal target with a different %s', async field => {
  const f = fixture(); const pending = f.attach()
  await vi.waitFor(() => expect(f.streams).toHaveLength(1))
  const target: StopTarget = { ...f.observer.stopTarget()!, [field]: 'different' }
  expect(f.observer.retireObservation(target)).toBe(false)
  expect(f.observer.activeRunId.value).toBe('same-rid')
  expect(f.observer.isStreaming.value).toBe(true)
  f.observer.cancel(); await pending
})
