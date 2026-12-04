// doc 133: the CLI badge shows the product name, never "default"
import { describe, expect, it } from 'vitest'

import { cliDisplayName } from './cliName'

describe('cliDisplayName', () => {
  it('prefers the backend display name', () => {
    expect(cliDisplayName('default_cli', 'Codex')).toBe('Codex')
    expect(cliDisplayName('claude_cli', ' Claude Code ')).toBe('Claude Code')
  })
  it('maps known namespaces to product names', () => {
    expect(cliDisplayName('claude_cli')).toBe('Claude Code')
    expect(cliDisplayName('codex_cli')).toBe('Codex')
    expect(cliDisplayName('opencode_cli')).toBe('OpenCode')
    expect(cliDisplayName('gemini_cli')).toBe('Gemini CLI')
    expect(cliDisplayName('codex')).toBe('Codex')
  })
  it('never shows default', () => {
    expect(cliDisplayName('default_cli')).toBe('Claude Code')
    expect(cliDisplayName('default')).toBe('Claude Code')
    expect(cliDisplayName('')).toBe('')
  })
  it('title-cases a custom namespace', () => {
    expect(cliDisplayName('my_custom_cli')).toBe('My Custom')
  })
})
