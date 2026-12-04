/** @vitest-environment jsdom */

import { createApp, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import AIAPStoreView from './AIAPStoreView.vue'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

function response(value: unknown, status = 200) {
  const text = JSON.stringify(value)
  const response = new Response(text, { status, headers: { 'Content-Type': 'application/json' } })
  // Synthetic fetch bodies do not depend on the Node/Undici event-loop scheduler.
  Object.defineProperty(response, 'text', { value: async () => text })
  return response
}

function clickRenderedButton(button: HTMLButtonElement) {
  if (button.disabled) return
  // Vue ignores a bubbling listener when event._vts <= its attachment time.
  // A cached parent can be older than the newly rendered row's click.stop.
  // Make this synthetic click occur after that render, without waiting/retrying.
  const event = new MouseEvent('click', { bubbles: true, cancelable: true })
  Object.defineProperty(event, '_vts', { value: Date.now() + 1 })
  button.dispatchEvent(event)
}

const operations = [
  { name: 'AIAP download', protocol: 'aiap', kind: 'download', id: 'fixture_aiap', other: 'other_aiap' },
  { name: 'AIAP install', protocol: 'aiap', kind: 'install', id: 'fixture_aiap', other: 'other_aiap' },
  { name: 'AISP download', protocol: 'aisp', kind: 'download', id: 'fixture_aisp', other: 'other_aisp' },
  { name: 'AISP install', protocol: 'aisp', kind: 'install', id: 'fixture_aisp', other: 'other_aisp' },
] as const
type Operation = typeof operations[number]
type Timing = 'active' | 'inactive' | 'returned'
const mounted: { app: App; container: HTMLDivElement }[] = []

afterEach(() => {
  for (const item of mounted.splice(0)) {
    item.app.unmount()
    item.container.remove()
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function flush() {
  for (let i = 0; i < 12; i++) await Promise.resolve()
  await nextTick()
}

async function fixture(op: Operation) {
  const active = ref(true)
  const posts: { url: string; body: Record<string, string>; gate: ReturnType<typeof deferred<Response>> }[] = []
  const gets: string[] = []
  vi.stubGlobal('alert', vi.fn())
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (init?.method === 'POST') {
      const gate = deferred<Response>()
      posts.push({ url, body: JSON.parse(String(init.body)), gate })
      return gate.promise
    }
    gets.push(url)
    if (url === '/aiap-store/repos') return Promise.resolve(response(['audit/repo']))
    if (url === '/list-apps') return Promise.resolve(response(['agent-a']))
    if (url === '/apps/agent-a') return Promise.resolve(response({ capabilities: { resource_mutation: true } }))
    if (url.startsWith('/aiap-store/programs?')) {
      return Promise.resolve(response(['fixture_aiap', 'other_aiap'].map(id => ({
        id, name: id, version: '1.0.0', pattern: '', summary: '', tools: [], quality_grade: '',
        trust_level: '', module_count: 1, github_url: `#${id}`, local_version: '',
      }))))
    }
    if (url.startsWith('/aisp-store/skills?')) {
      return Promise.resolve(response(['fixture_aisp', 'other_aisp'].map(id => ({
        id, name: id, version: '1.0.0', summary: '', protocol: 'aisp', risk_level: '',
        when_to_use: [], github_url: `#${id}`, local_version: '',
      }))))
    }
    throw new Error(`Unexpected synthetic GET: ${url}`)
  }))
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp({ render: () => h(KeepAlive, null, {
    default: () => active.value ? h(AIAPStoreView) : h('div', 'other page'),
  }) })
  app.mount(container)
  mounted.push({ app, container })
  const row = (id: string = op.id) => {
    const anchor = container.querySelector<HTMLAnchorElement>(`a[href="#${id}"]`)
    expect(anchor).not.toBeNull()
    return anchor!.closest('tr')!
  }
  const waitReady = async () => {
    await vi.waitFor(() => {
      expect(container.querySelector(`a[href="#${op.id}"]`)).not.toBeNull()
    })
    await flush()
  }
  await vi.waitFor(() => expect(container.querySelector('a[href="#fixture_aiap"]')).not.toBeNull())
  if (op.protocol === 'aisp') {
    container.querySelectorAll<HTMLButtonElement>('.store-tab')[1]!.click()
  }
  await waitReady()
  const click = async (id: string = op.id) => {
    if (op.kind === 'download') row(id).querySelector<HTMLButtonElement>('.btn-download')!.click()
    else {
      clickRenderedButton(row(id).querySelector<HTMLButtonElement>('.btn-install')!)
      await nextTick()
      const target = row(id).querySelector<HTMLButtonElement>('.dropdown-item')!
      expect(target.disabled).toBe(false)
      target.click()
    }
    await flush()
  }
  const pending = (id: string = op.id) => row(id).textContent!.includes(op.kind === 'download' ? 'Downloading...' : 'Installing...')
  const pendingButton = (id: string = op.id) => row(id).querySelector<HTMLButtonElement>(op.kind === 'download' ? '.btn-download' : '.btn-install')!
  const leave = async () => { active.value = false; await nextTick() }
  const back = async () => { active.value = true; await nextTick(); await waitReady() }
  return { posts, gets, click, row, pending, pendingButton, leave, back }
}

describe.each(operations)('$name completed-operation ownership102', op => {
  for (const timing of ['active', 'inactive', 'returned'] as Timing[]) {
    for (const outcome of ['success', 'failure'] as const) {
      it(`${timing} ${outcome} releases only the settled operation without replaying POST`, async () => {
        const f = await fixture(op)
        await f.click()
        expect(f.posts).toHaveLength(1)
        expect(f.posts[0]!.url).toBe(`/${op.protocol}-store/${op.kind}`)
        expect(f.posts[0]!.body).toMatchObject({ repo: 'audit/repo' })
        expect(f.pending()).toBe(true)
        expect(f.pendingButton().disabled).toBe(true)
        if (timing !== 'active') {
          await f.leave()
          expect(f.posts).toHaveLength(1)
        }
        if (timing === 'returned') {
          await f.back()
          // Returning never forgets an operation whose response is still pending.
          expect(f.pending()).toBe(true)
          f.pendingButton().click()
          await flush()
          expect(f.posts).toHaveLength(1)
        }
        const getsBeforeSettle = f.gets.length
        f.posts[0]!.gate.resolve(outcome === 'success' ? response({ status: 'ok' }) : response({ detail: 'fixture failure' }, 502))
        await flush()
        if (timing === 'inactive') {
          // Hidden completion does not render a notice or refresh a hidden catalog.
          expect(alert).not.toHaveBeenCalled()
          expect(f.gets).toHaveLength(getsBeforeSettle)
          await f.back()
        }
        await vi.waitFor(() => expect(f.pending()).toBe(false))
        expect(f.posts).toHaveLength(1)
        if (outcome === 'failure' && timing !== 'inactive') expect(alert).toHaveBeenCalledTimes(1)
        if (outcome === 'success') expect(alert).not.toHaveBeenCalled()
      })
    }
  }

  it('keeps real in-flight duplicate protection and another package pending across KeepAlive return', async () => {
    const f = await fixture(op)
    await f.click()
    await f.leave()
    await f.back()
    expect(f.pending()).toBe(true)
    f.pendingButton().click()
    await flush()
    expect(f.posts).toHaveLength(1)
    await f.click(op.other)
    expect(f.posts).toHaveLength(2)
    expect(f.pending(op.other)).toBe(true)
    f.posts[0]!.gate.resolve(response({ status: 'ok' }))
    await vi.waitFor(() => expect(f.pending()).toBe(false))
    expect(f.pending(op.other)).toBe(true)
    expect(f.pendingButton(op.other).disabled).toBe(true)
    f.posts[1]!.gate.resolve(response({ status: 'ok' }))
    await vi.waitFor(() => expect(f.pending(op.other)).toBe(false))
    expect(f.posts).toHaveLength(2)
  })
})


describe('same-millisecond listener attachment156', () => {
  it.each(operations.filter(op => op.kind === 'install'))('$name keeps the row stop handler when a cached parent is older', async op => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(1_600_000_000_000)
    const f = await fixture(op)
    await f.click()
    expect(f.posts).toHaveLength(1)
    clock.mockReturnValue(1_600_000_000_001)
    await f.leave()
    await f.back()
    expect(f.pending()).toBe(true)
    f.pendingButton().click()
    await flush()
    expect(f.posts).toHaveLength(1)
    await f.click(op.other)
    expect(f.posts).toHaveLength(2)
    expect(f.pending(op.other)).toBe(true)
  })
})
