/** @vitest-environment jsdom */
import { createApp, nextTick, type App } from 'vue'
import { afterEach, expect, it } from 'vitest'
import ToolActivityCard from './ToolActivityCard.vue'
import { toolActivityRows, type ActivityMessage, type ToolActivityGroup } from '@/utils/toolActivities'

const call: ActivityMessage = { type: 'tool-call', author: 'Agent_Private_Label', toolName: 'Transport_Private_Label',
  text: '', toolId: 'exact-call-ID', eventId: 'call-event', invocationId: 'turn', toolPayload: { nested: [17, '原始参数'] } }
const reply: ActivityMessage = { ...call, type: 'tool-response', eventId: 'response-event',
  toolPayload: { value: '<img src=x onerror=alert(1)>', exact: [42, null] } }
const mounted: Array<{ app: App; el: HTMLElement }> = []
function mount(rows: ActivityMessage[], activeInvocationId?: string) {
  const group = toolActivityRows(rows, { scope: 'session', activeInvocationId })[0] as ToolActivityGroup
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ToolActivityCard, { group }); app.mount(el); mounted.push({ app, el })
  return el
}
afterEach(() => { for (const { app, el } of mounted.splice(0)) { app.unmount(); el.remove() } })

it('shows one collapsed neutral activity line with names and exact JSON retained only in details', () => {
  const el = mount([call, reply])
  expect(el.querySelectorAll('[data-testid="tool-activity-group"]')).toHaveLength(1)
  const summary = el.querySelector('.tool-activity-summary')!
  expect(summary.textContent).toContain('已返回 1 项')
  expect(summary.textContent).not.toContain('成功')
  expect(summary.textContent).not.toContain('Agent_Private_Label')
  expect(summary.textContent).not.toContain('Transport_Private_Label')
  expect(el.querySelector('details')?.open).toBe(false)
  expect(JSON.parse(el.querySelector('.tool-call .tool-detail')!.textContent!)).toEqual(call.toolPayload)
  expect(JSON.parse(el.querySelector('.tool-response .tool-detail')!.textContent!)).toEqual(reply.toolPayload)
  expect(el.textContent).toContain('exact-call-ID')
  expect(el.querySelector('img')).toBeNull()
})

it('puts many completed operations in one summary without deleting or reordering their records', () => {
  const el = mount([call, reply, { ...call, toolId: 'second' }, { ...reply, toolId: 'second' }])
  expect(el.querySelectorAll('summary')).toHaveLength(1)
  expect(el.querySelector('summary')?.textContent).toContain('已返回 2 项')
  expect([...el.querySelectorAll('.tool-activity-record')].map(row => row.classList.contains('tool-call'))).toEqual([true, false, true, false])
})

it.each([
  { rows: [reply] }, { rows: [call, { ...reply, branch: 'another-branch' }] },
  { rows: [call, { ...reply, invocationId: 'another-turn' }] }, { rows: [call, { ...call }, reply] },
  { rows: [{ ...call, toolId: undefined }, { ...reply, toolId: undefined }] },
])('does not call unpaired or ambiguous response records returned operations $rows', ({ rows }) => {
  const el = mount(rows)
  expect(el.querySelector('summary')?.textContent).not.toContain('已返回')
  expect(el.querySelector('summary')?.textContent).toContain('结果未确认')
  expect(el.querySelectorAll('.tool-activity-record')).toHaveLength(rows.length)
})

it('keeps pending, explicit error and unconfirmed states visible without opening raw details', async () => {
  const pending = mount([call], 'turn')
  expect(pending.querySelector('.is-running')).not.toBeNull()
  expect(pending.querySelector('summary')?.textContent).toContain('执行中 1 项')
  const failed = mount([call, { ...reply, toolPayload: { error: 'TIMEOUT' } }])
  expect(failed.querySelector('.has-error [role="alert"]')?.textContent).toContain('返回错误 1 项')
  const terminal = mount([call])
  expect(terminal.querySelector('summary')?.textContent).toContain('结果未确认 1 项')
  await nextTick()
  expect([...document.querySelectorAll('details')].every(d => !d.open)).toBe(true)
})
