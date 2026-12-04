/** @vitest-environment jsdom */

import { createApp, defineComponent, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import MessagesView from './MessagesView.vue'
import SchedulesView from './SchedulesView.vue'

type Kind = 'messages' | 'schedules'
interface Deferred<T> { promise: Promise<T>; resolve: (value: T) => void }
function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}

const mounted: Array<{ app: App; element: HTMLDivElement; alive: boolean }> = []
afterEach(() => {
  for (const item of mounted.splice(0)) {
    if (item.alive) item.app.unmount()
    item.element.remove()
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function fixture(kind: Kind) {
  const initialStatus = kind === 'messages' ? 'pending' : 'active'
  const terminalStatus = kind === 'messages' ? 'cancelled' : 'completed'
  const base = kind === 'messages' ? '/message' : '/schedule'
  const server: { status: string } = { status: initialStatus }
  const posts: Array<Deferred<Response>> = []
  const requests: Array<{ method: string; url: string }> = []
  const confirm = vi.fn(() => true), alert = vi.fn()
  vi.stubGlobal('confirm', confirm)
  vi.stubGlobal('alert', alert)
  const row = () => ({
    id: 'same_id', status: server.status, from_agent: 'Sender', to_agent: 'Receiver',
    trigger_config: { type: 'once', delay: 60 }, reply_mode: 'none', depth: 0,
    created_at: '2026-11-07T00:00:00Z', last_run: null, run_count: 0,
    last_result: null, last_error: null, delivered_at: null, aisop: [], task: {},
  })
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    requests.push({ method, url })
    if (method === 'GET' && url.startsWith(`${base}/list`)) {
      return Promise.resolve(json({ entries: [row()], count: 1 }))
    }
    if (method === 'POST' && url === `${base}/same_id/cancel`) {
      const response = deferred<Response>()
      posts.push(response)
      return response.promise
    }
    throw new Error(`Unexpected request ${method} ${url}`)
  }))

  const visible = ref(true)
  const Blank = defineComponent({ render: () => h('p', 'Other page') })
  const View = kind === 'messages' ? MessagesView : SchedulesView
  const Host = defineComponent({
    setup: () => () => h(KeepAlive, null, {
      default: () => visible.value ? h(View, { key: 'view' }) : h(Blank, { key: 'other' }),
    }),
  })
  const element = document.createElement('div')
  document.body.append(element)
  const app = createApp(Host)
  const item = { app, element, alive: true }
  mounted.push(item)
  app.mount(element)
  await vi.waitFor(() => expect(element.querySelector('.btn-cancel')).not.toBeNull())
  const refresh = () => element.querySelector<HTMLButtonElement>('.btn-refresh')!
  const cancel = () => element.querySelector<HTMLButtonElement>('.btn-cancel')!
  async function show(value: boolean) {
    visible.value = value
    await nextTick()
    if (value) await vi.waitFor(() => expect(refresh()?.textContent?.trim()).toBe('Refresh'))
  }
  async function settle(index: number, failure = false) {
    if (failure) posts[index]!.resolve(json({ detail: 'synthetic cancel unavailable' }, 503))
    else {
      server.status = terminalStatus
      posts[index]!.resolve(json({ entry_id: 'same_id', status: terminalStatus }))
    }
    // Let the actual api helper decode the response and execute catch/finally.
    for (let i = 0; i < 8; i++) await Promise.resolve()
    await new Promise(resolve => window.setTimeout(resolve, 0))
    await nextTick()
  }
  return {
    element, posts, requests, confirm, alert, server, initialStatus, terminalStatus,
    refresh, cancel, show, settle,
    close() { app.unmount(); item.alive = false },
  }
}

describe.each<Kind>(['messages', 'schedules'])('%s KeepAlive cancellation ownership', kind => {
  it.each(['active', 'completed_then_leave'])('cleans its operation when %s', async mode => {
    const view = await fixture(kind)
    view.cancel().click()
    await vi.waitFor(() => expect(view.posts).toHaveLength(1))
    await view.settle(0)
    await vi.waitFor(() => expect(view.refresh().disabled).toBe(false))
    if (mode === 'completed_then_leave') { await view.show(false); await view.show(true) }
    expect(view.element.textContent).toContain(view.terminalStatus)
    expect(view.refresh().disabled).toBe(false)
    expect(view.posts).toHaveLength(1)
    expect(view.alert).not.toHaveBeenCalled()
  })

  it.each([false, true])('releases inactive operation after response failure=%s without replay', async failure => {
    const view = await fixture(kind)
    view.cancel().click()
    await vi.waitFor(() => expect(view.posts).toHaveLength(1))
    await view.show(false)
    await view.settle(0, failure)
    expect(view.alert).not.toHaveBeenCalled()
    await view.show(true)
    expect(view.element.textContent).toContain(failure ? view.initialStatus : view.terminalStatus)
    await vi.waitFor(() => expect(view.refresh().disabled).toBe(false))
    expect(view.posts).toHaveLength(1)
    const reads = view.requests.filter(request => request.method === 'GET').length
    view.refresh().click()
    await vi.waitFor(() => expect(view.requests.filter(request => request.method === 'GET').length).toBe(reads + 1))
    expect(view.posts).toHaveLength(1)
  })

  it('blocks duplicate same-ID clicks across repeated activation, then permits a later operation', async () => {
    const view = await fixture(kind)
    view.cancel().click()
    await vi.waitFor(() => expect(view.posts).toHaveLength(1))
    for (let i = 0; i < 2; i++) {
      await view.show(false); await view.show(true)
      expect(view.cancel().disabled).toBe(true)
      view.cancel().click()
      expect(view.posts).toHaveLength(1)
    }
    expect(view.confirm).toHaveBeenCalledTimes(1)
    await view.settle(0)
    await vi.waitFor(() => expect(view.refresh().disabled).toBe(false))
    // The server now presents an explicit later record using the same public ID.
    view.server.status = view.initialStatus
    view.refresh().click()
    await vi.waitFor(() => expect(view.cancel()).not.toBeNull())
    view.cancel().click()
    await vi.waitFor(() => expect(view.posts).toHaveLength(2))
    expect(view.refresh().disabled).toBe(true)
    await view.settle(1)
    await vi.waitFor(() => expect(view.refresh().disabled).toBe(false))
    expect(view.posts).toHaveLength(2)
  })

  it('does not let an unmounted old operation release a fresh same-ID operation', async () => {
    const old = await fixture(kind)
    old.cancel().click()
    await vi.waitFor(() => expect(old.posts).toHaveLength(1))
    old.close()
    const current = await fixture(kind)
    current.cancel().click()
    await vi.waitFor(() => expect(current.posts).toHaveLength(1))
    await old.settle(0)
    expect(old.alert).not.toHaveBeenCalled()
    expect(current.cancel().disabled).toBe(true)
    expect(current.refresh().disabled).toBe(true)
    expect(current.posts).toHaveLength(1)
    await current.settle(0)
    await vi.waitFor(() => expect(current.refresh().disabled).toBe(false))
  })
})
