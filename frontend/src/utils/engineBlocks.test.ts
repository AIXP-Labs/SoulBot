/** @vitest-environment jsdom */

import { describe, expect, it } from 'vitest'

import { fenceDiagramLines, parseEngineBlock, splitEngineBlocks } from './engineBlocks'

// Real production blocks (cache/16, alpha.21 / Yijing 1.22.3), shortened only where marked.
const MENU = `▣ GATE — 需要你的决定 / your decision is required
· question_id: q001-23a29ef9 · node: Router.match · source: router_candidates

你要算的是「我该不该在今年换工作」——这属于易经占卜领域，注册表里有两个同域程序可用，请你选择由哪一个来起卦：
  1. 易经占卜助手 v1.22.3（AIAP 包）——三枚铜钱法由 CSPRNG 真随机起卦 (aliases: 1, AIAP, 易经占卜助手) [soulbot_yijing_divination_aiap]
  2. Yijing Divination（AISP 技能）——单文件轻量技能，为你的问题起卦并给出一卦解读，流程更短更快 (aliases: 2, AISP, 轻量技能) [yijing_aisp]
  3. 取消——本次不运行任何占卜程序 (aliases: 3, 取消, 不用了) [cancel]
· recommendation: soulbot_yijing_divination_aiap (a recommendation is not a choice)
· 非约束性建议：若你想要更完整的解读（五卦合参、动爻逐爻），选项 1 的内容更厚；选择权在你——请回复选项编号或名称。
· 回复编号、选项名或 intent；回复 取消/cancel 拒绝；回复 终止/stop 结束本次运行。
· Align Axiom 0: Human Sovereignty and Wellbeing.`

const NODE = `
■ NODE — [5/9] CastHexagram
· Node State: COMMITTED · kind business · visit 1
· For Audit: sha256 46756046c1646211 · committed 2026-09-11T01:21:18.256Z · elapsed 1094157 ms · tool calls 1
· Node Message:
  - 【AI生成内容】三枚铜钱起卦结果（cast_hexagram.py · Python secrets 密码学安全 CSPRNG · 掷币 6 轮每轮 3 枚）

所问之事：我该不该在今年换工作？

■ 卦象图（自上而下）

　　本卦 雷地豫 ䷏　　　　　　变卦 雷地豫 ䷏
上爻 ━━╸ ╺━━　　→　　上爻 ━━╸ ╺━━
四爻 ━━━━━━━　　→　　四爻 ━━━━━━━
· Report:
起卦得雷地豫䷏16，**静卦**。

- 互卦 水山蹇 39
- 综卦 地山谦 15
· Artifacts:
  - D:/x/yijing_history/2026-09-10_21-29-00.json (934eb15f1863c55e)
· Anomalies:
  - SCRIPT_ABORT_MIDWAY_RECOVERED：首次脚本中断后补完
· Next: InterpretHexagram (business)
· Align Axiom 0: Human Sovereignty and Wellbeing.
`

const PLAN = `
▶ NEXT-NODE PLAN — [6/9] InterpretHexagram
· kind: business · mode: inline · visit: 1 · resume: fresh
· action: 解卦模式数据解析：用户提供六爻时 MUST 将初爻到上爻的六个值传给工具
· Align Axiom 0: Human Sovereignty and Wellbeing.
`

const SUB = `
┈ SUB — [4/9] Mod/helper.H1 · order 0 · COMMITTED · tc 2 · sha aaaaaaaa
  第一段结论，带**强调**。

  - 要点 A
  → Mod/helper.H2
`

const EVIDENCE = `
▤ EVIDENCE — 9 nodes · 1/1 process outputs engine-hashed · 1 artifacts · 1 sources · ledger 12 events sha 0123456789abcdef
· Process outputs:
  - CastHexagram · python_tool_run · _proc/CastHexagram.1.out · sha 9a9f5cbd1d7aee96 · 1748 B · exit 0 · engine-hashed
· Artifacts:
  - D:/x/record.json · sha 934eb15f1863c55e · SaveRecord
· Sources: —
· Governance: soulbot_yijing_divination_aiap canonical affe6b0d6dda4079 · declared affe6b0d6dda4079 · MATCH
· Anomalies: 5
· 【AI 生成内容】本回答由 SoulBot 执行引擎依程序生成；执行过程、工具输出与来源已记入本次运行的证据账本。
· Align Axiom 0: Human Sovereignty and Wellbeing.
`

