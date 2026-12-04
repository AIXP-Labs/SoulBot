/** @vitest-environment jsdom */

// doc 107 (user 「去按钮 … 输入框为空」): while the newest reply waits for a gate answer the reply box carries no hint text and
// nothing pre-fills it - the human types the number, the label or their own words; a reply that ended the run keeps the usual hint.
import { createApp } from 'vue'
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

const GATE_TURN = ':::gate CastHexagram\n要重新起卦吗？\n· 说明: 守卫。\n· 建议: 建议 1。\n1. 查看最近一次既往记录（建议）\n不重新起卦。\n2. 取消本次占卜\n结束。\n· 请回复编号或选项名。\n:::\n\n⟦engine:21/menu.q002-70ad2008.txt⟧\n'

async function mountWithLastReply(text: string) {
  const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 't', created_at: 1, last_update_time: 2 }
  const start = Date.UTC(2026, 8, 15, 5, 28, 56) / 1000
  const detail = {
    ...session,
    state: {},
    events: [
      { author: 'user', invocation_id: 'turn-1', timestamp: start, partial: false, content: { parts: [{ text: '用易经占卜' }] } },
      { author: 'Soul_Agent', invocation_id: 'turn-1', timestamp: start + 55, partial: false, content: { parts: [{ text }] } },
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
    if (url.includes('/engine/runs')) return Promise.resolve(jsonResponse({ blocks: [] }))
    throw new Error(`Unexpected request: ${url}`)
  }))
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(ChatView)
  app.use(createPinia())
  app.mount(container)
  mountedApps.push({ app, container })
  await vi.waitFor(() => {
    expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
  })
  return container
}

describe('reply box while a gate waits (doc 107)', () => {
  it('shows no hint text, no buttons and an empty box when the newest reply is a decision', async () => {
    const container = await mountWithLastReply(GATE_TURN)
    const input = container.querySelector<HTMLTextAreaElement>('[data-testid="chat-input"]')!
    expect(input.placeholder).toBe('')
    expect(input.value).toBe('')
    expect(input.disabled).toBe(false)
    expect(container.querySelectorAll('.eb[data-type="gate"] button')).toHaveLength(0)
    expect(container.querySelector('.eb[data-type="gate"]')?.textContent).not.toContain('awaiting the engine menu')
  })

  it('keeps the usual hint when the newest reply ended the run', async () => {
    const container = await mountWithLastReply(GATE_TURN + '\n⟦engine:21/ended.txt⟧\n')
    const input = container.querySelector<HTMLTextAreaElement>('[data-testid="chat-input"]')!
    expect(input.placeholder).toBe('Type a message...')
  })
})
