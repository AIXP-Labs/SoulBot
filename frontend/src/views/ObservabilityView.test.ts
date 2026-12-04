/** @vitest-environment jsdom */

import { createApp, nextTick, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import ObservabilityView from './ObservabilityView.vue'

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function trace(id: string, hasError = false) {
  return {
    trace_id: id,
    root_name: `root_${id}`,
    start_time: '2026-01-01T00:00:00Z',
    duration_ms: 100,
    span_count: 1,
    has_error: hasError,
    agents: [],
    models: [],
  }
}

function span(traceId: string, name: string) {
  return {
    name,
    context: { trace_id: traceId, span_id: `span_${traceId}` },
    parent_id: null,
    start_time: 1_000_000,
    end_time: 2_000_000,
    status: { status_code: 'OK', description: '' },
    attributes: {},
    events: [],
  }
}

function requestUrl(input: RequestInfo | URL): string {
  return typeof input === 'string' ? input : input.toString()
}

const mountedApps: Array<{ app: App; container: HTMLDivElement }> = []

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountView() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(ObservabilityView)
  app.mount(container)
  const mounted = { app, container }
  mountedApps.push(mounted)
  await nextTick()
  return mounted
}

describe('Observability view request ownership', () => {
  it('does not show trace A spans under a later trace B selection', async () => {
    const spansA = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/observability/traces?limit=20') {
        return Promise.resolve(jsonResponse([trace('trace_a'), trace('trace_b')]))
      }
      if (url === '/observability/health') {
        return Promise.resolve(jsonResponse({ spans_file: 'spans.jsonl', exists: true }))
      }
      if (url === '/observability/spans/trace_a') return spansA.promise
      if (url === '/observability/spans/trace_b') {
        return Promise.resolve(jsonResponse([span('trace_b', 'span_for_b')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledWith(
      '/observability/spans/trace_a', expect.anything(),
    ))

    const items = mounted.container.querySelectorAll<HTMLElement>('.trace-item')
    items[1]!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('span_for_b'))
    spansA.resolve(jsonResponse([span('trace_a', 'span_for_a')]))
    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()

    expect(mounted.container.querySelector('.detail-header')?.textContent).toContain('trace_b')
    expect(mounted.container.textContent).toContain('span_for_b')
    expect(mounted.container.textContent).not.toContain('span_for_a')
  })

  it('keeps a newer status-filter result when the initial load resolves last', async () => {
    const initial = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/observability/traces?limit=20') return initial.promise
      if (url === '/observability/traces?limit=20&status=ERROR') {
        return Promise.resolve(jsonResponse([trace('error_trace', true)]))
      }
      if (url === '/observability/health') {
        return Promise.resolve(jsonResponse({ spans_file: 'spans.jsonl', exists: true }))
      }
      if (url === '/observability/spans/error_trace') return Promise.resolve(jsonResponse([]))
      if (url === '/observability/spans/old_trace') return Promise.resolve(jsonResponse([]))
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledWith(
      '/observability/traces?limit=20', expect.anything(),
    ))

    const status = mounted.container.querySelector<HTMLSelectElement>('.filter-select')!
    status.value = 'ERROR'
    status.dispatchEvent(new Event('change', { bubbles: true }))
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('root_error_trace'))
    initial.resolve(jsonResponse([trace('old_trace')]))
    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()

    expect(mounted.container.textContent).toContain('root_error_trace')
    expect(mounted.container.textContent).not.toContain('root_old_trace')
  })
})
