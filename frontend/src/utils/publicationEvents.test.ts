/// <reference types="node" />
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createHash, webcrypto } from 'node:crypto'
import type { AgentEvent, PresentationSpan } from '@/types'
import { inlineRefPlacement, publicationView } from './publicationEvents'

const events: AgentEvent[] = [
  { id: 'host', author: 'Agent', host_publication: { kind: 'engine_canonical_supplement', invocation_id: 'inv' }, content: { parts: [{ text: '\nHOST\n' }] } },
  { id: 'raw', author: 'Agent', content: { parts: [{ text: 'thought', thought: true }, { text: 'PLAN🤖\nAFTER\n' }] } },
]
const order: PresentationSpan[] = [
  { event_id: 'raw', parts: [{ index: 0 }, { index: 1, start_utf16: 0, end_utf16: 7 }] },
  { event_id: 'host' },
  { event_id: 'raw', parts: [{ index: 1, start_utf16: 7, end_utf16: 13 }] },
]
const text = (rows: AgentEvent[]) => rows.flatMap(row => row.content?.parts || []).map(part => part.text || '').join('')

describe('independent Engine event presentation', () => {
  it('interleaves only the host source without changing raw ACP or thought flags', () => {
    const before = JSON.stringify(events)
    const view = publicationView(events, order)
    expect(text(view)).toBe('thoughtPLAN🤖\n\nHOST\nAFTER\n')
    expect(view[0]?.content?.parts?.[0]?.thought).toBe(true)
    expect(JSON.stringify(events)).toBe(before)
  })
  it.each([
    [{ event_id: 'missing' }],
    [order[0]!, order[1]!],
    [{ event_id: 'raw', parts: [{ index: 1, start_utf16: -1, end_utf16: 3 }] }, order[1]!],
    [{ event_id: 'raw', parts: [{ index: 99 }] }, order[1]!],
    [{ event_id: 'raw' }, { event_id: 'raw' }, { event_id: 'host' }],
  ])('falls back to complete raw events for an invalid or lossy order', (...spans) => {
    expect(publicationView(events, spans as PresentationSpan[])).toBe(events)
  })
  it('leaves older history without source metadata untouched', () => {
    expect(publicationView(events)).toBe(events)
  })
})

