/** @vitest-environment jsdom */

import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import EngineView from './EngineView.vue'
import type { EngineRunSummary, EngineRunView } from '@/types'

function jsonResponse(value: unknown): Response {
  const text = JSON.stringify(value)
  const response = new Response(text, { status: 200, headers: { 'Content-Type': 'application/json' } })
  // Synthetic fetch bodies do not depend on the Node/Undici event-loop scheduler.
  Object.defineProperty(response, 'text', { value: async () => text })
  return response
}

function runSummary(over: Partial<EngineRunSummary> = {}): EngineRunSummary {
  return {
    cache_name: '6', trace_id: 't-6', session_id: 'session-1', engine_version: '7.0.0-alpha.3',
    run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', failure_code: null, terminal_reason: null,
    started_at: '2026-09-06T04:08:00.000Z', updated_at: '2026-09-06T04:10:00.000Z', user_language: 'zh',
    program: { name: 'stock_analyzer', entry_file: 'main.aisop.json' }, route: 'soulbot_stock_analyzer_aiap',
    current: { name: 'DelegateAnalysis/analysis.FetchData', visit: 1 },
    gate: { state: 'CLEAR', question_id: null, node: null },
    counts: { catalog: 12, completed: 7, sub_nodes: 2, anomalies: 3, degraded: 1, failed: 0 },
    ...over,
  }
}

function view(over: Partial<EngineRunView> = {}): EngineRunView {
  return {
    etag: 'e1', unchanged: false, active: true, run: runSummary(),
    catalog: [
      { name: 'Router.match', kind: 'engine', ordinal: 0, parent: null, depth: 0, status: 'COMMITTED', elapsed_ms: 1, active_elapsed_ms: 1, logical_tool_calls: 1, sources_count: 0, module: null },
      { name: 'Start', kind: 'business', ordinal: 1, parent: null, depth: 0, status: 'DEGRADED', elapsed_ms: 2, active_elapsed_ms: 2, logical_tool_calls: 0, sources_count: 0, module: null },
      { name: 'DelegateAnalysis', kind: 'business', ordinal: 2, parent: null, depth: 0, status: 'ACTIVE', elapsed_ms: null, active_elapsed_ms: null, logical_tool_calls: 0, sources_count: 0, module: null },
      { name: 'DelegateAnalysis/analysis.Start', kind: 'sub', ordinal: 3, parent: 'DelegateAnalysis', depth: 1, status: 'COMMITTED', elapsed_ms: 3, active_elapsed_ms: 3, logical_tool_calls: 0, sources_count: 0, module: null },
    ],
    accounting: null, anomalies: [], call_stack: [],
    blocks: [
      { file: '_public/plan.02.Start.v1.txt', kind: 'plan', ordinal: 2, node: 'Start', visit: 1, question_id: null, bytes: 10, sha256: 'a'.repeat(64), mtime: '2026-09-06T04:09:00.000Z', truncated: false, text: '\n▶ NEXT-NODE PLAN — [2/12] Start\n' },
      { file: '_public/node.02.Start.v1.txt', kind: 'node', ordinal: 2, node: 'Start', visit: 1, question_id: null, bytes: 20, sha256: 'b'.repeat(64), mtime: '2026-09-06T04:09:30.000Z', truncated: false, text: '\n■ NODE — [2/12] Start\n· Node State: DEGRADED\n' },
      { file: '_public/node.04.sub.analysis.Start.v1.txt', kind: 'sub', ordinal: 4, node: 'DelegateAnalysis/analysis.Start', visit: 1, question_id: null, bytes: 30, sha256: 'c'.repeat(64), mtime: '2026-09-06T04:09:40.000Z', truncated: false, text: '\n┈ SUB — [4/12] DelegateAnalysis/analysis.Start · order 0 · COMMITTED\n  入参校验通过\n' },
      { file: '_public/menu.q001-abcd.txt', kind: 'menu', ordinal: null, node: null, visit: null, question_id: 'q001-abcd', bytes: 40, sha256: 'd'.repeat(64), mtime: '2026-09-06T04:09:50.000Z', truncated: false, text: '▣ GATE — 需要你的决定\n' },
    ],
    final_answer: null,
    ...over,
  }
}

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(props: { appName: string | null; sessionId: string | null; active: boolean }) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(EngineView, props)
  app.use(createPinia())
  app.mount(container)
  mounted.push({ app, container })
  return container
}

