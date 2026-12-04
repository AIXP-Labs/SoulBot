/** @vitest-environment jsdom */

// Doc 62 A5 → alpha.44 (04 series doc 84, user 「所有内容改为真流式」): the texts a node streams open ONE live node card at the
// first fence, show as they arrive (Node Message / Report / Explain, nothing folded) and complete when the node's engine
// block arrives; the streamed business lead opens the final answer card the same way. The standalone 📝 card is gone.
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
  return { kind, file, text, sha256: 'a'.repeat(64), mtime: '2026-09-14T00:00:00Z', ...extra } as unknown as EngineBlock
}

const PLAN_START = [
  '·····', '', '▶ NEXT-NODE PLAN — [3/18] Start', 'node=Start · kind=business · execute_mode=inline · visit=1 · resume=fresh',
  'planned_action=[ASSERT] NLU executed. | 确认输入。', 'User_Language=中文', 'Thought_Output_MUST_USE=中文',
  '🍁AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev', '', '·····',
].join('\n')

const before = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0

describe('live node card (alpha.44)', () => {
  it('opens a node card at the first streamed text and shows the Report as it streams', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '已读取。\n:::report Start\n输入校验**全项通过**。\n\n- (A) 通过', streaming: true })
    const card = el.querySelector('[data-testid="eb-live-node"]')
    expect(card).not.toBeNull()
    expect(card!.querySelector('.eb-title')?.textContent).toBe('Start')
    expect(card!.querySelector('[data-testid="eb-live-state"]')?.textContent).toContain('writing')
    expect(card!.querySelector('[data-testid="eb-report"] .eb-body strong')?.textContent).toBe('全项通过')
    expect(card!.querySelector('[data-testid="eb-report"] > .eb-label')?.textContent).toContain('Report')
    expect(card!.querySelector('[data-testid="eb-live-tail"]')?.textContent).toContain('awaiting the commit')
    expect(card!.querySelector('[data-testid="eb-audit"]')).toBeNull()
    expect(el.querySelector('[data-testid="msg-report"]')).toBeNull()
    expect(el.textContent).not.toContain(':::')
  })

  it('takes its identity from the PLAN that came before and shows message, report and explain in arrival order, unfolded', () => {
    const refBlocks = new Map<string, EngineBlock>([['27/plan.03.Start.v1.txt', eb('plan', 'plan.03.Start.v1.txt', PLAN_START)]])
    const text = '⟦engine:27/plan.03.Start.v1.txt⟧\n\n:::message Start\n💡 下一步建议\n\n1. 查看基本面\n:::\n:::report Start\n**输入已确认。**\n:::\n:::explain Start\n本节点确认输入。\n:::\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, refBlocks })
    const card = el.querySelector('[data-testid="eb-live-node"]')!
    expect(card.querySelector('.eb-title')?.textContent).toBe('[3/18] Start')
    expect(card.textContent).toContain('· inline')
    const msg = card.querySelector('[data-testid="eb-messages"]')!, rep = card.querySelector('[data-testid="eb-report"]')!, exp = card.querySelector('[data-testid="eb-explain"]')!
    expect(msg.textContent).toContain('下一步建议')
    expect(rep.querySelector('strong')?.textContent).toBe('输入已确认。')
    expect(exp.textContent).toContain('本节点确认输入')
    expect(before(msg, rep) && before(rep, exp)).toBe(true)
    expect(card.querySelectorAll('details')).toHaveLength(0)   // nothing folds (user: report / explain 不必折叠)
    expect(el.querySelectorAll('.eb[data-type="plan"]')).toHaveLength(1)   // the PLAN card itself stays
  })

  it('completes the card with the engine block: committed texts, facts at the tail, no draft toggle when the stream matches', () => {
    const refBlocks = new Map<string, EngineBlock>([['27/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node)]])
    const text = ':::report CastHexagram\n起卦得**雷地豫**䷏16（静卦）。\n:::\n\n⟦engine:27/node.05.CastHexagram.v1.txt⟧\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, refBlocks })
    expect(el.querySelectorAll('[data-testid="eb-live-node"]')).toHaveLength(1)
    const card = el.querySelector('[data-testid="eb-live-node"]')!
    expect(card.querySelector('[data-testid="eb-live-state"]')).toBeNull()
    expect(card.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
    expect(card.querySelector('[data-testid="eb-state"]')).toBeNull()   // COMMITTED is not written
    expect(card.querySelector('[data-testid="eb-messages"]')?.textContent).toContain('三枚铜钱起卦结果')
    expect(card.querySelector('[data-testid="eb-request"]')?.textContent).toContain('我该不该在今年换工作')
    expect(card.querySelector('[data-testid="eb-report"] table')).not.toBeNull()
    expect(card.querySelector('[data-testid="eb-draft-report"]')).toBeNull()
    const exp = card.querySelector('[data-testid="eb-explain"]')!, audit = card.querySelector('[data-testid="eb-audit"]')!, next = card.querySelector('.eb-next')!
    expect(before(exp, audit) && before(audit, next)).toBe(true)   // the engine's facts sit at the tail
    expect(card.querySelector('.eb-source')?.textContent).toContain('node.05.CastHexagram.v1.txt')
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()   // the reference was absorbed into the card
    expect(el.querySelectorAll('.eb[data-type="node"]')).toHaveLength(1)
  })

  it('keeps a differing streamed draft under a small toggle and shows the loading tail while the block is fetched', () => {
    const refBlocks = new Map<string, EngineBlock>([['27/node.05.CastHexagram.v1.txt', eb('node', 'node.05.CastHexagram.v1.txt', fx.node)]])
    const cut = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: ':::report CastHexagram\n完全不同的四千字报告正文……\n:::\n⟦engine:27/node.05.CastHexagram.v1.txt⟧\n', refBlocks })
    const draft = cut.querySelector('[data-testid="eb-draft-report"]') as HTMLDetailsElement | null
    expect(draft).not.toBeNull()
    expect(draft!.open).toBe(false)
    expect(draft!.textContent).toContain('完全不同的四千字报告正文')
    expect(cut.querySelector('[data-testid="eb-report"] .eb-body strong')?.textContent).toBe('雷地豫')   // the commit is the authority
    const pending = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: ':::report CastHexagram\n报告正文。\n:::\n⟦engine:27/node.05.CastHexagram.v1.txt⟧\n' })
    expect(pending.querySelector('[data-testid="eb-live-tail"]')?.textContent).toContain('loading the engine block')
    expect(pending.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
    expect(pending.querySelector('[data-testid="eb-report"]')?.textContent).toContain('报告正文。')
  })

  it('a sub node fence is covered by its sub receipt reference; a second visit starts a second card', () => {
    const text = ':::report DelegateAnalysis/analysis.FetchData\n取数完成。\n:::\n⟦engine:66/node.09.sub.analysis.FetchData.v1.txt⟧\n:::report DelegateAnalysis/analysis.FetchData\n第二次取数。\n:::\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text })
    const cards = el.querySelectorAll('[data-testid="eb-live-node"]')
    expect(cards).toHaveLength(2)
    expect(cards[0]!.querySelector('[data-testid="eb-live-tail"]')?.textContent).toContain('loading the engine block')
    expect(cards[1]!.querySelector('[data-testid="eb-live-tail"]')?.textContent).toContain('awaiting the commit')
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })
})

