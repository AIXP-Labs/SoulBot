/** @vitest-environment jsdom */

import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import ChatMessage from './ChatMessage.vue'
import { parseEngineBlock } from '@/utils/engineBlocks'

const MENU = `▣ GATE — 需要你的决定 / your decision is required
· question_id: q002-70ad2008 · node: CastHexagram · source: user_gate

起卦前请您裁决：重复占卜守卫命中。
  1. 查看最近一次既往记录 [show_record_20260910_190514]
  2. 查看较早一次既往记录 [show_record_20260910_182020]
  3. 仍然重新起卦——请为我掷三枚铜钱，重新起一卦 [recast]
  4. 取消本次占卜 [cancel]
· recommendation: show_record_20260910_190514 (a recommendation is not a choice)
· 非约束性建议（供参考，绝不代替您选择）：推荐选 ①。
· 回复编号、选项名或 intent；回复 取消/cancel 拒绝；回复 终止/stop 结束本次运行。
· Align Axiom 0: Human Sovereignty and Wellbeing.`

const NODE = `
■ NODE — [5/9] CastHexagram
· Node State: COMMITTED · kind business · visit 1
· For Audit: sha256 46756046c1646211 · committed 2026-09-11T01:21:18.256Z · elapsed 1094157 ms · tool calls 1
· Node Message:
  - 【AI生成内容】三枚铜钱起卦结果

上爻 ━━╸ ╺━━　　→　　上爻 ━━╸ ╺━━
四爻 ━━━━━━━　　→　　四爻 ━━━━━━━
· Report:
起卦得**雷地豫**䷏16。

| 卦 | 名 |
|---|---|
| 互卦 | 水山蹇 |
· Artifacts:
  - D:/x/record.json (934eb15f1863c55e)
· Anomalies:
  - SCRIPT_ABORT_MIDWAY_RECOVERED：首次脚本中断后补完
· Next: InterpretHexagram (business)
· Align Axiom 0: Human Sovereignty and Wellbeing.
`

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(component: any, props: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(component, props)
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

describe('EngineBlockCard', () => {
  it('renders a gate as its text - the options as written, no buttons (doc 107) - and the state in the head', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(MENU), answerable: true, gateState: 'WAITING_USER' })
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)
    expect(el.querySelectorAll('button')).toHaveLength(0)
    const text = el.querySelector('[data-testid="eb-gate-text"]')?.textContent ?? ''
    expect(text).toContain('重复占卜守卫命中')
    expect(text).toContain('查看最近一次既往记录 [show_record_20260910_190514]')
    expect(text).toContain('取消本次占卜 [cancel]')
    expect(text).toContain('recommendation: show_record_20260910_190514')
    expect(text).toContain('回复编号、选项名或 intent')
    expect(el.querySelector('.eb-meta')?.textContent).toContain('q002-70ad2008')
    expect(el.querySelector('.eb')?.getAttribute('data-status')).toBe('WAITING_USER')

    const closed = mount(EngineBlockCard, { block: parseEngineBlock(MENU), answerable: false, gateState: 'ANSWERED' })
    expect(closed.querySelectorAll('button')).toHaveLength(0)
    expect(closed.querySelector('.eb')?.getAttribute('data-status')).toBe('ANSWERED')
  })

  it('renders a node block with audit meta, markdown report (table, emphasis), monospaced diagram, artifacts and anomalies', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(NODE) })
    expect(el.querySelector('.eb')?.getAttribute('data-status')).toBe('COMMITTED')
    expect(el.querySelector('.eb-title')?.textContent).toBe('[5/9] CastHexagram')
    expect(el.querySelector('[data-testid="eb-audit"]')?.textContent).toContain('sha 46756046c1646211')
    expect(el.querySelector('[data-testid="eb-audit"]')?.textContent).toContain('tool calls 1')
    expect(el.querySelector('.eb-section .eb-body strong')?.textContent).toBe('雷地豫')
    expect(el.querySelector('.eb-section table')).not.toBeNull()
    const pre = el.querySelector('.eb-section pre code')
    expect(pre?.textContent).toContain('上爻 ━━╸ ╺━━')
    expect(el.querySelector('.eb-list code')?.textContent).toContain('D:/x/record.json')
    expect(el.querySelector('.eb-anomalies li')?.textContent).toContain('SCRIPT_ABORT_MIDWAY_RECOVERED')
    expect(el.querySelector('.eb-next')?.textContent).toContain('InterpretHexagram')
    expect(el.querySelector('script')).toBeNull()
  })

  it('shows the provenance footer when a source is given', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(NODE), source: { file: '_public/node.05.CastHexagram.v1.txt', sha256: 'b'.repeat(64), mtime: '2026-09-11T01:21:18.256Z' } })
    expect(el.querySelector('.eb-source')?.textContent).toContain('来源 _public/node.05.CastHexagram.v1.txt · sha bbbbbbbb')
  })
})

describe('ChatMessage with engine blocks', () => {
  it('splits an agent message into markdown and block cards; the gate card carries no buttons (doc 107)', () => {
    const text = `已路由到易经程序。\n${NODE}\n${MENU}`
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, answerable: true })
    expect(el.querySelectorAll('.msg-segments > .markdown-body')).toHaveLength(1)
    expect(el.querySelectorAll('.msg-segments > .eb')).toHaveLength(2)
    expect(el.querySelector('.msg-segments > .markdown-body')?.textContent).toContain('已路由到易经程序')
    expect(el.querySelectorAll('.eb-option-btn')).toHaveLength(0)
    expect(el.querySelector('.eb[data-type="gate"] [data-testid="eb-gate-text"]')?.textContent).toContain('仍然重新起卦')
  })

  it('keeps plain markdown messages as before', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '**bold** answer' })
    expect(el.querySelector('.msg-segments > .markdown-body strong')?.textContent).toBe('bold')
    expect(el.querySelector('.eb')).toBeNull()
  })
})

describe('final answer block', () => {
  it('renders the write-once final answer as plain markdown under a 终答 badge', async () => {
    const { finalAnswerBlock } = await import('@/utils/engineBlocks')
    const el = mount(EngineBlockCard, { block: finalAnswerBlock('\n以下是结果。\n\n### 结论\n\n**支持**换。\n') })
    expect(el.querySelector('.eb')?.getAttribute('data-type')).toBe('final')
    expect(el.querySelector('.eb-badge')?.textContent).toBe('终答')
    expect(el.querySelector('.eb-body h3')?.textContent).toBe('结论')
    expect(el.querySelector('.eb-body strong')?.textContent).toBe('支持')
  })
})
