/** @vitest-environment jsdom */

// doc 107 / alpha.50 (doc 104 / 106): the engine's menu carries each option's sentences indented under it; the parser keeps the
// menu body as written (gate.text) and attaches the sentences to the option (note) without mixing them into the closing lines.
import { describe, expect, it } from 'vitest'

import { gateTextMarkdown, parseEngineBlock } from './engineBlocks'
import { renderAgentMarkdown } from './markdown'

// doc 108: the gate text is rendered like a Report; a `· …` line right after other text gets its own paragraph first
describe('gate text as Report Markdown (doc 108)', () => {
  it('separates the · lines that follow the numbered options, and leaves everything else as written', () => {
    const text = '要重新起卦吗？\n\n· 说明: **守卫**命中。\n· 建议: 建议 1。\n1. 查看最近一次（建议）\n不重新起卦。\n2. 取消\n结束。\n· 请回复编号。\n'
    const prepared = gateTextMarkdown(text)
    expect(prepared).toBe('要重新起卦吗？\n\n· 说明: **守卫**命中。\n· 建议: 建议 1。\n1. 查看最近一次（建议）\n不重新起卦。\n2. 取消\n结束。\n\n· 请回复编号。\n')
    const html = renderAgentMarkdown(prepared)
    expect(html).toContain('<strong>守卫</strong>')
    expect(html).toMatch(/<ol>[\s\S]*<li>查看最近一次（建议）<br>不重新起卦。<\/li>[\s\S]*<li>取消<br>结束。<\/li>[\s\S]*<\/ol>/)
    expect(html).toMatch(/<\/ol>\s*<p>· 请回复编号。<\/p>/)   // not folded into the last option
    const menu = '起卦前请您裁决。\n  1. 读取 [read_it]\n  2. 取消 [cancel]\n· 说明: 此门决定后续路径。\n· recommendation: read_it\n'
    expect(gateTextMarkdown(menu)).toBe('起卦前请您裁决。\n  1. 读取 [read_it]\n  2. 取消 [cancel]\n\n· 说明: 此门决定后续路径。\n· recommendation: read_it\n')
    const table = '请决定。\n\n| 编号 | 选项 | 说明 |\n|---|---|---|\n| 1 | **读取**（建议） | 读取 a.txt 并继续。 |\n| 2 | 取消 | 结束本次运行。 |\n\n· 请回复编号。\n'
    expect(gateTextMarkdown(table)).toBe(table)
    expect(renderAgentMarkdown(table)).toMatch(/<table>[\s\S]*<strong>读取<\/strong>（建议）[\s\S]*<\/table>/)
  })
})

const MENU = `
·····

🤖 ▣ GATE — 需要你的决定 / your decision is required
· question_id: q003-abcdef12 · node: A · source: user_gate

继续读取吗？
  1. 读取 [read_it]
     读取 a.txt 并继续流程。
     无副作用，随时可停。
  2. 取消 [cancel]
     结束本次运行，不读取。
· 说明: 此门决定后续路径。
· recommendation: read_it (a recommendation is not a choice)
· 建议: 建议读取（建议不是选择）。
· 请回复编号或选项名。
· 回复编号、选项名或 intent；回复 取消/cancel 拒绝；回复 终止/stop 结束本次运行。

·····
⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev
`

describe('menu with option notes (alpha.50 / doc 107)', () => {
  it('parses the options with their notes and keeps the body as written', () => {
    const block = parseEngineBlock(MENU)
    expect(block.type).toBe('gate')
    expect(block.node).toBe('A')
    expect(block.gate?.questionId).toBe('q003-abcdef12')
    expect(block.gate?.options).toEqual([
      { index: 1, label: '读取', intent: 'read_it', aliases: [], kind: 'execute', note: '读取 a.txt 并继续流程。\n无副作用，随时可停。' },
      { index: 2, label: '取消', intent: 'cancel', aliases: [], kind: 'cancel', note: '结束本次运行，不读取。' },
    ])
    expect(block.gate?.question).toBe('继续读取吗？')
    expect(block.gate?.explanation).toBe('此门决定后续路径。')
    expect(block.gate?.advice).toBe('建议读取（建议不是选择）。')
    expect(block.gate?.recommendation).toBe('read_it')
    expect(block.gate?.closing).toEqual(['请回复编号或选项名。', '回复编号、选项名或 intent；回复 取消/cancel 拒绝；回复 终止/stop 结束本次运行。'])
    expect(block.gate?.text).toBe(MENU.split('· question_id: q003-abcdef12 · node: A · source: user_gate\n\n')[1]!.split('\n\n·····')[0])
    expect(block.gate?.text.startsWith('继续读取吗？\n  1. 读取 [read_it]\n     读取 a.txt 并继续流程。')).toBe(true)
    expect(block.footer).toContain('⚓Align Axiom 0')
  })

  it('the run-ended report keeps the rejected gate\'s option notes too', () => {
    const ended = `🤖 ✖ RUN ENDED — rejection (by human) at 2026-09-15T05:00:00Z
· node: A
· reason: RUN_CANCELLED
· user response: 取消

**Question:**

继续读取吗？
  1. 读取 [read_it]
     读取 a.txt 并继续流程。
  2. 取消 [cancel]
     结束本次运行，不读取。

⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev
`
    const block = parseEngineBlock(ended)
    expect(block.type).toBe('ended')
    expect(block.gate?.options.map(o => o.note)).toEqual(['读取 a.txt 并继续流程。', '结束本次运行，不读取。'])
    expect(block.gate?.question).toBe('继续读取吗？')
    expect(block.userResponse).toBe('取消')
  })
})
