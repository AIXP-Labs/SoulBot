/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
const cleanup: Array<() => void> = []
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const stop = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')
const session = (id: string) => ({ id, app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: id, created_at: 1, last_update_time: 2 })

afterEach(async () => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  for (const finish of cleanup.splice(0)) finish()
  await Promise.resolve()
  vi.unstubAllGlobals()
})

async function fixture(deferFirstHeader = false) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'A']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
  const running = new Set<string>()
  const requests: Array<{ url: string; method: string }> = []
  const cancelReplies = new Map<string, (response: Response) => void>()
  let releaseHeader: (() => void) | undefined
  const run = (id: string) => ({ run_id: `run-${id}`, invocation_id: `turn-${id}`, status: 'RUNNING',
    started_at: 1, ended_at: null, last_seq: 0, terminal_seq: null, canonical_event_id: null,
    finalized_at: null, error_code: null, functional_status: 'UNVERIFIED', functional_error_code: null })
  const stream = (id: string, init?: RequestInit) => new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      init?.signal?.addEventListener('abort', () => {
        try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ }
      }, { once: true })
    },
  }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': `run-${id}` } })
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    requests.push({ url, method })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session('A'), session('B')]))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    const id = /\/sessions\/([AB])(?:\/|$)/.exec(url)?.[1]
    if (url.endsWith('/active-run')) return Promise.resolve(json(id && running.has(id) ? run(id) : null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([]))
    if (/\/sessions\/[AB]$/.test(url)) return Promise.resolve(json({ ...session(id!), state: {}, events: [] }))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(id!), through_seq: 0, next_after_seq: null, events: [] }))
    if (url.includes('/events?after_seq=0')) return Promise.resolve(stream(id!, init))
    if (url === '/run_sse') {
      const id = (JSON.parse(String(init?.body)) as { session_id: string }).session_id
      running.add(id)
      if (id === 'A' && deferFirstHeader) {
        return new Promise<Response>((resolve, reject) => {
          releaseHeader = () => resolve(stream(id, init))
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
        })
      }
      return Promise.resolve(stream(id, init))
    }
    if (url.endsWith('/cancel')) return new Promise<Response>(resolve => {
      cancelReplies.set(id!, resolve)
      cleanup.push(() => resolve(json({ status: 'cancelled' })))
    })
    throw new Error('Unexpected fixture request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  const store = useSessionStore(pinia)
  await vi.waitFor(() => expect(el.querySelector('.chat-input')).not.toBeNull())
  return { el, store, requests,
    async send(text: string) {
      await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')!.disabled).toBe(false))
      const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
      input.value = text; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
      el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await vi.waitFor(() => expect(stop(el)).not.toBeNull())
    },
    async select(id: string) {
      store.selectSession(id); await nextTick()
      await vi.waitFor(() => expect(el.textContent).not.toContain('正在加载已保存的记录'))
    },
    async press(id: string) {
      expect(stop(el)!.disabled).toBe(false); stop(el)!.click()
      await vi.waitFor(() => expect(cancelReplies.has(id)).toBe(true))
    },
    reply(id: string, status = 200) { expect(cancelReplies.has(id)).toBe(true); cancelReplies.get(id)!(json({ status: 'cancelled' }, status)) },
    async header() { expect(releaseHeader).toBeDefined(); releaseHeader!(); await nextTick() },
    cancelCount(id: string) { return requests.filter(row => row.method === 'POST' && row.url.endsWith(`/runs/run-${id}/cancel`)).length },
    get headerPending() { return releaseHeader !== undefined },
  }
}

it('keeps B Stop usable when switching from A without an outstanding cancel', async () => {
  const view = await fixture(); await view.send('A'); await view.select('B'); await view.send('B')
  expect(stop(view.el)!.disabled).toBe(false)
  expect(view.cancelCount('A')).toBe(0); expect(view.cancelCount('B')).toBe(0)
})

it('does not let pending A disable B Stop (review50)', async () => {
  const view = await fixture(); await view.send('A'); await view.press('A')
  await view.select('B'); await view.send('B')
  expect(stop(view.el)!.disabled).toBe(false)
  await view.press('B')
  expect(view.cancelCount('A')).toBe(1); expect(view.cancelCount('B')).toBe(1)
})

it.each([200, 500])('A completion %s cannot release B pending controls or publish an A notice', async status => {
  const view = await fixture(); await view.send('A'); await view.press('A')
  await view.select('B'); await view.send('B'); await view.press('B')
  view.reply('A', status); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(stop(view.el)!.disabled).toBe(true)
  expect(view.el.querySelector('[data-testid="stopped-notice"]')).toBeNull()
  stop(view.el)!.click(); expect(view.cancelCount('B')).toBe(1)
  view.reply('B')
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="stopped-notice"]')?.textContent).toContain('已停止'))
})

it('reuses A pending cancellation on A to B to A without repeating the mutation', async () => {
  const view = await fixture(); await view.send('A'); await view.press('A')
  await view.select('B'); await view.send('B'); await view.select('A')
  await vi.waitFor(() => expect(stop(view.el)).not.toBeNull())
  expect(stop(view.el)!.disabled).toBe(true); stop(view.el)!.click()
  expect(view.cancelCount('A')).toBe(1)
  expect(view.requests.filter(row => row.url === '/run_sse')).toHaveLength(2)
  view.reply('A')
  await vi.waitFor(() => expect(stop(view.el)!.disabled).toBe(false))
  expect(view.el.querySelector('[data-testid="stopped-notice"]')).toBeNull()
})

it('keeps a pre-header Stop pending after the same observation learns its Run id', async () => {
  const view = await fixture(true); await view.send('A')
  await vi.waitFor(() => expect(view.headerPending).toBe(true))
  stop(view.el)!.click(); await nextTick(); expect(stop(view.el)!.disabled).toBe(true)
  await view.header(); await vi.waitFor(() => expect(view.cancelCount('A')).toBe(1))
  expect(stop(view.el)!.disabled).toBe(true)
  await view.select('B'); await view.send('B')
  expect(stop(view.el)!.disabled).toBe(false)
  await view.select('A'); await vi.waitFor(() => expect(stop(view.el)).not.toBeNull())
  expect(stop(view.el)!.disabled).toBe(true); stop(view.el)!.click()
  expect(view.cancelCount('A')).toBe(1)
})

it('releases an abandoned unknown-id Stop without blocking a different Session', async () => {
  const view = await fixture(true); await view.send('A'); stop(view.el)!.click(); await nextTick()
  await view.select('B'); await view.send('B')
  expect(stop(view.el)!.disabled).toBe(false)
  expect(view.cancelCount('A')).toBe(0)
  expect(view.el.querySelector('[data-testid="stopped-notice"]')).toBeNull()
})
