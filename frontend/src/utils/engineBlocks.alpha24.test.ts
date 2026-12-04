/** @vitest-environment jsdom */

// alpha.24 (04 series doc 46): the gate menu and the run-ended report are human_output_v5 robot blocks like the final
// answer (🤖 … guard … ⚠️ ⚓ footer); guards that arrive glued to prose or to each other (the model dropped a newline,
// the host joins ACP parts without a separator) and Windows line endings must not break the split.
import { describe, expect, it } from 'vitest'

import fx from './__fixtures__/alpha23_blocks.json'
import { AXIOM_LINE, parseEngineBlock, splitEngineBlocks } from './engineBlocks'

// The visible text of production cache/19's gate turn (session 4162d083, 2026-09-11 04:20Z), byte-faithful in the parts
// that matter: CRLF, the PLAN's opening guard glued to the preceding sentence, the PLAN's closing guard glued to the
// menu's opening guard (ten dots).
const PROD_GATE_TURN = [
  "I'll start by reading the execute engine entry.·····",
  '',
  '▶ NEXT-NODE PLAN — [1/1] Router.match',
  'node=Router.match · kind=engine · execute_mode=inline · visit=1 · resume=fresh',
  'planned_action=Read input_authority.user_message and input_authority.registry_snapshot. AIAP packages and AISP skills are peers, each …',
  'User_Language=中文',
  'Thought_Output_MUST_USE=中文',
  'MUST_execute_STRICTLY_per_plan=YES · MUST_commit_via_node_commit=YES · report_MUST_align_user_summary=YES',
  'node_workflow: ① next-node served this PLAN · ② execute STRICTLY per PLAN · ③ node-commit renders the node info',
  'RULE: MUST ALL BE YES',
  'Align Axiom 0: Human Sovereignty and Wellbeing',
  '',
  '··········',
  '',
  '▣ GATE — 需要你的决定 / your decision is required',
  '· question_id: q001-386c4575 · node: Router.match · source: router_candidates',
  '',
  '您的占卜请求同时契合两个同域程序，请选择由哪一个来为您起卦解卦：',
  '  1. 易经占卜助手（AIAP 包 soulbot_yijing_divination_aiap v1.23.0）——CSPRNG 真随机三枚铜钱法起卦，本卦／变卦／互卦／综卦／错卦五卦全覆盖，含动爻爻辞逐爻解读与综合占断 (aliases: 1, aiap, 易经占卜助手, 占卜助手) [soulbot_yijing_divination_aiap]',
  '  2. Yijing Divination（AISP 技能 yijing_aisp）——单文件轻量技能，为所问之事起卦并给出卦象解读 (aliases: 2, aisp, 轻量, 技能) [yijing_aisp]',
  '  3. 取消——本次不运行任何占卜程序 (aliases: 3, 不用了, 算了, 取消) [cancel]',
  '· recommendation: soulbot_yijing_divination_aiap (a recommendation is not a choice)',
  '· 非约束性建议：问的是「今年是否换工作」这类需要权衡取舍的事，建议选第 1 项（五卦全覆盖、动爻逐爻解读，推演更充分）；若只想要一次简洁起卦，第 2 项已足够。这只是建议，请您决定。',
  '· 回复编号、选项名或 intent；回复 取消/cancel 拒绝；回复 终止/stop 结束本次运行。',
  '· Align Axiom 0: Human Sovereignty and Wellbeing.',
  '',
  '·····',
].join('\r\n')

