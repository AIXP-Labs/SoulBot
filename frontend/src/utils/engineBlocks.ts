// Execute Engine public-block parser (04 series doc 44 §F / doc 45, v6.25.0 render_contract).
//
// The v7 engine renders every public block itself (python_tools/lib/render.py) and the model forwards them verbatim.
// alpha.23 blocks follow the v6.25.0 shapes: every block is framed by the five-dot guard  ·····  (one blank line on
// each side of the body); the PLAN is the nine-line block; the node info is the eight-part block
//   ━━━━━━━━━━ [n/N] Node ━━━━━━━━━━ / **Node State: …** / **For Audit:** … / **User Message:** / **Report:** / **Explain:** /
//   **Artifacts:** / **Anomalies:** / **Axiom Governance:** / ━━━━━━━━━━ end [n/N] Node ━━━━━━━━━━
// (engine nodes use ═══ [engine] Node ═══ and have no User Message); the final answer is human_output_v5
// alpha.93 (doc 218) renamed **Node Message:** to **User Message:**; both labels parse, so earlier caches still render.
// alpha.94 (doc 220): a sub receipt with a message carries **User Message:** / **Report:** sections; a receipt without one is unchanged.
//   🤖 body … ····· ⚠️<disclosure> ⚓Align Axiom 0: Human Sovereignty and Wellbeing.
// Legacy (alpha.22 and earlier) shapes — ■ NODE — / ┈ SUB — / the four-line PLAN — still parse, so old caches render.
// This module only parses; it never rewrites, reorders, summarises or repairs block text (v6 hard_prohibitions).

// alpha.27 (doc 53): the rendered Axiom line is signed and period-free; older blocks carried the unsigned forms
export const AXIOM_LINE = 'Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev'
export const AXIOM_BARE = AXIOM_LINE
export const AXIOM_MARK = `⚓${AXIOM_LINE}`
export const AXIOM_LEGACY = 'Align Axiom 0: Human Sovereignty and Wellbeing.'
const AXIOM_STEM = 'Align Axiom 0: Human Sovereignty and Wellbeing'
export const GUARD = '·····'

/** true for any rendered Axiom line: the footer-aligned "⚠️<disclosure> ⚓Align …" (alpha.29, also as "- ⚠️…" in the
 *  node info), "⚓Align …", "- ⚓Align …", "· Align …." (legacy), bare "Align …" (legacy PLAN) */
export function isAxiomLine(line: string): boolean {
  let t = line.trim().replace(/^(?:[-·]\s*)?/, '')
  if (/^(?:⚠️|🍁)/.test(t) && t.includes('⚓')) t = t.slice(t.indexOf('⚓'))
  return t.replace(/^⚓?/, '').startsWith(AXIOM_STEM)
}

/** alpha.27 R1: the one-line reference the model presents instead of a block — ⟦engine:<cache>/<file>⟧ */
// the brackets may carry notes the model added — after the name (cache/28: `… .txt （node info） ⟧`) or inside it
// (cache/29: `node.01.Router.match （node info）.v1.txt`); parenthesised notes and whitespace are stripped, and the rest must
// be a public block name
export const ENGINE_REF_RE = /^\s*⟦engine:(\d{1,9})\/([^⟧]{1,260})⟧\s*$/
const PUBLIC_FILE_RE = /^[A-Za-z0-9][A-Za-z0-9_.\-]{0,200}\.txt$/

/** the public block name inside a reference: parenthesised notes and whitespace removed; null when no block name remains */
export function refFileName(inner: string): string | null {
  const name = inner.replace(/（[^）]*）|\([^)]*\)/g, '').replace(/[\s\u3000]+/g, '')
  return PUBLIC_FILE_RE.test(name) ? name : null
}

export function parseEngineRef(line: string): { cache: string; file: string } | null {
  const m = ENGINE_REF_RE.exec(line)
  if (!m) return null
  const file = refFileName(m[2]!)
  return file ? { cache: m[1]!, file } : null
}

/** every reference wherever it sits in a text: the model sometimes glues reference lines together (production
 *  cache/24: `⟦engine:24/node.01…⟧⟦engine:24/plan.02…⟧`) or writes words around one */
const REF_OPEN = '⟦engine:'
const ENGINE_REF_ANY_SOURCE = '⟦engine:(\\d{1,9})\\/([^⟧]{1,260})⟧'

export function findEngineRefs(text: string): Array<{ cache: string; file: string; raw: string; index: number }> {
  const out: Array<{ cache: string; file: string; raw: string; index: number }> = []
  if (!text.includes(REF_OPEN)) return out
  const re = new RegExp(ENGINE_REF_ANY_SOURCE, 'g')
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    const file = refFileName(m[2]!)
    if (file) out.push({ cache: m[1]!, file, raw: m[0], index: m.index })
  }
  return out
}

/** doc 70: true while the last line of a streaming text is still inside a reference or a fence marker that is arriving
 *  in pieces (`…⟦engine:31/node`, `…⟦`, `:::rep`): a line appended there would split it (cache/31 left `.04.NLU.v1.txt⟧`
 *  raw after the engine-driven card). A `⟦` older than 300 characters on the line is prose, not a reference. */
export function endsMidMarker(text: string): boolean {
  const tail = text.slice(text.lastIndexOf('\n') + 1)
  if (!tail) return false
  const k = tail.lastIndexOf('⟦')
  if (k >= 0 && !tail.slice(k).includes('⟧') && tail.length - k <= 300) return true
  return tail.startsWith(':')
}

export type EngineBlockType = 'plan' | 'node' | 'gate' | 'evidence' | 'sub' | 'subplan' | 'ended' | 'final'

export interface GateOption {
  index: number
  label: string
  intent: string
  aliases: string[]
  kind: 'execute' | 'cancel' | 'other'
  /** alpha.50 (doc 104 / 106): the option's own sentences, indented under it in the engine's menu */
  note?: string
}

