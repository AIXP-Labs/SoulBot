/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => {
  for (const item of mounted.splice(0)) { item.app.unmount(); item.el.remove() }
  vi.unstubAllGlobals()
})
const json = (value: unknown) => new Response(JSON.stringify(value))
const event = (id: string, author: string, text: string, partial = false): AgentEvent => ({
  id, author, invocation_id: 'one-invocation', partial,
  content: { role: 'model', parts: [{ text }] },
})
const one = event('owner-p1', 'Owner', 'OWNER_DELTA_ONE\n', true)
const child = event('child-final', 'Child', 'CHILD_FINAL_SAVED')
const two = event('owner-p2', 'Owner', 'OWNER_DELTA_TWO\n', true)
// This canonical deliberately rewrites its partial prefix. Saved finals remain authoritative.
const complete = event('owner-final', 'Owner', 'OWNER_COMPLETE_SAVED')
const failure: AgentEvent = { id: 'rpc-error', author: 'Owner', invocation_id: 'one-invocation',
  error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'RECORDED_RPC_FAILURE' }
type Mode = 'already_failed_control' | 'snapshot_becomes_failed' | 'attached_becomes_failed'
  | 'snapshot_completed_control' | 'snapshot_failed_owner_final_control' | 'paged_snapshot_becomes_failed'
interface Options {
  journal?: AgentEvent[]
  saved?: AgentEvent[]
  pageSize?: number
  failRecoveryAfter?: number
  deferRecovery?: boolean
}

async function fixture(mode: Mode, options: Options = {}) {
  const values = new Map([['soulbot:lastAgent', 'Owner'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
  const session = { id: 'same', app_name: 'Owner', user_id: 'default', agent_name: 'Owner', last_agent: 'Owner',
    title: 'Synthetic failed transition', created_at: 1, last_update_time: 2 }
  const terminalStatus = mode === 'snapshot_completed_control' ? 'COMPLETED' : 'FAILED'
  const hasComplete = mode === 'snapshot_failed_owner_final_control' || mode === 'snapshot_completed_control'
  const journal = options.journal ?? (hasComplete ? [one, child, complete, ...(terminalStatus === 'FAILED' ? [failure] : [])]
    : [one, child, two, failure])
  const saved = options.saved ?? journal.filter(item => !item.partial)
  const terminal = { run_id: 'same-run', invocation_id: 'one-invocation', status: terminalStatus,
    started_at: 1, ended_at: 2, last_seq: journal.length, terminal_seq: journal.length,
    canonical_event_id: terminalStatus === 'COMPLETED' ? 'owner-final' : 'rpc-error', finalized_at: 2,
    error_code: terminalStatus === 'FAILED' ? 'ACP_PROMPT_INTERRUPTED' : null,
    functional_status: terminalStatus === 'FAILED' ? 'WAITING_USER' : 'PASS', functional_error_code: null }
  const running = { ...terminal, status: 'RUNNING', ended_at: null, last_seq: 2, terminal_seq: null,
    canonical_event_id: null, finalized_at: null, error_code: null, functional_status: 'UNVERIFIED' }
  const requests: { url: string; method: string }[] = []
  const snapshotReads: { after: number; through: string | null; cycle: number }[] = []
  let activeReads = 0, detailReads = 0, cycle = 0
  let releaseRecovery: (() => void) | undefined
  let el: HTMLElement | undefined
  let bodyBeforeFinalDetail = ''
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    requests.push({ url, method })
    if (method !== 'GET') throw new Error('Synthetic history fixture permits GET only')
    if (url === '/list-apps') return Promise.resolve(json(['Owner']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other' }]))
    if (url.endsWith('/active-run')) {
      activeReads++
      return Promise.resolve(json(mode !== 'already_failed_control' && activeReads <= 2 ? running : null))
    }
    if (url.includes('/sessions/other/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, id: 'other', state: {},
      events: [{ ...event('other-final', 'Owner', 'OTHER_SESSION_BODY'), invocation_id: 'other-turn' }] }))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json([terminal]))
    if (url.includes('/engine/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/same')) {
      detailReads++
      if (detailReads > 1) bodyBeforeFinalDetail = el?.textContent ?? ''
      return Promise.resolve(json({ ...session, state: {}, events: [
        { author: 'user', invocation_id: 'one-invocation', content: { parts: [{ text: 'USER_REQUEST' }] } }, ...saved] }))
    }
    if (url.includes('/snapshot?')) {
      const query = new URL(url, 'http://synthetic.invalid').searchParams
      const after = Number(query.get('after_seq')), through = query.get('through_seq')
      if (after === 0 && through === null) cycle++
      snapshotReads.push({ after, through, cycle })
      const firstActiveSnapshot = cycle === 1 && ['attached_becomes_failed', 'paged_snapshot_becomes_failed'].includes(mode)
      const highWater = firstActiveSnapshot ? 2 : journal.length
      const end = Math.min(highWater, after + (options.pageSize ?? journal.length))
      const snapshotRun = firstActiveSnapshot && (mode === 'attached_becomes_failed' || after === 0) ? running : terminal
      const respond = () => options.failRecoveryAfter === after && cycle > 1
        ? new Response('SYNTHETIC_RECOVERY_PAGE_FAILURE', { status: 503 })
        : json({ run: snapshotRun, through_seq: highWater, next_after_seq: end < highWater ? end : null,
          events: journal.slice(after, end).map((item, index) => ({ seq: after + index + 1, event: item })) })
      if (options.deferRecovery && cycle > 1) return new Promise<Response>(resolve => { releaseRecovery = () => resolve(respond()) })
      return Promise.resolve(respond())
    }
    if (url.endsWith('/events?after_seq=2')) {
      const text = journal.slice(2).map((item, index) => `id: ${index + 3}\ndata: ${JSON.stringify(item)}\n\n`).join('')
      return Promise.resolve(new Response(text, { headers: { 'Content-Type': 'text/event-stream' } }))
    }
    throw new Error('Unexpected synthetic GET ' + url)
  }))
  el = document.createElement('div'); document.body.append(el)
  const pinia = createPinia(), app = createApp(ChatView); app.use(pinia); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(snapshotReads.length).toBeGreaterThanOrEqual(1))
  return { el, store: useSessionStore(pinia), requests, snapshotReads,
    get bodyBeforeFinalDetail() { return bodyBeforeFinalDetail },
    get recoveryPending() { return releaseRecovery !== undefined },
    release: () => { expect(releaseRecovery).toBeDefined(); releaseRecovery!() } }
}

