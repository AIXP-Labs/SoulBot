/** @vitest-environment jsdom */

import { createApp, nextTick, type App } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'

import CreateAgentModal from './CreateAgentModal.vue'

function deferred<T>() {
  let resolve!: (value: T) => void
  let settled = false
  const promise = new Promise<T>(done => { resolve = value => { settled = true; done(value) } })
  return { promise, resolve, get settled() { return settled } }
}

function response(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}

interface Request {
  body: { name: string; template: string }
  gate: ReturnType<typeof deferred<Response>>
}
const mounted: { app: App; container: HTMLDivElement; requests: Request[] }[] = []

async function flush() {
  for (let i = 0; i < 12; i++) await Promise.resolve()
  await nextTick()
}

afterEach(async () => {
  for (const item of mounted.splice(0)) {
    // Intentionally red assertions can leave synthetic requests pending.
    for (const request of item.requests) {
      if (!request.gate.settled) request.gate.resolve(response({ name: request.body.name, status: 'created' }))
    }
    await flush()
    item.app.unmount()
    item.container.remove()
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

async function fixture() {
  localStorage.clear()
  const requests: Request[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/templates') return Promise.resolve(response([
      { name: 'basic', description: 'Basic fixture' },
      { name: 'alternate', description: 'Alternate fixture' },
    ]))
    expect(url).toBe('/agents/create')
    expect(init?.method).toBe('POST')
    const gate = deferred<Response>()
    requests.push({ body: JSON.parse(String(init?.body)), gate })
    return gate.promise
  }))
  const created = vi.fn()
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(CreateAgentModal, { onCreated: created })
  app.use(createPinia())
  app.mount(container)
  mounted.push({ app, container, requests })
  await vi.waitFor(() => expect(container.querySelectorAll('.template-option')).toHaveLength(2))
  const input = container.querySelector<HTMLInputElement>('.form-input')!
  const button = container.querySelector<HTMLButtonElement>('.btn-primary')!
  const edit = async (value: string) => {
    input.value = value
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
  }
  const enter = () => input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
  const selectAlternate = async () => {
    container.querySelector<HTMLInputElement>('input[type="radio"][value="alternate"]')!.click()
    await nextTick()
  }
  return { container, input, button, edit, enter, requests, created, selectAlternate }
}

describe('Create Agent admitted submission105', () => {
  it('submits one normal name/template and preserves an existing suffix', async () => {
    const f = await fixture()
    await f.edit('normal_Agent')
    f.button.click()
    await flush()
    expect(f.requests).toHaveLength(1)
    expect(f.requests[0]!.body).toEqual({ name: 'normal_Agent', template: 'basic' })
    expect(f.button.disabled).toBe(true)
    f.requests[0]!.gate.resolve(response({ name: 'normal_Agent', status: 'created' }))
    await vi.waitFor(() => expect(f.created).toHaveBeenCalledWith('normal_Agent'))
    expect(f.created).toHaveBeenCalledTimes(1)
    expect(f.button.disabled).toBe(false)
  })

  it.each([
    { value: '', error: 'Agent name is required' },
    { value: 'invalid-name', error: 'Name must start with a letter' },
  ])('rejects invalid input $value without a request', async ({ value, error }) => {
    const f = await fixture()
    await f.edit(value)
    f.enter()
    await flush()
    expect(f.requests).toHaveLength(0)
    expect(f.container.textContent).toContain(error)
    expect(f.created).not.toHaveBeenCalled()
    expect(f.button.textContent).not.toContain('Creating')
  })

  it.each(['success', 'rejection'] as const)('ignores repeated Enter while the admitted request awaits %s', async outcome => {
    const f = await fixture()
    await f.edit('single')
    // Two native key events in the same turn must still admit just one request.
    f.enter()
    f.enter()
    f.enter()
    await flush()
    expect(f.requests).toHaveLength(1)
    expect(f.input.disabled).toBe(false)
    expect(f.button.disabled).toBe(true)
    expect(f.button.textContent).toContain('Creating')
    expect(f.created).not.toHaveBeenCalled()
    f.requests[0]!.gate.resolve(outcome === 'success'
      ? response({ name: 'single_Agent', status: 'created' })
      : response({ detail: 'Agent already exists' }, 409))
    await vi.waitFor(() => expect(f.button.disabled).toBe(false))
    expect(f.requests).toHaveLength(1)
    if (outcome === 'success') expect(f.created).toHaveBeenCalledExactlyOnceWith('single_Agent')
    else {
      expect(f.created).not.toHaveBeenCalled()
      expect(f.container.textContent).toContain('409')
    }
  })

  it('allows a manual new submission after rejection without replaying either version', async () => {
    const f = await fixture()
    await f.edit('rejected')
    f.enter()
    await flush()
    expect(f.requests).toHaveLength(1)
    f.requests[0]!.gate.resolve(response({ detail: 'Agent already exists' }, 409))
    await vi.waitFor(() => expect(f.container.textContent).toContain('409'))
    expect(f.button.disabled).toBe(false)
    expect(f.created).not.toHaveBeenCalled()
    await f.edit('accepted')
    await f.selectAlternate()
    await flush()
    expect(f.requests).toHaveLength(1)
    f.enter()
    await flush()
    expect(f.requests).toHaveLength(2)
    expect(f.requests[1]!.body).toEqual({ name: 'accepted_Agent', template: 'alternate' })
    expect(f.container.textContent).not.toContain('409')
    f.requests[1]!.gate.resolve(response({ name: 'accepted_Agent', status: 'created' }))
    await vi.waitFor(() => expect(f.created).toHaveBeenCalledExactlyOnceWith('accepted_Agent'))
    expect(f.requests).toHaveLength(2)
  })

  it('emits the admitted identity when name and template are edited while it is pending', async () => {
    const f = await fixture()
    await f.edit('original')
    f.button.click()
    await flush()
    expect(f.requests[0]!.body).toEqual({ name: 'original_Agent', template: 'basic' })
    await f.edit('later')
    await f.selectAlternate()
    expect(f.input.value).toBe('later')
    expect(f.button.disabled).toBe(true)
    expect(f.requests).toHaveLength(1)
    f.requests[0]!.gate.resolve(response({ name: 'original_Agent', status: 'created' }))
    await vi.waitFor(() => expect(f.created).toHaveBeenCalledExactlyOnceWith('original_Agent'))
    expect(f.requests).toHaveLength(1)
    expect(f.input.value).toBe('later')
  })
})