export interface ParsedBlock {
  type: EngineBlockType
  /** the untouched block text (for provenance display and fallbacks) */
  raw: string
  /** the first line without the marker, e.g. "[5/9] CastHexagram" */
  title: string
  position: { n: number; total: number } | null
  /** engine alpha.84 (doc 176): the engine's own track label - "3/8" main node, "4.2" sub node, "engine"; earlier blocks: "n/N" */
  positionLabel: string | null
  node: string | null
  visit: number | null
  /** node / plan blocks */
  status: string | null
  /** v6 status glyph (✓ ◐ ✗ ⏸) when the block carries one */
  glyph: string | null
  kind: string | null
  audit: { sha: string | null; committedAt: string | null; elapsedMs: number | null; toolCalls: number | null; completeness: string | null; processVerified: number | null; gateId: string | null } | null
  executor: string | null
  moduleLine: string | null
  messages: string[]
  /** the triggering request quoted at the top of Report (v6 report_rules), if present */
  request: string | null
  report: string
  explain: string
  artifacts: string[]
  anomalies: string[]
  /** the v6 Axiom Governance lines (without the leading "- ") */
  governance: string[]
  next: string | null
  plan: {
    mode: string | null; resume: string | null; action: string | null; userLanguage: string | null; thoughtLanguage: string | null
    /** the v6 contract lines of the nine-line PLAN (MUST…, node_workflow, RULE); absent since alpha.27 R2 */
    must: string | null; workflow: string | null; rule: string | null
    /** the PLAN's closing Axiom line ("⚓Align Axiom 0: … · HSAW.dev") */
    axiom: string | null
  }
  /** run-ended blocks: the termination reason and, for a rejection, the user's answer */
  reason: string | null
  userResponse: string | null
  /** gate blocks */
  gate: {
    questionId: string | null
    source: string | null
    programPrompt: string | null
    question: string
    options: GateOption[]
    recommendation: string | null
    /** alpha.28: the engine's explanation of the decision and its non-binding advice (labelled lines of the menu) */
    explanation: string | null
    advice: string | null
    closing: string[]
    /** doc 107 (user 「前端不需要特殊排版，直接输出内容」): the gate text as written - the menu body below its meta line, or the
     *  streamed `:::gate` text - shown as it is, no layout of its own */
    text: string
  } | null
  /** sub receipts */
  sub: { order: number | null; status: string | null; toolCalls: number | null; sha: string | null; via: string | null; summary: string } | null
  /** evidence block */
  evidence: { summary: string; sections: Array<{ title: string; items: string[] }>; disclosure: string | null } | null
  /** final answer (human_output_v5): the footer line "⚠️… ⚓…" */
  footer: string | null
  /** alpha.23 shapes vs legacy */
  format: 'v6' | 'legacy'
  /** human_output_v5 envelope (alpha.24: final answer, gate menu, run-ended all start with 🤖 and end with the footer) */
  robot: boolean
}

/** alpha.44 (doc 84): the texts the model streams for the human, each between `:::<field> <node>` and `:::` */
export type StreamField = 'report' | 'message' | 'explain' | 'answer' | 'gate'

export type MessageSegment =
  | { kind: 'markdown'; text: string }
  /** doc 62 A5 / alpha.44: a text the model streams before committing it (`:::<field> <node>` … `:::`); open while still streaming */
  | { kind: 'report'; node: string; text: string; open: boolean; covered?: boolean; field: StreamField }
  | { kind: 'block'; block: ParsedBlock }
  /** model reasoning kept between :::thinking / ::: fences by the chat view; `open` while the fence is unclosed (streaming) */
  | { kind: 'thinking'; text: string; open: boolean }
  /** alpha.27 R1: a reference to an engine public block, expanded by the chat from the engine's own file */
  | { kind: 'ref'; cache: string; file: string; raw: string }

export const THINKING_OPEN = ':::thinking'
export const THINKING_CLOSE = ':::'
/** doc 62 A5: the opening line of a streamed Report fence */
export const REPORT_OPEN_RE = /^:::(report|message|explain|answer|gate)[ \t]+(\S+)[ \t]*$/
/** a fence opener anywhere on a line (the model may glue it to prose or to a reference) */
export const FENCE_INLINE_RE = /:::(?:report|message|explain|answer|gate)[ \t]+\S+/

/** the file-name stem the engine uses for a node (last id segment, unsafe characters replaced) */
export function nodeFileStem(node: string): string {
  return (node.split('/').pop() ?? node).replace(/[^A-Za-z0-9_.\-]/g, '_').slice(0, 100)
}

/** true when `later` is the node card (block or reference) that carries the Report streamed for `node` */
export function reportCoveredBy(node: string, later: MessageSegment, field: StreamField = 'report'): boolean {
  if (field === 'answer') {   // alpha.44: the streamed business lead is carried by the final answer
    if (later.kind === 'block') return later.block.type === 'final'
    return later.kind === 'ref' && later.file === 'final_answer.txt'
  }
  if (field === 'gate') {   // alpha.45: the streamed gate text is carried by the menu that follows it
    if (later.kind === 'block') return later.block.type === 'gate'
    return later.kind === 'ref' && later.file.startsWith('menu.')
  }
  if (later.kind === 'block') {
    if (later.block.type === 'node') return later.block.node === node || later.block.node === nodeFileStem(node)
    return later.block.type === 'final' && node === 'Router.summary'
  }
  if (later.kind !== 'ref') return false
  if (node === 'Router.summary' && later.file === 'final_answer.txt') return true
  const m = /^(?:node|pause)\.\d+\.(.+?)\.v\d+\.txt$/.exec(later.file) ?? /^(?:node|pause)\.\d+\.(.+?)\.(?:q[0-9a-z-]+)\.v\d+\.txt$/.exec(later.file)
  if (!m) return false
  const stem = m[1] ?? ''
  const wanted = nodeFileStem(node)
  // sub-node files are named `sub.<ns>.<Node>` while the fence names the node `Parent/<ns>.<Node>`
  return stem === wanted || stem === `sub.${wanted}` || stem.startsWith(wanted + '.q') || stem.startsWith(`sub.${wanted}.q`)
}

/** The text to append before the first reasoning chunk of a fence (doc 47 item 2). */
export function openThinkingFence(current: string): string {
  return (current && !current.endsWith('\n') ? '\n' : '') + THINKING_OPEN + '\n'
}

/** The text to append when reasoning ends (a visible chunk arrives or the message finishes). */
export function closeThinkingFence(current: string): string {
  return (current.endsWith('\n') ? '' : '\n') + THINKING_CLOSE + '\n'
}

/** "1.5k" style size for the folded-reasoning title row. */
export function formatChars(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n)
}

/**
 * Text identity of a block for comparing the chat's forwarded copy with the engine's own file (doc 51): guards, blank
 * lines, Windows line ends and trailing spaces removed — exactly the differences a faithful forward may still carry.
 */
export function blockFingerprint(text: string): string {
  return normalizeGuards(text).split('\n').map(l => l.replace(/\s+$/, '')).filter(l => l.trim() && !isGuard(l)).join('\n')
}

const NODE_RULE = '━━━━━━━━━━'
const ENGINE_RULE = '═══'
const SUB_RULE = '┈┈┈'
const POSITION_RE = /^\[(\d+)\/(\d+)\]\s*(.*)$/
/** engine alpha.84 (doc 176): a sub node is numbered under its parent ("4.2", nested "4.2.1"), an engine node is "[engine]" - neither has an n/N pair */
const TRACK_RE = /^\[(\d+(?:\.\d+)+|engine)\]\s*(.*)$/
/** the sub receipt's head line: "┈┈┈ [sub 0] [7/12] …" (earlier engines) or "┈┈┈ [4.2] …" (alpha.84) */
const SUB_HEAD_RE = /^┈┈┈ \[(?:sub \d+|\d+(?:[./]\d+)+)\]/
const OPTION_RE = /^\s{2}(\d+)\.\s(.*?)(?:\s\(aliases:\s([^)]*)\))?\s\[([^\]]+)\]\s*$/
/** alpha.50 (doc 104 / 106): an option's own sentences follow it, indented five spaces (render.menu_block / error_report_block) */
const OPTION_NOTE_RE = /^ {5}\S/
const BOX_DRAWING_RE = /[─-╿▀-▟]/
const GLYPH_RE = /^([✓◐✗⏸])\s+(\S+)$/

function isGuard(line: string): boolean {
  return line.trim() === GUARD
}

/**
 * Put every guard on its own line. The model forwards blocks whose leading newline it dropped, and the host joins ACP
 * text parts without a separator, so a guard can arrive glued to prose ("…entry.·····") or to the next block's guard
 * ("··········", ten dots). Any run of five or more middle dots is one guard (the engine never prints five in a row
 * inside a body). Windows line endings are normalised at the same time.
 */
