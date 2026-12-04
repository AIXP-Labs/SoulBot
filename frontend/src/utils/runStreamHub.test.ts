import { describe, expect, it, vi } from 'vitest'
import { RunStreamHub } from './runStreamHub'

function fixture() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const stream = new ReadableStream<Uint8Array>({ start(c) { controller = c } })
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(stream))
  const hub = new RunStreamHub(fetcher as unknown as typeof fetch)
  const ports = Array.from({ length: 5 }, () => ({ postMessage: vi.fn() }))
  const send = (seq: number, text = 'raw ACP text') => controller.enqueue(
    new TextEncoder().encode(`id: ${seq}\ndata: ${JSON.stringify({ text })}\n\n`))
  return { hub, ports, fetcher, controller, send }
}

describe('shared read-only run journal', () => {
  it('five subscribers use one fetch and closing one never cancels the run', async () => {
    const { hub, ports, fetcher, send } = fixture()
    for (const port of ports) hub.subscribe(port, '/run/user/session/one', 0)
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1))
    send(1); await vi.waitFor(() => expect(ports[4]!.postMessage).toHaveBeenCalledTimes(1))
    hub.unsubscribe(ports[0]!)
    expect(fetcher.mock.calls[0]![1]?.signal?.aborted).toBe(false)
    send(2); await vi.waitFor(() => expect(ports[4]!.postMessage).toHaveBeenCalledTimes(2))
    expect(ports[0]!.postMessage).toHaveBeenCalledTimes(1)
    for (const port of ports) hub.unsubscribe(port)
    expect(fetcher.mock.calls[0]![1]?.signal?.aborted).toBe(true)
  })

  it('late subscriber replays only seqs beyond its cursor, no duplicates', async () => {
    const { hub, ports, send } = fixture()
    hub.subscribe(ports[0]!, '/run/one', 0)
    send(1); send(2)
    await vi.waitFor(() => expect(ports[0]!.postMessage).toHaveBeenCalledTimes(2))
    hub.subscribe(ports[1]!, '/run/one', 1)
    expect(ports[1]!.postMessage).toHaveBeenCalledExactlyOnceWith({ kind: 'run_event', seq: 2, data: '{"text":"raw ACP text"}' })
    send(2)
    await Promise.resolve()
    expect(ports[1]!.postMessage).toHaveBeenCalledTimes(1)
  })

  it('different user/run URLs never share a group', () => {
    const { hub, ports, fetcher } = fixture()
    hub.subscribe(ports[0]!, '/users/a/runs/one', 0)
    hub.subscribe(ports[1]!, '/users/b/runs/one', 0)
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('EOF reports completion without opening EventSource reconnections', async () => {
    const { hub, ports, controller, fetcher } = fixture()
    hub.subscribe(ports[0]!, '/run/one', 0)
    controller.close()
    await vi.waitFor(() => expect(ports[0]!.postMessage).toHaveBeenCalledWith({ kind: 'run_end', error: undefined }))
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(hub.diagnostics()).toMatchObject({ active_observer_fetches: 0, ended_observer_groups: 1 })
  })
})
