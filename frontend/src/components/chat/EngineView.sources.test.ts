// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import EngineView from './EngineView.vue'
import ChatMessage from './ChatMessage.vue'
import type { EngineBlock, EngineRunSummary } from '@/types'
import { mergeRefBlocks } from '@/utils/refBlocks'

const run = (source_id: string, read_only = false) => ({ cache_name: '1', source_id, trace_id: 'trace-' + source_id,
  read_only, session_id: 's', run_state: 'COMPLETED', status: 'completed', functional_execution_status: 'PASS',
  program: { name: 'Same program' }, current: null, gate: {}, counts: {catalog: 1, completed: 1, sub_nodes: 0,
    anomalies: 0, degraded: 0, failed: 0} }) as unknown as EngineRunSummary
const text = (source: string) => `■ NODE — [1/1] Start\n· Node State: COMMITTED · kind business · visit 1\n· Report:\nORIGINAL-${source}\n· Align Axiom 0: Human Sovereignty and Wellbeing.`
const block = (source: string) => ({ file: '_public/node.02.Start.v1.txt', kind: 'node', ordinal: 1, node: 'Start', visit: 1,
  text: text(source), sha256: source, mtime: '2026-10-27T12:00:00Z', bytes: 200, truncated: false }) as EngineBlock
const wait = async () => { await new Promise(r => setTimeout(r, 30)); await nextTick() }
afterEach(() => { document.body.innerHTML = ''; vi.unstubAllGlobals(); localStorage.clear() })

describe('same-number historical origins', () => {
  it('selects each same-cache run with its exact source and trace, without changing labels', async () => {
    const rows = [run('package'), run('directory', true)]
    const requests: URL[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost'); requests.push(url)
      const source = url.searchParams.get('source_id')!
      const result = url.pathname.endsWith('/runs') ? rows : { etag: source, active: false, unchanged: false,
        run: rows.find(r => r.source_id === source), catalog: [], blocks: [block(source)], evidence: null }
      return new Response(JSON.stringify(result))
    }))
    const el = document.createElement('div'); document.body.append(el)
    const app = createApp(EngineView, { appName: 'demo', sessionId: 's', active: false })
    app.use(createPinia()); app.mount(el); await wait()
    expect(el.textContent).toContain('ORIGINAL-package')
    const select = el.querySelector('[data-testid="engine-run-select"]') as HTMLSelectElement
    expect(select.options).toHaveLength(2)
    expect(select.options[0]!.value).not.toBe(select.options[1]!.value)
    expect(select.options[0]!.text).toBe(select.options[1]!.text)
    select.value = select.options[1]!.value; select.dispatchEvent(new Event('change')); await wait()
    expect(el.textContent).toContain('ORIGINAL-directory')
    expect(el.textContent).not.toContain('ORIGINAL-package')
    const last = requests.filter(url => url.pathname.endsWith('/view')).at(-1)!
    expect(last.searchParams.get('source_id')).toBe('directory')
    expect(last.searchParams.get('trace_id')).toBe('trace-directory')
    app.unmount()
  })
  it('renders both identical reference strings from separate maps with no cross-contamination', async () => {
    const old = { cache_name: '1', source_id: 'directory', trace_id: 'old' }
    const current = { cache_name: '1', source_id: 'package', trace_id: 'new' }
    const initial = mergeRefBlocks(new Map(), '1', [block('OLD')], old)!
    const map = mergeRefBlocks(initial, '1', [block('NEW')], current)!
    for (const [origin, yes, no] of [[old, 'OLD', 'NEW'], [current, 'NEW', 'OLD']] as const) {
      const el = document.createElement('div'); document.body.append(el)
      const app = createApp(ChatMessage, { type: 'agent', author: 'demo', text: '⟦engine:1/node.02.Start.v1.txt⟧',
        refBlocks: map, engineSource: origin })
      app.mount(el); await nextTick()
      expect(el.textContent).toContain('ORIGINAL-' + yes)
      expect(el.textContent).not.toContain('ORIGINAL-' + no)
      app.unmount()
    }
  })
  it('cannot end a current run while viewing a stopped historical source', async () => {
    const rows = [run('package'), run('directory', true)]
    rows.forEach(row => { row.stopped = true; row.run_state = 'RUNNING' })
    const fetcher = vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost')
      const source = url.searchParams.get('source_id')!
      return new Response(JSON.stringify(url.pathname.endsWith('/runs') ? rows : {
        etag: source, active: false, unchanged: false,
        run: rows.find(r => r.source_id === source), catalog: [], blocks: [block(source)], evidence: null,
      }))
    })
    vi.stubGlobal('fetch', fetcher)
    const el = document.createElement('div'); document.body.append(el)
    const app = createApp(EngineView, { appName: 'demo', sessionId: 's', active: false })
    app.use(createPinia()); app.mount(el); await wait()
    expect((el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement).disabled).toBe(false)
    const select = el.querySelector('select') as HTMLSelectElement
    select.value = select.options[1]!.value; select.dispatchEvent(new Event('change')); await wait()
    const button = el.querySelector('[data-testid="engine-end-stopped"]') as HTMLButtonElement
    expect(button.disabled).toBe(true)
    button.click(); await nextTick()
    expect(fetcher.mock.calls.every(([url]) => !url.endsWith('/end'))).toBe(true)
    app.unmount()
  })
})
