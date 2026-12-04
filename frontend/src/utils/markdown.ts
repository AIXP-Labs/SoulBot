import DOMPurify from 'dompurify'
import { Lexer, Marked, Tokenizer } from 'marked'

// These HTML elements can consume the rest of a streamed Markdown message.
const rawTextTag = /^<\/?(?:script|style|iframe|textarea|title|xmp|noembed|noframes|plaintext|noscript)(?=[\s/>])/i
const declarationStart = /^<(?:!--|!\[CDATA\[|\?|![a-zA-Z])/
const completeHtmlToken = Lexer.rules.inline.gfm.tag

function literalizeUnsafeHtml(text: string): string {
  const parts: string[] = []
  let cursor = 0
  for (let start = text.indexOf('<'); start !== -1; start = text.indexOf('<', cursor)) {
    parts.push(text.slice(cursor, start))
    const rest = text.slice(start)
    // Native tokens preserve complete comments and quoted attributes as single units.
    const token = completeHtmlToken.exec(rest)?.[0]
    const literal = rawTextTag.test(rest) || (!token && declarationStart.test(rest))
    const chunk = token ?? '<'
    parts.push(literal ? `&lt;${chunk.slice(1)}` : chunk)
    cursor = start + chunk.length
  }
  parts.push(text.slice(cursor))
  return parts.join('')
}

const literalBlockMarkdown = new Marked({ breaks: true, gfm: true })
const agentMarkdown = new Marked({
  breaks: true,
  gfm: true,
  tokenizer: {
    tag(src) {
      const wasRaw = this.lexer.state.inRawBlock
      const token = Tokenizer.prototype.tag.call(this, src)
      // Literal tags must not leave following partial tokens in HTML raw-text mode.
      if (token && rawTextTag.test(token.text)) {
        this.lexer.state.inRawBlock = wasRaw
      }
      return token ?? false
    },
  },
  renderer: {
    html({ text, block }) {
      const literal = literalizeUnsafeHtml(text)
      if (literal === text) return false
      // Marked may have consumed the remaining report as one unclosed HTML block.
      return block ? literalBlockMarkdown.parse(literal) as string : literal
    },
  },
})

function renderSafeMarkdown(text: string): string {
  const rendered = agentMarkdown.parse(text) as string
  return DOMPurify.sanitize(rendered, {
    USE_PROFILES: { html: true },
  })
}

export function renderAgentMarkdown(text: string): string {
  const rendered = renderSafeMarkdown(text)
  if (!rendered.includes('完整报告与执行证据（原文保全）') &&
      !rendered.includes('Full preserved report and execution evidence')) return rendered

  // Only the Engine's preserved-report wrapper gets a readable view; keep its exact text accessible.
  const template = document.createElement('template')
  template.innerHTML = rendered
  for (const details of template.content.querySelectorAll('details')) {
    const [summary, pre] = Array.from(details.children)
    const title = summary?.textContent?.trim()
    if (details.children.length !== 2 || summary?.tagName !== 'SUMMARY' || pre?.tagName !== 'PRE' ||
        !['完整报告与执行证据（原文保全）', 'Full preserved report and execution evidence'].includes(title ?? '')) continue
    const original = pre.textContent ?? ''
    const body = document.createElement('div')
    body.className = 'preserved-report-body'
    body.innerHTML = renderSafeMarkdown(original)
    const source = document.createElement('details')
    source.className = 'preserved-report-source'
    const label = document.createElement('summary')
    label.textContent = title === 'Full preserved report and execution evidence' ? 'Original text' : '原文'
    source.append(label, pre)
    details.classList.add('preserved-report')
    details.append(body, source)
  }
  return template.innerHTML
}
