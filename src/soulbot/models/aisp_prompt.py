"""Pure provider projections of an explicitly selected Host AISP prompt.

This module prepares text, never executes an AISP graph or mutates a request.
SDK strings remain data in the query; only Host policy enters trusted metadata.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .token_estimator import ConservativeTokenEstimator

logger = logging.getLogger(__name__)
FORMAT = "aisp_host"
_IDENTITY_KEYS = ("agent_name", "user_id", "session_id", "app_name", "_session_lifecycle_id")
_CACHE_GUIDANCE = (
    "The previous Host-tool execution is complete. Retrieve every previously accepted "
    "native MCP call once with exactly its original arguments, until remaining_cached_results "
    "is zero. Do not repeat its work."
)


class AispPromptError(ValueError):
    """An invalid Host request; messages contain codes, never prompt text."""


def is_aisp_request(request: Any) -> bool:
    actual = getattr(request, "prompt_format", "text")
    required = getattr(request, "_required_prompt_format", None)
    if required is not None and actual != required:
        raise AispPromptError("required_prompt_format_changed")
    if actual not in ("text", FORMAT):
        raise AispPromptError("unsupported_prompt_format")
    return actual == FORMAT


def _parse(text: str) -> list[dict]:
    from ..host_prompt import parse_host_prompt

    try:
        doc = parse_host_prompt(text)
        ext = doc[1]["content"].get("x_soulbot")
        if not isinstance(ext, dict):
            raise AispPromptError("missing_host_runtime")
        mode = doc[0]["content"].get("params", {}).get("host_mode")
        if mode not in {"soulrun", "text_only", "heartbeat", "heartbeat_missing"}:
            raise AispPromptError("invalid_host_mode")
        if mode == "soulrun" and "soulrun" not in ext:
            raise AispPromptError("missing_soulrun_material")
        if mode == "heartbeat" and "heartbeat" not in ext:
            raise AispPromptError("missing_heartbeat_material")
        if mode.startswith("heartbeat") and "soulrun" in ext \
                or mode == "heartbeat_missing" and "heartbeat" in ext \
                or mode in {"soulrun", "text_only"} and "heartbeat" in ext:
            raise AispPromptError("invalid_host_mode_material")
        return doc
    except AispPromptError:
        raise
    except (TypeError, ValueError, KeyError) as exc:
        raise AispPromptError("invalid_host_prompt") from exc


def _dump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise AispPromptError("unserializable_provider_payload") from exc


def sdk_text(text: str) -> str:
    """Only the trusted Host envelope's SDK fields can select a run frame."""
    doc = _parse(text)
    sdk = doc[1]["content"]["x_soulbot"].get("soulrun")
    if not isinstance(sdk, dict) or not isinstance(sdk.get("opening"), str) \
            or not isinstance(sdk.get("blocks"), list) \
            or not all(isinstance(block, str) for block in sdk["blocks"]):
        raise AispPromptError("missing_soulrun_material")
    return "\n\n".join([sdk["opening"], *sdk["blocks"]])


def _policy_parts(text: str, legacy_policy) -> tuple[list[dict], str, str]:
    """Hash every stable Host rule plus an exact/verified SDK policy identity."""
    doc = _parse(text)
    source = doc[1]["content"]
    ext = source["x_soulbot"]
    allowed = {"schema", "context", "paths", "framework_instructions", "peers", "soulrun", "heartbeat"}
    if set(ext) - allowed:
        raise AispPromptError("unknown_host_runtime_fields")
    if set(ext.get("context", {})) - {"current_time"}:
        raise AispPromptError("unknown_host_context_fields")
    clock = ext.get("context", {}).get("current_time")
    if not isinstance(clock, str):
        raise AispPromptError("missing_current_time")
    try:
        parsed_clock = datetime.fromisoformat(clock)
    except ValueError as exc:
        raise AispPromptError("invalid_current_time") from exc
    if parsed_clock.utcoffset() is None:
        raise AispPromptError("current_time_requires_offset")

    # User inputs may be embedded inside SDK blocks. Their raw content never
    # becomes a trusted Host instruction, even when its source is the SDK.
    trusted_ext: dict[str, Any] = {"schema": "soulbot.host_prompt.v1"}
    for key in ("paths", "framework_instructions"):
        if key in ext:
            trusted_ext[key] = copy.deepcopy(ext[key])
    runtime = ""
    if "soulrun" in ext:
        raw = sdk_text(text)
        original = f"[CURRENT TIME]\n{clock}\n\n{raw}"
        sdk_policy, runtime = legacy_policy(original)
        # Unknown source forms are not normalized or granted verified reuse.
        # Their complete original digest keeps any change policy-significant.
        trusted_ext["soulrun_policy"] = {
            "sha256": sdk_policy or hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "verified_projection": sdk_policy is not None,
        }

    # Keep every static Host extension, not just today's four standard keys.
    # Only explicitly runtime/user fields are excluded from trusted policy.
    trusted = copy.deepcopy(doc)
    trusted[1]["content"] = {key: copy.deepcopy(value) for key, value in source.items()
                             if key not in {"x_soulbot", "user_input"}}
    trusted[1]["content"]["x_soulbot"] = trusted_ext
    serialized = _dump(trusted)
    return trusted, hashlib.sha256(serialized.encode("utf-8")).hexdigest(), runtime


