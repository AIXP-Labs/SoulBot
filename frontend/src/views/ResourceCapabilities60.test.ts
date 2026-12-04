/** @vitest-environment jsdom */
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import AgentSettingsView from './AgentSettingsView.vue'
import AIAPStoreView from './AIAPStoreView.vue'

const mounted: Array<{ app: ReturnType<typeof createApp>; el: HTMLElement }> = []
afterEach(() => { for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() }; vi.unstubAllGlobals() })
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const note = 'Single-file entry has no writable resource package layout.'
const info = (supported?: boolean) => ({ name: 'fixture', description: '', sub_agents: [],
  ...(supported === undefined ? {} : { capabilities: { resource_mutation: supported, resource_mutation_note: supported ? '' : note } }) })
const aisop = (path: string, group: string | null = null) => ({ path, group, name: path, version: '1', summary: '', protocol: 'AIAP', tools: [] })
const skill = (id: string) => ({ id, path: 'aisp/' + id, name: id, version: '1', summary: '', protocol: 'AISP', risk_level: 'low', when_to_use: [] })
const button = (el: HTMLElement, selector: string, text?: string) => [...el.querySelectorAll<HTMLButtonElement>(selector)].find(b => text === undefined || b.textContent?.trim().startsWith(text))!

async function settings(capabilities: Record<string, ReturnType<typeof info> | Promise<Response> | 'error'>, initial = 'single') {
  const requests: Array<{ url: string; method: string }> = []
  vi.stubGlobal('alert', vi.fn())
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'; requests.push({ url, method })
    if (url.startsWith('/apps/')) {
      const value = capabilities[decodeURIComponent(url.slice('/apps/'.length))]
      return value instanceof Promise ? value : Promise.resolve(value === 'error' ? json({ detail: 'RESOURCE_INFO_503' }, 503) : json(value))
    }
    if (method !== 'GET') return Promise.resolve(json({ status: 'ok' }))
    if (url.endsWith('/env')) return Promise.resolve(json({ content: '', exists: false, redacted_keys: [], supported: true, layout: 'directory' }))
    if (url.endsWith('/aisops')) return Promise.resolve(json([aisop('aiap/flat.aisop.json'), aisop('aiap/group/main.aisop.json', 'group')]))
    if (url === '/aisop-library') return Promise.resolve(json([aisop('aiap/library/main.aisop.json', 'library')]))
    if (url.endsWith('/aisps')) return Promise.resolve(json([skill('installed')]))
    if (url === '/aisp-library') return Promise.resolve(json([skill('available')]))
    throw new Error('Unexpected resource request ' + method + ' ' + url)
  }))
  const name = ref(initial), Root = defineComponent({ setup: () => () => h(AgentSettingsView, { name: name.value }) })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { render: () => null } }] })
  await router.push('/'); await router.isReady()
  const app = createApp(Root), el = document.createElement('div'); app.use(createPinia()); app.use(router)
  document.body.append(el); app.mount(el); mounted.push({ app, el })
  if (!(capabilities[initial] instanceof Promise)) await vi.waitFor(() => expect(el.querySelector('.settings-grid')).not.toBeNull())
  return { el, name, requests, writes: () => requests.filter(r => r.method !== 'GET') }
}