// Microtask-only flush (safe under fake timers): fetch mock -> Response.text() -> store -> refs.
async function flush(times = 12) {
  for (let i = 0; i < times; i += 1) {
    await nextTick()
    await Promise.resolve()
  }
}

// Real-timer settle: lets Response.text() and the two sequential awaits (runs, then view) complete.
async function settle() {
  for (let i = 0; i < 6; i += 1) {
    await new Promise(resolve => setTimeout(resolve, 5))
    await nextTick()
  }
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary()])
    if (url.includes('/engine/runs/6/view')) {
      if (url.includes('since=e1')) return jsonResponse({ etag: 'e1', unchanged: true, active: true })
      return jsonResponse(view())
    }
    return new Response('not found', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  while (mounted.length) {
    const { app, container } = mounted.pop()!
    app.unmount()
    container.remove()
  }
})

describe('a137 human-ended projection', () => {
  it.each(['human_termination', 'fatal', null])('keeps %s distinct from the raw FAIL ledger', async kind => {
    const run = runSummary({ run_state: 'ABANDONED', functional_execution_status: 'FAIL', current: null,
      termination: kind ? { kind, by: 'human', at: '2026-10-04T03:29:53Z' } : null })
    fetchMock.mockImplementation(async input => String(input).endsWith('/engine/runs?limit=20')
      ? jsonResponse([run]) : jsonResponse(view({ active: false, run })))
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: false })
    await settle()
    const title = el.querySelector('[data-testid="engine-headline"]')?.textContent
    if (kind === 'human_termination') {
      expect(title).toContain('已按你的决定结束')
      expect(title).not.toContain('FAIL')
      expect(el.querySelector('[data-testid="engine-ledger-status"]')?.textContent).toContain('FAIL')
    } else {
      expect(title).toContain('FAIL')
      expect(title).not.toContain('已按你的决定结束')
    }
    expect(el.querySelector('[data-testid="engine-end-stopped"]')).toBeNull()
    expect(fetchMock.mock.calls.every(call => !String(call[0]).includes('/end-stopped'))).toBe(true)
  })
})

