/** @vitest-environment jsdom */

// doc 74 W2 / W5 / W6: the execution report card folds, disclaimers are notes, the final card keeps its title.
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

const REPORT_BLOCK = [
  '·····', '',
  '═══ [engine] Router.report ═══',
  '**Node State:** [engine] Router.report ✓ COMMITTED',
  '**For Audit:** completeness 2/2 · tc=0 · sha256 54133987239110f3 · committed 2026-09-14T00:00:00.000Z · elapsed 1000 ms · gate N/A · visit 1 · executor inline',
  '**Report:**', '',
  '## 执行报告', '', '四个主节点按路径完成。', '',
  '风险提示：本报告基于公开数据，仅供参考学习。', '',
  '**Explain:**', '', '汇总说明。', '',
  '**Artifacts:** N/A', '**Anomalies:** N/A',
  '**Axiom Governance:**', '- Next: — · final answer', '- ⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev',
  '═══ end [engine] Router.report ═══', '', '·····',
].join('\n')

describe('execution report card (doc 74 W2 → alpha.44: no fold)', () => {
  it('shows the Router.report card open like every other node card (user 2026-09-14: report 不必折叠)', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(REPORT_BLOCK) })
    const wrap = el.querySelector('[data-testid="eb-report-wrap"]')!
    expect(wrap.tagName).toBe('DIV')
    expect(el.querySelector('[data-testid="eb-exec-summary"]')).toBeNull()
    expect(wrap.querySelector('[data-testid="eb-report"] .eb-body')?.textContent).toContain('四个主节点按路径完成')
    expect(wrap.querySelector('[data-testid="eb-explain"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="eb-report"] p.eb-note')?.textContent).toContain('风险提示')   // W5
    expect(el.querySelector('[data-testid="eb-state"]')).toBeNull()   // COMMITTED is not written in the head
  })
  it('keeps an ordinary node card open with the Report label visible', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.node) })
    const wrap = el.querySelector('[data-testid="eb-report-wrap"]')!
    expect(wrap.tagName).toBe('DIV')
    expect(el.querySelector('[data-testid="eb-exec-summary"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-report"] > .eb-label')?.textContent).toBe('Report')
  })
})

describe('layered footer (user 2026-09-14)', () => {
  it('renders the closing line in three layers without changing its text', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(REPORT_BLOCK) })
    const foot = el.querySelector('[data-testid="eb-node-axiom"]')!
    expect(foot.querySelector('.eb-foot-disclosure')?.textContent).toBe('⚠️AI生成内容')
    expect(foot.querySelector('.eb-foot-axiom')?.textContent).toBe('⚓Align Axiom 0: Human Sovereignty and Wellbeing')
    expect(foot.querySelector('a.eb-hsaw')?.textContent).toBe('HSAW.dev')
    expect(foot.textContent).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
  })
  it('layers the maple footer of a final answer the same way', () => {
    const block = parseEngineBlock('·····\n\n🤖 结论。\n\n·····\n🍁AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev\n')
    const el = mount(EngineBlockCard, { block })
    const foot = el.querySelector('[data-testid="eb-footer"]')!
    expect(foot.querySelector('.eb-foot-disclosure')?.textContent).toBe('🍁AI生成内容')
    expect(foot.textContent).toBe('🍁AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
  })
})
