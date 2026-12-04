/** @vitest-environment jsdom */

// alpha.45 (04 series doc 88 / 91) / doc 107: the `:::gate` fence opens a live decision card that shows the streamed text as
// written - question, explanation, advice, the numbered options with their sentences (alpha.50), closing - with no buttons and
// no waiting tail (user 「前端不需要特殊排版，直接输出内容，去按钮，去等待引擎菜单尾巴」); the engine's menu (reference or inline
// block) completes it with the question id and the gate state, and the text the human was reading stays.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import type { EngineBlock } from '@/types'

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

function eb(kind: string, file: string, text: string, extra: Record<string, unknown> = {}): EngineBlock {
  return { kind, file, text, sha256: 'a'.repeat(64), mtime: '2026-09-15T00:00:00Z', ...extra } as unknown as EngineBlock
}

const GATE_TEXT = ':::gate CastHexagram\n今天已为同一问题起过卦，要重新起卦吗？\n\n· 说明: 24 小时内同题重复占卜的守卫；沿用与重起的差别是卦象是否更新。\n· 建议: 建议沿用今日卦象（建议不是选择）。\n· 请回复编号或选项名。\n'
// alpha.50 (doc 104 / 106): the streamed text carries the numbered options, each with its own sentences
const GATE_TEXT_OPTIONS = ':::gate CastHexagram\n今天已为同一问题起过卦，现在需要您决定：\n\n· 说明: 这道门决定接下来走哪条路。\n· 建议: 建议选 1（建议不是选择）。\n1. 查看最近一次既往记录（建议）\n不重新起卦，把已有的完整解读取出来交给您。本次不消耗新卦。\n2. 仍然重新起卦\n照常真随机起卦，得新卦后走完解读并写入历史。\n3. 取消本次占卜\n本轮到此为止，不起卦也不保存。\n· 请回复编号或选项名，也可以用自己的话说明。\n'

describe('gate identity binding (alpha.121)', () => {
  const driftMenu = fx.menu_alpha28
    .replaceAll('q002-70ad2008', 'q002-aebeb036')
    .replace('source: user_gate', 'source: hsaw_doubt')
    .replace('您在最近 24 小时内已就同一问题占卜过，请选择如何继续。', '执行中的程序文件发生变化：CHANGED: AIAP.md。')
    .replace('查看最近一次既往记录', '恢复原文件后复核')
    .replace('仍然重新起卦', '取消本次运行')
    .replace('  3. 取消本次占卜 [cancel]\n', '')

  it.each(['ref', 'inline', 'fallback'])('never attaches an unrelated stream to a replacement integrity gate (%s)', mode => {
    const file = 'menu.q002-aebeb036.txt'
    const block = eb('menu', file, driftMenu, { question_id: 'q002-aebeb036', gate_state: 'WAITING_USER' })
    const refBlocks = new Map([['21/' + file, block]])
    const suffix = mode === 'ref' ? `⟦engine:21/${file}⟧` : mode === 'inline' ? driftMenu : ''
    const original = GATE_TEXT_OPTIONS + ':::\n\n' + suffix
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: original, refBlocks,
      liveCache: mode === 'fallback' ? '21' : null, streaming: mode === 'fallback', answerable: true })
    const card = el.querySelector('[data-testid="eb-live-gate"]')!
    const body = card.querySelector('[data-testid="eb-gate-text"]')!
    expect(card.textContent).toContain('question q002-aebeb036')
    expect(body.textContent).toContain('CHANGED: AIAP.md')
    expect(body.textContent).toContain('恢复原文件后复核')
    expect(body.textContent).not.toContain('不重新起卦，把已有的完整解读取出来交给您。')
    const draft = card.querySelector('[data-testid="eb-unbound-gate"]')!
    expect(draft.textContent).toContain('不重新起卦，把已有的完整解读取出来交给您。')
    expect(draft.textContent).not.toContain('q002-aebeb036')
    expect(draft.textContent).not.toContain('sha256')
    expect(original).toBe(GATE_TEXT_OPTIONS + ':::\n\n' + suffix)
  })

  it.each([
    ['label', GATE_TEXT_OPTIONS],
    ['number', GATE_TEXT_OPTIONS.replace('2. 仍然重新起卦', '4. 仍然重新起卦')],
    ['order', GATE_TEXT_OPTIONS.replace('1. 查看最近一次既往记录（建议）', '1. 仍然重新起卦').replace('2. 仍然重新起卦', '2. 查看最近一次既往记录')],
    ['count', GATE_TEXT_OPTIONS.replace('3. 取消本次占卜', '取消本次占卜')],
  ])('keeps authoritative options on a %s mismatch', (_, stream) => {
    const menu = _ === 'label' ? fx.menu : fx.menu_alpha28
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: stream + ':::\n\n' + menu })
    expect(el.querySelector('[data-testid="eb-unbound-gate"]')).not.toBeNull()
    expect(el.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('[recast]')
  })

  it('does not bind two business choices to two integrity choices (natural Chrome regression)', () => {
    const stream = ':::gate CastHexagram\nSave needs a decision.\n\n| No. | Choice | Effect |\n|---|---|---|\n| 1 | Confirm Save (recommended) | Continue to Save. |\n| 2 | Decline Save | Go to Sorry. |\n:::\n\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: stream + driftMenu })
    const body = el.querySelector('[data-testid="eb-gate-text"]')!
    expect(body.textContent).toContain('恢复原文件后复核')
    expect(body.textContent).not.toContain('Confirm Save')
    expect(el.querySelector('[data-testid="eb-unbound-gate"] table')?.textContent).toContain('Confirm Save')
  })

  it('does not bind identical choices from a different node', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: GATE_TEXT_OPTIONS + ':::\n\n' + fx.menu_alpha28.replace('node: CastHexagram', 'node: Other') })
    expect(el.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('[recast]')
    expect(el.querySelector('[data-testid="eb-unbound-gate"]')).not.toBeNull()
  })
})

