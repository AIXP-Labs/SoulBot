/** @vitest-environment jsdom */
import { createApp, defineComponent, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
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

async function fixture(options: { knownHeader?: boolean; cancelStatus?: number; networkFailure?: boolean; deferredCancel?: boolean; snapshotEvents?: AgentEvent[] } = {}) {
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
  let cancelCount = 0, executionCount = 0, failDetail = false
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
  await send()
  if (!options.knownHeader) await vi.waitFor(() => expect(releaseHeader).toBeTypeOf('function'))
  return { el, requests, sessions, visible, running, send,
    failHistory() { failDetail = true },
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

const event142 = (id: string, author: string, text: string, partial = true, extra: Partial<AgentEvent> = {}): AgentEvent => ({ id, author,
  invocation_id: 'inv-A', partial, timestamp: 2, content: { role: 'model', parts: [{ text }] }, ...extra })
const agentRows142 = (el: HTMLElement) => [...el.querySelectorAll('.msg.agent')].map(row => ({ body: row.textContent, streaming: row.classList.contains('streaming') }))

it.each([200, 503])('notification retire shifts multiple replies and exact local Stop finishes all original objects (%s)', async status => {
  const f = await fixture({ knownHeader: true, deferredCancel: true })
  f.emitEvent('delayed-rid', event142('p-owner', 'Owner', 'OWNER142'), 1); await tick()
  f.notify({ event_id: 'owner142', agent: 'Owner', text: 'OOB_OWNER142', trigger_type: 'engine', timestamp: 2 })
  f.emitEvent('delayed-rid', event142('p-child', 'Child', 'CHILD142'), 2); await tick()
  f.notify({ event_id: 'child142', agent: 'Child', text: 'OOB_CHILD142', trigger_type: 'engine', timestamp: 2 })
  f.emitEvent('delayed-rid', event142('p-parallel', 'Owner', 'PARALLEL142', true, { branch: 'parallel.child' }), 3); await tick()
  f.emitEvent('delayed-rid', event142('owner142', 'Owner', 'OWNER142', false), 4); await tick()
  f.emitEvent('delayed-rid', event142('child142', 'Child', 'CHILD142', false), 5); await tick()
  expect(f.el.textContent).not.toContain('OOB_OWNER142'); expect(f.el.textContent).not.toContain('OOB_CHILD142')
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(3)
  await f.press(); f.reply(status)
  await vi.waitFor(() => expect(stop(f.el)).toBeNull())
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(0)
  expect(agentRows142(f.el).map(row => row.body)).toEqual([expect.stringContaining('OWNER142'), expect.stringContaining('CHILD142'), expect.stringContaining('PARALLEL142')])
  await f.send('new explicit same-session turn')
  f.emitEvent('new-A-2', event142('new142', 'Owner', 'NEW_TURN142'), 1); await tick()
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  expect(agentRows142(f.el).filter(row => row.streaming)[0]?.body).toContain('NEW_TURN142')
  expect(f.cancelCount).toBe(1)
  console.log('REVIEW142_SHIFT_LOCAL', JSON.stringify({ status, rows: agentRows142(f.el), cancels: f.cancelCount }))
})

it.each([{ knownHeader: false, status: 200 }, { knownHeader: false, status: 503 }, { knownHeader: true, status: 200 }, { knownHeader: true, status: 503 }])(
  'restored multi-reply shared publication survives old Stop and closes on current Stop ($knownHeader/$status)', async ({ knownHeader, status }) => {
    const snapshotEvents = [event142('owner-partial142', 'Owner', 'OWNER_BATCH142'), event142('child-partial142', 'Child', 'CHILD_BATCH142'),
      event142('publication142', 'Owner', 'PUBLICATION142', false, { host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'inv-A', target_event_id: 'owner-partial142' } })]
    const f = await fixture({ knownHeader, deferredCancel: true, snapshotEvents })
    await f.press(); if (!knownHeader) await f.header()
    f.sessions.selectSession('B'); await tick(); f.sessions.selectSession('A'); await tick()
    await vi.waitFor(() => expect(f.el.textContent).toContain('PUBLICATION142'))
    expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(2)
    f.notify({ event_id: 'child-final142', agent: 'Child', text: 'OOB_CHILD_BATCH142', trigger_type: 'engine', timestamp: 2 })
    f.emitEvent('delayed-rid', event142('child-final142', 'Child', 'CHILD_BATCH142', false), 4); await tick()
    expect(f.el.textContent).not.toContain('OOB_CHILD_BATCH142')
    f.reply(status); await tick(); await tick()
    f.emitEvent('delayed-rid', event142('owner-later142', 'Owner', '_LATER_OWNER142'), 5); await tick()
    expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(2)
    expect(f.el.textContent).toContain('_LATER_OWNER142')
    expect(notice(f.el)).toBe('')
    expect(stop(f.el)?.disabled).toBe(false)
    await f.press()
    await vi.waitFor(() => expect(stop(f.el)).toBeNull())
    expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(0)
    expect(agentRows142(f.el).map(row => row.body?.replace(/\s/g, ''))).toEqual([expect.stringContaining('OWNER_BATCH142PUBLICATION142_LATER_OWNER142'), expect.stringContaining('CHILD_BATCH142')])
    expect(f.cancelCount).toBe(2); f.assertOnlyOriginalExecution()
    console.log('REVIEW142_BATCH_SHARED', JSON.stringify({ knownHeader, status, rows: agentRows142(f.el), cancels: f.cancelCount }))
  })

it.each([200, 503])('Host terminal permits new Send before old known-header Stop receipt without late render takeover (%s)', async status => {
  const f = await fixture({ knownHeader: true, deferredCancel: true })
  f.emit('delayed-rid'); await tick(); await f.press(); f.complete('delayed-rid')
  await vi.waitFor(() => expect(stop(f.el)).toBeNull())
  await f.send('fresh A turn after exact terminal')
  f.emitEvent('new-A-2', event142('new-before-ack142', 'Owner', 'SUCCESSOR_BEFORE_ACK142'), 1); await tick()
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  f.reply(status); await tick(); await tick()
  f.emitEvent('new-A-2', event142('new-after-ack142', 'Owner', '_SUCCESSOR_AFTER_ACK142'), 2); await tick()
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  expect(agentRows142(f.el).filter(row => row.streaming)[0]?.body).toContain('SUCCESSOR_BEFORE_ACK142_SUCCESSOR_AFTER_ACK142')
  expect(stop(f.el)?.disabled).toBe(false); expect(notice(f.el)).toBe(''); expect(retry(f.el)).toBeNull()
  expect(f.cancelCount).toBe(1); expect(f.requests.filter(row => row.url === '/run_sse')).toHaveLength(2)
  console.log('REVIEW142_TERMINAL_NEW_SEND', JSON.stringify({ status, rows: agentRows142(f.el), cancels: f.cancelCount }))
})

it('retained original bubble finishes after KeepAlive detach even when reactivation history fails', async () => {
  const f = await fixture({ knownHeader: true })
  f.emitEvent('delayed-rid', event142('retained-before-detach142', 'Owner', 'RETAINED_ORIGINAL142'), 1); await tick()
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  f.visible.value = false; await tick(); await tick()
  f.failHistory(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'unsent retained draft142'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  const observed = { rows: agentRows142(f.el), stop: !!stop(f.el), sendDisabled: f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled,
    busy: !!f.el.querySelector('.status-bar.streaming'), clock: f.el.querySelector('.msg.agent .msg-time')?.textContent, draft: input.value,
    historyError: f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent, executions: f.requests.filter(row => row.url === '/run_sse').length,
    cancels: f.cancelCount, clockAfter: '' }
  if (observed.rows.some(row => row.streaming)) {
    const now = Date.now(); vi.spyOn(Date, 'now').mockReturnValue(now + 5000)
    await vi.waitFor(() => expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).not.toBe(observed.clock), { timeout: 1500 })
    observed.clockAfter = f.el.querySelector('.msg.agent .msg-time')?.textContent ?? ''
    vi.restoreAllMocks()
  }
  console.log('REVIEW142_KEEPALIVE_FAILED_HISTORY', JSON.stringify(observed))
  expect(f.el.textContent).toContain('RETAINED_ORIGINAL142')
  expect(observed).toMatchObject({ stop: false, sendDisabled: false, busy: false, draft: 'unsent retained draft142', executions: 1, cancels: 0 })
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
  expect(observed.clock).not.toContain('in progress')
  const endedClock = f.el.querySelector('.msg.agent .msg-time')?.textContent
  const now = Date.now(); vi.spyOn(Date, 'now').mockReturnValue(now + 5000)
  await new Promise(resolve => setTimeout(resolve, 1100))
  expect(f.el.querySelector('.msg.agent .msg-time')?.textContent).toBe(endedClock)
  expect(f.el.querySelector('.msg.agent.streaming')).toBeNull()
})

it('control: successful KeepAlive reactivation replaces the detached bubble and observes the exact current Run', async () => {
  const f = await fixture({ knownHeader: true })
  f.emitEvent('delayed-rid', event142('healthy-before-detach142', 'Owner', 'PREVIOUS_OBSERVER142'), 1); await tick()
  f.visible.value = false; await tick(); await tick(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('CURRENT_LIVE_PARTIAL_A'))
  expect(f.el.textContent).not.toContain('PREVIOUS_OBSERVER142')
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  expect(f.el.querySelector('.status-bar.streaming')).not.toBeNull()
  expect(stop(f.el)?.disabled).toBe(false)
  expect(f.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(f.requests.filter(row => row.url.includes('/events?')).map(row => row.url)).toEqual(['/apps/Owner/users/default/sessions/A/runs/delayed-rid/events?after_seq=1'])
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
  console.log('REVIEW142_KEEPALIVE_HEALTHY_CONTROL', JSON.stringify({ rows: agentRows142(f.el), stopEnabled: stop(f.el)?.disabled === false, executions: 1, cancels: 0 }))
})

it('KeepAlive detach finishes original replies after notification index shifts and preserves a new Send', async () => {
  const f = await fixture({ knownHeader: true })
  f.emitEvent('delayed-rid', event142('shift-owner', 'Owner', 'OWNER_RETAINED142'), 1); await tick()
  f.notify({ event_id: 'retire-owner142', agent: 'Owner', text: 'OOB_RETIRED142', trigger_type: 'engine', timestamp: 2 })
  f.emitEvent('delayed-rid', event142('shift-child', 'Child', 'CHILD_RETAINED142'), 2); await tick()
  f.emitEvent('delayed-rid', event142('shift-parallel', 'Owner', 'PARALLEL_RETAINED142', true, { branch: 'parallel.child' }), 3); await tick()
  f.emitEvent('delayed-rid', event142('retire-owner142', 'Owner', 'OWNER_RETAINED142', false), 4); await tick()
  expect(f.el.textContent).not.toContain('OOB_RETIRED142')
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(3)
  f.visible.value = false; await tick(); f.failHistory(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(0)
  expect(agentRows142(f.el).map(row => row.body)).toEqual([expect.stringContaining('OWNER_RETAINED142'), expect.stringContaining('CHILD_RETAINED142'), expect.stringContaining('PARALLEL_RETAINED142')])
  expect(f.el.textContent).not.toContain('in progress')
  await f.send('explicit successor after failed history')
  f.emitEvent('new-A-2', event142('successor-after-detach142', 'Owner', 'SUCCESSOR_AFTER_DETACH142'), 1); await tick()
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
  expect(agentRows142(f.el).filter(row => row.streaming)[0]?.body).toContain('SUCCESSOR_AFTER_DETACH142')
  expect(stop(f.el)?.disabled).toBe(false)
  expect(f.requests.filter(row => row.url === '/run_sse')).toHaveLength(2); expect(f.cancelCount).toBe(0)
})

it('a recovered batch with shared publication finishes on its own KeepAlive detach and failed history', async () => {
  const snapshotEvents = [event142('batch-owner142', 'Owner', 'OWNER_BATCH_RETAINED142'), event142('batch-child142', 'Child', 'CHILD_BATCH_RETAINED142'),
    event142('batch-publication142', 'Owner', 'SHARED_PUBLICATION_RETAINED142', false, { host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'inv-A', target_event_id: 'batch-owner142' } })]
  const f = await fixture({ knownHeader: true, snapshotEvents })
  f.emitEvent('delayed-rid', event142('before-restore142', 'Owner', 'PREVIOUS_OBSERVER142'), 1); await tick()
  f.visible.value = false; await tick(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('SHARED_PUBLICATION_RETAINED142'))
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(2)
  expect(f.el.textContent).not.toContain('PREVIOUS_OBSERVER142')
  f.visible.value = false; await tick(); f.failHistory(); f.visible.value = true; await tick()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
  expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(0)
  expect(agentRows142(f.el).map(row => row.body?.replace(/\s/g, ''))).toEqual([expect.stringContaining('OWNER_BATCH_RETAINED142SHARED_PUBLICATION_RETAINED142'), expect.stringContaining('CHILD_BATCH_RETAINED142')])
  expect(f.el.textContent).not.toContain('in progress')
  expect(stop(f.el)).toBeNull(); expect(f.el.querySelector('.status-bar.streaming')).toBeNull()
  f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(0)
})

it.each([{ knownHeader: false, status: 200 }, { knownHeader: false, status: 503 }, { knownHeader: true, status: 200 }, { knownHeader: true, status: 503 }])(
  'KeepAlive replacement owns the same RID after old Stop settles ($knownHeader/$status)', async ({ knownHeader, status }) => {
    const f = await fixture({ knownHeader, deferredCancel: true })
    await f.press(); if (!knownHeader) await f.header()
    f.visible.value = false; await tick(); f.visible.value = true; await tick()
    await vi.waitFor(() => expect(f.el.textContent).toContain('CURRENT_LIVE_PARTIAL_A'))
    expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
    f.reply(status); await tick(); await tick()
    f.emit('delayed-rid'); await tick()
    expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(1)
    expect(f.el.querySelector('.status-bar.streaming')).not.toBeNull()
    expect(f.el.textContent).toContain('CURRENT_LIVE_PARTIAL_A_LATER_STILL_LIVE')
    expect(stop(f.el)?.disabled).toBe(false); expect(notice(f.el)).toBe(''); expect(retry(f.el)).toBeNull()
    await f.press()
    await vi.waitFor(() => expect(stop(f.el)).toBeNull())
    expect(f.el.querySelectorAll('.msg.agent.streaming')).toHaveLength(0)
    f.assertOnlyOriginalExecution(); expect(f.cancelCount).toBe(2)
  })


