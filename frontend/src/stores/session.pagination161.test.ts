/** @vitest-environment jsdom */
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@/types'
import { useSessionStore } from './session'

function session(id: string, app = 'agent'): Session {
  return { id, app_name: 'cli', user_id: 'default', agent_name: app, last_agent: app,
    title: id, created_at: 1, last_update_time: 1 }
}
function json(value: unknown) { return new Response(JSON.stringify(value), { status: 200 }) }
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
beforeEach(() => {
  setActivePinia(createPinia())
  window.localStorage.clear()
})
afterEach(() => { vi.unstubAllGlobals() })

describe('bounded Session pagination', () => {
  it('requests one bounded page, appends unique rows only on explicit load more and preserves older selection', async () => {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input); urls.push(url)
      if (url === '/cli-info') return json({ cli_name: 'cli' })
      if (url.endsWith('?limit=100')) return json({ items: [session('new')], next_cursor: 'page+2/=' })
      if (url.endsWith('&cursor=page%2B2%2F%3D')) return json({ items: [session('new'), session('old')], next_cursor: null })
      throw new Error('unexpected request')
    }))
    const store = useSessionStore()
    store.selectSession('old')
    await store.loadSessions('agent')
    expect(urls).toEqual(['/cli-info', '/apps/agent/users/default/sessions?limit=100'])
    expect(store.currentSessionId).toBe('old')
    expect(store.sessions.map(item => item.id)).toEqual(['new'])
    await store.loadMoreSessions('agent')
    expect(store.sessions.map(item => item.id)).toEqual(['new', 'old'])
    expect(store.currentSessionId).toBe('old')
    expect(store.nextSessionsCursor).toBeNull()
    expect(store.loadingMoreSessions).toBe(false)
    await store.loadMoreSessions('agent')
    expect(urls).toHaveLength(3)
  })

  it('does not append an old page after an Agent switch, including a late response that ignores abort', async () => {
    const late = deferred<Response>()
    let oldSignal: AbortSignal | null = null
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'cli' }))
      if (url.includes('&cursor=')) { oldSignal = init?.signal ?? null; return late.promise }
      return Promise.resolve(json({ items: [session(url.includes('/other/') ? 'other' : 'one')],
        next_cursor: url.includes('/other/') ? null : 'next' }))
    }))
    const store = useSessionStore()
    await store.loadSessions('agent')
    const old = store.loadMoreSessions('agent')
    await vi.waitFor(() => expect(oldSignal).not.toBeNull())
    await store.loadSessions('other')
    expect((oldSignal as AbortSignal | null)?.aborted).toBe(true)
    late.resolve(json({ items: [session('stale')], next_cursor: 'stale-cursor' }))
    await old
    expect(store.sessions.map(item => item.id)).toEqual(['other'])
    expect(store.nextSessionsCursor).toBeNull()
    expect(store.loadingMoreSessions).toBe(false)
  })

  it('suppresses duplicate page requests and retains a failed cursor for explicit retry', async () => {
    const pending = deferred<Response>()
    let moreCalls = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'cli' }))
      if (!url.includes('&cursor=')) return Promise.resolve(json({ items: [session('one')], next_cursor: 'next' }))
      moreCalls += 1
      return moreCalls === 1 ? pending.promise : Promise.resolve(json({ items: [session('two')], next_cursor: null }))
    }))
    const store = useSessionStore()
    await store.loadSessions('agent')
    const first = store.loadMoreSessions('agent')
    await store.loadMoreSessions('agent')
    expect(moreCalls).toBe(1)
    pending.resolve(new Response('synthetic', { status: 500 }))
    await expect(first).rejects.toThrow('API error 500')
    expect(store.nextSessionsCursor).toBe('next')
    expect(store.loadingMoreSessions).toBe(false)
    await store.loadMoreSessions('agent')
    expect(store.sessions.map(item => item.id)).toEqual(['one', 'two'])
    expect(moreCalls).toBe(2)
  })

  it('rejects a non-advancing cursor without changing the list or looping', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => String(input) === '/cli-info'
      ? json({ cli_name: 'cli' }) : json({ items: [session('one')], next_cursor: 'same' })))
    const store = useSessionStore()
    await store.loadSessions('agent')
    await expect(store.loadMoreSessions('agent')).rejects.toThrow('did not advance')
    expect(store.sessions.map(item => item.id)).toEqual(['one'])
    expect(store.nextSessionsCursor).toBe('same')
  })

  it('does not commit or alert through a released caller lease on the same Agent', async () => {
    const late = deferred<Response>()
    let owns = true
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'cli' }))
      if (url.includes('&cursor=')) return late.promise
      return Promise.resolve(json({ items: [session('one')], next_cursor: 'next' }))
    }))
    const store = useSessionStore()
    await store.loadSessions('agent')
    const more = store.loadMoreSessions('agent', () => owns)
    owns = false
    late.resolve(json({ items: [session('hidden')], next_cursor: null }))
    await more
    expect(store.sessions.map(item => item.id)).toEqual(['one'])
    expect(store.nextSessionsCursor).toBe('next')
    expect(store.loadingMoreSessions).toBe(false)
  })
})
