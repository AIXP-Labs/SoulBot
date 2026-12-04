<script setup lang="ts">
import { computed, provide, ref, shallowReactive, toRaw, watch, nextTick, onMounted, onActivated, onDeactivated, onUnmounted } from 'vue'
import { useAgentStore } from '@/stores/agent'
import { cliDisplayName } from '@/utils/cliName'
import { endedByHuman } from '@/utils/engineStatus'
import { useSessionStore, SESSION_USER_ID } from '@/stores/session'
import { useSSE, type StopTarget } from '@/composables/useSSE'
import { useSessionStream } from '@/composables/useSessionStream'
import { NotificationTracker } from '@/utils/notificationTracker'
import { NotificationHistory, type NotificationCoverage } from '@/utils/notificationHistory'
import { useTheme } from '@/composables/useTheme'
import { createLatestRequestOwner, type RequestLease } from '@/composables/requestOwner'
import ChatMessage from '@/components/chat/ChatMessage.vue'
import ToolActivityCard from '@/components/chat/ToolActivityCard.vue'
import EngineView, { type EngineViewState } from '@/components/chat/EngineView.vue'
import SessionList from '@/components/chat/SessionList.vue'
import type {
  AgentEvent,
  InputOrigin,
  EngineBlock,
  EngineSource,
  EngineSelector,
  EngineRunView,
  RecoveryProgress,
  SessionDetail,
  SessionRun,
  SessionRunFunctionalStatus,
  SessionRunStatus,
} from '@/types'
import { getLocalStorage, setLocalStorage } from '@/utils/storage'
import { endsMidMarker, splitEngineBlocks } from '@/utils/engineBlocks'
import { appendMessageText, displayedMessageRefs, messageTail, splitMessageContent, type MessageTextPart } from '@/utils/messageContent'
import { formatDuration as formatDurationIntl, t } from '@/utils/i18n'
import { runTookSeconds, runTotalSeconds } from '@/utils/runClock'
import { mergeRefBlocks, pickEngineDrivenBlocks, refKey } from '@/utils/refBlocks'
import { bindingsByReply, ReplySourceTracker, replyStreamKey, compatibleSource, selectorFor, sourceKey, type RefIssue } from '@/utils/engineSource'
import { remainingAfterPartial } from '@/utils/streamMerge'
import { canonicalToolEvent, hasToolParts, toolMessages, type ToolMessage } from '@/utils/toolMessages'
import { toolActivityRows } from '@/utils/toolActivities'
import { inlineRefPlacement, publicationView, type EngineRefPlacement } from '@/utils/publicationEvents'
import { buildVerifyMap, verificationMapForSource, verifyBlock } from '@/utils/verifyBlocks'
import { useBundleUpdate } from '@/composables/useBundleUpdate'
import { useEngineStore } from '@/stores/engine'
import { isAbortError } from '@/composables/useApi'
import { useRunDiscovery } from '@/composables/useRunDiscovery'
import { REPORT_CONTEXT } from '@/utils/executionReport'
import type { RunSnapshotPage } from '@/utils/runSnapshot'

const { theme, toggle: toggleTheme } = useTheme()
const sidebarCollapsed = ref(getLocalStorage('soulbot:sidebarCollapsed') === 'true')
watch(sidebarCollapsed, (v) => setLocalStorage('soulbot:sidebarCollapsed', String(v)))

interface ChatMsg {
  type: 'user' | 'agent' | 'tool-call' | 'tool-response' | 'transfer' | 'error' | 'fire-trigger'
  author: string
  text: string
  toolName?: string
  toolPayload?: unknown
  textParts?: MessageTextPart[]
  streaming?: boolean
  timestamp?: number
  /** the last event of an agent message (doc 55) */
  endTimestamp?: number
  summary?: string  // Collapsed title for fire-trigger messages
  engineSource?: EngineSource | null
  referenceScope?: string
  referencePlacements?: EngineRefPlacement[]
}

const agentStore = useAgentStore()
const sessionStore = useSessionStore()
provide(REPORT_CONTEXT, computed(() => ({ app: agentStore.currentAgent, session: sessionStore.currentSessionId })))
const {
  isStreaming,
  stopPending,
  error: sseError,
  activity: streamActivity,
  lastActivityAt,
  activeRunId,
  runState,
  stopTarget,
  sendMessage,
  attachRun,
  stopRunOutcome,
  cancelTarget,
  retireObservation,
  cancel: cancelSSE,
} = useSSE()
const isRunActive = computed(() => isStreaming.value || activeRunId.value !== null)
const observationPaused = computed(() => !isStreaming.value && activeRunId.value !== null)

const streamStartedAt = ref<number | null>(null)
const streamClock = ref(Date.now())
const activeRecovery = ref<RecoveryProgress | null>(null)
const activeRecoveryAt = ref<number | null>(null)
let streamClockTimer: ReturnType<typeof setInterval> | null = null

