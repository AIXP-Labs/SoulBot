<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'

import EngineBlockCard from '@/components/chat/EngineBlockCard.vue'
import { finalAnswerBlock, formatChars, liveGateBlock, liveNodeBlock, nodeFileStem, parseEngineBlock, reportCoveredBy, type MessageSegment, type ParsedBlock, type StreamField } from '@/utils/engineBlocks'
import { formatClock, formatDuration, formatStamp, t } from '@/utils/i18n'
import { renderAgentMarkdown } from '@/utils/markdown'
import { verificationMapForSource, verifyBlock, type VerifyEntry } from '@/utils/verifyBlocks'
import type { EngineBlock, EngineSource } from '@/types'
import { refKey } from '@/utils/refBlocks'
import { selectorFor, sourceKey, type RefIssue } from '@/utils/engineSource'
import { REPORT_CONTEXT } from '@/utils/executionReport'
import type { EngineRefPlacement } from '@/utils/publicationEvents'
import { splitMessageContent, type MessageTextPart } from '@/utils/messageContent'
import { verifiedMenuAliases } from '@/utils/menuAliases'

const props = defineProps<{
  type: 'user' | 'agent' | 'tool-call' | 'tool-response' | 'transfer' | 'error' | 'fire-trigger'
  author: string
  text: string
  toolName?: string
  toolPayload?: unknown
  textParts?: MessageTextPart[]
  streaming?: boolean
  timestamp?: number
  /** the last event of an agent message (doc 55): the header shows start → end · duration */
  endTimestamp?: number
  summary?: string  // For fire-trigger collapsed title
  /** the newest agent message while no run streams: its gate menu may still be answered */
  answerable?: boolean
  /** the engine view's blocks of the current run, for the chat ↔ engine cross-check mark (doc 51) */
  verifyMap?: Map<string, VerifyEntry>
  /** Exact Host identity of the Engine view supplying this comparison map. */
  verifySource?: EngineSource | null
  /** engine public blocks by "<cache>/<file>", expanded in place of `⟦engine:…⟧` reference lines (doc 53) */
  refBlocks?: Map<string, EngineBlock>
  refIssues?: Map<string, RefIssue>
  /** doc 107: the run the live poll is reading - the streaming message's cache before the model forwards any reference */
  liveCache?: string | null
  engineSource?: EngineSource | null
  /** Exact source/file references already rendered in preceding reply bubbles. */
  hiddenRefKeys?: Set<string>
  /** Explicit refs in the whole logical reply, including independent Host bubbles. */
  explicitRefKeys?: Set<string>
  /** Exact Host anchors affect card order only; raw text and report fences stay intact. */
  referencePlacements?: EngineRefPlacement[]
}>()

const reportContext = inject(REPORT_CONTEXT, null)
provide(REPORT_CONTEXT, computed(() => ({ app: reportContext?.value.app ?? null,
  session: reportContext?.value.session ?? null, source: props.engineSource })))
const effectiveAnswerable = computed(() => props.answerable && props.engineSource !== null
  && ![...(props.refBlocks?.entries() ?? [])].some(([key, block]) => block.read_only
    && props.engineSource && key.startsWith(refKey(props.engineSource.cache_name, '', selectorFor(props.engineSource.cache_name, props.engineSource)))))
const inlineVerifyMap = computed(() => verificationMapForSource(props.verifyMap, props.engineSource, props.verifySource))

/** alpha.94 (doc 221): the run's write-once files - a reference the model wrote before the commit (production cache/5, before a host
 *  recovery re-streamed the answer) is superseded by the one written after it, so the LAST reference to these files wins */
const WRITE_ONCE_FILES = new Set(['final_answer.txt', 'evidence.txt', 'ended.txt'])
/** the engine's menu file, `menu.<question id>.txt`: a gate question (`q…`), alpha.104 (doc 256 H6) the resume-doubt question
 *  of a stopped run (`stop-N`, doc 255 final_plan §3.3) or, alpha.105 (doc 259 §1 / spec §3.1), the supply question (`supply-N`) and the
 *  restart question (`restart-N`) - the decision card is ordered after the node info it rests on either way */
const MENU_FILE_RE = /^menu\.((?:q[0-9a-z-]+|stop-\d+|supply-\d+|restart-\d+))(?:\.([a-f0-9]{64}))?\.txt$/

const menuAliases = computed(() => {
  const source = props.engineSource
  if (!source) return new Map()
  const prefix = refKey(source.cache_name, '', source)
  const blocks = [...(props.refBlocks?.entries() ?? [])].filter(([key]) => key.startsWith(prefix)).map(([, block]) => block)
  return verifiedMenuAliases(source.cache_name, blocks, source)
})

function refBlock(seg: { cache: string; file: string }): EngineBlock | null {
  if (props.engineSource === null) return null
  const block = props.refBlocks?.get(refKey(seg.cache, seg.file, selectorFor(seg.cache, props.engineSource))) ?? null
  const alias = seg.cache === props.engineSource?.cache_name ? menuAliases.value.get(seg.file) : undefined
  // Body/file remain exactly those referenced. Only current Host gate metadata
  // is projected so a stale immutable WAITING_USER cannot outlive an answer.
  return block && alias ? { ...block, gate_state: alias.gateState ?? block.gate_state, read_only: alias.readOnly } : block
}

function refIssue(seg: { cache: string }): RefIssue | 'verifying' | undefined {
  if (props.engineSource === null) return 'conflict'
  if (props.streaming && !selectorFor(seg.cache, props.engineSource)) return 'verifying'
  return props.refIssues?.get(sourceKey(seg.cache, selectorFor(seg.cache, props.engineSource)))
}
const refIssueText = { verifying: '正在核验来源…', unverified: '来源未核实，请查看引擎视图', conflict: '来源冲突，未读取正文', unavailable: '读取失败，未通过来源或文件核验；可刷新重试' }

