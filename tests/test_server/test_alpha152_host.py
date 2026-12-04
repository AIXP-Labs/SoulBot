"""Use real Engine modules: no replacement module supplying an invented constant."""
import json
from types import SimpleNamespace as NS

import pytest
from tests.test_server.test_supply_wait import supply_flow
from lib import engine_core as ec, stop_flow
from soulbot import engine_hooks as eh
from soulbot.supply_wait import SupplyWaiter


def make_gate(tmp_path, *, resolved=False):
    cache=tmp_path/'cache'
    (cache/'_public').mkdir(parents=True)
    index=dict(engine_version=ec.ENGINE_VERSION,session_id='s1',trace_id='t1',user_language='zh',run_state='RUNNING')
    (cache/'_index.json').write_text(json.dumps(index),encoding='utf-8')
    stop=dict(stop_id='stop-1',state='GATED',gate=dict(question_id='q1',state='ANSWERED' if resolved else 'WAITING',source='execution_doubt'))
    life=dict(session_id='s1',trace_id='t1',user_id='u1',stop=None if resolved else stop,stops=[stop] if resolved else [])
    if resolved:
        life['fault_reentry']=dict(question_id='q1',state='AUTHORIZED_ONE_ROUND')
    (cache/'_host_lifecycle.json').write_text(json.dumps(life),encoding='utf-8')
    ec.RunStore(cache).write_public('menu.q1.txt', 'actual menu')
    return cache


@pytest.mark.asyncio
@pytest.mark.parametrize('resolved',[False,True])
async def test_real_engine_failure_never_becomes_new_model_task(tmp_path,monkeypatch,resolved):
    cache=make_gate(tmp_path,resolved=resolved)
    import checkpoint_recovery
    monkeypatch.setattr(checkpoint_recovery,'find_cache_dir',lambda *a,**k:cache)
    monkeypatch.setattr(supply_flow,'host_answer',lambda *a,**k:(_ for _ in ()).throw(PermissionError('held')))
    monkeypatch.setattr(eh,'_last_user_text',lambda *a:'1')
    assert not hasattr(supply_flow,'QUESTION_SOURCES')
    ctx=NS(session=NS(id='s1'),run_config=NS(context={}),invocation_id='i1',agent=NS(model='fixture'))
    result=await eh.build_engine_question_callback(tmp_path,'Soul_Agent')(ctx)
    assert result and '普通新任务' in result.parts[0].text
    assert ('已经保存' if resolved else '仍暂停') in result.parts[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize('posted',[False,True])
async def test_background_notice_stamps_only_successfully_posted_menu(tmp_path,posted):
    cache=make_gate(tmp_path)
    async def active(key):return None
    async def post(**kw):return NS(id='event-1') if posted else None
    runtime=NS(session_key=lambda *a:'key',get_runner=lambda *a:NS(post_host_message=post))
    waiter=SupplyWaiter(runtime,NS(get_active_run=active))
    await waiter._post_outcome_text('Soul_Agent',cache,stop_flow.read_lifecycle(cache),{'public_text':'actual menu'})
    gate=stop_flow.read_lifecycle(cache)['stop']['gate']
    assert bool(gate.get('delivered_at')) is posted
    if posted:
        assert gate['delivery_evidence']['event_id']=='event-1'


@pytest.mark.parametrize('text,session,trace',[('wrong menu','s1','t1'),('actual menu','wrong','t1'),('actual menu','s1','wrong')])
def test_wrong_background_menu_identity_does_not_stamp(tmp_path,text,session,trace):
    cache=make_gate(tmp_path)
    eh.mark_background_menu_delivered(cache,text,NS(id='event-1'),session_id=session,trace_id=trace)
    assert not stop_flow.read_lifecycle(cache)['stop']['gate'].get('delivered_at')


@pytest.mark.asyncio
@pytest.mark.parametrize('posted,ref_ok',[(False,True),(True,False),(True,True)])
async def test_startup_delivery_binds_actual_event_and_current_menu(tmp_path,monkeypatch,posted,ref_ok):
    cache=make_gate(tmp_path)
    async def post(**kw):return NS(id='startup-event') if posted else None
    ref=eh._current_menu_refs(cache, 'q1')[0] if ref_ok else f'\u27e6engine:{cache.name}/menu.old-question.txt\u27e7'
    item=dict(cache_dir=str(cache),cache=cache.name,agent_name='Soul_Agent',user_id='u1',
              session_id='s1',ref=ref,stop_id='stop-1',question_id='q1')
    runtime=NS(startup_scan={'to_post':[item]},get_runner=lambda *a:NS(post_host_message=post))
    monkeypatch.setattr(eh,'_own_scan_item',lambda *a:True)
    await eh.build_startup_question_poster(runtime)()
    gate=stop_flow.read_lifecycle(cache)['stop']['gate']
    assert bool(gate.get('delivered_at')) is (posted and ref_ok)
    if posted and ref_ok:
        assert gate['delivery_evidence']==dict(basis='host_posted_event',event_id='startup-event',
                                             session_id='s1',trace_id='t1',question_id='q1')


def test_missing_menu_snapshot_never_stamps_or_raises(tmp_path):
    cache = make_gate(tmp_path)
    store = ec.RunStore(cache)
    from lib import menu_history
    (store.public_dir/menu_history.version_name(store, 'menu.q1.txt')).unlink()
    assert eh.mark_background_menu_delivered(cache, 'actual menu', NS(id='event-1'), session_id='s1', trace_id='t1') is None
    assert not stop_flow.read_lifecycle(cache)['stop']['gate'].get('delivered_at')
