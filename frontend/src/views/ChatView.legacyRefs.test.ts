/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from '@/stores/session'
import ChatView from './ChatView.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
const session = { id: 'history', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 'history', created_at: 1, last_update_time: 2 }
const finalEvent = { author: 'Soul_Agent', invocation_id: 'old', timestamp: 3, content: { role: 'model', parts: [{ text: '⟦engine:1/final_answer.txt⟧' }] } }
const callback = { author: 'Soul_Agent', invocation_id: 'old', internal: false, content: null, partial: false,
  actions: { state_delta: { __soulbot_engine_functional_outcome__: { cache_name: '1', trace_id: 'old-trace',
    functional_status: 'PASS', functional_error_code: null, provenance_owner: 'execute_engine_after_agent_callback' } } } }
const mounted: Array<{ app: App; el: HTMLElement }> = []

beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'history']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (k: string) => values.get(k) ?? null,
    setItem: (k: string, v: string) => values.set(k, v), removeItem: (k: string) => values.delete(k) } })
  vi.stubGlobal('EventSource', class { close() {} })
})
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})

async function mountHistory(events: unknown[], mode: number | 'network' | 'late' | 'recover' = 200) {
  let referenceAttempts = 0
  let finish!: (r: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  const request = vi.fn((input: RequestInfo | URL, opts?: RequestInit): Promise<Response> => {
    const url = String(input)
    expect(opts?.method ?? 'GET').toBe('GET')
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'claude_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'next' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([{ run_id: 'completed', invocation_id: 'old', status: 'COMPLETED', last_seq: 8, functional_status: 'PASS' }]))
    if (url.endsWith('/sessions/history')) return Promise.resolve(json({ ...session, state: {}, events }))
    if (url.endsWith('/sessions/next')) return Promise.resolve(json({ ...session, id: 'next', state: {}, events: [{ author: 'Soul_Agent', invocation_id: 'next', content: { parts: [{ text: 'NEXT SESSION ORIGINAL' }] } }] }))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.includes('/engine/runs/1/view')) {
      referenceAttempts += 1
      if (mode === 'network') return Promise.reject(new Error('network failed'))
      if (mode === 'recover' && referenceAttempts === 1) return Promise.reject(new Error('transient network failure'))
      if (mode === 'late') return pending
      return Promise.resolve(json({ etag: 'one', unchanged: false, active: false,
        run: { cache_name: '1', source_id: 'predecessor', trace_id: 'old-trace', read_only: true },
        blocks: [{ kind: 'final', file: '_public/final_answer.txt', text: fx.final, sha256: 'a'.repeat(64), mtime: '2026-10-01T00:00:03Z' }] }, typeof mode === 'number' ? mode : 200))
    }
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia(); const app = createApp(ChatView); app.use(pinia); app.mount(el)
  mounted.push({ app, el })
  return { el, request, finish, store: useSessionStore(pinia) }
}

describe('saved legacy references', () => {
  it('expands an actual ordinary callback with its exact trace, read-only, without a model or journal replay', async () => {
    const { el, request } = await mountHistory([finalEvent, callback])
    await vi.waitFor(() => expect(el.querySelector('.msg.agent .eb-source')?.textContent).toContain('final_answer.txt'))
    const refs = request.mock.calls.filter(([u]) => String(u).includes('/engine/runs/1/view'))
    expect(refs.some(([u]) => String(u).includes('trace_id=old-trace'))).toBe(true)
    expect(el.querySelectorAll('[data-testid="eb-ref-pending"]')).toHaveLength(0)
    expect(request.mock.calls.some(([u]) => /\/runs\/[^/]+\/events/.test(String(u)))).toBe(false)
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)
  })
  it('does not adopt the latest run for a truly unbound old message', async () => {
    const { el } = await mountHistory([finalEvent])
    await vi.waitFor(() => expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('来源未核实'))
    expect(el.querySelector('.msg.agent .eb-source')).toBeNull()
  })
  it.each([404, 409, 'network'] as const)('shows a finite error instead of a permanent spinner for %s', async mode => {
    const { el } = await mountHistory([finalEvent, callback], mode)
    await vi.waitFor(() => expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('读取失败'))
    expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).not.toContain('加载中')
  })
  it('preserves bounded automatic recovery after a transient read failure', async () => {
    const { el, request } = await mountHistory([finalEvent, callback], 'recover')
    await vi.waitFor(() => expect(el.querySelector('.msg.agent .eb-source')?.textContent).toContain('final_answer.txt'), { timeout: 6000 })
    expect(request.mock.calls.filter(([u]) => String(u).includes('/engine/runs/1/view')).length).toBeGreaterThan(1)
  })
  it('discards a reference response after switching session', async () => {
    const { el, request, store, finish } = await mountHistory([finalEvent, callback], 'late')
    await vi.waitFor(() => expect(request.mock.calls.some(([u]) => String(u).includes('/engine/runs/1/view'))).toBe(true))
    store.selectSession('next')
    await vi.waitFor(() => expect(el.textContent).toContain('NEXT SESSION ORIGINAL'))
    finish(json({ etag: 'late', unchanged: false, active: false, run: { source_id: 'predecessor', trace_id: 'old-trace' }, blocks: [{ kind: 'final', file: '_public/final_answer.txt', text: 'OLD RESPONSE MUST NOT APPEAR' }] }))
    await nextTick()
    expect(el.textContent).not.toContain('OLD RESPONSE MUST NOT APPEAR')
  })
})
