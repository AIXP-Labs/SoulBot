/** @vitest-environment jsdom */
import { createApp, h, nextTick, reactive, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import EngineView from './EngineView.vue'
import { useEngineStore } from '@/stores/engine'
import { runKey } from '@/utils/engineSource'
import type { EngineRunSummary, EngineRunView } from '@/types'

const mounted: { app: App; el: HTMLElement }[] = []
const releases: (() => void)[] = []
afterEach(async () => { for (const release of releases.splice(0)) release(); await nextTick(); for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.restoreAllMocks() })
const settle = async () => { for (let i = 0; i < 6; ++i) { await new Promise(resolve => setTimeout(resolve, 5)); await nextTick() } }
function deferred<T>() { let resolve!: (value: T) => void, reject!: (error: Error) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no }); return { promise, resolve, reject } }
const summary = (sid: string, old = false) => ({ cache_name: old ? '0' : sid === 'A' ? '1' : '2', source_id: 'package', trace_id: 'trace-' + sid + (old ? '-old' : ''), session_id: sid,
  run_state: 'INTERRUPTED', functional_execution_status: 'PARTIAL', stopped: true, status: 'running', program: { name: 'Run' + sid },
  current: { name: 'Node' + sid + (old ? 'Old' : ''), visit: 1 }, read_only: old,
  counts: { catalog: 1, completed: 0, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 } }) as EngineRunSummary

