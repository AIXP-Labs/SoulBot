/** @vitest-environment jsdom */
import { createApp, defineComponent, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
const releases: Array<() => void> = []
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const tick = async () => { await nextTick(); await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() }
const stop = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')
const retry = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('[data-testid="btn-retry-stop"]')
const notice = (el: HTMLElement) => el.querySelector('[data-testid="stopped-notice"]')?.textContent ?? ''
afterEach(async () => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  for (const release of releases.splice(0)) release()
  await tick()
  vi.unstubAllGlobals()
})

async function fixture(options: { knownHeader?: boolean; cancelStatus?: number; networkFailure?: boolean; deferredCancel?: boolean } = {}) {
  const local = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => local.get(key) ?? null,
    setItem: (key: string, value: string) => local.set(key, value),
    removeItem: (key: string) => local.delete(key),
  } })
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('EventSource', class { close() {} })
  const session = (id: string) => ({ id, app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: `synthetic ${id}`, created_at: 1, last_update_time: 2 })
  const run = (id: string, rid: string) => ({ run_id: rid, invocation_id: `inv-${id}`, session_app: 'Owner', session_user: 'default', session_id: id,
    source_channel: 'web', owner_instance_id: 'fixture', status: 'RUNNING', started_at: 1, ended_at: null,
    last_seq: 0, terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null,
    functional_status: 'UNVERIFIED', functional_error_code: null })
  const running = new Map<string, string>()
  let cancelCount = 0, executionCount = 0
  let releaseHeader: (() => void) | undefined
  let cancelReply: ((status: number) => void) | undefined
  const requests: Array<{ url: string; method: string }> = []
  function stream(rid: string, init?: RequestInit) {
    return new Response(new ReadableStream<Uint8Array>({ start(controller) {
      init?.signal?.addEventListener('abort', () => { try { controller.error(new DOMException('Aborted', 'AbortError')) } catch {} }, { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': rid } })
  }
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    const id = /\/sessions\/([^/?]+)(?:\/|$)/.exec(url)?.[1] ?? 'A'
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session('A'), session('B')]))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(running.has(id) ? run(id, running.get(id)!) : null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(running.has(id) ? [run(id, running.get(id)!)] : []))
    if (/\/sessions\/[AB]$/.test(url)) return Promise.resolve(json({ ...session(id), state: {}, events: [] }))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(id, running.get(id)!), through_seq: 0, next_after_seq: null, events: [] }))
    if (url.includes('/events?')) return Promise.resolve(stream(running.get(id)!, init))
    if (url === '/run_sse' && method === 'POST') {
      executionCount++
      const sid = (JSON.parse(String(init?.body)) as { session_id: string }).session_id
      const rid = executionCount === 1 ? 'delayed-rid' : `new-${sid}-${executionCount}`
      running.set(sid, rid)
      if (options.knownHeader || executionCount > 1) return Promise.resolve(stream(rid, init))
      return new Promise<Response>((resolve, reject) => {
        releaseHeader = () => resolve(stream(rid, init))
        init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      })
    }
    if (url.endsWith('/cancel') && method === 'POST') {
      cancelCount++
      const finish = (status: number) => {
        if (status === 200) running.delete(id)
        return json({ detail: 'synthetic cancellation response' }, status)
      }
      if (cancelCount === 1 && options.deferredCancel) return new Promise<Response>(resolve => {
        cancelReply = status => resolve(finish(status))
        releases.push(() => resolve(finish(200)))
      })
      if (cancelCount === 1 && options.networkFailure) return Promise.reject(new TypeError('synthetic cancel network failure'))
      return Promise.resolve(finish(cancelCount === 1 ? options.cancelStatus ?? 503 : 200))
    }
    throw new Error('Unexpected closed fixture request ' + method + ' ' + url)
  }))
  const visible = ref(true), pinia = createPinia(), el = document.createElement('div')
  const host = defineComponent({ setup: () => () => h(KeepAlive, null, { default: () => visible.value ? h(ChatView) : null }) })
  const app = createApp(host)
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  const sessions = useSessionStore(pinia)
  await vi.waitFor(() => expect(el.querySelector('.session-item')?.textContent).toContain('synthetic A'))
  await vi.waitFor(() => expect(el.textContent).not.toContain('正在加载已保存的记录'))
  await tick()
  async function send(text = 'explicit synthetic request') {
    await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')!.disabled).toBe(false))
    const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = text; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
    el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(stop(el)).not.toBeNull())
    await tick()
  }
  await send()
  if (!options.knownHeader) await vi.waitFor(() => expect(releaseHeader).toBeTypeOf('function'))
  return { el, requests, sessions, visible, running, send,
    get cancelCount() { return cancelCount },
    async press() { stop(el)!.click(); await tick() },
    async header() { releaseHeader!(); await vi.waitFor(() => expect(cancelCount).toBe(1)); await tick() },
    reply(status = 503) { expect(cancelReply).toBeTypeOf('function'); cancelReply!(status) },
    async failed(message = 'Server error 503') { await vi.waitFor(() => expect(notice(el)).toContain(`Stop failed: ${message}`)); expect(retry(el)).not.toBeNull() },
    assertOnlyOriginalExecution() { expect(requests.filter(row => row.url === '/run_sse' && row.method === 'POST')).toHaveLength(1) },
  }
}

