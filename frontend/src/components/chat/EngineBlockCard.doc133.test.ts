/** @vitest-environment jsdom */

// doc 133 (user 「node info 中的 Node Message / Report / Explain 等指示词要明显显示」): the section labels of a node card are
// visible chips (eb-section-label) rather than faint captions, and they read "User Message" / "Report" / "Explain"
// (alpha.93, doc 218: the section was "Node Message"; this fixture keeps the old block label, which still parses).
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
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

const NODE = [
  '━━━━━━━━━━ [5/9] CastHexagram ━━━━━━━━━━',
  '**Node State: [5/9] CastHexagram (inline) ✓ COMMITTED**',
  '**For Audit:** completeness 1/1 · tc=0 · sha256 46756046c1646211 · committed 2026-09-11T01:21:18.256Z · elapsed 1000 ms · gate N/A · visit 1 · executor inline',
  '**Node Message:**', '', '消息正文。', '',
  '**Report:**', '', '报告正文。', '',
  '**Explain:**', '', '解释正文。', '',
  '**Axiom Governance:**', '- Next: InterpretHexagram',
  '━━━━━━━━━━ end [5/9] CastHexagram ━━━━━━━━━━',
].join('\n')

describe('doc 133: section labels are visible chips', () => {
  it('marks User Message / Report / Explain with eb-section-label and keeps the words', () => {
    const block = parseEngineBlock(NODE)
    expect(block).toBeTruthy()
    const el = mount(EngineBlockCard, { block })
    const labels = Array.from(el.querySelectorAll('.eb-label.eb-section-label')).map(n => n.textContent?.trim())
    expect(labels).toEqual(['User Message', 'Report', 'Explain'])
    for (const testid of ['eb-messages', 'eb-report', 'eb-explain']) {
      const section = el.querySelector(`[data-testid="${testid}"]`)!
      expect(section.querySelector('.eb-label')!.classList.contains('eb-section-label')).toBe(true)
    }
    expect(el.querySelectorAll('.eb-section-label').length).toBe(3)   // only the three text sections carry the chip style
  })
})