async function mount() {
  const pinia = createPinia(), store = useEngineStore(pinia), operations: ReturnType<typeof deferred<{ status: string; cache_name: string; stop_id: null; run_state: string }>>[] = []
  const list = vi.spyOn(store, 'listRuns').mockImplementation(async (_app, sid) => [summary(sid), summary(sid, true)])
  vi.spyOn(store, 'getView').mockImplementation(async (_app, sid, cache) => ({ etag: sid + cache, unchanged: false, active: false,
    run: summary(sid, cache === '0'), blocks: [], catalog: [] }) as EngineRunView)
  const mutation = vi.spyOn(store, 'endStoppedRun').mockImplementation(() => { const item = deferred<{ status: string; cache_name: string; stop_id: null; run_state: string }>(); operations.push(item)
    releases.push(() => item.resolve({ status: 'ended', cache_name: '1', stop_id: null, run_state: 'ABANDONED' })); return item.promise })
  const props = reactive({ appName: 'Owner', sessionId: 'A', active: false }), el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(EngineView, props) }); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('[data-testid="engine-end-stopped"]')).not.toBeNull())
  const begin = async () => { (el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).click(); await nextTick()
    ;(el.querySelector('.modal-card .btn-danger') as HTMLButtonElement).click(); await settle() }
  const switchB = async () => { props.sessionId = 'B'; await vi.waitFor(() => expect(el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NodeB')) }
  return { el, props, app, operations, mutation, list, begin, switchB }
}

it('does not show a previous session end error in the current session', async () => {
  const view = await mount(); await view.begin(); await view.switchB()
  view.operations[0]!.reject(new Error('ONLY_A_END_FAILURE')); await settle()
  expect(view.mutation).toHaveBeenCalledWith('Owner', 'A')
  expect(view.el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NodeB')
  expect(view.el.querySelector('.engine-error')).toBeNull()
})

it('does not start a new-session refresh from a previous session successful mutation', async () => {
  const view = await mount(); await view.begin(); await view.switchB()
  const reads = view.list.mock.calls.length
  view.operations[0]!.resolve({ status: 'ended', cache_name: '1', stop_id: null, run_state: 'ABANDONED' }); await settle()
  expect(view.list).toHaveBeenCalledTimes(reads)
  expect(view.el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NodeB')
})

it('releases old UI ownership on identity change, and an old finally cannot clear a new pending operation', async () => {
  const view = await mount(); await view.begin(); await view.switchB()
  expect((view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false)
  await view.begin(); expect(view.mutation.mock.calls).toEqual([['Owner', 'A'], ['Owner', 'B']])
  view.operations[0]!.reject(new Error('OLD_A')); await settle()
  expect((view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(true)
  expect(view.el.querySelector('[role="alertdialog"]')).not.toBeNull()
  expect(view.el.querySelector('.engine-error')).toBeNull()
  view.operations[1]!.reject(new Error('CURRENT_B')); await settle()
  expect(view.el.querySelector('.engine-error')?.textContent).toContain('CURRENT_B')
})

it('does not close a new identity confirmation when the old operation finishes', async () => {
  const view = await mount(); await view.begin(); await view.switchB()
  expect((view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false)
  ;(view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).click(); await nextTick()
  expect(view.el.querySelector('[role="alertdialog"]')).not.toBeNull()
  view.operations[0]!.resolve({ status: 'ended', cache_name: '1', stop_id: null, run_state: 'ABANDONED' }); await settle()
  expect(view.el.querySelector('[role="alertdialog"]')).not.toBeNull()
})

it('invalidates an end result when selecting a different source-qualified history in the same session', async () => {
  const view = await mount(); await view.begin()
  const select = view.el.querySelector('[data-testid="engine-run-select"]') as HTMLSelectElement
  select.value = runKey(summary('A', true)); select.dispatchEvent(new Event('change')); await settle()
  expect(view.el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NodeAOld')
  view.operations[0]!.reject(new Error('OLD_SELECTION_A')); await settle()
  expect(view.el.querySelector('.engine-error')).toBeNull()
})

it('guards the continuation after a successful mutation while its own refresh awaits', async () => {
  const view = await mount(); await view.begin()
  const oldRefresh = deferred<EngineRunSummary[]>()
  view.list.mockImplementationOnce(() => oldRefresh.promise)
  view.operations[0]!.resolve({ status: 'ended', cache_name: '1', stop_id: null, run_state: 'ABANDONED' }); await settle()
  await view.switchB()
  expect((view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false)
  await view.begin()
  oldRefresh.resolve([summary('A')]); await settle()
  expect(view.el.querySelector('[data-testid="engine-headline"]')?.textContent).toContain('NodeB')
  expect((view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(true)
  expect(view.el.querySelector('[role="alertdialog"]')).not.toBeNull()
})

it('preserves a real current-context error and permits another explicit attempt', async () => {
  const view = await mount(); await view.begin(); view.operations[0]!.reject(new Error('CURRENT_A')); await settle()
  expect(view.el.querySelector('.engine-error')?.textContent).toContain('CURRENT_A')
  expect((view.el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false)
  expect(view.el.querySelector('[role="alertdialog"]')).toBeNull()
  await view.begin(); expect(view.mutation).toHaveBeenCalledTimes(2)
})

it('does not send the same pending explicit confirmation twice', async () => {
  const view = await mount(); await view.begin()
  ;(view.el.querySelector('.modal-card .btn-danger') as HTMLButtonElement).click(); await settle()
  expect(view.mutation).toHaveBeenCalledTimes(1)
})

it('does not show an end failure after changing the app even when the session id is the same', async () => {
  const view = await mount(); await view.begin(); view.props.appName = 'Other'; await settle()
  expect(view.list).toHaveBeenLastCalledWith('Other', 'A', 20, expect.any(AbortSignal))
  view.operations[0]!.reject(new Error('ONLY_OWNER_APP_FAILURE')); await settle()
  expect(view.mutation).toHaveBeenCalledWith('Owner', 'A')
  expect(view.el.querySelector('.engine-error')).toBeNull()
})

it('does not refresh a completed end operation after the view owner unmounts', async () => {
  const view = await mount(); await view.begin()
  const reads = view.list.mock.calls.length
  mounted.splice(mounted.findIndex(row => row.app === view.app), 1)
  view.app.unmount(); view.el.remove()
  view.operations[0]!.resolve({ status: 'ended', cache_name: '1', stop_id: null, run_state: 'ABANDONED' }); await settle()
  expect(view.list).toHaveBeenCalledTimes(reads)
})
