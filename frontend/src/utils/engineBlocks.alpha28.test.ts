// alpha.28 (04 series doc 59): the gate menu's explanation and advice lines, labelled in the user's language.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { parseEngineBlock } from './engineBlocks'

describe('alpha.28 gate explanation and advice', () => {
  it('parses · 说明: / · recommendation: / · 建议: into the gate, keeping the closing lines', () => {
    const gate = parseEngineBlock(fx.menu_alpha28)
    expect(gate.type).toBe('gate')
    expect(gate.gate?.recommendation).toBe('show_record_20260910_190514')
    expect(gate.gate?.explanation).toContain('这道门决定是查看既往记录还是重新起卦')
    expect(gate.gate?.advice).toContain('建议先看最近一次记录')
    expect(gate.gate?.options).toHaveLength(3)
    expect(gate.gate?.closing).toEqual(['沉默不构成授权。', '回复编号、选项名或 intent；回复 取消/cancel 拒绝；回复 终止/stop 结束本次运行。'])
    expect(gate.footer).toContain('⚓Align Axiom 0')
  })

  it('parses the English labels and leaves older menus without the fields', () => {
    const en = parseEngineBlock(fx.menu_alpha28_en)
    expect(en.gate?.explanation).toBe('This gate decides between reading a record and casting again.')
    expect(en.gate?.advice).toContain('Read the latest record first')
    const old = parseEngineBlock(fx.menu)
    expect(old.gate?.explanation).toBeNull()
    expect(old.gate?.advice).toBeNull()
    expect(old.gate?.recommendation).toBe('show_record_20260910_190514')
  })
})