describe('live decision card (alpha.45 / doc 107)', () => {
  it('opens the decision card with the streamed text as written: no buttons, no sections, no waiting tail', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: GATE_TEXT_OPTIONS, streaming: true })
    const card = el.querySelector('[data-testid="eb-live-gate"]')!
    expect(card).not.toBeNull()
    expect(card.getAttribute('data-type')).toBe('gate')
    expect(card.querySelector('[data-testid="eb-live-state"]')?.textContent).toContain('writing')
    const text = card.querySelector('[data-testid="eb-gate-text"]')?.textContent ?? ''
    expect(text).toContain('今天已为同一问题起过卦，现在需要您决定')
    expect(text).toContain('说明: 这道门决定接下来走哪条路。')
    expect(text).toContain('建议: 建议选 1（建议不是选择）。')
    expect(text).toContain('查看最近一次既往记录（建议）')
    expect(text).toContain('不重新起卦，把已有的完整解读取出来交给您。')
    expect(text).toContain('取消本次占卜')
    expect(text).toContain('请回复编号或选项名，也可以用自己的话说明。')
    expect(text.indexOf('说明:')).toBeLessThan(text.indexOf('建议:'))
    expect(text.indexOf('建议:')).toBeLessThan(text.indexOf('查看最近一次既往记录'))
    expect(card.querySelectorAll('button')).toHaveLength(0)
    expect(card.querySelector('[data-testid="eb-gate-explanation"]')).toBeNull()
    expect(card.querySelector('[data-testid="eb-gate-advice"]')).toBeNull()
    expect(card.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
    expect(el.textContent).not.toContain('awaiting the engine menu')
    expect(el.textContent).not.toContain(':::')
    expect(el.querySelector('[data-testid="eb-live-node"]')).toBeNull()
  })

  it('completes the card with the engine menu: question id and state from the menu, the streamed text stays, still no buttons', () => {
    const refBlocks = new Map<string, EngineBlock>([['21/menu.q002-70ad2008.txt', eb('menu', 'menu.q002-70ad2008.txt', fx.menu_alpha28, { question_id: 'q002-70ad2008', gate_state: 'WAITING_USER' })]])
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: GATE_TEXT_OPTIONS + ':::\n\n⟦engine:21/menu.q002-70ad2008.txt⟧\n', answerable: true, refBlocks })
    expect(el.querySelectorAll('.eb[data-type="gate"]')).toHaveLength(1)
    const card = el.querySelector('[data-testid="eb-live-gate"]')!
    expect(card.querySelector('[data-testid="eb-live-state"]')).toBeNull()
    expect(card.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
    expect(card.querySelectorAll('button')).toHaveLength(0)
    expect(card.textContent).toContain('question q002-70ad2008')
    expect(card.getAttribute('data-status')).toBe('WAITING_USER')
    const text = card.querySelector('[data-testid="eb-gate-text"]')?.textContent ?? ''
    expect(text).toContain('不重新起卦，把已有的完整解读取出来交给您。')   // the text the human was reading
    expect(text).not.toContain('[show_record_20260910_190514]')          // not the menu's own layout
    expect(card.querySelector('[data-testid="eb-fallback"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
    const pending = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: GATE_TEXT_OPTIONS + ':::\n\n⟦engine:21/menu.q002-70ad2008.txt⟧\n' })
    expect(pending.querySelector('[data-testid="eb-live-gate"] [data-testid="eb-live-tail"]')).toBeNull()   // the menu is still being fetched: no tail either
    expect(pending.querySelector('[data-testid="eb-live-gate"] [data-testid="eb-gate-text"]')?.textContent).toContain('仍然重新起卦')
    expect(pending.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })

  it('a streamed text with the options as a Markdown table (alpha.51) stays as well, rendered as a table (doc 112 §3)', () => {
    const table = ':::gate CastHexagram\n要重新起卦吗？\n\n· 说明: **守卫**命中。\n· 建议: 建议 1（建议不是选择）。\n\n| 编号 | 选项 | 说明 |\n|---|---|---|\n| 1 | **查看最近一次既往记录**（建议） | 不重新起卦，把已有解读交给您。 |\n| 2 | 仍然重新起卦 | 照常真随机起卦。 |\n| 3 | 取消本次占卜 | 本轮到此为止。 |\n\n· 请回复编号或选项名。\n'
    const refBlocks = new Map<string, EngineBlock>([['21/menu.q002-70ad2008.txt', eb('menu', 'menu.q002-70ad2008.txt', fx.menu_alpha28, { question_id: 'q002-70ad2008', gate_state: 'WAITING_USER' })]])
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: table + ':::\n\n⟦engine:21/menu.q002-70ad2008.txt⟧\n', answerable: true, refBlocks })
    const card = el.querySelector('[data-testid="eb-live-gate"]')!
    expect(card.textContent).toContain('question q002-70ad2008')
    const body = card.querySelector('[data-testid="eb-gate-text"]')!
    expect(body.querySelector('table')).not.toBeNull()
    expect(body.querySelectorAll('tbody tr')).toHaveLength(3)
    expect(body.querySelector('strong')?.textContent).toBe('守卫')
    expect(body.textContent).toContain('不重新起卦，把已有解读交给您。')
    expect(body.textContent).not.toContain('[show_record_20260910_190514]')   // the menu's own layout is not shown
  })

  it('an older streamed text without option lines gives way to the menu text once the menu is there', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: GATE_TEXT + ':::\n\n' + fx.menu, answerable: true })
    expect(el.querySelectorAll('.eb[data-type="gate"]')).toHaveLength(1)
    const text = el.querySelector('[data-testid="eb-live-gate"] [data-testid="eb-gate-text"]')?.textContent ?? ''
    expect(text).toContain('查看最近一次既往记录 [show_record_20260910_190514]')
    expect(text).toContain('起卦前请您裁决')
    expect(el.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
    expect(el.querySelectorAll('button')).toHaveLength(0)
  })

  it('a gate text streamed again before the menu (rejected option lines, alpha.50) replaces the first one', () => {
    const first = ':::gate CastHexagram\n第一稿。\n· 说明: 说明。\n· 建议: 建议。\n1. 查看\n2. 放弃\n· 请回复。\n:::\n\n'
    const second = ':::gate CastHexagram\n第二稿。\n· 说明: 说明。\n· 建议: 建议。\n1. 查看最近一次既往记录（建议）\n2. 仍然重新起卦\n3. 取消本次占卜\n· 请回复。\n:::\n\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: first + second + fx.menu_alpha28, answerable: true })
    const cards = el.querySelectorAll('.eb[data-type="gate"]')
    expect(cards).toHaveLength(1)
    expect(cards[0]!.textContent).toContain('第二稿')
    expect(cards[0]!.textContent).not.toContain('第一稿')
    expect(cards[0]!.textContent).toContain('question q002-70ad2008')
  })
})

