/** @vitest-environment jsdom */
import { createApp, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import program from './fixtures/inputOrigin84.json'

const mounted: { app: App; el: HTMLElement }[] = []
const json = (value: unknown) => new Response(JSON.stringify(value))
const session = { id: 'input84', app_name: 'Owner', agent_name: 'Owner', last_agent: 'Owner', user_id: 'default',
  title: 'input origin', created_at: 1, last_update_time: 2 }
const origin = { format: 'soulbot.input_origin.v1', kind: 'scheduled', entry_id: 'HOST_ENTRY_84' }
const named = structuredClone(program)
named[0]!.content.name = 'AISOP review copy'
const standardText = JSON.stringify(program), namedText = JSON.stringify(named)

beforeEach(() => {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
})
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }; vi.unstubAllGlobals() })

async function display(text: string, inputOrigin?: unknown) {
  const event = { id: 'user84', author: 'user', invocation_id: 'turn84', timestamp: 1,
    content: { role: 'user', parts: [{ text }] }, ...(inputOrigin === undefined ? {} : { input_origin: inputOrigin }) }
  const before = JSON.stringify(event)
  const requests: { url: string; method: string }[] = []
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/runs?limit=1') || url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/input84')) return Promise.resolve(json({ ...session, state: {}, events: [event] }))
    throw new Error(`Unexpected fixture request ${url}`)
  }))
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ChatView); app.use(createPinia()); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelectorAll('.msg')).toHaveLength(1))
  expect(JSON.stringify(event)).toBe(before)
  expect(requests.every(row => row.method === 'GET')).toBe(true)
  return { el, requests }
}

describe('83 four origin controls', () => {
  it.each([
    ['complete AISP manual', standardText, undefined, 'user'],
    ['same complete AISP scheduled', standardText, origin, 'fire-trigger'],
    ['named complete AISP manual', namedText, undefined, 'user'],
    ['same named complete AISP scheduled', namedText, origin, 'fire-trigger'],
  ] as const)('%s', async (_label, text, proof, expected) => {
    const { el } = await display(text, proof)
    expect(el.querySelector(`.msg.${expected}`)).not.toBeNull()
    expect(el.querySelectorAll('.msg.fire-trigger')).toHaveLength(expected === 'fire-trigger' ? 1 : 0)
    if (expected === 'fire-trigger') {
      expect(el.querySelector('.fire-summary')?.textContent).toContain('HOST_ENTRY_84')
      expect(JSON.parse(el.querySelector('.fire-detail')!.textContent!)).toEqual(JSON.parse(text))
    } else expect(el.querySelector('.msg.user')?.textContent).toContain(text)
  })
})

it.each([
  undefined, null, { type: 'scheduled' }, { ...origin, format: 'future' }, { ...origin, kind: 'future' },
  'scheduled', ['scheduled'],
])('keeps legacy or unknown evidence %j as ordinary user input without guessing from text', async proof => {
  const { el } = await display(namedText, proof)
  expect(el.querySelector('.msg.user')).not.toBeNull()
  expect(el.querySelector('.msg.fire-trigger')).toBeNull()
})

it('uses Host entry identity, never editable program description as origin evidence', async () => {
  const doc = structuredClone(named) as unknown as { content: Record<string, unknown> }[]
  doc[0]!.content.describe = 'fire:FAKE_TIME | from_agent:FAKE_AGENT'
  const { el } = await display(JSON.stringify(doc), origin)
  expect(el.querySelector('.fire-summary')?.textContent).toContain('HOST_ENTRY_84')
  expect(el.querySelector('.fire-summary')?.textContent).not.toMatch(/FAKE_TIME|FAKE_AGENT|soulbot_heartbeat/)
})

it('shows scheduled plain-text tasks without claiming malformed JSON', async () => {
  const { el } = await display('Remember to drink water.', origin)
  expect(el.querySelector('.msg.fire-trigger')).not.toBeNull()
  expect(el.querySelector('.fire-detail')?.textContent).toBe('Remember to drink water.')
  expect(el.querySelector('.fire-summary')?.textContent).not.toContain('unparseable')
})
