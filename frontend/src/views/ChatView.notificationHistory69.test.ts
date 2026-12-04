/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'
import type { SessionStreamEvent } from '@/composables/useSessionStream'

const stream = vi.hoisted(() => ({ deliver: null as null | ((event: SessionStreamEvent) => void) }))
vi.mock('@/composables/useSessionStream', async () => {
  const { ref } = await import('vue')
  return { useSessionStream: (_app: unknown, _session: unknown, cb: (event: SessionStreamEvent) => void) => {
    stream.deliver = cb; return { connected: ref(true) }
  } }
})
const mounted: Array<{app: ReturnType<typeof createApp>, el: HTMLElement}> = []
afterEach(async () => {
  mounted.splice(0).forEach(({ app, el }) => { app.unmount(); el.remove() })
  await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  stream.deliver = null; vi.unstubAllGlobals()
})
const json = (v: unknown) => new Response(JSON.stringify(v))
const notice: SessionStreamEvent = { event_id: 'notification68', agent: 'Soul_Agent', text: 'NEW_NOTICE68', trigger_type: 'scheduled', timestamp: 200 }
const savedNotice = { id: notice.event_id, invocation_id: 'scheduled68', author: 'Soul_Agent', timestamp: 199,
  content: { role: 'model', parts: [{ text: notice.text }] } }
const ready = { id: 'old68', invocation_id: 'previous68', author: 'Soul_Agent', timestamp: 100,
  content: { role: 'model', parts: [{ text: 'OLD_SAVED_READY68' }] } }
const session = { id: 'same68', app_name: 'Soul_Agent', user_id: 'default', last_agent: 'Soul_Agent', title: 'Synthetic68', created_at: 1, last_update_time: 100 }
const count = (el: HTMLElement, text = notice.text) => (el.textContent ?? '').split(text).length - 1

interface Options { failDetail?: boolean; active?: boolean; holdSnapshot?: boolean; failSnapshot?: boolean; conflict?: boolean; rewrite?: boolean; failOther?: boolean }
async function fixture(deferred = false, historyContainsNotice = false, knownTerminal = false, options: Options = {}) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'same68']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  let releaseDetail: (() => void) | undefined, detailReads = 0
  let releaseSnapshot: (() => void) | undefined, releaseOther: (() => void) | undefined
  const source = { source_id: 'directory', cache_name: '1', trace_id: 'authoritative69' }
  const canonical: AgentEvent = { ...savedNotice, id: notice.event_id!, engine_source: source,
    content: { role: 'model', parts: [{ text: (options.conflict && !options.rewrite ? 'PARTIAL_SOURCE69\n' : '') + 'MANAGED_CANONICAL69\n⟦engine:1/node.01.Start.v1.txt⟧' }] } }
  const deliveredNotice = options.active ? { ...notice, text: 'MANAGED_CANONICAL69\nOOB_EXPANDED_NODE69' } : notice
  const active = { run_id: 'active69', invocation_id: 'scheduled68', status: 'RUNNING', started_at: 190,
    last_seq: options.conflict ? 2 : 1, terminal_seq: null, error_code: null }
  vi.stubGlobal('SharedWorker', undefined)
  const requests: Array<{url: string, method: string}> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return Promise.resolve(json([session, { ...session, id: 'other68' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(options.active && !url.includes('/other68/') ? active : null))
    if (url.includes('/other68/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(json(knownTerminal ? [{ run_id: 'completed68', invocation_id: 'previous68', status: 'COMPLETED', started_at: 90, ended_at: 100, last_seq: 1, terminal_seq: 1, error_code: null, functional_status: 'PASS' }] : []))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other68') && options.failOther) return new Promise<Response>(resolve => { releaseOther = () => resolve(new Response('OTHER_DETAIL_FAILED69', { status: 503 })) })
    if (url.endsWith('/sessions/other68')) return Promise.resolve(json({ ...session, id: 'other68', state: {}, events: [{ ...ready, id: 'other-ready69', content: { parts: [{ text: 'OTHER_SCOPE_READY69' }] } }] }))
    if (url.includes('/runs/active69/snapshot?')) {
      const events: AgentEvent[] = options.conflict ? [
        { ...canonical, id: 'source-partial69', partial: true, engine_source: { ...source, trace_id: 'conflicting69' }, content: { parts: [{ text: 'PARTIAL_SOURCE69\n' }] } }, canonical,
      ] : [canonical]
      const response = () => options.failSnapshot ? new Response('SNAPSHOT_FAILED69', { status: 503 }) : json({ run: active, through_seq: events.length, next_after_seq: null, events: events.map((event, index) => ({ seq: index + 1, event })) })
      if (options.holdSnapshot) return new Promise<Response>(resolve => { releaseSnapshot = () => resolve(response()) })
      return Promise.resolve(response())
    }
    if (url.includes('/runs/active69/events')) return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
      init?.signal?.addEventListener('abort', () => { try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ } }, { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'active69' } }))
    if (url.includes('/engine/runs/1/view')) return Promise.resolve(new Response('source material unavailable in fixture', { status: 404 }))
    if (url.endsWith('/sessions/same68')) {
      detailReads++
      const captured = { ...session, state: {}, events: [ready, ...(historyContainsNotice ? [savedNotice] : [])] }
      if (deferred && (!knownTerminal || detailReads === 2)) return new Promise<Response>(resolve => { releaseDetail = () => resolve(options.failDetail ? new Response('DETAIL_FAILED69', { status: 503 }) : json(captured)) })
      return Promise.resolve(json(captured))
    }
    throw new Error('Unexpected synthetic request ' + url)
  }))
  const app = createApp(ChatView), pinia = createPinia(), el = document.createElement('div')
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  const store = useSessionStore(pinia)
  await vi.waitFor(() => expect(store.currentApp).toBe('Soul_Agent'))
  await vi.waitFor(() => expect(stream.deliver).not.toBeNull())
  if (deferred) await vi.waitFor(() => expect(releaseDetail).toBeDefined())
  else await vi.waitFor(() => expect(count(el, 'OLD_SAVED_READY68')).toBe(1))
  return { el, requests, store, emit: (event: SessionStreamEvent = deliveredNotice) => stream.deliver!(event), release: () => releaseDetail!(), releaseSnapshot: () => releaseSnapshot!(), get snapshotPending() { return releaseSnapshot !== undefined }, releaseOther: () => releaseOther!(), get otherPending() { return releaseOther !== undefined } }
}
const captures: object[] = []
function capture(name: string, values: object) { captures.push({name,...values}) }