function normalizeGuards(text: string): string {
  const out: string[] = []
  for (const line of text.replace(/\r\n?/g, '\n').split('\n')) {
    if (!line.includes(GUARD)) {
      out.push(line)
      continue
    }
    const re = /·{5,}/g
    let last = 0
    let m: RegExpExecArray | null
    while ((m = re.exec(line)) !== null) {
      const before = line.slice(last, m.index).trim()
      if (before) out.push(before)
      for (let k = 0; k < Math.max(1, Math.floor(m[0].length / 5)); k += 1) out.push(GUARD)
      last = m.index + m[0].length
    }
    const after = line.slice(last).trim()
    if (after) out.push(after)
  }
  return out.join('\n')
}

/** true when the lines after index j (skipping blanks and guards) start with a block marker */
function markerFollowsGuard(lines: string[], j: number): boolean {
  for (let k = j + 1; k < lines.length; k += 1) {
    const l = lines[k] ?? ''
    if (l.trim() === '' || isGuard(l)) continue
    return markerType(l) !== null
  }
  return false
}

function markerType(line: string): EngineBlockType | null {
  if (line.startsWith('🤖')) {
    const rest = line.replace(/^🤖\s?/, '')
    if (rest.startsWith('▣ GATE — ')) return 'gate'
    if (rest.startsWith('✖ RUN ENDED — ')) return 'ended'
    return 'final'
  }
  if (line.startsWith('▶ NEXT-NODE PLAN — ')) return 'plan'
  if (line.startsWith('■ NODE — ')) return 'node'
  if (line.startsWith(`${NODE_RULE} [`) && !line.startsWith(`${NODE_RULE} end `)) return 'node'
  if (line.startsWith(`${ENGINE_RULE} [engine] `)) return 'node'
  if (line.startsWith('▣ GATE — ')) return 'gate'
  if (line.startsWith('▤ EVIDENCE — ')) return 'evidence'
  if (line.startsWith('▹ SUB PLAN — ')) return 'subplan'
  if (line.startsWith('┈ SUB — ')) return 'sub'
  if (SUB_HEAD_RE.test(line)) return 'sub'
  if (line.startsWith('✖ RUN ENDED — ')) return 'ended'
  return null
}

function isDottedAxiomLine(line: string): boolean {
  const t = line.trim()
  return t.startsWith('· ') && isAxiomLine(t)
}

function isFooterLine(line: string): boolean {
  return /^(?:⚠️|🍁)/.test(line.trim()) && line.includes('⚓')
}

/** Split an assistant message into Markdown segments and engine blocks, in order. Guard lines are framing, not text. */
export function splitEngineBlocks(text: string): MessageSegment[] {
  const lines = normalizeGuards(text).split('\n')
  const segments: MessageSegment[] = []
  let buffer: string[] = []
  const flush = () => {
    // blank lines around a block belong to the block's own framing (render.py starts and ends A-mode blocks with one)
    const chunk = buffer.join('\n').replace(/^\n+|\n+$/g, '')
    if (chunk.trim()) segments.push({ kind: 'markdown', text: chunk })
    buffer = []
  }
  let i = 0
  while (i < lines.length) {
    const line = lines[i] ?? ''
    if (isGuard(line)) { i += 1; continue }
    if (line.includes(REF_OPEN)) {   // alpha.27 R1: a reference stands for one engine block, wherever it sits on the line
      const refs = findEngineRefs(line)
      if (refs.length) {
        let cursor = 0
        for (const ref of refs) {
          const before = line.slice(cursor, ref.index)
          if (before.trim()) buffer.push(before.trim())
          flush()
          segments.push({ kind: 'ref', cache: ref.cache, file: ref.file, raw: ref.raw })
          cursor = ref.index + ref.raw.length
        }
        const after = line.slice(cursor).trim()
        if (after.startsWith(THINKING_CLOSE)) lines.splice(i + 1, 0, after)   // cache/28: `…⟧:::report X` — the fence opener glued to a reference
        else if (after) buffer.push(after)
        i += 1
        continue
      }
    }
    const midMatch = FENCE_INLINE_RE.exec(line)
    const mid = midMatch ? midMatch.index : -1
    if (mid > 0 && REPORT_OPEN_RE.test(line.slice(mid).trim())) {   // cache/29: `…句子。:::report ParseSymbol` — the opener glued to prose
      const before = line.slice(0, mid).trim()
      if (before) buffer.push(before)
      lines.splice(i + 1, 0, line.slice(mid).trim())
      i += 1
      continue
    }
    const rm = REPORT_OPEN_RE.exec(line.trim())
    if (rm) {   // doc 62 A5: a streamed Report; closed by a line that starts with ::: (the model may glue text after it)
      let j = i + 1
      let tail = ''
      let lastBody = ''
      while (j < lines.length) {
        const t = (lines[j] ?? '').trim()
        if (t.startsWith(THINKING_CLOSE) && !t.startsWith(THINKING_OPEN) && !REPORT_OPEN_RE.test(t)) {
          tail = t.slice(THINKING_CLOSE.length).trim()
          break
        }
        const k = t.lastIndexOf(THINKING_CLOSE)
        if (k > 0 && t.endsWith(THINKING_CLOSE) && !FENCE_INLINE_RE.test(t) && !t.includes(THINKING_OPEN)) {   // `…最后一句。:::`
          lastBody = t.slice(0, k).trim()
          break
        }
        j += 1
      }
      flush()
      const body = lines.slice(i + 1, j).join('\n') + (lastBody ? `\n${lastBody}` : '')
      segments.push({ kind: 'report', field: rm[1] as StreamField, node: rm[2]!, text: body.replace(/^\n+|\n+$/g, ''), open: j >= lines.length })
      if (tail) lines.splice(j + 1, 0, tail)   // production cache/28: `:::⟦engine:…⟧` — the glued text continues as its own line
      i = j + 1
      continue
    }
    if (line.trim() === THINKING_OPEN) {   // model reasoning: folded, never parsed for engine blocks
      let j = i + 1
      while (j < lines.length && (lines[j] ?? '').trim() !== THINKING_CLOSE) j += 1
      flush()
      segments.push({ kind: 'thinking', text: lines.slice(i + 1, j).join('\n').replace(/^\n+|\n+$/g, ''), open: j >= lines.length })
      i = j + 1
      continue
    }
    const type = markerType(line)
    if (!type) {
      buffer.push(line)
      i += 1
      continue
    }
    const end = blockEnd(lines, i, type)
    const raw = lines.slice(i, end).join('\n')
    flush()
    segments.push({ kind: 'block', block: parseEngineBlock(raw) })
    i = end
  }
  flush()
  return segments
}

/** Only outer reference segments become provenance cards. Report/thought and
 *  rendered Engine block bodies preserve their original text independently. */
export function displayedEngineRefs(text: string): Array<{ cache: string; file: string; raw: string }> {
  return splitEngineBlocks(text).flatMap(segment => segment.kind === 'ref'
    ? [{ cache: segment.cache, file: segment.file, raw: segment.raw }] : [])
}

