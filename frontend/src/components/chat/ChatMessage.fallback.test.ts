/** @vitest-environment jsdom */

// doc 107 (doc 105 §5 #2; user 「模型漏转发引用时从引擎视图兜底」): a live card whose engine block never arrived in the message is
// completed from the engine view's blocks of the same run written during this turn (production cache/73: the model forgot
// node.13 and plan.14 after a cut reply and the FundamentalAnalysis card read 等待提交 forever). The model's own reference still
// wins; a block from another turn of the same run is never used; the card says its block came from the engine view.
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

const START = Date.UTC(2026, 8, 15, 4, 36, 0) / 1000   // the turn: 04:36:00 → 04:46:00
const END = START + 600
const iso = (s: number) => new Date(s * 1000).toISOString()

/** the engine view names its files `_public/<name>`; the reference map keys them `<cache>/<name>` (refBlocks.refKey) */
function eb(kind: string, file: string, text: string, at: number, extra: Record<string, unknown> = {}): EngineBlock {
  return { kind, file: `_public/${file}`, text, sha256: 'a'.repeat(64), mtime: iso(at), ...extra } as unknown as EngineBlock
}

const NLU_REF = '⟦engine:21/node.04.NLU.v1.txt⟧\n'   // the message names its run through any reference
const STREAMED = ':::message CastHexagram\n三枚铜钱起卦结果：起卦值 8 8 8 7 8 8。\n:::\n\n:::report CastHexagram\n起卦得雷地豫。\n:::\n'
const types = (el: Element) => [...el.querySelectorAll('.eb')].map(e => `${e.getAttribute('data-type')}:${e.getAttribute('data-testid') ?? 'ref'}`)

