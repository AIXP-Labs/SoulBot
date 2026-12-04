/// <reference types="node" />
/** @vitest-environment jsdom */
import { createHash, webcrypto } from 'node:crypto'
import { createPinia } from 'pinia'
import { createApp, type App } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import fixture from '@/utils/__fixtures__/help20_publication.json'
import type { AgentEvent } from '@/types'
import { useSessionStore } from '@/stores/session'

// Actual isolated Help partials/public files plus the real Host's derived, separately
// persisted supplement and _session_detail projection. No historical event is patched.
const detail = fixture.detail
const raw = (detail.events as unknown as AgentEvent[]).find(event => !event.host_publication)!
const host = (detail.events as unknown as AgentEvent[]).find(event => event.host_publication)!
const source = raw.engine_source!
const expected = fixture.provenance.expected_source_order.map(file => `_public/${file.slice(2)}`)
const rawText = (raw.content?.parts ?? []).map(part => part.text ?? '').join('')
const mounted: Array<{ app: App; el: HTMLElement }> = []
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const sourceOrder = (el: HTMLElement) => Array.from(el.querySelectorAll('.msg.agent .eb-source'),
  node => /来源 (\S+) · sha/.exec(node.textContent ?? '')?.[1])

beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', detail.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  vi.stubGlobal('crypto', webcrypto)
})
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})

async function mountHelp(options: { completed?: boolean; polling?: boolean; persisted?: boolean; order?: 'before' | 'after' } = {}) {
  let completed = options.completed ?? false
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let sequence = 0
  const session = { ...(options.order === 'before' ? fixture.detailBefore : detail), app_name: 'Soul_Agent' }
  const run = () => ({ ...fixture.run, last_seq: sequence, status: completed ? 'COMPLETED' : 'RUNNING', functional_status: 'PASS' })
  const request = vi.fn((input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    if (init?.method && init.method !== 'GET') throw new Error('Observation must never execute or cancel a run')
    const url = String(input)
    if (url.includes('/sessions/other')) {
      if (url.endsWith('/active-run')) return Promise.resolve(json(null))
      if (url.endsWith('/runs?limit=1') || url.includes('/engine/runs?')) return Promise.resolve(json([]))
      if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, id: 'other', events: [], presentation_order: undefined }))
    }
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(completed ? null : run()))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run()]))
    if (url.endsWith(`/sessions/${session.id}`)) return Promise.resolve(json(completed
      ? { ...session, ...(options.persisted === false ? { events: [raw], presentation_order: undefined } : {}) }
      : { ...session, events: [], presentation_order: undefined }))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run: run(), through_seq: 0, next_after_seq: null, events: [] }))
    if (url.endsWith('/events?after_seq=0')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) { controller = value } }),
      { headers: { 'Content-Type': 'text/event-stream' } }))
    if (url.includes('/engine/runs?')) return Promise.resolve(json(options.polling ? [{ ...source, run_state: completed ? 'COMPLETED' : 'RUNNING', counts: { catalog: 6, completed: 6 } }] : []))
    if (url.includes('/engine/runs/2/view')) {
      const query = new URL(url, 'http://fixture').searchParams
      expect(query.get('source_id')).toBe(source.source_id)
      expect(query.get('trace_id')).toBe(source.trace_id)
      return Promise.resolve(json({ etag: String(Date.now()), active: !completed,
        run: { ...source, run_state: completed ? 'COMPLETED' : 'RUNNING', counts: { catalog: 6, completed: 6 } }, blocks: fixture.blocks }))
    }
    throw new Error(`Unexpected read: ${url}`)
  })
  vi.stubGlobal('fetch', request)
  const el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia()
  const app = createApp(ChatView); app.use(pinia); app.mount(el); const entry = { app, el }; mounted.push(entry)
  await vi.waitFor(() => completed ? expect(el.querySelector('.chat-input')).not.toBeNull() : expect(controller).toBeDefined())
  const emit = (event: AgentEvent) => controller.enqueue(new TextEncoder().encode(`id: ${++sequence}\ndata: ${JSON.stringify(event)}\n\n`))
  const emitMany = (events: AgentEvent[]) => controller.enqueue(new TextEncoder().encode(events.map(event =>
    `id: ${++sequence}\ndata: ${JSON.stringify(event)}\n\n`).join('')))
  const chunks = fixture.partials.map(row => ({ id: row.id, author: raw.author, invocation_id: raw.invocation_id, branch: raw.branch,
    timestamp: row.timestamp, engine_source: row.engine_source, partial: true, content: { parts: [{ text: row.text }] } }) as AgentEvent)
  return { el, request, chunks, emit, emitMany, selectOther: () => useSessionStore(pinia).selectSession('other'),
    finish: () => { completed = true; controller.close() },
    unmount: () => { app.unmount(); el.remove(); mounted.splice(mounted.indexOf(entry), 1) } }
}