const occurrences = (el: HTMLElement, text: string) => (el.textContent ?? '').split(text).length - 1
const settled = async (view: Awaited<ReturnType<typeof fixture>>) => {
  await vi.waitFor(() => expect(view.el.textContent).not.toContain('正在加载已保存的记录'))
  expect(view.requests.every(item => item.method === 'GET')).toBe(true)
}
const completeRecovery = async (view: Awaited<ReturnType<typeof fixture>>) => {
  await settled(view)
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(occurrences(view.el, 'CHILD_FINAL_SAVED')).toBe(1)
  expect(occurrences(view.el, 'OWNER_DELTA_ONE')).toBe(1)
  expect(occurrences(view.el, 'OWNER_DELTA_TWO')).toBe(1)
}

for (const mode of ['already_failed_control', 'snapshot_becomes_failed', 'attached_becomes_failed',
  'snapshot_completed_control', 'snapshot_failed_owner_final_control'] as const) {
  it(mode, async () => {
    const view = await fixture(mode)
    await settled(view)
    expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
    expect(occurrences(view.el, 'CHILD_FINAL_SAVED')).toBe(1)
    if (mode !== 'snapshot_completed_control') expect(view.el.textContent).toContain('程序仍等待你的回答')
    if (mode === 'snapshot_failed_owner_final_control' || mode === 'snapshot_completed_control') {
      expect(occurrences(view.el, 'OWNER_COMPLETE_SAVED')).toBe(1)
    } else await completeRecovery(view)
  })
}

it('refetches the full terminal journal when pagination status advances beyond its fixed high-water', async () => {
  const view = await fixture('paged_snapshot_becomes_failed', { pageSize: 1 })
  await completeRecovery(view)
  expect(view.snapshotReads.slice(0, 2)).toEqual([{ after: 0, through: null, cycle: 1 }, { after: 1, through: '2', cycle: 1 }])
  expect(view.snapshotReads.filter(item => item.cycle === 2)).toEqual([
    { after: 0, through: null, cycle: 2 }, { after: 1, through: '4', cycle: 2 },
    { after: 2, through: '4', cycle: 2 }, { after: 3, through: '4', cycle: 2 }])
  expect(view.requests.some(item => item.url.includes('/events?'))).toBe(false)
})

it.each([0, 2])('retains displayed Owner/Child text when terminal recovery page after=%s fails', async after => {
  const view = await fixture('attached_becomes_failed', { pageSize: 2, failRecoveryAfter: after })
  await vi.waitFor(() => expect(view.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  await settled(view)
  expect(view.bodyBeforeFinalDetail).toContain('OWNER_DELTA_ONE')
  expect(occurrences(view.el, 'OWNER_DELTA_ONE')).toBe(1)
  expect(occurrences(view.el, 'OWNER_DELTA_TWO')).toBe(1)
  expect(occurrences(view.el, 'CHILD_FINAL_SAVED')).toBe(1)
  expect(view.el.querySelector('.msg.error')).toBeNull()
  expect(view.el.textContent).toContain('程序仍等待你的回答')
})

it('retains displayed replies while a terminal recovery GET is pending', async () => {
  const view = await fixture('attached_becomes_failed', { deferRecovery: true })
  await vi.waitFor(() => expect(view.recoveryPending).toBe(true))
  expect(occurrences(view.el, 'OWNER_DELTA_ONE')).toBe(1)
  expect(occurrences(view.el, 'OWNER_DELTA_TWO')).toBe(1)
  expect(occurrences(view.el, 'CHILD_FINAL_SAVED')).toBe(1)
  view.release()
  await completeRecovery(view)
})

it('cannot publish a late transition recovery into a different Session', async () => {
  const view = await fixture('attached_becomes_failed', { deferRecovery: true })
  await vi.waitFor(() => expect(view.recoveryPending).toBe(true))
  view.store.selectSession('other')
  await vi.waitFor(() => expect(view.el.textContent).toContain('OTHER_SESSION_BODY'))
  view.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 20))
  expect(occurrences(view.el, 'OTHER_SESSION_BODY')).toBe(1)
  expect(view.el.textContent).not.toContain('OWNER_DELTA_ONE')
  expect(view.el.textContent).not.toContain('CHILD_FINAL_SAVED')
  expect(view.requests.every(item => item.method === 'GET')).toBe(true)
})

