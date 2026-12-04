/** @vitest-environment jsdom */

// doc 100: a turn replayed from history has one merged agent event stamped at its end; its start is the user event that opened
// the turn, so the header reads "start → end · duration" instead of "end → end · 0 sec" (production session of cache/70).
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatView from './ChatView.vue'

const mountedApps: Array<{ app: ReturnType<typeof createApp>; container: HTMLDivElement }> = []

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function memoryStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() { return values.size },
    clear() { values.clear() },
    getItem(key: string) { return values.get(key) ?? null },
    key(index: number) { return [...values.keys()][index] ?? null },
    removeItem(key: string) { values.delete(key) },
    setItem(key: string, value: string) { values.set(key, value) },
  }
}

class FakeEventSource {
  readonly url: string
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  constructor(url: string) { this.url = url }
  close() {}
}

beforeEach(() => {
  const storage = memoryStorage()
  storage.setItem('soulbot:lastAgent', 'Soul_Agent')
  storage.setItem('soulbot:lastSession', 'session-1')
  Object.defineProperty(window, 'localStorage', { configurable: true, value: storage })
  vi.stubGlobal('EventSource', FakeEventSource)
})

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.unstubAllGlobals()
})

describe('history time header (doc 100)', () => {
  it('starts an agent turn at the user event that opened it and ends it at the merged event', async () => {
    const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 't', created_at: 1, last_update_time: 2 }
    const start = Date.UTC(2026, 8, 15, 5, 28, 56) / 1000
    const detail = {
      ...session,
      state: {},
      events: [
        { author: 'user', invocation_id: 'turn-1', timestamp: start, partial: false, content: { parts: [{ text: '用易经占卜' }] } },
        { author: 'Soul_Agent', invocation_id: 'turn-1', timestamp: start + 55, partial: false, content: { parts: [{ text: '思考', thought: true }, { text: '路由结果。' }] } },
        { author: 'Soul_Agent', invocation_id: 'turn-1', timestamp: start + 55, partial: false, content: { parts: [] } },
        { author: 'user', invocation_id: 'turn-2', timestamp: start + 59, partial: false, content: { parts: [{ text: '1' }] } },
        { author: 'Soul_Agent', invocation_id: 'turn-2', timestamp: start + 59 + 236, partial: false, content: { parts: [{ text: '起卦完成。' }] } },
      ],
    }
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') return Promise.resolve(jsonResponse([session]))
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
      if (url.endsWith('/runs?limit=1')) return Promise.resolve(jsonResponse([]))
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') return Promise.resolve(jsonResponse(detail))
      throw new Error(`Unexpected request: ${url}`)
    }))

    const container = document.createElement('div')
    document.body.append(container)
    const app = createApp(ChatView)
    app.use(createPinia())
    app.mount(container)
    mountedApps.push({ app, container })

    await vi.waitFor(() => {
      expect(container.querySelectorAll('.msg.agent')).toHaveLength(2)
    })
    await nextTick()
    const heads = Array.from(container.querySelectorAll('.msg.agent .msg-author')).map(el => el.textContent?.replace(/\s+/g, ' ').trim() ?? '')
    expect(heads[0]).toMatch(/^Soul_Agent · \d{2}:\d{2}:56 → \d{2}:\d{2}:51 · 55 sec$/)
    expect(heads[1]).toMatch(/· 3 min 56 sec$/)
    expect(heads.some(h => /0 sec$/.test(h))).toBe(false)
  })
})

describe('replayed run time header (doc 100)', () => {
  it('starts a replayed run at its recorded start and ends it at its last event, not at the page load', async () => {
    const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 't', created_at: 1, last_update_time: 2 }
    const start = Date.UTC(2026, 8, 15, 5, 33, 56) / 1000
    const run = { run_id: 'run-1', session_app: 'Soul_Agent', session_user: 'default', session_id: 'session-1', invocation_id: 'turn-3', source_channel: 'web', owner_instance_id: 'runtime', status: 'RUNNING', started_at: start, ended_at: null, last_seq: 1, terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null }
    const sse = (events: unknown[]) => new Response(events.map(e => `data: ${JSON.stringify(e)}

`).join(''), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
    let completed = false
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') return Promise.resolve(jsonResponse([session]))
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(completed ? null : run))
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({ ...session, state: {}, events: [
          { author: 'user', invocation_id: 'turn-3', timestamp: start, partial: false, content: { parts: [{ text: '2' }] } },
          ...(completed ? [{ author: 'Soul_Agent', invocation_id: 'turn-3', timestamp: start + 700, content: { parts: [{ text: '终答。' }] } }] : []),
        ] }))
      }
      if (url.includes('/runs/run-1/snapshot?after_seq=0')) {
        return Promise.resolve(jsonResponse({ run, through_seq: 1, next_after_seq: null, events: [{ seq: 1, event: {
          author: 'Soul_Agent', invocation_id: 'turn-3', timestamp: start + 700, partial: false, content: { parts: [{ text: '终答。' }] },
        } }] }))
      }
      if (url.includes('/runs/run-1/events?after_seq=1')) {
        return Promise.resolve(sse([]))
      }
      if (url.endsWith('/runs?limit=1')) {
        completed = true
        return Promise.resolve(jsonResponse([{ ...run, status: 'COMPLETED', ended_at: start + 710, terminal_seq: 2, finalized_at: start + 710 }]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))

    const container = document.createElement('div')
    document.body.append(container)
    const app = createApp(ChatView)
    app.use(createPinia())
    app.mount(container)
    mountedApps.push({ app, container })

    await vi.waitFor(() => {
      const head = container.querySelector('.msg.agent .msg-author')?.textContent?.replace(/\s+/g, ' ').trim() ?? ''
      expect(head).toMatch(/^Soul_Agent · \d{2}:\d{2}:56 → \d{2}:\d{2}:36 · 11 min 40 sec$/)
    })
  })
})
