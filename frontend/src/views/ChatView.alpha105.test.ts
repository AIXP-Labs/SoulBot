/** @vitest-environment jsdom */

// alpha.105 (04 series doc 259 §1 / spec §3.4): a supply interruption is not a service stop. The status bar says what the host is
// doing about it by the run's error code and the mode - SUPPLY_INTERRUPTED: the question above waits for the human (mode false);
// SUPPLY_WAITING: the switch waits by itself (mode true, 按设置…SOULBOT_RESUME_INTERRUPTED_RUNS=true, the reason in brackets) or the
// human authorized the wait (已授权继续). The idle line and the engine badge read the question / wait from the engine view; a session
// stream event of type `engine` (the question or notice the host posted outside a turn) is one agent bubble.
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatView from './ChatView.vue'

const mountedApps: Array<{ app: ReturnType<typeof createApp>; container: HTMLDivElement }> = []

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function sseResponse(events: unknown[], headers: Record<string, string> = {}): Response {
  const body = events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream', ...headers } })
}

function memoryStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() { return values.size },
    clear() { values.clear() },
    getItem(key: string) { return values.get(key) ?? null },
    key(index: number) { return [...values.keys()][index] ?? null },
    removeItem(key: string) { values.delete(key) },
    setItem(key: string, value: string) { values.set(key, value) },
  }
}

/** the session events stream; the newest instance is kept so a test can deliver a bus event */
let lastSource: FakeEventSource | null = null
class FakeEventSource {
  readonly url: string
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  constructor(url: string) { this.url = url; lastSource = this }
  close() {}
}

beforeEach(() => {
  lastSource = null
  const storage = memoryStorage()
  storage.setItem('soulbot:lastAgent', 'Soul_Agent')
  storage.setItem('soulbot:lastSession', 'session-1')
  Object.defineProperty(window, 'localStorage', { configurable: true, value: storage })
  vi.stubGlobal('EventSource', FakeEventSource)
})

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.unstubAllGlobals()
})

const SESSION = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 't', created_at: 1, last_update_time: 2 }
const RESET_AT = '2026-09-25T18:50:00.000Z'
const localHm = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** the host run record the chat replays (`GET …/runs?limit=1`), INTERRUPTED with the given error code */
function hostRun(errorCode: string) {
  return {
    run_id: 'run-1', session_app: 'Soul_Agent', session_user: 'default', session_id: 'session-1', invocation_id: 'turn-1', source_channel: 'web',
    owner_instance_id: 'runtime', status: 'INTERRUPTED', started_at: 1, ended_at: 2, last_seq: 2, terminal_seq: 2, canonical_event_id: null,
    finalized_at: 2, error_code: errorCode, functional_status: null, functional_error_code: null,
  }
}

/** the 19-key supply projection of spec §1.1 */
function supplyRecord(over: Record<string, unknown> = {}) {
  return {
    state: 'AUTHORIZED', since: '2026-09-25T18:00:00.000Z', kind: 'quota', text: 'Claude usage limit reached', error_code: 'ACP_PROMPT_INTERRUPTED',
    reset_at: RESET_AT, attempts: 3, question_id: null, progress_mark: { completed: 4, node: 'CastHexagram', visit: 1 }, restart_question_id: null,
    authorized_at: '2026-09-25T18:02:00.000Z', authorized_by: 'switch', resume_mode: true,
    probe: { attempts: 0, next_at: '2026-09-25T18:50:30.000Z', started_at: null, last_error_code: null, last_failed_at: null },
    resumed_at: null, ended_at: null, expired_at: null, pending_notes: 0, history: 0,
    ...over,
  }
}

/** the engine run summary the engine view polls (`GET …/engine/runs`), with the alpha.105 fields */
function engineRun(over: Record<string, unknown> = {}) {
  return {
    cache_name: '39', trace_id: 't-39', session_id: 'session-1', engine_version: '7.0.0-alpha.105',
    run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', failure_code: null, terminal_reason: null,
    started_at: '2026-09-25T17:50:00.000Z', updated_at: '2026-09-25T18:02:00.000Z', user_language: 'zh',
    program: { name: 'yijing', entry_file: 'main.aisop.json' }, route: 'soulbot_yijing_aiap',
    current: { name: 'CastHexagram', visit: 1 }, gate: { state: 'CLEAR', question_id: null, node: null },
    counts: { catalog: 9, completed: 4, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 },
    timing: { started_at: '2026-09-25T17:50:00.000Z', ended_at: null, wall_ms: null, human_wait_ms: 0 },
    stopped: false, stop: null, question: null, supply: null, resume_mode: null,
    ...over,
  }
}

const SUPPLY_QUESTION = { question_id: 'supply-1', source: 'supply_doubt', state: 'OPEN', delivered_at: '2026-09-25T18:02:01.000Z', opened_at: '2026-09-25T18:02:00.000Z', menu_file: '_public/menu.supply-1.txt' }

