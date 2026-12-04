<script setup lang="ts">
// One Execute Engine public block rendered as a card (04 series doc 44 §F, doc 45; v6.25.0 render_contract). The block
// text is the engine's own (python_tools/lib/render.py); this component only lays it out: Node State with the v6 glyph,
// the For Audit line, User Message / Report (triggering request quoted) / Explain bodies as Markdown
// (rich_markdown_presentation), artifacts, anomalies, the Axiom Governance lines, the gate text as written (doc 107: no
// buttons, no layout of its own - the human answers in text; a recommendation is never a choice), and the
// human_output_v5 final answer (🤖 body + the ⚠️ … ⚓ … footer).
import { t } from '@/utils/i18n'
import { computed } from 'vue'

import { fenceDiagramLines, formatChars, gateTextMarkdown, splitFinalParts, statusClass, type ParsedBlock, isAxiomLine, markNoteParagraphs } from '@/utils/engineBlocks'
import { renderAgentMarkdown } from '@/utils/markdown'
import { executionReportParts } from '@/utils/executionReport'
import ExecutionReportRef from '@/components/chat/ExecutionReportRef.vue'
import type { VerifyResult } from '@/utils/verifyBlocks'

const props = defineProps<{
  block: ParsedBlock
  /** menu blocks in the engine view: WAITING_USER | ANSWERED | CANCELLED | TERMINATED */
  gateState?: string | null
  /** provenance footer (engine view only) */
  source?: { file: string; sha256: string; mtime: string; truncated?: boolean } | null
  /** allow answering the gate from the card (chat view: only while the gate is open) */
  answerable?: boolean
  /** chat view: the forwarded copy compared with the engine's own file (doc 51) */
  verified?: VerifyResult | null
  /** alpha.44 (doc 84): the node's streamed texts (message / report / explain) - shown as they arrive while the engine block is
   *  still to come (committed=false) or being fetched (pending=true); once committed the block's texts are the authority */
  live?: { sections: Array<{ field: 'report' | 'message' | 'explain' | 'answer' | 'gate'; text: string; open: boolean; superseded: boolean }>; committed: boolean; pending: boolean } | null
  unboundGateText?: string | null
  /** alpha.44: the final answer card opened by the streamed business lead */
  liveFinal?: { open: boolean; committed: boolean } | null
  /** alpha.45 (doc 88): the decision card opened by the streamed gate text; the engine's menu completes it */
  liveGate?: { open: boolean; committed: boolean } | null
  /** doc 107 (doc 105 §5 #2): the block behind this card came from the engine view because the model never forwarded its
   *  reference; the card says so */
  fallback?: boolean
}>()

const TYPE_LABEL: Record<string, string> = {
  plan: '计划', node: '节点', gate: '决定', evidence: '证据', sub: '子节点', subplan: '子计划', ended: '运行结束', final: '终答',
}

const typeLabel = computed(() => (props.block.kind === 'engine' && props.block.type === 'node' ? '引擎节点' : TYPE_LABEL[props.block.type] ?? props.block.type))
const status = computed(() => props.block.type === 'gate' ? (props.gateState ?? 'WAITING_USER') : props.block.status)
/** the v6 Node State text: "<glyph> STATUS" when the block carries a glyph */
const stateText = computed(() => (props.block.glyph && status.value ? `${props.block.glyph} ${status.value}` : status.value))
const classes = computed(() => [`kind-${props.block.type}`, statusClass(status.value), props.block.kind === 'engine' ? 'engine-kind' : '', props.block.type === 'evidence' ? 'eb-footnote' : ''])
/** doc 61 option 1: the evidence appendix folds into one provenance line — nodes, engine-hashed outputs, artifacts, sources,
 *  governance match, anomalies, ledger — with the full appendix behind a click; the engine view keeps the whole text */
