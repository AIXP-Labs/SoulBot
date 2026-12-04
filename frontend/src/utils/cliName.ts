// 04 series doc 133 (user: 「要明确 cli 名称，例如 Claude Code、Codex，不要使用 default」): the badge names the CLI product.
// The backend's cli_name is a session namespace ("claude_cli", "codex_cli", … or "default_cli" when no *_CLI flag is set);
// /cli-info also carries cli_display, the name resolved from the effective provider. This helper prefers that, then maps
// known namespaces, and never shows "default".

const CLI_DISPLAY_NAMES: Record<string, string> = {
  claude_cli: 'Claude Code',
  codex_cli: 'Codex',
  opencode_cli: 'OpenCode',
  gemini_cli: 'Gemini CLI',
  openclaw_cli: 'OpenClaw',
}

export function cliDisplayName(cliName: string, cliDisplay?: string): string {
  const display = (cliDisplay || '').trim()
  if (display) return display
  const raw = (cliName || '').trim()
  if (!raw) return ''
  if (raw === 'default_cli' || raw === 'default') return CLI_DISPLAY_NAMES.claude_cli   // the implicit provider of the agent bootstrap
  if (CLI_DISPLAY_NAMES[raw]) return CLI_DISPLAY_NAMES[raw]
  const base = raw.endsWith('_cli') ? raw.slice(0, -4) : raw
  return base.split('_').filter(Boolean).map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')
}
