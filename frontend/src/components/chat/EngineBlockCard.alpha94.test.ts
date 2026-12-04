/** @vitest-environment jsdom */

// alpha.94 (04 series doc 220): the sub card shows the User Message section of a receipt that carries one, above its Report.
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

const RECEIPT = [
  '', '·····', '',
  '┈┈┈ [4.8] DelegateAnalysis/analysis.GenerateReport ┈┈┈', '',
  '**User Message:**', '', '# AVGO 完整分析报告', '', '基本面 **excellent**。', '',
  '**Report:**', '', '报告已生成。', '',
  'tc=6 | COMMITTED | sha=2ba6179a | → DelegateAnalysis', '',
  '·····', '',
].join('\n')

describe('alpha.94: the sub card shows the User Message', () => {
  it('renders the section with its label and the Markdown body, then the Report', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(RECEIPT) })
    const section = el.querySelector('[data-testid="eb-messages"]')!
    expect(section).toBeTruthy()
    expect(section.querySelector('.eb-section-label')?.textContent?.trim()).toBe('User Message')
    expect(section.querySelector('h1')?.textContent).toBe('AVGO 完整分析报告')
    expect(section.querySelector('strong')?.textContent).toBe('excellent')
    const labels = Array.from(el.querySelectorAll('.eb-section-label')).map(n => n.textContent?.trim())
    expect(labels).toEqual(['User Message', 'Report'])
    expect(el.textContent).toContain('报告已生成。')
    expect(el.textContent).toContain('tc 6')
  })

  it('a receipt without a message has no section and no Report chip (unchanged)', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.sub) })
    expect(el.querySelector('[data-testid="eb-messages"]')).toBeNull()
    expect(el.querySelectorAll('.eb-section-label')).toHaveLength(0)
    expect(el.textContent).toContain('第一段结论')
  })
})
