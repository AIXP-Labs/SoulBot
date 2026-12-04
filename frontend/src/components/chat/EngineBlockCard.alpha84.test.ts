/** @vitest-environment jsdom */

// engine alpha.84 (04 series doc 176): node positions are three tracks that never share a count - main "4/8", sub "4.2"
// (nested "4.2.1"), engine "engine". The fixture is rendered by the candidate engine's own render.py; blocks of earlier runs
// (catalog-wide [n/N], zero-based "[sub k]") are immutable files and must keep parsing and rendering as they were written.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import legacy from '@/utils/__fixtures__/alpha23_blocks.json'
import fx from '@/utils/__fixtures__/alpha84_track_blocks.json'
import { liveNodeBlock, parseEngineBlock } from '@/utils/engineBlocks'

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(props: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(EngineBlockCard, props)
  app.mount(container)
  mounted.push({ app, container })
  return container
}

function title(text: string): string | null | undefined {
  return mount({ block: parseEngineBlock(text) }).querySelector('.eb-title')?.textContent
}

afterEach(() => {
  while (mounted.length) {
    const { app, container } = mounted.pop()!
    app.unmount()
    container.remove()
  }
})

describe('alpha.84 track labels: parser', () => {
  it('reads a main node as n/N with its label', () => {
    const plan = parseEngineBlock(fx.plan_main)
    expect(plan.type).toBe('plan')
    expect(plan.position).toEqual({ n: 4, total: 8 })
    expect(plan.positionLabel).toBe('4/8')
    expect(plan.node).toBe('DelegateAnalysis')
    const node = parseEngineBlock(fx.node_main)
    expect(node.positionLabel).toBe('4/8')
    expect(node.node).toBe('DelegateAnalysis')
  })

  it('reads a sub node as a path under its parent: no n/N pair, the node id intact', () => {
    for (const text of [fx.sub_plan, fx.sub_receipt, fx.node_sub]) {
      const block = parseEngineBlock(text)
      expect(block.position).toBeNull()
      expect(block.positionLabel).toBe('4.2')
      expect(block.node).toBe('DelegateAnalysis/analysis.MacroContext')
    }
    const receipt = parseEngineBlock(fx.sub_receipt)
    expect(receipt.sub?.order).toBeNull()   // the zero-based [sub k] is gone
    expect(receipt.sub?.status).toBe('COMMITTED')
    expect(receipt.report).toContain('宏观背景已读取')
    const nested = parseEngineBlock(fx.nested_plan)
    expect(nested.positionLabel).toBe('4.2.1')
    expect(nested.node).toBe('DelegateAnalysis/analysis.Deep/deeper.D1')
  })

  it('reads an engine PLAN as [engine]', () => {
    const plan = parseEngineBlock(fx.plan_engine)
    expect(plan.position).toBeNull()
    expect(plan.positionLabel).toBe('engine')
    expect(plan.node).toBe('Router.match')
    expect(plan.kind).toBe('engine')
  })

  it('keeps reading the blocks of earlier runs', () => {
    const old = parseEngineBlock(fx.legacy_sub_receipt)
    expect(old.sub?.order).toBe(0)
    expect(old.position).toEqual({ n: 7, total: 12 })
    expect(old.positionLabel).toBe('7/12')
    expect(old.node).toBe('DelegateAnalysis/analysis.Start')
    const plan = parseEngineBlock(legacy.plan)
    expect(plan.position).toEqual({ n: 5, total: 9 })
    expect(plan.positionLabel).toBe('5/9')
  })

  it('a live node card takes the label of its PLAN', () => {
    const live = liveNodeBlock('DelegateAnalysis/analysis.MacroContext', parseEngineBlock(fx.sub_plan))
    expect(live.positionLabel).toBe('4.2')
  })
})

describe('alpha.84 track labels: card', () => {
  it('shows the label as the engine wrote it', () => {
    expect(title(fx.plan_main)).toBe('[4/8] DelegateAnalysis')
    expect(title(fx.sub_plan)).toBe('[4.2] DelegateAnalysis/analysis.MacroContext')
    expect(title(fx.sub_receipt)).toBe('[4.2] DelegateAnalysis/analysis.MacroContext')
    expect(title(fx.node_sub)).toBe('[4.2] DelegateAnalysis/analysis.MacroContext')
    expect(title(fx.plan_engine)).toBe('[engine] Router.match')
    expect(title(legacy.plan)).toBe('[5/9] CastHexagram')
  })

  it('names the three tracks in the evidence footnote', () => {
    const el = mount({ block: parseEngineBlock(fx.evidence) })
    const text = el.textContent ?? ''
    expect(text).toMatch(/(主节点|main) 8 · (子节点|sub) 8 · (引擎节点|engine) 4/)   // the UI locale decides the words
    expect(text).not.toMatch(/20 (节点|nodes)/)
  })
})
