import { createPinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import { stoppedEndKey, useEngineStore, type EngineEndScope, type EngineEndSettlement } from './engine'

const scope = (patch: Partial<EngineEndScope> = {}): EngineEndScope => ({
  userId: 'default', appName: 'Owner', sessionId: 'A', cacheName: '1', sourceId: 'package', traceId: 'trace-A', ...patch,
})
const result = { status: 'ended', cache_name: '1', stop_id: null, run_state: 'ABANDONED' }
function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (error: unknown) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
const fixture = () => useEngineStore(createPinia())

describe('in-flight stopped-end operations', () => {
  it.each([
    { userId: 'other-user' }, { appName: 'Other' }, { sessionId: 'B' },
    { cacheName: '2' }, { sourceId: 'directory' }, { traceId: 'trace-B' },
    { sourceId: null, traceId: null }, { sourceId: null }, { traceId: null },
  ])('separates the entire actual user/app/session/source tuple: %j', patch => {
    expect(stoppedEndKey(scope(patch))).not.toBe(stoppedEndKey(scope()))
  })

  it('uses structured keys rather than ambiguous concatenated identity fields', () => {
    expect(stoppedEndKey(scope({ appName: 'a:b', sessionId: 'c' })))
      .not.toBe(stoppedEndKey(scope({ appName: 'a', sessionId: 'b:c' })))
  })

  it('atomically reuses one pending action and clears it after success', async () => {
    const store = fixture(), pending = deferred<typeof result>(), action = vi.fn(() => pending.promise)
    const first = store.trackStoppedEnd(scope(), action), second = store.trackStoppedEnd(scope(), action)
    expect(first).toBe(second)
    expect(store.pendingStoppedEnd(scope())).toBe(first)
    await Promise.resolve()
    expect(action).toHaveBeenCalledTimes(1)
    pending.resolve(result)
    await expect(first.promise).resolves.toEqual(result)
    expect(store.pendingStoppedEnd(scope())).toBeNull()
    const lateObserver = vi.fn()
    const unsubscribe = store.subscribeStoppedEnd(scope(), lateObserver)
    await Promise.resolve()
    expect(lateObserver).not.toHaveBeenCalled() // No settled history/error cache.
    unsubscribe()
    const retry = store.trackStoppedEnd(scope(), action)
    expect(retry).not.toBe(first)
    await retry.promise
    expect(action).toHaveBeenCalledTimes(2)
  })

  it('preserves a rejection, clears pending, and retries only on another explicit action', async () => {
    const store = fixture(), pending = deferred<typeof result>(), action = vi.fn(() => pending.promise)
    const events: EngineEndSettlement[] = [], unsubscribe = store.subscribeStoppedEnd(scope(), event => events.push(event))
    const operation = store.trackStoppedEnd(scope(), action), error = new Error('native end failed')
    pending.reject(error)
    await expect(operation.promise).rejects.toBe(error)
    expect(events).toEqual([{ operation, status: 'rejected', error }])
    expect(store.pendingStoppedEnd(scope())).toBeNull()
    expect(action).toHaveBeenCalledTimes(1)
    unsubscribe()
    const explicitRetry = vi.fn(async () => result)
    await store.trackStoppedEnd(scope(), explicitRetry).promise
    expect(explicitRetry).toHaveBeenCalledTimes(1)
  })

  it('also releases a synchronously throwing action without changing the error', async () => {
    const store = fixture(), error = new Error('synchronous refusal'), listener = vi.fn()
    const unsubscribe = store.subscribeStoppedEnd(scope(), listener)
    const operation = store.trackStoppedEnd(scope(), () => { throw error })
    await expect(operation.promise).rejects.toBe(error)
    expect(store.pendingStoppedEnd(scope())).toBeNull()
    expect(listener).toHaveBeenCalledWith({ operation, status: 'rejected', error })
    unsubscribe()
  })

  it('keeps A and B independent while their actions overlap and settle differently', async () => {
    const store = fixture(), a = deferred<typeof result>(), b = deferred<typeof result>()
    const scopeA = scope(), scopeB = scope({ sessionId: 'B', cacheName: '2', traceId: 'trace-B' })
    const eventA = vi.fn(), eventB = vi.fn()
    const offA = store.subscribeStoppedEnd(scopeA, eventA), offB = store.subscribeStoppedEnd(scopeB, eventB)
    const operationA = store.trackStoppedEnd(scopeA, () => a.promise), operationB = store.trackStoppedEnd(scopeB, () => b.promise)
    a.resolve(result); await operationA.promise
    expect(eventA).toHaveBeenCalledTimes(1)
    expect(eventB).not.toHaveBeenCalled()
    expect(store.pendingStoppedEnd(scopeB)).toBe(operationB)
    const error = new Error('B failed'); b.reject(error)
    await expect(operationB.promise).rejects.toBe(error)
    expect(eventA).toHaveBeenCalledTimes(1)
    expect(eventB).toHaveBeenCalledWith({ operation: operationB, status: 'rejected', error })
    offA(); offB()
  })

  it('never coalesces another user or source that reuses the same app/session/cache', async () => {
    const store = fixture(), action = vi.fn(async () => result)
    const identities = [scope(), scope({ userId: 'other' }), scope({ sourceId: 'directory' }), scope({ traceId: 'new' })]
    const operations = identities.map(identity => store.trackStoppedEnd(identity, action))
    expect(new Set(operations).size).toBe(4)
    await Promise.all(operations.map(operation => operation.promise))
    expect(action).toHaveBeenCalledTimes(4)
    expect(identities.every(identity => !store.pendingStoppedEnd(identity))).toBe(true)
  })

  it('notifies only still-subscribed matching views and permits remount while pending', async () => {
    const store = fixture(), pending = deferred<typeof result>(), oldView = vi.fn(), returningView = vi.fn(), otherSource = vi.fn()
    const offOld = store.subscribeStoppedEnd(scope(), oldView)
    const operation = store.trackStoppedEnd(scope(), () => pending.promise)
    offOld()
    const offNew = store.subscribeStoppedEnd(scope(), returningView)
    const offOther = store.subscribeStoppedEnd(scope({ traceId: 'different' }), otherSource)
    expect(store.pendingStoppedEnd(scope())).toBe(operation)
    pending.resolve(result); await operation.promise
    expect(oldView).not.toHaveBeenCalled()
    expect(returningView).toHaveBeenCalledWith({ operation, status: 'fulfilled' })
    expect(otherSource).not.toHaveBeenCalled()
    offNew(); offOther()
  })

  it('does not let a failed view listener poison the action or another matching view', async () => {
    const store = fixture(), listener = vi.fn()
    const offBad = store.subscribeStoppedEnd(scope(), () => { throw new Error('disposed view') })
    const offGood = store.subscribeStoppedEnd(scope(), listener)
    const operation = store.trackStoppedEnd(scope(), async () => result)
    await expect(operation.promise).resolves.toEqual(result)
    expect(listener).toHaveBeenCalledWith({ operation, status: 'fulfilled' })
    expect(store.pendingStoppedEnd(scope())).toBeNull()
    offBad(); offGood()
  })
})
