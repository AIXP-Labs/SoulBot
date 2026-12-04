"""Provider-local native source checks. Engine policy remains in the Engine."""
import copy
import hashlib
import json
import os
import re
from pathlib import Path

PREFIX='SOULBOT_DISPATCH_ORIGIN_V1:'

class SourceRefused(ValueError):
    pass

def require(condition,reason):
    if not condition:
        raise SourceRefused(reason)

def one(values,reason):
    require(len(values)==1,reason)
    return values[0]

def verify(*args,**kwargs):
    try:
        return _verify(*args,**kwargs)
    except SourceRefused:
        raise
    except (KeyError,TypeError,ValueError,AttributeError,IndexError) as exc:
        raise SourceRefused('malformed_native_source:'+type(exc).__name__) from exc

def _verify(origin,configuration,review,parent,child,expected_text=None,*,allow_child_tools=False,
            call_id=None,child_turn_id=None,message_item_id=None):
    require(origin.get('source')=='codex_app_server_thread_read_and_items' and origin.get('readOnly') is True,'origin_source')
    require(parent!=child and origin.get('parentSessionId')==parent and origin.get('childSessionId')==child,'current_binding')
    require(origin.get('rawNotificationsTruncated') is False,'notification_complete')
    for field in ('parentItems','childItems'):
        require('nextCursor' in origin[field] and origin[field]['nextCursor'] is None,'pagination_complete')
    thread=origin['thread']
    spawn=thread.get('source',{}).get('subAgent',{}).get('thread_spawn',{})
    require(thread.get('id')==child and thread.get('parentThreadId')==parent,'native_child_parent')
    require(thread.get('cliVersion')=='0.164.0','native_child_cli')
    require(spawn.get('parent_thread_id')==parent and spawn.get('depth')==1,'native_child_depth')
    require(isinstance(spawn.get('agent_path'),str) and spawn['agent_path'].startswith('/root/'),'native_child_path')
    rows=[row for data in configuration['data'] for row in data['hooks']]
    config=one(rows,'single_hook_configuration')
    definition=review['definition']['hooks']['PreToolUse'][0]['hooks'][0]
    require(all(not data['errors'] for data in configuration['data']),'configuration_error')
    require(config.get('enabled') is True and config.get('trustStatus')=='trusted','reviewed_hook')
    require(config.get('eventName')=='preToolUse' and config.get('handlerType')=='command','hook_kind')
    require(config.get('async') is False,'sync_hook_configuration')
    require(config.get('command')==definition['command'] and config.get('timeoutSec')==definition['timeout'],'hook_command')
    require(config.get('sourcePath')==review['source_path'],'hook_source')
    require(config.get('currentHash')==review['official_trusted_hash'],'hook_definition_hash')
    events=origin['rawNotifications']
    selected_parent_turn=None
    if child_turn_id is not None:
        child_started=one([e for e in events if e['method']=='turn/started'
            and e['params'].get('threadId')==child and e['params']['turn'].get('id')==child_turn_id], 'current_child_turn_started')
        selected_parent_turn=child_started['params']['turn'].get('rootTurnId')
        require(isinstance(selected_parent_turn,str) and selected_parent_turn,'child_root_turn_missing')
    starts=[e for e in events if e['method']=='item/completed' and e['params'].get('threadId')==parent
        and e['params'].get('item',{}).get('type')=='subAgentActivity' and e['params']['item'].get('kind') in {'started','interacted'}
        and e['params']['item'].get('agentThreadId')==child
        and (call_id is None or e['params']['item'].get('id')==call_id)
        and (selected_parent_turn is None or e['params'].get('turnId')==selected_parent_turn)]
    start=one(starts,'single_actual_native_dispatch')
    p=start['params']
    activity=p['item']
    call=activity['id']
    turn=p['turnId']
    dispatch_kind='spawn' if activity['kind']=='started' else 'followup'
    if child_turn_id is None:
        child_started=one([e for e in events if e['method']=='turn/started' and e['params'].get('threadId')==child
            and e['params']['turn'].get('rootTurnId')==turn], 'current_child_turn_started')
        child_turn_id=child_started['params']['turn']['id']
    require(activity.get('agentThreadId')==child and activity.get('agentPath')==spawn['agent_path'],'native_spawn_binding')
    require(re.fullmatch(r'exec-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',call) is not None,'native_code_mode_call_id')
    hooks=[]
    for event in events:
        if event['method']!='hook/completed':
            continue
        params=event['params']
        run=params['run']
        for entry in run.get('entries',[]):
            text=entry.get('text','')
            if entry.get('kind')=='warning' and text.startswith(PREFIX):
                observed=json.loads(text[len(PREFIX):])
                tool='collaborationspawn_agent' if dispatch_kind=='spawn' else 'collaborationfollowup_task'
                if observed.get('tool_name')==tool and observed.get('tool_use_id')==call:
                    hooks.append((event,observed))
    hook,observed=one(hooks,'single_actual_spawn_hook')
    hp=hook['params']
    run=hp['run']
    require(hp.get('threadId')==parent and hp.get('turnId')==turn,'hook_parent_turn')
    require(run.get('eventName')=='preToolUse' and run.get('status')=='completed' and run.get('executionMode')=='sync','hook_success')
    require(run.get('sourcePath')==config['sourcePath'] and run.get('source')=='user','hook_actual_source')
    require(run.get('id')=='pre-tool-use:0:'+config['sourcePath']+':'+call,'hook_run_call')
    require(observed.get('observer_version')==2 and observed.get('observer_sha256')==review['observer']['sha256'],'observer_identity')
    require(observed.get('capture_status')=='COMPLETE','capture_complete')
    require(observed.get('session_id')==parent and observed.get('turn_id')==turn and observed.get('tool_use_id')==call,'observed_binding')
    require(observed.get('hook_event_name')=='PreToolUse','observed_hook_event')
    raw=observed['raw_event']
    for field in ('session_id','turn_id','hook_event_name','tool_name','tool_use_id','tool_input'):
        require(raw.get(field)==observed.get(field),'raw_observation_consistency:'+field)
    input_=observed['tool_input']
    body=input_.get('message')
    require(isinstance(body,str),'isolated_plain_input')
    if dispatch_kind=='spawn':
        require(input_.get('fork_turns')=='none' and set(input_)<={'message','task_name','fork_turns'},'isolated_plain_input')
        require(spawn['agent_path']=='/root/'+input_.get('task_name',''),'task_name_binding')
    else:
        require(set(input_)=={'message','target'} and input_.get('target') in {child,spawn['agent_path']},'original_child_target')
    began=one([e for e in events if e['method']=='hook/started' and e['params']['run'].get('id')==run['id']],'hook_started')
    require(began['params'].get('threadId')==parent and began['params'].get('turnId')==turn,'hook_started_binding')
    require(began['params']['run'].get('sourcePath')==config['sourcePath'] and began['params']['run'].get('status')=='running','hook_start_source')
    require(began.get('emittedAtMs',0)<=hook.get('emittedAtMs',-1)<=start.get('emittedAtMs',-2),'native_event_order')
    root=one([e['params']['thread'] for e in events if e['method']=='thread/started' and e['params']['thread']['id']==parent],'native_parent_start')
    require(root.get('cliVersion')=='0.164.0','native_parent_cli')
    raw_items=[e for e in events if e['method']=='rawResponseItem/completed']
    require(not any(e['params'].get('threadId')==parent and e['params'].get('turnId')==turn
        and e['params']['item'].get('type')=='function_call'
        and e['params']['item'].get('name') in {'spawn_agent','followup_task','collaboration.spawn_agent','collaboration.followup_task'}
        for e in raw_items),'no_direct_spawn_substitution')
    require(any(e['params'].get('threadId')==parent and e['params'].get('turnId')==turn
        and e['params']['item'].get('type')=='custom_tool_call' and e['params']['item'].get('name')=='exec'
        and isinstance(e['params']['item'].get('input'),str) for e in raw_items),'actual_code_mode_carrier')
    inbox=[e for e in raw_items if e['params'].get('threadId')==child
        and e['params'].get('turnId')==child_turn_id
        and e['params']['item'].get('type')=='agent_message']
    incoming=one(inbox,'single_native_child_message')
    item=incoming['params']['item']
    require(message_item_id is None or item.get('id')==message_item_id,'current_message_item')
    require(item.get('author')=='/root' and item.get('recipient')==spawn['agent_path'],'native_message_addresses')
    contents=item.get('content',[])
    require(len(contents)==1 and contents[0].get('type')=='input_text' and isinstance(contents[0].get('text'),str),'all_plaintext_no_mixed_encryption')
    envelope='Message Type: NEW_TASK\nTask name: '+spawn['agent_path']+'\nSender: /root\nPayload:\n'+body
    require(contents[0]['text'].encode('utf-8')==envelope.encode('utf-8'),'exact_received_utf8_envelope')
    require(expected_text is None or body.encode('utf-8')==expected_text.encode('utf-8'),'controlled_task_exact')
    require(allow_child_tools or not any(e['params'].get('threadId')==child and e['params']['item'].get('type') in ('function_call','custom_tool_call')
        for e in raw_items),'source_probe_child_used_no_tools')
    return dict(qualification='PASS',authority='source_observation_only_not_Engine_authorization',
        parent_session_id=parent,parent_turn_id=turn,child_session_id=child,agent_path=spawn['agent_path'],
        child_turn_id=child_turn_id,dispatch_kind=dispatch_kind,
        native_tool_call_id=call,hook_run_id=run['id'],hook_source=config['sourcePath'],
        observer_sha256=observed['observer_sha256'],native_message_item_id=item['id'],
        message_utf8_bytes=len(body.encode('utf-8')),message_sha256=hashlib.sha256(body.encode('utf-8')).hexdigest(),
        envelope_utf8_bytes=len(envelope.encode('utf-8')),envelope_sha256=hashlib.sha256(envelope.encode('utf-8')).hexdigest(),
        bootstrap_verified=False,engine_attached=False)

