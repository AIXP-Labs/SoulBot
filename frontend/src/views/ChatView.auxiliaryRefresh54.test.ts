/** @vitest-environment jsdom */
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import { useSessionStore } from '@/stores/session'
import type { AgentEvent } from '@/types'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
const pendingResponses: Array<() => void> = []
afterEach(async () => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  for (const release of pendingResponses.splice(0)) release()
  await Promise.resolve()
  vi.unstubAllGlobals()
})
const json = (value: unknown) => new Response(JSON.stringify(value))
const event = (id: string, author: string, text: string, partial = false): AgentEvent => ({
  id, author, invocation_id: 'turn-1', partial, content: { role: 'model', parts: [{ text }] },
})
const session = { id: 'same', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent',
  last_agent: 'Soul_Agent', title: 'same', created_at: 1, last_update_time: 2 }
const count = (el: HTMLElement, text: string) => (el.textContent ?? '').split(text).length - 1
const notice = (el: HTMLElement) => el.querySelector('[data-testid="history-refresh-error"]')?.textContent ?? null
interface Options {
  auxiliaryError?: boolean
  metadataError?: boolean
  failedJournal?: boolean
  defer?: 'auxiliary' | 'metadata'
}
interface Turn {
  id: number
  complete: boolean
  journal: AgentEvent[]
  finish: () => void
}

