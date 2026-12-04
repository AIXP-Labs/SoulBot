/** @vitest-environment jsdom */

// alpha.104 (04 series doc 255 final_plan §4.1 H6 / doc 256 H6, Q8): a Stop pressed before the run id arrived used to abort only
// locally, so the server run kept going. Now the request stays open with rendering suppressed until `X-SoulBot-Run-Id` arrives,
// the cancel POST goes out, and only then is the request aborted; without a header within STOP_WAIT_FOR_RUN_ID_MS the request
// is aborted and the stop reported as uncertain. A run whose id is known cancels as before: POST, then abort.
import { createApp, defineComponent } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { STOP_WAIT_FOR_RUN_ID_MS, useSSE } from './useSSE'

function mountSSE() {
  let composable: ReturnType<typeof useSSE> | undefined
  const host = document.createElement('div')
  const app = createApp(defineComponent({
    setup() {
      composable = useSSE()
      return () => null
    },
  }))
  app.mount(host)
  if (!composable) throw new Error('useSSE did not initialize')
  return { app, composable }
}

function eventBytes(author: string): Uint8Array {
  return new TextEncoder().encode(`data: ${JSON.stringify({ author, partial: true })}\n\n`)
}

// Microtask-only flush (safe under fake timers): fetch mock -> Response -> reader -> refs.
async function flush(times = 20) {
  for (let i = 0; i < times; i += 1) await Promise.resolve()
}

/** a /run_sse body that errors on abort, as the browser's does; the controller lets the test push events */
function openStream(init: RequestInit | undefined, onController: (c: ReadableStreamDefaultController<Uint8Array>) => void) {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      onController(controller)
      init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
    },
  })
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('useSSE Stop before the run id (alpha.104 Q8)', () => {
  it('(a) holds the stop, cancels on the server once X-SoulBot-Run-Id arrives, then aborts', async () => {
    let resolveResponse: ((response: Response) => void) | undefined
    let signal: AbortSignal | undefined
    let abortedAtCancel: boolean | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/cancel')) {
        abortedAtCancel = signal?.aborted
        return Promise.resolve(new Response('{}'))
      }
      signal = init?.signal ?? undefined
      return new Promise<Response>(resolve => { resolveResponse = resolve })
    })
    vi.stubGlobal('fetch', fetchMock)
    const { app, composable } = mountSSE()
    const authors: string[] = []
    const pending = composable.sendMessage('agent', 'user', 'session', 'hello', event => authors.push(event.author))
    await flush()

    const stop = composable.stopRun()
    const again = composable.stopRun()   // a second press while waiting joins the same pending stop
    await flush()
    expect(composable.stopPending.value).toBe(true)
    expect(composable.isStreaming.value).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(1)   // no cancel POST without a run id
    expect(signal?.aborted).toBe(false)          // and no local abort either: the request stays open

    // the header arrives (with an event already queued behind it)
    resolveResponse!(new Response(openStream(undefined, c => { c.enqueue(eventBytes('late')); c.close() }), {
      headers: { 'X-SoulBot-Run-Id': 'run-id' },
    }))
    expect(await stop).toBe(true)
    expect(await again).toBe(true)
    expect(await pending).toBe(false)

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('/runs/run-id/cancel')
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe('POST')
    expect(abortedAtCancel).toBe(false)          // the POST went out before the abort
    expect(signal?.aborted).toBe(true)
    expect(composable.stopPending.value).toBe(false)
    expect(composable.isStreaming.value).toBe(false)
    expect(composable.error.value).toBeNull()
    expect(authors).toEqual([])                  // nothing rendered while the stop was pending
    app.unmount()
  })

  it('(b) aborts and reports an uncertain stop when no run id arrives within STOP_WAIT_FOR_RUN_ID_MS', async () => {
    vi.useFakeTimers()
    let streamController: ReadableStreamDefaultController<Uint8Array> | undefined
    let signal: AbortSignal | undefined
    const fetchMock = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal ?? undefined
      return Promise.resolve(new Response(openStream(init, c => { streamController = c })))   // no X-SoulBot-Run-Id header
    })
    vi.stubGlobal('fetch', fetchMock)
    const { app, composable } = mountSSE()
    const authors: string[] = []
    const pending = composable.sendMessage('agent', 'user', 'session', 'hello', event => authors.push(event.author))
    await flush()
    expect(streamController).toBeDefined()

    const stop = composable.stopRun()
    await flush()
    expect(composable.stopPending.value).toBe(true)
    streamController!.enqueue(eventBytes('hidden'))
    await flush()
    expect(authors).toEqual([])                  // received while the stop is pending: not delivered
    expect(signal?.aborted).toBe(false)

    await vi.advanceTimersByTimeAsync(STOP_WAIT_FOR_RUN_ID_MS)
    expect(await stop).toBe(false)
    expect(await pending).toBe(false)
    expect(signal?.aborted).toBe(true)
    expect(composable.error.value).toBe('Stop was requested before the run id arrived; the server run may still be running.')
    expect(composable.stopPending.value).toBe(false)
    expect(composable.isStreaming.value).toBe(false)
    expect(fetchMock).toHaveBeenCalledTimes(1)   // never a cancel POST without a run id
    app.unmount()
  })

  it('(c) cancels a run whose id is known as before: the POST, then the local abort', async () => {
    let streamController: ReadableStreamDefaultController<Uint8Array> | undefined
    let signal: AbortSignal | undefined
    let abortedAtCancel: boolean | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/cancel')) {
        abortedAtCancel = signal?.aborted
        return Promise.resolve(new Response('{}'))
      }
      signal = init?.signal ?? undefined
      return Promise.resolve(new Response(openStream(init, c => { streamController = c }), { headers: { 'X-SoulBot-Run-Id': 'run-id' } }))
    })
    vi.stubGlobal('fetch', fetchMock)
    const { app, composable } = mountSSE()
    const pending = composable.sendMessage('agent', 'user', 'session', 'hello', () => {})
    await vi.waitFor(() => expect(streamController).toBeDefined())
    await vi.waitFor(() => expect(composable.activeRunId.value).toBe('run-id'))

    expect(await composable.stopRun()).toBe(true)
    expect(await pending).toBe(false)

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('/runs/run-id/cancel')
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe('POST')
    expect(abortedAtCancel).toBe(false)
    expect(signal?.aborted).toBe(true)
    expect(composable.stopPending.value).toBe(false)
    app.unmount()
  })

  it('(d) a pending stop abandoned by cancel() resolves false instead of hanging', async () => {
    let signal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal ?? undefined
      return new Promise<Response>((_resolve, reject) => {
        signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      })
    }))
    const { app, composable } = mountSSE()
    const pending = composable.sendMessage('agent', 'user', 'session', 'hello', () => {})
    await flush()

    const stop = composable.stopRun()
    await flush()
    expect(composable.stopPending.value).toBe(true)

    composable.cancel()   // the identity watch (ChatView) or an unmount
    expect(await stop).toBe(false)
    expect(await pending).toBe(false)
    expect(composable.stopPending.value).toBe(false)
    expect(composable.error.value).toBeNull()
    expect(signal?.aborted).toBe(true)
    app.unmount()
  })
})
