"""Accepted parent prefixes are readable, not terminal node claims."""
import hashlib
import pytest

from tests.test_server.test_engine_view_api import SESSION, agents_dir as agents_dir, client as client
from soulbot.server.routes.engine_view import MAX_BLOCK_BYTES, _classify

PREFIX = 'prefix.03.Mod.v1.txt'
URL = f'/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view'
RAW = ('\n·····\n\n🤖 PRE_PREFIX: accepted work before helper; parent is not completed.\n\n'
       '·····\n🍁AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev\n').encode('utf-8')


def public_dir(agents):
    return agents / 'demo_agent/soulrun_aiap/.execution_cache/3/_public'


def test_prefix_served_verbatim_without_terminal_claim(client, agents_dir):
    public = public_dir(agents_dir)
    (public/PREFIX).write_bytes(RAW)
    before = {p.name:(p.read_bytes(), p.stat().st_mtime_ns) for p in public.iterdir()}
    body = client.get(URL).json()
    prefix = next(b for b in body['blocks'] if b['file'] == '_public/'+PREFIX)
    assert {k:prefix[k] for k in ('kind','node','ordinal','visit','question_id')} == dict(
        kind='prefix',node='Mod',ordinal=3,visit=1,question_id=None)
    assert prefix['text'].encode('utf-8') == RAW
    assert prefix['bytes'] == len(RAW) and prefix['sha256'] == hashlib.sha256(RAW).hexdigest()
    assert prefix['truncated'] is False and 'status' not in prefix
    assert body['run']['counts']['completed'] == 2
    assert body['catalog'][2]['status'] == 'ACTIVE'
    assert before == {p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in public.iterdir()}


def test_prefix_participates_in_etag_and_unchanged(client, agents_dir):
    old = client.get(URL).json()
    (public_dir(agents_dir)/PREFIX).write_bytes(RAW)
    new = client.get(URL,params={'since':old['etag']}).json()
    assert new['unchanged'] is False and new['etag'] != old['etag']
    assert any(b['kind']=='prefix' for b in new['blocks'])
    assert client.get(URL,params={'since':new['etag']}).json()['unchanged'] is True
    (public_dir(agents_dir)/PREFIX).write_bytes(RAW+b'changed')
    assert client.get(URL,params={'since':new['etag']}).json()['etag'] != new['etag']


def test_prefix_orders_before_parent_completion_and_helper(client, agents_dir):
    public = public_dir(agents_dir)
    for name in ('plan.03.Mod.v1.txt',PREFIX,'node.03.Mod.v1.txt'):
        (public/name).write_bytes(RAW)
    files = [b['file'] for b in client.get(URL).json()['blocks']]
    assert files.index('_public/plan.03.Mod.v1.txt') < files.index('_public/'+PREFIX)
    assert files.index('_public/'+PREFIX) < files.index('_public/node.03.Mod.v1.txt')
    assert files.index('_public/'+PREFIX) < files.index('_public/plan.04.sub.helper.H1.v1.txt')


@pytest.mark.parametrize('node', ['Parent/helper.H1','Parent/'+('longname'*18)])
def test_prefix_uses_existing_catalog_identity_mapping(node):
    stem = node.rsplit('/',1)[-1]
    if len('sub.'+stem)>100:
        stem = ('sub.'+stem)[:88]+'-'+hashlib.sha256(node.encode()).hexdigest()[:8]
    else:
        stem = 'sub.'+stem
    actual = _classify(f'prefix.04.{stem}.v2.txt',[{'name':node}])
    assert actual == dict(kind='prefix',ordinal=4,node=node,visit=2,question_id=None)


def test_prefix_retains_block_limit_and_session_ownership(client, agents_dir):
    raw = b'x'*(MAX_BLOCK_BYTES+3)
    (public_dir(agents_dir)/PREFIX).write_bytes(raw)
    block = next(b for b in client.get(URL).json()['blocks'] if b['kind']=='prefix')
    assert block['bytes']==len(raw) and block['truncated'] is True
    assert len(block['text'])==MAX_BLOCK_BYTES and block['sha256']==hashlib.sha256(raw).hexdigest()
    assert client.get(URL.replace(SESSION,'foreign')).status_code==404


def test_nested_prefix_and_unknown_files_still_hidden(client, agents_dir):
    public = public_dir(agents_dir)
    (public/'extra').mkdir()
    (public/'extra'/PREFIX).write_bytes(RAW)
    (public/'prefix.notes.md').write_bytes(RAW)
    assert not any(b['kind']=='prefix' for b in client.get(URL).json()['blocks'])


@pytest.mark.parametrize('name',['prefix.txt','prefix.03.Mod.txt','prefix.Mod.v1.txt'])
def test_prefix_requires_ordinal_node_and_visit(name):
    assert _classify(name,[]) is None


def test_symlink_prefix_not_read(client, agents_dir, tmp_path):
    outside = tmp_path/'private.txt'
    outside.write_bytes(b'PRIVATE_SENTINEL')
    try:
        (public_dir(agents_dir)/PREFIX).symlink_to(outside)
    except OSError as exc:
        pytest.skip(f'symlink unavailable: {exc}')
    assert not any(b['kind']=='prefix' for b in client.get(URL).json()['blocks'])


@pytest.mark.parametrize('reparse_target',['file','directory'])
def test_prefix_keeps_reparse_rejection(client,agents_dir,monkeypatch,reparse_target):
    from pathlib import Path
    from types import SimpleNamespace
    public=public_dir(agents_dir)
    (public/PREFIX).write_bytes(RAW)
    blocked=public/PREFIX if reparse_target=='file' else public
    original=Path.lstat
    def lstat(path,*args,**kwargs):
        info=original(path,*args,**kwargs)
        if path==blocked:
            return SimpleNamespace(st_mode=info.st_mode,st_file_attributes=0x400)
        return info
    monkeypatch.setattr(Path,'lstat',lstat)
    response=client.get(URL)
    if reparse_target=='directory':
        assert response.status_code==404
        assert 'PRE_PREFIX' not in response.text and 'blocks' not in response.json()
        return
    assert response.status_code==200
    assert not any(b['kind']=='prefix' for b in client.get(URL).json()['blocks'])
