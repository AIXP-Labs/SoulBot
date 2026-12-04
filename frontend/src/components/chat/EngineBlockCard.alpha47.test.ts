/** @vitest-environment jsdom */

// alpha.47 (04 series doc 97): the final answer card keeps the lead open and folds each referenced report under a label;
// a PLAN served again after a gate answer folds below its title line; an engine PLAN before the catalog exists shows `[n/·]`.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import { parseEngineBlock, splitFinalParts } from '@/utils/engineBlocks'

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(props: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(EngineBlockCard, props)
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

const LEAD = '**占问的答案是：不能指望全量完成。**\n\n五卦合参的主轴是否→渐→旅。'
const PART_A = '## 🔮 起卦结果\n\n### 六次掷币明细\n\n| 次 | 结果 |\n|---|---|\n| 1 | 少阳 |'
const PART_B = '## 📖 卦象解读\n\n### 一、主断取辞 · Master Yin\'s Rules\n\n```text\n━━━ ━━━\n### not a part heading inside a fence\n```\n\n结论。'
const COMPOSED = LEAD + '\n\n### CastHexagram · 1\n\n' + PART_A + '\n\n### InterpretHexagram · 1\n\n' + PART_B

describe('final answer parts (doc 97 F1)', () => {
  it('a139 exposes original references for a historical empty synthesis without fabricating a body', () => {
    const block = parseEngineBlock(fx.final)
    block.report = '\n\n### CastHexagram · 1\n\n' + PART_A + '\n\n### InterpretHexagram · 1\n\n' + PART_B
    const original = block.report
    const el = mount({ block })
    expect(el.querySelector('[data-testid="eb-final-body"]')?.textContent).toBe('')
    expect(el.querySelector('[data-testid="eb-final-missing-synthesis"]')?.textContent).toContain('record is unchanged')
    expect([...el.querySelectorAll<HTMLDetailsElement>('[data-testid="eb-ref-part"]')].every(p => p.open)).toBe(true)
    expect(block.report).toBe(original)
  })
  it('splits the engine composition into the lead and the referenced reports, ignoring headings inside them', () => {
    const { lead, parts } = splitFinalParts(COMPOSED)
    expect(lead).toBe(LEAD)
    expect(parts.map(p => [p.node, p.visit])).toEqual([['CastHexagram', 1], ['InterpretHexagram', 1]])
    expect(parts[0]!.text).toBe(PART_A)
    expect(parts[1]!.text).toBe(PART_B)
    expect(splitFinalParts(LEAD)).toEqual({ lead: LEAD, parts: [] })
  })

  it('renders the lead open and each referenced report as a labelled, collapsed part', () => {
    const block = parseEngineBlock(fx.final)
    block.report = COMPOSED
    const el = mount({ block })
    expect(el.querySelector('[data-testid="eb-final-body"]')?.textContent).toContain('不能指望全量完成')
    expect(el.querySelector('[data-testid="eb-final-body"]')?.textContent).not.toContain('起卦结果')
    const parts = [...el.querySelectorAll('[data-testid="eb-ref-part"]')] as HTMLDetailsElement[]
    expect(parts).toHaveLength(2)
    expect(parts.every(p => !p.open)).toBe(true)
    expect(parts[0]!.querySelector('summary')?.textContent).toContain('CastHexagram')
    expect(parts[0]!.querySelector('summary')?.textContent).toContain('visit 1')
    expect(parts[1]!.textContent).toContain('主断取辞')
    const plain = mount({ block: parseEngineBlock(fx.final) })
    expect(plain.querySelectorAll('[data-testid="eb-ref-part"]')).toHaveLength(0)
    expect(plain.querySelector('[data-testid="eb-final-body"]')?.textContent).toContain('支持')
  })
})

describe('PLAN after a gate answer (doc 97 F2) and the engine position (F3)', () => {
  it('folds a resumed PLAN below its title line and leaves a fresh PLAN as it is', () => {
    const resumed = parseEngineBlock(fx.plan.replace('resume=fresh', 'resume=same_occurrence'))
    const el = mount({ block: resumed })
    const details = el.querySelector('[data-testid="eb-plan-resumed"]') as HTMLDetailsElement | null
    expect(details).not.toBeNull()
    expect(details!.open).toBe(false)
    expect(details!.querySelector('summary')?.textContent).toContain('resumed after the gate answer')
    expect(details!.querySelector('[data-testid="eb-plan-grid"]')).not.toBeNull()
    expect(el.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    const fresh = mount({ block: parseEngineBlock(fx.plan) })
    expect(fresh.querySelector('[data-testid="eb-plan-resumed"]')).toBeNull()
    expect(fresh.querySelector('[data-testid="eb-plan-body"] [data-testid="eb-plan-grid"]')).not.toBeNull()
  })

  it('shows `[n/·]` for an engine PLAN served before the catalog exists', () => {
    const text = '\n·····\n\n▶ NEXT-NODE PLAN — [1/1] Router.match\nnode=Router.match · kind=engine · execute_mode=inline · visit=1 · resume=fresh\nplanned_action=match the request to a program\nUser_Language=中文\nThought_Output_MUST_USE=中文\n⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev\n'
    const el = mount({ block: parseEngineBlock(text) })
    expect(el.querySelector('.eb-title')?.textContent).toBe('[1/·] Router.match')
    const business = mount({ block: parseEngineBlock(fx.plan) })
    expect(business.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
  })
})
