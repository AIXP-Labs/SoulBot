"""Prepare and verify a disposable Web acceptance copy; never clean production.

This is path/data isolation, not an OS security sandbox. Launch a separate server
process after verify_workspace; do not import the production agent in that process.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from pathlib import Path, PurePosixPath

if __package__:
    from .check_release_privacy import private_path_category, scan_payload
else:
    # Direct script mode, including python -I, must use the sibling policy.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from check_release_privacy import private_path_category, scan_payload
    finally:
        sys.path.pop(0)

EXCLUDED = {'.execution_cache', '__pycache__', '.pytest_cache', '.ruff_cache',
            '.evolution_snapshot', '.version_history', 'yijing_history',
            'yijing_memory', 'calibration_history', 'analysis_history',
            '.soulrun_cache'}   # docs/05SoulRun 80 C5: SoulRun's run data and its notes on them; a copy starts with none
# Where an agent's runs are kept: SoulRun's data root first, then the engine folders of directory mode (history only now).
CACHE_ROOTS = ('.soulrun_cache', 'soulrun_aiap', 'soulbot_execute_engine_aiap')
ROOT_STATE_EXCLUDED = {'data'}
EVOLUTION_STATE = {'.evolution_snapshot', '.version_history'}   # doc 145: kept with --include-evolution-state (isolated Creator evolutions)
MARKER = 'web-acceptance-workspace.json'


def _plain_path(path: Path) -> Path:
    path = path.absolute()
    for item in (path, *path.parents):
        if item.exists() or item.is_symlink():
            info = item.lstat()
            if item.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f'Link/reparse path refused: {item}')
    return path.resolve()


def _source_files(source: Path, base_excluded=EXCLUDED, *, include_evolution_state=False):
    for directory, dirs, names in os.walk(source, followlinks=False):
        # Package data/ carries declared read-only resources, not host sessions.
        excluded = base_excluded | ROOT_STATE_EXCLUDED if Path(directory) == source else base_excluded
        dirs[:] = sorted(d for d in dirs if d not in excluded)
        for name in dirs + sorted(names):
            path = Path(directory) / name
            _plain_path(path)
            if not path.is_file():
                continue
            rel = PurePosixPath(path.relative_to(source))
            if private_path_category(rel, allow_evolution_state=include_evolution_state) is None:
                yield path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _checked_source(path: Path, relative: Path) -> bytes:
    payload = path.read_bytes()
    if any(scan_payload(relative.as_posix(), payload)):
        raise ValueError('Private workspace content refused')
    return payload


def prepare_workspace(source: Path, workspace: Path, *, cache_num: int = 200, include_evolution_state: bool = False) -> dict:
    source, workspace = _plain_path(source), _plain_path(workspace)
    if workspace.is_relative_to(source) or source.is_relative_to(workspace):
        raise ValueError('Source and workspace must be disjoint')
    # The full repository is protected, not just its agent subdirectory.
    repo = next((p for p in source.parents if (p / 'pyproject.toml').is_file()), source)
    if workspace.is_relative_to(repo) or repo.is_relative_to(workspace):
        raise ValueError('Workspace must be outside the source repository')
    if not (source / 'agent.py').is_file() or cache_num < 20:
        raise ValueError('An agent directory and CACHE_NUM >=20 are required')
    if workspace.exists() and any(workspace.iterdir()):
        raise ValueError('Workspace must be new or empty; reuse is refused')
    excluded = EXCLUDED - EVOLUTION_STATE if include_evolution_state else EXCLUDED
    paths = list(_source_files(source, excluded, include_evolution_state=include_evolution_state))
    workspace.mkdir(parents=True, exist_ok=True)
    agent = workspace / 'agents' / source.name
    rows = []
    for path in paths:
        rel = path.relative_to(source)
        target = agent / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        # Copy the exact bytes checked, even if the source subsequently changes.
        payload = _checked_source(path, rel)
        target.write_bytes(payload)
        rows.append({'path': rel.as_posix(), 'sha256': hashlib.sha256(payload).hexdigest()})
        if _sha(target) != rows[-1]['sha256']:
            raise ValueError(f'Copy changed during preparation: {rel}')
    value = dict(source=str(source), workspace=str(workspace), agent_dir=str(agent),
                 cache_num=cache_num, files=rows, excludes=sorted(excluded), include_evolution_state=include_evolution_state)
    value['root_state_excludes'] = sorted(ROOT_STATE_EXCLUDED)
    (workspace / MARKER).write_text(json.dumps(value, indent=2)+'\n', encoding='utf-8')
    return verify_workspace(workspace)


def verify_workspace(workspace: Path) -> dict:
    workspace = _plain_path(workspace)
    marker = workspace / MARKER
    _plain_path(marker)
    value = json.loads(marker.read_bytes())
    source, agent = _plain_path(Path(value['source'])), _plain_path(Path(value['agent_dir']))
    if value['workspace'] != str(workspace) or agent != workspace / 'agents' / source.name:
        raise ValueError('Workspace identity mismatch')
    if agent.is_relative_to(source) or source.is_relative_to(workspace):
        raise ValueError('Isolation path overlap')
    include_evolution_state = value.get('include_evolution_state') is True
    for row in value['files']:
        rel = Path(row['path'])
        if not rel.parts or rel.anchor or '..' in rel.parts:
            raise ValueError('Invalid inventory path')
        original, copied = _plain_path(source / rel), _plain_path(agent / rel)
        if private_path_category(PurePosixPath(rel), allow_evolution_state=include_evolution_state):
            raise ValueError('Private inventory path refused')
        # Dynamic registry metadata may change only after the server starts.
        if hashlib.sha256(_checked_source(original, rel)).hexdigest() != row['sha256'] or _sha(copied) != row['sha256']:
            raise ValueError(f'Source/copy drift: {rel}')
    counts = {}
    for name in CACHE_ROOTS:
        cache = agent / name / '.execution_cache'
        _plain_path(cache)
        counts[name] = sum(p.is_dir() for p in cache.iterdir()) if cache.exists() else 0
    count = max(counts.values())
    if count + 10 >= value['cache_num']:
        raise ValueError('Insufficient isolated cache capacity')
    return dict(status='READY', agent_dir=str(agent), files=len(value['files']),
                cache_directories=count, cache_num=value['cache_num'],
                data_dir=str(workspace / 'agents/data'), mock_provider=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--cache-num', type=int, default=200)
    parser.add_argument('--include-evolution-state', action='store_true',
                        help='also copy .evolution_snapshot/ and .version_history/ (for isolated Creator evolutions)')
    args = parser.parse_args()
    result = (prepare_workspace(args.source, args.workspace, cache_num=args.cache_num, include_evolution_state=args.include_evolution_state)
              if args.source else verify_workspace(args.workspace))
    print(json.dumps(result, indent=2))
