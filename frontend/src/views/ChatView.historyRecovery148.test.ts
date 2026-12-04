/** @vitest-environment jsdom */
import { createApp, defineComponent, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import { useAgentStore } from '@/stores/agent'
import type { AgentEvent } from '@/types'
import type { SessionStreamEvent } from '@/composables/useSessionStream'
const notifications142 = vi.hoisted(() => ({ deliver: null as null | ((event: SessionStreamEvent) => void) }))
vi.mock('@/composables/useSessionStream', async () => {
  const { ref } = await import('vue')
  return { useSessionStream: (_app: unknown, _session: unknown, cb: (event: SessionStreamEvent) => void) => {
    notifications142.deliver = cb; return { connected: ref(true) }
  } }
})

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

async function fixture(options: { initialRun148?: boolean; emptyHistory148?: boolean; snapshotFailure147?: boolean; knownHeader?: boolean; cancelStatus?: number; networkFailure?: boolean; deferredCancel?: boolean; snapshotEvents?: AgentEvent[]; initialHistoryFailure?: boolean; autoSend?: boolean } = {}) {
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
    last_seq: options.snapshotEvents?.length ?? 1, terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null,
    functional_status: 'UNVERIFIED', functional_error_code: null })
  const terminalRuns = new Set<string>(); const running = new Map<string, string>(); const transports = new Map<string, ReadableStreamDefaultController<Uint8Array>>()
  let metadataFailure144 = false
  let snapshotFailure147 = options.snapshotFailure147 ?? false
  let storedNotification147: AgentEvent | undefined
  if (options.initialRun148) running.set('A', 'delayed-rid')
  let storedHistory148: AgentEvent[] | undefined = options.emptyHistory148 ? [] : undefined
  let snapshotRunId148: string | undefined
  let snapshotTerminal148: 'COMPLETED' | 'FAILED' | undefined
  let malformedSnapshot148 = false, heldSnapshot148 = false
  let releaseSnapshot148: (() => void) | undefined
  let cancelCount = 0, executionCount = 0, failDetail = options.initialHistoryFailure ?? false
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
    if (url.endsWith('/active-run')) return Promise.resolve(metadataFailure144 ? json({ detail: 'metadata unavailable144' }, 503) : json(running.has(id) && !terminalRuns.has(running.get(id)!) ? run(id, running.get(id)!) : null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(metadataFailure144 ? json({ detail: 'metadata unavailable144' }, 503) : json(running.has(id) ? [run(id, running.get(id)!)] : []))
    if (/\/sessions\/[AB]$/.test(url)) return Promise.resolve(failDetail ? json({ detail: 'retained history unavailable142' }, 503) : json({ ...session(id), state: {}, events: storedHistory148 ?? (running.has(id) ? [{ id: 'saved-user-' + id, author: 'user', invocation_id: 'inv-' + id, content: { role: 'user', parts: [{ text: 'explicit synthetic request' }] }, timestamp: 1 }, ...(terminalRuns.has(running.get(id)!) ? [{ id: 'durable-final-' + id, author: 'Owner', invocation_id: 'inv-' + id, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_' + id + '_LATER_STILL_LIVE_CANONICAL_DONE' }] }, timestamp: 4 }] : [])] : storedNotification147 ? [storedNotification147] : []) }))
    if (url.includes('/snapshot?')) {
      if (snapshotFailure147) return Promise.resolve(json({ detail: 'snapshot unavailable147' }, 503))
      const events = options.snapshotEvents ?? [{ id: 'partial-' + id, author: 'Owner', invocation_id: 'inv-' + id, partial: true, timestamp: 2, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_' + id }] } }]
      const response = () => {
        const snapshotRun = { ...run(id, running.get(id)!), ...(snapshotRunId148 ? { run_id: snapshotRunId148 } : {}),
          ...(snapshotTerminal148 ? { status: snapshotTerminal148, last_seq: events.length, terminal_seq: events.length,
            error_code: snapshotTerminal148 === 'FAILED' ? 'RUN_FAILED' : null } : {}) }
        if (snapshotTerminal148) failDetail = true
        return json({ run: snapshotRun, through_seq: events.length + (malformedSnapshot148 ? 1 : 0),
          next_after_seq: null, events: events.map((event, i) => ({ seq: i + 1, event })) })
      }
      if (heldSnapshot148) return new Promise<Response>(resolve => {
        releaseSnapshot148 = () => resolve(response()); releases.push(releaseSnapshot148)
      })
      return Promise.resolve(response())
    }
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
  if (options.autoSend !== false) {
    await send()
    if (!options.knownHeader) await vi.waitFor(() => expect(releaseHeader).toBeTypeOf('function'))
  }
  return { el, requests, sessions, agents: useAgentStore(pinia), visible, running, send,
    failHistory() { failDetail = true }, historyAvailable() { failDetail = false },
    failSnapshot() { snapshotFailure147 = true }, snapshotAvailable() { snapshotFailure147 = false },
    saveNotification(event: AgentEvent) { storedNotification147 = event },
    saveHistory(events: AgentEvent[]) { storedHistory148 = events },
    mismatchSnapshot() { snapshotRunId148 = 'foreign-rid148' },
    terminalSnapshotThenFailDetail(status: 'COMPLETED' | 'FAILED') { snapshotTerminal148 = status },
    malformedSnapshot() { malformedSnapshot148 = true },
    holdSnapshot() { heldSnapshot148 = true },
    get snapshotPending() { return releaseSnapshot148 !== undefined },
    releaseSnapshot() { releaseSnapshot148!() },
    metadataAvailable() { metadataFailure144 = false },
    disconnect(rid: string) { metadataFailure144 = true; transports.get(rid)!.error(new TypeError('synthetic network144')) },
    notify(event: SessionStreamEvent) { notifications142.deliver!(event) },
    emitEvent(rid: string, event: AgentEvent, seq: number) { transports.get(rid)!.enqueue(new TextEncoder().encode('id: ' + seq + '\ndata: ' + JSON.stringify(event) + '\n\n')) },
    emit(rid: string) { transports.get(rid)!.enqueue(new TextEncoder().encode('id: 2\ndata: ' + JSON.stringify({ id: 'later-partial-A', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 3, content: { role: 'model', parts: [{ text: '_LATER_STILL_LIVE' }] } }) + '\n\n')) },
    complete(rid: string) { terminalRuns.add(rid); transports.get(rid)!.enqueue(new TextEncoder().encode('id: 3\ndata: ' + JSON.stringify({ id: 'final-A', author: 'Owner', invocation_id: 'inv-A', partial: false, timestamp: 4, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_A_LATER_STILL_LIVE_CANONICAL_DONE' }] } }) + '\n\n')); transports.get(rid)!.close() }, get cancelCount() { return cancelCount },
    async press() { stop(el)!.click(); await tick() },
    async header() { releaseHeader!(); await vi.waitFor(() => expect(cancelCount).toBe(1)); await tick() },
    reply(status = 503) { expect(cancelReply).toBeTypeOf('function'); cancelReply!(status) },
    async failed(message = 'Server error 503') { await vi.waitFor(() => expect(notice(el)).toContain(`Stop failed: ${message}`)); expect(retry(el)).not.toBeNull() },
    assertOnlyOriginalExecution() { expect(requests.filter(row => row.url === '/run_sse' && row.method === 'POST')).toHaveLength(1) },
  }
}



const partial147: AgentEvent = { id: 'received-partial147', author: 'Owner', invocation_id: 'inv-A', partial: true,
  timestamp: 2, content: { role: 'model', parts: [{ text: 'ALREADY_RECEIVED_BODY147' }] } }
const notification147: SessionStreamEvent = { event_id: 'oob147', agent: 'Owner', trigger_type: 'scheduled',
  timestamp: 3, text: 'ALREADY_RECEIVED_OOB147' }
const savedNotification147: AgentEvent = { id: notification147.event_id, author: 'Owner', invocation_id: 'scheduled147',
  timestamp: 3, content: { role: 'model', parts: [{ text: notification147.text }] } }
function observe147(f: Awaited<ReturnType<typeof fixture>>, name: string) {
  console.log('REVIEW147', JSON.stringify({ name, rows: [...f.el.querySelectorAll('.msg')].map(row => ({
    text: row.textContent, streaming: row.classList.contains('streaming') })),
    notice: f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent ?? null,
    postExecutions: f.requests.filter(row => row.url === '/run_sse' && row.method === 'POST').length,
    cancelCount: f.cancelCount, requests: f.requests }))
}
async function draft147(el: HTMLElement) {
  const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'UNSENT_DRAFT147'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
}

it.each([false, true])('health: same-scope KeepAlive snapshot503 preserves received partial after initial detail failure=%s', async initialHistoryFailure => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure, snapshotEvents: [partial147] })
  f.emitEvent('delayed-rid', partial147, 1); await tick()
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  const bubble = f.el.querySelector('.msg.agent')!
  await draft147(f.el)
  f.visible.value = false; await tick(); f.historyAvailable(); f.failSnapshot(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('snapshot unavailable147'))
  observe147(f, 'keepalive_snapshot503_' + initialHistoryFailure)
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('UNSENT_DRAFT147')
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  expect(f.el.querySelector('.msg.agent')).toBe(bubble)
})

it.each([false, true])('positive control: same-scope KeepAlive healthy snapshot restores exact journal body after initial detail failure=%s', async initialHistoryFailure => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure, snapshotEvents: [partial147] })
  f.emitEvent('delayed-rid', partial147, 1); await tick()
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  f.visible.value = false; await tick(); f.historyAvailable(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.requests.filter(row => row.url.includes('/events?'))).toHaveLength(1))
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(stop(f.el)).not.toBeNull(); f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  observe147(f, 'keepalive_snapshot_healthy_' + initialHistoryFailure)
})

it('positive control: explicit exact-Run Resume snapshot503 already preserves received body and draft', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, snapshotEvents: [partial147] })
  f.emitEvent('delayed-rid', partial147, 1); await tick()
  await draft147(f.el)
  f.disconnect('delayed-rid')
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  f.metadataAvailable(); f.historyAvailable(); f.failSnapshot()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click(); await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('snapshot unavailable147'))
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('UNSENT_DRAFT147')
  expect(stop(f.el)).not.toBeNull(); f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  observe147(f, 'explicit_resume_snapshot503_control')
})

it('health: same-scope repeated detail503 retains a once-delivered OOB before any successful history', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, autoSend: false })
  f.notify(notification147); await tick(); expect(f.el.textContent).toContain(notification147.text)
  f.visible.value = false; await tick(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.requests.filter(row => /\/sessions\/A$/.test(row.url))).toHaveLength(2))
  await tick(); observe147(f, 'oob_repeated_detail503')
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
  expect(f.el.textContent).toContain(notification147.text)
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull()
})

it('positive control: a later healthy durable detail restores the exact OOB once without execution', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, autoSend: false })
  f.notify(notification147); await tick(); expect(f.el.textContent).toContain(notification147.text)
  f.visible.value = false; await tick(); f.saveNotification(savedNotification147); f.historyAvailable(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.querySelector('.msg.error')).toBeNull())
  expect((f.el.textContent ?? '').split(notification147.text)).toHaveLength(2)
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
  observe147(f, 'oob_later_durable_detail_control')
})

