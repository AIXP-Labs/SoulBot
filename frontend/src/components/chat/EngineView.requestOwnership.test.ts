/** @vitest-environment jsdom */
import { createApp, h, nextTick, reactive, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import EngineView from './EngineView.vue'
import { useEngineStore } from '@/stores/engine'
import type { EngineRunSummary, EngineRunView } from '@/types'

const json = (value: unknown) => new Response(JSON.stringify(value))
const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const summary = (cache: string, name: string, sid = 'synthetic') => ({ cache_name: cache, source_id: 'package', trace_id: `trace-${cache}`, session_id: sid,
  run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', program: { name }, current: { name, visit: 1 },
  gate: {}, counts: { catalog: 1, completed: 0, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 } })
async function settle() { for (let i = 0; i < 8; i++) { await new Promise(resolve => setTimeout(resolve, 5)); await nextTick() } }
function mount() {
  const props = reactive({ appName: 'Owner', sessionId: 'synthetic', active: false })
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(EngineView, props) }); app.use(createPinia()); app.mount(el); mounted.push({ app, el }); return { props, el, app }
}

it.each(['old-success', 'old-error'])('retains the newer same-session list against %s and its continuation', async outcome => {
  let resolveOld!: (response: Response) => void, reads = 0
  const old = summary('1', 'OldRun'), current = summary('2', 'NewRun'), requests: string[] = [], signals: (AbortSignal | undefined)[] = []
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input); requests.push(url)
    if (url.includes('/engine/runs?')) {
      signals.push(init?.signal ?? undefined)
      if (++reads === 1) return new Promise<Response>(resolve => { resolveOld = resolve }) // Deliberately ignores abort: ownership must also guard.
      return Promise.resolve(json([current, old]))
    }
    const row = url.includes('/runs/2/') ? current : old
    return Promise.resolve(json({ etag: row.trace_id, unchanged: false, active: true, run: row, catalog: [], blocks: [] }))
  }))
  const { el, props } = mount(); await settle(); props.active = true; await settle()
  expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NewRun')
  const before = requests.filter(url => url.includes('/view')).length
  resolveOld(outcome === 'old-success' ? json([old]) : new Response('old failure', { status: 503 })); await settle()
  expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NewRun')
  expect(el.textContent).not.toContain('old failure')
  expect(requests.filter(url => url.includes('/view'))).toHaveLength(before)
  expect(signals[0]?.aborted).toBe(true)
})

it('still discards late success from the previous session', async () => {
  let resolveOld!: (response: Response) => void
  const old = summary('1', 'OldRun'), current = summary('2', 'NewRun', 'other')
  vi.stubGlobal('fetch', vi.fn((input: string) => {
    const url = String(input)
    if (url.includes('/sessions/synthetic/engine/runs?')) return new Promise<Response>(resolve => { resolveOld = resolve })
    if (url.includes('/engine/runs?')) return Promise.resolve(json([current]))
    return Promise.resolve(json({ etag: 'new', unchanged: false, active: false, run: current, catalog: [], blocks: [] }))
  }))
  const { el, props } = mount(); await settle(); props.sessionId = 'other'; await settle()
  resolveOld(json([old])); await settle()
  expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NewRun')
})

it('does not continue an aborted list read after unmount', async () => {
  let resolveOld!: (response: Response) => void, signal: AbortSignal | undefined
  const request = vi.fn((_input: string, init?: RequestInit) => {
    signal = init?.signal ?? undefined
    return new Promise<Response>(resolve => { resolveOld = resolve })
  })
  vi.stubGlobal('fetch', request)
  const row = mount(); await settle(); row.app.unmount(); row.el.remove(); mounted.splice(mounted.findIndex(entry => entry.app === row.app), 1)
  resolveOld(json([summary('1', 'OldRun')])); await settle()
  expect(signal?.aborted).toBe(true); expect(request).toHaveBeenCalledTimes(1)
})

it('rechecks the list lease in the refresh continuation after that list has already resolved', async () => {
  const pinia = createPinia(), store = useEngineStore(pinia)
  const old = summary('1', 'OldRun') as EngineRunSummary, current = summary('2', 'NewRun') as EngineRunSummary
  const viewReads: string[] = []
  let reads = 0, refresh!: () => Promise<void>
  vi.spyOn(store, 'listRuns').mockImplementation(() => {
    if (++reads !== 1) return Promise.resolve([current, old])
    // Resolve the first await so its list commits, then start another refresh
    // before the first caller resumes. The response check alone is too early.
    return { then(resolve: (rows: EngineRunSummary[]) => void) {
      resolve([old]); queueMicrotask(() => { void refresh() })
    } } as unknown as Promise<EngineRunSummary[]>
  })
  vi.spyOn(store, 'getView').mockImplementation(async (_app, _session, cache) => {
    viewReads.push(cache)
    return { etag: 'new', unchanged: false, active: false, run: cache === '2' ? current : old,
      blocks: [], catalog: [] } as EngineRunView
  })
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(EngineView, { appName: 'Owner', sessionId: 'synthetic', active: false }); app.use(pinia)
  const exposed = app.mount(el) as unknown as { refresh: () => Promise<void> }; refresh = exposed.refresh; mounted.push({ app, el })
  await settle()
  expect(viewReads).toEqual(['2'])
  expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NewRun')
})
