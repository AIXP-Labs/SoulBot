import type { AgentEvent } from '@/types'

export interface ToolMessage {
  type: 'tool-call' | 'tool-response'
  author: string
  text: string
  toolName: string
  toolPayload: unknown
  toolId?: string
  eventId?: string
  invocationId?: string
  branch?: string | null
  timestamp?: number
}

/** Canonical fields win when a historical adapter stored both spellings. */
export function canonicalToolEvent(event: AgentEvent): AgentEvent {
  const parts = event.content?.parts
  if (!parts?.some(part => part.functionCall || part.functionResponse)) return event
  return { ...event, content: { ...event.content, parts: parts.map(part => ({ ...part,
    function_call: part.function_call ?? part.functionCall,
    function_response: part.function_response ?? part.functionResponse,
  })) } }
}

export function hasToolParts(event: AgentEvent): boolean {
  return !!event.content?.parts?.some(part => part.function_call || part.function_response)
}

/** One seen set belongs to one displayed history/run, never a global tool id. */
export function toolMessages(event: AgentEvent, seen: Set<string>): ToolMessage[] {
  // LlmAgent emits function responses with role=user and the Agent author.
  // Only the actual user author identifies a user message.
  if (event.author === 'user' || event.partial || event.internal
    || event.synthetic || event.host_publication) return []
  const messages: ToolMessage[] = []
  const scope = [event.invocation_id ?? '', event.author ?? '', event.branch ?? null]
  for (const [index, part] of (event.content?.parts ?? []).entries()) {
    for (const [type, tool, payload] of [
      ['tool-call', part.function_call, part.function_call?.args],
      ['tool-response', part.function_response, part.function_response?.response],
    ] as const) {
      if (!tool) continue
      const keys = [
        ...(tool.id ? [JSON.stringify([...scope, type, 'tool', tool.id])] : []),
        ...(event.id ? [JSON.stringify([...scope, type, 'event', event.id, index])] : []),
      ]
      const duplicate = keys.some(key => seen.has(key))
      for (const key of keys) seen.add(key)
      if (duplicate) continue
      messages.push({ type, author: event.author || '?', text: '', toolName: tool.name, toolPayload: payload,
        toolId: tool.id, eventId: event.id, invocationId: event.invocation_id, branch: event.branch,
        timestamp: event.timestamp })
    }
  }
  return messages
}
