/** @vitest-environment jsdom */

// alpha.67 (04 series doc 144): a SUB PLAN line shows who executes the node - `main agent (inline)` or `sub-agent ticket <id>`.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import { parseEngineBlock } from '@/utils/engineBlocks'

const mounted: Array<{ app: App; container: HTMLDivElement }> = []

function mount(props: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(EngineBlockCard, props)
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

const GUARD = '·····'
const subplan = (tail: string) => `\n${GUARD}\n\n▹ SUB PLAN — [11/12] Mod/research.ModeGate · visit 1 · resume fresh · ${tail} · Route based on research_mode parameter.\n\n${GUARD}\n`

describe('SUB PLAN executor (alpha.67)', () => {
  it('parses and shows the inline executor', () => {
    const block = parseEngineBlock(subplan('executor main agent (inline)'))
    expect(block.type).toBe('subplan')
    expect(block.executor).toBe('main agent (inline)')
    expect(block.plan.action).toBe('Route based on research_mode parameter.')
    const el = mount({ block })
    expect(el.querySelector('[data-testid="eb-subplan-executor"]')?.textContent).toContain('main agent (inline)')
  })

  it('parses and shows the dispatch ticket of a sub-agent', () => {
    const block = parseEngineBlock(subplan('executor sub-agent ticket d005-5c956a1d (attempt 1)'))
    expect(block.executor).toBe('sub-agent ticket d005-5c956a1d (attempt 1)')
    const el = mount({ block })
    expect(el.querySelector('[data-testid="eb-subplan-executor"]')?.textContent).toContain('sub-agent ticket d005-5c956a1d')
  })

  it('stays silent for an older line without an executor', () => {
    const block = parseEngineBlock(`\n${GUARD}\n\n▹ SUB PLAN — [4/9] Mod/helper.H1 · visit 1 · resume fresh · collect three items\n\n${GUARD}\n`)
    expect(block.executor).toBeNull()
    expect(mount({ block }).querySelector('[data-testid="eb-subplan-executor"]')).toBeNull()
  })
})
