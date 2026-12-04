/** @vitest-environment jsdom */

import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { parseEngineBlock, splitEngineBlocks } from './engineBlocks'
import { buildVerifyMap, engineBlockKey, parsedBlockKey, verifyBlock } from './verifyBlocks'
import type { EngineBlock } from '@/types'

function eb(over: Partial<EngineBlock> & { kind: EngineBlock['kind']; file: string; text: string }): EngineBlock {
  return { ordinal: null, node: null, visit: null, question_id: null, bytes: over.text.length, sha256: 'a'.repeat(64), mtime: '2026-09-11T00:00:00Z', truncated: false, ...over }
}

const ENGINE: EngineBlock[] = [
  eb({ kind: 'plan', file: '_public/plan.05.CastHexagram.v1.txt', ordinal: 5, node: 'CastHexagram', visit: 1, text: fx.plan, sha256: 'b'.repeat(64) }),
  eb({ kind: 'node', file: '_public/node.05.CastHexagram.v1.txt', ordinal: 5, node: 'CastHexagram', visit: 1, text: fx.node, sha256: 'c'.repeat(64) }),
  eb({ kind: 'pause', file: '_public/pause.05.CastHexagram.q002-31234063.v1.txt', ordinal: 5, node: 'CastHexagram', visit: 1, question_id: 'q002-31234063', text: fx.pause, sha256: 'd'.repeat(64) }),
  eb({ kind: 'menu', file: '_public/menu.q002-70ad2008.txt', question_id: 'q002-70ad2008', text: fx.menu, sha256: 'e'.repeat(64) }),
  eb({ kind: 'final', file: '_public/final_answer.txt', text: fx.final, sha256: 'f'.repeat(64) }),
  eb({ kind: 'node', file: '_public/node.01.Router.match.v1.txt', ordinal: 1, node: 'Router.match', visit: 1, text: fx.engine_node, sha256: '1'.repeat(64) }),
]

describe('verifyBlocks', () => {
  it('keys engine blocks and parsed chat blocks the same way', () => {
    expect(ENGINE.map(engineBlockKey)).toEqual(['plan:CastHexagram:1', 'node:CastHexagram:1', 'pause:CastHexagram:q002-31234063', 'menu:q002-70ad2008', 'final', 'node:Router.match:1'])
    expect(parsedBlockKey(parseEngineBlock(fx.plan))).toBe('plan:CastHexagram:1')
    expect(parsedBlockKey(parseEngineBlock(fx.node))).toBe('node:CastHexagram:1')
    expect(parsedBlockKey(parseEngineBlock(fx.pause))).toBe('pause:CastHexagram:q002-31234063')
    expect(parsedBlockKey(parseEngineBlock(fx.menu))).toBe('menu:q002-70ad2008')
    expect(parsedBlockKey(parseEngineBlock(fx.final))).toBe('final')
    expect(parsedBlockKey(parseEngineBlock(fx.engine_node))).toBe('node:Router.match:1')
    expect(parsedBlockKey(parseEngineBlock(fx.ended_rejection))).toBeNull()
  })

  it('marks a faithfully forwarded block as match even with CRLF, glued guards and trailing spaces, and a changed one as mismatch', () => {
    const map = buildVerifyMap(ENGINE)
    expect(map.size).toBe(6)
    const forwarded = `前言。${fx.plan.replace(/^\n/, '')}${fx.node.replace(/\n/g, '  \r\n')}${fx.menu}${fx.final}`
    const blocks = splitEngineBlocks(forwarded).filter(s => s.kind === 'block').map(s => (s.kind === 'block' ? s.block : null)!)
    expect(blocks.map(b => verifyBlock(b, map)?.state)).toEqual(['match', 'match', 'match', 'match'])
    expect(verifyBlock(blocks[0]!, map)).toEqual({ state: 'match', file: '_public/plan.05.CastHexagram.v1.txt', sha256: 'b'.repeat(64) })
    const altered = parseEngineBlock(fx.menu.replace('查看最近一次既往记录', '查看记录'))
    expect(verifyBlock(altered, map)?.state).toBe('mismatch')
    expect(verifyBlock(parseEngineBlock(fx.pause), map)?.state).toBe('match')
  })

  it('returns null without engine data, for unknown blocks and for run-ended reports', () => {
    const map = buildVerifyMap(ENGINE)
    expect(verifyBlock(parseEngineBlock(fx.plan), undefined)).toBeNull()
    expect(verifyBlock(parseEngineBlock(fx.plan), new Map())).toBeNull()
    expect(verifyBlock(parseEngineBlock(fx.sub), map)).toBeNull()
    expect(verifyBlock(parseEngineBlock(fx.ended_rejection), map)).toBeNull()
    const truncated = buildVerifyMap([eb({ kind: 'final', file: '_public/final_answer.txt', text: fx.final, truncated: true })])
    expect(truncated.size).toBe(0)
  })
})
