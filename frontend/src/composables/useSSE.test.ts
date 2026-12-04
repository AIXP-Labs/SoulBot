/** @vitest-environment jsdom */

import { createApp, defineComponent } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useSSE } from './useSSE'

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
  return new TextEncoder().encode(`data: ${JSON.stringify({ author })}\n\n`)
}

function activityBytes(kind: 'tool' | 'plan' | 'reasoning'): Uint8Array {
  return new TextEncoder().encode(`data: ${JSON.stringify({
    author: 'agent',
    partial: true,
    activity: { kind, update_type: `${kind}_update` },
  })}\n\n`)
}

function responseBytes(text: string): Uint8Array {
  return new TextEncoder().encode(`data: ${JSON.stringify({
    author: 'agent',
    partial: false,
    content: { parts: [{ text }] },
  })}\n\n`)
}

function reasoningBytes(text: string, sequence = 0): Uint8Array {
  return new TextEncoder().encode(`data: ${JSON.stringify({
    author: 'agent',
    partial: true,
    reasoning: {
      source: 'provider',
      update_type: 'agent_thought_chunk',
      sequence,
      text,
      truncated: false,
    },
  })}\n\n`)
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('useSSE request ownership', () => {
  it('aborts an active request without reporting cancellation as an error', async () => {
    let signal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal ?? undefined
      return new Promise<Response>((_resolve, reject) => {
        signal?.addEventListener(
          'abort',
          () => reject(new DOMException('Aborted', 'AbortError')),
          { once: true },
        )
      })
    }))
    const { app, composable } = mountSSE()

    const pending = composable.sendMessage('agent', 'user', 'session', 'hello', () => {})
    await Promise.resolve()
    composable.cancel()
    await pending

    expect(signal?.aborted).toBe(true)
    expect(composable.isStreaming.value).toBe(false)
    expect(composable.error.value).toBeNull()
    app.unmount()
  })

  it('ignores late data from a superseded stream even if fetch ignores abort', async () => {
    const controllers: ReadableStreamDefaultController<Uint8Array>[] = []
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        controllers.push(controller)
      },
    }))))
    const { app, composable } = mountSSE()
    const authors: string[] = []

    const first = composable.sendMessage(
      'agent-a', 'user', 'session-a', 'first', event => authors.push(event.author),
    )
    await vi.waitFor(() => expect(controllers).toHaveLength(1))
    const second = composable.sendMessage(
      'agent-b', 'user', 'session-b', 'second', event => authors.push(event.author),
    )
    await vi.waitFor(() => expect(controllers).toHaveLength(2))

    controllers[0]!.enqueue(eventBytes('stale'))
    controllers[0]!.close()
    controllers[1]!.enqueue(eventBytes('current'))
    controllers[1]!.close()
    await Promise.all([first, second])

    expect(authors).toEqual(['current'])
    expect(composable.isStreaming.value).toBe(false)
    app.unmount()
  })

  it('cancels the owned request when its component unmounts', async () => {
    let signal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal ?? undefined
      return new Promise<Response>((_resolve, reject) => {
        signal?.addEventListener(
          'abort',
          () => reject(new DOMException('Aborted', 'AbortError')),
          { once: true },
        )
      })
    }))
    const { app, composable } = mountSSE()

    const pending = composable.sendMessage('agent', 'user', 'session', 'hello', () => {})
    await Promise.resolve()
    app.unmount()
    await pending

    expect(signal?.aborted).toBe(true)
    expect(composable.error.value).toBeNull()
  })

  it('tracks live activity and clears it when the request is stopped', async () => {
    let controller: ReadableStreamDefaultController<Uint8Array> | undefined
    vi.stubGlobal('fetch', vi.fn(async (
      _input: RequestInfo | URL,
      init?: RequestInit,
    ) => {
      const stream = new ReadableStream<Uint8Array>({
        start(value) {
          controller = value
          init?.signal?.addEventListener(
            'abort',
            () => value.error(new DOMException('Aborted', 'AbortError')),
            { once: true },
          )
        },
      })
      return new Response(stream)
    }))
    const { app, composable } = mountSSE()
    const pending = composable.sendMessage(
      'agent', 'user', 'session', 'hello', () => {},
    )
    await vi.waitFor(() => expect(controller).toBeDefined())

    controller!.enqueue(activityBytes('tool'))
    await vi.waitFor(() => expect(composable.activity.value?.kind).toBe('tool'))
    expect(composable.lastActivityAt.value).not.toBeNull()

    composable.cancel()
    await pending
    expect(composable.activity.value).toBeNull()
    expect(composable.lastActivityAt.value).toBeNull()
    expect(composable.error.value).toBeNull()
    app.unmount()
  })

  it('does not treat activity-only stream closure as a completed reply', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      new TextDecoder().decode(activityBytes('plan')),
    )))
    const { app, composable } = mountSSE()

    const owned = await composable.sendMessage(
      'agent', 'user', 'session', 'hello', () => {},
    )

    expect(owned).toBe(true)
    expect(composable.error.value).toBe(
      'Agent stream ended without a final response.',
    )
    app.unmount()
  })

  it('does not treat an intermediate tool event as a final response', async () => {
    const toolEvent = new TextEncoder().encode(`data: ${JSON.stringify({
      author: 'agent',
      partial: false,
      content: { parts: [{ function_call: { name: 'lookup', args: {} } }] },
    })}\n\n`)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      new TextDecoder().decode(toolEvent),
    )))
    const { app, composable } = mountSSE()

    await composable.sendMessage(
      'agent', 'user', 'session', 'hello', () => {},
    )

    expect(composable.error.value).toBe(
      'Agent stream ended without a final response.',
    )
    app.unmount()
  })

  it('accepts a public final text event as a completed reply', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      new TextDecoder().decode(responseBytes('done')),
    )))
    const { app, composable } = mountSSE()

    await composable.sendMessage(
      'agent', 'user', 'session', 'hello', () => {},
    )

    expect(composable.error.value).toBeNull()
    app.unmount()
  })

  it('delivers transient Provider reasoning without treating it as final', async () => {
    const payload = new Uint8Array([
      ...reasoningBytes('step one'),
      ...reasoningBytes(' step two', 1),
      ...responseBytes('done'),
    ])
    vi.stubGlobal('fetch', vi.fn(async () => new Response(payload)))
    const { app, composable } = mountSSE()
    const events: string[] = []

    await composable.sendMessage(
      'agent',
      'user',
      'session',
      'hello',
      event => {
        if (event.reasoning) events.push(event.reasoning.text)
      },
    )

    expect(events).toEqual(['step one', ' step two'])
    expect(composable.error.value).toBeNull()
    app.unmount()
  })

  it('reports a successful HTTP stream that contains no agent event', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('')))
    const { app, composable } = mountSSE()

    const owned = await composable.sendMessage(
      'agent', 'user', 'session', 'hello', () => {},
    )

    expect(owned).toBe(true)
    expect(composable.error.value).toBe('Agent stream ended without a response.')
    expect(composable.isStreaming.value).toBe(false)
    app.unmount()
  })

  it('reattaches to a durable run with SSE sequence cursors', async () => {
    const body = new TextEncoder().encode([
      `id: 1\ndata: ${JSON.stringify({ author: 'agent', partial: true })}\n\n`,
      `id: 2\ndata: ${JSON.stringify({
        author: 'agent',
        partial: false,
        content: { parts: [{ text: 'done' }] },
      })}\n\n`,
    ].join(''))
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL) => new Response(body),
    )
    vi.stubGlobal('fetch', fetchMock)
    const { app, composable } = mountSSE()
    const authors: string[] = []

    const owned = await composable.attachRun(
      'agent',
      'user',
      'session',
      'run-id',
      event => authors.push(event.author),
    )

    expect(owned).toBe(true)
    expect(authors).toEqual(['agent', 'agent'])
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      '/runs/run-id/events?after_seq=0',
    )
    app.unmount()
  })

  it('uses an explicit cancel endpoint only when Stop is requested', async () => {
    let streamController: ReadableStreamDefaultController<Uint8Array> | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/cancel')) {
        return Promise.resolve(new Response('{}'))
      }
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller
          init?.signal?.addEventListener(
            'abort',
            () => controller.error(new DOMException('Aborted', 'AbortError')),
            { once: true },
          )
        },
      }), { headers: { 'X-SoulBot-Run-Id': 'run-id' } }))
    })
    vi.stubGlobal('fetch', fetchMock)
    const { app, composable } = mountSSE()
    const pending = composable.sendMessage(
      'agent', 'user', 'session', 'hello', () => {},
    )
    await vi.waitFor(() => expect(streamController).toBeDefined())
    await vi.waitFor(() => expect(composable.activeRunId.value).toBe('run-id'))

    expect(await composable.stopRun()).toBe(true)
    await pending

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      '/runs/run-id/cancel',
    )
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe('POST')
    app.unmount()
  })
})
