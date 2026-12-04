/** @vitest-environment jsdom */

// alpha.25 cards (04 series doc 47): the detailed PLAN card, gate advice at body size, the ⏸ pause card, the run-ended
// card with the rejected gate and the landed report, and folded reasoning in ChatMessage.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import { parseEngineBlock } from '@/utils/engineBlocks'

// the chip labels follow the browser language (doc 55); these assertions are written in Chinese
Object.defineProperty(navigator, 'language', { value: 'zh-CN', configurable: true })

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

describe('EngineBlockCard alpha.25', () => {
  it('renders the PLAN with every field, the full planned_action and the folded contract lines', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.plan) })
    expect(el.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    expect(el.querySelector('.eb-state')?.textContent).toBe('resume fresh')
    const grid = el.querySelector('[data-testid="eb-plan-grid"]')?.textContent ?? ''
    expect(grid).toContain('kind')
    expect(grid).toContain('business')
    expect(grid).toContain('execute_mode')
    expect(grid).toContain('inline')
    expect(grid).not.toContain('User_Language')   // the language row is gone (user 2026-09-11)
    expect(el.querySelector('[data-testid="eb-plan-action"]')?.textContent).toContain('三枚铜钱起卦法（Python secrets 真随机）：MUST run cast_hexagram.py')
    expect(el.querySelector('[data-testid="eb-plan-contract"]')).toBeNull()   // alpha.27 R2: no contract lines
    expect(el.querySelector('[data-testid="eb-plan-axiom"]')?.textContent).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')   // alpha.29
    expect(el.querySelector('[data-testid="eb-plan-axiom"] a.eb-hsaw')?.getAttribute('href')).toBe('https://hsaw.dev')
  })

  it('shows the advice and the how-to-reply line inside the gate text, as written (doc 107)', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.menu), answerable: true, gateState: 'WAITING_USER' })
    const text = el.querySelector('[data-testid="eb-gate-text"]')?.textContent ?? ''
    expect(text).toContain('非约束性建议')
    expect(text).toContain('回复编号、选项名或 intent')
    expect(text.indexOf('非约束性建议')).toBeLessThan(text.indexOf('回复编号'))
    expect(el.querySelector('.eb-closing')).toBeNull()
    expect(el.querySelector('[data-testid="eb-advice"]')).toBeNull()
  })

  it('renders the ⏸ pause card with the waiting state, the landed report and the next line', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.pause) })
    expect(el.querySelector('.eb')?.getAttribute('data-status')).toBe('WAITING_USER')
    expect(el.querySelector('[data-testid="eb-state"]')?.textContent).toBe('⏸ WAITING_USER')
    expect(el.querySelector('[data-testid="eb-audit"]')?.textContent).toContain('gate q002-31234063')
    expect(el.querySelector('[data-testid="eb-report"] table')).not.toBeNull()
    expect(el.querySelector('[data-testid="eb-messages"]')?.textContent).toContain('连续性提示')
    expect(el.querySelector('.eb-next')?.textContent).toContain('waiting for the human decision on gate q002-31234063')
  })

  it('renders the run-ended card with reason, answer, the rejected gate question + options and the landed report', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.ended_rejection) })
    expect(el.querySelector('.eb')?.getAttribute('data-type')).toBe('ended')
    expect(el.querySelector('.eb-head .eb-robot')?.textContent).toBe('🤖')
    expect(el.querySelector('[data-testid="eb-ended-meta"]')?.textContent).toContain('reason confirm rejected at gate q002-31234063')
    expect(el.querySelector('[data-testid="eb-ended-meta"]')?.textContent).toContain('user response 5')
    const question = el.querySelector('[data-testid="eb-question"]')
    expect(question?.querySelector('.eb-body')?.textContent).toContain('重复占卜守卫')
    expect(question?.querySelectorAll('li')).toHaveLength(5)
    expect(question?.querySelector('li.chosen')?.textContent).toContain('取消，本次不占卜')
    expect(el.querySelector('[data-testid="eb-messages"]')?.textContent).toContain('连续性提示')
    expect(el.querySelector('[data-testid="eb-report"] table')).not.toBeNull()
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('⚠️AI生成内容')
  })
})

describe('ChatMessage folded reasoning (doc 50)', () => {
  it('folds each reasoning segment in place, collapsed by default, with the chip as its title row', () => {
    const closed = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: `:::thinking\n我先读入口。\n:::\n已读取。${fx.plan}` })
    const details = closed.querySelector<HTMLDetailsElement>('[data-testid="msg-thinking"]')
    expect(details).not.toBeNull()
    expect(details!.open).toBe(false)
    expect(details!.classList.contains('live')).toBe(false)
    expect(details!.querySelector('[data-testid="msg-thinking-chip"]')?.textContent).toContain('思考 6 字')
    expect(details!.querySelector('.msg-thinking-body')?.textContent).toContain('我先读入口')
    expect(details!.querySelector('.msg-thinking-cursor')).toBeNull()
    details!.open = true
    expect(details!.open).toBe(true)
    expect(closed.querySelector('.msg-segments > .markdown-body')?.textContent).toContain('已读取')
    expect(closed.querySelector('.msg-segments > .eb')?.getAttribute('data-type')).toBe('plan')
  })

  it('animates the title row and shows a cursor while the model is still thinking', () => {
    const streaming = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: ':::thinking\n还在想', streaming: true })
    const live = streaming.querySelector<HTMLDetailsElement>('[data-testid="msg-thinking"]')
    expect(live!.classList.contains('live')).toBe(true)
    expect(live!.open).toBe(false)
    expect(live!.querySelector('[data-testid="msg-thinking-chip"]')?.textContent).toContain('思考中')
    expect(live!.querySelector('.msg-thinking-dots')).not.toBeNull()
    expect(live!.querySelector('.msg-thinking-cursor')).not.toBeNull()
  })
})

describe('EngineBlockCard cross-check mark (doc 51)', () => {
  it('shows 已核对 or 不一致 when the forwarded copy was compared with the engine file, nothing otherwise', () => {
    const ok = mount(EngineBlockCard, { block: parseEngineBlock(fx.node), verified: { state: 'match', file: '_public/node.05.CastHexagram.v1.txt', sha256: 'c'.repeat(64) } })
    expect(ok.querySelector('[data-testid="eb-verified"]')).toBeNull()   // alpha.44 (user 2026-09-14): a matching copy shows no chip; only a mismatch is flagged
    const bad = mount(EngineBlockCard, { block: parseEngineBlock(fx.menu), verified: { state: 'mismatch', file: '_public/menu.q002-70ad2008.txt', sha256: 'e'.repeat(64) } })
    expect(bad.querySelector('[data-testid="eb-verified"]')?.textContent).toBe('△ 与引擎原文不一致')
    expect(bad.querySelector('[data-testid="eb-verified"]')?.classList.contains('mismatch')).toBe(true)
    expect(mount(EngineBlockCard, { block: parseEngineBlock(fx.plan) }).querySelector('[data-testid="eb-verified"]')).toBeNull()
  })
})