function blockEnd(lines: string[], start: number, type: EngineBlockType): number {
  const first = lines[start] ?? ''
  if (type === 'subplan') return start + 1
  if (type === 'sub' && first.startsWith('┈ SUB — ')) {
    let j = start + 1
    while (j < lines.length) {
      const l = lines[j] ?? ''
      if (l.trim() === '' || markerType(l) || isGuard(l)) break
      if (!l.startsWith('  ')) break
      j += 1
    }
    return j
  }
  if (type === 'sub') {   // ┈┈┈ [sub k] … ┈┈┈ … tc=… | STATUS | sha=…
    for (let j = start + 1; j < lines.length; j += 1) {
      const l = lines[j] ?? ''
      if (l.startsWith('tc=')) return j + 1
      if (isGuard(l) || markerType(l)) return j
    }
    return lines.length
  }
  if (first.startsWith('🤖')) {   // human_output_v5: the block ends with the ⚠️ … ⚓ footer line (final, gate, run-ended)
    for (let j = start + 1; j < lines.length; j += 1) {
      const l = lines[j] ?? ''
      if (isFooterLine(l)) return j + 1
      if (markerType(l)) return j
    }
    return lines.length
  }
  if (type === 'node' && (first.startsWith(NODE_RULE) || first.startsWith(ENGINE_RULE))) {
    const rule = first.startsWith(NODE_RULE) ? NODE_RULE : ENGINE_RULE
    for (let j = start + 1; j < lines.length; j += 1) {
      const l = lines[j] ?? ''
      if (l.startsWith(`${rule} end `)) return j + 1
      if (isGuard(l) && markerFollowsGuard(lines, j)) return j
    }
    return lines.length
  }
  if (type === 'plan') {
    for (let j = start + 1; j < lines.length; j += 1) {
      const l = lines[j] ?? ''
      if (isAxiomLine(l)) return j + 1
      if (markerType(l) || isGuard(l)) return j
    }
    return lines.length
  }
  for (let j = start + 1; j < lines.length; j += 1) {
    const l = lines[j] ?? ''
    if (isDottedAxiomLine(l)) return j + 1
    if (markerType(l) || isGuard(l)) return j   // a block that lost its axiom line ends where the next one starts
  }
  return lines.length
}

function parsePosition(title: string): { position: { n: number; total: number } | null; label: string | null; rest: string } {
  const text = title.trim()
  const m = POSITION_RE.exec(text)
  if (m) return { position: { n: Number(m[1]), total: Number(m[2]) }, label: `${m[1]}/${m[2]}`, rest: (m[3] ?? '').trim() }
  const track = TRACK_RE.exec(text)
  if (track) return { position: null, label: track[1] ?? null, rest: (track[2] ?? '').trim() }
  return { position: null, label: null, rest: text }
}

const GATE_EXPLANATION_LABELS = ['说明', 'Explanation', '説明', '설명']
const GATE_ADVICE_LABELS = ['建议', 'Advice', '提案', '제안']

function gateLabelValue(line: string, labels: string[]): string | null {
  for (const label of labels) {
    const value = labelValue(line, label)
    if (value !== null) return value
  }
  return null
}

function labelValue(line: string, label: string): string | null {
  const prefix = `· ${label}:`
  if (!line.startsWith(prefix)) return null
  return line.slice(prefix.length).trim()
}

function boldValue(line: string, label: string): string | null {
  const prefix = `**${label}:**`
  if (!line.startsWith(prefix)) return null
  return line.slice(prefix.length).trim()
}

function emptyBlock(type: EngineBlockType, raw: string, title: string, format: 'v6' | 'legacy'): ParsedBlock {
  return {
    type, raw, title, position: null, positionLabel: null, node: null, visit: null, status: null, glyph: null, kind: null, audit: null, executor: null,
    moduleLine: null, messages: [], request: null, report: '', explain: '', artifacts: [], anomalies: [], governance: [], next: null,
    plan: { mode: null, resume: null, action: null, userLanguage: null, thoughtLanguage: null, must: null, workflow: null, rule: null, axiom: null },
    reason: null, userResponse: null, gate: null, sub: null, evidence: null,
    footer: null, format, robot: false,
  }
}

/** alpha.44 (doc 84): the card a node gets the moment its first streamed text arrives - before the engine's node block exists.
 *  Identity comes from the node's PLAN when the chat has it (position, kind, execute mode, visit); otherwise the node id alone. */
export function liveNodeBlock(node: string, plan: ParsedBlock | null): ParsedBlock {
  const block = emptyBlock('node', '', plan?.title ?? node, 'v6')
  block.node = node
  block.position = plan?.position ?? null
  block.positionLabel = plan?.positionLabel ?? null
  block.visit = plan?.visit ?? null
  block.kind = plan?.kind ?? (node.startsWith('Router.') ? 'engine' : null)
  block.executor = plan?.plan.mode ?? null
  return block
}

/** alpha.45 (doc 88) / doc 107: the decision card a gate gets while its text streams. The text is kept as written (user
 *  「前端不需要特殊排版，直接输出内容」) - question, `· 说明:`, `· 建议:`, the numbered options with their sentences (alpha.50) and the
 *  closing line, in the order the model streams them; no options of its own (the engine's menu brings the validated ones). */
export function liveGateBlock(node: string, text: string): ParsedBlock {
  const block = emptyBlock('gate', '', '需要你的决定 / your decision is required', 'v6')
  block.node = node
  block.robot = true
  const body = text.replace(/\r\n?/g, '\n').split('\n').map(l => l.replace(/\s+$/, '')).join('\n').replace(/^\n+|\n+$/g, '')
  block.gate = { questionId: null, source: null, programPrompt: null, question: body, options: [], recommendation: null, explanation: null, advice: null, closing: [], text: body }
  return block
}

/** doc 108: the gate text goes through the Report's Markdown as written; the only preparation is a blank line before each `· …`
 *  line that directly follows other text, so a `· 说明:` / `· 请回复…` line after the numbered options (or after the menu's option
 *  lines) starts its own paragraph instead of being folded into the last list item. Nothing else is touched. */
export function gateTextMarkdown(text: string): string {
  const out: string[] = []
  for (const line of text.replace(/\r\n?/g, '\n').split('\n')) {
    const prev = out[out.length - 1]
    if (/^\s*[·•]\s/.test(line) && prev !== undefined && prev.trim() !== '' && !/^\s*[·•]\s/.test(prev)) out.push('')
    out.push(line)
  }
  return out.join('\n')
}