// engine alpha.84 (doc 176): "10 nodes (6 main · 0 sub · 4 engine) · 8/8 unique process outputs engine-hashed · ..."; earlier engines wrote neither part
const EVIDENCE_HEAD_RE = /^(\d+) nodes(?: \((\d+) main · (\d+) sub · (\d+) engine\))? · (\d+)\/(\d+) (?:unique )?process outputs engine-hashed · (\d+) artifacts · (\d+) sources · ledger (\d+) events sha ([0-9a-f]+)/
/** the appendix rows, compacted for reading: file names (full path in the tooltip), 8-char hashes, KB sizes */
const EV_TITLES: Record<string, string> = { 'Process outputs': 'evProcess', Artifacts: 'evArtifacts', Sources: 'evSources', Governance: 'evGovernance', Anomalies: 'evAnomalies' }
function evBasename(path: string): string {
  const parts = path.split(/[\\/]/)
  return parts[parts.length - 1] || path
}
function evShortSha(text: string): string {
  return text.replace(/\bsha ([0-9a-f]{16})\b/g, (_m, h: string) => `sha ${h.slice(0, 8)}`)
}
function evSize(text: string): string {
  return text.replace(/\b(\d+) B\b/g, (_m, n: string) => (Number(n) >= 1024 ? `${(Number(n) / 1024).toFixed(1)} KB` : `${n} B`))
}
function evidenceRow(section: string, item: string): { text: string; title: string } {
  if (section === 'Artifacts') {
    const parts = item.split(' · ')
    return { text: evShortSha([evBasename(parts[0] ?? ''), ...parts.slice(1)].join(' · ')), title: item }
  }
  if (section === 'Process outputs') {
    const parts = item.split(' · ')
    if (parts.length >= 3) parts[2] = evBasename(parts[2] ?? '')
    return { text: evSize(evShortSha(parts.join(' · '))), title: item }
  }
  return { text: evShortSha(item), title: item }
}
const evidenceSections = computed(() => (props.block.evidence?.sections ?? []).map(s => ({
  title: EV_TITLES[s.title] ? t(EV_TITLES[s.title] as Parameters<typeof t>[0]) : s.title,
  rows: s.items.map(item => evidenceRow(s.title, item)),
})))
const evidenceFootnote = computed(() => {
  const ev = props.block.evidence
  if (!ev) return ''
  const parts: string[] = []
  const m = EVIDENCE_HEAD_RE.exec(ev.summary)
  if (m) {
    // the three tracks never share a count: name each one when the engine gives them
    parts.push(m[2] !== undefined ? `${t('trackMain')} ${m[2]} · ${t('trackSub')} ${m[3]} · ${t('trackEngine')} ${m[4]}` : `${m[1]} ${t('evNodes')}`)
    parts.push(`${m[5]}/${m[6]} ${t('evHashed')}`, `${m[7]} ${t('evArtifacts')}`)
    if (Number(m[8]) > 0) parts.push(`${m[8]} ${t('evSources')}`)
  } else if (ev.summary) {
    parts.push(ev.summary)
  }
  const gov = ev.sections.find(s => s.title === 'Governance')?.items[0] ?? ''
  if (gov) parts.push(`${t('evGovernance')} ${/MISMATCH/.test(gov) ? 'MISMATCH' : /MATCH/.test(gov) ? 'MATCH' : gov}`)
  const anomalies = ev.sections.find(s => s.title === 'Anomalies')?.items[0] ?? ''
  if (anomalies && anomalies !== '—') parts.push(`${t('evAnomalies')} ${anomalies}`)
  if (m) parts.push(`${t('evLedger')} ${(m[10] ?? '').slice(0, 8)}`)
  return parts.join(' · ')
})
const heading = computed(() => {
  const b = props.block
  if (b.type === 'gate') return b.title
  if (b.type === 'evidence') return '证据附录 / Evidence'
  if (b.type === 'final') return `🤖${t('finalAnswer')}`   // user 2026-09-12: the 🤖 sits in the title, the body is rendered as written
  if (b.kind === 'engine' && b.type === 'node') return `[engine] ${b.node ?? b.title}`
  // doc 97 F3: an engine PLAN served before the catalog exists counts only the nodes known so far ([1/1] Router.match,
  // [2/2] Router.cache-setup); show the total as `·` until the program's nodes are known
  // (earlier engines only - alpha.84 writes "[engine]" on an engine PLAN and the label is shown as written)
  const legacyEnginePlan = b.position && b.type === 'plan' && b.kind === 'engine' && b.position.n === b.position.total
  const label = legacyEnginePlan && b.position ? `${b.position.n}/·` : b.positionLabel ?? (b.position ? `${b.position.n}/${b.position.total}` : null)
  return `${label ? `[${label}] ` : ''}${b.node ?? b.title}`
})

function md(text: string): string {
  return renderAgentMarkdown(fenceDiagramLines(text))
}

const executionReport = computed(() => props.block.node === 'Engine.execute-report'
  ? executionReportParts(props.block.report || '') : { text: props.block.report || '', refs: [] })
const reportHtml = computed(() => (props.block.report ? markNoteParagraphs(md(executionReport.value.text)) : ''))
const finalHtml = computed(() => (props.block.report ? markNoteParagraphs(md(props.block.report)) : ''))
/** doc 97 F1: the lead stays open; each referenced report (`### <node> · <visit>`) is a labelled, collapsed part */
const finalSplit = computed(() => splitFinalParts(props.block.report || ''))
const missingFinalSynthesis = computed(() => finalSplit.value.parts.length > 0 && !finalSplit.value.lead.trim())
const finalLeadHtml = computed(() => (finalSplit.value.parts.length ? (finalSplit.value.lead ? markNoteParagraphs(md(finalSplit.value.lead)) : '') : finalHtml.value))
const finalParts = computed(() => finalSplit.value.parts.map(p => {
  const split = p.node === 'Engine.execute-report' ? executionReportParts(p.text) : { text: p.text, refs: [] }
  return { ...p, refs: split.refs, html: markNoteParagraphs(md(split.text)) }
}))
/** doc 97 F2: a PLAN served again after the gate answer keeps its title line and folds the rest */
const planResumed = computed(() => props.block.type === 'plan' && props.block.plan.resume === 'same_occurrence')
const requestHtml = computed(() => (props.block.request ? md(props.block.request) : ''))
const explainHtml = computed(() => (props.block.explain ? markNoteParagraphs(md(props.block.explain)) : ''))   // doc 118: same chain as the Report
const messagesHtml = computed(() => props.block.messages.map(md))
/** alpha.44 (doc 84, user 「所有内容改为真流式」): every node card is one streaming card. The texts the model streams
 *  (User Message / Report / Explain) show as they arrive; the engine's facts (audit, artifacts, anomalies, next) follow at
 *  the tail once the commit lands; nothing folds (doc 74 W2's execution-report fold is gone, Router.report included). */
const liveOpen = computed(() => !!props.live && !props.live.committed)
function liveText(field: string): string | null {
  const s = [...(props.live?.sections ?? [])].reverse().find(x => x.field === field && !x.superseded)
  return s ? s.text : null
}
function liveFieldOpen(field: string): boolean {
  return !!props.live?.sections.some(x => x.field === field && !x.superseded && x.open)
}
/** a streamed text the committed block does not carry verbatim (rewritten after a rejected commit, or edited at commit) */
function streamedDiffers(field: string, committed: string): boolean {
  const streamed = liveText(field)
  if (!props.live?.committed || !streamed) return false
  const norm = (s: string) => s.replace(/\s+/g, '')
  const a = norm(streamed), b = norm(committed)
  return a.length > 0 && !b.includes(a) && !a.includes(b)
}
const shownMessages = computed(() => (liveOpen.value ? (liveText('message') ? [md(liveText('message')!)] : []) : messagesHtml.value))
const shownReport = computed(() => (liveOpen.value ? (liveText('report') ? markNoteParagraphs(md(liveText('report')!)) : '') : reportHtml.value))
const shownExplain = computed(() => (liveOpen.value ? (liveText('explain') ? markNoteParagraphs(md(liveText('explain')!)) : '') : explainHtml.value))
const draftMessage = computed(() => (streamedDiffers('message', props.block.messages.join('\n\n')) ? md(liveText('message')!) : ''))
const draftReport = computed(() => (streamedDiffers('report', props.block.report) ? md(liveText('report')!) : ''))
const draftExplain = computed(() => (streamedDiffers('explain', props.block.explain) ? markNoteParagraphs(md(liveText('explain')!)) : ''))
/** the head shows a state only when it is not the plain success (user 2026-09-14: COMMITTED 可以不写) */
const headState = computed(() => (status.value && status.value !== 'COMMITTED' ? stateText.value : null))
const questionHtml = computed(() => (props.block.gate ? md(props.block.gate.question) : ''))
/** doc 108 (user 「怎么让 ai 写 report 的，写出 report 类似效果就可以了」): the gate text is rendered exactly like a Report - the same
 *  Markdown as the node cards, so what the model writes (bold, a table of options, lists) shows as written */