function refParsed(block: EngineBlock): ParsedBlock {
  return block.kind === 'final' ? finalAnswerBlock(block.text ?? '') : parseEngineBlock(block.text ?? '')
}

function refGateState(block: EngineBlock): string | null {
  if (block.kind !== 'menu') return null
  return block.gate_state ?? (props.answerable ? 'WAITING_USER' : 'ANSWERED')
}

function fallbackGateState(block: EngineBlock): string | null {
  const alias = fallbackCtx.value.cache === props.engineSource?.cache_name
    ? menuAliases.value.get(block.file.replace(/^_public\//, '')) : undefined
  return alias?.gateState ?? refGateState(block)
}

function refSource(block: EngineBlock) {
  return { file: block.file, sha256: block.sha256, mtime: block.mtime, truncated: block.truncated }
}

// Execute Engine public blocks (04 series doc 44 §F): the engine's own ▶ PLAN / ■ NODE / ▣ GATE / ▤ EVIDENCE / ┈ SUB
// blocks inside an agent message become cards; the Markdown around them renders as before. Block text is never rewritten.
/** message segments; a reference key renders once — the engine-driven card (doc 58 A1) and the model's own line may both name it */
const segments = computed(() => {
  if (props.type !== 'agent') return []
  const seen = new Set<string>()
  const all = splitMessageContent(props.text, props.textParts, props.streaming)
  const lastRef = new Map<string, number>()
  all.forEach((seg, i) => { if (seg.kind === 'ref' && WRITE_ONCE_FILES.has(seg.file)) lastRef.set(`${seg.cache}/${seg.file}`, i) })
  const list = all.filter((seg, i) => {
    if (seg.kind !== 'ref') return true
    if (props.hiddenRefKeys?.has(refKey(seg.cache, seg.file, selectorFor(seg.cache, props.engineSource)))) return false
    const key = `${seg.cache}/${seg.file}`
    const alias = seg.cache === props.engineSource?.cache_name ? menuAliases.value.get(seg.file) : undefined
    if (alias && seg.file !== alias.immutableFile && all.some(other => other.kind === 'ref'
      && other.cache === seg.cache && other.file === alias.immutableFile)) return false
    if (lastRef.has(key)) return lastRef.get(key) === i   // alpha.94: write-once files keep their last reference
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
  // a truncated reference fragment that a later complete reference to the same file supersedes is dropped (the card
  // that follows carries it), and so is the remainder of that reference when it landed right after the card: the
  // engine-driven line was injected between two chunks of the model's own reference (cache/30, cache/31; doc 70)
  for (let idx = list.length - 1; idx >= 0; idx -= 1) {
    const seg = list[idx]!
    if (seg.kind !== 'markdown') continue
    const k = seg.text.lastIndexOf('⟦')
    if (k < 0 || seg.text.slice(k).includes('⟧')) continue
    const fragment = seg.text.slice(k).trimEnd()
    if (!'⟦engine:'.startsWith(fragment.slice(0, 8))) continue
    const laterIdx = list.findIndex((later, j) => j > idx && later.kind === 'ref' && `⟦engine:${later.cache}/${later.file}⟧`.startsWith(fragment))
    if (laterIdx < 0) continue
    const later = list[laterIdx]!
    const rest = later.kind === 'ref' ? `⟦engine:${later.cache}/${later.file}⟧`.slice(fragment.length) : ''
    const after = list[laterIdx + 1]
    if (rest && after && after.kind === 'markdown' && after.text.trimStart().startsWith(rest)) {
      const text = after.text.trimStart().slice(rest.length).replace(/^[ \t]*\n+/, '')
      if (text) list[laterIdx + 1] = { kind: 'markdown', text }
      else list.splice(laterIdx + 1, 1)
    }
    const text = seg.text.slice(0, k).trimEnd()
    if (text) list[idx] = { kind: 'markdown', text }
    else list.splice(idx, 1)
  }
  // a reference still arriving in pieces (`⟦engine:30/node` without its ⟧ yet) is held back while the message streams
  if (props.streaming && list.length) {
    const last = list[list.length - 1]!
    if (last.kind === 'markdown') {
      const k = last.text.lastIndexOf('⟦')
      if (k >= 0 && !last.text.slice(k).includes('⟧') && '⟦engine:'.startsWith(last.text.slice(k, k + 8).trimEnd())) {
        const text = last.text.slice(0, k).trimEnd()
        if (text) list[list.length - 1] = { kind: 'markdown', text }
        else list.pop()
      }
    }
  }
  // Historical Router.report replies put the appendix first. Project it after the same run's answer;
  // preserve raw messages, block contents, and every other segment's relative order.
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const seg = list[i]!
    if (seg.kind !== 'ref' || seg.file !== 'evidence.txt') continue
    const answer = list.findIndex((later, j) => j > i && later.kind === 'ref' && later.cache === seg.cache && later.file === 'final_answer.txt')
    if (answer < 0) continue
    list.splice(i, 1)
    list.splice(answer, 0, seg)
  }
  for (const placement of props.referencePlacements ?? []) {
    const source = props.engineSource
    if (!source || source.source_id !== placement.source.source_id || source.trace_id !== placement.source.trace_id
      || source.cache_name !== placement.source.cache_name || !placement.files.length
      || placement.files.some(file => !/^(?:plan|node)\.\d+\.[^/\\]+\.v[1-9]\d*(?:\.[a-f0-9]{64})?\.txt$/.test(file))) continue
    const anchor = list.find(seg => seg.kind === 'ref' && seg.cache === source.cache_name && seg.file === placement.beforeFile)
    const moving = placement.files.map(file => list.find(seg => seg.kind === 'ref' && seg.cache === source.cache_name && seg.file === file))
    if (!anchor || moving.some(seg => !seg) || moving.includes(anchor)) continue
    for (const seg of moving) list.splice(list.indexOf(seg!), 1)
    list.splice(list.indexOf(anchor), 0, ...moving as MessageSegment[])
  }
  // doc 62 A5: a streamed Report stays live until the node card that carries it arrives; then it folds into a toggle
  // that restores the streamed text (user 2026-09-12 「加入折叠按钮，可以还原报告」)
  return list.map((seg, idx) => (seg.kind === 'report' && list.slice(idx + 1).some(later => reportCoveredBy(seg.node, later, seg.field)) ? { ...seg, covered: true } : seg))
})

/** alpha.44 (doc 84, user 「所有内容改为真流式」): what the chat renders. The texts a node streams (message / report / explain)
 *  fold into ONE live node card that opens with the first fence and completes when the engine's node block (reference or
 *  inline block) arrives; the streamed business lead (`:::answer Router.report`) opens the final answer card the same way.
 *  Every other segment renders as before. Block contents are never rewritten. */
type LiveSection = { field: StreamField; text: string; open: boolean; superseded: boolean }
type RenderItem =
  | { kind: 'seg'; seg: MessageSegment }
  | { kind: 'node'; node: string; sections: LiveSection[]; blockSeg: MessageSegment | null; plan: ParsedBlock | null; fallback: EngineBlock | null }
  | { kind: 'final'; node: string; text: string; open: boolean; blockSeg: MessageSegment | null; fallback: EngineBlock | null }
  | { kind: 'gate'; node: string; text: string; open: boolean; blockSeg: MessageSegment | null; fallback: EngineBlock | null }
  /** doc 107: a PLAN the model never forwarded, taken from the engine view and shown before its node card */
  | { kind: 'fallback'; block: EngineBlock }
/** doc 107 (doc 105 §5 #2; user 「模型漏转发引用时从引擎视图兜底」): a live card whose engine block never arrived in the message
 *  (production cache/73: the model forgot node.13 and plan.14 after a cut reply and the card read 等待提交 forever) is completed from
 *  the engine view's blocks of this message's run - the engine's own files - written during this turn. The model's own reference,
 *  wherever it sits in the message, still wins; the card says where its block came from. */
const FALLBACK_SLACK_S = 15
const fallbackCtx = computed(() => {
  let cache: string | null = null
  const referenced = new Set<string>()
  for (const s of segments.value) if (s.kind === 'ref') { cache = s.cache; referenced.add(`${s.cache}/${s.file}`) }
  if (!cache && props.streaming) cache = props.liveCache ?? null
  const start = props.timestamp ? (props.timestamp - FALLBACK_SLACK_S) * 1000 : 0
  const end = !props.streaming && props.endTimestamp ? (props.endTimestamp + FALLBACK_SLACK_S) * 1000 : Number.POSITIVE_INFINITY
  return { cache, referenced, start, end }
})
/** the engine view's blocks of this message's run written during this turn, oldest first, minus those the message references;
 *  `match` sees the public file name without its `_public/` prefix (the engine view names files `_public/node.13….txt`) */
function fallbackCandidates(match: (file: string, block: EngineBlock) => boolean): EngineBlock[] {
  const { cache, referenced, start, end } = fallbackCtx.value
  if (!cache || !props.refBlocks || props.engineSource === null) return []
  const prefix = refKey(cache, '', selectorFor(cache, props.engineSource))
  const out: EngineBlock[] = []
  for (const [key, block] of props.refBlocks) {
    if (!key.startsWith(prefix) || referenced.has(`${cache}/${key.slice(prefix.length)}`) || props.explicitRefKeys?.has(key) || typeof block.text !== 'string') continue
    const at = Date.parse(block.mtime)
    if (!Number.isFinite(at) || at < start || at > end) continue
    if (match(key.slice(prefix.length), block)) out.push(block)
  }
  return out.sort((a, b) => Date.parse(a.mtime) - Date.parse(b.mtime))
}
const publicFile = (block: EngineBlock) => block.file.replace(/^_public\//, '')
function sameNode(a: string | null, b: string): boolean {
  return !!a && (a === b || nodeFileStem(a) === nodeFileStem(b))
}
/** doc 95 (user 「决定卡应该在 node info 的后边」): a decision card renders AFTER the node info it rests on - the engine's ⏸ WAITING_USER
 *  block (`pause.NN.<Node>.<qid>`) or the live node card of the same node - never before it, whatever order the model streamed the
 *  gate text and forwarded the references in (production cache/68 streamed `:::gate` first and forwarded the pause block last).
 *  Presentation order only; nothing inside a block is rewritten. */
function gateAnchor(item: RenderItem): { node: string | null; qid: string | null } | null {
  if (item.kind === 'gate') {
    const s = item.blockSeg
    const qid = s?.kind === 'ref' ? (MENU_FILE_RE.exec(s.file)?.[1] ?? null) : s?.kind === 'block' ? (s.block.gate?.questionId ?? null)
      : item.fallback ? (item.fallback.question_id ?? MENU_FILE_RE.exec(publicFile(item.fallback))?.[1] ?? null) : null
    return { node: item.node, qid }
  }
  if (item.kind !== 'seg') return null
  const s = item.seg
  if (s.kind === 'ref') {
    const m = MENU_FILE_RE.exec(s.file)
    if (!m) return null
    const b = refBlock(s)
    // Immutable names bind only after the Host returned the corresponding
    // menu metadata. A digest-shaped filename alone cannot choose a node.
    if (m[2] && (!b || b.kind !== 'menu' || b.sha256 !== m[2] || b.question_id !== m[1]
      || !b.node || refParsed(b).node !== b.node)) return null
    return { node: (b ? refParsed(b).node : '') || null, qid: m[1] ?? null }
  }
  if (s.kind === 'block' && s.block.type === 'gate') return { node: s.block.node || null, qid: s.block.gate?.questionId ?? null }
  return null
}
function isNodeInfoFor(item: RenderItem, anchor: { node: string | null; qid: string | null }): boolean {
  if (item.kind === 'node') return !!anchor.node && (item.node === anchor.node || nodeFileStem(item.node) === nodeFileStem(anchor.node))
  if (item.kind !== 'seg') return false
  const s = item.seg
  if (s.kind === 'ref') {
    if (anchor.qid && s.file.startsWith('pause.') && s.file.includes(`.${anchor.qid}.`)) return true
    return !!anchor.node && reportCoveredBy(anchor.node, s)
  }
  if (s.kind === 'block') return s.block.type === 'node' && !!anchor.node && (s.block.node === anchor.node || s.block.node === nodeFileStem(anchor.node))
  return false
}
function gatesAfterNodeInfo(items: RenderItem[]): RenderItem[] {
  const order = items.slice()
  for (let g = 0; g < order.length; g += 1) {
    const anchor = gateAnchor(order[g]!)
    if (!anchor) continue
    let last = -1
    for (let n = order.length - 1; n > g; n -= 1) { if (isNodeInfoFor(order[n]!, anchor)) { last = n; break } }
    if (last < 0) continue
    const [gate] = order.splice(g, 1)
    order.splice(last, 0, gate!)   // after the removal the node info sits at last - 1, so this lands right after it
    g -= 1
  }
  return order
}
const rendered = computed<RenderItem[]>(() => {
  const list = segments.value
  const absorbed = new Set<number>()
  const out: RenderItem[] = []
  const planFor = (node: string, before: number): ParsedBlock | null => {   // the node's PLAN card, when the chat already has it
    const stem = nodeFileStem(node)
    for (let j = before - 1; j >= 0; j -= 1) {
      const s = list[j]!
      if (s.kind !== 'ref') continue
      const m = /^plan\.\d+\.(?:sub\.)?(.+?)\.v\d+\.txt$/.exec(s.file)
      if (!m || m[1] !== stem) continue
      const b = refBlock(s)
      return b ? refParsed(b) : null
    }
    return null
  }
  // doc 107: the engine view's block for a live card the message never completed; each file serves one card
  const used = new Set<string>()
  const cache = fallbackCtx.value.cache ?? ''
  const takeFallback = (node: string, field: StreamField): EngineBlock | null => {
    const found = fallbackCandidates((file, b) => !used.has(file) && reportCoveredBy(node, { kind: 'ref', cache, file, raw: '' }, field)
      && (field !== 'gate' || sameNode(refParsed(b).node, node)))[0] ?? null
    if (found) used.add(publicFile(found))
    return found
  }
  const takePlan = (node: string): EngineBlock | null => {
    const stem = nodeFileStem(node)
    const found = fallbackCandidates(file => !used.has(file) && /^plan\.\d+\.(?:sub\.)?(.+?)\.v\d+\.txt$/.exec(file)?.[1] === stem)[0] ?? null
    if (found) used.add(publicFile(found))
    return found
  }
  list.forEach((seg, i) => {
    if (absorbed.has(i)) return
    if (seg.kind !== 'report') { out.push({ kind: 'seg', seg }); return }
    if (seg.field === 'answer') {
      // alpha.94 (doc 221): streamed again (a host recovery after the turn ended before the commit): the later stream is the one
      // that was committed - the same rule the gate text follows
      if (list.some((later, j) => j > i && later.kind === 'report' && later.field === 'answer' && later.node === seg.node)) return
      const k = list.findIndex((later, j) => j > i && reportCoveredBy(seg.node, later, 'answer'))
      if (k >= 0) absorbed.add(k)
      out.push({ kind: 'final', node: seg.node, text: seg.text, open: seg.open, blockSeg: k >= 0 ? list[k]! : null, fallback: k >= 0 ? null : takeFallback(seg.node, 'answer') })
      return
    }
    if (seg.field === 'gate') {   // alpha.45: the decision card opens with the streamed gate text and completes with the engine's menu
      const k = list.findIndex((later, j) => j > i && reportCoveredBy(seg.node, later, 'gate'))
      // rejected and streamed again before the menu (alpha.50 checks the option lines): the later text is the one the engine accepted
      if (list.some((later, j) => j > i && (k < 0 || j < k) && later.kind === 'report' && later.field === 'gate' && later.node === seg.node)) return
      if (k >= 0) absorbed.add(k)
      out.push({ kind: 'gate', node: seg.node, text: seg.text, open: seg.open, blockSeg: k >= 0 ? list[k]! : null, fallback: k >= 0 ? null : takeFallback(seg.node, 'gate') })
      return
    }
    const k = list.findIndex((later, j) => j > i && reportCoveredBy(seg.node, later))
    const sections: LiveSection[] = []
    for (let j = i; j < (k >= 0 ? k : list.length); j += 1) {
      const s = list[j]!
      if (s.kind !== 'report' || s.node !== seg.node || s.field === 'answer' || s.field === 'gate') continue   // doc 99 §3: the gate text (streamed last since alpha.46) is its own live decision card
      absorbed.add(j)
      sections.forEach(prev => { if (prev.field === s.field) prev.superseded = true })   // re-streamed after a rejected commit: the later text counts
      sections.push({ field: s.field, text: s.text, open: s.open, superseded: false })
    }
    if (k >= 0) absorbed.add(k)
    let plan = planFor(seg.node, i)
    if (!plan) {   // doc 107: the PLAN the model never forwarded comes from the engine view and renders before the node card
      const planBlock = takePlan(seg.node)
      if (planBlock) { out.push({ kind: 'fallback', block: planBlock }); plan = refParsed(planBlock) }
    }
    out.push({ kind: 'node', node: seg.node, sections, blockSeg: k >= 0 ? list[k]! : null, plan, fallback: k >= 0 ? null : takeFallback(seg.node, 'report') })
  })
  return gatesAfterNodeInfo(out)
})
/** the engine's block behind a live card once it arrived and (for a reference) was fetched - or, doc 107, was taken from the engine view */
function itemBlock(item: RenderItem): ParsedBlock | null {
  if (item.kind === 'seg' || item.kind === 'fallback') return null
  const s = item.blockSeg
  if (s?.kind === 'block') return s.block
  if (s?.kind === 'ref') { const b = refBlock(s); return b ? refParsed(b) : null }
  return !s && item.fallback ? refParsed(item.fallback) : null
}
function isFallback(item: RenderItem): boolean {
  return item.kind !== 'seg' && item.kind !== 'fallback' && !item.blockSeg && !!item.fallback
}
// A rejected business draft can be followed by a different machine gate. Node proximity is not acceptance.
function gateDraftMatches(item: RenderItem & { kind: 'gate' }, block: ParsedBlock): boolean {
  if (!block.gate?.options.length || !sameNode(block.node, item.node)) return false
  const key = (label: string) => label
    .replace(/[（(]\s*(?:建议|推荐|recommended|推奨|추천)\s*[)）]|\[\s*recommended\s*\]/gi, '')
    .replace(/[*`]+/g, '').replace(/(^|\s)_+(?=\S)|(?<=\S)_+(?=\s|$)/g, '$1').replace(/\s+/g, '')
  const options = item.text.split('\n').flatMap(line => {
    const m = /^\s*\|\s*[*_]*(\d+)[.、)．]?[*_]*\s*\|\s*(.*?)\s*\|/.exec(line)
      ?? /^\s*[*_]*(\d+)[.、)．]\s*(.+?)\s*$/.exec(line)
    return m ? [{ index: Number(m[1]), label: key(m[2] ?? '') }] : []
  })
  return options.length === block.gate.options.length && options.every((o, i) =>
    o.index === block.gate!.options[i]!.index && o.label === key(block.gate!.options[i]!.label))
}
function unboundGateText(item: RenderItem & { kind: 'gate' }): string | null {
  const block = itemBlock(item)
  return block?.gate && !gateDraftMatches(item, block) ? liveGateBlock(item.node, item.text).gate!.text : null
}
function gateCardBlock(item: RenderItem & { kind: 'gate' }): ParsedBlock {
  const block = itemBlock(item)
  if (!block) return liveGateBlock(item.node, item.text)
  if (!block.gate || !gateDraftMatches(item, block)) return block
  return { ...block, gate: { ...block.gate, text: liveGateBlock(item.node, item.text).gate!.text } }
}
function itemGateState(item: RenderItem): string | null {
  if (item.kind !== 'gate') return null
  const s = item.blockSeg
  if (s?.kind === 'block') return gateStateFor(s.block)
  if (s?.kind === 'ref') { const b = refBlock(s); return b ? refGateState(b) : 'WAITING_USER' }
  if (!s && item.fallback) return fallbackGateState(item.fallback)
  return 'WAITING_USER'
}
function itemSource(item: RenderItem) {
  if (item.kind === 'seg' || item.kind === 'fallback') return null
  if (!item.blockSeg) return item.fallback ? refSource(item.fallback) : null
  if (item.blockSeg.kind !== 'ref') return null
  const b = refBlock(item.blockSeg)
  return b ? refSource(b) : null
}
function itemVerified(item: RenderItem) {
  if (item.kind === 'seg' || item.kind === 'fallback') return null
  if (!item.blockSeg) return item.fallback ? { state: 'match' as const, file: item.fallback.file, sha256: item.fallback.sha256 } : null
  if (item.blockSeg.kind === 'block') return verifyBlock(item.blockSeg.block, inlineVerifyMap.value)
  if (item.blockSeg.kind === 'ref') { const b = refBlock(item.blockSeg); return b ? { state: 'match' as const, file: b.file, sha256: b.sha256 } : null }
  return null
}

function gateStateFor(block: ParsedBlock): string | null {
  if (block.type !== 'gate') return null
  return props.answerable ? 'WAITING_USER' : 'ANSWERED'
}

const isMarkdown = computed(() => props.type === 'agent')
const isTool = computed(() => props.type === 'tool-call' || props.type === 'tool-response')

const toolLabel = computed(() => {
  const name = props.toolName ? `${props.author} · ${props.toolName}` : props.author
  if (props.type === 'tool-call') return `\u{1F527} ${name}`
  if (props.type === 'tool-response') return `\u{2705} ${name}`
  return props.author
})
const toolDetail = computed(() => props.toolPayload === undefined ? props.text
  : JSON.stringify(props.toolPayload, null, 2))

// timing header (04 series doc 55): "start → end · duration"; while streaming the end reads "in progress" and the
// duration ticks once a second; clocks and durations follow the browser locale through Intl (utils/i18n).
const now = ref(Math.floor(Date.now() / 1000))
let tick: ReturnType<typeof setInterval> | null = null
function startTick() {
  if (tick) return
  now.value = Math.floor(Date.now() / 1000)
  tick = setInterval(() => { now.value = Math.floor(Date.now() / 1000) }, 1000)
}
function stopTick() {
  if (tick) clearInterval(tick)
  tick = null
}
onMounted(() => { if (props.streaming) startTick() })
watch(() => props.streaming, s => (s ? startTick() : stopTick()))
onBeforeUnmount(stopTick)
const timeStr = computed(() => {
  if (!props.timestamp) return ''
  const start = formatClock(props.timestamp)
  if (props.type !== 'agent') return start
  if (props.streaming) return `${start} → ${t('inProgress')} · ${formatDuration(now.value - props.timestamp)}`
  if (!props.endTimestamp) return start
  return `${start} → ${formatClock(props.endTimestamp)} · ${formatDuration(props.endTimestamp - props.timestamp)}`
})
/** hover: full local date-time plus the UTC clock, matching the engine's audit lines */
const stampTitle = computed(() => {
  if (!props.timestamp) return ''
  const start = formatStamp(props.timestamp)
  return props.type === 'agent' && props.endTimestamp && !props.streaming ? `${start} → ${formatStamp(props.endTimestamp)}` : start
})
// doc 58 A3: the live thinking chip counts characters and the seconds since this message started thinking
const thinkingStartedAt = ref<number | null>(null)
watch(segments, segs => {
  const open = segs.some(s => s.kind === 'thinking' && s.open)
  if (open && thinkingStartedAt.value === null) {
    thinkingStartedAt.value = Date.now()
    startTick()
  }
  if (!open) thinkingStartedAt.value = null
}, { immediate: true })
const thinkingSeconds = computed(() => (thinkingStartedAt.value === null ? '' : formatDuration(Math.max(0, now.value - thinkingStartedAt.value / 1000))))
</script>

<template>
  <div class="msg" :class="[type, { streaming }]">
    <div v-if="isTool" class="msg-tool-collapsed">
      <details>
        <summary class="tool-summary">
          {{ toolLabel }}<span v-if="timeStr" class="msg-time" :title="stampTitle"> · {{ timeStr }}</span>
        </summary>
        <pre class="tool-detail">{{ toolDetail }}</pre>
      </details>
    </div>
    <div v-else-if="type === 'fire-trigger'" class="msg-fire-collapsed">
      <details>
        <summary class="fire-summary">
          {{ summary || '⏰ Scheduled fire' }}<span v-if="timeStr" class="msg-time" :title="stampTitle"> · {{ timeStr }}</span>
        </summary>
        <pre class="fire-detail">{{ text }}</pre>
      </details>
    </div>
    <template v-else>
      <div class="msg-author" :class="{ 'streaming-dot': streaming }">
        {{ author }}<span v-if="timeStr" class="msg-time" :title="stampTitle"> · {{ timeStr }}</span>
      </div>
      <div v-if="isMarkdown" class="msg-text msg-segments">
        <template v-for="(item, i) in rendered" :key="i">
          <template v-if="item.kind === 'seg'">
            <template v-for="seg in [item.seg]" :key="i">
              <div v-if="seg.kind === 'markdown'" class="markdown-body" v-html="renderAgentMarkdown(seg.text)"></div>
              <!-- model reasoning (04 series doc 50): folded in place, collapsed by default; the title row is the chip and
                   animates while the model is still thinking; the body streams in with a cursor when opened live -->
              <details v-else-if="seg.kind === 'thinking'" class="msg-thinking" :class="{ live: seg.open }" data-testid="msg-thinking">
                <summary class="msg-thinking-chip" data-testid="msg-thinking-chip" :title="seg.open ? '模型正在思考，点击展开' : '点击展开这段思考'">
                  💭 <template v-if="seg.open">{{ t('thinking') }} · {{ formatChars(seg.text.length) }} {{ t('chars') }}<template v-if="thinkingSeconds"> · {{ thinkingSeconds }}</template><span class="msg-thinking-dots" aria-hidden="true"></span></template><template v-else>{{ t('thoughtDone') }} {{ formatChars(seg.text.length) }} {{ t('chars') }}</template>
                </summary>
                <div class="markdown-body msg-thinking-body" v-html="renderAgentMarkdown(seg.text)"></div>
                <span v-if="seg.open" class="msg-thinking-cursor" aria-hidden="true"></span>
              </details>
              <!-- alpha.27 R1: a reference line becomes the engine's own block (doc 53); a placeholder until the file is fetched -->
              <template v-else-if="seg.kind === 'ref'">
                <EngineBlockCard
                  v-if="refBlock(seg)"
                  class="eb-ref-card"
                  :block="refParsed(refBlock(seg)!)"
                  :gate-state="refGateState(refBlock(seg)!)"
                  :answerable="effectiveAnswerable"
                  :source="refSource(refBlock(seg)!)"
                  :verified="{ state: 'match', file: refBlock(seg)!.file, sha256: refBlock(seg)!.sha256 }"
                />
                <div v-else class="eb-ref-pending" data-testid="eb-ref-pending" :data-state="refIssue(seg) ?? 'loading'" :title="seg.raw"><span v-if="refIssue(seg)">{{ refIssueText[refIssue(seg)!] }}</span><span v-else>⏳ 引擎块加载中…</span> <code>{{ seg.cache }}/{{ seg.file }}</code></div>
              </template>
              <EngineBlockCard
                v-else-if="seg.kind === 'block'"
                :block="seg.block"
                :gate-state="gateStateFor(seg.block)"
                :answerable="effectiveAnswerable"
                :verified="verifyBlock(seg.block, inlineVerifyMap)"
              />
            </template>
          </template>
          <!-- doc 107: a PLAN the model never forwarded, from the engine view, before its node card -->
          <EngineBlockCard
            v-else-if="item.kind === 'fallback'"
            class="eb-ref-card"
            data-testid="eb-fallback-plan"
            :block="refParsed(item.block)"
            :source="refSource(item.block)"
            :verified="{ state: 'match', file: item.block.file, sha256: item.block.sha256 }"
            :fallback="true"
          />
          <!-- alpha.44 (doc 84): one live node card per node - opens with the first streamed text, completes with the engine block -->
          <EngineBlockCard
            v-else-if="item.kind === 'node'"
            class="eb-live-node"
            data-testid="eb-live-node"
            :block="itemBlock(item) ?? liveNodeBlock(item.node, item.plan)"
            :live="{ sections: item.sections, committed: !!itemBlock(item), pending: !!item.blockSeg && !itemBlock(item) }"
            :answerable="effectiveAnswerable"
            :source="itemSource(item)"
            :verified="itemVerified(item)"
            :fallback="isFallback(item)"
          />
          <!-- alpha.45 (doc 88): the decision card opens with the streamed gate text and completes with the engine's menu -->
          <EngineBlockCard
            v-else-if="item.kind === 'gate'"
            class="eb-live-gate"
            data-testid="eb-live-gate"
            :block="gateCardBlock(item)"
            :unbound-gate-text="unboundGateText(item)"
            :live-gate="{ open: item.open, committed: !!itemBlock(item) }"
            :gate-state="itemGateState(item)"
            :answerable="effectiveAnswerable"
            :source="itemSource(item)"
            :verified="itemVerified(item)"
            :fallback="isFallback(item)"
          />
          <!-- alpha.44: the final answer card opens with the streamed business lead and completes with final_answer.txt -->
          <EngineBlockCard
            v-else
            class="eb-live-final"
            data-testid="eb-live-final"
            :block="itemBlock(item) ?? finalAnswerBlock(item.text)"
            :live-final="streaming ? { open: item.open, committed: !!itemBlock(item) } : null"
            :source="itemSource(item)"
            :verified="itemVerified(item)"
            :fallback="isFallback(item)"
          />
        </template>
      </div>
      <div v-else class="msg-text">{{ text }}</div>
    </template>
  </div>
</template>

<style scoped>
.msg {
  max-width: 80%;
  padding: 10px 14px;
  border-radius: 12px;
  font-size: 15px;
  line-height: 1.5;
  word-wrap: break-word;
}

.msg.user {
  align-self: flex-start;
  background: var(--user-bg);
  border-bottom-right-radius: 2px;
}

.msg.agent {
  align-self: flex-start;
  background: var(--agent-bg);
  border: 1px solid var(--border);
  border-bottom-left-radius: 2px;
}

.msg.tool-call,
.msg.tool-response {
  align-self: flex-start;
  background: var(--tool-bg, #1a1a2e);
  border: 1px solid #3a2a5c;
  font-family: var(--mono);
  font-size: 12px;
  max-width: 90%;
  padding: 4px 10px;
}

.msg-tool-collapsed {
  width: 100%;
}

.tool-summary {
  cursor: pointer;
  color: var(--text-muted);
  font-size: 12px;
  user-select: none;
  list-style: none;
  display: flex;
  align-items: center;
  gap: 4px;
}
.tool-summary::-webkit-details-marker { display: none; }
.tool-summary::before {
  content: '\25B6';
  font-size: 9px;
  transition: transform 0.15s;
}
details[open] > .tool-summary::before {
  transform: rotate(90deg);
}

.tool-detail {
  margin: 6px 0 2px;
  padding: 6px 8px;
  background: rgba(0,0,0,0.25);
  border-radius: 4px;
  font-size: 11px;
  color: var(--text-muted);
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 200px;
  overflow-y: auto;
}

/* Scheduled-fire trigger row — system-level audit entry */
.msg.fire-trigger {
  align-self: flex-start;
  max-width: 90%;
  background: transparent;
  border: 1px dashed var(--border);
  padding: 4px 10px;
  border-radius: 6px;
}

.msg-fire-collapsed {
  width: 100%;
}

.fire-summary {
  cursor: pointer;
  color: var(--text-muted);
  font-size: 12px;
  user-select: none;
  list-style: none;
  display: flex;
  align-items: center;
  gap: 6px;
  font-family: var(--mono);
}
.fire-summary::-webkit-details-marker { display: none; }
.fire-summary::before {
  content: '\25B6';
  font-size: 9px;
  transition: transform 0.15s;
}
details[open] > .fire-summary::before {
  transform: rotate(90deg);
}

.fire-detail {
  margin: 6px 0 2px;
  padding: 8px 10px;
  background: rgba(0,0,0,0.25);
  border-radius: 4px;
  font-size: 11px;
  font-family: var(--mono);
  color: var(--text-muted);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 320px;
  overflow-y: auto;
}

.msg.transfer {
  align-self: center;
  background: var(--transfer-bg);
  border: 1px solid #2a5c3a;
  font-size: 12px;
  text-align: center;
  color: var(--accent);
  max-width: 100%;
}

.msg.error {
  align-self: flex-start;
  background: #2a1a1a;
  border: 1px solid var(--error);
  color: var(--error);
  font-size: 12px;
}

.msg-author {
  font-size: 11px;
  color: var(--text-muted);
  margin-bottom: 4px;
}

.msg-time {
  margin-left: 2px;
  opacity: 0.6;
  white-space: nowrap;
}

.msg-text {
  white-space: pre-wrap;
}

.msg-text.markdown-body,
.msg-text.msg-segments {
  white-space: normal;
}

.msg.agent:has(.eb) {
  max-width: 92%;
}

/* a reference card arrives whole (the engine wrote the file before the model referenced it); a short fade marks its arrival */
.eb-ref-card { animation: eb-ref-in 0.4s ease-out; }
@keyframes eb-ref-in { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
/* a Report streaming in (doc 62 A5); user 2026-09-14: same frame and background as the PLAN / node / final answer cards,
   a title band like the node cards (accent-coloured while live), block-card Markdown typography */
.msg-report { margin: 6px 0; padding: 6px 10px; border-left: 3px dashed var(--accent, #4a90e2); background: var(--bg-card, rgba(46, 139, 87, 0.06)); border-radius: 0 6px 6px 0; white-space: normal; }
.msg-report-head {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px;
  min-height: 32px; margin: -6px -10px 8px; padding: 6px 10px; border-radius: 0 6px 0 0;
  border-bottom: 1px solid color-mix(in srgb, var(--accent, #4a90e2) 35%, var(--border, #666));
  background: color-mix(in srgb, var(--accent, #4a90e2) 12%, var(--bg-card, #1f2b47));
  font-size: 0.9em; font-weight: 600; color: var(--text, #333); overflow-wrap: anywhere;
}
[data-theme="light"] .msg-report-head { background: color-mix(in srgb, var(--accent, #1976d2) 7%, var(--bg-card, #eef1f5)); border-bottom-color: color-mix(in srgb, var(--accent, #1976d2) 30%, var(--border, #dce1e8)); }
.msg-report.live .msg-report-head { color: var(--accent, #4a90e2); }
.msg-report-body { font-size: 1em; line-height: 1.6; }
.msg-report-folded { padding: 2px 10px; background: transparent; border-left-style: dotted; }
.msg-report-folded[open] { background: var(--bg-card, rgba(46, 139, 87, 0.06)); border-left-style: dashed; padding: 6px 10px; }
.msg-report-folded .msg-report-toggle { display: block; min-height: 0; margin: 0; padding: 2px 0; border: 0; background: transparent; font-size: 0.92em; font-weight: 400; color: var(--text, #333); }
.msg-report-folded[open] .msg-report-toggle { margin: -6px -10px 8px; padding: 6px 10px; border-bottom: 1px solid color-mix(in srgb, var(--accent, #4a90e2) 35%, var(--border, #666)); background: color-mix(in srgb, var(--accent, #4a90e2) 12%, var(--bg-card, #1f2b47)); font-weight: 600; }
[data-theme="light"] .msg-report-folded[open] .msg-report-toggle { background: color-mix(in srgb, var(--accent, #1976d2) 7%, var(--bg-card, #eef1f5)); }
.msg-report-toggle { cursor: pointer; list-style: none; }
.msg-report-toggle::-webkit-details-marker { display: none; }
.msg-report-toggle::before { content: '▸ '; color: var(--text-muted, #999); }
.msg-report-toggle:hover { color: var(--accent, #4a90e2); }
.msg-report-folded[open] .msg-report-toggle::before { content: '▾ '; }
.msg-report-differs { color: var(--warning, #d9a400); font-weight: 400; }
.eb-ref-pending {
  margin: 6px 0;
  padding: 4px 10px;
  border-left: 3px dashed var(--border, #666);
  color: var(--text-muted, #999);
  font-size: 0.9em;
}
.eb-ref-pending code { font-family: var(--mono, ui-monospace, monospace); font-size: 0.85em; }
.msg-thinking { margin: 4px 0; }
.msg-thinking-chip {
  display: inline-block;
  padding: 1px 10px;
  border: 1px dashed var(--border, #666);
  border-radius: 999px;
  background: none;
  color: var(--text-muted, #999);
  font: inherit;
  font-size: 0.88em;
  cursor: pointer;
  list-style: none;
  user-select: none;
}
.msg-thinking-chip::-webkit-details-marker { display: none; }
.msg-thinking-chip:hover { border-color: var(--accent, #4a90e2); color: var(--accent, #4a90e2); }
.msg-thinking[open] .msg-thinking-chip { border-style: solid; }
.msg-thinking.live .msg-thinking-chip {
  border-style: solid;
  border-color: var(--accent, #4a90e2);
  color: var(--accent, #4a90e2);
  animation: chip-glow 1.4s ease-in-out infinite;
}
@keyframes chip-glow {
  0%, 100% { box-shadow: 0 0 0 0 rgba(74, 144, 226, 0.45); }
  50% { box-shadow: 0 0 0 6px rgba(74, 144, 226, 0); }
}
.msg-thinking-dots::after { content: ''; display: inline-block; width: 1.2em; text-align: left; animation: thinking-dots 1.2s steps(4, end) infinite; }
@keyframes thinking-dots {
  0% { content: ''; }
  25% { content: '.'; }
  50% { content: '..'; }
  75% { content: '...'; }
}
.msg-thinking-body {
  margin: 6px 0 0 8px;
  padding: 2px 10px;
  border-left: 2px dashed var(--border, #666);
  color: var(--text-muted, #999);
  font-size: 0.92em;
  white-space: normal;
}
.msg-thinking-cursor {
  display: inline-block;
  width: 0.5em;
  height: 1em;
  margin: 2px 0 0 20px;
  background: var(--accent, #4a90e2);
  vertical-align: text-bottom;
  animation: cursor-blink 1s steps(2, start) infinite;
}
@keyframes cursor-blink { to { visibility: hidden; } }

</style>
