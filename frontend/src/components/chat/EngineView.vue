<script setup lang="ts">
// Execute Engine B-mode view (04 series doc 01 §6.3 / doc 09 §2.2): the authoritative blocks the
// engine rendered into _public/, shown next to the raw ACP stream. Every card names its source
// file, sha256 prefix and write time; nothing here is composed by the model or by this component.
import { computed, onBeforeUnmount, provide, ref, watch } from 'vue'

import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import EngineBlockCard from '@/components/chat/EngineBlockCard.vue'
import { stoppedEndKey, useEngineStore, type EngineEndOperation, type EngineEndScope } from '@/stores/engine'
import { SESSION_USER_ID } from '@/stores/session'
import { isAbortError } from '@/composables/useApi'
import { createLatestRequestOwner, type RequestLease } from '@/composables/requestOwner'
import { finalAnswerBlock, parseEngineBlock } from '@/utils/engineBlocks'
import type { RunClock } from '@/utils/runClock'
import { getLocalStorage, setLocalStorage } from '@/utils/storage'
import { endedByHuman as isHumanEnded } from '@/utils/engineStatus'
import type { EngineBlock, EngineCatalogEntry, EngineRunSummary, EngineRunView, EngineSource } from '@/types'
import { REPORT_CONTEXT } from '@/utils/executionReport'
import { runKey } from '@/utils/engineSource'

const props = defineProps<{
  appName: string | null
  sessionId: string | null
  active: boolean
  /** chat cards of the newest reply whose text differs from the engine's file (doc 51): opens the view */
  alert?: number
  /** rendered inside the chat's engine dialog (doc 52): fill the container instead of the top-of-chat panel sizing */
  embedded?: boolean
}>()

export interface EngineViewState {
  runState: string | null
  functional: string | null
  active: boolean
  attention: string[]
  /** doc 58 A2: the engine's current node, and when it became current (client clock, ms). doc 176: `label` is the position the
   *  engine wrote on this node's own PLAN block ("3/8", "4.2", "engine") - never recomputed here, null until that block arrives */
  current: { name: string; visit: number; label: string | null } | null
  currentSince: number | null
  /** doc 176: the run clock - start (server ISO time), gate waiting so far, the closing wall time, and server minus client clock (ms) */
  timing: RunClock | null
  /** alpha.104 (doc 256 H6): the human stopped the run and it can still be resumed - the bar reads 已停止（可续跑）, not CANCELLED */
  stopped: boolean
  /** alpha.105 (doc 259, spec §3.3): the supply record and the open question, passed through from the host's run summary unchanged */
  supply: EngineRunSummary['supply'] | null
  question: EngineRunSummary['question'] | null
  termination?: EngineRunSummary['termination']
}

const emit = defineEmits<{ (e: 'blocks', blocks: EngineBlock[], cache: string | null, source?: EngineSource): void; (e: 'state', state: EngineViewState): void }>()
provide(REPORT_CONTEXT, computed(() => ({ app: props.appName, session: props.sessionId,
  source: view.value?.run?.source_id ? { cache_name: view.value.run.cache_name, source_id: view.value.run.source_id,
    trace_id: view.value.run.trace_id ?? undefined } : undefined })))

const POLL_MS = 2000
const COLLAPSED_KEY = 'soulbot:engineViewCollapsed'

const engineStore = useEngineStore()
// expanded by default (doc 52: the view lives in a dialog opened on demand); the toggle is remembered
const collapsed = ref(getLocalStorage(COLLAPSED_KEY) === 'true')
function toggleCollapsed() {
  collapsed.value = !collapsed.value
  setLocalStorage(COLLAPSED_KEY, String(collapsed.value))
}
const rawMode = ref(false)         // 原文: show the engine's block text exactly as written instead of the parsed card
const runs = ref<EngineRunSummary[]>([])
const selectedCache = ref<string | null>(null)
const view = ref<EngineRunView | null>(null)
const etag = ref<string | null>(null)
const loadError = ref<string | null>(null)
const loading = ref(false)
const pinned = ref(false)          // the viewer picked a run in the dropdown: do not auto-follow newer runs
let timer: ReturnType<typeof setInterval> | null = null
let ticks = 0
let epoch = 0
let controller: AbortController | null = null
const runListOwner = createLatestRequestOwner()
const RELIST_EVERY = 3             // while a turn streams, re-read the run list every N polls (a new cache appears late)

