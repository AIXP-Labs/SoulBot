/** @vitest-environment jsdom */

// alpha.104 (04 series doc 255 final_plan Q15 甲 / doc 256 H5): a session with a stopped engine run is refused for deletion
// (409 SESSION_HAS_STOPPED_RUN) until the human confirms ending that run together with the delete (`?end_stopped=true`).
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Session } from '@/types'
import { ApiError } from '@/composables/useApi'
import { sessionDeleteErrorMessage, useSessionStore } from './session'

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

function session(appName: string, id: string): Session {
  return { id, app_name: appName, user_id: 'default', agent_name: appName, last_agent: appName, title: id, created_at: 1, last_update_time: 1 }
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

function serveDeletes() {
  const requests: Array<{ url: string; method: string }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
    if (init?.method === 'DELETE') return Promise.resolve(jsonResponse({ status: 'deleted' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(jsonResponse([session('agent-a', 'a1')]))
    throw new Error(`Unexpected request: ${url}`)
  }))
  return requests
}

beforeEach(() => {
  Object.defineProperty(window, 'localStorage', { configurable: true, value: memoryStorage() })
  window.localStorage.clear()
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('session delete with a stopped engine run (alpha.104 Q15 甲)', () => {
  it('appends ?end_stopped=true when the human confirmed ending the stopped run', async () => {
    const requests = serveDeletes()
    const store = useSessionStore()

    await store.deleteSession('agent-a', 'a1', { endStopped: true })

    expect(requests.filter(r => r.method === 'DELETE').map(r => r.url)).toEqual([
      '/apps/agent-a/users/default/sessions/a1?end_stopped=true',
    ])
  })

  it('sends a plain DELETE without the option, as before', async () => {
    const requests = serveDeletes()
    const store = useSessionStore()

    await store.deleteSession('agent-a', 'a1')
    await store.deleteSessions('agent-a', ['a1'])

    expect(requests.filter(r => r.method === 'DELETE').map(r => r.url)).toEqual([
      '/apps/agent-a/users/default/sessions/a1',
      '/apps/agent-a/users/default/sessions/a1',
    ])
  })

  it('explains the SESSION_HAS_STOPPED_RUN conflict', () => {
    const error = new ApiError(409, JSON.stringify({
      detail: { code: 'SESSION_HAS_STOPPED_RUN', cache_name: '39', stop_id: 'stop-20260925T080000Z-1' },
    }))

    expect(sessionDeleteErrorMessage(error)).toBe(
      'This session has a stopped engine run. End it first, or confirm ending it together with the delete.',
    )
    // the earlier conflict keeps its wording
    expect(sessionDeleteErrorMessage(new ApiError(409, JSON.stringify({ detail: { code: 'SESSION_RUN_ACTIVE' } })))).toBe(
      'This Session is still running. Stop it before deleting.',
    )
  })
})
