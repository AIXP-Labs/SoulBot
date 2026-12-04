// SoulBot API types

export interface Session {
  id: string
  app_name: string
  user_id: string
  agent_name: string
  last_agent: string | null
  title: string | null
  created_at: number
  last_update_time: number
}

export interface SessionDetail extends Session {
  state: Record<string, unknown>
  events: AgentEvent[]
  presentation_order?: PresentationSpan[]
}

export interface PresentationSpan {
  event_id: string
  parts?: Array<{ index: number; start_utf16?: number; end_utf16?: number }>
  omit_error?: boolean
}

export interface SessionDeletionReport {
  status: 'deleted'
  session_deleted: number
  session_events_deleted: number
  runs_deleted: number
  run_events_deleted: number
  run_event_bytes_deleted: number
  history_deleted: number
  physical_reclaim_deferred: boolean
}

export type SessionRunStatus =
  | 'STARTING'
  | 'RUNNING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED'
  | 'INTERRUPTED'

export type SessionRunFunctionalStatus =
  | 'PASS'
  | 'PARTIAL'
  | 'DEGRADED'
  | 'FAIL'
  | 'WAITING_USER'
  | 'UNVERIFIED'

export interface SessionRun {
  run_id: string
  session_app: string
  session_user: string
  session_id: string
  invocation_id: string | null
  source_channel: string
  owner_instance_id: string
  status: SessionRunStatus
  started_at: number
  ended_at: number | null
  last_seq: number
  terminal_seq: number | null
  canonical_event_id: string | null
  finalized_at: number | null
  error_code: string | null
  functional_status: SessionRunFunctionalStatus | null
  functional_error_code: string | null
}

// Execute Engine B-mode view (04 series doc 01 §6.3 / doc 09 §2): read-only projections of the
// engine's own _index.json and _public/ blocks, served by /engine/runs and /engine/runs/{cache}/view.
export interface EngineRunSummary {
  cache_name: string
  source_id?: string
  read_only?: boolean
  trace_id: string | null
  session_id: string | null
  engine_version: string | null
  run_state: string | null
  status: string | null
  functional_execution_status: string | null
  failure_code: string | null
  terminal_reason: string | null
  /** Read-only terminal attribution, separate from the original functional ledger. */
  termination?: { kind: string; by: string | null; at: string | null } | null
  started_at: string | null
  updated_at: string | null
  user_language: string | null
  program: { name: string | null; entry_file: string | null }
  route: string | null
  current: { name: string | null; visit: number } | null
  gate: { state: string | null; question_id: string | null; node: string | null }
  counts: {
    catalog: number; completed: number; sub_nodes: number; anomalies: number; degraded: number; failed: number
    /** doc 176: main, sub and engine nodes never share a count - entries planned so far / distinct entries committed */
    tracks?: Record<'main' | 'sub' | 'engine', { planned: number; committed: number }>
  }
  /** doc 176: the run clock; human_wait_ms is the time spent waiting for gate answers (left out of the shown total) */
  timing?: { started_at: string | null; ended_at: string | null; wall_ms: number | null; human_wait_ms: number }
  /** alpha.104 (doc 256 H4): the human stopped this run and it can still be resumed (run_state stays RUNNING / WAITING_USER) */
  stopped?: boolean
  /** alpha.104: the open stop record as the host projects it from the engine's lifecycle; null when the run is not stopped */
  stop?: { stop_id: string | null; state: string | null; requested_at: string | null; question_id: string | null; gate_delivered: boolean } | null
  /** alpha.105 (doc 259): the open question of any source (stop-N / supply-N / restart-N); null when none is open */
  question?: { question_id: string | null; source: string | null; state: string | null; delivered_at: string | null; opened_at: string | null; menu_file: string | null } | null
  /** alpha.105: the supply record as the engine's read module projects it; null when the run never lost its supply (or the engine is older) */
  supply?: { state: 'ASKED' | 'AUTHORIZED' | 'RESUMED' | 'ENDED' | 'WAIT_EXPIRED' | string; since: string | null; kind: string | null; text: string | null;
             error_code: string | null; reset_at: string | null; attempts: number; question_id: string | null;
             progress_mark: { completed: number; node: string | null; visit: number } | null; restart_question_id: string | null; authorized_at: string | null;
             /** 'switch' = SOULBOT_RESUME_INTERRUPTED_RUNS=true authorized the wait; 'human:<question_id>' / 'human:wait' = the human did */
             authorized_by: string | null;
             /** the switch in force when the record was written */
             resume_mode: boolean | null;
             probe: { attempts: number; next_at: string | null; started_at: string | null; last_error_code: string | null; last_failed_at: string | null } | null;
             resumed_at: string | null; ended_at: string | null; expired_at: string | null; pending_notes: number; history: number } | null
  /** alpha.105: the switch now (SOULBOT_RESUME_INTERRUPTED_RUNS as the engine parses it); null when the host has no engine */
  resume_mode?: boolean | null
}