def policy_fingerprint(text: str, legacy_policy) -> tuple[str, str]:
    _, fingerprint, runtime = _policy_parts(text, legacy_policy)
    return fingerprint, runtime


def _turn_wrapper(policy_ref: str, runtime: dict) -> list[dict]:
    """A small complete program that refers to policy actually sent natively."""
    return [
        {"role": "system", "content": {
            "protocol": "AISP V1.0.0", "axiom_0": "Human_Sovereignty_and_Wellbeing",
            "id": "soulbot_current_turn_aisp", "name": "SoulBot current turn", "version": "1.0.0",
            "license": "Apache-2.0", "flow_format": "jsonflow", "loading_mode": "node",
        }},
        {"role": "user", "content": {
            "instruction": "Follow aisp_contract and the active trusted Host policy; then RUN aisop.main.",
            "aisp_contract": {"profile": "aisp.skill.v1", "invocation": {
                "mode": "internal_only", "when_to_use": ["Host supplies a current turn"],
                "when_not_to_use": ["Independent business skill selection"]}, "non_negotiable": [{
                "rule": "Apply the trusted Host policy already delivered for this turn.",
                "enforced_by": "aisop.main"}]},
            "aisop": {"main": {"turn": {"next": ["end_node"]}, "end_node": {}}},
            "functions": {
                "turn": {"step1": "Use the supplied current-turn material under the active Host policy.", "execute_mode": "inline"},
                "end_node": {"step1": "End according to that material.", "execute_mode": "inline"},
            },
            "x_soulbot": {"schema": "soulbot.host_prompt.v1", "trusted_policy_ref": policy_ref, **runtime},
        }},
    ]


def _conversation(
    request, *, latest_user_only: bool, bridge_tools: bool, history_text_only: bool = False,
) -> list[dict]:
    contents = request.contents
    if latest_user_only:
        contents = next(([content] for content in reversed(contents)
            if content.role == "user" and any(part.text for part in content.parts)), [])
    result = []
    last_user = -1
    if history_text_only:
        from ..engine_hooks import ENGINE_REF_RE

        last_user = max((i for i, content in enumerate(contents) if content.role == "user"), default=-1)
    for index, content in enumerate(contents):
        if history_text_only and index < last_user:
            if content.role not in {"user", "model"}:
                continue
            parts = []
            for part in content.parts:
                if not part.text or part.thought or part.function_call or part.function_response:
                    continue
                # Historical model references point to a different execution frame.
                text = ENGINE_REF_RE.sub("", part.text).strip() if content.role == "model" else part.text
                if text:
                    parts.append({"text": text})
            if parts:
                result.append({"role": content.role, "parts": parts})
            continue
        if bridge_tools and any(part.function_call or part.function_response for part in content.parts):
            continue
        try:
            # Preserve nonfinite/opaque values until strict JSON validation;
            # Pydantic's JSON mode can silently turn a NaN into null.
            result.append(content.model_dump(mode="python", exclude_none=True))
        except (TypeError, ValueError) as exc:
            raise AispPromptError("unserializable_conversation") from exc
    return result


def _native_result_cost(request) -> list[dict]:
    """Keep the same trailing-wave/call-id lookup used by the native bridge."""
    from .acp_llm import ACPLlm

    return [{"id": row.id, "name": row.name, "arguments": row.arguments, "response": row.response}
            for row in ACPLlm._latest_tool_results(request)]


def _contents_digest(request) -> str:
    contents = _conversation(request, latest_user_only=False, bridge_tools=False)
    command_response = request._command_response
    receipt = (
        command_response.model_dump(mode="python", exclude_none=True)
        if command_response is not None else None
    )
    return hashlib.sha256(_dump([contents, receipt]).encode("utf-8")).hexdigest()


def _identity(request) -> tuple:
    values = tuple(request.metadata.get(key) for key in _IDENTITY_KEYS)
    if any(value is not None and not isinstance(value, str) for value in values):
        raise AispPromptError("invalid_request_identity")
    return values


