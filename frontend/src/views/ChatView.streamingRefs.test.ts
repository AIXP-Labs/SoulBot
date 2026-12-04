/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatView from './ChatView.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'

const session = { id: 'streaming-refs', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 'streaming refs', created_at: 1, last_update_time: 2 }
const source = { source_id: 'package', cache_name: '1', trace_id: 'current-trace' }
const mounted: Array<{ app: App; el: HTMLElement }> = []
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } })
const pause = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (k: string) => values.get(k) ?? null,
    setItem: (k: string, v: string) => values.set(k, v), removeItem: (k: string) => values.delete(k) } })
  vi.stubGlobal('EventSource', class { close() {} })
})
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})

async function mountStream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const request = vi.fn((input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input)
    if (url === '/run_sse') return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
      start(value) {
        controller = value
        init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } }))
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([]))
    if (url.endsWith(`/sessions/${session.id}`)) return Promise.resolve(json({ ...session, state: {}, events: [] }))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.includes('/engine/runs/1/view')) return Promise.resolve(json({ etag: 'one', unchanged: false, active: true,
      run: source, blocks: [{ kind: 'final', file: '_public/final_answer.txt', text: fx.final, sha256: 'a'.repeat(64), mtime: '2026-11-04T00:00:03Z' }] }))
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(el)
  mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')?.disabled).toBe(false))
  const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'start'; input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  el.querySelector<HTMLFormElement>('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(controller).toBeDefined())
  const emit = (text: string, binding?: typeof source) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({
    author: 'Soul_Agent', invocation_id: 'current', partial: true, content: { parts: [{ text }] }, ...(binding ? { engine_source: binding } : {}),
  })}\n\n`))
  return { el, request, emit, finish: () => controller.close() }
}

describe('reference verification while the reply streams', () => {
  it('waits for a Host source, then reads the exact source before the stream ends', async () => {
    const { el, request, emit } = await mountStream()
    emit('⟦engine:1/final_'); emit('answer.txt⟧\n')
    await vi.waitFor(() => expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('正在核验'))
    await pause(450)
    expect(el.textContent).not.toContain('来源未核实')
    expect(request.mock.calls.filter(([url]) => String(url).includes('/engine/runs/1/view'))).toHaveLength(0)
    emit('continuing\n', source)
    await vi.waitFor(() => expect(el.querySelector('.msg.agent .eb-source')?.textContent).toContain('final_answer.txt'))
    expect(el.querySelector('.msg.agent.streaming')).not.toBeNull()
    const reads = request.mock.calls.filter(([url]) => String(url).includes('/engine/runs/1/view'))
    expect(reads).toHaveLength(1)
    expect(String(reads[0]![0])).toContain('source_id=package')
    expect(String(reads[0]![0])).toContain('trace_id=current-trace')
  })

  it('marks an ended reply without a Host source unverified and never displays the body', async () => {
    const { el, emit, finish } = await mountStream()
    emit('⟦engine:1/final_answer.txt⟧')
    await vi.waitFor(() => expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('正在核验'))
    finish()
    await vi.waitFor(() => expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('来源未核实'))
    expect(el.querySelector('.msg.agent .eb-source')).toBeNull()
    expect(el.querySelector('.msg.agent.streaming')).toBeNull()
  })

  it('keeps a conflicting Host source blocked while streaming', async () => {
    const { el, emit } = await mountStream()
    emit('⟦engine:1/final_answer.txt⟧', source)
    await vi.waitFor(() => expect(el.querySelector('.msg.agent .eb-source')).not.toBeNull())
    emit('conflicting', { ...source, trace_id: 'another-trace' })
    await vi.waitFor(() => expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('来源冲突'))
    expect(el.querySelector('.msg.agent .eb-source')).toBeNull()
    expect(el.textContent).not.toContain('正在核验')
  })

  it('does not defer a bound reference scan for every subsequent token', async () => {
    const { el, emit } = await mountStream()
    emit('⟦engine:1/final_answer.txt⟧\n', source)
    const chunks = setInterval(() => emit('more '), 50)
    try {
      await vi.waitFor(() => expect(el.querySelector('.msg.agent .eb-source')).not.toBeNull(), { timeout: 900 })
    } finally { clearInterval(chunks) }
    expect(el.querySelector('.msg.agent.streaming')).not.toBeNull()
  })
})