it('scope control: a different Session initial failure does not adopt the preceding OOB', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, autoSend: false })
  f.notify(notification147); await tick(); expect(f.el.textContent).toContain(notification147.text)
  f.sessions.selectSession('B'); await tick()
  await vi.waitFor(() => expect(f.requests.some(row => /\/sessions\/B$/.test(row.url))).toBe(true))
  expect(f.el.textContent).not.toContain(notification147.text)
  expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败')
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
  observe147(f, 'oob_other_scope_control')
})


async function receivedFixture148() {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, snapshotEvents: [partial147] })
  f.emitEvent('delayed-rid', partial147, 1); await tick()
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  await draft147(f.el)
  return f
}
async function returnToView148(f: Awaited<ReturnType<typeof fixture>>) {
  f.visible.value = false; await tick(); f.historyAvailable(); f.visible.value = true; await tick()
}
function preservesReceived148(f: Awaited<ReturnType<typeof fixture>>, bubble: Element | null) {
  expect(f.el.textContent).toContain('ALREADY_RECEIVED_BODY147')
  expect(f.el.querySelector('.msg.agent')).toBe(bubble)
  expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('UNSENT_DRAFT147')
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  expect(f.requests.filter(row => row.url.includes('/events?'))).toHaveLength(0)
}

