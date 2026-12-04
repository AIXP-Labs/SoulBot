"""Acceptance copies cannot inherit production caches or unsafe paths."""
import json
from pathlib import Path

import pytest

from tools.web_acceptance_workspace import MARKER, prepare_workspace, verify_workspace


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / 'repo'
    root = repo / 'agents/Demo'
    root.mkdir(parents=True)
    (repo / 'pyproject.toml').write_text('[project]\nname="fixture"\n')
    (root / 'agent.py').write_bytes(b'# original agent')
    for rel in ['soulrun_aiap/main.aisop.json',
                'soulrun_aiap/.execution_cache/1/_index.json',
                'aiap/example/history/evidence.json', 'yijing_history/old.json']:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{}')
    return root


def test_copy_preserves_source_and_excludes_dynamic_state(source, tmp_path):
    before = {p: p.read_bytes() for p in source.rglob('*') if p.is_file()}
    work = tmp_path / 'isolated'
    result = prepare_workspace(source, work)
    assert result['status'] == 'READY' and result['cache_directories'] == 0
    copied = Path(result['agent_dir'])
    assert (copied / 'agent.py').read_bytes() == before[source / 'agent.py']
    assert (copied / 'aiap/example/history/evidence.json').exists()
    assert not list(copied.rglob('_index.json'))
    assert not (copied / 'yijing_history').exists()
    assert before == {p: p.read_bytes() for p in source.rglob('*') if p.is_file()}


@pytest.mark.parametrize('location', ['self', 'child', 'repo', 'parent'])
def test_reject_production_or_overlapping_paths(source, location):
    path = {'self': source, 'child': source / 'test', 'repo': source.parents[1] / 'test',
            'parent': source.parents[2]}[location]
    with pytest.raises(ValueError):
        prepare_workspace(source, path)


def test_evolution_state_is_copied_only_on_request(source, tmp_path):
    """doc 145: an isolated Creator evolution needs the package's real archives; the default copy still leaves them out."""
    for rel in ['aiap/example/.version_history/quality_archive.json', 'aiap/example/.evolution_snapshot/v1.0.0/meta.json']:
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{}')
    plain = tmp_path / 'plain'
    prepare_workspace(source, plain)
    assert not (plain / 'agents/Demo/aiap/example/.version_history').exists()
    kept = tmp_path / 'kept'
    result = prepare_workspace(source, kept, include_evolution_state=True)
    assert result['status'] == 'READY'
    assert (kept / 'agents/Demo/aiap/example/.version_history/quality_archive.json').is_file()
    assert (kept / 'agents/Demo/aiap/example/.evolution_snapshot/v1.0.0/meta.json').is_file()
    assert not (kept / 'agents/Demo/yijing_history').exists()   # histories and caches stay out either way
    marker = json.loads((kept / MARKER).read_text(encoding='utf-8'))
    assert marker['include_evolution_state'] is True and '.version_history' not in marker['excludes']


def test_reuse_refused(source, tmp_path):
    work = tmp_path / 'copy'
    prepare_workspace(source, work)
    with pytest.raises(ValueError, match='new or empty'):
        prepare_workspace(source, work)


@pytest.mark.parametrize('side', ['source', 'copy'])
def test_drift_fails_before_start(source, tmp_path, side):
    work = tmp_path / 'copy'
    result = prepare_workspace(source, work)
    base = source if side == 'source' else Path(result['agent_dir'])
    (base / 'agent.py').write_bytes(b'changed')
    with pytest.raises(ValueError, match='drift'):
        verify_workspace(work)


@pytest.mark.parametrize('data_root', ['soulrun_aiap', '.soulrun_cache', 'soulbot_execute_engine_aiap'])
def test_capacity_guard(source, tmp_path, data_root):
    """docs/05SoulRun 80 C5: runs are counted where the agent keeps them - SoulRun's .soulrun_cache, or a directory-mode engine."""
    work = tmp_path / 'copy'
    result = prepare_workspace(source, work, cache_num=20)
    root = Path(result['agent_dir']) / data_root / '.execution_cache'
    for i in range(10):
        (root / str(i)).mkdir(parents=True)
    with pytest.raises(ValueError, match='capacity'):
        verify_workspace(work)


def test_soulrun_run_data_is_not_copied(source, tmp_path):
    for rel in ['.soulrun_cache/.execution_cache/3/_index.json', '.soulrun_cache/.soulrun/runs/3.json']:
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{}')
    result = prepare_workspace(source, tmp_path / 'copy')
    assert result['status'] == 'READY' and not (Path(result['agent_dir']) / '.soulrun_cache').exists()


def test_inventory_escape_refused(source, tmp_path):
    work = tmp_path / 'copy'
    prepare_workspace(source, work)
    marker = work / MARKER
    value = json.loads(marker.read_bytes())
    value['files'][0]['path'] = '../outside'
    marker.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='inventory'):
        verify_workspace(work)


def test_link_refused_without_os_privileges(source, tmp_path, monkeypatch):
    original = Path.is_symlink
    monkeypatch.setattr(Path, 'is_symlink', lambda p: p == source / 'agent.py' or original(p))
    with pytest.raises(ValueError, match='Link/reparse'):
        prepare_workspace(source, tmp_path / 'copy')


@pytest.mark.parametrize('protocol', ['aiap', 'aisp'])
def test_package_data_resources_are_not_host_session_data(source, tmp_path, protocol):
    resource = source / protocol / 'fixture/data/reference.json'
    resource.parent.mkdir(parents=True)
    raw = b'{"reference": "immutable package resource"}\n'
    resource.write_bytes(raw)
    host_data = source / 'data/private-session.db'
    host_data.parent.mkdir()
    host_data.write_bytes(b'private runtime state must stay out')
    work = tmp_path / 'copy'
    result = prepare_workspace(source, work)
    copied = Path(result['agent_dir'])
    assert (copied / resource.relative_to(source)).read_bytes() == raw
    assert not (copied / 'data').exists()
    assert resource.read_bytes() == raw
    assert host_data.exists()
    marker = json.loads((work / MARKER).read_bytes())
    assert resource.relative_to(source).as_posix() in [f['path'] for f in marker['files']]
    (copied / resource.relative_to(source)).write_bytes(b'changed')
    with pytest.raises(ValueError, match='drift'):
        verify_workspace(work)