async function fixture(options: Options = {}) {
  const values = new Map([['soulbot:lastAgent', 'Soul_Agent'], ['soulbot:lastSession', 'same']])
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  vi.stubGlobal('EventSource', class { close() {} })
  const turns: Turn[] = [], errors: string[] = []
  const requests: Array<{ url: string; method: string; completedTurn: number }> = []
  const pages: Array<{ after: number; through: string | null }> = []
  let releaseRead: (() => void) | undefined
  let provedTerminalTurn = 0
  const terminal = (turn: Turn) => ({ run_id: `run-${turn.id}`, invocation_id: `turn-${turn.id}`,
    status: options.failedJournal && turn.id === 1 ? 'FAILED' : 'COMPLETED',
    started_at: 1, ended_at: 2, last_seq: turn.journal.length, terminal_seq: turn.journal.length,
    canonical_event_id: options.failedJournal && turn.id === 1 ? 'rpc-error' : `canonical-${turn.id}`,
    error_code: options.failedJournal && turn.id === 1 ? 'ACP_PROMPT_INTERRUPTED' : null,
    functional_status: options.failedJournal && turn.id === 1 ? 'WAITING_USER' : turn.id === 1 ? 'FAIL' : 'PASS',
    functional_error_code: options.failedJournal || turn.id !== 1 ? null : 'SYNTHETIC_FUNCTIONAL_FAIL' })
  function maybeDeferred(kind: 'auxiliary' | 'metadata', turn: Turn | undefined, response: () => Response) {
    if (turn?.id === 1 && options.defer === kind) return new Promise<Response>(resolve => {
      releaseRead = () => resolve(response()); pendingResponses.push(releaseRead)
    })
    return Promise.resolve(response())
  }
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), turn = turns.at(-1), done = turn?.complete ? turn : undefined
    requests.push({ url, method: init?.method ?? 'GET', completedTurn: done?.id ?? 0 })
    if (url === '/list-apps') return Promise.resolve(json(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'codex_cli' }))
    if (url.split('?')[0]!.endsWith('/sessions')) return maybeDeferred('auxiliary', done, () => done?.id === 1 && options.auxiliaryError
      ? new Response('AUXILIARY_LIST_UNAVAILABLE', { status: 503 }) : json([session, { ...session, id: 'other' }]))
    if (url.endsWith('/active-run')) return Promise.resolve(json(null))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(json([]))
    if (url.includes('/sessions/other/runs?')) return Promise.resolve(json([]))
    if (url.endsWith('/sessions/other')) return Promise.resolve(json({ ...session, id: 'other', state: {},
      events: [event('other-canonical', 'Soul_Agent', 'OTHER_SESSION_BODY')] }))
    if (url.endsWith('/runs?limit=1')) {
      // The observer first receives exact Host terminal proof. These cases then
      // fault only the later postprocessing read, not an unknown active Run.
      if (done && provedTerminalTurn !== done.id) { provedTerminalTurn = done.id; return Promise.resolve(json([terminal(done)])) }
      return maybeDeferred('metadata', done, () => done?.id === 1 && options.metadataError
        ? new Response('RUN_METADATA_UNAVAILABLE', { status: 503 }) : json(done ? [terminal(done)] : []))
    }
    if (url.endsWith('/sessions/same')) return Promise.resolve(json({ ...session, state: {},
      events: turns.filter(item => item.complete).flatMap(item => item.journal.filter(event => !event.partial)) }))
    if (url.includes('/snapshot?')) {
      expect(done?.id).toBe(1)
      const query = new URL(url, 'http://fixture.invalid').searchParams
      const after = Number(query.get('after_seq')), through = query.get('through_seq')
      pages.push({ after, through })
      const end = Math.min(after + 2, done!.journal.length)
      return Promise.resolve(json({ run: terminal(done!), through_seq: done!.journal.length,
        next_after_seq: end < done!.journal.length ? end : null,
        events: done!.journal.slice(after, end).map((event, index) => ({ seq: after + index + 1, event })) }))
    }
    if (url === '/run_sse') {
      const id = turns.length + 1
      const journal: AgentEvent[] = options.failedJournal && id === 1 ? [
        event('owner-p1', 'Soul_Agent', 'OWNER_PARTIAL_ONE\n', true),
        event('child-final', 'Child', 'CHILD_SAVED_FINAL'),
        event('owner-p2', 'Soul_Agent', 'OWNER_PARTIAL_TWO\n', true),
        { id: 'rpc-error', author: 'Soul_Agent', invocation_id: 'turn-1', error_code: 'ACP_PROMPT_INTERRUPTED', error_message: 'RECORDED_RPC_FAILURE' },
      ] : [{ ...event(`canonical-${id}`, 'Soul_Agent', `BODY_ALREADY_RECEIVED_${id}`), invocation_id: `turn-${id}` }]
      const item: Turn = { id, complete: false, journal, finish: () => {} }; turns.push(item)
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(controller) {
        const push = (event: AgentEvent, index: number) => controller.enqueue(new TextEncoder().encode(
          `id: ${index + 1}\ndata: ${JSON.stringify(event)}\n\n`))
        if (options.failedJournal && id === 1) journal.slice(0, -1).forEach(push)
        item.finish = () => {
          item.complete = true
          if (options.failedJournal && id === 1) push(journal.at(-1)!, journal.length - 1)
          else journal.forEach(push)
          controller.close()
        }
        init?.signal?.addEventListener('abort', () => {
          try { controller.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ }
        }, { once: true })
      } }), { headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': `run-${id}` } }))
    }
    throw new Error('Unexpected mocked request ' + url)
  }))
  const pinia = createPinia(), app = createApp(ChatView), el = document.createElement('div')
  app.config.errorHandler = error => errors.push(String(error))
  app.use(pinia); document.body.append(el); app.mount(el); mounted.push({ app, el })
  // Real startup barrier: neither the initial history nor mounted Session list
  // may complete after the synthetic Send and hide a skipped post-send read.
  await vi.waitFor(() => expect(requests.some(row => row.url.endsWith('/runs?limit=1'))).toBe(true))
  await vi.waitFor(() => expect(el.querySelector('.session-item')?.textContent).toContain('same'))
  await vi.waitFor(() => expect(el.textContent).not.toContain('正在加载已保存的记录'))
  await nextTick()
  return { el, store: useSessionStore(pinia), errors, requests, pages,
    async send() {
      await vi.waitFor(() => expect(el.querySelector<HTMLTextAreaElement>('.chat-input')!.disabled).toBe(false))
      const input = el.querySelector<HTMLTextAreaElement>('.chat-input')!
      input.value = `synthetic request ${turns.length + 1}`; input.dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
      el.querySelector('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await vi.waitFor(() => expect(turns.length).toBeGreaterThan(0))
      return turns.at(-1)!
    },
    async finish(turn: Turn) {
      turn.finish()
      await vi.waitFor(() => expect(el.querySelector('[data-testid="btn-stop"]')).toBeNull())
    },
    get readPending() { return releaseRead !== undefined },
    release() { expect(releaseRead).toBeDefined(); releaseRead!() },
    executionPosts() { return requests.filter(row => row.method === 'POST') },
  }
}

it('startup control displays authoritative COMPLETED/functional FAIL once without an auxiliary error', async () => {
  const view = await fixture(); await view.finish(await view.send())
  await vi.waitFor(() => expect(view.el.querySelector('.run-recovery-status')?.textContent).toContain('SYNTHETIC_FUNCTIONAL_FAIL'))
  expect(count(view.el, 'BODY_ALREADY_RECEIVED_1')).toBe(1); expect(notice(view.el)).toBeNull()
  expect(view.errors).toEqual([]); expect(view.executionPosts()).toHaveLength(1)
})

