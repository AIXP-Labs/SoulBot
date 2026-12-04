/** A display-only projection. Original messages, event order and payloads stay intact. */
export interface ActivityMessage {
  type: string
  author: string
  text: string
  toolName?: string
  toolPayload?: unknown
  toolId?: string
  eventId?: string
  invocationId?: string
  branch?: string | null
  timestamp?: number
}

export type ToolActivityState = 'returned' | 'error' | 'running' | 'unconfirmed'
export interface ToolActivity {
  state: ToolActivityState
  indices: number[]
}
export interface ToolActivityGroup<T extends ActivityMessage = ActivityMessage> {
  kind: 'tools'
  key: string
  rows: Array<{ message: T; index: number }>
  activities: ToolActivity[]
  counts: Record<ToolActivityState, number>
}
export type ActivityDisplayRow<T extends ActivityMessage> = ToolActivityGroup<T>
  | { kind: 'message'; key: string; message: T; index: number }

function isTool(row: ActivityMessage) {
  return row.type === 'tool-call' || row.type === 'tool-response'
}

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

/** Framework tool failures have an explicit top-level error; arbitrary data is not success. */
function responseState(payload: unknown): 'returned' | 'error' {
  if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
    const value = payload as Record<string, unknown>
    if (value.isError === true || (typeof value.error === 'string' && value.error.length > 0)) return 'error'
  }
  return 'returned'
}

/** No tool-name/argument matching, missing-identity guess or pairing across ordinary text. */
export function toolActivityRows<T extends ActivityMessage>(
  messages: readonly T[], context: { scope: string; activeInvocationId?: string },
): ActivityDisplayRow<T>[] {
  const result: ActivityDisplayRow<T>[] = []
  for (let index = 0; index < messages.length;) {
    const message = messages[index]!
    if (!isTool(message)) {
      result.push({ kind: 'message', key: JSON.stringify([context.scope, 'message', index]), message, index })
      index++
      continue
    }
    const start = index
    const rows: ToolActivityGroup<T>['rows'] = []
    while (index < messages.length && isTool(messages[index]!)) {
      rows.push({ message: messages[index]!, index })
      index++
    }
    const identities = new Map<string, Array<{ message: T; index: number }>>()
    for (const row of rows) {
      const m = row.message
      if (!nonempty(context.scope) || !nonempty(m.toolId) || !nonempty(m.invocationId)
        || !nonempty(m.author) || m.author === '?' || !nonempty(m.toolName)
        || (m.branch !== undefined && m.branch !== null && typeof m.branch !== 'string')) continue
      const key = JSON.stringify([context.scope, m.invocationId, m.author, m.branch ?? null, m.toolName, m.toolId])
      const found = identities.get(key) ?? []
      found.push(row)
      identities.set(key, found)
    }
    const paired = new Map<number, ToolActivity>()
    for (const candidates of identities.values()) {
      const calls = candidates.filter(row => row.message.type === 'tool-call')
      const replies = candidates.filter(row => row.message.type === 'tool-response')
      if (calls.length !== 1 || replies.length !== 1 || calls[0]!.index >= replies[0]!.index) continue
      const activity = { state: responseState(replies[0]!.message.toolPayload),
        indices: [calls[0]!.index, replies[0]!.index] }
      paired.set(calls[0]!.index, activity)
      paired.set(replies[0]!.index, activity)
    }
    const activities: ToolActivity[] = []
    const seen = new Set<ToolActivity>()
    for (const row of rows) {
      const activity = paired.get(row.index) ?? {
        state: row.message.type === 'tool-response'
          ? responseState(row.message.toolPayload) === 'error' ? 'error' : 'unconfirmed'
          : nonempty(context.activeInvocationId) && nonempty(row.message.invocationId)
            && row.message.invocationId === context.activeInvocationId
            ? 'running' : 'unconfirmed',
        indices: [row.index],
      }
      if (!seen.has(activity)) { activities.push(activity); seen.add(activity) }
    }
    const counts = { returned: 0, error: 0, running: 0, unconfirmed: 0 }
    for (const activity of activities) counts[activity.state]++
    result.push({ kind: 'tools', key: JSON.stringify([context.scope, 'tools', start,
      rows[0]!.message.invocationId, rows[0]!.message.eventId, rows[0]!.message.toolId]), rows, activities, counts })
  }
  return result
}