const hasIdentity = computed(() => Boolean(props.appName && props.sessionId))
const runActive = computed(() => Boolean(view.value?.active))
const shouldPoll = computed(() => hasIdentity.value && (props.active || runActive.value))

const catalogByName = computed<Record<string, EngineCatalogEntry>>(() => {
  const map: Record<string, EngineCatalogEntry> = {}
  for (const entry of view.value?.catalog ?? []) map[entry.name] = entry
  return map
})

const blocks = computed<EngineBlock[]>(() => view.value?.blocks ?? [])
const evidence = computed(() => view.value?.evidence ?? null)
// doc 56: the cache name travels with the blocks so the chat can pre-fill its reference cards from this live poll
watch(blocks, (list) => emit('blocks', view.value?.run?.read_only ? list.map(block => ({ ...block, read_only: true })) : list, view.value?.run?.cache_name ?? null,
  view.value?.run?.source_id ? { cache_name: view.value.run.cache_name, source_id: view.value.run.source_id,
    trace_id: view.value.run.trace_id ?? undefined } : undefined), { immediate: true })

/** reasons the view opens by itself: a broken ledger, a failed run, forwarded cards that differ from the engine's files */
const attention = computed(() => {
  const reasons: string[] = []
  if (evidence.value && !evidence.value.ok) reasons.push('账本链断裂')
  if (view.value?.run?.run_state === 'FAILED') reasons.push('运行失败')
  if ((props.alert ?? 0) > 0) reasons.push(`聊天区 ${props.alert} 块与引擎原文不一致`)
  return reasons
})
watch(attention, (reasons) => {
  if (reasons.length) collapsed.value = false
}, { immediate: true })
/** doc 58 A2: the current node and the moment it became current. doc 176: its position is read from the PLAN block the engine
 *  wrote for this very occurrence, so the bar and the block header can never disagree (the bar used to count catalog ordinals
 *  from zero over the top-level entries: "[13/12]") */
const currentNode = computed(() => {
  const cur = view.value?.run?.current
  if (!cur?.name) return null
  const visit = cur.visit ?? 1
  const plan = [...blocks.value].reverse().find(b => b.kind === 'plan' && b.node === cur.name && (b.visit ?? 1) === visit)
  // an engine node is always "[engine]" (final has no PLAN block at all); a business node waits for its PLAN - no count is derived here
  const fallback = catalogByName.value[cur.name]?.kind === 'engine' ? 'engine' : null
  return { name: cur.name, visit, label: plan ? parseEngineBlock(plan.text ?? '').positionLabel ?? fallback : fallback }
})
/** doc 176: server clock minus client clock, measured on every response that carries `server_time` */
const clockOffsetMs = ref(0)
const runTiming = computed<RunClock | null>(() => {
  const timing = view.value?.run?.timing
  if (!timing) return null
  return { startedAt: timing.started_at, humanWaitMs: timing.human_wait_ms ?? 0, wallMs: timing.wall_ms, clockOffsetMs: clockOffsetMs.value }
})
const currentSince = ref<number | null>(null)
watch(() => `${currentNode.value?.name ?? ''}#${currentNode.value?.visit ?? 0}`, key => { currentSince.value = key === '#0' ? null : Date.now() }, { immediate: true })
// the chat's bottom bar shows this state on the dialog button (doc 52) and as the progress line (doc 58 A2)
watch(() => [view.value?.run?.run_state ?? null, view.value?.run?.functional_execution_status ?? null, runActive.value, attention.value, currentNode.value, currentSince.value, runTiming.value, view.value?.run?.stopped ?? false,
  view.value?.run?.supply ?? null, view.value?.run?.question ?? null, view.value?.run?.termination ?? null] as const,
  ([runState, functional, active, reasons, current, since, timing, stopped, supply, question, termination]) => emit('state', { runState, functional, active, attention: reasons, current, currentSince: since, timing, stopped, supply, question, termination }), { immediate: true, deep: true })

