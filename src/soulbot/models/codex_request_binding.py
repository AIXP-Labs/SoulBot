"""Bind a qualified private ACP transport to a Host-generated Engine context.

This stage deliberately does not publish Agent capability. Native source and
continuation qualification remain a separate prerequisite.
"""
import importlib
import os
import re
import sys
import uuid
from pathlib import Path

from .codex_private_runtime import RuntimeRefused, qualify, read_profile, require
from .aisp_prompt import AispPromptError

ENV_KEYS = ('SOULBOT_CODEX_RUNTIME_PROFILE', 'SOULBOT_CODEX_RUNTIME_PROFILE_SHA256',
    'CODEX_PATH', 'CODEX_HOME', 'CODEX_PRE_TOOL_USE_FAIL_CLOSED')
FIELDS = {'turn_id', 'cache_dir', 'cache_name', 'trace_id', 'session_id',
    'origin_channel', 'entry_mode', 'user_language', 'requested_model'}


def execution_frame(text, *, prompt_format='text'):
    if prompt_format == 'aisp_host':
        from .aisp_prompt import sdk_text
        text = sdk_text(text)
    require(isinstance(text, str), 'missing_host_instruction')
    lines = text.splitlines()
    heads = [i for i, line in enumerate(lines) if line.strip() == '[EXECUTION CONTEXT]']
    require(len(heads) == 1, 'execution_context_not_unique')
    frame = {}
    for line in lines[heads[0] + 1:]:
        if not line.strip() or line.startswith('['):
            break
        key, sep, value = line.partition(':')
        require(sep and key in FIELDS and key not in frame and value.strip(), 'malformed_execution_context')
        frame[key] = value.strip()
    require({'turn_id', 'cache_dir', 'cache_name', 'trace_id', 'session_id'} <= set(frame), 'incomplete_execution_context')
    require(re.fullmatch(r'[1-9][0-9]{0,8}', frame['cache_name']) is not None, 'invalid_cache_name')
    require(frame['turn_id'] == frame['cache_name'], 'cache_turn_mismatch')
    return frame


def checked_context(frame, metadata, engine_dir, profile, index, *, permit_declared_agent=False):
    require(isinstance(metadata, dict) and metadata.get('agent_name') and metadata.get('session_id'), 'framework_identity_missing')
    engine = Path(engine_dir).resolve()
    require(engine == Path(profile['engine_dir']).resolve(), 'wrong_registered_engine')
    cache = Path(frame['cache_dir']).resolve()
    require(cache.parent == (engine / '.execution_cache').resolve() and cache.name == frame['cache_name'], 'wrong_cache_root')
    require(frame['session_id'] == metadata['session_id'] == index.get('session_id'), 'framework_session_mismatch')
    require(frame['trace_id'] == index.get('trace_id'), 'run_trace_mismatch')
    require(index.get('run_state') == 'RUNNING', 'run_not_running')
    require(index.get('host', {}).get('turn_id') == frame['turn_id'], 'host_turn_mismatch')
    require(index.get('host', {}).get('entry_mode') not in {'terminal', 'stopped', 'supply_wait', 'supply_hold'}, 'text_only_turn')
    # Do not turn the existing false into true before source/continuation qualify.
    capability=index.get('host', {}).get('host_tools', {}).get('agent')
    require(capability is False or capability is True and permit_declared_agent, 'unqualified_agent_capability')
    return dict(schema='codex_host_run_binding.v1', binding_id=str(uuid.uuid4()),
        agent_name=metadata['agent_name'], engine_session_id=metadata['session_id'],
        trace_id=frame['trace_id'], cache_dir=str(cache), engine_dir=str(engine),
        engine_capability_granted=False)


def read_index(engine_dir, cache_dir):
    tools = Path(engine_dir) / 'python_tools'
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    module = importlib.import_module('lib.run_store')
    require(Path(module.__file__).resolve().is_relative_to(tools.resolve()), 'foreign_engine_module')
    return module.RunStore(cache_dir).read_index()


async def bind_request(client, request, *, source_guard=None):
    child_env = getattr(client, '_child_env_value', None)
    if not callable(child_env):
        extra = getattr(getattr(client, 'config', None), 'extra_env', {}) or {}
        require(not any(extra.get(key) or os.environ.get(key) for key in ENV_KEYS[:2]), 'private_client_interface_missing')
        return None
    env = {key: child_env(key, '') for key in ENV_KEYS}
    pinned = read_profile(env)
    if pinned is None:
        return None
    try:
        qualification = await qualify(client)
        if source_guard is not None:
            source_guard()
        from soulbot.engine_hooks import engine_dir_for
        metadata = request.metadata
        from .aisp_prompt import is_aisp_request
        structured_prompt = is_aisp_request(request)
        frame = execution_frame(request.system_instruction,
            prompt_format='aisp_host' if structured_prompt else 'text')
        engine = engine_dir_for(metadata.get('agent_name', ''))
        require(engine is not None, 'framework_engine_missing')
        # Validate the root before opening anything selected by the frame.
        cache = Path(frame['cache_dir']).resolve()
        require(cache.parent == (Path(engine) / '.execution_cache').resolve(), 'wrong_cache_root')
        binding = checked_context(frame, metadata, engine, pinned['profile'], read_index(engine, cache),
            permit_declared_agent='managed_dispatch' in pinned['profile'])
        from .acp_llm import _engine_turn_policy
        binding.update(runtime_profile_path=env['SOULBOT_CODEX_RUNTIME_PROFILE'],
            engine_policy_ref=_engine_turn_policy(request.system_instruction,
                prompt_format='aisp_host' if structured_prompt else 'text')[0])
        binding.update(parent_session_id=qualification['session_id'], profile_sha256=pinned['sha256'])
        from .codex_dispatch_lease import publish
        if source_guard is not None:
            source_guard()
        binding = publish(binding,pinned,qualification)
        receipt = await client.bind_private_runtime(binding)
        require(receipt.get('status') == 'RUN_BOUND_AWAITING_NATIVE_TURN', 'binding_not_accepted')
        require(receipt.get('binding_id') == binding['binding_id'] and
            receipt.get('parent_session_id') == binding['parent_session_id'] and
            receipt.get('engine_capability_granted') is binding['engine_capability_granted'], 'binding_receipt_mismatch')
        return binding
    except (RuntimeRefused, AispPromptError):
        raise
    except Exception as exc:
        from ..agents.invocation_context import HistoryTokenBudgetExceededError
        if isinstance(exc, HistoryTokenBudgetExceededError):
            raise
        raise RuntimeRefused('request_binding_failed:' + type(exc).__name__) from exc
