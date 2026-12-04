/** @vitest-environment jsdom */
import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSSE } from './useSSE'

let app: ReturnType<typeof createApp>
afterEach(() => { app?.unmount(); vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const bytes = (seq: number, text: string, partial = true) => `id: ${seq}\ndata: ${JSON.stringify({
  author: 'agent', invocation_id: 'turn', partial, content: { parts: [{ text }] },
})}\n\n`
function mount() {
  let result!: ReturnType<typeof useSSE>
  app = createApp({ setup() { result = useSSE(); return () => null } })
  app.mount(document.createElement('div'))
  return result
}

describe('read-only observation recovery', () => {
  it.each(['partial', 'callback', 'publication', 'none'])('checks the Host run after a child final followed by %s', async tail => {
    let completed = false
    const child = { author: 'first-child', partial: false, content: { parts: [{ text: 'FIRST-DONE' }] } }
    const next = tail === 'partial' ? { author: 'second-child', partial: true, content: { parts: [{ text: 'SECOND-PARTIAL' }] } }
      : tail === 'callback' ? { author: 'first-child', internal: true, actions: { state_delta: { checked: true } } }
      : { author: 'first-child', host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn' },
        content: { parts: [{ text: 'HOST-PUBLICATION' }] } }
    const cursor = tail === 'none' ? 1 : 2
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/run_sse') return new Response(`id: 1\ndata: ${JSON.stringify(child)}\n\n`
        + (tail === 'none' ? '' : `id: 2\ndata: ${JSON.stringify(next)}\n\n`), { headers: { 'X-SoulBot-Run-Id': 'run' } })
      if (url.endsWith('/active-run')) return json(completed ? null : { run_id: 'run', status: 'RUNNING' })
      if (url.endsWith('/runs?limit=1')) return json([{ run_id: 'run', status: completed ? 'COMPLETED' : 'RUNNING' }])
      if (url.endsWith(`/events?after_seq=${cursor}`)) { completed = true; return new Response(bytes(cursor + 1, 'SECOND-DONE', false)) }
      throw new Error(`Unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', request)
    const stream = mount(); const seen: string[] = []
    await stream.sendMessage('pipeline', 'default', 'session', 'once', event => {
      for (const part of event.content?.parts ?? []) if (part.text) seen.push(part.text)
    })
    expect(seen).toContain('FIRST-DONE')
    expect(seen).toContain('SECOND-DONE')
    expect(request.mock.calls.filter(([url]) => String(url).includes('/events?'))).toHaveLength(1)
    expect(request.mock.calls.filter(([url]) => String(url) === '/run_sse')).toHaveLength(1)
    expect(stream.error.value).toBeNull()
    expect(stream.activeRunId.value).toBeNull()
  })
  it.each([
    ['success', 'same'], ['failure', 'same'], ['success', 'different'], ['failure', 'different'],
  ])('a late Stop %s cannot abort a new observer with %s identity', async (outcome, identity) => {
    let resolveStop!: (response: Response) => void
    const observers: Array<{ signal: AbortSignal; controller: ReadableStreamDefaultController<Uint8Array> }> = []
    const request = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/cancel')) return new Promise<Response>(resolve => { resolveStop = resolve })
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
        const signal = init!.signal as AbortSignal
        observers.push({ signal, controller })
        signal.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
      } })))
    })
    vi.stubGlobal('fetch', request)
    const stream = mount()
    const first = stream.attachRun('agent', 'default', 'session', 'run', () => {})
    const stop = stream.stopRun().then(ok => ({ ok }), error => ({ error }))
    stream.cancel()
    const second = stream.attachRun('agent', 'default', identity === 'same' ? 'session' : 'other-session', 'run', () => {})
    resolveStop(new Response('', { status: outcome === 'success' ? 200 : 503 }))
    const result = await stop
    expect(outcome === 'success' ? 'ok' in result : 'error' in result).toBe(true)
    expect(observers[1]!.signal.aborted).toBe(false)
    expect(stream.isStreaming.value).toBe(true)
    expect(stream.activeRunId.value).toBe('run')
    expect(stream.error.value).toBeNull()
    stream.cancel(); await Promise.all([first, second])
  })
  it('does not publish an old pre-header Stop failure into the new identity', async () => {
    let resolveHeader!: (response: Response) => void
    let resolveStop!: (response: Response) => void
    let stopRequested = false
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/run_sse') return new Promise<Response>(resolve => { resolveHeader = resolve })
      if (String(input).endsWith('/cancel')) { stopRequested = true; return new Promise<Response>(resolve => { resolveStop = resolve }) }
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
        init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
      } })))
    }))
    const stream = mount()
    const first = stream.sendMessage('agent', 'default', 'old', 'once', () => {})
    const stop = stream.stopRun()
    resolveHeader(new Response('', { headers: { 'X-SoulBot-Run-Id': 'old-run' } }))
    await vi.waitFor(() => expect(stopRequested).toBe(true))
    stream.cancel()
    const second = stream.attachRun('agent', 'default', 'new', 'new-run', () => {})
    resolveStop(new Response('', { status: 503 }))
    expect(await stop).toBe(false); await first
    expect(stream.error.value).toBeNull()
    expect(stream.activeRunId.value).toBe('new-run')
    expect(stream.isStreaming.value).toBe(true)
    stream.cancel(); await second
  })
  it('finishes an owned Stop even when its observer pauses before the cancel response arrives', async () => {
    let resolveStop!: (response: Response) => void
    let receivedText = false
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/cancel')) return new Promise<Response>(resolve => { resolveStop = resolve })
      if (url.endsWith('/active-run')) return Promise.resolve(json({ run_id: 'run', status: 'RUNNING' }))
      if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([{ run_id: 'run', status: 'RUNNING' }]))
      return Promise.resolve(new Response(url === '/run_sse' ? bytes(1, 'RETAINED') : '', { headers: { 'X-SoulBot-Run-Id': 'run' } }))
    }))
    const stream = mount()
    const observing = stream.sendMessage('agent', 'default', 'session', 'once', () => { receivedText = true })
    await vi.waitFor(() => expect(receivedText).toBe(true))
    const stopping = stream.stopRun()
    await observing
    expect(stream.activeRunId.value).toBe('run')
    expect(stream.error.value).toContain('自动重连已暂停')
    resolveStop(new Response(''))
    expect(await stopping).toBe(true)
    expect(stream.activeRunId.value).toBeNull()
    expect(stream.error.value).toBeNull()
  })
  it('recovers two disconnections by journal cursor without repeating the execution POST', async () => {
    let completed = false
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/run_sse') return new Response(bytes(1, 'A'), { headers: { 'X-SoulBot-Run-Id': 'run' } })
      if (url.endsWith('/active-run')) return json(completed ? null : { run_id: 'run', status: 'RUNNING' })
      if (url.endsWith('/runs?limit=1')) return json([{ run_id: 'run', status: completed ? 'COMPLETED' : 'RUNNING' }])
      if (url.endsWith('/events?after_seq=1')) return new Response(bytes(1, 'A') + bytes(2, 'B'))
      if (url.endsWith('/events?after_seq=2')) { completed = true; return new Response(bytes(3, 'C') + bytes(4, 'ABC', false)) }
      throw new Error(`Unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', request)
    const stream = mount(); const text: string[] = []
    await stream.sendMessage('agent', 'default', 'session', 'once', event => text.push(event.content!.parts![0]!.text!))
    expect(text).toEqual(['A', 'B', 'C', 'ABC'])
    expect(request.mock.calls.filter(([url]) => String(url) === '/run_sse')).toHaveLength(1)
    expect(stream.error.value).toBeNull()
    expect(stream.isStreaming.value).toBe(false)
  })
  it.each(['empty', 'child-final'])('bounds recovery attempts after %s when the same run produces no new events', async initial => {
    const request = vi.fn(async (input: RequestInfo | URL) => String(input).endsWith('/active-run')
      ? json({ run_id: 'run', status: 'RUNNING' })
      : new Response(initial === 'child-final' && String(input) === '/run_sse' ? bytes(1, 'CHILD-DONE', false) : '',
        { headers: { 'X-SoulBot-Run-Id': 'run' } }))
    vi.stubGlobal('fetch', request)
    const stream = mount()
    await stream.sendMessage('agent', 'default', 'session', 'once', () => {})
    expect(request.mock.calls.filter(([url]) => String(url).includes('/events?'))).toHaveLength(3)
    expect(request.mock.calls.filter(([url]) => String(url) === '/run_sse')).toHaveLength(1)
    expect(stream.error.value).toContain('自动重连已暂停')
    expect(stream.activeRunId.value).toBe('run')
    expect(stream.isStreaming.value).toBe(false)
    expect(await stream.stopRun()).toBe(true)
    expect(request.mock.calls.filter(([url]) => String(url).endsWith('/runs/run/cancel'))).toHaveLength(1)
    expect(stream.activeRunId.value).toBeNull()
  })
  it('cancels a pending recovery without attaching to a switched-away session', async () => {
    let resolve!: (value: Response) => void
    const request = vi.fn((input: RequestInfo | URL) => String(input).endsWith('/active-run')
      ? new Promise<Response>(done => { resolve = done })
      : Promise.resolve(new Response(bytes(1, 'A'), { headers: { 'X-SoulBot-Run-Id': 'run' } })))
    vi.stubGlobal('fetch', request)
    const stream = mount()
    const pending = stream.sendMessage('agent', 'default', 'session', 'once', () => {})
    await vi.waitFor(() => expect(resolve).toBeDefined())
    stream.cancel(); resolve(json({ run_id: 'run', status: 'RUNNING' }))
    expect(await pending).toBe(false)
    expect(request.mock.calls.filter(([url]) => String(url).includes('/events?'))).toHaveLength(0)
  })
})
