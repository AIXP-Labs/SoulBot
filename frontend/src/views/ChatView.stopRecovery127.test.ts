/** @vitest-environment jsdom */
import { createApp, defineComponent, h, KeepAlive, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import { useAgentStore } from '@/stores/agent'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
const releases: Array<() => void> = []
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const stop = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')
const retry = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('[data-testid="btn-retry-stop"]')
const notice = (el: HTMLElement) => el.querySelector('[data-testid="stopped-notice"]')?.textContent ?? ''

afterEach(async () => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  for (const release of releases.splice(0)) release()
  await nextTick()
  vi.unstubAllGlobals()
})

async function fixture(options: { deferredRetry?: boolean; deferredInitial?: boolean } = {}) {
  const local = new Map([['soulbot:lastAgent', 'Alpha'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => local.get(key) ?? null,
    setItem: (key: string, value: string) => local.set(key, value),
    removeItem: (key: string) => local.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
  const requests: Array<{ url: string; method: string }> = []
  const counts = new Map<string, number>()
  const replies = new Map<string, (response: Response) => void>()
  const session = (id: string, app = 'Alpha') => ({ id, app_name: app, user_id: 'default', agent_name: app, last_agent: app, title: id, created_at: 1, last_update_time: 2 })
  const run = (id: string) => ({ run_id: `run-${id}`, invocation_id: `inv-${id}`, status: 'RUNNING', started_at: 1, ended_at: null, last_seq: 1, terminal_seq: null, canonical_event_id: null, finalized_at: null, error_code: null, functional_status: 'UNVERIFIED', functional_error_code: null })
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    requests.push({ url, method })
    if (url === '/list-apps') return Promise.resolve(json(['Alpha', 'Beta']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    const app = /\/apps\/([^/]+)/.exec(url)?.[1] ?? 'Alpha'
    const id = /\/sessions\/([^/?]+)(?:\/|$)/.exec(url)?.[1] ?? 'A'
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session('A', app), session('B', app)]))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(run(id)))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run(id)]))
    if (/\/sessions\/[^/]+$/.test(url)) return Promise.resolve(json({ ...session(id, app), state: {}, events: [] }))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(id), through_seq: 1, next_after_seq: null, events: [{ seq: 1, event: { id: `partial-${app}-${id}`, author: app, invocation_id: `inv-${id}`, partial: true, timestamp: 1, content: { role: 'model', parts: [{ text: `OWNER_PARTIAL_${app}_${id}` }] } } }] }))
    if (url.includes('/events?after_seq=1')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        init?.signal?.addEventListener('abort', () => { try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* closed */ } }, { once: true })
      },
    }), { headers: { 'X-SoulBot-Run-Id': `run-${id}` } }))
    if (url.endsWith('/cancel')) {
      const key = `${app}/${id}`
      const count = (counts.get(key) ?? 0) + 1
      counts.set(key, count)
      if (count === 1 && !options.deferredInitial) return Promise.resolve(json({ detail: 'synthetic stop failure' }, 503))
      if (count === 1) return new Promise<Response>(resolve => { replies.set(key, resolve); releases.push(() => resolve(json({ status: 'CANCELLED' }))) })
      if (!options.deferredRetry) return Promise.resolve(json({ run_id: `run-${id}`, status: 'CANCELLED' }))
      return new Promise<Response>(resolve => { replies.set(key, resolve); releases.push(() => resolve(json({ status: 'CANCELLED' }))) })
    }
    if (url === '/run_sse') return Promise.resolve(new Response('data: {"author":"Alpha","content":{"parts":[{"text":"NEW_SEND"}]}}\n\n'))
    throw new Error('Unexpected isolated request ' + url)
  }))
  const pinia = createPinia(), visible = ref(true)
  const host = defineComponent({ setup: () => () => h(KeepAlive, null, { default: () => visible.value ? h(ChatView) : null }) })
  const app = createApp(host), el = document.createElement('div')
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  const sessions = useSessionStore(pinia), agents = useAgentStore(pinia)
  await vi.waitFor(() => expect(stop(el)).not.toBeNull())
  await vi.waitFor(() => expect(el.textContent).toContain('OWNER_PARTIAL_Alpha_A'))
  return { app, el, visible, sessions, agents, requests,
    count: (app = 'Alpha', id = 'A') => counts.get(`${app}/${id}`) ?? 0,
    async failStop() {
      stop(el)!.click()
      await vi.waitFor(() => expect(notice(el)).toContain('Stop failed: Server error 503'))
      expect(stop(el)).toBeNull()
    },
    async offer() { await vi.waitFor(() => expect(retry(el)).not.toBeNull()); return retry(el)! },
    reply(status = 200, app = 'Alpha', id = 'A') { expect(replies.has(`${app}/${id}`)).toBe(true); replies.get(`${app}/${id}`)!(json({ status: 'CANCELLED' }, status)) },
    assertNoExecution() { expect(requests.filter(r => r.method === 'POST' && !r.url.endsWith('/cancel'))).toEqual([]) },
  }
}

it('offers explicit retry after same-RID observed Stop503, preserving text/error and no automatic POST', async () => {
  const f = await fixture(); await f.failStop()
  await f.offer()
  expect(f.el.textContent).toContain('OWNER_PARTIAL_Alpha_A')
  expect(notice(f.el)).toContain('Stop failed: Server error 503')
  expect(f.count()).toBe(1); f.assertNoExecution()
  retry(f.el)!.click()
  await vi.waitFor(() => expect(notice(f.el)).toContain('已停止'))
  expect(f.count()).toBe(2); expect(retry(f.el)).toBeNull()
  expect(f.el.textContent).toContain('OWNER_PARTIAL_Alpha_A'); f.assertNoExecution()
})

