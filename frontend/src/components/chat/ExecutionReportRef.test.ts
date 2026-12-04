// @vitest-environment jsdom
import { createApp, computed, nextTick } from 'vue'
import { describe, expect, it, vi, afterEach } from 'vitest'
import ExecutionReportRef from './ExecutionReportRef.vue'
import EngineBlockCard from './EngineBlockCard.vue'
import { parseEngineBlock } from '@/utils/engineBlocks'
import { REPORT_CONTEXT, executionReportParts } from '@/utils/executionReport'

afterEach(() => { document.body.innerHTML = ''; vi.unstubAllGlobals() })
const reference = { cache: '3', node: 'Engine.execute-report', visit: 1, sha: 'a'.repeat(64), title: '完整执行报告' }

async function mounted() {
  const el = document.createElement('div'); document.body.append(el)
  const app = createApp(ExecutionReportRef, { reference })
  app.provide(REPORT_CONTEXT, computed(() => ({ app: 'demo', session: 'session' })))
  app.mount(el); await nextTick()
  return { el, app }
}

describe('execution report lazy reading', () => {
  it('does not fetch until the report is opened', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: 'OK', text: 'original', next_offset: 8, total_chars: 8, complete: true, sha256: reference.sha })))
    vi.stubGlobal('fetch', fetch)
    const { el, app } = await mounted()
    expect(fetch).not.toHaveBeenCalled()
    const d = el.querySelector('details')!; d.open = true; d.dispatchEvent(new Event('toggle'))
    await new Promise(r => setTimeout(r, 10)); await nextTick()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(el.textContent).toContain('original')
    expect(el.textContent).toContain('原文读取完成')
    app.unmount()
  })
  it('shows cache expiration without changing the summary', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: 'CACHE_EXPIRED', text: null, complete: false }))))
    const { el, app } = await mounted(); const d = el.querySelector('details')!
    d.open = true; d.dispatchEvent(new Event('toggle'))
    await new Promise(r => setTimeout(r, 10)); await nextTick()
    expect(el.textContent).toContain('原文已随缓存清理'); app.unmount()
  })
  it('does not interpret arbitrary URLs as report references', () => {
    expect(executionReportParts('[x](https://example.com)').refs).toHaveLength(0)
    expect(executionReportParts(`[x](engine-report:3/Engine.execute-report@1/${reference.sha})`).refs).toHaveLength(1)
  })
  it('never replaces a business report with a lazy execution reference', async () => {
    const marker = `[example](engine-report:3/Engine.execute-report@1/${reference.sha})`
    const block = parseEngineBlock(`■ NODE — [1/1] SaveRecord\n· Node State: COMMITTED · kind business · visit 1\n· Report:\nOriginal business result\n\n${marker}\n· Align Axiom 0: Human Sovereignty and Wellbeing.`)
    const el = document.createElement('div');document.body.append(el)
    const app = createApp(EngineBlockCard,{block});app.mount(el);await nextTick()
    expect(el.querySelector('[data-testid="execution-report-ref"]')).toBeNull()
    expect(el.textContent).toContain('Original business result')
    expect(el.textContent).toContain('example');app.unmount()
  })
  it('does not label an incomplete first page as complete', async () => {
    vi.stubGlobal('fetch',vi.fn().mockResolvedValue(new Response(JSON.stringify({status:'OK',text:'part',next_offset:4,total_chars:100,complete:false,sha256:reference.sha}))))
    const {el,app}=await mounted();const d=el.querySelector('details')!;d.open=true;d.dispatchEvent(new Event('toggle'))
    await new Promise(r=>setTimeout(r,10));await nextTick()
    expect(el.textContent).toContain('4 / 100');expect(el.textContent).not.toContain('原文读取完成');app.unmount()
  })
})