def _estimate(estimator, method: str, value: Any, *, model: str) -> int:
    try:
        count = getattr(estimator, method)(value, model=model)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("invalid_estimate")
        return count
    except Exception:
        return getattr(ConservativeTokenEstimator(), method)(value, model=model)


@dataclass(frozen=True)
class PreparedPayload:
    query: str
    trusted_system: str = ""
    policy_ref: str | None = None
    estimated_tokens: int = 0
    query_tokens: int = 0
    trusted_tokens: int = 0
    native_tokens: int = 0
    source_text: str = field(default="", repr=False)
    identity: tuple = field(default=(), repr=False)
    native_results_json: str = field(default="[]", repr=False)
    contents_sha256: str = field(default="", repr=False)
    app_name_present: bool = field(default=False, repr=False)
    lifecycle_id_present: bool = field(default=False, repr=False)
    query_sha256: str = field(init=False)
    trusted_sha256: str = field(init=False)
    query_bytes: int = field(init=False)
    trusted_bytes: int = field(init=False)

    def __post_init__(self):
        query = self.query.encode("utf-8")
        trusted = self.trusted_system.encode("utf-8")
        object.__setattr__(self, "query_sha256", hashlib.sha256(query).hexdigest())
        object.__setattr__(self, "trusted_sha256", hashlib.sha256(trusted).hexdigest())
        object.__setattr__(self, "query_bytes", len(query))
        object.__setattr__(self, "trusted_bytes", len(trusted))

    def measurement_attributes(self) -> dict:
        return {
            "soulbot.prompt_format": FORMAT,
            "soulbot.prompt.query_sha256": self.query_sha256,
            "soulbot.prompt.trusted_sha256": self.trusted_sha256,
            "soulbot.prompt.policy_ref": self.policy_ref or "",
            "soulbot.prompt.query_utf8_bytes": self.query_bytes,
            "soulbot.prompt.trusted_utf8_bytes": self.trusted_bytes,
            "soulbot.prompt.query_estimated_tokens": self.query_tokens,
            "soulbot.prompt.trusted_estimated_tokens": self.trusted_tokens,
            "soulbot.prompt.native_estimated_tokens": self.native_tokens,
            "soulbot.prompt.estimated_tokens": self.estimated_tokens,
        }

    def assert_source_unchanged(self, request) -> None:
        if not is_aisp_request(request) or request.system_instruction != self.source_text \
                or _identity(request) != self.identity \
                or ("app_name" in request.metadata) != self.app_name_present \
                or ("_session_lifecycle_id" in request.metadata) != self.lifecycle_id_present \
                or _contents_digest(request) != self.contents_sha256:
            raise AispPromptError("prepared_source_changed")

    def binding_request(self, request):
        """Freeze only fields the transport reads, without cloning tools/history."""
        self.assert_source_unchanged(request)
        metadata = dict(request.metadata)
        metadata.update(zip(_IDENTITY_KEYS, self.identity, strict=True))
        if not self.app_name_present:
            metadata.pop("app_name", None)
        if not self.lifecycle_id_present:
            metadata.pop("_session_lifecycle_id", None)
        binding = request.model_copy(update={"system_instruction": self.source_text,
            "metadata": metadata, "contents": []})
        binding._command_response = None
        return binding

    def native_results(self):
        from .acp_tool_bridge import ACPToolResult
        return [ACPToolResult(**row) for row in json.loads(self.native_results_json)]

    def enforce_budget(self, request) -> None:
        from ..agents.invocation_context import HistoryTokenBudgetExceededError

        limit = getattr(request, "_input_token_limit", None)
        if limit in (None, 0):
            return
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise AispPromptError("invalid_input_token_limit")
        if self.estimated_tokens > limit:
            raise HistoryTokenBudgetExceededError("final_prompt", requested=self.estimated_tokens,
                                                 consumed=0, limit=limit)
        if self.estimated_tokens >= limit * 0.8:
            logger.warning("Host prompt input estimate reached 80%%: estimated=%d limit=%d",
                           self.estimated_tokens, limit)


