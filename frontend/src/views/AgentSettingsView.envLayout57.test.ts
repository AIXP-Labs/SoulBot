/** @vitest-environment jsdom */
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import AgentSettingsView from './AgentSettingsView.vue'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
afterEach(() => {
  for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }
  vi.unstubAllGlobals()
})
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const unsupported = { content: '', exists: false, redacted_keys: [], supported: false,
  layout: 'single_file', note: 'Single-file Agent has no independent .env directory.' }
type Environment = { content: string; exists: boolean; redacted_keys: string[];
  supported?: boolean; layout?: string; note?: string }

async function fixture(environments: Record<string, Environment | Promise<Response>>, initial = 'single') {
  const values = new Map<string, string>()
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  } })
  const requests: Array<{ url: string; method: string }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    const name = /^\/agents\/([^/]+)\//.exec(url)?.[1]
    if (url.endsWith('/env') && method === 'GET') {
      const value = environments[name!]
      return value instanceof Promise ? value : Promise.resolve(json(value))
    }
    if (url.endsWith('/env') && method === 'PUT') {
      const value = environments[name!] as Environment
      if (value.supported === false) return Promise.resolve(json({ detail: { code: 'AGENT_ENV_UNSUPPORTED_LAYOUT' } }, 400))
      const content = (JSON.parse(String(init?.body)) as { content: string }).content
      environments[name!] = { ...value, content, exists: true }
      return Promise.resolve(json({ status: 'saved', bytes: content.length, note: '' }))
    }
    if (url.endsWith('/reload')) return Promise.resolve(json({ name, status: 'reloaded', model: 'synthetic' }))
    if (url.endsWith('/aisops') || url.endsWith('/aisps') || url === '/aisop-library' || url === '/aisp-library') return Promise.resolve(json([]))
    throw new Error('Unexpected settings request ' + url)
  }))
  const name = ref(initial)
  const Root = defineComponent({ setup: () => () => h(AgentSettingsView, { name: name.value }) })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { render: () => null } }] })
  await router.push('/'); await router.isReady()
  const app = createApp(Root), el = document.createElement('div')
  app.use(createPinia()); app.use(router); document.body.append(el); app.mount(el); mounted.push({ app, el })
  return { el, name, requests }
}
const editor = (el: HTMLElement) => el.querySelector<HTMLTextAreaElement>('.env-editor')!
const toggle = (el: HTMLElement) => el.querySelector<HTMLInputElement>('.hide-secrets-toggle input')!
const save = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('.env-actions .btn-primary')!
async function edit(el: HTMLElement, content = 'VISIBLE_VALUE=changed') {
  toggle(el).checked = false; toggle(el).dispatchEvent(new Event('change', { bubbles: true })); await nextTick()
  editor(el).value = content; editor(el).dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
}

it('explains a single-file Agent without promising to create an independent .env', async () => {
  const view = await fixture({ single: unsupported })
  await vi.waitFor(() => expect(editor(view.el)).not.toBeNull())
  expect(toggle(view.el).disabled).toBe(true)
  expect(editor(view.el).disabled).toBe(true); expect(save(view.el).disabled).toBe(true)
  expect(view.el.textContent).toContain(unsupported.note)
  expect(view.el.textContent).not.toContain('will be created on save')
  expect(view.el.textContent).not.toContain('uncheck to')
  expect(view.requests.every(row => row.method === 'GET')).toBe(true)
})

it('does not send an unsupported env write even if a stale enabled control is activated', async () => {
  const view = await fixture({ single: unsupported })
  await vi.waitFor(() => expect(editor(view.el)).not.toBeNull())
  await edit(view.el)
  save(view.el).disabled = false; save(view.el).click(); await nextTick()
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(view.requests.some(row => row.method === 'PUT')).toBe(false)
  expect(view.requests.some(row => row.url.endsWith('/reload'))).toBe(false)
})

it.each([true, undefined])('keeps directory/legacy service env editing and captured reload compatible (supported=%s)', async supported => {
  const value: Environment = { content: '', exists: false, redacted_keys: [],
    ...(supported === undefined ? {} : { supported, layout: 'directory' }) }
  const view = await fixture({ directory: value }, 'directory')
  await vi.waitFor(() => expect(editor(view.el)).not.toBeNull())
  expect(toggle(view.el).disabled).toBe(false)
  await edit(view.el)
  expect(editor(view.el).disabled).toBe(false); expect(save(view.el).disabled).toBe(false)
  save(view.el).click()
  await vi.waitFor(() => expect(view.el.textContent).toContain('Reloaded — model: synthetic'))
  expect(view.requests.filter(row => row.method === 'PUT')).toEqual([{ url: '/agents/directory/env', method: 'PUT' }])
  expect(view.requests.filter(row => row.method === 'POST')).toEqual([{ url: '/agents/directory/reload', method: 'POST' }])
})

it('ignores a late single-file capability after switching to an editable directory Agent', async () => {
  let release!: (response: Response) => void
  const pending = new Promise<Response>(resolve => { release = resolve })
  const view = await fixture({ single: pending, directory: { content: 'VISIBLE_VALUE=directory', exists: true,
    redacted_keys: [], supported: true, layout: 'directory' } })
  await vi.waitFor(() => expect(view.requests.some(row => row.url === '/agents/single/env')).toBe(true))
  view.name.value = 'directory'; await nextTick()
  await vi.waitFor(() => expect(editor(view.el)?.value).toBe('VISIBLE_VALUE=directory'))
  release(json(unsupported)); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(toggle(view.el).disabled).toBe(false)
  await edit(view.el); expect(editor(view.el).disabled).toBe(false)
  expect(view.el.textContent).not.toContain(unsupported.note)
})

it('clears an editable Agent draft and capability when switching to a single-file Agent', async () => {
  const view = await fixture({ directory: { content: 'VISIBLE_VALUE=directory', exists: true, redacted_keys: [],
    supported: true, layout: 'directory' }, single: unsupported }, 'directory')
  await vi.waitFor(() => expect(editor(view.el)?.value).toBe('VISIBLE_VALUE=directory'))
  await edit(view.el, 'UNSAVED_DIRECTORY_DRAFT=value')
  view.name.value = 'single'; await nextTick()
  await vi.waitFor(() => expect(view.el.textContent).toContain(unsupported.note))
  expect(editor(view.el).value).toBe(''); expect(editor(view.el).disabled).toBe(true)
  expect(save(view.el).disabled).toBe(true)
  expect(view.requests.some(row => row.method === 'PUT')).toBe(false)
})
