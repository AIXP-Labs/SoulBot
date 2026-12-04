import type { EngineBlock, EngineSelector } from '@/types'
import { sourceKey } from './engineSource'
import { verifiedMenuAliases } from './menuAliases'

/** key of a public block in the reference map: "<cache>/<file>" without the `_public/` prefix (doc 53 / doc 56) */
export const refKey = (cache: string, file: string, source?: EngineSelector) => `${sourceKey(cache, source)}/${file.replace(/^_public\//, '')}`

/**
 * Merge fetched or live-polled blocks into the reference map. Returns a new map when something changed, null when every
 * block is already present with the same content (so callers never re-render or re-scroll for nothing).
 */
export function mergeRefBlocks(current: Map<string, EngineBlock>, cache: string, blocks: EngineBlock[], source?: EngineSelector): Map<string, EngineBlock> | null {
  let next: Map<string, EngineBlock> | null = null
  for (const block of blocks) {
    if (typeof block.text !== 'string') continue
    const key = refKey(cache, block.file, source)
    const have = current.get(key)
    if (have && have.sha256 === block.sha256 && have.text === block.text
      && have.gate_state === block.gate_state && have.truncated === block.truncated && have.read_only === block.read_only) continue
    if (!next) next = new Map(current)
    next.set(key, block)
  }
  return next
}

/**
 * Doc 58 A1: which live blocks to show as engine-driven cards in the streaming message — blocks with text, written during
 * this turn (mtime not before `runStartedAt` minus a 5 s slack for clock skew), not yet shown anywhere in the chat.
 * Returns their reference keys in the engine view's order; the caller appends one `⟦engine:<key>⟧` line per key.
 */
export function pickEngineDrivenBlocks(blocks: EngineBlock[], cache: string, shown: Set<string>, runStartedAt: number, source?: EngineSelector): string[] {
  const keys: string[] = []
  const aliases = verifiedMenuAliases(cache, blocks, source)
  for (const block of blocks) {
    if (typeof block.text !== 'string') continue
    const at = Date.parse(block.mtime)
    const unanswered = block.kind === 'menu' && block.gate_state === 'WAITING_USER'
    if (!unanswered && (!Number.isFinite(at) || at < runStartedAt - 5000)) continue
    const key = refKey(cache, block.file, source)
    const alias = aliases.get(block.file.replace(/^_public\//, ''))
    if (alias) {
      if (alias.files.some(file => shown.has(refKey(cache, file, source)))) {
        for (const file of alias.files) shown.add(refKey(cache, file, source))
        continue
      }
      if (block.file.replace(/^_public\//, '') !== alias.immutableFile) continue
    }
    if (shown.has(key)) continue
    shown.add(key)
    keys.push(`${cache}/${block.file.replace(/^_public\//, '')}`) // Original Engine reference syntax is unchanged.
    if (alias) for (const file of alias.files) shown.add(refKey(cache, file, source))
  }
  return keys
}