describe('alpha.24 robot envelopes', () => {
  it('parses the robot gate menu: 🤖 stripped, options, recommendation, no in-body Axiom line, localized footer', () => {
    const gate = parseEngineBlock(fx.menu)
    expect(gate.type).toBe('gate')
    expect(gate.robot).toBe(true)
    expect(gate.format).toBe('v6')
    expect(gate.title).toBe('需要你的决定 / your decision is required')
    expect(gate.node).toBe('CastHexagram')
    expect(gate.gate?.questionId).toBe('q002-70ad2008')
    expect(gate.gate?.options).toHaveLength(3)
    expect(gate.gate?.options[1]).toMatchObject({ index: 2, intent: 'recast', aliases: ['3', '重掷'] })
    expect(gate.gate?.options[2]).toMatchObject({ kind: 'cancel' })
    expect(gate.gate?.recommendation).toBe('show_record_20260910_190514')
    expect(gate.gate?.closing.some(l => l.includes('Align Axiom'))).toBe(false)
    expect(gate.footer).toBe(`⚠️AI生成内容 ⚓${AXIOM_LINE}`)
    expect(parseEngineBlock(fx.menu_en).footer).toBe(`⚠️AI-generated content ⚓${AXIOM_LINE}`)
    const hinted = parseEngineBlock(fx.menu_hint)
    expect(hinted.gate?.closing.some(l => l.startsWith('未识别的回复'))).toBe(true)
    expect(hinted.footer).toContain('⚓')
  })

  it('still parses the alpha.23 guarded gate menu (no 🤖, Axiom line in the body)', () => {
    const legacy = parseEngineBlock(fx.menu_guarded_alpha23)
    expect(legacy.type).toBe('gate')
    expect(legacy.robot).toBe(false)
    expect(legacy.footer).toBeNull()
    expect(legacy.gate?.options).toHaveLength(3)
    expect(legacy.gate?.recommendation).toBe('show_record_20260910_190514')
  })

  it('parses the robot run-ended report (cancel and fatal)', () => {
    const ended = parseEngineBlock(fx.ended)
    expect(ended.type).toBe('ended')
    expect(ended.robot).toBe(true)
    expect(ended.title).toBe('human_termination (by host) at 2026-09-11T02:00:00Z')
    expect(ended.node).toBe('A')
    expect(ended.report).toBe('RUN_CANCELLED')
    expect(ended.footer).toBe(`⚠️AI生成内容 ⚓${AXIOM_LINE}`)
    const fatal = parseEngineBlock(fx.ended_fatal)
    expect(fatal.type).toBe('ended')
    expect(fatal.node).toBe('Mod/x.Y')
    expect(fatal.report).toBe('MODULE_RECURSION_NO_PROGRESS')
    expect(fatal.anomalies).toEqual(['FATAL ENTRY_NOT_FOUND: main.aisop.json missing'])
    expect(fatal.footer).toBe(`⚠️AI-generated content ⚓${AXIOM_LINE}`)
    const legacy = parseEngineBlock(fx.ended_guarded_alpha23)
    expect(legacy.type).toBe('ended')
    expect(legacy.robot).toBe(false)
    expect(legacy.report).toBe('RUN_CANCELLED')
  })

  it('keeps the final answer envelope', () => {
    const fin = parseEngineBlock(fx.final)
    expect(fin.type).toBe('final')
    expect(fin.robot).toBe(true)
    expect(fin.report.startsWith('以下是本次占卜的完整结果。')).toBe(true)
    expect(fin.footer).toBe(`⚠️AI生成内容 ⚓${AXIOM_LINE}`)
  })

  it('splits the real production gate turn: glued guards and CRLF become framing, the PLAN and the gate become cards', () => {
    const segments = splitEngineBlocks(PROD_GATE_TURN)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'block', 'block'])
    expect(segments[0]).toEqual({ kind: 'markdown', text: "I'll start by reading the execute engine entry." })
    const plan = segments[1]
    if (plan.kind !== 'block') throw new Error('expected block')
    expect(plan.block.type).toBe('plan')
    expect(plan.block.node).toBe('Router.match')
    expect(plan.block.plan.userLanguage).toBe('中文')
    const gate = segments[2]
    if (gate.kind !== 'block') throw new Error('expected block')
    expect(gate.block.type).toBe('gate')
    expect(gate.block.gate?.questionId).toBe('q001-386c4575')
    expect(gate.block.gate?.options).toHaveLength(3)
    expect(gate.block.gate?.options[0].label).toContain('易经占卜助手')
    expect(gate.block.raw.includes('·')).toBe(true)   // the block's own "· question_id" lines
    expect(gate.block.raw.includes('·····')).toBe(false)
    expect(segments.some(s => s.kind === 'markdown' && s.text.includes('·····'))).toBe(false)
  })

  it('splits a robot gate glued to the preceding sentence and a robot run-ended block after it', () => {
    const text = `收到你的请求。${fx.menu.replace(/^\n/, '')}继续。${fx.ended}`
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => (s.kind === 'block' ? s.block.type : 'md'))).toEqual(['md', 'gate', 'md', 'ended'])
    const gate = segments[1]
    if (gate.kind !== 'block') throw new Error('expected block')
    expect(gate.block.robot).toBe(true)
    expect(gate.block.footer).toContain('⚓')
    expect(segments[2]).toEqual({ kind: 'markdown', text: '继续。' })
  })
})