/** alpha.104 (doc 255 final_plan Q15 甲, doc 256 H5/H6): the one write this view may do - end a run the human stopped, after a
 *  confirmation; the run can no longer be resumed, its committed nodes stay in the record. Shown only while no turn streams. */
const endConfirm = ref(false)
const localEnding = ref(false)
const syncingEnd = ref(false)
const endScope = computed<EngineEndScope | null>(() => {
  const selected = runs.value.find(run => runKey(run) === selectedCache.value)
  if (!props.appName || !props.sessionId || !selected) return null
  return { userId: SESSION_USER_ID, appName: props.appName, sessionId: props.sessionId,
    cacheName: selected.cache_name, sourceId: selected.source_id ?? null, traceId: selected.trace_id }
})
const endScopeKey = computed(() => endScope.value ? stoppedEndKey(endScope.value) : null)
const ending = computed(() => localEnding.value || syncingEnd.value
  || Boolean(endScope.value && engineStore.pendingStoppedEnd(endScope.value)))
let endOperation: { app: string; session: string; selection: string | null; epoch: number; tracked?: EngineEndOperation } | null = null
let endObserver: object | null = null
function releaseEndOwnership() {
  // This releases only the old view's controls, never an already sent action.
  endOperation = null
  localEnding.value = false
  syncingEnd.value = false
  endConfirm.value = false
}
watch(selectedCache, releaseEndOwnership, { flush: 'sync' })
watch(endScopeKey, (key, _previous, onCleanup) => {
  const scope = endScope.value
  const observer = {}, myEpoch = epoch
  endObserver = observer
  syncingEnd.value = false
  if (!key || !scope) return
  const owns = () => endObserver === observer && epoch === myEpoch && endScopeKey.value === key
    && props.appName === scope.appName && props.sessionId === scope.sessionId
  onCleanup(engineStore.subscribeStoppedEnd(scope, event => {
    if (!owns() || endOperation?.tracked === event.operation) return
    if (event.status === 'rejected') {
      loadError.value = event.error instanceof Error ? event.error.message : String(event.error)
      return
    }
    // A returning/remounted matching view owns a fresh GET, never the old
    // component's continuation. Other sessions and source selections stay free.
    syncingEnd.value = true
    void refresh().finally(() => { if (owns()) syncingEnd.value = false })
  }))
}, { immediate: true, flush: 'sync' })
const currentWritable = computed(() => !!view.value?.run && !view.value.run.read_only
  && runKey(view.value.run) === (runs.value.find(r => !r.read_only) ? runKey(runs.value.find(r => !r.read_only)!) : null))
async function endStoppedRun(): Promise<void> {
  const scope = endScope.value
  if (ending.value || !props.appName || !props.sessionId || !currentWritable.value || !scope) return
  const mine: NonNullable<typeof endOperation> = { app: props.appName, session: props.sessionId, selection: selectedCache.value, epoch }
  endOperation = mine
  const owns = () => endOperation === mine && epoch === mine.epoch
    && props.appName === mine.app && props.sessionId === mine.session && selectedCache.value === mine.selection
  localEnding.value = true
  try {
    mine.tracked = engineStore.trackStoppedEnd(scope, () => engineStore.endStoppedRun(mine.app, mine.session))
    await mine.tracked.promise
    if (!owns()) return
    await refresh()
    if (!owns()) return
  } catch (e) {
    if (owns()) loadError.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (owns()) releaseEndOwnership()
  }
}

function summaryNumber(key: string): string {
  const value = evidence.value?.summary?.[key]
  return typeof value === 'number' ? String(value) : '—'
}

const evidenceHeadline = computed(() => {
  const ev = evidence.value
  if (!ev) return ''
  const parts = [`账本 ${ev.events_total} 事件`, ev.ok ? '链完整' : '链断裂']
  parts.push(`进程输出 ${summaryNumber('evidence_process_verified')}/${summaryNumber('evidence_process_calls')} 引擎哈希`)
  parts.push(`工件 ${summaryNumber('evidence_artifacts')}`, `来源 ${summaryNumber('evidence_sources')}`)
  const gov = ev.summary?.evidence_governance_match
  if (gov === true) parts.push('治理哈希一致')
  else if (gov === false) parts.push('治理哈希不一致')
  return parts.join(' · ')
})

