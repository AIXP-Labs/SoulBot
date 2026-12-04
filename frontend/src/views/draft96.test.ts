/** @vitest-environment jsdom */
import { createApp, h, KeepAlive, nextTick, ref, type App } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import AgentSettingsView from './AgentSettingsView.vue'

interface Pending { release(status?: number): void }
const mounted: { app: App; el: HTMLElement }[] = []
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const flush = async () => { await nextTick(); await new Promise(r => setTimeout(r, 0)); await nextTick() }
afterEach(async () => {
  for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() }
  await flush(); vi.unstubAllGlobals()
})

async function fixture(redact?: (content: string) => string) {
  const server = new Map([['A', 'MODE=OLD_A'], ['B', 'MODE=OLD_B']])
  const calls: { method: string; url: string; body: { content?: string } | null }[] = []
  const puts: Pending[] = [], reads: Pending[] = [], reloads: Pending[] = []
  let holdRead = false, holdReload = false
  const response = (name: string) => ({ supported: true, layout: 'directory',
    content: redact ? redact(server.get(name)!) : server.get(name), exists: true, redacted_keys: [] })
  vi.stubGlobal('fetch', vi.fn((input: string, init?: RequestInit) => {
    const url = String(input), method = init?.method ?? 'GET'
    const body = init?.body ? JSON.parse(String(init.body)) : null
    calls.push({ method, url, body })
    const env = /^\/agents\/([AB])\/env$/.exec(url)
    if (env && method === 'GET') {
      const captured = response(env[1]!)
      if (holdRead) {
        holdRead = false
        return new Promise<Response>(resolve => reads.push({ release: (status = 200) =>
          resolve(status === 200 ? json(captured) : new Response('read unavailable', { status })) }))
      }
      return Promise.resolve(json(captured))
    }
    if (env && method === 'PUT') return new Promise<Response>(resolve => puts.push({ release: (status = 200) => {
      if (status !== 200) { resolve(new Response('write unavailable', { status })); return }
      server.set(env[1]!, body.content)
      resolve(json({ status: 'saved', bytes: body.content.length, note: '' }))
    } }))
    if (/^\/apps\/[AB]$/.test(url)) return Promise.resolve(json({ capabilities: { resource_mutation: true } }))
    if (/^\/agents\/[AB]\/(?:aisops|aisps)$/.test(url) || ['/aisop-library', '/aisp-library'].includes(url)) return Promise.resolve(json([]))
    if (/^\/agents\/[AB]\/reload$/.test(url) && method === 'POST') {
      if (holdReload) {
        holdReload = false
        return new Promise<Response>(resolve => reloads.push({ release: (status = 200) =>
          resolve(status === 200 ? json({ model: 'fixture-model' }) : new Response('reload unavailable', { status })) }))
      }
      return Promise.resolve(json({ model: 'fixture-model' }))
    }
    throw new Error(`Unexpected closed-fixture request: ${method} ${url}`)
  }))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { render: () => h('div') } }] })
  await router.push('/'); await router.isReady()
  const name = ref('A'), shown = ref(true), el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(KeepAlive, null, { default: () => shown.value
    ? h(AgentSettingsView, { name: name.value }) : h('div', 'other page') }) })
  app.use(createPinia()); app.use(router); app.mount(el); mounted.push({ app, el })
  const editor = () => el.querySelector<HTMLTextAreaElement>('.env-editor')!
  const saveButton = () => el.querySelector<HTMLButtonElement>('.env-actions .btn-primary')!
  const status = () => el.querySelector('.env-status')?.textContent ?? ''
  await vi.waitFor(() => expect(editor()?.value).toBe('MODE=OLD_A'))
  async function enableEditing() {
    const checkbox = el.querySelector<HTMLInputElement>('.hide-secrets-toggle input')!
    if (checkbox.checked) checkbox.click()
    await nextTick(); expect(editor().disabled).toBe(false)
  }
  async function edit(value: string) {
    expect(editor().disabled).toBe(false)
    editor().value = value; editor().dispatchEvent(new Event('input', { bubbles: true })); await nextTick()
  }
  const beginSave = async () => {
    const count = puts.length; saveButton().click()
    await vi.waitFor(() => expect(puts).toHaveLength(count + 1)); await nextTick()
  }
  const finishSave = async () => {
    await vi.waitFor(() => expect(status()).toContain('Reloaded'))
    await vi.waitFor(() => expect(saveButton().textContent?.trim()).not.toBe('Saving...'))
  }
  return { name, shown, el, editor, saveButton, status, server, calls, puts, reads, reloads,
    enableEditing, edit, beginSave, finishSave,
    holdRead: () => { holdRead = true }, holdReload: () => { holdReload = true },
    unmount: () => { app.unmount(); el.remove(); mounted.splice(mounted.findIndex(row => row.app === app), 1) } }
}


const secret = 'API_KEY=synthetic96-only\nMODE=base'
const masks = [{submitted: secret, content: 'API_KEY=__SOULBOT_REDACTED_SECRET__\nMODE=base'}]
const redact = (value:string) => masks.find(row=>row.submitted===value)?.content ?? value

it('normal secret Save becomes clean and uses the actual canonical redacted content', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  f.puts[0]!.release(); await f.finishSave()
  const hiddenAfterSave = f.editor().disabled
  await f.enableEditing()
  const after = { value: f.editor().value, hiddenAfterSave, saveLabel: f.saveButton().textContent?.trim(), status: f.status(), server: Object.fromEntries(f.server), calls: f.calls }
  expect(after.value).toBe(masks[0]!.content); expect(hiddenAfterSave).toBe(true)
  expect(after.saveLabel).toBe('Saved'); expect(after.status).not.toContain('Current draft is not saved')
})

