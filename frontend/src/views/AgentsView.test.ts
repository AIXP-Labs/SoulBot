/** @vitest-environment jsdom */

import { createPinia, setActivePinia } from 'pinia'
import { createApp, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import AgentsView from './AgentsView.vue'

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function requestUrl(input: RequestInfo | URL): string {
  return typeof input === 'string' ? input : input.toString()
}

function memoryStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() {
      return values.size
    },
    clear() {
      values.clear()
    },
    getItem(key: string) {
      return values.get(key) ?? null
    },
    key(index: number) {
      return [...values.keys()][index] ?? null
    },
    removeItem(key: string) {
      values.delete(key)
    },
    setItem(key: string, value: string) {
      values.set(key, value)
    },
  }
}

const mountedApps: Array<{ app: App; container: HTMLDivElement }> = []

beforeEach(() => {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage(),
  })
  setActivePinia(createPinia())
})

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.unstubAllGlobals()
})

async function mountView() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'agents', component: { template: '<div />' } },
      { path: '/agents/:name/settings', name: 'agent-settings', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(AgentsView)
  app.use(createPinia())
  app.use(router)
  app.mount(container)
  const mounted = { app, container }
  mountedApps.push(mounted)
  await nextTick()
  return mounted
}

describe('Agents view reconciliation', () => {
  it('settles loading and keeps available Agents when one detail disappears', async () => {
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/list-apps') {
        return Promise.resolve(jsonResponse(['available_agent', 'vanished_agent']))
      }
      if (url === '/apps/available_agent') {
        return Promise.resolve(jsonResponse({
          name: 'available_agent',
          description: 'available',
          sub_agents: [],
        }))
      }
      if (url === '/apps/vanished_agent') {
        return Promise.resolve(jsonResponse({ detail: 'not found' }, 404))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()

    await vi.waitFor(() => {
      expect(mounted.container.querySelector('.loading')).toBeNull()
    })

    expect(mounted.container.textContent).toContain('available_agent')
    expect(mounted.container.textContent).toContain('1 Agent detail could not be loaded')
  })
})
