"""Heartbeat program loading is bounded data admission, never graph execution."""
from __future__ import annotations

import copy
import importlib
import json
import os
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
NEW_NAME = 'heartbeat.aisp.aisop.json'
OLD_NAME = 'heartbeat.aisop.json'


def reader():
    return importlib.import_module('soulbot.heartbeat_program')


def document():
    return [
        {'role': 'system', 'content': {
            'protocol': 'AISP V1.0.0', 'axiom_0': 'Human_Sovereignty_and_Wellbeing',
            'id': 'test_heartbeat_aisp', 'name': 'Test Heartbeat', 'version': '1.0.0',
            'license': 'Apache-2.0', 'flow_format': 'jsonflow', 'loading_mode': 'node',
            'system_prompt': '', 'recurring_tasks': [],
        }},
        {'role': 'user', 'content': {
            'instruction': 'STRICTLY OBEY aisp_contract; then RUN aisop.main',
            'aisp_contract': {
                'profile': 'aisp.skill.v1',
                'invocation': {'mode': 'internal_only', 'when_to_use': ['Host heartbeat'],
                               'when_not_to_use': ['Ordinary chat']},
                'non_negotiable': [{'rule': 'Use exactly the selected branch.', 'enforced_by': 'aisop.main'}],
            },
            'aisop': {'main': {
                'SelectTasks': {'branches': {'has_tasks': 'RunTasks', 'no_tasks': 'SkipOutput'}},
                'RunTasks': {'next': ['End']}, 'SkipOutput': {'next': ['End']}, 'End': {},
            }},
            'functions': {
                'SelectTasks': {'step1': 'Read the Host clock and select tasks.', 'execute_mode': 'inline'},
                'RunTasks': {'step1': 'Execute selected tasks and return text.', 'execute_mode': 'inline'},
                'SkipOutput': {'step1': 'Output exactly [heartbeat:skip].', 'execute_mode': 'inline'},
                'End': {'step1': 'Keep the selected output.', 'execute_mode': 'inline'},
            },
        }},
    ]


def write(tmp_path, value=None, *, name=NEW_NAME, raw=None):
    path = tmp_path / name
    path.write_bytes(raw if raw is not None else json.dumps(
        document() if value is None else value, ensure_ascii=False, indent=2).encode())
    return path


def test_public_names_and_missing_files(tmp_path):
    module = reader()
    assert module.HEARTBEAT_FILENAME == NEW_NAME
    assert module.LEGACY_HEARTBEAT_FILENAME == OLD_NAME
    assert module.heartbeat_path(tmp_path) == tmp_path / NEW_NAME
    assert module.read_heartbeat_program(tmp_path) is None
    assert module.load_heartbeat_program(tmp_path) == ''


def test_new_priority_and_no_task_merge(tmp_path):
    module = reader()
    write(tmp_path, {'legacy_only': 'must not merge'}, name=OLD_NAME)
    program = document()
    program[0]['content']['recurring_tasks'] = [{'id': 'new_task', 'enabled': True}]
    path = write(tmp_path, program)
    assert module.heartbeat_path(str(tmp_path)) == path
    assert module.read_heartbeat_program(tmp_path) == (path, program)
    assert json.loads(module.load_heartbeat_program(tmp_path)) == program


@pytest.mark.parametrize('legacy', [{'custom': {'z': 1, 'a': 2}}, ['custom', False, None], 'custom text'])
def test_legacy_shape_and_extensions_remain_compatible(tmp_path, legacy):
    module = reader()
    path = write(tmp_path, legacy, name=OLD_NAME)
    assert module.read_heartbeat_program(tmp_path) == (path, legacy)
    assert module.load_heartbeat_program(tmp_path) == json.dumps(legacy, ensure_ascii=False, indent=2)


def test_new_bom_and_ordinary_whitespace_are_accepted(tmp_path):
    module = reader()
    path = write(tmp_path, raw=('\ufeff \r\n' + json.dumps(document())).encode())
    assert module.read_heartbeat_program(tmp_path) == (path, document())


@pytest.mark.parametrize('raw', [b'{broken', b'{"x":1,"x":2}', b'[NaN]', b'[Infinity]', b'[-Infinity]',
                                 b'{"x":1e999}', b'\xff', b'null', b'{}'])
def test_bad_new_never_falls_back_to_valid_legacy(tmp_path, raw):
    module = reader()
    write(tmp_path, {'legacy': 'valid'}, name=OLD_NAME)
    path = write(tmp_path, raw=raw)
    assert module.heartbeat_path(tmp_path) == path
    assert module.read_heartbeat_program(tmp_path) is None
    assert module.load_heartbeat_program(tmp_path) == ''


def test_new_directory_never_falls_back(tmp_path):
    module = reader()
    write(tmp_path, {'legacy': 'valid'}, name=OLD_NAME)
    path = tmp_path / NEW_NAME
    path.mkdir()
    assert module.heartbeat_path(tmp_path) == path
    assert module.read_heartbeat_program(tmp_path) is None