it('known-header Stop503 retains the existing explicit retry control', async () => {
  const f = await fixture({ knownHeader: true }); await f.press(); await f.failed()
  expect(f.cancelCount).toBe(1); f.assertOnlyOriginalExecution()
})

it('preheader Stop200 cancels once and reports success without a retry', async () => {
  const f = await fixture({ cancelStatus: 200 }); await f.press(); expect(f.cancelCount).toBe(0); await f.header()
  await vi.waitFor(() => expect(notice(f.el)).toContain('已停止'))
  expect(f.running.has('A')).toBe(false); expect(retry(f.el)).toBeNull(); expect(f.cancelCount).toBe(1)
  f.assertOnlyOriginalExecution()
})

it('preheader Stop503 delivers the learned exact target to an explicit successful Retry Stop', async () => {
  const f = await fixture(); await f.press(); expect(f.cancelCount).toBe(0); await f.header(); await f.failed()
  expect(f.running.get('A')).toBe('delayed-rid'); expect(stop(f.el)).toBeNull()
  expect(f.el.querySelector('.chat-error:not([data-testid="stopped-notice"])')?.textContent).toContain('Server error 503')
  expect(f.cancelCount).toBe(1)
  retry(f.el)!.click()
  await vi.waitFor(() => expect(notice(f.el)).toContain('已停止'))
  expect(retry(f.el)).toBeNull()
  expect(f.requests.filter(row => row.method === 'POST' && row.url.endsWith('/cancel')).map(row => row.url)).toEqual([
    '/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel',
    '/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel',
  ])
  f.assertOnlyOriginalExecution()
})

it('preheader cancellation network failure keeps the exact target retryable without automatic POSTs', async () => {
  const f = await fixture({ networkFailure: true }); await f.press(); await f.header(); await f.failed('synthetic cancel network failure')
  expect(f.cancelCount).toBe(1); expect(f.running.get('A')).toBe('delayed-rid'); f.assertOnlyOriginalExecution()
  retry(f.el)!.click(); await vi.waitFor(() => expect(notice(f.el)).toContain('已停止')); expect(f.cancelCount).toBe(2)
})

it('same-id discovery polling preserves the explicit offer and never automatically attaches or cancels', async () => {
  const f = await fixture(); await f.press(); await f.header(); await f.failed()
  const before = f.requests.filter(row => row.url.endsWith('/runs?limit=1')).length
  await vi.waitFor(() => expect(f.requests.filter(row => row.url.endsWith('/runs?limit=1')).length).toBeGreaterThan(before), { timeout: 4500 })
  expect(retry(f.el)).not.toBeNull(); expect(stop(f.el)).toBeNull(); expect(f.cancelCount).toBe(1)
  expect(f.requests.filter(row => row.url.includes('/events?'))).toEqual([]); f.assertOnlyOriginalExecution()
})

