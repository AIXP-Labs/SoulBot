/** @vitest-environment jsdom */

// A reference arriving in pieces while streaming is held back until its closing bracket lands (cache/30, 2026-09-12).
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import ChatMessage from './ChatMessage.vue'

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

describe('dangling reference while streaming', () => {
  it('hides the unfinished fragment while streaming and shows the text before it', () => {
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '已读取入口。\n\n⟦engine:30/node', streaming: true })
    expect(el.textContent).not.toContain('⟦engine')
    expect(el.textContent).toContain('已读取入口。')
    const only = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '⟦engine:30/node.03', streaming: true })
    expect(only.querySelector('.msg-segments')?.textContent?.trim()).toBe('')
  })

  it('renders a complete reference as a card placeholder and a truly unterminated one as text once finished', () => {
    const done = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '已读取入口。\n\n⟦engine:30/node.03.Start.v1.txt⟧\n', streaming: true })
    expect(done.querySelector('[data-testid="eb-ref-pending"]')).not.toBeNull()
    const finished = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '已读取入口。\n\n⟦engine:30/node', streaming: false })
    expect(finished.textContent).toContain('⟦engine:30/node')
  })
})

describe('truncated reference fragment superseded by a later complete reference', () => {
  it('drops the fragment when a complete reference to the same file follows, streaming or not', () => {
    const text = '已读取。\n\n⟦engine:30/node.09.sub.analysis.FetchData.v\n\n⟦engine:30/node.09.sub.analysis.FetchData.v1.txt⟧\n'
    for (const streaming of [true, false]) {
      const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, streaming })
      expect(el.textContent).not.toContain('FetchData.v\n')
      expect(el.textContent).not.toMatch(/⟦engine:30\/node\.09\.sub\.analysis\.FetchData\.v(?!1)/)
      expect(el.querySelectorAll('[data-testid="eb-ref-pending"]')).toHaveLength(1)
    }
    const other = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '⟦engine:30/node.09.sub.analysis.FetchData.v\n\n⟦engine:30/plan.10.sub.analysis.AnalysisGate.v1.txt⟧\n', streaming: false })
    expect(other.textContent).toContain('⟦engine:30/node.09.sub.analysis.FetchData.v')   // a different file does not supersede it
  })
})

describe('a reference split by an engine-driven line injected between its chunks (cache/31, doc 70)', () => {
  it('drops the head and the tail remainder and keeps one card, streaming or not', () => {
    const text = '已读取。\n\n⟦engine:31/node\n⟦engine:31/node.04.NLU.v1.txt⟧\n.04.NLU.v1.txt⟧\n\n下一步。'
    for (const streaming of [true, false]) {
      const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, streaming })
      expect(el.textContent).not.toContain('.04.NLU.v1.txt⟧')
      expect(el.textContent).not.toMatch(/⟦engine:31\/node(?!\.04)/)
      expect(el.textContent).toContain('下一步。')
      expect(el.querySelectorAll('[data-testid="eb-ref-pending"]')).toHaveLength(1)
    }
  })
  it('handles a split right after the opening bracket', () => {
    const text = '前文。⟦\n⟦engine:31/node.09.sub.analysis.FetchData.v1.txt⟧\nengine:31/node.09.sub.analysis.FetchData.v1.txt⟧\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, streaming: false })
    expect(el.textContent).not.toContain('engine:31/node.09')
    expect(el.textContent).toContain('前文。')
    expect(el.querySelectorAll('[data-testid="eb-ref-pending"]')).toHaveLength(1)
  })
  it('leaves a tail that belongs to another file alone', () => {
    const text = '⟦engine:31/node\n⟦engine:31/node.04.NLU.v1.txt⟧\n.05.ParseSymbol.v1.txt⟧\n'
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text, streaming: false })
    expect(el.textContent).toContain('.05.ParseSymbol.v1.txt⟧')
  })
})
