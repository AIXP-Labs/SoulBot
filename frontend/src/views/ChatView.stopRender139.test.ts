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
  vi.restoreAllMocks()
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
  const startedAt = Math.floor(Date.now() / 1000) - 10
  const session = (id: string) => ({ id, app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: `synthetic ${id}`, created_at: 1, last_update_time: 2 })
  const run = (id: string, rid: string) => ({ run_id: rid, invocation_id: `inv-${id}`, session_app: 'Owner', session_user: 'default', session_id: id,
    source_channel: 'web', owner_instance_id: 'fixture', status: terminalRuns.has(rid) ? 'COMPLETED' : 'RUNNING', started_at: startedAt, ended_at: null,
    last_seq: 0, terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null,
    functional_status: 'UNVERIFIED', functional_error_code: null })
  const terminalRuns = new Set<string>(); const running = new Map<string, string>(); const transports = new Map<string, ReadableStreamDefaultController<Uint8Array>>()
  let cancelCount = 0, executionCount = 0
  let releaseHeader: (() => void) | undefined
  let cancelReply: ((status: number) => void) | undefined
  const requests: Array<{ url: string; method: string }> = []
  function stream(rid: string, init?: RequestInit) {
    return new Response(new ReadableStream<Uint8Array>({ start(controller) { transports.set(rid, controller)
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
    if (url.endsWith('/active-run')) return Promise.resolve(json(running.has(id) && !terminalRuns.has(running.get(id)!) ? run(id, running.get(id)!) : null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(running.has(id) ? [run(id, running.get(id)!)] : []))
    if (/\/sessions\/[AB]$/.test(url)) return Promise.resolve(json({ ...session(id), state: {}, events: running.has(id) ? [{ id: 'saved-user-' + id, author: 'user', invocation_id: 'inv-' + id, content: { role: 'user', parts: [{ text: 'ORIGINAL_USER_' + id }] }, timestamp: 1 }, ...(terminalRuns.has(running.get(id)!) ? [{ id: 'durable-final-' + id, author: 'Owner', invocation_id: 'inv-' + id, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_' + id + '_LATER_STILL_LIVE_CANONICAL_DONE' }] }, timestamp: 4 }] : [])] : [] }))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(id, running.get(id)!), through_seq: 1, next_after_seq: null, events: [{ seq: 1, event: { id: 'partial-' + id, author: 'Owner', invocation_id: 'inv-' + id, partial: true, timestamp: 2, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_' + id }] } } }] }))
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
        // HTTP success is an acknowledgement; terminal truth is supplied separately below.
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
  return { el, requests, sessions, visible, running, send, emit(rid: string) { transports.get(rid)!.enqueue(new TextEncoder().encode('id: 2\ndata: ' + JSON.stringify({ id: 'later-partial-A', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 3, content: { role: 'model', parts: [{ text: '_LATER_STILL_LIVE' }] } }) + '\n\n')) },
    complete(rid: string) { terminalRuns.add(rid); transports.get(rid)!.enqueue(new TextEncoder().encode('id: 3\ndata: ' + JSON.stringify({ id: 'final-A', author: 'Owner', invocation_id: 'inv-A', partial: false, timestamp: 4, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_A_LATER_STILL_LIVE_CANONICAL_DONE' }] } }) + '\n\n')); transports.get(rid)!.close() }, get cancelCount() { return cancelCount },
    async press() { stop(el)!.click(); await tick() },
    async header() { releaseHeader!(); await vi.waitFor(() => expect(cancelCount).toBe(1)); await tick() },
    reply(status = 503) { expect(cancelReply).toBeTypeOf('function'); cancelReply!(status) },
    async failed(message = 'Server error 503') { await vi.waitFor(() => expect(notice(el)).toContain(`Stop failed: ${message}`)); expect(retry(el)).not.toBeNull() },
    assertOnlyOriginalExecution() { expect(requests.filter(row => row.url === '/run_sse' && row.method === 'POST')).toHaveLength(1) },
  }
}

it.each([
  { knownHeader: false, replyStatus: 503 }, { knownHeader: true, replyStatus: 503 },
  { knownHeader: false, replyStatus: 200 }, { knownHeader: true, replyStatus: 200 },
])('late $replyStatus after A → B → A keeps the successor live through chunks and final (knownHeader=$knownHeader)', async ({ knownHeader, replyStatus }) => {
  const f = await fixture({ knownHeader, deferredCancel: true })
  await f.press(); if (!knownHeader) await f.header()
  f.sessions.selectSession('B'); await tick(); f.sessions.selectSession('A'); await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('CURRENT_LIVE_PARTIAL_A'))
  expect(f.el.querySelector('.msg.agent.streaming')).not.toBeNull()
  expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).toContain('in progress')
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'retained unsent draft'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  f.reply(replyStatus); await tick(); await tick(); f.emit('delayed-rid')
  await vi.waitFor(() => expect(f.el.textContent).toContain('_LATER_STILL_LIVE'))
  const afterAck = { streamingFlag: !!f.el.querySelector('.msg.agent.streaming'), busyStatus: !!f.el.querySelector('.status-bar.streaming'),
    stopEnabled: stop(f.el)?.disabled === false, sendDisabled: f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled,
    draft: input.value, notice: notice(f.el), runId: f.running.get('A'), body: f.el.querySelector('.msg.agent')?.textContent }
  expect(afterAck).toMatchObject({ streamingFlag: true, busyStatus: true, stopEnabled: true, sendDisabled: true,
    draft: 'retained unsent draft', notice: '', runId: 'delayed-rid' })
  const clock = f.el.querySelector('.msg.agent .msg-time')!
  expect(clock.textContent).toContain('in progress')
  // The successor's duration keeps ticking after the old cancellation receipt.
  const previousTime = clock.textContent
  const now = Date.now()
  vi.spyOn(Date, 'now').mockReturnValue(now + 5000)
  await vi.waitFor(() => expect(clock.textContent).not.toBe(previousTime), { timeout: 1500 })
  expect(clock.textContent).toContain('in progress')
  vi.restoreAllMocks()
  f.complete('delayed-rid')
  await vi.waitFor(() => expect(stop(f.el)).toBeNull())
  await vi.waitFor(() => expect(f.el.querySelector('.msg.agent')?.textContent).toContain('_CANONICAL_DONE'))
  expect(f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled).toBe(false)
  expect(input.value).toBe('retained unsent draft')
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
  expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).not.toContain('in progress')
  expect(f.requests.filter(row => row.url === '/run_sse')).toHaveLength(1)
  expect(f.requests.filter(row => row.url.endsWith('/cancel')).map(row => row.url)).toEqual(['/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel'])
  expect(f.requests.filter(row => row.url.includes('/events?')).map(row => row.url)).toEqual(['/apps/Owner/users/default/sessions/A/runs/delayed-rid/events?after_seq=1'])
  console.log('REGRESSION139_LATE_RECEIPT_MATRIX', JSON.stringify({ knownHeader, replyStatus, afterAck,
    afterTerminal: { stopVisible: !!stop(f.el), sendDisabled: f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled,
      draft: input.value, body: f.el.querySelector('.msg.agent')?.textContent }, executionPOSTs: 1, cancellationPOSTs: 1 }))
})

it.each([
  { knownHeader: false, replyStatus: 503 }, { knownHeader: true, replyStatus: 503 },
  { knownHeader: false, replyStatus: 200 }, { knownHeader: true, replyStatus: 200 },
])('local Stop still finishes its original bubble after $replyStatus (knownHeader=$knownHeader)', async ({ knownHeader, replyStatus }) => {
  const f = await fixture({ knownHeader, deferredCancel: true })
  if (knownHeader) {
    f.emit('delayed-rid')
    await vi.waitFor(() => expect(f.el.textContent).toContain('_LATER_STILL_LIVE'))
  }
  await f.press(); if (!knownHeader) await f.header()
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'local unsent draft'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  f.reply(replyStatus)
  await vi.waitFor(() => expect(stop(f.el)).toBeNull())
  await vi.waitFor(() => expect(f.el.querySelector('.msg.agent.streaming')).toBeNull())
  expect(f.el.querySelector('.msg.agent')).not.toBeNull()
  expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).toContain(' → ')
  expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).not.toContain('in progress')
  expect(f.el.querySelector('.status-bar.streaming')).toBeNull()
  expect(f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled).toBe(false)
  expect(input.value).toBe('local unsent draft')
  if (replyStatus === 503) {
    await f.failed()
    if (!knownHeader) expect(f.el.querySelector('.chat-error:not([data-testid="stopped-notice"])')?.textContent).toContain('Server error 503')
  } else {
    await vi.waitFor(() => expect(notice(f.el)).toContain('已停止'))
    expect(retry(f.el)).toBeNull()
  }
  expect(f.requests.filter(row => row.url.endsWith('/cancel')).map(row => row.url)).toEqual([
    '/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel',
  ])
  expect(f.requests.filter(row => row.url.includes('/events?'))).toEqual([])
  f.assertOnlyOriginalExecution()
})

it.each([false, true])('same-tick scope ABA still finishes the retained original local bubble (knownHeader=%s)', async knownHeader => {
  const f = await fixture({ knownHeader, deferredCancel: true })
  await f.press(); if (!knownHeader) await f.header()
  // The synchronous Stop notice scope expires, but Vue does not replace this
  // message array or its render lease for a same-tick A → B → A.
  f.sessions.selectSession('B'); f.sessions.selectSession('A'); await tick()
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'same-tick draft'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  f.reply(503); await tick(); await tick()
  expect(f.el.querySelector('.msg.agent')).not.toBeNull()
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
  expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).not.toContain('in progress')
  expect(notice(f.el)).toBe(''); expect(retry(f.el)).toBeNull()
  expect(f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled).toBe(false)
  expect(f.requests.filter(row => row.url.includes('/events?'))).toEqual([])
  f.assertOnlyOriginalExecution()
})