def source_profile():
    """An opt-in pinned host profile, not a model-provided path or capability claim."""
    path=os.environ.get('SOULBOT_CODEX_SOURCE_PROFILE')
    expected=os.environ.get('SOULBOT_CODEX_SOURCE_PROFILE_SHA256')
    if not path and not expected:
        return None
    require(isinstance(path,str) and re.fullmatch(r'[0-9a-f]{64}',expected or '') is not None,'profile_pin')
    raw=Path(path).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==expected,'profile_changed')
    profile=json.loads(raw)
    require(profile['schema']=='codex_source_profile.v1','profile_schema')
    for file,sha in ((profile['cli_path'],profile['cli']['sha256']),
        (profile['observer_path'],profile['observer']['sha256']),
        (profile['config_path'],profile['config_sha256']),
        (profile['source_path'],profile['definition_sha256'])):
        require(hashlib.sha256(Path(file).read_bytes()).hexdigest()==sha,'profile_component_changed')
    if profile.get('guard_path'):
        require(hashlib.sha256(Path(profile['guard_path']).read_bytes()).hexdigest()==profile['guard_sha256'],'admission_guard_changed')
    require(Path(os.environ.get('CODEX_PATH','')).resolve()==Path(profile['cli_path']).resolve(),'profile_cli_selection')
    return profile