it('keeps an earlier canonical reply and a later unfinished reply separate in the same author/branch', async () => {
  const earlier = event('earlier-owner-final', 'Owner', 'EARLIER_OWNER_FINAL')
  const view = await fixture('attached_becomes_failed', { journal: [earlier, one, child, two, failure] })
  await completeRecovery(view)
  expect(occurrences(view.el, 'EARLIER_OWNER_FINAL')).toBe(1)
})

it('does not let a same-author parallel canonical erase default-branch partials', async () => {
  const parallel = { ...event('parallel-final', 'Owner', 'PARALLEL_CANONICAL'), branch: 'parallel.child' }
  const view = await fixture('snapshot_becomes_failed', { journal: [one, parallel, child, two, failure] })
  await completeRecovery(view)
  expect(occurrences(view.el, 'PARALLEL_CANONICAL')).toBe(1)
})

it('does not treat a same-id Child canonical as the Owner reply', async () => {
  const collision = { ...child, id: one.id }
  const view = await fixture('snapshot_becomes_failed', { journal: [one, collision, two, failure] })
  await completeRecovery(view)
})

it('keeps a saved reply from another invocation while rebuilding the failed turn', async () => {
  const older = { ...event('older-final', 'Owner', 'OLDER_INVOCATION_CANONICAL'), invocation_id: 'older-turn' }
  const view = await fixture('snapshot_becomes_failed', { saved: [older, child, failure] })
  await completeRecovery(view)
  expect(occurrences(view.el, 'OLDER_INVOCATION_CANONICAL')).toBe(1)
})

it('a saved canonical rewrite keeps typed thought folded and retains the final part order', async () => {
  const partial: AgentEvent = { ...one, content: { parts: [{ text: 'OLD_PLAIN_DELTA' }, { text: 'OLD_TYPED_DELTA', thought: true }] } }
  const final: AgentEvent = { ...complete, content: { parts: [
    { text: 'CANONICAL_PREFIX' }, { text: 'CANONICAL_THOUGHT\n:::\nCANONICAL_THOUGHT_TAIL', thought: true }, { text: 'CANONICAL_SUFFIX' }] } }
  const view = await fixture('snapshot_becomes_failed', { journal: [partial, child, final, failure] })
  await settled(view)
  expect(view.el.querySelector('[data-testid="history-refresh-error"]')).toBeNull()
  expect(view.el.textContent).not.toContain('OLD_PLAIN_DELTA')
  expect(view.el.textContent).not.toContain('OLD_TYPED_DELTA')
  const fold = view.el.querySelector<HTMLDetailsElement>('[data-testid="msg-thinking"]')!
  expect(fold.open).toBe(false)
  expect(fold.textContent).toContain('CANONICAL_THOUGHT_TAIL')
  const outside = Array.from(view.el.querySelectorAll('.msg.agent .markdown-body')).filter(node => !node.closest('[data-testid="msg-thinking"]')).map(node => node.textContent).join('')
  expect(outside).toContain('CANONICAL_PREFIX')
  expect(outside).toContain('CANONICAL_SUFFIX')
  expect(outside).not.toContain('CANONICAL_THOUGHT_TAIL')
  const ordered = view.el.querySelector('.msg.agent .msg-segments')!.textContent!
  expect(ordered.indexOf('CANONICAL_PREFIX')).toBeLessThan(ordered.indexOf('CANONICAL_THOUGHT'))
  expect(ordered.indexOf('CANONICAL_THOUGHT_TAIL')).toBeLessThan(ordered.indexOf('CANONICAL_SUFFIX'))
})

it('a saved canonical rewrite cannot wash a partial/canonical source conflict', async () => {
  const source = (cache: string) => ({ source_id: 'package', cache_name: cache, trace_id: `trace-${cache}` })
  const partial = { ...one, engine_source: source('1') }
  const final = { ...event('source-final', 'Owner', '⟦engine:2/node.01.Start.v1.txt⟧'), engine_source: source('2') }
  const view = await fixture('snapshot_becomes_failed', { journal: [partial, child, final, failure] })
  await settled(view)
  await vi.waitFor(() => expect(view.el.textContent).toContain('来源冲突'))
  expect(view.el.querySelector('.msg.agent .eb-source')).toBeNull()
  expect(view.requests.some(item => /engine\/runs\/\d+\/view/.test(item.url))).toBe(false)
})