function parsed(block: EngineBlock) {
  return block.kind === 'final' ? finalAnswerBlock(block.text ?? '') : parseEngineBlock(block.text ?? '')
}

function sourceOf(block: EngineBlock) {
  return { file: block.file, sha256: block.sha256, mtime: block.mtime, truncated: block.truncated }
}

function statusOf(block: EngineBlock): string {
  if (block.kind === 'menu') return block.gate_state ?? 'WAITING_USER'
  if (block.kind === 'pause') return 'WAITING_USER'   // alpha.25: the ⏸ mid-state node info of a gate pause
  if (block.kind === 'final') return view.value?.run?.functional_execution_status ?? 'FINAL'
  if (!block.node) return ''
  return catalogByName.value[block.node]?.status ?? ''
}

function cardClass(block: EngineBlock): string[] {
  const status = statusOf(block)
  return [`kind-${block.kind}`, status ? `status-${status.toLowerCase()}` : '']
}

function firstLine(text: string | undefined): string {
  if (!text) return ''
  const line = text.split('\n').find(part => part.trim().length > 0 && part.trim() !== '·····')   // alpha.23: the guard is framing
  return line ? line.trim() : ''
}

function shortSha(sha: string): string {
  return sha.slice(0, 8)
}

function localTime(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/** alpha.105 (spec §3.3): the expected recovery time of a supply wait, minutes only (the reset time the engine parsed, else the next probe) */
function localHm(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

/** alpha.105 (doc 259 §1 「界面显示中断原因与预计恢复时间」, spec §3.3): what the headline says about an interruption, by the source of the
 *  question or of the wait's authorization - the switch (mode true, nobody was asked) or the human (mode false) */
function interruptionHeadline(run: EngineRunSummary): string | null {
  if (run.question?.source === 'execution_doubt') return '执行条件有疑惑，等你回答'
  if (run.question?.source === 'supply_doubt') return '供给中断，等你回答'
  if (run.question?.source === 'restart_doubt') return '宿主重启，等你回答是否继续'
  const supply = run.supply
  if (supply?.state === 'AUTHORIZED') {
    if (['turn_ended', 'no_progress', 'engine_fault'].includes(supply.kind ?? '')) return '执行暂未推进，等待有限恢复'
    const eta = supply.reset_at ? `（预计 ${localHm(supply.reset_at)}）` : supply.probe?.next_at ? `（下次探测 ${localHm(supply.probe.next_at)}）` : ''
    return supply.authorized_by === 'switch' ? `供给中断，按设置自动等待恢复${eta}` : `已授权继续，等待供给恢复${eta}`
  }
  if (supply?.state === 'WAIT_EXPIRED') return '等待超时，等你回答'
  return null
}

function executionWait(run: EngineRunSummary): boolean {
  return ['turn_ended', 'no_progress', 'engine_fault'].includes(run.supply?.kind ?? '')
}

function endedByHuman(run: EngineRunSummary): boolean {
  return isHumanEnded(run.run_state, run.termination)
}

const humanEnded = computed(() => Boolean(view.value?.run && endedByHuman(view.value.run)))

const headline = computed(() => {
  const run = view.value?.run
  if (!run) return ''
  // alpha.104 (doc 256 H6): a stopped run keeps its run_state; the headline says it is stopped and resumable. alpha.105 (spec §3.3):
  // only a human stop reads so - an open question (supply-N / restart-N / stop-N) is never labelled as a Stop
  const parts = [endedByHuman(run) ? `${run.run_state} · 已按你的决定结束` : run.stopped && !run.question ? `${run.run_state ?? '?'} · 已停止（可续跑）` : run.run_state ?? '?']
  const interruption = interruptionHeadline(run)
  if (interruption) parts.push(interruption)
  // alpha.105 (doc 259 §1): the mode tag shows the switch now; the headline above shows the record's source - they differ only after
  // a .env change without a restart
  if ((run.question || run.supply) && typeof run.resume_mode === 'boolean') parts.push(`（中断后：${run.resume_mode ? '自动续跑' : '先询问'}）`)
  const functional = run.functional_execution_status
  // the host projection repeats WAITING_USER into the functional status while a gate is open: show it once
  if (functional && functional !== 'UNVERIFIED' && functional !== run.run_state && !endedByHuman(run)) parts.push(functional)
  if (run.current?.name) parts.push(`${endedByHuman(run) ? '停止位置' : '当前'} ${run.current.name}`)
  if (run.gate?.state === 'WAITING_USER' && run.gate.question_id) parts.push(`门 ${run.gate.question_id}`)
  const tracks = run.counts.tracks
  if (tracks) {   // doc 176: one count per track - main nodes against the main nodes planned so far; sub and engine nodes as they commit
    parts.push(`主节点 ${tracks.main.committed}/${tracks.main.planned}`)
    if (tracks.sub.planned) parts.push(`子节点 ${tracks.sub.committed}`)
    parts.push(`引擎节点 ${tracks.engine.committed}`)
  } else {
    parts.push(`${run.counts.completed}/${run.counts.catalog} 节点`)
    if (run.counts.sub_nodes) parts.push(`子节点 ${run.counts.sub_nodes}`)
  }
  if (run.counts.anomalies) parts.push(`异常 ${run.counts.anomalies}`)
  return parts.join(' · ')
})

function stopPolling() {
  if (timer !== null) {
    clearInterval(timer)
    timer = null
  }
}

function startPolling() {
  if (timer !== null) return
  ticks = 0
  timer = setInterval(() => { void poll() }, POLL_MS)
}

// The host creates a run's cache a few seconds into a turn, so a list read at turn start may miss it:
// while the turn streams, re-list periodically and follow the newest run unless the viewer pinned one.
async function poll(): Promise<void> {
  ticks += 1
  if (props.active && ticks % RELIST_EVERY === 0) {
    const lease = await loadRuns()
    if (!lease || !runListOwner.owns(lease)) return
  }
  await loadView()
}

async function loadRuns(): Promise<RequestLease | null> {
  const app = props.appName, session = props.sessionId
  if (!app || !session) return null
  const myEpoch = epoch
  const lease = runListOwner.begin()
  const owns = () => myEpoch === epoch && runListOwner.owns(lease) && app === props.appName && session === props.sessionId
  try {
    const list = await engineStore.listRuns(app, session, 20, lease.signal)
    if (!owns()) return null
    runs.value = list
    const newest = list[0] ? runKey(list[0]) : null
    const current = selectedCache.value
    const follow = !current || !list.some(r => runKey(r) === current) || (!pinned.value && newest !== current)
    if (follow && newest !== current) {
      selectedCache.value = newest
      view.value = null
      etag.value = null
    }
    loadError.value = null
    return lease
  } catch (error) {
    if (isAbortError(error) || !owns()) return null
    runs.value = []
    selectedCache.value = null
    loadError.value = error instanceof Error ? error.message : String(error)
    return null
  }
}

async function loadView(): Promise<void> {
  if (!props.appName || !props.sessionId) return
  if (!selectedCache.value) {
    const lease = await loadRuns()
    if (!lease || !runListOwner.owns(lease) || !selectedCache.value) return
  }
  const myEpoch = epoch
  const cache = selectedCache.value
  const selected = runs.value.find(r => runKey(r) === cache)
  controller?.abort()
  const mine = new AbortController()
  controller = mine
  const owns = () => myEpoch === epoch && cache === selectedCache.value && controller === mine && !mine.signal.aborted
  loading.value = true
  try {
    const next = selected?.source_id
      ? await engineStore.getView(props.appName, props.sessionId, selected.cache_name, etag.value, mine.signal,
        { source_id: selected.source_id, trace_id: selected.trace_id ?? undefined })
      : await engineStore.getView(props.appName, props.sessionId, cache, etag.value, mine.signal)
    if (!owns()) return
    if (!next.unchanged && selected?.source_id && (next.run?.source_id !== selected.source_id
      || next.run?.trace_id !== selected.trace_id)) throw new Error('运行来源与所选历史不匹配')
    const serverNow = next.server_time ? Date.parse(next.server_time) : Number.NaN
    if (!Number.isNaN(serverNow)) clockOffsetMs.value = serverNow - Date.now()
    if (next.unchanged) {
      if (view.value) view.value = { ...view.value, active: next.active }
    } else {
      view.value = next
      etag.value = next.etag
      const summary = next.run
      if (summary) runs.value = runs.value.map(r => (runKey(r) === runKey(summary) ? summary : r))
    }
    loadError.value = null
  } catch (error) {
    if (isAbortError(error) || !owns()) return
    loadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    if (owns()) loading.value = false
  }
}

function reset() {
  epoch += 1
  releaseEndOwnership()
  runListOwner.cancel()
  controller?.abort()
  controller = null
  loading.value = false
  stopPolling()
  runs.value = []
  selectedCache.value = null
  view.value = null
  etag.value = null
  loadError.value = null
  pinned.value = false
}

async function selectRun(cacheName: string) {
  if (cacheName === selectedCache.value) return
  pinned.value = cacheName !== (runs.value[0] ? runKey(runs.value[0]) : null)
  endConfirm.value = false
  selectedCache.value = cacheName
  view.value = null
  etag.value = null
  await loadView()
}

async function refresh() {
  const lease = await loadRuns()
  if (!lease || !runListOwner.owns(lease)) return
  await loadView()
}

watch(() => [props.appName, props.sessionId] as const, async () => {
  reset()
  if (!hasIdentity.value) return
  await refresh()
}, { immediate: true })

watch(shouldPoll, (poll) => {
  if (poll) startPolling()
  else stopPolling()
}, { immediate: true })

// A turn just ended (or a new one started): re-read the run list once so a fresh cache appears.
watch(() => props.active, async (active, was) => {
  if (!hasIdentity.value) return
  if (active && !was) {
    // a new turn may start a new engine run in this session: follow the newest cache
    pinned.value = false
    selectedCache.value = null
    view.value = null
    etag.value = null
    await refresh()
  } else if (!active && was) {
    await refresh()
  }
})

onBeforeUnmount(() => {
  epoch += 1
  releaseEndOwnership()
  runListOwner.cancel()
  controller?.abort()
  stopPolling()
})

defineExpose({ refresh, loadView, POLL_MS })
</script>

<template>
  <section v-if="hasIdentity && (runs.length > 0 || loadError)" class="engine-view" :class="{ collapsed, embedded }" data-testid="engine-view">
    <header class="engine-view-header">
      <button type="button" class="engine-toggle" data-testid="engine-toggle" @click="toggleCollapsed" :title="collapsed ? '展开引擎视图（引擎写出的权威块与证据链）' : '折叠为状态条'">
        {{ collapsed ? '▸' : '▾' }} 引擎视图
      </button>
      <span v-if="view?.run" class="engine-headline" data-testid="engine-headline">{{ headline }}</span>
      <details v-if="humanEnded" class="engine-headline" data-testid="engine-ledger-status">
        <summary>原始功能账目</summary>{{ view?.run?.functional_execution_status ?? 'UNVERIFIED' }}
      </details>
      <span v-if="attention.length" class="engine-attention" data-testid="engine-attention">{{ attention.join(' · ') }}</span>
      <span v-if="loading" class="engine-loading" aria-hidden="true">…</span>
      <button type="button" class="engine-raw-toggle" data-testid="engine-raw-toggle" @click="rawMode = !rawMode" :title="rawMode ? '显示解析后的卡片' : '显示引擎写出的原文'">
        {{ rawMode ? '卡片' : '原文' }}
      </button>
      <!-- alpha.104 (doc 256 H5/H6): end a stopped run by hand (Q15 甲) - only while no turn streams; alpha.105 (spec §3.3): also a run
           waiting for its supply (AUTHORIZED, either source) or whose wait expired - the route ends the wait too (spec §2.10) -->
      <button
        v-if="!humanEnded && (view?.run?.stopped || view?.run?.supply?.state === 'AUTHORIZED' || view?.run?.supply?.state === 'WAIT_EXPIRED') && !props.active"
        type="button"
        class="engine-end-stopped"
        data-testid="engine-end-stopped"
        :disabled="ending || !currentWritable"
        title="结束这一场已停止的运行：之后不能再续跑"
        @click="endConfirm = true"
      >
        结束这一场
      </button>
      <select
        v-if="runs.length > 1"
        class="engine-run-select"
        :value="selectedCache ?? ''"
        data-testid="engine-run-select"
        @change="selectRun(($event.target as HTMLSelectElement).value)"
      >
        <option v-for="run in runs" :key="runKey(run)" :value="runKey(run)" :title="run.source_id ? `${run.source_id} · ${run.trace_id ?? ''}` : undefined">
          cache/{{ run.cache_name }} · {{ run.run_state }}{{ endedByHuman(run) ? ' · 已按你的决定结束' : run.stopped ? ' · 已停止' : '' }}{{ run.question ? ' · 等你回答' : '' }}{{ run.supply?.state === 'AUTHORIZED' ? executionWait(run) ? ' · 等待有限恢复' : ' · 等待供给' : '' }}{{ run.program?.name ? ` · ${run.program.name}` : '' }}
        </option>
      </select>
    </header>
    <ConfirmDialog
      v-if="endConfirm"
      title="结束已停止的这一场"
      :message="`这一场 cache/${view?.run?.cache_name} ${view?.run?.question ? '在等你回答' : view?.run?.supply ? executionWait(view.run) ? '在等待有限执行恢复' : '在等待供给恢复' : '已被你停止'}。结束后不能再续跑；已完成的节点保留在记录里。要结束吗？`"
      confirmText="结束"
      confirmVariant="danger"
      @confirm="endStoppedRun"
      @cancel="endConfirm = false"
    />
    <div v-if="loadError" class="engine-error" role="alert">{{ loadError }}</div>
    <!-- the evidence summary is part of the status bar (always visible); the block cards open on demand -->
    <div v-if="evidence" class="engine-evidence" data-testid="engine-evidence" :class="{ broken: !evidence.ok }">
      <span class="engine-evidence-head">证据链</span>
      <span>{{ evidenceHeadline }}</span>
      <span v-if="evidence.errors.length" class="engine-evidence-error">{{ evidence.errors[0] }}</span>
      <details v-if="evidence.tail.length" class="engine-evidence-tail">
        <summary>最近 {{ evidence.tail.length }} 条账本事件</summary>
        <ol>
          <li v-for="ev in evidence.tail" :key="ev.sequence">
            <code>#{{ ev.sequence }} {{ ev.kind }}<template v-if="ev.node"> · {{ ev.node }}</template><template v-if="ev.question_id"> · {{ ev.question_id }}</template><template v-if="ev.tool_calls"> · tc {{ ev.tool_calls }}<template v-if="ev.process_verified"> ({{ ev.process_verified }} hashed)</template></template> · {{ ev.entry_hash.slice(0, 12) }}</code>
          </li>
        </ol>
      </details>
    </div>
    <div v-show="!collapsed" class="engine-blocks">
      <article
        v-for="block in blocks"
        :key="block.file"
        class="engine-block"
        :class="cardClass(block)"
        :data-kind="block.kind"
        :data-status="statusOf(block)"
      >
        <template v-if="rawMode">
          <details v-if="block.kind === 'sub'" class="engine-sub">
            <summary class="engine-sub-summary">{{ firstLine(block.text) }}</summary>
            <pre class="engine-text">{{ block.text }}</pre>
          </details>
          <pre v-else class="engine-text">{{ block.text }}</pre>
          <footer class="engine-source">
            来源 {{ block.file }} · sha {{ shortSha(block.sha256) }} · {{ localTime(block.mtime) }}<span v-if="block.truncated"> · 已截断</span>
          </footer>
        </template>
        <EngineBlockCard v-else :block="parsed(block)" :gate-state="block.gate_state ?? null" :source="sourceOf(block)" />
      </article>
      <div v-if="blocks.length === 0 && !loadError" class="engine-empty">引擎尚未写出公开块。</div>
    </div>
  </section>
</template>

<style scoped>
.engine-view {
  border: 1px solid var(--border, #444);
  border-radius: var(--radius, 8px);
  background: var(--bg-card, rgba(127, 127, 127, 0.06));
  margin: 8px 12px 0;
  max-height: 46vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  font-size: 0.95rem;
}
.engine-view.collapsed { max-height: none; }
.engine-view.embedded { margin: 0; border: none; border-radius: 0; max-height: none; height: 100%; min-height: 0; }
.engine-view.embedded .engine-blocks { flex: 1 1 auto; }
.engine-view-header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--border, #444);
  flex-wrap: wrap;
}
.engine-toggle {
  background: none;
  border: none;
  color: var(--text, inherit);
  cursor: pointer;
  font-weight: 600;
  padding: 0;
}
.engine-headline { color: var(--text-muted, #999); }
.engine-attention { color: var(--warning, #d9a400); font-weight: 600; }
.engine-loading { color: var(--text-muted, #999); }
.engine-run-select { margin-left: auto; font-size: 0.88rem; }
.engine-raw-toggle { background: none; border: 1px solid var(--border, #666); border-radius: 999px; color: var(--text-muted, #999); cursor: pointer; font-size: 0.8rem; padding: 0 8px; }
.engine-end-stopped { background: none; border: 1px solid var(--warning, #d9a400); border-radius: 999px; color: var(--warning, #d9a400); cursor: pointer; font-size: 0.8rem; padding: 0 8px; }
.engine-end-stopped:disabled { cursor: default; opacity: 0.6; }
.engine-evidence { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; padding: 4px 10px; border-bottom: 1px solid var(--border, #444); font-size: 0.86rem; color: var(--text-muted, #999); }
.engine-evidence.broken { color: var(--error, #d33); }
.engine-evidence-head { font-weight: 600; color: var(--success, #2e8b57); }
.engine-evidence.broken .engine-evidence-head { color: var(--error, #d33); }
.engine-evidence-error { color: var(--error, #d33); }
.engine-evidence-tail { width: 100%; }
.engine-evidence-tail summary { cursor: pointer; }
.engine-evidence-tail ol { margin: 4px 0 0; padding-left: 18px; }
.engine-evidence-tail code { font-family: var(--mono, ui-monospace, monospace); font-size: 0.82rem; }
.engine-error { color: var(--error, #d33); padding: 6px 10px; }
.engine-blocks { overflow: auto; padding: 6px 10px; display: flex; flex-direction: column; gap: 6px; }
.engine-block {
  border-left: 3px solid var(--border, #666);
  padding: 4px 8px;
  border-radius: var(--radius-sm, 4px);
  background: var(--bg-secondary, transparent);
}
.engine-block.kind-plan { opacity: 0.85; }
.engine-block.kind-sub { margin-left: 18px; border-left-style: dashed; }
.engine-block.kind-menu { border-left-color: var(--accent, #4a90e2); background: var(--accent-bg, rgba(74, 144, 226, 0.08)); }
.engine-block.kind-final { border-left-color: var(--success, #2e8b57); }
.engine-block.status-committed { border-left-color: var(--success, #2e8b57); }
.engine-block.status-degraded { border-left-color: var(--warning, #d9a400); }
.engine-block.status-failed { border-left-color: var(--error, #d33); }
.engine-block.status-waiting_user { border-left-color: var(--accent, #4a90e2); }
.engine-block.kind-menu.status-answered { border-left-color: var(--success, #2e8b57); background: transparent; opacity: 0.85; }
.engine-block.kind-menu.status-cancelled, .engine-block.kind-menu.status-terminated { border-left-color: var(--warning, #d9a400); background: transparent; opacity: 0.85; }
.engine-block.status-active { border-left-color: var(--accent, #4a90e2); border-left-style: dotted; }
.engine-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 0.8rem;
  line-height: 1.35;
}
.engine-sub-summary { cursor: pointer; font-family: var(--mono, ui-monospace, monospace); font-size: 0.88rem; }
.engine-source { color: var(--text-muted, #999); font-size: 0.8rem; margin-top: 2px; }
.engine-empty { color: var(--text-muted, #999); padding: 8px; }
</style>
