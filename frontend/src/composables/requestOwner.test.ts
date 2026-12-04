import { describe, expect, it } from 'vitest'

import { createLatestRequestOwner } from './requestOwner'

describe('latest request ownership', () => {
  it('physically aborts the previous lease and logically rejects it', () => {
    const owner = createLatestRequestOwner()
    const first = owner.begin()
    const second = owner.begin()

    expect(first.signal.aborted).toBe(true)
    expect(owner.owns(first)).toBe(false)
    expect(second.signal.aborted).toBe(false)
    expect(owner.owns(second)).toBe(true)

    owner.cancel()
    expect(second.signal.aborted).toBe(true)
    expect(owner.owns(second)).toBe(false)
  })
})
