"""Private transport acknowledgement of an existing Engine start proof.

This is not capability discovery, a dispatcher, or an OS isolation boundary.
"""
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'

class AckRefused(ValueError):
    pass

def require(value, reason):
    if not value:
        raise AckRefused(reason)

def object_pairs(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, 'duplicate_json_key')
        value[key] = item
    return value

def load(raw):
    value = json.loads(raw, object_pairs_hook=object_pairs)
    require(isinstance(value, dict), 'object_required')
    return value

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def profile_for(binding):
    path = Path(binding['runtime_profile_path'])
    require(path.is_absolute(), 'absolute_profile_required')
    raw = path.read_bytes()
    require(digest(raw) == binding['profile_sha256'], 'profile_changed')
    profile = load(raw)
    require(profile.get('schema') == 'codex_private_runtime.v1', 'profile_schema')
    rows = profile['files']
    roles = {r['role']: r for r in rows}
    require(len(roles) == len(rows), 'duplicate_component_role')
    require(Path(roles['start-ack']['path']).resolve() == Path(__file__).resolve(), 'foreign_ack_component')
    for row in rows:
        require(digest(Path(row['path']).read_bytes()) == row['sha256'], 'component_changed:' + row['role'])
    require(Path(profile['engine_dir']).resolve() == Path(binding['engine_dir']).resolve(), 'engine_root_mismatch')
    require(Path(profile['contexts_dir']).is_absolute(), 'absolute_contexts_required')
    return profile

def paths_for(context, profile, child, turn):
    require(isinstance(child, str) and re.fullmatch(UUID, child), 'bad_child')
    require(isinstance(turn, str) and re.fullmatch(UUID, turn), 'bad_child_turn')
    directory = Path(profile['contexts_dir'])
    return directory / f'{child}.{turn}.json', directory / f'{child}.{turn}.started.json'

def admission_path(context, profile, call):
    require(isinstance(call, str) and re.fullmatch('exec-' + UUID, call), 'bad_call')
    scope = digest(json.dumps([str(Path(context['cache_dir']).resolve()), context['engine_session_id'], context['trace_id']], separators=(',', ':')).encode())
    return Path(profile['contexts_dir']) / 'admissions' / scope / ('call.' + call + '.json')

def current_machine(core, context):
    engine = Path(context['engine_dir']).resolve()
    require(Path(core.__file__).resolve() == engine / 'python_tools/lib/engine_core.py', 'foreign_engine_module')
    cache = Path(context['cache_dir']).resolve()
    require(cache.parent == engine / '.execution_cache', 'wrong_cache_root')
    store = core.RunStore(cache)
    index = store.read_index()
    require(index.get('session_id') == context['engine_session_id'] and index.get('trace_id') == context['trace_id'], 'wrong_current_run')
    require(index['run_state'] == 'RUNNING', 'run_not_running')
    require(index.get('host', {}).get('host_tools', {}).get('agent') is True, 'capability_not_qualified')
    require((index.get('program') or {}).get('execution_loading_mode') == 'node', 'not_node_execution')
    current = index['current']
    entry = core._catalog_entry(index, current['name'])
    require(entry is not None, 'current_occurrence_missing')
    _, dispatch = core._self_dispatch(index, entry, current['visit'])
    require(dispatch and dispatch.get('scope_root') and dispatch['state'] in {'ISSUED', 'CLAIMED'}, 'no_active_scope')
    return store, index, dispatch

def same_context(left, right):
    keys = ('binding_id', 'profile_sha256', 'runtime_profile_path', 'engine_dir', 'cache_dir',
        'engine_session_id', 'trace_id', 'parent_session_id', 'engine_policy_ref')
    require(all(left.get(k) == right.get(k) for k in keys), 'context_binding_mismatch')
    require(right.get('active') is True and right.get('actor_role') == 'child'
        and right.get('engine_capability_granted') is True, 'child_not_active')
    require(right.get('native_parent_id') == left['parent_session_id'], 'subsub_forbidden')

