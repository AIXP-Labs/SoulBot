/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'

const mounted: Array<{app: App; el: HTMLElement}> = []
const json = (value: unknown) => new Response(JSON.stringify(value), {headers: {'Content-Type': 'application/json'}})
class FakeEventSource { close() {} }
afterEach(() => {
  for (const {app, el} of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})

describe('a137 human-ended chat status', () => {
  it.each(['human_termination', 'fatal', null])('preserves %s status without replay or mutation', async kind => {
    const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'session-1']])
    Object.defineProperty(window, 'localStorage', {configurable: true, value: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key),
    }})
    vi.stubGlobal('EventSource', FakeEventSource)
    const session = {id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent', title: 'ended history', created_at: 1, last_update_time: 2}
    const run = {cache_name: '144', trace_id: 't', session_id: 'session-1', engine_version: '7.0.0-alpha.136',
      run_state: 'ABANDONED', functional_execution_status: 'FAIL', current: null,
      termination: kind ? {kind, by: 'human', at: '2026-10-04T03:29:53Z'} : null,
      gate: {state: 'CLEAR', question_id: null, node: null}, counts: {catalog: 3, completed: 1, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0}}
    const request = vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const url = String(input)
      expect(options?.method ?? 'GET').toBe('GET')
      if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(json({cli_name: 'codex_cli'}))
      if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
      if (url.endsWith('/active-run')) return Promise.resolve(json(null))
      if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([]))
      if (url.endsWith('/sessions/session-1')) return Promise.resolve(json({...session, state: {}, events: []}))
      if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([run]))
      if (url.includes('/engine/runs/144/view')) return Promise.resolve(json({etag: 'e', active: false, run, catalog: [], blocks: []}))
      return Promise.resolve(new Response('not found', {status: 404}))
    })
    vi.stubGlobal('fetch', request)
    const el = document.createElement('div'); document.body.append(el)
    const app = createApp(ChatView); app.use(createPinia()); app.mount(el); mounted.push({app, el})
    await vi.waitFor(() => expect(el.textContent).toContain('上次运行'))
    const button = el.querySelector('[data-testid="btn-engine"]') ?? el.querySelector('[title^="打开引擎视图"]')
    if (kind === 'human_termination') {
      expect(el.textContent).toContain('上次运行 已按你的决定结束')
      expect(button?.getAttribute('title')).toContain('已按你的决定结束')
      expect(button?.getAttribute('title')).not.toContain('FAIL')
    } else {
      expect(el.textContent).toContain('上次运行 ABANDONED · FAIL')
      expect(button?.getAttribute('title')).toContain('FAIL')
    }
    expect(request.mock.calls.some(([url]) => String(url).includes('/runs/') && String(url).includes('/events'))).toBe(false)
  })
})
