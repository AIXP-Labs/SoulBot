/** @vitest-environment jsdom */

// alpha.105 (04 series doc 259 §1 / spec §3.3): after a supply interruption the headline says what is going on and who decided -
// a question waiting for the human (供给中断 / 宿主重启), a wait the switch authorized (mode true: 按设置自动等待恢复) or the human did
// (mode false: 已授权继续), the wait's expected recovery time, a wait that reached its cap (等待超时), and the mode tag
// （中断后：自动续跑 / 先询问）; a question is never labelled as a Stop. 结束这一场 also ends a wait; the chat gets `supply` and `question`.
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import EngineView, { type EngineViewState } from './EngineView.vue'
import type { EngineRunSummary, EngineRunView } from '@/types'

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}

type Supply = NonNullable<EngineRunSummary['supply']>
type Question = NonNullable<EngineRunSummary['question']>

const RESET_AT = '2026-09-25T18:50:00.000Z'
const NEXT_AT = '2026-09-25T18:12:00.000Z'
const localHm = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** the 19-key projection of spec §1.1, as the host passes it through */
function supplyRecord(over: Partial<Supply> = {}): Supply {
  return {
    state: 'AUTHORIZED', since: '2026-09-25T18:00:00.000Z', kind: 'quota', text: 'Claude usage limit reached', error_code: 'ACP_PROMPT_INTERRUPTED',
    reset_at: null, attempts: 3, question_id: null, progress_mark: { completed: 4, node: 'CastHexagram', visit: 1 }, restart_question_id: null,
    authorized_at: '2026-09-25T18:02:00.000Z', authorized_by: 'switch', resume_mode: true,
    probe: { attempts: 0, next_at: NEXT_AT, started_at: null, last_error_code: null, last_failed_at: null },
    resumed_at: null, ended_at: null, expired_at: null, pending_notes: 0, history: 0,
    ...over,
  }
}

function question(over: Partial<Question> = {}): Question {
  return { question_id: 'supply-1', source: 'supply_doubt', state: 'OPEN', delivered_at: '2026-09-25T18:02:01.000Z', opened_at: '2026-09-25T18:02:00.000Z', menu_file: '_public/menu.supply-1.txt', ...over }
}

function runSummary(over: Partial<EngineRunSummary> = {}): EngineRunSummary {
  return {
    cache_name: '39', trace_id: 't-39', session_id: 'session-1', engine_version: '7.0.0-alpha.105',
    run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', failure_code: null, terminal_reason: null,
    started_at: '2026-09-25T17:50:00.000Z', updated_at: '2026-09-25T18:02:00.000Z', user_language: 'zh',
    program: { name: 'yijing', entry_file: 'main.aisop.json' }, route: 'soulbot_yijing_aiap',
    current: { name: 'CastHexagram', visit: 1 },
    gate: { state: 'CLEAR', question_id: null, node: null },
    counts: { catalog: 9, completed: 4, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 },
    stopped: false, stop: null, question: null, supply: null, resume_mode: null,
    ...over,
  }
}

function view(over: Partial<EngineRunView> = {}): EngineRunView {
  return {
    etag: 'e1', unchanged: false, active: false, run: runSummary(), catalog: [], accounting: null, anomalies: [], call_stack: [],
    blocks: [], final_answer: null, ...over,
  }
}

const mounted: Array<{ app: App; container: HTMLDivElement }> = []
let states: EngineViewState[] = []

function mount(active = false) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(EngineView, { appName: 'Soul_Agent', sessionId: 'session-1', active, onState: (s: EngineViewState) => states.push(s) })
  app.use(createPinia())
  app.mount(container)
  mounted.push({ app, container })
  return container
}

// Real-timer settle: lets Response.text() and the sequential awaits (runs, then view) complete.
async function settle() {
  for (let i = 0; i < 6; i += 1) {
    await new Promise(resolve => setTimeout(resolve, 5))
    await nextTick()
  }
}

