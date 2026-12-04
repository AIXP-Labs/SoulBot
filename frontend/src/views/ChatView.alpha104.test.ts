/** @vitest-environment jsdom */

// alpha.104 (04 series doc 255 final_plan §4.1 H6 / doc 256 H6): Stop is "stop execution, resumable". After a successful cancel
// the bar says so, the button is disabled while the request is out, a failed cancel POST is reported instead of swallowed, the
// next message clears the notice, and a run the engine view reports as stopped reads 上次运行 已停止（可续跑）.
import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatView from './ChatView.vue'

const mountedApps: Array<{ app: ReturnType<typeof createApp>; container: HTMLDivElement }> = []

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function sseResponse(events: unknown[], headers: Record<string, string> = {}): Response {
  const body = events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream', ...headers } })
}

function memoryStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() { return values.size },
    clear() { values.clear() },
    getItem(key: string) { return values.get(key) ?? null },
    key(index: number) { return [...values.keys()][index] ?? null },
    removeItem(key: string) { values.delete(key) },
    setItem(key: string, value: string) { values.set(key, value) },
  }
}

class FakeEventSource {
  readonly url: string
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  constructor(url: string) { this.url = url }
  close() {}
}

beforeEach(() => {
  const storage = memoryStorage()
  storage.setItem('soulbot:lastAgent', 'Soul_Agent')
  storage.setItem('soulbot:lastSession', 'session-1')
  Object.defineProperty(window, 'localStorage', { configurable: true, value: storage })
  vi.stubGlobal('EventSource', FakeEventSource)
})

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.unstubAllGlobals()
})

const STOPPED_NOTICE = '已停止。再发消息时，如果上一场还能续跑，会先判断是接着做还是新任务；拿不准会先问你。'
const SESSION = { id: 'session-1', app_name: 'Soul_Agent', user_id: 'default', agent_name: 'Soul_Agent', last_agent: 'Soul_Agent', title: 't', created_at: 1, last_update_time: 2 }

/** the session's plain history plus whatever the case adds (checked first) */
function serve(extra: (url: string, init?: RequestInit) => Response | Promise<Response> | null) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const handled = extra(url, init)
    if (handled) return Promise.resolve(handled)
    if (url === '/list-apps') return Promise.resolve(jsonResponse(['Soul_Agent']))
    if (url === '/cli-info') return Promise.resolve(jsonResponse({ cli_name: 'claude_cli' }))
    if (url === '/apps/Soul_Agent/users/default/sessions') return Promise.resolve(jsonResponse([SESSION]))
    if (url.endsWith('/active-run')) return Promise.resolve(jsonResponse(null))
    if (url.endsWith('/runs?limit=1')) return Promise.resolve(jsonResponse([]))
    if (url === '/apps/Soul_Agent/users/default/sessions/session-1') return Promise.resolve(jsonResponse({ ...SESSION, state: {}, events: [] }))
    if (url.endsWith('/engine/runs?limit=20')) return Promise.resolve(jsonResponse([]))
    throw new Error(`Unexpected request: ${url}`)
  }))
}

/** a /run_sse body that stays open (and errors on abort, as the browser's does) */
function openRun(init: RequestInit | undefined): Response {
  return new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')), { once: true })
    },
  }), { status: 200, headers: { 'Content-Type': 'text/event-stream', 'X-SoulBot-Run-Id': 'run-1' } })
}

async function mountChat() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(ChatView)
  app.use(createPinia())
  app.mount(container)
  mountedApps.push({ app, container })
  await vi.waitFor(() => expect(container.querySelector('.chat-input')).not.toBeNull())
  return container
}

