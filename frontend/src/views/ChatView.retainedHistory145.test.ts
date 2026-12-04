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

async function fixture(options: { knownHeader?: boolean; cancelStatus?: number; networkFailure?: boolean; deferredCancel?: boolean; snapshotEvents?: AgentEvent[]; initialHistoryFailure?: boolean; autoSend?: boolean } = {}) {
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
  let metadataFailure144 = false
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
    if (/\/sessions\/[AB]$/.test(url)) return Promise.resolve(failDetail ? json({ detail: 'retained history unavailable142' }, 503) : json({ ...session(id), state: {}, events: running.has(id) ? [{ id: 'saved-user-' + id, author: 'user', invocation_id: 'inv-' + id, content: { role: 'user', parts: [{ text: 'ORIGINAL_USER_' + id }] }, timestamp: 1 }, ...(terminalRuns.has(running.get(id)!) ? [{ id: 'durable-final-' + id, author: 'Owner', invocation_id: 'inv-' + id, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_' + id + '_LATER_STILL_LIVE_CANONICAL_DONE' }] }, timestamp: 4 }] : [])] : [] }))
    if (url.includes('/snapshot?')) { const events = options.snapshotEvents ?? [{ id: 'partial-' + id, author: 'Owner', invocation_id: 'inv-' + id, partial: true, timestamp: 2, content: { role: 'model', parts: [{ text: 'CURRENT_LIVE_PARTIAL_' + id }] } }]; return Promise.resolve(json({ run: run(id, running.get(id)!), through_seq: events.length, next_after_seq: null, events: events.map((event, i) => ({ seq: i + 1, event })) })) }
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


it.each([false, true])('same-scope KeepAlive detail503 retains live body after initial history failure=%s', async initialHistoryFailure => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure })
  f.emitEvent('delayed-rid', { id: 'retained144', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'RETAINED_LIVE_AFTER_INITIAL_FAILURE144' }] } }, 1)
  await tick()
  expect(f.el.textContent).toContain('RETAINED_LIVE_AFTER_INITIAL_FAILURE144')
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  f.visible.value = false; await tick(); f.failHistory(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('503'))
  console.log('REVIEW144_INITIAL_HISTORY', JSON.stringify({initialHistoryFailure, rows:[...f.el.querySelectorAll('.msg')].map(x=>({body:x.textContent,streaming:x.classList.contains('streaming')})), historyNotice:f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent, requests:f.requests}))
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
  expect(f.el.textContent).toContain('RETAINED_LIVE_AFTER_INITIAL_FAILURE144')
  expect(f.el.textContent).toContain('explicit synthetic request')
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull()
})

it('control: a healthy later history/snapshot can recover the original same-Run journal body without execution replay', async () => {
  const event: AgentEvent = { id: 'recoverable144', author: 'Owner', invocation_id: 'inv-A', partial: true,
    timestamp: 2, content: { role: 'model', parts: [{ text: 'RECOVERABLE_ORIGINAL144' }] } }
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, snapshotEvents: [event] })
  f.emitEvent('delayed-rid', event, 1); await tick()
  expect(f.el.textContent).toContain('RECOVERABLE_ORIGINAL144')
  f.visible.value = false; await tick(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('历史记录加载失败'))
  f.visible.value = false; await tick(); f.historyAvailable(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('RECOVERABLE_ORIGINAL144'))
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  expect(f.el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')?.disabled).toBe(false)
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  console.log('REVIEW144_RECOVERY_CONTROL', JSON.stringify({rows:[...f.el.querySelectorAll('.msg')].map(x=>({body:x.textContent,streaming:x.classList.contains('streaming')})), requests:f.requests}))
})

it('control: failing the first history for a different Session does not retain the preceding live body', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true })
  f.emitEvent('delayed-rid', { id: 'only-A144', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'A_SCOPE_ONLY144' }] } }, 1); await tick()
  expect(f.el.textContent).toContain('A_SCOPE_ONLY144')
  f.sessions.selectSession('B'); await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('历史记录加载失败'))
  expect(f.el.textContent).not.toContain('A_SCOPE_ONLY144')
  expect(f.el.textContent).not.toContain('explicit synthetic request')
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  console.log('REVIEW144_DIFFERENT_SCOPE_CONTROL', JSON.stringify({rows:[...f.el.querySelectorAll('.msg')].map(x=>x.textContent), requests:f.requests}))
})

it.each([false, true])('explicit same-Run Resume detail503 retains live body after initial history failure=%s', async initialHistoryFailure => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure })
  f.emitEvent('delayed-rid', { id: 'resume144', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'RETAINED_EXPLICIT_RESUME144' }] } }, 1); await tick()
  f.disconnect('delayed-rid')
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(f.el.textContent).toContain('RETAINED_EXPLICIT_RESUME144')
  f.failHistory(); f.metadataAvailable()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click(); await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('retained history unavailable142'))
  console.log('REVIEW144_EXPLICIT_RESUME', JSON.stringify({initialHistoryFailure, rows:[...f.el.querySelectorAll('.msg')].map(x=>({body:x.textContent,streaming:x.classList.contains('streaming')})), stop:!!stop(f.el), unknown:!!f.el.querySelector('[data-testid="run-observation-unknown"]'), requests:f.requests}))
  expect(stop(f.el)).not.toBeNull()
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  expect(f.requests.filter(row=>row.url.includes('/snapshot?'))).toHaveLength(0)
  expect(f.el.textContent).toContain('RETAINED_EXPLICIT_RESUME144')
  expect(f.el.textContent).toContain('explicit synthetic request')
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull()
})