class NativeSourceReceiver:
    def __init__(self,profile,parent,sink):
        self.profile=copy.deepcopy(profile)
        self.parent=parent
        self.sink=sink
        self.bindings={}

    def note(self,params):
        require(isinstance(params,dict) and params.get('sessionId')==self.parent,'transport_parent')
        require(params.get('source')=='codex_app_server_native_origin.v1','transport_source')
        child=params['childSessionId']
        receipt=verify(params['origin'],params['configuration'],self.profile,self.parent,child,allow_child_tools=True,
            call_id=params.get('nativeToolCallId'),child_turn_id=params.get('childTurnId'),message_item_id=params.get('nativeMessageItemId'))
        key=(self.parent,child,receipt['native_tool_call_id'])
        prior=self.bindings.get(key)
        require(prior is None or all(prior.get(k)==receipt.get(k) for k in
            ('message_sha256','parent_turn_id','child_turn_id','native_message_item_id','dispatch_kind')),'changed_dispatch_body')
        if params['phase']=='received':
            if prior:
                return dict(status='SOURCE_ALREADY_BOUND',receipt=prior)
            result=self.sink('received',receipt,None)
            if result.get('status')=='START_BOUND':
                self.bindings[key]=receipt
            return result
        require(params['phase']=='terminal' and prior is not None,'terminal_without_source')
        turns=[e['params'] for e in params['origin']['rawNotifications'] if e['method']=='turn/completed'
            and e['params'].get('threadId')==child and e['params']['turn'].get('rootTurnId')==receipt['parent_turn_id']
            and e['params']['turn'].get('id')==receipt['child_turn_id']]
        terminal=one(turns,'single_native_child_terminal')
        turn=terminal['turn']
        status=turn.get('status')
        require(status in {'completed','failed'},'native_child_not_terminal')
        require((status=='completed' and turn.get('error') is None)
            or (status=='failed' and isinstance(turn.get('error'),dict)),'native_terminal_error_consistency')
        return self.sink('terminal',receipt,terminal)
