/** @vitest-environment jsdom */

// alpha.28 gate card (04 series doc 59): the explanation sits before the options, the advice box after them (jsdom is en-US).
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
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

describe('EngineBlockCard alpha.28', () => {
  it('renders the explanation, the options and the advice in the order the engine wrote them, as text (doc 107)', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.menu_alpha28), answerable: true, gateState: 'WAITING_USER' })
    const text = el.querySelector('[data-testid="eb-gate-text"]')?.textContent ?? ''
    expect(text).toContain('说明: 这道门决定是查看既往记录还是重新起卦')
    expect(text).toContain('建议: 建议先看最近一次记录')
    expect(text.indexOf('仍然重新起卦')).toBeLessThan(text.indexOf('说明: 这道门决定'))
    expect(text.indexOf('说明: 这道门决定')).toBeLessThan(text.indexOf('建议: 建议先看'))
    expect(el.querySelector('[data-testid="eb-gate-explanation"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-gate-advice"]')).toBeNull()
    expect(el.querySelector('.eb-options')).toBeNull()
    expect(el.querySelector('[data-testid="eb-footer"]')?.textContent).toContain('⚓Align Axiom 0')
    const parsed = parseEngineBlock(fx.menu_alpha28)   // the fields are still parsed for the ordering / cross-check logic
    expect(parsed.gate?.explanation).toContain('这道门决定是查看既往记录还是重新起卦')
    expect(parsed.gate?.advice).toContain('建议先看最近一次记录')
    expect(parsed.gate?.recommendation).toBe('show_record_20260910_190514')
  })

  it('renders older menus the same way', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.menu), answerable: true, gateState: 'WAITING_USER' })
    expect(el.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('起卦前请您裁决')
    expect(el.querySelectorAll('button')).toHaveLength(0)
  })
})
