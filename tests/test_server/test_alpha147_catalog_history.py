from soulbot.server.routes.engine_view import _catalog_view,_classify,_all_catalog


def test_completed_history_remains_visible_after_replan():
    old=dict(name='Mod/review.Fix',kind='sub',ordinal=2,parent='Mod',depth=1)
    i=dict(catalog=[dict(name='Mod/review.Next',kind='sub',ordinal=2)],catalog_history={old['name']:old},nodes={old['name']:dict(status='COMMITTED')})
    rows=_catalog_view(i)
    assert next(r for r in rows if r['name']==old['name'])['status']=='COMMITTED'
    assert _classify('node.01.sub.review.Fix.v1.txt',_all_catalog(i))['node']==old['name']


def test_a_reused_ordinal_does_not_change_an_old_block_identity():
    catalog=[dict(name='Wrong'),dict(name='Mod/review.Fix'),dict(name='Mod/review.Next')]
    assert _classify('node.03.sub.review.Fix.v1.txt',catalog)['node']=='Mod/review.Fix'


def test_ambiguous_local_names_use_the_unchanged_block_header(tmp_path):
    from soulbot.server.routes.engine_view import _blocks
    tmp_path=tmp_path/'soulrun_aiap/.execution_cache/1'
    names=['One/review.Fix','Two/review.Fix']
    catalog=[dict(name=n) for n in names]
    public=tmp_path/'_public'
    public.mkdir(parents=True)
    text='·····\n\n─── [3.2] One/review.Fix ───\n\nOriginal body.\n\n·····\n'
    path=public/'node.02.sub.review.Fix.v1.txt'
    path.write_bytes(text.encode('utf-8'))
    rows=_blocks(tmp_path,catalog,with_text=True)
    assert rows[0]['node']==names[0] and rows[0]['text']==text
    assert _classify(path.name,catalog)['node'] not in names
