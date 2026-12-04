/** @vitest-environment jsdom */

import { createApp, nextTick, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import AIAPStoreView from './AIAPStoreView.vue'

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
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

function program(id: string) {
  return {
    id,
    name: id,
    version: '1.0.0',
    pattern: 'test',
    summary: `${id} summary`,
    tools: [],
    quality_grade: 'A',
    quality_score: 9,
    trust_level: 'verified',
    module_count: 1,
    github_url: '#',
    local_version: '',
  }
}

function skill(id: string) {
  return {
    id,
    name: id,
    version: '1.0.0',
    summary: `${id} summary`,
    protocol: 'aisp',
    risk_level: 'low',
    when_to_use: [],
    github_url: '#',
    local_version: '',
  }
}

function requestUrl(input: RequestInfo | URL): string {
  return typeof input === 'string' ? input : input.toString()
}

const mountedApps: Array<{ app: App; container: HTMLDivElement }> = []

afterEach(() => {
  for (const mounted of mountedApps.splice(0)) {
    mounted.app.unmount()
    mounted.container.remove()
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountView() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(AIAPStoreView)
  app.mount(container)
  const mounted = { app, container }
  mountedApps.push(mounted)
  await nextTick()
  return mounted
}

describe('AIAP Store repository ownership', () => {
  it('does not let repo A overwrite repo B when A resolves last', async () => {
    const repoA = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      if (url === '/aiap-store/repos') return Promise.resolve(jsonResponse(['owner/a', 'owner/b']))
      if (url === '/list-apps') return Promise.resolve(jsonResponse([]))
      if (url === '/aiap-store/programs?repo=owner%2Fa') return repoA.promise
      if (url === '/aiap-store/programs?repo=owner%2Fb') {
        return Promise.resolve(jsonResponse([program('repo_b_program')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledWith(
      '/aiap-store/programs?repo=owner%2Fa', expect.anything(),
    ))

    const repos = mounted.container.querySelectorAll<HTMLElement>('.repo-item')
    repos[1]!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('repo b program'))
    repoA.resolve(jsonResponse([program('repo_a_program')]))
    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()

    expect(mounted.container.textContent).toContain('repo b program')
    expect(mounted.container.textContent).not.toContain('repo a program')
  })

  it('loads the selected repository when switching back from AISP to AIAP', async () => {
    const requests: string[] = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = requestUrl(input)
      requests.push(url)
      if (url === '/aiap-store/repos') return Promise.resolve(jsonResponse(['owner/a', 'owner/b']))
      if (url === '/list-apps') return Promise.resolve(jsonResponse([]))
      if (url === '/aiap-store/programs?repo=owner%2Fa') {
        return Promise.resolve(jsonResponse([program('repo_a_program')]))
      }
      if (url === '/aiap-store/programs?repo=owner%2Fb') {
        return Promise.resolve(jsonResponse([program('repo_b_program')]))
      }
      if (url === '/aisp-store/skills?repo=owner%2Fa') {
        return Promise.resolve(jsonResponse([skill('repo_a_skill')]))
      }
      if (url === '/aisp-store/skills?repo=owner%2Fb') {
        return Promise.resolve(jsonResponse([skill('repo_b_skill')]))
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('repo a program'))

    const tabs = mounted.container.querySelectorAll<HTMLButtonElement>('.store-tab')
    tabs[1]!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('repo_a_skill'))
    const repos = mounted.container.querySelectorAll<HTMLElement>('.repo-item')
    repos[1]!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('repo_b_skill'))
    tabs[0]!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('repo b program'))

    expect(requests).toContain('/aiap-store/programs?repo=owner%2Fb')
    expect(mounted.container.textContent).not.toContain('repo a program')
  })

  it('keeps same-name download state scoped to its protocol and repository', async () => {
    const download = deferred<Response>()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input)
      if (url === '/aiap-store/repos') return Promise.resolve(jsonResponse(['owner/a', 'owner/b']))
      if (url === '/list-apps') return Promise.resolve(jsonResponse([]))
      if (url.startsWith('/aiap-store/programs?repo=')) {
        return Promise.resolve(jsonResponse([program('shared_program')]))
      }
      if (url === '/aiap-store/download' && init?.method === 'POST') {
        expect(JSON.parse(String(init.body))).toMatchObject({ repo: 'owner/a' })
        return download.promise
      }
      throw new Error(`Unexpected request: ${url}`)
    }))
    const mounted = await mountView()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('shared program'))

    mounted.container.querySelector<HTMLButtonElement>('.btn-download')!.click()
    await vi.waitFor(() => expect(mounted.container.textContent).toContain('Downloading...'))
    const repos = mounted.container.querySelectorAll<HTMLElement>('.repo-item')
    repos[1]!.click()
    await vi.waitFor(() => {
      const button = mounted.container.querySelector<HTMLButtonElement>('.btn-download')
      expect(button?.textContent).toContain('Download')
      expect(button?.textContent).not.toContain('Downloading')
    })

    download.resolve(jsonResponse({ status: 'downloaded' }))
    await new Promise(resolve => window.setTimeout(resolve, 20))
    await nextTick()
    expect(mounted.container.textContent).not.toContain('Done')
  })
})