it('control: notification arriving after committed history stays visible and same-ID retransmission is deduplicated', async () => {
  const v = await fixture(); v.emit(); await nextTick()
  expect(count(v.el)).toBe(1); v.emit(); await nextTick()
  capture('after_history', { visible: count(v.el), requests: v.requests })
  expect(count(v.el)).toBe(1)
})
it('control: a newer detail including the notification keeps exactly one occurrence after racing SSE', async () => {
  const v = await fixture(true, true); v.emit(); await nextTick(); expect(count(v.el)).toBe(1)
  v.release(); await vi.waitFor(() => expect(count(v.el, 'OLD_SAVED_READY68')).toBe(1))
  v.emit(); await nextTick(); capture('included_in_history', { visible: count(v.el), requests: v.requests })
  expect(count(v.el)).toBe(1)
})
it('counterexample: older detail must not remove an already delivered persisted notification or suppress its later delivery', async () => {
  const v = await fixture(true); v.emit(); await nextTick(); const before = count(v.el); expect(before).toBe(1)
  v.release(); await vi.waitFor(() => expect(count(v.el, 'OLD_SAVED_READY68')).toBe(1))
  const afterHistory = count(v.el); v.emit(); await nextTick()
  capture('old_detail_race', { before, afterHistory, afterSameIdDelivery: count(v.el), requests: v.requests })
  expect(count(v.el)).toBe(1)
})
it('control: reopening with authoritative saved notification recovers its body', async () => {
  const v = await fixture(false, true)
  capture('reopen_authoritative_history', { visible: count(v.el), requests: v.requests })
  expect(count(v.el)).toBe(1); expect(v.requests.every(request => request.method === 'GET')).toBe(true)
})

it('counterexample: an existing completed Run second detail re-read can still overwrite a later notification', async () => {
  const v = await fixture(true, false, true)
  expect(v.requests.filter(r => r.url.endsWith('/sessions/same68'))).toHaveLength(2)
  v.emit(); await nextTick(); const before = count(v.el); expect(before).toBe(1)
  v.release(); await vi.waitFor(() => expect(count(v.el, 'OLD_SAVED_READY68')).toBe(1))
  const afterHistory = count(v.el); v.emit(); await nextTick()
  capture('completed_run_final_detail_race', { before, afterHistory, afterSameIdDelivery: count(v.el), requests: v.requests })
  expect(count(v.el)).toBe(1)
})