async function draft145(el: HTMLElement, text: string) {
  const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = text; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
}

it('an initial error row alone never becomes successful retained history on repeated same-scope failures', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true, autoSend: false })
  await draft145(f.el, 'DRAFT_WITH_INITIAL_ERROR145')
  for (let attempt = 0; attempt < 2; attempt++) {
    f.visible.value = false; await tick(); f.visible.value = true; await tick()
    await vi.waitFor(() => expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
    expect(f.el.querySelectorAll('.msg.error')).toHaveLength(1)
    expect(f.el.querySelector('.msg.user')).toBeNull()
    expect(f.el.querySelector('.msg.agent')).toBeNull()
    expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
    expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('DRAFT_WITH_INITIAL_ERROR145')
  }
  expect(f.requests.filter(row => row.method === 'POST')).toHaveLength(0)
})

it('an explicit user message is retained even before the first response body arrives', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true })
  expect(f.el.querySelector('.msg.user')?.textContent).toContain('explicit synthetic request')
  await draft145(f.el, 'USER_ONLY_DRAFT145')
  f.visible.value = false; await tick(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
  expect(f.el.querySelector('.msg.user')?.textContent).toContain('explicit synthetic request')
  expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('USER_ONLY_DRAFT145')
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
})

it('repeated failed KeepAlive refreshes keep the received bubble, local ending and draft', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true })
  f.emitEvent('delayed-rid', { id: 'repeat145', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'REPEATED_RECEIVED_BODY145' }] } }, 1); await tick()
  const bubble = f.el.querySelector('.msg.agent')!
  const user = f.el.querySelector('.msg.user')!
  await draft145(f.el, 'UNSENT_DRAFT145')
  let ended = ''
  for (let attempt = 0; attempt < 2; attempt++) {
    f.visible.value = false; await tick(); f.visible.value = true; await tick()
    await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
    expect(f.el.querySelector('.msg.agent')).toBe(bubble)
    expect(f.el.querySelector('.msg.user')).toBe(user)
    expect(bubble.textContent).toContain('REPEATED_RECEIVED_BODY145')
    expect(bubble.classList.contains('streaming')).toBe(false)
    if (attempt === 0) ended = bubble.textContent ?? ''
    else expect(bubble.textContent).toBe(ended)
    expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('UNSENT_DRAFT145')
  }
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
})

it('failed explicit Resume retains the body and draft while Stop and Retry target only the original RID', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true })
  f.emitEvent('delayed-rid', { id: 'stop145', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'EXACT_RID_RETAINED_BODY145' }] } }, 1); await tick()
  await draft145(f.el, 'EXACT_RID_DRAFT145')
  f.disconnect('delayed-rid')
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.failHistory(); f.metadataAvailable()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click(); await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('retained history unavailable142'))
  expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull()
  expect(f.el.textContent).toContain('EXACT_RID_RETAINED_BODY145')
  expect(f.el.textContent).toContain('explicit synthetic request')
  expect(f.requests.filter(row => row.url.includes('/snapshot?'))).toHaveLength(0)
  await f.press(); await f.failed()
  retry(f.el)!.click()
  await vi.waitFor(() => expect(f.cancelCount).toBe(2))
  expect(f.requests.filter(row => row.url.endsWith('/cancel'))).toEqual([
    { url: '/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel', method: 'POST' },
    { url: '/apps/Owner/users/default/sessions/A/runs/delayed-rid/cancel', method: 'POST' },
  ])
  expect(f.el.textContent).toContain('EXACT_RID_RETAINED_BODY145')
  expect(f.el.querySelector<HTMLTextAreaElement>('.chat-input')!.value).toBe('EXACT_RID_DRAFT145')
  f.assertOnlyOriginalExecution()
})

it('a Session ABA cannot restore the discarded original objects as retained history', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true })
  f.emitEvent('delayed-rid', { id: 'aba145', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'DISCARDED_A_BODY145' }] } }, 1); await tick()
  for (const session of ['B', 'A']) {
    f.sessions.selectSession(session); await tick()
    await vi.waitFor(() => expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
    expect(f.el.textContent).not.toContain('DISCARDED_A_BODY145')
    expect(f.el.textContent).not.toContain('explicit synthetic request')
    expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
    expect(f.el.querySelector('.msg.agent')).toBeNull()
  }
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
})

it('a different App with the same Session id cannot claim the preceding received objects', async () => {
  const f = await fixture({ knownHeader: true, initialHistoryFailure: true })
  f.emitEvent('delayed-rid', { id: 'app145', author: 'Owner', invocation_id: 'inv-A', partial: true, timestamp: 2,
    content: { role: 'model', parts: [{ text: 'OWNER_APP_ONLY145' }] } }, 1); await tick()
  f.agents.selectAgent('Other'); await tick()
  await vi.waitFor(() => expect(f.requests.some(row => row.url === '/apps/Other/users/default/sessions/A')).toBe(true))
  await vi.waitFor(() => expect(f.el.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
  expect(f.el.textContent).not.toContain('OWNER_APP_ONLY145')
  expect(f.el.textContent).not.toContain('explicit synthetic request')
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(f.el.querySelector('.msg.agent')).toBeNull()
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
})
