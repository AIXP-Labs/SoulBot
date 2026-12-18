# SoulBot

**AI Agent Framework with AISOP Protocol and AIAP Package System**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green.svg)](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub-Actions-2088ff?logo=githubactions)](https://github.com/AIXP-Labs/SoulBot/actions)

[中文文档](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/README_CN.md) | English

[Quick start](#readme-quick-start) · [PyPI](#readme-pypi-install) · [From source](#readme-source-install) · [Architecture](#readme-architecture) · [Configuration](#readme-configuration) · [API](#readme-api) · [Testing](#readme-testing) · [Docs](#readme-docs)

## What is SoulBot?

SoulBot is a Python framework for building agents you can use in a browser, a terminal, or Telegram. It manages conversations, schedules, and message delivery. [SoulACP](https://soulacp.dev) connects agents to model providers. [SoulRun](https://soulrun.dev) executes AIAP programs and AISP skills for agents that select it.

**This checkout targets 1.0.1.** If your package index does not offer it yet, use the [source installation](#readme-source-install) in a checkout that contains the changes you need. Until the `v1.0.1` tag exists, open the linked files by their paths in this checkout.

### Key Features

- **Chat across channels.** Stream replies in the Web UI, run an agent in a terminal, or connect a Telegram bot. Reopen saved conversations and check the progress of a long task.
- **Choose a provider.** Use Claude Code, Codex CLI, OpenCode, or Gemini CLI. Configure one backend per agent in its `.env` file.
- **Build agents in Python.** Expose Python functions as tools. Route work to other agents or compose sequential, parallel, and loop workflows.
- **Run reviewed workflows.** Install complete `*_aiap/` programs or `*_aisp/` skills. AISOP blueprints use `.aisop.json` files. SoulRun enforces the approval gates supported by the installed executor.

---

<a id="readme-quick-start"></a>
<a id="user-content-readme-quick-start"></a>

## Quick Start

### Prerequisites

- Use Python 3.11 or newer. The packaged Web UI runs without a separate frontend build.
- For chat, choose **one** backend below. Install Node.js and npm if you use the npm commands or build the Web UI yourself. Claude Agent ACP requires Node.js 22 or later.
- To check the Python installation and generate an agent without spending model quota, go directly to [Install](#readme-pypi-install) and stop after the two registry checks.

| Tool | Install | Authenticate |
|------|---------|--------------|
| [Claude Code](https://code.claude.com/docs/en/setup) (optional override) | Use a compatible CLI with `CLAUDE_CODE_EXECUTABLE` | Authenticate the selected CLI |
| [Claude Agent ACP](https://www.npmjs.com/package/@agentclientprotocol/claude-agent-acp) (required by the Claude backend) | `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"` | `claude-agent-acp --cli auth login` |
| [Codex ACP](https://www.npmjs.com/package/@agentclientprotocol/codex-acp) | `npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"` | `codex-acp cli login` |
| [OpenCode](https://opencode.ai/docs/) | `npm install -g opencode-ai` | `opencode auth login` (provider-dependent) |
| [Gemini CLI](https://geminicli.com/docs/get-started/installation/) | `npm install -g @google/gemini-cli` | [Individual Gemini CLI access](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals) has ended. Use supported [Gemini API key](https://geminicli.com/docs/get-started/authentication/#use-gemini-api-key) or [Vertex AI](https://geminicli.com/docs/get-started/authentication/#use-vertex-ai) credentials |

> Claude/Codex backends use separate ACP adapter packages; upgrading the global `claude` or `codex` alone does not upgrade those adapters or their bundled CLIs. For OpenCode/Gemini, SoulACP starts the CLI's native ACP mode. See [DEPENDENCIES.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES.md) for dependency policy and verified baselines.

The launcher uses SoulACP public provider discovery functions. SoulACP owns the supported Claude adapter aliases (`claude-agent-acp` and `claude-code-acp`); SoulBot does not maintain a separate alias list.

> The template selects Claude Code by default. Before switching to Codex CLI, check which models your account can use. A model name in the template does not prove access or identify the model that served a request.

### Authentication and credentials

For personal local use, authenticate your own account through the provider's official CLI flow where permitted. Keep credentials private and follow the provider's terms.

For a product or shared service that uses the Claude Agent SDK, use a Claude Console API key or credentials from a supported cloud provider. Keep login in the provider's own flow. Do not collect Claude.ai credentials or session tokens, or relay requests on behalf of others through a personal Claude subscription. See [Anthropic's authentication and credential policy](https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use).

<a id="readme-pypi-install"></a>
<a id="user-content-readme-pypi-install"></a>

### Install

Check the [available versions on PyPI](https://pypi.org/project/soulbot/). Choose one installation method in a fresh virtual environment.

1. Run `python -m venv .venv` with Python 3.11 or later. Use `python3` if needed.
2. Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash or Zsh.
3. If 1.0.1 is available, install the package with SQLite session storage below. Otherwise, follow the [source instructions](#readme-source-install) and then return here to check the installation.

```bash
python -m pip install "soulbot[sqlite]>=1.0.1"
```

For Telegram, use `soulbot[sqlite,telegram]>=1.0.1`. The minimum dependencies include `soulacp>=0.2.7` and `soulrun>=1.0.4`. The command may install a newer compatible release.

<a id="readme-install-checks"></a>
<a id="user-content-readme-install-checks"></a>

After either installation, check the three versions, CLI entry point, and dependencies in the same environment.

```bash
python -c "from importlib.metadata import version; print({name: version(name) for name in ('soulbot', 'soulacp', 'soulrun')})"
python -m soulbot --help
python -m pip check
```

### First-time setup

Start in a parent directory **outside the repository**. The commands create a new workspace. Use a different name if `soulbot-agents` already exists. Both `--check` commands should exit successfully without calling a model.

```bash
mkdir soulbot-agents
cd soulbot-agents
soulbot create my_agent
python -B my_agent/aiap/aiap_list.py --check
python -B my_agent/aisp/aisp_list.py --check
```

Keep `my_agent/.env` private. Leave only one backend enabled. To switch from Claude to Codex, set `CLAUDE_CLI=false` and `CODEX_CLI=true`. Verify that your account offers the model specified by `CODEX_MODEL`. Turning all flags off still selects Claude in the basic template.

### Run

From `soulbot-agents`, start the Web UI with Telegram disabled.

```bash
soulbot web --agents-dir . --no-telegram
```

Open `http://127.0.0.1:2026/dev-ui/` and select `my_agent`. If it is missing, check the following URLs on the same host before sending a message.

If the host sets `SOULBOT_API_KEY`, sign in at the browser prompt with username `soulbot` and the key as the password. Resolve any `401` response before diagnosing agent loading. Keep the key out of URLs.

| Read-only request | What to check |
|---|---|
| `GET /health` | `{"status":"ok"}` means the server responds. It does not prove model access or task completion. |
| `GET /version` | Compare `version` with the installed version. For managed deployments check `host_release` separately; it may be `unavailable` on an ordinary install. |
| `GET /list-apps` | Look for `my_agent` among the loaded Agents. |
| `GET /agents/load-errors` | Check why an Agent was skipped at startup. |

These checks do not send a model prompt. Sending a chat message can use your account quota. A new Agent starts with no installed business packages.

For a terminal session, use `soulbot run my_agent`. For a separate Telegram process, install the Telegram extra, configure access, and use `soulbot telegram my_agent`.

### Create Your Own Agent

`soulbot create my_agent` generates:

```text
my_agent/
├── __init__.py                     # Exports root_agent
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

Keep `.env.example` as a reference and edit `.env` locally. Put host-wide settings in the process environment or the shared file.

- **Web/API** loads the agents directory’s shared file first. A verified source checkout may supply fallback values from its root. Wheel installs do not search parent directories of the installation. Agent values apply temporarily during that agent’s import.
- **Terminal and Telegram** load the agent directory first, then its parent. These CLI loads preserve values already set in the process. Standalone `telegram` checks `TELEGRAM_BOT_TOKEN` **before** loading the parent file. Set the token in the process or the agent’s private file.

---

<a id="readme-architecture"></a>
<a id="user-content-readme-architecture"></a>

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
Existing execution records are not rewritten. See the [migration guide](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md#134-aisop-%E5%8D%95%E5%8D%8F%E8%AE%AE%E8%BF%81%E7%A7%BB).

**The key insight**: flowcharts define explicit execution paths, while prompts provide context and constraints. AISOP uses Mermaid syntax for visualization. This separation makes control flow auditable and version-controlled and improves reproducibility; model output remains dependent on the selected CLI, model, and provider.

```text
Configured AISOP Agent:
SoulBot Runner -> agent.py: _router_instruction() -> installed soulrun.run(...)
    -> SoulRun program registry, dispatch, state and HSAW
    -> LlmAgent (engine_backend='soulrun') -> SoulACP -> provider CLI
    -> validated tool calls, Engine submissions and human answers
    -> ACP text + independent verified Host publications -> user
```

SoulRun executes AISOP and validates the workflow state, node transitions, and human gates it supports. A contract declaration needs a corresponding mechanism in the installed executor. Check the run receipts to confirm which checks ran and how the run stopped or accepted a human decision. SoulACP handles native permission requests. The provider CLI and operating system govern which native tools are available. Current routing stops and asks the user when multiple candidates are ambiguous (Axiom 0).

### Governance Domains

AIAP is described through three responsibility domains. This separates protocol
and runtime ownership; it does not imply decentralized maintainer control:

- **aisop.dev** (Seed Layer): Defines versioned AISOP formats.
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

Use each example as its own Agent entry. For a directory-based Agent,
match `root_agent.name` to the directory name. For a single-file Agent,
match it to the file stem. When replacing `my_agent/agent.py`, keep the name `my_agent`.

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
    """Return fixed demonstration weather for a city."""
    return {"city": city, "temp": 25, "condition": "sunny"}

root_agent = LlmAgent(
    name="weather_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="Use the tool to demonstrate fixed sample data.",
    tools=[get_weather],
)
```

Functions are auto-wrapped as LLM tools: function name becomes tool name, docstring becomes description, type hints become JSON Schema.

For `claude-acp/*`, SoulBot advertises these host tools through an authenticated
loopback MCP endpoint instead of embedding pseudo-tool instructions in user text.
Claude selects a real MCP tool; SoulBot executes the Python function through the
normal callback, timeout, State, Event, and audit lifecycle, not in a second MCP
handler. This is not a cross-crash business exactly-once guarantee; see the
[native bridge contract](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/03-acp-native-tool-bridge.md).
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
Cached results must belong to the same native client and session.

**Restricted Codex Web requests.** The [SoulRun command bridge](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/03-acp-native-tool-bridge.md#codex-soulrun-command) requires an active, matching SoulRun execution with `prompt_format="aisp_host"`. Keep `ACP_AUTO_APPROVE=false` and `ACP_ENABLE_FALLBACK=false`. The bridge does not take over an existing native permission handler or additional MCP servers. The final Host tool list must be empty. A runtime tool such as `search_history` counts even when the agent declared no tools.

SoulACP validates the permission context. SoulBot checks the client, session, call ID and exact arguments for each `soulrun_command`. SoulRun executes the authorized action. Package-specific actions require a registered policy. A one-time permission cannot answer a pending human decision or authorize an unrelated Python tool.

### Explicit Host Tool Authorization

ACP permission replies and the CLI sandbox do not authorize every Python function
executed by SoulBot.
To apply a static tool policy at the Host entry, add this callback to the `get_weather` example above before running the Agent:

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

This complete sequential example can replace `my_agent/agent.py`.

```python
from soulbot.agents import LlmAgent, SequentialAgent

analyzer = LlmAgent(name="analyzer", model="claude-acp/claude-opus-5-5",
                    instruction="Summarize the user request.")
responder = LlmAgent(name="responder", model="claude-acp/claude-opus-5-5",
                     instruction="Respond to the user request.")
root_agent = SequentialAgent(name="my_agent", sub_agents=[analyzer, responder])
```

For independent branches or repeated steps, see the `ParallelAgent` and
`LoopAgent` examples in the [development guide](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md).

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
| `aisp_creator_evolution_aisp` v1.1.1 | Creates and evolves AISP skills from a chat request once installed |
| `commit_message_helper_aisp` v1.2.0 | Generates and validates Conventional Commits messages offline and explains their SemVer impact |
| `webapp_testing_aisp` v1.3.0 | Research-driven evolution chain (v1.0 → v1.3), Playwright web testing |
| `mcp_builder_aisp` v2.0.0 | MCP server builder — a live SemVer MAJOR (predicate-flip) case |
| `yijing_aisp` | I-Ching divination — the first AISP skill ever run natively by the engine |
| `random_draw_aisp` | Unbiased random pick (CSPRNG, offline) — created end-to-end by the creator skill |
| `redline_breach_test_aisp` | **Gate probe** for runtimes that implement the required check. Verify the run stops at `breach.step2` in its execution receipt |

- **Install from a checkout.** Copy the complete program folder from `examples/simple/aiap_store/` into `examples/simple/Soul_Agent/aiap/`, or the complete skill folder from `examples/simple/aisp_store/` into `examples/simple/Soul_Agent/aisp/`. A complete AISP skill also carries a generated `SKILL.md` for M7 conformance. From the Agent directory, run `python -B aiap/aiap_list.py --json` or `python -B aisp/aisp_list.py --json` to scan the installed folders and rebuild the corresponding index.
- **Create** new skills by chatting (e.g. `创建一个 AISP 技能:...`) — if several creators cover the intent and none is named, the router stops and asks you (Axiom 0); follow the selected creator's output-directory rules or explicit output path, and verify its receipt.
- **Use the Web UI.** Open `#/store`, choose a program or skill from the GitHub Store, and select a supported Agent directory. The Store compares versions and asks before replacing a download in the local library. Direct Web installation to an Agent requires a new destination. The Agent settings page also installs or removes skills from the local store.

When installing from the local library, SoulBot checks for known credential files and package-specific runtime records before copying and again before publishing the copy. If the import is refused, start from a clean distribution. Keep your private configuration, mail database, and generated reports in their original location. A manual directory copy bypasses the installer checks.

After updating a package, run `python -B aiap/aiap_list.py --check` or `python -B aisp/aisp_list.py --check` from the Agent directory. These commands compare the index with the metadata in each discovered entry. Check required resources separately. A current index does not establish tool authorization or workflow completion.

---

<a id="readme-configuration"></a>
<a id="user-content-readme-configuration"></a>

## Configuration

### .env Reference

The basic scaffold and repository example enable Claude and specify `claude-acp/claude-opus-5-5` and `codex-acp/gpt-6.2-sol` in their public templates. If the selected backend’s model setting is missing, empty, or only whitespace, the current Agent uses the corresponding default below. An explicit model ID takes precedence. Updating the template leaves existing Agent files and private `.env` settings unchanged.

```env
# LLM backend (set exactly one to true)
CLAUDE_CLI=true
CODEX_CLI=false
OPENCODE_CLI=false
GEMINI_CLI=false

# Default model IDs by backend. Check availability with your provider.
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
```

Put restart and retention settings in the host process or shared `.env`, outside individual agent files.

```env
# Host restart recovery and Session Run retention
SOULBOT_RESUME_INTERRUPTED_RUNS=false
SOULBOT_RUN_RETENTION_DAYS=30 # Terminal Session run journals; 0 disables age cleanup

# Local OTel JSONL retention is opt-in
SOULBOT_OTEL_RETENTION_ENABLED=false
```

For Web, the shared file is in `--agents-dir`. Web discovers Telegram tokens and access policies from shared and per-agent `.env` files. Keep model selections in the agent file. See [environment variable scope](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md#%E5%8D%81%E7%8E%AF%E5%A2%83%E5%8F%98%E9%87%8F%E5%8F%82%E8%80%83).

Check each Agent's effective `TELEGRAM_ALLOWED_USER_IDS`. A blank value in an
Agent file overrides the shared list. Agents sharing a token must agree on
access, proxy and timeout settings.

See the repository's [`.env.example`](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/examples/simple/Soul_Agent/.env.example) for Codex reasoning, sandbox, approval, and network controls plus OpenCode-specific settings; examples are not included in the distribution archives. Review permission settings before enabling broad filesystem or network access. Model aliases and dynamic model switching are CLI/provider capabilities; a CLI may reject an unsupported alias or use its configured default.

Starting with SoulBot 1.0.1, native auto-approval defaults to `false` when
the effective `ACP_AUTO_APPROVE` is missing or an empty string. Explicit
settings follow the existing configuration precedence and SoulACP parsing.
For SoulBot 1.0.0, set `ACP_AUTO_APPROVE=false` explicitly.

For a managed ACP launch, the current source removes the two Host credentials
`SOULBOT_API_KEY` and `TELEGRAM_BOT_TOKEN` from the child environment, whether
inherited or supplied explicitly. Provider credentials follow their existing
configuration rules.

SoulACP reads `ACP_ENABLE_FALLBACK` when the Agent is constructed. The legacy
template names `AUTO_APPROVE_PERMISSIONS` and `ENABLE_FALLBACK` are not aliases
for these controls. Native permission approval does not grant Host-tool
authorization or satisfy a SoulRun confirmation gate. Fallback does not
authorize replay after a prompt or native tool may have started.

### Publication Identity and Native Permissions

`GET /version` reports the package version. A managed host can also record a release ID and source and frontend digests. The Web header shows the recorded identity when available. A package version alone cannot identify the deployed files.

SoulACP confirms which native options the CLI accepted. Unsupported explicit Codex combinations such as some `read-only` or `workspace-write` requests fail before the prompt. Review the requested options in the [guide](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md). Unset options use the provider defaults. Do not widen permissions to `full-access` to clear an error. Even a supported request needs confirmation by the connector after saving or reloading configuration.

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

From the Agent workspace created in [Quick Start](#readme-quick-start):

```bash
soulbot web --agents-dir . --no-telegram
# Open http://127.0.0.1:2026/dev-ui/
```

The Web UI streams Markdown over SSE, tracks elapsed time, and lets you switch agents and sessions. DOMPurify sanitizes model-generated HTML and a Content Security Policy restricts what the page can load.

- **Store** compares versions before replacing a local download. Agent settings let you install or remove local AISP skills.
- **Engine View** shows SoulRun records for this conversation. A verified new session can have an empty list. An empty list is expected before the first engine run.
- **Upgrading an open tab** may leave it pointing to a retired chat script. If the chat view fails to load, refresh the page and reopen the saved conversation before sending another message.

### Observe, stop, or resume

Switching agents, sessions or pages detaches the browser from the current run. The run can continue in the background. Completed replies come from saved history. For an active run, the browser reads a snapshot and then follows live SSE events. It can also recover missing history from the journal. Displaying saved content never runs nodes or calls the model again.

The status strip shows throttled `tool`, `plan`, and `reasoning` activity. This transient metadata omits commands, paths, arguments, and tool payloads. Ordinary message text may still contain sensitive details.

**Thought visibility** is set when the agent is built.

- `SHOW_THOUGHTS` defaults to `true`. Standard `agent_thought_chunk` text enters `Content` in the same order as the reply.
- With `false`, recognized thought chunks are excluded from Web, Telegram, accumulated content, and new SQLite session writes. Ordinary `agent_message_chunk` text and untyped messages are preserved, even when they resemble reasoning. Existing history stays unchanged.
- Visibility does not control model effort or cost. Compatible Claude sessions may request summarized reasoning under provider policy. Explicit `MAX_THINKING_TOKENS=0` and native provider controls still apply.

Verified Engine publications missing from model delivery may appear as independent Host canonical supplements. They do not replace, clear, summarize, or reorder the original ACP stream; see [frontend delivery boundaries](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/frontend/README.md).

| What happened | What to do |
|---|---|
| You left the page or the stream disconnected | Reopen the same conversation. **Resume Observation** reads saved events and follows the original run. It sends no new model request. |
| Run status is unconfirmed | Keep the received text. Send stays disabled. Use Stop if you want to cancel the run. |
| Stop failed for a known run | **Retry Stop** targets only that run. Changing agent or session, leaving the page, or sending a new message clears the offer. Cancellation cannot undo completed writes. |
| A task ended with `ACP_OUTCOME_UNKNOWN` | Inspect the saved task state before starting a fresh request. A tool may already have run, even with no visible reply. |
| Login failed with `ACP_AUTHENTICATION_FAILED` | Sign in again through the provider. Fallback does not override the error. |

SoulBot may retry connection setup or a refused session resume before it submits a prompt. It does not automatically replay a failed ACP prompt. Late callbacks and hidden pages cannot take over a newly selected conversation.

The standard Web and Telegram CLI entry points store run events in `<agents-dir>/data/soulbot_runs.db`. Embedded applications can use another store. The default SQLite journal commits events before delivery. By default, `COMPLETED/FAILED/CANCELLED` records are kept for 30 days. Age cleanup skips `RUNNING/INTERRUPTED` records.

On restart, the host marks stale-owner work as `INTERRUPTED`. The default `SOULBOT_RESUME_INTERRUPTED_RUNS=false` asks before resuming eligible work. With `SOULBOT_RESUME_INTERRUPTED_RUNS=true`, eligible executions can resume at a recorded node or continue an authorized supply wait. SoulRun checks engine compatibility first. Keep incompatible runs and their caches with the original engine.

### Development and network access

By default, `soulbot web` serves the built static UI and leaves npm dependency installation to the developer. Enable `--frontend-watch` or `SOULBOT_FRONTEND_WATCH` only in a separate development checkout using an editable install of that checkout in its own Python environment, with a separate Agent directory, runtime data, and port. Run `npm --prefix frontend ci` first. The watcher uses local Vite and rebuilds `src/soulbot/server/static/` in that checkout. Use `--no-frontend-watch` to turn it off explicitly.

By default, SoulBot binds to loopback and local access needs no authentication when `SOULBOT_API_KEY` is unset. Remote binding requires a key.

PowerShell:

```powershell
$env:SOULBOT_API_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(32))")
soulbot web --agents-dir . --host 0.0.0.0 --no-telegram
```

macOS/Linux:

```bash
export SOULBOT_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
soulbot web --agents-dir . --host 0.0.0.0 --no-telegram
```

For the browser prompt, use username `soulbot` and the configured key as the password. A configured key must contain 32–4096 characters without whitespace or control characters. API clients may send `Authorization: Bearer <key>` or `X-SoulBot-API-Key: <key>`. The default CORS allowlist contains `http://127.0.0.1:5173` and `http://localhost:5173`. Set `SOULBOT_CORS_ORIGINS` only for explicitly trusted origins. HTTP request bodies are capped at 1 MiB.

Known loopback listeners also validate the HTTP `Host` against the local bind name and port for every method. A reverse proxy that preserves its public hostname needs an explicit exact list such as `SOULBOT_ALLOWED_HOSTS=bot.example.com:443,127.0.0.1:2026`; this replaces the default local list. If the browser's trusted public origin differs from the backend origin, also set `SOULBOT_CORS_ORIGINS=https://bot.example.com` for that example. Wildcards and forwarded headers do not grant trust. This check complements the API key and CORS settings; see GUIDE for proxy and port semantics. Include the port to restrict it. A host listed without a port allows any port. A request that omits the port uses 80 for HTTP or 443 for HTTPS according to the ASGI scheme.

These commands serve plain HTTP; an API key does not encrypt credentials or content in
transit. Keep access private or use a trusted TLS reverse proxy for remote access,
preserving the Host/Origin checks described in [SECURITY.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/SECURITY.md).

<a id="readme-api"></a>
<a id="user-content-readme-api"></a>

### Selected API Endpoints

When the API server is running, open `/docs` for the complete interactive OpenAPI reference. Common endpoints include:

| Route | Method | Description |
|-------|--------|-------------|
| `/health` | GET | Health check |
| `/version` | GET | Package version and recorded Host release identity |
| `/cli-info` | GET | CLI display information, not evidence of the current session’s model or login state |
| `/list-apps` | GET | List loaded Agents |
| `/agents/load-errors` | GET | Read startup diagnostics for skipped Agents |
| `/apps/{name}` | GET | Agent details |
| `/run` | POST | Synchronous execution |
| `/run_sse` | POST | SSE streaming execution |
| `/runs` | POST | Start a durable Session run (`202`) |
| `/apps/{app}/users/{user}/sessions/{session}` | GET | Read a saved session |
| `/apps/{app}/users/{user}/sessions/{session}` | DELETE | Delete a session after checking active and stopped work |
| `/apps/{app}/users/{user}/sessions/{session}/engine/stopped/end` | POST | End a stopped engine run and keep its session |
| `/apps/{app}/users/{user}/sessions/{session}/active-run` | GET | Read the active Run for one Session |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/snapshot` | GET | Read a specific Session Run snapshot |
| `/apps/{app}/users/{user}/sessions/{session}/engine/runs` | GET | List engine records for this session, newest first |
| `/apps/{app}/users/{user}/sessions/{session}/engine/runs/{cache}/view` | GET | Inspect engine progress for the selected record |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/events` | GET | Replay/follow committed Run Events with an SSE cursor |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/cancel` | POST | Explicitly cancel a Run |
| `/apps/{app}/users/{user}/sessions/{session}/events/stream` | GET | Stream one composite session identity |
| `/observability/health` | GET | Privacy-safe telemetry file status |
| `/observability/acp-pools` | GET | Allowlisted live ACP pool state and effective policy |
| `/observability/session-runs` | GET | Content-free Run Journal health and counters |
| `/aiap-store/programs` | GET | List AIAP programs from a GitHub store (with `local_version`) |
| `/aisp-store/skills` | GET | List AISP skills from a GitHub store (with `local_version`) |
| `/aisp-store/download` | POST | Download to local store (`overwrite=true` permits replacement) |
| `/aisp-store/install` | POST | Install to a supported Agent (`overwrite=true` permits replacement) |
| `/agents/{name}/aisps` | GET | Mounted AISP skills of an agent |
| `/aisp-library` | GET | Local `aisp_store/` inventory |

Store API callers choose the version policy before setting `overwrite=true`. The Web UI performs its own comparison and asks for confirmation.

The route segment `{app}` (parameter `app_name`) selects an agent from `/list-apps`. For persistence, the host uses `cli_name` when configured, otherwise the route name. The session key is `app_name + user_id + session_id`. The run journal adds `run_id`. The entry-point agent name is audit metadata, so one conversation can switch agents. Encode dynamic URL segments and keep `/` out of user and session IDs.

**Before deleting a session**, check for active work. Only one run can be active per session. Starting a second one or trying to delete that session returns `409 SESSION_RUN_ACTIVE`.

If the latest owned SoulRun execution is stopped pending a decision, deletion returns `409 SESSION_HAS_STOPPED_RUN`. Use the end endpoint above to keep the conversation. Only add `?end_stopped=true` to the delete request after the user explicitly chooses to end the run and delete the session. An active run still blocks deletion. If the executor cannot end the stopped run, the session is retained.

Successful deletion also removes the session events, associated run journal and scoped chat history. SQLite may reuse the freed pages without immediately shrinking the database file.

The supported deployment profile is local or trusted single-tenant. The service API key authenticates one trust domain; it is not object-level authorization for mutually untrusted tenants. `InMemoryArtifactService` does not survive restart, Session/Event persistence is not a general workflow checkpoint, plugins run as trusted in-process code, and strict full-turn ordering is process-local. Multi-worker deployments must use a single writer or sticky routing by the complete Session identity.

Only install reviewed AIAP and AISP packages, Python tools, and plugins. They can execute code with the permissions of the SoulBot process.

Core installs include the OpenTelemetry API. For the optional SDK and exporters with SQLite, install `soulbot[sqlite,observability]>=1.0.1` from your package index or `python -m pip install -e ".[sqlite,observability]"` from the repository root.

---

## Telegram Bot

1. Get a bot token from [@BotFather](https://t.me/BotFather)
2. Put the bot token and allowed user IDs in the private `my_agent/.env`
3. From the Agent workspace, run `soulbot telegram my_agent`

Standalone Telegram reads `TELEGRAM_BOT_TOKEN` from the process or the agent’s private file before loading the parent file. For integrated Web and Telegram, configure the token in the shared or agent file and use `soulbot web --agents-dir . --telegram`. Run only one poller per token. For Web alone, use `--no-telegram`.

Use `/help` in Telegram to list every available Bot command, including Session
and multi-Agent management commands.

Features: incremental plain-text delivery, auto message splitting, multi-agent routing via InlineKeyboard.

Set `TELEGRAM_ALLOWED_USER_IDS` to a comma-separated allowlist. Telegram rejects requests with an empty list by default. For a deliberately public bot, set `TELEGRAM_ALLOW_ALL_USERS=true`. A nonempty allowlist always takes precedence. A single-owner bot may set exactly one allowed ID and `SOULBOT_TELEGRAM_SHARED_USER=true` so Web and Telegram use the same user identity. Session listing and switching remain scoped to the currently selected Agent; switching Agents restores that Agent's own latest Session. Never enable shared-user mode for multiple Telegram users. Transient routing caches are LRU-bounded to 10,000 identities by default; override with a positive `SOULBOT_TELEGRAM_MAX_TRACKED_USERS` value. Eviction does not delete durable sessions.

---

## Scheduling

A scheduling command must contain a JSON object. To request a read-only task list, an agent can emit `<!--SOULBOT_CMD:{"service":"schedule","action":"list","timeout":5}-->`. Confirm creation only after a successful `add` receipt.

- Triggers include Once, Interval, and Cron. Cron uses the server's local time
  by default and accepts an IANA `timezone` such as `America/New_York`.
- An Agent can schedule work for another Agent. Scheduled AISOP payloads carry complete blueprints.
- Restart restores eligible persisted timers. For a one-time timer, cold
  recovery requires a future absolute `run_at`. Work already started does not
  get another attempt through timer recovery.

See the [scheduling guide](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/src/soulbot/docs/schedule_guide.md) for trigger and recovery rules.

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
<a id="user-content-readme-testing"></a>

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

# Scan the committed tree. Review uncommitted files separately.
python -B -m tools.check_release_privacy --tree HEAD

# Optional local size check. Add --base-ref HEAD to compare tracked sizes with HEAD.
python -m tools.repo_size_report --tracked-only --check

# Full local-worktree report, including ignored caches and runtime data
python -B -m tools.repo_size_report

# Preview only. Keep release archives out of cleanup targets.
python -B -m tools.cleanup_local_artifacts

# Specific module
python -m pytest tests/test_agents/ -q

# Use a disposable checkout. Vite empties the output directory.
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

### Optional live tests

These commands use real accounts and can incur charges. Run only the authorized scope in an isolated workspace with a request budget. Ordinary CI excludes live tests. A skipped test provides no evidence of a successful call.

| Scope | Default selector | What the test covers |
|---|---|---|
| Codex Runner | `codex-acp/gpt-5.6` | Responses, streaming, and conversation behavior |
| Claude tools | `claude-acp/opus` | Python tool calls |
| Codex Host authorization | `codex-acp/default` | Allowing and denying Python tools, independent of native permission events or `soulrun_command` |

Both Codex suites read `SOULBOT_CODEX_LIVE_MODEL` as a **full selector** such as `codex-acp/gpt-6.2-sol` when available. Set `ACP_AUTO_APPROVE=false` in the pytest process for the Host test. The agent’s `.env` alone is insufficient. To verify a browser conversation, separately check the model actually selected and the delivered result for that session.

Choose one command. The last example uses Bash.

```bash
# Codex Runner only
python -m pytest -m live_codex tests/e2e/test_e2e_codex_live.py -v --timeout=300

# Claude tools only
python -m pytest -m live tests/e2e/test_e2e_live.py::TestToolCalling -v --timeout=300

# Codex Host policy only
ACP_AUTO_APPROVE=false python -m pytest -m live_codex tests/e2e/test_host_tool_authorization_codex_live.py -v --timeout=300
```

### What CI verifies

The [CI workflow](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/.github/workflows/ci.yml) defines the checks below. Select the commit on [GitHub Actions](https://github.com/AIXP-Labs/SoulBot/actions) to see which checks actually ran.

- Ubuntu and Windows run non-live tests on Python 3.11–3.15. The separate Windows job requires native symlink support and all 40 named cases to pass. Missing capability or skipped cases do not qualify.
- Ubuntu builds the frontend on Node.js 22.23.1, 24.18.0, and 26.5.0. It compares the active bundle with the checkout and verifies compatibility files against their manifest.
- Other jobs check the AIBP example tools and audit dependencies. Packaging scans the committed Git tree, compares static assets in both the wheel and source archive with the checkout, and checks a clean wheel installation.

**Historical scope.** The December 5, 2026 isolated Windows Web verification of a SoulBot 1.0.1 candidate used SoulRun 1.0.1 and SoulACP 0.2.7, with Claude Opus 5.5 through Claude Agent ACP 0.115.0 and Codex 6.2 Sol through Codex ACP 2.13.0. Both routes completed the same test workflow with a full reply, two references, durable readback, and natural exit of the browser, Web host, and direct ACP process. This run did not test the current `soulrun>=1.0.4` combination.

<details>
<summary>Archived checks from July 2026</summary>

### Historical Test Baseline (2026-07-31)

This dated snapshot preserves the results recorded on July 31, 2026; it is not
the latest source revision's full qualification. See [CHANGELOG.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CHANGELOG.md)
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

</details>

---

## Installation Options

### PyPI

Follow the [PyPI quick start](#readme-pypi-install) for the published package, or use the source installation below to work on the repository.

<a id="readme-source-install"></a>
<a id="user-content-readme-source-install"></a>

### Source installation

Clone the repository and select the revision you intend to use before installing. See the [release notes](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CHANGELOG.md) and the [dependency and lock policy](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES.md). The root `uv.lock` describes the development and test combination. pip source installs resolve from `pyproject.toml`, and production maintenance uses the active release proof and its recovery artifacts.

```bash
git clone https://github.com/AIXP-Labs/SoulBot.git
cd SoulBot
```

**To run this checkout**, activate a fresh virtual environment in your shell and choose one editable install from the repository root. The first command is sufficient for the default Web and terminal sessions.

```bash
# Web and terminal with SQLite
python -m pip install -e ".[sqlite]"

# With Telegram
python -m pip install -e ".[telegram,sqlite]"

# Core development with SQLite
python -m pip install -e ".[dev,sqlite]"

# Development with Telegram, SQLite, and observability
python -m pip install -e ".[dev,telegram,sqlite,observability]"
```

To create a fresh agent, return to the [installation checks](#readme-install-checks) and use a separate workspace. To use the bundled example, stay in the repository root and follow [Run the checkout example](#readme-checkout-example).

#### Remote Git installation

The Git commands below use the remote default branch, which may differ from this checkout and from 1.0.1. They do not configure the local `start.py` launcher.

```bash
# Core library only. Default CLI, Web, and API sessions also need sqlite.
python -m pip install git+https://github.com/AIXP-Labs/SoulBot.git
```

Alternatively, use `uvx` in a separate agent workspace.

```bash
# From a directory reserved for your Agents, create one if needed
uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot create my_agent

# Configure the new Agent's .env before starting Web
uvx --from "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git" soulbot web --agents-dir . --no-telegram
```

The `uvx` Web command expects the selected directory to contain valid Agents.
Repository examples are available in the source checkout.
See [INSTALL.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/INSTALL.md) for detailed installation and publishing guide.

<a id="readme-checkout-example"></a>
<a id="user-content-readme-checkout-example"></a>

#### Run the checkout example

Start at the root of the editable checkout with the `sqlite` extra. Copy the template only if `.env` is absent. Keep existing private settings.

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

Open `examples/simple/Soul_Agent/.env` and set exactly one LLM backend to `true` (Claude, Codex, OpenCode, or Gemini).

`python start.py --check` requires Python to import SoulBot from this checkout. It checks dependencies and local agent discovery. Detecting any supported CLI satisfies the CLI check. Verify the selected provider, login and actual model separately.

```bash
python start.py --check
```

Resolve any failed checks first. Then choose one entry point. Opening an existing Agent can resume schedules and heartbeats; `--no-telegram` disables Telegram only.

```bash
python start.py --no-telegram --on-port-conflict exit

# Web Dev UI (open http://127.0.0.1:2026/dev-ui/)
soulbot web --agents-dir examples/simple --no-telegram

# Terminal interactive mode
soulbot run examples/simple/Soul_Agent

# Telegram Bot
soulbot telegram examples/simple/Soul_Agent
```

If the Web port is busy, `start.py` checks whether standard input is a terminal. It prompts by default in a terminal and exits otherwise. Use `--on-port-conflict exit` in automation.

- `next` uses a suggested port. It does not isolate agents, storage, or configuration. When the current instance is verified, the launcher also disables Telegram unless you explicitly requested `--telegram`.
- `replace` requests a graceful shutdown of a verified instance. After a timeout, an interactive user can confirm the PID, or `--force-replace` can preauthorize forced shutdown. The launcher rechecks the lease and process identity. It leaves unknown processes alone.

---

<a id="readme-docs"></a>
<a id="user-content-readme-docs"></a>

## Documentation

Versioned links on this page target `v1.0.1`. Before the tag exists, open `docs/README.md` in the current checkout. A link is not evidence of publication or a passing CI run.

| Document | Description |
|----------|-------------|
| [docs/README.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/README.md) | Documentation ownership, authority map, mirrors, generated records, and validation gate |
| [GUIDE.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md) | Comprehensive usage guide (Chinese) |
| [INSTALL.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/INSTALL.md) | Installation, packaging, and publishing (Chinese) |
| [DEPENDENCIES.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES.md) / [DEPENDENCIES_CN.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES_CN.md) | Verified dependency baseline, locks, upgrade policy, and compatibility exceptions |
| [SECURITY.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/SECURITY.md) | Security policy and vulnerability reporting (EN + CN) |
| [CONTRIBUTING.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CONTRIBUTING.md) / [CONTRIBUTING_CN.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CONTRIBUTING_CN.md) | Contribution process |
| [GOVERNANCE.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GOVERNANCE.md) | Project governance and decision-making |
| [CODE_OF_CONDUCT.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CODE_OF_CONDUCT.md) | Community code of conduct (Axiom 0 alignment) |
| [CHANGELOG.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CHANGELOG.md) | Release history including security fixes |
| [docs/guide/01-function-call-guide.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/01-function-call-guide.md) | Function Call developer guide |
| [docs/guide/02-soulbot-cmd-guide.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/02-soulbot-cmd-guide.md) | SoulBot CMD developer guide |
| [docs/guide/03-acp-native-tool-bridge.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/03-acp-native-tool-bridge.md) | Claude and Codex ACP native Host-tool bridge and security contract |
| [frontend/README.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/frontend/README.md) | Web UI development, tests, build output, and bundle ownership |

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

This software is **experimental** and provided for **research and educational purposes only**. Not intended for production use. Use at your own risk. The authors assume no liability for any damages arising from the use of this software. See [LICENSE](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/LICENSE) for full terms (Apache 2.0).

---

## License

[Apache License 2.0](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/LICENSE) - Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulBot V1.0.1. [www.soulbot.dev](https://soulbot.dev)

<a id="alignment-philosophy"></a>

## ⚓ Alignment & Philosophy

### Axiom 0: [HSAW | Human Sovereignty and Wellbeing](https://hsaw.dev)

- **No HITL, HSAW.**
  *Human Sovereignty and Wellbeing is Axiom 0, requiring no hypocritical human-in-the-loop.*
- **No w.a.s.h, Real h.s.a.w.**
- **人非蝼蚁，人为道。**
- **We are not beggars. We the People.**
