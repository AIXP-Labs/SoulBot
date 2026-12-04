/** @vitest-environment jsdom */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, api } from './useApi'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('API response and header contract', () => {
  it('preserves caller headers while adding JSON content type for a body', async () => {
    const fetchMock = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers)
      expect(headers.get('Authorization')).toBe('Bearer test-token')
      expect(headers.get('Content-Type')).toBe('application/json')
      return Promise.resolve(new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }))
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(api('/resource', {
      method: 'POST',
      headers: { Authorization: 'Bearer test-token' },
      body: JSON.stringify({ value: 1 }),
    })).resolves.toEqual({ ok: true })
  })

  it('accepts successful empty responses without attempting JSON parsing', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(null, { status: 204 }))))

    await expect(api<void>('/resource', { method: 'DELETE' })).resolves.toBeUndefined()
  })

  it('forwards an AbortSignal to fetch', async () => {
    const controller = new AbortController()
    vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      expect(init?.signal).toBe(controller.signal)
      return Promise.resolve(jsonResponse({ ok: true }))
    }))

    await expect(api('/resource', { signal: controller.signal })).resolves.toEqual({ ok: true })
  })

  it('preserves structured API error status and code', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(JSON.stringify({
      detail: { code: 'SESSION_RUN_ACTIVE', status: 'RUNNING' },
    }), {
      status: 409,
      headers: { 'Content-Type': 'application/json' },
    }))))

    const error = await api('/resource').catch(value => value)

    expect(error).toBeInstanceOf(ApiError)
    if (!(error instanceof ApiError)) throw new Error('Expected ApiError')
    expect(error.status).toBe(409)
    expect(error.code).toBe('SESSION_RUN_ACTIVE')
  })
})

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}