def test_legacy_directory_is_preserved_as_the_selected_source(tmp_path):
    module = reader()
    path = tmp_path / OLD_NAME
    path.mkdir()
    assert module.heartbeat_path(tmp_path) == path
    assert module.read_heartbeat_program(tmp_path) is None


def test_unknown_legacy_stat_does_not_redirect_task_edits_to_new_file(tmp_path, monkeypatch):
    module = reader()
    original = Path.lstat
    legacy = tmp_path / OLD_NAME

    def denied(path, *args, **kwargs):
        if path == legacy:
            raise PermissionError('synthetic legacy denial')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'lstat', denied)
    assert module.heartbeat_path(tmp_path) == legacy


def test_dangling_new_link_never_falls_back(tmp_path):
    module = reader()
    write(tmp_path, {'legacy': 'valid'}, name=OLD_NAME)
    path = tmp_path / NEW_NAME
    try:
        os.symlink(tmp_path / 'missing-target', path)
    except OSError as exc:
        pytest.skip(f'This temporary environment cannot create symlinks: {exc}')
    assert module.heartbeat_path(tmp_path) == path
    assert module.read_heartbeat_program(tmp_path) is None


def test_unknown_new_stat_is_not_proof_of_absence(tmp_path, monkeypatch):
    module = reader()
    write(tmp_path, {'legacy': 'valid'}, name=OLD_NAME)
    original = Path.lstat

    def denied(path, *args, **kwargs):
        if path == tmp_path / NEW_NAME:
            raise PermissionError('synthetic denial')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'lstat', denied)
    assert module.heartbeat_path(tmp_path) == tmp_path / NEW_NAME


def test_new_read_failure_is_safe_and_does_not_fall_back(tmp_path, monkeypatch):
    module = reader()
    write(tmp_path, {'legacy': 'valid'}, name=OLD_NAME)
    path = write(tmp_path)
    original = Path.open

    def denied(target, *args, **kwargs):
        if target == path:
            raise PermissionError('synthetic denial')
        return original(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', denied)
    assert module.heartbeat_path(tmp_path) == path
    assert module.read_heartbeat_program(tmp_path) is None
    assert module.load_heartbeat_program(tmp_path) == ''


@pytest.mark.parametrize('size,accepted', [(1024 * 1024, True), (1024 * 1024 + 1, False)])
def test_user_file_limit_is_one_mib_not_static_asset_budget(tmp_path, size, accepted):
    module = reader()
    raw = b'"' + b'x' * (size - 2) + b'"'
    write(tmp_path, raw=raw, name=OLD_NAME)
    result = module.read_heartbeat_program(tmp_path)
    assert (result is not None) is accepted
    if result:
        assert len(result[1]) == size - 2


def test_reader_requests_only_bound_plus_one(tmp_path, monkeypatch):
    module = reader()
    path = write(tmp_path)
    requested = []

    class Oversized:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, count):
            requested.append(count)
            return b'x' * count

    original = Path.open
    monkeypatch.setattr(Path, 'open', lambda p, *a, **k: Oversized() if p == path else original(p, *a, **k))
    assert module.read_heartbeat_program(tmp_path) is None
    assert requested == [1024 * 1024 + 1]


@pytest.mark.parametrize('raw', [b'{"x":1,"x":2}', b'[NaN]', b'{"x":1e999}'])
def test_legacy_malformed_and_nonfinite_are_safe(tmp_path, raw):
    module = reader()
    write(tmp_path, raw=raw, name=OLD_NAME)
    assert module.read_heartbeat_program(tmp_path) is None
    assert module.load_heartbeat_program(tmp_path) == ''


def test_decoder_recursion_failure_is_safe(tmp_path, monkeypatch):
    module = reader()
    write(tmp_path, {'legacy': 'data'}, name=OLD_NAME)

    def too_deep(_text):
        raise RecursionError('synthetic decoder nesting failure')

    monkeypatch.setattr(module, 'loads_strict', too_deep)
    assert module.read_heartbeat_program(tmp_path) is None
    assert module.load_heartbeat_program(tmp_path) == ''


@pytest.mark.parametrize('change', [
    lambda d: d[0].update(role='user'),
    lambda d: d[0]['content'].update(protocol='AISOP V1.0.0'),
    lambda d: d[0]['content'].update(loading_mode='invented'),
    lambda d: d[1]['content'].update(aisp_contract='escaped contract'),
    lambda d: d[1]['content']['aisp_contract']['invocation'].pop('when_not_to_use'),
    lambda d: d[1]['content']['aisp_contract']['invocation'].update(mode='invented'),
    lambda d: d[1]['content']['aisp_contract']['invocation'].update(mode=[]),
    lambda d: d[1]['content']['aisp_contract'].update(non_negotiable=[]),
    lambda d: d[1]['content']['aisp_contract']['non_negotiable'][0].update(enforced_by='Unknown.step1:sys.assert'),
    lambda d: d[1]['content']['aisop']['main']['RunTasks'].update(next=['Unknown']),
    lambda d: d[1]['content']['aisop']['main']['RunTasks'].update(delegate_to=[]),
    lambda d: d[1]['content']['functions']['RunTasks'].update(execute_mode='invented'),
    lambda d: d[1]['content']['functions']['RunTasks'].update(execute_mode={}),
    lambda d: d[1]['content']['functions']['RunTasks'].pop('step1'),
])
def test_new_necessary_aisp_shape_is_checked(tmp_path, change):
    module = reader()
    program = document()
    change(program)
    write(tmp_path, program)
    assert module.read_heartbeat_program(tmp_path) is None


