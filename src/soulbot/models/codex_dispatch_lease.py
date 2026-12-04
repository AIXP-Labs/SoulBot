"""Provider-local capability publication, separate from per-ticket admission."""
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path
from .codex_private_runtime import require
from .codex_start_ack import atomic_once, load

CONTRACT = dict(schema='codex_managed_dispatch.v1', ticket_reader='read_dispatch_bootstrap',
    confirmation='codex_child_start_ack.v1', child_execution='inline_no_subsub')
ROLES = {'start-ack','dispatch-admission','host-events','host-source','host-qualification','host-lease',
    'host-binding','host-callsite','binding','engine-core','acp-client','guard','observer','config','definition','adapter','entry'}

def scope_id(binding):
    return hashlib.sha256(json.dumps([str(Path(binding['cache_dir']).resolve()),binding['engine_session_id'],binding['trace_id']],
        separators=(',',':')).encode()).hexdigest()

def module_for(engine):
    sys.path.insert(0,str(Path(engine)/'python_tools'))
    core=importlib.import_module('lib.engine_core')
    require(Path(core.__file__).resolve()==Path(engine).resolve()/'python_tools/lib/engine_core.py','foreign_engine_module')
    return core

def owned_review(profile,roles):
    definition=load(Path(roles['definition']['path']).read_bytes())
    return dict(schema='codex_source_profile.v1',definition=definition,observer=roles['observer'],
        source_path=profile['hook']['source_path'],official_trusted_hash=profile['hook']['current_hash'],
        cli_path=profile['cli']['path'],cli=profile['cli'],observer_path=roles['observer']['path'],
        config_path=roles['config']['path'],config_sha256=roles['config']['sha256'],
        definition_sha256=roles['definition']['sha256'],guard_path=roles['guard']['path'],guard_sha256=roles['guard']['sha256'])

def publish(binding,pinned,qualification):
    profile=pinned['profile']
    if 'managed_dispatch' not in profile:
        return binding
    require(profile['managed_dispatch']==CONTRACT,'managed_contract_mismatch')
    roles={r['role']:r for r in profile['files']}
    require(len(roles)==len(profile['files']) and ROLES<=set(roles),'managed_components_missing')
    require(Path(roles['host-lease']['path']).resolve()==Path(__file__).resolve(),'foreign_lease_component')
    for row in profile['files']:
        require(hashlib.sha256(Path(row['path']).read_bytes()).hexdigest()==row['sha256'],'managed_component_changed')
    require(qualification.get('status')=='RUNTIME_QUALIFIED_ONLY' and qualification.get('engine_capability_granted') is False,
        'runtime_not_qualified')
    require(qualification.get('profile_sha256')==pinned['sha256'] and qualification.get('session_id')==binding['parent_session_id'],
        'runtime_binding_mismatch')
    require(all(type(qualification.get(k)) is int and qualification[k]>0 for k in ('native_pid','adapter_pid')),'runtime_owner_missing')
    policy=binding.get('engine_policy_ref')
    require(isinstance(policy,str) and re.fullmatch(r'[0-9a-f]{64}',policy),'trusted_parent_policy_missing')
    core=module_for(binding['engine_dir'])
    store=core.RunStore(binding['cache_dir'])
    index=store.read_index()
    require(index['run_state']=='RUNNING' and index['trace_id']==binding['trace_id'] and index['session_id']==binding['engine_session_id'],
        'lease_current_run_mismatch')
    directory=Path(profile['contexts_dir'])/'leases'
    directory.mkdir(parents=True,exist_ok=True)
    path=directory/(scope_id(binding)+'.json')
    value=dict(schema='codex_host_capability_lease.v1',**{k:binding[k] for k in
        ('parent_session_id','engine_session_id','agent_name','trace_id','engine_dir','cache_dir','engine_policy_ref','profile_sha256')},
        native_pid=qualification['native_pid'],adapter_pid=qualification['adapter_pid'])
    if path.exists():
        require(load(path.read_bytes())==value,'old_or_conflicting_runtime_lease')
        # A new root turn may not take over an unreturned Engine executor.
        for row in index['nodes'].values():
            dispatch=row.get('dispatch') or {}
            if dispatch.get('scope_root') and dispatch.get('state')=='CLAIMED':
                require(core.dispatch_lifecycle.returned(dispatch),'previous_child_still_active_or_unknown')
        previous=core.native_parent_policy(binding['cache_dir'],binding['parent_session_id'])
        require(previous is None or previous==policy,'native_parent_policy_changed')
    else:
        program=index.get('program') or {}
        fresh=not program.get('entry_path') and not program.get('name') and not index.get('completed') \
            and index.get('current',{}).get('name')=='Router.match'
        if not fresh:
            require(index.get('host',{}).get('host_tools',{}).get('agent') is False
                and (index.get('program') or {}).get('execution_loading_mode')!='node','cannot_adopt_existing_node_run')
            return binding
        atomic_once(path,value)
    require(store.read_index()==index,'run_changed_during_capability_check')
    tools=dict(index.get('host',{}).get('host_tools') or {})
    tools['agent']=True
    core.set_host_fields(binding['cache_dir'],host_tools=tools)
    return dict(binding,engine_capability_granted=True,capability_lease_path=str(path),
        capability_lease_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),native_source_review=owned_review(profile,roles))