/** Parse one engine block; unknown shapes degrade to the raw text in `report`. */
export function parseEngineBlock(raw: string): ParsedBlock {
  const lines = normalizeGuards(raw).split('\n').filter(l => !isGuard(l))
  const firstRaw = lines.find(l => l.trim().length > 0) ?? ''
  const robot = firstRaw.startsWith('🤖')
  const first = robot ? firstRaw.replace(/^🤖\s?/, '') : firstRaw
  const type: EngineBlockType = robot ? (markerType(firstRaw) ?? 'final') : (markerType(first) ?? 'node')
  const v6 = robot || first.startsWith(NODE_RULE) || first.startsWith(ENGINE_RULE) || SUB_HEAD_RE.test(first)
    || (type === 'plan' && lines.some(l => l.startsWith('planned_action=')))
  const block = emptyBlock(type, raw, first.replace(/^(▶ NEXT-NODE PLAN — |■ NODE — |▣ GATE — |▤ EVIDENCE — |▹ SUB PLAN — |┈ SUB — |✖ RUN ENDED — )/, '').trim(), v6 ? 'v6' : 'legacy')
  block.robot = robot
  let body = lines.slice(lines.indexOf(firstRaw) + 1)
  if (robot) {   // the envelope's footer closes the block; the body above it is the gate / run-ended / final content
    const at = body.findIndex(isFooterLine)
    if (at >= 0) {
      block.footer = (body[at] ?? '').trim()
      body = body.slice(0, at)
    }
  }
  if (type === 'final') parseFinal(block, first, body)
  else if (type === 'node' && (first.startsWith(NODE_RULE) || first.startsWith(ENGINE_RULE))) parseNodeV6(block, first, body)
  else if (type === 'plan' && v6) parsePlanV6(block, body)
  else if (type === 'sub' && first.startsWith(SUB_RULE)) parseSubV6(block, first, body)
  else if (type === 'ended' && robot) parseEndedV6(block, body.filter(l => !isDottedAxiomLine(l)))
  else if (type === 'node' || type === 'plan' || type === 'ended') parseNodeLike(block, body.filter(l => !isDottedAxiomLine(l)))
  else if (type === 'gate') parseGate(block, body.filter(l => !isDottedAxiomLine(l)))
  else if (type === 'evidence') parseEvidence(block, body.filter(l => !isDottedAxiomLine(l)))
  else if (type === 'sub') parseSub(block, body)
  else if (type === 'subplan') parseSubPlan(block)
  return block
}

// --- alpha.23 / v6 shapes -------------------------------------------------------------------------------------------------

function parsePlanV6(block: ParsedBlock, body: string[]): void {
  const { position, label, rest } = parsePosition(block.title)
  block.position = position
  block.positionLabel = label
  block.node = rest || null
  for (const line of body) {
    if (line.startsWith('node=')) {
      for (const part of line.split(' · ')) {
        const [k, ...v] = part.split('=')
        const value = v.join('=').trim()
        if (k === 'kind') block.kind = value
        else if (k === 'execute_mode') block.plan.mode = value
        else if (k === 'visit') block.visit = Number(value) || null
        else if (k === 'resume') block.plan.resume = value
        else if (k === 'executor') block.executor = value
      }
    } else if (line.startsWith('planned_action=')) block.plan.action = line.slice('planned_action='.length).trim()
    else if (line.startsWith('User_Language=')) block.plan.userLanguage = line.slice('User_Language='.length).trim()
    else if (line.startsWith('Thought_Output_MUST_USE=')) block.plan.thoughtLanguage = line.slice('Thought_Output_MUST_USE='.length).trim()
    else if (line.startsWith('MUST_')) block.plan.must = line.trim()
    else if (line.startsWith('node_workflow:')) block.plan.workflow = line.slice('node_workflow:'.length).trim()
    else if (line.startsWith('RULE:')) block.plan.rule = line.slice('RULE:'.length).trim()
    else if (isAxiomLine(line)) block.plan.axiom = line.trim()
  }
}

/** alpha.93 (doc 218): the message section label - **User Message:** now, **Node Message:** before (old caches). */
const MESSAGE_LABELS = ['**User Message:**', '**Node Message:**']
const LEGACY_MESSAGE_LABELS = ['· User Message:', '· Node Message:']
function isMessageLabel(line: string): boolean {
  return MESSAGE_LABELS.some(label => line.startsWith(label))
}

/** alpha.25 run-ended report: reason, user response, the rejected gate's question + options, User Message, Report, findings. */
function parseEndedV6(block: ParsedBlock, body: string[]): void {
  let section: 'none' | 'question' | 'messages' | 'report' = 'none'
  const question: string[] = []
  const gateText: string[] = []
  const messages: string[] = []
  const report: string[] = []
  const options: GateOption[] = []
  for (const line of body) {
    const node = labelValue(line, 'node')
    if (node !== null) { block.node = node === '—' ? null : node; section = 'none'; continue }
    const reason = labelValue(line, 'reason')
    if (reason !== null) { block.reason = reason; section = 'none'; continue }
    const answer = labelValue(line, 'user response')
    if (answer !== null) { block.userResponse = answer; section = 'none'; continue }
    const legacy = labelValue(line, 'rejected confirm')
    if (legacy !== null) {
      const m = /^(.*?)\s·\suser response:\s(.*)$/s.exec(legacy)
      block.report = m ? m[1] ?? legacy : legacy
      if (m) block.userResponse = (m[2] ?? '').trim()
      section = 'none'
      continue
    }
    if (line.startsWith('**Question:**')) { section = 'question'; continue }
    if (isMessageLabel(line)) { section = 'messages'; continue }
    if (line.startsWith('**Report:**')) { section = 'report'; continue }
    if (section === 'question') {
      const opt = OPTION_RE.exec(line)
      if (opt) {
        const intent = opt[4] ?? ''
        options.push({ index: Number(opt[1]), label: (opt[2] ?? '').trim(), intent, aliases: [], kind: intent === 'cancel' ? 'cancel' : 'execute' })
      } else if (options.length && OPTION_NOTE_RE.test(line)) {   // alpha.50: the option's sentences, indented under it
        const last = options[options.length - 1]!
        last.note = (last.note ? last.note + '\n' : '') + line.trim()
      } else question.push(line)
      gateText.push(line)
      continue
    }
    if (section === 'messages') { messages.push(line); continue }
    if (section === 'report') { report.push(line); continue }
    if (line.startsWith('  - ')) block.anomalies.push(line.slice(4))
  }
  const q = question.join('\n').replace(/^\n+|\n+$/g, '')
  if (q || options.length) block.gate = { questionId: null, source: null, programPrompt: null, question: q, options, recommendation: null, explanation: null, advice: null, closing: [], text: gateText.join('\n').replace(/^\n+|\n+$/g, '') }
  const m = messages.join('\n').replace(/^\n+|\n+$/g, '')
  if (m && m !== 'N/A') block.messages = [m]
  const r = report.join('\n').replace(/^\n+|\n+$/g, '')
  if (r) block.report = r
  else if (!block.report) block.report = block.reason ?? ''
}

function parseGlyph(text: string): { glyph: string | null; status: string | null } {
  const m = GLYPH_RE.exec(text.trim())
  if (m) return { glyph: m[1] ?? null, status: m[2] ?? null }
  return { glyph: null, status: text.trim() || null }
}

