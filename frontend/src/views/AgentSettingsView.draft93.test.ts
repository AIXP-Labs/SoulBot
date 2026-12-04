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

it('normal Save without another edit preserves the submitted draft and marks it saved', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); await f.beginSave()
  f.puts[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe('MODE=SAVED_FIRST'); expect(f.saveButton().textContent?.trim()).toBe('Saved')
  expect(f.server.get('A')).toBe('MODE=SAVED_FIRST'); expect(f.status()).not.toContain('not saved')
})

it('a draft typed while Save is pending survives the accepted first draft reload', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); await f.beginSave()
  expect(f.saveButton().disabled).toBe(true); await f.edit('MODE=UNSAVED_SECOND')
  f.puts[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe('MODE=UNSAVED_SECOND'); expect(f.status()).toContain('Current draft is not saved')
  expect(f.saveButton().textContent?.trim()).toBe('Save'); expect(f.saveButton().disabled).toBe(false)
  expect(f.server.get('A')).toBe('MODE=SAVED_FIRST'); expect(f.puts).toHaveLength(1)
})

it('a late A Save response does not overwrite a new Agent B unsaved draft', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); await f.beginSave()
  f.name.value = 'B'; await vi.waitFor(() => expect(f.editor()?.value).toBe('MODE=OLD_B'))
  await f.enableEditing(); await f.edit('MODE=B_UNSAVED'); f.puts[0]!.release()
  await vi.waitFor(() => expect(f.calls.some(c => c.url === '/agents/A/reload')).toBe(true)); await flush()
  expect(f.editor().value).toBe('MODE=B_UNSAVED'); expect(f.saveButton().textContent?.trim()).toBe('Save')
  expect(f.server.get('B')).toBe('MODE=OLD_B'); expect(f.status()).not.toContain('Reloaded')
})

it('keeps the editor visible and preserves edits made during saved-version GET', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); f.holdRead(); await f.beginSave()
  f.puts[0]!.release(); await vi.waitFor(() => expect(f.reads).toHaveLength(1))
  await f.edit('MODE=EDITED_DURING_GET'); f.reads[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe('MODE=EDITED_DURING_GET'); expect(f.status()).toContain('not saved')
  expect(f.puts).toHaveLength(1); expect(f.server.get('A')).toBe('MODE=SAVED_FIRST')
})

it('preserves edits made after read-back while the original reload is pending', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); f.holdReload(); await f.beginSave()
  await f.edit('MODE=SECOND'); f.puts[0]!.release(); await vi.waitFor(() => expect(f.reloads).toHaveLength(1))
  await f.edit('MODE=THIRD'); f.reloads[0]!.release(); await f.finishSave()
  expect(f.editor().value).toBe('MODE=THIRD'); expect(f.status()).toContain('not saved'); expect(f.puts).toHaveLength(1)
})

it('failed PUT keeps the newer dirty draft and does not start read-back or reload', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); await f.beginSave()
  await f.edit('MODE=SECOND'); f.puts[0]!.release(503)
  await vi.waitFor(() => expect(f.status()).toContain('Save failed'))
  expect(f.editor().value).toBe('MODE=SECOND'); expect(f.saveButton().textContent?.trim()).toBe('Save')
  expect(f.server.get('A')).toBe('MODE=OLD_A'); expect(f.calls.filter(c => c.url.endsWith('/reload'))).toHaveLength(0)
  expect(f.calls.filter(c => c.method === 'GET' && c.url === '/agents/A/env')).toHaveLength(1)
})

it('failed read-back retains the ACK baseline, newer draft, and explicit warning', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); f.holdRead(); await f.beginSave()
  await f.edit('MODE=SECOND'); f.puts[0]!.release(); await vi.waitFor(() => expect(f.reads).toHaveLength(1))
  f.reads[0]!.release(503); await f.finishSave()
  expect(f.editor().value).toBe('MODE=SECOND'); expect(f.status()).toContain('Read-back failed')
  expect(f.status()).toContain('not saved'); expect(f.server.get('A')).toBe('MODE=SAVED_FIRST')
  f.el.querySelector<HTMLButtonElement>('.env-actions .btn-secondary')!.click(); await nextTick()
  expect(f.editor().value).toBe('MODE=SAVED_FIRST'); expect(f.saveButton().textContent?.trim()).toBe('Saved')
})