describe('real Help Host supplement lifetime', () => {
  it('preserves fourteen unique sources in authoritative order from live poll through final and fresh history', async () => {
    expect(createHash('sha256').update(rawText).digest('hex')).toBe(fixture.provenance.visible_response_sha256)
    expect(fixture.partials.map(row => row.text).join('')).toBe(rawText)
    const view = await mountHelp({ polling: true })
    // The real split reference chunks reach plan.03 before the poll supplies its
    // missing node.03/plan.04; later provider references duplicate polled cards.
    const split = 96
    view.emitMany(view.chunks.slice(0, split))
    await vi.waitFor(() => expect(sourceOrder(view.el)).toEqual(expected), { timeout: 8000 })
    view.emitMany(view.chunks.slice(split))
    await vi.waitFor(() => expect(sourceOrder(view.el)).toEqual(expected))
    view.emit(raw) // The formal inline path journals the canonical event first.
    view.emit(host)
    await vi.waitFor(() => expect(sourceOrder(view.el)).toEqual(expected))
    view.finish()
    await vi.waitFor(() => expect(view.el.querySelector('[data-testid="btn-stop"]')).toBeNull())
    await vi.waitFor(() => expect(sourceOrder(view.el)).toEqual(expected))
    expect(view.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
    expect(view.el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
    expect(view.el.textContent).not.toContain('来源冲突')
    expect(view.request.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true)
    view.unmount()
    const reloaded = await mountHelp({ completed: true })
    await vi.waitFor(() => expect(sourceOrder(reloaded.el)).toEqual(expected))
    expect(reloaded.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
    expect(createHash('sha256').update(rawText).digest('hex')).toBe(fixture.provenance.visible_response_sha256)
  }, 15000)
  it.each(['before', 'after'] as const)('places an end-of-stream supplement before its exact target without a poll (stored %s target)', async order => {
    const view = await mountHelp({ order })
    view.emit({ id: 'earlier-empty-final', author: raw.author, invocation_id: raw.invocation_id, content: { parts: [{ text: '' }] } })
    view.emitMany(view.chunks)
    await vi.waitFor(() => expect(sourceOrder(view.el)).toHaveLength(12))
    const events = (order === 'before' ? fixture.detailBefore : detail).events as unknown as AgentEvent[]
    events.forEach(view.emit)
    await vi.waitFor(() => expect(sourceOrder(view.el)).toEqual(expected))
    expect(view.el.querySelectorAll('.msg.agent')).toHaveLength(1)
    view.finish()
    await vi.waitFor(() => expect(view.el.querySelector('[data-testid="btn-stop"]')).toBeNull())
    await vi.waitFor(() => expect(sourceOrder(view.el)).toEqual(expected))
    view.unmount()
    const reloaded = await mountHelp({ completed: true, order })
    await vi.waitFor(() => expect(sourceOrder(reloaded.el)).toEqual(expected))
  })
  it('does not invent persisted references when an older terminal record lacks a Host supplement', async () => {
    const view = await mountHelp({ completed: true, persisted: false })
    await vi.waitFor(() => expect(sourceOrder(view.el)).toHaveLength(12))
    expect(sourceOrder(view.el)).not.toContain('_public/node.03.Start.v1.txt')
    expect(sourceOrder(view.el)).not.toContain('_public/plan.04.NLU.v1.txt')
  })
  it('keeps a child final and later model reply independent from a delayed first-reply supplement', async () => {
    const view = await mountHelp()
    view.emitMany(view.chunks.slice(0, 96))
    view.emit({ id: 'child-final', author: 'Child', branch: 'parallel.child', invocation_id: raw.invocation_id,
      engine_source: source, content: { parts: [{ text: 'CHILD-FINAL\n⟦engine:2/plan.03.Start.v1.txt⟧' }] } })
    view.emitMany(view.chunks.slice(96))
    view.emit(raw)
    view.emit({ id: 'next-reply', author: raw.author, invocation_id: raw.invocation_id, partial: true,
      engine_source: source, content: { parts: [{ text: 'NEXT-REPLY\n⟦engine:2/plan.03.Start.v1.txt⟧' }] } })
    view.emit(host)
    await vi.waitFor(() => expect(sourceOrder(view.el)).toHaveLength(16))
    const bubbles = Array.from(view.el.querySelectorAll<HTMLElement>('.msg.agent'))
    expect(bubbles).toHaveLength(3)
    const firstOrder = Array.from(bubbles[0]!.querySelectorAll('.eb-source'), node => /来源 (\S+) · sha/.exec(node.textContent ?? '')?.[1])
    expect(firstOrder).toEqual(expected)
    expect(bubbles[1]!.textContent).toContain('CHILD-FINAL')
    expect(bubbles[2]!.textContent).toContain('NEXT-REPLY')
    expect(bubbles[1]!.querySelectorAll('.eb-source')).toHaveLength(1)
    expect(bubbles[2]!.querySelectorAll('.eb-source')).toHaveLength(1)
    expect(view.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
  })
  it('retains a bad-anchor supplement independently instead of applying a plausible node match', async () => {
    const view = await mountHelp()
    view.emitMany(view.chunks)
    await vi.waitFor(() => expect(sourceOrder(view.el)).toHaveLength(12))
    const bad = { ...host, host_publication: { ...host.host_publication!, source_prefix_sha256: '0'.repeat(64) } }
    view.emit(bad); view.emit(raw)
    await vi.waitFor(() => expect(sourceOrder(view.el)).toHaveLength(14))
    expect(sourceOrder(view.el).slice(-2)).toEqual(['_public/node.03.Start.v1.txt', '_public/plan.04.NLU.v1.txt'])
  })
  it('discards a delayed prefix verification after its session/render owner was replaced', async () => {
    let resume!: (value: ArrayBuffer) => void
    let input!: BufferSource
    const digest = vi.fn((_algorithm: string, data: BufferSource) => { input = data; return new Promise<ArrayBuffer>(resolve => { resume = resolve }) })
    vi.stubGlobal('crypto', { subtle: { digest } })
    const view = await mountHelp()
    view.emitMany(view.chunks); view.emit(raw); view.emit(host)
    await vi.waitFor(() => expect(digest).toHaveBeenCalledOnce())
    view.selectOther()
    await vi.waitFor(() => expect(view.el.querySelector('.chat-empty')).not.toBeNull())
    resume(await webcrypto.subtle.digest('SHA-256', input as Uint8Array<ArrayBuffer>))
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(view.el.querySelector('.msg.agent')).toBeNull()
    expect(view.el.querySelector('[data-testid="stream-connection-error"]')).toBeNull()
    expect(sourceOrder(view.el)).toEqual([])
  })
})
