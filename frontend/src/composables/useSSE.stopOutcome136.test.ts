/** @vitest-environment jsdom */
import { createApp, defineComponent } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { STOP_WAIT_FOR_RUN_ID_MS, useSSE } from './useSSE'

const apps: ReturnType<typeof createApp>[] = []
const releases: Array<() => void> = []
const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve() }
function mount() {
  let observer!: ReturnType<typeof useSSE>
  const app = createApp(defineComponent({ setup() { observer = useSSE(); return () => null } }))
  app.mount(document.createElement('div')); apps.push(app)
  return observer
}
afterEach(async () => { for (const app of apps.splice(0)) app.unmount(); for (const release of releases.splice(0)) release(); await flush(); vi.useRealTimers(); vi.unstubAllGlobals() })
function fixture() {
  const requests: Array<{ url: string; method: string }> = []
  const headers: Array<(rid: string) => void> = []
  const cancels: Array<{ resolve: (response: Response) => void; reject: (error: Error) => void }> = []
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url.endsWith('/cancel')) return new Promise<Response>((resolve, reject) => { cancels.push({ resolve, reject }); releases.push(() => resolve(new Response('{}'))) })
    return new Promise<Response>((resolve, reject) => {
      headers.push(rid => resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
        init?.signal?.addEventListener('abort', () => { try { controller.error(new DOMException('Aborted', 'AbortError')) } catch {} }, { once: true })
      } }), { headers: rid ? { 'X-SoulBot-Run-Id': rid } : {} })))
      init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
    })
  }))
  return { requests, headers, cancels }
}

it.each(['http', 'network'])('delivers an immutable exact learned target and %s failure while preserving boolean pending-stop semantics', async mode => {
  const f = fixture(), observer = mount()
  const stream = observer.sendMessage('App / α', 'user/#', 'sid ?', 'once', () => {})
  const before = observer.stopTarget()!
  const detailed = observer.stopRunOutcome(), duplicate = observer.stopRunOutcome(), legacy = observer.stopRun()
  f.headers[0]!('rid /?'); await flush()
  const afterHeader = observer.stopRunOutcome()
  expect(f.cancels).toHaveLength(1)
  if (mode === 'http') f.cancels[0]!.resolve(new Response('{}', { status: 503 }))
  else f.cancels[0]!.reject(new TypeError('synthetic offline'))
  const outcome = await detailed
  expect(outcome.status).toBe('failed')
  expect(outcome.target).toEqual({ ...before, runId: 'rid /?' })
  expect(Object.isFrozen(outcome.target)).toBe(true)
  if (outcome.status !== 'failed') throw new Error('Expected failed receipt')
  expect(outcome.error.message).toBe(mode === 'http' ? 'Server error 503' : 'synthetic offline')
  expect(await duplicate).toBe(outcome); expect(await afterHeader).toBe(outcome); expect(await legacy).toBe(false)
  expect(await stream).toBe(false); expect(observer.stopTarget()).toBeNull()
  expect(f.requests).toEqual([
    { url: '/run_sse', method: 'POST' },
    { url: '/apps/App%20%2F%20%CE%B1/users/user%2F%23/sessions/sid%20%3F/runs/rid%20%2F%3F/cancel', method: 'POST' },
  ])
})

it('a successful delayed-header cancellation settles structured and legacy callers once', async () => {
  const f = fixture(), observer = mount(), stream = observer.sendMessage('Owner', 'u', 'A', 'once', () => {})
  const target = observer.stopTarget()!, detailed = observer.stopRunOutcome(), legacy = observer.stopRun()
  f.headers[0]!('exact-rid'); await flush(); expect(f.cancels).toHaveLength(1)
  f.cancels[0]!.resolve(new Response('{}'))
  expect(await detailed).toEqual({ status: 'stopped', target: { ...target, runId: 'exact-rid' } })
  expect(await legacy).toBe(true); expect(await stream).toBe(false)
})

