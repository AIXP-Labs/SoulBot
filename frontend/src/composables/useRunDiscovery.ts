import { onMounted, onBeforeUnmount, watch, type Ref } from 'vue'

/** Discover another page's invocation without replacing a locally owned stream. */
export function useRunDiscovery(
  identity: Ref<readonly [string | null, string | null]>,
  ready: Ref<boolean>,
  observed: Ref<string | null>,
  latest: (app: string, session: string, signal: AbortSignal) => Promise<string | null>,
  discover: (app: string, session: string, notificationGap?: boolean) => Promise<void>,
  activeRunId?: Ref<string | null>,
  notificationConnected?: Ref<boolean>,
) {
  let pending: AbortController | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let mounted = false, dirty = false, generation = 0, delay = 2000
  let historyDirty = false
  let notificationThisTurn: string | undefined
  function cancel() { pending?.abort(); pending = null }
  function schedule() {
    if (timer !== null) clearTimeout(timer)
    timer = null
    if (!mounted || notificationConnected?.value) return
    timer = setTimeout(() => {
      delay = notificationConnected ? Math.min(delay * 2, 30000) : 2000
      void check().finally(schedule)
    }, delay)
  }
  async function check() {
    const [app, session] = identity.value
    if (!ready.value || !app || !session || pending) return
    const owner = new AbortController()
    let epoch = generation
    pending = owner
    try {
      const id = historyDirty ? null : await latest(app, session, owner.signal)
      if (owner.signal.aborted || !ready.value || identity.value[0] !== app || identity.value[1] !== session) return
      const notificationGap = historyDirty
      // An existing Run lookup can hand off to the history read for a newly reported gap.
      if (notificationGap) epoch = generation
      const refresh = id && (id !== observed.value || dirty)
      if (epoch === generation) {
        dirty = false
        historyDirty = false
      }
      if (notificationGap) await discover(app, session, true)
      else if (refresh) await discover(app, session)
    } catch {
      // A failed read cannot clear the chat or authorise a new execution.
    } finally {
      if (pending === owner) pending = null
      if (epoch !== generation && !owner.signal.aborted && dirty && ready.value && mounted) {
        queueMicrotask(() => {
          if (mounted && dirty && identity.value[0] === app && identity.value[1] === session) void check()
        })
      }
    }
  }
  function invalidate(runId?: string) {
    // A run can change status or lose its observer more than once. Its id alone
    // is not a notification revision; coalesce concurrent checks instead.
    if (runId && notificationThisTurn === runId) return
    notificationThisTurn = runId
    queueMicrotask(() => { notificationThisTurn = undefined })
    dirty = true; generation++
    if (mounted) void check()
  }
  function invalidateHistory() {
    if (historyDirty) return
    historyDirty = true
    dirty = true
    generation++
    if (mounted) void check()
  }
  watch(identity, () => {
    cancel(); dirty = false; historyDirty = false; generation++; delay = 2000; schedule()
  }, { flush: 'sync' })
  watch(ready, value => { cancel(); if (value && mounted && dirty) void check() }, { flush: 'sync' })
  if (notificationConnected) watch(notificationConnected, connected => {
    delay = 2000; schedule()
    if (connected) invalidate() // One checkpoint catches notifications missed during disconnect.
  }, { flush: 'sync' })
  if (activeRunId) watch(activeRunId, id => { if (id) observed.value = id }, { flush: 'sync' })
  const foreground = () => { if (document.visibilityState === 'visible') invalidate() }
  onMounted(() => { mounted = true; schedule(); document.addEventListener('visibilitychange', foreground) })
  onBeforeUnmount(() => {
    mounted = false; cancel(); if (timer !== null) clearTimeout(timer)
    document.removeEventListener('visibilitychange', foreground)
  })
  return { check, invalidate, invalidateHistory }
}
