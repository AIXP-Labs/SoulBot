/** @vitest-environment jsdom */

// 04 series doc 176: the chat's bottom bar used to count catalog ordinals from zero over the top-level entries ("[13/12]");
// the position now comes from the PLAN block the engine wrote for the current occurrence, the headline counts each track
// apart, and the view hands the run clock (start, gate waiting, server/client offset) to the chat for the running total.
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import EngineView, { type EngineViewState } from './EngineView.vue'
import fx from '@/utils/__fixtures__/alpha84_track_blocks.json'
import type { EngineBlock, EngineRunSummary, EngineRunView } from '@/types'

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

const SUB = 'DelegateAnalysis/analysis.MacroContext'

function run(over: Partial<EngineRunSummary> = {}): EngineRunSummary {
  return {
    cache_name: '9', trace_id: 't-9', session_id: 'session-1', engine_version: '7.0.0-alpha.84',
    run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', failure_code: null, terminal_reason: null,
    started_at: '2026-09-21T16:31:43.786Z', updated_at: '2026-09-21T16:40:00.000Z', user_language: 'zh',
    program: { name: 'stock_analyzer', entry_file: 'main.aisop.json' }, route: 'soulbot_stock_analyzer_aiap',
    current: { name: SUB, visit: 1 }, gate: { state: 'CLEAR', question_id: null, node: null },
    counts: { catalog: 12, completed: 7, sub_nodes: 2, anomalies: 0, degraded: 0, failed: 0,
      tracks: { main: { planned: 7, committed: 3 }, sub: { planned: 2, committed: 1 }, engine: { planned: 3, committed: 2 } } },
    timing: { started_at: '2026-09-21T16:31:43.786Z', ended_at: null, wall_ms: null, human_wait_ms: 4300 },
    ...over,
  }
}

function block(file: string, kind: EngineBlock['kind'], node: string, text: string): EngineBlock {
  return { file, kind, ordinal: 8, node, visit: 1, question_id: null, bytes: text.length, sha256: 'a'.repeat(64), mtime: '2026-09-21T16:40:00.000Z', truncated: false, text }
}

function view(over: Partial<EngineRunView> = {}): EngineRunView {
  return { etag: 'e1', unchanged: false, active: true, server_time: new Date(Date.now() + 90_000).toISOString(), run: run(), catalog: [], accounting: null,
    anomalies: [], call_stack: [], blocks: [block('_public/plan.08.sub.analysis.MacroContext.v1.txt', 'plan', SUB, fx.sub_plan)], final_answer: null, ...over }
}

const mounted: Array<{ app: App; container: HTMLDivElement }> = []
let states: EngineViewState[] = []

function mount() {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(EngineView, { appName: 'Soul_Agent', sessionId: 'session-1', active: false, onState: (s: EngineViewState) => states.push(s) })
  app.use(createPinia())
  app.mount(container)
  mounted.push({ app, container })
  return container
}

async function settle() {
  for (let i = 0; i < 6; i += 1) {
    await new Promise(resolve => setTimeout(resolve, 5))
    await nextTick()
  }
}

function serve(payload: EngineRunView) {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([payload.run])
    if (url.includes('/engine/runs/9/view')) return jsonResponse(payload)
    return new Response('not found', { status: 404 })
  }))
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

describe('EngineView (doc 176)', () => {
  it('hands the chat the label the engine wrote on the current node\'s PLAN, and the run clock', async () => {
    serve(view())
    mount()
    await settle()
    const last = states[states.length - 1]
    expect(last.current).toEqual({ name: SUB, visit: 1, label: '4.2' })
    expect(last.timing?.startedAt).toBe('2026-09-21T16:31:43.786Z')
    expect(last.timing?.humanWaitMs).toBe(4300)
    expect(last.timing?.wallMs).toBeNull()
    expect(Math.abs((last.timing?.clockOffsetMs ?? 0) - 90_000)).toBeLessThan(5_000)   // server clock 90 s ahead of this client
  })

  it('shows no position rather than a wrong one while the PLAN block has not arrived', async () => {
    serve(view({ blocks: [] }))
    mount()
    await settle()
    expect(states[states.length - 1].current).toEqual({ name: SUB, visit: 1, label: null })
  })

  it('labels an engine node without a PLAN block (final) as engine', async () => {
    const catalog = [{ name: 'final', kind: 'engine' as const, ordinal: 9, parent: null, depth: 0, status: 'ACTIVE', elapsed_ms: null, active_elapsed_ms: null, logical_tool_calls: 0, sources_count: 0, module: null }]
    serve(view({ blocks: [], catalog, run: run({ current: { name: 'final', visit: 1 } }) }))
    mount()
    await settle()
    expect(states[states.length - 1].current).toEqual({ name: 'final', visit: 1, label: 'engine' })
  })

  it('counts each track apart in the headline', async () => {
    serve(view())
    const el = mount()
    await settle()
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toBe(`RUNNING · 当前 ${SUB} · 主节点 3/7 · 子节点 1 · 引擎节点 2`)
  })

  it('keeps the earlier headline for a host that sends no tracks', async () => {
    const old = run()
    delete (old.counts as { tracks?: unknown }).tracks
    serve(view({ run: old }))
    const el = mount()
    await settle()
    expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('7/12 节点 · 子节点 2')
  })
})
