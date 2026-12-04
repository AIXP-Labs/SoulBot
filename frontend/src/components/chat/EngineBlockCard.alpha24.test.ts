/** @vitest-environment jsdom */

// alpha.24 cards (04 series doc 46): the robot gate menu and the robot run-ended report show the 🤖 mark and the
// ⚠️ … ⚓ footer; the alpha.23 guarded menu still renders without them.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import { parseEngineBlock } from '@/utils/engineBlocks'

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

describe('EngineBlockCard alpha.24', () => {
  it('renders the robot gate menu with 🤖, the options as text (doc 107), recommendation and the localized footer', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.menu), answerable: true, gateState: 'WAITING_USER' })
    expect(el.querySelector('.eb')?.getAttribute('data-type')).toBe('gate')
    expect(el.querySelector('.eb-head .eb-robot')?.textContent).toBe('🤖')
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)
    expect(el.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('查看最近一次既往记录 [show_record_20260910_190514]')
    expect(el.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('recommendation: show_record_20260910_190514')
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
    expect(el.textContent).not.toContain('·····')
    expect(Array.from(el.querySelectorAll('.eb-closing')).some(n => n.textContent?.includes('Align Axiom'))).toBe(false)
  })

  it('renders the alpha.23 guarded menu without 🤖 or footer', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.menu_guarded_alpha23), answerable: false, gateState: 'ANSWERED' })
    expect(el.querySelector('.eb-head .eb-robot')).toBeNull()
    expect(el.querySelector('[data-testid="eb-footer"]')).toBeNull()
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)
    expect(parseEngineBlock(fx.menu_guarded_alpha23).gate?.options).toHaveLength(3)
  })

  it('renders the robot run-ended report with 🤖, reason and footer', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.ended) })
    expect(el.querySelector('.eb')?.getAttribute('data-type')).toBe('ended')
    expect(el.querySelector('.eb-badge')?.textContent).toBe('运行结束')
    expect(el.querySelector('.eb-head .eb-robot')?.textContent).toBe('🤖')
    expect(el.querySelector('.eb-title')?.textContent).toBe('A')
    expect(el.querySelector('[data-testid="eb-report"]')?.textContent).toContain('RUN_CANCELLED')
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('⚠️AI生成内容')
    const fatal = mount(EngineBlockCard, { block: parseEngineBlock(fx.ended_fatal) })
    expect(fatal.querySelector('.eb-anomalies li')?.textContent).toContain('ENTRY_NOT_FOUND')
    expect(fatal.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('AI-generated content')
  })
})

describe('ChatMessage with a robot gate', () => {
  it('shows the forwarded robot menu as one answerable gate card with its footer', () => {
    const text = `已读取引擎入口。${fx.plan}${fx.menu}`
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, answerable: true })
    const cards = el.querySelectorAll('.msg-segments > .eb')
    expect(Array.from(cards).map(c => c.getAttribute('data-type'))).toEqual(['plan', 'gate'])
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)   // doc 107: no buttons; the human answers in the reply box
    expect(el.querySelector('.eb[data-type="gate"]')?.getAttribute('data-status')).toBe('WAITING_USER')
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('⚓Align Axiom 0')
    expect(el.textContent).not.toContain('·····')
  })
})
