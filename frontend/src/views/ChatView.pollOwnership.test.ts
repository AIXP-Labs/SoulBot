/** @vitest-environment jsdom */
import { createApp, nextTick, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import fixture from '@/utils/__fixtures__/help20_publication.json'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'

const hooks = vi.hoisted(() => ({ emit: null as null | ((...args: unknown[]) => void) }))
vi.mock('@/components/chat/EngineView.vue', () => ({ default: { props: ['appName', 'sessionId', 'active'],
  emits: ['blocks', 'state'], setup(_props: unknown, context: { emit: (...args: unknown[]) => void }) { hooks.emit = context.emit; return () => null } } }))
const mounted: { app: App; element: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.element.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const source = { source_id: 'package', cache_name: '2', trace_id: 'owned-shared-trace' }

async function mountPoll() {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'synthetic']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'synthetic', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner', title: 'synthetic', created_at: 1, last_update_time: 2 }
  const names = ['node.01.Router.match.v1.txt', 'plan.02.Router.cache-setup.v1.txt', 'node.02.Router.cache-setup.v1.txt']
  const blocks = fixture.blocks.filter(block => names.includes(block.file.replace('_public/', ''))).map(block => ({ ...block, mtime: new Date().toISOString() }))
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let resolveStop!: (response: Response) => void
  let stopped = false
  let eventSerial = 0
  const request = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (/\/sessions\/(synthetic|other)$/.test(url)) return Promise.resolve(json({ ...session, state: {}, events: [] }))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1') || url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/cancel')) return new Promise<Response>(resolve => { resolveStop = resolve })
    if (url.includes('/engine/runs/2/view')) return Promise.resolve(json({ etag: 'proof', active: true, run: source, blocks }))
    if (url === '/run_sse') return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) {
      controller = value
      init?.signal?.addEventListener('abort', () => { if (!stopped) { stopped = true; controller.error(new DOMException('Aborted', 'AbortError')) } }, { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'synthetic-run' } }))
    throw new Error('Unexpected synthetic request ' + url)
  })
  vi.stubGlobal('fetch', request)
  const element = document.createElement('div'); document.body.append(element)
  const pinia = createPinia(), app = createApp(ChatView); app.use(pinia); app.mount(element); mounted.push({ app, element })
  await vi.waitFor(() => expect(element.querySelector('.chat-input')).not.toBeNull())
  const input = element.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = 'synthetic only'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  element.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(controller).toBeDefined())
  const emit = (over: Partial<AgentEvent> = {}) => {
    const event = { id: `event-${++eventSerial}`, author: 'Owner', invocation_id: 'same-turn', partial: true,
      engine_source: source, content: { parts: [{ text: '⟦engine:2/node.01.Router.match.v1.txt⟧\n' }] }, ...over }
    controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`))
  }
  const counts = () => Array.from(element.querySelectorAll('.msg.agent'), bubble => bubble.querySelectorAll('.eb-source').length)
  const poll = () => { hooks.emit!('blocks', blocks, '2', source) }
  return { element, emit, poll, counts, request, switchSession: () => useSessionStore(pinia).selectSession('other'),
    stopResolved: () => resolveStop(new Response('')) }
}

it.each([{ author: 'Child' }, { branch: 'parallel.child' }])('keeps owner poll blocks in the owned reply when the latest reply is %o with the same source', async other => {
  const view = await mountPoll()
  view.emit(); view.emit(other)
  await vi.waitFor(() => expect(view.counts()).toEqual([1, 1]))
  view.poll()
  await vi.waitFor(() => expect(view.counts()).toEqual([3, 1]))
})

it('does not guess when only a same-source Child has a reply', async () => {
  const view = await mountPoll(); view.emit({ author: 'Child' })
  await vi.waitFor(() => expect(view.counts()).toEqual([1]))
  view.poll(); await nextTick()
  expect(view.counts()).toEqual([1])
})

it('does not guess between active owner invocations that share a source', async () => {
  const view = await mountPoll(); view.emit(); view.emit({ invocation_id: 'other-turn' })
  await vi.waitFor(() => expect(view.counts()).toEqual([1, 1]))
  view.poll(); await nextTick()
  expect(view.counts()).toEqual([1, 1])
})

it('does not inject into a finished reply while the Host still owns the open observer', async () => {
  const view = await mountPoll(); view.emit(); view.emit({ partial: false })
  await vi.waitFor(() => expect(view.counts()).toEqual([1]))
  view.poll(); await nextTick()
  expect(view.counts()).toEqual([1])
})

it('suppresses late poll cards while Stop is awaiting its server response', async () => {
  const view = await mountPoll(); view.emit()
  await vi.waitFor(() => expect(view.counts()).toEqual([1]))
  view.element.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')!.click()
  await vi.waitFor(() => expect(view.request.mock.calls.some(([url]) => String(url).endsWith('/cancel'))).toBe(true))
  view.poll(); await nextTick()
  expect(view.counts()).toEqual([1])
  view.stopResolved()
  await vi.waitFor(() => expect(view.element.querySelector('[data-testid="btn-stop"]')).toBeNull())
  view.poll(); await nextTick()
  expect(view.counts()).toEqual([1])
})

it('cannot add an old poll after the session/render identity changed', async () => {
  const view = await mountPoll(); view.emit()
  await vi.waitFor(() => expect(view.counts()).toEqual([1]))
  view.switchSession()
  await vi.waitFor(() => expect(view.element.querySelector('.chat-empty')).not.toBeNull())
  view.poll(); await nextTick()
  expect(view.element.querySelector('.msg.agent')).toBeNull()
})
