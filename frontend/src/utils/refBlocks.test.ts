// Doc 56: the reference map is fed by fetches and by the engine view's live poll; unchanged blocks never produce a new map.
import { describe, expect, it } from 'vitest'

import type { EngineBlock } from '@/types'
import { mergeRefBlocks, pickEngineDrivenBlocks, refKey } from './refBlocks'

const block = (file: string, text: string, sha256 = 'a1'): EngineBlock =>
  ({ file, kind: 'plan', ordinal: 1, node: 'Start', visit: 1, question_id: null, bytes: text.length, sha256, mtime: '', truncated: false, text }) as EngineBlock

describe('reference block map', () => {
  it('refreshes gate metadata even when the raw text and sha stay unchanged', () => {
    const open = { ...block('_public/menu.q001.txt', 'MENU'), kind: 'menu' as const, gate_state: 'WAITING_USER' }
    const first = mergeRefBlocks(new Map(), '24', [open])!
    for (const gate_state of ['ANSWERED', 'CANCELLED', 'TERMINATED']) {
      const next = mergeRefBlocks(first, '24', [{ ...open, gate_state }])!
      expect(next.get('24/menu.q001.txt')?.gate_state).toBe(gate_state)
      expect(next.get('24/menu.q001.txt')?.text).toBe('MENU')
      expect(first.get('24/menu.q001.txt')?.gate_state).toBe('WAITING_USER')
    }
  })
  it('keys blocks by cache and file without the _public prefix', () => {
    expect(refKey('24', '_public/plan.03.Start.v1.txt')).toBe('24/plan.03.Start.v1.txt')
    expect(refKey('24', 'plan.03.Start.v1.txt')).toBe('24/plan.03.Start.v1.txt')
  })

  it('adds new and changed blocks, skips blocks without text, and returns null when nothing changed', () => {
    const first = mergeRefBlocks(new Map(), '24', [block('_public/plan.03.Start.v1.txt', 'PLAN'), { ...block('_public/node.03.Start.v1.txt', ''), text: undefined }])
    expect(first).not.toBeNull()
    expect([...first!.keys()]).toEqual(['24/plan.03.Start.v1.txt'])
    expect(mergeRefBlocks(first!, '24', [block('_public/plan.03.Start.v1.txt', 'PLAN')])).toBeNull()
    const changed = mergeRefBlocks(first!, '24', [block('_public/plan.03.Start.v1.txt', 'PLAN v2', 'b2')])
    expect(changed!.get('24/plan.03.Start.v1.txt')?.text).toBe('PLAN v2')
    expect(first!.get('24/plan.03.Start.v1.txt')?.text).toBe('PLAN')   // the previous map is untouched
  })
})

describe('engine-driven cards (doc 58 A1)', () => {
  it('seeds only an unanswered menu on late attachment, not historical answered menus', () => {
    const old = { ...block('_public/menu.q001.txt', 'MENU'), kind: 'menu' as const,
      gate_state: 'WAITING_USER', mtime: '2026-10-01T01:00:00Z' }
    const now = Date.parse('2026-10-01T02:00:00Z')
    const done = { ...old, file: '_public/menu.q000.txt', gate_state: 'ANSWERED' }
    expect(pickEngineDrivenBlocks([done, old], '24', new Set(), now)).toEqual(['24/menu.q001.txt'])
    expect(pickEngineDrivenBlocks([{ ...old, gate_state: 'TERMINATED' }], '24', new Set(), now)).toEqual([])
  })
  it('picks blocks with text written during this turn that the chat has not shown, in engine order, once', () => {
    const t0 = Date.UTC(2026, 8, 11, 8, 15, 0)
    const iso = (ms: number) => new Date(ms).toISOString()
    const b = (file: string, mtime: string, text: string | null = 'x'): EngineBlock => ({ ...block(file, text ?? ''), mtime, text: text ?? undefined }) as EngineBlock
    const blocks = [
      b('_public/plan.03.Start.v1.txt', iso(t0 + 1000)),
      b('_public/node.02.Router.cache-setup.v1.txt', iso(t0 - 60_000)),   // last turn's block
      b('_public/node.03.Start.v1.txt', iso(t0 + 2000), null),             // no text yet
      b('_public/menu.q002-x.txt', iso(t0 + 3000)),
    ]
    const shown = new Set<string>(['24/menu.q002-x.txt'])   // the model already referenced the menu
    expect(pickEngineDrivenBlocks(blocks, '24', shown, t0)).toEqual(['24/plan.03.Start.v1.txt'])
    expect(pickEngineDrivenBlocks(blocks, '24', shown, t0)).toEqual([])   // shown now
    expect(pickEngineDrivenBlocks([b('_public/plan.03.Start.v1.txt', 'not a date')], '24', new Set(), t0)).toEqual([])
  })
})
