/** @vitest-environment jsdom */

import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useAgentStore } from '@/stores/agent'
import SessionsView from './SessionsView.vue'

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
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

const sessions = [
  {
    id: 'delete-me',
    app_name: 'agent-a',
    user_id: 'default',
    agent_name: 'agent-a',
    last_agent: 'agent-a',
    title: 'Delete me',
    created_at: 1,
    last_update_time: 2,
  },
  {
    id: 'keep-me',
    app_name: 'agent-a',
    user_id: 'default',
    agent_name: 'agent-a',
    last_agent: 'agent-a',
    title: 'Keep me',
    created_at: 1,
    last_update_time: 2,
  },
]

const mountedApps: Array<{ app: App; container: HTMLDivElement }> = []

function mountSessions() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(SessionsView)
  const pinia = createPinia()
  app.use(pinia)
  app.mount(container)
  mountedApps.push({ app, container })
  return { container, agents: useAgentStore(pinia) }
}

beforeEach(() => {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage(),
  })
})

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.unstubAllGlobals()
})

const agentSessions = '/apps/agent-a/users/default/sessions?limit=100'

describe('Sessions load failures', () => {
  it.each([
    { failingUrl: '/list-apps', message: 'Could not load agents.', expectedAgentReads: 2 },
    { failingUrl: agentSessions, message: 'Could not load sessions.', expectedAgentReads: 1 },
  ])('shows an actionable error and recovers after $failingUrl returns 503', async ({
    failingUrl, message, expectedAgentReads,
  }) => {
    let returnError = true
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = input.toString()
      expect(init?.method ?? 'GET').toBe('GET')
      if (url === failingUrl && returnError) return Promise.resolve(jsonResponse({ detail: 'Unavailable' }, 503))
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['agent-a']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'default_cli' }))
      if (url === agentSessions) return Promise.resolve(jsonResponse(sessions))
      throw new Error(`Unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const { container } = mountSessions()

    await vi.waitFor(() => expect(container.querySelector('[role="alert"]')?.textContent).toContain(message))
    expect(container.textContent).not.toContain('No sessions')
    expect(container.textContent).not.toContain('Loading sessions...')
    const retry = [...container.querySelectorAll<HTMLButtonElement>('button')]
      .find(button => button.textContent?.trim() === 'Retry')
    expect(retry).toBeDefined()

    returnError = false
    retry?.click()
    await vi.waitFor(() => expect(container.querySelectorAll('tbody tr')).toHaveLength(2))
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(fetchMock.mock.calls.filter(([input]) => input === '/list-apps')).toHaveLength(expectedAgentReads)
  })

  it('shows the empty state when the agent list successfully returns no agents', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      expect(input).toBe('/list-apps')
      return Promise.resolve(jsonResponse([]))
    })
    vi.stubGlobal('fetch', fetchMock)
    const { container } = mountSessions()

    await vi.waitFor(() => expect(container.querySelector('.empty')?.textContent).toBe('No sessions'))
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('ignores a late read failure from a previously selected agent', async () => {
    let completeFirstRead!: (result: Response) => void
    const delayedRead = new Promise<Response>(resolve => { completeFirstRead = resolve })
    const secondAgentSessions = '/apps/agent-b/users/default/sessions?limit=100'
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      switch (input.toString()) {
        case '/list-apps': return Promise.resolve(jsonResponse(['agent-a', 'agent-b']))
        case '/cli-info': return Promise.resolve(jsonResponse({ cli_name: 'default_cli' }))
        case agentSessions: return delayedRead
        case secondAgentSessions: return Promise.resolve(jsonResponse([{
          ...sessions[1], id: 'agent-b-session', app_name: 'agent-b', last_agent: 'agent-b', title: 'Other agent',
        }]))
        default: throw new Error(`Unexpected request: ${input}`)
      }
    })
    vi.stubGlobal('fetch', fetchMock)
    const { container, agents } = mountSessions()
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([input]) => input === agentSessions)).toBe(true))

    agents.selectAgent('agent-b')
    await vi.waitFor(() => expect(container.querySelector('tbody')?.textContent).toContain('Other agent'))
    completeFirstRead(jsonResponse({ detail: 'Late failure' }, 503))
    await new Promise<void>(resolve => setTimeout(resolve, 0))
    await nextTick()

    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.querySelector('tbody')?.textContent).toContain('Other agent')
  })
})

describe('Sessions deletion confirmation', () => {
  it('does not send DELETE until the human confirms', async () => {
    let deleted = false
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['agent-a']))
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'default_cli' }))
      if (url === '/apps/agent-a/users/default/sessions?limit=100' && !init?.method) {
        return Promise.resolve(jsonResponse(deleted ? [sessions[1]] : sessions))
      }
      if (url.endsWith('/sessions/delete-me') && init?.method === 'DELETE') {
        deleted = true
        return Promise.resolve(jsonResponse({
          status: 'deleted',
          session_deleted: 1,
          session_events_deleted: 0,
          runs_deleted: 0,
          run_events_deleted: 0,
          run_event_bytes_deleted: 0,
          history_deleted: 0,
          physical_reclaim_deferred: true,
        }))
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)
    const { container } = mountSessions()

    await vi.waitFor(() => {
      expect(container.querySelectorAll('tbody tr')).toHaveLength(2)
    })
    const firstCheckbox = container.querySelector<HTMLInputElement>('tbody input[type="checkbox"]')
    firstCheckbox?.click()
    await nextTick()
    container.querySelector<HTMLButtonElement>('.btn-delete')?.click()
    await nextTick()

    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    expect(container.querySelector('[role="alertdialog"]')).not.toBeNull()
    expect(document.activeElement?.textContent).toBe('Cancel')

    container.querySelector<HTMLButtonElement>('.btn-danger')?.click()
    await vi.waitFor(() => expect(deleted).toBe(true))
    await vi.waitFor(() => {
      expect(container.querySelectorAll('tbody tr')).toHaveLength(1)
    })
  })
})
