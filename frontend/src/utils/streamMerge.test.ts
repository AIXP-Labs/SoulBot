// Doc 67 §6: final-event reconciliation — replay, shared boundary, already streamed, rewritten snapshot.
import { describe, expect, it } from 'vitest'

import { remainingAfterPartial } from './streamMerge'

describe('remainingAfterPartial', () => {
  it('appends only the remainder of a replay', () => {
    expect(remainingAfterPartial('已读取。\n⟦engine:30/node.09.sub.analysis.FetchData.v', '已读取。\n⟦engine:30/node.09.sub.analysis.FetchData.v1.txt⟧\n')).toBe('1.txt⟧\n')
  })
  it('appends the part after a shared boundary of at least three characters', () => {
    expect(remainingAfterPartial('前文 ⟦engine:30/node.09.sub.analysis', 'analysis.FetchData.v1.txt⟧')).toBe('.FetchData.v1.txt⟧')
    expect(remainingAfterPartial('raw terminal text', 'xt continues')).toBe('')   // two characters are not a boundary
  })
  it('contributes nothing for text that already streamed or for a rewritten snapshot', () => {
    expect(remainingAfterPartial('全文已经流完。', '全文已经流完。')).toBe('')
    expect(remainingAfterPartial('全文已经流完。', '流完。')).toBe('')
    expect(remainingAfterPartial('raw terminal text', 'rewritten terminal snapshot')).toBe('')
    expect(remainingAfterPartial('x', '')).toBe('')
  })
  it('takes everything when nothing streamed', () => {
    expect(remainingAfterPartial('', '整段')).toBe('整段')
  })
})