const gateTextHtml = computed(() => (props.block.gate ? md(gateTextMarkdown(props.block.gate.text)) : ''))
/** the node's signed ⚓ Axiom line, rendered like the PLAN card's closing line (user 2026-09-11: node info 对齐 node plan) */
const nodeAxiom = computed(() => props.block.governance.find(l => isAxiomLine(l)) ?? null)
/** legacy (pre-alpha.27) governance lines other than Next (the → footer) and the Axiom line (the closing line) */
const governance = computed(() => props.block.governance.filter(l => !l.startsWith('Next:') && !isAxiomLine(l)))
/** run-ended: "rejection (by human) at 2026-…" → kind / by / time */
const endedHead = computed(() => {
  if (props.block.type !== 'ended') return null
  const m = /^(.*?) \(by (.*?)\) at (\S+)$/.exec(props.block.title)
  return m ? { kind: m[1] ?? '', by: m[2] ?? '', at: m[3] ?? '' } : { kind: props.block.title, by: '', at: '' }
})
const ENDED_KIND: Record<string, string> = { rejection: '人类拒绝', human_termination: '人类终止', fatal: '致命错误', assertion: '断言失败', timeout: '超时', degraded: '降级结束', success: '完成' }
/** the option the user's reply selected, when the reply is an option number */
const chosenOption = computed(() => props.block.gate?.options.find(o => String(o.index) === props.block.userResponse) ?? null)

function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}
/** the signed Axiom line with HSAW.dev as a link (doc 52 §5): escaped text, one anchor, nothing else */
function linkHsaw(text: string): string {
  // user 2026-09-14 「底部 Align Axiom 分层渲染」: disclosure chip · Axiom line · HSAW.dev pill, the line's text unchanged
  const anchor = text.indexOf('⚓')
  if (anchor > 0) {
    const disclosure = text.slice(0, anchor).trimEnd()
    const gap = text.slice(disclosure.length, anchor)
    const rest = text.slice(anchor)
    const hsaw = rest.lastIndexOf('HSAW.dev')
    const axiomEnd = hsaw >= 0 ? rest.slice(0, hsaw).replace(/[\s·]+$/, '').length : rest.length
    const axiom = rest.slice(0, axiomEnd)
    const sep = hsaw >= 0 ? rest.slice(axiomEnd, hsaw) : rest.slice(axiomEnd)
    return `<span class="eb-foot-disclosure">${escapeHtml(disclosure)}</span>${escapeHtml(gap)}<span class="eb-foot-axiom">${escapeHtml(axiom)}</span>`
      + `${escapeHtml(sep)}${hsaw >= 0 ? '<a class="eb-hsaw" href="https://hsaw.dev" target="_blank" rel="noopener noreferrer">HSAW.dev</a>' : ''}`
  }
  return escapeHtml(text).replace('HSAW.dev', '<a class="eb-hsaw" href="https://hsaw.dev" target="_blank" rel="noopener noreferrer">HSAW.dev</a>')
}
const footerHtml = computed(() => (props.block.footer ? linkHsaw(props.block.footer) : ''))
const planAxiomHtml = computed(() => (props.block.plan.axiom ? linkHsaw(props.block.plan.axiom) : ''))
const nodeAxiomHtml = computed(() => (nodeAxiom.value ? linkHsaw(nodeAxiom.value) : ''))

function shortSha(sha: string): string {
  return sha.slice(0, 8)
}

