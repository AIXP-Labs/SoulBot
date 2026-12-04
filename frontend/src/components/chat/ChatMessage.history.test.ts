/** @vitest-environment jsdom */
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import ChatMessage from './ChatMessage.vue'
import { sourceKey } from '@/utils/engineSource'

const mounted: Array<{ app: App; el: HTMLElement }> = []
afterEach(() => { for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() } })
function mount(extra: Record<string, unknown> = {}) {
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: ':::answer Router.report\nSAVED PARTIAL ORIGINAL', ...extra })
  app.mount(el); mounted.push({ app, el }); return el
}
describe('saved partial answer display', () => {
  it('keeps the exact saved fragment without claiming generation is still running', () => {
    const el = mount({ streaming: false })
    expect(el.textContent).toContain('SAVED PARTIAL ORIGINAL')
    expect(el.querySelector('[data-testid="eb-live-state"]')).toBeNull()
  })
  it('still labels the same fragment as writing while actually streaming', () => {
    const el = mount({ streaming: true })
    expect(el.querySelector('[data-testid="eb-live-state"]')).not.toBeNull()
  })
  it('does not mask a source conflict with a loading label', () => {
    const el = mount({ text: '⟦engine:1/final_answer.txt⟧', engineSource: null })
    expect(el.textContent).toContain('来源冲突')
    expect(el.textContent).not.toContain('加载中')
    expect(el.querySelector('.eb-source')).toBeNull()
  })
  it('shows a missing-file failure only in its exact source namespace', () => {
    const source = { cache_name: '1', trace_id: 'A', source_id: 'predecessor' }
    const unrelated = new Map([[sourceKey('1', { trace_id: 'B', source_id: 'package' }), 'unavailable']])
    const el = mount({ text: '⟦engine:1/final_answer.txt⟧', engineSource: source, refIssues: unrelated })
    expect(el.textContent).not.toContain('读取失败')
  })
})
