/** @vitest-environment jsdom */

// alpha.27 R1 (04 series doc 53): a reference line in a chat message becomes the engine's own block card once the
// file is known; until then a placeholder stands in its place.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import type { EngineBlock } from '@/types'

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(component: any, props: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(component, props)
  app.mount(container)
  mounted.push({ app, container })
  return container
}

afterEach(() => {
  while (mounted.length) {
    const { app, container } = mounted.pop()!
    app.unmount()
    container.remove()
  }
})

function eb(kind: EngineBlock['kind'], file: string, text: string, extra: Partial<EngineBlock> = {}): EngineBlock {
  return { kind, file: `_public/${file}`, ordinal: null, node: null, visit: null, question_id: null, bytes: text.length, sha256: 'a'.repeat(64),
    mtime: '2026-09-11T05:43:12.000Z', truncated: false, text, ...extra }
}

describe('ChatMessage reference expansion (doc 53)', () => {
  it('expands known references into engine cards with provenance and keeps a placeholder for unknown ones', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/plan.05.CastHexagram.v1.txt', eb('plan', 'plan.05.CastHexagram.v1.txt', fx.plan, { ordinal: 5, node: 'CastHexagram', visit: 1 })],
      ['21/menu.q002-70ad2008.txt', eb('menu', 'menu.q002-70ad2008.txt', fx.menu, { question_id: 'q002-70ad2008', gate_state: 'WAITING_USER' })],
      ['21/final_answer.txt', eb('final', 'final_answer.txt', fx.final)],
    ])
    const text = '已读取引擎入口。\n\n⟦engine:21/plan.05.CastHexagram.v1.txt⟧\n\n⟦engine:21/menu.q002-70ad2008.txt⟧\n\n⟦engine:21/node.05.CastHexagram.v1.txt⟧\n\n⟦engine:21/final_answer.txt⟧\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, answerable: true, refBlocks })
    const cards = el.querySelectorAll('.msg-segments > .eb')
    expect(Array.from(cards).map(c => c.getAttribute('data-type'))).toEqual(['plan', 'gate', 'final'])
    expect(el.textContent).not.toContain('⟦engine:21/plan')
    expect(el.querySelector('.eb[data-type="plan"] .eb-source')?.textContent).toContain('来源 _public/plan.05.CastHexagram.v1.txt · sha aaaaaaaa')
    expect(el.querySelector('.eb[data-type="plan"] [data-testid="eb-verified"]')).toBeNull()   // alpha.44: a matching copy shows no chip
    expect(el.querySelectorAll('.eb[data-type="gate"] .eb-option-btn')).toHaveLength(0)   // doc 107: text, no buttons
    expect(el.querySelector('.eb[data-type="gate"] [data-testid="eb-gate-text"]')?.textContent).toContain('仍然重新起卦')
    expect(el.querySelector('.eb[data-type="gate"]')?.getAttribute('data-status')).toBe('WAITING_USER')
    expect(el.querySelector('.eb[data-type="final"] [data-testid="eb-footer"] a.eb-hsaw')).not.toBeNull()
    const pending = el.querySelector('[data-testid="eb-ref-pending"]')
    expect(pending?.textContent).toContain('21/node.05.CastHexagram.v1.txt')
    expect(pending?.getAttribute('title')).toBe('⟦engine:21/node.05.CastHexagram.v1.txt⟧')
  })

  it('shows placeholders only when no engine data is available at all', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '⟦engine:21/plan.05.CastHexagram.v1.txt⟧' })
    expect(el.querySelectorAll('[data-testid="eb-ref-pending"]')).toHaveLength(1)
    expect(el.querySelector('.eb')).toBeNull()
  })
})
