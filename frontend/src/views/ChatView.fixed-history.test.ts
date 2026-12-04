/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from '@/stores/session'
import ChatView from './ChatView.vue'

const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'fixed history', created_at: 1, last_update_time: 2 }
const mounted: { app: App; container: HTMLElement }[] = []
class FakeEventSource { close() {} }
beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'session-1']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', FakeEventSource)
})
afterEach(() => {
  for (const { app, container } of mounted.splice(0)) { app.unmount(); container.remove() }
  vi.unstubAllGlobals()
})

async function mountHistory(status = 'COMPLETED', detail?: Promise<Response>, functionalStatus = 'PASS') {
  const request = vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
    const url = String(input)
    expect(options?.method ?? 'GET').toBe('GET')
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'claude_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'session-2' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([{
      run_id: 'done', invocation_id: 'turn-1', status, last_seq: 10787, functional_status: functionalStatus,
    }]))
    if (url.endsWith('/sessions/session-1') && detail) return detail
    if (/\/sessions\/session-[12]$/.test(url)) return Promise.resolve(json({ ...session, state: {}, events: [
      { author: 'user', invocation_id: 'turn-1', content: { parts: [{ text: 'saved request' }] } },
      { author: 'Soul_Agent', invocation_id: 'turn-1', timestamp: 2, content: { parts: [
        { text: 'SAVED-FIRST\n' }, { text: 'retained thought', thought: true },
        { text: url.includes('session-2') ? 'NEW-SESSION-COMPLETE' : 'SAVED-FINAL-COMPLETE' },
      ] } },
    ] }))
    if (url.includes('/runs/done/events')) throw new Error('Completed history MUST NOT fetch journal events')
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const container = document.createElement('div'); document.body.append(container)
  const pinia = createPinia(); const app = createApp(ChatView); app.use(pinia); app.mount(container)
  mounted.push({ app, container })
  return { container, request, store: useSessionStore(pinia) }
}

describe('fixed saved records', () => {
  it.each(['COMPLETED', 'FAILED', 'CANCELLED', 'INTERRUPTED'])('%s displays saved content without reading any journal', async status => {
    const { container, request } = await mountHistory(status)
    await vi.waitFor(() => expect(container.textContent).toContain('SAVED-FINAL-COMPLETE'))
    expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
    expect(container.querySelector('.msg.agent [data-testid="msg-thinking"]')?.textContent).toContain('retained thought')
    expect(container.querySelector('[data-testid="btn-stop"]')).toBeNull()
    expect(container.querySelector('.status-bar.streaming')).toBeNull()
    expect(request.mock.calls.some(([url]) => /\/runs\/[^/]+\/events/.test(String(url)))).toBe(false)
  })
  it('COMPLETED + WAITING_USER displays the saved question but never resumes it', async () => {
    const { container, request } = await mountHistory('COMPLETED', undefined, 'WAITING_USER')
    await vi.waitFor(() => expect(container.textContent).toContain('SAVED-FINAL-COMPLETE'))
    expect(container.querySelector('[data-testid="btn-stop"]')).toBeNull()
    expect(request.mock.calls.some(([url]) => String(url).includes('/events?after_seq'))).toBe(false)
  })
  it('does not disguise a failed history read as an empty successful conversation', async () => {
    const { container, request } = await mountHistory('COMPLETED', Promise.resolve(new Response('unavailable', { status: 503 })))
    await vi.waitFor(() => expect(container.querySelector('.msg.error')?.textContent).toContain('历史记录加载失败'))
    expect(request.mock.calls.some(([url]) => String(url).includes('/events?after_seq'))).toBe(false)
  })
  it('late saved history cannot replace the newly selected session', async () => {
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>(value => { resolve = value })
    const { container, store, request } = await mountHistory('COMPLETED', pending)
    await vi.waitFor(() => expect(request.mock.calls.some(([url]) => String(url).endsWith('/sessions/session-1'))).toBe(true))
    store.selectSession('session-2')
    await vi.waitFor(() => expect(container.textContent).toContain('NEW-SESSION-COMPLETE'))
    resolve(json({ ...session, state: {}, events: [{ author: 'Soul_Agent', content: { parts: [{ text: 'STALE-ANSWER' }] } }] }))
    await nextTick()
    expect(container.textContent).not.toContain('STALE-ANSWER')
    expect(container.textContent).toContain('NEW-SESSION-COMPLETE')
  })
})
