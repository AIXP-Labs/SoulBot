import type { AgentEvent, EngineSelector, EngineSource, EngineRunSummary } from '@/types'

/** Fixed server roots, not client paths or permission tokens. */
const SOURCES = new Set(['directory', 'predecessor', 'package'])
const OUTCOME_OWNERS = new Set(['execute_engine_after_agent_callback', 'execute_engine_recovery_checkpoint'])
const OUTCOME_STATES = new Set(['PASS', 'PARTIAL', 'DEGRADED', 'FAIL', 'WAITING_USER', 'UNVERIFIED'])
export type RefIssue = 'unverified' | 'conflict' | 'unavailable'
export const sourceKey = (cache: string, source?: EngineSelector) => source?.source_id || source?.trace_id
  ? `${cache}@${encodeURIComponent(source.source_id ?? '')}:${encodeURIComponent(source.trace_id ?? '')}` : cache
export const runKey = (run: Pick<EngineRunSummary, 'cache_name' | 'source_id' | 'trace_id'>) =>
  sourceKey(run.cache_name, run.source_id ? { source_id: run.source_id, trace_id: run.trace_id ?? undefined } : undefined)
export function selectorFor(cache: string, source?: EngineSource | null): EngineSelector | undefined {
  return source?.cache_name === cache ? { ...(source.source_id ? { source_id: source.source_id } : {}),
    ...(source.trace_id ? { trace_id: source.trace_id } : {}) } : undefined
}
export function compatibleSource(a?: EngineSource | null, b?: EngineSource | null): boolean {
  return !!a && !!b && a.cache_name === b.cache_name && (!a.trace_id || !b.trace_id || a.trace_id === b.trace_id)
    && (!a.source_id || !b.source_id || a.source_id === b.source_id)
}
function parsed(value: unknown): EngineSource | undefined {
  if (!value || typeof value !== 'object') return
  const row = value as Record<string, unknown>
  if (typeof row.cache_name !== 'string' || !/^\d{1,9}$/.test(row.cache_name)
    || typeof row.trace_id !== 'string' || !row.trace_id || row.trace_id.length > 128
    || (row.source_id !== undefined && (typeof row.source_id !== 'string' || !SOURCES.has(row.source_id)))) return
  return { cache_name: row.cache_name, trace_id: row.trace_id, ...(row.source_id ? { source_id: row.source_id as string } : {}) }
}
function isAgentFinal(event: AgentEvent): boolean {
  if (event.author === 'user' || event.partial || event.internal || event.synthetic || event.host_publication) return false
  if (event.actions?.skip_summarization) return true
  const parts = event.content?.parts ?? []
  return event.content?.role !== 'user' && parts.length > 0 && !parts.some(part => part.function_call || part.function_response)
}

export interface ReplyBinding {
  key: string
  stream: string
  referenceScope: string
  source?: EngineSource | null
  finished: boolean
  publication: boolean
  independent: boolean
}
export const replyStreamKey = (event: AgentEvent) => JSON.stringify([event.invocation_id ?? '', event.author ?? '', event.branch ?? null])
/** Noncanonical duplicate aliases are a recent window, not an unbounded journal. */
export const RECENT_PARTIAL_IDS = 256

/** Mirror the Host's author/branch/final boundaries without adding wire fields. */
export class ReplySourceTracker {
  private current = new Map<string, ReplyBinding>()
  private ids = new Map<string, ReplyBinding>()
  private recentIds = new Map<string, ReplyBinding>()
  private serial = 0
  private sequences = new Map<string, number>()

  diagnostics() { return { stable_ids: this.ids.size, recent_partial_ids: this.recentIds.size, streams: this.current.size } }

  private remember(event: AgentEvent, binding: ReplyBinding) {
    if (!event.id) return
    const existing = this.ids.get(event.id) ?? this.recentIds.get(event.id)
    // A replayed/colliding id never changes its original author/branch/invocation.
    if (existing && existing.stream !== binding.stream) return
    if (!event.partial) {
      this.ids.set(event.id, binding)
      this.recentIds.delete(event.id)
    } else if (!this.ids.has(event.id)) {
      this.recentIds.delete(event.id)
      this.recentIds.set(event.id, binding)
      while (this.recentIds.size > RECENT_PARTIAL_IDS) this.recentIds.delete(this.recentIds.keys().next().value!)
    }
  }

