/** @vitest-environment jsdom */

import { createApp, nextTick, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import MessagesView from './MessagesView.vue'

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

function message(id: string, status = 'pending') {
  return {
    id,
    from_agent: 'source_agent',
    to_agent: 'target_agent',
    aisop: [],
    status,
    reply_mode: 'none',
    parent_id: null,
    depth: 0,
    created_at: '2026-01-01T00:00:00Z',
    delivered_at: null,
    result: null,
    error: null,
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
  const app = createApp(MessagesView)
  app.mount(container)
  const mounted = { app, container }
  mountedApps.push(mounted)
  await nextTick()
  return mounted
}

describe('Messages view request ownership', () => {
  it('keeps the newest limit result when an older request resolves last', async () => {
    const oldRequest = deferred<Response>()
    const newRequest = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/message/list?limit=30') return oldRequest.promise
      if (url === '/message/list?limit=5') return newRequest.promise
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalledWith('/message/list?limit=30', expect.anything())
    })

    const limit = mounted.container.querySelector<HTMLInputElement>('.limit-number')!
    limit.value = '5'
    limit.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalledWith('/message/list?limit=5', expect.anything())
    })

    newRequest.resolve(jsonResponse({ entries: [message('new_message')], count: 1 }))
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('new_message'))
    oldRequest.resolve(jsonResponse({ entries: [message('old_message')], count: 1 }))
    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()

    expect(mounted.container.textContent).toContain('new_message')
    expect(mounted.container.textContent).not.toContain('old_message')
  })

  it('keeps the confirmed cancelled status when the follow-up refresh fails', async () => {
    let listCalls = 0
    vi.stubGlobal('confirm', vi.fn(() => true))
    const alert = vi.fn()
    vi.stubGlobal('alert', alert)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/message/list?limit=30') {
        listCalls += 1
        return Promise.resolve(listCalls === 1
          ? jsonResponse({ entries: [message('cancel_me')], count: 1 })
          : jsonResponse({ detail: 'refresh unavailable' }, 503))
      }
      if (url === '/message/cancel_me/cancel' && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ entry_id: 'cancel_me', status: 'cancelled' }))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('cancel_me'))

    mounted.container.querySelector<HTMLButtonElement>('.btn-cancel')!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('refresh unavailable'))

    expect(mounted.container.textContent).toContain('cancel_me')
    expect(mounted.container.textContent).toContain('cancelled')
    expect(alert).not.toHaveBeenCalled()
  })
})