def prepare_payload(request, *, skip_tools=False, bridge_tools=False,
                    trusted_system_prompt=False, latest_user_only=False,
                    model: str | None = None, tool_schemas=None,
                    history_text_only: bool = False, soulrun_transport: bool = False) -> PreparedPayload:
    if not is_aisp_request(request):
        raise AispPromptError("structured_request_required")
    source = _parse(request.system_instruction)
    source_ext = source[1]["content"]["x_soulbot"]
    # These are produced only here, from typed request fields. Never trust a
    # previous serialization, callback-injected transcript, or user JSON alias.
    reserved = {"conversation", "tools", "tool_results", "cached_result_state", "trusted_policy_ref"}
    if reserved.intersection(source_ext) or "user_input" in source[1]["content"]:
        raise AispPromptError("reserved_provider_fields")
    from .acp_llm import _engine_turn_policy

    trusted_doc, policy_ref, _ = _policy_parts(request.system_instruction, _engine_turn_policy)
    trusted_text = _dump(trusted_doc) if trusted_system_prompt else ""
    if trusted_system_prompt:
        runtime = {key: copy.deepcopy(value) for key, value in source_ext.items()
                   if key not in {"schema", "paths", "framework_instructions"}}
        query_doc = _turn_wrapper(policy_ref, runtime)
        if soulrun_transport:
            # The executable transport is Host-owned, never derived from user text.
            query_doc[1]["content"]["functions"]["turn"]["step1"] = (
                'Run the active SoulRun program through MCP soulrun_command. '
                'First call {"op":"next-node"} alone, then execute each served node and commit its result '
                'through that same tool until a human gate or terminal delivery. Do not answer outside the run.'
            )
    else:
        query_doc = source
    ext = query_doc[1]["content"]["x_soulbot"]
    conversation = _conversation(request, latest_user_only=latest_user_only, bridge_tools=bridge_tools,
                                 history_text_only=history_text_only)
    command_response = request._command_response
    if command_response is not None and command_response.parts:
        # Keep the current result if the provider's history projection dropped it.
        receipt = command_response.model_dump(mode="python", exclude_none=True)
        encoded_receipt = _dump(receipt)
        if not any(content == receipt and _dump(content) == encoded_receipt for content in conversation):
            conversation.append(receipt)
    if conversation:
        ext["conversation"] = conversation
    schemas = copy.deepcopy(tool_schemas) if tool_schemas is not None else request.get_tools_schema()
    # A CMD batch follows text, so it cannot be an MCP result wave. Keep it
    # out of the native bridge's historical tool-call name lookup.
    native_results = _native_result_cost(request) if bridge_tools and command_response is None else []
    if schemas and not skip_tools:
        ext["tools"] = {"declarations": schemas,
            "instruction": "When calling a SoulBot tool, respond with exactly one JSON object on one line in call_format. Fill real arguments according to the selected declaration; the empty object is only a shape example.",
            "call_format": {"function_call": {"name": "tool_name", "arguments": {}}}}
    if native_results:
        _dump(native_results)  # Validate the separately delivered native body too.
        ext["cached_result_state"] = {"remaining_cached_results": len(native_results),
                                      "instruction": _CACHE_GUIDANCE}
    query = _dump(query_doc)
    estimator = getattr(request, "_input_token_estimator", None) or ConservativeTokenEstimator()
    actual_model = model or request.model or ""
    query_tokens = _estimate(estimator, "estimate_text", query, model=actual_model)
    trusted_tokens = _estimate(estimator, "estimate_text", trusted_text, model=actual_model)
    native_tokens = 0
    if bridge_tools:
        if schemas:
            native_tokens += _estimate(estimator, "estimate_json", schemas, model=actual_model)
        if native_results:
            native_tokens += _estimate(estimator, "estimate_json", native_results, model=actual_model)
    result = PreparedPayload(query, trusted_text, policy_ref,
        query_tokens + trusted_tokens + native_tokens, query_tokens, trusted_tokens, native_tokens,
        source_text=request.system_instruction, identity=_identity(request),
        native_results_json=_dump(native_results), contents_sha256=_contents_digest(request),
        app_name_present="app_name" in request.metadata,
        lifecycle_id_present="_session_lifecycle_id" in request.metadata)
    result.enforce_budget(request)
    return result


def prompt_failure(exc: Exception):
    """Structured, non-retryable adapter error without leaking payload text."""
    from ..agents.invocation_context import HistoryTokenBudgetExceededError
    from .llm_request import LlmResponse

    if isinstance(exc, HistoryTokenBudgetExceededError):
        return LlmResponse(error_code="INPUT_TOKEN_BUDGET_EXCEEDED",
            error_message="Final Host prompt exceeds the configured input budget",
            error_details={"component": exc.component, "estimated_tokens": exc.requested,
                           "limit": exc.limit, "request_may_have_started": False})
    if isinstance(exc, AispPromptError):
        return LlmResponse(error_code="AISP_PROMPT_INVALID", error_message="Invalid structured Host prompt",
            error_details={"reason": str(exc), "request_may_have_started": False})
    return None