export interface EngineCatalogEntry {
  name: string
  kind: 'engine' | 'business' | 'sub'
  ordinal: number
  parent: string | null
  depth: number
  status: string | null
  elapsed_ms: number | null
  active_elapsed_ms: number | null
  logical_tool_calls: number | null
  sources_count: number | null
  module: string | null
}

export type EngineBlockKind = 'plan' | 'pause' | 'node' | 'sub' | 'menu' | 'final' | 'evidence' | 'ended'

export interface EngineSelector { source_id?: string; trace_id?: string }
export interface EngineSource extends EngineSelector { cache_name: string }

// alpha.22 (04 series doc 44 E2): the run's hash-chained evidence ledger, verified by the server, plus the
// evidence_* accounting counters the engine wrote at completion.
export interface EngineEvidenceEvent {
  sequence: number
  kind: string
  node: string | null
  at: string | null
  entry_hash: string
  question_id?: string | null
  status?: string | null
  tool_calls?: number
  process_verified?: number
}

export interface EngineEvidence {
  events_total: number
  ok: boolean
  errors: string[]
  tail: EngineEvidenceEvent[]
  summary: Record<string, unknown>
}

export interface EngineBlock {
  read_only?: boolean
  file: string
  kind: EngineBlockKind
  ordinal: number | null
  node: string | null
  visit: number | null
  question_id: string | null
  /** menu blocks only: WAITING_USER | ANSWERED | CANCELLED | TERMINATED (from the engine's gate history) */
  gate_state?: string | null
  bytes: number
  sha256: string
  mtime: string
  truncated: boolean
  text?: string
}

export interface EngineRunView {
  etag: string
  unchanged: boolean
  active: boolean
  /** doc 176: the server clock at response time (ISO, UTC) - the client corrects its own clock with it */
  server_time?: string
  run?: EngineRunSummary
  catalog?: EngineCatalogEntry[]
  accounting?: Record<string, unknown> | null
  anomalies?: Array<{ node: string; code: string; text: string }>
  call_stack?: unknown[]
  blocks?: EngineBlock[]
  final_answer?: string | null
  evidence?: EngineEvidence | null
}

/** Host-owned input provenance; it never changes the Event's user role. */
export interface InputOrigin {
  format: 'soulbot.input_origin.v1'
  kind: 'scheduled'
  entry_id?: string | null
}

export interface AgentEvent {
  input_origin?: InputOrigin | null
  /** Existing Host event field; identifies parallel author streams. */
  branch?: string | null
  id?: string
  author: string
  invocation_id?: string
  engine_source?: EngineSource | null
  timestamp?: number
  content?: {
    role?: string
    parts?: EventPart[]
  } | null
  actions?: {
    state_delta?: Record<string, unknown>
    transfer_to_agent?: string
    skip_summarization?: boolean
  }
  partial?: boolean
  activity?: {
    kind: 'tool' | 'plan' | 'reasoning' | 'other'
    update_type: string
    /** doc 59 A4: content-free tool label (engine tool / business script name, or the ACP tool kind) */
    label?: string | null
  }
  recovery?: RecoveryProgress
  reasoning?: ProviderReasoningDelta
  internal?: boolean
  synthetic?: boolean
  host_publication?: {
    kind: string
    invocation_id: string
    refs?: string[]
    publication_origin?: string
    presentation_format?: string
    placement?: 'before_rendered_ref' | 'independent'
    response_sequence?: number
    target_event_id?: string
    after_source_chars?: number | null
    source_prefix_sha256?: string
    agent_name?: string
    session_id?: string
    run_id?: string | null
    author?: string
    branch?: string | null
    source_id?: string
    cache_name?: string
    trace_id?: string
  } | null
  error_code?: string
  error_message?: string
}

