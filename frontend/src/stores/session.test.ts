/** @vitest-environment jsdom */

import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Session, SessionDetail } from '@/types'
import { ApiError } from '@/composables/useApi'
import { sessionDeleteErrorMessage, useSessionStore } from './session'

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

function session(appName: string, id: string): Session {
  return {
    id,
    app_name: appName,
    user_id: 'default',
    agent_name: appName,
    last_agent: appName,
    title: id,
    created_at: 1,
    last_update_time: 1,
  }
}

function requestUrl(input: RequestInfo | URL): string {
  return typeof input === 'string' ? input : input.toString()
}

function memoryStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() {
      return values.size
    },
    clear() {
      values.clear()
    },
    getItem(key: string) {
      return values.get(key) ?? null
    },
    key(index: number) {
      return [...values.keys()][index] ?? null
    },
    removeItem(key: string) {
      values.delete(key)
    },
    setItem(key: string, value: string) {
      values.set(key, value)
    },
  }
}

beforeEach(() => {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage(),
  })
  window.localStorage.clear()
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('session store request ownership', () => {
  it('aborts an obsolete list request while retaining generation checks', async () => {
    let obsoleteSignal: AbortSignal | null = null
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (url.includes('/apps/agent-a/')) {
        obsoleteSignal = init?.signal ?? null
        return new Promise<Response>((_resolve, reject) => {
          obsoleteSignal?.addEventListener('abort', () => {
            reject(new DOMException('superseded', 'AbortError'))
          }, { once: true })
        })
      }
      if (url.includes('/apps/agent-b/')) {
        return Promise.resolve(jsonResponse([session('agent-b', 'b1')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()

    const obsolete = store.loadSessions('agent-a')
    await vi.waitFor(() => expect(obsoleteSignal).not.toBeNull())
    await store.loadSessions('agent-b')
    await expect(obsolete).resolves.toBeUndefined()

    expect((obsoleteSignal as AbortSignal | null)?.aborted).toBe(true)
    expect(store.currentApp).toBe('agent-b')
    expect(store.sessions.map(item => item.id)).toEqual(['b1'])
  })

  it('keeps the latest Agent list when an older load resolves last', async () => {
    const agentA = deferred<Response>()
    const agentB = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (url.includes('/apps/agent-a/')) return agentA.promise
      if (url.includes('/apps/agent-b/')) return agentB.promise
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()

    const first = store.loadSessions('agent-a')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const second = store.loadSessions('agent-b')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(4))
    agentB.resolve(jsonResponse([session('agent-b', 'b1')]))
    await second
    agentA.resolve(jsonResponse([session('agent-a', 'a1')]))
    await first

    expect(store.currentApp).toBe('agent-b')
    expect(store.sessions.map(item => item.id)).toEqual(['b1'])
    expect(store.currentSessionId).toBe('b1')
  })

  it('uses a generation token for an Agent A to B to A sequence', async () => {
    const firstA = deferred<Response>()
    const agentB = deferred<Response>()
    const latestA = deferred<Response>()
    const agentARequests = [firstA, latestA]
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (url.includes('/apps/agent-a/')) return agentARequests.shift()!.promise
      if (url.includes('/apps/agent-b/')) return agentB.promise
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()

    const oldA = store.loadSessions('agent-a')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const loadB = store.loadSessions('agent-b')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(4))
    const newA = store.loadSessions('agent-a')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(6))
    latestA.resolve(jsonResponse([session('agent-a', 'a-new')]))
    await newA
    agentB.resolve(jsonResponse([session('agent-b', 'b1')]))
    await loadB
    firstA.resolve(jsonResponse([session('agent-a', 'a-old')]))
    await oldA

    expect(store.currentApp).toBe('agent-a')
    expect(store.sessions.map(item => item.id)).toEqual(['a-new'])
    expect(store.currentSessionId).toBe('a-new')
  })

  it('does not let a stale create select or reload its former Agent', async () => {
    const created = deferred<Response>()
    let agentAListCount = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (url.includes('/apps/agent-a/') && init?.method === 'POST') return created.promise
      if (url.includes('/apps/agent-a/')) {
        agentAListCount += 1
        return Promise.resolve(jsonResponse([session('agent-a', `a${agentAListCount}`)]))
      }
      if (url.includes('/apps/agent-b/')) {
        return Promise.resolve(jsonResponse([session('agent-b', 'b1')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()
    await store.loadSessions('agent-a')

    const create = store.createSession('agent-a')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    await store.loadSessions('agent-b')
    created.resolve(jsonResponse(session('agent-a', 'created-a')))
    await create

    expect(agentAListCount).toBe(1)
    expect(store.currentApp).toBe('agent-b')
    expect(store.sessions.map(item => item.id)).toEqual(['b1'])
    expect(store.currentSessionId).toBe('b1')
  })

  it('does not let a stale delete clear or reload its former Agent', async () => {
    const deleted = deferred<Response>()
    let agentAListCount = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (url.includes('/apps/agent-a/') && init?.method === 'DELETE') return deleted.promise
      if (url.includes('/apps/agent-a/')) {
        agentAListCount += 1
        return Promise.resolve(jsonResponse([session('agent-a', 'a1')]))
      }
      if (url.includes('/apps/agent-b/')) {
        return Promise.resolve(jsonResponse([session('agent-b', 'b1')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()
    await store.loadSessions('agent-a')

    const remove = store.deleteSession('agent-a', 'a1')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    await store.loadSessions('agent-b')
    deleted.resolve(jsonResponse({ status: 'deleted' }))
    await remove

    expect(agentAListCount).toBe(1)
    expect(store.currentApp).toBe('agent-b')
    expect(store.sessions.map(item => item.id)).toEqual(['b1'])
    expect(store.currentSessionId).toBe('b1')
  })

  it('invalidates an in-flight load when all Session state is cleared', async () => {
    const agentA = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (url.includes('/apps/agent-a/')) return agentA.promise
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()

    const load = store.loadSessions('agent-a')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    store.clearSessions()
    agentA.resolve(jsonResponse([session('agent-a', 'a1')]))
    await load

    expect(store.currentApp).toBeNull()
    expect(store.sessions).toEqual([])
    expect(store.currentSessionId).toBeNull()
  })

  it('aborts in-flight reads when a page releases the store', async () => {
    let listSignal: AbortSignal | null = null
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      listSignal = init?.signal ?? null
      return new Promise<Response>((_resolve, reject) => {
        listSignal?.addEventListener('abort', () => {
          reject(new DOMException('page changed', 'AbortError'))
        }, { once: true })
      })
    }))
    const store = useSessionStore()

    const load = store.loadSessions('agent-a')
    await vi.waitFor(() => expect(listSignal).not.toBeNull())
    store.cancelPendingReads()
    await expect(load).resolves.toBeUndefined()

    expect((listSignal as AbortSignal | null)?.aborted).toBe(true)
    expect(store.sessions).toEqual([])
  })

  it('refreshes server truth after a partially failed bulk deletion', async () => {
    let listCount = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      if (init?.method === 'DELETE') {
        return Promise.resolve(url.endsWith('/a2')
          ? new Response('delete failed', { status: 500 })
          : jsonResponse({ status: 'deleted' }))
      }
      if (url.includes('/apps/agent-a/')) {
        listCount += 1
        return Promise.resolve(jsonResponse(listCount === 1
          ? [session('agent-a', 'a1'), session('agent-a', 'a2')]
          : [session('agent-a', 'a2')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useSessionStore()
    await store.loadSessions('agent-a')

    await expect(store.deleteSessions('agent-a', ['a1', 'a2'])).rejects.toThrow(
      'API error 500',
    )

    expect(listCount).toBe(2)
    expect(store.sessions.map(item => item.id)).toEqual(['a2'])
    expect(store.currentSessionId).toBe('a2')
  })
})

describe('session store URL construction', () => {
  it('encodes every dynamic path segment for detail and deletion', async () => {
    const detail: SessionDetail = {
      ...session('agent name', 'space ?#%'),
      state: {},
      events: [],
    }
    const requests: Array<{ url: string; method: string }> = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      requests.push({
        url,
        method: init?.method ?? 'GET',
      })
      if (url === '/cli-info') {
        return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
      }
      if (url.split('?')[0]!.endsWith('/sessions')) {
        return Promise.resolve(jsonResponse([detail]))
      }
      return Promise.resolve(jsonResponse(init?.method === 'DELETE'
        ? { status: 'deleted' }
        : detail))
    }))
    const store = useSessionStore()

    await store.getSessionDetail('agent name', 'space ?#%')
    await store.deleteSession('agent name', 'space ?#%')
    expect(requests.slice(0, 2)).toEqual([
      {
        url: '/apps/agent%20name/users/default/sessions/space%20%3F%23%25',
        method: 'GET',
      },
      {
        url: '/apps/agent%20name/users/default/sessions/space%20%3F%23%25',
        method: 'DELETE',
      },
    ])
  })
})

describe('session deletion errors', () => {
  it('turns an active-run conflict into an explicit stop instruction', () => {
    const error = new ApiError(409, JSON.stringify({
      detail: { code: 'SESSION_RUN_ACTIVE', status: 'RUNNING' },
    }))

    expect(sessionDeleteErrorMessage(error)).toBe(
      'This Session is still running. Stop it before deleting.',
    )
  })
})