/** the session's plain history plus whatever the case adds (checked first) */
function serve(extra: (url: string, init?: RequestInit) => Response | Promise<Response> | null) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const handled = extra(url, init)
    if (handled) return Promise.resolve(handled)
    if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
    if (url === '/apps/Soul_Agent/users/default/sessions') return Promise.resolve(jsonResponse([SESSION]))
    if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(jsonResponse([]))
    if (url === '/apps/Soul_Agent/users/default/sessions/session-1') return Promise.resolve(jsonResponse({ ...SESSION, state: {}, events: [] }))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(jsonResponse([]))
    throw new Error(`Unexpected request: ${url}`)
  }))
}

/** serves the replayed host run (its events are one durable agent text) and, when given, the engine run behind it */
function serveInterrupted(errorCode: string, engine?: ReturnType<typeof engineRun>) {
  serve((url) => {
    if (url.endsWith('/runs?limit=1')) return jsonResponse([hostRun(errorCode)])
    if (url === '/apps/Soul_Agent/users/default/sessions/session-1') return jsonResponse({ ...SESSION, state: {}, events: [
      { author: 'Soul_Agent', invocation_id: 'turn-1', content: { parts: [{ text: 'durable output' }] } },
    ] })
    if (url.includes('/runs/run-1/events?after_seq=0')) return sseResponse([{ author: 'Soul_Agent', partial: false, content: { parts: [{ text: 'durable output' }] } }])
    if (engine && url.endsWith('/engine/runs?limit=20')) return jsonResponse([engine])
    if (engine && url.includes('/engine/runs/39/view')) {
      return jsonResponse({ etag: 'e1', unchanged: false, active: false, run: engine, catalog: [], accounting: null, anomalies: [], call_stack: [], blocks: [], final_answer: null })
    }
    return null
  })
}

/** serves only the engine run (no host run to replay): the idle line reads the engine view's state */
function serveEngine(engine: ReturnType<typeof engineRun>) {
  serve((url) => {
    if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([engine])
    if (url.includes('/engine/runs/39/view')) {
      return jsonResponse({ etag: 'e1', unchanged: false, active: false, run: engine, catalog: [], accounting: null, anomalies: [], call_stack: [], blocks: [], final_answer: null })
    }
    return null
  })
}

async function mountChat() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(ChatView)
  app.use(createPinia())
  app.mount(container)
  mountedApps.push({ app, container })
  await vi.waitFor(() => expect(container.querySelector('.chat-input')).not.toBeNull())
  return container
}

const recoveryNotice = (container: HTMLElement) => container.querySelector('.run-recovery-status')?.textContent ?? null
const idleLine = (container: HTMLElement) => container.querySelector('.status-idle')?.textContent ?? null
const badge = (container: HTMLElement) => container.querySelector('[data-testid="engine-badge"]')

describe('supply interruption notices (alpha.105)', () => {
  it('SUPPLY_INTERRUPTED: the question above waits for the human (mode false)', async () => {
    serveInterrupted('SUPPLY_INTERRUPTED')
    const container = await mountChat()

    await vi.waitFor(() => expect(recoveryNotice(container)).toBe(
      '模型供给中断。上面的问题等你回答：继续这一场（供给恢复后自动接回），还是结束。不回答就什么都不跑。',
    ))
    expect(container.querySelector('.msg.agent .msg-text')?.textContent).toContain('durable output')
  })

  it('SUPPLY_WAITING by the switch: 按设置 (SOULBOT_RESUME_INTERRUPTED_RUNS=true), the reason in brackets, the expected time; never Stop', async () => {
    serveInterrupted('SUPPLY_WAITING', engineRun({ supply: supplyRecord({ authorized_by: 'switch' }), resume_mode: true }))
    const container = await mountChat()

    await vi.waitFor(() => expect(recoveryNotice(container)).toBe(
      `模型供给中断（Claude usage limit reached），按设置（SOULBOT_RESUME_INTERRUPTED_RUNS=true）自动等待恢复（预计 ${localHm(RESET_AT)}）；恢复后自动接回这一场。回复「结束」或在引擎视图点「结束这一场」可结束。`,
    ))
    expect(recoveryNotice(container)).not.toContain('已授权')
    expect(recoveryNotice(container)).not.toContain('Stop')
    expect(container.querySelector('[data-testid="btn-stop"]')).toBeNull()
  })

  it('SUPPLY_WAITING by the human: 已授权继续 with the expected time (mode false)', async () => {
    serveInterrupted('SUPPLY_WAITING', engineRun({ supply: supplyRecord({ authorized_by: 'human:supply-1', resume_mode: false }), resume_mode: false }))
    const container = await mountChat()

    await vi.waitFor(() => expect(recoveryNotice(container)).toBe(`已授权继续，等待模型供给恢复（预计 ${localHm(RESET_AT)}）；恢复后自动接回这一场。`))
    expect(recoveryNotice(container)).not.toContain('按设置')
  })

  it('SUPPLY_WAITING before the engine view reports the record reads as the human-authorized wait, without a time', async () => {
    serveInterrupted('SUPPLY_WAITING')
    const container = await mountChat()

    await vi.waitFor(() => expect(recoveryNotice(container)).toBe('已授权继续，等待模型供给恢复；恢复后自动接回这一场。'))
  })

  it('a plain INTERRUPTED keeps the service-stop text', async () => {
    serveInterrupted('RUNTIME_INTERRUPTED')
    const container = await mountChat()

    await vi.waitFor(() => expect(recoveryNotice(container)).toBe('Run interrupted when the service stopped. Showing the durable output saved before interruption.'))
  })
})

