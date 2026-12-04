from soulbot.server.routes.engine_view import _blocks

def test_hashed_resume_plan_keeps_identity_and_visit(tmp_path):
    tmp_path=tmp_path/'soulrun_aiap/.execution_cache/1'
    public=tmp_path/'_public'
    public.mkdir(parents=True)
    text='·····\n\n▶ NEXT-NODE PLAN — [1/3] Start\nnode=Start\n\n·····\n'
    (public/('plan.03.Start.v1.'+'a'*64+'.txt')).write_bytes(text.encode())
    block=_blocks(tmp_path,[dict(name='Start')],with_text=True)[0]
    assert block['node']=='Start' and block['visit']==1 and block['text']==text

def test_assertion_in_sub_plan_is_not_another_header_identity(tmp_path):
    tmp_path=tmp_path/'soulrun_aiap/.execution_cache/1'
    public=tmp_path/'_public'
    public.mkdir(parents=True)
    text='·····\n\n▹ SUB PLAN — [2.1] Mod/research.ModeGate · visit 1 · [ASSERT] Start executed\n\n·····\n'
    (public/'plan.03.sub.research.ModeGate.v1.txt').write_bytes(text.encode())
    catalog=[dict(name='Start'),dict(name='Mod/research.ModeGate'),dict(name='Other/research.ModeGate')]
    block=_blocks(tmp_path,catalog,with_text=True)[0]
    assert block['node']=='Mod/research.ModeGate' and block['text']==text
