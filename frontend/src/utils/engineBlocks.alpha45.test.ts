// alpha.45 (04 series doc 88 / 91): the gate fence parses like the other streamed texts, is covered by the menu that follows,
// and liveGateBlock() turns the streamed menu-layout text into a decision card without options.
import { describe, expect, it } from 'vitest'

import { liveGateBlock, reportCoveredBy, splitEngineBlocks } from './engineBlocks'

const TEXT = '今天已为同一问题起过卦，要重新起卦吗？\n\n· 说明: 24 小时内同题重复占卜的守卫。\n第二行说明。\n· 建议: 建议沿用今日卦象（建议不是选择）。\n· 请回复编号或选项名。\n'

describe('gate fence (alpha.45)', () => {
  it('parses :::gate with its field and keeps the text', () => {
    const segs = splitEngineBlocks(`前言。\n:::gate CastHexagram\n${TEXT}:::\n后文。`)
    const fence = segs.find(s => s.kind === 'report') as { field: string; node: string; text: string; open: boolean }
    expect(fence.field).toBe('gate')
    expect(fence.node).toBe('CastHexagram')
    expect(fence.text.startsWith('今天已为同一问题起过卦')).toBe(true)
    expect(fence.open).toBe(false)
    expect(segs[segs.length - 1]).toEqual({ kind: 'markdown', text: '后文。' })
  })

  it('is covered by the menu reference or an inline gate block that follows, not by a node card', () => {
    const menuRef = { kind: 'ref' as const, cache: '21', file: 'menu.q002-70ad2008.txt', raw: '⟦engine:21/menu.q002-70ad2008.txt⟧' }
    const nodeRef = { kind: 'ref' as const, cache: '21', file: 'node.05.CastHexagram.v1.txt', raw: '⟦engine:21/node.05.CastHexagram.v1.txt⟧' }
    expect(reportCoveredBy('CastHexagram', menuRef, 'gate')).toBe(true)
    expect(reportCoveredBy('CastHexagram', nodeRef, 'gate')).toBe(false)
    expect(reportCoveredBy('CastHexagram', menuRef, 'report')).toBe(false)
  })

  it('liveGateBlock keeps the streamed text as written (doc 107), with no options of its own', () => {
    const block = liveGateBlock('CastHexagram', TEXT)
    expect(block.type).toBe('gate')
    expect(block.node).toBe('CastHexagram')
    expect(block.robot).toBe(true)
    expect(block.gate?.text).toBe(TEXT.trim())
    expect(block.gate?.question).toBe(TEXT.trim())
    expect(block.gate?.explanation).toBeNull()
    expect(block.gate?.advice).toBeNull()
    expect(block.gate?.closing).toEqual([])
    expect(block.gate?.options).toEqual([])
    expect(block.gate?.questionId).toBeNull()
    const partial = liveGateBlock('X', '还在写问题')
    expect(partial.gate?.text).toBe('还在写问题')
    const withOptions = liveGateBlock('A', '继续读取吗？\n\n· 说明: 此门决定后续路径。\n· 建议: 建议读取。\n1. 读取（建议）\n读取 a.txt 并继续流程。\n2. 取消\n结束本次运行。\n· 请回复编号或选项名。\n')
    expect(withOptions.gate?.text).toContain('1. 读取（建议）\n读取 a.txt 并继续流程。\n2. 取消')
  })
})

// doc 95: the parsed menu names its node, so a plain menu reference can be ordered after that node's info
import { parseEngineBlock } from './engineBlocks'
import fx from './__fixtures__/alpha23_blocks.json'

describe('menu block node (doc 95)', () => {
  it('parses `· node: X` from the menu meta line', () => {
    const block = parseEngineBlock(fx.menu)
    expect(block.type).toBe('gate')
    expect(block.node).toBe('CastHexagram')
    expect(block.gate?.questionId).toBe('q002-70ad2008')
  })
})
