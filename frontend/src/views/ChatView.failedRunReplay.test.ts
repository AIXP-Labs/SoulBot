/// <reference types="node" />
/** @vitest-environment jsdom */
import { webcrypto } from 'node:crypto'
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'

import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'
import visibility from '@/utils/__fixtures__/help24_visibility.json'
import engine from '@/utils/__fixtures__/help20_publication.json'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => {
  for (const item of mounted.splice(0)) { item.app.unmount(); item.el.remove() }
  vi.unstubAllGlobals()
})

const json = (value: unknown) => new Response(JSON.stringify(value))
const event = (id: string, author: string, text: string, partial = false,
  branch?: string, invocation = 'failed-turn'): AgentEvent => ({
  id, author, invocation_id: invocation, partial, ...(branch ? { branch } : {}),
  content: { role: 'model', parts: [{ text }] },
})

const first = () => event('owner-partial-one', 'Owner', 'OWNER_PARTIAL_ONE\n', true)
const second = () => event('owner-partial-two', 'Owner', 'OWNER_PARTIAL_TWO\n', true)
const child = () => event('child-final', 'Child', 'CHILD_COMPLETE_BODY')
const failure = (): AgentEvent => ({ id: 'rpc-error', author: 'Owner', invocation_id: 'failed-turn',
  error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'SYNTHETIC_RPC_FAILURE' })

interface Options {
  journal: AgentEvent[]
  saved?: AgentEvent[]
  pageSize?: number
  failPageAfter?: number
  deferSnapshot?: boolean
}

async function fixture(options: Options) {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'same', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: 'synthetic multi-agent interrupted history', created_at: 1, last_update_time: 2 }
  const run = { run_id: 'failed-parent', invocation_id: 'failed-turn', status: 'FAILED', started_at: 1,
    ended_at: 2, last_seq: options.journal.length, terminal_seq: options.journal.length,
    canonical_event_id: 'rpc-error', finalized_at: 2, error_code: 'ACP_PROMPT_INTERRUPTED',
    functional_status: 'WAITING_USER', functional_error_code: null }
  const user = { id: 'user-request', author: 'user', invocation_id: 'failed-turn',
    content: { parts: [{ text: 'CURRENT_USER_REQUEST' }] } }
  const saved = options.saved ?? options.journal.filter(item => !item.partial)
  const requests: { url: string; method: string }[] = []
  const snapshotReads: { after: number; through: string | null }[] = []
  let releaseSnapshot: (() => void) | undefined
  let snapshotCompleted = false
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    requests.push({ url, method })
    if (method !== 'GET') throw new Error('This history fixture allows GET only')
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.includes('/sessions/other/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, id: 'other', state: {},
      events: [event('other-final', 'Owner', 'OTHER_SESSION_COMPLETE', false, undefined, 'other-turn')] }))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run]))
    if (url.endsWith('/sessions/same')) return Promise.resolve(json({ ...session, state: {}, events: [user, ...saved] }))
    if (url.includes('/runs/failed-parent/snapshot?')) {
      const query = new URL(url, 'http://synthetic.invalid').searchParams
      const after = Number(query.get('after_seq')), through = query.get('through_seq')
      snapshotReads.push({ after, through })
      const respond = () => {
        snapshotCompleted = true
        if (options.failPageAfter === after) return new Response('synthetic snapshot unavailable', { status: 503 })
        const end = Math.min(options.journal.length, after + (options.pageSize ?? options.journal.length))
        return json({ run, through_seq: options.journal.length, next_after_seq: end < options.journal.length ? end : null,
          events: options.journal.slice(after, end).map((item, index) => ({ seq: after + index + 1, event: item })) })
      }
      if (options.deferSnapshot) return new Promise<Response>(resolve => { releaseSnapshot = () => resolve(respond()) })
      return Promise.resolve(respond())
    }
    throw new Error('Unexpected synthetic GET ' + url)
  }))
  const el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia(), app = createApp(ChatView); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.textContent).toContain('CURRENT_USER_REQUEST'))
  return { app, el, store: useSessionStore(pinia), requests, snapshotReads,
    get snapshotCompleted() { return snapshotCompleted },
    release: () => { expect(releaseSnapshot).toBeDefined(); releaseSnapshot!() } }
}

