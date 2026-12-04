/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import { useAgentStore } from '@/stores/agent'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value))
type Fault = 'active-first' | 'active-second' | 'detail' | 'list' | 'healthy'

async function mountHistory(fault: Fault, functional = 'PASS', initiallyFailing = false) {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'same', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner', title: 'same session', created_at: 1, last_update_time: 2 }
  const saved = { id: 'saved', author: 'Owner', invocation_id: 'complete', partial: false, content: { parts: [{ text: 'ALREADY_VISIBLE_SAVED_BODY' }] } }
  const run = { run_id: 'completed', invocation_id: 'complete', status: 'COMPLETED', functional_status: functional,
    functional_error_code: functional === 'FAIL' ? 'SYNTHETIC_ENGINE_FATAL' : null, last_seq: 1, started_at: 1, ended_at: 2 }
  let refreshing = initiallyFailing, activeReads = 0
  const requests: { url: string; method: string }[] = []
  const failure = () => new Response('temporary history metadata unavailable', { status: 503 })
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Owner', 'Other']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (url.endsWith('/active-run')) {
      const n = refreshing ? ++activeReads : 0
      return Promise.resolve(refreshing && (fault === 'active-first' && n === 1 || fault === 'active-second' && n === 2) ? failure() : json(null))
    }
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(refreshing && fault === 'list' ? failure() : json([run]))
    if (/\/sessions\/(same|other)$/.test(url)) return Promise.resolve(refreshing && fault === 'detail' ? failure() : json({ ...session, state: {}, events: [saved] }))
    throw new Error('Unexpected synthetic GET ' + url)
  }))
  const shown = ref(true), pinia = createPinia(), el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(KeepAlive, null, { default: () => shown.value ? h(ChatView) : h('div', 'different tab') }) })
  app.use(pinia); app.mount(el); mounted.push({ app, el })
  const beginFailure = () => { refreshing = true; activeReads = 0 }
  const reactivate = async () => { shown.value = false; await nextTick(); beginFailure(); shown.value = true; await nextTick() }
  return { el, reactivate, beginFailure, store: useSessionStore(pinia), agent: useAgentStore(pinia), requests }
}

it.each(['active-first', 'active-second', 'detail', 'list'] as const)('keeps previously displayed same-identity history and status after reactivation %s fails', async fault => {
  const view = await mountHistory(fault)
  await vi.waitFor(() => expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY'))
  const status = view.el.querySelector('[data-testid="status-bar"]')?.textContent
  await view.reactivate()
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]') ?? view.el.querySelector('.msg.error')).not.toBeNull())
  expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY')
  expect(view.el.querySelector('.msg.error')).toBeNull()
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull()
  expect(view.el.querySelector('[data-testid="status-bar"]')?.textContent).toBe(status)
  expect(view.requests.every(row => row.method === 'GET')).toBe(true)
})

it.each(['PARTIAL', 'FAIL'])('preserves actual %s and saved body rather than improving it during a failed refresh', async functional => {
  const view = await mountHistory('detail', functional)
  await vi.waitFor(() => expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY'))
  expect(view.el.querySelector('[data-testid="status-bar"]')?.textContent).toContain(functional === 'FAIL' ? 'failed' : 'partial')
  const status = view.el.querySelector('[data-testid="status-bar"]')?.textContent
  await view.reactivate()
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]') ?? view.el.querySelector('.msg.error')).not.toBeNull())
  expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY')
  expect(view.el.querySelector('[data-testid="status-bar"]')?.textContent).toBe(status)
})

it.each(['session', 'app'] as const)('does not preserve A body on a different %s initial failure', async changed => {
  const view = await mountHistory('active-first')
  await vi.waitFor(() => expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY'))
  view.beginFailure()
  if (changed === 'session') view.store.selectSession('other')
  else view.agent.selectAgent('Other')
  await vi.waitFor(() => expect(view.el.querySelector('.msg.error')).not.toBeNull())
  expect(view.el.textContent).not.toContain('ALREADY_VISIBLE_SAVED_BODY')
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})

it('still reports an initial metadata failure when no history was previously displayed', async () => {
  const view = await mountHistory('active-first', 'PASS', true)
  await vi.waitFor(() => expect(view.el.querySelector('.msg.error')).not.toBeNull())
  expect(view.el.textContent).not.toContain('ALREADY_VISIBLE_SAVED_BODY')
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
})

it('refreshes the same history normally without a spurious warning', async () => {
  const view = await mountHistory('healthy')
  await vi.waitFor(() => expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY'))
  await view.reactivate(); await new Promise(resolve => setTimeout(resolve, 30))
  expect(view.el.textContent).toContain('ALREADY_VISIBLE_SAVED_BODY')
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(view.el.querySelector('.msg.error')).toBeNull()
})
