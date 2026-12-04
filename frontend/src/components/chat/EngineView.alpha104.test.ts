/** @vitest-environment jsdom */

// alpha.104 (04 series doc 255 final_plan Q15 甲 / doc 256 H5, H6): a run the human stopped keeps its run_state and is shown as
// 已停止（可续跑）; while no turn streams the view offers 结束这一场, which asks for confirmation and then does the one write the
// Web UI may do on a stopped run - POST …/engine/stopped/end - and re-reads the run; a 409 from the host is shown as the load error.
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import EngineView, { type EngineViewState } from './EngineView.vue'
import type { EngineRunSummary, EngineRunView } from '@/types'

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}

const STOP = { stop_id: 'stop-20260925T080000Z-1', state: 'OPEN', requested_at: '2026-09-25T08:00:00.000Z', question_id: null, gate_delivered: false }

function runSummary(over: Partial<EngineRunSummary> = {}): EngineRunSummary {
  return {
    cache_name: '39', trace_id: 't-39', session_id: 'session-1', engine_version: '7.0.0-alpha.104',
    run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', failure_code: null, terminal_reason: null,
    started_at: '2026-09-25T07:50:00.000Z', updated_at: '2026-09-25T08:00:00.000Z', user_language: 'zh',
    program: { name: 'yijing', entry_file: 'main.aisop.json' }, route: 'soulbot_yijing_aiap',
    current: { name: 'CastHexagram', visit: 1 },
    gate: { state: 'CLEAR', question_id: null, node: null },
    counts: { catalog: 9, completed: 4, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 },
    stopped: true, stop: STOP,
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

const END_URL = '/apps/Soul_Agent/users/default/sessions/session-1/engine/stopped/end'

let fetchMock: ReturnType<typeof vi.fn>

/** serves the stopped run (plus an older finished one so the run select renders); `onEnd` answers the end-run POST, after
 *  which the run is served as `after` */
function serve(options: { onEnd?: () => Response; after?: EngineRunSummary } = {}) {
  let current = runSummary()
  const older = runSummary({ cache_name: '38', run_state: 'COMPLETED', status: 'completed', stopped: false, stop: null, current: null })
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === END_URL && init?.method === 'POST') {
      const response = options.onEnd ? options.onEnd() : jsonResponse({ status: 'ENDED', cache_name: '39', stop_id: STOP.stop_id, run_state: 'ABANDONED' })
      if (response.ok && options.after) current = options.after
      return response
    }
    if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([current, older])
    if (url.includes('/engine/runs/39/view')) return jsonResponse(view({ run: current }))
    if (url.includes('/engine/runs/38/view')) return jsonResponse(view({ run: older }))
    return new Response('not found', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
}

beforeEach(() => { states = [] })

afterEach(() => {
  vi.unstubAllGlobals()
  while (mounted.length) {
    const { app, container } = mounted.pop()!
    app.unmount()
    container.remove()
  }
})

describe('EngineView stopped run (alpha.104)', () => {
  it('labels the stopped run 已停止（可续跑）in the headline and the run select, and tells the chat', async () => {
    serve()
    const el = mount()
    await settle()
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('RUNNING · 已停止（可续跑）')
    const options = Array.from(el.querySelectorAll<HTMLOptionElement>('[data-testid="engine-run-select"] option')).map(o => o.textContent?.trim())
    expect(options[0]).toBe('cache/39 · RUNNING · 已停止 · yijing')
    expect(options[1]).toBe('cache/38 · COMPLETED · yijing')
    expect(states[states.length - 1]?.stopped).toBe(true)
  })

  it('offers 结束这一场 only while no turn streams', async () => {
    serve()
    const idle = mount(false)
    await settle()
    expect(idle.querySelector('[data-testid="engine-end-stopped"]')).not.toBeNull()

    const streaming = mount(true)
    await settle()
    expect(streaming.querySelector('[data-testid="engine-end-stopped"]')).toBeNull()
  })

  it('asks for confirmation, then POSTs …/engine/stopped/end and re-reads the run', async () => {
    serve({ after: runSummary({ run_state: 'ABANDONED', status: 'abandoned', stopped: false, stop: null, current: null }) })
    const el = mount()
    await settle()
    const listReads = () => fetchMock.mock.calls.filter(call => String(call[0]).endsWith('/engine/runs?limit=20')).length
    const before = listReads()

    ;(el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).click()
    await nextTick()
    expect(fetchMock.mock.calls.some(call => String(call[0]) === END_URL)).toBe(false)   // nothing sent before the confirmation
    const dialog = el.querySelector('[role="alertdialog"]')!
    expect(dialog).not.toBeNull()
    expect(dialog.querySelector('.modal-title')?.textContent).toBe('结束已停止的这一场')
    expect(dialog.querySelector('.modal-message')?.textContent).toBe('这一场 cache/39 已被你停止。结束后不能再续跑；已完成的节点保留在记录里。要结束吗？')
    expect(dialog.querySelector('.btn-danger')?.textContent?.trim()).toBe('结束')

    ;(dialog.querySelector('.btn-danger') as HTMLButtonElement).click()
    await settle()
    const end = fetchMock.mock.calls.find(call => String(call[0]) === END_URL)
    expect(end).toBeDefined()
    expect((end![1] as RequestInit).method).toBe('POST')
    expect(listReads()).toBeGreaterThan(before)   // refresh() after the end
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(el.querySelector('[data-testid="engine-end-stopped"]')).toBeNull()
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('ABANDONED')
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).not.toContain('已停止')
    expect(el.querySelector('.engine-error')).toBeNull()
  })

  it('shows a 409 from the host as the load error and keeps the button', async () => {
    serve({ onEnd: () => jsonResponse({ detail: { code: 'RUN_NOT_STOPPED', cache_name: '39', run_state: 'RUNNING' } }, 409) })
    const el = mount()
    await settle()

    ;(el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).click()
    await nextTick()
    ;(el.querySelector('[role="alertdialog"] .btn-danger') as HTMLButtonElement).click()
    await settle()

    const error = el.querySelector('.engine-error')?.textContent ?? ''
    expect(error).toContain('API error 409')
    expect(error).toContain('RUN_NOT_STOPPED')
    expect(el.querySelector('[role="alertdialog"]')).toBeNull()
    expect(el.querySelector('[data-testid="engine-end-stopped"]')).not.toBeNull()
  })
})