  accept(event: AgentEvent): ReplyBinding | undefined {
    if (event.synthetic || (event.internal && event.content != null)) return
    const stream = replyStreamKey(event)
    const known = event.id ? this.ids.get(event.id) ?? this.recentIds.get(event.id) : undefined
    let binding = known?.stream === stream ? known : undefined
    const visible = !!event.reasoning?.text || !!event.error_message
      || (event.content?.parts ?? []).some(part => !!part.text)
    if (!binding) {
      binding = this.current.get(stream)
      if (event.host_publication) binding = undefined
      if (!visible && !isAgentFinal(event)) {
        if (!binding) return
      } else if (!binding || binding.finished) {
        const publication = event.host_publication
        const sequence = publication
          ? publication.response_sequence ?? this.sequences.get(stream) ?? 1
          : (this.sequences.get(stream) ?? 0) + 1
        const knownTarget = publication?.target_event_id ? this.ids.get(publication.target_event_id) ?? this.recentIds.get(publication.target_event_id) : undefined
        const targetMatches = !publication || publication.kind === 'engine_canonical_supplement'
          && publication.invocation_id === event.invocation_id && Number.isSafeInteger(sequence) && sequence > 0
          && (!knownTarget || knownTarget.stream === stream && !knownTarget.publication)
        const pendingTarget = publication?.target_event_id ? this.current.get(stream) : undefined
        const target = knownTarget?.stream === stream && !knownTarget.publication ? knownTarget
          : !knownTarget && pendingTarget && !pendingTarget.finished ? pendingTarget : undefined
        binding = { key: `${stream}:${++this.serial}`, stream,
          // Host display counters can skip an empty final that still ends a
          // source binding. Exact target identity takes precedence over them.
          referenceScope: targetMatches ? target?.referenceScope ?? `${stream}:reply:${sequence}` : `${stream}:publication:${this.serial}`,
          finished: false, publication: !!publication,
          independent: !!publication && publication.placement !== undefined && publication.placement !== 'before_rendered_ref' }
        if (!publication) { this.current.set(stream, binding); this.sequences.set(stream, sequence) }
      }
    }
    if (!binding) return
    this.remember(event, binding)
    let origin = parsed(event.engine_source)
    if (event.engine_source != null && !origin) binding.source = null
    if (!origin && (event.internal || binding.finished) && !event.synthetic && !event.partial
      && !event.error_code && event.content == null && event.author !== 'user') {
      const outcome = event.actions?.state_delta?.__soulbot_engine_functional_outcome__ as Record<string, unknown> | undefined
      if (outcome && OUTCOME_OWNERS.has(String(outcome.provenance_owner))) {
        const error = outcome.functional_error_code
        if (OUTCOME_STATES.has(String(outcome.functional_status))
          && (error == null || (typeof error === 'string' && error.length > 0 && error.length <= 200))) origin = parsed(outcome)
        if (!origin) binding.source = null
      }
    }
    if (origin && binding.source !== null) {
      binding.source = binding.source && !compatibleSource(binding.source, origin)
        ? null : { ...binding.source, ...origin }
    }
    if (isAgentFinal(event)) binding.finished = true
    return binding
  }
}

export function bindingsByReply(events: AgentEvent[]): Map<AgentEvent, ReplyBinding> {
  const tracker = new ReplySourceTracker()
  const result = new Map<AgentEvent, ReplyBinding>()
  for (const event of events) {
    if (event.author === 'user') continue
    const binding = tracker.accept(event)
    if (binding) result.set(event, binding)
  }
  return result
}
/** Read-only legacy recovery follows the Host's post-final content-free callback contract. */
export function bindingsByInvocation(events: AgentEvent[]): Map<string, EngineSource | null> {
  const result = new Map<string, EngineSource | null>()
  const finalized = new Set<string>()
  for (const event of events) {
    if (!event.invocation_id) continue
    let origin = parsed(event.engine_source)
    if (event.engine_source != null && !origin) { result.set(event.invocation_id, null); continue }
    if (!origin && (event.internal || finalized.has(event.invocation_id)) && event.author !== 'user'
      && !event.synthetic && !event.partial && !event.error_code && event.content == null) {
      const outcome = event.actions?.state_delta?.__soulbot_engine_functional_outcome__ as Record<string, unknown> | undefined
      if (outcome && OUTCOME_OWNERS.has(String(outcome.provenance_owner))) {
        const error = outcome.functional_error_code
        if (OUTCOME_STATES.has(String(outcome.functional_status))
          && (error == null || (typeof error === 'string' && error.length > 0 && error.length <= 200))) origin = parsed(outcome)
        if (!origin) result.set(event.invocation_id, null)
      }
    }
    if (event.engine_source != null && !origin) result.set(event.invocation_id, null)
    if (isAgentFinal(event)) finalized.add(event.invocation_id)
    if (!origin) continue
    const previous = result.get(event.invocation_id)
    if (previous === null) continue
    if (previous && !compatibleSource(previous, origin)) result.set(event.invocation_id, null)
    else result.set(event.invocation_id, { ...previous, ...origin })
  }
  return result
}
