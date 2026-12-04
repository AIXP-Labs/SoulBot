/** @vitest-environment jsdom */

import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatView from './ChatView.vue'

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

function sseResponse(events: unknown[]): Response {
  const body = events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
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

  constructor(url: string) {
    this.url = url
  }

  close() {}
}

const mountedApps: Array<{ app: App; container: HTMLDivElement }> = []

it('materializes failed RPC output once and keeps the waiting functional state', async () => {
  const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 'paused RPC', created_at: 1, last_update_time: 2 }
  const run = { run_id: 'failed-rpc', invocation_id: 'failed-turn', status: 'FAILED', started_at: 1, ended_at: 2, last_seq: 3,
    terminal_seq: 3, canonical_event_id: 'rpc-error', finalized_at: 2, error_code: 'ACP_PROMPT_INTERRUPTED', functional_status: 'WAITING_USER', functional_error_code: null }
  let snapshots = 0
  const fetcher = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(jsonResponse([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(jsonResponse([run]))
    if (url.endsWith('/sessions/session-1')) return Promise.resolve(jsonResponse({ ...session, state: {}, events: [
      { author: 'user', invocation_id: 'failed-turn', content: { parts: [{ text: 'original request' }] } },
      { author: 'Soul_Agent', invocation_id: 'failed-turn', error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'RPC failure' },
    ] }))
    if (url.includes('/runs/failed-rpc/snapshot?after_seq=0')) {
      snapshots++
      return Promise.resolve(jsonResponse({ run, through_seq: 3, next_after_seq: null, events: [
        { seq: 1, event: { author: 'Soul_Agent', invocation_id: 'failed-turn', partial: true, content: { parts: [{ text: 'ORIGINAL-ACP-ONE\n' }] } } },
        { seq: 2, event: { author: 'Soul_Agent', invocation_id: 'failed-turn', partial: true, content: { parts: [{ text: 'ORIGINAL-ACP-TWO\n' }] } } },
        { seq: 3, event: { author: 'Soul_Agent', invocation_id: 'failed-turn', error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'RPC failure' } },
      ] }))
    }
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', fetcher)
  const container = document.createElement('div'); document.body.append(container)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(container); mountedApps.push({ app, container })
  await vi.waitFor(() => expect(container.textContent).toContain('ORIGINAL-ACP-TWO'))
  expect(container.textContent?.match(/ORIGINAL-ACP-ONE/g)).toHaveLength(1)
  expect(container.textContent).toContain('程序仍等待你的回答')
  expect(snapshots).toBe(1)
  expect(fetcher.mock.calls.some(call => String(call[0]).includes('/events?'))).toBe(false)
})

beforeEach(() => {
  const storage = memoryStorage()
  storage.setItem('soulbot:lastAgent', 'Soul_Agent')
  storage.setItem('soulbot:lastSession', 'session-1')
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: storage,
  })
  vi.stubGlobal('EventSource', FakeEventSource)
})

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.unstubAllGlobals()
})

