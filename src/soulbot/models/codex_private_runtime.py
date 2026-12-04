"""Private runtime qualification at the Host boundary, never Engine permission."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import tomllib

class RuntimeRefused(ValueError):
    pass

def require(value,reason):
    if not value:
        raise RuntimeRefused(reason)

def _object(pairs):
    result={}
    for key,value in pairs:
        require(key not in result,'duplicate_profile_key')
        result[key]=value
    return result

def read_profile(env):
    try:
        return _read_profile(env)
    except RuntimeRefused:
        raise
    except (OSError,KeyError,TypeError,ValueError,AttributeError) as exc:
        raise RuntimeRefused('malformed_runtime_profile:'+type(exc).__name__) from exc

def _read_profile(env):
    name=env.get('SOULBOT_CODEX_RUNTIME_PROFILE')
    expected=env.get('SOULBOT_CODEX_RUNTIME_PROFILE_SHA256')
    if not name and not expected:
        return None
    require(isinstance(name,str) and isinstance(expected,str) and len(expected)==64,'profile_pin_missing')
    raw=Path(name).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==expected,'profile_changed')
    profile=json.loads(raw,object_pairs_hook=_object)
    require(profile['schema']=='codex_private_runtime.v1','profile_schema')
    require(env.get('CODEX_PRE_TOOL_USE_FAIL_CLOSED')=='1','strict_policy_required')
    require(Path(env.get('CODEX_PATH','')).resolve()==Path(profile['cli']['path']).resolve(),'cli_selection')
    require(Path(env.get('CODEX_HOME','')).resolve()==Path(profile['home']).resolve(),'home_selection')
    roles={r['role']:r for r in profile['files']}
    require(len(roles)==len(profile['files']) and {'config','definition','guard','observer','adapter','entry'}<=set(roles),'required_components')
    for row in [profile['cli'],profile['helper'],profile['node'],*profile['files']]:
        path=Path(row['path'])
        require(path.is_absolute(),'absolute_component')
        require(hashlib.sha256(path.read_bytes()).hexdigest()==row['sha256'],'component_changed')
    require(Path(roles['config']['path']).resolve()==(Path(profile['home'])/'config.toml').resolve(),'config_root')
    require(Path(roles['definition']['path']).resolve()==Path(profile['hook']['source_path']).resolve(),'definition_root')
    require(Path(profile['helper']['path']).parent.resolve()==Path(profile['cli']['path']).parent.resolve(),'helper_root')
    config=tomllib.loads(Path(roles['config']['path']).read_text(encoding='utf8'))
    require(config.get('features',{}).get('hooks') is True,'hooks_feature_required')
    return dict(profile=profile,sha256=expected)

def windows_process(pid):
    require(os.name=='nt','native_windows_profile_only')
    require(type(pid) is int and pid>0,'invalid_pid')
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x1000,False,pid)
    require(handle,'process_unavailable')
    class Basic(ctypes.Structure):
        _fields_=[('reserved',ctypes.c_void_p),('peb',ctypes.c_void_p),('reserved2',ctypes.c_void_p*2),
            ('pid',ctypes.c_size_t),('parent',ctypes.c_size_t)]
    native=ctypes.WinDLL('ntdll')
    native.NtQueryInformationProcess.argtypes=[wintypes.HANDLE,wintypes.ULONG,ctypes.c_void_p,wintypes.ULONG,ctypes.POINTER(wintypes.ULONG)]
    try:
        text=ctypes.create_unicode_buffer(32768)
        size=wintypes.DWORD(len(text))
        require(kernel.QueryFullProcessImageNameW(handle,0,text,ctypes.byref(size)),'process_image_unavailable')
        basic=Basic()
        used=wintypes.ULONG()
        require(native.NtQueryInformationProcess(handle,0,ctypes.byref(basic),ctypes.sizeof(basic),ctypes.byref(used))==0,'process_parent_unavailable')
        return Path(text.value).resolve(),int(basic.parent)
    finally:
        kernel.CloseHandle(handle)

def verify_receipt(receipt,pinned,*,session_id,acp_pid):
    try:
        return _verify_receipt(receipt,pinned,session_id=session_id,acp_pid=acp_pid)
    except RuntimeRefused:
        raise
    except (OSError,KeyError,TypeError,ValueError,AttributeError,IndexError) as exc:
        raise RuntimeRefused('malformed_runtime_receipt:'+type(exc).__name__) from exc

def _verify_receipt(receipt,pinned,*,session_id,acp_pid):
    require(pinned is not None,'runtime_not_enabled')
    profile=pinned['profile']
    require(receipt['schema']=='codex_private_runtime_receipt.v1','receipt_schema')
    require(receipt['profile_sha256']==pinned['sha256'] and receipt['session_id']==session_id,'receipt_binding')
    require(receipt['shell'] is False and receipt['strict_policy']=='1','direct_strict_launch')
    args=['--no-daemon','-c','features.hooks=true','-c','features.code_mode=true',
        '-c','features.multi_agent_v2.enabled=true','-c','features.multi_agent_v2.non_code_mode_only=false',
        '-c','features.multi_agent_v2.tool_namespace="collaboration"','app-server']
    require(receipt['args']==args,'launch_arguments')
    require(receipt['engine_capability_granted'] is False,'runtime_is_not_engine_permission')
    native_image,native_parent=windows_process(receipt['native_pid'])
    adapter_image,_=windows_process(receipt['adapter_pid'])
    require(native_parent==receipt['adapter_pid'],'native_parent_mismatch')
    require(native_image==Path(profile['cli']['path']).resolve(),'native_image_mismatch')
    require(adapter_image==Path(profile['node']['path']).resolve(),'adapter_image_mismatch')
    require(type(acp_pid) is int and acp_pid>0,'acp_owner_missing')
    cursor=receipt['adapter_pid']
    seen=set()
    for _ in range(5):
        if cursor==acp_pid:
            break
        require(cursor not in seen,'process_parent_cycle')
        seen.add(cursor)
        _,cursor=windows_process(cursor)
    require(cursor==acp_pid,'acp_owner_mismatch')
    require(receipt['cli_sha256']==profile['cli']['sha256'] and receipt['helper_sha256']==profile['helper']['sha256'],'receipt_component')
    entries=receipt['configuration']['data']
    require(entries and all(not e['errors'] for e in entries),'hook_configuration_errors')
    expected=profile['hook']
    rows=[h for e in entries for h in e['hooks'] if h.get('sourcePath')==expected['source_path'] and h.get('currentHash')==expected['current_hash']]
    require(len(rows)==1,'required_hook_missing_or_ambiguous')
    hook=rows[0]
    require(hook['eventName']=='preToolUse' and hook['handlerType']=='command' and hook['async'] is False,'sync_hook_required')
    require(hook['enabled'] is True and hook['trustStatus']=='trusted','trusted_hook_required')
    require(hook['command']==expected['command'] and hook['timeoutSec']==expected['timeout'],'hook_definition_mismatch')
    return dict(status='RUNTIME_QUALIFIED_ONLY',session_id=session_id,native_pid=receipt['native_pid'],
        adapter_pid=receipt['adapter_pid'],profile_sha256=pinned['sha256'],engine_capability_granted=False)

async def qualify(client):
    env={key:client._child_env_value(key,'') for key in ('SOULBOT_CODEX_RUNTIME_PROFILE',
        'SOULBOT_CODEX_RUNTIME_PROFILE_SHA256','CODEX_PATH','CODEX_HOME','CODEX_PRE_TOOL_USE_FAIL_CLOSED')}
    pinned=read_profile(env)
    if pinned is None:
        return None
    require(client.process is not None and client.process.returncode is None,'acp_transport_not_running')
    receipt=await client.read_private_runtime()
    return verify_receipt(receipt,pinned,session_id=client.session_id,acp_pid=client.process.pid)
