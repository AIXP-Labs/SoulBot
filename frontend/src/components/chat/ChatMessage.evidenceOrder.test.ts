/** @vitest-environment jsdom */
import { createApp, h, nextTick, reactive, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import ChatMessage from './ChatMessage.vue'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
import type { EngineBlock } from '@/types'

const mounted: Array<{ app: App; el: HTMLDivElement }> = []
afterEach(() => mounted.splice(0).forEach(({ app, el }) => { app.unmount(); el.remove() }))
function block(kind: EngineBlock['kind'], file: string, text: string): EngineBlock {
  return { kind, file: `_public/${file}`, text, ordinal: null, node: null, visit: null, question_id: null,
    bytes: text.length, sha256: 'a'.repeat(64), mtime: '2026-09-13T09:00:00Z', truncated: false }
}
const refs = new Map([
  ['21/evidence.txt', block('evidence', 'evidence.txt', fx.evidence)],
  ['21/final_answer.txt', block('final', 'final_answer.txt', fx.final)],
  ['22/final_answer.txt', block('final', 'final_answer.txt', fx.final)],
])
const ref = (name: string) => `\n\n⟦engine:${name}⟧\n\n`
function mount(text: string) {
  const props = reactive({ type: 'agent' as const, author: 'Soul_Agent', text, refBlocks: refs })
  const el = document.createElement('div')
  document.body.append(el)
  const app = createApp({ render: () => h(ChatMessage, props) })
  app.mount(el)
  mounted.push({ app, el })
  return { el, props }
}
const order = (el: HTMLElement) => Array.from(el.querySelectorAll('.eb')).map(card => card.getAttribute('data-type'))

describe('evidence follows its final answer', () => {
  it('places the old same-run appendix below the answer without changing block contents or raw input', () => {
    const text = ref('21/evidence.txt') + ref('21/final_answer.txt')
    const old = mount(text)
    const correct = mount(ref('21/final_answer.txt') + ref('21/evidence.txt'))
    expect(order(old.el)).toEqual(['final', 'evidence'])
    expect(old.props.text).toBe(text)
    for (const kind of ['final', 'evidence']) {
      expect(old.el.querySelector(`[data-type="${kind}"]`)!.innerHTML).toBe(correct.el.querySelector(`[data-type="${kind}"]`)!.innerHTML)
    }
  })
  it('keeps already-correct order and shows evidence even without an answer', () => {
    expect(order(mount(ref('21/final_answer.txt') + ref('21/evidence.txt')).el)).toEqual(['final', 'evidence'])
    expect(order(mount(ref('21/evidence.txt')).el)).toEqual(['evidence'])
  })
  it('never pairs evidence with another cache', () => {
    expect(order(mount(ref('21/evidence.txt') + ref('22/final_answer.txt')).el)).toEqual(['evidence', 'final'])
  })
  it('preserves intervening narration and source provenance', () => {
    const { el } = mount(ref('21/evidence.txt') + '证据说明仍然保留。' + ref('21/final_answer.txt'))
    expect(order(el)).toEqual(['final', 'evidence'])
    expect(el.textContent).toContain('证据说明仍然保留。')
    expect(el.querySelector('[data-type="evidence"] .eb-source')?.textContent).toContain('_public/evidence.txt')
  })
  it('moves the appendix once the final reference arrives, including delayed block loading', async () => {
    const { el, props } = mount(ref('21/evidence.txt'))
    expect(order(el)).toEqual(['evidence'])
    props.text += ref('21/final_answer.txt')
    await nextTick()
    expect(order(el)).toEqual(['final', 'evidence'])
    expect(el.querySelectorAll('[data-testid="eb-evidence-footnote"]')).toHaveLength(1)
    props.refBlocks = new Map()
    await nextTick()
    expect(Array.from(el.querySelectorAll('[data-testid="eb-ref-pending"]')).map(e => e.textContent)).toEqual([
      expect.stringContaining('21/final_answer.txt'), expect.stringContaining('21/evidence.txt'),
    ])
    props.refBlocks = refs
    await nextTick()
    expect(order(el)).toEqual(['final', 'evidence'])
  })
})
