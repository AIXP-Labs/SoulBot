// alpha.29: the PLAN and node closing line is the human-output footer "⚠️<disclosure> ⚓Align … · HSAW.dev".
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { isAxiomLine, parseEngineBlock, splitEngineBlocks } from './engineBlocks'

const FOOTER_ZH = '⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev'

describe('alpha.29 footer-aligned Axiom line', () => {
  it('recognises every rendered form of the Axiom line and nothing else', () => {
    for (const line of [FOOTER_ZH, `- ${FOOTER_ZH}`, '⚠️AI-generated content ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev',
      '⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev', '- ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev',
      '· Align Axiom 0: Human Sovereignty and Wellbeing.', 'Align Axiom 0: Human Sovereignty and Wellbeing']) {
      expect(isAxiomLine(line), line).toBe(true)
    }
    for (const line of ['⚠️AI生成内容', '⚠️ something ⚓ else', 'Axiom 0', '- Next: NLU (business)']) expect(isAxiomLine(line), line).toBe(false)
  })

  it('ends the PLAN at the footer line and exposes it as plan.axiom; the node info keeps it as its closing line', () => {
    const plan = parseEngineBlock(fx.plan)
    expect(plan.plan.axiom).toBe(FOOTER_ZH)
    const segments = splitEngineBlocks(`${fx.plan}正文。${fx.node}`)
    expect(segments.map(s => s.kind)).toEqual(['block', 'markdown', 'block'])
    const node = segments[2]
    if (node.kind !== 'block') throw new Error('expected block')
    expect(node.block.governance[node.block.governance.length - 1]).toBe(FOOTER_ZH)
    expect(node.block.next).toBe('InterpretHexagram (business)')
    const pause = parseEngineBlock(fx.pause)
    expect(pause.governance[pause.governance.length - 1]).toBe(FOOTER_ZH)
  })
})
