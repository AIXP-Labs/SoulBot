"""Bounded AISP-shaped Host prompt assets; no graph or syscall execution.

The project filename is deliberately not an M2 skill package. Structure checks
and declared mechanism targets do not certify AISP runtime enforcement or native
message roles. Only source assets receive the static byte/depth limits.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from ._json import loads_strict

RAW_TARGET_BYTES = 8192
RAW_MAX_BYTES = 12288
COMPACT_MAX_BYTES = 8192
STATIC_MAX_DEPTH = 16
HOST_PROMPT_SCHEMA = 'soulbot.host_prompt.v1'
HOST_PROMPT_MODES = frozenset({'soulrun', 'text_only', 'heartbeat', 'heartbeat_missing'})


class HostPromptError(ValueError):
    """Invalid source or Host-generated prompt, before any model dispatch."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise HostPromptError(message)


def _strings(value: Any, field: str, *, nonempty: bool = False) -> None:
    _require(isinstance(value, list) and all(isinstance(item, str) for item in value),
             f'{field} must be an array of strings')
    if nonempty:
        _require(bool(value) and all(item.strip() for item in value), f'{field} must not be empty')


def _validate_document(doc: Any) -> None:
    _require(isinstance(doc, list) and len(doc) == 2, 'Host prompt must contain exactly two messages')
    for message, role in zip(doc, ('system', 'user'), strict=True):
        _require(isinstance(message, dict) and message.get('role') == role
                 and isinstance(message.get('content'), dict), f'{role} message/content is invalid')
    system, user = (message['content'] for message in doc)
    _require(system.get('protocol') == 'AISP V1.0.0', 'protocol must be AISP V1.0.0')
    _require(system.get('axiom_0') == 'Human_Sovereignty_and_Wellbeing', 'axiom_0 is invalid')
    for name in ('id', 'name', 'version'):
        _require(isinstance(system.get(name), str) and bool(system[name].strip()),
                 f'system.content.{name} must be a nonempty string')
    _require(bool(re.fullmatch(r'[a-z0-9_]+_aisp', system['id'])), 'Host prompt id must end in _aisp')
    _require(system.get('flow_format') == 'jsonflow', 'Host prompt profile requires jsonflow')
    _require(system.get('loading_mode') == 'node', 'loading_mode must be node')
    _require(isinstance(system.get('params', {}), dict), 'params must be an object')
    _require(isinstance(system.get('system_prompt', ''), str), 'system_prompt must be a string')
    if 'tools' in system:
        _strings(system['tools'], 'tools')
    instruction = user.get('instruction')
    _require(isinstance(instruction, str) and 'aisp_contract' in instruction
             and 'RUN aisop.main' in instruction, 'instruction must name aisp_contract and RUN aisop.main')
    contract = user.get('aisp_contract')
    _require(isinstance(contract, dict), 'aisp_contract must be a real object')
    _require(contract.get('profile') == 'aisp.skill.v1', 'aisp_contract.profile must be aisp.skill.v1')
    invocation = contract.get('invocation')
    _require(isinstance(invocation, dict), 'aisp_contract.invocation must be an object')
    _require(invocation.get('mode', 'auto_or_manual') in {
        'manual_only', 'auto_or_manual', 'auto_preferred', 'internal_only'}, 'invocation.mode is invalid')
    for name in ('when_to_use', 'when_not_to_use'):
        _strings(invocation.get(name), f'invocation.{name}', nonempty=True)
    functions, graphs = user.get('functions'), user.get('aisop')
    _require(isinstance(functions, dict) and bool(functions), 'functions must be a nonempty object')
    _require(isinstance(graphs, dict) and 'main' in graphs, 'aisop.main is required')
    for name, function in functions.items():
        _require(isinstance(name, str) and isinstance(function, dict), 'function must be an object')
        steps = [value for key, value in function.items() if re.fullmatch(r'step[1-9][0-9]*', key)]
        _require(bool(steps) and all(isinstance(value, str) and value.strip() for value in steps),
                 f'functions.{name} requires nonempty numeric steps')
        _require(function.get('execute_mode') == 'inline', f'functions.{name}.execute_mode must be inline')
        constraints = function.get('constraints', [])
        _require(isinstance(constraints, str) or (isinstance(constraints, list)
                 and all(isinstance(value, str) for value in constraints)), f'functions.{name}.constraints is invalid')
    for name, graph in graphs.items():
        _require(isinstance(graph, dict) and bool(graph), f'aisop.{name} must be a nonempty jsonflow object')
        for node, edges in graph.items():
            _require(node in functions and isinstance(edges, dict), f'aisop.{name}.{node} has no valid function')
            targets = []
            for edge in ('next', 'wait_for'):
                if edge in edges:
                    _strings(edges[edge], f'aisop.{name}.{node}.{edge}')
                    targets.extend(edges[edge])
            if 'branches' in edges:
                _require(isinstance(edges['branches'], dict)
                         and all(isinstance(v, str) for v in edges['branches'].values()), 'branches must map labels to nodes')
                targets.extend(edges['branches'].values())
            if 'error' in edges:
                targets.append(edges['error'])
            _require(all(isinstance(target, str) and target in graph for target in targets),
                     f'aisop.{name}.{node} refers to an unknown node')
            if 'delegate_to' in edges:
                _require(edges['delegate_to'] in graphs, 'delegate_to refers to an unknown task')
    rules = contract.get('non_negotiable')
    _require(isinstance(rules, list) and bool(rules), 'non_negotiable must be a nonempty array')
    for rule in rules:
        _require(isinstance(rule, dict) and isinstance(rule.get('rule'), str)
                 and bool(rule['rule'].strip()), 'non_negotiable rule is invalid')
        target = rule.get('enforced_by')
        if target == 'aisop.main':
            continue
        if target == 'tools':
            _require(bool(system.get('tools')), 'enforced_by tools has no declaration')
            continue
        match = re.fullmatch(r'([A-Za-z0-9_]+)\.(step[1-9][0-9]*):(sys\.[A-Za-z0-9_.]+)', str(target))
        _require(bool(match), 'enforced_by is not a declared mechanism target')
        node, step, mechanism = match.groups()
        value = functions.get(node, {}).get(step, '')
        _require(isinstance(value, str) and (value == mechanism or value.startswith(mechanism + '(')
                 or value.startswith(mechanism + ' ')), 'enforced_by target does not exist')
    runtime = user.get('x_soulbot')
    if 'x_soulbot' in user:
        _require(isinstance(runtime, dict) and runtime.get('schema') == HOST_PROMPT_SCHEMA,
                 'x_soulbot schema is invalid')
        for key in ('context', 'paths'):
            if key in runtime:
                _require(isinstance(runtime[key], dict), f'x_soulbot.{key} must be an object')
        _require(not ('soulrun' in runtime and 'heartbeat' in runtime), 'SoulRun and heartbeat attachments are exclusive')
        if 'soulrun' in runtime:
            soulrun = runtime['soulrun']
            _require(isinstance(soulrun, dict) and isinstance(soulrun.get('opening'), str), 'SoulRun opening is invalid')
            _strings(soulrun.get('blocks'), 'SoulRun blocks')
        if 'heartbeat' in runtime:
            heartbeat = runtime['heartbeat']
            _require(isinstance(heartbeat, dict) and isinstance(heartbeat.get('program'), str), 'heartbeat program is invalid')
        if 'framework_instructions' in runtime:
            _strings(runtime['framework_instructions'], 'framework_instructions')
        if 'peers' in runtime:
            _require(isinstance(runtime['peers'], list) and all(
                isinstance(peer, dict) and isinstance(peer.get('name'), str)
                and isinstance(peer.get('description'), str) for peer in runtime['peers']), 'peers must contain name/description strings')


