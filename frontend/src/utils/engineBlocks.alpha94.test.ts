/** @vitest-environment jsdom */

// alpha.94 (04 series doc 220): a sub receipt with a message carries **User Message:** / **Report:** sections (render.sub_receipt).
// They parse into messages / report; a receipt without them (every receipt before alpha.94) parses exactly as before.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { parseEngineBlock } from './engineBlocks'

const RECEIPT = [
  '', '·····', '',
  '┈┈┈ [4.8] DelegateAnalysis/analysis.GenerateReport ┈┈┈', '',
  '**User Message:**', '',
  '# AVGO 完整分析报告', '', '基本面 **excellent**，技术面偏弱。', '', '- 论断 1', '- 论断 2', '',
  '**Report:**', '',
  '报告已生成，裁决 `mixed`。', '', '94 条论断。', '',
  'tc=6 | COMMITTED | sha=2ba6179a | tc basis: declared entries, not physical calls · process refs 6 | → DelegateAnalysis', '',
  '·····', '',
].join('\n')

describe('alpha.94 sub receipt sections', () => {
  it('parses the User Message and the Report of a receipt that carries both', () => {
    const b = parseEngineBlock(RECEIPT)
    expect(b.type).toBe('sub')
    expect(b.node).toBe('DelegateAnalysis/analysis.GenerateReport')
    expect(b.positionLabel).toBe('4.8')
    expect(b.messages).toEqual(['# AVGO 完整分析报告\n\n基本面 **excellent**，技术面偏弱。\n\n- 论断 1\n- 论断 2'])
    expect(b.report).toBe('报告已生成，裁决 `mixed`。\n\n94 条论断。')
    expect(b.sub).toMatchObject({ status: 'COMMITTED', toolCalls: 6, sha: '2ba6179a' })
    expect(b.next).toBe('DelegateAnalysis')
  })

  it('takes the old label spelling too', () => {
    const b = parseEngineBlock(RECEIPT.replace('**User Message:**', '**Node Message:**'))
    expect(b.messages).toEqual(['# AVGO 完整分析报告\n\n基本面 **excellent**，技术面偏弱。\n\n- 论断 1\n- 论断 2'])
    expect(b.report).toBe('报告已生成，裁决 `mixed`。\n\n94 条论断。')
  })

  it('leaves a receipt without the sections exactly as before (alpha.23 fixture)', () => {
    const b = parseEngineBlock(fx.sub)
    expect(b.type).toBe('sub')
    expect(b.messages).toEqual([])
    expect(b.report).toBe('第一段结论，带**强调**。\n\n- 要点 A')
    expect(b.sub).toMatchObject({ order: 0, status: 'COMMITTED', toolCalls: 2, sha: 'aaaaaaaa' })
  })

  it('a report that merely mentions the label mid-text is not split', () => {
    const b = parseEngineBlock(fx.sub.replace('第一段结论，带**强调**。', '第一段结论。\n**User Message:** 这句只是报告里的字。'))
    expect(b.messages).toEqual([])
    expect(b.report).toContain('**User Message:** 这句只是报告里的字。')
  })
})