const count = (el: HTMLElement, marker: string) => (el.textContent ?? '').split(marker).length - 1
const assertReadOnly = (view: Awaited<ReturnType<typeof fixture>>) => {
  expect(view.requests.every(request => request.method === 'GET')).toBe(true)
  expect(view.requests.some(request => request.url.includes('/events?'))).toBe(false)
}

it('retains the existing no-Child interrupted journal recovery control', async () => {
  const view = await fixture({ journal: [first(), second(), failure()] })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(1)
  expect(view.el.textContent).toContain('程序仍等待你的回答')
  assertReadOnly(view)
})

it('recovers Owner partials when the same invocation has a saved Child final (review40 v4)', async () => {
  const view = await fixture({ journal: [first(), child(), second(), failure()] })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(1)
  expect(count(view.el, 'CHILD_COMPLETE_BODY')).toBe(1)
  expect(count(view.el, 'SYNTHETIC_RPC_FAILURE')).toBe(1)
  expect(view.snapshotReads).toEqual([{ after: 0, through: null }])
  assertReadOnly(view)
})

it('does not remove a Child final belonging to another invocation', async () => {
  const oldChild = event('old-child', 'Child', 'OLD_INVOCATION_CHILD', false, undefined, 'older-turn')
  const view = await fixture({ journal: [first(), second(), failure()], saved: [oldChild, failure()] })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(count(view.el, 'OLD_INVOCATION_CHILD')).toBe(1)
  assertReadOnly(view)
})

it('reconciles a complete Owner final with its earlier partial exactly once', async () => {
  const partial = event('owner-prefix', 'Owner', 'OWNER_COMPLETE_PREFIX\n', true)
  const final = event('owner-final', 'Owner', 'OWNER_COMPLETE_PREFIX\nOWNER_COMPLETE_SUFFIX')
  const view = await fixture({ journal: [partial, final, failure()] })
  await vi.waitFor(() => expect(view.snapshotReads.length).toBe(1))
  await vi.waitFor(() => expect(view.el.textContent).not.toContain('正在加载已保存的记录'))
  expect(count(view.el, 'OWNER_COMPLETE_PREFIX')).toBe(1)
  expect(count(view.el, 'OWNER_COMPLETE_SUFFIX')).toBe(1)
  expect(count(view.el, 'SYNTHETIC_RPC_FAILURE')).toBe(1)
  assertReadOnly(view)
})

it('keeps same-author parallel branch finals separate from the unfinished default branch', async () => {
  const parallel = event('parallel-final', 'Owner', 'PARALLEL_BRANCH_COMPLETE', false, 'parallel.child')
  const view = await fixture({ journal: [first(), parallel, second(), failure()] })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(count(view.el, 'PARALLEL_BRANCH_COMPLETE')).toBe(1)
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(1)
  assertReadOnly(view)
})

it('does not let an earlier complete Owner reply cover a later unfinished reply in the same branch', async () => {
  const earlier = event('earlier-owner-final', 'Owner', 'EARLIER_OWNER_REPLY_COMPLETE')
  const view = await fixture({ journal: [earlier, first(), second(), failure()] })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(count(view.el, 'EARLIER_OWNER_REPLY_COMPLETE')).toBe(1)
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(1)
  assertReadOnly(view)
})

it('reads every page at the same high-water mark before publishing the reconstructed replies', async () => {
  const view = await fixture({ journal: [first(), child(), second(), failure()], pageSize: 2 })
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(view.snapshotReads).toEqual([{ after: 0, through: null }, { after: 2, through: '4' }])
  expect(count(view.el, 'CHILD_COMPLETE_BODY')).toBe(1)
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(1)
  assertReadOnly(view)
})