function parseNodeV6(block: ParsedBlock, first: string, body: string[]): void {
  const engine = first.startsWith(ENGINE_RULE)
  const head = first.replace(new RegExp(`^${engine ? ENGINE_RULE : NODE_RULE}\\s*`), '').replace(new RegExp(`\\s*${engine ? ENGINE_RULE : NODE_RULE}\\s*$`), '').trim()
  block.title = head
  if (engine) {
    block.kind = 'engine'
    block.node = head.replace(/^\[engine\]\s*/, '') || null
  } else {
    const { position, label, rest } = parsePosition(head)
    block.position = position
    block.positionLabel = label
    block.node = rest || null
  }
  let section: 'none' | 'messages' | 'report' | 'explain' | 'artifacts' | 'anomalies' | 'governance' = 'none'
  const messages: string[] = []
  const report: string[] = []
  const explain: string[] = []
  const endRule = engine ? `${ENGINE_RULE} end ` : `${NODE_RULE} end `
  for (const line of body) {
    if (line.startsWith(endRule)) break
    if (line.startsWith('**Node State:')) {
      // business: **Node State: [n/N] Node (executor) ✓ STATUS**  |  engine: **Node State:** [engine] Node ✓ STATUS
      const inner = line.replace(/^\*\*Node State:\*?\*?\s*/, '').replace(/\*\*$/, '').trim()
      // the tail is "<glyph> STATUS" (or a bare STATUS); the executor may itself contain parentheses
      const tail = /([✓◐✗⏸])\s+(\S+)\s*$/.exec(inner)
      let head = inner
      if (tail) {
        block.glyph = tail[1] ?? null
        block.status = tail[2] ?? null
        head = inner.slice(0, tail.index).trim()
      } else {
        const parts = inner.split(/\s+/)
        const g = parseGlyph(parts.pop() ?? '')
        block.glyph = g.glyph
        block.status = g.status
        head = parts.join(' ')
      }
      const open = head.indexOf('(')
      if (open >= 0 && head.endsWith(')')) block.executor = head.slice(open + 1, -1).trim()
      section = 'none'
      continue
    }
    const audit = boldValue(line, 'For Audit')
    if (audit !== null) {
      block.audit = {
        sha: /sha256 ([0-9a-f]+)/.exec(audit)?.[1] ?? null,
        committedAt: /committed (\S+)/.exec(audit)?.[1] ?? null,
        elapsedMs: (() => { const e = /elapsed (\d+|—) ms/.exec(audit)?.[1]; return e && e !== '—' ? Number(e) : null })(),
        toolCalls: (() => { const t = /tc=(\d+)/.exec(audit)?.[1]; return t ? Number(t) : null })(),
        completeness: /completeness (\S+)/.exec(audit)?.[1] ?? null,
        processVerified: (() => { const p = /\((\d+) engine-hashed\)/.exec(audit)?.[1]; return p ? Number(p) : null })(),
        gateId: (() => { const g = /gate (\S+)/.exec(audit)?.[1]; return g && g !== 'N/A' ? g : null })(),
      }
      const v = /visit (\d+)/.exec(audit)?.[1]
      if (v) block.visit = Number(v)
      const ex = /executor (.+)$/.exec(audit)?.[1]
      if (ex && !block.executor) block.executor = ex.trim()
      section = 'none'
      continue
    }
    const mod = boldValue(line, 'Module')
    if (mod !== null) { block.moduleLine = mod; section = 'none'; continue }
    if (isMessageLabel(line)) { section = 'messages'; continue }
    if (line.startsWith('**Report:**')) { section = 'report'; continue }
    if (line.startsWith('**Explain:**')) { section = 'explain'; continue }
    if (line.startsWith('**Artifacts:**')) {
      section = 'artifacts'
      continue
    }
    if (line.startsWith('**Anomalies:**')) {
      section = 'anomalies'
      continue
    }
    if (line.startsWith('**Axiom Governance:**')) { section = 'governance'; continue }
    if (section === 'messages') messages.push(line)
    else if (section === 'report') report.push(line)
    else if (section === 'explain') explain.push(line)
    else if (section === 'artifacts') { if (line.startsWith('- ')) block.artifacts.push(line.slice(2)) }
    else if (section === 'anomalies') { if (line.startsWith('- ')) block.anomalies.push(line.slice(2)) }
    else if (section === 'governance') {
      if (line.startsWith('- ')) {
        const item = line.slice(2)
        block.governance.push(item)
        if (item.startsWith('Next: ')) {
          const n = item.slice(6).replace(/\s+—.*$/, '').trim()
          block.next = n.startsWith('—') ? null : n
        }
      }
    }
  }
  // the renderer joins user_messages items with blank lines and items may hold their own paragraph breaks (v6
  // node_message_rules: paragraph breaks stay User Message content), so the section is one Markdown body
  const messageText = messages.join('\n').replace(/^\n+|\n+$/g, '')
  if (messageText && messageText !== 'N/A') block.messages = [messageText]
  // the quoted triggering request (v6 report_rules) precedes the summary
  const reportLines = report.join('\n').replace(/^\n+|\n+$/g, '').split('\n')
  const quote: string[] = []
  let k = 0
  while (k < reportLines.length && (reportLines[k] ?? '').startsWith('>')) { quote.push((reportLines[k] ?? '').replace(/^>\s?/, '')); k += 1 }
  if (quote.length) block.request = quote.join('\n')
  block.report = reportLines.slice(k).join('\n').replace(/^\n+|\n+$/g, '')
  if (block.report === 'N/A') block.report = ''
  block.explain = explain.join('\n').replace(/^\n+|\n+$/g, '')
  if (block.explain === 'N/A') block.explain = ''
}

function parseSubV6(block: ParsedBlock, first: string, body: string[]): void {
  const head = first.replace(new RegExp(`^${SUB_RULE}\\s*`), '').replace(new RegExp(`\\s*${SUB_RULE}\\s*$`), '').trim()
  // earlier engines: "[sub 0] [7/12] Parent/ns.Node"; alpha.84 (doc 176): "[4.2] Parent/ns.Node" - one label, no zero-based order
  const m = /^(?:\[sub (\d+)\]\s*)?(?:\[(\d+)\/(\d+)\]\s*|\[(\d+(?:\.\d+)+)\]\s*)?(.*)$/.exec(head)
  const sub = { order: null as number | null, status: null as string | null, toolCalls: null as number | null, sha: null as string | null, via: null as string | null, summary: '' }
  if (m) {
    if (m[1] !== undefined) sub.order = Number(m[1])
    if (m[2] && m[3]) block.position = { n: Number(m[2]), total: Number(m[3]) }
    block.positionLabel = m[2] && m[3] ? `${m[2]}/${m[3]}` : m[4] ?? null
    block.node = (m[5] ?? '').trim() || null
  }
  block.title = head
  const summary: string[] = []
  const messages: string[] = []   // alpha.94 (doc 220): the receipt's User Message section, when the sub node has one
  let section: 'summary' | 'messages' = 'summary'
  for (const line of body) {
    if (line.startsWith('tc=')) {
      for (const part of line.split(' | ')) {
        if (part.startsWith('tc=')) sub.toolCalls = Number(part.slice(3))
        else if (part.startsWith('sha=')) sub.sha = part.slice(4)
        else if (part.startsWith('via ')) sub.via = part.slice(4)
        else if (part.startsWith('→ ')) block.next = part.slice(2).trim()
        else if (!sub.status) sub.status = part.trim()
      }
      break
    }
    if (section === 'summary' && !summary.some(l => l.trim()) && isMessageLabel(line)) { section = 'messages'; continue }
    if (section === 'messages' && line.startsWith('**Report:**')) { section = 'summary'; continue }
    if (section === 'messages') messages.push(line)
    else summary.push(line)
  }
  const messageText = messages.join('\n').replace(/^\n+|\n+$/g, '')
  if (messageText) block.messages = [messageText]
  sub.summary = summary.join('\n').replace(/^\n+|\n+$/g, '')
  if (sub.summary === 'N/A') sub.summary = ''
  block.status = sub.status
  block.sub = sub
  block.report = sub.summary
}

