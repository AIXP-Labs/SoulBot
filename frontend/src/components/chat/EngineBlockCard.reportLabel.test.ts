/** @vitest-environment jsdom */

// User 2026-09-12: the node card keeps its `Report` section label (doc 66 had hidden it with CSS).
import { createApp, type App } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'

import EngineBlockCard from './EngineBlockCard.vue'
import cardSource from './EngineBlockCard.vue?raw'
import fx from '@/utils/__fixtures__/alpha23_blocks.json'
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

describe('node card Report label', () => {
  it('renders the Report and Explain labels of a node card', () => {
    const el = mount(EngineBlockCard, { block: parseEngineBlock(fx.node) })
    expect(el.querySelector('.eb')?.classList.contains('kind-node')).toBe(true)
    expect(el.querySelector('[data-testid="eb-report"] > .eb-label')?.textContent).toBe('Report')
    expect(el.querySelector('[data-testid="eb-explain"] > .eb-label')?.textContent).toBe('Explain')
  })

  it('has no style rule hiding the node card Report label', () => {
    const source = cardSource as string
    const hidden = source.split('\n').filter(line => line.includes('display: none') && line.includes('eb-report'))
    expect(hidden).toEqual([])
  })
})
