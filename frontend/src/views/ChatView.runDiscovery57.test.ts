/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
const pending: Array<() => void> = []
beforeEach(() => {
  vi.useFakeTimers()
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})
afterEach(async () => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  for (const resolve of pending.splice(0)) resolve()
  await Promise.resolve(); vi.useRealTimers(); vi.unstubAllGlobals()
})
const json = (value: unknown) => new Response(JSON.stringify(value))
const session = { id: 'same', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'same', created_at: 1, last_update_time: 2 }
const event = (id: string, text: string, partial = false): AgentEvent => ({ id: `event-${id}`, author: 'Soul_Agent',
  invocation_id: `inv-${id}`, partial, content: { role: 'model', parts: [{ text }] } })
const a = event('A', 'A_COMPLETED_BODY'), b = event('B', 'B_RUNNING_BODY', true), c = event('C', 'C_LOCAL_BODY', true)
const run = (id: string, status = 'RUNNING') => ({ run_id: `run-${id}`, invocation_id: `inv-${id}`, status,
  session_app: 'Soul_Agent', session_user: 'default', session_id: 'same', source_channel: 'web',
  owner_instance_id: 'synthetic-owner', started_at: 1, ended_at: status === 'RUNNING' ? null : 2,
  finalized_at: status === 'RUNNING' ? null : 2, last_seq: 1, terminal_seq: status === 'RUNNING' ? null : 1,
  canonical_event_id: status === 'RUNNING' ? null : `event-${id}`, error_code: null,
  functional_status: status === 'RUNNING' ? 'UNVERIFIED' : 'PASS', functional_error_code: null })
interface Options {
  background?: 'immediate' | 'on-poll'
  initialB?: boolean
  deferLatest?: boolean
  terminalB?: boolean
  failDiscoveryRead?: boolean
}

async function fixture(options: Options = {}) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('SharedWorker', undefined)
  vi.stubGlobal('EventSource', class { onopen = null; onerror = null; onmessage = null; close() {} })
  let aEnded = !!options.initialB, bActive = !!options.initialB, backgroundSeen = !!options.initialB
  let aTerminalProofSent = false
  let localCount = 0, latestAfterA = 0, finishA: (() => void) | undefined, releaseLatest: (() => void) | undefined
  const requests: Array<{ url: string; method: string }> = [], errors: string[] = []
  const observe = (id: string, init?: RequestInit) => new Response(new ReadableStream<Uint8Array>({ start(controller) {
    init?.signal?.addEventListener('abort', () => {
      try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ }
    }, { once: true })
  } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': `run-${id}` } })
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); requests.push({ url, method: init?.method ?? 'GET' })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) {
      if (aEnded && options.background === 'immediate' && !backgroundSeen) { bActive = true; backgroundSeen = true }
      return Promise.resolve(json([session, { ...session, id: 'other' }]))
    }
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.includes('/sessions/other/active-run')) return Promise.resolve(json(null))
    if (url.includes('/sessions/other/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, id: 'other', state: {},
      events: [event('other', 'OTHER_SESSION_BODY')] }))
    if (url.endsWith('/active-run')) return Promise.resolve(json(bActive && !options.terminalB ? run('B') : null))
    if (url.endsWith('/runs?limit=1')) {
      // The later delayed response is postprocessing, after Run A was proved
      // terminal; it must not steal a new local C observer.
      if (aEnded && localCount === 1 && !aTerminalProofSent) { aTerminalProofSent = true; return Promise.resolve(json([run('A', 'COMPLETED')])) }
      if (aEnded) latestAfterA++
      if (options.background === 'on-poll' && latestAfterA >= 2 && !backgroundSeen) { bActive = true; backgroundSeen = true }
      const row = bActive ? run('B', options.terminalB ? 'COMPLETED' : 'RUNNING') : aEnded ? run('A', 'COMPLETED') : null
      if (options.deferLatest && latestAfterA === 1) return new Promise<Response>(resolve => {
        releaseLatest = () => resolve(json([row])); pending.push(releaseLatest)
      })
      if (options.failDiscoveryRead && latestAfterA === 2) return Promise.resolve(new Response('DISCOVERY_UNAVAILABLE', { status: 503 }))
      return Promise.resolve(json(row ? [row] : []))
    }
    if (url.endsWith('/sessions/same')) return Promise.resolve(json({ ...session, state: {},
      events: aEnded ? [a, ...(options.terminalB && bActive ? [{ ...b, partial: false }] : [])] : [] }))
    if (url.includes('/runs/run-B/snapshot?')) return Promise.resolve(json({ run: run('B'), through_seq: 1,
      next_after_seq: null, events: [{ seq: 1, event: b }] }))
    if (url.includes('/runs/run-B/events?after_seq=1')) return Promise.resolve(observe('B', init))
    if (url.endsWith('/runs/run-B/cancel')) { bActive = false; return Promise.resolve(json({ status: 'cancelled' })) }
    if (url === '/run_sse') {
      localCount++
      if (localCount > 1) {
        expect(bActive).toBe(false) // The other page's Run ended before a new local execution can be accepted.
        return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
          controller.enqueue(new TextEncoder().encode(`id: 1\ndata: ${JSON.stringify(c)}\n\n`))
          init?.signal?.addEventListener('abort', () => {
            try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ }
          }, { once: true })
        } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'run-C' } }))
      }
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
        finishA = () => { aEnded = true; controller.enqueue(new TextEncoder().encode(
          `id: 1\ndata: ${JSON.stringify(a)}\n\n`)); controller.close() }
      } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'run-A' } }))
    }
    throw new Error('Unexpected discovery fixture request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  app.config.errorHandler = error => errors.push(String(error))
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('.session-item')?.textContent).toContain('same'))
  if (options.initialB) await vi.waitFor(() => expect(el.textContent).toContain('B_RUNNING_BODY'))
  else {
    await vi.waitFor(() => expect(requests.some(row => row.url.endsWith('/runs?limit=1'))).toBe(true))
    await vi.waitFor(() => expect(el.textContent).not.toContain('正在加载已保存的记录'))
  }
  return { el, requests, errors, store: useSessionStore(pinia),
    async send() {
      const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
      input.value = 'Synthetic explicit Send'; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
      el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await vi.waitFor(() => expect(localCount).toBeGreaterThan(0))
    },
    async finish() {
      expect(finishA).toBeDefined(); finishA!()
      await vi.waitFor(() => expect(el.textContent).toContain('A_COMPLETED_BODY'))
      await vi.waitFor(() => expect(latestAfterA).toBeGreaterThan(0))
    },
    get readPending() { return releaseLatest !== undefined },
    release() { expect(releaseLatest).toBeDefined(); releaseLatest!() },
    backgroundEnded() { bActive = false },
    count(fragment: string) { return requests.filter(row => row.url.includes(fragment)).length },
    executions() { return requests.filter(row => row.url === '/run_sse').length },
  }
}

