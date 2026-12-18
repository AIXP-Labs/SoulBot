"""A failed machine-gate answer is visible, never passed as an ordinary task."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock
import pytest
from soulbot import engine_hooks as eh

@pytest.mark.asyncio
@pytest.mark.parametrize('state,matching',[('WAITING',True),('ANSWERED',True),('WAITING',False)])
async def test_answer_persistence_failure_notice_is_bound(tmp_path,monkeypatch,state,matching):
    cache=tmp_path/'cache'
    cache.mkdir()
    (cache/'_index.json').write_text(json.dumps(dict(session_id='s1',trace_id='t1',user_language='zh')))
    life=dict(session_id='s1' if matching else 'wrong',trace_id='t1',stop=dict(state='GATED',gate=dict(state=state,source='execution_doubt',delivered_at='already delivered')))
    failed=Mock(side_effect=PermissionError('controlled write failure'))
    modules={'checkpoint_recovery':NS(find_cache_dir=lambda *a,**k:cache),
        'lib.supply_flow':NS(host_answer=failed,MACHINE_TURN_TYPES=set()),
        'lib.stop_state':NS(QUESTION_SOURCES={'execution_doubt'}),
        'lib.stop_flow':NS(read_lifecycle=lambda *a:life)}
    original=eh.importlib.import_module
    monkeypatch.setattr(eh.importlib,'import_module',lambda name:modules[name] if name in modules else original(name))
    monkeypatch.setattr(eh,'_last_user_text',lambda *a:'1')
    callback=eh.build_engine_question_callback(tmp_path,'Soul_Agent')
    ctx=NS(session=NS(id='s1',user_id='u1'),run_config=NS(context={}),invocation_id='i1',agent=NS(model='fixture'),human_turn=True)
    before=(cache/'_index.json').read_bytes()
    result=await callback(ctx)
    failed.assert_called_once()
    if matching:
        assert result and '仍暂停' in result.parts[0].text and '普通新任务' in result.parts[0].text
    else:
        assert result is None
    assert (cache/'_index.json').read_bytes()==before
