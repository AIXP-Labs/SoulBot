/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'

const mounted: Array<{ app: ReturnType<typeof createApp>; container: HTMLElement }> = []
const session = { id: 'focus-session', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 'focus', created_at: 1, last_update_time: 2 }
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })

beforeEach(() => {
  const values = new Map<string, string>([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
})

afterEach(() => {
  for (const { app, container } of mounted.splice(0)) {
    app.unmount()
    container.remove()
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function setup() {
  const streams: ReadableStreamDefaultController<Uint8Array>[] = []
  const requests: RequestInit[] = []
  let journalReads = 0
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/list-apps') return json(['Soul_Agent'])
    if (url === '/cli-info') return json({ cli_name: 'claude_cli' })
    if (url.split('?')[0]!.endsWith('/sessions')) return json([session])
    if (url.endsWith('/active-run')) return json(null)
    if (url.endsWith('/runs?limit=1')) { journalReads++; return json([]) }
    if (url.endsWith(`/sessions/${session.id}`)) return json({ ...session, state: {}, events: [] })
    if (url.endsWith('/engine/runs?limit=20')) return json([])
    if (url === '/run_sse') {
      requests.push(init!)
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streams.push(controller)
          init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    throw new Error(`Unexpected request: ${url}`)
  }))
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(ChatView)
  app.use(createPinia())
  app.mount(container)
  mounted.push({ app, container })
  await vi.waitFor(() => expect(journalReads).toBe(1))
  const input = container.querySelector<HTMLTextAreaElement>('.chat-input')!
  const send = container.querySelector<HTMLButtonElement>('.btn-send')!
  const form = container.querySelector<HTMLFormElement>('.chat-form')!
  const draft = async (text: string) => {
    input.value = text
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
  }
  const submit = () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  const emit = (text: string, partial = true, extra = {}) => {
    streams.at(-1)!.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ author: 'Soul_Agent', partial, content: { parts: [{ text }] }, ...extra })}\n\n`))
  }
  const finish = async (text = 'completed', extra = {}) => {
    const before = journalReads
    emit(text, false, extra)
    streams.at(-1)!.close()
    await vi.waitFor(() => expect(journalReads).toBeGreaterThan(before))
    await nextTick()
  }
  const start = async () => {
    input.focus()
    await draft('first request')
    submit()
    await vi.waitFor(() => expect(requests).toHaveLength(1))
    await nextTick()
  }
  return { container, input, send, draft, submit, emit, finish, start, requests }
}

describe('Chat composer focus', () => {
  it('keeps an editable, focused draft and selection through node output and completion', async () => {
    const h = await setup()
    await h.start()
    expect(h.input.disabled).toBe(false)
    expect(document.activeElement).toBe(h.input)
    await h.draft('draft for the next turn')
    h.input.setSelectionRange(6, 9, 'backward')
    h.input.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '中' }))
    for (const text of ['PLAN', 'node committed', 'INFO']) {
      h.emit(text)
      await vi.waitFor(() => expect(h.container.textContent).toContain(text))
      expect(document.activeElement).toBe(h.input)
      expect(h.input.value).toBe('draft for the next turn')
      expect([h.input.selectionStart, h.input.selectionEnd, h.input.selectionDirection]).toEqual([6, 9, 'backward'])
    }
    h.input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '中' }))
    await h.finish()
    expect(document.activeElement).toBe(h.input)
    expect(h.input.value).toBe('draft for the next turn')
    expect([h.input.selectionStart, h.input.selectionEnd]).toEqual([6, 9])
  })

  it('returns click-to-send focus immediately, without waiting for the reply', async () => {
    const h = await setup()
    await h.draft('send by button')
    h.send.focus()
    h.send.click()
    await vi.waitFor(() => expect(h.requests).toHaveLength(1))
    expect(document.activeElement).toBe(h.input)
  })

  it.each(['completed', 'WAITING_USER', 'provider error'])('does not steal focus on %s', async (outcome) => {
    const h = await setup()
    await h.start()
    const other = h.container.querySelector<HTMLButtonElement>('[data-testid="engine-open"]')!
    other.focus()
    other.click()
    await h.finish(outcome, outcome === 'provider error' ? { error_code: 'TEST_ERROR' } : {})
    expect(document.activeElement).toBe(other)
  })

  it('retains a draft without sending or queueing it while the stream is active', async () => {
    const h = await setup()
    await h.start()
    await h.draft('next request')
    expect(h.send.disabled).toBe(true)
    h.submit()
    h.input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    await nextTick()
    expect(h.requests).toHaveLength(1)
    expect(h.input.value).toBe('next request')
    await h.finish()
    expect(h.requests).toHaveLength(1)
    expect(h.send.disabled).toBe(false)
    h.submit()
    await vi.waitFor(() => expect(h.requests).toHaveLength(2))
  })

  it.each([{ isComposing: true }, { keyCode: 229 }])('does not submit or cancel IME Enter (%j)', async (flags) => {
    const h = await setup()
    await h.draft('正在输入')
    const event = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...flags })
    h.input.dispatchEvent(event)
    await nextTick()
    expect(event.defaultPrevented).toBe(false)
    expect(h.requests).toHaveLength(0)
    expect(h.input.value).toBe('正在输入')
  })

  it('preserves Shift+Enter and submits an ordinary Enter once', async () => {
    const h = await setup()
    await h.draft('ordinary Enter')
    const newline = new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true })
    h.input.dispatchEvent(newline)
    expect(newline.defaultPrevented).toBe(false)
    expect(h.requests).toHaveLength(0)
    h.input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(h.requests).toHaveLength(1))
  })
})