describe('live final answer card (alpha.44)', () => {
  it('opens the final answer card with the streamed lead and completes it with final_answer.txt', () => {
    const live = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: ':::answer Router.report\n结论先行：**报告已完整给出**。', streaming: true })
    const card = live.querySelector('[data-testid="eb-live-final"]')!
    expect(card).not.toBeNull()
    expect(card.getAttribute('data-type')).toBe('final')
    expect(card.querySelector('[data-testid="eb-live-state"]')?.textContent).toContain('writing')
    expect(card.querySelector('[data-testid="eb-final-body"] strong')?.textContent).toBe('报告已完整给出')
    expect(live.querySelector('[data-testid="eb-live-node"]')).toBeNull()   // the lead is not a node text
    const refBlocks = new Map<string, EngineBlock>([['21/final_answer.txt', eb('final', 'final_answer.txt', fx.final)]])
    const done = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: ':::answer Router.report\n结论先行。\n:::\n\n⟦engine:21/final_answer.txt⟧\n', refBlocks })
    expect(done.querySelectorAll('.eb[data-type="final"]')).toHaveLength(1)
    const final = done.querySelector('[data-testid="eb-live-final"]')!
    expect(final.querySelector('[data-testid="eb-live-state"]')).toBeNull()
    expect(final.querySelector('[data-testid="eb-footer"] a.eb-hsaw')).not.toBeNull()   // the composed answer with its footer
    expect(done.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })
})
