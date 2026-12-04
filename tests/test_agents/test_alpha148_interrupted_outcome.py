import json
from datetime import datetime,timezone
import pytest
from soulbot import engine_hooks as hooks

@pytest.mark.parametrize('status,expected',[('waiting_user','WAITING_USER'),('failed','FAIL'),('abandoned','FAIL')])
def test_transport_read_uses_fresh_machine_state_without_writing(tmp_path,monkeypatch,status,expected):
    index=dict(status=status,engine_version='7.0.0-alpha.148',trace_id='t',updated_at='2026-10-07T17:00:00Z')
    path=tmp_path/'1'
    path.mkdir()
    file=path/'_index.json'
    file.write_text(json.dumps(index))
    before=file.read_bytes()
    monkeypatch.setattr(hooks,'engine_dir_for',lambda name:tmp_path)
    monkeypatch.setattr(hooks,'_latest_cache_for_session',lambda root,session:(path,index))
    since=datetime(2026,10,7,16,tzinfo=timezone.utc).timestamp()
    observed=hooks.interrupted_engine_outcome('a','s',since)
    assert observed['functional_status']==expected and observed['provenance_owner']=='execute_engine_recovery_checkpoint'
    assert file.read_bytes()==before
    assert hooks.interrupted_engine_outcome('a','s',since+7200) is None

def test_current_execution_doubt_projects_wait_not_success(tmp_path):
    (tmp_path/'_index.json').write_text(json.dumps(dict(status='in_progress',engine_version='7.0.0-alpha.148')))
    (tmp_path/'_host_lifecycle.json').write_text(json.dumps(dict(stop=dict(state='GATED',gate=dict(source='execution_doubt')))))
    assert hooks._engine_functional_outcome(tmp_path)['functional_status']=='WAITING_USER'
