/** @vitest-environment jsdom */

// alpha.27 (04 series doc 53): reference lines, the signed ⚓ Axiom line (with legacy forms still parsed) and the trimmed PLAN.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { AXIOM_LINE, AXIOM_MARK, findEngineRefs, isAxiomLine, parseEngineBlock, parseEngineRef, splitEngineBlocks } from './engineBlocks'

describe('alpha.27 references', () => {
  it('recognises a reference line and splits it as its own segment', () => {
    expect(parseEngineRef('⟦engine:21/node.03.Start.v1.txt⟧')).toEqual({ cache: '21', file: 'node.03.Start.v1.txt' })
    expect(parseEngineRef('  ⟦engine:7/menu.q001-abcd.txt⟧  ')).toEqual({ cache: '7', file: 'menu.q001-abcd.txt' })
    expect(parseEngineRef('⟦engine:21/../x.txt⟧')).toBeNull()
    expect(parseEngineRef('see ⟦engine:21/node.03.Start.v1.txt⟧ here')).toBeNull()
    const segments = splitEngineBlocks(`已读取。\n\n⟦engine:21/plan.03.Start.v1.txt⟧\n\n⟦engine:21/node.03.Start.v1.txt⟧\n继续。`)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'ref', 'ref', 'markdown'])
    const ref = segments[1]
    if (ref.kind !== 'ref') throw new Error('expected ref')
    expect(ref).toEqual({ kind: 'ref', cache: '21', file: 'plan.03.Start.v1.txt', raw: '⟦engine:21/plan.03.Start.v1.txt⟧' })
  })

  it('parses the signed Axiom line in every shape and still the legacy unsigned forms', () => {
    expect(AXIOM_LINE).toBe('Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
    expect(AXIOM_MARK).toBe('⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
    for (const line of [AXIOM_MARK, `- ${AXIOM_MARK}`, `· ${AXIOM_MARK}`, 'Align Axiom 0: Human Sovereignty and Wellbeing', '· Align Axiom 0: Human Sovereignty and Wellbeing.', '- Align Axiom 0: Human Sovereignty and Wellbeing']) {
      expect(isAxiomLine(line)).toBe(true)
    }
    expect(isAxiomLine('Align Axiom 1: something else')).toBe(false)
    const plan = parseEngineBlock(fx.plan)
    expect(plan.plan.axiom).toBe(`⚠️AI生成内容 ${AXIOM_MARK}`)   // alpha.29: footer-aligned
    expect(plan.plan.must).toBeNull()
    expect(plan.node).toBe('CastHexagram')
    const node = parseEngineBlock(fx.node)
    expect(node.governance).toEqual(['Next: InterpretHexagram (business) — execute the selected outer flow', `⚠️AI生成内容 ${AXIOM_MARK}`])
    expect(node.next).toBe('InterpretHexagram (business)')
    expect(parseEngineBlock(fx.final).footer).toBe(`⚠️AI生成内容 ⚓${AXIOM_LINE}`)
    // legacy alpha.23 menu (unsigned, Axiom line in the body) still ends where it should
    const legacy = parseEngineBlock(fx.menu_guarded_alpha23)
    expect(legacy.gate?.options).toHaveLength(3)
    expect(legacy.gate?.closing.some(l => l.includes('Align Axiom'))).toBe(false)
  })
})

describe('alpha.27 references glued together (production cache/24, 2026-09-11)', () => {
  it('splits several references on one line and keeps the words around an inline reference', () => {
    const glued = '⟦engine:24/node.01.Router.match.v1.txt⟧⟦engine:24/plan.02.Router.cache-setup.v1.txt⟧\n\n⟦engine:24/node.02.Router.cache-setup.v1.txt⟧⟦engine:24/plan.03.Start.v1.txt⟧'
    const segments = splitEngineBlocks(glued)
    expect(segments.map(s => s.kind)).toEqual(['ref', 'ref', 'ref', 'ref'])
    expect(segments.map(s => (s.kind === 'ref' ? s.file : ''))).toEqual(['node.01.Router.match.v1.txt', 'plan.02.Router.cache-setup.v1.txt', 'node.02.Router.cache-setup.v1.txt', 'plan.03.Start.v1.txt'])
    expect(findEngineRefs(glued).map(r => r.cache)).toEqual(['24', '24', '24', '24'])
    const inline = splitEngineBlocks('见 ⟦engine:24/plan.03.Start.v1.txt⟧ 之后继续。')
    expect(inline.map(s => s.kind)).toEqual(['markdown', 'ref', 'markdown'])
    expect(inline[0]).toEqual({ kind: 'markdown', text: '见' })
    expect(inline[2]).toEqual({ kind: 'markdown', text: '之后继续。' })
    expect(findEngineRefs('no reference here')).toEqual([])
  })
})

describe('alpha.30 hotfix: an annotated reference (production cache/28)', () => {
  it('still resolves a reference whose brackets carry trailing text', () => {
    const line = '⟦engine:28/pause.01.Router.match.q001-ee29a480.v1.txt （node info） ⟧'
    const segments = splitEngineBlocks(`已读取。\n${line}\n⟦engine:28/menu.q001-ee29a480.txt⟧`)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'ref', 'ref'])
    const ref = segments[1]
    if (ref.kind !== 'ref') throw new Error('expected ref')
    expect(ref.cache).toBe('28')
    expect(ref.file).toBe('pause.01.Router.match.q001-ee29a480.v1.txt')
    expect(findEngineRefs(line).map(r => r.file)).toEqual(['pause.01.Router.match.q001-ee29a480.v1.txt'])
    expect(findEngineRefs('⟦engine:28/../secret.txt⟧')).toEqual([])
    // cache/29: the note inside the file name
    const inner = '⟦engine:29/node.01.Router.match （node info）.v1.txt⟧'
    expect(findEngineRefs(inner).map(r => [r.cache, r.file])).toEqual([['29', 'node.01.Router.match.v1.txt']])
    expect(parseEngineRef(inner)).toEqual({ cache: '29', file: 'node.01.Router.match.v1.txt' })
    expect(parseEngineRef('⟦engine:29/(note only)⟧')).toBeNull()
    expect(parseEngineRef('⟦engine:29/node.01.Router.match (node info) .v1.txt⟧')).toEqual({ cache: '29', file: 'node.01.Router.match.v1.txt' })
  })
})
