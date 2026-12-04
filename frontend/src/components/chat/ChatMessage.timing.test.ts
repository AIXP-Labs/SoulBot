/** @vitest-environment jsdom */

// Chat message timing header (04 series doc 55): "Author · start → end · duration", a ticking "in progress" while
// streaming, the full local + UTC stamp on hover; user messages keep their clock only. jsdom reports en-US.
import { createApp, nextTick, type App } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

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
  vi.useRealTimers()
  while (mounted.length) {
    const { app, container } = mounted.pop()!
    app.unmount()
    container.remove()
  }
})

const head = (el: HTMLElement) => el.querySelector('.msg-author')?.textContent?.replace(/\s+/g, ' ').trim() ?? ''

describe('ChatMessage timing header', () => {
  it('shows start → end · duration for a finished agent message and the full stamp on hover', () => {
    const start = Date.UTC(2026, 8, 11, 8, 12, 6) / 1000
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '好的。', timestamp: start, endTimestamp: start + 60 })
    expect(head(el)).toMatch(/^Soul_Agent · \d{2}:\d{2}:06 → \d{2}:\d{2}:06 · 1 min 0 sec$/)
    expect(el.querySelector('.msg-time')?.getAttribute('title')).toContain('(08:12:06Z)')
    expect(el.querySelector('.msg-time')?.getAttribute('title')).toContain('(08:13:06Z)')
  })

  it('shows "in progress" with a duration that ticks while streaming', async () => {
    vi.useFakeTimers()
    const start = Math.floor(Date.now() / 1000) - 37
    const el = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: '…', timestamp: start, streaming: true })
    expect(head(el)).toContain('→ in progress · 37 sec')
    vi.advanceTimersByTime(3000)
    await nextTick()
    expect(head(el)).toContain('→ in progress · 40 sec')
  })

  it('falls back to the start clock alone when no end is known yet and keeps a user message at its clock', () => {
    const start = Date.UTC(2026, 8, 11, 8, 12, 3) / 1000
    const agent = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: 'x', timestamp: start })
    expect(head(agent)).toMatch(/^Soul_Agent · \d{2}:\d{2}:03$/)
    const user = mount(ChatMessage, { type: 'user', author: 'You', text: 'hi', timestamp: start })
    expect(head(user)).toMatch(/^You · \d{2}:\d{2}:03$/)
    const none = mount(ChatMessage, { type: 'agent', author: 'Soul_Agent', text: 'x' })
    expect(head(none)).toBe('Soul_Agent')
  })
})