it('retains an OOB notification delivered only once, without relying on retransmission', async () => {
  const v = await fixture(true); v.emit(); await nextTick(); v.release()
  await vi.waitFor(() => expect(count(v.el, 'OLD_SAVED_READY68')).toBe(1))
  expect(count(v.el)).toBe(1); expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it('retains delivered OOB on failed history read without inventing a completed history', async () => {
  const v = await fixture(true, false, false, { failDetail: true }); v.emit(); await nextTick(); v.release()
  await vi.waitFor(() => expect(v.el.querySelector('[data-testid="history-refresh-error"]')).not.toBeNull())
  expect(count(v.el)).toBe(1); v.emit(); await nextTick(); expect(count(v.el)).toBe(1)
  expect(v.el.textContent).toContain('DETAIL_FAILED69'); expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it('does not merge a delayed old-scope read or its notification into another Session', async () => {
  const v = await fixture(true); v.emit(); await nextTick(); v.store.selectSession('other68')
  await vi.waitFor(() => expect(v.el.textContent).toContain('OTHER_SCOPE_READY69'))
  v.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(count(v.el)).toBe(0); expect(count(v.el, 'OTHER_SCOPE_READY69')).toBe(1)
})
it('preserves legacy arrivals under old detail while retaining complete-tuple duplicate handling', async () => {
  const v = await fixture(true), legacy = { ...notice, event_id: undefined }
  v.emit(legacy); await nextTick(); v.release(); await vi.waitFor(() => expect(count(v.el, 'OLD_SAVED_READY68')).toBe(1))
  v.emit(legacy); await nextTick(); expect(count(v.el)).toBe(1)
})
it('retires the OOB copy only when its exact managed canonical is actually published, keeping source binding', async () => {
  const v = await fixture(true, false, false, { active: true, holdSnapshot: true }); v.emit(); await nextTick(); v.release()
  await vi.waitFor(() => expect(v.snapshotPending).toBe(true)); expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(1)
  v.releaseSnapshot(); await vi.waitFor(() => expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(0))
  expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(0); expect(count(v.el, 'MANAGED_CANONICAL69')).toBe(1)
  await vi.waitFor(() => expect(v.requests.some(r => r.url.includes('source_id=directory') && r.url.includes('trace_id=authoritative69'))).toBe(true))
  v.emit(); await nextTick(); expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(0)
  expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
it('does not retire an OOB notification for an uncommitted failed managed snapshot', async () => {
  const v = await fixture(true, false, false, { active: true, failSnapshot: true }); v.emit(); await nextTick(); v.release()
  await vi.waitFor(() => expect(v.el.textContent).toContain('SNAPSHOT_FAILED69'))
  expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(1)
  expect([...v.el.querySelectorAll('.msg.agent')].filter(row => !row.textContent?.includes('OOB_EXPANDED_NODE69')).every(row => !row.textContent?.includes('MANAGED_CANONICAL69'))).toBe(true)
})
it('preserves the managed partial/canonical source conflict guard while replacing the matching OOB copy', async () => {
  const v = await fixture(true, false, false, { active: true, conflict: true }); v.emit(); await nextTick(); v.release()
  await vi.waitFor(() => expect(v.el.textContent).toContain('来源冲突'))
  expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(0); expect(count(v.el, 'MANAGED_CANONICAL69')).toBe(1)
  expect(v.requests.filter(r => r.url.includes('/engine/runs/1/view'))).toEqual([])
})

it('does not retire OOB for an unrelated canonical rewrite that the existing live merge did not display', async () => {
  const v = await fixture(true, false, false, { active: true, conflict: true, rewrite: true }); v.emit(); await nextTick(); v.release()
  await vi.waitFor(() => expect(v.el.textContent).toContain('PARTIAL_SOURCE69'))
  expect(count(v.el, 'OOB_EXPANDED_NODE69')).toBe(1)
  expect([...v.el.querySelectorAll('.msg.agent')].some(row => row.textContent?.includes('PARTIAL_SOURCE69') && !row.textContent.includes('MANAGED_CANONICAL69'))).toBe(true)
  expect(v.requests.filter(r => r.url.includes('/engine/runs/1/view'))).toEqual([])
})

it('keeps only the new Session notification when its first history read fails, without retaining the old body', async () => {
  const v = await fixture(false, false, false, { failOther: true })
  expect(count(v.el, 'OLD_SAVED_READY68')).toBe(1)
  v.store.selectSession('other68'); await vi.waitFor(() => expect(v.otherPending).toBe(true))
  v.emit({ ...notice, event_id: 'other-notification69', text: 'OTHER_NOTICE69' }); await nextTick()
  v.releaseOther(); await vi.waitFor(() => expect(v.el.textContent).toContain('OTHER_DETAIL_FAILED69'))
  expect(count(v.el, 'OLD_SAVED_READY68')).toBe(0); expect(count(v.el, 'OTHER_NOTICE69')).toBe(1)
  expect(v.requests.every(r => r.method === 'GET')).toBe(true)
})
