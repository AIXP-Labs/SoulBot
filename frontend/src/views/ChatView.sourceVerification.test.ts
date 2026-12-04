/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'

const hooks = vi.hoisted(() => ({ emit: null as null | ((...args: unknown[]) => void) }))
vi.mock('@/components/chat/EngineView.vue', () => ({ default: { props: ['appName', 'sessionId', 'active'], emits: ['blocks', 'state'],
  setup(_props: unknown, context: { emit: (...args: unknown[]) => void }) { hooks.emit = context.emit; return () => null } } }))
const json = (value: unknown) => new Response(JSON.stringify(value))
const sourceA = { cache_name: '1', source_id: 'directory', trace_id: 'trace-A' }
const sourceB = { cache_name: '1', source_id: 'package', trace_id: 'trace-B' }
const text = (body: string) => `■ NODE — [1/1] Start\n· Node State: COMMITTED · kind business · visit 1\n· Report:\n${body}\n· Align Axiom 0: Human Sovereignty and Wellbeing.`
const block = (body: string) => ({ file: '_public/node.01.Start.v1.txt', kind: 'node', ordinal: 1, node: 'Start', visit: 1,
  question_id: null, text: text(body), sha256: 'a'.repeat(64), bytes: 200, mtime: '2026-11-05T00:00:00Z', truncated: false })

it('passes exact verification context to each historical reply and clears it on identity change', async () => {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'synthetic']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'synthetic', app_name: 'Owner', agent_name: 'Owner', last_agent: 'Owner', title: 'synthetic', created_at: 1, last_update_time: 2 }
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET')
    const url = String(input)
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([]))
    if (/\/sessions\/(synthetic|other)$/.test(url)) return Promise.resolve(json({ ...session, state: {}, events: [
      { id: 'a', author: 'Owner', invocation_id: 'turn-A', engine_source: sourceA, content: { parts: [{ text: text('ORIGINAL-A') }] } },
      ...(url.endsWith('/other') ? [] : [{ id: 'b', author: 'Owner', invocation_id: 'turn-B', engine_source: sourceB, content: { parts: [{ text: text('ORIGINAL-B') }] } }]),
    ] }))
    throw new Error('Unexpected synthetic GET ' + url)
  }))
  const el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia(), app = createApp(ChatView); app.use(pinia); app.mount(el)
  const counts = () => Array.from(el.querySelectorAll('.msg.agent'), row => row.querySelectorAll('[data-testid="eb-verified"]').length)
  try {
    await vi.waitFor(() => expect(el.querySelectorAll('.msg.agent')).toHaveLength(2))
    hooks.emit!('blocks', [block('ORIGINAL-B')], '1', sourceB); await nextTick()
    expect(counts()).toEqual([0, 0])
    hooks.emit!('blocks', [block('CHANGED-A')], '1', sourceA); await nextTick()
    expect(counts()).toEqual([1, 0]) // Do not make same-source mismatches disappear.
    useSessionStore(pinia).selectSession('other')
    await vi.waitFor(() => expect(el.querySelectorAll('.msg.agent')).toHaveLength(1))
    expect(counts()).toEqual([0])
  } finally { app.unmount(); el.remove(); vi.unstubAllGlobals() }
})
