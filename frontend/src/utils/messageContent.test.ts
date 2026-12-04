import { describe, expect, it } from 'vitest'
import { appendMessageText, displayedMessageRefs, messageTail, splitMessageContent, type MessageContent } from './messageContent'
import { splitEngineBlocks } from './engineBlocks'

describe('typed display channels', () => {
  it('preserves an entire typed thought verbatim without interpreting its embedded control syntax', () => {
    const raw = '\r\n:::thinking\nfirst\n:::\n:::gate Router\n⟦engine:2/node.03.Start.v1.txt⟧\n:::report Demo\n**secret** <b>example</b>\n:::麒麟🤖\r\n'
    const original = { content: { parts: [{ text: raw, thought: true }, { text: 'visible' }] } }
    const before = JSON.stringify(original)
    const message: MessageContent = { text: '' }
    for (const part of original.content.parts) appendMessageText(message, part.text, part.thought === true, 'reply')
    expect(splitMessageContent(message.text, message.textParts)).toEqual([
      { kind: 'thinking', text: raw, open: false }, { kind: 'markdown', text: 'visible' },
    ])
    expect(displayedMessageRefs(message.text, message.textParts)).toEqual([])
    expect(JSON.stringify(original)).toBe(before)
  })

  it('joins partial chunks only within one channel and reply parser context', () => {
    const message: MessageContent = { text: '' }
    appendMessageText(message, '⟦engine:2/node.03.', false, 'reply')
    appendMessageText(message, 'Start.v1.txt⟧', false, 'reply')
    expect(displayedMessageRefs(message.text, message.textParts).map(ref => ref.file)).toEqual(['node.03.Start.v1.txt'])
    appendMessageText(message, 'thought\n:::\n', true, 'reply')
    expect(messageTail(message)).toBe('')
    expect(splitMessageContent(message.text, message.textParts, true).at(-1)).toEqual({ kind: 'thinking', text: 'thought\n:::\n', open: true })
    appendMessageText(message, '⟦engine:2/node.04.', false, 'reply')
    appendMessageText(message, 'hidden', true, 'reply')
    appendMessageText(message, 'NLU.v1.txt⟧', false, 'reply')
    expect(displayedMessageRefs(message.text, message.textParts).map(ref => ref.file)).toEqual(['node.03.Start.v1.txt'])
    expect(messageTail(message)).toBe('NLU.v1.txt⟧')
  })

  it('does not let a different publication body close an earlier open report', () => {
    const message: MessageContent = { text: '' }
    appendMessageText(message, ':::report Demo\nopaque', false, 'canonical')
    appendMessageText(message, '⟦engine:2/node.03.Start.v1.txt⟧', false, 'publication')
    expect(displayedMessageRefs(message.text, message.textParts).map(ref => ref.file)).toEqual(['node.03.Start.v1.txt'])
  })

  it.each(['report', 'message', 'explain', 'answer', 'gate'])('keeps the existing Engine %s business macro compatible in plain text', field => {
    const text = `:::${field} Demo\noriginal body\n:::\n⟦engine:2/node.03.Start.v1.txt⟧`
    expect(splitMessageContent(text, [{ text, thought: false }])).toEqual(splitEngineBlocks(text))
  })

  it('keeps legacy text-only thinking fences compatible', () => {
    const text = ':::thinking\nlegacy body\n:::\nvisible'
    expect(splitMessageContent(text)).toEqual(splitEngineBlocks(text))
    expect(splitMessageContent(text).map(segment => segment.kind)).toEqual(['thinking', 'markdown'])
  })
})