// doc 95 (user 「决定卡应该在 node info 的后边，最后显示决定卡」): whatever order the model streamed and forwarded, the decision card comes after
// the node info it rests on - production cache/68 streamed `:::gate` first and forwarded the ⏸ WAITING_USER block last.
describe('decision card order (doc 95)', () => {
  const pauseRef = '⟦engine:21/pause.05.CastHexagram.q002-70ad2008.v1.txt⟧'
  const menuRef = '⟦engine:21/menu.q002-70ad2008.txt⟧'
  const blocks = () => new Map<string, EngineBlock>([
    ['21/pause.05.CastHexagram.q002-70ad2008.v1.txt', eb('pause', 'pause.05.CastHexagram.q002-70ad2008.v1.txt', fx.pause)],
    ['21/menu.q002-70ad2008.txt', eb('menu', 'menu.q002-70ad2008.txt', fx.menu, { question_id: 'q002-70ad2008', gate_state: 'WAITING_USER' })],
  ])
  const types = (el: Element) => [...el.querySelectorAll('.eb')].map(e => `${e.getAttribute('data-type')}:${e.getAttribute('data-testid') ?? 'ref'}`)

  it('gate text first, then the node texts and the pause block: the node card renders before the decision card', () => {
    const text = GATE_TEXT + ':::\n\n:::explain CastHexagram\n为什么要先问：守卫命中。\n:::\n\n' + pauseRef + '\n' + menuRef + '\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, answerable: true, refBlocks: blocks() })
    expect(types(el)).toEqual(['node:eb-live-node', 'gate:eb-live-gate'])
    expect(el.querySelector('[data-testid="eb-live-node"]')?.textContent).toContain('WAITING_USER')
    expect(el.querySelector('[data-testid="eb-live-gate"]')?.textContent).toContain('question q002-70ad2008')
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })

  it('gate text alone, then the engine pause block: the pause block renders before the decision card', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: GATE_TEXT + ':::\n\n' + pauseRef + '\n' + menuRef + '\n', answerable: true, refBlocks: blocks() })
    expect(types(el)).toEqual(['node:ref', 'gate:eb-live-gate'])
    expect(el.querySelector('.eb[data-type="node"]')?.textContent).toContain('WAITING_USER')
  })

  it('without fences a menu forwarded before its pause block still renders after it (matched by question id, then by node)', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: menuRef + '\n' + pauseRef + '\n', answerable: true, refBlocks: blocks() })
    expect(types(el)).toEqual(['node:ref', 'gate:ref'])
    const pending = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: menuRef + '\n' + pauseRef + '\n', answerable: true })   // nothing fetched yet: order by question id
    expect([...pending.querySelectorAll('[data-testid="eb-ref-pending"]')].map(e => e.textContent)).toHaveLength(2)
    expect(pending.querySelector('[data-testid="eb-ref-pending"]')?.textContent).toContain('pause.05')
  })

  it('a decision card with no node info in the message stays where it is', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '前言。\n' + GATE_TEXT + ':::\n' + menuRef + '\n后文。', answerable: true, refBlocks: blocks() })
    expect(types(el)).toEqual(['gate:eb-live-gate'])
    expect(el.textContent).toContain('后文。')
  })
})