/** serves `current` (plus an older finished one so the run select renders) */
function serve(current: EngineRunSummary) {
  const older = runSummary({ cache_name: '38', run_state: 'COMPLETED', status: 'completed', current: null })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([current, older])
    if (url.includes('/engine/runs/39/view')) return jsonResponse(view({ run: current }))
    if (url.includes('/engine/runs/38/view')) return jsonResponse(view({ run: older }))
    return new Response('not found', { status: 404 })
  }))
}

async function headlineOf(run: EngineRunSummary, active = false): Promise<{ el: HTMLDivElement; headline: string }> {
  serve(run)
  const el = mount(active)
  await settle()
  return { el, headline: el.querySelector('[data-testid="engine-headline"]')?.textContent ?? '' }
}

const options = (el: HTMLElement) => Array.from(el.querySelectorAll<HTMLOptionElement>('[data-testid="engine-run-select"] option')).map(o => o.textContent?.trim())

beforeEach(() => { states = [] })

afterEach(() => {
  vi.unstubAllGlobals()
  while (mounted.length) {
    const { app, container } = mounted.pop()!
    app.unmount()
    container.remove()
  }
})

describe('EngineView interruption headline (alpha.105)', () => {
  it('says 供给中断，等你回答 for a supply question and never labels it as a Stop', async () => {
    const stop = { stop_id: 'stop-20260925T180200Z-1', state: 'GATED', requested_at: '2026-09-25T18:02:00.000Z', question_id: 'supply-1', gate_delivered: true }
    const { el, headline } = await headlineOf(runSummary({
      stopped: true, stop, question: question(), supply: supplyRecord({ state: 'ASKED', question_id: 'supply-1', authorized_at: null, authorized_by: null, resume_mode: false, probe: null }), resume_mode: false,
    }))
    expect(headline).toContain('RUNNING · 供给中断，等你回答')
    expect(headline).not.toContain('已停止')
    expect(options(el)[0]).toBe('cache/39 · RUNNING · 已停止 · 等你回答 · yijing')
  })

  it('says 宿主重启，等你回答是否继续 for a restart question', async () => {
    const { headline } = await headlineOf(runSummary({ question: question({ question_id: 'restart-1', source: 'restart_doubt', menu_file: '_public/menu.restart-1.txt' }), resume_mode: false }))
    expect(headline).toContain('宿主重启，等你回答是否继续')
    expect(headline).not.toContain('已停止')
  })

  it('says 已授权继续 with the expected recovery time when the human authorized the wait (mode false)', async () => {
    const { el, headline } = await headlineOf(runSummary({ supply: supplyRecord({ authorized_by: 'human:supply-1', resume_mode: false, reset_at: RESET_AT }), resume_mode: false }))
    expect(headline).toContain(`已授权继续，等待供给恢复（预计 ${localHm(RESET_AT)}）`)
    expect(headline).not.toContain('按设置')
    expect(options(el)[0]).toBe('cache/39 · RUNNING · 等待供给 · yijing')
  })

  it('says 按设置自动等待恢复 when the switch authorized the wait (mode true), never 已授权', async () => {
    const { headline } = await headlineOf(runSummary({ supply: supplyRecord({ authorized_by: 'switch', reset_at: RESET_AT }), resume_mode: true }))
    expect(headline).toContain(`供给中断，按设置自动等待恢复（预计 ${localHm(RESET_AT)}）`)
    expect(headline).not.toContain('已授权')
  })

  it('falls back to the next probe time when no reset time was parsed', async () => {
    const { headline } = await headlineOf(runSummary({ supply: supplyRecord({ reset_at: null }), resume_mode: true }))
    expect(headline).toContain(`供给中断，按设置自动等待恢复（下次探测 ${localHm(NEXT_AT)}）`)
  })

  it('says 等待超时，等你回答 once the wait reached its cap', async () => {
    const { headline } = await headlineOf(runSummary({ supply: supplyRecord({ state: 'WAIT_EXPIRED', expired_at: '2026-09-26T00:02:00.000Z', probe: null }), resume_mode: true }))
    expect(headline).toContain('等待超时，等你回答')
  })

  it.each([
    [true, '（中断后：自动续跑）'],
    [false, '（中断后：先询问）'],
  ])('appends the mode tag for resume_mode %s', async (mode, tag) => {
    const { headline } = await headlineOf(runSummary({ supply: supplyRecord({ resume_mode: mode }), resume_mode: mode }))
    expect(headline).toContain(tag)
  })

  it('shows no mode tag when the host has no switch value, or when nothing was interrupted', async () => {
    const { headline: noSwitch } = await headlineOf(runSummary({ supply: supplyRecord(), resume_mode: null }))
    expect(noSwitch).not.toContain('中断后')
    expect(noSwitch).toContain('供给中断，按设置自动等待恢复')
    const { headline: plain } = await headlineOf(runSummary({ resume_mode: true }))
    expect(plain).not.toContain('中断后')
    expect(plain).toBe('RUNNING · 当前 CastHexagram · 4/9 节点')
  })

  it('keeps 已停止（可续跑） for a human stop without a question', async () => {
    const stop = { stop_id: 'stop-20260925T180000Z-1', state: 'OPEN', requested_at: '2026-09-25T18:00:00.000Z', question_id: null, gate_delivered: false }
    const { headline } = await headlineOf(runSummary({ stopped: true, stop, resume_mode: true }))
    expect(headline).toContain('RUNNING · 已停止（可续跑）')
    expect(headline).not.toContain('中断后')
  })
})