describe('Chat ACP output', () => {
  it('replays persisted ACP text in one agent bubble in original event order', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'reasoning history',
      created_at: 1,
      last_update_time: 2,
    }
    const detail = {
      ...session,
      state: {},
      events: [
        {
          author: 'Soul_Agent',
          invocation_id: 'turn-1',
          timestamp: 1,
          partial: true,
          reasoning: {
            source: 'provider',
            update_type: 'agent_thought_chunk',
            sequence: 0,
            text: 'first thought',
            truncated: false,
          },
        },
        {
          author: 'Soul_Agent',
          invocation_id: 'turn-1',
          timestamp: 2,
          partial: false,
          content: { parts: [{ text: 'public output' }] },
        },
        {
          author: 'Soul_Agent',
          invocation_id: 'turn-1',
          timestamp: 3,
          partial: true,
          reasoning: {
            source: 'provider',
            update_type: 'agent_thought_chunk',
            sequence: 1,
            text: 'second thought',
            truncated: false,
          },
        },
      ],
    }
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1/active-run') {
        return Promise.resolve(jsonResponse(null))
      }
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse(detail))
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
      expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
    })
    await nextTick()

    expect(container.querySelectorAll('.reasoning-panel')).toHaveLength(0)
    // doc 50: reasoning is folded in place (collapsed by default), in the original event order
    const folded = container.querySelectorAll<HTMLDetailsElement>('.msg.agent [data-testid="msg-thinking"]')
    expect(folded).toHaveLength(2)
    expect(folded[0].open).toBe(false)
    expect(folded[0].querySelector('.msg-thinking-body')?.textContent?.trim()).toBe('first thought')
    expect(folded[1].querySelector('.msg-thinking-body')?.textContent?.trim()).toBe('second thought')
    expect(container.querySelector('.msg.agent .msg-segments > .markdown-body')?.textContent?.trim()).toBe('public output')
    const segments = Array.from(container.querySelectorAll('.msg.agent .msg-segments > *')).map(el => el.className.split(' ')[0])
    expect(segments).toEqual(['msg-thinking', 'markdown-body', 'msg-thinking'])
    expect(container.querySelector('[data-testid="thinking-view"]')).toBeNull()
  })

  it('restores the committed active snapshot once and subscribes after its actual cursor', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'active run',
      created_at: 1,
      last_update_time: 2,
    }
    const activeRun = {
      run_id: 'run-active',
      session_app: 'Soul_Agent',
      session_user: 'default',
      session_id: 'session-1',
      invocation_id: 'turn-active',
      source_channel: 'telegram',
      owner_instance_id: 'runtime',
      status: 'RUNNING',
      started_at: 1,
      ended_at: null,
      last_seq: 1,
      terminal_seq: null,
      canonical_event_id: null,
      finalized_at: null,
      error_code: null,
    }
    let completed = false
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(completed ? null : activeRun))
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({
          ...session,
          state: {},
          events: [
            {
              author: 'user',
              invocation_id: 'turn-active',
              content: { parts: [{ text: 'hello' }] },
            },
            {
              author: 'Soul_Agent',
              invocation_id: 'turn-active',
              partial: !completed,
              reasoning: {
                source: 'provider',
                update_type: 'agent_thought_chunk',
                sequence: 0,
                text: completed ? 'thought ' : 'must not duplicate',
                truncated: false,
              },
              content: completed ? { parts: [{ text: 'answer' }] } : undefined,
            },
          ],
        }))
      }
      if (url.includes('/runs/run-active/snapshot?after_seq=0')) {
        return Promise.resolve(jsonResponse({ run: activeRun, through_seq: 1, next_after_seq: null, events: [{ seq: 1, event: {
          author: 'Soul_Agent', invocation_id: 'turn-active', partial: true,
          reasoning: { source: 'provider', update_type: 'agent_thought_chunk', sequence: 0, text: 'thought ', truncated: false },
        } }] }))
      }
      if (url.includes('/runs/run-active/events?after_seq=1')) {
        return Promise.resolve(sseResponse([
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-active',
            partial: false,
            content: { parts: [{ text: 'answer' }] },
          },
        ]))
      }
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        completed = true
        return Promise.resolve(jsonResponse([{
          ...activeRun,
          status: 'COMPLETED',
          ended_at: 2,
          terminal_seq: 2,
          finalized_at: 2,
        }]))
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
      expect(container.querySelector('.msg.agent .msg-segments > .markdown-body')?.textContent).toContain('answer')
    })
    // doc 50: the replayed thought is folded once in place; the answer stays in the markdown segment
    const folded = container.querySelectorAll<HTMLDetailsElement>('.msg.agent [data-testid="msg-thinking"]')
    expect(folded).toHaveLength(1)
    expect(folded[0].querySelector('.msg-thinking-body')?.textContent?.trim()).toBe('thought')
    expect(container.querySelector('.msg.agent .msg-segments > .markdown-body')?.textContent?.trim()).toBe('answer')
    expect(container.textContent).not.toContain('must not duplicate')
  })

  it('displays the completed saved snapshot without filling it from streamed journal events', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'completed run',
      created_at: 1,
      last_update_time: 2,
    }
    const completedRun = {
      run_id: 'run-completed',
      session_app: 'Soul_Agent',
      session_user: 'default',
      session_id: 'session-1',
      invocation_id: 'turn-completed',
      source_channel: 'web',
      owner_instance_id: 'runtime',
      status: 'COMPLETED',
      started_at: 1,
      ended_at: 2,
      last_seq: 2,
      terminal_seq: 2,
      canonical_event_id: 'final',
      finalized_at: 2,
      error_code: null,
    }
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        return Promise.resolve(jsonResponse([completedRun]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({
          ...session,
          state: {},
          events: [
            {
              author: 'user',
              invocation_id: 'turn-completed',
              content: { parts: [{ text: 'complete this' }] },
            },
            {
              author: 'Soul_Agent',
              invocation_id: 'turn-completed',
              content: { parts: [{ text: 'final snapshot' }] },
            },
          ],
        }))
      }
      if (url.includes('/runs/run-completed/events?after_seq=0')) {
        return Promise.resolve(sseResponse([
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-completed',
            partial: true,
            content: { parts: [{ text: 'node plan and info\n' }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-completed',
            partial: false,
            content: { parts: [{ text: 'node plan and info\nfinal snapshot' }] },
          },
        ]))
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
      expect(container.querySelector('.msg.agent .msg-text')?.textContent).toContain(
        'final snapshot',
      )
    })
    const text = container.querySelector('.msg.agent .msg-text')?.textContent || ''
    expect(text).not.toContain('node plan and info')
    expect(text).toContain('final snapshot')
    expect(text.match(/final snapshot/g)).toHaveLength(1)
    expect(container.querySelector('.run-recovery-status')).toBeNull()
  })

  it('shows only the saved interrupted output, never backfills from its journal', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'interrupted run',
      created_at: 1,
      last_update_time: 2,
    }
    const interruptedRun = {
      run_id: 'run-interrupted',
      session_app: 'Soul_Agent',
      session_user: 'default',
      session_id: 'session-1',
      invocation_id: 'turn-interrupted',
      source_channel: 'web',
      owner_instance_id: 'stale-runtime',
      status: 'INTERRUPTED',
      started_at: 1,
      ended_at: 2,
      last_seq: 2,
      terminal_seq: null,
      canonical_event_id: null,
      finalized_at: 2,
      error_code: 'RUNTIME_INTERRUPTED',
    }
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        return Promise.resolve(jsonResponse([interruptedRun]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({
          ...session,
          state: {},
          events: [
            {
              author: 'user',
              invocation_id: 'turn-interrupted',
              content: { parts: [{ text: 'long task' }] },
            },
            {
              author: 'Soul_Agent',
              invocation_id: 'turn-interrupted',
              content: { parts: [{ text: 'committed prefix' }] },
            },
          ],
        }))
      }
      if (url.includes('/runs/run-interrupted/events?after_seq=0')) {
        return Promise.resolve(sseResponse([
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-interrupted',
            partial: true,
            content: { parts: [{ text: 'committed prefix ' }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-interrupted',
            partial: true,
            content: { parts: [{ text: 'before power loss' }] },
          },
        ]))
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
      expect(container.querySelector('.msg.agent .msg-text')?.textContent).toContain(
        'committed prefix',
      )
    })
    expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
    expect(container.querySelector('.msg.agent .msg-text')?.textContent).not.toContain('before power loss')
    expect(container.querySelector('.run-recovery-status')?.textContent).toContain(
      'Run interrupted',
    )
    expect(container.querySelector('.msg.agent .msg-text')?.textContent).not.toContain(
      'Run interrupted',
    )
  })

  it('shows Engine functional failure without changing the completed ACP output', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'functional failure',
      created_at: 1,
      last_update_time: 2,
    }
    const completedRun = {
      run_id: 'run-functional-fail',
      session_app: 'Soul_Agent',
      session_user: 'default',
      session_id: 'session-1',
      invocation_id: 'turn-functional-fail',
      source_channel: 'web',
      owner_instance_id: 'runtime',
      status: 'COMPLETED',
      started_at: 1,
      ended_at: 2,
      last_seq: 2,
      terminal_seq: 1,
      canonical_event_id: 'final-event',
      finalized_at: 2,
      error_code: null,
      functional_status: 'FAIL',
      functional_error_code: 'ROUTER_BYPASS_DETECTED',
    }
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        return Promise.resolve(jsonResponse([completedRun]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({
          ...session,
          state: {},
          events: [
            {
              author: 'user',
              invocation_id: 'turn-functional-fail',
              content: { parts: [{ text: 'resume now' }] },
            },
            {
              id: 'final-event',
              author: 'Soul_Agent',
              invocation_id: 'turn-functional-fail',
              content: { parts: [{ text: 'RESUME-LIVE-OK' }] },
            },
          ],
        }))
      }
      if (url.includes('/runs/run-functional-fail/events?after_seq=0')) {
        return Promise.resolve(sseResponse([
          {
            id: 'final-event',
            author: 'Soul_Agent',
            invocation_id: 'turn-functional-fail',
            content: { parts: [{ text: 'RESUME-LIVE-OK' }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-functional-fail',
            actions: {
              state_delta: {
                __soulbot_engine_functional_outcome__: {
                  functional_status: 'FAIL',
                  functional_error_code: 'ROUTER_BYPASS_DETECTED',
                  provenance_owner: 'execute_engine_after_agent_callback',
                },
              },
            },
          },
        ]))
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
      expect(container.querySelector('.run-recovery-status')?.textContent).toContain(
        'ROUTER_BYPASS_DETECTED',
      )
    })
    expect(container.querySelector('.msg.agent .msg-text')?.textContent).toBe(
      'RESUME-LIVE-OK\n',
    )
    expect(container.querySelector('.run-recovery-status')?.textContent).toContain(
      'raw ACP output above is preserved',
    )
  })

  it('shows durable recovery progress outside the single raw ACP bubble', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'recovering run',
      created_at: 1,
      last_update_time: 2,
    }
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller
      },
    })
    const encoder = new TextEncoder()
    const sendEvent = (event: unknown) => {
      streamController!.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
    }

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({ ...session, state: {}, events: [] }))
      }
      if (url === '/run_sse') {
        return Promise.resolve(new Response(stream, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream' },
        }))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))

    const container = document.createElement('div')
    document.body.append(container)
    const app = createApp(ChatView)
    app.use(createPinia())
    app.mount(container)
    mountedApps.push({ app, container })
    await vi.waitFor(() => expect(container.querySelector('.chat-input')).not.toBeNull())

    const input = container.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = 'start recovery test'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    container.querySelector<HTMLFormElement>('.chat-form')!
      .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))

    sendEvent({
      author: 'system',
      invocation_id: 'turn-recovery',
      internal: true,
      recovery: {
        state: 'scheduled',
        attempt: 1,
        max_attempts: 3,
        delay_seconds: 10,
        error_code: 'ACP_PROMPT_INTERRUPTED',
      },
    })
    await vi.waitFor(() => {
      expect(container.querySelector('.run-status-text')?.textContent).toContain(
        'recovery 1/3',
      )
    })
    expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)

    sendEvent({
      author: 'system',
      invocation_id: 'turn-recovery',
      internal: true,
      recovery: {
        state: 'running',
        attempt: 1,
        max_attempts: 3,
        delay_seconds: 0,
        error_code: 'ACP_PROMPT_INTERRUPTED',
      },
    })
    await vi.waitFor(() => {
      expect(container.querySelector('.run-status-text')?.textContent).toContain(
        'Recovery 1/3 in progress',
      )
    })

    const providerText = 'API Error: 529 Overloaded.'
    sendEvent({
      author: 'Soul_Agent',
      invocation_id: 'turn-recovery',
      partial: true,
      content: { parts: [{ text: providerText }] },
    })
    sendEvent({
      author: 'Soul_Agent',
      invocation_id: 'turn-recovery',
      partial: false,
      content: { parts: [{ text: `${providerText}recovered output` }] },
    })
    streamController!.close()

    await vi.waitFor(() => {
      expect(container.querySelector('.msg.agent .msg-text')?.textContent).toContain(
        `${providerText}recovered output`,
      )
    })
    expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
    expect(container.querySelector('.msg.agent .msg-text')?.textContent).not.toContain(
      'ACP_PROMPT_INTERRUPTED',
    )
  })

  it('streams all ACP text verbatim into one agent bubble', async () => {
    const session = {
      id: 'session-1',
      app_name: 'Soul_Agent',
      user_id: 'default',
      agent_name: 'Soul_Agent',
      last_agent: 'Soul_Agent',
      title: 'live reasoning',
      created_at: 1,
      last_update_time: 2,
    }
    const partialChunks = Array.from({ length: 25 }, (_, index) => `live chunk ${index} `)
    const completeEvents = Array.from({ length: 12 }, (_, index) => `node output ${index}\n`)
    const auditBlock = '\n```json\n{"L0":{"status":"PASS"}}\n```\n'
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') {
        return Promise.resolve(jsonResponse([session]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1/active-run') {
        return Promise.resolve(jsonResponse(null))
      }
      if (url.endsWith('/sessions/session-1/runs?limit=1')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') {
        return Promise.resolve(jsonResponse({ ...session, state: {}, events: [] }))
      }
      if (url === '/run_sse') {
        return Promise.resolve(sseResponse([
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: true,
            content: { parts: [{ text: 'live first thought' }] },
          },
          ...partialChunks.map(text => ({
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: true,
            content: { parts: [{ text }] },
          })),
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: false,
            content: { parts: [{ text: `live first thought${partialChunks.join('')}` }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: true,
            content: { parts: [{ text: 'live second thought' }] },
          },
          {
            author: 'system',
            invocation_id: 'turn-live',
            internal: true,
            recovery: {
              state: 'scheduled',
              attempt: 1,
              max_attempts: 3,
              delay_seconds: 10,
              error_code: 'ACP_PROMPT_INTERRUPTED',
            },
          },
          {
            author: 'system',
            invocation_id: 'turn-live',
            internal: true,
            content: { parts: [{ text: 'internal control text' }] },
          },
          {
            author: 'system',
            invocation_id: 'turn-live',
            internal: true,
            recovery: {
              state: 'running',
              attempt: 1,
              max_attempts: 3,
              delay_seconds: 0,
              error_code: 'ACP_PROMPT_INTERRUPTED',
            },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: false,
            content: {
              parts: [{ function_call: { name: 'lookup', args: { q: 'value' } } }],
            },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: true,
            content: { parts: [{ text: 'live third thought' }] },
          },
          ...completeEvents.map((text, index) => ({
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: false,
            content: {
              parts: [{ text: index === 0 ? `live third thought${text}` : text }],
            },
          })),
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: false,
            content: { parts: [{ text: 'live final output' }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: false,
            content: { parts: [{ text: auditBlock }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: true,
            content: { parts: [{ text: 'raw terminal text' }] },
          },
          {
            author: 'Soul_Agent',
            invocation_id: 'turn-live',
            partial: false,
            content: { parts: [{ text: 'rewritten terminal snapshot' }] },
          },
        ]))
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
      expect(container.querySelector('.chat-input')).not.toBeNull()
    })

    const input = container.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = 'start'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    container.querySelector<HTMLFormElement>('.chat-form')!
      .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))

    await vi.waitFor(() => {
      expect(container.querySelectorAll('.msg.agent')).toHaveLength(1)
      expect(container.textContent).toContain('live final output')
    })

    const agentMessages = container.querySelectorAll('.msg.agent')
    expect(agentMessages).toHaveLength(1)
    expect(container.querySelectorAll('.reasoning-panel')).toHaveLength(0)
    expect(container.querySelectorAll('.msg.tool-call')).toHaveLength(1)
    expect(container.querySelector('.msg.tool-call .tool-summary')?.textContent).toContain('lookup')
    expect(JSON.parse(container.querySelector('.msg.tool-call .tool-detail')?.textContent ?? '')).toEqual({ q: 'value' })
    expect(container.querySelectorAll('.l2-collapsible')).toHaveLength(0)
    expect(container.querySelectorAll('.chat-messages > .msg')).toHaveLength(2)
    expect(container.querySelectorAll('.chat-messages > .tool-activity-group')).toHaveLength(1)
    expect(container.querySelectorAll('.tool-activity-group .msg.tool-call')).toHaveLength(1)

    const text = agentMessages[0]!.querySelector('.msg-text')?.textContent || ''
    const renderedExpectedBeforeAudit = [
      'live first thought',
      partialChunks.join(''),
      'live second thought',
      'live third thought',
      completeEvents.join(''),
      'live final output',
      '{"L0":{"status":"PASS"}}',
      'raw terminal text',
    ].join('')
    const auditText = '{"L0":{"status":"PASS"}}'
    const auditIndex = text.indexOf(auditText)
    expect(auditIndex).toBeGreaterThan(-1)
    expect(text.replaceAll('\n', '').trim()).toBe(
      renderedExpectedBeforeAudit.replaceAll('\n', '').trim(),
    )
    expect(text.indexOf('live first thought')).toBeLessThan(text.indexOf('live second thought'))
    expect(text.indexOf('live second thought')).toBeLessThan(text.indexOf('live third thought'))
    expect(text.indexOf('live third thought')).toBeLessThan(text.indexOf('node output 0'))
    expect(text.indexOf('node output 11')).toBeLessThan(text.indexOf('live final output'))
    expect(text.match(/live chunk 0/g)).toHaveLength(1)
    expect(text).not.toContain('rewritten terminal snapshot')
    expect(text).not.toContain('internal control text')
    expect(text).not.toContain('ACP_PROMPT_INTERRUPTED')
  })
})