def parse_host_prompt(text: str) -> list:
    """Strictly decode a Host document without applying source-only budgets."""
    try:
        doc = loads_strict(text)
        pending = [doc]
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
            elif isinstance(item, float):
                _require(math.isfinite(item), 'Host prompt numbers must be finite')
        _validate_document(doc)
        return doc
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        if isinstance(exc, HostPromptError):
            raise
        raise HostPromptError('Host prompt is not valid strict JSON/structure') from exc


def dump_host_prompt(doc: list) -> str:
    """Serialize once, preserve declaration order, and reject NaN/Infinity."""
    try:
        _validate_document(doc)
        return json.dumps(doc, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        if isinstance(exc, HostPromptError):
            raise
        raise HostPromptError('Host prompt cannot be serialized as strict JSON') from exc


def _depth(value: Any) -> int:
    maximum = 0
    pending = [(value, 0)]
    while pending:
        item, parent_depth = pending.pop()
        if isinstance(item, (dict, list)):
            level = parent_depth + 1
            maximum = max(maximum, level)
            _require(level <= STATIC_MAX_DEPTH, f'Static prompt exceeds {STATIC_MAX_DEPTH} container levels')
            pending.extend((child, level) for child in (item.values() if isinstance(item, dict) else item))
    return maximum


@dataclass(frozen=True)
class HostPromptAsset:
    """Immutable source snapshot; rendering always decodes a private document."""

    path: Path
    sha256: str
    raw_bytes: int
    compact_bytes: int
    depth: int
    _text: str

    @property
    def exceeds_target(self) -> bool:
        return self.raw_bytes > RAW_TARGET_BYTES

    def description(self, agent_name: str) -> str:
        """Bind only the explicit Agent-name slot, never arbitrary state macros."""
        value = parse_host_prompt(self._text)[0]['content'].get('description', '')
        _require(isinstance(value, str), 'description must be a string')
        return value.replace('{agent_name}', agent_name)


def load_host_prompt(path: str | Path) -> HostPromptAsset:
    """Read at most 12 KiB + one sentinel byte before any SDK preparation."""
    path = Path(path).resolve()
    try:
        with path.open('rb') as stream:
            raw = stream.read(RAW_MAX_BYTES + 1)
        _require(len(raw) <= RAW_MAX_BYTES, f'Static prompt exceeds {RAW_MAX_BYTES} raw bytes: {path}')
        text = raw.decode('utf-8-sig')
        doc = parse_host_prompt(text)
        _require('x_soulbot' not in doc[1]['content'], 'Static assets must not predeclare Host runtime fields')
        depth = _depth(doc)
        compact_bytes = len(dump_host_prompt(doc).encode('utf-8'))
        _require(compact_bytes <= COMPACT_MAX_BYTES, f'Static prompt exceeds {COMPACT_MAX_BYTES} compact bytes: {path}')
        return HostPromptAsset(path, hashlib.sha256(raw).hexdigest(), len(raw), compact_bytes, depth, text)
    except (OSError, UnicodeError) as exc:
        raise HostPromptError(f'Cannot load Host prompt asset: {path}') from exc


def render_host_prompt(
    asset: HostPromptAsset, *, mode: str, context: Mapping[str, Any],
    paths: Mapping[str, str] | None = None, soulrun_prompt: str = '',
    soulrun_blocks: Sequence[str] | None = None, heartbeat_program: str = '',
    agent_name: str | None = None,
) -> str:
    """Bind trusted per-turn facts without interpreting any supplied program."""
    _require(isinstance(mode, str) and mode in HOST_PROMPT_MODES, 'Unknown Host prompt mode')
    _require(isinstance(context, Mapping), 'Host context must be a mapping')
    _require(isinstance(soulrun_prompt, str) and isinstance(heartbeat_program, str), 'Program text must be strings')
    _require(soulrun_blocks is None or (isinstance(soulrun_blocks, Sequence)
             and not isinstance(soulrun_blocks, (str, bytes))), 'SoulRun blocks must be a sequence of strings')
    blocks = [] if soulrun_blocks is None else list(soulrun_blocks)
    _strings(blocks, 'SoulRun blocks')
    if mode.startswith('heartbeat'):
        _require(not soulrun_prompt and not blocks, 'Heartbeat must not contain SoulRun attachments')
    else:
        _require(not heartbeat_program, 'SoulRun/text-only must not contain a heartbeat program')
    _require(mode != 'heartbeat_missing' or not heartbeat_program, 'Missing heartbeat mode cannot contain a program')
    _require(mode != 'heartbeat' or bool(heartbeat_program), 'Heartbeat mode requires its loaded program')
    doc = parse_host_prompt(asset._text)
    if agent_name is not None:
        _require(isinstance(agent_name, str) and bool(agent_name), 'Agent name must be a nonempty string')
        if 'description' in doc[0]['content']:
            doc[0]['content']['description'] = asset.description(agent_name)
    doc[0]['content'].setdefault('params', {})['host_mode'] = mode
    runtime: dict[str, Any] = {'schema': HOST_PROMPT_SCHEMA, 'context': dict(context)}
    if paths:
        _require(all(isinstance(key, str) and isinstance(value, str) for key, value in paths.items()), 'Host paths must be strings')
        runtime['paths'] = dict(paths)
    if mode in ('soulrun', 'text_only'):
        runtime['soulrun'] = {'opening': soulrun_prompt, 'blocks': blocks}
    elif mode == 'heartbeat':
        runtime['heartbeat'] = {'program': heartbeat_program}
    doc[1]['content']['x_soulbot'] = runtime
    return dump_host_prompt(doc)


def merge_host_prompt(
    text: str, *, framework_instructions: Sequence[str] = (),
    peers: Sequence[Mapping[str, str]] = (),
) -> str:
    """Append Host-owned attachments to a private decoded document, in order."""
    doc = parse_host_prompt(text)
    runtime = doc[1]['content'].setdefault('x_soulbot', {'schema': HOST_PROMPT_SCHEMA})
    instructions = list(framework_instructions)
    _strings(instructions, 'framework_instructions')
    if instructions:
        runtime.setdefault('framework_instructions', []).extend(instructions)
    if peers:
        runtime.setdefault('peers', []).extend(dict(peer) for peer in peers)
    return dump_host_prompt(doc)
