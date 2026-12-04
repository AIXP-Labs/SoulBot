/** @vitest-environment jsdom */

// alpha.105 (04 series doc 259 / spec §0.3 row "§3 row B", §2.5): the host reuses RunStatus INTERRUPTED with the error codes
// SUPPLY_INTERRUPTED (a question was posted) / SUPPLY_WAITING (a wait notice or probe); the chat reads `error_code` from the run
// record the store lists (`GET …/runs?limit=1`), the same field `RunRecord.to_dict()` has carried since the run store existed.
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SessionRun } from '@/types'
import { useSessionStore } from './session'

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json' } })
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

const WAITING_RUN: SessionRun = {
  run_id: 'run-7', session_app: 'agent-a', session_user: 'default', session_id: 'a1', invocation_id: 'turn-7', source_channel: 'web',
  owner_instance_id: 'runtime', status: 'INTERRUPTED', started_at: 1, ended_at: 2, last_seq: 3, terminal_seq: 3, canonical_event_id: null,
  finalized_at: 2, error_code: 'SUPPLY_WAITING', functional_status: null, functional_error_code: null,
}

function serveRuns() {
  const requests: Array<{ url: string; method: string }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'codex' }))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(jsonResponse([WAITING_RUN]))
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

describe('session run error_code (alpha.105)', () => {
  it('reads SUPPLY_WAITING from the latest run record', async () => {
    const requests = serveRuns()
    const store = useSessionStore()

    const [latest] = await store.listSessionRuns('agent-a', 'a1', 1)

    expect(requests.filter(r => r.url.includes('/runs')).map(r => `${r.method} ${r.url}`)).toEqual([
      'GET /apps/agent-a/users/default/sessions/a1/runs?limit=1',
    ])
    expect(latest?.status).toBe('INTERRUPTED')
    const code: string | null = latest!.error_code   // typed on SessionRun, not read through an index signature
    expect(code).toBe('SUPPLY_WAITING')
  })
})
