/** @vitest-environment jsdom */

// alpha.93 (04 series doc 218, user 「应该把 node message 改为 user message」): the node card's message section reads
// "User Message" for the new **User Message:** block and for an earlier **Node Message:** cache alike; the text is shown as-is.
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import { parseEngineBlock } from '@/utils/engineBlocks'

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

const DISCLAIMER = '⚠️ 本内容仅供学习参考，不构成专业建议。[AI生成内容]'
const block = (label: string) => [
  '━━━━━━━━━━ [7/9] GiveAdvice ━━━━━━━━━━',
  '**Node State: [7/9] GiveAdvice (inline) ✓ COMMITTED**',
  '**For Audit:** completeness 3/3 · tc=0 · sha256 46756046c1646211 · committed 2026-09-23T01:21:18.256Z · elapsed 1000 ms · gate N/A · visit 1 · executor inline',
  label, '', '建议正文：**先稳后进**。', '', DISCLAIMER, '',
  '**Report:**', '', '报告正文。', '',
  '**Axiom Governance:**', '- Next: SaveRecord',
  '━━━━━━━━━━ end [7/9] GiveAdvice ━━━━━━━━━━',
].join('\n')

describe('alpha.93: the card section is "User Message"', () => {
  for (const label of ['**User Message:**', '**Node Message:**']) {
    it(`labels the section "User Message" and shows the message verbatim for ${label}`, () => {
      const parsed = parseEngineBlock(block(label))
      const el = mount(EngineBlockCard, { block: parsed })
      const section = el.querySelector('[data-testid="eb-messages"]')!
      expect(section).toBeTruthy()
      expect(section.querySelector('.eb-section-label')!.textContent?.trim()).toBe('User Message')
      expect(section.textContent).toContain(DISCLAIMER)
      expect(section.querySelector('strong')?.textContent).toBe('先稳后进')
      expect(el.textContent).not.toContain('Node Message')
    })
  }
})
