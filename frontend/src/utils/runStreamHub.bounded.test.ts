import { afterEach, describe, expect, it, vi } from 'vitest'
import { RUN_REPLAY_BYTES, RUN_REPLAY_EVENTS, RunStreamHub } from './runStreamHub'

const releases: (() => void)[] = []
afterEach(() => { for (const release of releases.splice(0)) release() })
function fixture() {
  const calls: { url: string; controller: ReadableStreamDefaultController<Uint8Array>; signal: AbortSignal }[] = []
  const request = vi.fn((url: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET')
    const signal = init!.signal as AbortSignal
    const stream = new ReadableStream<Uint8Array>({ start(controller) {
      calls.push({ url: String(url), controller, signal })
      signal.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
    } })
    return Promise.resolve(new Response(stream))
  })
  const hub = new RunStreamHub(request)
  const ports = Array.from({ length: 3 }, () => ({ postMessage: vi.fn() }))
  releases.push(() => ports.forEach(port => hub.unsubscribe(port)))
  const send = (call: number, start: number, end: number, text = 'delta') => calls[call]!.controller.enqueue(new TextEncoder().encode(
    Array.from({ length: end - start + 1 }, (_, index) => `id: ${start + index}\ndata: ${JSON.stringify({ text })}\n\n`).join('')))
  const seqs = (port: number) => ports[port]!.postMessage.mock.calls.map(([message]) => message).filter(row => row.kind === 'run_event').map(row => row.seq)
  return { hub, ports, calls, request, send, seqs }
}

