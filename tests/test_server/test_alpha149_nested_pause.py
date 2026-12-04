"""Historical nested pauses are view-only and bound to actual gate identity."""
import hashlib
import importlib.util
import json
from pathlib import Path
import pytest
source=Path(__file__).resolve().parents[2]/'src/soulbot/server/routes/engine_view.py'
spec=importlib.util.spec_from_file_location('alpha149_readonly_engine_view',source)
view=importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)
_blocks=view._blocks

def legacy(tmp_path):
    node='Root/part.Inner/deep.Choose'
    qid='q001-abcd'
    file=tmp_path/'_public'/f'pause.03.sub.part.Inner/deep.Choose.{qid}.v1.txt'
    file.parent.mkdir(parents=True)
    text=f'\n·····\n\n┈┈┈ [1.1] {node} ┈┈┈\n**Node State: [1.1] {node} (inline) ⏸ WAITING_USER**\ngate {qid}\n\n**Report:**\n\nR1–R5 exact evidence\n\n·····\n'
    file.write_bytes(text.encode('utf-8'))
    (tmp_path/f'_gate.{qid}.json').write_text(json.dumps(dict(node=node,visit=1)),encoding='utf-8')
    return file,text,[dict(name=node,kind='sub',ordinal=2,parent='Root/part.Inner')],{qid:dict(node=node,gate_state='WAITING_USER')}

def test_nested_legacy_pause_visible_without_rewriting(tmp_path):
    tmp_path=tmp_path/'soulrun_aiap/.execution_cache/1'
    file,text,catalog,gates=legacy(tmp_path)
    before={str(p):(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
            for p in [tmp_path,*tmp_path.rglob('*')]}
    rows=_blocks(tmp_path,catalog,with_text=True,gates=gates)
    assert len(rows)==1 and rows[0]['text']==text and rows[0]['node']==catalog[0]['name']
    assert rows[0]['file']=='_public/'+file.relative_to(tmp_path/'_public').as_posix()
    assert before=={str(p):(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
            for p in [tmp_path,*tmp_path.rglob('*')]}

@pytest.mark.parametrize('damage',['gate','visit','node','header'])
def test_fake_nested_pause_is_not_public(tmp_path,damage):
    tmp_path=tmp_path/'soulrun_aiap/.execution_cache/1'
    file,text,catalog,gates=legacy(tmp_path)
    if damage=='header':
        file.write_text('private payload',encoding='utf-8')
    else:
        rec=tmp_path/'_gate.q001-abcd.json'
        if damage=='gate':
            rec.unlink()
        else:
            rec.write_text(json.dumps(dict(node='other' if damage=='node' else catalog[0]['name'],visit=2 if damage=='visit' else 1)))
    assert _blocks(tmp_path,catalog,with_text=True,gates=gates)==[]

def test_nested_symlink_never_reads_private_text(tmp_path):
    tmp_path=tmp_path/'soulrun_aiap/.execution_cache/1'
    file,_,catalog,gates=legacy(tmp_path)
    file.unlink()
    private=tmp_path.parent.parent.parent/'private.txt'
    private.write_text('private',encoding='utf-8')
    try:
        file.symlink_to(private)
    except OSError:
        pytest.skip('platform cannot create test symlinks')
    assert _blocks(tmp_path,catalog,with_text=True,gates=gates)==[]
