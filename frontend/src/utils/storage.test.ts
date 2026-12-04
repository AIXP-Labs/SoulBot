/** @vitest-environment node */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { getLocalStorage, removeLocalStorage, setLocalStorage } from './storage'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('safe local storage', () => {
  it('falls back when window is unavailable', () => {
    expect(getLocalStorage('key')).toBeNull()
    expect(() => setLocalStorage('key', 'value')).not.toThrow()
    expect(() => removeLocalStorage('key')).not.toThrow()
  })

  it('falls back when the browser denies storage access', () => {
    const deniedWindow = {}
    Object.defineProperty(deniedWindow, 'localStorage', {
      get() {
        throw new DOMException('denied', 'SecurityError')
      },
    })
    vi.stubGlobal('window', deniedWindow)

    expect(getLocalStorage('key')).toBeNull()
    expect(() => setLocalStorage('key', 'value')).not.toThrow()
  })

  it('reads, writes, and removes values when storage is available', () => {
    const values = new Map<string, string>()
    vi.stubGlobal('window', {
      localStorage: {
        getItem: (key: string) => values.get(key) ?? null,
        setItem: (key: string, value: string) => values.set(key, value),
        removeItem: (key: string) => values.delete(key),
      },
    })

    setLocalStorage('key', 'value')
    expect(getLocalStorage('key')).toBe('value')
    removeLocalStorage('key')
    expect(getLocalStorage('key')).toBeNull()
  })
})