it('migrates the pending Stop to the learned id and deduplicates presses until its failure receipt', async () => {
  const f = await fixture({ deferredCancel: true }); await f.press(); expect(stop(f.el)?.disabled).toBe(true)
  await f.header(); expect(stop(f.el)?.disabled).toBe(true)
  stop(f.el)!.dispatchEvent(new Event('click', { bubbles: true })); await tick(); expect(f.cancelCount).toBe(1)
  f.reply(); await f.failed(); expect(retry(f.el)?.disabled).toBe(false); f.assertOnlyOriginalExecution()
})

it('a same-tick Session ABA invalidates a learned-target receipt even when the history watcher batches the change', async () => {
  const f = await fixture({ deferredCancel: true }); await f.press(); await f.header()
  f.sessions.selectSession('B'); f.sessions.selectSession('A'); await tick()
  f.reply(); await tick()
  expect(notice(f.el)).toBe(''); expect(retry(f.el)).toBeNull()
  // Vue batches A-B-A into the same history identity; there is no new observer
  // to assume here. The synchronous scope guard must still expire the receipt.
  expect(f.requests.filter(row => row.url.includes('/events?'))).toEqual([])
  expect(f.cancelCount).toBe(1); f.assertOnlyOriginalExecution()
  await f.send('new explicit turn after ABA')
  expect(stop(f.el)?.disabled).toBe(false); expect(retry(f.el)).toBeNull(); expect(f.cancelCount).toBe(1)
})

it('keeps the learned pending slot deduplicated across leaving and returning to the same Run', async () => {
  const f = await fixture({ deferredCancel: true }); await f.press(); await f.header()
  f.sessions.selectSession('B'); await tick(); f.sessions.selectSession('A'); await tick()
  await vi.waitFor(() => expect(stop(f.el)?.disabled).toBe(true))
  stop(f.el)!.dispatchEvent(new Event('click', { bubbles: true })); await tick(); expect(f.cancelCount).toBe(1)
  f.reply(); await vi.waitFor(() => expect(stop(f.el)?.disabled).toBe(false))
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe(''); f.assertOnlyOriginalExecution()
})

it('leaving and re-entering KeepAlive cannot publish the previous learned-target failure', async () => {
  const f = await fixture({ deferredCancel: true }); await f.press(); await f.header()
  f.visible.value = false; await tick(); f.visible.value = true; await tick()
  f.reply(); await tick()
  await vi.waitFor(() => expect(stop(f.el)?.disabled).toBe(false))
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe(''); expect(f.cancelCount).toBe(1)
  f.assertOnlyOriginalExecution()
})

it('a late learned-target cancellation failure cannot cancel or overwrite a newer Session Run', async () => {
  const f = await fixture({ deferredCancel: true }); await f.press(); await f.header()
  f.sessions.selectSession('B'); await tick(); await f.send('new explicit B turn')
  f.reply(); await tick()
  expect(stop(f.el)?.disabled).toBe(false); expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe('')
  expect(f.running.get('B')).toBe('new-B-2')
  expect(f.requests.filter(row => row.url.endsWith('/cancel'))).toEqual([{ url: '/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel', method: 'POST' }])
  expect(f.requests.filter(row => row.url === '/run_sse')).toHaveLength(2)
})

it('an unknown-id Stop abandoned by a Session switch never guesses a target or offers retry', async () => {
  const f = await fixture(); await f.press(); f.sessions.selectSession('B'); await tick()
  expect(f.cancelCount).toBe(0); expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe('')
  f.assertOnlyOriginalExecution()
})

it('a new explicit Send invalidates the learned-target retry without cancelling the new Run', async () => {
  const f = await fixture(); await f.press(); await f.header(); await f.failed(); await f.send('new explicit A turn')
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe(''); expect(stop(f.el)?.disabled).toBe(false)
  expect(f.running.get('A')).toBe('new-A-2'); expect(f.cancelCount).toBe(1)
  expect(f.requests.filter(row => row.url === '/run_sse')).toHaveLength(2)
})
