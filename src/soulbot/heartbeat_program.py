"""Select and read live Host heartbeat assets; do not execute their graphs."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from ._json import loads_strict

HEARTBEAT_FILENAME = 'heartbeat.aisp.aisop.json'
LEGACY_HEARTBEAT_FILENAME = 'heartbeat.aisop.json'
MAX_PROGRAM_BYTES = 1024 * 1024


def heartbeat_path(agent_dir: str | Path) -> Path:
    """Only proven absence of the new name permits selecting the legacy file."""
    directory = Path(agent_dir)
    path = directory / HEARTBEAT_FILENAME
    try:
        path.lstat()  # Includes dangling links; exists()/is_file() would hide them.
    except FileNotFoundError:
        legacy = directory / LEGACY_HEARTBEAT_FILENAME
        try:
            legacy.lstat()
        except FileNotFoundError:
            return path  # New installations should create the canonical name.
        except OSError:
            return legacy
        return legacy
    except OSError:
        return path
    return path


def _strings(value: object, *, nonempty: bool = False) -> bool:
    return isinstance(value, list) and (bool(value) or not nonempty) and all(
        isinstance(item, str) and bool(item.strip()) for item in value)


def _finite(document: object) -> bool:
    pending = [document]
    while pending:
        item = pending.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return False
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return True


def _valid_graph(graph: object, functions: dict, graphs: dict, flow_format: str) -> bool:
    if isinstance(graph, str):
        return flow_format != 'jsonflow' and bool(graph.strip())
    if flow_format == 'mermaid' or not isinstance(graph, dict) or not graph:
        return False
    for node, edges in graph.items():
        if node not in functions or not isinstance(edges, dict):
            return False
        targets = []
        for name in ('next', 'wait_for'):
            if name in edges:
                if not _strings(edges[name]):
                    return False
                targets.extend(edges[name])
        if 'branches' in edges:
            branches = edges['branches']
            if not isinstance(branches, dict) or not all(
                isinstance(key, str) and isinstance(value, str) for key, value in branches.items()
            ):
                return False
            targets.extend(branches.values())
        if 'error' in edges:
            targets.append(edges['error'])
        if any(not isinstance(target, str) or target not in graph for target in targets):
            return False
        if 'delegate_to' in edges and (not isinstance(edges['delegate_to'], str)
                                       or edges['delegate_to'] not in graphs):
            return False
    return True


def _valid_aisp(document: object) -> bool:
    """Necessary Host shape and declared bindings, not native skill certification."""
    if not isinstance(document, list) or len(document) != 2:
        return False
    if any(not isinstance(row, dict) or row.get('role') != role or not isinstance(row.get('content'), dict)
           for row, role in zip(document, ('system', 'user'), strict=True)):
        return False
    system, user = (row['content'] for row in document)
    required = ('protocol', 'axiom_0', 'id', 'name', 'version', 'flow_format')
    if any(not isinstance(system.get(key), str) or not system[key].strip() for key in required):
        return False
    if system['protocol'] != 'AISP V1.0.0' or system['axiom_0'] != 'Human_Sovereignty_and_Wellbeing' \
            or not isinstance(system.get('loading_mode', 'normal'), str) \
            or system.get('loading_mode', 'normal') not in {'normal', 'node', 'lite'} \
            or system['flow_format'] not in {'mermaid', 'jsonflow', 'hybrid'}:
        return False
    if not isinstance(user.get('instruction'), str) or not user['instruction'].strip():
        return False
    contract, functions, graphs = (user.get(key) for key in ('aisp_contract', 'functions', 'aisop'))
    if not isinstance(contract, dict) or contract.get('profile') != 'aisp.skill.v1' \
            or not isinstance(functions, dict) or not functions \
            or not isinstance(graphs, dict) or 'main' not in graphs:
        return False
    invocation = contract.get('invocation')
    if not isinstance(invocation, dict) or not isinstance(invocation.get('mode', 'auto_or_manual'), str) \
            or invocation.get('mode', 'auto_or_manual') not in {
        'manual_only', 'auto_or_manual', 'auto_preferred', 'internal_only'
    } or any(not _strings(invocation.get(key), nonempty=True) for key in ('when_to_use', 'when_not_to_use')):
        return False
    for function in functions.values():
        if not isinstance(function, dict):
            return False
        steps = [value for key, value in function.items() if re.fullmatch(r'step[1-9][0-9]*', key)]
        if not steps or not all(isinstance(value, str) and value.strip() for value in steps) \
                or not isinstance(function.get('execute_mode', 'inline'), str) \
                or function.get('execute_mode', 'inline') not in {'inline', 'agent'}:
            return False
    if any(not _valid_graph(graph, functions, graphs, system['flow_format']) for graph in graphs.values()):
        return False
    rules = contract.get('non_negotiable')
    if not isinstance(rules, list) or not rules:
        return False
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get('rule'), str) or not rule['rule'].strip():
            return False
        target = rule.get('enforced_by')
        if target == 'aisop.main':
            continue
        if target == 'tools':
            if not _strings(system.get('tools'), nonempty=True):
                return False
            continue
        match = re.fullmatch(r'([A-Za-z0-9_]+)\.(step[1-9][0-9]*):(sys\.[A-Za-z0-9_.]+)', str(target))
        if match is None:
            return False
        node, step, mechanism = match.groups()
        value = functions.get(node, {}).get(step, '')
        if not isinstance(value, str) or not (value == mechanism or value.startswith(mechanism + '(')
                                              or value.startswith(mechanism + ' ')):
            return False
    return True


def read_heartbeat_program(agent_dir: str | Path) -> tuple[Path, object] | None:
    """Read at most 1MiB+1; an unreadable/invalid selected file never falls back."""
    path = heartbeat_path(agent_dir)
    try:
        if not path.is_file():
            return None
        with path.open('rb') as handle:
            raw = handle.read(MAX_PROGRAM_BYTES + 1)
        if len(raw) > MAX_PROGRAM_BYTES:
            return None
        document = loads_strict(raw.decode('utf-8-sig'))
        if not _finite(document) or (path.name == HEARTBEAT_FILENAME and not _valid_aisp(document)):
            return None
        return path, document
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None


def load_heartbeat_program(agent_dir: str | Path) -> str:
    """Return the selected JSON with insertion order preserved, or no program."""
    loaded = read_heartbeat_program(agent_dir)
    if loaded is None:
        return ''
    try:
        return json.dumps(loaded[1], ensure_ascii=False, indent=2, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return ''
