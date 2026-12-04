/** @vitest-environment jsdom */
import { createPinia } from 'pinia'
import { createApp, h, KeepAlive, nextTick, ref, type App, type Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionList from './SessionList.vue'
import SessionsView from '@/views/SessionsView.vue'
import { useAgentStore } from '@/stores/agent'
import { useSessionStore } from '@/stores/session'
import type { Session } from '@/types'

const mounted: Array<{ app: App; element: HTMLElement }> = []
const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200 })
const session = (id: string): Session => ({ id, app_name: 'cli', user_id: 'default', agent_name: 'agent',
  last_agent: 'agent', title: id, created_at: 1, last_update_time: 1 })
const flush = async () => { await nextTick(); await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() }
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done }); return { promise, resolve } }
beforeEach(() => { window.localStorage.clear() })
afterEach(() => {
  for (const row of mounted.splice(0)) { row.app.unmount(); row.element.remove() }
  vi.unstubAllGlobals()
})

async function fixture(component: Component, delayed = false) {
  const reply = deferred<Response>(), urls: string[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input); urls.push(url)
    if (url === '/list-apps') return Promise.resolve(json(['agent']))
    if (url === '/cli-info') return Promise.resolve(json({ cli_name: 'cli' }))
    if (url.includes('&cursor=')) return delayed ? reply.promise : Promise.resolve(json({ items: [session('older')], next_cursor: null }))
    if (url.endsWith('?limit=100')) return Promise.resolve(json({ items: [session('first')], next_cursor: 'next' }))
    throw new Error(`Unexpected fixture route ${url}`)
  }))
  const pinia = createPinia(), agent = useAgentStore(pinia), store = useSessionStore(pinia)
  agent.selectAgent('agent')
  await store.loadSessions('agent')
  const visible = ref(true), element = document.createElement('div')
  document.body.append(element)
  const app = createApp({ render: () => h(KeepAlive, null, { default: () => visible.value ? h(component) : h('div', 'away') }) })
  app.use(pinia); app.mount(element); mounted.push({ app, element })
  await flush()
  const button = () => Array.from(element.querySelectorAll<HTMLButtonElement>('button')).find(item => item.textContent?.trim() === 'Load more')
  const click = () => {
    const event = new MouseEvent('click', { bubbles: true })
    Object.defineProperty(event, '_vts', { value: Date.now() + 1 })
    button()!.dispatchEvent(event)
  }
  return { element, store, urls, reply, button, click, visible }
}

describe.each([['chat sidebar', SessionList], ['Sessions page', SessionsView]] as const)('%s bounded session list', (_name, component) => {
  it('loads the next page only after its visible Load more button is used', async () => {
    const f = await fixture(component)
    expect(f.button()).toBeDefined()
    expect(f.urls.some(url => url.includes('&cursor='))).toBe(false)
    f.click()
    await vi.waitFor(() => expect(f.store.sessions.map(item => item.id)).toEqual(['first', 'older']))
    expect(f.urls.filter(url => url.includes('&cursor='))).toEqual(['/apps/agent/users/default/sessions?limit=100&cursor=next'])
    expect(f.button()).toBeUndefined()
  })

  it('retires a hidden caller lease without appending a late page', async () => {
    const f = await fixture(component, true)
    f.click()
    await vi.waitFor(() => expect(f.urls.some(url => url.includes('&cursor='))).toBe(true))
    f.visible.value = false
    await flush()
    f.reply.resolve(json({ items: [session('hidden')], next_cursor: null }))
    await flush()
    expect(f.store.sessions.map(item => item.id)).toEqual(['first'])
    expect(f.store.loadingMoreSessions).toBe(false)
  })
})
