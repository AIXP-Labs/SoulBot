/** @vitest-environment jsdom */
import { createApp, h, nextTick, reactive, type App } from 'vue'
import { afterEach, expect, it } from 'vitest'
import ChatMessage from './ChatMessage.vue'
import { buildVerifyMap } from '@/utils/verifyBlocks'
import { mergeRefBlocks } from '@/utils/refBlocks'
import type { EngineBlock } from '@/types'

const mounted: { app: App; el: HTMLElement }[] = []
afterEach(() => { for (const row of mounted.splice(0)) { row.app.unmount(); row.el.remove() } })
const source = { cache_name: '1', source_id: 'package', trace_id: 'trace-A' }
const text = (report: string) => `■ NODE — [1/1] Start\n· Node State: COMMITTED · kind business · visit 1\n· Report:\n${report}\n· Align Axiom 0: Human Sovereignty and Wellbeing.`
const block = (report: string): EngineBlock => ({ file: '_public/node.01.Start.v1.txt', kind: 'node', ordinal: 1, node: 'Start', visit: 1,
  question_id: null, text: text(report), sha256: 'a'.repeat(64), bytes: 200, mtime: '2026-11-05T00:00:00Z', truncated: false })
function mount(over: Record<string, unknown> = {}) {
  const props = reactive({ type: 'agent', author: 'Owner', text: text('ORIGINAL-A'), engineSource: source,
    verifySource: source, verifyMap: buildVerifyMap([block('ORIGINAL-B')]), ...over })
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp({ render: () => h(ChatMessage, props as unknown as InstanceType<typeof ChatMessage>['$props']) })
  app.mount(el); mounted.push({ app, el }); return { props, el }
}
const warnings = (el: Element) => el.querySelectorAll('[data-testid="eb-verified"]').length

it.each([{ source_id: 'directory' }, { trace_id: 'trace-B' }, { cache_name: '2' }])('does not contradict original inline A using the selected foreign source %j', other => {
  const { el } = mount({ verifySource: { ...source, ...other } })
  expect(warnings(el)).toBe(0)
  expect(el.textContent).toContain('ORIGINAL-A')
})

it('still detects changed inline text only against the same complete source', () => {
  expect(warnings(mount().el)).toBe(1)
  expect(warnings(mount({ verifyMap: buildVerifyMap([block('ORIGINAL-A')]) }).el)).toBe(0)
})

it.each([{ engineSource: undefined }, { engineSource: null }, { verifySource: undefined },
  { verifySource: { cache_name: '1', trace_id: 'trace-A' } }])('makes no borrowed inline assertion without a complete source pair: %j', over => {
  expect(warnings(mount(over).el)).toBe(0)
})

it('reacts when a complete source arrives or the selected Engine source changes', async () => {
  const { el, props } = mount({ engineSource: undefined })
  expect(warnings(el)).toBe(0)
  props.engineSource = source; await nextTick(); expect(warnings(el)).toBe(1)
  props.verifySource = { ...source, trace_id: 'another-run' }; await nextTick(); expect(warnings(el)).toBe(0)
})

it('preserves exact same-number reference selection and conflict rejection', () => {
  const other = { ...source, source_id: 'directory', trace_id: 'old-trace' }
  const first = mergeRefBlocks(new Map(), '1', [block('ORIGINAL-A')], source)!
  const refs = mergeRefBlocks(first, '1', [block('ORIGINAL-B')], other)!
  const { el } = mount({ text: '⟦engine:1/node.01.Start.v1.txt⟧', refBlocks: refs, verifySource: other })
  expect(el.textContent).toContain('ORIGINAL-A'); expect(el.textContent).not.toContain('ORIGINAL-B')
  const conflict = mount({ text: '⟦engine:1/node.01.Start.v1.txt⟧', refBlocks: refs, engineSource: null }).el
  expect(conflict.textContent).toContain('来源冲突'); expect(conflict.textContent).not.toContain('ORIGINAL-A')
})
