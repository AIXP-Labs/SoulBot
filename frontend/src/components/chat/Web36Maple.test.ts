/** @vitest-environment jsdom */
import { createApp } from 'vue'
import { describe, expect, it } from 'vitest'
import EngineBlockCard from './EngineBlockCard.vue'
import { isAxiomLine, parseEngineBlock, splitEngineBlocks } from '@/utils/engineBlocks'
import fixture from '@/utils/__fixtures__/alpha23_blocks.json'

const footer = '⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev'
const maple = footer.replace('⚠️', '🍁')
const block = `·····\n\n🤖 ## 结论\n\n保留 **详细正文** 与真实警告 ⚠️。\n\n| 内容 | 状态 |\n|---|---|\n| 原始格式 | 保持 |\n\n·····\n${footer}\n`

function html(text: string) {
  const el = document.createElement('div')
  const app = createApp(EngineBlockCard, { block: parseEngineBlock(text) })
  app.mount(el)
  const result = el.innerHTML
  app.unmount()
  return result
}

describe('specified Alpha36good Web with icon-only compatibility', () => {
  it('has identical final-answer DOM apart from the disclosure icon', () => {
    expect(html(block.replace(footer, maple)).replaceAll('🍁', '⚠️')).toBe(html(block))
    expect(html(block)).toContain('<table>')
    expect(html(block)).toContain('<h2>结论</h2>')
  })
  it('keeps real warnings and recognizes one complete final envelope', () => {
    const text = block.replace(footer, maple)
    expect(splitEngineBlocks(text).filter(x => x.kind === 'block')).toHaveLength(1)
    expect(parseEngineBlock(text).report).toContain('真实警告 ⚠️')
    expect(parseEngineBlock(text).footer).toBe(maple)
  })
  it('keeps baseline PLAN fields and Axiom classification without whitespace changes', () => {
    const baseline = parseEngineBlock(fixture.plan)
    const updated = parseEngineBlock(fixture.plan.replaceAll(footer, maple))
    expect(updated.plan.axiom?.replace('🍁', '⚠️')).toBe(baseline.plan.axiom)
    expect(isAxiomLine(maple)).toBe(isAxiomLine(footer))
    expect(isAxiomLine('🍁AI生成内容')).toBe(false)
  })
})
