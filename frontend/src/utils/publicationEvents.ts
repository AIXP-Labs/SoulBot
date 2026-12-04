import type { AgentEvent, EngineSource, PresentationSpan } from '@/types'
import { displayedEngineRefs, splitEngineBlocks } from './engineBlocks'

export interface EngineRefPlacement {
  source: EngineSource
  files: string[]
  beforeFile: string
}

/** The Host owns the anchor; verify its exact target before moving reference cards only. */
export async function inlineRefPlacement(target: AgentEvent, event: AgentEvent,
  context: { agentName: string | null; sessionId: string | null; runId?: string | null },
): Promise<EngineRefPlacement | null> {
  const meta = event.host_publication
  const source = event.engine_source, original = target.engine_source
  if (!meta || meta.kind !== 'engine_canonical_supplement' || meta.publication_origin !== 'inline_engine' || meta.presentation_format !== 'engine_refs.v1'
    || (meta.placement !== undefined && meta.placement !== 'before_rendered_ref')
    || meta.target_event_id !== target.id || !target.id || target.partial || event.partial
    || event.author !== target.author || meta.author !== event.author
    || (event.branch ?? null) !== (target.branch ?? null) || (meta.branch ?? null) !== (event.branch ?? null)
    || event.invocation_id !== target.invocation_id || meta.invocation_id !== target.invocation_id
    || meta.agent_name !== context.agentName || meta.session_id !== context.sessionId
    || (meta.run_id != null && context.runId != null && meta.run_id !== context.runId)
    || !source?.source_id || !['directory', 'predecessor', 'package'].includes(source.source_id)
    || !source.trace_id || !/^\d{1,9}$/.test(source.cache_name)
    || original?.source_id !== source.source_id || original.trace_id !== source.trace_id || original.cache_name !== source.cache_name
    || meta.source_id !== source.source_id || meta.trace_id !== source.trace_id || meta.cache_name !== source.cache_name
    || !Number.isSafeInteger(meta.response_sequence) || meta.response_sequence! <= 0
    || !Number.isSafeInteger(meta.after_source_chars) || meta.after_source_chars! < 0
    || !/^[a-f0-9]{64}$/.test(meta.source_prefix_sha256 ?? '')
    || !meta.refs?.length || target.content?.parts?.some(p => p.function_call || p.function_response)) return null
  const flat = (target.content?.parts ?? []).map(p => p.text ?? '').join('')
  const points = Array.from(flat), offset = meta.after_source_chars!
  if (offset > points.length) return null
  const prefix = points.slice(0, offset).join('')
  const next = /^⟦engine:(\d{1,9})\/([^⟦⟧\r\n/\\]+)⟧/.exec(flat.slice(prefix.length))
  if (!next || next[1] !== source.cache_name) return null
  // The prefix hash covers every original Part, including thought, but only a
  // continuous visible range can locate a publicly forwarded reference.
  const visible: { start: number; text: string }[] = []
  let consumed = 0, chunk: { start: number; text: string } | undefined
  for (const part of target.content?.parts ?? []) {
    const text = part.text ?? ''
    if (part.thought === true) chunk = undefined
    else {
      if (!chunk) { chunk = { start: consumed, text: '' }; visible.push(chunk) }
      chunk.text += text
    }
    consumed += text.length
  }
  const chunkAtAnchor = visible.find(row => prefix.length >= row.start && prefix.length + next[0].length <= row.start + row.text.length)
  if (!chunkAtAnchor) return null
  const anchor = splitEngineBlocks(chunkAtAnchor.text.slice(0, prefix.length - chunkAtAnchor.start + next[0].length)).at(-1)
  if (anchor?.kind !== 'ref' || anchor.cache !== source.cache_name || anchor.raw !== next[0]) return null
  const covered = visible.flatMap(row => displayedEngineRefs(row.text))
  const files: string[] = []
  for (const ref of meta.refs) {
    const match = /^⟦engine:(\d{1,9})\/((?:plan|node)\.\d+\.[^⟦⟧\r\n/\\]+\.v[1-9]\d*(?:\.[a-f0-9]{64})?\.txt)⟧$/.exec(ref)
    if (!match || match[1] !== source.cache_name || covered.some(row => row.cache === source.cache_name && row.file === match[2])) return null
    if (!files.includes(match[2]!)) files.push(match[2]!)
  }
  const parts = event.content?.parts ?? []
  if (parts.some(p => p.thought || p.function_call || p.function_response)
    || parts.map(p => p.text ?? '').join('').trim().split(/\s+/).join('\n\n') !== meta.refs.join('\n\n')) return null
  try {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(prefix))
    const hex = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
    return hex === meta.source_prefix_sha256 ? { source, files, beforeFile: anchor.file } : null
  } catch { return null } // Keep the independently recorded supplement in its original position.
}

/** A server-verified display view; raw stored events and ACP buffers stay unchanged. */
export function publicationView(events: AgentEvent[], order?: PresentationSpan[]): AgentEvent[] {
  if (!order) return events
  const byId = new Map(events.map(event => [event.id, event]))
  const result: AgentEvent[] = []
  for (const span of order) {
    const event = byId.get(span.event_id)
    if (!event) return events
    if (!span.parts) { result.push(event); continue }
    const parts = []
    for (const slice of span.parts) {
      const part = event.content?.parts?.[slice.index]
      if (!part) return events
      if (slice.start_utf16 === undefined) { parts.push(part); continue }
      const start = slice.start_utf16, end = slice.end_utf16
      if (!Number.isInteger(start) || typeof end !== 'number' || !Number.isInteger(end) || start < 0 || end < start || end > (part.text?.length ?? 0)) return events
      parts.push({ ...part, text: part.text!.slice(start, end) })
    }
    result.push({ ...event, content: { ...event.content, parts }, ...(span.omit_error ? { error_message: undefined } : {}) })
  }
  for (const event of events) {
    const projected = result.filter(row => row.id === event.id)
    if (!projected.length) return events
    const source = (event.content?.parts || []).map(part => part.text || '').join('')
    const retained = projected.flatMap(row => row.content?.parts || []).map(part => part.text || '').join('')
    if (source !== retained) return events
  }
  return result
}
