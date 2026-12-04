#!/usr/bin/env python3
"""Program-only clear via current Engine gate consistency, not an OS capability.

Engine cache/ledger files are Agent-writable. This verifies their decision and
scope consistency; it cannot authenticate against an attacker with arbitrary
filesystem access. The generic writer's legacy trusted-caller API is unchanged.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import runpy

PROMPT = '确定要清空所有占卜记录及已启用的情景记忆吗？此操作不可恢复。'
CONFIRM_NODE = 'ConfirmClearHistory'
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_PROOF_BYTES = 32 * 1024 * 1024


class AuthorizationError(ValueError):
    """Fixed, content-free gate rejection codes."""


def _require(value, code):
    if not value:
        raise AuthorizationError(code)


def _raw(path, root):
    path, root = Path(path), Path(root)
    _require(path.resolve().is_relative_to(root.resolve()), 'CLEAR_GATE_PATH_INVALID')
    for item in (path, *path.parents):
        _require(not item.is_symlink() and not getattr(item.lstat(), 'st_file_attributes', 0) & 0x400,
                 'CLEAR_GATE_PATH_ALIAS')
        if item == root:
            break
    stat = path.stat()
    _require(path.is_file() and stat.st_nlink == 1 and stat.st_size <= MAX_FILE_BYTES, 'CLEAR_GATE_FILE_INVALID')
    raw = path.read_bytes()
    _require(len(raw) <= MAX_FILE_BYTES, 'CLEAR_GATE_FILE_INVALID')
    return raw


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'CLEAR_GATE_DUPLICATE_KEY')
        result[key] = value
    return result


def _stamp(value):
    _require(isinstance(value, str), 'CLEAR_GATE_TIME_INVALID')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    _require(stamp.tzinfo is not None, 'CLEAR_GATE_TIME_INVALID')
    return stamp


def _decision(program_dir, cache_dir, session_id, trace_id, question_id, memory_enabled, agents_dir):
    for selected in (program_dir, cache_dir, agents_dir):
        path = Path(selected).absolute()
        for item in (path, *path.parents):
            _require(not item.is_symlink() and not getattr(item.lstat(), 'st_file_attributes', 0) & 0x400,
                     'CLEAR_GATE_PATH_ALIAS')
    program, cache, agents = (Path(path).resolve(strict=True) for path in (program_dir, cache_dir, agents_dir))
    _require(isinstance(session_id, str) and 0 < len(session_id) <= 256
             and isinstance(trace_id, str) and 0 < len(trace_id) <= 128
             and isinstance(question_id, str) and re.fullmatch(r'q[0-9]+-[a-f0-9]+', question_id)
             and type(memory_enabled) is bool, 'CLEAR_GATE_SCOPE_INVALID')
    _require(cache.parent.name == '.execution_cache' and re.fullmatch(r'[1-9][0-9]{0,8}', cache.name),
             'CLEAR_GATE_CACHE_INVALID')
    cache_root = cache.parent.parent
    agent = cache_root.parent
    _require(agents.is_dir() and cache_root.name == '.soulrun_cache' and agent.parent == agents
             and agent.name != 'aiap_store' and not agent.name.startswith('.')
             and program in (agent / 'aiap' / program.name, agents / 'aiap_store' / program.name),
             'CLEAR_GATE_WORKSPACE_MISMATCH')
    proof = []

    def read(name):
        path = cache / name
        raw = _raw(path, cache)
        _require(sum(len(value) for _, value in proof) + len(raw) <= MAX_PROOF_BYTES, 'CLEAR_GATE_PROOF_BUDGET')
        proof.append((path, raw))
        return json.loads(raw, object_pairs_hook=_unique)

    index, gate, lifecycle, evidence = (read(name) for name in
        ('_index.json', '_gate.' + question_id + '.json', '_host_lifecycle.json', '_evidence.json'))
    _require(all(isinstance(value, dict) for value in (index, gate, lifecycle)) and isinstance(evidence, list),
             'CLEAR_GATE_SHAPE_INVALID')
    _require(index.get('session_id') == lifecycle.get('session_id') == session_id
             and index.get('trace_id') == lifecycle.get('trace_id') == trace_id
             and lifecycle.get('engine_run') is True and index.get('run_state') == 'RUNNING',
             'CLEAR_GATE_SCOPE_MISMATCH')
    entry = index.get('program') or {}
    _require(isinstance(entry.get('entry_path'), str)
             and Path(entry['entry_path']).resolve() == program / 'main.aisop.json', 'CLEAR_GATE_PROGRAM_MISMATCH')
    current_gate = index.get('gate') or {}
    _require(current_gate.get('question_id') == gate.get('question_id') == question_id
             and current_gate.get('node') == gate.get('node') == CONFIRM_NODE
             and current_gate.get('state') == 'CLEAR' and gate.get('source') == 'sys_io_call'
             and gate.get('kind') == 'confirm' and gate.get('prompt_text') == gate.get('question') == PROMPT,
             'CLEAR_GATE_DECISION_MISMATCH')
    _require(type(gate.get('visit')) is int and gate['visit'] > 0, 'CLEAR_GATE_VISIT_INVALID')
    visit = gate['visit']
    key = CONFIRM_NODE if visit == 1 else f'{CONFIRM_NODE}@v{visit}'
    state = (index.get('nodes') or {}).get(key) or {}
    _require(type(state.get('visit')) is int and state['visit'] == visit, 'CLEAR_GATE_VISIT_MISMATCH')
    actor = gate.get('answered_by')
    _require(isinstance(actor, str) and (actor == 'host' or actor.startswith('host:')), 'CLEAR_GATE_NOT_HOST_ANSWERED')
    presented, delivered, answered = (_stamp(gate.get(key)) for key in ('presented_at', 'delivered_at', 'answered_at'))
    _require(presented <= delivered <= answered
             and current_gate.get('answered_at') == gate['answered_at']
             and current_gate.get('delivered_at') == gate['delivered_at'], 'CLEAR_GATE_NOT_DELIVERED_OR_ANSWERED')
    resolution = gate.get('resolution_kind')
    if resolution == 'chosen' and gate.get('chosen_intent') == 'approve':
        response, node, expected_state = 'approve', 'ApplyClearHistory', 'COMMITTED'
        _require(gate.get('consumed_by_commit') is True, 'CLEAR_GATE_CONFIRM_NOT_COMMITTED')
    elif resolution == 'cancel' and gate.get('chosen_intent') in (None, 'cancel'):
        response, node, expected_state = 'reject', 'RecordClearDecision', 'FAILED'
    else:
        raise AuthorizationError('CLEAR_GATE_RESPONSE_NOT_AUTHORIZED')
    current = index.get('current') or {}
    current_key = current.get('name') if current.get('visit') == 1 else f"{current.get('name')}@v{current.get('visit')}"
    _require(current.get('name') == node and type(current.get('visit')) is int
             and (index.get('nodes') or {}).get(current_key, {}).get('status') == 'ACTIVE'
             and state.get('status') == expected_state, 'CLEAR_GATE_EXECUTION_NODE_MISMATCH')
    matched = [row for row in evidence if isinstance(row, dict) and row.get('kind') == 'gate_answer'
               and row.get('question_id') == question_id and row.get('node') == CONFIRM_NODE
               and type(row.get('visit')) is int and row['visit'] == visit
               and row.get('answered_at') == gate['answered_at']]
    _require(len(matched) == 1, 'CLEAR_GATE_ANSWER_LEDGER_MISSING')
    event = matched[0]
    _require(event.get('trace_id') == trace_id and event.get('resolution_kind') == resolution
             and event.get('chosen_intent') == gate.get('chosen_intent') and event.get('answered_by') == actor
             and event.get('delivered_at') == gate['delivered_at'], 'CLEAR_GATE_ANSWER_LEDGER_MISMATCH')
    name = entry.get('name')
    _require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', name), 'CLEAR_GATE_PROGRAM_INVALID')
    suffix = '' if visit == 1 else f'.visit{visit}'
    source_name = f'{name}.{CONFIRM_NODE}{suffix}.json'
    source = read(source_name)
    _require(isinstance(source, dict) and source.get('node') == CONFIRM_NODE and source.get('kind') == 'business'
             and type(source.get('visit')) is int and source['visit'] == visit
             and hashlib.sha256(proof[-1][1]).hexdigest() == state.get('cache_sha256'), 'CLEAR_GATE_ACCEPTED_SOURCE_MISMATCH')
    records = [source, *(source.get('continuations') or [])]
    memory_values = []
    for record in records:
        machine = record.get('machine') or {}
        _require(machine.get('trace_id') == trace_id and (machine.get('dispatch') or {}).get('actor') != 'sub_agent',
                 'CLEAR_GATE_SOURCE_TRACE_MISMATCH')
        output = (record.get('payload') or {}).get('output')
        if isinstance(output, dict) and 'memory_enabled' in output:
            memory_values.append(output['memory_enabled'])
    _require(memory_values and all(type(value) is bool and value == memory_enabled for value in memory_values),
             'CLEAR_GATE_MEMORY_SCOPE_MISMATCH')
    binding = dict(program_dir=program.as_posix(), agents_dir=agents.as_posix(), session_id=session_id, trace_id=trace_id,
        question_id=question_id, node=CONFIRM_NODE, visit=visit, response=response, memory_enabled=memory_enabled,
        prompt_sha256=hashlib.sha256(PROMPT.encode()).hexdigest())
    digest_input = dict(binding, presented_at=gate['presented_at'], delivered_at=gate['delivered_at'],
                        answered_at=gate['answered_at'], answered_by=actor, chosen_intent=gate.get('chosen_intent'))
    digest = hashlib.sha256(json.dumps(digest_input, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    key = hashlib.sha256(json.dumps(['engine.clear.v1', program.as_posix(), session_id, trace_id, question_id, visit],
                                   ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    decision = dict(schema='yijing.clear_decision.v1', mode='engine_gate_consistency',
                    decision_key=key, binding_sha256=digest, **binding)
    return program, cache, decision, proof


def clear_from_engine(program_dir, cache_dir, *, agents_dir, session_id, trace_id, question_id, memory_enabled=True):
    try:
        program, cache, decision, proof = _decision(program_dir, cache_dir, session_id, trace_id, question_id, memory_enabled, agents_dir)
    except AuthorizationError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise AuthorizationError('CLEAR_GATE_PROOF_UNAVAILABLE') from exc
    writer = runpy.run_path(str(program / 'tool_dirs/save_record.py'), run_name='_yijing_gate_writer')
    _require(all(_raw(path, cache) == raw for path, raw in proof), 'CLEAR_GATE_CHANGED_BEFORE_WRITE')
    return writer['clear_history'](program, session_id=session_id, confirmed=False, memory_enabled=memory_enabled,
                                   confirmation_response=decision['response'], clear_decision=decision)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--program-dir', default=str(Path(__file__).resolve().parent.parent))
    for name in ('agents-dir', 'cache-dir', 'session-id', 'trace-id', 'question-id'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--memory-enabled', choices=('true', 'false'), default='true')
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        result = clear_from_engine(args.program_dir, args.cache_dir, agents_dir=args.agents_dir, session_id=args.session_id,
            trace_id=args.trace_id, question_id=args.question_id, memory_enabled=args.memory_enabled == 'true')
    except Exception as exc:
        code = str(exc) if isinstance(exc, AuthorizationError) else 'CLEAR_STORAGE_FAILED'
        print(json.dumps(dict(status='error', tool='clear_history.py', clear_status='not_performed', error_code=code), ensure_ascii=False))
        return 2 if isinstance(exc, AuthorizationError) else 3
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
