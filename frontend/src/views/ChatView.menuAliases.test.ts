/** @vitest-environment jsdom */
import { createApp, nextTick, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import menu from '@/utils/__fixtures__/clear29_menu.json'
import journal from '@/utils/__fixtures__/clear29_live_poll.json'

const hooks = vi.hoisted(() => ({ emit: null as null | ((...args: unknown[]) => void) }))
vi.mock('@/components/chat/EngineView.vue', () => ({ default: { props: ['appName', 'sessionId', 'active'],
  emits: ['blocks', 'state'], setup(_props: unknown, context: { emit: (...args: unknown[]) => void }) { hooks.emit = context.emit; return () => null } } }))
const mounted: { app: App; element: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.element.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })

it('keeps one real07 question when the actual journal prefix is followed by the actual Engine poll, final and remount', async () => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', journal.run.session_id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: journal.run.session_id, app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
    last_agent: 'Soul_Agent', title: 'Real07 frozen journal replay', created_at: journal.run.started_at, last_update_time: journal.run.ended_at }
  let completed = false, controller!: ReadableStreamDefaultController<Uint8Array>
  const run = () => ({ ...journal.run, status: completed ? 'COMPLETED' : 'RUNNING', last_seq: 0 })
  const request = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET')
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith(`/sessions/${session.id}`)) return Promise.resolve(json({ ...session, state: {}, events: completed ? [journal.canonical] : [] }))
    if (url.endsWith('/active-run')) return Promise.resolve(json(completed ? null : run()))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run()]))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(), through_seq: 0, next_after_seq: null, events: [] }))
    if (url.endsWith('/events?after_seq=0')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) { controller = value } })))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.includes('/engine/runs/3/view')) return Promise.resolve(json({ etag: 'proof', active: !completed, run: menu.source, blocks: menu.all_blocks }))
    throw new Error(`Unexpected replay GET ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const mount = async () => {
    const element = document.createElement('div'); document.body.append(element)
    const app = createApp(ChatView); app.use(createPinia()); app.mount(element); const entry = { app, element }; mounted.push(entry)
    await vi.waitFor(() => expect(completed ? element.querySelector('.chat-input') : controller).toBeTruthy())
    return entry
  }
  const view = await mount(), original = JSON.stringify(journal)
  const gateCount = () => view.element.querySelectorAll('[data-testid="eb-gate-text"]').length
  // Exact event objects and sequence order from the real journal prefix; no
  // reconstructed concatenation or synthetic replacement of the model body.
  for (const row of journal.events) controller.enqueue(new TextEncoder().encode(`id: ${row.seq}\ndata: ${JSON.stringify(row.event)}\n\n`))
  await vi.waitFor(() => expect(view.element.querySelector('[data-testid="eb-live-gate"]')).not.toBeNull())
  hooks.emit!('blocks', menu.all_blocks, menu.source.cache_name, menu.source)
  await nextTick()
  await vi.waitFor(() => expect(view.element.querySelectorAll('.eb-source')).toHaveLength(13))
  expect(gateCount()).toBe(1)
  hooks.emit!('blocks', menu.all_blocks, menu.source.cache_name, menu.source)
  await nextTick(); expect(gateCount()).toBe(1)
  controller.enqueue(new TextEncoder().encode(`id: 728\ndata: ${JSON.stringify(journal.canonical)}\n\n`))
  completed = true; controller.close()
  await vi.waitFor(() => expect(view.element.querySelector('[data-testid="btn-stop"]')).toBeNull())
  expect(gateCount()).toBe(1)
  view.app.unmount(); view.element.remove(); mounted.splice(mounted.indexOf(view), 1)
  const reloaded = await mount()
  await vi.waitFor(() => expect(reloaded.element.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1))
  expect(reloaded.element.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
  expect(JSON.stringify(journal)).toBe(original)
  expect(request.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true)
}, 15_000) // The preserved real prefix contains 652 individual streamed packets.
