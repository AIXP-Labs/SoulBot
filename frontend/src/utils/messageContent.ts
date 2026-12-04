import { splitEngineBlocks, type MessageSegment } from './engineBlocks'

/** Display-only typed channels. Original ACP/session events are never rewritten. */
export interface MessageTextPart {
  text: string
  thought: boolean
  /** A reply/publication boundary must not join two plain parser contexts. */
  boundary?: string
}
export interface MessageContent { text: string; textParts?: MessageTextPart[] }

export function appendMessageText(message: MessageContent, text: string, thought: boolean, boundary?: string) {
  if (!text) return
  message.textParts ??= message.text ? [{ text: message.text, thought: false }] : []
  const last = message.textParts.at(-1)
  if (last && last.thought === thought && last.boundary === boundary) last.text += text
  else message.textParts.push({ text, thought, ...(boundary === undefined ? {} : { boundary }) })
  // Legacy callers use text for the visible answer only. Typed thought is kept
  // exclusively in its channel, never encoded as a textual control fence.
  if (!thought) message.text += text
}

export function splitMessageContent(text: string, parts?: MessageTextPart[], streaming = false): MessageSegment[] {
  if (!parts) return splitEngineBlocks(text) // Existing Engine business macros remain compatible.
  return parts.flatMap((part, index) => part.thought
    ? [{ kind: 'thinking' as const, text: part.text, open: streaming && index === parts.length - 1 }]
    : splitEngineBlocks(part.text))
}

export function displayedMessageRefs(text: string, parts?: MessageTextPart[]) {
  return splitMessageContent(text, parts).flatMap(segment => segment.kind === 'ref'
    ? [{ cache: segment.cache, file: segment.file, raw: segment.raw }] : [])
}

/** Poll insertions inspect only the current plain context, not prior thought. */
export function messageTail(message: MessageContent): string {
  if (!message.textParts) return message.text
  const last = message.textParts.at(-1)
  return last && !last.thought ? last.text : ''
}