it('reload failure keeps the submitted baseline and newer unsaved draft distinct', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=SAVED_FIRST'); f.holdReload(); await f.beginSave()
  await f.edit('MODE=SECOND'); f.puts[0]!.release(); await vi.waitFor(() => expect(f.reloads).toHaveLength(1))
  f.reloads[0]!.release(503); await vi.waitFor(() => expect(f.status()).toContain('reload failed'))
  expect(f.editor().value).toBe('MODE=SECOND'); expect(f.status()).toContain('not saved')
  expect(f.server.get('A')).toBe('MODE=SAVED_FIRST'); expect(f.puts).toHaveLength(1)
})

it('only an explicit second Save submits the retained second draft', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=FIRST'); await f.beginSave()
  await f.edit('MODE=SECOND'); f.puts[0]!.release(); await f.finishSave(); expect(f.puts).toHaveLength(1)
  await f.beginSave(); f.puts[1]!.release(); await f.finishSave()
  expect(f.server.get('A')).toBe('MODE=SECOND'); expect(f.saveButton().textContent?.trim()).toBe('Saved')
  expect(f.calls.filter(c => c.method === 'PUT').map(c => c.body?.content)).toEqual(['MODE=FIRST', 'MODE=SECOND'])
})

it('a third draft is still dirty when edited during the explicit second Save', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=FIRST'); await f.beginSave()
  await f.edit('MODE=SECOND'); f.puts[0]!.release(); await f.finishSave()
  await f.beginSave(); await f.edit('MODE=THIRD'); f.puts[1]!.release(); await f.finishSave()
  expect(f.editor().value).toBe('MODE=THIRD'); expect(f.server.get('A')).toBe('MODE=SECOND')
  expect(f.status()).toContain('not saved'); expect(f.puts).toHaveLength(2)
})

it('normal successful Save reloads the canonical redacted value rather than keeping its submitted secret', async () => {
  const f = await fixture(value => value.startsWith('API_KEY=') ? 'API_KEY=FIXTURE_REDACTED' : value)
  await f.enableEditing(); await f.edit('API_KEY=synthetic-only'); await f.beginSave()
  f.puts[0]!.release(); await f.finishSave(); expect(f.editor().disabled).toBe(true)
  await f.enableEditing(); expect(f.editor().value).toBe('API_KEY=FIXTURE_REDACTED')
  expect(f.saveButton().textContent?.trim()).toBe('Saved')
})

it('a late old A operation cannot release a newer A Save after ABA navigation', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=OLD_OPERATION'); await f.beginSave()
  f.name.value = 'B'; await vi.waitFor(() => expect(f.editor()?.value).toBe('MODE=OLD_B'))
  f.name.value = 'A'; await vi.waitFor(() => expect(f.editor()?.value).toBe('MODE=OLD_A'))
  await f.enableEditing(); await f.edit('MODE=NEW_OPERATION'); await f.beginSave()
  f.puts[0]!.release(); await vi.waitFor(() => expect(f.calls.some(c => c.url === '/agents/A/reload')).toBe(true)); await flush()
  expect(f.saveButton().textContent?.trim()).toBe('Saving...'); expect(f.saveButton().disabled).toBe(true)
  await f.edit('MODE=LATER_DRAFT'); f.puts[1]!.release(); await f.finishSave()
  expect(f.editor().value).toBe('MODE=LATER_DRAFT'); expect(f.server.get('A')).toBe('MODE=NEW_OPERATION')
})

it('deactivated Save continuation cannot overwrite an edited reactivated view', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=FIRST'); f.holdReload(); await f.beginSave()
  f.shown.value = false; await flush(); f.puts[0]!.release(); await vi.waitFor(() => expect(f.reloads).toHaveLength(1))
  f.shown.value = true; await vi.waitFor(() => expect(f.editor()?.value).toBe('MODE=FIRST'))
  await f.enableEditing(); await f.edit('MODE=REENTERED_DRAFT'); f.reloads[0]!.release(); await flush()
  expect(f.editor().value).toBe('MODE=REENTERED_DRAFT'); expect(f.status()).not.toContain('Reloaded')
  expect(f.saveButton().textContent?.trim()).toBe('Save')
})

it('unmount leaves an accepted first Save scoped to A and never resubmits a newer draft', async () => {
  const f = await fixture(); await f.enableEditing(); await f.edit('MODE=FIRST'); await f.beginSave()
  await f.edit('MODE=SECOND'); f.unmount(); f.puts[0]!.release()
  await vi.waitFor(() => expect(f.calls.some(c => c.url === '/agents/A/reload')).toBe(true)); await flush()
  expect(f.server.get('A')).toBe('MODE=FIRST'); expect(f.puts).toHaveLength(1)
  expect(document.querySelector('.env-editor')).toBeNull()
})
