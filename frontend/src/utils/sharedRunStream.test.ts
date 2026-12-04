/** @vitest-environment jsdom */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { sharedRunResponse } from './sharedRunStream'

afterEach(() => vi.unstubAllGlobals())

describe('shared run observer fallback', () => {
  it('unsupported worker leaves the legacy transport available', () => {
    vi.stubGlobal('SharedWorker', undefined)
    expect(sharedRunResponse('/events', 3, new AbortController().signal)).toBeNull()
  })

  it('worker failure resumes after the last raw event without cancelling the run', async () => {
    const port = { postMessage: vi.fn(), close: vi.fn(), start: vi.fn(), onmessage: null as any }
    let worker: { port: typeof port; onerror?: () => void }
    vi.stubGlobal('SharedWorker', class {
      port = port
      constructor() { worker = this }
    })
    const request = vi.fn(async () => new Response('id: 5\ndata: {"text":"next"}\n\n'))
    vi.stubGlobal('fetch', request)
    const controller = new AbortController()
    const response = await sharedRunResponse('/events', 3, controller.signal)!
    port.onmessage({ data: { kind: 'run_event', seq: 4, data: '{"text":"original"}' } })
    worker!.onerror!()
    expect(await response.text()).toBe('id: 4\ndata: {"text":"original"}\n\nid: 5\ndata: {"text":"next"}\n\n')
    expect(request).toHaveBeenCalledExactlyOnceWith('/events?after_seq=4', { signal: expect.any(AbortSignal) })
    expect(port.close).toHaveBeenCalledTimes(1)
    expect(request.mock.calls.flat().some(value => String(value).includes('cancel'))).toBe(false)
  })

  it('page close releases the observer and aborts fallback without cancelling the run', async () => {
    const port = { postMessage: vi.fn(), close: vi.fn(), start: vi.fn(), onmessage: null as any }
    let worker: { port: typeof port; onerror?: () => void }
    vi.stubGlobal('SharedWorker', class {
      port = port
      constructor() { worker = this }
    })
    let observerSignal: AbortSignal | undefined
    const request = vi.fn((_url: string, options: { signal: AbortSignal }) => {
      observerSignal = options.signal
      return new Promise<Response>((_resolve, reject) => {
        options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
      })
    })
    vi.stubGlobal('fetch', request)
    const response = await sharedRunResponse('/events', 0, new AbortController().signal)!
    const result = response.text().catch(error => error.name)
    worker!.onerror!()
    window.dispatchEvent(new Event('pagehide'))
    expect(await result).toBe('AbortError')
    expect(observerSignal?.aborted).toBe(true)
    expect(port.close).toHaveBeenCalledTimes(1)
    expect(port.postMessage).toHaveBeenCalledWith({ kind: 'unsubscribe_run' })
    expect(request).toHaveBeenCalledTimes(1)
  })
})