function parseFinal(block: ParsedBlock, first: string, body: string[]): void {
  const lines = [first]
  for (const line of body) {
    if (isFooterLine(line)) { block.footer = line.trim(); break }
    lines.push(line)
  }
  block.title = ''
  block.report = lines.join('\n').replace(/^\n+|\n+$/g, '')
}

// --- legacy shapes (alpha.22 and earlier) -------------------------------------------------------------------------------------

function parseNodeLike(block: ParsedBlock, body: string[]): void {
  const { position, label, rest } = parsePosition(block.title)
  block.position = position
  block.positionLabel = label
  block.node = rest || null
  let section: 'none' | 'messages' | 'report' | 'artifacts' | 'anomalies' = 'none'
  const report: string[] = []
  for (const line of body) {
    const state = labelValue(line, 'Node State')
    if (state !== null) {
      const parts = state.split(' · ').map(s => s.trim())
      block.status = parts[0] || null
      for (const p of parts.slice(1)) {
        if (p.startsWith('kind ')) block.kind = p.slice(5)
        if (p.startsWith('visit ')) block.visit = Number(p.slice(6)) || null
      }
      section = 'none'
      continue
    }
    const audit = labelValue(line, 'For Audit')
    if (audit !== null) {
      const sha = /sha256 ([0-9a-f]+)/.exec(audit)?.[1] ?? null
      const committed = /committed (\S+)/.exec(audit)?.[1] ?? null
      const elapsed = /elapsed (\d+|—) ms/.exec(audit)?.[1]
      const tc = /tool calls (\d+)/.exec(audit)?.[1]
      block.audit = { sha, committedAt: committed, elapsedMs: elapsed && elapsed !== '—' ? Number(elapsed) : null, toolCalls: tc ? Number(tc) : null, completeness: null, processVerified: null, gateId: null }
      section = 'none'
      continue
    }
    const executor = labelValue(line, 'Executor') ?? labelValue(line, 'executor')
    if (executor !== null) { block.executor = executor; section = 'none'; continue }
    const mod = labelValue(line, 'Module')
    if (mod !== null) { block.moduleLine = mod; section = 'none'; continue }
    const legacyLabel = LEGACY_MESSAGE_LABELS.find(label => line.startsWith(label))
    if (legacyLabel) {
      section = 'messages'
      const inline = line.slice(legacyLabel.length).trim()
      if (inline && inline !== '—') block.messages.push(inline)
      continue
    }
    if (line.startsWith('· Report:')) { section = 'report'; continue }
    if (line.startsWith('· Artifacts:')) { section = 'artifacts'; continue }
    if (line.startsWith('· Anomalies:')) { section = 'anomalies'; continue }
    const next = labelValue(line, 'Next')
    if (next !== null) { block.next = next === '—' ? null : next; section = 'none'; continue }
    if (line.startsWith('· kind:')) {
      for (const p of line.slice(1).split(' · ')) {
        const [k, ...v] = p.split(':')
        const value = v.join(':').trim()
        if (k.trim() === 'kind') block.kind = value
        if (k.trim() === 'mode') block.plan.mode = value
        if (k.trim() === 'visit') block.visit = Number(value) || null
        if (k.trim() === 'resume') block.plan.resume = value
      }
      continue
    }
    const action = labelValue(line, 'action')
    if (action !== null) { block.plan.action = action; continue }
    if (block.type === 'ended') {
      const reason = labelValue(line, 'reason')
      const node = labelValue(line, 'node')
      if (node !== null) { block.node = node === '—' ? null : node; continue }
      if (reason !== null) { report.push(reason); continue }
      if (line.startsWith('  - ')) { block.anomalies.push(line.slice(4)); continue }
    }
    if (section === 'messages') {
      if (line.startsWith('  - ')) block.messages.push(line.slice(4))
      else if (block.messages.length) block.messages[block.messages.length - 1] += '\n' + line.replace(/^ {4}/, '')
      continue
    }
    if (section === 'report') { report.push(line); continue }
    if (section === 'artifacts') { if (line.startsWith('  - ')) block.artifacts.push(line.slice(4)); continue }
    if (section === 'anomalies') { if (line.startsWith('  - ')) block.anomalies.push(line.slice(4)); continue }
  }
  block.report = report.join('\n').replace(/^\n+|\n+$/g, '')
}

function parseGate(block: ParsedBlock, body: string[]): void {
  const gate = { questionId: null as string | null, source: null as string | null, programPrompt: null as string | null,
    question: '', options: [] as GateOption[], recommendation: null as string | null, explanation: null as string | null, advice: null as string | null, closing: [] as string[], text: '' }
  const question: string[] = []
  const text: string[] = []   // doc 107: the menu body as written, below the meta lines
  let phase: 'meta' | 'question' | 'after' = 'meta'
  for (const line of body) {
    if (phase === 'meta') {
      if (line.startsWith('· question_id:')) {
        gate.questionId = /question_id: (\S+)/.exec(line)?.[1] ?? null
        gate.source = /source: (\S+)/.exec(line)?.[1] ?? null
        block.node = /· node: (\S+)/.exec(line)?.[1] ?? block.node   // doc 95: the menu names its node; the decision card is ordered after that node's info
        continue
      }
      const prompt = labelValue(line, 'program prompt')
      if (prompt !== null) { gate.programPrompt = prompt; continue }
      if (line.trim() === '') { phase = 'question'; continue }
      phase = 'question'
    }
    text.push(line)
    if (phase === 'question') {
      const opt = OPTION_RE.exec(line)
      if (opt) {
        phase = 'after'
      } else {
        question.push(line)
        continue
      }
    }
    const opt = OPTION_RE.exec(line)
    if (opt) {
      const intent = opt[4] ?? ''
      gate.options.push({
        index: Number(opt[1]), label: (opt[2] ?? '').trim(), intent,
        aliases: opt[3] ? opt[3].split(',').map(s => s.trim()).filter(Boolean) : [],
        kind: intent === 'cancel' ? 'cancel' : 'execute',
      })
      continue
    }
    if (gate.options.length && OPTION_NOTE_RE.test(line) && gate.recommendation === null && gate.explanation === null) {   // alpha.50: the option's sentences
      const last = gate.options[gate.options.length - 1]!
      last.note = (last.note ? last.note + '\n' : '') + line.trim()
      continue
    }
    const rec = labelValue(line, 'recommendation')
    if (rec !== null) { gate.recommendation = rec.replace(/\s*\(a recommendation is not a choice\)\s*$/, '').trim(); continue }
    // alpha.28: "· <label>: text" with the label in the user's language (render.GATE_LABELS)
    const exp = gateLabelValue(line, GATE_EXPLANATION_LABELS)
    if (exp !== null) { gate.explanation = exp; continue }
    const adv = gateLabelValue(line, GATE_ADVICE_LABELS)
    if (adv !== null) { gate.advice = adv; continue }
    if (line.startsWith('· ')) { gate.closing.push(line.slice(2)); continue }
    if (line.trim()) gate.closing.push(line)
  }
  gate.question = question.join('\n').replace(/^\n+|\n+$/g, '')
  gate.text = text.join('\n').replace(/^\n+|\n+$/g, '')
  block.gate = gate
  block.node = /node: (\S+)/.exec(body[0] ?? '')?.[1] ?? null
}

