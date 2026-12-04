/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import { useAgentStore } from '@/stores/agent'

const mounted: Array<{ app: ReturnType<typeof createApp>, el: HTMLElement }> = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const tick = async () => { await nextTick(); await new Promise(r => setTimeout(r, 0)); await nextTick() }
function storage() {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} }); vi.stubGlobal('SharedWorker', undefined)
}
const session = { id: 'A', app_name: 'codex_cli', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner', title: 'synthetic', created_at: 1, last_update_time: 2 }
const run = { run_id: 'known-running', invocation_id: 'inv', status: 'RUNNING', started_at: 1, ended_at: null, last_seq: 1, terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null, functional_status: 'UNVERIFIED', functional_error_code: null }

async function fixture(failMetadata: boolean, terminalAfterBreak = false) {
  storage()
  let recoveryLive = false
  let broken = false
  let metadataAvailable = !failMetadata
  let alternateRun = false
  let snapshotFails = false
  let snapshotDeferred = false
  let releaseSnapshot: ((response: Response) => void) | undefined
  let transport!: ReadableStreamDefaultController<Uint8Array>
  const requests: Array<{ url: string, method: string }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if (method === 'POST' && url.endsWith('/cancel')) return Promise.resolve(json({ status: 'CANCELLED' }))
    if (method !== 'GET') throw new Error('No live mutations allowed in this closed fixture')
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(broken && !metadataAvailable ? json({ detail: 'synthetic outage' }, 503) : json(broken && terminalAfterBreak ? null : alternateRun ? { ...run, run_id: 'other-run' } : run))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(broken && !metadataAvailable ? json({ detail: 'synthetic outage' }, 503) : json([{ ...run, ...(alternateRun ? { run_id: 'other-run' } : {}), ...(broken && terminalAfterBreak ? { status: 'COMPLETED', functional_status: 'PASS' } : {}) }]))
    if (url.endsWith('/sessions/A')) return Promise.resolve(json({ ...session, state: {}, events: broken && terminalAfterBreak ? [{ id: 'saved-final', author: 'Owner', invocation_id: 'inv', content: { role: 'model', parts: [{ text: 'SYNTHETIC_TERMINAL_FINAL' }] } }] : [] }))
    if (url.includes('/snapshot?')) {
      const result = () => json({ run, through_seq: 1, next_after_seq: null, events: [{ seq: 1, event: { id: 'partial', author: 'Owner', invocation_id: 'inv', partial: true, content: { role: 'model', parts: [{ text: 'SYNTHETIC_PARTIAL_PRESERVED' }] } } }] })
      if (snapshotFails) return Promise.resolve(json({}, 503))
      if (snapshotDeferred) return new Promise<Response>(resolve => { releaseSnapshot = resolve })
      return Promise.resolve(result())
    }
    if (url.includes('/events?after_seq=1')) {
      if (broken && !recoveryLive) return Promise.resolve(new Response(''))
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(c) {
        transport = c; init?.signal?.addEventListener('abort', () => { try { c.error(new DOMException('Aborted', 'AbortError')) } catch {} }, { once: true })
      } }), { headers: { 'X-SoulBot-Run-Id': 'known-running' } }))
    }
    throw new Error('Unexpected isolated request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  document.body.append(el); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('[data-testid="btn-stop"]')).not.toBeNull())
  await vi.waitFor(() => expect(el.textContent).toContain('SYNTHETIC_PARTIAL_PRESERVED'))
  return { el, requests, sessions: useSessionStore(pinia), agents: useAgentStore(pinia),
    available() { metadataAvailable = true; recoveryLive = true }, alternate() { alternateRun = true }, failSnapshot() { snapshotFails = true },
    deferSnapshot() { snapshotDeferred = true }, get snapshotPending() { return !!releaseSnapshot },
    releaseSnapshot() { releaseSnapshot?.(json({ run, through_seq: 0, next_after_seq: null, events: [] })) },
    disconnect() { broken = true; transport.error(new TypeError('synthetic network disconnect')) } }
}

it('retains a known Run control target and shows unknown after disconnect plus metadata503', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(f.el.textContent).toContain('SYNTHETIC_PARTIAL_PRESERVED')
  expect(f.el.querySelector('[data-testid="btn-stop"]')).not.toBeNull()
  expect(f.el.querySelector('[data-testid="run-observation-unknown"]')?.textContent).toContain('状态未确认')
  expect(f.el.querySelector('[data-testid="btn-resume-observation"]')).not.toBeNull()
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'another human request'; input.dispatchEvent(new Event('input', { bubbles: true })); await tick()
  expect(f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled).toBe(true)
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
  console.log('REGRESSION130_TRANSPORT_METADATA503', JSON.stringify({ stopVisible: true, sendEnabled: false, status: 'unknown', partialPreserved: true, terminalRecordReceived: false, executionPostCount: 0, requests: f.requests }))
})