async function submit(container: HTMLElement, text: string) {
  await vi.waitFor(() => expect(container.querySelector<HTMLTextAreaElement>('.chat-input')!.disabled).toBe(false))
  const input = container.querySelector<HTMLTextAreaElement>('.chat-input')!
  input.value = text
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  container.querySelector<HTMLFormElement>('.chat-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
}

const stopButton = (container: HTMLElement) => container.querySelector<HTMLButtonElement>('[data-testid="btn-stop"]')
const notice = (container: HTMLElement) => container.querySelector('[data-testid="stopped-notice"]')?.textContent ?? null

describe('Stop in the chat bar (alpha.104)', () => {
  it('shows the stopped notice after a successful cancel, disables the button meanwhile, and clears it on the next message', async () => {
    let releaseCancel: ((response: Response) => void) | undefined
    let runs = 0
    serve((url, init) => {
      if (url === '/run_sse') {
        runs += 1
        return runs === 1 ? openRun(init) : sseResponse([{ author: 'Soul_Agent', partial: false, content: { parts: [{ text: 'second turn done' }] } }])
      }
      if (url.endsWith('/runs/run-1/cancel')) return new Promise<Response>(resolve => { releaseCancel = resolve })
      return null
    })
    const container = await mountChat()
    await submit(container, 'first')
    await vi.waitFor(() => expect(stopButton(container)).not.toBeNull())
    expect(stopButton(container)!.disabled).toBe(false)

    stopButton(container)!.click()
    await vi.waitFor(() => expect(releaseCancel).toBeDefined())   // the POST is out (with the run id from the response header)
    await nextTick()
    expect(stopButton(container)!.disabled).toBe(true)              // pressed again: nothing until the POST is answered
    stopButton(container)!.click()

    releaseCancel!(jsonResponse({ status: 'cancelled' }))
    await vi.waitFor(() => expect(notice(container)).toBe(STOPPED_NOTICE))
    expect(stopButton(container)).toBeNull()
    expect(container.querySelector('.run-stopped-status')?.textContent).toBe(STOPPED_NOTICE)
    const cancels = (fetch as ReturnType<typeof vi.fn>).mock.calls.filter(call => String(call[0]).endsWith('/runs/run-1/cancel'))
    expect(cancels).toHaveLength(1)
    expect((cancels[0]![1] as RequestInit).method).toBe('POST')

    await submit(container, 'second')
    await vi.waitFor(() => expect(container.textContent).toContain('second turn done'))
    await vi.waitFor(() => expect(container.querySelector('.status-idle')).not.toBeNull())   // the second turn ended: idle line, no notice
    expect(notice(container)).toBeNull()
    expect(runs).toBe(2)
  })

  it('reports a failed cancel POST instead of swallowing it', async () => {
    serve((url, init) => {
      if (url === '/run_sse') return openRun(init)
      if (url.endsWith('/runs/run-1/cancel')) return new Response('boom', { status: 500 })
      return null
    })
    const container = await mountChat()
    await submit(container, 'first')
    await vi.waitFor(() => expect(stopButton(container)).not.toBeNull())

    stopButton(container)!.click()
    await vi.waitFor(() => expect(notice(container)).toBe('Stop failed: Server error 500'))
    expect(stopButton(container)).toBeNull()
  })

  it('reads 上次运行 已停止（可续跑） when the engine view reports the run as stopped', async () => {
    const run = {
      cache_name: '39', trace_id: 't-39', session_id: 'session-1', engine_version: '7.0.0-alpha.104',
      run_state: 'RUNNING', status: 'running', functional_execution_status: 'UNVERIFIED', failure_code: null, terminal_reason: null,
      started_at: '2026-09-25T07:50:00.000Z', updated_at: '2026-09-25T08:00:00.000Z', user_language: 'zh',
      program: { name: 'yijing', entry_file: 'main.aisop.json' }, route: 'soulbot_yijing_aiap',
      current: { name: 'CastHexagram', visit: 1 }, gate: { state: 'CLEAR', question_id: null, node: null },
      counts: { catalog: 9, completed: 4, sub_nodes: 0, anomalies: 0, degraded: 0, failed: 0 },
      timing: { started_at: '2026-09-25T07:50:00.000Z', ended_at: '2026-09-25T08:00:00.000Z', wall_ms: 600_000, human_wait_ms: 0 },
      stopped: true,
      stop: { stop_id: 'stop-20260925T080000Z-1', state: 'OPEN', requested_at: '2026-09-25T08:00:00.000Z', question_id: null, gate_delivered: false },
    }
    serve((url) => {
      if (url.endsWith('/engine/runs?limit=20')) return jsonResponse([run])
      if (url.includes('/engine/runs/39/view')) {
        return jsonResponse({ etag: 'e1', unchanged: false, active: false, run, catalog: [], accounting: null, anomalies: [], call_stack: [], blocks: [], final_answer: null })
      }
      return null
    })
    const container = await mountChat()

    await vi.waitFor(() => expect(container.querySelector('.status-idle')?.textContent).toContain('上次运行 已停止（可续跑）'))
    expect(container.querySelector('.status-idle')?.textContent).not.toContain('RUNNING')
    expect(container.querySelector('[data-testid="engine-badge"]')?.classList.contains('stopped')).toBe(true)
  })

  it('words a CANCELLED host record as stopped and resumable', async () => {
    const cancelled = {
      run_id: 'run-0', session_app: 'Soul_Agent', session_user: 'default', session_id: 'session-1', invocation_id: 'turn-0', source_channel: 'web',
      owner_instance_id: 'runtime', status: 'CANCELLED', started_at: 1, ended_at: 2, last_seq: 2, terminal_seq: 2, canonical_event_id: null,
      finalized_at: 2, error_code: null, functional_status: null, functional_error_code: null,
    }
    serve((url) => {
      if (url.endsWith('/runs?limit=1')) return jsonResponse([cancelled])
      if (url.includes('/runs/run-0/events?after_seq=0')) return sseResponse([{ author: 'Soul_Agent', partial: false, content: { parts: [{ text: 'partial output' }] } }])
      return null
    })
    const container = await mountChat()

    await vi.waitFor(() => expect(container.querySelector('.run-recovery-status')?.textContent).toBe(
      'Run stopped (not cancelled). Your next message decides whether it continues that run or starts a new task; when unclear you will be asked first.',
    ))
  })
})