it('a genuinely newer secret draft remains dirty and is never automatically submitted', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  await f.edit(secret + '\nUNSAVED=yes'); f.puts[0]!.release(); await f.finishSave()
  const after = { value: f.editor().value, disabled: f.editor().disabled, saveLabel: f.saveButton().textContent?.trim(), status: f.status(), server: Object.fromEntries(f.server), calls: f.calls }
  expect(after.value).toBe(secret + '\nUNSAVED=yes'); expect(after.disabled).toBe(false)
  expect(after.saveLabel).toBe('Save'); expect(after.status).toContain('Current draft is not saved')
  expect(f.puts).toHaveLength(1); expect(after.server.A).toBe(secret)
})

it('undoing pending edits to the exact accepted secret draft must leave no unsaved changes', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  await f.edit(secret + '\nTEMP=discard'); await f.edit(secret)
  const beforeACK = f.editor().value
  f.puts[0]!.release(); await f.finishSave()
  const hiddenAfterSave = f.editor().disabled
  await f.enableEditing()
  const after = { value: f.editor().value, hiddenAfterSave, disabled: f.editor().disabled, saveDisabled: f.saveButton().disabled, saveLabel: f.saveButton().textContent?.trim(), status: f.status(), server: Object.fromEntries(f.server), calls: f.calls }
  expect(beforeACK).toBe(secret); expect(after.server.A).toBe(secret)
  expect(after.value).toBe(masks[0]!.content); expect(after.hiddenAfterSave).toBe(true); expect(f.puts).toHaveLength(1)
  expect(after.saveLabel).toBe('Saved')
})

it('undoing the same pending edits for public values is already clean', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit('MODE=plain_saved'); await f.beginSave()
  await f.edit('MODE=temporary'); await f.edit('MODE=plain_saved')
  f.puts[0]!.release(); await f.finishSave()
  const after = { value: f.editor().value, saveLabel: f.saveButton().textContent?.trim(), status: f.status(), server: Object.fromEntries(f.server), calls: f.calls }
  expect(after.value).toBe('MODE=plain_saved'); expect(after.saveLabel).toBe('Saved')
  expect(after.status).not.toContain('Current draft is not saved'); expect(f.puts).toHaveLength(1)
})

it('a different secret key with the same value is a genuinely different draft', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  const differentKey = secret.replace('API_KEY=', 'OTHER_KEY=')
  await f.edit(differentKey); f.puts[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe(differentKey); expect(f.editor().disabled).toBe(false)
  expect(f.saveButton().textContent?.trim()).toBe('Save'); expect(f.status()).toContain('not saved')
  expect(f.server.get('A')).toBe(secret); expect(f.puts).toHaveLength(1)
})

it('changing the secret value cannot be treated as the same masked submission', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  const differentValue = secret.replace('synthetic96-only', 'synthetic96-different')
  await f.edit(differentValue); f.puts[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe(differentValue); expect(f.status()).toContain('not saved')
  expect(f.server.get('A')).toBe(secret); expect(f.puts).toHaveLength(1)
})

it('new comments and whitespace are preserved rather than normalized for equality', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  const differentText = secret + '\n# keep this draft comment  \n'
  await f.edit(differentText); f.puts[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe(differentText); expect(f.status()).toContain('not saved')
  expect(f.puts).toHaveLength(1)
})

it('undo during the pending canonical GET also becomes clean when that GET commits', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); f.holdRead(); await f.beginSave()
  f.puts[0]!.release(); await vi.waitFor(() => expect(f.reads).toHaveLength(1))
  await f.edit(secret + '\nTEMP=discard'); await f.edit(secret)
  f.reads[0]!.release(); await f.finishSave(); expect(f.editor().disabled).toBe(true)
  await f.enableEditing(); expect(f.editor().value).toBe(masks[0]!.content)
  expect(f.saveButton().textContent?.trim()).toBe('Saved'); expect(f.status()).not.toContain('not saved')
  expect(f.puts).toHaveLength(1)
})

it('a real edit after undo but before the GET commits still owns the latest draft', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); f.holdRead(); await f.beginSave()
  f.puts[0]!.release(); await vi.waitFor(() => expect(f.reads).toHaveLength(1))
  await f.edit(secret + '\nTEMP=discard'); await f.edit(secret); await f.edit(secret + '\nLATEST=yes')
  f.reads[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe(secret + '\nLATEST=yes'); expect(f.status()).toContain('not saved')
  expect(f.server.get('A')).toBe(secret); expect(f.puts).toHaveLength(1)
})

it('identical bytes in a new ABA view do not authorize the old Save to clean its draft', async () => {
  const f = await fixture(redact); await f.enableEditing(); await f.edit(secret); await f.beginSave()
  f.name.value = 'B'; await vi.waitFor(() => expect(f.editor()?.value).toBe('MODE=OLD_B'))
  f.name.value = 'A'; await vi.waitFor(() => expect(f.editor()?.value).toBe('MODE=OLD_A'))
  await f.enableEditing(); await f.edit(secret); f.puts[0]!.release()
  await vi.waitFor(() => expect(f.calls.some(c => c.url === '/agents/A/reload')).toBe(true)); await flush()
  expect(f.editor().value).toBe(secret); expect(f.editor().disabled).toBe(false)
  expect(f.saveButton().textContent?.trim()).toBe('Save'); expect(f.status()).not.toContain('Reloaded')
  expect(f.puts).toHaveLength(1)
})