function parseEvidence(block: ParsedBlock, body: string[]): void {
  const sections: Array<{ title: string; items: string[] }> = []
  let disclosure: string | null = null
  let current: { title: string; items: string[] } | null = null
  for (const line of body) {
    if (line.startsWith('· ')) {
      const text = line.slice(2)
      const m = /^([A-Za-z ]+):\s*(.*)$/.exec(text)
      if (m && ['Process outputs', 'Artifacts', 'Sources', 'Governance', 'Anomalies'].includes(m[1] ?? '')) {
        current = { title: m[1] ?? '', items: m[2] && m[2] !== '—' ? [m[2]] : [] }
        sections.push(current)
      } else {
        disclosure = text
        current = null
      }
      continue
    }
    if (line.startsWith('  - ') && current) current.items.push(line.slice(4))
    else if (line.startsWith('  … ') && current) current.items.push(line.slice(2))
  }
  block.evidence = { summary: block.title, sections, disclosure }
}

function parseSub(block: ParsedBlock, body: string[]): void {
  const { position, label, rest } = parsePosition(block.title)
  block.position = position
  block.positionLabel = label
  const parts = rest.split(' · ')
  block.node = parts[0] || null
  const sub = { order: null as number | null, status: null as string | null, toolCalls: null as number | null, sha: null as string | null, via: null as string | null, summary: '' }
  for (const p of parts.slice(1)) {
    if (p.startsWith('order ')) sub.order = Number(p.slice(6))
    else if (p.startsWith('tc ')) sub.toolCalls = Number(p.slice(3))
    else if (p.startsWith('sha ')) sub.sha = p.slice(4)
    else if (p.startsWith('via ')) sub.via = p.slice(4)
    else if (!sub.status) sub.status = p
  }
  const summary: string[] = []
  for (const line of body) {
    if (line.startsWith('  → ')) { block.next = line.slice(4).trim(); continue }
    summary.push(line.replace(/^ {2}/, ''))
  }
  sub.summary = summary.join('\n').replace(/^\n+|\n+$/g, '')
  block.status = sub.status
  block.sub = sub
  block.report = sub.summary
}

function parseSubPlan(block: ParsedBlock): void {
  const { position, label, rest } = parsePosition(block.title)
  block.position = position
  block.positionLabel = label
  const parts = rest.split(' · ')
  block.node = parts[0] || null
  for (const p of parts.slice(1)) {
    if (p.startsWith('visit ')) block.visit = Number(p.slice(6)) || null
    else if (p.startsWith('resume ')) block.plan.resume = p.slice(7)
    else if (p.startsWith('executor ')) block.executor = p.slice(9)
    else block.plan.action = p
  }
}

/** The write-once final answer (_public/final_answer.txt) as a block: human_output_v5 when it carries 🤖, else plain Markdown. */
export function finalAnswerBlock(text: string): ParsedBlock {
  const stripped = normalizeGuards(text).split('\n').filter(l => !isGuard(l)).join('\n').replace(/^\n+|\n+$/g, '')
  if (stripped.startsWith('🤖')) return parseEngineBlock(text)
  const block = emptyBlock('final', text, '', 'legacy')
  block.report = stripped
  return block
}

/** doc 97 (alpha.47 F1): the engine composes the final answer as the model's lead followed by the referenced reports, each under a
 *  `### <node> · <visit>` heading (engine_core._compose_answer). Split them so the page can show the lead open and every referenced
 *  report as a labelled, collapsed part. A report's own headings never match: a node id has no spaces and the visit is a number. */
export function splitFinalParts(text: string): { lead: string; parts: Array<{ node: string; visit: number; text: string }> } {
  const parts: Array<{ node: string; visit: number; text: string }> = []
  const lead: string[] = []
  let current: { node: string; visit: number; lines: string[] } | null = null
  let fence: string | null = null
  for (const line of text.split('\n')) {
    const f = /^\s*(`{3,}|~{3,})/.exec(line)
    if (f) fence = fence && f[1]![0] === fence[0] && f[1]!.length >= fence.length ? null : (fence ?? f[1]!)
    const m = fence ? null : /^### (\S+) · (\d+)$/.exec(line)
    if (m) {
      if (current) parts.push({ node: current.node, visit: current.visit, text: current.lines.join('\n').replace(/^\n+|\n+$/g, '') })
      current = { node: m[1]!, visit: Number(m[2]), lines: [] }
      continue
    }
    if (current) current.lines.push(line)
    else lead.push(line)
  }
  if (current) parts.push({ node: current.node, visit: current.visit, text: current.lines.join('\n').replace(/^\n+|\n+$/g, '') })
  return { lead: lead.join('\n').replace(/^\n+|\n+$/g, ''), parts }
}

/**
 * Wrap runs of "diagram" lines (box-drawing characters, e.g. the hexagram pictures the Yijing program prints with
 * ━━━ / ━━╸ ╺━━ and full-width spaces) into fenced code so Markdown keeps them monospaced and aligned.
 * Everything else is returned untouched.
 */
export function fenceDiagramLines(text: string): string {
  // doc 74 W3: a fence is ``` or ~~~ (3+ of the same character); it closes with the same character at a length that is not
  // shorter; lines inside a fence are never re-wrapped, GFM table rows (`| …`) are never treated as a diagram (codex doc 43 R1)
  const lines = text.split('\n')
  const out: string[] = []
  let run: string[] = []
  let fence: { char: string; len: number } | null = null
  const flush = () => {
    if (run.length >= 2) out.push('```text', ...run, '```')
    else out.push(...run)
    run = []
  }
  for (const line of lines) {
    const m = /^\s*(`{3,}|~{3,})/.exec(line)
    if (m) {
      const char = m[1]![0]!
      const len = m[1]!.length
      if (!fence) {
        flush()
        fence = { char, len }
        out.push(line)
        continue
      }
      if (fence.char === char && len >= fence.len && line.trim() === m[1]) {
        fence = null
        out.push(line)
        continue
      }
    }
    if (!fence && !line.trimStart().startsWith('|') && BOX_DRAWING_RE.test(line)) run.push(line)
    else { flush(); out.push(line) }
  }
  flush()
  return out.join('\n')
}

const NOTE_LEAD_RE = /^(?:<(?:strong|em|b)>)?(?:风险提示|免责声明|数据延迟提示|重要提示|Disclaimer|Risk notice|Data delay notice)/
const NOTE_TAG_RE = /\[(?:AI生成内容|AI-generated content|AI生成コンテンツ|AI 생성 콘텐츠)\]/

/** doc 74 W5: paragraphs that are disclaimers / notices get the `eb-note` class (text unchanged; the renderer already sanitised). */
export function markNoteParagraphs(html: string): string {
  return html.replace(/<p>([^]*?)<\/p>/g, (whole, inner: string) =>
    NOTE_LEAD_RE.test(inner) || NOTE_TAG_RE.test(inner) ? `<p class="eb-note">${inner}</p>` : whole)
}

/** Status class helper shared by the chat cards and the engine view. */
export function statusClass(status: string | null | undefined): string {
  return status ? `status-${status.toLowerCase().replace(/[^a-z_]/g, '')}` : ''
}
