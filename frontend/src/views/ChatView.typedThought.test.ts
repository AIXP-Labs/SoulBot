/** @vitest-environment jsdom */
import { createApp, nextTick, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import fixture from '@/utils/__fixtures__/help20_publication.json'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const source = { source_id: 'package', cache_name: '2', trace_id: 'synthetic-owned-trace' }
const visible = 'VISIBLE-ANSWER\n⟦engine:2/node.04.NLU.v1.txt⟧'

async function mount(mode: 'live' | 'live-part' | 'history', delimiter: boolean, mixed = false) {
  const thought = `THOUGHT-A\n${delimiter ? ':::\n' : 'ordinary nested example\n'}THOUGHT-B\n⟦engine:2/node.03.Start.v1.txt⟧\n`
  const session = { id: 'review26', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner', title: 'synthetic', created_at: 1, last_update_time: 2 }
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  let controller!: ReadableStreamDefaultController<Uint8Array>
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(mode === 'history' ? [{ run_id: 'done', invocation_id: 'turn', status: 'COMPLETED', last_seq: 1, functional_status: 'PASS' }] : []))
    if (url.endsWith('/sessions/review26')) return Promise.resolve(json({ ...session, state: {}, events: mode === 'history' ? [
      { id: 'canonical', author: 'Owner', invocation_id: 'turn', engine_source: source,
        content: { parts: [...(mixed ? [{ text: 'PREFIX-BEFORE-TYPED\n' }] : []), { text: thought, thought: true }, { text: visible }] } },
    ] : [] }))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([])) // no live auto-injection changes the observation.
    if (url.includes('/engine/runs/2/view')) return Promise.resolve(json({ run: source, blocks: fixture.blocks, active: false }))
    if (url === '/run_sse') return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(value) {
      controller = value
      init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream' } }))
    throw new Error('Unexpected synthetic request ' + url)
  }))
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('.chat-input')).not.toBeNull())
  if (mode !== 'history') {
    const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
    input.value = 'synthetic'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
    el.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(controller).toBeDefined())
    const events = [
      ...(mixed && mode === 'live' ? [{ author: 'Owner', invocation_id: 'turn', partial: true, content: { parts: [{ text: 'PREFIX-BEFORE-TYPED\n' }] } }] : []),
      mode === 'live-part' ? { author: 'Owner', invocation_id: 'turn', partial: true, content: { parts: [...(mixed ? [{ text: 'PREFIX-BEFORE-TYPED\n' }] : []), { text: thought, thought: true }] } }
        : { author: 'Owner', invocation_id: 'turn', partial: true,
          reasoning: { source: 'provider', update_type: 'agent_thought_chunk', sequence: 1, text: thought, truncated: false } },
      { author: 'Owner', invocation_id: 'turn', partial: true, engine_source: source, content: { parts: [{ text: visible }] } },
      ...(mixed && mode === 'live-part' ? [{ id: 'canonical', author: 'Owner', invocation_id: 'turn', partial: false, engine_source: source,
        content: { parts: [{ text: 'PREFIX-BEFORE-TYPED\n' }, { text: thought, thought: true }, { text: visible }] } }] : []),
    ]
    controller.enqueue(new TextEncoder().encode(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')))
  }
  await vi.waitFor(() => expect(el.querySelectorAll('.chat-messages .eb-source')).not.toHaveLength(0))
  const folded = Array.from(el.querySelectorAll<HTMLDetailsElement>('[data-testid="msg-thinking"]'), node => ({ open: node.open, body: node.querySelector('.msg-thinking-body')?.textContent }))
  const outside = Array.from(el.querySelectorAll('.msg.agent .markdown-body')).filter(node => !node.closest('[data-testid="msg-thinking"]')).map(node => node.textContent ?? '').join('\n')
  const row = { mode, delimiter, raw_typed_thought: thought, folded, outside_text: outside,
    ordered_text: el.querySelector('.chat-messages .msg.agent .msg-segments')?.textContent ?? '',
    source_files: Array.from(el.querySelectorAll('.chat-messages .eb-source'), node => /来源\s+(\S+)/.exec(node.textContent ?? '')?.[1]),
    leaked_after_literal_closer: outside.includes('THOUGHT-B'), no_real_network_or_model: true }
  return row
}

it.each(['live', 'live-part', 'history'] as const)('control keeps ordinary typed thought entirely folded (%s)', async mode => {
  const row = await mount(mode, false)
  expect(row.folded[0]!.body).toContain('THOUGHT-B')
  expect(row.leaked_after_literal_closer).toBe(false)
  expect(row.source_files).toEqual(['_public/node.04.NLU.v1.txt'])
})

it.each(['live', 'live-part', 'history'] as const)('preserves interleaved typed part order and canonical replay without duplicate thought (%s)', async mode => {
  const row = await mount(mode, true, true)
  expect(row.ordered_text.indexOf('PREFIX-BEFORE-TYPED')).toBeLessThan(row.ordered_text.indexOf('THOUGHT-A'))
  expect(row.ordered_text.indexOf('THOUGHT-B')).toBeLessThan(row.ordered_text.indexOf('VISIBLE-ANSWER'))
  expect(row.folded).toHaveLength(1)
  expect(row.leaked_after_literal_closer).toBe(false)
  expect(row.source_files).toEqual(['_public/node.04.NLU.v1.txt'])
})

it.each(['live', 'live-part', 'history'] as const)('a literal report delimiter inside typed thought must not escape its folded channel (%s)', async mode => {
  const row = await mount(mode, true)
  expect(row.folded[0]!.body).toContain('THOUGHT-B')
  expect(row.leaked_after_literal_closer).toBe(false)
  expect(row.source_files).toEqual(['_public/node.04.NLU.v1.txt'])
})