it.each(['add', 'delete-flat', 'delete-group', 'install', 'uninstall'])('blocks unsupported Settings %s in both control and handler', async action => {
  const v = await settings({ single: info(false) })
  expect(v.el.textContent).toContain(note)
  if (action === 'install' || action === 'uninstall') { button(v.el, '.tab', 'AISP Skills').click(); await nextTick() }
  const control = action === 'add' ? button(v.el, '.btn-text-add', 'Add')
    : action === 'install' ? button(v.el, '.btn-text-add', 'Install')
    : action === 'uninstall' ? button(v.el, '.btn-text-delete', 'Uninstall')
    : [...v.el.querySelectorAll<HTMLButtonElement>('.btn-text-delete')][action === 'delete-flat' ? 0 : 1]!
  expect(control.disabled).toBe(true); control.disabled = false; control.click(); await nextTick()
  v.el.querySelector<HTMLButtonElement>('.modal-actions .btn-danger')?.click(); await nextTick()
  expect(v.writes()).toEqual([])
})
it.each([true, undefined])('retains directory/legacy Settings resource writes (capability=%s)', async capability => {
  const v = await settings({ directory: info(capability) }, 'directory')
  button(v.el, '.btn-text-add', 'Add').click()
  await vi.waitFor(() => expect(v.writes().length).toBe(1))
  button(v.el, '.tab', 'AISP Skills').click(); await nextTick(); button(v.el, '.btn-text-add', 'Install').click()
  await vi.waitFor(() => expect(v.writes().length).toBe(2))
  expect(v.writes().map(r => r.url)).toEqual(['/agents/directory/aisops/add-from-library', '/agents/directory/aisps/add-from-library'])
})
it('keeps capability read failures distinct from old successful responses without fields', async () => {
  const v = await settings({ single: 'error' })
  expect(v.el.textContent).toContain('RESOURCE_INFO_503')
  expect(button(v.el, '.btn-text-add', 'Add').disabled).toBe(true)
  expect(v.writes()).toEqual([])
})
it('discards late capability for the previous Agent and reads fresh capability on return', async () => {
  let release!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { release = resolve })
  const caps: Parameters<typeof settings>[0] = { single: pending, directory: info(true) }
  const v = await settings(caps)
  v.name.value = 'directory'; await nextTick()
  await vi.waitFor(() => expect(button(v.el, '.btn-text-add', 'Add')?.disabled).toBe(false))
  release(json(info(false))); await nextTick(); await new Promise(resolve => setTimeout(resolve, 0))
  expect(v.el.textContent).not.toContain(note)
  caps.single = info(false); v.name.value = 'single'; await nextTick()
  await vi.waitFor(() => expect(v.el.textContent).toContain(note))
  expect(v.requests.filter(r => r.url === '/apps/single').length).toBe(2)
  expect(button(v.el, '.btn-text-add', 'Add').disabled).toBe(true); expect(v.writes()).toEqual([])
})

it.each(['aiap', 'aisp'] as const)('blocks single-file global %s installs while preserving public downloads and directory/legacy targets', async protocol => {
  const requests: Array<{ url: string; method: string; body?: Record<string, unknown> }> = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    requests.push({ url, method, ...(init?.body ? { body: JSON.parse(String(init.body)) } : {}) })
    if (method !== 'GET') return Promise.resolve(json({ status: 'ok' }))
    if (url === '/list-apps') return Promise.resolve(json(['single', 'directory', 'legacy']))
    if (url.startsWith('/apps/')) return Promise.resolve(json(info(url.endsWith('/single') ? false : url.endsWith('/legacy') ? undefined : true)))
    if (url === '/aiap-store/repos') return Promise.resolve(json(['owner/catalog']))
    if (url.startsWith('/aiap-store/programs?')) return Promise.resolve(json([{ id: 'pkg', name: 'pkg', version: '1', pattern: '', summary: '', tools: [], local_version: '', github_url: '#' }]))
    if (url.startsWith('/aisp-store/skills?')) return Promise.resolve(json([{ ...skill('pkg'), local_version: '', github_url: '#' }]))
    throw new Error('Unexpected global Store request ' + url)
  }))
  const app = createApp(AIAPStoreView), el = document.createElement('div'); document.body.append(el); app.mount(el); mounted.push({ app, el })
  await vi.waitFor(() => expect(el.querySelector('.btn-install')).not.toBeNull())
  if (protocol === 'aisp') { button(el, '.store-tab', 'AISP Skills').click(); await nextTick(); await vi.waitFor(() => expect(el.querySelector('.btn-install')).not.toBeNull()) }
  button(el, '.btn-install', 'Install').click(); await nextTick()
  const target = (name: string) => [...el.querySelectorAll<HTMLElement>('.dropdown-item')].find(b => b.textContent?.trim().startsWith(name))!
  await vi.waitFor(() => expect(target('single')).toBeDefined())
  await vi.waitFor(() => expect(target('single').textContent).toContain(note))
  expect(target('single').getAttribute('aria-disabled')).toBe('true')
  expect(target('single').textContent).toContain(note)
  target('single').dispatchEvent(new MouseEvent('click', { bubbles: true })); await nextTick()
  expect(requests.some(r => r.url.endsWith('/install'))).toBe(false)
  for (const name of ['directory', 'legacy']) {
    if (!el.querySelector('.agent-dropdown')) { button(el, '.btn-install', 'Install').click(); await nextTick() }
    target(name).click(); await vi.waitFor(() => expect(requests.some(r => r.url === '/' + protocol + '-store/install' && r.body?.agent_name === name)).toBe(true))
    // Completion flash belongs to the package; let it expire to choose another valid target.
    if (name === 'directory') await new Promise(resolve => setTimeout(resolve, 3100))
  }
  button(el, '.btn-download', 'Download').click()
  await vi.waitFor(() => expect(requests.some(r => r.url === '/' + protocol + '-store/download')).toBe(true))
})
