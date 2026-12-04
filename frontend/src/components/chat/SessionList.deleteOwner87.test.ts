/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionList from './SessionList.vue'
import { useAgentStore } from '@/stores/agent'
import { useSessionStore } from '@/stores/session'
import type { Session } from '@/types'

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(r => { resolve = r }); return { promise, resolve } }
type DeleteCall = { url: string; reply: ReturnType<typeof deferred<Response>>; decoded: boolean }
const mounted: { app: App; live: boolean; el: HTMLElement }[] = []
const pending: DeleteCall[] = []
const flush = async () => { await nextTick(); await new Promise(r => setTimeout(r, 0)); await nextTick() }
beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'A'], ['soulbot:lastSession', 'shared']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.spyOn(window, 'alert').mockImplementation(() => {})
})
afterEach(async () => {
  for (const call of pending.splice(0)) call.reply.resolve(json({ status: 'deleted' }))
  await flush()
  for (const row of mounted.splice(0)) { if (row.live) row.app.unmount(); row.el.remove() }
  vi.restoreAllMocks(); vi.unstubAllGlobals()
})

async function fixture(options: { provider?: string; bId?: string } = {}) {
  const apps: Record<string, Session[]> = Object.fromEntries(['A', 'B'].map(name => [name, [
    { id: name === 'B' ? options.bId ?? 'shared' : 'shared', app_name: options.provider ?? name, user_id: 'default',
      agent_name: name, last_agent: name, title: `${name} target`, created_at: 1, last_update_time: 2 },
    { id: `other${name}`, app_name: options.provider ?? name, user_id: 'default', agent_name: name,
      last_agent: name, title: `${name} other`, created_at: 1, last_update_time: 2 },
  ]]))
  const calls: DeleteCall[] = [], requests: { url: string; method: string }[] = []
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if (method === 'DELETE') {
      const call: DeleteCall = { url, reply: deferred<Response>(), decoded: false }; calls.push(call); pending.push(call)
      return call.reply.promise.then(response => {
        const text = response.text.bind(response)
        response.text = async () => { const value = await text(); call.decoded = true; return value }
        return response
      })
    }
    if (method !== 'GET') throw new Error(`Unexpected mutation ${method} ${url}`)
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: options.provider ?? '' }))
    const list = /^\/apps\/([AB])\/users\/default\/sessions$/.exec(url.split('?')[0]!)
    if (list) return Promise.resolve(json(apps[list[1]!]!))
    throw new Error(`Unexpected fixture request ${method} ${url}`)
  }))
  const pinia = createPinia(), agent = useAgentStore(pinia), store = useSessionStore(pinia)
  agent.selectAgent('A'); await agent.loadCliInfo(); await store.loadSessions('A')
  const shown = ref(true), el = document.createElement('div'); document.body.append(el)
  function mount() {
    const app = createApp({ render: () => h(KeepAlive, null, { default: () => shown.value ? h(SessionList) : h('div', 'other page') }) })
    app.use(pinia); app.mount(el); const row = { app, el, live: true }; mounted.push(row); return row
  }
  let row = mount(); await flush()
  const dialog = () => el.querySelector('[role="alertdialog"]')
  const button = (title: string) => Array.from(el.querySelectorAll('.session-item')).find(item => item.textContent?.includes(title))!.querySelector<HTMLButtonElement>('.del-btn')!
  const open = async (title: string) => { button(title).click(); await flush() }
  const confirm = async () => { dialog()!.querySelector<HTMLButtonElement>('.btn-danger')!.click(); await flush() }
  const reply = async (index: number, status = 200) => {
    const call = calls[index]!
    call.reply.resolve(status === 409 ? json({ detail: { code: 'SESSION_HAS_STOPPED_RUN', cache_name: 'cacheA7', stop_id: 'stopA' } }, 409)
      : status >= 400 ? json({ detail: 'temporary failure' }, status) : json({ status: 'deleted' }))
    await vi.waitFor(() => expect(call.decoded).toBe(true)); await flush()
  }
  const switchApp = async (name: 'A' | 'B') => {
    agent.selectAgent(name); store.selectSession(null); await store.loadSessions(name); await flush()
  }
  return { el, calls, requests, dialog, button, open, confirm, reply, switchApp, store, agent,
    leave: async () => { shown.value = false; await flush() },
    returnToView: async () => { shown.value = true; await flush() },
    remount: async () => { row.app.unmount(); row.live = false; row = mount(); await flush() },
  }
}
async function begin(f: Awaited<ReturnType<typeof fixture>>, title = 'A target') {
  await f.open(title); expect(f.dialog()?.textContent).toContain(title); await f.confirm()
  await vi.waitFor(() => expect(f.calls).toHaveLength(1))
}

