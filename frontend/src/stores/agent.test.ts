/** @vitest-environment jsdom */

import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { AgentInfo } from '@/types'
import { useAgentStore } from './agent'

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

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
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

function agentInfo(name: string, description = name): AgentInfo {
  return { name, description, sub_agents: [] }
}

beforeEach(() => {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage(),
  })
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('agent store request ownership', () => {
  it('aborts an invalidated detail request and resolves the shared read as stale', async () => {
    let detailSignal: AbortSignal | null = null
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      detailSignal = init?.signal ?? null
      return new Promise<Response>((_resolve, reject) => {
        detailSignal?.addEventListener('abort', () => {
          reject(new DOMException('invalidated', 'AbortError'))
        }, { once: true })
      })
    }))
    const store = useAgentStore()

    const detail = store.loadAgentInfo('agent_a')
    await vi.waitFor(() => expect(detailSignal).not.toBeNull())
    store.invalidateAgentInfo('agent_a')

    await expect(detail).resolves.toBeNull()
    expect((detailSignal as AbortSignal | null)?.aborted).toBe(true)
    expect(store.agentInfo.agent_a).toBeUndefined()
  })

  it('keeps the newest Agent list when an older request resolves last', async () => {
    const oldList = deferred<Response>()
    const newList = deferred<Response>()
    const responses = [oldList, newList]
    vi.stubGlobal('fetch', vi.fn(() => responses.shift()!.promise))
    const store = useAgentStore()

    const first = store.loadAgents()
    const second = store.loadAgents()
    newList.resolve(jsonResponse(['agent_b']))
    await second
    oldList.resolve(jsonResponse(['agent_a']))
    await first

    expect(store.agents).toEqual(['agent_b'])
    expect(store.currentAgent).toBe('agent_b')
    expect(window.localStorage.getItem('soulbot:lastAgent')).toBe('agent_b')
  })

  it('does not let an older CLI failure erase a newer identity', async () => {
    const oldRequest = deferred<Response>()
    const newRequest = deferred<Response>()
    const responses = [oldRequest, newRequest]
    vi.stubGlobal('fetch', vi.fn(() => responses.shift()!.promise))
    const store = useAgentStore()

    const first = store.loadCliInfo()
    const second = store.loadCliInfo()
    newRequest.resolve(jsonResponse({ cli_name: 'codex' }))
    await second
    oldRequest.resolve(jsonResponse({ detail: 'offline' }, 503))
    await first

    expect(store.cliName).toBe('codex')
  })

  it('clears an unavailable persisted Agent from memory and storage', async () => {
    window.localStorage.setItem('soulbot:lastAgent', 'removed_agent')
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(jsonResponse([]))))
    const store = useAgentStore()

    await store.loadAgents()

    expect(store.currentAgent).toBeNull()
    expect(window.localStorage.getItem('soulbot:lastAgent')).toBeNull()
  })

  it('prevents a late detail response from reviving a deleted Agent', async () => {
    const detail = deferred<Response>()
    let listCount = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/list-apps') {
        listCount += 1
        return Promise.resolve(jsonResponse(listCount === 1 ? ['agent_a'] : []))
      }
      if (url === '/apps/agent_a') return detail.promise
      if (url === '/agents/agent_a' && init?.method === 'DELETE') {
        return Promise.resolve(jsonResponse({ name: 'agent_a', status: 'deleted' }))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const store = useAgentStore()
    await store.loadAgents()

    const oldDetail = store.loadAgentInfo('agent_a')
    await store.deleteAgent('agent_a')
    detail.resolve(jsonResponse(agentInfo('agent_a', 'stale')))
    await oldDetail

    expect(store.agents).toEqual([])
    expect(store.agentInfo.agent_a).toBeUndefined()
    expect(store.currentAgent).toBeNull()
    expect(window.localStorage.getItem('soulbot:lastAgent')).toBeNull()
  })

  it('shares one in-flight detail read for the same Agent identity', async () => {
    const detail = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn(() => detail.promise))
    const store = useAgentStore()

    const first = store.loadAgentInfo('agent_a')
    const second = store.loadAgentInfo('agent_a')
    expect(fetch).toHaveBeenCalledTimes(1)
    detail.resolve(jsonResponse(agentInfo('agent_a')))

    await expect(first).resolves.toEqual(agentInfo('agent_a'))
    await expect(second).resolves.toEqual(agentInfo('agent_a'))
    expect(fetch).toHaveBeenCalledTimes(1)
  })
})

describe('agent store mutation truth', () => {
  it('publishes a successful create without depending on follow-up reads', async () => {
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/agents/create' && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ name: 'new_agent', status: 'created' }))
      }
      throw new Error(`Unexpected follow-up request: ${url}`)
    }))
    const store = useAgentStore()

    await store.createAgent('new_agent', 'basic')

    expect(store.agents).toEqual(['new_agent'])
    expect(store.currentAgent).toBe('new_agent')
  })

  it('publishes a successful delete without depending on follow-up reads', async () => {
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/list-apps') return Promise.resolve(jsonResponse(['agent_a']))
      if (url === '/apps/agent_a') return Promise.resolve(jsonResponse(agentInfo('agent_a')))
      if (url === '/agents/agent_a' && init?.method === 'DELETE') {
        return Promise.resolve(jsonResponse({ name: 'agent_a', status: 'deleted' }))
      }
      throw new Error(`Unexpected follow-up request: ${url}`)
    }))
    const store = useAgentStore()
    await store.loadAgents()
    await store.loadAgentInfo('agent_a')

    await store.deleteAgent('agent_a')

    expect(store.agents).toEqual([])
    expect(store.agentInfo.agent_a).toBeUndefined()
    expect(store.currentAgent).toBeNull()
  })
})
