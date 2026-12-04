// Bundle-update check (04 series doc 49): the Dev UI is served from disk, so a rebuilt static bundle is live for the
// next page load but an open tab keeps running the old code — every rendering change so far was first reported as
// "not rendered" for that reason. The chat view compares the bundle it runs with the one the server serves now and
// offers a reload instead of silently drifting.
import { onBeforeUnmount, onMounted, ref } from 'vue'

const BUNDLE_RE = /assets\/index-[A-Za-z0-9_-]+\.js/

/** The index bundle this page runs (from its own script tag), or null when it cannot be determined. */
export function currentBundle(doc: Document = document): string | null {
  for (const script of Array.from(doc.querySelectorAll<HTMLScriptElement>('script[src]'))) {
    const m = BUNDLE_RE.exec(script.getAttribute('src') ?? '')
    if (m) return m[0]
  }
  return null
}

/** The index bundle the server serves now (a no-store fetch of this page), or null on any failure. */
export async function servedBundle(fetchImpl: typeof fetch = fetch, path: string = location.pathname): Promise<string | null> {
  try {
    const separator = path.includes('?') ? '&' : '?'
    const response = await fetchImpl(`${path}${separator}bundle-check=${Date.now()}`, { cache: 'no-store' })
    if (!response.ok) return null
    const m = BUNDLE_RE.exec(await response.text())
    return m ? m[0] : null
  } catch {
    return null
  }
}

export function useBundleUpdate(intervalMs = 5 * 60 * 1000) {
  const outdated = ref(false)
  const served = ref<string | null>(null)
  let timer: ReturnType<typeof setInterval> | null = null

  async function check() {
    const running = currentBundle()
    if (!running) return
    const now = await servedBundle()
    served.value = now
    if (now && now !== running) outdated.value = true
  }

  function reload() {
    location.reload()
  }

  onMounted(() => {
    void check()
    timer = setInterval(() => void check(), intervalMs)
  })
  onBeforeUnmount(() => {
    if (timer) clearInterval(timer)
  })

  return { outdated, served, check, reload }
}
