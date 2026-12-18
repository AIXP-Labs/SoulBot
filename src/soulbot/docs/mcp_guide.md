# MCP Configuration and Trust Guide

MCP (Model Context Protocol) exposes tools to a provider session. Identify
which of these paths owns the call before changing permissions.

| Path | Who executes the operation | Where to look for the result |
|---|---|---|
| Declared Python tool | SoulBot invokes the registered function | Same native client and session |
| Restricted Codex Web call | SoulRun executes a permitted action | Direct reply to `soulrun_command` |
| External MCP server | The installed server | Provider and server configuration |

## SoulBot Python tools

SoulBot bridges declared Python tools for `claude-acp/*` Agents. For
`codex-acp/*`, the bridge requires `prompt_format="aisp_host"`, declared Host
tools, and advertised `systemPrompt` and HTTP MCP capabilities. On these
routes, SoulBot:

1. converts their function schemas to MCP tool schemas;
2. starts an authenticated Streamable HTTP endpoint on `127.0.0.1`;
3. gives each physical ACP client an independent bearer token;
4. captures the structured tool call;
5. executes the Python function through the normal SoulBot callback, timeout,
   State, Artifact, Event, and observability path; and
6. returns the completed result to the same ACP Session.

This endpoint is internal framework plumbing. Do not add it to a CLI config,
publish its URL, persist its token, or execute the same Python function in a
second MCP handler. On the native Codex bridge, a missing required capability
blocks that route. Never treat tool-shaped text as proof of execution.

For `prompt_format="aisp_host"`, stable Host policy goes into Claude's
trusted Session metadata or the top-level `systemPrompt` on the Codex Host
route. Dynamic SDK blocks and typed current-turn user input remain in an AISP
query referencing that policy. Their JSON `role` fields do not create native
ACP roles. SoulBot owns tool registration and dispatch, SoulACP handles
connector transport, and SoulRun executes AIAP programs and AISP skills.

## Restricted SoulRun calls on Codex Web

This route requires an active Web execution with `prompt_format="aisp_host"`,
a verified SoulRun entry and an empty final tool list. The host may inject
tools such as `search_history`. An existing native permission handler, MCP
server configuration, automatic approval or fallback precludes this route.
Keep those settings under the operator's control.

Only when the session advertises `soulrun_command` for this run, start with
`{"op":"next-node"}`. Use the current plan and the advertised schema for
later calls. SoulACP verifies the permission context. SoulBot checks the
current owner, session, call ID, tool and exact arguments for each use.
A single approval does not authorize another call, shell access or a human
decision. Additional package actions require a host policy. Stop at a human
gate or terminal result. Do not replay a call to collect its result.

## External MCP servers

The standard SoulBot `LlmAgent` and generated `.env` do not currently expose a
generic per-Agent `mcp_servers` setting. SoulBot builds `ACPConfig` from its
reviewed environment settings and registers the bridge selected for that request.

If the selected provider CLI supports MCP servers in its own configuration,
configure and authenticate them using that CLI's current documentation. CLI
configuration paths, transport support, inheritance, and Session behavior are
provider- and version-specific. Do not assume a server configured for one CLI
is visible to another, or that a provider-level server is available merely
because SoulBot sent an empty ACP `mcpServers` list.

Library integrations that need programmatic Session MCP definitions should
construct and validate `soulacp.ACPConfig(mcp_servers=[...])` in an explicit
integration layer. That is a code-level trust decision, not a supported
SoulBot `.env` shortcut. Preserve SoulBot's internal bridge entry when
customizing a bridged client. Replacing the list can remove declared Agent tools.

## Server definition shape

For a SoulACP stdio definition, use the absolute executable path on the host
running the provider, an `args` array of strings, and an `env` array of
`name`/`value` objects. Use `env: []` when the server needs no extra variables.

```json
{
  "name": "reviewed-server",
  "command": "/absolute/path/to/server-executable",
  "args": ["--flag", "value"],
  "env": [
    {"name": "LOG_LEVEL", "value": "info"}
  ]
}
```

Do not place a real secret in a tracked JSON file. Inject secrets through a
deployment secret manager or process environment, and confirm whether the ACP
client copies that environment into child processes.

## Security checklist

- Treat every MCP server as executable code with the SoulBot/CLI process
  permissions. Loopback transport is not an operating-system sandbox.
- Pin and review package origin and version; avoid runtime `npx -y` downloads
  in controlled deployments.
- Restrict filesystem roots, network destinations, database accounts, and
  destructive operations to the minimum required scope.
- Review the CLI's own approval and sandbox controls for untrusted or
  write-capable tools. Without a dedicated handler, `ACP_AUTO_APPROVE=true`
  permits automatic approval of compatible requests. Keep it off for restricted
  calls. OS access controls still apply. The old unprefixed
  `AUTO_APPROVE_PERMISSIONS` is not an `ACPConfig.from_env()` setting.
- Do not expose MCP bearer tokens, arguments, tool results, or credentials in
  logs, OTel attributes, screenshots, prompts, or support bundles.
- Set timeouts and idempotency controls at the actual I/O boundary. Cancelling
  an ACP wait cannot prove an external side effect did not finish.
- Review tool-name collisions. A provider built-in tool, external MCP tool,
  and SoulBot Python tool with similar names are not interchangeable.

## Troubleshooting

1. Confirm which provider and model the Agent selected.
2. For an external server, check CLI authentication and discovery outside
   SoulBot. Internal bridges exist only for their bound client or run.
3. Distinguish a provider built-in tool from an ACP Session MCP server.
4. For Python tools, check the final declarations. On Codex, verify
   `aisp_host` mode and the required ACP capabilities. For `soulrun_command`,
   check the active Web run and permission binding. Keep diagnostics private.
5. Treat `session/set_model` "Method not found" as a provider model-selection
   capability issue, not an MCP registration failure.
6. Never resolve a tool failure by disabling authentication, binding the MCP
   endpoint to a non-loopback address, or embedding tool instructions in user
   prompt text.
