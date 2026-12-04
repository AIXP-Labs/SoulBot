/** @vitest-environment jsdom */

// alpha.79 (04 series doc 161 / 162 / 163): human replies are two-column Markdown tables inside Report. The fixture is written by
// the REAL candidate engine (scratch make_web_fixture.py: a mini run with one hostile reply that was not accepted, then "1"); these
// tests replay it through the Web's own chain - splitEngineBlocks -> parseEngineBlock -> renderAgentMarkdown (marked + DOMPurify).
// A reply must stay reply content: it never opens a field (Explain / For Audit), a guard, a table row or live HTML.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha79_reply_table_blocks.json'
import { parseEngineBlock, splitEngineBlocks } from './engineBlocks'
import { renderAgentMarkdown } from './markdown'

function dom(html: string): HTMLElement {
  const root = document.createElement('div')
  root.innerHTML = html
  return root
}

// the HTML parser turns the CR of `&#13;&#10;` into a line feed: a display normalisation, the engine record keeps the original bytes
const shown = (text: string) => text.replace(/\r\n?/g, '\n')

function rows(table: Element): string[][] {
  return Array.from(table.querySelectorAll('tbody tr')).map(tr => Array.from(tr.querySelectorAll('td')).map(td => td.textContent ?? ''))
}

describe('human reply tables (alpha.79)', () => {
  it('the resumed node block stays one node card and the hostile reply opens no field', () => {
    const segs = splitEngineBlocks(fx.start_block)
    const blocks = segs.filter(s => s.kind === 'block')
    expect(blocks.length).toBe(1)
    expect(segs.filter(s => s.kind === 'markdown' && s.text.trim()).length).toBe(0)
    const node = parseEngineBlock(fx.start_block)
    expect(node.type).toBe('node')
    expect(node.node).toBe('Start')
    expect(node.status).toContain('COMMITTED')
    expect(node.report.startsWith('**已按你的选择继续。**')).toBe(true)
    expect(node.report).toContain('| 项目 | 内容 |')
    expect(node.explain).toBe('')                      // the engine wrote N/A; the fake **Explain:** of the reply did not become the field
    expect(node.explain).not.toContain('伪造的解释')
    expect(node.audit?.sha).toBe(fx.start_block.match(/sha256 ([0-9a-f]{16})/)![1])   // nor did the fake **For Audit:**
    expect(node.next).toContain('NLU')
  })

  it('renders one table with exactly the engine rows; every reply is literal text, equal to the original', () => {
    const node = parseEngineBlock(fx.start_block)
    const root = dom(renderAgentMarkdown(node.report))
    const tables = root.querySelectorAll('table')
    expect(tables.length).toBe(1)
    const body = rows(tables[0]!)
    expect(body.map(r => r[0])).toEqual(['节点', '问题', '回复', '选项', '处置', '未采纳 1'])
    const labels = Array.from(tables[0]!.querySelectorAll('tbody tr td:first-child span'))
    expect(labels.length).toBe(5)   // two-character labels that never wrap: a 375 px screen squeezed wrapping labels to one character per line
    expect(labels.every(l => (l.getAttribute('style') ?? '').includes('white-space:nowrap'))).toBe(true)
    expect(body.every(r => r.length === 2)).toBe(true)   // the pipes of the reply added no column
    expect(body[2]![1]).toBe(fx.accepted_reply)
    expect(body[3]![1]).toBe(fx.selected_label)
    expect(body[5]![1]).toBe(shown(fx.hostile_reply))    // whitespace, line breaks, pipes, backticks, brackets: all back, as text
    expect(root.querySelector('script')).toBeNull()
    // <b>, [link](..), bare URLs / www. hosts / e-mail addresses (GFM autolinks), _emphasis_, ~~strike~~ and `code` of the reply are text
    expect(root.querySelectorAll('td b, td a, td em, td strong, td del, td code, td img').length).toBe(0)
    const cell = tables[0]!.querySelectorAll('tbody tr')[5]!.querySelector('td:nth-child(2) span') as HTMLElement
    expect(cell.getAttribute('style')).toContain('white-space:pre-wrap')   // DOMPurify keeps the wrap style: long replies fold
  })

  it('Router.report lists the whole run: reply table, accounting snapshot and node states', () => {
    const report = parseEngineBlock(fx.report_block)
    expect(report.type).toBe('node')
    expect(report.node).toBe('Router.report')
    expect(report.explain).not.toContain('伪造的解释')
    const root = dom(renderAgentMarkdown(report.report))
    const tables = root.querySelectorAll('table')
    expect(tables.length).toBe(2)
    const replies = rows(tables[0]!)
    expect(replies[2]![1]).toBe(fx.accepted_reply)
    expect(replies[4]![1]).toBe('已消费本次授权；不证明业务动作成功')
    expect(replies[5]![1]).toBe(shown(fx.hostile_reply))
    const states = rows(tables[1]!)
    expect(states.map(r => r[0])).toEqual(['main', 'sub', 'engine', 'final'])
    expect(JSON.parse(states[0]![1]!)).toEqual({ PASS: 4 })
    expect(root.textContent).toContain('REJECTED=0')
  })
})
