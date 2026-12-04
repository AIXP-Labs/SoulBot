/** @vitest-environment jsdom */

// alpha.93 (04 series doc 218): the engine renders **User Message:** where it rendered **Node Message:**. The parser takes
// both labels (and both legacy "·" labels), so a new block and an earlier cache give the same parsed messages.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { parseEngineBlock } from './engineBlocks'

const renamed = (text: string) => text.split('**Node Message:**').join('**User Message:**')

function sameParse(oldText: string) {
  const newText = renamed(oldText)
  expect(newText).not.toBe(oldText)   // the fixture really carries the old label
  expect(newText).not.toContain('Node Message')
  const before = parseEngineBlock(oldText)
  const after = parseEngineBlock(newText)
  expect({ ...after, raw: '' }).toEqual({ ...before, raw: '' })
  return after
}

describe('alpha.93 User Message label', () => {
  it('parses the node info **User Message:** section exactly like the old **Node Message:** one', () => {
    const node = sameParse(fx.node)
    expect(node.type).toBe('node')
    expect(node.messages).toHaveLength(1)
    expect(node.messages[0].startsWith('【AI生成内容】三枚铜钱起卦结果')).toBe(true)
    expect(node.report.startsWith('起卦得**雷地豫**䷏16（静卦）。')).toBe(true)   // the Report still ends the message section
  })

  it('parses the run-ended report **User Message:** section like the old one', () => {
    const ended = sameParse(fx.ended_rejection)
    expect(ended.type).toBe('ended')
    expect(ended.messages).toHaveLength(1)
    expect(ended.messages[0]).toContain('连续性提示')
    expect(ended.report).toContain('确定性扫描结果')
  })

  it('takes the legacy "· User Message:" label like "· Node Message:", inline text included', () => {
    const legacy = (label: string) => [
      '■ NODE — [2/3] GiveAdvice',
      '· Node State: COMMITTED · kind business · visit 1',
      `${label} 建议正文。`,
      '  ⚠️ 本内容仅供学习参考，不构成专业建议。[AI生成内容]',
      '· Report:',
      '给出建议。',
      '· Next: SaveRecord (business)',
      '· Align Axiom 0: Human Sovereignty and Wellbeing.',
    ].join('\n')
    const before = parseEngineBlock(legacy('· Node Message:'))
    const after = parseEngineBlock(legacy('· User Message:'))
    expect(after.type).toBe('node')
    expect(after.messages[0].startsWith('建议正文。')).toBe(true)   // the legacy parser keeps continuation lines in the item
    expect(after.messages.join('\n')).toContain('⚠️ 本内容仅供学习参考，不构成专业建议。[AI生成内容]')
    expect({ ...after, raw: '' }).toEqual({ ...before, raw: '' })
  })
})