describe('engine dialog (doc 52)', () => {
  it('keeps the engine view in a dialog opened from the bottom bar button and closed by Esc or the close button', async () => {
    const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 'x', created_at: 1, last_update_time: 2 }
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
      if (url === '/apps/Soul_Agent/users/default/sessions') return Promise.resolve(jsonResponse([session]))
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1/active-run') return Promise.resolve(jsonResponse(null))
      if (url.endsWith('/sessions/session-1/runs?limit=1')) return Promise.resolve(jsonResponse([]))
      if (url === '/apps/Soul_Agent/users/default/sessions/session-1') return Promise.resolve(jsonResponse({ ...session, state: {}, events: [] }))
      if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(jsonResponse([]))
      throw new Error(`Unexpected request: ${url}`)
    }))
    const container = document.createElement('div')
    document.body.append(container)
    const app = createApp(ChatView)
    app.use(createPinia())
    app.mount(container)
    mountedApps.push({ app, container })
    await vi.waitFor(() => {
      expect(container.querySelector('[data-testid="engine-open"]')).not.toBeNull()
      // Keep the network mock alive until mounted initialization reaches the run lookup.
      expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).endsWith('/sessions/session-1/runs?limit=1'))).toBe(true)
    })
    expect(container.querySelector('[data-testid="engine-view"]')).toBeNull()   // no panel at the top of the chat
    const modal = container.querySelector<HTMLElement>('[data-testid="engine-modal"]')!
    expect(modal.style.display).toBe('none')
    ;(container.querySelector('[data-testid="engine-open"]') as HTMLButtonElement).click()
    await nextTick()
    expect(modal.style.display).not.toBe('none')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(modal.style.display).toBe('none')
    ;(container.querySelector('[data-testid="engine-open"]') as HTMLButtonElement).click()
    await nextTick()
    ;(container.querySelector('[data-testid="engine-close"]') as HTMLButtonElement).click()
    await nextTick()
    expect(modal.style.display).toBe('none')
    expect(container.querySelector('[data-testid="status-bar"]')).not.toBeNull()
  })
})

