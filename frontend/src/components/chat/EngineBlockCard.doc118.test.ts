/** @vitest-environment jsdom */

// doc 118 (user 「explain 的渲染效果和 report 不一样，对齐 report 的渲染效果」): the Explain body of a node card renders exactly like the
// Report body - same Markdown chain (note paragraphs marked), same body classes, no muted / smaller / dotted styling of its own.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import ChatMessage from './ChatMessage.vue'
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

const NOTE = '重要提示：这一段是提示。'   // a note lead markNoteParagraphs recognises (doc 74 W5)
const NODE = [
  '━━━━━━━━━━ [5/9] CastHexagram ━━━━━━━━━━',
  '**Node State: [5/9] CastHexagram (inline) ✓ COMMITTED**',
  '**For Audit:** completeness 1/1 · tc=0 · sha256 46756046c1646211 · committed 2026-09-11T01:21:18.256Z · elapsed 1000 ms · gate N/A · visit 1 · executor inline',
  '**Report:**', '', '报告正文，**加粗**。', '', NOTE, '',
  '**Explain:**', '', '解释正文，**加粗**。', '', NOTE, '',
  '**Axiom Governance:**', '- Next: InterpretHexagram',
  '━━━━━━━━━━ end [5/9] CastHexagram ━━━━━━━━━━',
].join('\n')

describe('Explain renders like the Report (doc 118)', () => {
  it('uses the same body classes and marks note paragraphs in both sections', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(NODE) })
    const report = el.querySelector('[data-testid="eb-report"] .eb-body')!
    const explain = el.querySelector('[data-testid="eb-explain"] .eb-body')!
    expect(report.className).toBe('eb-body markdown-body')
    expect(explain.className).toBe(report.className)
    expect(report.querySelector('p.eb-note')?.textContent).toBe(NOTE)
    expect(explain.querySelector('p.eb-note')?.textContent).toBe(NOTE)
    expect(explain.querySelector('strong')?.textContent).toBe('加粗')
    expect(el.querySelector('[data-testid="eb-explain"]')?.classList.contains('eb-explain')).toBe(false)   // no styling of its own any more
    expect(el.querySelector('[data-testid="eb-explain"] > .eb-label')?.textContent).toBe('Explain')
  })

  it('the live card streams the explain through the same chain', () => {
    const text = ':::report CastHexagram\n报告。\n:::\n\n:::explain CastHexagram\n解释。\n\n' + NOTE + '\n:::\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, streaming: true })
    const explain = el.querySelector('[data-testid="eb-live-node"] [data-testid="eb-explain"] .eb-body')!
    expect(explain.className).toBe('eb-body markdown-body')
    expect(explain.querySelector('p.eb-note')?.textContent).toBe(NOTE)
  })
})