describe('EngineView', () => {
  it('renders the engine blocks with kind, status and provenance footers', async () => {
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: false })
    await settle()
    const cards = el.querySelectorAll<HTMLElement>('.engine-block')
    expect(cards).toHaveLength(4)
    expect(cards[0].dataset.kind).toBe('plan')
    expect(cards[1].dataset.kind).toBe('node')
    expect(cards[1].dataset.status).toBe('DEGRADED')
    expect(cards[1].classList.contains('status-degraded')).toBe(true)
    expect(cards[2].dataset.kind).toBe('sub')
    expect(cards[2].querySelector('summary')?.textContent).toContain('[4/12] DelegateAnalysis/analysis.Start')
    expect(cards[3].dataset.kind).toBe('menu')
    expect(cards[3].dataset.status).toBe('WAITING_USER')
    expect(cards[1].querySelector('.eb-source')?.textContent).toContain('来源 _public/node.02.Start.v1.txt · sha bbbbbbbb')
    expect(cards[1].querySelector('.eb')?.getAttribute('data-type')).toBe('node')
    expect(cards[3].querySelector('.eb-option-btn')).toBeNull()      // the test menu carries no option lines
    // 原文 toggle: the engine's own text, verbatim
    ;(el.querySelector('[data-testid="engine-raw-toggle"]') as HTMLButtonElement).click()
    await nextTick()
    expect(el.querySelectorAll('.engine-block pre.engine-text').length).toBe(4)
    expect(el.querySelector('.engine-block .engine-source')?.textContent).toContain('来源 _public/plan.02.Start.v1.txt')
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('RUNNING · 当前 DelegateAnalysis/analysis.FetchData · 7/12 节点 · 子节点 2 · 异常 3')
    const urls = fetchMock.mock.calls.map(call => String(call[0]))
    expect(urls[0]).toBe('/apps/Soul_Agent/users/default/sessions/session-1/engine/runs?limit=20')
    expect(urls[1]).toBe('/apps/Soul_Agent/users/default/sessions/session-1/engine/runs/6/view')
  })

  it('polls while the run is active and sends the etag, then stops when the run ends', async () => {
    vi.useFakeTimers()
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: true })
    await flush()
    const before = fetchMock.mock.calls.length
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    const polled = fetchMock.mock.calls.slice(before).map(call => String(call[0]))
    expect(polled).toContain('/apps/Soul_Agent/users/default/sessions/session-1/engine/runs/6/view?since=e1')
    expect(el.querySelectorAll('.engine-block')).toHaveLength(4)   // unchanged reply keeps the rendered blocks

    // the run ends: the next view says active=false and the parent stops streaming -> no more polls
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary({ run_state: 'COMPLETED', functional_execution_status: 'PASS' })])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ etag: 'e2', active: false, run: runSummary({ run_state: 'COMPLETED', functional_execution_status: 'PASS' }) }))
      return new Response('not found', { status: 404 })
    })
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    const { app } = mounted[0]
    // simulate the parent flipping `active` off by remounting with active=false on the same session
    app.unmount()
    mounted.pop()
    const el2 = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: false })
    await flush()
    const settled = fetchMock.mock.calls.length
    await vi.advanceTimersByTimeAsync(6500)
    await flush()
    expect(fetchMock.mock.calls.length).toBe(settled)
    expect(el2.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('COMPLETED · PASS')
  })

  it('follows a run whose cache appears a few polls into the turn, unless the viewer pinned another run', async () => {
    vi.useFakeTimers()
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: true })
    await flush()
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('DelegateAnalysis/analysis.FetchData')
    // the host creates cache 7 after the turn started: the list read at turn start only had 6
    const seven = runSummary({ cache_name: '7', trace_id: 't-7', current: { name: 'Start', visit: 1 }, counts: { catalog: 4, completed: 1, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 } })
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([seven, runSummary()])
      if (url.includes('/engine/runs/7/view')) return jsonResponse(view({ etag: 'e7', run: seven, blocks: [] }))
      if (url.includes('/engine/runs/6/view')) return jsonResponse({ etag: 'e1', unchanged: true, active: true })
      return new Response('not found', { status: 404 })
    })
    await vi.advanceTimersByTimeAsync(2100 * 3)
    await flush()
    expect((el.querySelector('[data-testid="engine-run-select"]') as HTMLSelectElement).value).toBe('7')
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('RUNNING · 当前 Start · 1/4 节点')
    // the viewer pins the older run: later re-lists must not pull the selection back to the newest
    const select = el.querySelector('[data-testid="engine-run-select"]') as HTMLSelectElement
    select.value = '6'
    select.dispatchEvent(new Event('change'))
    await flush()
    await vi.advanceTimersByTimeAsync(2100 * 3)
    await flush()
    expect(select.value).toBe('6')
  })

  it('shows an open gate once in the headline even when the host repeats it as the functional status', async () => {
    const waiting = runSummary({ run_state: 'WAITING_USER', functional_execution_status: 'WAITING_USER', current: { name: 'CastHexagram', visit: 1 },
      gate: { state: 'WAITING_USER', question_id: 'q001-abcd', node: 'CastHexagram' }, counts: { catalog: 9, completed: 4, sub_nodes: 0, anomalies: 1, degraded: 0, failed: 0 } })
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([waiting])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ etag: 'e3', run: waiting }))
      return new Response('not found', { status: 404 })
    })
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: false })
    await settle()
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toBe('WAITING_USER · 当前 CastHexagram · 门 q001-abcd · 4/9 节点 · 异常 1')
  })

  it('renders nothing without a session and reports a backend error without throwing', async () => {
    const empty = mount({ appName: 'Soul_Agent', sessionId: null, active: false })
    await settle()
    expect(empty.querySelector('[data-testid="engine-view"]')).toBeNull()
    fetchMock.mockImplementation(async () => new Response('{"detail":"no Execute Engine directory"}', { status: 404 }))
    const failed = mount({ appName: 'Soul_Agent', sessionId: 'session-2', active: false })
    await settle()
    expect(failed.querySelector('.engine-error')?.textContent).toContain('404')
  })
})

