/// <reference types="node" />
/** @vitest-environment jsdom */
import { webcrypto, createHash } from 'node:crypto'
import { createApp, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import fixture from '@/utils/__fixtures__/help24_visibility.json'
import engine from '@/utils/__fixtures__/help20_publication.json'
import type { AgentEvent } from '@/types'

const mounted: { app: App; element: HTMLElement }[] = []
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const sources = (element: Element) => Array.from(element.querySelectorAll('.chat-messages .msg.agent .eb-source'), row =>
  /来源\s+(\S+)/.exec(row.textContent ?? '')?.[1]?.replace('_public/', ''))
beforeEach(() => { vi.stubGlobal('EventSource', class { close() {} }); vi.stubGlobal('crypto', webcrypto) })
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.element.remove() }; vi.unstubAllGlobals() })

async function mountCase(row: typeof fixture.cases[number], terminal = false) {
  const session = row.detail
  const events = session.events as unknown as AgentEvent[]
  const canonical = events.find(event => !event.host_publication)!, publication = events.find(event => event.host_publication)!
  const source = canonical.engine_source!
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  let completed = terminal, controller!: ReadableStreamDefaultController<Uint8Array>, seq = 0
  const run = () => ({ run_id: 'visibility-run', invocation_id: canonical.invocation_id, started_at: engine.run.started_at,
    last_seq: seq, status: completed ? 'COMPLETED' : 'RUNNING', functional_status: 'PASS' })
  const request = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET')
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(completed ? null : run()))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run()]))
    if (url.endsWith(`/sessions/${session.id}`)) return Promise.resolve(json(completed ? session : { ...session, events: [], presentation_order: undefined }))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(), through_seq: 0, next_after_seq: null, events: [] }))
    if (url.endsWith('/events?after_seq=0')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) { controller = value } })))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([])) // No live poll can conceal missing durable refs.
    if (url.includes('/engine/runs/2/view')) {
      const query = new URL(url, 'http://fixture').searchParams
      expect(query.get('source_id')).toBe(source.source_id); expect(query.get('trace_id')).toBe(source.trace_id)
      return Promise.resolve(json({ etag: 'proof', active: !completed, run: source, blocks: engine.blocks }))
    }
    throw new Error(`Unexpected fixture GET ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const element = document.createElement('div'); document.body.append(element)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(element); const entry = { app, element }; mounted.push(entry)
  await vi.waitFor(() => completed ? expect(element.querySelector('.chat-input')).not.toBeNull() : expect(controller).toBeDefined())
  const emit = (event: AgentEvent) => controller.enqueue(new TextEncoder().encode(`id: ${++seq}\ndata: ${JSON.stringify(event)}\n\n`))
  return { element, request, canonical, publication, emit, finish: () => { completed = true; controller.close() },
    unmount: () => { app.unmount(); element.remove(); mounted.splice(mounted.indexOf(entry), 1) } }
}

it.each(fixture.cases)('retains fourteen proven sources live → terminal → remount for $id', async row => {
  const view = await mountCase(row)
  const original = JSON.stringify(view.canonical)
  const text = view.canonical.content!.parts!.map(part => part.text ?? '').join('')
  expect(createHash('sha256').update(text).digest('hex')).toBe(row.canonical_text_sha256)
  // Split an actual outer token into partial packets, without changing the
  // independently captured canonical event or report bytes.
  const split = text.indexOf('⟦engine:') + 11
  for (const chunk of [text.slice(0, split), text.slice(split)]) view.emit({ ...view.canonical, id: undefined, partial: true,
    content: { parts: [{ text: chunk }] } })
  view.emit(view.canonical)
  view.emit(view.publication) // Formal Host-after-canonical delivery.
  await vi.waitFor(() => expect(sources(view.element)).toEqual(row.expected_display_order))
  expect(new Set(sources(view.element)).size).toBe(14)
  expect(view.element.querySelectorAll('.msg.agent')).toHaveLength(row.placement === 'independent' ? 2 : 1)
  expect(view.element.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  view.finish()
  await vi.waitFor(() => expect(view.element.querySelector('[data-testid="btn-stop"]')).toBeNull())
  await vi.waitFor(() => expect(sources(view.element)).toEqual(row.expected_display_order))
  expect(view.element.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
  expect(JSON.stringify(view.canonical)).toBe(original)
  view.unmount()
  const reloaded = await mountCase(row, true)
  await vi.waitFor(() => expect(sources(reloaded.element)).toEqual(row.expected_display_order))
  expect(new Set(sources(reloaded.element)).size).toBe(14)
  expect(reloaded.element.querySelectorAll('.msg.agent')).toHaveLength(row.placement === 'independent' ? 2 : 1)
  expect(reloaded.element.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
  expect(reloaded.element.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
})
