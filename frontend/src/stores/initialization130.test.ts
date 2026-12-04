/** @vitest-environment jsdom */
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { useAgentStore } from './agent'
import { useSessionStore } from './session'

afterEach(() => vi.unstubAllGlobals())
const json = (value: unknown) => new Response(JSON.stringify(value))
function setup() {
  const local = new Map<string, string>()
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => local.get(key) ?? null, setItem: (key: string, value: string) => local.set(key, value), removeItem: (key: string) => local.delete(key),
  } })
  setActivePinia(createPinia())
  return { agents: useAgentStore(), sessions: useSessionStore() }
}
const session = (id: string) => ({ id, app_name: 'Owner', user_id: 'default', agent_name: 'Owner', title: id, created_at: 1, last_update_time: 2 })

it('rejects an expired initializer before starting any shared store operation', async () => {
  const { agents, sessions } = setup(), fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  await agents.loadAgents(() => false); await agents.loadCliInfo(() => false); await sessions.loadSessions('Owner', () => false)
  expect(fetcher).not.toHaveBeenCalled()
  expect(sessions.currentApp).toBeNull()
})

it.each(['agents', 'cli'] as const)('does not commit late %s reads after its caller lease expires', async kind => {
  const { agents } = setup()
  let active = true, release!: (response: Response) => void
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { release = resolve })))
  const pending = kind === 'agents' ? agents.loadAgents(() => active) : agents.loadCliInfo(() => active)
  active = false
  release(json(kind === 'agents' ? ['LATE'] : { cli_name: 'LATE' })); await pending
  expect(agents.agents).toEqual([]); expect(agents.currentAgent).toBeNull(); expect(agents.cliName).toBe('')
})

it.each(['cli', 'sessions', 'created'] as const)('checks the caller lease after the session %s await', async phase => {
  const { sessions } = setup()
  let active = true, release!: (response: Response) => void
  const requests: { url: string; method: string }[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if ((phase === 'cli' && url === '/cli-info') || (phase === 'sessions' && url.split('?')[0]!.endsWith('/sessions')) || (phase === 'created' && method === 'POST')) {
      return new Promise<Response>(resolve => { release = resolve })
    }
    return Promise.resolve(json(url === '/cli-info' ? { cli_name: 'codex_cli' } : []))
  }))
  const pending = sessions.loadSessions('Owner', () => active)
  await vi.waitFor(() => expect(release).toBeTypeOf('function'))
  active = false
  release(json(phase === 'cli' ? { cli_name: 'codex_cli' } : phase === 'sessions' ? [] : session('LATE')))
  await pending
  expect(sessions.currentSessionId).toBeNull()
  expect(requests.filter(r => r.method === 'POST')).toHaveLength(phase === 'created' ? 1 : 0)
  expect(requests.filter(r => r.url.split('?')[0]!.endsWith('/sessions') && r.method === 'GET')).toHaveLength(phase === 'cli' ? 0 : 1)
})

it('lets another consumer finish its newer shared store read after the old view lease expires', async () => {
  const { sessions, agents } = setup()
  let active = true, releaseOld!: (response: Response) => void, releaseNew!: (response: Response) => void
  const signals: AbortSignal[] = []
  let reads = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/list-apps') {
      signals.push(init!.signal as AbortSignal)
      return new Promise<Response>(resolve => { if (++reads === 1) releaseOld = resolve; else releaseNew = resolve })
    }
    return Promise.resolve(json(url === '/cli-info' ? { cli_name: 'codex_cli' } : [session('CURRENT')]))
  }))
  const old = agents.loadAgents(() => active)
  active = false
  const current = agents.loadAgents()
  releaseOld(json(['LATE'])); await old
  expect(signals[1]!.aborted).toBe(false)
  releaseNew(json(['CURRENT'])); await current
  await sessions.loadSessions('Owner')
  expect(agents.currentAgent).toBe('CURRENT'); expect(sessions.currentSessionId).toBe('CURRENT')
})
