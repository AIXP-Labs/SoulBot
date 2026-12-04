"""Centralized OTel GenAI semconv + SoulBot ACP extension field names.

SoulBot uses ACP (Agent Communication Protocol) over stdio to CLI tools
(Claude Code / Gemini CLI / OpenCode / OpenClaw / Cursor), NOT the Anthropic
Python SDK. Fields here reflect that architecture:

- gen_ai.*        : OTel standard (still Development status as of 2026-Q1)
- acp.*           : SoulBot ACP-specific (pool / session / provider / retry)
- soulbot.*       : SoulBot self-extension (AIAP / node / turn)
- METRIC_*        : histogram names for MeterProvider views

Importing from this module (vs hard-coding strings) makes future semconv
renames (when gen_ai.* stabilizes) a one-file change.
"""
from __future__ import annotations


# --- OTel GenAI semconv (still Development) ---
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_AGENT_NAME = "gen_ai.agent.name"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"  # e.g. "anthropic" / "google" / "xai"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"  # ACP model: "claude-acp/sonnet-4.5"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"  # maps to SoulBot session_id
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call_id"

# Estimated tokens (ACP CLI mode has no precise usage field)
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"  # estimated, ≈ len(prompt)/4
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"  # estimated, ≈ len(output)/4
GEN_AI_SERVER_TTFT = "gen_ai.server.time_to_first_token"  # ACP first chunk (streaming)

# Content (opt-in, default disabled)
GEN_AI_INPUT_MESSAGES = "gen_ai.input.messages"
GEN_AI_OUTPUT_MESSAGES = "gen_ai.output.messages"

# --- SoulBot ACP-specific ---
ACP_PROVIDER_NAME = "acp.provider.name"  # "claude"|"gemini"|"opencode"|"openclaw"|"cursor"
ACP_SESSION_ID = "acp.session.id"  # soulacp ACP session id (subprocess lifecycle)
ACP_SESSION_ROTATED = "acp.session.rotated"  # bool, rotated this call
ACP_SESSION_RESTORED_FROM_STORE = "acp.session.restored_from_store"  # bool
ACP_SESSION_MODEL_SELECTED = "acp.session.model.selected"  # advertised session selector
ACP_SESSION_MODEL_SELECTION_STATUS = "acp.session.model.selection_status"
ACP_POOL_HIT = "acp.pool.hit"  # bool, connection reused vs new spawn
ACP_POOL_QUEUE_TIME_S = "acp.pool.queue_time_s"  # float, pool.acquire wait
ACP_POOL_ATTEMPT = "acp.pool.attempt"  # int, which retry succeeded (1=first)
ACP_PROMPT_LENGTH_CHARS = "acp.prompt.length_chars"  # int
ACP_SYSTEM_INSTRUCTION_LENGTH_CHARS = "acp.system_instruction.length_chars"  # int
ACP_INPUT_TOKEN_ESTIMATE_SCOPE = "acp.input_token_estimate.scope"  # string
ACP_OUTPUT_LENGTH_CHARS = "acp.output.length_chars"  # int
ACP_AUTH_ERROR_DETECTED = "acp.auth.error_detected"  # bool

# --- soulbot.* self-extension (no OTel standard yet) ---
SOULBOT_NODE_NAME = "soulbot.node.name"
SOULBOT_AIAP_NAME = "soulbot.aiap.name"
SOULBOT_TURN_INDEX = "soulbot.turn.index"
SOULBOT_TURN_ID = "soulbot.turn.id"
SOULBOT_STREAMING = "soulbot.streaming"
SOULBOT_TOOL_PARALLEL_SAFE = "soulbot.tool.parallel_safe"
SOULBOT_TOOL_OUTCOME = "soulbot.tool.outcome"
SOULBOT_TOOL_OUTCOME_UNKNOWN = "soulbot.tool.outcome_unknown"
SOULBOT_TOOL_TIMEOUT_SECONDS = "soulbot.tool.timeout_seconds"
SOULBOT_AGENT_TOOL_INTERNAL_EVENT_LIMIT_EXCEEDED = (
    "soulbot.agent_tool.internal_event.limit_exceeded"
)
SOULBOT_INVOCATION_BUDGET_RESOURCE = "soulbot.invocation.budget.resource"
SOULBOT_INVOCATION_BUDGET_OUTCOME = "soulbot.invocation.budget.outcome"

# --- Metrics (histogram names) ---
METRIC_OPERATION_DURATION = "gen_ai.client.operation.duration"  # seconds
METRIC_ESTIMATED_TOKEN_USAGE = "soulbot.estimated.token.usage"  # tokens (estimated)
METRIC_TOKEN_TYPE = "gen_ai.token.type"  # "input" | "output"
METRIC_ACP_SUBPROCESS_TTFT = "acp.subprocess.ttft"  # seconds, streaming first chunk
METRIC_ACP_POOL_QUEUE_TIME = "acp.pool.queue_time"  # seconds
METRIC_AGENT_TOOL_INTERNAL_EVENT_COUNT = (
    "soulbot.agent_tool.internal_event.count"
)
METRIC_AGENT_TOOL_INTERNAL_EVENT_BYTES = (
    "soulbot.agent_tool.internal_event.bytes"
)
METRIC_AGENT_TOOL_INTERNAL_EVENT_LIMIT_EXCEEDED = (
    "soulbot.agent_tool.internal_event.limit_exceeded"
)
METRIC_INVOCATION_BUDGET_DECISIONS = "soulbot.invocation.budget.decisions"
METRIC_INVOCATION_BUDGET_REQUESTED = "soulbot.invocation.budget.requested"
METRIC_INVOCATION_BUDGET_CONSUMED = "soulbot.invocation.budget.consumed"
METRIC_INVOCATION_BUDGET_LIMIT = "soulbot.invocation.budget.limit"

# --- Schema URL for semconv version pin ---
SCHEMA_URL = "https://opentelemetry.io/schemas/1.30.0"