it('a genuinely unknown id times out uncertain without any cancellation POST', async () => {
  vi.useFakeTimers()
  const f = fixture(), observer = mount(), stream = observer.sendMessage('Owner', 'u', 'A', 'once', () => {})
  const target = observer.stopTarget()!, detailed = observer.stopRunOutcome(), legacy = observer.stopRun()
  await vi.advanceTimersByTimeAsync(STOP_WAIT_FOR_RUN_ID_MS)
  expect(await detailed).toEqual({ status: 'uncertain', target })
  expect(await legacy).toBe(false); expect(await stream).toBe(false); expect(f.cancels).toHaveLength(0)
  f.headers[0]!('too-late-rid'); await flush(); expect(f.cancels).toHaveLength(0)
})

it('an abandoned unknown-id wait settles uncertain and cannot migrate to the next request', async () => {
  const f = fixture(), observer = mount(), stream = observer.sendMessage('Owner', 'u', 'A', 'once', () => {})
  const target = observer.stopTarget()!, detailed = observer.stopRunOutcome()
  observer.cancel()
  expect(await detailed).toEqual({ status: 'uncertain', target }); expect(await stream).toBe(false)
  const newer = observer.sendMessage('Owner', 'u', 'B', 'explicit new request', () => {})
  f.headers[0]!('old-rid'); f.headers[1]!('new-rid'); await flush()
  expect(observer.activeRunId.value).toBe('new-rid'); expect(f.cancels).toHaveLength(0)
  observer.cancel(); expect(await newer).toBe(false)
})

it('a late learned cancellation failure retains its original epoch without modifying a newer same-identity Run', async () => {
  const f = fixture(), observer = mount(), oldStream = observer.sendMessage('Owner', 'u', 'A', 'once', () => {})
  const old = observer.stopTarget()!, detailed = observer.stopRunOutcome()
  f.headers[0]!('old-rid'); await flush()
  const newer = observer.sendMessage('Owner', 'u', 'A', 'new explicit turn', () => {})
  f.headers[1]!('new-rid'); await flush()
  const current = observer.stopTarget()!
  f.cancels[0]!.resolve(new Response('{}', { status: 503 }))
  const outcome = await detailed
  expect(outcome.status).toBe('failed'); expect(outcome.target).toEqual({ ...old, runId: 'old-rid' })
  expect(current.observationEpoch).not.toBe(old.observationEpoch)
  expect(observer.stopTarget()).toEqual(current); expect(observer.isStreaming.value).toBe(true); expect(observer.error.value).toBeNull()
  expect(await oldStream).toBe(false); expect(f.cancels).toHaveLength(1)
  observer.cancel(); expect(await newer).toBe(false)
})

it('a learned failure and explicit retry never detach or cancel another consumer of the same Run', async () => {
  const f = fixture(), first = mount(), second = mount()
  const firstStream = first.sendMessage('Owner', 'u', 'A', 'once', () => {}), detailed = first.stopRunOutcome()
  f.headers[0]!('same-rid'); await flush()
  const secondStream = second.attachRun('Owner', 'u', 'A', 'same-rid', () => {})
  f.headers[1]!('same-rid'); await flush(); const secondTarget = second.stopTarget()!
  f.cancels[0]!.resolve(new Response('{}', { status: 503 }))
  const outcome = await detailed
  expect(outcome.status).toBe('failed'); expect(await firstStream).toBe(false)
  if (outcome.status !== 'failed') throw new Error('Expected failed receipt')
  expect(second.stopTarget()).toEqual(secondTarget); expect(second.isStreaming.value).toBe(true); expect(second.error.value).toBeNull()
  const retry = first.cancelTarget(outcome.target); await flush(); f.cancels[1]!.resolve(new Response('{}')); expect(await retry).toBe(true)
  expect(second.stopTarget()).toEqual(secondTarget); expect(second.isStreaming.value).toBe(true)
  expect(f.requests.filter(row => row.url === '/run_sse')).toHaveLength(1)
  expect(f.requests.filter(row => row.url.endsWith('/cancel')).map(row => row.url)).toEqual([
    '/apps/Owner/users/u/sessions/A/runs/same-rid/cancel', '/apps/Owner/users/u/sessions/A/runs/same-rid/cancel',
  ])
  second.cancel(); expect(await secondStream).toBe(false)
})