def atomic_once(path, value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    if path.exists():
        require(path.read_bytes() == raw, 'conflicting_start_ack')
        return
    temp = path.with_name(path.name + '.' + str(uuid.uuid4()) + '.tmp')
    try:
        with temp.open('xb') as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            require(path.read_bytes() == raw, 'conflicting_start_ack')
    finally:
        if temp.exists():
            require(temp.parent.resolve() == path.parent.resolve(), 'temporary_path_mismatch')
            temp.unlink()

def issue(core, binding, receipt, result):
    require(binding.get('engine_capability_granted') is True, 'capability_not_qualified')
    require(result.get('status') == 'START_BOUND', 'engine_start_not_accepted')
    profile = profile_for(binding)
    child = receipt['child_session_id']
    turn = receipt['child_turn_id']
    call = receipt['native_tool_call_id']
    context_path, ack_path = paths_for(binding, profile, child, turn)
    context = load(context_path.read_bytes())
    same_context(binding, context)
    require(context.get('native_session_id') == child and context.get('native_turn_id') == turn, 'child_turn_mismatch')
    require(context.get('native_dispatch_call_id') == call and context.get('native_root_turn_id') == receipt['parent_turn_id'], 'dispatch_call_mismatch')
    require(receipt['parent_session_id'] == binding['parent_session_id'], 'parent_mismatch')
    admitted = load(admission_path(binding, profile, call).read_bytes())
    store, index, dispatch = current_machine(core, binding)
    ticket = dispatch['ticket']
    sha = dispatch['bootstrap_sha256']
    require(ticket == result.get('ticket') and sha == receipt['message_sha256'], 'current_ticket_mismatch')
    expected = dict(status='ADMITTED', ticket=ticket, native_tool_call_id=call,
        parent_session_id=binding['parent_session_id'], parent_turn_id=receipt['parent_turn_id'],
        binding_id=binding['binding_id'], trace_id=binding['trace_id'], bootstrap_sha256=sha)
    require(all(admitted.get(k) == v for k, v in expected.items()), 'admission_receipt_mismatch')
    proof = store.cache_dir / f'_dispatch_start.{ticket}.json'
    raw = proof.read_bytes()
    value = load(raw)
    require(all(value.get(k) == v for k, v in dict(ticket=ticket, trace_id=index['trace_id'],
        bootstrap_sha256=sha, session_id=binding['parent_session_id'], tool_call_id=call,
        source='host_synchronous_agent_event').items()), 'engine_start_proof_mismatch')
    policy = binding.get('engine_policy_ref')
    require(isinstance(policy, str) and re.fullmatch(r'[0-9a-f]{64}', policy) and value.get('policy_ref') == policy, 'parent_policy_mismatch')
    ack = dict(schema='codex_child_start_ack.v1', **{k: binding[k] for k in ('binding_id', 'profile_sha256',
        'engine_session_id', 'trace_id', 'cache_dir', 'engine_dir', 'parent_session_id', 'engine_policy_ref')},
        child_session_id=child, child_turn_id=turn, parent_turn_id=receipt['parent_turn_id'], native_tool_call_id=call,
        ticket=ticket, bootstrap_sha256=sha, start_proof_sha256=digest(raw), admission_sha256=digest(admission_path(binding, profile, call).read_bytes()))
    require(store.read_index() == index, 'run_changed_during_ack')
    atomic_once(ack_path, ack)
    return dict(status='CHILD_START_ACKNOWLEDGED', ticket=ticket, child_session_id=child, child_turn_id=turn)

def authorize_child(core, initial, *, timeout=3.0):
    profile = profile_for(initial)
    context_path, ack_path = paths_for(initial, profile, initial['native_session_id'], initial['native_turn_id'])
    deadline = time.monotonic() + timeout
    while True:
        context = load(context_path.read_bytes())
        same_context(initial, context)
        if ack_path.exists():
            break
        require(time.monotonic() < deadline, 'child_start_ack_missing')
        time.sleep(min(0.02, max(0, deadline - time.monotonic())))
    ack = load(ack_path.read_bytes())
    require(ack.get('schema') == 'codex_child_start_ack.v1', 'ack_schema')
    expected = {k: context[k] for k in ('binding_id', 'profile_sha256', 'engine_session_id', 'trace_id',
        'cache_dir', 'engine_dir', 'parent_session_id', 'engine_policy_ref')}
    expected.update(child_session_id=context['native_session_id'], child_turn_id=context['native_turn_id'],
        native_tool_call_id=context.get('native_dispatch_call_id'), parent_turn_id=context.get('native_root_turn_id'))
    require(all(ack.get(k) == v for k, v in expected.items()), 'ack_identity_mismatch')
    store, index, dispatch = current_machine(core, context)
    require(dispatch['ticket'] == ack['ticket'] and dispatch['bootstrap_sha256'] == ack['bootstrap_sha256'], 'ack_ticket_not_current')
    proof = store.cache_dir / f"_dispatch_start.{ack['ticket']}.json"
    require(digest(proof.read_bytes()) == ack['start_proof_sha256'], 'engine_proof_changed')
    require(digest(admission_path(context, profile, ack['native_tool_call_id']).read_bytes()) == ack['admission_sha256'], 'admission_changed')
    profile_for(context)
    require(store.read_index() == index, 'run_changed_during_authorization')
    return dict(status='CURRENT_CHILD_TOOL_ALLOWED', engine_dispatch=True, ticket=ack['ticket'], native_tool_call_id=ack['native_tool_call_id'])