it('deduplicates pending explicit retries and keeps the original failure/body while pending', async () => {
  const f = await fixture({ deferredRetry: true }); await f.failStop()
  const button = await f.offer(); button.click(); await nextTick()
  expect(button.disabled).toBe(true)
  button.dispatchEvent(new Event('click', { bubbles: true })); button.click(); await nextTick()
  expect(f.count()).toBe(2)
  expect(notice(f.el)).toContain('Stop failed: Server error 503')
  expect(f.el.textContent).toContain('OWNER_PARTIAL_Alpha_A')
  f.reply(); await vi.waitFor(() => expect(retry(f.el)).toBeNull()); f.assertNoExecution()
})

it('keeps a retry available after another explicit failure without repeating it automatically', async () => {
  const f = await fixture({ deferredRetry: true }); await f.failStop()
  ;(await f.offer()).click(); await nextTick(); f.reply(503)
  await vi.waitFor(() => expect(retry(f.el)?.disabled).toBe(false))
  expect(f.count()).toBe(2); expect(notice(f.el)).toContain('Stop failed: Server error 503')
  expect(f.el.textContent).toContain('OWNER_PARTIAL_Alpha_A'); f.assertNoExecution()
})

it.each([200, 503])('ignores a late retry result %s after switching Session and preserves its controls', async status => {
  const f = await fixture({ deferredRetry: true }); await f.failStop()
  ;(await f.offer()).click(); await nextTick()
  f.sessions.selectSession('B'); await nextTick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('OWNER_PARTIAL_Alpha_B'))
  f.reply(status); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe('')
  expect(stop(f.el)?.disabled).toBe(false); expect(f.count('Alpha', 'B')).toBe(0); f.assertNoExecution()
})

it('invalidates an old offer synchronously across A-B-A before Vue batches the main history watcher', async () => {
  const f = await fixture(); await f.failStop(); await f.offer()
  f.sessions.selectSession('B'); f.sessions.selectSession('A'); await nextTick()
  expect(retry(f.el)).toBeNull(); expect(f.count()).toBe(1); f.assertNoExecution()
})

it('cannot create an offer from the original Stop failure after a same-tick A-B-A', async () => {
  const f = await fixture({ deferredInitial: true }); stop(f.el)!.click(); await nextTick()
  f.sessions.selectSession('B'); f.sessions.selectSession('A'); await nextTick()
  f.reply(503); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe(''); expect(f.count()).toBe(1); f.assertNoExecution()
})

it('ignores a retry success after a same-tick A-B-A rather than publishing into the new epoch', async () => {
  const f = await fixture({ deferredRetry: true }); await f.failStop(); (await f.offer()).click(); await nextTick()
  f.sessions.selectSession('B'); f.sessions.selectSession('A'); await nextTick()
  f.reply(200); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).not.toContain('已停止'); expect(f.count()).toBe(2); f.assertNoExecution()
})

it('cannot release a different Session retry pending slot when the older action completes', async () => {
  const f = await fixture({ deferredRetry: true }); await f.failStop(); (await f.offer()).click(); await nextTick()
  f.sessions.selectSession('B'); await nextTick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('OWNER_PARTIAL_Alpha_B'))
  await f.failStop(); (await f.offer()).click(); await nextTick()
  f.reply(200); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(retry(f.el)?.disabled).toBe(true); expect(notice(f.el)).toContain('Stop failed: Server error 503')
  f.reply(200, 'Alpha', 'B'); await vi.waitFor(() => expect(retry(f.el)).toBeNull())
  expect(f.count()).toBe(2); expect(f.count('Alpha', 'B')).toBe(2); f.assertNoExecution()
})

it('ignores a late success after Agent changes and never targets the new Agent', async () => {
  const f = await fixture({ deferredRetry: true }); await f.failStop()
  ;(await f.offer()).click(); await nextTick()
  f.agents.selectAgent('Beta'); await nextTick()
  await vi.waitFor(() => expect(f.el.textContent).toContain('OWNER_PARTIAL_Beta_A'))
  f.reply(200); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(retry(f.el)).toBeNull(); expect(notice(f.el)).toBe(''); expect(f.count('Beta')).toBe(0); f.assertNoExecution()
})

it('does not resurrect an offer or late retry notice after KeepAlive deactivation', async () => {
  const f = await fixture({ deferredRetry: true }); await f.failStop()
  ;(await f.offer()).click(); await nextTick()
  f.visible.value = false; await nextTick(); f.reply(503); await nextTick()
  f.visible.value = true; await nextTick()
  await vi.waitFor(() => expect(stop(f.el)).not.toBeNull())
  expect(retry(f.el)).toBeNull(); expect(f.count()).toBe(2); f.assertNoExecution()
})

it('clears an offer before a new user Send begins, without issuing another cancellation', async () => {
  const f = await fixture(); await f.failStop(); await f.offer()
  const input = f.el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'new human turn'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  f.el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await nextTick()
  expect(retry(f.el)).toBeNull(); expect(f.count()).toBe(1)
  expect(f.requests.filter(r => r.url === '/run_sse' && r.method === 'POST')).toHaveLength(1)
})
