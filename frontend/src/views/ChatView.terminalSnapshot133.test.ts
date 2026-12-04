/** @vitest-environment jsdom */
// Release133 regressions retain all seven final release132 review assertions.
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import type { AgentEvent, SessionRun } from '@/types'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const tick = async () => { await nextTick(); await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() }
const partial: AgentEvent = { id: 'owner-partial', author: 'Owner', invocation_id: 'inv-A', partial: true,
  timestamp: 1, content: { role: 'model', parts: [{ text: 'PRESERVED_OWNER_PARTIAL_132' }] } }
const failure: AgentEvent = { id: 'host-error', author: 'Owner', invocation_id: 'inv-A', timestamp: 2,
  error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'TERMINAL_HOST_ERROR_132' }
const final: AgentEvent = { id: 'owner-final', author: 'Owner', invocation_id: 'inv-A', timestamp: 2,
  content: { role: 'model', parts: [{ text: 'DURABLE_FINAL_132' }] } }
const baseRun: SessionRun = { run_id: 'original-rid', session_app: 'Owner', session_user: 'default', session_id: 'A',
  invocation_id: 'inv-A', source_channel: 'web', owner_instance_id: 'closed-fixture', status: 'RUNNING',
  started_at: 1, ended_at: null, last_seq: 1, terminal_seq: null, canonical_event_id: null,
  finalized_at: null, error_code: null, functional_status: 'UNVERIFIED', functional_error_code: null }

