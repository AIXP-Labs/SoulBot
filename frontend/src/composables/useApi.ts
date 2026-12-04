// Centralized API helper for SoulBot backend (FastAPI + Uvicorn)

const API_BASE = ''  // Same origin — proxied in dev, same server in production

export class ApiError extends Error {
  readonly status: number
  readonly code: string | null
  readonly detail: unknown

  constructor(status: number, responseText: string) {
    const limited = responseText.trim().slice(0, 2048)
    let detail: unknown = null
    let code: string | null = null
    if (limited) {
      try {
        const payload = JSON.parse(limited) as { detail?: unknown }
        detail = payload.detail ?? payload
        if (detail && typeof detail === 'object' && 'code' in detail) {
          const value = (detail as { code?: unknown }).code
          if (typeof value === 'string') code = value
        }
      } catch {
        detail = limited
      }
    }
    super(`API error ${status}${limited ? `: ${limited}` : ''}`)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
  }
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers)
  if (options?.body != null && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  })
  const text = await resp.text()
  if (!resp.ok) {
    throw new ApiError(resp.status, text)
  }
  if (resp.status === 204 || resp.status === 205 || !text.trim()) {
    return undefined as T
  }
  try {
    return JSON.parse(text) as T
  } catch {
    throw new Error(`API error ${resp.status}: response is not valid JSON`)
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === 'AbortError'
}

export function apiPost<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function apiDelete<T = { status: string }>(path: string): Promise<T> {
  return api<T>(path, { method: 'DELETE' })
}

export function apiPut<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function sseUrl(path: string): string {
  return `${API_BASE}${path}`
}
