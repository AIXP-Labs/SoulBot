/** @vitest-environment jsdom */

// Doc 61 option 1: the evidence appendix renders as a one-line provenance footnote; the appendix opens on click. jsdom is en-US.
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

describe('evidence footnote', () => {
  it('folds the appendix into one provenance line, closed by default, with the sections behind it', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.evidence) })
    expect(el.querySelector('.eb')?.classList.contains('eb-footnote')).toBe(true)
    const details = el.querySelector('[data-testid="eb-evidence-footnote"]') as HTMLDetailsElement | null
    expect(details).not.toBeNull()
    expect(details!.open).toBe(false)
    const line = details!.querySelector('.eb-evidence-summary')?.textContent?.replace(/\s+/g, ' ').trim()
    expect(line).toBe('🧾 Evidence · 9 nodes · 3/3 tool outputs hashed · 1 artifacts · 1 sources · governance MATCH · anomalies 5 · ledger 01234567')
    const sections = details!.querySelectorAll('[data-testid="eb-evidence-sections"] .ev-section')
    expect(sections).toHaveLength(5)   // the full appendix is still there, as a plain list per section
    expect(sections[0]!.querySelector('.ev-title')?.textContent).toBe('Tool outputs')
    expect(sections[0]!.querySelector('li')?.textContent).toBe('CastHexagram · python_tool_run · CastHexagram.1.out · sha 9a9f5cbd · 1.7 KB · exit 0 · engine-hashed')
    expect(sections[1]!.querySelector('li')?.textContent).toBe('record.json · sha 934eb15f · SaveRecord')
    expect(sections[1]!.querySelector('li')?.getAttribute('title')).toBe('D:/x/record.json · sha 934eb15f1863c55e · SaveRecord')
    expect(details!.querySelector('.eb-meta')).toBeNull()   // no duplicated summary line inside
    expect(details!.querySelector('.eb-disclosure')?.textContent).toContain('AI 生成内容')
    expect(el.querySelector('.eb-head')).toBeNull()   // no badge / title row: it is a footnote, not a card
  })

  it('labels the line in the browser language', () => {
    Object.defineProperty(navigator, 'language', { value: 'zh-CN', configurable: true })
    try {
      const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.evidence) })
      expect(el.querySelector('.eb-evidence-summary')?.textContent).toContain('证据 · 9 节点 · 3/3 工具输出已哈希 · 1 产物 · 1 来源 · 治理 MATCH · 异常 5 · 账本 01234567')
    } finally {
      Object.defineProperty(navigator, 'language', { value: 'en-US', configurable: true })
    }
  })
})
