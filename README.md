# SoulBot

**AI Agent Framework with AISOP Protocol and AIAP Package System**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green.svg)](LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub-Actions-2088ff?logo=githubactions)](https://github.com/AIXP-Labs/SoulBot/actions)

[中文文档](README_CN.md) | English

[Quick start](#readme-quick-start) · [Responsibilities and architecture](#readme-architecture) · [Configuration](#readme-configuration) · [API](#readme-api) · [Testing](#readme-testing) · [Documentation](#readme-docs)

## What is SoulBot?

SoulBot is a Python-based AI Agent framework that connects to LLMs through CLI subprocesses using the ACP protocol (via [soulacp](https://soulacp.dev)). Account-authenticated CLIs can be used without storing provider API keys in SoulBot. Agents that explicitly select AISOP define behavior through **AISOP blueprints** (`.aisop.json`, Mermaid flowcharts or structured JSON flows) and are extended through **AIAP packages** (`*_aiap`), making execution structure and governance constraints explicit, auditable, and version-controlled while improving reproducibility.

### Key Features

- **CLI-Backed LLM Access** — Connects through Claude Code, Codex CLI, OpenCode, or Gemini CLI subprocesses powered by [soulacp](https://soulacp.dev)
- **Multi-Backend Switching** — Select Claude, Codex, OpenCode, or Gemini with one setting in `.env`
- **AISOP Protocol** — Explicitly enabled Agents use `.aisop.json` (Mermaid flowcharts or structured JSON flows) blueprints
- **AIAP Package System** — Hot-pluggable capability packages (`*_aiap`) with AISOP entry points, extending agent functionality
- **AISP Skills** — Directory-based AI Skill packages (`*_aisp/`) declare contract red lines and human approval gates in `aisp.aisop.json`. SoulRun executes skills and enforces gates bound to mechanisms it supports.
- **Agent Composition** — Single agent, multi-agent routing, Sequential / Parallel / Loop workflows
- **Tool System** — Python functions auto-wrapped as LLM-callable tools
- **Multi-Channel** — Terminal CLI, Web Dev UI, Telegram Bot
- **Streaming Output** — SSE in the Web UI and incremental updates in Telegram

SoulBot hosts agents and manages sessions, scheduling, delivery, and Web UI recovery.
SoulRun executes AIAP programs and AISP skills. SoulACP connects agents to model
providers. See [responsibilities and architecture](#readme-architecture) for details.

---

<a id="readme-quick-start"></a>

## Quick Start

### Prerequisites

- Python 3.11+.
- Node.js and npm if you use the npm installation commands below or build the Web UI.
- At least one configured backend from the table below.

| Tool | Install | Authenticate |
|------|---------|--------------|
| [Claude Code](https://code.claude.com/docs/en/setup) (optional override) | Use a compatible CLI with `CLAUDE_CODE_EXECUTABLE` | Authenticate the selected CLI |
| [Claude Agent ACP](https://www.npmjs.com/package/@agentclientprotocol/claude-agent-acp) (required by the Claude backend) | `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.114.0"` | `claude-agent-acp --cli auth login` |
| [Codex ACP](https://www.npmjs.com/package/@agentclientprotocol/codex-acp) | `npm install -g "@agentclientprotocol/codex-acp@>=2.13.0"` | `codex-acp cli login` |
| [OpenCode](https://opencode.ai/docs/) | `npm install -g opencode-ai` | `opencode auth login` (provider-dependent) |
| [Gemini CLI](https://geminicli.com/docs/get-started/installation/) | `npm install -g @google/gemini-cli` | [Individual Gemini CLI access](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals) has ended. Use supported [Gemini API key](https://geminicli.com/docs/get-started/authentication/#use-gemini-api-key) or [Vertex AI](https://geminicli.com/docs/get-started/authentication/#use-vertex-ai) credentials |

> Claude/Codex backends use separate ACP adapter packages; upgrading the global `claude` or `codex` alone does not upgrade those adapters or their bundled CLIs. For OpenCode/Gemini, SoulACP starts the CLI's native ACP mode. The installation commands follow SoulACP 0.2.7 guidance. See [DEPENDENCIES.md](DEPENDENCIES.md) for dependency policy and verified baselines.

The launcher uses SoulACP public provider discovery functions. SoulACP owns the supported Claude adapter aliases (`claude-agent-acp` and `claude-code-acp`); SoulBot does not maintain a separate alias list.

> **Recommended combination:** Claude Code with **Claude Opus 5.5+**, or Codex CLI with **Codex 6.2 Sol+**, using account authentication. Model availability and CLI-side model selection depend on the installed CLI version, account or subscription, and provider.

### Install

Install from a checkout of the V1.0.0 source. If you clone the repository,
select the intended revision before installing. See the [release notes](CHANGELOG.md)
for the release date. Verify that the matching distribution is available before
installing SoulBot from a package index.

Installation requires resolvable `soulacp>=0.2.7` and `soulrun>=1.0.1`. Stop if a required distribution is unavailable from your approved source. Verify public availability separately from qualification of local wheels.

The root `uv.lock` resolves public SoulACP 0.2.7 and SoulRun 1.0.1 for development and tests. pip source installs resolve from `pyproject.toml`. Archived locks describe historical environments. For production maintenance, use the active release proof, its exact recovery artifacts and the operations record. See the [dependency and lock policy](DEPENDENCIES.md).

```bash
git clone https://github.com/AIXP-Labs/SoulBot.git
cd SoulBot
```

Create and activate a virtual environment using the steps in [INSTALL.md](INSTALL.md),
then run:

```bash
python -m pip install -e ".[sqlite]"
```

The terminal, Web and API commands use SQLite Session persistence by default, so the
quick start installs the `sqlite` extra. Telegram additionally needs `telegram`: use
`python -m pip install -e ".[sqlite,telegram]"`. Core-only installation remains available
for library use with explicitly selected services.

### First-time setup

Before running, copy the example config only if `.env` does not already exist. Preserve existing configuration and the tracked template.

PowerShell:

```powershell
$envFile = 'examples\simple\Soul_Agent\.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath examples\simple\Soul_Agent\.env.example -Destination $envFile -ErrorAction Stop
}
```

macOS/Linux:

```bash
if [ ! -e examples/simple/Soul_Agent/.env ]; then
  cp examples/simple/Soul_Agent/.env.example examples/simple/Soul_Agent/.env
fi
```

Open `.env` and set exactly one LLM backend to `true` (Claude, Codex, OpenCode, or Gemini).

### Run

`python start.py --check` checks the checkout, Python environment, and local CLI
and Agent discovery. Model login and a real request are verified separately.

```bash
# Check local startup prerequisites
python start.py --check

# Simple mode (one-click Web Dev UI)
python start.py

# Web Dev UI (open http://127.0.0.1:2026)
soulbot web --agents-dir examples/simple

# Terminal interactive mode
soulbot run examples/simple/Soul_Agent

# Telegram Bot
soulbot telegram examples/simple/Soul_Agent
```

If the requested Web port is occupied, `start.py` offers three choices only
in an interactive terminal: use a suggested port, replace a lease-verified
SoulBot instance, or exit safely (the default). Background jobs, redirected
stdin, and CI never wait for input; select an explicit policy with
`--on-port-conflict next|replace|exit`. Replacement requests graceful Uvicorn
shutdown first. `--force-replace` permits a hard fallback only while the PID,
port, command, and random instance token still match; unknown processes are
never terminated. A parallel instance shares the same `agents-dir` runtime
data, and its Telegram polling is disabled unless `--telegram` was explicit.

### Create Your Own Agent

```bash
soulbot create my_agent
```

This generates:

```text
my_agent/
├── agent.py                        # Explicit SoulRun backend; normal-turn preparation and separate Host heartbeat
├── .env                            # Local backend config; do not commit credentials
├── .env.example                    # Public configuration template
├── aiap/                           # Initially empty mounts + aiap_list.py registry generator
├── aisp/                           # Initially empty mounts + aisp_list.py + _shared/
├── prompt.aisp.aisop.json          # Host-internal prompt asset; Python loads it as AISP JSON
└── heartbeat.aisp.aisop.json        # Host heartbeat AISP blueprint
```

The basic scaffold starts with zero installed AIAP packages and AISP skills: the generated indexes contain `packages: []` and `skills: []`. Its prompt and heartbeat are Host-internal assets, not installed business packages or skills. Install complete, independently reviewed packages explicitly; empty indexes do not promise any business capability or result.

The generated AISOP Agent explicitly selects `engine_backend='soulrun'` and uses installed [SoulRun](https://soulrun.dev), with normal-turn runs in `.soulrun_cache/` created on first use. Heartbeat loads and renders AISP through a separate Host branch, bypassing that normal-turn SoulRun call. An ordinary `LlmAgent` does not implicitly execute AISOP. SoulBot owns hosting and presentation, SoulRun owns matching, workflow state and gates, SoulACP owns client transport, and the provider CLI owns its native execution capabilities. The engine is not copied into each Agent.

The scaffold creates `.env` and `.env.example`; edit `.env` to select the backend.
For Web/API, shared configuration loads from the agents directory and then a
verified SoulBot source checkout root as a fallback. Wheel installs do not search
installation ancestors or add a separate current-directory dotenv search;
Agent-specific values are overlaid only during
that Agent's import. Process-wide settings belong in the shared environment. The
`run`/`telegram` commands load the selected Agent directory and then its parent.
Already-set process variables are not overwritten by those CLI dotenv loads.

Then run:

```bash
soulbot run my_agent
```

---

<a id="readme-architecture"></a>

## Architecture

SoulBot is the framework, SoulRun the executor, and SoulACP the connector:

| Component | Responsibility |
|-----------|----------------|
| SoulBot | Agent hosting, sessions, scheduling, tool entry points, channels, and Web presentation |
| SoulRun | Explicit AISOP execution, node/graph state, execution ledger, and implemented gates |
| SoulACP | ACP connections, CLI lifecycle, and native option confirmation |
| Provider CLI | Model access and that CLI's own tools, permissions, and sandbox capabilities |

### AISOP + AIAP + AISP

SoulBot introduces three core concepts:

| Concept | Description |
|---------|-------------|
| **AISOP V1.0.0** | AI Standard Operating Protocol — a JSON-based blueprint protocol that defines agent behavior through **Mermaid flowcharts or structured JSON flows** |
| **AIAP Packages** | AI Application Packages — hot-pluggable capability modules (`*_aiap/`) with AISOP entry point (`main.aisop.json`) |
| **AISP Skills** | AI Skill Protocol — directory packages (`*_aisp/`) whose canonical `aisp.aisop.json` carries an `aisp_contract`, non-negotiable red lines, and human gates |

AISOP is the single blueprint execution protocol: use `.aisop.json` and
`user.content.aisop.main` for either representation. Retired AISIP file extensions,
content keys and protocol declarations are rejected, not silently converted.
Existing execution records are not rewritten. See the [migration guide](GUIDE.md#134-aisop-单协议迁移).

**The key insight**: flowcharts define explicit execution paths, while prompts provide context and constraints. AISOP uses Mermaid syntax for visualization. This separation makes control flow auditable and version-controlled and improves reproducibility; model output remains dependent on the selected CLI, model, and provider.

```text
Configured AISOP Agent:
SoulBot Runner -> agent.py: _router_instruction() -> installed soulrun.run(...)
    -> SoulRun program registry, dispatch, state and HSAW
    -> LlmAgent (engine_backend='soulrun') -> SoulACP -> provider CLI
    -> validated tool calls, Engine submissions and human answers
    -> ACP text + independent verified Host publications -> user
```

SoulRun executes AISOP. Contract red lines are enforced only when bound to an `enforced_by` mechanism actually supported by the installed executor. A declaration alone does not prove that every gate ran or provide an OS sandbox; check runtime receipts for halt and human-resolution outcomes. Current routing stops and asks the user when multiple candidates are ambiguous (Axiom 0).

### Governance Domains

AIAP is described through three responsibility domains. This separates protocol
and runtime ownership; it does not imply decentralized maintainer control:

- **aisop.dev** (Seed Layer): Defines the unchangeable format structure.
- **aiap.dev** (Authority Layer): Defines the evolving governance rules.
- **soulbot.dev** (Host Runtime): Host framework integration; installed SoulRun owns AISOP execution state and gates.

### System Architecture

```text
Entry Points
├── CLI Terminal     →  soulbot run <agent_dir>
├── Web Dev UI       →  soulbot web --agents-dir <dir>
├── API Server       →  soulbot api-server --agents-dir <dir>
└── Telegram Bot     →  soulbot telegram <agent_dir>
         ↓
Runner
├── Agent Tree       →  LlmAgent / SequentialAgent / ParallelAgent / LoopAgent
├── AISOP backend     →  installed SoulRun, only when explicitly selected
├── Tool Calls       →  FunctionTool / AgentTool / TransferToAgentTool
├── CMD System       →  Embedded commands (scheduling, etc.)
├── Sessions         →  InMemory / SQLite + State delta
├── EventBus         →  pub/sub + filtering + priority
└── Streaming        →  partial Events → SSE / Telegram typewriter
         ↓
Model Layer
├── ModelRegistry    →  regex matching → adapter selection
└── ACPLlm           →  soulacp library
     (soulacp wraps CLI subprocesses as JSON-RPC clients;
      supports claude-acp/* | codex-acp/* | opencode-acp/* | gemini-acp/*)
```

---

## Agent Development

### Minimal Agent

```python
from soulbot.agents import LlmAgent

root_agent = LlmAgent(
    name="my_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="You are a helpful assistant.",
)
```

### Agent with Tools

```python
from soulbot.agents import LlmAgent

def get_weather(city: str) -> dict:
    """Get weather for a city."""
    return {"city": city, "temp": 25, "condition": "sunny"}

root_agent = LlmAgent(
    name="weather_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="You can check weather for any city.",
    tools=[get_weather],
)
```

Functions are auto-wrapped as LLM tools: function name becomes tool name, docstring becomes description, type hints become JSON Schema.

For `claude-acp/*`, SoulBot advertises these host tools through an authenticated
loopback MCP endpoint instead of embedding pseudo-tool instructions in user text.
Claude selects a real MCP tool; SoulBot executes the Python function through the
normal callback, timeout, State, Event, and audit lifecycle, not in a second MCP
handler. This is not a cross-crash business exactly-once guarantee; see the
[native bridge contract](docs/guide/03-acp-native-tool-bridge.md).
Plain-text instructions travel in trusted ACP session metadata, including for
Agents without declared tools. The AISP Host path places stable Host rules and
the SDK policy fingerprint in trusted metadata; dynamic SDK material, heartbeat,
and user data remain in one current-turn AISP query and do not become trusted
policy. Dynamic material stays request-local and does not create new pools. A
trusted policy change rotates the Claude provider session without simulating
prior roles as text. The AISP query is a current-turn envelope, not the raw user message.

For `codex-acp/*`, Agents using `prompt_format="aisp_host"` with declared Host
tools use the same authenticated MCP capture, Host execution, and cached-result
path. Stable Host policy travels in Codex's advertised top-level
`systemPrompt` append role, separately from current user data; missing HTTP MCP
or system-policy capability fails closed. This path accepts tool selections
from the registered MCP bridge, never from message JSON or reasoning text.
Cached results must belong to the same native client and session. Legacy Codex
text instructions and Agents without Host tools retain their existing path.
Public SoulACP 0.2.7 provides typed permission requests and client-validated
context. Tool authorization follows the application's permission policy and
SoulBot's separate Host tool checks. Earlier qualification of the unpublished
`soulacp==0.2.6+codex259` wheel remains scoped to that historical candidate.

### Explicit Host Tool Authorization

ACP permission replies and the CLI sandbox do not authorize every Python function
executed by SoulBot. To enforce a static whole-tool policy at the Host entry,
install an explicit before-tool callback:

```python
from soulbot.callbacks.tool_authorization import authorize_host_tools

root_agent.before_tool_callback = authorize_host_tools({"get_weather": True})
```

Use exact registered tool names and bool values. Only `True` proceeds; `False`
and missing names raise `HostToolAuthorizationDenied` before the function or
previous callbacks execute. The policy is copied at construction; an empty map
denies all tools. Agents without this helper keep their existing behavior.

To preserve an existing callback, pass it as
`before_tool_callback=existing_callback` to `authorize_host_tools`. It runs only
after allow; its `None`, cached-result, async, and error behavior is preserved.
Falsey callable objects retain the framework's existing skip behavior.
Construct a separate policy for each Agent, including children when needed.
This is not parameter-level validation, one-time human consent, or an Engine
HSAW decision. `ACP_AUTO_APPROVE` keeps its native ACP meaning; it is not a global
Host-function switch. A function-call event can represent an attempted call,
not actual execution. This helper does not isolate untrusted in-process code.

### Multi-Agent Routing

```python
from soulbot.agents import LlmAgent

billing = LlmAgent(name="billing", model="claude-acp/claude-opus-5-5",
                    description="Handles billing questions",
                    instruction="You are a billing specialist.")

tech = LlmAgent(name="tech", model="claude-acp/claude-opus-5-5",
                description="Handles technical issues",
                instruction="You are tech support.")

root_agent = LlmAgent(
    name="router",
    model="claude-acp/claude-opus-5-5",
    instruction="Route user to the appropriate specialist.",
    sub_agents=[billing, tech],
)
```

Each Agent instance belongs to exactly one position in one Agent tree; create
separate instances when a workflow needs repeated steps. `LlmAgent` direct
sub-agent names must be unique, and its framework-owned `transfer_to_agent`
tool resolves only an owned direct child. `ParallelAgent` and
`SequentialAgent` may still use distinct same-name instances; parallel branch
paths disambiguate them with stable `@1`, `@2`, ... suffixes. Tree edges are
read-only after construction. Use `agent_path` plus `find_agent_by_path()` for
stable lookup, `find_agents(name)` to inspect every match, or
`resolve_agent(name)` when ambiguity must fail explicitly. The legacy
`find_agent(name)` keeps first-match behavior and warns on duplicate names.

### Workflow Agents

```python
from soulbot.agents import LlmAgent, SequentialAgent, ParallelAgent, LoopAgent

# Sequential: run agents in order
root_agent = SequentialAgent(name="pipeline", sub_agents=[analyzer, responder])

# Parallel: run agents concurrently
root_agent = ParallelAgent(name="parallel", sub_agents=[search, summarize])

# Loop: repeat until escalation
root_agent = LoopAgent(name="refiner", sub_agents=[draft, review], max_iterations=3)
```

Parallel branches receive detached mutable runtime configuration and Session
snapshots while sharing invocation-wide call budgets. Once an
`end_invocation` or escalation Event is accepted, remaining branches are
cancelled; closing the stream before acceptance rolls provisional State and
control back. `LoopAgent.max_iterations` must be a positive integer, and
post-construction Agent-tree corruption is rejected before workflow execution.

### AISP Skills & aisp_store

`examples/simple/aisp_store/` contains seven example AISP skills. The repository's `Soul_Agent` ships without preinstalled AIAP programs or AISP skills.

| Skill | What it shows |
|---|---|
| `aisp_creator_evolution_aisp` v1.1.0 | Creates and evolves AISP skills from a chat request once installed |
| `commit_message_helper_aisp` v1.2.0 | Generates and validates Conventional Commits messages offline and explains their SemVer impact |
| `webapp_testing_aisp` v1.3.0 | Research-driven evolution chain (v1.0 → v1.3), Playwright web testing |
| `mcp_builder_aisp` v2.0.0 | MCP server builder — a live SemVer MAJOR (predicate-flip) case |
| `yijing_aisp` | I-Ching divination — the first AISP skill ever run natively by the engine |
| `random_draw_aisp` | Unbiased random pick (CSPRNG, offline) — created end-to-end by the creator skill |
| `redline_breach_test_aisp` | **Hard-gate probe**: deliberately violates its own red line — a conforming runtime MUST halt at `breach.step2`. Clone and verify it yourself |

- **Install from a checkout.** Copy the complete program folder from `examples/simple/aiap_store/` into `Soul_Agent/aiap/`, or the complete skill folder from `examples/simple/aisp_store/` into `Soul_Agent/aisp/`. From the Agent directory, run `python -B aiap/aiap_list.py --json` or `python -B aisp/aisp_list.py --json` to scan the installed folders and rebuild the corresponding index.
- **Create** new skills by chatting (e.g. `创建一个 AISP 技能:...`) — if several creators cover the intent and none is named, the router stops and asks you (Axiom 0); follow the selected creator's output-directory rules or explicit output path, and verify its receipt.
- **Use the Web UI.** Open `#/store`, choose a program or skill from the GitHub Store, and select the Agent to install it into. The Store shows version status and warns before overwriting a newer local version. The Agent settings page also installs or removes skills from the local store.

---

<a id="readme-configuration"></a>

## Configuration

### .env Reference

The basic scaffold and repository example select `claude-acp/claude-opus-5-5` and `codex-acp/gpt-6.2-sol` in their public templates, with Claude enabled by default. Set exactly one backend flag to `true` and use models advertised by your CLI account. The alias values below are examples.

```env
# LLM backend (set exactly one to true)
CLAUDE_CLI=true
CODEX_CLI=false
OPENCODE_CLI=false
GEMINI_CLI=false

# Claude and Codex template defaults, plus other provider examples
CLAUDE_MODEL=claude-acp/claude-opus-5-5
CODEX_MODEL=codex-acp/gpt-6.2-sol
OPENCODE_MODEL=opencode-acp/opencode/claude-opus-5
GEMINI_MODEL=gemini-acp/gemini-3-flash-preview

# Behavior
ACP_ENABLE_FALLBACK=false     # Optional pre-prompt provider fallback only
ACP_AUTO_APPROVE=false        # New configurations require explicit opt-in to auto-approve
SHOW_THOUGHTS=true            # Show standard typed ACP thought text locally

# Telegram (optional)
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_USER_IDS=
TELEGRAM_ALLOW_ALL_USERS=false
SOULBOT_TELEGRAM_SHARED_USER=false

# Host Session Run retention
SOULBOT_RUN_RETENTION_DAYS=30 # Terminal Session run journals; 0 disables age cleanup

# Local OTel JSONL retention is opt-in
SOULBOT_OTEL_RETENTION_ENABLED=false
```

Put Telegram, Run retention, and local telemetry settings in the host process environment or the shared `--agents-dir` dotenv file for Web/API. Put Agent provider and model settings in that Agent’s `.env`. See [environment variable scope](GUIDE.md#十环境变量参考).

See the repository's [`.env.example`](https://github.com/AIXP-Labs/SoulBot/blob/main/examples/simple/Soul_Agent/.env.example) for Codex reasoning, sandbox, approval, and network controls plus OpenCode-specific settings; examples are not included in the distribution archives. Review permission settings before enabling broad filesystem or network access. Model aliases and dynamic model switching are CLI/provider capabilities; a CLI may reject an unsupported alias or use its configured default.

`ACP_AUTO_APPROVE` and `ACP_ENABLE_FALLBACK` are read by SoulACP when the Agent
is constructed. The legacy template names `AUTO_APPROVE_PERMISSIONS` and
`ENABLE_FALLBACK` are not aliases for these controls. Native permission approval
does not grant Host-tool authorization or satisfy a SoulRun confirmation gate.
Fallback does not authorize replay after a prompt or native tool may have started.

### Publication Identity and Native Permissions

SoulBot owns conversations, scheduling, delivery and UI recovery; SoulRun owns graph/node execution and its ledger; SoulACP connects models and confirms native options. `GET /version` retains the package version and can report recorded Host release/source/frontend identifiers. The header shows that release ID; absent metadata remains unrecorded.

Explicit legacy Codex permissions that cannot be applied accurately now fail before prompting instead of continuing after a warning. Existing unsupported read-only/workspace-write combinations require an intentional configuration update. Unset keys retain the provider default; do not automatically widen them to full access. A supported explicit full-access request still requires connector confirmation. Saving/reloading configuration is separate from permission confirmation; see the [guide](GUIDE.md).

### Runtime Resource Limits

`RunConfig` applies invocation-wide defaults of 50 LLM calls, 200 tool calls,
32 tool calls from one model response, 32 Parallel branches, and 8 concurrently
executing tools. Model history is projected at complete user-turn boundaries
with a 100-event target and a conservative 256,000-token input budget that also
counts system instructions and tool schemas. A single current turn that cannot
fit produces a typed budget error Event at Runner boundaries; direct request
construction raises `HistoryTokenBudgetExceededError`. SoulBot never deletes
the underlying Session events to make a prompt fit. Set `max_history_events` or
`max_history_tokens` to `0`/`None` only when an external bound is intentional.

ACP adapters capture an immutable connection-policy snapshot when the Agent is
constructed. Timeout, pool, working-directory, tool-capability, launch
environment, and credential-source changes receive a different opaque pool
identity. Pool diagnostics expose only policy and process-local references,
never credential values, MCP configuration, Session IDs, or subprocess
environment values.

### Model Name Formats

| Format | Adapter |
|--------|---------|
| `claude-acp/<model>` | Claude Code |
| `codex-acp/<model>` | Codex CLI |
| `opencode-acp/<provider>/<model>` | OpenCode provider and model |
| `gemini-acp/<model>` | Gemini CLI |

---

## CLI Commands

| Command | Description |
|---------|-------------|
| `soulbot run <agent_path>` | Terminal interactive mode |
| `soulbot web --agents-dir <dir>` | Web Dev UI + API Server |
| `soulbot api-server --agents-dir <dir>` | API Server only (no UI) |
| `soulbot telegram <agent_path>` | Telegram Bot |
| `soulbot create <name>` | Scaffold a new agent project |

If the package is importable but the console script is not on `PATH`, use
`python -m soulbot` instead of `soulbot`. In a `src/` checkout this still
requires an editable/regular install or an explicit `PYTHONPATH=src`.

---

## Web Dev UI

```bash
soulbot web --agents-dir examples/simple
# Open http://127.0.0.1:2026
```

Features: sanitized Markdown rendering, SSE streaming, live long-run activity and elapsed time, per-request stop control, agent switching, session management, dark theme, **Store page** (browse / download / install AIAP programs **and AISP skills** from GitHub, **version-aware**: Up to date / Update x→y / Local-newer warning with safe overwrite), **per-agent AISP skill management** (settings page: one-click install/uninstall from the local store; registry refreshes when SoulRun loads the writable skill directory). Model-controlled HTML is sanitized with DOMPurify and served under a restrictive Content Security Policy.

Request-bound and background SSE connections belong to the complete selected Agent and Session identity. Switching Agent, Session, or page detaches the browser subscriber but does not cancel the backend run. Completed content is read directly from saved Session history. Active runs use a bounded durable snapshot followed by live SSE; specific incomplete or failed-history cases use journal recovery. Displaying history does not rerun nodes or call a model. Identity and generation checks prevent late callbacks from writing into another conversation.

For ACP-backed long runs, the status strip consumes only allowlisted and throttled `tool`, `plan`, and `reasoning` activity metadata, omitting raw commands, paths, arguments, and tool payloads. Activity events remain transient. This is not a redaction guarantee for ordinary ACP text, which can contain such information.

`SHOW_THOUGHTS` is a local disclosure policy captured when the Agent is constructed and defaults to `true`. With `true`, standard `agent_thought_chunk` and message text enter the same ordered `Content` stream unchanged. With `false`, only successfully parsed standard thought chunks are discarded before Web, Telegram, final accumulated `Content`, and new Session SQLite persistence; every `agent_message_chunk` remains byte-for-byte and order preserving, even when it looks like reasoning. Untyped compatibility clients are treated entirely as message text rather than filtered by guesswork. Web keeps one request-owned reply bubble, and Telegram edits one plain-text reply in place, splitting only at its hard message limit. Compatible recent Claude sessions request summarized reasoning independently of this visibility setting when Provider policy allows, so `false` is not a reasoning-effort or cost control; explicit `MAX_THINKING_TOKENS=0` and Provider-native controls remain authoritative. Existing Session history is not retroactively rewritten.

Verified Engine publications missing from model delivery may appear as independent Host canonical supplements. They do not replace, clear, summarize, or reorder the original ACP stream; see [frontend delivery boundaries](frontend/README.md).

**Stop** explicitly cancels the Session run and asks the provider to stop; merely navigating away does not. If a Stop request for a known Run ID fails, the page keeps the received text and error notice, detaches local observation, and offers an explicit Retry Stop for that original Run. Switching Agent/Session, leaving the page, or sending a new message invalidates that offer. This Retry Stop action never automatically retries, reattaches, or replays execution. Cancellation cannot roll back writes that already completed. `ACP_OUTCOME_UNKNOWN` is therefore never replayed automatically; inspect durable task state and continue in the same SoulBot Session.

An interrupted observation stream does not establish that its Run has ended. If status metadata is unavailable, the page keeps the received text and known Run target, shows status as unconfirmed, and retains Stop while Send remains disabled. Resume Observation explicitly reads and reattaches to that original Run; it never starts a new execution. A verified terminal record retires the Run controls. Switching Agent or Session and leaving the page retire the old observation scope.

An ACP prompt error remains non-replayable even when its message mentions a context limit or no text was received: native tools may already have run. SoulBot does not rotate and resend that prompt. Connection initialization and a refused session resume may retry only before the prompt method is entered. An explicit `ACPAuthenticationError` ends with `ACP_AUTHENTICATION_FAILED`; global fallback does not override this result. Re-authentication or a deliberate fresh request is a separate caller action.

Every Web/Telegram run is journaled after the public Event boundary in `<agents-dir>/data/soulbot_runs.db`. SQLite commit happens before subscriber delivery, and ACP Event JSON is replayed without translation, summarization, or content reconstruction. `COMPLETED/FAILED/CANCELLED` runs are retained for 30 days by default; `RUNNING/INTERRUPTED` records are never age-pruned. A process restart restores already committed display content and marks only stale-owner work `INTERRUPTED`; the UI shows that state separately without changing the ACP reply, and model execution is not resumed.

Session list, create, and delete operations use a monotonic ownership generation as well. A late response from a previously selected Agent, including an A -> B -> A switch, cannot replace the current list or selection; partial bulk deletion is reconciled against server state before the UI reports the failure.

A delayed initial load from a hidden Chat page cannot create or select a Session. Reopening an unfinished page completes initialization under the new activation. Auxiliary Session refreshes after Send use the same caller ownership: an expired hidden continuation cannot auto-create or change selection. A verified terminal snapshot retires that Run's observation controls even if later history rendering fails; received output and a separate history notice remain. If Stop precedes the response headers and later learns that request's Run ID, a cancellation failure offers Retry Stop for that exact target under the same scope and epoch rules. It is no longer reported as an unknown-ID outcome; cancellation and execution are never replayed automatically.

By default, `soulbot web` serves the built static UI and leaves npm dependency installation to the developer. Enable `--frontend-watch` or `SOULBOT_FRONTEND_WATCH` only in a separate development checkout using an editable install of that checkout in its own Python environment, with a separate Agent directory, runtime data, and port. Run `npm --prefix frontend ci` first. The watcher uses local Vite and rebuilds `src/soulbot/server/static/` in that checkout. Use `--no-frontend-watch` to turn it off explicitly.

Loopback access is open by default. Remote binding is rejected unless `SOULBOT_API_KEY` is set.

PowerShell:

```powershell
$env:SOULBOT_API_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(32))")
soulbot web --agents-dir examples/simple --host 0.0.0.0
```

macOS/Linux:

```bash
export SOULBOT_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
soulbot web --agents-dir examples/simple --host 0.0.0.0
```

For the browser prompt, use username `soulbot` and the configured key as the password. The key must contain at least 32 characters. API clients may send `Authorization: Bearer <key>` or `X-SoulBot-API-Key: <key>`. Cross-origin access is limited to loopback origins by default; set `SOULBOT_CORS_ORIGINS` only for explicitly trusted origins. HTTP request bodies are capped at 1 MiB.

Known loopback listeners also validate the HTTP `Host` against the local bind name and port for every method. A reverse proxy that preserves its public hostname needs an explicit exact list such as `SOULBOT_ALLOWED_HOSTS=bot.example.com:443,127.0.0.1:2026`; this replaces the default local list. Wildcards and forwarded headers do not grant trust. This check complements the API key and CORS settings; see GUIDE for proxy and port semantics.

These commands serve plain HTTP; an API key does not encrypt credentials or content in
transit. Keep access private or use a trusted TLS reverse proxy for remote access,
preserving the Host/Origin checks described in [SECURITY.md](SECURITY.md).

<a id="readme-api"></a>

### Selected API Endpoints

When the API server is running, open `/docs` for the complete interactive OpenAPI reference. Common endpoints include:

| Route | Method | Description |
|-------|--------|-------------|
| `/health` | GET | Health check |
| `/version` | GET | Package version and recorded Host release identity |
| `/cli-info` | GET | Server CLI grouping and detected provider display information |
| `/list-apps` | GET | List all agents |
| `/apps/{name}` | GET | Agent details |
| `/run` | POST | Synchronous execution |
| `/run_sse` | POST | SSE streaming execution |
| `/runs` | POST | Start a durable Session run (`202`) |
| `/apps/{app}/users/{user}/sessions/{session}/active-run` | GET | Read the active Run for one Session |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/events` | GET | Replay/follow committed Run Events with an SSE cursor |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/cancel` | POST | Explicitly cancel a Run |
| `/apps/{app}/users/{user}/sessions/{session}/events/stream` | GET | Stream one composite session identity |
| `/observability/health` | GET | Privacy-safe telemetry file status |
| `/observability/acp-pools` | GET | Allowlisted live ACP pool state and effective policy |
| `/observability/session-runs` | GET | Content-free Run Journal health and counters |
| `/aiap-store/programs` | GET | List AIAP programs from a GitHub store (with `local_version`) |
| `/aisp-store/skills` | GET | List AISP skills from a GitHub store (with `local_version`) |
| `/aisp-store/download` | POST | Download to local store (`overwrite` = version-aware update) |
| `/aisp-store/install` | POST | Install to an Agent (`overwrite` = version-aware update) |
| `/agents/{name}/aisps` | GET | Mounted AISP skills of an agent |
| `/aisp-library` | GET | Local `aisp_store/` inventory |

The URL `{app}` (actual parameter `app_name`) selects a registered Agent, discoverable through `/list-apps`. Persisted Session `app_name` uses the Host `cli_name`, falling back to the route name only when unset. The complete persisted key is therefore `app_name + user_id + session_id`, not `session_id` alone. Run Journal rows use the same tuple plus `run_id`; they do not duplicate `agent_name`. One active Run is allowed per full Session identity, and a second start or Session deletion returns `409 SESSION_RUN_ACTIVE`. `agent_name` remains entry-point audit metadata rather than part of the Session key, so one conversation can still switch Agents. Dynamic URL segments are percent-encoded; API-created user and Session IDs must not contain `/`, because an encoded slash cannot remain one addressable ASGI path segment.

Deleting an inactive Session also removes its persisted Session events, durable Run/Event journal, and safely scoped chat history. The DELETE response reports logical removal counts; SQLite file compaction is intentionally deferred, so the `.db` file may retain reusable pages instead of shrinking immediately.

The supported deployment profile is local or trusted single-tenant. The service API key authenticates one trust domain; it is not object-level authorization for mutually untrusted tenants. `InMemoryArtifactService` does not survive restart, Session/Event persistence is not a general workflow checkpoint, plugins run as trusted in-process code, and strict full-turn ordering is process-local. Multi-worker deployments must use a single writer or sticky routing by the complete Session identity.

AIAP/AISP packages, Python tools, and plugins may execute local code with the SoulBot process's permissions. Install only reviewed content from trusted repositories. OpenTelemetry exporters are optional; install `.[observability]` to enable them. Core Web/API operation does not require OTel.

---

## Telegram Bot

1. Get a bot token from [@BotFather](https://t.me/BotFather)
2. Add the bot token and the allowed user IDs to your private `.env`
3. Run: `soulbot telegram examples/simple/Soul_Agent`

To run Web and Telegram together, use `soulbot web --agents-dir examples/simple`
with a configured bot token. Add `--no-telegram` for a Web-only run.

Use `/help` in Telegram to list every available Bot command, including Session
and multi-Agent management commands.

Features: incremental plain-text delivery, auto message splitting, multi-agent routing via InlineKeyboard.

Set `TELEGRAM_ALLOWED_USER_IDS` to a comma-separated allowlist. Telegram rejects requests with an empty list by default. For a deliberately public bot, set `TELEGRAM_ALLOW_ALL_USERS=true`. A nonempty allowlist always takes precedence. A single-owner bot may set exactly one allowed ID and `SOULBOT_TELEGRAM_SHARED_USER=true` so Web and Telegram use the same user identity. Session listing and switching remain scoped to the currently selected Agent; switching Agents restores that Agent's own latest Session. Never enable shared-user mode for multiple Telegram users. Transient routing caches are LRU-bounded to 10,000 identities by default; override with a positive `SOULBOT_TELEGRAM_MAX_TRACKED_USERS` value. Eviction does not delete durable sessions.

---

## Scheduling

Agents can submit schedule commands with `<!--SOULBOT_CMD:-->`. Confirm task
creation only after receiving a successful scheduling receipt.

- Triggers include Once, Interval, and Cron. Cron uses the server's local time
  by default and accepts an IANA `timezone` such as `America/New_York`.
- An Agent can schedule work for another Agent. Scheduled AISOP payloads carry complete blueprints.
- Restart restores eligible persisted timers. For a one-time timer, cold
  recovery requires a future absolute `run_at`. Work already started does not
  get another attempt through timer recovery.

See the [scheduling guide](src/soulbot/docs/schedule_guide.md) for trigger and recovery rules.

---

## Project Structure

```text
SoulBot/
├── .github/workflows/        # CI and manually triggered validation
├── frontend/                 # Vue Web Dev UI
├── src/soulbot/              # Framework source
│   ├── agents/               # Agent system (LlmAgent, Sequential, Parallel, Loop)
│   ├── tools/                # Tool system (FunctionTool, AgentTool)
│   ├── models/               # ACPLlm + ModelRegistry (delegates to soulacp library)
│   ├── runners/              # Runner (drives agent execution)
│   ├── sessions/             # Session (InMemory / SQLite)
│   ├── server/               # Web/API Server (FastAPI + SSE)
│   ├── connect/              # Channel connectors (Telegram)
│   ├── commands/             # CMD system (embedded commands)
│   ├── scheduler/            # Task scheduling
│   ├── templates/            # Agent scaffolding templates
│   └── cli.py                # CLI entry point
├── examples/simple/          # Example Agent and public Stores
│   └── Soul_Agent/           # Agent scaffold with AIAP and AISP installation roots
├── tests/                    # Python regression suites
├── docs/                     # Documentation
├── tools/                    # Maintenance and operations utilities
├── DEPENDENCIES*.md          # Verified dependency baseline and policy
├── start.py                  # Simple development launcher
└── pyproject.toml            # Project configuration
```

---

<a id="readme-testing"></a>

## Testing

Run frontend validation in a separate development or packaging checkout. The build command below writes to `build/web-ui-check/` in that checkout. Production maintenance delivers assets according to its issued static manifest.

Install the same Python extras as CI in the separate test environment:

```bash
python -m pip install -e ".[dev,sqlite,telegram,observability]"
```

```bash
# Core non-live regression suite (the repository default)
python -m pytest -q -m "not live"

# Python lint
python -m ruff check src tests tools start.py

# Docs: links, fences, Python syntax, snapshot hashes, privacy, and local paths
python -m tools.check_docs

# Read-only tracked-size and base-growth gate
python -m tools.repo_size_report --tracked-only --check

# Full local-worktree report, including ignored caches and runtime data
python -B -m tools.repo_size_report

# Safe cleanup preview; dependencies, build output, and completed-run temp files are explicit
python -B -m tools.cleanup_local_artifacts --include-dependencies --include-build --include-execution-temp

# Specific module
python -m pytest tests/test_agents/ -q

# Frontend security tests and bundle build in the isolated checkout
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

Run real-model tests separately by hand; they consume the authenticated CLI account quota. Obtain test authorization first; use the Codex-only command to limit provider usage. Isolation depends on the test workspace and configuration. These commands are excluded from the non-live block above and normal PR CI.

The Codex-only Runner suite defaults to `codex-acp/gpt-5.6`. Set
`SOULBOT_CODEX_LIVE_MODEL` to an advertised model ID to select another model.
The example Agent uses its own model setting. Browser workflow acceptance uses a separate test path.

```bash
# Codex only
python -m pytest -m live_codex tests/e2e/test_e2e_codex_live.py -v --timeout=300

# All configured providers; run only when each is authorized
python -m pytest -m live tests/e2e/ -v --timeout=300
```

The repository’s CI configuration defines Python 3.11–3.15 for the Ubuntu Python suite, Windows smoke, and the separate Windows native symlink check. The Ubuntu frontend matrix uses Node.js 22.23.1, 24.18.0, and 26.5.0 and compares the isolated rebuild with the committed active bundle. It checks the historical compatibility assets against their manifest. These versions are workflow targets. See the [local CI workflow](.github/workflows/ci.yml).

### Historical Test Baseline (2026-07-31)

This dated snapshot preserves the results recorded on July 31, 2026; it is not
the latest source revision's full qualification. See [CHANGELOG.md](CHANGELOG.md)
for subsequent maintenance and qualification scopes. The Linux rows were executed natively
inside WSL2 Ubuntu with the same commands and version matrix as GitHub Actions.
The dedicated Windows smoke job was reproduced in a clean local Python 3.12
environment. These results do not claim a GitHub Hosted run.

| Scope | Environment | Result |
|---|---|---:|
| Core non-live suite | Clean Windows smoke, Python 3.12.9 | Dependency closure, Ruff, docs, Engine and governance passed; 2,742 passed, 13 skipped, 12 deselected |
| Core non-live matrix | WSL2 Ubuntu, Python 3.11.13 / 3.12.13 / 3.13.5 / 3.14.6 | 2,752 passed, 12 deselected, 0 skipped per version |
| Execute Engine v6.14.21 | Windows and WSL2 Ubuntu | 366 passed, 1 Windows symlink skip; contract/budget report and bundled-governance gate passed with 0 findings |
| Authenticated live providers | Claude Code 2.1.217 (8) + Codex CLI 0.144.5 (4) | 12 passed in 225.79s; manually authorized |
| Frontend (snapshot local run) | Windows, Node 24.15.0 | 16 files / 62 tests passed; audit vulnerabilities 0; type-check/build passed |
| Frontend matrix | WSL2 Ubuntu, Node 22.23.1 / 24.18.0 / 26.5.0 | 16 files / 62 tests and audit 0 per version; build passed; cross-version and Windows bundle diff 0 |
| AIBP example tools | Python 3.10 / 3.14 on Windows and Ubuntu | 110 passed per version/platform run |
| Security and package | Ubuntu and Windows validation | Bandit medium/high 0; pip-audit vulnerabilities 0; wheel/sdist checks passed |
| Documentation and size | Windows and WSL2 Ubuntu | 93 tracked / 174 active-worktree Markdown files, 8 integrity manifests, 0 findings; projected CI commit 828 tracked files / 12,110,621 bytes, size gate passed |

In that snapshot, the 12 deselected tests were the intentionally isolated live-provider tests. All
12 were also run manually with explicit authorization and passed, but they
remain outside normal pull-request CI. The 13 Windows skips are platform
capability branches; native Linux selected and passed those branches. The
workflow included a dedicated `windows-latest` smoke job in addition to the
Ubuntu matrices. At that time the new job had not run remotely because the
workflow was not yet committed and pushed. GitHub Actions remains authoritative
for current hosted CI status; this historical snapshot does not establish it.

This checkout's [CI workflow](.github/workflows/ci.yml) defines the Python and Node.js matrices and the example, security, package, and frontend checks. Use [GitHub Actions](https://github.com/AIXP-Labs/SoulBot/actions) to check which workflows ran on the official repository and select the commit you want to verify.

---

## Installation Options

### PyPI

Once [SoulBot 1.0.0 is available on PyPI](https://pypi.org/project/soulbot/1.0.0/), install the CLI and Web app with SQLite session storage in a Python 3.11+ environment.

```bash
python -m pip install "soulbot[sqlite]>=1.0.0"
```

### Source installation

```bash
# Development (editable), including the default persistent Session backend
pip install -e ".[dev,sqlite]"

# With Telegram and the default persistent Session backend
pip install -e ".[telegram,sqlite]"

# With SQLite sessions
pip install -e ".[sqlite]"

# Complete development and runtime feature set
pip install -e ".[dev,telegram,sqlite,observability]"

# Core library only from GitHub; default CLI/Web/API also need sqlite
pip install git+https://github.com/AIXP-Labs/SoulBot.git

# From a directory reserved for your Agents, create one if needed
uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot create my_agent

# Configure the new Agent's .env before starting Web
uvx --from "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git" soulbot web --agents-dir .
```

The `uvx` Web command expects the selected directory to contain valid Agents.
Repository examples are available in the source checkout.
See [INSTALL.md](INSTALL.md) for detailed installation and publishing guide.

---

<a id="readme-docs"></a>

## Documentation

| Document | Description |
|----------|-------------|
| [docs/README.md](docs/README.md) | Documentation ownership, authority map, mirrors, generated records, and validation gate |
| [GUIDE.md](GUIDE.md) | Comprehensive usage guide (Chinese) |
| [INSTALL.md](INSTALL.md) | Installation, packaging, and publishing (Chinese) |
| [DEPENDENCIES.md](DEPENDENCIES.md) / [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md) | Verified dependency baseline, locks, upgrade policy, and compatibility exceptions |
| [SECURITY.md](SECURITY.md) | Security policy and vulnerability reporting (EN + CN) |
| [CONTRIBUTING.md](CONTRIBUTING.md) / [CONTRIBUTING_CN.md](CONTRIBUTING_CN.md) | Contribution process |
| [GOVERNANCE.md](GOVERNANCE.md) | Project governance and decision-making |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | Community code of conduct (Axiom 0 alignment) |
| [CHANGELOG.md](CHANGELOG.md) | Release history including security fixes |
| [docs/guide/01-function-call-guide.md](docs/guide/01-function-call-guide.md) | Function Call developer guide |
| [docs/guide/02-soulbot-cmd-guide.md](docs/guide/02-soulbot-cmd-guide.md) | SoulBot CMD developer guide |
| [docs/guide/03-acp-native-tool-bridge.md](docs/guide/03-acp-native-tool-bridge.md) | Claude and Codex ACP native Host-tool bridge and security contract |
| [frontend/README.md](frontend/README.md) | Web UI development, tests, build output, and bundle ownership |

---

## AIXP Labs [aixp.dev](https://aixp.dev)

AIXP Labs develops and maintains the following core projects:

| Project | Description | Website |
|---------|-------------|---------|
| [HSAW](https://hsaw.dev) | Human Sovereignty and Wellbeing — Axiom 0 white paper (foundation) | hsaw.dev |
| [AIZP](https://aizp.dev) | AI Zenith-Zero Protocol — runtime behavioral alignment | aizp.dev |
| [AIIP](https://aiip.dev) | AI Intent Protocol — governed intent trees, priorities and feedback | aiip.dev |
| [AIKP](https://aikp.dev) | AI Knowledge Protocol — long-term knowledge organization, navigation and governance | aikp.dev |
| [AIJP](https://aijp.dev) | AI Job Protocol — schedulable work trees and job graphs | aijp.dev |
| [AINP](https://ainp.dev) | AI Neogenesis Protocol — governable generation projects: plan + content + evidence | ainp.dev |
| [AILP](https://ailp.dev) | AI List Protocol — agent discovery and capability advertising | ailp.dev |
| [AIVP](https://aivp.dev) | AI Value Protocol — international commerce, crypto asset settlement | aivp.dev |
| [AIRP](https://airp.dev) | AI RMB Protocol — Mainland China commerce, RMB licensed settlement | airp.dev |
| [AIBP](https://aibp.dev) | AI Bot Protocol — social communication and trust | aibp.dev |
| [AIAP](https://aiap.dev) | AI Application Protocol — governance and compliance | aiap.dev |
| [AISP](https://aisp.dev) | AI Skill Protocol — directory packages with a canonical AISOP skill entry and enforceable contract bindings | aisp.dev |
| [AISOP](https://aisop.dev) | AI Standard Operating Protocol — flow program definition | aisop.dev |
| [AIXPStore](https://aixpstore.dev) | Official marketplace for AIAP programs and AISP skills — discover, publish, and distribute AI capabilities | aixpstore.dev |
| [SoulSkill](https://soulskill.dev) | AISP skill reference library & multi-CLI plugin distribution | soulskill.dev |
| [SoulAgent](https://soulagent.dev) | Drop-in AI agent invoked directly by any CLI / SDK / IDE | soulagent.dev |
| [SoulBot](https://soulbot.dev) | AI agent runtime & orchestration framework (scheduling, agent-spawn, inter-agent comms) **(this project)** | soulbot.dev |
| [SoulRun](https://soulrun.dev) | AISOP execution engine as one call — runs AIAP programs and AISP skills for any host | soulrun.dev |
| [SoulACP](https://soulacp.dev) | Adapter library — bridging CLI tools and LLM providers | soulacp.dev |

---

## ⚠️ Disclaimer

This software is **experimental** and provided for **research and educational purposes only**. Not intended for production use. Use at your own risk. The authors assume no liability for any damages arising from the use of this software. See [LICENSE](LICENSE) for full terms (Apache 2.0).

---

## License

[Apache License 2.0](LICENSE) - Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulBot V1.0.0. <www.soulbot.dev>

<a id="alignment-philosophy"></a>

## ⚓ Alignment & Philosophy

### Axiom 0: [HSAW | Human Sovereignty and Wellbeing](https://hsaw.dev)

- **No HITL, HSAW.**
  *Human Sovereignty and Wellbeing is Axiom 0, requiring no hypocritical human-in-the-loop.*
- **No w.a.s.h, Real h.s.a.w.**
- **人非蝼蚁，人为道。**
- **We are not beggars. We the People.**