export interface RecoveryProgress {
  state: 'scheduled' | 'running'
  attempt: number
  max_attempts: number
  delay_seconds: number
  error_code: string
}

export interface ProviderReasoningDelta {
  source: 'provider'
  update_type: string
  sequence: number
  text: string
  truncated: boolean
}

export interface ToolCall {
  id?: string
  name: string
  args: Record<string, unknown>
}
export interface ToolResponse {
  id?: string
  name: string
  response: unknown
}
export interface EventPart {
  text?: string
  /** true for ACP thought chunks (model reasoning), which the chat folds into a collapsible section */
  thought?: boolean
  function_call?: ToolCall
  function_response?: ToolResponse
  /** Read compatibility for previously persisted adapter payloads. */
  functionCall?: ToolCall
  functionResponse?: ToolResponse
}

export interface AgentInfo {
  name: string
  description: string
  sub_agents: string[]
  capabilities?: {
    resource_mutation: boolean
    resource_mutation_note?: string
  }
}

export interface AgentEnvResponse {
  content: string
  exists: boolean
  redacted_keys: string[]
  /** Older servers omit capability fields and retain directory editing. */
  supported?: boolean
  layout?: 'directory' | 'single_file'
  note?: string
}

export interface TemplateInfo {
  name: string
  description: string
}

export interface CreateAgentRequest {
  name: string
  template: string
}

export interface AisopInfo {
  path: string
  group: string | null
  name: string
  version: string
  summary: string
  protocol: string
  tools: string[]
}

// AISP skill (single-folder unit). Distinct from AisopInfo: no group/tools,
// carries risk_level + when_to_use from the aisp_contract (doc 06).
export interface AispInfo {
  id: string
  path: string
  name: string
  version: string
  summary: string
  protocol: string
  risk_level: string
  when_to_use: string[]
}

export interface StoreProgram {
  id: string      // directory name incl. _aiap — what download/install need
  name: string
  version: string
  pattern: string
  summary: string
  tools: string[]
  quality_grade: string
  quality_score: number
  trust_level: string
  module_count: number
  github_url: string
  local_version: string   // version already in local aiap_store ('' if none)
}

// AISP skill from a GitHub store's aisp_store/ (doc 07)
export interface StoreSkill {
  id: string
  name: string
  version: string
  summary: string
  protocol: string
  risk_level: string
  when_to_use: string[]
  github_url: string
  local_version: string   // version already in local aisp_store ('' if none)
}

export interface ScheduleEntry {
  id: string
  trigger_config: {
    type: string
    delay?: number
    interval?: number
    cron?: string
    hour?: number
    minute?: number
    run_at?: string
  }
  aisop?: Array<{ role: string; content: Record<string, unknown> }>
  task?: Record<string, unknown>
  status: string
  origin_channel?: string
  origin_user?: string
  from_agent: string
  to_agent: string
  created_at: string
  last_run: string | null
  run_count: number
  last_result: string | null
  last_error: string | null
}

// Agent-to-agent message (Doc 08)
import type { MessageReplyMode, MessageStatus } from './messageStatus'

export interface AgentMessageEntry {
  id: string
  from_agent: string
  to_agent: string
  aisop: unknown[]
  status: MessageStatus
  reply_mode: MessageReplyMode
  parent_id: string | null
  depth: number
  created_at: string
  delivered_at: string | null
  result: string | null
  error: string | null
}

export interface AgentMessageListResponse {
  entries: AgentMessageEntry[]
  count: number
}

export {
  ALL_MESSAGE_STATUSES,
  MESSAGE_REPLY_MODE,
  MESSAGE_STATUS,
} from './messageStatus'
export type { MessageReplyMode, MessageStatus } from './messageStatus'