it('a different snapshot Run cannot replace the received same-scope body or attach a foreign Run', async () => {
  const f = await receivedFixture148(), bubble = f.el.querySelector('.msg.agent')
  f.mismatchSnapshot(); await returnToView148(f)
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('运行观察身份不匹配'))
  preservesReceived148(f, bubble)
})

it.each(['COMPLETED', 'FAILED'] as const)('a %s snapshot followed by durable detail503 keeps the received objects and draft', async status => {
  const f = await receivedFixture148(), bubble = f.el.querySelector('.msg.agent')
  f.terminalSnapshotThenFailDetail(status); await returnToView148(f)
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('retained history unavailable142'))
  preservesReceived148(f, bubble)
  // A complete same-RID Host terminal watermark retires controls even when the
  // separate durable projection is unavailable; it never retries execution.
  expect(stop(f.el)).toBeNull()
})

it('an incomplete journal cursor does not commit older stored history over received body', async () => {
  const f = await receivedFixture148(), bubble = f.el.querySelector('.msg.agent')
  f.malformedSnapshot(); await returnToView148(f)
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('Unread run snapshot cursor'))
  preservesReceived148(f, bubble)
})

it('the same actual OOB object survives repeated failed same-scope GET epochs without execution or cancellation', async () => {
  const f = await fixture({ initialHistoryFailure: true, autoSend: false })
  f.notify(notification147); await tick()
  const bubble = f.el.querySelector('.msg.agent')
  expect(bubble?.textContent).toContain(notification147.text)
  await draft147(f.el)
  for (let index = 0; index < 2; index++) {
    f.visible.value = false; await tick(); f.visible.value = true; await tick()
    await vi.waitFor(() => expect(f.requests.filter(row => /\/sessions\/A$/.test(row.url))).toHaveLength(index + 2))
    expect(f.el.querySelector('.msg.agent')).toBe(bubble)
    expect((f.el.textContent ?? '').split(notification147.text)).toHaveLength(2)
    expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull()
    expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('UNSENT_DRAFT147')
  }
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
  expect(f.cancelCount).toBe(0)
})

