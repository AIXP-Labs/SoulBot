// doc 74 W3 / codex doc 43 R1: fence handling for diagram lines (``` and ~~~), table rows never boxed, notes marked.
import { describe, expect, it } from 'vitest'

import { fenceDiagramLines, markNoteParagraphs } from './engineBlocks'

const HEX = '上爻  ━━╸ ╺━━\n五爻  ━━━━━━━\n四爻  ━━━━━━━  ○'

describe('fenceDiagramLines', () => {
  it('wraps bare diagram lines once and leaves fenced ones alone', () => {
    expect(fenceDiagramLines(HEX)).toBe('```text\n' + HEX + '\n```')
    const fenced = '```\n' + HEX + '\n```'
    expect(fenceDiagramLines(fenced)).toBe(fenced)
  })
  it('understands ~~~ fences (W01) and does not nest them', () => {
    const tilde = '前文\n\n~~~text\n' + HEX + '\n~~~\n\n后文'
    expect(fenceDiagramLines(tilde)).toBe(tilde)
  })
  it('closes only with the same character at a length that is not shorter (W03/W04)', () => {
    const inner = '````\n```js\n' + HEX + '\n```\n````'
    expect(fenceDiagramLines(inner)).toBe(inner)
    const mixed = '```\n~~~\n' + HEX + '\n```'
    expect(fenceDiagramLines(mixed)).toBe(mixed)
  })
  it('keeps an unclosed fence open while streaming (W05)', () => {
    const open = '~~~\n' + HEX
    expect(fenceDiagramLines(open)).toBe(open)
  })
  it('never boxes GFM table rows that carry diagram characters (W08)', () => {
    const table = '| 爻位 | 卦画 |\n| --- | --- |\n| 上爻 | ━━╸ ╺━━ |\n| 五爻 | ━━━━━━━ |'
    expect(fenceDiagramLines(table)).toBe(table)
  })
  it('leaves prose and single diagram lines untouched (W07)', () => {
    expect(fenceDiagramLines('普通段落。\n━━━━━━━\n再一段。')).toBe('普通段落。\n━━━━━━━\n再一段。')
  })
})

describe('markNoteParagraphs', () => {
  it('marks disclaimer paragraphs without changing their text', () => {
    const html = '<p>结论段。</p><p><strong>风险提示</strong>：仅供参考。</p><p>说明 [AI生成内容] 完毕。</p><p>数据延迟提示：15 分钟。</p>'
    const out = markNoteParagraphs(html)
    expect(out).toBe('<p>结论段。</p><p class="eb-note"><strong>风险提示</strong>：仅供参考。</p><p class="eb-note">说明 [AI生成内容] 完毕。</p><p class="eb-note">数据延迟提示：15 分钟。</p>')
    expect(markNoteParagraphs('<p>Disclaimer: not advice.</p>')).toBe('<p class="eb-note">Disclaimer: not advice.</p>')
  })
})
