"""Owned atomic temporary files: real process death, safe recovery and unknown-file preservation."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path

ROOT=Path(__file__).resolve().parents[2]
STAGE=os.environ.get('SOULBOT_STORAGE_STAGE')
PACKAGES=[Path(STAGE)/mode if STAGE else public_program_path(relative) for mode,relative in (
    ('active','examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap'),
    ('stock','examples/simple/aiap_store/soulbot_yijing_divination_aiap'))]
NOW=datetime(2026,11,5,18,tzinfo=timezone.utc)


@pytest.fixture(params=PACKAGES,ids=('active','stock'))
def writer(request,tmp_path):
    program=tmp_path/'program'
    (program/'tool_dirs').mkdir(parents=True)
    tool=program/'tool_dirs/save_record.py'
    shutil.copyfile(request.param/'tool_dirs/save_record.py',tool)
    spec=importlib.util.spec_from_file_location('isolated_atomic_writer',tool)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module,program,tool


def payload(program,name='request'):
    path=program/('_tmp_'+name+'.json')
    value=dict(question='SYNTHETIC_ATOMIC_PRIVATE_'+name,
        hexagram=dict(name='Synthetic',symbol='T',upper='U',lower='L'),changed_hexagram=None,
        changing_lines=[],interpretation_summary='Synthetic',five_hexagram_synthesis='Synthetic',
        advice_summary='Synthetic',topic_keyword='ATOMIC_TEST',advice_gist='Synthetic')
    path.write_text(json.dumps(value),encoding='utf-8')
    return path


def save(writer,name='first'):
    module,program,_=writer
    return module.save(program,payload(program,name),session_id='s',memory_enabled=True,now=NOW,operation_id=name)


CHILD=r'''
import importlib.util,os,sys,json
from pathlib import Path
from datetime import datetime,timezone
tool,program,mode=Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3]
spec=importlib.util.spec_from_file_location('atomic_death',tool)
w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
original=w.os.replace
def before_replace(source,target):
    target=Path(target)
    hit=(mode=='record' and target.parent==program/'yijing_history' and not target.name.startswith('.'))
    hit|=mode=='memory' and target.name==w.TOPICS_FILE
    hit|=mode=='audit' and target.name==w.AUDIT_FILE and target.parent==program/'yijing_history'
    hit|=mode=='receipt' and target.parent.name=='receipts'
    if target.name=='pending.json' and mode.startswith('pending-'):
        hit=json.loads(Path(source).read_bytes())['phase']==mode.split('-',1)[1]
    if hit:os._exit(93)
    return original(source,target)
w.os.replace=before_replace
w.save(program,program/'_tmp_crash.json',session_id='s',memory_enabled=True,
       now=datetime(2026,11,5,18,1,tzinfo=timezone.utc),operation_id='crash')
'''


@pytest.mark.parametrize('mode',['record','memory','audit','pending-prepared','pending-committed','receipt'])
def test_owned_crash_is_recovered_without_body_temp_or_fake_clear(writer,mode):
    module,program,tool=writer
    save(writer)
    payload(program,'crash')
    result=subprocess.run([sys.executable,'-B','-X','utf8','-c',CHILD,str(tool),str(program),mode],capture_output=True)
    assert result.returncode==93,result.stderr
    before=list(program.rglob('*.tmp'))
    assert before
    snapshot=module.read_snapshot(program)
    assert not snapshot['complete'] and snapshot['snapshot_status']=='RECOVERY_REQUIRED'
    assert all(p.exists() for p in before), 'Read-only snapshot must not perform cleanup'
    recovery=module.recover_storage(program)
    assert recovery['complete']
    assert not list(program.rglob('*.tmp'))
    assert recovery['atomic_temp_cleanup']['owned_removed']>=1
    assert not list((program/'yijing_history/._save_record/atomic_temps').glob('*'))
    cleared=module.clear_history(program,session_id='s',confirmed=False,confirmation_response='approve',now=NOW)
    assert cleared['clear_status']=='success' and module.read_snapshot(program)['history']==[]
    assert not list(program.rglob('*.tmp'))


def test_normal_write_registry_is_body_free_and_replay_still_idempotent(writer):
    module,program,_=writer
    first=save(writer)
    result=module.save(program,program/'_tmp_first.json',session_id='s',memory_enabled=True,now=NOW,operation_id='first')
    assert result['idempotent_replay'] and result['record_path']==first['record_path']
    assert not list(program.rglob('*.tmp'))
    assert not list((program/'yijing_history/._save_record/atomic_temps').glob('*'))


def orphan(writer,data=b'SYNTHETIC_ORPHAN_BODY'):
    module,program,_=writer
    history=program/'yijing_history'
    with module._package_lock(history):
        target=history/'2026-11-05_00-00-00.json'
        fd,name=tempfile.mkstemp(prefix='.'+target.name+'.',suffix='.tmp',dir=history)
        identity=os.fstat(fd)
        os.close(fd)
        path=Path(name)
        intent=module._register_atomic_temp(target,path,data,identity)
        path.write_bytes(data)
    return path,intent


@pytest.mark.parametrize('has_pending',[False,True])
def test_unowned_old_temp_is_preserved_and_reported_even_with_pending_equal_bytes(writer,has_pending):
    module,program,_=writer
    first=save(writer)
    history=program/'yijing_history'
    original=Path(first['record_path']).read_bytes()
    unknown=history/('.'+Path(first['record_path']).name+'.abcdefgh.tmp')
    unknown.write_bytes(original)
    pending=history/'._save_record/pending.json'
    receipt=next((history/'._save_record/receipts').glob('*.json'))
    if has_pending:
        pending.write_bytes(module._json_bytes(dict(schema='yijing.save.v1',phase='prepared',
            entries=[dict(path=Path(first['record_path']).relative_to(program).as_posix(),old=module._pack(original),new=module._pack(original))],
            receipt=json.loads(receipt.read_bytes()))))
    before={str(p):p.read_bytes() for p in (unknown,pending,Path(first['record_path'])) if p.exists()}
    result=module.recover_storage(program)
    assert not result['complete'] and result['recovery_status']=='ATOMIC_TEMP_REVIEW_REQUIRED'
    assert result['atomic_temp_cleanup']['legacy_preserved']==1
    assert not module.read_snapshot(program)['complete']
    with pytest.raises(RuntimeError,match='ATOMIC_TEMP_REVIEW_REQUIRED'):
        module.clear_history(program,session_id='s',confirmed=False,confirmation_response='approve')
    assert all(Path(p).read_bytes()==raw for p,raw in before.items())


@pytest.mark.parametrize('fault',['replaced-inode','modified-full-body','hardlink','escaping-ledger','bad-ledger'])
def test_changed_or_unproven_temp_is_never_deleted(writer,fault,tmp_path):
    module,program,_=writer
    save(writer)
    path,intent=orphan(writer)
    if fault=='replaced-inode':
        replacement=path.with_suffix('.new')
        replacement.write_bytes(path.read_bytes())
        os.replace(replacement,path)
    elif fault=='modified-full-body':
        path.write_bytes(b'X'*len(path.read_bytes()))
    elif fault=='hardlink':
        try:
            os.link(path,tmp_path/'external-link')
        except OSError:
            pytest.skip('hardlinks unavailable')
    elif fault=='escaping-ledger':
        value=json.loads(intent.read_bytes())
        value['temporary']='../outside.tmp'
        intent.write_bytes(module._json_bytes(value))
    else:
        intent.write_bytes(b'not-json')
    before=path.read_bytes()
    result=module.recover_storage(program)
    assert not result['complete'] and result['recovery_status']=='ATOMIC_TEMP_REVIEW_REQUIRED'
    assert path.read_bytes()==before and intent.exists()


def test_partial_owned_body_can_be_safely_discarded_without_promoting_it(writer):
    module,program,_=writer
    save(writer)
    path,intent=orphan(writer)
    path.write_bytes(path.read_bytes()[:4])
    result=module.recover_storage(program)
    assert result['complete'] and not path.exists() and not intent.exists()
    assert len(module.read_snapshot(program)['history'])==1


def test_missing_body_intent_is_maintenance_only_and_foreign_dotfiles_remain(writer):
    module,program,_=writer
    save(writer)
    path,intent=orphan(writer)
    path.unlink()
    foreign=program/'yijing_history/.foreign.tmp'
    foreign.write_bytes(b'foreign')
    result=module.recover_storage(program)
    assert result['complete'] and result['atomic_temp_cleanup']['ledger_removed']==1
    assert not intent.exists() and foreign.read_bytes()==b'foreign'


def test_cleanup_failure_remains_recoverable(writer,monkeypatch):
    module,program,_=writer
    save(writer)
    path,intent=orphan(writer)
    original=Path.unlink
    def fail(target,*args,**kwargs):
        if target==path:
            raise PermissionError('synthetic cleanup failure')
        return original(target,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path,'unlink',fail)
        result=module.recover_storage(program)
    assert not result['complete'] and path.exists() and intent.exists()
    assert module.recover_storage(program)['complete'] and not path.exists()


def test_ledger_has_only_body_free_identity_before_first_payload_byte(writer):
    module,program,_=writer
    save(writer)
    data=b'SYNTHETIC_ORPHAN_BODY'
    path,intent=orphan(writer,data)
    value=json.loads(intent.read_bytes())
    assert data not in intent.read_bytes()
    assert value['bytes']==len(data) and value['sha256']==hashlib.sha256(data).hexdigest()
    assert (value['device'],value['inode'])==(path.stat().st_dev,path.stat().st_ino)


def test_persisted_ownership_precedes_first_body_byte_on_every_atomic_write(writer,monkeypatch):
    module,_,_=writer
    original=module._register_atomic_temp
    observations=[]
    def registered(target,temporary,data,identity):
        assert temporary.stat().st_size==0
        intent=original(target,temporary,data,identity)
        assert temporary.stat().st_size==0
        info=json.loads(intent.read_bytes())
        assert info['sha256']==hashlib.sha256(data).hexdigest()
        assert b'SYNTHETIC_ATOMIC_PRIVATE' not in intent.read_bytes()
        observations.append(target.name)
        return intent
    monkeypatch.setattr(module,'_register_atomic_temp',registered)
    save(writer)
    assert 'pending.json' in observations and module.TOPICS_FILE in observations and len(observations)>=6


def test_unknown_file_identity_cannot_publish_new_body(writer,monkeypatch):
    module,program,_=writer
    original=module.os.fstat
    def unknown(fd):
        values=list(original(fd))
        values[1]=0
        return os.stat_result(values)
    monkeypatch.setattr(module.os,'fstat',unknown)
    with pytest.raises(module.PayloadError,match='ATOMIC_TEMP_FILE_IDENTITY_UNAVAILABLE'):
        save(writer)
    # No usable file identity means no ownership claim or body write. The empty
    # file is preserved for review, just like a crash before registration.
    assert all(path.stat().st_size==0 for path in program.rglob('*.tmp'))
    assert not list((program/'yijing_history').glob('[!.]*.json'))


@pytest.mark.parametrize('moment',['before-registration','after-registration','before-promotion'])
def test_replaced_write_path_is_never_claimed_promoted_or_deleted(writer,monkeypatch,moment):
    module,program,_=writer
    target=program/'yijing_history/2026-11-05_00-00-00.json'
    target.parent.mkdir()
    replacement=program/'replacement'
    replacement.write_bytes(b'UNOWNED_REPLACEMENT')
    paths=[]
    original_register=module._register_atomic_temp
    original_same=module._atomic_same_file
    calls=0
    def swap(temporary):
        os.replace(replacement,temporary)
        paths.append(temporary)
    def registered(target,temporary,data,identity):
        if moment=='before-registration':
            swap(temporary)
        intent=original_register(target,temporary,data,identity)
        if moment=='after-registration':
            swap(temporary)
        return intent
    def checked(target,temporary,identity):
        nonlocal calls
        calls+=1
        # register, pre-body, pre-promotion
        if moment=='before-promotion' and calls==3:
            swap(temporary)
        return original_same(target,temporary,identity)
    monkeypatch.setattr(module,'_register_atomic_temp',registered)
    monkeypatch.setattr(module,'_atomic_same_file',checked)
    with module._package_lock(target.parent):
        with pytest.raises((RuntimeError,PermissionError)) as caught:
            module._atomic_write(target,b'SYNTHETIC_OWNED_BODY')
    if paths:
        assert len(paths)==1 and paths[0].read_bytes()==b'UNOWNED_REPLACEMENT'
        assert 'ATOMIC_TEMP_REVIEW_REQUIRED' in str(caught.value)
    else:
        # Windows prevents replacing this open mkstemp descriptor before close.
        assert os.name=='nt' and isinstance(caught.value,PermissionError)
        assert replacement.read_bytes()==b'UNOWNED_REPLACEMENT'
    assert not target.exists()


def test_registration_rejects_path_identity_different_from_creator_descriptor(writer):
    module,program,_=writer
    history=program/'yijing_history'
    history.mkdir()
    target=history/'2026-11-05_00-00-00.json'
    with module._package_lock(history):
        fd,name=tempfile.mkstemp(prefix='.'+target.name+'.',suffix='.tmp',dir=history)
        identity=os.fstat(fd)
        os.close(fd)
        temporary=Path(name)
        replacement=program/'replacement'
        replacement.write_bytes(b'UNOWNED')
        os.replace(replacement,temporary)
        with pytest.raises(RuntimeError,match='ATOMIC_TEMP_REVIEW_REQUIRED'):
            module._register_atomic_temp(target,temporary,b'OWNED',identity)
    assert temporary.read_bytes()==b'UNOWNED' and not target.exists()
    assert not list((history/'._save_record/atomic_temps').glob('*.json'))