describe('exact inline reference placement', () => {
  afterEach(() => vi.unstubAllGlobals())
  const source = { source_id: 'package', cache_name: '2', trace_id: 'trace' }
  const context = { agentName: 'Agent', sessionId: 'session', runId: 'run' }
  function fixture() {
    vi.stubGlobal('crypto', webcrypto)
    const prefix = 'thought🤖⟦engine:2/node.04.NLU.v1.txt⟧\nBEFORE🤖\n'
    const target: AgentEvent = { id: 'raw', author: 'Agent', invocation_id: 'inv', engine_source: source,
      content: { parts: [{ text: prefix.slice(0, prefix.indexOf('BEFORE')), thought: true },
        { text: `${prefix.slice(prefix.indexOf('BEFORE'))}⟦engine:2/node.04.NLU.v1.txt⟧\nAFTER` }] } }
    const refs = ['⟦engine:2/node.03.Start.v1.txt⟧', '⟦engine:2/plan.04.NLU.v1.txt⟧']
    const supplement: AgentEvent = { id: 'host', author: 'Agent', invocation_id: 'inv', engine_source: source,
      content: { parts: [{ text: refs.join('\n\n') }] }, host_publication: { kind: 'engine_canonical_supplement',
        invocation_id: 'inv', publication_origin: 'inline_engine', presentation_format: 'engine_refs.v1', target_event_id: 'raw', response_sequence: 1,
        agent_name: 'Agent', session_id: 'session', run_id: 'run', author: 'Agent', branch: null, ...source,
        refs, after_source_chars: Array.from(prefix).length, source_prefix_sha256: createHash('sha256').update(prefix).digest('hex') } }
    return { target, supplement }
  }
  it('checks Python codepoint offsets across thought and Unicode while preserving every input byte', async () => {
    const { target, supplement } = fixture(), before = JSON.stringify([target, supplement])
    expect(await inlineRefPlacement(target, supplement, context)).toEqual({ source,
      files: ['node.03.Start.v1.txt', 'plan.04.NLU.v1.txt'], beforeFile: 'node.04.NLU.v1.txt' })
    expect(JSON.stringify([target, supplement])).toBe(before)
  })
  it.each(['target', 'author', 'branch', 'invocation', 'source', 'cache', 'trace', 'agent', 'session', 'run', 'prefix', 'offset', 'sequence', 'format'])(
    'keeps the independent supplement position for a mismatched %s', async mismatch => {
      const { target, supplement } = fixture(), meta = supplement.host_publication!
      if (mismatch === 'target') meta.target_event_id = 'other'
      if (mismatch === 'author') supplement.author = meta.author = 'Child'
      if (mismatch === 'branch') supplement.branch = meta.branch = 'child'
      if (mismatch === 'invocation') supplement.invocation_id = meta.invocation_id = 'other'
      if (mismatch === 'source') supplement.engine_source = { ...source, source_id: 'directory' }
      if (mismatch === 'cache') supplement.engine_source = { ...source, cache_name: '3' }
      if (mismatch === 'trace') supplement.engine_source = { ...source, trace_id: 'other' }
      if (mismatch === 'agent') meta.agent_name = 'Child'
      if (mismatch === 'session') meta.session_id = 'other'
      if (mismatch === 'run') meta.run_id = 'other'
      if (mismatch === 'prefix') meta.source_prefix_sha256 = '0'.repeat(64)
      if (mismatch === 'offset') meta.after_source_chars! += 1
      if (mismatch === 'sequence') meta.response_sequence = 0
      if (mismatch === 'format') meta.presentation_format = 'unknown.v2'
      expect(await inlineRefPlacement(target, supplement, context)).toBeNull()
    })
  it.each(['menu.q1.txt', 'final_answer.txt', 'evidence.txt', 'ended.txt'])('does not move %s using an inline plan/node supplement', async file => {
    const { target, supplement } = fixture()
    supplement.host_publication!.refs = [`⟦engine:2/${file}⟧`]
    supplement.content!.parts = [{ text: supplement.host_publication!.refs[0] }]
    expect(await inlineRefPlacement(target, supplement, context)).toBeNull()
  })
  it('places the Host-verified immutable plan/node snapshot filename shapes too', async () => {
    const { target, supplement } = fixture()
    supplement.host_publication!.refs = supplement.host_publication!.refs!.map(ref => ref.replace('.v1.txt', `.v1.${'a'.repeat(64)}.txt`))
    supplement.content!.parts = [{ text: supplement.host_publication!.refs!.join('\n\n') }]
    expect((await inlineRefPlacement(target, supplement, context))?.files).toEqual([
      `node.03.Start.v1.${'a'.repeat(64)}.txt`, `plan.04.NLU.v1.${'a'.repeat(64)}.txt`])
  })
  it.each([true, false])('never treats thought text as public reference coverage or an anchor (%s)', async valid => {
    const { target, supplement } = fixture(), meta = supplement.host_publication!
    target.content!.parts![0]!.text += meta.refs![0]
    const flat = target.content!.parts!.map(part => part.text ?? '').join('')
    const token = '⟦engine:2/node.04.NLU.v1.txt⟧'
    const prefix = flat.slice(0, valid ? flat.lastIndexOf(token) : flat.indexOf(token))
    meta.after_source_chars = Array.from(prefix).length
    meta.source_prefix_sha256 = createHash('sha256').update(prefix).digest('hex')
    const placement = await inlineRefPlacement(target, supplement, context)
    if (valid) expect(placement?.beforeFile).toBe('node.04.NLU.v1.txt')
    else expect(placement).toBeNull()
  })
  it('keeps a supplement independent if its reference is already in the raw target', async () => {
    const { target, supplement } = fixture()
    target.content!.parts!.push({ text: supplement.host_publication!.refs![0] })
    expect(await inlineRefPlacement(target, supplement, context)).toBeNull()
  })
  it('preserves the independent position when exact prefix verification is unavailable', async () => {
    const { target, supplement } = fixture()
    vi.stubGlobal('crypto', {})
    expect(await inlineRefPlacement(target, supplement, context)).toBeNull()
  })
  it.each([true, false])('counts opaque report tokens as missing and accepts only its outer reference anchor (%s)', async outside => {
    const { target, supplement } = fixture(), meta = supplement.host_publication!
    const missing = '⟦engine:2/node.03.Start.v1.txt⟧', next = '⟦engine:2/node.04.NLU.v1.txt⟧'
    const text = `:::report Other\n${missing}\n${next}\n:::\nOUTER\n${next}`
    target.content!.parts = [{ text }]
    meta.refs = [missing]; supplement.content!.parts = [{ text: missing }]
    const prefix = text.slice(0, outside ? text.lastIndexOf(next) : text.indexOf(next))
    meta.after_source_chars = Array.from(prefix).length
    meta.source_prefix_sha256 = createHash('sha256').update(prefix).digest('hex')
    const result = await inlineRefPlacement(target, supplement, context)
    if (outside) expect(result).toEqual({ source, files: ['node.03.Start.v1.txt'], beforeFile: 'node.04.NLU.v1.txt' })
    else expect(result).toBeNull()
  })
  it('uses the parser-normalized filename for an annotated outer anchor', async () => {
    const { target, supplement } = fixture()
    target.content!.parts![1]!.text = target.content!.parts![1]!.text!.replace('node.04.NLU.v1.txt', 'node.04.NLU （node info）.v1.txt ')
    expect((await inlineRefPlacement(target, supplement, context))?.beforeFile).toBe('node.04.NLU.v1.txt')
  })
  it('does not move an explicitly independent publication even when its old prefix fields match', async () => {
    const { target, supplement } = fixture()
    supplement.host_publication!.placement = 'independent'
    expect(await inlineRefPlacement(target, supplement, context)).toBeNull()
  })
})