describe('idle line and engine badge during an interruption (alpha.105)', () => {
  it('reads 上次运行 等你回答（供给中断） for an open supply question, with the ? badge', async () => {
    const stop = { stop_id: 'stop-20260925T180200Z-1', state: 'GATED', requested_at: '2026-09-25T18:02:00.000Z', question_id: 'supply-1', gate_delivered: true }
    serveEngine(engineRun({ stopped: true, stop, question: SUPPLY_QUESTION, supply: supplyRecord({ state: 'ASKED', authorized_by: null, authorized_at: null, resume_mode: false, probe: null }), resume_mode: false }))
    const container = await mountChat()

    await vi.waitFor(() => expect(idleLine(container)).toContain('上次运行 等你回答（供给中断）'))
    expect(idleLine(container)).not.toContain('已停止')
    expect(badge(container)?.classList.contains('question')).toBe(true)
    expect(badge(container)?.textContent).toBe('?')
  })

  it('reads 上次运行 等你回答（宿主重启） for an open restart question', async () => {
    serveEngine(engineRun({ question: { ...SUPPLY_QUESTION, question_id: 'restart-1', source: 'restart_doubt', menu_file: '_public/menu.restart-1.txt' }, resume_mode: false }))
    const container = await mountChat()

    await vi.waitFor(() => expect(idleLine(container)).toContain('上次运行 等你回答（宿主重启）'))
  })

  it.each([
    ['switch', 'switch', '自动'],
    ['human', 'human:supply-1', '已授权'],
  ])('reads 上次运行 等待供给恢复 by the authorization source (%s)', async (_who, by, label) => {
    serveEngine(engineRun({ supply: supplyRecord({ authorized_by: by }), resume_mode: true }))
    const container = await mountChat()

    await vi.waitFor(() => expect(idleLine(container)).toContain(`上次运行 等待供给恢复（${label}）（预计 ${localHm(RESET_AT)}）`))
    expect(idleLine(container)).not.toContain('RUNNING')
    expect(badge(container)?.classList.contains('question')).toBe(true)
  })

  it('reads 上次运行 等待超时，等你回答 once the wait reached its cap', async () => {
    serveEngine(engineRun({ supply: supplyRecord({ state: 'WAIT_EXPIRED', probe: null }), resume_mode: true }))
    const container = await mountChat()

    await vi.waitFor(() => expect(idleLine(container)).toContain('上次运行 等待超时，等你回答'))
    expect(badge(container)?.classList.contains('question')).toBe(false)   // nothing waits for the supply now; the human decides
  })
})

describe('session stream events of type engine (alpha.105)', () => {
  it('pushes the posted question as one agent bubble', async () => {
    serve(() => null)
    const container = await mountChat()
    await vi.waitFor(() => expect(lastSource).not.toBeNull())
    expect(lastSource!.url).toContain('/apps/Soul_Agent/users/default/sessions/session-1/events/stream')

    const text = '▣ GATE — 需要你的决定\n· question_id: supply-1 · node: CastHexagram · source: supply_doubt\n\n模型供给中断，继续还是结束？'
    lastSource!.onmessage!({ data: JSON.stringify({ event_id: 'posted-supply-1', agent: 'Soul_Agent', text, trigger_type: 'engine', timestamp: 1_758_823_320 }) } as MessageEvent)
    await nextTick()

    await vi.waitFor(() => expect(container.querySelectorAll('.msg.agent')).toHaveLength(1))
    expect(container.querySelector('.msg.agent')?.textContent).toContain('supply-1')
    // the same event again (an accidental double-fire) is dropped
    lastSource!.onmessage!({ data: JSON.stringify({ event_id: 'posted-supply-1', agent: 'Soul_Agent', text, trigger_type: 'engine', timestamp: 1_758_823_321 }) } as MessageEvent)
    await nextTick()
    expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
  })
})
