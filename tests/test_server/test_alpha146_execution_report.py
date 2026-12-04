"""Read-only report pages bind to a session, committed cache digest and content digest."""
import hashlib
import json
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from soulbot.server.routes.engine_view import create_engine_view_router


@pytest.fixture
def report(tmp_path):
    cache=tmp_path/'demo/soulrun_aiap/.execution_cache/3'
    (cache/'_reports').mkdir(parents=True)
    text='报告🙂\n' * 90000
    digest=hashlib.sha256(text.encode()).hexdigest()
    body=cache/'_reports'/f'sha256-{digest}.txt'
    body.write_bytes(text.encode())
    record=dict(node='Engine.execute-report',visit=1,machine=dict(execution_report=dict(full_sha256=digest)),continuations=[])
    data=json.dumps(record).encode()
    (cache/'mini.Engine.execute-report.json').write_bytes(data)
    index=dict(session_id='session',nodes={'Engine.execute-report':dict(cache_sha256=hashlib.sha256(data).hexdigest())})
    (cache/'_index.json').write_text(json.dumps(index),encoding='utf-8')
    app=FastAPI()
    app.include_router(create_engine_view_router(agents_dir=tmp_path))
    return TestClient(app),cache,body,digest,text


def url(digest,session='session',cache='3'):
    return f'/apps/demo/users/u/sessions/{session}/engine/runs/{cache}/reports/{digest}'


def test_large_report_pages_are_exact_and_bounded(report):
    c,_,_,digest,text=report
    out=[]
    offset=0
    while True:
        r=c.get(url(digest),params=dict(offset=offset,limit=32768)).json()
        assert r['status']=='OK' and r['sha256']==digest
        assert len(r['text'].encode())<=256*1024
        out.append(r['text'])
        offset=r['next_offset']
        if r['complete']:
            break
    assert ''.join(out)==text


def test_other_session_cannot_read(report):
    c,_,_,d,_=report
    assert c.get(url(d,'other')).status_code==404


def test_mismatch_is_not_expiration(report):
    c,_,body,d,_=report
    body.write_bytes(b'corrupted')
    assert c.get(url(d)).json()['status']=='REPORT_DIGEST_MISMATCH'


def test_missing_file_is_not_expiration(report):
    c,_,body,d,_=report
    body.unlink()
    assert c.get(url(d)).json()['status']=='REPORT_FILE_MISSING'


def test_unknown_digest_is_unbound(report):
    c,_,_,_,_=report
    assert c.get(url('0'*64)).json()['status']=='REPORT_UNBOUND'


@pytest.mark.parametrize('name',['../3','x','3/../../other'])
def test_cache_path_is_not_user_controlled(report,name):
    c,_,_,d,_=report
    assert c.get(url(d,cache=name)).status_code in [400,404]


def test_excessive_page_size_refused(report):
    c,_,_,d,_=report
    assert c.get(url(d),params={'limit':32769}).status_code==422


def test_offset_cannot_move_backward(report):
    c,_,_,d,text=report
    assert c.get(url(d),params={'offset':len(text)+1}).status_code==400


def test_malformed_cache_is_unbound_not_a_server_crash(report):
    c,cache,_,d,_=report
    (cache/'mini.Engine.execute-report.json').write_text('[]',encoding='utf-8')
    assert c.get(url(d)).json()['status']=='REPORT_UNBOUND'
