/** @vitest-environment jsdom */

import { describe, expect, it } from 'vitest'

import { renderAgentMarkdown } from './markdown'

describe('renderAgentMarkdown', () => {
  function render(text: string) {
    const container = document.createElement('div')
    container.innerHTML = renderAgentMarkdown(text)
    return container
  }

  it('keeps the cache387 tag examples and subsequent report visible', () => {
    const source =
      'AT3 不可信内容边界\n\n' +
      '未命中 <script>/<iframe>/javascript:/onclick=/onerror=，无需剥离、无 WARNING。\n\n' +
      '**Axiom Governance:**\n\n' +
      '·····\n\n🤖 QQQ 最终分析\n\n**结论完整保留**'
    const original = source
    const container = render(source)
    expect(container.textContent).toContain('<script>/<iframe>/javascript:/onclick=/onerror=')
    expect(container.textContent).toContain('QQQ 最终分析')
    expect(container.textContent).toContain('结论完整保留')
    expect(container.querySelector('script, iframe')).toBeNull()
    expect(source).toBe(original)
  })

  it.each(['script', 'style', 'iframe', 'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext', 'noscript'])(
    'keeps the tail of an unclosed %s block visible', (tag) => {
      const container = render(`<${tag}>example\n\n## Following report\n\nTAIL_SENTINEL`)
      expect(container.textContent).toContain(`<${tag}>example`)
      expect(container.textContent).toContain('TAIL_SENTINEL')
      expect(container.querySelector('h2')?.textContent).toBe('Following report')
      expect(container.querySelector(tag)).toBeNull()
    },
  )

  it('handles closed tags, attributes, case, nesting and code samples without execution', () => {
    const container = render(
      '<div><ScRiPt data-x=">">globalThis.pwned = true</ScRiPt>TAIL_ONE</div>\n\n' +
      'before <iframe\n src="https://example.invalid/">TAIL_TWO</iframe> after\n\n' +
      '`<script>inline</script>`\n\n```html\n<script>fenced</script>\n```',
    )
    expect(container.textContent).toContain('globalThis.pwned = true')
    expect(container.textContent).toContain('TAIL_ONE')
    expect(container.textContent).toContain('TAIL_TWO')
    expect(container.querySelector('script, iframe')).toBeNull()
    expect(container.querySelector('code')?.textContent).toBe('<script>inline</script>')
    expect(container.querySelector('pre code')?.textContent).toBe('<script>fenced</script>\n')
  })

  it('preserves safe HTML and Markdown formatting while keeping URL and handler defenses', () => {
    const container = render(
      '<details><summary>Evidence</summary><b>Visible</b></details>\n\n' +
      '| Name | Value |\n| --- | --- |\n| QQQ | **Done** |\n\n' +
      '[Source](https://example.org/)\n\n' +
      '<img src="x" onerror="alert(1)">\n\n<a href="javascript:alert(1)">Unsafe</a>',
    )
    expect(container.querySelector('details summary')?.textContent).toBe('Evidence')
    expect(container.querySelector('b')?.textContent).toBe('Visible')
    expect(container.querySelector('table strong')?.textContent).toBe('Done')
    expect(container.querySelector('a[href="https://example.org/"]')).not.toBeNull()
    expect(container.querySelector('img[src="x"]')).not.toBeNull()
    expect(container.querySelector('[onerror], a[href^="javascript:"]')).toBeNull()
  })

  it.each(['script', 'style', 'iframe', 'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext', 'noscript'])(
    'keeps every growing %s streaming prefix inert and its text visible', (tag) => {
    const source = `HEAD <${tag}>ignored-code</${tag}>\n\n**TAIL**`
    for (let end = 1; end <= source.length; end++) {
      const prefix = source.slice(0, end)
      const container = render(prefix)
      expect(container.querySelector(tag)).toBeNull()
      if (prefix.includes('ignored-code')) expect(container.textContent, prefix).toContain('ignored-code')
      if (prefix.endsWith('**TAIL**')) expect(container.querySelector('strong')?.textContent).toBe('TAIL')
    }
  })

  it('does not double-escape literal entities or reinterpret code fences', () => {
    const container = render(
      'Literal &lt;script&gt; &amp; <script>HEAD &amp; BODY</script> TAIL\n\n' +
      '```html\n<script>HEAD &amp; BODY</script>\n```',
    )
    expect(container.textContent).toContain('Literal <script> & <script>HEAD & BODY</script> TAIL')
    expect(container.querySelector('pre code')?.textContent).toBe('<script>HEAD &amp; BODY</script>\n')
  })

  it('removes executable model-controlled HTML and URL schemes', () => {
    const rendered = renderAgentMarkdown(
      '<script>globalThis.pwned = true</script>\n' +
        '<img src="x" onerror="globalThis.pwned = true">\n' +
        '<a href="javascript:alert(1)">unsafe</a>',
    )
    const container = document.createElement('div')
    container.innerHTML = rendered

    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('[onerror]')).toBeNull()
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull()
    expect(rendered).toContain('<img src="x">')
  })

  it('preserves normal markdown', () => {
    const rendered = renderAgentMarkdown('**Done**')
    expect(rendered).toContain('<strong>Done</strong>')
  })

  function preserved(source: string, title = '完整报告与执行证据（原文保全）') {
    const escaped = source.replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#x27;').replace(/\n/g, '&#10;')
    return `<details>\n<summary>${title}</summary>\n<pre>${escaped}</pre>\n</details>`
  }

  it.each(['完整报告与执行证据（原文保全）', 'Full preserved report and execution evidence'])(
    'typesets %s while keeping its complete original separately accessible', (title) => {
      const original = '**Report:**\n\n## Results\n\n| Node | Status |\n| --- | --- |\n| Start | **PASS** |\n\n- Preserve all evidence\n\n`D:\\newworkspace\\run.json`\n\nTAIL_SENTINEL'
      const input = preserved(original, title)
      const container = render(input)
      const report = container.querySelector('details.preserved-report')
      expect(report?.querySelector(':scope > summary')?.textContent).toBe(title)
      expect(report?.querySelector('.preserved-report-body h2')?.textContent).toBe('Results')
      expect(report?.querySelector('.preserved-report-body table strong')?.textContent).toBe('PASS')
      expect(report?.querySelector('.preserved-report-body li')?.textContent).toBe('Preserve all evidence')
      expect(report?.querySelector('.preserved-report-body')?.textContent).toContain('TAIL_SENTINEL')
      expect(report?.querySelector('.preserved-report-source pre')?.textContent).toBe(original)
      expect(report?.hasAttribute('open')).toBe(false)
      expect(input).toBe(preserved(original, title))
    },
  )

  it('keeps literal examples and entity bytes in preserved originals without executable HTML', () => {
    const original = '## Evidence\n\n<script>example</script>\n\n<!-- incomplete\n\n**TAIL_SENTINEL**\n\n`&lt;script&gt; &amp;`\n\n<img src=x onerror="alert(1)">'
    const container = render(preserved(original))
    expect(container.querySelector('.preserved-report-source pre')?.textContent).toBe(original)
    expect(container.querySelector('.preserved-report-body strong')?.textContent).toBe('TAIL_SENTINEL')
    expect(container.querySelector('.preserved-report-body')?.textContent).toContain('<script>example</script>')
    expect(container.querySelector('script, iframe, [onerror]')).toBeNull()
  })

  it('leaves ordinary details and preformatted/code examples unchanged', () => {
    const original = '# Not a report\n\n**literal**'
    const container = render(preserved(original, 'Other details') + '\n\n```html\n' + preserved(original) + '\n```')
    expect(container.querySelector('details pre')?.textContent).toBe(original)
    expect(container.querySelector('.preserved-report')).toBeNull()
    expect(container.querySelector('pre code')?.textContent).toContain('<summary>完整报告与执行证据（原文保全）</summary>')
  })

  it('does not recurse into a report-shaped example inside the preserved source', () => {
    const original = preserved('## Nested example\n\nNESTED_TAIL')
    const container = render(preserved(original))
    expect(container.querySelectorAll('.preserved-report')).toHaveLength(1)
    expect(container.querySelector('.preserved-report-source pre')?.textContent).toBe(original)
  })

  it('preserves a long report and following content without clipping', () => {
    const original = '## Results\n\n' + 'evidence line\n'.repeat(10000) + '\n**REPORT_TAIL**'
    const container = render(preserved(original) + '\n\n**AFTER_REPORT**')
    expect(container.querySelector('.preserved-report-source pre')?.textContent).toBe(original)
    expect(container.querySelector('.preserved-report-body')?.textContent).toContain('REPORT_TAIL')
    expect(container.textContent).toContain('AFTER_REPORT')
  })

  it.each([
    '<!-- example',
    '   <!-- example',
    '<!-- HIDDEN_COMMENT -->\n<!-- example',
    '<!-- HIDDEN_COMMENT --><!-- example',
    '<!-- example --',
    '<![CDATA[ example',
    '<?xml example',
    '<!DOCTYPE example',
    '<div><!-- example',
    '<div><![CDATA[ example',
    '<div><?xml example',
  ])('keeps the report after incomplete HTML visible: %s', (opening) => {
    const source = `${opening}\n\n## Following report\n\nTAIL_SENTINEL`
    const container = render(source)
    expect(container.textContent).toContain('example')
    expect(container.textContent).toContain('TAIL_SENTINEL')
    expect(container.querySelector('h2')?.textContent).toBe('Following report')
    expect(container.textContent).not.toContain('HIDDEN_COMMENT')
    expect(container.querySelector('script, iframe, style')).toBeNull()
  })

  it.each([
    '> <!-- example\n>\n> **TAIL_SENTINEL**',
    '- <!-- example\n\n  **TAIL_SENTINEL**',
  ])('keeps incomplete comments in Markdown containers visible: %s', (source) => {
    const container = render(source)
    expect(container.textContent).toContain('<!-- example')
    expect(container.querySelector('strong')?.textContent).toBe('TAIL_SENTINEL')
  })

  it('keeps complete comments hidden and ignores openers inside quoted attributes or code', () => {
    const container = render(
      '<!-- HIDDEN_COMMENT -->\n\n' +
      '<div title="<!-- attribute <script> example">SAFE_HTML</div>\n\n' +
      '`<!-- inline`\n\n```html\n<!-- fenced\n```\n\n' +
      '&lt;!-- escaped\n\n**TAIL_SENTINEL**',
    )
    expect(container.textContent).not.toContain('HIDDEN_COMMENT')
    expect(container.querySelector('div[title]')?.getAttribute('title')).toBe('<!-- attribute <script> example')
    expect(container.querySelector('code')?.textContent).toBe('<!-- inline')
    expect(container.querySelector('pre code')?.textContent).toBe('<!-- fenced\n')
    expect(container.textContent).toContain('<!-- escaped')
    expect(container.querySelector('strong')?.textContent).toBe('TAIL_SENTINEL')
  })

  it.each([
    ['<!--', '-->'],
    ['<![CDATA[', ']]>'],
    ['<?xml ', '?>'],
  ])('handles growing %s streams before and after closure', (opening, closing) => {
    const source = `${opening}STREAM_BODY${closing}\n\n**TAIL_SENTINEL**`
    for (let end = opening.length; end <= source.length; end++) {
      const prefix = source.slice(0, end)
      const container = render(prefix)
      if (prefix.includes('STREAM_BODY') && !prefix.includes(closing)) {
        expect(container.textContent, prefix).toContain('STREAM_BODY')
      }
      if (prefix.endsWith('**TAIL_SENTINEL**')) {
        expect(container.querySelector('strong')?.textContent).toBe('TAIL_SENTINEL')
      }
      expect(container.querySelector('script, iframe, style')).toBeNull()
    }
    if (opening === '<!--') expect(render(source).textContent).not.toContain('STREAM_BODY')
  })

  it('preserves the tail of a long report regardless of the text-length ratio', () => {
    const source = `${'REPORT_BODY '.repeat(8000)}\n\n<!-- example\n\n**TAIL_SENTINEL**`
    expect(render(source).querySelector('strong')?.textContent).toBe('TAIL_SENTINEL')
  })
})
