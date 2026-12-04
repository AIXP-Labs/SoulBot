/** @vitest-environment jsdom */

// alpha.23 block shapes (04 series doc 45; v6.25.0 render_contract). The fixture is rendered by the engine's own
// python_tools/lib/render.py (tests/test_alpha23_render_contract.py covers the renderer); these tests cover the parser.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { AXIOM_LINE, finalAnswerBlock, parseEngineBlock, splitEngineBlocks } from './engineBlocks'

describe('alpha.23 guarded blocks', () => {
  it('parses the nine-line PLAN: position, node, kind/mode/visit/resume, action and the language anchor', () => {
    const plan = parseEngineBlock(fx.plan)
    expect(plan.type).toBe('plan')
    expect(plan.format).toBe('v6')
    expect(plan.position).toEqual({ n: 5, total: 9 })
    expect(plan.node).toBe('CastHexagram')
    expect(plan.kind).toBe('business')
    expect(plan.visit).toBe(1)
    expect(plan.plan).toMatchObject({ mode: 'inline', resume: 'fresh', action: '三枚铜钱起卦法（Python secrets 真随机）：MUST run cast_hexagram.py', userLanguage: '中文', thoughtLanguage: '中文' })
    const withExecutor = parseEngineBlock(fx.plan_executor)
    expect(withExecutor.executor).toContain('sub-agent')
  })

  it('parses the eight-part node info: glyph state, For Audit, Node Message items, quoted request + Report, Explain, artifacts, anomalies, governance, next', () => {
    const node = parseEngineBlock(fx.node)
    expect(node.type).toBe('node')
    expect(node.format).toBe('v6')
    expect(node.position).toEqual({ n: 5, total: 9 })
    expect(node.node).toBe('CastHexagram')
    expect(node.executor).toBe('inline')
    expect(node.glyph).toBe('✓')
    expect(node.status).toBe('COMMITTED')
    expect(node.audit).toEqual({ sha: '46756046c1646211', committedAt: '2026-09-11T01:21:18.256Z', elapsedMs: 1094157, toolCalls: 4, completeness: '5/5', processVerified: 2, gateId: 'q002-70ad2008' })
    expect(node.visit).toBe(1)
    expect(node.messages).toHaveLength(1)   // the whole Node Message section, items in order, paragraph breaks kept
    expect(node.messages[0].startsWith('【AI生成内容】三枚铜钱起卦结果')).toBe(true)
    expect(node.messages[0].endsWith('第二条消息\n\n- 要点 A\n- 要点 B')).toBe(true)
    expect(node.request).toBe('帮我算一卦：我该不该在今年换工作？')
    expect(node.report.startsWith('起卦得**雷地豫**䷏16（静卦）。')).toBe(true)
    expect(node.report).toContain('| 互卦 | 水山蹇 39 |')
    expect(node.explain).toContain('是解卦与建议的唯一上游')
    expect(node.artifacts).toEqual(['D:/x/yijing_history/2026-09-10_21-29-00.json (934eb15f1863c55e)'])
    expect(node.anomalies).toEqual(['SCRIPT_ABORT_MIDWAY_RECOVERED：首次脚本中断后补完'])
    expect(node.next).toBe('InterpretHexagram (business)')
    expect(node.governance).toHaveLength(2)   // Next + the footer-aligned closing line (alpha.29)
    expect(node.governance[1]).toBe('⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev')
    expect(node.raw).toBe(fx.node)
  })

  it('renders N/A sections as empty and keeps the degraded glyph, module line and executor fallback label', () => {
    const node = parseEngineBlock(fx.node_degraded)
    expect(node.glyph).toBe('◐')
    expect(node.status).toBe('DEGRADED')
    expect(node.executor).toBe('main agent (AGENT_FALLBACK_INLINE)')
    expect(node.moduleLine).toContain('3 sub node(s)')
    expect(node.messages).toEqual([])
    expect(node.explain).toBe('')
    expect(node.artifacts).toEqual([])
    expect(node.anomalies).toEqual([])
    expect(node.audit?.gateId).toBeNull()
    expect(node.report).toBe('记录已保存。')
    expect(node.next).toBe('Router.summary (engine)')
  })

  it('parses the engine-node frame (no Node Message) as kind engine', () => {
    const node = parseEngineBlock(fx.engine_node)
    expect(node.type).toBe('node')
    expect(node.kind).toBe('engine')
    expect(node.node).toBe('Router.match')
    expect(node.position).toBeNull()
    expect(node.status).toBe('COMMITTED')
    expect(node.audit?.gateId).toBe('q001-23a29ef9')
    expect(node.messages).toEqual([])
    expect(node.report).toContain('易经占卜助手 v1.23.0')
    expect(node.explain).toContain('两个同域候选')
    expect(node.next).toBe('Router.cache-setup (engine)')
  })

  it('parses the sub receipt: order, position, full summary, tc/status/sha and the → next', () => {
    const sub = parseEngineBlock(fx.sub)
    expect(sub.type).toBe('sub')
    expect(sub.position).toEqual({ n: 4, total: 9 })
    expect(sub.node).toBe('Mod/helper.H1')
    expect(sub.sub).toMatchObject({ order: 0, status: 'COMMITTED', toolCalls: 2, sha: 'aaaaaaaa' })
    expect(sub.sub?.summary).toBe('第一段结论，带**强调**。\n\n- 要点 A')
    expect(sub.next).toBe('Mod/helper.H2')
  })

  it('parses the human_output_v5 final answer: 🤖 body verbatim and the localized ⚠️ … ⚓ footer', () => {
    const fin = parseEngineBlock(fx.final)
    expect(fin.type).toBe('final')
    expect(fin.format).toBe('v6')
    expect(fin.report).toBe('以下是本次占卜的完整结果。\n\n### 结论\n\n卦象方向上**支持**「换」，但四重限定同时成立。')
    expect(fin.footer).toBe(`⚠️AI生成内容 ⚓${AXIOM_LINE}`)
    const en = parseEngineBlock(fx.final_en)
    expect(en.footer).toBe(`⚠️AI-generated content ⚓${AXIOM_LINE}`)
    expect(finalAnswerBlock(fx.final).footer).toBe(fin.footer)
    // legacy plain text (alpha.22 caches) still renders as a final block without a footer
    const legacy = finalAnswerBlock('\n以下是结果。\n')
    expect(legacy.format).toBe('legacy')
    expect(legacy.report).toBe('以下是结果。')
    expect(legacy.footer).toBeNull()
  })

  it('still parses guarded menu, evidence and run-ended blocks', () => {
    const menu = parseEngineBlock(fx.menu)
    expect(menu.type).toBe('gate')
    expect(menu.gate?.questionId).toBe('q002-70ad2008')
    expect(menu.gate?.options).toHaveLength(3)
    expect(menu.gate?.recommendation).toBe('show_record_20260910_190514')
    const ev = parseEngineBlock(fx.evidence)
    expect(ev.type).toBe('evidence')
    expect(ev.evidence?.sections.map(s => s.title)).toEqual(['Process outputs', 'Artifacts', 'Sources', 'Governance', 'Anomalies'])
    expect(ev.evidence?.sections[2].items[0]).toContain('ctext.org')
    const ended = parseEngineBlock(fx.ended)
    expect(ended.type).toBe('ended')
    expect(ended.node).toBe('A')
    expect(ended.report).toBe('RUN_CANCELLED')
  })

  it('splits a whole alpha.23 message: guards are framing, block text is untouched, markdown between blocks survives', () => {
    const text = `已路由。${fx.plan}执行中说明。${fx.node}${fx.menu}\n结尾。`
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'block', 'markdown', 'block', 'block', 'markdown'])
    expect(segments[0]).toEqual({ kind: 'markdown', text: '已路由。' })
    expect(segments[2]).toEqual({ kind: 'markdown', text: '执行中说明。' })
    const node = segments[3]
    if (node.kind !== 'block') throw new Error('expected block')
    expect(node.block.type).toBe('node')
    expect(node.block.raw.includes('·····')).toBe(false)
    expect(node.block.raw.startsWith('━━━━━━━━━━ [5/9] CastHexagram ━━━━━━━━━━')).toBe(true)
    expect(node.block.raw.endsWith('━━━━━━━━━━ end [5/9] CastHexagram ━━━━━━━━━━')).toBe(true)
    expect(segments[5]).toEqual({ kind: 'markdown', text: '结尾。' })
    // a final answer forwarded inside a chat message becomes one final card
    const withFinal = splitEngineBlocks(`${fx.node}${fx.final}`)
    expect(withFinal.map(s => s.kind)).toEqual(['block', 'block'])
    const fin = withFinal[1]
    if (fin.kind !== 'block') throw new Error('expected block')
    expect(fin.block.type).toBe('final')
    expect(fin.block.footer).toContain('⚓')
  })

  it('ends a v6 node block at the next block when the end rule is missing (truncated stream)', () => {
    const cut = fx.node.split('**Explain:**')[0] + fx.plan
    const segments = splitEngineBlocks(cut)
    expect(segments.map(s => s.kind)).toEqual(['block', 'block'])
    const node = segments[0]
    if (node.kind !== 'block') throw new Error('expected block')
    expect(node.block.type).toBe('node')
    expect(node.block.report).toContain('雷地豫')
    const plan = segments[1]
    if (plan.kind !== 'block') throw new Error('expected block')
    expect(plan.block.type).toBe('plan')
  })
})
