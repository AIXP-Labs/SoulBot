/** @vitest-environment jsdom */

// Synthetic production-shaped parser fixtures. No captured session identity or prose.
// The parser still yields the full cards, including reason, options, report and footer.
import { describe, expect, it } from 'vitest'

import cancelTurn from './__fixtures__/synthetic_cancel_turn154.txt?raw'
import gateTurnTail from './__fixtures__/synthetic_gate_turn_tail154.txt?raw'
import { splitEngineBlocks } from './engineBlocks'

describe('synthetic session154', () => {
  it('cancel turn: one run-ended card with reason, answer 5, the five options and the landed Report', () => {
    const segments = splitEngineBlocks(cancelTurn)
    const blocks = segments.filter(s => s.kind === 'block')
    expect(blocks).toHaveLength(1)
    const ended = blocks[0]!.kind === 'block' ? blocks[0]!.block : null
    expect(ended?.type).toBe('ended')
    expect(ended?.robot).toBe(true)
    expect(ended?.node).toBe('CastHexagram')
    expect(ended?.reason).toBe('confirm rejected at gate q154-2a72d777')
    expect(ended?.userResponse).toBe('5')
    expect(ended?.gate?.question).toContain('重复占卜守卫触发')
    expect(ended?.gate?.question).toContain('③ 文件 2000-01-01_00-00-03.json')
    expect(ended?.gate?.options.map(o => o.intent)).toEqual(['show_record_leidiyu', 'show_record_zeshanxian_2', 'show_record_zeshanxian_1', 'recast', 'cancel'])
    expect(ended?.report).toContain('本节点**尚未掷币**')
    expect(ended?.report).toContain('[AI生成内容] 本内容仅供传统文化学习与娱乐体验')
    expect(ended?.footer).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing.')
    expect(segments[0]).toEqual({ kind: 'markdown', text: "Synthetic parser fixture." })
  })

  it('gate turn tail: the ⏸ pause card followed by the robot menu', () => {
    const blocks = splitEngineBlocks(gateTurnTail).filter(s => s.kind === 'block').map(s => (s.kind === 'block' ? s.block : null)!)
    expect(blocks.map(b => b.type)).toEqual(['node', 'gate'])
    const pause = blocks[0]!
    expect(pause.status).toBe('WAITING_USER')
    expect(pause.glyph).toBe('⏸')
    expect(pause.position).toEqual({ n: 5, total: 9 })
    expect(pause.audit?.gateId).toBe('q154-2a72d777')
    expect(pause.next).toBe('⏸ waiting for the human decision on gate q154-2a72d777')
    expect(pause.report).toContain('尚未掷币')
    const gate = blocks[1]!
    expect(gate.robot).toBe(true)
    expect(gate.gate?.questionId).toBe('q154-2a72d777')
    expect(gate.gate?.options).toHaveLength(5)
    expect(gate.footer).toContain('⚓')
  })
})