it('continues authoritative Run reads after an auxiliary Session list 503 (review53 startup barrier)', async () => {
  const view = await fixture({ auxiliaryError: true }); await view.finish(await view.send())
  await vi.waitFor(() => expect(view.el.querySelector('.run-recovery-status')?.textContent).toContain('SYNTHETIC_FUNCTIONAL_FAIL'))
  expect(notice(view.el)).toContain('AUXILIARY_LIST_UNAVAILABLE')
  expect(count(view.el, 'BODY_ALREADY_RECEIVED_1')).toBe(1)
  expect(view.errors).toEqual([]); expect(view.executionPosts()).toHaveLength(1)
})

it('reports a Run metadata 503 while keeping the received body', async () => {
  const view = await fixture({ metadataError: true }); await view.finish(await view.send())
  await vi.waitFor(() => expect(notice(view.el)).toContain('RUN_METADATA_UNAVAILABLE'))
  expect(count(view.el, 'BODY_ALREADY_RECEIVED_1')).toBe(1); expect(view.errors).toEqual([])
  expect(view.executionPosts()).toHaveLength(1)
})

it('keeps both diagnostics when auxiliary and authoritative reads fail independently', async () => {
  const view = await fixture({ auxiliaryError: true, metadataError: true }); await view.finish(await view.send())
  await vi.waitFor(() => expect(notice(view.el)).toContain('RUN_METADATA_UNAVAILABLE'))
  expect(notice(view.el)).toContain('AUXILIARY_LIST_UNAVAILABLE')
  expect(count(view.el, 'BODY_ALREADY_RECEIVED_1')).toBe(1); expect(view.errors).toEqual([])
  expect(view.executionPosts()).toHaveLength(1)
})

it('still reconstructs every FAILED journal page and preserves Child/Owner after an auxiliary failure', async () => {
  const view = await fixture({ auxiliaryError: true, failedJournal: true }); await view.finish(await view.send())
  await vi.waitFor(() => expect(view.pages).toHaveLength(2))
  expect(view.pages).toEqual([{ after: 0, through: null }, { after: 2, through: '4' }])
  expect(count(view.el, 'OWNER_PARTIAL_ONE')).toBe(1); expect(count(view.el, 'OWNER_PARTIAL_TWO')).toBe(1)
  expect(count(view.el, 'CHILD_SAVED_FINAL')).toBe(1); expect(count(view.el, 'RECORDED_RPC_FAILURE')).toBe(1)
  expect(view.el.querySelector('.run-recovery-status')?.textContent).toContain('程序仍等待你的回答')
  expect(notice(view.el)).toContain('AUXILIARY_LIST_UNAVAILABLE')
  expect(view.errors).toEqual([]); expect(view.executionPosts()).toHaveLength(1)
})

it.each(['auxiliary', 'metadata'] as const)('cannot publish an old %s error after switching Session', async defer => {
  const view = await fixture({ auxiliaryError: true, metadataError: true, defer }); await view.finish(await view.send())
  await vi.waitFor(() => expect(view.readPending).toBe(true))
  view.store.selectSession('other'); await vi.waitFor(() => expect(view.el.textContent).toContain('OTHER_SESSION_BODY'))
  view.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(count(view.el, 'OTHER_SESSION_BODY')).toBe(1); expect(notice(view.el)).toBeNull()
  expect(view.el.textContent).not.toContain('BODY_ALREADY_RECEIVED_1')
  expect(view.errors).toEqual([]); expect(view.executionPosts()).toHaveLength(1)
})

it.each(['auxiliary', 'metadata'] as const)('cannot attach an old %s failure to a newer Send in the same Session', async defer => {
  const view = await fixture({ auxiliaryError: true, metadataError: true, defer }); await view.finish(await view.send())
  await vi.waitFor(() => expect(view.readPending).toBe(true))
  const next = await view.send(); expect(next.id).toBe(2); await view.finish(next)
  await vi.waitFor(() => expect(count(view.el, 'BODY_ALREADY_RECEIVED_2')).toBe(1))
  view.release(); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(count(view.el, 'BODY_ALREADY_RECEIVED_1')).toBe(1); expect(count(view.el, 'BODY_ALREADY_RECEIVED_2')).toBe(1)
  expect(notice(view.el)).toBeNull(); expect(view.errors).toEqual([])
  expect(view.executionPosts()).toHaveLength(2)
})
