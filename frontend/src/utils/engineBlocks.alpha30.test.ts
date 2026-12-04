// Doc 62 A5: the streamed Report fence and the rule that hides it once the node card arrives.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { nodeFileStem, parseEngineBlock, reportCoveredBy, splitEngineBlocks } from './engineBlocks'

describe('streamed Report fence', () => {
  it('splits a closed fence into a report segment and keeps an unclosed one open', () => {
    const closed = splitEngineBlocks('前言。\n:::report Start\n输入校验全项通过。\n\n- (A) 通过\n:::\n继续。')
    expect(closed.map(s => s.kind)).toEqual(['markdown', 'report', 'markdown'])
    const rep = closed[1]
    if (rep.kind !== 'report') throw new Error('expected report')
    expect(rep).toEqual({ kind: 'report', field: 'report', node: 'Start', text: '输入校验全项通过。\n\n- (A) 通过', open: false })
    const open = splitEngineBlocks(':::report Router.summary\n最终答案正文，还在写')
    expect(open).toHaveLength(1)
    const seg = open[0]
    if (seg.kind !== 'report') throw new Error('expected report')
    expect(seg.open).toBe(true)
    expect(seg.node).toBe('Router.summary')
    expect(seg.text).toBe('最终答案正文，还在写')
  })

  it('knows which later segment carries the Report', () => {
    const ref = (file: string) => ({ kind: 'ref' as const, cache: '27', file, raw: `⟦engine:27/${file}⟧` })
    expect(reportCoveredBy('Start', ref('node.03.Start.v1.txt'))).toBe(true)
    expect(reportCoveredBy('CastHexagram', ref('pause.05.CastHexagram.q002-d8c4dd2a.v1.txt'))).toBe(true)
    expect(reportCoveredBy('Start', ref('plan.03.Start.v1.txt'))).toBe(false)
    expect(reportCoveredBy('Start', ref('node.04.NLU.v1.txt'))).toBe(false)
    expect(reportCoveredBy('Plan/helper.H2', ref('node.06.helper.H2.v1.txt'))).toBe(true)
    expect(reportCoveredBy('Router.summary', ref('final_answer.txt'))).toBe(true)
    expect(reportCoveredBy('Start', ref('final_answer.txt'))).toBe(false)
    expect(reportCoveredBy('CastHexagram', { kind: 'block', block: parseEngineBlock(fx.node) })).toBe(true)
    expect(reportCoveredBy('Router.summary', { kind: 'block', block: parseEngineBlock(fx.final) })).toBe(true)
    expect(reportCoveredBy('Start', { kind: 'markdown', text: 'x' })).toBe(false)
    expect(nodeFileStem('a b/c:d')).toBe('c_d')
  })
})

describe('streamed Report fence closed without a newline (production cache/28)', () => {
  it('closes the fence at a line that starts with ::: and parses the glued text after it', () => {
    const text = ':::report Router.match\n报告正文。\n:::⟦engine:28/node.01.Router.match.v1.txt⟧\n\n⟦engine:28/plan.02.Router.cache-setup.v1.txt⟧\n\nNow reading the program entry file.\n:::thinking\n思考中\n:::\n'
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => s.kind)).toEqual(['report', 'ref', 'ref', 'markdown', 'thinking'])
    const rep = segments[0]
    if (rep.kind !== 'report') throw new Error('expected report')
    expect(rep).toEqual({ kind: 'report', field: 'report', node: 'Router.match', text: '报告正文。', open: false })
    const ref = segments[1]
    if (ref.kind !== 'ref') throw new Error('expected ref')
    expect(ref.file).toBe('node.01.Router.match.v1.txt')
    expect(segments[3]).toEqual({ kind: 'markdown', text: 'Now reading the program entry file.' })
    // the node card that follows hides the Report
    expect(reportCoveredBy('Router.match', ref)).toBe(true)
  })
})

describe('streamed Report fence opener glued to a reference (production cache/28)', () => {
  it('still opens the fence when :::report follows a reference on the same line', () => {
    const text = '⟦engine:28/node.01.Router.match.v1.txt⟧:::report Router.cache-setup\n目标程序已加载。\n:::\n\n⟦engine:28/node.02.Router.cache-setup.v1.txt⟧\n'
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => s.kind)).toEqual(['ref', 'report', 'ref'])
    const rep = segments[1]
    if (rep.kind !== 'report') throw new Error('expected report')
    expect(rep).toEqual({ kind: 'report', field: 'report', node: 'Router.cache-setup', text: '目标程序已加载。', open: false })
  })
})

describe('streamed Report fence glued to prose and sub-node cards (production cache/29)', () => {
  it('opens a fence that follows a sentence on the same line and closes at a ::: ending the last body line', () => {
    const text = '现在验证 TSLA 代码有效性（联网核实交易所与公司名）。:::report ParseSymbol\n代码已核实：TSLA = Tesla, Inc.\n\n需要说明的一点：检索文本按数据处理。:::\n\n⟦engine:29/node.05.ParseSymbol.v1.txt⟧\n'
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'report', 'ref'])
    expect(segments[0]).toEqual({ kind: 'markdown', text: '现在验证 TSLA 代码有效性（联网核实交易所与公司名）。' })
    const rep = segments[1]
    if (rep.kind !== 'report') throw new Error('expected report')
    expect(rep).toEqual({ kind: 'report', field: 'report', node: 'ParseSymbol', text: '代码已核实：TSLA = Tesla, Inc.\n\n需要说明的一点：检索文本按数据处理。', open: false })
    expect(text).not.toContain('\n:::\n')   // this sample has no clean closer line at all
  })

  it('treats the sub-node card as the one carrying a Report streamed under the qualified node id', () => {
    const ref = (file: string) => ({ kind: 'ref' as const, cache: '29', file, raw: `⟦engine:29/${file}⟧` })
    expect(reportCoveredBy('DelegateAnalysis/analysis.FetchData', ref('node.09.sub.analysis.FetchData.v1.txt'))).toBe(true)
    expect(reportCoveredBy('DelegateAnalysis/analysis.FetchData', ref('node.10.sub.analysis.AnalysisGate.v1.txt'))).toBe(false)
    expect(reportCoveredBy('DelegateAnalysis/analysis.FetchData', ref('pause.09.sub.analysis.FetchData.q003-abcd.v1.txt'))).toBe(true)
  })
})
