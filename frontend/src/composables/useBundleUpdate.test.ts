/** @vitest-environment jsdom */

import { describe, expect, it } from 'vitest'

import { currentBundle, servedBundle } from './useBundleUpdate'

describe('bundle update check', () => {
  it('reads the running bundle from the page script tag', () => {
    const doc = document.implementation.createHTMLDocument('x')
    expect(currentBundle(doc)).toBeNull()
    const s = doc.createElement('script')
    s.setAttribute('src', '/dev-ui/assets/index-D982c2rN.js')
    doc.head.appendChild(s)
    expect(currentBundle(doc)).toBe('assets/index-D982c2rN.js')
  })

  it('reads the served bundle from a no-store fetch of the page and never throws', async () => {
    const html = '<!doctype html><html><head><script type="module" crossorigin src="/dev-ui/assets/index-BbDMaKIO.js"></script></head></html>'
    const ok = (async () => ({ ok: true, text: async () => html })) as unknown as typeof fetch
    expect(await servedBundle(ok, '/dev-ui/')).toBe('assets/index-BbDMaKIO.js')
    const failing = (async () => { throw new Error('offline') }) as unknown as typeof fetch
    expect(await servedBundle(failing, '/dev-ui/')).toBeNull()
    const notOk = (async () => ({ ok: false, text: async () => '' })) as unknown as typeof fetch
    expect(await servedBundle(notOk, '/dev-ui/')).toBeNull()
  })
})