function localTime(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function elapsed(ms: number | null): string {
  if (ms === null) return '—'
  if (ms < 1000) return `${ms} ms`
  const s = Math.round(ms / 1000)
  return s < 120 ? `${s} s` : `${Math.round(s / 60)} min`
}
</script>

<template>
  <article class="eb" :class="classes" :data-type="block.type" :data-status="status ?? ''" :data-format="block.format">
    <!-- chat ↔ engine cross-check mark (doc 51): the engine's file is the authority, this card is the model's copy -->
    <span
      v-if="verified && verified.state !== 'match'"
      class="eb-verified"
      :class="verified.state"
      data-testid="eb-verified"
      :title="`模型转发的文本与引擎原文不一致，以引擎视图为准 · ${verified.file}`"
    >△ 与引擎原文不一致</span>
    <!-- SUB PLAN: one line -->
    <div v-if="block.type === 'subplan'" class="eb-line">
      <span class="eb-badge">{{ typeLabel }}</span>
      <span class="eb-title">{{ heading }}</span>
      <!-- alpha.67 (04 series doc 144): who executes the sub node - `main agent (inline)` or `sub-agent ticket <id>` -->
      <span v-if="block.executor" class="eb-state" data-testid="eb-subplan-executor">{{ block.executor }}</span>
      <span v-if="block.plan.action" class="eb-muted">· {{ block.plan.action }}</span>
      <span v-if="fallback" class="eb-fallback" data-testid="eb-fallback" :title="t('fromEngineViewTitle')">{{ t('fromEngineView') }}</span>
    </div>

    <!-- PLAN: the nine-line v6 block, every line visible (04 series doc 47 item 4); the fixed contract lines fold -->
    <div v-else-if="block.type === 'plan'" class="eb-plan">
      <header class="eb-head">
        <span class="eb-badge">{{ typeLabel }}</span>
        <span class="eb-title">{{ heading }}</span>
        <span v-if="block.plan.resume" class="eb-state">resume {{ block.plan.resume }}</span>
        <span v-if="fallback" class="eb-fallback" data-testid="eb-fallback" :title="t('fromEngineViewTitle')">{{ t('fromEngineView') }}</span>
      </header>
      <!-- doc 97 F2: after a gate answer the same PLAN is served again; keep the title line, fold the rest -->
      <component :is="planResumed ? 'details' : 'div'" class="eb-plan-body" :data-testid="planResumed ? 'eb-plan-resumed' : 'eb-plan-body'">
      <summary v-if="planResumed" class="eb-label eb-plan-resumed-summary">{{ t('resumedAfterGate') }} · {{ t('showPlan') }}</summary>
      <!-- one meta line (user 2026-09-11: four rows → one, no language row; the anchor lines stay in the block text) -->
      <div class="eb-meta eb-plan-meta" data-testid="eb-plan-grid">
        <span>kind {{ block.kind ?? '—' }}</span>
        <span> · execute_mode {{ block.plan.mode ?? '—' }}</span>
        <span> · visit {{ block.visit ?? '—' }}</span>
        <span v-if="block.executor"> · executor {{ block.executor }}</span>
      </div>
      <div v-if="block.plan.action" class="eb-action eb-plan-action" data-testid="eb-plan-action">
        <span class="eb-label">planned_action</span>
        <div class="eb-plan-action-text">{{ block.plan.action }}</div>
      </div>
      <!-- alpha.27 R2: the contract lines are gone; the PLAN closes with the signed Axiom line only -->
      <div v-if="planAxiomHtml" class="eb-footer" data-testid="eb-plan-axiom" v-html="planAxiomHtml"></div>
      <details v-else-if="block.plan.must || block.plan.workflow || block.plan.rule" class="eb-plan-contract" data-testid="eb-plan-contract">
        <summary class="eb-label">执行契约</summary>
        <ul class="eb-list">
          <li v-if="block.plan.must">{{ block.plan.must }}</li>
          <li v-if="block.plan.workflow">node_workflow: {{ block.plan.workflow }}</li>
          <li v-if="block.plan.rule">RULE: {{ block.plan.rule }}</li>
          <li>Align Axiom 0: Human Sovereignty and Wellbeing</li>
        </ul>
      </details>
      </component>
    </div>

    <!-- GATE (doc 107, user 「前端不需要特殊排版，直接输出内容，去按钮，去等待引擎菜单尾巴」): the gate text as written - question,
         explanation, advice, the numbered options with their sentences, the closing line - no buttons, no waiting tail;
         the human answers in the reply box -->
    <template v-else-if="block.type === 'gate' && block.gate">
      <header class="eb-head">
        <span v-if="block.robot" class="eb-robot eb-robot-inline" aria-hidden="true">🤖</span>
        <span class="eb-badge">{{ typeLabel }}</span>
        <span class="eb-title">{{ heading }}</span>
        <span class="eb-state">{{ status }}</span>
        <span v-if="liveGate && !liveGate.committed" class="eb-state eb-live-state" data-testid="eb-live-state">{{ t('liveWriting') }}<span v-if="liveGate.open" class="msg-thinking-dots" aria-hidden="true"></span></span>
        <span v-if="fallback" class="eb-fallback" data-testid="eb-fallback" :title="t('fromEngineViewTitle')">{{ t('fromEngineView') }}</span>
      </header>
      <div class="eb-meta">
        <span v-if="block.gate.questionId">question {{ block.gate.questionId }}</span>
        <span v-if="block.node"> · node {{ block.node }}</span>
        <span v-if="block.gate.source"> · source {{ block.gate.source }}</span>
        <span v-if="block.gate.programPrompt"> · {{ block.gate.programPrompt }}</span>
      </div>
      <div class="eb-body markdown-body eb-gate-text" data-testid="eb-gate-text" v-html="gateTextHtml"></div>
      <details v-if="unboundGateText" class="eb-plan-contract" data-testid="eb-unbound-gate">
        <summary class="eb-label">原始菜单草稿（与当前门不一致，不用于答复）</summary>
        <div class="markdown-body" v-html="renderAgentMarkdown(unboundGateText)"></div>
      </details>
      <div v-if="block.footer" class="eb-footer" data-testid="eb-footer" v-html="footerHtml"></div>
    </template>

    <!-- EVIDENCE: a one-line provenance footnote under the final answer (doc 61 option 1); the appendix opens on click -->
    <template v-else-if="block.type === 'evidence' && block.evidence">
      <details class="eb-evidence-footnote" data-testid="eb-evidence-footnote">
        <summary class="eb-evidence-summary" :title="block.evidence.summary">🧾 {{ t('evidence') }} · {{ evidenceFootnote }}</summary>
        <div class="eb-evidence" data-testid="eb-evidence-sections">
          <section v-for="section in evidenceSections" :key="section.title" class="ev-section">
            <div class="ev-title">{{ section.title }}<span v-if="section.rows.length === 0" class="ev-none"> —</span></div>
            <ul v-if="section.rows.length" class="ev-rows">
              <li v-for="(row, i) in section.rows" :key="i" :title="row.title"><code>{{ row.text }}</code></li>
            </ul>
          </section>
        </div>
        <div v-if="block.evidence.disclosure" class="eb-disclosure">{{ block.evidence.disclosure }}</div>
      </details>
    </template>

    <!-- FINAL answer: human_output_v5 (🤖 body, closing guard, ⚠️ … ⚓ … footer) or the legacy plain text -->
    <template v-else-if="block.type === 'final'">
      <header class="eb-head">
        <span class="eb-badge">{{ typeLabel }}</span>
        <span class="eb-title">{{ heading }}</span>
        <span v-if="liveFinal && !liveFinal.committed" class="eb-state eb-live-state" data-testid="eb-live-state">{{ t('liveWriting') }}<span v-if="liveFinal.open" class="msg-thinking-dots" aria-hidden="true"></span></span>
        <span v-if="fallback" class="eb-fallback" data-testid="eb-fallback" :title="t('fromEngineViewTitle')">{{ t('fromEngineView') }}</span>
      </header>
      <!-- the 🤖 is in the card title (🤖最终答案); the body is the answer as written -->
      <div class="eb-final">
        <div class="eb-body markdown-body" data-testid="eb-final-body" v-html="finalLeadHtml"></div>
      </div>
      <!-- doc 97 F1: the referenced reports were already shown in their node cards; here each is a labelled, collapsed part -->
      <p v-if="missingFinalSynthesis" class="eb-note" data-testid="eb-final-missing-synthesis">{{ t('missingFinalSynthesis') }}</p>
      <details v-for="(part, i) in finalParts" :key="i" :open="missingFinalSynthesis" class="eb-ref-part" data-testid="eb-ref-part">
        <summary class="eb-label">{{ t('quotedFrom') }} {{ part.node }} · visit {{ part.visit }} · {{ formatChars(part.text.length) }} {{ t('chars') }}</summary>
        <div class="markdown-body eb-ref-part-body" v-html="part.html"></div>
        <ExecutionReportRef v-for="r in part.refs" :key="r.sha" :reference="r" />
      </details>
      <div v-if="block.footer" class="eb-footer" data-testid="eb-footer" v-html="footerHtml"></div>
    </template>

    <!-- SUB receipt -->
    <template v-else-if="block.type === 'sub' && block.sub">
      <details class="eb-sub" open>
        <summary class="eb-line">
          <span class="eb-badge">{{ typeLabel }}</span>
          <span v-if="block.sub.order !== null" class="eb-muted">#{{ block.sub.order }}</span>
          <span class="eb-title">{{ heading }}</span>
          <span class="eb-state">{{ block.sub.status }}</span>
          <span class="eb-muted"> · tc {{ block.sub.toolCalls ?? '—' }} · sha {{ block.sub.sha ?? '—' }}<template v-if="block.sub.via"> · via {{ block.sub.via }}</template></span>
          <span v-if="fallback" class="eb-fallback" data-testid="eb-fallback" :title="t('fromEngineViewTitle')">{{ t('fromEngineView') }}</span>
        </summary>
        <!-- alpha.94 (doc 220): the sub node's User Message, when its receipt carries one; the Report keeps its place below -->
        <section v-if="messagesHtml.length" class="eb-section" data-testid="eb-messages">
          <div class="eb-label eb-section-label">User Message</div>
          <div v-for="(html, i) in messagesHtml" :key="i" class="eb-body markdown-body" v-html="html"></div>
        </section>
        <div v-if="messagesHtml.length" class="eb-label eb-section-label">Report</div>
        <div class="eb-body markdown-body" v-html="reportHtml"></div>
        <ExecutionReportRef v-for="r in executionReport.refs" :key="r.sha" :reference="r" />
        <div v-if="block.next" class="eb-next">→ {{ block.next }}</div>
      </details>
    </template>

    <!-- NODE / ENGINE NODE / RUN ENDED -->
    <template v-else>
      <header class="eb-head">
        <span v-if="block.robot" class="eb-robot eb-robot-inline" aria-hidden="true">🤖</span>
        <span class="eb-badge">{{ typeLabel }}</span>
        <span class="eb-title">{{ heading }}</span>
        <span v-if="headState" class="eb-state" data-testid="eb-state">{{ headState }}</span>
        <span v-if="liveOpen" class="eb-state eb-live-state" data-testid="eb-live-state">{{ t('liveWriting') }}<span v-if="live && live.sections.some(s => s.open)" class="msg-thinking-dots" aria-hidden="true"></span></span>
        <span v-if="fallback" class="eb-fallback" data-testid="eb-fallback" :title="t('fromEngineViewTitle')">{{ t('fromEngineView') }}</span>
        <span v-if="block.executor" class="eb-muted">· {{ block.executor }}</span>
        <span v-if="block.kind && block.kind !== 'engine'" class="eb-muted">· {{ block.kind }}<template v-if="block.visit"> · visit {{ block.visit }}</template></span>
      </header>
      <div v-if="block.moduleLine" class="eb-meta">{{ block.moduleLine }}</div>
      <!-- run-ended (alpha.25): the termination reason, the user's answer and the rejected gate's question + options -->
      <div v-if="endedHead" class="eb-meta" data-testid="eb-ended-head">
        {{ ENDED_KIND[endedHead.kind] ?? endedHead.kind }}<template v-if="endedHead.by"> · by {{ endedHead.by }}</template><template v-if="endedHead.at"> · {{ localTime(endedHead.at) }}</template>
      </div>
      <div v-if="block.type === 'ended' && (block.reason || block.userResponse)" class="eb-meta" data-testid="eb-ended-meta">
        reason {{ block.reason ?? '—' }}<template v-if="block.userResponse"> · user response {{ block.userResponse }}<template v-if="chosenOption"> → {{ chosenOption.label }} [{{ chosenOption.intent }}]</template></template>
      </div>
      <section v-if="block.type === 'ended' && block.gate" class="eb-section" data-testid="eb-question">
        <div class="eb-label eb-section-label">Question</div>
        <div class="eb-body markdown-body" v-html="questionHtml"></div>
        <ol class="eb-list eb-options-static">
          <li v-for="opt in block.gate.options" :key="opt.index" :class="{ chosen: block.userResponse === String(opt.index) }">
            {{ opt.label }} <span class="eb-option-intent">[{{ opt.intent }}]</span>
            <div v-if="opt.note" class="eb-option-note">{{ opt.note }}</div>
          </li>
        </ol>
      </section>
      <section v-if="shownMessages.length" class="eb-section" data-testid="eb-messages">
        <div class="eb-label eb-section-label">User Message<span v-if="liveOpen && liveFieldOpen('message')" class="msg-thinking-dots" aria-hidden="true"></span></div>
        <div v-for="(html, i) in shownMessages" :key="i" class="eb-body markdown-body" v-html="html"></div>
        <details v-if="draftMessage" class="eb-streamed-draft" data-testid="eb-draft-message"><summary>✎ {{ t('draftDiffers') }}</summary><div class="eb-body markdown-body" v-html="draftMessage"></div></details>
      </section>
      <div data-testid="eb-report-wrap">
        <section v-if="shownReport || (requestHtml && !liveOpen)" class="eb-section" data-testid="eb-report">
          <div class="eb-label eb-section-label">Report<span v-if="liveOpen && liveFieldOpen('report')" class="msg-thinking-dots" aria-hidden="true"></span></div>
          <blockquote v-if="requestHtml && !liveOpen" class="eb-request markdown-body" data-testid="eb-request" v-html="requestHtml"></blockquote>
          <div v-if="shownReport" class="eb-body markdown-body" v-html="shownReport"></div>
          <ExecutionReportRef v-if="!liveOpen" v-for="r in executionReport.refs" :key="r.sha" :reference="r" />
          <details v-if="draftReport" class="eb-streamed-draft" data-testid="eb-draft-report"><summary>✎ {{ t('draftDiffers') }}</summary><div class="eb-body markdown-body" v-html="draftReport"></div></details>
        </section>
        <!-- doc 118 (user 「explain 的渲染效果和 report 不一样，对齐 report」): the Explain body renders exactly like the Report body -->
        <section v-if="shownExplain" class="eb-section" data-testid="eb-explain">
          <div class="eb-label eb-section-label">Explain<span v-if="liveOpen && liveFieldOpen('explain')" class="msg-thinking-dots" aria-hidden="true"></span></div>
          <div class="eb-body markdown-body" v-html="shownExplain"></div>
          <details v-if="draftExplain" class="eb-streamed-draft" data-testid="eb-draft-explain"><summary>✎ {{ t('draftDiffers') }}</summary><div class="eb-body markdown-body" v-html="draftExplain"></div></details>
        </section>
      </div>
      <!-- alpha.44: the engine's facts arrive with the commit and sit at the tail (user: 结果放到最后) -->
      <div v-if="liveOpen" class="eb-live-tail" data-testid="eb-live-tail">⏳ {{ live && live.pending ? t('blockLoading') : t('awaitingCommit') }}…</div>
      <div v-if="block.audit" class="eb-meta" data-testid="eb-audit">
        <template v-if="block.audit.completeness">completeness {{ block.audit.completeness }} · </template>
        sha {{ block.audit.sha ?? '—' }} · {{ block.audit.committedAt ? localTime(block.audit.committedAt) : '—' }} · {{ elapsed(block.audit.elapsedMs) }} · tool calls {{ block.audit.toolCalls ?? '—' }}<template v-if="block.audit.processVerified !== null"> ({{ block.audit.processVerified }} engine-hashed)</template>
        <template v-if="block.audit.gateId"> · gate {{ block.audit.gateId }}</template>
        <template v-if="block.format === 'legacy' && block.executor"> · {{ block.executor }}</template>
      </div>
      <section v-if="block.artifacts.length" class="eb-section">
        <div class="eb-label">Artifacts</div>
        <ul class="eb-list"><li v-for="(a, i) in block.artifacts" :key="i"><code>{{ a }}</code></li></ul>
      </section>
      <section v-if="block.anomalies.length" class="eb-section eb-anomalies">
        <div class="eb-label">Anomalies</div>
        <ul class="eb-list"><li v-for="(a, i) in block.anomalies" :key="i">{{ a }}</li></ul>
      </section>
      <div v-if="block.next" class="eb-next">→ {{ block.next }}</div>
      <details v-if="governance.length" class="eb-governance" data-testid="eb-governance">
        <summary class="eb-label">Axiom Governance</summary>
        <ul class="eb-list"><li v-for="(g, i) in governance" :key="i">{{ g }}</li></ul>
      </details>
      <!-- the signed ⚓ Axiom line closes the node card exactly like the PLAN card -->
      <div v-if="nodeAxiomHtml" class="eb-footer" data-testid="eb-node-axiom" v-html="nodeAxiomHtml"></div>
      <div v-if="block.footer" class="eb-footer" data-testid="eb-footer" v-html="footerHtml"></div>
    </template>

    <footer v-if="source" class="eb-source">
      来源 {{ source.file }} · sha {{ shortSha(source.sha256) }} · {{ localTime(source.mtime) }}<span v-if="source.truncated"> · 已截断</span>
    </footer>
  </article>
</template>

<style scoped>
.eb {
  position: relative;
  border-left: 3px solid var(--border, #666);
  border-radius: var(--radius-sm, 4px);
  background: var(--bg-secondary, rgba(127, 127, 127, 0.06));
  padding: 6px 10px;
  margin: 6px 0;
  font-size: 1em;
  max-width: 100%;
  overflow-x: auto;
}
.eb-verified { position: absolute; top: 4px; right: 8px; font-size: 0.78em; border-radius: 999px; padding: 0 6px; }
.eb-verified.match { color: var(--success, #2e8b57); }
.eb-verified.mismatch { color: var(--warning, #d9a400); border: 1px solid var(--warning, #d9a400); }
.eb.kind-subplan { opacity: 0.85; padding: 3px 10px; }
.eb.kind-plan { opacity: 0.92; }
.eb-plan-meta { margin: 2px 0 0; font-family: var(--mono, ui-monospace, monospace); word-break: break-all; }
.eb-plan-action { margin-top: 6px; }
.eb-plan-action-text { color: inherit; font-size: 1em; white-space: pre-wrap; }
.eb-plan-contract { margin-top: 4px; color: var(--text-muted, #999); font-size: 0.86em; }
.eb-plan-contract summary { cursor: pointer; display: inline; }
/* doc 108: the gate text reads like a Report body */
.eb-gate-text { font-size: 1em; line-height: 1.6; margin-top: 4px; }
.eb-options-static li.chosen { font-weight: 600; }
.eb-option-note { color: var(--text-muted, #999); font-size: 0.92em; white-space: pre-wrap; }
/* doc 107 (doc 105 §5 #2): a card whose block the chat took from the engine view because the model never forwarded it */
.eb-fallback { font-size: 0.78em; color: var(--warning, #d9a400); border: 1px dashed var(--warning, #d9a400); border-radius: 999px; padding: 0 6px; white-space: nowrap; }
.eb.kind-sub { margin-left: 16px; border-left-style: dashed; }
.eb.engine-kind { border-left-style: double; opacity: 0.9; }
/* doc 108 (user 「背景框架也不好看了」): the decision card wears the node / Report card's frame - dashed accent edge, --bg-card,
   the same title band (rules below with .kind-plan / .kind-node); once answered the edge turns green, cancelled amber */
.eb.kind-gate.status-answered { border-left-color: var(--success, #2e8b57); }
.eb.kind-gate.status-cancelled, .eb.kind-gate.status-terminated { border-left-color: var(--warning, #d9a400); }
.eb.kind-evidence { border-left-color: var(--success, #2e8b57); }
.eb.kind-final { border-left-color: var(--success, #2e8b57); background: var(--bg-card, rgba(46, 139, 87, 0.06)); }
.eb.kind-ended { border-left-color: var(--error, #d33); }
.eb.status-committed { border-left-color: var(--success, #2e8b57); }
.eb.status-degraded { border-left-color: var(--warning, #d9a400); }
.eb.status-failed { border-left-color: var(--error, #d33); }
.eb.status-waiting_user { border-left-color: var(--accent, #4a90e2); }
.eb-head, .eb-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; }
.eb-badge {
  font-size: 0.8em; padding: 1px 6px; border-radius: 999px; border: 1px solid var(--border, #666);
  color: var(--text-muted, #999); text-transform: uppercase; letter-spacing: 0.04em;
}
.eb-title { font-weight: 600; }
.eb-state { font-family: var(--mono, ui-monospace, monospace); font-size: 0.88em; color: var(--text-muted, #999); }
.eb.status-committed .eb-state { color: var(--success, #2e8b57); }
.eb.status-degraded .eb-state { color: var(--warning, #d9a400); }
.eb.status-failed .eb-state { color: var(--error, #d33); }
.eb.status-waiting_user .eb-state { color: var(--accent, #4a90e2); }
.eb-muted { color: var(--text-muted, #999); font-size: 0.92em; }
.eb-meta { color: var(--text-muted, #999); font-family: var(--mono, ui-monospace, monospace); font-size: 0.86em; margin: 2px 0 4px; word-break: break-all; }
.eb-action { color: var(--text-muted, #999); font-size: 0.95em; margin-top: 2px; }
.eb-section { margin-top: 6px; }
.eb-label { font-size: 0.8em; font-weight: 600; color: var(--text-muted, #999); text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 2px; }
/* doc 133 (user 「要明显显示指示词」): the Question / User Message / Report / Explain labels are visible chips, not faint captions (alpha.93: was Node Message) */
.eb-section-label { display: inline-block; font-size: 0.9em; font-weight: 700; letter-spacing: 0.08em; color: var(--accent, #1976d2); background: var(--accent-bg, rgba(25, 118, 210, 0.08)); border-left: 3px solid var(--accent, #1976d2); padding: 2px 10px 2px 8px; border-radius: 0 6px 6px 0; margin-bottom: 6px; }
.eb-body { white-space: normal; }
.eb-request { margin: 0 0 6px; padding: 2px 10px; border-left: 2px solid var(--border, #666); color: var(--text-muted, #999); font-size: 0.95em; }
.eb-list { margin: 0; padding-left: 18px; }
.eb-list code { font-family: var(--mono, ui-monospace, monospace); font-size: 0.92em; word-break: break-all; }
.eb-anomalies { color: var(--warning, #d9a400); }
.eb-next { color: var(--text-muted, #999); font-size: 0.92em; margin-top: 4px; }
.eb-governance { margin-top: 4px; color: var(--text-muted, #999); font-size: 0.88em; }
.eb-governance summary { cursor: pointer; display: inline; }
.eb-final { display: flex; gap: 8px; align-items: flex-start; }
.eb-ref-part { margin-top: 6px; border-top: 1px dashed var(--border, #666); padding-top: 4px; }
.eb-ref-part > summary { cursor: pointer; color: var(--text-muted, #999); font-size: 0.88em; }
.eb-ref-part-body { margin-top: 6px; }
.eb-plan-resumed > summary { cursor: pointer; color: var(--text-muted, #999); font-size: 0.86em; margin-top: 2px; }
.eb-robot { font-size: 1.3em; line-height: 1.2; flex: 0 0 auto; }
.eb-robot-inline { font-size: 1.1em; }
.eb-final .eb-body { flex: 1 1 auto; min-width: 0; }
.eb-footer { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 8px; color: var(--text-muted, #999); font-size: 0.88em; margin-top: 8px; padding-top: 5px; border-top: 1px dotted var(--border, #666); }
/* user 2026-09-14: the footer in layers - disclosure chip, Axiom line in the accent colour, HSAW.dev pill */
.eb-footer :deep(.eb-foot-disclosure) { font-size: 0.9em; padding: 0 7px; border-radius: 999px; background: color-mix(in srgb, var(--text, #333) 7%, transparent); color: var(--text-muted, #999); white-space: nowrap; }
.eb-footer :deep(.eb-foot-axiom) { color: var(--accent, #4a90e2); font-weight: 500; letter-spacing: 0.01em; }
.eb-footer :deep(a.eb-hsaw) { color: var(--accent, #4a90e2); text-decoration: none; border: 1px solid var(--accent, #4a90e2); border-radius: 999px; padding: 0 6px; font-size: 0.92em; }
.eb-footer :deep(a.eb-hsaw:hover) { text-decoration: underline; }
.eb-option-intent { font-family: var(--mono, ui-monospace, monospace); font-size: 0.86em; color: var(--text-muted, #999); }
/* the evidence footnote: a quiet one-liner hugging the final answer card; the appendix keeps its grid when opened */
.eb.eb-footnote { background: transparent; border: none; box-shadow: none; padding: 0 4px; margin-top: -4px; }
.eb-evidence-footnote { font-size: 0.9em; color: var(--text-muted, #999); }
.eb-evidence-summary { cursor: pointer; list-style: none; padding: 2px 0; }
.eb-evidence-summary::-webkit-details-marker { display: none; }
.eb-evidence-summary:hover { color: var(--accent, #4a90e2); }
.eb-evidence-footnote[open] .eb-evidence-summary { color: var(--text, #333); }
.eb-evidence-footnote { white-space: normal; }
.eb-evidence { margin: 6px 0 2px; font-size: 0.92em; color: var(--text, #333); }
.ev-section { margin: 4px 0 6px; }
.ev-title { font-weight: 600; color: var(--text-muted, #999); font-size: 0.9em; }
.ev-none { font-weight: 400; }
.ev-rows { margin: 2px 0 0; padding-left: 1.1em; }
.ev-rows li { line-height: 1.5; word-break: break-all; }
.eb-evidence code { font-family: var(--mono, ui-monospace, monospace); font-size: 0.9em; background: transparent; padding: 0; }
.eb-disclosure { color: var(--text-muted, #999); font-size: 0.88em; margin-top: 4px; }
.eb-sub summary { cursor: pointer; }
.eb-source { color: var(--text-muted, #999); font-size: 0.8em; margin-top: 4px; }
/* doc 66: PLAN and node cards look like the streamed Report card (and sit beside the final answer card): dashed accent
   edge, tinted box, quiet head line with a glyph, the Report as the main body; audit line and Explain lighter.
   The `Report` label stays visible (user 2026-09-12: 「node info 中看不到 Report 字样了，加回来」) */
/* user 2026-09-14 「底色统一改为最终答案的底色」: PLAN / node / streamed-report cards share the final answer card's --bg-card */
.eb.kind-plan, .eb.kind-node, .eb.kind-gate { border-left: 3px dashed var(--accent, #4a90e2); background: var(--bg-card, rgba(46, 139, 87, 0.06)); border-radius: 0 6px 6px 0; opacity: 1; }
.eb.kind-node.engine-kind { border-left-style: dotted; opacity: 1; }
/* doc 74 W1: a quiet, theme-aware title band - tinted with the accent, one hairline below, no highlight or shadow */
.eb.kind-plan .eb-head, .eb.kind-node .eb-head, .eb.kind-gate .eb-head {
  min-height: 32px;
  margin: -6px -10px 8px;
  padding: 6px 10px;
  border-radius: 0 6px 0 0;
  border-bottom: 1px solid color-mix(in srgb, var(--accent, #4a90e2) 35%, var(--border, #666));
  background: color-mix(in srgb, var(--accent, #4a90e2) 12%, var(--bg-card, #1f2b47));
  font-size: 0.9em;
  color: var(--text-muted, #999);
  overflow-wrap: anywhere;
}
[data-theme="light"] .eb.kind-plan .eb-head, [data-theme="light"] .eb.kind-node .eb-head, [data-theme="light"] .eb.kind-gate .eb-head {
  background: color-mix(in srgb, var(--accent, #1976d2) 7%, var(--bg-card, #eef1f5));
  border-bottom-color: color-mix(in srgb, var(--accent, #1976d2) 30%, var(--border, #dce1e8));
}
/* alpha.44 (doc 84): the live node card - writing state in the head, a quiet tail while the commit is pending, and the
   streamed draft kept under a small toggle only when the committed text differs from it */
.eb-live-state { color: var(--accent, #4a90e2); }
.eb-live-tail { color: var(--text-muted, #999); font-size: 0.88em; margin: 6px 0 2px; }
.eb-streamed-draft { font-size: 0.88em; color: var(--text-muted, #999); margin-top: 4px; }
.eb-streamed-draft > summary { cursor: pointer; }
.eb-label .msg-thinking-dots { margin-left: 4px; }
/* doc 74 W6: the final answer card header */
.eb.kind-final { border-top: 2px solid color-mix(in srgb, var(--success, #2e8b57) 55%, transparent); }
.eb.kind-final .eb-head { padding: 2px 0 6px; margin-bottom: 6px; border-bottom: 1px solid color-mix(in srgb, var(--success, #2e8b57) 30%, var(--border, #666)); }
.eb.kind-final .eb-title { font-size: 1.08em; }
/* doc 74 W7: anomalies */
.eb-anomalies .eb-list { font-size: 0.92em; }
.eb-anomalies .eb-list li::marker { content: '⚠ '; }
.eb.kind-plan .eb-head > *, .eb.kind-node .eb-head > *, .eb.kind-gate .eb-head > * { min-width: 0; max-width: 100%; }
.eb:is(.kind-plan, .kind-node) > .eb-verified { top: 9px; right: 8px; z-index: 1; }
.eb:is(.kind-plan, .kind-node):has(> .eb-verified.match) .eb-head { padding-right: 88px; }
.eb:is(.kind-plan, .kind-node):has(> .eb-verified.mismatch) .eb-head { padding-right: 180px; }
@media (max-width: 700px) {
  .eb:is(.kind-plan, .kind-node):has(> .eb-verified) .eb-head { padding: 30px 10px 8px; }
}
.eb.kind-plan .eb-badge, .eb.kind-node .eb-badge, .eb.kind-gate .eb-badge { background: transparent; border: none; padding: 0; color: inherit; font-weight: 600; letter-spacing: 0; }
.eb.kind-gate .eb-badge::before { content: '▣ '; }
.eb.kind-plan .eb-badge::before { content: '▶ '; }
.eb.kind-node .eb-badge::before { content: '📝 '; }
.eb.kind-node.engine-kind .eb-badge::before { content: '⚙ '; }
.eb.kind-plan .eb-title, .eb.kind-node .eb-title, .eb.kind-gate .eb-title { color: var(--text, #333); }
.eb.kind-gate .eb-meta { font-size: 0.8em; }
.eb.kind-node [data-testid="eb-report"] .eb-body, .eb.kind-node [data-testid="eb-explain"] .eb-body { font-size: 1em; line-height: 1.6; }   /* doc 118: Explain = Report */
.eb.kind-node .eb-request { font-size: 0.88em; border-left-style: dotted; }
.eb.kind-node .eb-meta { font-size: 0.8em; }
.eb.kind-plan .eb-plan-meta { font-size: 0.82em; color: var(--text-muted, #999); }
.eb.kind-plan .eb-plan-action .eb-label { display: none; }
.eb.kind-plan .eb-plan-action-text { line-height: 1.6; }
</style>