it('preserves ACP partial buffers around an independent supplement and the same saved order', async () => {
  const session = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
    last_agent: 'Soul_Agent', title: 'publication', created_at: 1, last_update_time: 2 }
  const host = { id: 'host', author: 'Soul_Agent', invocation_id: 'turn-live',
    host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'turn-live' },
    content: { parts: [{ text: '\n\nHOST-CANONICAL\n\n' }] } }
  const final = { id: 'raw', author: 'Soul_Agent', invocation_id: 'turn-live', content: { parts: [
    { text: 'THOUGHT-A ', thought: true }, { text: 'ACP-BEFORE\n' },
    { text: 'THOUGHT-B ', thought: true }, { text: 'ACP-AFTER\n' },
  ] } }
  const original = JSON.stringify([host, final])
  const frames = [
    ...final.content.parts.slice(0, 2).map(part => ({ author: 'Soul_Agent', partial: true, content: { parts: [part] } })),
    host,
    ...final.content.parts.slice(2).map(part => ({ author: 'Soul_Agent', partial: true, content: { parts: [part] } })),
    final,
  ]
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let completed = false
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(jsonResponse([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(jsonResponse([]))
    if (url.endsWith('/sessions/session-1')) return Promise.resolve(jsonResponse({ ...session, state: {},
      events: completed ? [host, final] : [], presentation_order: completed ? [
        { event_id: 'raw', parts: [{ index: 0 }, { index: 1 }] }, { event_id: 'host' },
        { event_id: 'raw', parts: [{ index: 2 }, { index: 3 }] },
      ] : undefined }))
    if (url === '/run_sse') return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
      start(value) {
        controller = value
        for (const frame of frames) value.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(frame)}\n\n`))
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } }))
    throw new Error(`Unexpected request: ${url}`)
  }))
  const container = document.createElement('div'); document.body.append(container)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(container); mountedApps.push({ app, container })
  await vi.waitFor(() => expect(container.querySelector('.chat-input')).not.toBeNull())
  const input = container.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'start'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  container.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(container.textContent).toContain('ACP-AFTER'))
  const verify = () => {
    const text = container.textContent || ''
    for (const marker of ['ACP-BEFORE', 'HOST-CANONICAL', 'ACP-AFTER', 'THOUGHT-A', 'THOUGHT-B']) {
      expect(text.match(new RegExp(marker, 'g'))).toHaveLength(1)
    }
    expect(text.indexOf('ACP-BEFORE')).toBeLessThan(text.indexOf('HOST-CANONICAL'))
    expect(text.indexOf('HOST-CANONICAL')).toBeLessThan(text.indexOf('ACP-AFTER'))
  }
  verify()
  completed = true; controller.close()
  await vi.waitFor(() => expect(container.querySelector('[data-testid="btn-stop"]')).toBeNull())
  verify()
  expect(JSON.stringify([host, final])).toBe(original)
})
