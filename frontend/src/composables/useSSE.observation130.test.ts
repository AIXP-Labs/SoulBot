/** @vitest-environment jsdom */
import { createApp } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { useSSE } from './useSSE'

let app: ReturnType<typeof createApp> | undefined
afterEach(() => { app?.unmount(); app = undefined; vi.unstubAllGlobals() })
function mount() {
  let stream!: ReturnType<typeof useSSE>
  app = createApp({ setup() { stream = useSSE(); return () => null } })
  app.mount(document.createElement('div'))
  return stream
}
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const bytes = 'id: 1\ndata: {"author":"Owner","partial":true,"content":{"parts":[{"text":"RETAINED"}]}}\n\n'

it.each(['attach', 'send'] as const)('keeps %s identity unknown when both status endpoints return 503', async mode => {
  const requests: { url: string; method: string }[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url.endsWith('/active-run') || url.endsWith('/runs?limit=1')) return json({}, 503)
    if (url.endsWith('/cancel')) return json({ status: 'CANCELLED' })
    return new Response(bytes, { headers: { 'X-SoulBot-Run-Id': 'original-run' } })
  }))
  const stream = mount(), seen: string[] = []
  const consume = (event: Parameters<Parameters<typeof stream.attachRun>[4]>[0]) => seen.push(event.content?.parts?.[0]?.text ?? '')
  await (mode === 'attach' ? stream.attachRun('Owner', 'default', 'A', 'original-run', consume) : stream.sendMessage('Owner', 'default', 'A', 'once', consume))
  expect(seen).toEqual(['RETAINED'])
  expect(stream.isStreaming.value).toBe(false)
  expect(stream.activeRunId.value).toBe('original-run')
  expect(stream.stopTarget()).toMatchObject({ appName: 'Owner', userId: 'default', sessionId: 'A', runId: 'original-run' })
  expect(stream.runState.value).toBe('unknown')
  expect(requests.filter(r => r.url.includes('/events?'))).toHaveLength(mode === 'attach' ? 1 : 0)
  expect(requests.filter(r => r.url === '/run_sse')).toHaveLength(mode === 'send' ? 1 : 0)
  expect(await stream.stopRun()).toBe(true)
  expect(requests.filter(r => r.url.endsWith('/runs/original-run/cancel'))).toHaveLength(1)
  expect(stream.stopTarget()).toBeNull()
})

it('does not use missing active metadata or a Child final to retire the known Host Run', async () => {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/active-run')) return json(null)
    if (url.endsWith('/runs?limit=1')) return json([])
    return new Response('data: {"author":"Child","content":{"parts":[{"text":"Child final"}]}}\n\n')
  }))
  const stream = mount()
  await stream.attachRun('Owner', 'default', 'A', 'original-run', () => {})
  expect(stream.activeRunId.value).toBe('original-run')
  expect(stream.runState.value).toBe('unknown')
})

it('keeps uncertainty after a recovered observer loses metadata instead of restoring stale RUNNING proof', async () => {
  let activeReads = 0
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/active-run')) return ++activeReads === 1 ? json({ run_id: 'original-run', status: 'RUNNING' }) : json({}, 503)
    if (url.endsWith('/runs?limit=1')) return activeReads === 1 ? json([{ run_id: 'original-run', status: 'RUNNING' }]) : json({}, 503)
    return new Response(bytes)
  }))
  const stream = mount()
  await stream.attachRun('Owner', 'default', 'A', 'original-run', () => {})
  expect(activeReads).toBe(2)
  expect(stream.activeRunId.value).toBe('original-run')
  expect(stream.runState.value).toBe('unknown')
})

it.each(['COMPLETED', 'FAILED', 'CANCELLED', 'INTERRUPTED'])('retires only a verified same-RID %s record', async status => {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/active-run')) return json(null)
    if (url.endsWith('/runs?limit=1')) return json([{ run_id: 'original-run', status }])
    return new Response(bytes)
  }))
  const stream = mount()
  await stream.attachRun('Owner', 'default', 'A', 'original-run', () => {})
  expect(stream.stopTarget()).toBeNull()
  expect(stream.runState.value).toBeNull()
})

it('ignores old metadata after a new observation has replaced its epoch', async () => {
  let release!: (response: Response) => void
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.endsWith('/active-run')) return new Promise<Response>(resolve => { release = resolve })
    if (url.includes('/runs/old/events')) return new Response(bytes)
    return new Response(new ReadableStream<Uint8Array>({ start(controller) {
      init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
    } }))
  }))
  const stream = mount(), old = stream.attachRun('Owner', 'default', 'A', 'old', () => {})
  await vi.waitFor(() => expect(release).toBeTypeOf('function'))
  stream.cancel()
  const current = stream.attachRun('Other', 'default', 'B', 'new', () => {})
  release(json({ run_id: 'old', status: 'COMPLETED' })); await old
  expect(stream.activeRunId.value).toBe('new')
  expect(stream.isStreaming.value).toBe(true)
  stream.cancel(); await current
})
