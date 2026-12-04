/** @vitest-environment jsdom */

// alpha.23 cards (04 series doc 45; v6.25.0 render_contract): the eight-part node info, the engine frame, the
// human_output_v5 final answer and the nine-line PLAN, rendered from the engine's own fixture blocks.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import { finalAnswerBlock, parseEngineBlock } from '@/utils/engineBlocks'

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

describe('EngineBlockCard alpha.23', () => {
  it('renders the node info: glyph state, For Audit with completeness / engine-hashed / gate, messages, quoted request, report, explain, governance', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.node) })
    expect(el.querySelector('.eb')?.getAttribute('data-format')).toBe('v6')
    expect(el.querySelector('.eb')?.getAttribute('data-status')).toBe('COMMITTED')
    expect(el.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    expect(el.querySelector('[data-testid="eb-state"]')).toBeNull()   // alpha.44 (user 2026-09-14): COMMITTED is not written in the head; data-status keeps it
    const audit = el.querySelector('[data-testid="eb-audit"]')?.textContent ?? ''
    expect(audit).toContain('completeness 5/5')
    expect(audit).toContain('sha 46756046c1646211')
    expect(audit).toContain('tool calls 4 (2 engine-hashed)')
    expect(audit).toContain('gate q002-70ad2008')
    expect(el.querySelectorAll('[data-testid="eb-messages"] .eb-body')).toHaveLength(1)
    expect(el.querySelector('[data-testid="eb-messages"] .eb-body')?.textContent).toContain('三枚铜钱起卦结果')
    expect(el.querySelectorAll('[data-testid="eb-messages"] li')).toHaveLength(2)
    expect(el.querySelector('[data-testid="eb-request"]')?.textContent).toContain('我该不该在今年换工作')
    expect(el.querySelector('[data-testid="eb-report"] .eb-body strong')?.textContent).toBe('雷地豫')
    expect(el.querySelector('[data-testid="eb-report"] table')).not.toBeNull()
    expect(el.querySelector('[data-testid="eb-report"] pre code')?.textContent).toContain('上爻 ━━╸ ╺━━')
    expect(el.querySelector('[data-testid="eb-explain"]')?.textContent).toContain('唯一上游')
    expect(el.querySelector('.eb-list code')?.textContent).toContain('yijing_history')
    expect(el.querySelector('.eb-anomalies li')?.textContent).toContain('SCRIPT_ABORT_MIDWAY_RECOVERED')
    expect(el.querySelector('.eb-next')?.textContent).toContain('InterpretHexagram (business)')
    // the signed ⚓ Axiom line closes the node card like the PLAN card (user 2026-09-11); no governance fold is left
    expect(el.querySelector('[data-testid="eb-governance"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-node-axiom"]')?.textContent).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')   // alpha.29
    expect(el.querySelector('[data-testid="eb-node-axiom"] a.eb-hsaw')?.getAttribute('href')).toBe('https://hsaw.dev')
    expect(el.querySelector('script')).toBeNull()
  })

  it('renders a degraded node with the ◐ glyph and hides N/A sections', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.node_degraded) })
    expect(el.querySelector('.eb')?.getAttribute('data-status')).toBe('DEGRADED')
    expect(el.querySelector('[data-testid="eb-state"]')?.textContent).toBe('◐ DEGRADED')
    expect(el.querySelector('[data-testid="eb-messages"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-explain"]')).toBeNull()
    expect(el.querySelector('.eb-anomalies')).toBeNull()
    expect(el.querySelector('[data-testid="eb-report"] .eb-body')?.textContent).toContain('记录已保存')
    expect(el.querySelector('.eb-head .eb-muted')?.textContent).toContain('main agent (AGENT_FALLBACK_INLINE)')
  })

  it('renders the engine frame with the 引擎节点 badge and no Node Message section', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.engine_node) })
    expect(el.querySelector('.eb-badge')?.textContent).toBe('引擎节点')
    expect(el.querySelector('.eb-title')?.textContent).toBe('[engine] Router.match')
    expect(el.querySelector('[data-testid="eb-messages"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-explain"]')?.textContent).toContain('两个同域候选')
    expect(el.querySelector('.eb')?.classList.contains('engine-kind')).toBe(true)
  })

  it('renders the PLAN with the language anchor', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.plan) })
    expect(el.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    expect(el.querySelector('.eb-action')?.textContent).toContain('三枚铜钱起卦法')
    // one meta line, no language row (user 2026-09-11); the anchor lines remain in the block text / engine view
    expect(el.querySelector('[data-testid="eb-language"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-plan-grid"]')?.textContent).toBe('kind business · execute_mode inline · visit 1')
    expect(el.textContent).not.toContain('User_Language')
  })

  it('renders the human_output_v5 final answer: 🤖, markdown body, localized footer', () => {
    const el = mount(EngineBlockCard, { block: finalAnswerBlock(fx.final) })
    expect(el.querySelector('.eb')?.getAttribute('data-type')).toBe('final')
    expect(el.querySelector('.eb-badge')?.textContent).toBe('终答')
    expect(el.querySelector('.eb-robot')).toBeNull()   // the 🤖 is in the title; the body is the answer as written
    expect(el.querySelector('.eb-title')?.textContent).toBe('🤖Final answer')   // jsdom is en-US
    expect(el.querySelector('[data-testid="eb-final-body"]')?.textContent?.trim().startsWith('🤖')).toBe(false)
    expect(el.querySelector('.eb-body h3')?.textContent).toBe('结论')
    expect(el.querySelector('.eb-body strong')?.textContent).toBe('支持')
    expect(el.querySelector('.eb-body')?.textContent).not.toContain('·····')
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
    expect(el.querySelector('[data-testid="eb-footer"] a.eb-hsaw')?.getAttribute('href')).toBe('https://hsaw.dev')   // alpha.27: HSAW.dev is a link
    const en = mount(EngineBlockCard, { block: finalAnswerBlock(fx.final_en) })
    expect(en.querySelector('[data-testid="eb-footer"]')?.textContent).toBe('⚠️AI-generated content ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
    const legacy = mount(EngineBlockCard, { block: finalAnswerBlock('\n以下是结果。\n') })
    expect(legacy.querySelector('.eb-robot')).toBeNull()
    expect(legacy.querySelector('[data-testid="eb-footer"]')).toBeNull()
  })

  it('renders the sub receipt with its order and next', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.sub) })
    expect(el.querySelector('summary')?.textContent).toContain('#0')
    expect(el.querySelector('.eb-title')?.textContent).toBe('[4/9] Mod/helper.H1')
    expect(el.querySelector('.eb-state')?.textContent).toBe('COMMITTED')
    expect(el.querySelector('.eb-body strong')?.textContent).toBe('强调')
    expect(el.querySelector('.eb-next')?.textContent).toContain('Mod/helper.H2')
  })
})

describe('ChatMessage with alpha.23 blocks', () => {
  it('turns a forwarded alpha.23 message into plan / node / gate / final cards with the markdown between them', () => {
    const text = `已路由。${fx.plan}${fx.node}${fx.menu}${fx.final}`
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, answerable: true })
    expect(el.querySelectorAll('.msg-segments > .markdown-body')).toHaveLength(1)
    const cards = el.querySelectorAll('.msg-segments > .eb')
    expect(Array.from(cards).map(c => c.getAttribute('data-type'))).toEqual(['plan', 'node', 'gate', 'final'])
    expect(el.textContent).not.toContain('·····')
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)   // doc 107: the options are text, no buttons
    expect(el.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('仍然重新起卦')
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('⚠️AI生成内容')
  })
})
