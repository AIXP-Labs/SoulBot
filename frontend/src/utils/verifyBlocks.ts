// Chat ↔ engine cross-check (04 series doc 51): every engine block card in the chat is the model's forwarded copy; the
// engine view holds the engine's own files. When both are present the card gets a "已核对" mark if the forwarded text is
// byte-faithful (guards / blank lines / line ends aside) and a "不一致" mark if the model changed it.
import type { EngineBlock, EngineSource } from '@/types'
import { blockFingerprint, type ParsedBlock } from './engineBlocks'

export interface VerifyEntry {
  file: string
  sha256: string
  fingerprint: string
}

export interface VerifyResult {
  state: 'match' | 'mismatch'
  file: string
  sha256: string
}

/** Inline text is comparable only to files from the same complete Host source.
 * Missing legacy identity is not evidence that the selected run is its origin. */
export function verificationMapForSource(map: Map<string, VerifyEntry> | undefined,
  message: EngineSource | null | undefined, selected: EngineSource | null | undefined): Map<string, VerifyEntry> | undefined {
  if (!message?.source_id || !message.trace_id || !message.cache_name || !selected?.source_id || !selected.trace_id
    || message.source_id !== selected.source_id || message.trace_id !== selected.trace_id || message.cache_name !== selected.cache_name) return
  return map
}

/** Identity of an engine-side block: kind + node + visit, menus by question id, pauses by node + question id. */
export function engineBlockKey(block: EngineBlock): string | null {
  switch (block.kind) {
    case 'plan':
    case 'node':
    case 'sub':
      return block.node ? `${block.kind}:${block.node}:${block.visit ?? 1}` : null
    case 'pause':
      return block.node && block.question_id ? `pause:${block.node}:${block.question_id}` : null
    case 'menu':
      return block.question_id ? `menu:${block.question_id}` : null
    case 'final':
      return 'final'
    case 'evidence':
      return 'evidence'
    default:
      return null
  }
}

/** The same identity for a block parsed from the chat text. */
export function parsedBlockKey(block: ParsedBlock): string | null {
  switch (block.type) {
    case 'plan':
      return block.node ? `plan:${block.node}:${block.visit ?? 1}` : null
    case 'node':
      if (block.status === 'WAITING_USER' && block.audit?.gateId) return block.node ? `pause:${block.node}:${block.audit.gateId}` : null
      return block.node ? `node:${block.node}:${block.visit ?? 1}` : null
    case 'sub':
      return block.node ? `sub:${block.node}:${block.visit ?? 1}` : null
    case 'gate':
      return block.gate?.questionId ? `menu:${block.gate.questionId}` : null
    case 'final':
      return 'final'
    case 'evidence':
      return 'evidence'
    default:
      return null
  }
}

export function buildVerifyMap(blocks: EngineBlock[]): Map<string, VerifyEntry> {
  const map = new Map<string, VerifyEntry>()
  for (const block of blocks) {
    const key = engineBlockKey(block)
    if (!key || typeof block.text !== 'string' || block.truncated) continue
    map.set(key, { file: block.file, sha256: block.sha256, fingerprint: blockFingerprint(block.text) })
  }
  return map
}

export function verifyBlock(block: ParsedBlock, map: Map<string, VerifyEntry> | undefined): VerifyResult | null {
  if (!map || map.size === 0) return null
  const key = parsedBlockKey(block)
  if (!key) return null
  const entry = map.get(key)
  if (!entry) return null
  return { state: blockFingerprint(block.raw) === entry.fingerprint ? 'match' : 'mismatch', file: entry.file, sha256: entry.sha256 }
}
