/** @vitest-environment jsdom */

import { createApp, nextTick, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import SchedulesView from './SchedulesView.vue'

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

function schedule(id: string, status = 'active') {
  return {
    id,
    trigger_config: { type: 'interval', interval: 60 },
    status,
    from_agent: 'source_agent',
    to_agent: 'target_agent',
    created_at: '2026-01-01T00:00:00Z',
    last_run: null,
    run_count: 0,
    last_result: null,
    last_error: null,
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
  const app = createApp(SchedulesView)
  app.mount(container)
  const mounted = { app, container }
  mountedApps.push(mounted)
  await nextTick()
  return mounted
}

describe('Schedules view request ownership', () => {
  it('aborts the active list request when the page is unmounted', async () => {
    let signal: AbortSignal | null = null
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal ?? null
      return new Promise<Response>((_resolve, reject) => {
        signal?.addEventListener('abort', () => {
          reject(new DOMException('page unmounted', 'AbortError'))
        }, { once: true })
      })
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(signal).not.toBeNull())

    mounted.app.unmount()

    expect((signal as AbortSignal | null)?.aborted).toBe(true)
  })

  it('keeps the newest refresh when an older request resolves last', async () => {
    const oldRequest = deferred<Response>()
    const newRequest = deferred<Response>()
    let listCalls = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url !== '/schedule/list') throw new Error(`Unexpected request: ${url}`)
      listCalls += 1
      return listCalls === 1 ? oldRequest.promise : newRequest.promise
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(listCalls).toBe(1))

    mounted.container.querySelector<HTMLButtonElement>('.btn-refresh')!.click()
    await vi.waitFor(() => expect(listCalls).toBe(2))
    newRequest.resolve(jsonResponse({ entries: [schedule('new_schedule')], count: 1 }))
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('new_schedule'))
    oldRequest.resolve(jsonResponse({ entries: [schedule('old_schedule')], count: 1 }))
    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()

    expect(mounted.container.textContent).toContain('new_schedule')
    expect(mounted.container.textContent).not.toContain('old_schedule')
  })

  it('keeps the confirmed completed status when the follow-up refresh fails', async () => {
    let listCalls = 0
    vi.stubGlobal('confirm', vi.fn(() => true))
    const alert = vi.fn()
    vi.stubGlobal('alert', alert)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/schedule/list') {
        listCalls += 1
        return Promise.resolve(listCalls === 1
          ? jsonResponse({ entries: [schedule('cancel_me')], count: 1 })
          : jsonResponse({ detail: 'refresh unavailable' }, 503))
      }
      if (url === '/schedule/cancel_me/cancel' && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ entry_id: 'cancel_me', status: 'completed' }))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('cancel_me'))

    mounted.container.querySelector<HTMLButtonElement>('.btn-cancel')!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('refresh unavailable'))

    expect(mounted.container.textContent).toContain('cancel_me')
    expect(mounted.container.textContent).toContain('completed')
    expect(alert).not.toHaveBeenCalled()
  })
})
