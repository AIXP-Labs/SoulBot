// doc 70: the engine-driven card line must not be appended while the model is mid-reference / mid-fence (cache/31).
import { describe, expect, it } from 'vitest'

import { endsMidMarker } from './engineBlocks'

describe('endsMidMarker', () => {
  it('is true inside a reference or fence marker that is still arriving', () => {
    expect(endsMidMarker('已读取。\n⟦engine:31/node')).toBe(true)
    expect(endsMidMarker('前文。⟦')).toBe(true)
    expect(endsMidMarker('前文。⟦eng')).toBe(true)
    expect(endsMidMarker('正文\n:::rep')).toBe(true)
    expect(endsMidMarker('正文\n:::report NLU')).toBe(true)
    expect(endsMidMarker(':')).toBe(true)
  })
  it('is false on a complete line, a complete reference, or prose', () => {
    expect(endsMidMarker('')).toBe(false)
    expect(endsMidMarker('已读取。\n')).toBe(false)
    expect(endsMidMarker('⟦engine:31/node.04.NLU.v1.txt⟧')).toBe(false)
    expect(endsMidMarker('⟦engine:31/node.04.NLU.v1.txt⟧\n意图判定完成。')).toBe(false)
    expect(endsMidMarker('前文 ⟦ ' + 'x'.repeat(301))).toBe(false)   // an old bracket is prose, not a reference
  })
})
