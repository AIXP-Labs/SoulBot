/** @vitest-environment jsdom */

// alpha.94 (04 series doc 221, production cache/5): the turn ended after the model streamed a first `:::answer` and wrote the
// final_answer.txt / evidence.txt references before any commit; the host recovery re-streamed the answer in the same agent message
// (the recovery prompt is a synthetic user event, skipped by the history rebuild) and the chat showed TWO final cards. One run has one
// final answer: the last stream counts (as the gate text already did) and the last reference to a write-once file wins.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import type { EngineBlock } from '@/types'

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(props: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(ChatMessage, props)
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

const START = Date.UTC(2026, 8, 23, 21, 49, 0) / 1000
const END = START + 780
const iso = (s: number) => new Date(s * 1000).toISOString()

function eb(kind: string, file: string, text: string, at: number): EngineBlock {
  return { kind, file: `_public/${file}`, text, sha256: 'a'.repeat(64), mtime: iso(at) } as unknown as EngineBlock
}

const refBlocks = new Map<string, EngineBlock>([
  ['5/node.09.Engine.execute-report.v1.txt', eb('node', 'node.09.Engine.execute-report.v1.txt', fx.engine_node, START + 600)],
  ['5/final_answer.txt', eb('final', 'final_answer.txt', fx.final, START + 760)],
  ['5/evidence.txt', eb('evidence', 'evidence.txt', fx.evidence, START + 761)],
])
const REPORT_REF = '⟦engine:5/node.09.Engine.execute-report.v1.txt⟧\n'
const FIRST = ':::answer Engine.final-answer\n## 🔮 占卜结果\n\n以下为完整的卦象、解读、建议与保存回执。\n:::\n\n⟦engine:5/final_answer.txt⟧\n\n⟦engine:5/evidence.txt⟧\n'
const SECOND = ':::answer Engine.final-answer\n# 易经占卜｜这个月能否发布\n\n**本月不宜发布。**\n:::\n\n⟦engine:5/final_answer.txt⟧\n\n⟦engine:5/evidence.txt⟧\n'
const finals = (el: Element) => el.querySelectorAll('[data-testid="eb-live-final"]')
const evidences = (el: Element) => [...el.querySelectorAll('.eb')].filter(e => e.getAttribute('data-type') === 'evidence')

describe('alpha.94: one final card per run', () => {
  it('a re-streamed answer after a host recovery renders one final card, from the last stream and the last reference', () => {
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: REPORT_REF + FIRST + SECOND, timestamp: START, endTimestamp: END, refBlocks })
    expect(finals(el)).toHaveLength(1)
    const card = finals(el)[0]!
    expect(card.querySelector('[data-testid="eb-fallback"]')).toBeNull()   // the model's own (last) reference carries it
    expect(card.querySelector('[data-testid="eb-final-body"]')?.textContent).toContain('卦象方向上支持「换」')   // the engine's final block
    expect(el.textContent).not.toContain('以下为完整的卦象、解读、建议与保存回执')   // the abandoned first stream is not shown
    expect(evidences(el)).toHaveLength(1)
    const order = [...el.querySelectorAll('.eb')].map(e => e.getAttribute('data-type'))
    expect(order.indexOf('final')).toBeLessThan(order.indexOf('evidence'))
  })

  it('a single stream with its references renders as before', () => {
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: REPORT_REF + SECOND, timestamp: START, endTimestamp: END, refBlocks })
    expect(finals(el)).toHaveLength(1)
    expect(finals(el)[0]!.querySelector('[data-testid="eb-fallback"]')).toBeNull()
    expect(evidences(el)).toHaveLength(1)
  })

  it('an answer streamed once but referenced twice (the engine-driven line and the model\'s own) still renders one final card', () => {
    const text = REPORT_REF + ':::answer Engine.final-answer\n# 终答\n:::\n⟦engine:5/final_answer.txt⟧\n后记。\n⟦engine:5/final_answer.txt⟧\n⟦engine:5/evidence.txt⟧\n'
    const el = mount({ type: 'agent', author: 'Soul_Agent', text, timestamp: START, endTimestamp: END, refBlocks })
    expect(finals(el)).toHaveLength(1)
    expect(el.textContent).toContain('后记。')
  })
})