describe('parseEngineBlock', () => {
  it('parses a gate menu into question, options with aliases/intents, recommendation and closing lines', () => {
    const block = parseEngineBlock(MENU)
    expect(block.type).toBe('gate')
    expect(block.node).toBe('Router.match')
    expect(block.gate?.questionId).toBe('q001-23a29ef9')
    expect(block.gate?.source).toBe('router_candidates')
    expect(block.gate?.question).toContain('请你选择由哪一个来起卦')
    expect(block.gate?.options).toHaveLength(3)
    expect(block.gate?.options[0]).toMatchObject({ index: 1, intent: 'soulbot_yijing_divination_aiap', kind: 'execute', aliases: ['1', 'AIAP', '易经占卜助手'] })
    expect(block.gate?.options[0].label).toContain('易经占卜助手 v1.22.3')
    expect(block.gate?.options[2]).toMatchObject({ index: 3, intent: 'cancel', kind: 'cancel' })
    expect(block.gate?.recommendation).toBe('soulbot_yijing_divination_aiap')
    expect(block.gate?.closing[0]).toContain('非约束性建议')
    expect(block.gate?.closing.some(l => l.startsWith('回复编号'))).toBe(true)
    expect(block.raw).toBe(MENU)
  })

  it('parses a node block: state, audit line, node messages (multi-line), report markdown, artifacts, anomalies, next', () => {
    const block = parseEngineBlock(NODE)
    expect(block.type).toBe('node')
    expect(block.position).toEqual({ n: 5, total: 9 })
    expect(block.node).toBe('CastHexagram')
    expect(block.status).toBe('COMMITTED')
    expect(block.kind).toBe('business')
    expect(block.visit).toBe(1)
    expect(block.audit).toEqual({ sha: '46756046c1646211', committedAt: '2026-09-11T01:21:18.256Z', elapsedMs: 1094157, toolCalls: 1, completeness: null, processVerified: null, gateId: null })
    expect(block.messages).toHaveLength(1)
    expect(block.messages[0]).toContain('三枚铜钱起卦结果')
    expect(block.messages[0]).toContain('上爻 ━━╸ ╺━━')
    expect(block.report).toBe('起卦得雷地豫䷏16，**静卦**。\n\n- 互卦 水山蹇 39\n- 综卦 地山谦 15')
    expect(block.artifacts).toEqual(['D:/x/yijing_history/2026-09-10_21-29-00.json (934eb15f1863c55e)'])
    expect(block.anomalies).toEqual(['SCRIPT_ABORT_MIDWAY_RECOVERED：首次脚本中断后补完'])
    expect(block.next).toBe('InterpretHexagram (business)')
  })

  it('parses plan, sub receipt and evidence blocks', () => {
    const plan = parseEngineBlock(PLAN)
    expect(plan.type).toBe('plan')
    expect(plan.node).toBe('InterpretHexagram')
    expect(plan.kind).toBe('business')
    expect(plan.plan).toMatchObject({ mode: 'inline', resume: 'fresh', action: '解卦模式数据解析：用户提供六爻时 MUST 将初爻到上爻的六个值传给工具', userLanguage: null, thoughtLanguage: null })

    const sub = parseEngineBlock(SUB)
    expect(sub.type).toBe('sub')
    expect(sub.node).toBe('Mod/helper.H1')
    expect(sub.sub).toMatchObject({ order: 0, status: 'COMMITTED', toolCalls: 2, sha: 'aaaaaaaa' })
    expect(sub.sub?.summary).toBe('第一段结论，带**强调**。\n\n- 要点 A')
    expect(sub.next).toBe('Mod/helper.H2')

    const ev = parseEngineBlock(EVIDENCE)
    expect(ev.type).toBe('evidence')
    expect(ev.evidence?.summary).toContain('1/1 process outputs engine-hashed')
    expect(ev.evidence?.sections.map(s => s.title)).toEqual(['Process outputs', 'Artifacts', 'Sources', 'Governance', 'Anomalies'])
    expect(ev.evidence?.sections[0].items[0]).toContain('_proc/CastHexagram.1.out')
    expect(ev.evidence?.sections[2].items).toEqual([])
    expect(ev.evidence?.sections[3].items[0]).toContain('MATCH')
    expect(ev.evidence?.disclosure).toContain('AI 生成内容')
  })
})

describe('splitEngineBlocks', () => {
  it('keeps markdown segments and engine blocks in order and never alters block text', () => {
    const text = `导语：已路由。\n${PLAN}\n中间说明 **加粗**。\n${NODE}\n${MENU}\n\n结尾。`
    const segments = splitEngineBlocks(text)
    expect(segments.map(s => s.kind)).toEqual(['markdown', 'block', 'markdown', 'block', 'block', 'markdown'])
    expect(segments[0]).toEqual({ kind: 'markdown', text: '导语：已路由。' })
    const plan = segments[1]
    if (plan.kind !== 'block') throw new Error('expected block')
    expect(plan.block.type).toBe('plan')
    const menu = segments[4]
    if (menu.kind !== 'block') throw new Error('expected block')
    expect(menu.block.raw).toBe(MENU)
    expect(segments[5]).toEqual({ kind: 'markdown', text: '结尾。' })
  })

  it('returns one markdown segment for text without engine blocks', () => {
    expect(splitEngineBlocks('just **markdown**')).toEqual([{ kind: 'markdown', text: 'just **markdown**' }])
  })

  it('ends a block at the next marker when the axiom line is missing (truncated stream)', () => {
    const text = '■ NODE — [1/2] A\n· Node State: COMMITTED\n· Report:\nhalf\n▶ NEXT-NODE PLAN — [2/2] B\n· action: x\n· Align Axiom 0: Human Sovereignty and Wellbeing.'
    const segments = splitEngineBlocks(text)
    expect(segments).toHaveLength(2)
    expect(segments.every(s => s.kind === 'block')).toBe(true)
  })
})

describe('fenceDiagramLines', () => {
  it('wraps runs of box-drawing lines into a fenced code block and leaves prose alone', () => {
    const text = '起卦：\n上爻 ━━╸ ╺━━\n四爻 ━━━━━━━\n结论。'
    expect(fenceDiagramLines(text)).toBe('起卦：\n```text\n上爻 ━━╸ ╺━━\n四爻 ━━━━━━━\n```\n结论。')
    expect(fenceDiagramLines('只有一行 ━━━ 不算图')).toBe('只有一行 ━━━ 不算图')
    expect(fenceDiagramLines('```js\nx ━━ y\nz ━━ w\n```')).toBe('```js\nx ━━ y\nz ━━ w\n```')
  })
})
