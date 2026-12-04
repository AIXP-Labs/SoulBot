// alpha.44 (04 series doc 84): the fence parser accepts every text the model streams for the human - report / message /
// explain / answer - the answer fence is covered by the final answer, and a node gets a live card from its PLAN identity.
import { describe, expect, it } from 'vitest'

import { FENCE_INLINE_RE, REPORT_OPEN_RE, liveNodeBlock, parseEngineBlock, reportCoveredBy, splitEngineBlocks } from './engineBlocks'

const PLAN = [
  '·····', '', '▶ NEXT-NODE PLAN — [3/18] Start', 'node=Start · kind=business · execute_mode=inline · visit=1 · resume=fresh',
  'planned_action=[ASSERT] NLU executed. | 确认输入。', 'User_Language=中文', 'Thought_Output_MUST_USE=中文',
  '🍁AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev', '', '·····',
].join('\n')

describe('streamed text fences (alpha.44)', () => {
  it('parses message, report, explain and answer fences with their field', () => {
    const segs = splitEngineBlocks(':::message Start\n💡 建议\n:::\n:::report Start\n报告。\n:::\n:::explain Start\n解释。\n:::\n:::answer Router.report\n导语。\n:::\n尾声。')
    const fences = segs.filter(s => s.kind === 'report') as Array<{ field: string; node: string; text: string; open: boolean }>
    expect(fences.map(f => [f.field, f.node, f.text, f.open])).toEqual([
      ['message', 'Start', '💡 建议', false], ['report', 'Start', '报告。', false], ['explain', 'Start', '解释。', false], ['answer', 'Router.report', '导语。', false],
    ])
    expect(segs[segs.length - 1]).toEqual({ kind: 'markdown', text: '尾声。' })
    expect(REPORT_OPEN_RE.test(':::thinking')).toBe(false)
    expect(FENCE_INLINE_RE.test('句子。:::explain ParseSymbol')).toBe(true)
  })

  it('still opens a message or explain fence glued to a reference or to prose, and keeps an unclosed one open', () => {
    const glued = splitEngineBlocks('⟦engine:9/node.01.X.v1.txt⟧:::message Start\n消息。\n:::\n收尾。:::explain Start\n解释还在写')
    const kinds = glued.map(s => (s.kind === 'report' ? `${s.kind}:${s.field}:${s.open}` : s.kind))
    expect(kinds).toEqual(['ref', 'report:message:false', 'markdown', 'report:explain:true'])
  })

  it('the answer fence is covered by the final answer, node fences by the node card', () => {
    const finalRef = { kind: 'ref' as const, cache: '21', file: 'final_answer.txt', raw: '⟦engine:21/final_answer.txt⟧' }
    const nodeRef = { kind: 'ref' as const, cache: '21', file: 'node.18.Router.report.v1.txt', raw: '⟦engine:21/node.18.Router.report.v1.txt⟧' }
    expect(reportCoveredBy('Router.report', finalRef, 'answer')).toBe(true)
    expect(reportCoveredBy('Router.report', nodeRef, 'answer')).toBe(false)
    expect(reportCoveredBy('Router.report', nodeRef, 'report')).toBe(true)
    expect(reportCoveredBy('Router.report', nodeRef, 'explain')).toBe(true)
    expect(reportCoveredBy('Router.report', finalRef)).toBe(false)
  })

  it('liveNodeBlock carries the PLAN identity when the chat has it, the node id alone otherwise', () => {
    const bare = liveNodeBlock('DelegateAnalysis/analysis.FetchData', null)
    expect(bare.type).toBe('node')
    expect(bare.title).toBe('DelegateAnalysis/analysis.FetchData')
    expect(bare.report).toBe('')
    const withPlan = liveNodeBlock('Start', parseEngineBlock(PLAN))
    expect(withPlan.title).toBe('[3/18] Start')
    expect(withPlan.position).toEqual({ n: 3, total: 18 })
    expect(withPlan.kind).toBe('business')
    expect(withPlan.executor).toBe('inline')
    expect(withPlan.visit).toBe(1)
    expect(liveNodeBlock('Router.match', null).kind).toBe('engine')
  })
})