describe('EngineView end button and state during a wait (alpha.105)', () => {
  it.each([
    ['switch', 'switch'],
    ['human', 'human:supply-1'],
  ])('offers 结束这一场 for an AUTHORIZED wait (%s) only while no turn streams, and words the confirmation for a wait', async (_who, by) => {
    const run = runSummary({ supply: supplyRecord({ authorized_by: by }), resume_mode: true })
    const { el: idle } = await headlineOf(run, false)
    const button = idle.querySelector<HTMLButtonElement>('[data-testid="engine-end-stopped"]')
    expect(button).not.toBeNull()
    button!.click()
    await nextTick()
    expect(idle.querySelector('[role="alertdialog"] .modal-message')?.textContent).toBe('这一场 cache/39 在等待供给恢复。结束后不能再续跑；已完成的节点保留在记录里。要结束吗？')

    const { el: streaming } = await headlineOf(run, true)
    expect(streaming.querySelector('[data-testid="engine-end-stopped"]')).toBeNull()
  })

  it('offers 结束这一场 for an expired wait and words the confirmation for a question', async () => {
    const { el: expired } = await headlineOf(runSummary({ supply: supplyRecord({ state: 'WAIT_EXPIRED', probe: null }), resume_mode: true }))
    expect(expired.querySelector('[data-testid="engine-end-stopped"]')).not.toBeNull()

    const stop = { stop_id: 'stop-20260925T180200Z-1', state: 'GATED', requested_at: '2026-09-25T18:02:00.000Z', question_id: 'supply-1', gate_delivered: true }
    const { el: asked } = await headlineOf(runSummary({ stopped: true, stop, question: question(), supply: supplyRecord({ state: 'ASKED', authorized_by: null, probe: null }), resume_mode: false }))
    asked.querySelector<HTMLButtonElement>('[data-testid="engine-end-stopped"]')!.click()
    await nextTick()
    expect(asked.querySelector('[role="alertdialog"] .modal-message')?.textContent).toBe('这一场 cache/39 在等你回答。结束后不能再续跑；已完成的节点保留在记录里。要结束吗？')
  })

  it('tells the chat the supply record and the open question', async () => {
    const supply = supplyRecord({ authorized_by: 'human:supply-1', resume_mode: false, reset_at: RESET_AT })
    await headlineOf(runSummary({ supply, resume_mode: false }))
    const last = states[states.length - 1]!
    expect(last.supply).toEqual(supply)
    expect(last.question).toBeNull()
    expect(last.stopped).toBe(false)

    states = []
    const q = question({ question_id: 'restart-1', source: 'restart_doubt', menu_file: '_public/menu.restart-1.txt' })
    await headlineOf(runSummary({ question: q, resume_mode: false }))
    expect(states[states.length - 1]!.question).toEqual(q)
    expect(states[states.length - 1]!.supply).toBeNull()
  })
})
