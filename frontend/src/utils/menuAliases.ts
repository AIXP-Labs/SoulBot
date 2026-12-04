import type { EngineBlock, EngineSelector } from '@/types'
import { parseEngineBlock } from './engineBlocks'

const MENU = /^menu\.((?:q[0-9a-z-]+|stop-\d+|supply-\d+|restart-\d+))(?:\.([a-f0-9]{64}))?\.txt$/
const STATES = new Set(['WAITING_USER', 'ANSWERED', 'CANCELLED', 'TERMINATED'])
export interface MenuAlias {
  key: string
  files: string[]
  immutableFile: string
  questionId: string
  node: string
  visit: number | null
  gateState?: string
  readOnly: boolean
}

/** Only a verified plain/immutable pair is an alias. This map is local to the
 * caller's reply/source context; it never remembers another author's question. */
export function verifiedMenuAliases(cache: string, blocks: EngineBlock[], source?: EngineSelector): Map<string, MenuAlias> {
  const result = new Map<string, MenuAlias>()
  if (!source?.source_id || !source.trace_id) return result
  const groups = new Map<string, { block: EngineBlock; file: string; immutable: boolean }[]>()
  for (const block of blocks) {
    const file = block.file.replace(/^_public\//, ''), match = MENU.exec(file)
    if (!match || block.kind !== 'menu' || block.truncated || typeof block.text !== 'string'
      || !/^[a-f0-9]{64}$/.test(block.sha256) || match[1] !== block.question_id || !block.node
      || block.visit != null && (!Number.isSafeInteger(block.visit) || block.visit < 1)
      || match[2] && match[2] !== block.sha256) continue
    const parsed = parseEngineBlock(block.text)
    if (parsed.type !== 'gate' || parsed.gate?.questionId !== block.question_id || parsed.node !== block.node) continue
    const key = JSON.stringify([cache, source.source_id, source.trace_id, block.question_id, block.node, block.visit ?? null, block.ordinal ?? null])
    const rows = groups.get(key) ?? []
    rows.push({ block, file, immutable: !!match[2] }); groups.set(key, rows)
  }
  for (const [key, rows] of groups) {
    const plain = rows.filter(row => !row.immutable), immutable = rows.filter(row => row.immutable)
    if (plain.length !== 1 || immutable.length !== 1 || rows.length !== 2
      || plain[0]!.block.sha256 !== immutable[0]!.block.sha256 || plain[0]!.block.text !== immutable[0]!.block.text) continue
    const states = new Set(rows.map(row => row.block.gate_state).filter((state): state is string => !!state))
    if ([...states].some(state => !STATES.has(state))) continue
    const terminal = [...states].filter(state => state !== 'WAITING_USER')
    if (terminal.length > 1) continue // Conflicting Host metadata is not an alias-resolution decision.
    const gateState = terminal[0] ?? (states.has('WAITING_USER') ? 'WAITING_USER' : undefined)
    const alias: MenuAlias = { key, files: rows.map(row => row.file), immutableFile: immutable[0]!.file,
      questionId: plain[0]!.block.question_id!, node: plain[0]!.block.node!, visit: plain[0]!.block.visit ?? null,
      ...(gateState ? { gateState } : {}), readOnly: !!terminal.length || rows.some(row => row.block.read_only) }
    for (const row of rows) result.set(row.file, alias)
  }
  return result
}