def test_new_open_fields_are_preserved_and_no_step_is_executed(tmp_path):
    module = reader()
    program = document()
    program[1]['content']['x_custom'] = {'z': 'last', 'a': 'first'}
    program[1]['content']['functions']['RunTasks']['step1'] = 'sys.run("DO_NOT_EXECUTE")'
    path = write(tmp_path, program)
    assert module.read_heartbeat_program(tmp_path) == (path, program)
    loaded = module.load_heartbeat_program(tmp_path)
    assert loaded.index('SelectTasks') < loaded.index('RunTasks') < loaded.index('SkipOutput')
    assert 'sys.run' in loaded
    assert json.loads(loaded) == program


@pytest.mark.parametrize('mode', [None, 'normal', 'node', 'lite'])
def test_host_admission_accepts_core_loading_modes_without_native_certification(tmp_path, mode):
    module = reader()
    program = document()
    if mode is None:
        program[0]['content'].pop('loading_mode')
    else:
        program[0]['content']['loading_mode'] = mode
    path = write(tmp_path, program)
    assert module.read_heartbeat_program(tmp_path) == (path, program)


def test_new_mermaid_and_real_step_binding_remain_supported(tmp_path):
    module = reader()
    program = document()
    program[0]['content']['flow_format'] = 'mermaid'
    program[1]['content']['aisop']['main'] = 'graph TD\nSelectTasks --> RunTasks\nRunTasks --> End'
    program[1]['content']['functions']['RunTasks']['step1'] = "sys.assert('true')"
    program[1]['content']['aisp_contract']['non_negotiable'][0]['enforced_by'] = 'RunTasks.step1:sys.assert'
    path = write(tmp_path, program)
    assert module.read_heartbeat_program(tmp_path) == (path, program)


def test_live_task_updates_do_not_mutate_previous_read(tmp_path):
    module = reader()
    first = document()
    path = write(tmp_path, first)
    before = module.read_heartbeat_program(tmp_path)
    updated = copy.deepcopy(first)
    updated[0]['content']['recurring_tasks'] = [{'id': 'due', 'enabled': True, 'days': ['mon']}]
    write(tmp_path, updated)
    assert before == (path, first)
    assert module.read_heartbeat_program(tmp_path) == (path, updated)


def test_standard_new_assets_are_small_complete_and_byte_identical():
    module = reader()
    dirs = [ROOT / 'src/soulbot/templates/basic', ROOT / 'examples/simple/Soul_Agent']
    assert (dirs[0] / NEW_NAME).read_bytes() == (dirs[1] / NEW_NAME).read_bytes()
    assert len((dirs[0] / NEW_NAME).read_bytes()) <= 8192
    assert all(not (directory / OLD_NAME).exists() for directory in dirs)
    program = module.read_heartbeat_program(dirs[0])[1]
    system, user = (row['content'] for row in program)
    assert system['system_prompt'] == ''
    assert system['recurring_tasks'] == []
    assert user['aisp_contract']['invocation']['mode'] == 'internal_only'
    assert next(iter(user['aisop']['main'])) == 'SelectTasks'
    assert all(function['execute_mode'] == 'inline' for function in user['functions'].values())
    assert '[heartbeat:skip]' in json.dumps(user['functions'])
    assert 'result_schema' not in user and 'output' not in user['aisp_contract']


def test_router_binds_the_one_read_path_without_running_soulrun(tmp_path, monkeypatch):
    from tests import thin_entry

    module = thin_entry.load('heartbeat_path_snapshot')
    calls = thin_entry.recording(module)
    selected = tmp_path / NEW_NAME
    program = document()
    reads = []

    def once(_directory):
        reads.append(True)
        return selected, program

    monkeypatch.setattr(module, 'read_heartbeat_program', once)
    runtime = json.loads(module._router_instruction(thin_entry.context(
        run_context={'channel': 'heartbeat'}, model='codex-acp/gpt-6.1-sol')))[1]['content']['x_soulbot']
    assert runtime['paths']['heartbeat_program'] == str(selected)
    assert json.loads(runtime['heartbeat']['program']) == program
    assert reads == [True] and calls == []


def test_normal_router_does_not_read_heartbeat_and_keeps_sdk_parameters(monkeypatch):
    from tests import thin_entry

    module = thin_entry.load('heartbeat_normal_no_io')
    calls = thin_entry.recording(module)
    monkeypatch.setattr(module, 'read_heartbeat_program', lambda _directory: pytest.fail('ordinary heartbeat read'))
    module._router_instruction(thin_entry.context(model='codex-acp/gpt-6.1-sol'))
    assert len(calls) == 1
    assert calls[0]['session_id'] == 'sess-1'
    assert calls[0]['host_turn_id'] == 'inv-7'
    assert calls[0]['model'] == 'codex-acp/gpt-6.1-sol'