describe('86 four delete-owner controls', () => {
  it('keeps normal stopped-run confirmation on captured A', async () => {
    const f = await fixture(); await begin(f); await f.reply(0, 409)
    expect(f.dialog()?.textContent).toContain('A target'); await f.confirm()
    expect(f.calls[1]?.url).toBe('/apps/A/users/default/sessions/shared?end_stopped=true')
    await f.reply(1)
  })
  it('discards delayed A409 after B selection and lets B start its own deletion', async () => {
    const f = await fixture(); await begin(f); await f.switchApp('B'); await f.reply(0, 409)
    expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(1)
    await f.open('B target'); await f.confirm()
    expect(f.calls[1]?.url).toBe('/apps/B/users/default/sessions/shared')
    await f.reply(1)
  })
  it('does not reissue a successful A deletion after switching to B', async () => {
    const f = await fixture(); await begin(f); await f.switchApp('B'); await f.reply(0)
    expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(1); expect(window.alert).not.toHaveBeenCalled()
  })
  it('invalidates the old confirmation lease across A B A while retaining the sent request', async () => {
    const f = await fixture(); await begin(f); await f.switchApp('B'); await f.switchApp('A')
    expect(f.button('A target').disabled).toBe(true)
    await f.reply(0, 409); expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(1)
    expect(f.button('A target').disabled).toBe(false)
  })
})

it('blocks repeated same-target clicks while a confirmed DELETE is still in flight', async () => {
  const f = await fixture(); await begin(f); expect(f.button('A target').disabled).toBe(true)
  await f.open('A target'); expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(1)
  await f.reply(0); expect(f.button('A target').disabled).toBe(false)
})

it('does not send old SID into a different-App different-SID list', async () => {
  const f = await fixture({ bId: 'onlyB' }); await begin(f); await f.switchApp('B'); await f.reply(0, 409)
  expect(f.dialog()).toBeNull(); await f.open('B target'); await f.confirm()
  expect(f.calls[1]?.url).toBe('/apps/B/users/default/sessions/onlyB'); await f.reply(1)
})

it('clears an already shown escalation when its App changes', async () => {
  const f = await fixture(); await begin(f); await f.reply(0, 409)
  expect(f.dialog()?.textContent).toContain('A target'); await f.switchApp('B')
  expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(1)
})

it.each(['first', 'second'] as const)('ignores a late ordinary error in %s stage after leaving its scope', async stage => {
  const f = await fixture(); await begin(f)
  if (stage === 'second') { await f.reply(0, 409); await f.confirm() }
  await f.switchApp('B'); await f.reply(stage === 'first' ? 0 : 1, 503)
  expect(window.alert).not.toHaveBeenCalled(); expect(f.dialog()).toBeNull()
  expect(f.calls.every(call => call.url.startsWith('/apps/A/'))).toBe(true)
})

it('does not replace a newer same-App target prompt with an older409', async () => {
  const f = await fixture(); await begin(f); await f.open('A other'); await f.reply(0, 409)
  expect(f.el.querySelectorAll('[role="alertdialog"]')).toHaveLength(1)
  expect(f.dialog()?.textContent).toContain('A other'); expect(f.dialog()?.textContent).not.toContain('A target')
  await f.confirm(); expect(f.calls[1]?.url).toBe('/apps/A/users/default/sessions/otherA'); await f.reply(1)
})

it('an old finally cannot release a different new in-flight operation', async () => {
  const f = await fixture(); await begin(f); await f.switchApp('B'); await f.open('B target'); await f.confirm()
  expect(f.button('B target').disabled).toBe(true); await f.reply(0)
  expect(f.button('B target').disabled).toBe(true)
  await f.reply(1); expect(f.button('B target').disabled).toBe(false)
})

it.each(['pending', 'escalated'] as const)('KeepAlive deactivation retires the %s confirmation lease', async phase => {
  const f = await fixture(); await begin(f)
  if (phase === 'escalated') await f.reply(0, 409)
  await f.leave()
  if (phase === 'pending') await f.reply(0, 409)
  await f.returnToView()
  expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(1); expect(window.alert).not.toHaveBeenCalled()
})

it('unmounted old-instance errors cannot change or release a new instance operation', async () => {
  const f = await fixture(); await begin(f); await f.remount(); await f.switchApp('B'); await f.open('B target'); await f.confirm()
  expect(f.button('B target').disabled).toBe(true); await f.reply(0, 503)
  expect(window.alert).not.toHaveBeenCalled(); expect(f.button('B target').disabled).toBe(true)
  await f.reply(1)
})

it('an initial prompt cannot be accepted after its App identity changed', async () => {
  const f = await fixture(); await f.open('A target'); await f.switchApp('B')
  expect(f.dialog()).toBeNull(); expect(f.calls).toHaveLength(0)
})

it('accepts CLI provider identity and joins the same physical Session across route aliases', async () => {
  const f = await fixture({ provider: 'codex_cli' }); await begin(f)
  expect(f.calls[0]?.url).toBe('/apps/A/users/default/sessions/shared')
  await f.switchApp('B'); expect(f.button('B target').disabled).toBe(true)
  await f.reply(0); expect(f.button('B target').disabled).toBe(false)
  expect(f.requests.every(row => row.method === 'GET' || row.method === 'DELETE')).toBe(true)
})