// doc 99 §3: since alpha.46 the gate text streams LAST (report → explain → gate); it must stay its own live decision card instead of
// being absorbed into the node card that opened before it (production cache/70 lost the live decision card that way).
describe('gate text streamed after the node texts (doc 99 §3)', () => {
  it('keeps the decision card live and separate when :::gate follows :::report and :::explain of the same node', () => {
    const text = ':::report CastHexagram\n守卫命中：24 小时内已占过同一问题。\n:::\n\n:::explain CastHexagram\n为什么要先问。\n:::\n\n' + GATE_TEXT
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, streaming: true })
    const types = [...el.querySelectorAll('.eb')].map(e => `${e.getAttribute('data-type')}:${e.getAttribute('data-testid')}`)
    expect(types).toEqual(['node:eb-live-node', 'gate:eb-live-gate'])
    const gate = el.querySelector('[data-testid="eb-live-gate"]')!
    expect(gate.textContent).toContain('今天已为同一问题起过卦')
    expect(gate.querySelector('[data-testid="eb-gate-text"]')?.textContent).toContain('建议: 建议沿用今日卦象')
    expect(gate.querySelector('[data-testid="eb-live-state"]')?.textContent).toContain('writing')
    const node = el.querySelector('[data-testid="eb-live-node"]')!
    expect(node.textContent).toContain('守卫命中')
    expect(node.textContent).not.toContain('今天已为同一问题起过卦')
  })

  it('completes both cards from the pause block and the menu that arrive after the commit', () => {
    const refBlocks = new Map<string, EngineBlock>([
      ['21/pause.05.CastHexagram.q002-70ad2008.v1.txt', eb('pause', 'pause.05.CastHexagram.q002-70ad2008.v1.txt', fx.pause)],
      ['21/menu.q002-70ad2008.txt', eb('menu', 'menu.q002-70ad2008.txt', fx.menu, { question_id: 'q002-70ad2008', gate_state: 'WAITING_USER' })],
    ])
    const text = ':::report CastHexagram\n守卫命中。\n:::\n\n' + GATE_TEXT + ':::\n\n⟦engine:21/pause.05.CastHexagram.q002-70ad2008.v1.txt⟧\n⟦engine:21/menu.q002-70ad2008.txt⟧\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, answerable: true, refBlocks })
    const types = [...el.querySelectorAll('.eb')].map(e => `${e.getAttribute('data-type')}:${e.getAttribute('data-testid')}`)
    expect(types).toEqual(['node:eb-live-node', 'gate:eb-live-gate'])
    expect(el.querySelector('[data-testid="eb-live-node"]')?.textContent).toContain('WAITING_USER')
    expect(el.querySelector('[data-testid="eb-live-gate"]')?.textContent).toContain('question q002-70ad2008')
    expect(el.querySelectorAll('button')).toHaveLength(0)
    expect(el.querySelector('[data-testid="eb-live-tail"]')).toBeNull()
    expect(el.querySelector('[data-testid="eb-ref-pending"]')).toBeNull()
  })
})