it.each([0, 2])('preserves saved Child/Owner text if snapshot page after=%s fails', async after => {
  const complete = event('complete-other-branch', 'Owner', 'SAVED_OWNER_COMPLETE', false, 'saved.branch')
  const view = await fixture({ journal: [first(), child(), second(), failure()],
    saved: [child(), complete, failure()], pageSize: 2, failPageAfter: after })
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(count(view.el, 'CHILD_COMPLETE_BODY')).toBe(1)
  expect(count(view.el, 'SAVED_OWNER_COMPLETE')).toBe(1)
  expect(count(view.el, 'SYNTHETIC_RPC_FAILURE')).toBe(1)
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(0)
  expect(view.el.querySelector('.msg.error')).toBeNull()
  assertReadOnly(view)
})

it('keeps the saved Child visible until the complete snapshot resolves', async () => {
  const view = await fixture({ journal: [first(), child(), second(), failure()], deferSnapshot: true })
  await vi.waitFor(() => expect(view.snapshotReads.length).toBe(1))
  expect(count(view.el, 'CHILD_COMPLETE_BODY')).toBe(1)
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(0)
  view.release()
  await vi.waitFor(() => expect(view.el.textContent).toContain('OWNER_PARTIAL_TWO'))
  expect(count(view.el, 'CHILD_COMPLETE_BODY')).toBe(1)
  assertReadOnly(view)
})

it('cannot publish a late failed snapshot after the selected Session changes', async () => {
  const view = await fixture({ journal: [first(), second(), failure()], deferSnapshot: true })
  await vi.waitFor(() => expect(view.snapshotReads.length).toBe(1))
  view.store.selectSession('other')
  await vi.waitFor(() => expect(view.el.textContent).toContain('OTHER_SESSION_COMPLETE'))
  view.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 20))
  expect(view.el.textContent).not.toContain('OWNER_PARTIAL_ONE')
  expect(view.el.textContent).not.toContain('CURRENT_USER_REQUEST')
  expect(count(view.el, 'OTHER_SESSION_COMPLETE')).toBe(1)
  assertReadOnly(view)
})