function formatDuration(totalSeconds: number) {
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`
}

const streamStatusText = computed(() => {
  const recovery = activeRecovery.value
  const recoveryAge = activeRecoveryAt.value === null
    ? 0
    : Math.max(0, (streamClock.value - activeRecoveryAt.value) / 1000)
  if (recovery?.state === 'scheduled') {
    const remaining = Math.max(0, Math.ceil(recovery.delay_seconds - recoveryAge))
    const code = recovery.error_code ? ` (${recovery.error_code})` : ''
    return `Provider interrupted${code} · recovery ${recovery.attempt}/${recovery.max_attempts} in ${remaining}s`
  }
  if (recovery?.state === 'running') {
    return `Recovery ${recovery.attempt}/${recovery.max_attempts} in progress`
  }
  const kind = streamActivity.value?.kind
  const label = kind === 'tool'
    ? 'Executing tools'
    : kind === 'plan'
      ? 'Updating plan'
      : kind === 'reasoning'
        ? 'Reasoning'
        : 'Waiting for provider'
  const started = streamStartedAt.value
  const elapsed = started === null
    ? 0
    : Math.max(0, Math.floor((streamClock.value - started) / 1000))
  const last = lastActivityAt.value
  const idle = last === null
    ? 0
    : Math.max(0, Math.floor((streamClock.value - last) / 1000))
  // doc 58 A2: while the engine names a current node the bar reads "[3/9] Start · 执行中 · 38 s" — the phase comes from
  // the ACP activity, and a stream silent for 2 s or more means the model is writing tool arguments (doc 57 §3)
  const cur = engineState.value.current
  if (cur?.name) {
    const label = streamActivity.value?.label
    const phase = kind === 'tool' ? `${t('phaseExecuting')}${label ? ` ${label}` : ''}` : kind === 'reasoning' ? t('phaseThinking') : idle >= 2 ? t('phaseWriting') : t('phaseStreaming')
    const pos = cur.label ? `[${cur.label}] ` : ''   // doc 176: the engine's own label, as on the block header
    const since = engineState.value.currentSince
    const seconds = since === null ? elapsed : Math.max(0, Math.floor((streamClock.value - since) / 1000))
    const total = runTotalSeconds(streamClock.value, engineState.value.runState, engineState.value.timing)   // doc 176
    return `${pos}${cur.name} · ${phase} · ${formatDurationIntl(seconds)}${total === null ? '' : ` · ${t('runTotal')} ${formatDurationIntl(total)}`}`
  }
  return `${label} · ${formatDuration(elapsed)} · last activity ${formatDuration(idle)} ago`
})

watch(isStreaming, (active) => {
  if (streamClockTimer !== null) {
    clearInterval(streamClockTimer)
    streamClockTimer = null
  }
  if (!active) {
    streamStartedAt.value = null
    activeRecovery.value = null
    activeRecoveryAt.value = null
    return
  }
  streamStartedAt.value = Date.now()
  streamClock.value = Date.now()
  streamClockTimer = setInterval(() => {
    streamClock.value = Date.now()
  }, 1000)
})

const messages = ref<ChatMsg[]>([])
// A retained KeepAlive view can already hold durable history before a new GET
// lease starts. Content length alone must never transfer it to another identity.
let displayedHistoryIdentity: { app: string; session: string } | null = null
// Live replies and OOB notifications also own a display scope, even before the
// first durable history read succeeds. A refresh of that scope keeps its body.
let displayedMessageIdentity: { app: string; session: string } | null = null
// Only actual sent/received message objects prove that a failed refresh has
// content to retain. Initial error rows and empty renderers prove nothing.
const receivedMessageObjects = new WeakSet<ChatMsg>()
const messageRefCache = new WeakMap<ChatMsg, { text: string; partCount?: number; refs: ReturnType<typeof displayedMessageRefs> }>()
function refsInMessage(message: ChatMsg) {
  const cached = messageRefCache.get(message)
  if (cached?.text === message.text && cached.partCount === message.textParts?.length) return cached.refs
  const refs = displayedMessageRefs(message.text, message.textParts)
  messageRefCache.set(message, { text: message.text, partCount: message.textParts?.length, refs })
  return refs
}
const hiddenReferences = computed(() => {
  const scopes = new Map<string, Set<string>>()
  return messages.value.map((message, index) => {
    const scope = message.referenceScope ?? `message:${index}`
    const seen = scopes.get(scope) ?? new Set<string>()
    scopes.set(scope, seen)
    const hidden = new Set(seen)
    if (message.engineSource) for (const item of refsInMessage(message)) {
      const selector = selectorFor(item.cache, message.engineSource)
      // Repeated questions in a later reply retain their own answerable card.
      if (selector && !item.file.startsWith('menu.')) seen.add(refKey(item.cache, item.file, selector))
    }
    return hidden
  })
})
const explicitReferences = computed(() => {
  const scopes = new Map<string, Set<string>>()
  for (const [index, message] of messages.value.entries()) {
    const scope = message.referenceScope ?? `message:${index}`
    const refs = scopes.get(scope) ?? new Set<string>()
    scopes.set(scope, refs)
    if (message.engineSource) for (const item of refsInMessage(message)) {
      const selector = selectorFor(item.cache, message.engineSource)
      if (selector) refs.add(refKey(item.cache, item.file, selector))
    }
  }
  return messages.value.map((message, index) => scopes.get(message.referenceScope ?? `message:${index}`))
})
// Chat ↔ engine cross-check (doc 51): the engine view's blocks of the current run; every forwarded card in the chat is
// compared with the engine's own file and marked 已核对 / 不一致. Mismatches in the newest reply open the engine view.
const engineBlocksLive = ref<EngineBlock[]>([])
const engineVerifySource = ref<EngineSource>()
const verifyMap = computed(() => buildVerifyMap(engineBlocksLive.value))
const mismatchCount = computed(() => {
  const last = [...messages.value].reverse().find(m => m.type === 'agent')
  const map = verificationMapForSource(verifyMap.value, last?.engineSource, engineVerifySource.value)
  if (!last || !map?.size) return 0
  return splitMessageContent(last.text, last.textParts).filter(s => s.kind === 'block' && verifyBlock(s.block, map)?.state === 'mismatch').length
})
// Reference delivery (doc 53, alpha.27 R1): the model presents `⟦engine:<cache>/<file>⟧` lines; the chat expands them
// from the engine view API (the engine's own files), so a card never depends on the model re-typing a block.
const engineStore = useEngineStore()
const refBlocks = ref(new Map<string, EngineBlock>())
const refIssues = ref(new Map<string, RefIssue>())
let refEpoch = 0
/** doc 107 (doc 105 §5 #2): the cache the live poll is reading - the streaming message's run before the model forwards any reference */
const liveCache = ref<string | null>(null)
const refLoading = new Set<string>()
let refScanTimer: ReturnType<typeof setTimeout> | null = null
let refRetries = 0
/** swap the reference map and keep the chat pinned to the bottom when it was there: a resolved card grows the message (doc 56) */
function setRefBlocks(next: Map<string, EngineBlock>) {
  const follow = isChatNearBottom()
  refBlocks.value = next
  if (follow) void scrollToBottom()
}
/** the engine view's live poll (every 2 s while a run is active) feeds the cross-check and pre-fills the reference
 *  cards, so a `⟦engine:…⟧` line renders the moment it lands instead of after a fetch of its own (doc 56) */
function onLiveBlocks(blocks: EngineBlock[], cache: string | null, source?: EngineSource) {
  engineBlocksLive.value = blocks
  engineVerifySource.value = source?.cache_name === cache ? source : undefined
  if (!cache) return
  liveCache.value = cache   // doc 107: the streaming message's run, for the engine-view fallback before its first reference
  const next = mergeRefBlocks(refBlocks.value, cache, blocks, selectorFor(cache, source))
  if (next) setRefBlocks(next)
  injectEngineBlocks(cache, blocks, source)
}
/** doc 58 A1: engine-driven cards — a block the engine wrote during this turn is shown as soon as the live poll carries
 *  it, as one `⟦engine:…⟧` line appended to the streaming message; the model's own line for it is de-duplicated by
 *  ChatMessage. An open thinking fence is closed first so the card is not swallowed by the fold. */
let activeRun: RunRenderState | null = null
let activeRunStartedAt = 0
const displayMessages = computed(() => toolActivityRows(messages.value, {
  scope: JSON.stringify([agentStore.currentAgent, sessionStore.currentSessionId]),
  activeInvocationId: isStreaming.value ? activeRun?.primaryInvocationId : undefined,
}))
function injectEngineBlocks(cache: string, blocks: EngineBlock[], source?: EngineSource) {
  const owner = activeRun
  if (!owner || !isStreaming.value || stopping.value || stopPending.value || owner.renderEpoch !== historyRequestEpoch
    || !source?.source_id || !source.trace_id || source.cache_name !== cache || !owner.ownerStream) return
  const ownedReplies = (owner.replies ?? [owner]).filter(reply => {
    const response = runMessage(reply)
    return reply.author === owner.ownerAuthor && reply.branch === null
      && !reply.publication && !reply.finished && response && compatibleSource(response.engineSource, source)
  })
  if (new Set(ownedReplies.map(reply => reply.stream)).size !== 1) return
  const candidates = ownedReplies.filter(reply => reply.stream === owner.ownerStream)
  const unique = [...new Set(candidates.map(visualReply))]
  if (unique.length !== 1) return // A locator is not authority to guess another author/branch/reply.
  const run = candidates.find(reply => visualReply(reply) === unique[0])!
  const display = visualReply(run)
  const response = runMessage(run)
  if (!response || !response.streaming) return
  if (response.engineSource === null || (source && !compatibleSource(response.engineSource, source))) return
  const shown = new Set<string>()
  for (const msg of messages.value) if (msg.referenceScope === response.referenceScope) {
    for (const ref of refsInMessage(msg)) shown.add(refKey(ref.cache, ref.file, selectorFor(ref.cache, msg.engineSource)))
  }
  const keys = pickEngineDrivenBlocks(blocks, cache, shown, activeRunStartedAt, selectorFor(cache, source))
  if (!keys.length) return
  const tail = messageTail(response)
  if (splitEngineBlocks(tail).some(s => s.kind === 'report' && s.open)) return   // never break the current plain Report context
  if (endsMidMarker(tail)) return
  for (const key of keys) appendMessageText(response, `${messageTail(response) && !messageTail(response).endsWith('\n') ? '\n' : ''}⟦engine:${key}⟧\n`, false, run.bindingKey)
  display.openThought = false
  run.receivedText = true
  display.receivedText = true
  if (isChatNearBottom()) void scrollToBottom()
}
async function loadRefCache(cache: string, selector: EngineSelector | undefined, files: Set<string>) {
  const app = sessionStore.currentApp
  const session = sessionStore.currentSessionId
  const key = sourceKey(cache, selector)
  const epoch = refEpoch
  const requestKey = `${epoch}:${key}`
  const ownsRequest = () => epoch === refEpoch && app === sessionStore.currentApp && session === sessionStore.currentSessionId
  const issue = (value: RefIssue) => { if (ownsRequest()) refIssues.value = new Map(refIssues.value).set(key, value) }
  if (!app || !session || refLoading.has(requestKey)) return
  refLoading.add(requestKey)
  try {
    let view: EngineRunView | undefined
    const inFlight = engineStore.pendingView(app, session, cache, selector)
    if (inFlight) {
      try { view = await inFlight }
      catch (error) {
        if (!isAbortError(error)) throw error
        if (!ownsRequest()) return
        view = await engineStore.pendingView(app, session, cache, selector)
      }
      if (!ownsRequest()) return
      if (view?.unchanged === false) {
        const run = view.run
        if (!run || run.session_id !== session || run.cache_name !== cache
          || run.source_id !== selector?.source_id || run.trace_id !== selector?.trace_id) { issue('conflict'); return }
        const readable = new Set((view.blocks ?? [])
          .filter(block => !block.truncated && typeof block.text === 'string')
          .map(block => refKey(cache, block.file, selector)))
        if ([...files].some(file => !readable.has(refKey(cache, file, selector)))) view = undefined
      } else {
        view = undefined
      }
    }
    view ??= await engineStore.getView(app, session, cache, null, undefined, selector)
    if (!ownsRequest()) return
    if ((selector?.source_id && view.run?.source_id !== selector.source_id)
      || (selector?.trace_id && view.run?.trace_id !== selector.trace_id)) { issue('conflict'); return }
    // New source-aware hosts cannot prove an old unbound message from a bare cache number.
    if (!selector && view.run?.source_id) { issue('unverified'); return }
    const blocks = view.run?.read_only ? (view.blocks ?? []).map(block => ({ ...block, read_only: true })) : view.blocks ?? []
    const next = mergeRefBlocks(refBlocks.value, cache, blocks, selector)
    if (next) setRefBlocks(next)
    issue('unavailable') // Applies only to missing files, never blocks already read and verified.
  } catch {
    issue(selector ? 'unavailable' : 'unverified')
  } finally {
    refLoading.delete(requestKey)
  }
}
function scanRefs() {
  refScanTimer = null
  const missing = new Map<string, { cache: string; selector?: EngineSelector; files: Set<string> }>()
  for (const msg of messages.value) {
    if (msg.type !== 'agent' || msg.engineSource === null) continue
    for (const ref of refsInMessage(msg)) {   // Only refs that actually become source cards.
      const selector = selectorFor(ref.cache, msg.engineSource)
      // A streaming reply can receive its Host binding after a split reference.
      // Wait for that binding instead of reading a bare cache number during the run.
      if (msg.streaming && !selector) continue
      const key = sourceKey(ref.cache, selector)
      const issue = refIssues.value.get(key)
      if (refBlocks.value.has(refKey(ref.cache, ref.file, selector)) || issue === 'unverified' || issue === 'conflict') continue
      let group = missing.get(key)
      if (!group) {
        group = { cache: ref.cache, selector, files: new Set() }
        missing.set(key, group)
      }
      group.files.add(ref.file)
    }
  }
  for (const { cache, selector, files } of missing.values()) void loadRefCache(cache, selector, files)
  if (missing.size && (isStreaming.value || refRetries < 5)) {
    refRetries += 1
    refScanTimer = setTimeout(scanRefs, 2000)
  } else {
    refRetries = 0
  }
}
watch(messages, () => {
  // Keep the next scan scheduled even when tokens keep arriving without a pause.
  if (!refScanTimer) refScanTimer = setTimeout(scanRefs, 300)
}, { deep: true })
watch(() => [sessionStore.currentApp, sessionStore.currentSessionId], () => {
  refEpoch += 1
  engineBlocksLive.value = []
  engineVerifySource.value = undefined
  refBlocks.value = new Map()
  refIssues.value = new Map()
  refRetries = 0
})
// Engine dialog (doc 52): the engine view lives in a dialog opened from the bottom bar; its button carries the run
// state and an alert count. The view stays mounted (hidden) so polling and the chat ↔ engine cross-check keep working.
const engineOpen = ref(false)
const engineState = ref<EngineViewState>({ runState: null, functional: null, active: false, attention: [], current: null, currentSince: null, timing: null, stopped: false, supply: null, question: null })
const engineBadge = computed<{ text: string; cls: string } | null>(() => {
  const s = engineState.value
  if (s.attention.length) return { text: String(s.attention.length), cls: 'alert' }
  // alpha.105 (doc 259, spec §3.4): a question waits for the human, or the host waits for the supply to return
  if ((s.question || s.supply?.state === 'AUTHORIZED') && !isStreaming.value) return { text: '?', cls: 'question' }
  if (s.stopped && !isStreaming.value) return { text: '', cls: 'stopped' }   // alpha.104 (doc 256 H6): stopped by the human, resumable
  if (s.active || isStreaming.value) return { text: '', cls: 'live' }
  if (s.runState) return { text: '', cls: s.runState.toLowerCase() }
  return null
})
const engineButtonTitle = computed(() => {
  const s = engineState.value
  const parts = ['打开引擎视图：引擎写出的权威块与证据链']
  if (endedByHuman(s.runState, s.termination)) parts.push('已按你的决定结束')
  else if (s.runState) parts.push(`运行 ${s.runState}${s.functional && s.functional !== 'UNVERIFIED' && s.functional !== s.runState ? ` · ${s.functional}` : ''}`)
  if (s.attention.length) parts.push(s.attention.join(' · '))
  return parts.join(' — ')
})
const idleStatusText = computed(() => {
  const s = engineState.value
  if (!s.runState) return ''
  const functional = s.functional && s.functional !== 'UNVERIFIED' && s.functional !== s.runState ? ` · ${s.functional}` : ''
  const seconds = runTookSeconds(s.timing)   // doc 176
  const took = seconds === null ? '' : ` · ${t('runTook')} ${formatDurationIntl(seconds)}`
  if (endedByHuman(s.runState, s.termination)) return `上次运行 已按你的决定结束${took}`
  // alpha.105 (doc 259, spec §3.4): an open question (by its source) or a supply wait (by who authorized it) comes before a plain stop
  if (s.question) return `上次运行 等你回答（${s.question.source === 'execution_doubt' ? '执行条件' : s.question.source === 'supply_doubt' ? '供给中断' : s.question.source === 'restart_doubt' ? '宿主重启' : '已停止'}）${took}`
  if (s.supply?.state === 'AUTHORIZED') return `上次运行 ${['turn_ended', 'no_progress', 'engine_fault'].includes(s.supply.kind ?? '') ? '等待有限执行恢复' : '等待供给恢复'}（${s.supply.authorized_by === 'switch' ? '自动' : '已授权'}）${supplyEta(s.supply)}${took}`
  if (s.supply?.state === 'WAIT_EXPIRED') return `上次运行 等待超时，等你回答${took}`
  if (s.stopped) return `上次运行 已停止（可续跑）${took}`   // alpha.104 (doc 256 H6): the run_state stays RUNNING / WAITING_USER underneath
  return `上次运行 ${s.runState}${functional}${took}`
})
/** alpha.105 (spec §3.3 / §3.4): the expected recovery time of a supply wait - the reset time the engine parsed, else the next probe */
function supplyEta(supply: EngineViewState['supply']): string {
  const localHm = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) }
  if (!supply) return ''
  return supply.reset_at ? `（预计 ${localHm(supply.reset_at)}）` : supply.probe?.next_at ? `（下次探测 ${localHm(supply.probe.next_at)}）` : ''
}
function onGlobalKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && engineOpen.value) engineOpen.value = false
}
onMounted(() => window.addEventListener('keydown', onGlobalKey))
onUnmounted(() => window.removeEventListener('keydown', onGlobalKey))
// A rebuilt static bundle is live for the next page load only; offer the reload instead of rendering with stale code
// (04 series doc 49). Re-checked when a run ends, when the rendering most often just changed.
const { outdated: bundleOutdated, check: checkBundle, reload: reloadBundle } = useBundleUpdate()
watch(isStreaming, (active) => {
  void checkBundle()   // at run start and at run end: a stale page learns about a new bundle before it renders the run
})
const recoveredRunStatus = ref<SessionRunStatus | null>(null)
/** alpha.105 (spec §2.5 / §3.4): the host run's error code - SUPPLY_INTERRUPTED (a question was posted) / SUPPLY_WAITING (a wait notice or probe) */
const recoveredRunErrorCode = ref<string | null>(null)
const recoveredFunctionalStatus = ref<SessionRunFunctionalStatus | null>(null)
const recoveredFunctionalErrorCode = ref<string | null>(null)
let historyRequestEpoch = 0
let carriedNotificationEpoch: { request: number; scope: number } | undefined
const historyOwner = createLatestRequestOwner()
let historyNeedsRefresh = false
let chatViewActive = true
let submissionEpoch = 0
interface StopRetryOffer {
  target: Readonly<StopTarget>
  historyEpoch: number
  scopeEpoch: number
}
const retryStopOffer = ref<Readonly<StopRetryOffer> | null>(null)
let stopScopeEpoch = 0
function invalidateStopRetry() {
  stopScopeEpoch += 1
  retryStopOffer.value = null
}

// Long-lived SSE: only scheduled fires (reminders, heartbeat broadcasts,
// agent-to-agent pushes) — backend filters on trigger_type=="scheduled"
// so user-triggered replies don't come through here (they're delivered
// via /run_sse). Minimal safety dedup in case of accidental double-fire.
// alpha.105 (doc 259, spec §2.8 / §3.4): the server also forwards `engine` (a question or notice the host posted outside a
// turn), `supply_probe` and `engine_recovery` (texts posted inside a probe / restart re-entry turn); each is pushed as an
// agent bubble the same way, so an open page sees the re-entry live instead of on reload.
const currentSessionIdRef = computed(() => sessionStore.currentSessionId)
const currentSessionAppRef = computed(() => sessionStore.currentApp)
let runDiscovery: ReturnType<typeof useRunDiscovery> | null = null
const notificationTracker = new NotificationTracker()
const notificationHistory = new NotificationHistory<ChatMsg>()
const renderedNotificationEvents = new WeakSet<AgentEvent>()
function notificationEpoch() {
  return carriedNotificationEpoch?.request === historyRequestEpoch
    ? carriedNotificationEpoch.scope : historyRequestEpoch
}
function notificationScope(app = sessionStore.currentApp, session = sessionStore.currentSessionId) {
  return JSON.stringify([app, SESSION_USER_ID, session, notificationEpoch()])
}
function adoptMessageIdentity(app: string | null, session: string | null) {
  if (app && session && displayedMessageIdentity?.app === app
    && displayedMessageIdentity.session === session) return
  // Only already delivered notifications for the incoming scope may survive;
  // the preceding Session's saved or live text cannot become its history.
  messages.value = app && session
    ? notificationHistory.current(notificationScope(app, session), messages.value)
    : []
  displayedMessageIdentity = app && session ? { app, session } : null
  displayedHistoryIdentity = null
}
const notifications = useSessionStream(currentSessionAppRef, currentSessionIdRef, (ev, gapPending) => {
  if (ev.kind === 'run_changed') {
    if (!gapPending) runDiscovery?.invalidate(ev.run_id)
    return
  }
  const scope = notificationScope()
  if (!notificationTracker.accept(scope, ev)) return
  const message: ChatMsg = {
    type: 'agent',
    author: ev.agent || 'agent',
    text: ev.text,
    timestamp: ev.timestamp,
  }
  notificationHistory.record(message, scope, ev)
  // Already delivered objects retain their display ownership across GET epochs;
  // notification admission and deduplication still use the request scope above.
  receivedMessageObjects.add(toRaw(message))
  messages.value.push(message)
  scrollToBottom()
}, (app, session) => {
  if (agentStore.currentAgent === app && sessionStore.currentSessionId === session) runDiscovery?.invalidateHistory()
})
const inputText = ref('')
const chatContainer = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLTextAreaElement | null>(null)
const agentSelect = ref<string>('')
const historyLoading = ref(false)
const observedRunId = ref<string | null>(null)
const discoveryActive = ref(true)
runDiscovery = useRunDiscovery(
  computed(() => [agentStore.currentAgent, sessionStore.currentSessionId] as const),
  computed(() => discoveryActive.value && !isStreaming.value && !historyLoading.value),
  observedRunId,
  async (app, session, signal) => (await sessionStore.listSessionRuns(app, session, 1, signal))[0]?.run_id ?? null,
  (app, session, notificationGap) => startHistoryLoad(app, session, undefined, notificationGap),
  activeRunId,
  notifications?.connected ?? ref(false),
)

// Initialize
// CLI provider label for sidebar badge (claude_cli → "Claude" etc.)
const cliLabel = computed(() => cliDisplayName(agentStore.cliName, agentStore.cliDisplay))   // doc 133: "Claude Code" / "Codex", never "default"

let initializationEpoch = 0
let initializationPending = false
let initializationComplete = false
async function initializeChat() {
  if (!chatViewActive || initializationComplete || initializationPending) return
  const epoch = ++initializationEpoch
  initializationPending = true
  const ownsInitialization = () => chatViewActive && initializationEpoch === epoch
  try {
    await agentStore.loadAgents(ownsInitialization)
    if (!ownsInitialization()) return
    await agentStore.loadCliInfo(ownsInitialization)
    if (!ownsInitialization()) return
    const app = agentStore.currentAgent
    if (app) {
      agentSelect.value = app
      await sessionStore.loadSessions(app, ownsInitialization)
      if (!ownsInitialization()) return
    }
    initializationComplete = true
  } catch (error) {
    if (ownsInitialization()) historyRefreshNotice.value = `初始化暂未完成：${error instanceof Error ? error.message : String(error)}`
  } finally {
    if (initializationEpoch === epoch) initializationPending = false
  }
}
function invalidateInitialization() {
  initializationEpoch += 1
  initializationPending = false
}
onMounted(() => {
  inputRef.value?.focus()
  void initializeChat()
})

// KeepAlive: scroll to bottom when chat tab is re-activated
// (component instance preserved, but DOM scroll position resets).
onActivated(() => {
  chatViewActive = true
  discoveryActive.value = true
  void initializeChat()
  scrollToBottom()
  if (!historyNeedsRefresh) return
  historyNeedsRefresh = false
  // Reactivating discovery can already have started this session's gap refresh.
  if (historyLoading.value) return
  void startHistoryLoad(
    agentStore.currentAgent,
    sessionStore.currentSessionId,
  )
})

function cancelHistoryLoad() {
  invalidateStopRetry()
  historyRequestEpoch += 1
  historyOwner.cancel()
  historyLoading.value = false
}

onDeactivated(() => {
  chatViewActive = false
  invalidateInitialization()
  discoveryActive.value = false
  historyNeedsRefresh = true
  // Finish this renderer's retained objects before retiring its history epoch.
  // A later response still cannot finish a replacement renderer's messages.
  if (activeRun) finishRunResponse(activeRun, false)
  cancelHistoryLoad()
  cancelSSE()
})

onUnmounted(() => {
  chatViewActive = false
  invalidateInitialization()
  cancelHistoryLoad()
  if (streamClockTimer !== null) clearInterval(streamClockTimer)
})

// alpha.104 (04 series doc 255 final_plan §4.1 H6 / doc 256 H6): Stop is "stop execution, resumable" - the bar says so after a
// successful cancel, the button is disabled while the request is out, and a failed POST is reported instead of swallowed.
interface PendingStop {
  key: string
  target: Readonly<StopTarget>
}
// Keep already sent actions while another Session is displayed. Returning to
// the same Run joins its pending action; a different Run has its own controls.
const pendingStops = shallowReactive(new Map<string, PendingStop>())
function stopKey(target: Readonly<StopTarget>) {
  return JSON.stringify([target.appName, target.userId, target.sessionId, target.runId,
    target.runId === null ? target.observationEpoch : null])
}
const stopping = computed(() => {
  if (!isRunActive.value) return false
  const target = stopTarget()
  return !!target && pendingStops.has(stopKey(target))
})
watch(activeRunId, () => {
  const target = stopTarget()
  if (!target?.runId) return
  const unknownKey = stopKey({ ...target, runId: null })
  const operation = pendingStops.get(unknownKey)
  if (!operation || operation.target.observationEpoch !== target.observationEpoch) return
  const knownKey = stopKey(target)
  if (pendingStops.has(knownKey)) return
  pendingStops.delete(unknownKey)
  operation.key = knownKey
  operation.target = target
  pendingStops.set(knownKey, operation)
}, { flush: 'sync' })
const stoppedNotice = ref<string | null>(null)
const historyRefreshNotice = ref<string | null>(null)
const STOPPED_NOTICE = '已停止。再发消息时，如果上一场还能续跑，会先判断是接着做还是新任务；拿不准会先问你。'
const STOP_UNCERTAIN_NOTICE = '停止请求已发出，但没有拿到运行编号，可能没停下；请稍后查看引擎视图。'

// A scope may change A→B→A before the asynchronous history watcher runs.
// An old action still owns its pending slot, never the new scope's notice.
watch([
  () => agentStore.currentAgent,
  () => sessionStore.currentSessionId,
], invalidateStopRetry, { flush: 'sync' })

function ownsStopRetry(offer: Readonly<StopRetryOffer>) {
  return chatViewActive && retryStopOffer.value === offer
    && stopScopeEpoch === offer.scopeEpoch && historyRequestEpoch === offer.historyEpoch
    && agentStore.currentAgent === offer.target.appName
    && sessionStore.currentSessionId === offer.target.sessionId
    && offer.target.userId === SESSION_USER_ID
}
const showStopRetry = computed(() => !!retryStopOffer.value
  && ownsStopRetry(retryStopOffer.value) && !isRunActive.value)
const retryStopping = computed(() => !!retryStopOffer.value
  && pendingStops.has(stopKey(retryStopOffer.value.target)))

async function retryStop() {
  const offer = retryStopOffer.value
  if (!offer || !ownsStopRetry(offer) || isRunActive.value) return
  const key = stopKey(offer.target)
  if (pendingStops.has(key)) return
  const operation: PendingStop = { key, target: offer.target }
  pendingStops.set(key, operation)
  const ownsNotice = () => ownsStopRetry(offer) && pendingStops.get(key) === operation
  try {
    const ok = await cancelTarget(offer.target)
    if (!ownsNotice()) return
    stoppedNotice.value = ok ? STOPPED_NOTICE : STOP_UNCERTAIN_NOTICE
    retryStopOffer.value = null
  } catch (error) {
    if (!ownsNotice()) return
    stoppedNotice.value = `Stop failed: ${error instanceof Error ? error.message : String(error)}`
  } finally {
    if (pendingStops.get(key) === operation) pendingStops.delete(key)
  }
}

async function stopCurrentRun() {
  const target = stopTarget()
  if (!target) return
  const key = stopKey(target)
  if (pendingStops.has(key)) return
  // An explicit Stop also invalidates any paused observer recovery in flight.
  if (observationPaused.value && historyLoading.value) cancelHistoryLoad()
  else invalidateStopRetry()
  const operation: PendingStop = { key, target }
  pendingStops.set(key, operation)
  const sessionAtPress = sessionStore.currentSessionId          // a pending stop settled by the identity watch (Q8) must not write a notice into the new session
  const appAtPress = agentStore.currentAgent
  const epochAtPress = historyRequestEpoch
  const scopeAtPress = stopScopeEpoch
  const ownsNotice = () => chatViewActive && stopScopeEpoch === scopeAtPress
    && sessionStore.currentSessionId === sessionAtPress
    && agentStore.currentAgent === appAtPress && historyRequestEpoch === epochAtPress
    && pendingStops.get(operation.key) === operation
  try {
    const outcome = await stopRunOutcome()
    if (!ownsNotice()) return
    if (outcome.status === 'failed') {
      // The request may have learned its Run id after Stop was pressed. Accept
      // only its exact identity/epoch receipt, never a global latest Run id.
      const learned = outcome.target
      if (learned.appName !== target.appName || learned.userId !== target.userId
        || learned.sessionId !== target.sessionId || learned.observationEpoch !== target.observationEpoch
        || (target.runId !== null && learned.runId !== target.runId)) return
      stoppedNotice.value = `Stop failed: ${outcome.error.message}`
      retryStopOffer.value = Object.freeze({
        target: learned, historyEpoch: epochAtPress, scopeEpoch: scopeAtPress,
      })
    } else {
      stoppedNotice.value = outcome.status === 'stopped' ? STOPPED_NOTICE : STOP_UNCERTAIN_NOTICE
    }
  } catch (error) {
    if (!ownsNotice()) return
    stoppedNotice.value = `Stop failed: ${error instanceof Error ? error.message : String(error)}`   // doc 256 H6: the POST failure is reported
    // Unknown outcomes without a Run id stay uncertain; never guess a target.
    if (operation.target.runId) retryStopOffer.value = Object.freeze({
      target: operation.target, historyEpoch: epochAtPress, scopeEpoch: scopeAtPress,
    })
  } finally {
    if (pendingStops.get(operation.key) === operation) pendingStops.delete(operation.key)
  }
}

async function resumeObservation() {
  const target = stopTarget()
  if (!target?.runId || !observationPaused.value || historyLoading.value || stopping.value) return
  if (!chatViewActive || target.appName !== agentStore.currentAgent
    || target.sessionId !== sessionStore.currentSessionId || target.userId !== SESSION_USER_ID) return
  await startHistoryLoad(target.appName, target.sessionId, target)
}

// Every visible identity owns exactly one request stream and history load.
watch([
  () => agentStore.currentAgent,
  () => sessionStore.currentSessionId,
], async ([appName, sessionId]) => {
  adoptMessageIdentity(appName, sessionId)
  displayedHistoryIdentity = null
  observedRunId.value = null
  cancelSSE()
  activeRecovery.value = null
  activeRecoveryAt.value = null
  stoppedNotice.value = null
  historyRefreshNotice.value = null
  recoveredRunStatus.value = null
  recoveredRunErrorCode.value = null
  recoveredFunctionalStatus.value = null
  recoveredFunctionalErrorCode.value = null
  await startHistoryLoad(appName, sessionId)
}, { immediate: true })

const recoveredRunNotice = computed(() => {
  if (recoveredRunStatus.value === 'INTERRUPTED') {
    if (['ENGINE_FAULT_PAUSED', 'ENGINE_NO_PROGRESS'].includes(recoveredRunErrorCode.value ?? '') || engineState.value.question?.source === 'execution_doubt') return '执行条件未满足或没有推进，已停机等你回答；不回答不执行。'
    // alpha.105 (doc 259 §1, spec §3.4): a supply interruption is not a service stop - say what the host is doing about it, by mode
    if (recoveredRunErrorCode.value === 'SUPPLY_INTERRUPTED') {
      return '模型供给中断。上面的问题等你回答：继续这一场（供给恢复后自动接回），还是结束。不回答就什么都不跑。'
    }
    if (recoveredRunErrorCode.value === 'SUPPLY_WAITING') {
      const supply = engineState.value.supply
      if (['turn_ended', 'no_progress', 'engine_fault'].includes(supply?.kind ?? '')) return '执行暂未推进，按有限恢复策略等待；尚未判断为模型供给故障。'
      const eta = supplyEta(supply)
      if (supply?.authorized_by === 'switch') {   // mode true: nobody was asked; the Stop button is absent while no request streams
        const reason = supply.text ? `（${supply.text}）` : ''
        return `模型供给中断${reason}，按设置（SOULBOT_RESUME_INTERRUPTED_RUNS=true）自动等待恢复${eta}；恢复后自动接回这一场。回复「结束」或在引擎视图点「结束这一场」可结束。`
      }
      return `已授权继续，等待模型供给恢复${eta}；恢复后自动接回这一场。`   // mode false, after the human's continue
    }
    return 'Run interrupted when the service stopped. Showing the durable output saved before interruption.'
  }
  if (recoveredRunStatus.value === 'FAILED') {
    if (recoveredFunctionalStatus.value === 'WAITING_USER') return '传输发生异常，程序仍等待你的回答。已收到的原文和人类门保留在上方。'
    return 'Run failed. Showing the durable output saved before failure.'
  }
  if (recoveredRunStatus.value === 'CANCELLED') {   // alpha.104 (doc 256 H6): the host record still says CANCELLED; the run is stopped, resumable
    return 'Run stopped (not cancelled). Your next message decides whether it continues that run or starts a new task; when unclear you will be asked first.'
  }
  const code = recoveredFunctionalErrorCode.value
    ? ` (${recoveredFunctionalErrorCode.value})`
    : ''
  if (recoveredFunctionalErrorCode.value === 'HUMAN_TERMINATION') {
    return '已按你的决定结束本次运行。此前输出和运行证据完整保留。'
  }
  if (recoveredFunctionalStatus.value === 'FAIL') {
    return `Engine functional execution failed${code}. The raw ACP output above is preserved.`
  }
  if (recoveredFunctionalStatus.value === 'DEGRADED') {
    return `Engine functional execution completed with degraded guarantees${code}.`
  }
  if (recoveredFunctionalStatus.value === 'PARTIAL') {
    return `Engine functional execution is partial${code}.`
  }
  if (recoveredFunctionalStatus.value === 'WAITING_USER') {
    return 'Engine execution is paused and waiting for your answer.'
  }
  return ''
})

async function startHistoryLoad(
  appName: string | null,
  sessionId: string | null,
  recoveryTarget?: Readonly<StopTarget>,
  notificationGap = false,
) {
  if (recoveryTarget) {
    const current = stopTarget()
    if (!current || current.observationEpoch !== recoveryTarget.observationEpoch
      || stopKey(current) !== stopKey(recoveryTarget)) return
  }
  const deliveredScopeEpoch = notificationGap ? notificationEpoch() : undefined
  cancelHistoryLoad()
  const recoveryScopeEpoch = recoveryTarget ? stopScopeEpoch : undefined
  historyRefreshNotice.value = null
  if (!chatViewActive) {
    historyNeedsRefresh = true
    return
  }
  if (!appName || !sessionId) {
    messages.value = []
    displayedHistoryIdentity = null
    return
  }
  const lease = historyOwner.begin()
  const epoch = ++historyRequestEpoch
  // A notification-gap read can race with otherwise valid delivered notices in this session.
  if (deliveredScopeEpoch !== undefined) carriedNotificationEpoch = { request: epoch, scope: deliveredScopeEpoch }
  historyLoading.value = true
  try {
    await loadChatHistory(appName, sessionId, epoch, lease, recoveryTarget?.runId ?? undefined, recoveryScopeEpoch)
  } finally {
    if (epoch === historyRequestEpoch) historyLoading.value = false
  }
}

// Input text and editable program metadata never prove who initiated a turn.
// Older/unknown wire stays ordinary user input without guessing provenance.
function scheduledOrigin(value: unknown): InputOrigin | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return
  const origin = value as Partial<InputOrigin>
  if (origin.format !== 'soulbot.input_origin.v1' || origin.kind !== 'scheduled') return
  return origin as InputOrigin
}

function scheduleInputSummary(origin: InputOrigin): string {
  const id = origin.entry_id
  const label = typeof id === 'string' && [...id].length > 0 && [...id].length <= 256
    && !/[\x00-\x1f\x7f]/.test(id) ? ` · ${id}` : ''
  return `⏰ Scheduled fire${label}`
}

async function loadChatHistory(
  appName: string,
  sessionId: string,
  epoch: number,
  lease: RequestLease,
  expectedRunId?: string,
  recoveryScopeEpoch?: number,
) {
  const historyObservation = stopTarget()
  const historyScopeEpoch = stopScopeEpoch
  let historyDisplayed = displayedHistoryIdentity?.app === appName
    && displayedHistoryIdentity.session === sessionId
  const ownsHistory = () => (
    epoch === historyRequestEpoch
    && historyOwner.owns(lease)
    && historyScopeEpoch === stopScopeEpoch
    && (recoveryScopeEpoch === undefined || recoveryScopeEpoch === stopScopeEpoch)
    && agentStore.currentAgent === appName
    && sessionStore.currentSessionId === sessionId
  )

  try {
    await sessionStore.getActiveRun(
      appName,
      sessionId,
      lease.signal,
    )
    let detail = await sessionStore.getSessionDetail(
      appName,
      sessionId,
      lease.signal,
    )
    if (!ownsHistory()) return
    const refreshedActiveRun = await sessionStore.getActiveRun(
      appName,
      sessionId,
      lease.signal,
    )
    let replayRun = refreshedActiveRun
    if (!replayRun) {
      const [latestRun] = await sessionStore.listSessionRuns(
        appName,
        sessionId,
        1,
        lease.signal,
      )
      // A Run can fail, be stopped, or lose its owner before its first event.
      // Its identity and terminal metadata remain authoritative even with seq 0.
      if (latestRun) replayRun = latestRun
    }
    if (!ownsHistory()) return
    if (expectedRunId && replayRun?.run_id !== expectedRunId) {
      // A different current Run is not the original target's observation.
      if (replayRun?.run_id && activeRunId.value === expectedRunId) cancelSSE()
      throw new Error('原运行状态尚未确认；没有恢复其他运行。')
    }
    if (replayRun && !['STARTING', 'RUNNING'].includes(replayRun.status)) {
      if (activeRunId.value === replayRun.run_id) cancelSSE()
      // The terminal record can be newer than the detail read above. Re-read
      // fixed saved history, without replaying or starting an execution.
      detail = await sessionStore.getSessionDetail(appName, sessionId, lease.signal)
      if (!ownsHistory()) return
    }
    const activeHistoryRun = replayRun && ['STARTING', 'RUNNING'].includes(replayRun.status) ? replayRun : null
    // An active identity is not yet an observer. This also retires a previous
    // same-id observation when re-entering history, so a failed snapshot can
    // retry through the existing bounded GET discovery timer.
    observedRunId.value = activeHistoryRun ? null : replayRun?.run_id ?? null
    recoveredRunStatus.value = replayRun?.status ?? null
    recoveredRunErrorCode.value = replayRun?.error_code ?? null
    recoveredFunctionalStatus.value = replayRun?.functional_status ?? null
    recoveredFunctionalErrorCode.value = replayRun?.functional_error_code ?? null
    // Saved events omit partials. Replay a stopped/interrupted/failed Run's
    // complete journal with its exact reply bindings; never restart execution.
    const terminalHistoryRun = needsTerminalJournal(replayRun) ? replayRun : null

    // Auto-switch agent to match session
    if (detail.last_agent && agentStore.agents.includes(detail.last_agent)) {
      agentStore.selectAgent(detail.last_agent)
      agentSelect.value = detail.last_agent
    }

    if (!ownsHistory()) return
    const receivedMessagesDisplayed = displayedMessageIdentity?.app === appName
      && displayedMessageIdentity.session === sessionId
      && messages.value.some(message => receivedMessageObjects.has(toRaw(message)))
    // A first saved projection can be shown while its journal is unavailable.
    // Once actual material is displayed, an older partial projection must wait.
    if (!expectedRunId && !historyDisplayed && !receivedMessagesDisplayed) {
      displayStoredMessages(appName, sessionId, publicationView(detail.events, detail.presentation_order),
        activeHistoryRun?.invocation_id ?? undefined)
      displayedHistoryIdentity = { app: appName, session: sessionId }
      historyDisplayed = true
      await scrollToBottom()
    }
    if (!ownsHistory()) return
    // Every active replacement needs its exact snapshot before committing over
    // received material. Saved history alone cannot cover received Run text.
    const snapshot = activeHistoryRun
      ? await sessionStore.getRunSnapshot(appName, sessionId, activeHistoryRun.run_id, lease.signal)
      : undefined
    if (!ownsHistory()) return
    if (snapshot && snapshot.run.run_id !== activeHistoryRun?.run_id) {
      throw new Error('运行观察身份不匹配。')
    }
    // Interrupted/stopped/failed journals publish only at a complete terminal watermark.
    if (terminalHistoryRun) {
      await restoreTerminalHistory(appName, sessionId, terminalHistoryRun, detail, ownsHistory, lease.signal)
      return
    }
    if (!activeHistoryRun) {
      displayStoredMessages(appName, sessionId, publicationView(detail.events, detail.presentation_order))
      displayedHistoryIdentity = { app: appName, session: sessionId }
      historyDisplayed = true
      await scrollToBottom()
      return
    }
    if (!snapshot) return
    if (!['STARTING', 'RUNNING'].includes(snapshot.run.status)) {
      if (snapshot.run.run_id !== activeHistoryRun.run_id) throw new Error('运行观察身份不匹配。')
      // A complete same-Run Host terminal snapshot retires its captured
      // control before either journal or saved-history projection can fail.
      if (historyObservation?.runId === snapshot.run.run_id
        && snapshot.through_seq === snapshot.run.last_seq
        && snapshot.run.terminal_seq === snapshot.through_seq
        && chatViewActive && ownsHistory()) retireObservation(historyObservation)
      recoveredRunStatus.value = snapshot.run.status
      recoveredRunErrorCode.value = snapshot.run.error_code ?? null
      recoveredFunctionalStatus.value = snapshot.run.functional_status
      recoveredFunctionalErrorCode.value = snapshot.run.functional_error_code
      if (needsTerminalJournal(snapshot.run)) {
        detail = await sessionStore.getSessionDetail(appName, sessionId, lease.signal)
        if (!ownsHistory()) return
        await restoreTerminalHistory(appName, sessionId, snapshot.run, detail, ownsHistory, lease.signal, snapshot)
        if (ownsHistory()) observedRunId.value = snapshot.run.run_id
        return
      }
      if (await showStoredHistory(appName, sessionId, ownsHistory, lease.signal)) {
        if (ownsHistory()) observedRunId.value = snapshot.run.run_id
        if (ownsHistory() && historyObservation?.runId === activeHistoryRun.run_id) retireObservation(historyObservation)
        if (ownsHistory() && snapshot.run.status === 'COMPLETED') sseError.value = null
      }
      return
    }
    const streamState = createRunResponse(appName, activeHistoryRun.started_at, true)
    for (const item of snapshot.events) consumeRunEvent(streamState, item.event)
    // Commit the stored and journal projections together after all required GETs.
    displayStoredMessages(appName, sessionId, publicationView(detail.events, detail.presentation_order),
      activeHistoryRun.invocation_id ?? undefined)
    displayedHistoryIdentity = { app: appName, session: sessionId }
    historyDisplayed = true
    observedRunId.value = activeHistoryRun.run_id
    publishRunReplies(streamState, snapshot.events)
    await scrollToBottom()
    if (!ownsHistory()) return
    const requestStillOwned = await attachRun(
      appName,
      'default',
      sessionId,
      activeHistoryRun.run_id,
      event => {
        if (ownsHistory()) consumeRunEvent(streamState, event)
      },
      snapshot.through_seq,
    )
    finishRunResponse(streamState, requestStillOwned && ownsHistory())
    if (requestStillOwned && ownsHistory()) {
      const [latestRun] = await sessionStore.listSessionRuns(
        appName,
        sessionId,
        1,
        lease.signal,
      )
      if (ownsHistory() && latestRun?.run_id === activeHistoryRun.run_id) {
        recoveredRunStatus.value = latestRun.status
        recoveredRunErrorCode.value = latestRun.error_code ?? null
        recoveredFunctionalStatus.value = latestRun.functional_status
        recoveredFunctionalErrorCode.value = latestRun.functional_error_code
        if (!['STARTING', 'RUNNING'].includes(latestRun.status)) {
          if (activeRunId.value === latestRun.run_id) cancelSSE()
          if (needsTerminalJournal(latestRun)) {
            detail = await sessionStore.getSessionDetail(appName, sessionId, lease.signal)
            if (!ownsHistory()) return
            await restoreTerminalHistory(appName, sessionId, latestRun, detail, ownsHistory, lease.signal)
          } else if (await showStoredHistory(appName, sessionId, ownsHistory, lease.signal)
            && ownsHistory() && latestRun.status === 'COMPLETED') sseError.value = null
        }
      }
    }
  } catch (error) {
    // A stale failure must not clear the newly selected session.
    if (ownsHistory()) {
      const notifications = notificationHistory.current(notificationScope(appName, sessionId), messages.value)
      const receivedMessagesDisplayed = displayedMessageIdentity?.app === appName
        && displayedMessageIdentity.session === sessionId
        && messages.value.some(message => receivedMessageObjects.has(toRaw(message)))
      // A new identity cannot retain the previous identity's body on failure,
      // but actual messages already delivered to this scope still belong here.
      if (!historyDisplayed && !receivedMessagesDisplayed && notifications.length) messages.value = notifications
      if ((historyDisplayed || receivedMessagesDisplayed || notifications.length) && messages.value.length) {
        historyRefreshNotice.value = `运行状态暂未刷新，可刷新页面重试；已收到的内容保留。${error instanceof Error ? error.message : String(error)}`
        return
      }
      messages.value = [{ type: 'error', author: 'system', text: `历史记录加载失败：${error instanceof Error ? error.message : String(error)}` }]
      displayedHistoryIdentity = null
      recoveredRunStatus.value = null
      recoveredRunErrorCode.value = null
      recoveredFunctionalStatus.value = null
      recoveredFunctionalErrorCode.value = null
    }
  }
}

// Historical records and a finished live turn use the same fixed representation.
function storedMessages(events: AgentEvent[], activeInvocationId?: string): ChatMsg[] {
  events = events.map(canonicalToolEvent)
  const msgs: ChatMsg[] = []
  const toolSeen = new Set<string>()
  const bindings = bindingsByReply(events)
  const replies = new Map<string, ChatMsg>()
  let agentMessage: ChatMsg | null = null
  let agentReply: string | undefined
  let agentStream: string | undefined
  let agentScope: string | undefined
  let agentIndependent = false
  let turnStartedAt: number | undefined
  const appendAgentText = (event: AgentEvent, rawText: string, thought = false) => {
    if (!rawText) return
    const binding = bindings.get(event)
    const source = binding?.source
    const key = binding?.key ?? JSON.stringify([event.invocation_id, event.author, event.branch])
    if (agentMessage && agentReply !== key) {
      if (agentIndependent || binding?.independent || agentStream !== binding?.stream || !(agentScope === binding?.referenceScope && compatibleSource(agentMessage.engineSource, source)
        || (agentMessage.engineSource === undefined && source === undefined && !refsInMessage(agentMessage).length))) agentMessage = null
    }
    agentMessage ??= replies.get(key) ?? null
    if (!agentMessage) {
      agentMessage = { type: 'agent', author: event.author || '?', text: '', timestamp: turnStartedAt ?? event.timestamp,
        engineSource: source, referenceScope: binding?.referenceScope }
      msgs.push(agentMessage)
    }
    replies.set(key, agentMessage)
    agentReply = key
    agentStream = binding?.stream
    agentScope = binding?.referenceScope
    agentIndependent = binding?.independent ?? false
    appendMessageText(agentMessage, rawText, thought, key)
    if (event.timestamp) agentMessage.endTimestamp = event.timestamp
  }
  for (const ev of events) {
    if (ev.internal || ev.synthetic) continue
    if (ev.author === 'user') {
      agentMessage = null
      if (ev.partial) continue
      turnStartedAt = ev.timestamp
      for (const part of ev.content?.parts || []) {
        if (!part.text) continue
        const origin = scheduledOrigin(ev.input_origin)
        if (origin) {
          let text = part.text
          try { text = JSON.stringify(JSON.parse(part.text), null, 2) } catch { /* Plain-text schedules are valid. */ }
          msgs.push({ type: 'fire-trigger', author: ev.author, text,
            summary: scheduleInputSummary(origin), timestamp: ev.timestamp })
        } else {
          msgs.push({ type: 'user', author: ev.author, text: part.text, timestamp: ev.timestamp })
        }
      }
      continue
    }
    if (activeInvocationId && ev.invocation_id === activeInvocationId) continue
    msgs.push(...toolMessages(ev, toolSeen))
    if (ev.reasoning?.text) appendAgentText(ev, ev.reasoning.text, true)
    if (ev.partial) continue
    for (const part of ev.content?.parts || []) {
      if (part.text) appendAgentText(ev, part.text, part.thought === true)
    }
    if (ev.error_message) appendAgentText(ev, ev.error_message)
  }
  return msgs
}

// Only committed public material covers an OOB notification. Active-invocation
// text skipped here still waits for the authoritative journal renderer below.
function* storedNotificationCoverage(events: AgentEvent[], activeInvocationId?: string): Generator<NotificationCoverage> {
  for (const event of events) {
    if (!event.id || event.author === 'user' || event.partial || event.internal || event.synthetic
      || (activeInvocationId && event.invocation_id === activeInvocationId)) continue
    if (event.error_message || event.content?.parts?.some(part => part.text && part.thought !== true)) {
      yield { id: event.id, author: event.author }
    }
  }
}

function displayStoredMessages(app: string, session: string, events: AgentEvent[], activeInvocationId?: string) {
  const scope = notificationScope(app, session)
  const stored = storedMessages(events, activeInvocationId)
  messages.value = notificationHistory.merge(scope, messages.value, stored, storedNotificationCoverage(events, activeInvocationId))
  function* committedIds() { for (const item of storedNotificationCoverage(events, activeInvocationId)) yield item.id }
  notificationTracker.seed(scope, committedIds())
}

async function showStoredHistory(app: string, session: string, owns: () => boolean, signal?: AbortSignal) {
  const detail = await sessionStore.getSessionDetail(app, session, signal)
  if (!owns()) return false
  displayStoredMessages(app, session, publicationView(detail.events, detail.presentation_order))
  displayedHistoryIdentity = { app, session }
  await scrollToBottom()
  return owns()
}

function needsTerminalJournal(run: SessionRun | null): run is SessionRun & { status: 'FAILED' | 'CANCELLED' | 'INTERRUPTED' } {
  // Stop/restart and provider failures can leave partials only in the journal.
  // A terminal record is not a completed response; replay is read-only.
  return !!run && run.last_seq > 0 && (run.status === 'CANCELLED' && run.error_code === 'RUN_CANCELLED'
    || run.status === 'INTERRUPTED' && run.error_code === 'RUNTIME_INTERRUPTED' || run.status === 'FAILED' && (
    run.error_code === 'ACP_PROMPT_INTERRUPTED'
    || run.error_code === 'RUN_FAILED'
    || run.error_code === 'RUN_ENDED_WITHOUT_FINAL'
  ))
}

function savedCanonicalKey(event: AgentEvent): string | undefined {
  if (!event.id || event.author === 'user' || event.partial || event.internal || event.synthetic
    || event.host_publication || event.error_code || !event.content?.parts?.length
    || event.content.parts.some(part => part.function_call || part.function_response)) return
  return JSON.stringify([event.invocation_id ?? '', event.author ?? '', event.branch ?? null, event.id])
}

/** Terminal recovery keeps displayed history until the complete exact Run batch is ready. */
async function restoreTerminalHistory(app: string, session: string, run: SessionRun, detail: SessionDetail,
  owns: () => boolean, signal?: AbortSignal, existing?: RunSnapshotPage) {
  const scoped = (record: SessionRun) => (record.session_id == null || record.session_id === session)
    && (record.session_user == null || record.session_user === SESSION_USER_ID)
  const sameScope = (actual: SessionRun, expected: SessionRun) =>
    (['session_app', 'session_user', 'session_id'] as const).every(key => expected[key] == null || actual[key] === expected[key])
  const coversTerminal = (snapshot: RunSnapshotPage) => snapshot.run.run_id === run.run_id
    && scoped(run) && scoped(snapshot.run) && sameScope(snapshot.run, run)
    && needsTerminalJournal(snapshot.run) && snapshot.through_seq === snapshot.run.last_seq
    && snapshot.through_seq >= run.last_seq
  // Pagination freezes event high-water, not Run status. A later page can say
  // FAILED while its fixed cursor still predates the final Owner text/error.
  const snapshot = existing && coversTerminal(existing) ? existing
    : await sessionStore.getRunSnapshot(app, session, run.run_id, signal)
  if (!owns()) return
  if (!coversTerminal(snapshot)) throw new Error('Incomplete terminal Run snapshot')
  const fixed = createRunResponse(app, run.started_at, true)
  fixed.snapshotPlacements = []
  fixed.savedCanonicalKeys = new Set(detail.events.map(savedCanonicalKey).filter((key): key is string => key !== undefined))
  try {
    for (const item of snapshot.events) consumeRunEvent(fixed, item.event)
    // Keep the batch owner until asynchronous exact-prefix verification settles.
    await Promise.all(fixed.snapshotPlacements)
    if (!owns()) return
    displayStoredMessages(app, session, publicationView(detail.events, detail.presentation_order),
      snapshot.run.invocation_id ?? run.invocation_id ?? undefined)
    displayedHistoryIdentity = { app, session }
    publishRunReplies(fixed, snapshot.events)
    finishRunResponse(fixed, true)
  } finally {
    fixed.snapshotPlacements = undefined
    fixed.savedCanonicalKeys = undefined
    if (activeRun === fixed) activeRun = null
  }
  await scrollToBottom()
}

interface RunRenderState {
  responseIdx: number
  responseMessage: ChatMsg
  currentPartialText: string
  /** partial reasoning chunks received for the current event (deduplicated against the final event like the text) */
  currentPartialThought: string
  /** the visible reply currently ends in a typed thought channel */
  openThought: boolean
  receivedText: boolean
  batchMessage?: ChatMsg
  replies?: RunRenderState[]
  scopes?: Map<string, RunRenderState>
  tracker?: ReplySourceTracker
  stream?: string
  sharedWith?: RunRenderState
  referenceScope?: string
  publication?: boolean
  independent?: boolean
  primaryInvocationId?: string
  scopePrefix?: string
  targets?: Map<string, { event: AgentEvent; state: RunRenderState }>
  pendingPublications?: { event: AgentEvent; state: RunRenderState }[]
  /** Only a failed snapshot batch waits for these; live runs retain no task list. */
  snapshotPlacements?: Promise<void>[]
  /** Failed-history display prefers an already saved final only at this exact event/reply identity. */
  savedCanonicalKeys?: Set<string>
  renderEpoch?: number
  ownerAuthor?: string
  ownerStream?: string
  author?: string
  branch?: string | null
  finished?: boolean
  bindingKey?: string
  toolSeen?: Set<string>
  toolMessages?: ToolMessage[]
  pendingToolStreams?: Set<string>
  postToolCanonicalIds?: Set<string>
  toolResponseActive?: boolean
  toolPrefixText?: string
  toolPrefixThought?: string
}

function visualReply(state: RunRenderState): RunRenderState { return state.sharedWith ?? state }
function runMessage(state: RunRenderState): ChatMsg | undefined {
  const display = visualReply(state)
  return display.batchMessage ?? messages.value[display.responseIdx]
}

let renderTurnSerial = 0
function createRunResponse(author: string, startedAt?: number, batch = false): RunRenderState {
  const response: ChatMsg = {
    type: 'agent',
    author,
    text: '',
    streaming: true,
    referenceScope: `live:${++renderTurnSerial}`,
    timestamp: startedAt ?? Math.floor(Date.now() / 1000),   // doc 100: the turn starts when it was sent (a replayed run: its recorded start)
  }
  if (!batch) messages.value.push(response)
  const state: RunRenderState = {
    responseIdx: batch ? messages.value.length : messages.value.length - 1,
    responseMessage: response,
    currentPartialText: '',
    currentPartialThought: '',
    openThought: false,
    receivedText: false,
    ...(batch ? { batchMessage: response } : {}),
  }
  state.replies = [state]
  state.scopes = new Map()
  state.tracker = new ReplySourceTracker()
  state.scopePrefix = response.referenceScope
  state.targets = new Map()
  state.pendingPublications = []
  state.toolSeen = new Set()
  state.toolMessages = []
  state.pendingToolStreams = new Set()
  state.postToolCanonicalIds = new Set()
  state.renderEpoch = historyRequestEpoch
  state.ownerAuthor = author
  activeRun = state   // doc 58 A1
  activeRunStartedAt = startedAt === undefined ? Date.now() : startedAt * 1000
  return state
}

function appendRunText(state: RunRenderState, rawText: string, event: AgentEvent, thought = false) {
  if (!rawText) return
  const display = visualReply(state)
  const response = runMessage(state)
  if (!response) return
  const followStream = !state.batchMessage && isChatNearBottom()
  response.author = event.author || response.author
  response.timestamp ??= event.timestamp
  if (event.timestamp) response.endTimestamp = event.timestamp   // doc 55: keeps moving until the run ends
  appendMessageText(response, rawText, thought, state.bindingKey)
  receivedMessageObjects.add(toRaw(response))
  display.openThought = thought
  state.receivedText = true
  display.receivedText = true
  if (followStream) scrollToBottom()
}

function placeInlinePublication(owner: RunRenderState, publication: { event: AgentEvent; state: RunRenderState },
  target: { event: AgentEvent; state: RunRenderState }) {
  const response = runMessage(publication.state)
  if (!response || response !== runMessage(target.state) || publication.state.referenceScope !== target.state.referenceScope) return
  const context = { agentName: sessionStore.currentApp, sessionId: sessionStore.currentSessionId, runId: activeRunId.value }
  const pending = inlineRefPlacement(target.event, publication.event, context).then(placement => {
    // A completed snapshot or identity change owns a different message object.
    if (!placement || activeRun !== owner || owner.renderEpoch !== historyRequestEpoch || stopping.value || stopPending.value
      || sessionStore.currentApp !== context.agentName || sessionStore.currentSessionId !== context.sessionId
      || (!messages.value.includes(response) && !(activeRun === owner && visualReply(publication.state).batchMessage === response))
      || runMessage(publication.state) !== response || runMessage(target.state) !== response) return
    const previous = response.referencePlacements ?? []
    if (!previous.some(p => p.beforeFile === placement.beforeFile && sourceKey(p.source.cache_name, p.source) === sourceKey(placement.source.cache_name, placement.source)
      && p.files.join('\n') === placement.files.join('\n'))) response.referencePlacements = [...previous, placement]
  })
  owner.snapshotPlacements?.push(pending)
}

function consumeRunEvent(owner: RunRenderState, event: AgentEvent) {
  if (event.recovery) {
    activeRecovery.value = event.recovery
    activeRecoveryAt.value = Date.now()
    return
  }
  if (event.internal || event.synthetic) return
  event = canonicalToolEvent(event)
  // Legacy missing ids retain the same first-invocation normalization used by
  // the source tracker. Tool phases belong to this author/branch, not the Run.
  owner.primaryInvocationId ??= event.invocation_id
  const invocation = !event.invocation_id || event.invocation_id === owner.primaryInvocationId ? 'active-run' : event.invocation_id
  const stream = replyStreamKey({ ...event, invocation_id: invocation })
  const tools = toolMessages(event, owner.toolSeen!)
  if (owner.batchMessage) owner.toolMessages!.push(...tools)
  else if (activeRun === owner && owner.renderEpoch === historyRequestEpoch) messages.value.push(...tools)
  const includesTool = hasToolParts(event)
  if (tools.length) owner.pendingToolStreams!.add(stream)
  // Keep prior text for a full-workflow replay, while remembering that the
  // next model response may legitimately be a final-only continuation.
  if (includesTool && !event.reasoning?.text && !event.error_message
    && !event.content?.parts?.some(part => part.text)) return
  // Legacy partials may omit the first invocation's id. Explicit later ids keep
  // their own reply/source scope within the same durable run.
  const binding = owner.tracker!.accept({ ...event, ...(includesTool ? { partial: true } : {}), invocation_id: invocation,
    ...(event.host_publication ? { host_publication: { ...event.host_publication,
      invocation_id: event.host_publication.invocation_id === event.invocation_id ? invocation : event.host_publication.invocation_id } } : {}) })
  if (!binding) return
  let state = owner.scopes!.get(binding.key)
  if (!state) {
    // Publications keep their own source/buffers. Compatible canonical text may
    // share a visible message while model replies keep independent dedup state.
    const compatible = [...owner.replies!].reverse().find(reply => {
      const response = runMessage(reply)
      return !reply.independent && !binding.independent && reply.stream === binding.stream && response && (reply.referenceScope === binding.referenceScope
        && (binding.publication || reply.publication) && compatibleSource(response.engineSource, binding.source)
        || response.engineSource === undefined && binding.source === undefined && !refsInMessage(response).length)
    })
    if (owner.scopes!.size === 0) state = owner
    else {
      const response: ChatMsg = { type: 'agent', author: event.author || '?', text: '', streaming: true,
        timestamp: event.timestamp ?? runMessage(owner)?.timestamp, referenceScope: `${owner.scopePrefix}:${binding.referenceScope}` }
      const batched = !!owner.batchMessage
      state = { responseIdx: batched ? -1 : messages.value.length, responseMessage: response,
        renderEpoch: owner.renderEpoch, currentPartialText: '', currentPartialThought: '',
        openThought: false, receivedText: false, ...(batched ? { batchMessage: response } : {}) }
      if (compatible) { state.sharedWith = visualReply(compatible); delete state.batchMessage }
      else if (!batched) messages.value.push(response)
      owner.replies!.push(state)
    }
    state.stream = binding.stream
    state.bindingKey = binding.key
    state.author = event.author
    state.branch = event.branch ?? null
    state.referenceScope = binding.referenceScope
    state.publication = binding.publication
    state.independent = binding.independent
    const response = runMessage(state)
    if (response) response.referenceScope = `${owner.scopePrefix}:${binding.referenceScope}`
    owner.scopes!.set(binding.key, state)
  }
  const response = runMessage(state)
  state.finished = binding.finished
  if (!binding.publication && event.author === owner.ownerAuthor && (event.branch ?? null) === null) owner.ownerStream ??= binding.stream
  if (binding.source !== undefined && response) response.engineSource = binding.source
  if (event.host_publication?.kind === 'engine_canonical_supplement') {
    for (const part of event.content?.parts || []) if (part.text) appendRunText(state, part.text, event)
    const publication = { event, state }
    const target = owner.targets!.get(event.host_publication.target_event_id ?? '')
    if (target) placeInlinePublication(owner, publication, target)
    else owner.pendingPublications!.push(publication)
    notificationMaterialRendered(owner, event, state, response)
    return  // Independent source: never clear or reconcile the original ACP buffers.
  }
  const canonicalId = !event.partial && !includesTool && !event.host_publication && event.id
    && event.content?.parts?.some(part => part.text) ? JSON.stringify([binding.stream, event.id]) : undefined
  if (canonicalId && owner.postToolCanonicalIds!.has(canonicalId)) {
    // Source metadata/conflicts have already been checked above. A replayed
    // event must not append its canonical body or consume a newer tool phase.
    notificationMaterialRendered(owner, event, state, response)
    return
  }
  const canonicalKey = savedCanonicalKey(event)
  if (canonicalKey && owner.savedCanonicalKeys?.has(canonicalKey) && response) {
    // A saved canonical can rewrite its streamed prefix. For this failed batch
    // only, replace this reply's display fragments, retaining sibling replies
    // and Host publication boundaries. The tracker has already checked every
    // partial/canonical source; a conflict remains null and cannot read files.
    response.textParts = (response.textParts ?? []).filter(part => part.boundary !== state.bindingKey)
    response.text = response.textParts.filter(part => !part.thought).map(part => part.text).join('')
    state.currentPartialText = ''
    state.currentPartialThought = ''
    state.toolPrefixText = ''
    state.toolPrefixThought = ''
  }
  const parts = event.content?.parts || []
  const startsToolResponse = !includesTool && !event.host_publication
    && (!!event.reasoning?.text || parts.some(part => part.text))
    && owner.pendingToolStreams!.delete(binding.stream)
  if (startsToolResponse) {
    state.toolResponseActive = true
    if (event.partial) {
      // New-round chunks reconcile with their own final, not the pre-tool
      // response. Previously rendered text/source bindings remain untouched.
      state.toolPrefixText = (state.toolPrefixText ?? '') + state.currentPartialText
      state.toolPrefixThought = (state.toolPrefixThought ?? '') + state.currentPartialThought
      state.currentPartialText = ''
      state.currentPartialThought = ''
    }
  }
  if (event.reasoning?.text) appendRunText(state, event.reasoning.text, event, true)
  const thoughtText = parts.filter(part => part.thought === true).map(part => part.text || '').join('')
  const plainText = parts.filter(part => part.thought !== true).map(part => part.text || '').join('')
  if (event.partial) {
    // Keep typed part order even when an adapter batches multiple channels.
    state.currentPartialThought += thoughtText
    state.currentPartialText += plainText
    for (const part of parts) if (part.text) appendRunText(state, part.text, event, part.thought === true)
  } else if (state.currentPartialThought || state.currentPartialText
    || state.toolResponseActive && (state.toolPrefixText || state.toolPrefixThought)) {
    // the final event replays everything that streamed: append only what the partial chunks did not carry
    // doc 67 §6: reconcile by overlap — a replay adds its remainder, a continuation is added whole (prefix-only matching
    // dropped continuations and left references truncated on the live page: cache/30)
    const thoughtPrefix = state.toolResponseActive && state.toolPrefixThought
      && thoughtText.startsWith(state.toolPrefixThought + state.currentPartialThought)
      ? state.toolPrefixThought + state.currentPartialThought : state.currentPartialThought
    const textPrefix = state.toolResponseActive && state.toolPrefixText
      && plainText.startsWith(state.toolPrefixText + state.currentPartialText)
      ? state.toolPrefixText + state.currentPartialText : state.currentPartialText
    let skippedThought = thoughtText.length - remainingAfterPartial(thoughtPrefix, thoughtText).length
    let skippedText = plainText.length - remainingAfterPartial(textPrefix, plainText).length
    if (includesTool || startsToolResponse) {
      // A tool's display body can be an independent continuation, rather than
      // an ACP final snapshot. The next model response has the same distinction.
      if (thoughtText && !thoughtPrefix.includes(thoughtText) && skippedThought === thoughtText.length) skippedThought = 0
      if (plainText && !textPrefix.includes(plainText) && skippedText === plainText.length) skippedText = 0
    }
    if (includesTool) {
      state.currentPartialThought += thoughtText.slice(skippedThought)
      state.currentPartialText += plainText.slice(skippedText)
    }
    for (const part of parts) {
      if (!part.text) continue
      const thought = part.thought === true
      const skipped = Math.min(part.text.length, thought ? skippedThought : skippedText)
      if (thought) skippedThought -= skipped
      else skippedText -= skipped
      appendRunText(state, part.text.slice(skipped), event, thought)
    }
  } else {
    for (const part of parts) if (part.text) appendRunText(state, part.text, event, part.thought === true)
    if (includesTool) {
      state.currentPartialThought = thoughtText
      state.currentPartialText = plainText
    }
  }
  if (!event.partial && !includesTool) {
    if (state.toolResponseActive && canonicalId) {
      owner.postToolCanonicalIds!.add(canonicalId)
      state.toolResponseActive = false
      state.toolPrefixText = ''
      state.toolPrefixThought = ''
    }
    state.currentPartialText = ''
    state.currentPartialThought = ''
    if (event.id && parts.length && !parts.some(p => p.function_call || p.function_response)) {
      const target = { event, state }
      owner.targets!.set(event.id, target)
      const pending = owner.pendingPublications!.filter(p => p.event.host_publication?.target_event_id === event.id)
      owner.pendingPublications = owner.pendingPublications!.filter(p => p.event.host_publication?.target_event_id !== event.id)
      for (const publication of pending) placeInlinePublication(owner, publication, target)
    }
  }
  if (event.error_message) appendRunText(state, event.error_message, event)
  notificationMaterialRendered(owner, event, state, response)
}

function notificationMaterialRendered(owner: RunRenderState, event: AgentEvent, state: RunRenderState, response?: ChatMsg) {
  if (!response || (!owner.batchMessage && !messages.value.includes(response))
    || activeRun !== owner || owner.renderEpoch !== historyRequestEpoch || !event.id || event.partial
    || event.internal || event.synthetic || event.author === 'user'
    || !event.content?.parts?.some(part => part.text && part.thought !== true)) return
  const body = event.content.parts.filter(part => part.thought !== true).map(part => part.text ?? '').join('')
  const represented = response.textParts
    ? response.textParts.filter(part => !part.thought && part.boundary === state.bindingKey).map(part => part.text).join('')
    : response.text
  // The existing live merge may retain a streamed prefix instead of an unrelated
  // final rewrite. Such a final has not actually replaced its OOB body here.
  if (!body || !represented.includes(body)) return
  renderedNotificationEvents.add(event)
  if (!owner.batchMessage) retireRenderedNotifications(owner, [event])
}

function retireRenderedNotifications(owner: RunRenderState, events: Iterable<AgentEvent>) {
  if (activeRun !== owner || owner.renderEpoch !== historyRequestEpoch) return
  const scope = notificationScope()
  function* coverage(): Generator<NotificationCoverage> {
    for (const event of events) {
      if (!event.id || !renderedNotificationEvents.has(event)) continue
      notificationTracker.seed(scope, [event.id])
      yield { id: event.id, author: event.author }
    }
  }
  const result = notificationHistory.retire(scope, messages.value, coverage())
  if (!result.removed.length) return
  messages.value = result.messages
  // Rendering indices refer to the same authoritative objects after removal.
  for (const reply of new Set((owner.replies ?? [owner]).map(visualReply))) {
    reply.responseIdx -= result.removed.filter(index => index < reply.responseIdx).length
  }
}

function finishRunResponse(state: RunRenderState, owned: boolean) {
  // Stop can settle after a different history load has attached the same Run.
  // Its old array indices never acquire the new renderer's message objects.
  if (state.renderEpoch !== historyRequestEpoch) return
  if (activeRun === state) activeRun = null   // doc 58 A1
  const replies = new Set((state.replies ?? [state]).map(visualReply))
  for (const reply of [...replies].sort((a, b) => b.responseIdx - a.responseIdx)) finishReplyResponse(reply, owned)
}

function finishReplyResponse(state: RunRenderState, owned: boolean) {
  const response = messages.value[state.responseIdx]
  if (!response || toRaw(response) !== state.responseMessage) return
  state.openThought = false
  response.streaming = false
  response.endTimestamp ??= Math.floor(Date.now() / 1000)
  if (!owned) return
  if (sseError.value && !state.receivedText) {
    response.type = 'error'
    response.author = 'system'
    response.text = sseError.value
    state.receivedText = true
  }
  if (!state.receivedText) messages.value.splice(state.responseIdx, 1)
}

function publishRunReplies(state: RunRenderState, snapshotEvents: Array<{ event: AgentEvent }>) {
  for (const reply of state.replies ?? [state]) {
    if (!reply.batchMessage) continue
    reply.responseIdx = messages.value.length
    messages.value.push(reply.batchMessage)
    delete reply.batchMessage
  }
  messages.value.push(...(state.toolMessages ?? []))
  state.toolMessages = []
  function* events() { for (const item of snapshotEvents) yield item.event }
  retireRenderedNotifications(state, events())
}

function autoResize() {
  const el = inputRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 150) + 'px'
}

function onInputKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  void onSubmit()
}

// doc 107 (user 「去按钮 … 输入框为空」): the decision card has no buttons and nothing pre-fills the reply box. While the newest
// reply waits for a gate answer the box carries no hint text either - the human types the number, the label or their own words
// (Axiom 0: a recommendation is never a choice).
const gateAwaiting = computed(() => {
  if (isStreaming.value) return false
  const last = messages.value[messages.value.length - 1]
  if (!last || last.type !== 'agent') return false
  let open = false
  for (const seg of splitMessageContent(last.text, last.textParts)) {
    if (seg.kind === 'block' && (seg.block.type === 'ended' || seg.block.type === 'final')) return false   // the run went on past the gate
    if (seg.kind === 'ref' && (seg.file === 'ended.txt' || seg.file === 'final_answer.txt')) return false
    if (seg.kind === 'report' && seg.field === 'gate') open = true
    if (seg.kind === 'block' && seg.block.type === 'gate') open = true
    if (seg.kind === 'ref' && seg.file.startsWith('menu.')) {
      const block = refBlocks.value.get(refKey(seg.cache, seg.file, selectorFor(seg.cache, last.engineSource)))
      open = !block?.read_only && (!block?.gate_state || block.gate_state === 'WAITING_USER')
    }
  }
  return open
})

async function onSubmit() {
  const text = inputText.value.trim()
  const requestApp = agentStore.currentAgent
  const requestSession = sessionStore.currentSessionId
  if (!text || !requestApp || !requestSession) return
    if (isRunActive.value) {
      stoppedNotice.value = '本回合仍在收尾，暂不能发送；输入已保留，请等待发送按钮恢复。'
      return
    }
  // Keep the composer available for drafts; only an explicit send returns focus.
  inputRef.value?.focus({ preventScroll: true })
  adoptMessageIdentity(requestApp, requestSession)
  cancelHistoryLoad()
  const submission = ++submissionEpoch
  const activation = initializationEpoch
  const responseScopeEpoch = stopScopeEpoch
  const responseEpoch = historyRequestEpoch
  const ownsIdentity = () => (
    agentStore.currentAgent === requestApp
    && sessionStore.currentSessionId === requestSession
  )

  inputText.value = ''
  activeRecovery.value = null
  activeRecoveryAt.value = null
  stoppedNotice.value = null
  historyRefreshNotice.value = null
  recoveredRunStatus.value = null
  recoveredRunErrorCode.value = null
  recoveredFunctionalStatus.value = null
  recoveredFunctionalErrorCode.value = null
  if (inputRef.value) inputRef.value.style.height = 'auto'
  const now = Date.now() / 1000
  const userMessage: ChatMsg = { type: 'user', author: 'You', text, timestamp: now }
  receivedMessageObjects.add(userMessage)
  messages.value.push(userMessage)

  const streamState = createRunResponse(requestApp)
  const ownsResponseLease = () => chatViewActive && initializationEpoch === activation
    && submissionEpoch === submission && responseScopeEpoch === stopScopeEpoch
    && ownsIdentity() && historyRequestEpoch === responseEpoch
  const ownsResponse = () => ownsResponseLease()
    && (activeRun === null || activeRun === streamState)
  void scrollToBottom()

  const requestStillOwned = await sendMessage(
    requestApp,
    'default',
    requestSession,
    text,
    (event: AgentEvent) => {
      if (!ownsIdentity()) return
      consumeRunEvent(streamState, event)
    }
  )

  if (!requestStillOwned || !ownsIdentity()) {
    if (ownsIdentity()) finishRunResponse(streamState, false)
    return
  }
  finishRunResponse(streamState, true)

  // Sidebar timestamps are auxiliary. Their failure must not prevent this
  // Send's authoritative Run/history reconciliation or escape to Vue.
  let auxiliaryRefreshNotice: string | null = null
  let auxiliaryOwned = true
  let ownsSelection = false
  let selectionCommit: { sessionId: string | null } | null = null
  // Only an explicitly attributed store commit may transfer the request to
  // its own selected scope. External switches, including synchronous ABA,
  // expire it immediately; another store consumer keeps its own operation.
  const stopAuxiliaryScope = watch([
    () => agentStore.currentAgent,
    () => sessionStore.currentSessionId,
  ], ([app, session]) => {
    if (selectionCommit && app === requestApp && session === selectionCommit.sessionId) {
      selectionCommit = null
      ownsSelection = true
    } else auxiliaryOwned = false
  }, { flush: 'sync' })
  const ownsAuxiliary = () => auxiliaryOwned && chatViewActive
    && initializationEpoch === activation && submissionEpoch === submission
    && (ownsSelection || ownsResponse())
  try {
    await sessionStore.loadSessions(requestApp, ownsAuxiliary, (sessionId, commit) => {
      if (!ownsAuxiliary()) return
      selectionCommit = { sessionId }
      try { commit() } finally { selectionCommit = null }
    })
  } catch (error) {
    if (!ownsResponseLease()) return
    auxiliaryRefreshNotice = `会话列表暂未刷新；已收到的内容保留。${error instanceof Error ? error.message : String(error)}`
    historyRefreshNotice.value = auxiliaryRefreshNotice
  } finally {
    stopAuxiliaryScope()
  }
  if (!ownsResponse()) return
  try {
    const [latestRun] = await sessionStore.listSessionRuns(
      requestApp,
      requestSession,
      1,
    )
    if (ownsResponse() && latestRun) {
      if (latestRun.run_id !== observedRunId.value && ['STARTING', 'RUNNING'].includes(latestRun.status)) {
        // Knowing another page's Run id is not observing it. Let discovery
        // obtain its own current Session/history lease and attach with GETs.
        runDiscovery?.invalidate(latestRun.run_id)
        return
      }
      observedRunId.value = latestRun.run_id
      recoveredRunStatus.value = latestRun.status
      recoveredRunErrorCode.value = latestRun.error_code ?? null
      recoveredFunctionalStatus.value = latestRun.functional_status
      recoveredFunctionalErrorCode.value = latestRun.functional_error_code
      if (!['STARTING', 'RUNNING'].includes(latestRun.status)) {
          if (activeRunId.value === latestRun.run_id) cancelSSE()
          if (needsTerminalJournal(latestRun)) {
            const detail = await sessionStore.getSessionDetail(requestApp, requestSession)
            if (!ownsResponse()) return
            // The reconstruction creates its own batch owner. The same Send
            // lease still guards it; a new Send/history/identity advances it.
            await restoreTerminalHistory(requestApp, requestSession, latestRun, detail, ownsResponseLease)
          } else if (await showStoredHistory(requestApp, requestSession, ownsResponse)) {
            if (ownsResponse() && activeRunId.value === latestRun.run_id) cancelSSE()
            if (ownsResponse() && latestRun.status === 'COMPLETED') sseError.value = null
          }
      }
    }
  } catch (error) {
    if (ownsResponseLease()) {
      // Never replace received text with a failed metadata/recovery request.
      const notice = `运行状态暂未刷新，可刷新页面重试；已收到的内容保留。${error instanceof Error ? error.message : String(error)}`
      historyRefreshNotice.value = auxiliaryRefreshNotice ? `${auxiliaryRefreshNotice}\n${notice}` : notice
    }
  }

}

async function onAgentChange() {
  cancelSSE()
  agentStore.selectAgent(agentSelect.value)
  messages.value = []
  displayedHistoryIdentity = null
  sessionStore.selectSession(null)  // reset so loadSessions auto-selects
  await sessionStore.loadSessions(agentSelect.value)
}

async function scrollToBottom() {
  await nextTick()
  if (chatContainer.value) {
    chatContainer.value.scrollTop = chatContainer.value.scrollHeight
  }
}

function isChatNearBottom() {
  const element = chatContainer.value
  if (!element) return true
  return element.scrollHeight - element.scrollTop - element.clientHeight <= 96
}
</script>

<template>
  <div class="chat-layout">
    <!-- Session sidebar -->
    <div class="chat-sidebar" :class="{ collapsed: sidebarCollapsed }">
      <div class="sidebar-header">
        <template v-if="!sidebarCollapsed">
          <button class="theme-toggle" @click="toggleTheme" :title="theme === 'dark' ? 'Switch to light' : 'Switch to dark'">
            {{ theme === 'dark' ? '☀️' : '🌙' }}
          </button>
          <a href="https://www.soulbot.dev" target="_blank" rel="noopener noreferrer" class="logo-link"><span class="logo">SoulBot.dev</span></a>
          <span class="version">WebUI</span>
          <span v-if="cliLabel" class="cli-badge" :title="`Backend CLI: ${agentStore.cliName}`">{{ cliLabel }}</span>
        </template>
        <button class="sidebar-collapse-btn" @click="sidebarCollapsed = !sidebarCollapsed" :title="sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'">
          {{ sidebarCollapsed ? '»' : '«' }}
        </button>
      </div>
      <template v-if="!sidebarCollapsed">
        <div class="agent-select-row">
          <span class="label">Agent</span>
          <select v-model="agentSelect" @change="onAgentChange" class="agent-select">
            <option v-for="a in agentStore.agents" :key="a" :value="a">{{ a }}</option>
          </select>
        </div>
        <SessionList />
      </template>
    </div>

    <!-- Chat main area -->
    <div class="chat-main">
      <div v-if="bundleOutdated" class="bundle-banner" role="status" data-testid="bundle-banner">
        界面代码已更新，当前页面仍在运行旧版本：
        <button type="button" class="bundle-reload" @click="reloadBundle">刷新页面</button>
      </div>
      <div class="chat-messages" ref="chatContainer">
        <template v-for="row in displayMessages" :key="row.key">
        <ToolActivityCard v-if="row.kind === 'tools'" :group="row" />
        <ChatMessage v-else
          v-for="{ message: msg, index: idx } in [row]"
          :key="idx"
          :type="msg.type"
          :author="msg.author"
          :text="msg.text"
          :tool-name="msg.toolName"
          :tool-payload="msg.toolPayload"
          :text-parts="msg.textParts"
          :streaming="msg.streaming"
          :timestamp="msg.timestamp"
          :end-timestamp="msg.endTimestamp"
          :summary="msg.summary"
          :answerable="!isStreaming && msg.type === 'agent' && idx === messages.length - 1"
          :verify-map="verifyMap"
          :verify-source="engineVerifySource"
          :ref-blocks="refBlocks"
          :ref-issues="refIssues"
          :engine-source="msg.engineSource"
          :hidden-ref-keys="hiddenReferences[idx]"
          :explicit-ref-keys="explicitReferences[idx]"
          :reference-placements="msg.referencePlacements"
          :live-cache="liveCache"
        />
        </template>
        <div v-if="messages.length === 0" class="chat-empty">
          Start a conversation...
        </div>
      </div>

      <div v-if="sseError" class="chat-error" role="alert" data-testid="stream-connection-error">{{ sseError }}</div>
      <div v-if="historyRefreshNotice" class="chat-error" role="status" data-testid="history-refresh-error">{{ historyRefreshNotice }}</div>
      <!-- bottom bar (doc 52): one persistent line — run status / recovery notice on the left, the engine dialog button on the right -->
      <div class="status-bar" :class="{ streaming: isStreaming }" role="status" aria-live="polite" data-testid="status-bar">
        <span v-if="isStreaming" class="run-status-pulse" aria-hidden="true"></span>
        <span v-if="isStreaming" class="run-status-text">{{ streamStatusText }}</span>
        <span v-else-if="observationPaused" class="run-status-text run-recovery-status" data-testid="run-observation-unknown">{{ runState === 'unknown' ? '运行状态未确认；观察已暂停，可停止运行或恢复观察。' : '运行仍在进行；观察已暂停，可停止运行或恢复观察。' }}</span>
        <span v-else-if="historyLoading" class="run-status-text">正在加载已保存的记录…</span>
        <span v-else-if="stoppedNotice" class="run-status-text run-stopped-status" data-testid="stopped-notice">{{ stoppedNotice }}</span>
        <span v-else-if="recoveredRunNotice" class="run-status-text run-recovery-status" :title="recoveredRunNotice">{{ recoveredRunNotice }}</span>
        <span v-else class="run-status-text status-idle">{{ idleStatusText }}</span>
        <button
          v-if="isRunActive"
          type="button"
          class="btn-stop"
          data-testid="btn-stop"
          title="Stop the current request"
          :disabled="stopping || stopPending"
          @click="stopCurrentRun"
        >
          Stop
        </button>
        <button
          v-if="observationPaused"
          type="button"
          class="btn-stop-retry"
          data-testid="btn-resume-observation"
          title="仅恢复原运行的观察，不发送新消息"
          :disabled="historyLoading || stopping"
          @click="resumeObservation"
        >恢复观察</button>
        <button
          v-if="showStopRetry"
          type="button"
          class="btn-stop-retry"
          data-testid="btn-retry-stop"
          title="仅重试停止原运行，不发送新消息或重新连接"
          :disabled="retryStopping"
          @click="retryStop"
        >重试停止</button>
        <button type="button" class="engine-open-btn" data-testid="engine-open" :title="engineButtonTitle" @click="engineOpen = true">
          引擎视图<span v-if="engineBadge" class="engine-badge" :class="engineBadge.cls" data-testid="engine-badge">{{ engineBadge.text }}</span>
        </button>
      </div>

      <!-- Execute Engine B-mode view (doc 01 §6.3) in a dialog: authoritative blocks from _public/ and the evidence ledger -->
      <div v-show="engineOpen" class="engine-modal-backdrop" data-testid="engine-modal" @click.self="engineOpen = false">
        <div class="engine-modal" role="dialog" aria-modal="true" aria-label="引擎视图">
          <header class="engine-modal-head">
            <span class="engine-modal-title">引擎视图 · 引擎写出的权威块与证据链</span>
            <button type="button" class="engine-modal-close" data-testid="engine-close" title="关闭（Esc）" @click="engineOpen = false">✕</button>
          </header>
          <EngineView
            embedded
            :app-name="sessionStore.currentApp"
            :session-id="sessionStore.currentSessionId"
            :active="isRunActive"
            :alert="mismatchCount"
            @blocks="onLiveBlocks"
            @state="engineState = $event"
          />
        </div>
      </div>

      <form class="chat-form" @submit.prevent="onSubmit">
        <textarea
          ref="inputRef"
          v-model="inputText"
          class="chat-input"
          :placeholder="gateAwaiting ? '' : 'Type a message...'"
          data-testid="chat-input"
          autocomplete="off"
          rows="1"
          @keydown="onInputKeydown"
          @input="autoResize"
        />
        <button type="submit" class="btn-send" :disabled="isRunActive || !inputText.trim()">
          {{ isRunActive ? '...' : 'Send' }}
        </button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.chat-layout {
  display: flex;
  flex: 1;
  overflow: hidden;
}

.chat-sidebar {
  width: var(--sidebar-width);
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--border);
  flex-shrink: 0;
  transition: width 0.2s ease;
}

.chat-sidebar.collapsed {
  width: auto;
}

.sidebar-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 12px;
  height: var(--header-height);
  background: var(--bg-secondary);
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

.sidebar-collapse-btn {
  background: none;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 4px 8px;
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
  color: var(--text-muted);
  margin-left: auto;
}

.sidebar-collapse-btn:hover {
  background: var(--bg-card);
  color: var(--text);
}

.sidebar-header .theme-toggle {
  background: none;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 4px 8px;
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
}

.sidebar-header .theme-toggle:hover {
  background: var(--bg-card);
}

.sidebar-header .logo-link {
  text-decoration: none;
  color: inherit;
}

.sidebar-header .logo {
  font-size: 14px;
  font-weight: 700;
  color: var(--accent);
}

.sidebar-header .version {
  font-size: 11px;
  color: var(--text-muted);
  padding: 1px 6px;
  background: var(--bg-card);
  border-radius: var(--radius-sm);
}

.agent-select-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-secondary);
}

.agent-select-row .label {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  color: var(--text-muted);
  flex-shrink: 0;
}

.agent-select {
  flex: 1;
  background: var(--bg-card);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 4px 8px;
  font-size: 12px;
}

.chat-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.bundle-banner {
  margin: 8px 12px 0;
  padding: 6px 10px;
  border: 1px solid var(--warning, #d9a400);
  border-radius: var(--radius, 8px);
  background: rgba(217, 164, 0, 0.12);
  font-size: 0.95rem;
}
.bundle-reload {
  margin-left: 6px;
  padding: 1px 10px;
  border: 1px solid var(--warning, #d9a400);
  border-radius: 999px;
  background: none;
  color: inherit;
  font: inherit;
  cursor: pointer;
}

.chat-messages {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.chat-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: 1;
  color: var(--text-muted);
  font-size: 14px;
}

.chat-error {
  padding: 8px 16px;
  background: #2a1a1a;
  color: var(--error);
  font-size: 12px;
  border-top: 1px solid var(--error);
}

.status-bar {
  min-height: 36px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 12px;
  color: var(--text-muted);
  background: var(--bg-secondary);
  border-top: 1px solid var(--border);
  font-size: 13px;
}

.run-recovery-status {
  color: var(--warning);
}

.run-stopped-status {
  color: var(--warning);
}

.status-idle { opacity: 0.8; }

.engine-open-btn {
  margin-left: auto;
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 10px;
  border: 1px solid var(--border, #666);
  border-radius: 999px;
  background: none;
  color: var(--text, inherit);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.engine-open-btn:hover { border-color: var(--accent, #4a90e2); }
.engine-badge {
  display: inline-block;
  min-width: 9px;
  height: 9px;
  border-radius: 999px;
  background: var(--text-muted, #999);
  color: #fff;
  font-size: 10px;
  line-height: 14px;
  text-align: center;
}
.engine-badge:not(:empty) { height: 14px; min-width: 14px; padding: 0 4px; }
.engine-badge.live { background: var(--accent, #4a90e2); animation: run-status-pulse 1.4s ease-in-out infinite; }
.engine-badge.completed { background: var(--success, #2e8b57); }
.engine-badge.failed, .engine-badge.abandoned { background: var(--warning, #d9a400); }
.engine-badge.waiting_user { background: var(--accent, #4a90e2); }
.engine-badge.stopped { background: var(--warning, #d9a400); }
.engine-badge.question { background: var(--accent, #4a90e2); }   /* alpha.105: a question waits for the human / the host waits for the supply */
.engine-badge.alert { background: var(--error, #d33); }

.engine-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.45);
}
.engine-modal {
  width: min(92vw, 1400px);
  height: 86vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg, #fff);
  color: var(--text, inherit);
  border: 1px solid var(--border, #444);
  border-radius: 10px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35);
}
.engine-modal-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border, #444);
}
.engine-modal-title { font-weight: 600; }
.engine-modal-close {
  margin-left: auto;
  border: 1px solid var(--border, #666);
  border-radius: 999px;
  background: none;
  color: inherit;
  font: inherit;
  padding: 0 8px;
  cursor: pointer;
}
.engine-modal .engine-view { flex: 1 1 auto; min-height: 0; }

.run-status-pulse {
  width: 8px;
  height: 8px;
  flex: 0 0 8px;
  border-radius: 50%;
  background: var(--accent);
  animation: run-status-pulse 1.4s ease-in-out infinite;
}

.run-status-text {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.btn-stop, .btn-stop-retry {
  min-width: 56px;
  min-height: 28px;
  flex: 0 0 auto;
  padding: 4px 10px;
  color: var(--error);
  background: transparent;
  border: 1px solid var(--error);
  border-radius: var(--radius);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}

.btn-stop:hover, .btn-stop-retry:hover {
  color: var(--bg);
  background: var(--error);
}

.btn-stop:disabled, .btn-stop-retry:disabled {
  color: var(--error);
  background: transparent;
  opacity: 0.6;
  cursor: default;
}

@keyframes run-status-pulse {
  0%, 100% { opacity: 0.35; }
  50% { opacity: 1; }
}

.chat-form {
  display: flex;
  padding: 12px;
  gap: 8px;
  background: var(--bg-secondary);
  border-top: 1px solid var(--border);
}

.chat-input {
  flex: 1;
  padding: 10px 14px;
  background: var(--bg-card);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  font-size: 14px;
  outline: none;
  font-family: var(--font);
  resize: none;
  overflow-y: auto;
  min-height: 40px;
  max-height: 150px;
  line-height: 1.4;
}
.chat-input:focus { border-color: var(--accent); }

.btn-send {
  padding: 10px 20px;
  background: var(--accent);
  color: var(--bg);
  border: none;
  border-radius: var(--radius);
  font-weight: 600;
  cursor: pointer;
  font-size: 14px;
  font-family: var(--font);
}
.btn-send:hover { background: var(--accent-hover); }
.btn-send:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