it('control: healthy RUNNING metadata preserves Stop after bounded observation retries', async () => {
  const f = await fixture(false); f.disconnect()
  await vi.waitFor(() => expect(f.el.textContent).toContain('自动重连已暂停'), { timeout: 4500 })
  expect(f.el.querySelector('[data-testid="btn-stop"]')).not.toBeNull()
  expect(f.requests.filter(r => r.url.includes('/events?'))).toHaveLength(4)
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
  console.log('CANARY129_HEALTHY_RUNNING_CONTROL', JSON.stringify({ stopVisible: true, reconnectGETs: 3, executionPostCount: 0 }))
})

it('control: proven terminal record removes Stop and enables Send after fixed history reconciliation', async () => {
  const f = await fixture(false, true); f.disconnect()
  await vi.waitFor(() => expect(f.el.textContent).toContain('SYNTHETIC_TERMINAL_FINAL'))
  expect(f.el.querySelector('[data-testid="btn-stop"]')).toBeNull()
  expect(f.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'after completed request'; input.dispatchEvent(new Event('input', { bubbles: true })); await tick()
  expect(f.el.querySelector<HTMLButtonElement>('.btn-send')!.disabled).toBe(false)
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
  console.log('CANARY129_TERMINAL_CONTROL', JSON.stringify({ stopVisible: false, sendEnabled: true, terminalRecordReceived: true, executionPostCount: 0, requests: f.requests }))
})

it('invalidates initial mount before any hidden Session creation, then initializes under the next activation', async () => {
  storage()
  let releaseApps!: (response: Response) => void
  const requests: Array<{ url: string, method: string }> = []
  let created = false
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if (url === '/list-apps') return new Promise<Response>(resolve => { releaseApps = resolve })
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1') || url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/A')) return Promise.resolve(json({ ...session, state: {}, events: [] }))
    if (url.split('?')[0]!.endsWith('/sessions') && method === 'POST') { created = true; return Promise.resolve(json({ ...session, id: 'LATE_CREATED' })) }
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json(created ? [{ ...session, id: 'LATE_CREATED' }] : []))
    throw new Error('Unexpected isolated request ' + method + ' ' + url)
  }))
  const visible = ref(true), pinia = createPinia(), el = document.createElement('div')
  const app = createApp({ render: () => h(KeepAlive, null, { default: () => visible.value ? h(ChatView) : h('div', 'away') }) })
  document.body.append(el); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(releaseApps).toBeTypeOf('function'))
  visible.value = false; await tick(); const countAtLeave = requests.length
  releaseApps(json(['Owner']))
  await tick(); await tick(); await tick()
  expect(created).toBe(false)
  expect(el.textContent).toBe('away')
  expect(useSessionStore(pinia).currentSessionId).not.toBe('LATE_CREATED')
  expect(requests.filter(r => r.method === 'POST')).toHaveLength(0)
  visible.value = true; await tick()
  await vi.waitFor(() => expect(requests.filter(r => r.url === '/list-apps')).toHaveLength(2))
  releaseApps(json(['Owner']))
  await vi.waitFor(() => expect(useSessionStore(pinia).currentSessionId).toBe('LATE_CREATED'))
  expect(requests.filter(r => r.method === 'POST')).toHaveLength(1)
  console.log('REGRESSION130_REACTIVATED_INITIALIZER', JSON.stringify({ hiddenCreatePosts: 0, reactivatedCreatePosts: 1, selectedAfterReactivation: useSessionStore(pinia).currentSessionId, requestsAfterLeave: requests.slice(countAtLeave) }))
})


it('stops the original known target explicitly while its state remains unknown', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')!.click()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="stopped-notice"]')?.textContent).toContain('已停止'))
  expect(f.requests.filter(r => r.method === 'POST')).toEqual([{ url: '/apps/Owner/users/default/sessions/A/runs/known-running/cancel', method: 'POST' }])
  expect(f.el.textContent).toContain('SYNTHETIC_PARTIAL_PRESERVED')
})

it('resumes only the original Run with explicit GETs and suppresses duplicate recovery clicks', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.available(); f.deferSnapshot()
  const button = f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!
  button.click(); button.dispatchEvent(new Event('click', { bubbles: true })); await tick()
  await vi.waitFor(() => expect(f.snapshotPending).toBe(true))
  expect(button.disabled).toBe(true)
  expect(f.requests.filter(r => r.url.includes('/snapshot?'))).toHaveLength(2)
  expect(f.el.textContent).toContain('SYNTHETIC_PARTIAL_PRESERVED')
  f.releaseSnapshot()
  await vi.waitFor(() => expect(f.requests.filter(r => r.url.includes('/events?'))).toHaveLength(2))
  expect(f.requests.filter(r => r.url.includes('/events?')).every(r => r.url.includes('/runs/known-running/'))).toBe(true)
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
})