async function fixture() {
  const local = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => local.get(key) ?? null, setItem: (key: string, value: string) => local.set(key, value),
    removeItem: (key: string) => local.delete(key),
  } })
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'A', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: 'closed terminal-race fixture', created_at: 1, last_update_time: 2 }
  let metadataOutage = false, explicitRecovery = false, terminalSeen = false, failDetailAfterTerminal = false
  let terminalRun: SessionRun | undefined
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let releaseSnapshot: ((response: Response) => void) | undefined
  const requests: Array<{ url: string; method: string }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if (method !== 'GET') throw new Error('This audit fixture allows GET only')
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(metadataOutage ? json({}, 503) : json(terminalSeen ? null : baseRun))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(metadataOutage ? json({}, 503) : json([terminalRun ?? baseRun]))
    if (url.endsWith('/sessions/A')) return Promise.resolve(terminalSeen && failDetailAfterTerminal ? json({}, 503)
      : json({ ...session, state: {}, events: terminalSeen ? [terminalRun?.status === 'FAILED' ? failure : final] : [] }))
    if (url.includes('/snapshot?')) {
      if (explicitRecovery) return new Promise<Response>(resolve => { releaseSnapshot = resolve })
      return Promise.resolve(json({ run: baseRun, through_seq: 1, next_after_seq: null, events: [{ seq: 1, event: partial }] }))
    }
    if (url.includes('/events?after_seq=1')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(c) {
      controller = c
      init?.signal?.addEventListener('abort', () => { try { c.error(new DOMException('Aborted', 'AbortError')) } catch {} }, { once: true })
    } }), { headers: { 'X-SoulBot-Run-Id': baseRun.run_id } }))
    throw new Error('Unexpected closed request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  document.body.append(el); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.textContent).toContain('PRESERVED_OWNER_PARTIAL_132'))
  await vi.waitFor(() => expect(el.querySelector('[data-testid="btn-stop"]')).not.toBeNull())
  metadataOutage = true; controller.error(new TypeError('synthetic observer break'))
  await vi.waitFor(() => expect(el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  return { el, requests,
    async recover() {
      metadataOutage = false; explicitRecovery = true
      el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click()
      await vi.waitFor(() => expect(releaseSnapshot).toBeTypeOf('function'))
    },
    finishSnapshot(status: SessionRun['status'], detailFails = false) {
      terminalSeen = !['STARTING', 'RUNNING'].includes(status); failDetailAfterTerminal = detailFails
      const events = status === 'FAILED' ? [partial, failure] : terminalSeen ? [partial, final] : [partial]
      const run: SessionRun = { ...baseRun, status, last_seq: events.length,
        ...(terminalSeen ? { ended_at: 2, finalized_at: 2, terminal_seq: events.length,
          canonical_event_id: status === 'FAILED' ? failure.id : final.id,
          error_code: status === 'FAILED' ? 'ACP_PROMPT_INTERRUPTED' : null,
          functional_status: status === 'FAILED' ? 'WAITING_USER' : 'PASS' } : {}) }
      if (terminalSeen) terminalRun = run
      releaseSnapshot!(json({ run, through_seq: events.length, next_after_seq: null,
        events: events.map((event, index) => ({ seq: index + 1, event })) }))
      return run
    },
  }
}

async function state(f: Awaited<ReturnType<typeof fixture>>) {
  await tick(); await tick()
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'next human request'; input.dispatchEvent(new Event('input', { bubbles: true })); await tick()
  const observed = { stopVisible: !!f.el.querySelector('[data-testid="btn-stop"]'),
    sendDisabled: f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled,
    unknownVisible: !!f.el.querySelector('[data-testid="run-observation-unknown"]'),
    historyError: f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent ?? null,
    status: f.el.querySelector('[data-testid="status-bar"]')?.textContent,
    eventsGETs: f.requests.filter(row => row.url.includes('/events?')).length,
    executionPOSTs: f.requests.filter(row => row.method !== 'GET').length }
  console.log('REVIEW132_TERMINAL_WINDOW', JSON.stringify(observed))
  expect(observed.executionPOSTs).toBe(0)
  return observed
}

it('control: recovered RUNNING snapshot keeps Stop and disables Send', async () => {
  const f = await fixture(); await f.recover(); f.finishSnapshot('RUNNING')
  await vi.waitFor(() => expect(f.requests.filter(row => row.url.includes('/events?'))).toHaveLength(2))
  const observed = await state(f)
  expect(observed.stopVisible).toBe(true); expect(observed.sendDisabled).toBe(true)
})

it('control: recovered COMPLETED snapshot and healthy history retire Stop', async () => {
  const f = await fixture(); await f.recover(); f.finishSnapshot('COMPLETED')
  await vi.waitFor(() => expect(f.el.textContent).toContain('DURABLE_FINAL_132'))
  const observed = await state(f)
  expect(observed.stopVisible).toBe(false); expect(observed.sendDisabled).toBe(false)
})

it('canary: complete same-RID FAILED snapshot must retire original unknown control after journal restore', async () => {
  const f = await fixture(); await f.recover(); const terminal = f.finishSnapshot('FAILED')
  await vi.waitFor(() => expect(f.el.textContent).toContain('TERMINAL_HOST_ERROR_132'))
  expect(terminal.last_seq).toBe(terminal.terminal_seq)
  expect(f.el.textContent).toContain('PRESERVED_OWNER_PARTIAL_132')
  const observed = await state(f)
  expect(observed.stopVisible).toBe(false); expect(observed.sendDisabled).toBe(false)
})

it('canary: complete same-RID COMPLETED snapshot must retire control even when later fixed history GET fails', async () => {
  const f = await fixture(); await f.recover(); f.finishSnapshot('COMPLETED', true)
  await vi.waitFor(() => expect((f.el.querySelector('[data-testid="history-refresh-error"]') ?? f.el.querySelector('.msg.error'))?.textContent).toContain('503'))
  const observed = await state(f)
  expect(observed.stopVisible).toBe(false); expect(observed.sendDisabled).toBe(false)
  expect(observed.unknownVisible).toBe(false)
  expect(observed.historyError).toContain('503')
  expect(f.el.textContent).toContain('PRESERVED_OWNER_PARTIAL_132')
})

it('retires a complete FAILED snapshot even when its later saved detail fails, preserving received text', async () => {
  const f = await fixture(); await f.recover(); f.finishSnapshot('FAILED', true)
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
  const observed = await state(f)
  expect(observed.stopVisible).toBe(false)
  expect(observed.sendDisabled).toBe(false)
  expect(observed.unknownVisible).toBe(false)
  expect(f.el.textContent).toContain('PRESERVED_OWNER_PARTIAL_132')
  expect(observed.eventsGETs).toBe(1)
})