describe('engine-view fallback for a live card (doc 107)', () => {
  it('completes the node card from the engine view, inserts its PLAN before it, and says where they came from', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/plan.05.CastHexagram.v1.txt', eb('plan', 'plan.05.CastHexagram.v1.txt', fx.plan, START + 100)],
      ['21/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node, START + 400)],
    ])
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: NLU_REF + STREAMED, timestamp: START, endTimestamp: END, refBlocks })
    expect(types(el)).toEqual(['plan:eb-fallback-plan', 'node:eb-live-node'])
    const plan = el.querySelector('[data-testid="eb-fallback-plan"]')!
    expect(plan.querySelector('[data-testid="eb-fallback"]')?.textContent).toContain('not forwarded by the model')
    expect(plan.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    expect(plan.querySelector('.eb-source')?.textContent).toContain('plan.05.CastHexagram.v1.txt')
    const node = el.querySelector('[data-testid="eb-live-node"]')!
    expect(node.querySelector('[data-testid="eb-fallback"]')?.textContent).toContain('not forwarded by the model')
    expect(node.getAttribute('data-status')).toBe('COMMITTED')
    expect(node.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    expect(node.textContent).toContain('雷地豫')
    expect(node.querySelector('[data-testid="eb-audit"]')?.textContent).toContain('sha 46756046c1646211')
    expect(node.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
    expect(node.querySelector('[data-testid="eb-live-state"]')).toBeNull()
    expect(node.querySelector('.eb-source')?.textContent).toContain('node.05.CastHexagram.v1.txt')
    expect(el.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('node.04.NLU')   // the reference itself is untouched
  })

  it('does not use a block written outside this turn (the same run continues after a gate answer)', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/plan.05.CastHexagram.v1.txt', eb('plan', 'plan.05.CastHexagram.v1.txt', fx.plan, START - 120)],
      ['21/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node, END + 120)],
    ])
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: NLU_REF + STREAMED, timestamp: START, endTimestamp: END, refBlocks })
    expect(types(el)).toEqual(['node:eb-live-node'])
    const node = el.querySelector('[data-testid="eb-live-node"]')!
    expect(node.querySelector('[data-testid="eb-fallback"]')).toBeNull()
    expect(node.querySelector('[data-testid="eb-live-tail"]')?.textContent).toContain('awaiting the commit')
  })

  it('prefers the ⏸ pause block of this turn over the node block of the next turn, and completes a gate from its menu', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/pause.05.CastHexagram.q002-70ad2008.v1.txt', eb('pause', 'pause.05.CastHexagram.q002-70ad2008.v1.txt', fx.pause, START + 300)],
      ['21/menu.q002-70ad2008.txt', eb('menu', 'menu.q002-70ad2008.txt', fx.menu, START + 301, { question_id: 'q002-70ad2008', gate_state: 'WAITING_USER' })],
      ['21/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node, END + 900)],
    ])
    const gate = ':::gate CastHexagram\n要重新起卦吗？\n· 说明: 守卫。\n· 建议: 建议 1。\n1. 查看最近一次既往记录（建议）\n不重新起卦。\n2. 仍然重新起卦\n重起。\n3. 取消本次占卜\n结束。\n· 请回复编号。\n:::\n'
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: NLU_REF + STREAMED + '\n' + gate, timestamp: START, endTimestamp: END, refBlocks, answerable: true })
    expect(types(el)).toEqual(['node:eb-live-node', 'gate:eb-live-gate'])
    const node = el.querySelector('[data-testid="eb-live-node"]')!
    expect(node.textContent).toContain('WAITING_USER')
    expect(node.querySelector('.eb-source')?.textContent).toContain('pause.05.CastHexagram.q002-70ad2008.v1.txt')
    const card = el.querySelector('[data-testid="eb-live-gate"]')!
    expect(card.querySelector('[data-testid="eb-fallback"]')).not.toBeNull()
    expect(card.textContent).toContain('question q002-70ad2008')
    expect(card.getAttribute('data-status')).toBe('WAITING_USER')
    expect(card.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('仍然重新起卦——请为我掷三枚铜钱')
    expect(card.querySelector('[data-testid="eb-gate-text"]')?.textContent).not.toContain('不重新起卦。')
    expect(card.querySelector('[data-testid="eb-unbound-gate"]')?.textContent).toContain('不重新起卦。')
    expect(card.querySelector('[data-testid="eb-live-state"]')).toBeNull()
  })

  it('the model\'s own reference wins, wherever it sits, and nothing is shown twice', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/plan.05.CastHexagram.v1.txt', eb('plan', 'plan.05.CastHexagram.v1.txt', fx.plan, START + 100)],
      ['21/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node, START + 400)],
    ])
    const text = '⟦engine:21/plan.05.CastHexagram.v1.txt⟧\n' + STREAMED + '\n后记。\n⟦engine:21/node.05.CastHexagram.v1.txt⟧\n'
    const el = mount({ type: 'agent', author: 'Soul_Agent', text, timestamp: START, endTimestamp: END, refBlocks })
    expect(types(el)).toEqual(['plan:ref', 'node:eb-live-node'])
    expect(el.querySelectorAll('[data-testid="eb-fallback"]')).toHaveLength(0)
    expect(el.querySelector('[data-testid="eb-live-node"]')?.getAttribute('data-status')).toBe('COMMITTED')
  })

  it('a sub-node card and its SUB PLAN (production cache/73: node.13 / plan.14) carry the label too', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/plan.04.sub.helper.H1.v1.txt', eb('plan', 'plan.04.sub.helper.H1.v1.txt', fx.subplan, START + 100)],
      ['21/node.04.sub.helper.H1.v1.txt', eb('sub', 'node.04.sub.helper.H1.v1.txt', fx.sub, START + 200)],
    ])
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: NLU_REF + ':::message Mod/helper.H1\n第一段结论。\n:::\n', timestamp: START, endTimestamp: END, refBlocks })
    expect(types(el)).toEqual(['subplan:eb-fallback-plan', 'sub:eb-live-node'])
    expect(el.querySelector('[data-testid="eb-fallback-plan"] [data-testid="eb-fallback"]')).not.toBeNull()
    const node = el.querySelector('[data-testid="eb-live-node"]')!
    expect(node.querySelector('[data-testid="eb-fallback"]')).not.toBeNull()
    expect(node.textContent).toContain('COMMITTED')
    expect(node.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
  })

  it('completes the final answer card from final_answer.txt', () => {
    const refBlocks = new Map<string, EngineBlock>([['21/final_answer.txt', eb('final', 'final_answer.txt', fx.final, START + 550)]])
    const el = mount({ type: 'agent', author: 'Soul_Agent', text: NLU_REF + ':::answer final\n以下是本次占卜的完整结果。\n:::\n', timestamp: START, endTimestamp: END, refBlocks })
    const card = el.querySelector('[data-testid="eb-live-final"]')!
    expect(card.querySelector('[data-testid="eb-fallback"]')).not.toBeNull()
    expect(card.querySelector('[data-testid="eb-live-state"]')).toBeNull()
    expect(card.querySelector('[data-testid="eb-final-body"]')?.textContent).toContain('卦象方向上支持「换」')
    expect(card.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('⚓Align Axiom 0')
  })

  it('a streaming message without any reference yet uses the live poll\'s cache; without it there is no fallback', () => {
    const now = Math.floor(Date.now() / 1000)
    const refBlocks = new Map<string, EngineBlock>([['21/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node, now)]])
    const live = mount({ type: 'agent', author: 'Soul_Agent', text: STREAMED, streaming: true, timestamp: now - 30, refBlocks, liveCache: '21' })
    expect(live.querySelector('[data-testid="eb-live-node"] [data-testid="eb-fallback"]')).not.toBeNull()
    const other = mount({ type: 'agent', author: 'Soul_Agent', text: STREAMED, streaming: true, timestamp: now - 30, refBlocks, liveCache: '22' })   // another run's poll
    expect(other.querySelector('[data-testid="eb-fallback"]')).toBeNull()
    const none = mount({ type: 'agent', author: 'Soul_Agent', text: STREAMED, streaming: true, timestamp: now - 30, refBlocks })
    expect(none.querySelector('[data-testid="eb-fallback"]')).toBeNull()
    expect(none.querySelector('[data-testid="eb-live-tail"]')?.textContent).toContain('awaiting the commit')
  })
})
