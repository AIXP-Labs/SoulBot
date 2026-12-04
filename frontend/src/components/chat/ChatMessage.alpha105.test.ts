/** @vitest-environment jsdom */

// alpha.105 (04 series doc 259 §1 / spec §3.1): the supply question of an interrupted run is written as `menu.supply-N.txt`
// (question id `supply-N`, source `supply_doubt`) and the restart question as `menu.restart-N.txt` (`restart-N`, `restart_doubt`);
// the chat recognises both like a gate menu (`menu.q….txt`) and the stop question (`menu.stop-N.txt`) - the decision card takes its
// state from the engine view's `gate_state` and is ordered after the node info it rests on. Any other `menu.*` name is not a menu.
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

// the engine's menu layout (fixture of the gate menu) with the question id and source replaced - the node stays CastHexagram
function menuText(qid: string, source: string): string {
  return fx.menu.replace(/q002-70ad2008/g, qid).replace('source: user_gate', `source: ${source}`)
}
const NODE_TEXT = '\n■ NODE — [5/9] CastHexagram\n· Node State: COMMITTED\n'

function menu(qid: string, source: string, gateState: string): Map<string, EngineBlock> {
  return new Map<string, EngineBlock>([
    [`43/menu.${qid}.txt`, eb('menu', `_public/menu.${qid}.txt`, menuText(qid, source), { question_id: qid, gate_state: gateState })],
  ])
}

describe.each([
  ['supply-1', 'supply_doubt'],
  ['restart-1', 'restart_doubt'],
])('%s question menu (alpha.105)', (qid, source) => {
  it('renders the decision card as waiting while the engine view says WAITING_USER', () => {
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: `模型供给中断，请你决定。\n\n⟦engine:43/menu.${qid}.txt⟧\n`, answerable: true, refBlocks: menu(qid, source, 'WAITING_USER'),
    })
    const cards = el.querySelectorAll('.eb[data-type="gate"]')
    expect(cards).toHaveLength(1)
    expect(cards[0]!.getAttribute('data-status')).toBe('WAITING_USER')
    expect(cards[0]!.textContent).toContain(qid)
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })

  it.each(['ANSWERED', 'TERMINATED'])('is no longer waiting once the engine view says %s', (gateState) => {
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: `⟦engine:43/menu.${qid}.txt⟧\n`, answerable: true, refBlocks: menu(qid, source, gateState),
    })
    const card = el.querySelector('.eb[data-type="gate"]')!
    expect(card).not.toBeNull()
    expect(card.getAttribute('data-status')).toBe(gateState)
  })

  it('orders the decision card after the node info it rests on, like a gate menu (MENU_FILE_RE)', () => {
    const refBlocks = menu(qid, source, 'WAITING_USER')
    refBlocks.set('43/node.05.CastHexagram.v1.txt', eb('node', '_public/node.05.CastHexagram.v1.txt', NODE_TEXT, { node: 'CastHexagram' }))
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: `⟦engine:43/menu.${qid}.txt⟧\n⟦engine:43/node.05.CastHexagram.v1.txt⟧\n`, answerable: true, refBlocks,
    })
    const types = Array.from(el.querySelectorAll('.eb')).map(card => card.getAttribute('data-type'))
    expect(types).toEqual(['node', 'gate'])
  })
})

describe('other menu names (alpha.105)', () => {
  it('does not take menu.supplyx.txt for a menu: the card is not anchored after the node info', () => {
    const refBlocks = menu('supplyx', 'supply_doubt', 'WAITING_USER')
    refBlocks.set('43/node.05.CastHexagram.v1.txt', eb('node', '_public/node.05.CastHexagram.v1.txt', NODE_TEXT, { node: 'CastHexagram' }))
    const el = mount(ChatMessage, {
      type: 'agent', author: 'Soul_Agent', text: '⟦engine:43/menu.supplyx.txt⟧\n⟦engine:43/node.05.CastHexagram.v1.txt⟧\n', answerable: true, refBlocks,
    })
    const types = Array.from(el.querySelectorAll('.eb')).map(card => card.getAttribute('data-type'))
    expect(types).toEqual(['gate', 'node'])   // streamed order kept: no MENU_FILE_RE match, so no gate anchor
  })
})
