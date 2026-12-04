/** @vitest-environment jsdom */
import { createApp, h, nextTick, reactive, type App } from 'vue'
import { afterEach, expect, it } from 'vitest'
import ChatMessage from './ChatMessage.vue'
import fixture from '@/utils/__fixtures__/clear29_menu.json'
import { refKey, pickEngineDrivenBlocks } from '@/utils/refBlocks'
import type { EngineBlock } from '@/types'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => { for (const entry of mounted.splice(0)) { entry.app.unmount(); entry.el.remove() } })
const source = fixture.source
const blocks = fixture.all_blocks as EngineBlock[]
const menus = blocks.filter(block => block.kind === 'menu')
const immutable = menus.find(block => /\.[a-f0-9]{64}\.txt$/.test(block.file))!
const plain = menus.find(block => block !== immutable)!
const text = fixture.live_refs.map(file => `⟦engine:${source.cache_name}/${file}⟧`).join('\n')
const map = (rows: EngineBlock[]) => new Map(rows.map(block => [refKey(source.cache_name, block.file, source), block]))
function mount(over: Record<string, unknown> = {}) {
  const props = reactive({ type: 'agent', author: 'Soul_Agent', text, engineSource: source, refBlocks: map(blocks), streaming: true, ...over })
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(ChatMessage, props as unknown as InstanceType<typeof ChatMessage>['$props']) }); app.mount(el); mounted.push({ app, el })
  return { el, props }
}

it('renders the real07 live14 plain/immutable projection as one actual question', () => {
  const { el } = mount()
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1)
  expect(el.querySelector('.eb[data-type="gate"]')?.textContent).toContain(fixture.question_id)
})

it('poll injection of the real07 view selects only one verified alias and recognizes either already shown alias', () => {
  const picked = pickEngineDrivenBlocks(blocks, source.cache_name, new Set(), 0, source)
  expect(picked.filter(key => key.includes('/menu.'))).toHaveLength(1)
  const empty = new Set<string>()
  expect(pickEngineDrivenBlocks(menus, source.cache_name, empty, 0, source)).toHaveLength(1)
  expect(pickEngineDrivenBlocks(menus, source.cache_name, empty, 0, source)).toEqual([])
  for (const menu of menus) {
    const shown = new Set([refKey(source.cache_name, menu.file, source)])
    expect(pickEngineDrivenBlocks(blocks, source.cache_name, shown, 0, source).filter(key => key.includes('/menu.'))).toEqual([])
  }
})

it.each(['ANSWERED', 'CANCELLED', 'TERMINATED'])('updates an already collapsed question from WAITING_USER to current Host %s metadata', async state => {
  const { el, props } = mount()
  props.refBlocks = map(blocks.map(block => block.file === plain.file ? { ...block, gate_state: state, read_only: true } : block))
  await nextTick()
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1)
  expect(el.querySelector('.eb[data-type="gate"]')?.getAttribute('data-status')).toBe(state)
})

it('resolves a live pair after its verified blocks arrive, independent of reference order', async () => {
  const { el, props } = mount({ refBlocks: new Map() })
  props.refBlocks = map([...blocks].reverse())
  props.text = [...fixture.live_refs].reverse().map(file => `⟦engine:${source.cache_name}/${file}⟧`).join('\n')
  await nextTick()
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1)
  expect(el.querySelector('.eb[data-type="gate"] .eb-source')?.textContent).toContain(immutable.file)
})

it('does not resolve contradictory terminal states', () => {
  const { el } = mount({ refBlocks: map(blocks.map(block => block.kind !== 'menu' ? block
    : { ...block, gate_state: block.file === plain.file ? 'CANCELLED' : 'ANSWERED' })) })
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(2)
})

it('updates the same Host state when a live gate uses its Engine fallback without any reference', async () => {
  const { el, props } = mount({ text: ':::gate ConfirmClearHistory\n确定要清空所有占卜记录及已启用的情景记忆吗？\n', liveCache: source.cache_name })
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1)
  props.refBlocks = map(blocks.map(block => block.file === plain.file ? { ...block, gate_state: 'ANSWERED', read_only: true } : block))
  await nextTick()
  expect(el.querySelector('.eb[data-type="gate"]')?.getAttribute('data-status')).toBe('ANSWERED')
})

it('orders the verified immutable decision after its actual pause block', () => {
  const pause = blocks.find(block => block.kind === 'pause')!
  const { el } = mount({ text: [immutable, pause].map(block => `⟦engine:${source.cache_name}/${block.file.replace('_public/', '')}⟧`).join('\n') })
  expect(Array.from(el.querySelectorAll('.eb'), row => row.getAttribute('data-type'))).toEqual(['node', 'gate'])
})

it('cannot collapse aliases fetched for another trace or cache', () => {
  const wrongTrace = map(blocks)
  const { el } = mount({ engineSource: { ...source, trace_id: 'other-trace' }, refBlocks: wrongTrace })
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(0)
  expect(el.querySelectorAll('[data-testid="eb-ref-pending"]').length).toBeGreaterThan(0)
})

it.each([
  { sha256: 'a'.repeat(64) }, { node: 'OtherNode' }, { visit: 2 }, { question_id: 'q999-deadbeef' },
  { truncated: true }, { text: plain.text + '\nother body' },
])('keeps different or unverified menu material visible: %j', changed => {
  const { el } = mount({ refBlocks: map(blocks.map(block => block.file === plain.file ? { ...block, ...changed } : block)) })
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(2)
})

it('does not collapse legacy/unbound source aliases based on question text alone', () => {
  const { el } = mount({ engineSource: undefined, refBlocks: new Map(blocks.map(block => [refKey(source.cache_name, block.file), block])) })
  expect(el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(2)
})

it('keeps separate replies independent even with the same verified source and question', () => {
  const first = mount(), second = mount({ author: 'Child' })
  expect(first.el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1)
  expect(second.el.querySelectorAll('[data-testid="eb-gate-text"]')).toHaveLength(1)
})
