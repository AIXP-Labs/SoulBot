/** @vitest-environment jsdom */

import { createPinia, setActivePinia } from 'pinia'
import {
  createApp,
  defineComponent,
  h,
  nextTick,
  ref,
  type App,
  type Ref,
} from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import AgentSettingsView from './AgentSettingsView.vue'

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
}

interface MountedSettings {
  app: App
  container: HTMLDivElement
  name: Ref<string>
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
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

async function mountSettings(initialName: string): Promise<MountedSettings> {
  const name = ref(initialName)
  const Root = defineComponent({
    setup: () => () => h(AgentSettingsView, { name: name.value }),
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', name: 'agents', component: { template: '<div />' } }],
  })
  await router.push('/')
  await router.isReady()

  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(Root)
  app.use(createPinia())
  app.use(router)
  app.mount(container)
  return { app, container, name }
}

const mountedApps: MountedSettings[] = []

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

function ordinarySettingsResponse(url: string): Response {
  if (url.endsWith('/aisops') || url.endsWith('/aisps')) return jsonResponse([])
  if (url === '/aisop-library' || url === '/aisp-library') return jsonResponse([])
  throw new Error(`Unexpected request: ${url}`)
}

describe('Agent settings request ownership', () => {
  it('does not expose Agent A environment after the view switches to Agent B', async () => {
    const oldEnvironment = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/agents/agent_a/env') return oldEnvironment.promise
      if (url === '/agents/agent_b/env') {
        return Promise.resolve(jsonResponse({
          content: 'VISIBLE_VALUE=agent_b',
          exists: true,
          redacted_keys: [],
        }))
      }
      return Promise.resolve(ordinarySettingsResponse(url))
    }))
    const mounted = await mountSettings('agent_a')
    mountedApps.push(mounted)
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalledWith('/agents/agent_a/env', expect.anything())
    })

    mounted.name.value = 'agent_b'
    await nextTick()
    await vi.waitFor(() => {
      const editor = mounted.container.querySelector<HTMLTextAreaElement>('.env-editor')
      expect(editor?.value).toBe('VISIBLE_VALUE=agent_b')
    })
    oldEnvironment.resolve(jsonResponse({
      content: 'VISIBLE_VALUE=agent_a',
      exists: true,
      redacted_keys: [],
    }))

    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()
    const editor = mounted.container.querySelector<HTMLTextAreaElement>('.env-editor')
    expect(editor?.value).toBe('VISIBLE_VALUE=agent_b')
  })

  it('keeps save refresh and hot reload bound to the captured Agent', async () => {
    const save = deferred<Response>()
    const requests: Array<{ url: string; method: string }> = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      const method = init?.method ?? 'GET'
      requests.push({ url, method })
      if (url.endsWith('/env') && method === 'GET') {
        const agentName = url.includes('agent_a') ? 'agent_a' : 'agent_b'
        return Promise.resolve(jsonResponse({
          content: `VISIBLE_VALUE=${agentName}`,
          exists: true,
          redacted_keys: [],
        }))
      }
      if (url === '/agents/agent_a/env' && method === 'PUT') return save.promise
      if (url.endsWith('/reload') && method === 'POST') {
        return Promise.resolve(jsonResponse({
          name: url.includes('agent_a') ? 'agent_a' : 'agent_b',
          status: 'reloaded',
          model: 'test',
        }))
      }
      return Promise.resolve(ordinarySettingsResponse(url))
    }))
    const mounted = await mountSettings('agent_a')
    mountedApps.push(mounted)
    await vi.waitFor(() => {
      expect(mounted.container.querySelector<HTMLTextAreaElement>('.env-editor')?.value)
        .toBe('VISIBLE_VALUE=agent_a')
    })

    const toggle = mounted.container.querySelector<HTMLInputElement>('.hide-secrets-toggle input')!
    toggle.checked = false
    toggle.dispatchEvent(new Event('change', { bubbles: true }))
    await nextTick()
    const editor = mounted.container.querySelector<HTMLTextAreaElement>('.env-editor')!
    editor.value = 'VISIBLE_VALUE=agent_a_updated'
    editor.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    mounted.container.querySelector<HTMLButtonElement>('.env-actions .btn-primary')!.click()
    await vi.waitFor(() => {
      expect(requests).toContainEqual({ url: '/agents/agent_a/env', method: 'PUT' })
    })

    mounted.name.value = 'agent_b'
    await nextTick()
    await vi.waitFor(() => {
      expect(mounted.container.querySelector<HTMLTextAreaElement>('.env-editor')?.value)
        .toBe('VISIBLE_VALUE=agent_b')
    })
    save.resolve(jsonResponse({
      name: 'agent_a',
      status: 'saved',
      bytes: 29,
      note: '',
    }))

    await vi.waitFor(() => {
      expect(requests).toContainEqual({ url: '/agents/agent_a/reload', method: 'POST' })
    })
    expect(requests).not.toContainEqual({ url: '/agents/agent_b/reload', method: 'POST' })
  })
})
