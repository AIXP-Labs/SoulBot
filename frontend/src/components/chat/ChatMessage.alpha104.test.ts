/** @vitest-environment jsdom */

// alpha.104 (04 series doc 255 final_plan §3.3 / doc 256 H6): the resume-doubt question of a stopped run is written as
// `menu.stop-N.txt` with question id `stop-N`; the chat recognises it like a gate menu (`menu.q….txt`) - the decision card
// takes its state from the engine view's `gate_state` and is ordered after the node info it rests on.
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

function eb(kind: string, file: string, text: string, extra: Record<string, unknown> = {}): EngineBlock {
  return { kind, file, text, sha256: 'a'.repeat(64), mtime: '2026-09-25T08:00:00Z', ...extra } as unknown as EngineBlock
}

// the engine's menu layout (fixture of the gate menu) with the stop question id - the node stays CastHexagram
const STOP_MENU = fx.menu.replace(/q002-70ad2008/g, 'stop-1').replace('source: user_gate', 'source: resume_doubt')
const NODE_TEXT = '\n■ NODE — [5/9] CastHexagram\n· Node State: COMMITTED\n'

function stopMenu(gateState: string): Map<string, EngineBlock> {
  return new Map<string, EngineBlock>([
    ['39/menu.stop-1.txt', eb('menu', '_public/menu.stop-1.txt', STOP_MENU, { question_id: 'stop-1', gate_state: gateState })],
  ])
}

describe('stop question menu (alpha.104)', () => {
  it('renders the decision card as waiting while the engine view says WAITING_USER', () => {
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: '上一场还能续跑，请你决定。\n\n⟦engine:39/menu.stop-1.txt⟧\n', answerable: true, refBlocks: stopMenu('WAITING_USER'),
    })
    const cards = el.querySelectorAll('.eb[data-type="gate"]')
    expect(cards).toHaveLength(1)
    expect(cards[0]!.getAttribute('data-status')).toBe('WAITING_USER')
    expect(cards[0]!.textContent).toContain('stop-1')
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })

  it.each(['ANSWERED', 'TERMINATED'])('is no longer waiting once the engine view says %s', (gateState) => {
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: '⟦engine:39/menu.stop-1.txt⟧\n', answerable: true, refBlocks: stopMenu(gateState),
    })
    const card = el.querySelector('.eb[data-type="gate"]')!
    expect(card).not.toBeNull()
    expect(card.getAttribute('data-status')).toBe(gateState)
  })

  it('orders the stop decision card after the node info it rests on, like a gate menu (MENU_FILE_RE)', () => {
    const refBlocks = stopMenu('WAITING_USER')
    refBlocks.set('39/node.05.CastHexagram.v1.txt', eb('node', '_public/node.05.CastHexagram.v1.txt', NODE_TEXT, { node: 'CastHexagram' }))
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: '⟦engine:39/menu.stop-1.txt⟧\n⟦engine:39/node.05.CastHexagram.v1.txt⟧\n', answerable: true, refBlocks,
    })
    const types = Array.from(el.querySelectorAll('.eb')).map(card => card.getAttribute('data-type'))
    expect(types).toEqual(['node', 'gate'])
  })
})
