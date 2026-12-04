/** @vitest-environment jsdom */

// alpha.25 (04 series doc 47): folded model reasoning (:::thinking fences), the full nine-line PLAN fields, the ⏸ mid-state
// node info written at a gate pause, and the run-ended report that carries the rejected gate and the landed report.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { AXIOM_LINE, closeThinkingFence, openThinkingFence, parseEngineBlock, splitEngineBlocks } from './engineBlocks'

describe('alpha.25 thinking fences', () => {
  it('splits closed reasoning into a folded thinking segment and leaves markdown and blocks around it', () => {
    const text = `前言。\n:::thinking\n我先读入口。\n\n然后起卦。\n:::\n已读取。${fx.plan}`
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'thinking', 'markdown', 'block'])
    const thinking = segments[1]
    if (thinking.kind !== 'thinking') throw new Error('expected thinking')
    expect(thinking.text).toBe('我先读入口。\n\n然后起卦。')
    expect(thinking.open).toBe(false)
    expect(segments[2]).toEqual({ kind: 'markdown', text: '已读取。' })
  })

  it('keeps an unclosed fence open (still streaming) and never parses engine markers inside reasoning', () => {
    const segments = splitEngineBlocks(':::thinking\n我要输出 ▶ NEXT-NODE PLAN — [1/1] X\n还在想')
    expect(segments).toHaveLength(1)
    const thinking = segments[0]
    if (thinking.kind !== 'thinking') throw new Error('expected thinking')
    expect(thinking.open).toBe(true)
    expect(thinking.text).toContain('▶ NEXT-NODE PLAN')
  })

  it('fence helpers add exactly the newlines the current text lacks', () => {
    expect(openThinkingFence('')).toBe(':::thinking\n')
    expect(openThinkingFence('abc')).toBe('\n:::thinking\n')
    expect(openThinkingFence('abc\n')).toBe(':::thinking\n')
    expect(closeThinkingFence('x')).toBe('\n:::\n')
    expect(closeThinkingFence('x\n')).toBe(':::\n')
  })
})

describe('alpha.25 plan fields, pause block and run-ended report', () => {
  it('exposes the contract lines of the nine-line PLAN', () => {
    const plan = parseEngineBlock(fx.plan)
    expect(plan.plan.must).toBeNull()   // alpha.27 R2: the contract lines are gone
    expect(plan.plan.workflow).toBeNull()
    expect(plan.plan.axiom).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')   // alpha.29: footer-aligned
  })

  it('parses the ⏸ mid-state node info of a gate pause', () => {
    const pause = parseEngineBlock(fx.pause)
    expect(pause.type).toBe('node')
    expect(pause.glyph).toBe('⏸')
    expect(pause.status).toBe('WAITING_USER')
    expect(pause.position).toEqual({ n: 5, total: 9 })
    expect(pause.audit?.gateId).toBe('q002-31234063')
    expect(pause.audit?.completeness).toBe('2/5')
    expect(pause.messages).toHaveLength(1)
    expect(pause.request).toBe('帮我算一卦：我该不该在今年换工作？')
    expect(pause.report).toContain('重复占卜守卫命中')
    expect(pause.report).toContain('| 2026-09-11 01:29 |')
    expect(pause.explain).toContain('HSAW 第一法则')
    expect(pause.next).toBe('⏸ waiting for the human decision on gate q002-31234063')
    expect(pause.governance).toEqual(['Next: ⏸ waiting for the human decision on gate q002-31234063 — this node resumes after the answer', '⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev'])   // alpha.27 R2
    const engine = parseEngineBlock(fx.pause_engine)
    expect(engine.kind).toBe('engine')
    expect(engine.status).toBe('WAITING_USER')
    expect(engine.messages).toEqual([])
    expect(engine.next).toContain('gate q001-47ce3574')
  })

  it('parses the run-ended report with the rejected gate, the answer, Node Message and Report', () => {
    const ended = parseEngineBlock(fx.ended_rejection)
    expect(ended.type).toBe('ended')
    expect(ended.robot).toBe(true)
    expect(ended.node).toBe('CastHexagram')
    expect(ended.reason).toBe('confirm rejected at gate q002-31234063')
    expect(ended.userResponse).toBe('5')
    expect(ended.gate?.question).toContain('重复占卜守卫')
    expect(ended.gate?.options).toHaveLength(5)
    expect(ended.gate?.options[4]).toMatchObject({ index: 5, intent: 'cancel', kind: 'cancel' })
    expect(ended.messages).toHaveLength(1)
    expect(ended.messages[0]).toContain('连续性提示')
    expect(ended.report).toContain('确定性扫描结果')
    expect(ended.footer).toBe(`⚠️AI生成内容 ⚓${AXIOM_LINE}`)
    expect(ended.raw).not.toContain('· rejected confirm:')
    // the alpha.24 shape (no sections) keeps reason as the report
    const plain = parseEngineBlock(fx.ended)
    expect(plain.reason).toBe('RUN_CANCELLED')
    expect(plain.report).toBe('RUN_CANCELLED')
    expect(plain.gate).toBeNull()
  })
})
