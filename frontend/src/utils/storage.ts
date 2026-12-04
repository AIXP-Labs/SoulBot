function localStorageOrNull(): Storage | null {
  if (typeof window === 'undefined') return null
  try {
    return window.localStorage ?? null
  } catch {
    return null
  }
}

export function getLocalStorage(key: string): string | null {
  try {
    return localStorageOrNull()?.getItem(key) ?? null
  } catch {
    return null
  }
}

export function setLocalStorage(key: string, value: string): void {
  try {
    localStorageOrNull()?.setItem(key, value)
  } catch {
    // Persistence is optional when browser storage is unavailable.
  }
}

export function removeLocalStorage(key: string): void {
  try {
    localStorageOrNull()?.removeItem(key)
  } catch {
    // Persistence is optional when browser storage is unavailable.
  }
}