describe('bounded shared journal replay', () => {
  it('starts a first high-cursor subscriber at its actual cursor and bounds replay count', async () => {
    const { hub, ports, calls, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 9000)
    expect(calls[0]!.url).toBe('/run/events?after_seq=9000')
    send(0, 9001, 10000)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(1000))
    expect(seqs(0)).toEqual(Array.from({ length: 1000 }, (_, index) => 9001 + index))
    expect(hub.diagnostics().replay_events).toBe(RUN_REPLAY_EVENTS)
    expect(hub.diagnostics().replay_bytes).toBeLessThanOrEqual(RUN_REPLAY_BYTES)
  })

  it('bounds retained bytes as well as count and does not retain an oversized single event', async () => {
    const { hub, ports, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events?mode=raw', 0)
    send(0, 1, 5, '💡'.repeat(130000))
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(5))
    expect(hub.diagnostics().replay_bytes).toBeLessThanOrEqual(RUN_REPLAY_BYTES)
    expect(hub.diagnostics().replay_events).toBeLessThan(5)
    send(0, 6, 6, 'x'.repeat(RUN_REPLAY_BYTES + 1))
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(6))
    expect(hub.diagnostics().replay_events).toBe(0)
    expect(hub.diagnostics().replay_bytes).toBe(0)
  })

  it('replays a late low cursor with one GET while the live window keeps evicting, without holes or duplicates', async () => {
    const { hub, ports, calls, request, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 0)
    send(0, 1, 400)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(400))
    hub.subscribe(ports[1]!, '/run/events', 10)
    expect(calls[1]!.url).toBe('/run/events?after_seq=10')
    expect(hub.diagnostics().catchup_fetches).toBe(1)
    send(0, 401, 700)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(700))
    expect(seqs(1)).toEqual([]) // live must not jump the late subscriber's cursor.
    send(1, 11, 444)
    await vi.waitFor(() => expect(seqs(1)).toHaveLength(690))
    expect(calls[1]!.signal.aborted).toBe(true)
    expect(hub.diagnostics().catchup_fetches).toBe(0)
    send(0, 701, 701)
    await vi.waitFor(() => expect(seqs(1)).toHaveLength(691))
    expect(seqs(1)).toEqual(Array.from({ length: 691 }, (_, index) => index + 11))
    expect(new Set(seqs(1)).size).toBe(691)
    expect(request).toHaveBeenCalledTimes(2)
    expect(hub.diagnostics().replay_events).toBeLessThanOrEqual(RUN_REPLAY_EVENTS)
    expect(hub.diagnostics().replay_bytes).toBeLessThanOrEqual(RUN_REPLAY_BYTES)
  })

  it('uses the retained window directly for a later cursor and releases all state after the last unsubscribe', async () => {
    const { hub, ports, calls, request, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 0)
    send(0, 1, 400)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(400))
    hub.subscribe(ports[1]!, '/run/events', 300)
    expect(seqs(1)).toEqual(Array.from({ length: 100 }, (_, index) => index + 301))
    expect(request).toHaveBeenCalledTimes(1)
    hub.unsubscribe(ports[0]!)
    expect(calls[0]!.signal.aborted).toBe(false)
    hub.unsubscribe(ports[1]!)
    expect(calls[0]!.signal.aborted).toBe(true)
    expect(hub.diagnostics()).toMatchObject({ observer_subscribers: 0, replay_events: 0, replay_bytes: 0, catchup_fetches: 0 })
  })

  it('unsubscribing a catch-up port aborts only its GET and cannot deliver stale events', async () => {
    const { hub, ports, calls, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 0)
    send(0, 1, 400)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(400))
    hub.subscribe(ports[1]!, '/run/events', 0)
    hub.unsubscribe(ports[1]!)
    await Promise.resolve()
    expect(calls[1]!.signal.aborted).toBe(true)
    expect(calls[0]!.signal.aborted).toBe(false)
    send(0, 401, 401)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(401))
    expect(ports[1]!.postMessage).not.toHaveBeenCalled()
  })

  it.each(['live', 'catchup'])('reports a %s sequence hole instead of silently advancing across it', async mode => {
    const { hub, ports, calls, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 0)
    if (mode === 'catchup') {
      send(0, 1, 400)
      await vi.waitFor(() => expect(seqs(0)).toHaveLength(400))
      hub.subscribe(ports[1]!, '/run/events', 0)
    }
    const call = mode === 'live' ? 0 : 1, port = mode === 'live' ? 0 : 1
    send(call, 2, 2)
    await vi.waitFor(() => expect(ports[port]!.postMessage).toHaveBeenCalledWith({ kind: 'run_end', error: 'Run observer sequence gap' }))
    expect(seqs(port)).toEqual([])
    expect(calls).toHaveLength(mode === 'live' ? 1 : 2)
  })

  it('finishes a late catch-up after shared EOF and emits the full ordered suffix before one end', async () => {
    const { hub, ports, calls, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 0)
    send(0, 1, 400)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(400))
    hub.subscribe(ports[1]!, '/run/events', 0)
    calls[0]!.controller.close()
    await vi.waitFor(() => expect(hub.diagnostics().ended_observer_groups).toBe(1))
    expect(ports[1]!.postMessage).not.toHaveBeenCalled()
    send(1, 1, 144)
    await vi.waitFor(() => expect(seqs(1)).toHaveLength(400))
    expect(seqs(1)).toEqual(Array.from({ length: 400 }, (_, index) => index + 1))
    expect(ports[1]!.postMessage.mock.calls.filter(([message]) => message.kind === 'run_end')).toHaveLength(1)
  })

  it.each(['early-eof', 'transport-error'])('isolates a failed catch-up before the main next event (%s)', async failure => {
    const { hub, ports, calls, send, seqs } = fixture()
    hub.subscribe(ports[0]!, '/run/events', 0)
    send(0, 1, 400)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(400))
    hub.subscribe(ports[1]!, '/run/events', 0)
    if (failure === 'early-eof') calls[1]!.controller.close()
    else calls[1]!.controller.error(new Error('Synthetic catch-up disconnect'))
    await vi.waitFor(() => expect(ports[1]!.postMessage.mock.calls.some(([message]) => message.kind === 'run_end' && !!message.error)).toBe(true))
    // The proxy has not sent unsubscribe yet. A failed cursor must already be
    // isolated before the shared transport advances.
    send(0, 401, 402)
    await vi.waitFor(() => expect(seqs(0)).toHaveLength(402))
    expect(ports[0]!.postMessage.mock.calls.some(([message]) => message.kind === 'run_end')).toBe(false)
    expect(calls[0]!.signal.aborted).toBe(false)
    expect(hub.diagnostics()).toMatchObject({ active_observer_fetches: 1, observer_subscribers: 1, catchup_fetches: 0 })
  })
})