it('retains the unchanged A completion control without acquiring another observer', async () => {
  const view = await fixture(); await view.send(); await view.finish(); await vi.advanceTimersByTimeAsync(2500)
  expect(view.el.textContent).toContain('A_COMPLETED_BODY')
  expect(view.el.querySelector('[data-testid="btn-stop"]')).toBeNull()
  expect(view.count('/snapshot?')).toBe(0); expect(view.executions()).toBe(1)
})

it('attaches an initially active B using GETs only', async () => {
  const view = await fixture({ initialB: true })
  expect(view.count('/runs/run-B/events?')).toBe(1); expect(view.executions()).toBe(0)
})

it('attaches B after A reads its RUNNING metadata without notifications or execution replay (review56)', async () => {
  const view = await fixture({ background: 'immediate' }); await view.send(); await view.finish()
  await vi.advanceTimersByTimeAsync(2500)
  expect(view.el.textContent).toContain('B_RUNNING_BODY')
  expect(view.el.querySelector('[data-testid="btn-stop"]')).not.toBeNull()
  expect(view.count('/runs/run-B/events?')).toBe(1); expect(view.executions()).toBe(1)
  await vi.advanceTimersByTimeAsync(7000)
  expect(view.count('/runs/run-B/events?')).toBe(1); expect(view.errors).toEqual([])
})

it('keeps the later fallback and foreground controls without duplicating B observers', async () => {
  const view = await fixture({ background: 'on-poll' }); await view.send(); await view.finish()
  await vi.advanceTimersByTimeAsync(2500)
  await vi.waitFor(() => expect(view.el.textContent).toContain('B_RUNNING_BODY'))
  document.dispatchEvent(new Event('visibilitychange')); await vi.advanceTimersByTimeAsync(7000)
  expect(view.count('/runs/run-B/events?')).toBe(1); expect(view.executions()).toBe(1)
})

it('can retry a failed discovery GET at the next fallback without replaying A', async () => {
  const view = await fixture({ background: 'immediate', failDiscoveryRead: true }); await view.send(); await view.finish()
  await vi.advanceTimersByTimeAsync(6500)
  await vi.waitFor(() => expect(view.el.textContent).toContain('B_RUNNING_BODY'))
  expect(view.count('/runs/run-B/events?')).toBe(1); expect(view.executions()).toBe(1)
})

it('uses authoritative saved B history when the newer Run is already terminal', async () => {
  const view = await fixture({ background: 'immediate', terminalB: true }); await view.send(); await view.finish()
  await vi.waitFor(() => expect(view.el.textContent).toContain('B_RUNNING_BODY'))
  expect(view.count('/runs/run-B/snapshot?')).toBe(0); expect(view.count('/runs/run-B/events?')).toBe(0)
  expect(view.executions()).toBe(1)
})

it('keeps Stop bound to the B observer after discovery', async () => {
  const view = await fixture({ background: 'immediate' }); await view.send(); await view.finish()
  await vi.waitFor(() => expect(view.el.textContent).toContain('B_RUNNING_BODY'))
  view.el.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')!.click()
  await vi.waitFor(() => expect(view.count('/runs/run-B/cancel')).toBe(1))
  expect(view.count('/runs/run-A/cancel')).toBe(0); expect(view.executions()).toBe(1)
})

it('cannot attach an old B metadata response after switching Session', async () => {
  const view = await fixture({ background: 'immediate', deferLatest: true }); await view.send(); await view.finish()
  await vi.waitFor(() => expect(view.readPending).toBe(true))
  view.store.selectSession('other'); await vi.waitFor(() => expect(view.el.textContent).toContain('OTHER_SESSION_BODY'))
  view.release(); await vi.advanceTimersByTimeAsync(2500)
  expect(view.el.textContent).not.toContain('B_RUNNING_BODY'); expect(view.count('/runs/run-B/events?')).toBe(0)
  expect(view.executions()).toBe(1)
})

it('cannot steal a newer local C stream with the old A completion response', async () => {
  const view = await fixture({ background: 'immediate', deferLatest: true }); await view.send(); await view.finish()
  await vi.waitFor(() => expect(view.readPending).toBe(true))
  view.backgroundEnded(); await view.send(); await vi.waitFor(() => expect(view.el.textContent).toContain('C_LOCAL_BODY'))
  view.release(); await vi.advanceTimersByTimeAsync(2500)
  expect(view.el.textContent).toContain('C_LOCAL_BODY'); expect(view.el.textContent).not.toContain('B_RUNNING_BODY')
  expect(view.count('/runs/run-B/events?')).toBe(0); expect(view.executions()).toBe(2)
})