it('a displayed OOB cannot regain retention ownership after Session A to B to A', async () => {
  const f = await fixture({ initialHistoryFailure: true, autoSend: false })
  f.notify(notification147); await tick(); expect(f.el.textContent).toContain(notification147.text)
  for (const session of ['B', 'A']) {
    f.sessions.selectSession(session); await tick()
    await vi.waitFor(() => expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
    expect(f.el.textContent).not.toContain(notification147.text)
    expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  }
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
})

it('a different App with the same Session id cannot retain the preceding actual OOB object', async () => {
  const f = await fixture({ initialHistoryFailure: true, autoSend: false })
  f.notify(notification147); await tick(); expect(f.el.textContent).toContain(notification147.text)
  f.agents.selectAgent('Other'); await tick()
  await vi.waitFor(() => expect(f.requests.some(row => row.url === '/apps/Other/users/default/sessions/A')).toBe(true))
  await vi.waitFor(() => expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
  expect(f.el.textContent).not.toContain(notification147.text)
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
})

it('a delayed snapshot response cannot project the departed Session body into the new Session', async () => {
  const f = await receivedFixture148()
  f.holdSnapshot(); await returnToView148(f)
  await vi.waitFor(() => expect(f.snapshotPending).toBe(true))
  f.failHistory(); f.sessions.selectSession('B'); await tick()
  await vi.waitFor(() => expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
  f.releaseSnapshot(); await tick()
  expect(f.el.textContent).not.toContain('ALREADY_RECEIVED_BODY147')
  expect(f.el.textContent).not.toContain('explicit synthetic request')
  expect(f.requests.filter(row => row.url.includes('/events?'))).toHaveLength(0)
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
})


it('an empty exact-Run Resume with snapshot503 does not project a newly available saved body before the required snapshot', async () => {
  const f = await fixture({ initialRun148: true, emptyHistory148: true, snapshotEvents: [], autoSend: false })
  await vi.waitFor(() => expect(f.requests.filter(row => row.url.includes('/events?'))).toHaveLength(1))
  expect(f.el.textContent).not.toContain('EMPTY_RESUME_NEW_SAVED148')
  f.disconnect('delayed-rid')
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  await draft147(f.el)
  f.saveHistory([{ id: 'empty-resume-saved148', author: 'Owner', invocation_id: 'previous148', timestamp: 1,
    content: { role: 'model', parts: [{ text: 'EMPTY_RESUME_NEW_SAVED148' }] } }])
  f.metadataAvailable(); f.historyAvailable(); f.failSnapshot()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click(); await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('snapshot unavailable147'))
  expect(f.el.textContent).not.toContain('EMPTY_RESUME_NEW_SAVED148')
  expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('UNSENT_DRAFT147')
  expect(f.requests.filter(row => row.url.includes('/events?'))).toHaveLength(1)
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
  expect(f.cancelCount).toBe(0)
  expect(stop(f.el)).not.toBeNull()
})