describe('EngineView evidence ledger (alpha.22)', () => {
  it('shows the verified ledger headline and the event tail, and flags a broken chain', async () => {
    const evidence = {
      events_total: 3, ok: true, errors: [],
      tail: [
        { sequence: 1, kind: 'commit', node: 'Router.match', at: '2026-09-11T01:00:55Z', entry_hash: 'a'.repeat(64), question_id: null, status: 'PASS', tool_calls: 0, process_verified: 0 },
        { sequence: 2, kind: 'commit', node: 'Start', at: '2026-09-11T01:02:00Z', entry_hash: 'b'.repeat(64), question_id: null, status: 'PASS', tool_calls: 2, process_verified: 1 },
        { sequence: 3, kind: 'final', node: null, at: '2026-09-11T01:32:38Z', entry_hash: 'c'.repeat(64), question_id: null, status: null, tool_calls: 0, process_verified: 0 },
      ],
      summary: { evidence_events: 3, evidence_process_calls: 1, evidence_process_verified: 1, evidence_artifacts: 2, evidence_sources: 0, evidence_governance_match: true },
    }
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary({ run_state: 'COMPLETED', functional_execution_status: 'PASS' })])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ active: false, evidence }))
      return new Response('not found', { status: 404 })
    })
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: false })
    await settle()
    const panel = el.querySelector('[data-testid="engine-evidence"]')
    expect(panel?.textContent).toContain('账本 3 事件 · 链完整 · 进程输出 1/1 引擎哈希 · 工件 2 · 来源 0 · 治理哈希一致')
    expect(panel?.classList.contains('broken')).toBe(false)
    expect(panel?.querySelectorAll('li')).toHaveLength(3)
    expect(panel?.querySelectorAll('li')[1].textContent).toContain('#2 commit · Start · tc 2 (1 hashed) · bbbbbbbbbbbb')

    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary({ run_state: 'COMPLETED' })])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ etag: 'e2', active: false, evidence: { ...evidence, ok: false, errors: ['events[1] entry_hash mismatch'] } }))
      return new Response('not found', { status: 404 })
    })
    const broken = mount({ appName: 'Soul_Agent', sessionId: 'session-2', active: false })
    await settle()
    const panel2 = broken.querySelector('[data-testid="engine-evidence"]')
    expect(panel2?.classList.contains('broken')).toBe(true)
    expect(panel2?.textContent).toContain('链断裂')
    expect(panel2?.textContent).toContain('events[1] entry_hash mismatch')
  })
})

describe('EngineView status bar (doc 51)', () => {
  it('starts collapsed with a status line, remembers the toggle, and opens by itself when the ledger is broken or the chat disagrees', async () => {
    localStorage.removeItem('soulbot:engineViewCollapsed')
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary({ run_state: 'COMPLETED', functional_execution_status: 'PASS' })])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ active: false, run: runSummary({ run_state: 'COMPLETED', functional_execution_status: 'PASS' }) }))
      return new Response('not found', { status: 404 })
    })
    const el = mount({ appName: 'Soul_Agent', sessionId: 'session-1', active: false })
    await settle()
    // doc 52: the view lives in the chat's engine dialog, so it starts expanded; the toggle is remembered
    expect(el.querySelector('[data-testid="engine-view"]')?.classList.contains('collapsed')).toBe(false)
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('COMPLETED · PASS')
    expect(el.querySelector('[data-testid="engine-attention"]')).toBeNull()
    ;(el.querySelector('[data-testid="engine-toggle"]') as HTMLButtonElement).click()
    await nextTick()
    expect(el.querySelector('[data-testid="engine-view"]')?.classList.contains('collapsed')).toBe(true)
    expect(localStorage.getItem('soulbot:engineViewCollapsed')).toBe('true')
    localStorage.removeItem('soulbot:engineViewCollapsed')

    const evidence = { events_total: 3, ok: false, errors: ['events[1] entry_hash mismatch'], tail: [], summary: {} }
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary({ run_state: 'COMPLETED' })])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ etag: 'e2', active: false, evidence }))
      return new Response('not found', { status: 404 })
    })
    const broken = mount({ appName: 'Soul_Agent', sessionId: 'session-2', active: false })
    await settle()
    expect(broken.querySelector('[data-testid="engine-view"]')?.classList.contains('collapsed')).toBe(false)
    expect(broken.querySelector('[data-testid="engine-attention"]')?.textContent).toContain('账本链断裂')
    expect(broken.querySelector('[data-testid="engine-evidence"]')?.textContent).toContain('账本 3 事件 · 链断裂')

    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([runSummary({ run_state: 'COMPLETED' })])
      if (url.includes('/engine/runs/6/view')) return jsonResponse(view({ etag: 'e3', active: false }))
      return new Response('not found', { status: 404 })
    })
    const alerted = mount({ appName: 'Soul_Agent', sessionId: 'session-3', active: false, alert: 2 } as never)
    await settle()
    expect(alerted.querySelector('[data-testid="engine-view"]')?.classList.contains('collapsed')).toBe(false)
    expect(alerted.querySelector('[data-testid="engine-attention"]')?.textContent).toBe('聊天区 2 块与引擎原文不一致')
  })
})