it('preserves text and unknown controls when explicit recovery snapshot fails', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.available(); f.failSnapshot()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('503'))
  expect(f.el.textContent).toContain('SYNTHETIC_PARTIAL_PRESERVED')
  expect(f.el.querySelector('[data-testid="btn-stop"]')).not.toBeNull()
  expect(f.requests.filter(r => r.url.includes('/events?'))).toHaveLength(1)
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
})

it('does not attach another current Run as the captured recovery target', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.available(); f.alternate()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="history-refresh-error"]')?.textContent).toContain('没有恢复其他运行'))
  expect(f.requests.filter(r => r.url.includes('/events?'))).toHaveLength(1)
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
})

it('ignores a pending original-target recovery after a synchronous Session ABA', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.available(); f.deferSnapshot()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click()
  await vi.waitFor(() => expect(f.snapshotPending).toBe(true))
  f.sessions.selectSession('B'); f.sessions.selectSession('A')
  f.releaseSnapshot(); await tick(); await tick()
  expect(f.requests.filter(r => r.url.includes('/events?'))).toHaveLength(1)
  expect(f.el.textContent).toContain('SYNTHETIC_PARTIAL_PRESERVED')
  expect(f.requests.every(r => r.method === 'GET')).toBe(true)
})

it('does not reattach from a late recovery snapshot after an explicit Stop', async () => {
  const f = await fixture(true); f.disconnect()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="run-observation-unknown"]')).not.toBeNull())
  f.available(); f.deferSnapshot()
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-resume-observation"]')!.click()
  await vi.waitFor(() => expect(f.snapshotPending).toBe(true))
  f.el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')!.click()
  await vi.waitFor(() => expect(f.el.querySelector('[data-testid="stopped-notice"]')?.textContent).toContain('已停止'))
  f.releaseSnapshot(); await tick(); await tick()
  expect(f.requests.filter(r => r.url.includes('/events?'))).toHaveLength(1)
  expect(f.requests.filter(r => r.method === 'POST')).toEqual([{ url: '/apps/Owner/users/default/sessions/A/runs/known-running/cancel', method: 'POST' }])
})

it.each(['initial-cli', 'session-cli', 'sessions'] as const)('expires actual KeepAlive initialization at %s without hidden auto-create', async phase => {
  storage()
  let release!: (response: Response) => void, cliReads = 0, created = false
  const requests: { url: string; method: string }[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') {
      cliReads += 1
      if (phase === 'initial-cli' && cliReads === 1 || phase === 'session-cli' && cliReads === 2) return new Promise<Response>(resolve => { release = resolve })
      return Promise.resolve(json({ cli_name: 'codex_cli' }))
    }
    if (url.split('?')[0]!.endsWith('/sessions') && method === 'POST') { created = true; return Promise.resolve(json({ ...session, id: 'CREATED' })) }
    if (url.split('?')[0]!.endsWith('/sessions')) {
      if (phase === 'sessions' && !release) return new Promise<Response>(resolve => { release = resolve })
      return Promise.resolve(json(created ? [{ ...session, id: 'CREATED' }] : []))
    }
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1') || url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/A') || url.endsWith('/sessions/CREATED')) return Promise.resolve(json({ ...session, state: {}, events: [] }))
    throw new Error('Unexpected closed fixture request ' + url)
  }))
  const visible = ref(true), pinia = createPinia(), el = document.createElement('div')
  const app = createApp({ render: () => h(KeepAlive, null, { default: () => visible.value ? h(ChatView) : h('div', 'away') }) })
  document.body.append(el); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(release).toBeTypeOf('function'))
  visible.value = false; await tick()
  expect(el.textContent).toBe('away')
  release(json(phase === 'sessions' ? [] : { cli_name: 'codex_cli' }))
  await tick(); await tick()
  expect(created).toBe(false)
  expect(requests.filter(r => r.method === 'POST')).toHaveLength(0)
  // A separate active view may use the same stores after the old lease expired.
  await useAgentStore(pinia).loadAgents()
  await useSessionStore(pinia).loadSessions('Owner')
  expect(useSessionStore(pinia).currentSessionId).toBe('CREATED')
  expect(requests.filter(r => r.method === 'POST')).toHaveLength(1)
})