async function failedHostFixture(id: string, leaveWhileVerifying = false, duringSnapshot = false,
  rewrittenPrefix = false, hostBeforeTarget = false) {
  let releaseHash: (() => void) | undefined
  vi.stubGlobal('crypto', leaveWhileVerifying ? { subtle: {
    digest: (algorithm: string, data: Parameters<typeof webcrypto.subtle.digest>[1]) => new Promise<ArrayBuffer>((resolve, reject) => {
      releaseHash = () => { void webcrypto.subtle.digest(algorithm, data).then(resolve, reject) }
    }),
  } } : webcrypto)
  vi.stubGlobal('EventSource', class { close() {} })
  const row = visibility.cases.find(item => item.id === id)!
  const originalEvents = row.detail.events as unknown as AgentEvent[]
  const canonical = originalEvents.find(item => !item.host_publication)!
  const publication = originalEvents.find(item => item.host_publication)!
  const source = canonical.engine_source!
  const error: AgentEvent = { id: 'host-placement-rpc-error', author: canonical.author,
    invocation_id: canonical.invocation_id, error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'HOST_PLACEMENT_RPC_FAILURE' }
  const events = [...originalEvents, error]
  const journal = [...(rewrittenPrefix ? [{ ...canonical, id: 'rewritten-prefix', partial: true,
    host_publication: undefined, content: { parts: [{ text: 'DISCARDED_STREAM_PREFIX' }] } }] : []),
    ...(hostBeforeTarget ? [publication, canonical] : originalEvents), error]
  const session = { ...row.detail, events,
    presentation_order: [...row.detail.presentation_order, { event_id: error.id! }] }
  const run = { run_id: publication.host_publication!.run_id ?? 'failed-placement-run', invocation_id: canonical.invocation_id,
    status: 'FAILED', error_code: 'ACP_PROMPT_INTERRUPTED', started_at: engine.run.started_at,
    last_seq: journal.length, terminal_seq: journal.length, functional_status: 'WAITING_USER' }
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', session.id]])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key),
  } })
  const requests: { url: string; method: string }[] = []
  let activeReads = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    expect(method).toBe('GET')
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other-host-session' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(duringSnapshot && ++activeReads <= 2
      ? { ...run, status: 'RUNNING', error_code: null, functional_status: 'UNVERIFIED' } : null))
    if (url.includes('/sessions/other-host-session/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other-host-session')) return Promise.resolve(json({ ...session, id: 'other-host-session',
      presentation_order: undefined, events: [event('other-host-final', 'Soul_Agent', 'HOST_OTHER_SESSION_BODY', false, undefined, 'other-turn')] }))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([run]))
    if (url.endsWith(`/sessions/${session.id}`)) return Promise.resolve(json(session))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.includes('/snapshot?')) return Promise.resolve(json({ run, through_seq: journal.length,
      next_after_seq: null, events: journal.map((item, index) => ({ seq: index + 1, event: item })) }))
    if (url.includes('/engine/runs/2/view')) {
      const query = new URL(url, 'http://synthetic.invalid').searchParams
      expect(query.get('source_id')).toBe(source.source_id); expect(query.get('trace_id')).toBe(source.trace_id)
      return Promise.resolve(json({ etag: 'proof', active: false, run: source, blocks: engine.blocks }))
    }
    throw new Error('Unexpected Host history GET ' + url)
  }))
  const rawCanonical = JSON.stringify(canonical)
  const el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia(), app = createApp(ChatView); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(requests.some(request => request.url.includes('/snapshot?'))).toBe(true))
  if (leaveWhileVerifying) {
    await vi.waitFor(() => expect(releaseHash).toBeDefined())
    useSessionStore(pinia).selectSession('other-host-session')
    await vi.waitFor(() => expect(el.textContent).toContain('HOST_OTHER_SESSION_BODY'))
    releaseHash!(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 20))
    expect(el.textContent).not.toContain('HOST_PLACEMENT_RPC_FAILURE')
    expect(el.querySelectorAll('.eb-source')).toHaveLength(0)
    expect(count(el, 'HOST_OTHER_SESSION_BODY')).toBe(1)
    expect(JSON.stringify(canonical)).toBe(rawCanonical)
    return
  }
  await vi.waitFor(() => expect(el.textContent).not.toContain('正在加载已保存的记录'))
  expect(el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  if (rewrittenPrefix) expect(el.textContent).not.toContain('DISCARDED_STREAM_PREFIX')
  const sources = () => Array.from(el.querySelectorAll('.chat-messages .msg.agent .eb-source'), item =>
    /来源\s+(\S+)/.exec(item.textContent ?? '')?.[1]?.replace('_public/', ''))
  await vi.waitFor(() => expect(sources()).toEqual(row.expected_display_order))
  expect(new Set(sources()).size).toBe(14)
  expect(Array.from(el.querySelectorAll('.msg.agent')).filter(item => item.querySelector('.eb-source')))
    .toHaveLength(row.placement === 'independent' ? 2 : 1)
  expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  expect(JSON.stringify(canonical)).toBe(rawCanonical)
}

it.each(['opaque-report', 'open-report'])('preserves precise Host placement/independent source order for a failed %s history', async id => {
  await failedHostFixture(id)
})

it('cannot publish an old failed batch after its prefix hash resolves in another Session', async () => {
  await failedHostFixture('opaque-report', true)
})

it.each(['opaque-report', 'open-report'])('a RUNNING-to-FAILED %s snapshot preserves Host placement after a canonical rewrite', async id => {
  await failedHostFixture(id, false, true, true)
})

it('a RUNNING-to-FAILED snapshot keeps a Host-before-target precise anchor across a canonical rewrite', async () => {
  await failedHostFixture('opaque-report', false, true, true, true)
})

it('a late Host hash from a RUNNING-to-FAILED snapshot cannot publish after a Session switch', async () => {
  await failedHostFixture('opaque-report', true, true, true)
})
