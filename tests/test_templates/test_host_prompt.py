"""Host prompt assets are bounded source snapshots, not another executor."""
from __future__ import annotations

import copy
import importlib
import json
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ASSET = ROOT / 'src/soulbot/templates/basic/prompt.aisp.aisop.json'


def host():
    return importlib.import_module('soulbot.host_prompt')


def document():
    return [
        {'role': 'system', 'content': {
            'protocol': 'AISP V1.0.0', 'axiom_0': 'Human_Sovereignty_and_Wellbeing',
            'id': 'test_host_aisp', 'name': 'Test Host', 'version': '1.0.0',
            'flow_format': 'jsonflow', 'loading_mode': 'node', 'system_prompt': '',
            'params': {'host_mode': 'string'},
        }},
        {'role': 'user', 'content': {
            'instruction': 'STRICTLY OBEY aisp_contract; then RUN aisop.main',
            'aisp_contract': {
                'profile': 'aisp.skill.v1',
                'invocation': {'mode': 'internal_only', 'when_to_use': ['Host selection'],
                               'when_not_to_use': ['Business discovery']},
                'non_negotiable': [{'rule': 'Follow the graph.', 'enforced_by': 'aisop.main'}],
            },
            'aisop': {'main': {'policy': {'next': ['end_node']}, 'end_node': {}}},
            'functions': {
                'policy': {'step1': 'Follow Host policy.', 'execute_mode': 'inline'},
                'end_node': {'step1': 'Return the answer.', 'execute_mode': 'inline'},
            },
        }},
    ]


def write_document(tmp_path, doc=None, *, text=None):
    path = tmp_path / 'prompt.aisp.aisop.json'
    path.write_text(text if text is not None else json.dumps(doc or document()), encoding='utf-8')
    return path


def test_shipped_assets_are_small_and_byte_identical():
    module = host()
    example = ROOT / 'examples/simple/Soul_Agent/prompt.aisp.aisop.json'
    assert ASSET.read_bytes() == example.read_bytes()
    asset = module.load_host_prompt(ASSET)
    assert asset.raw_bytes <= 8192
    assert asset.compact_bytes <= 8192
    assert asset.depth <= 16


def test_render_keeps_sdk_bytes_and_order_once(tmp_path):
    module = host()
    asset = module.load_host_prompt(write_document(tmp_path))
    opening = 'POLICY\r\n中文 🤖 {state_key} "quoted"'
    blocks = ['[EXECUTION CONTEXT]\ncache_dir: D:/合成', 'ref://7/_public/node.txt\n']
    text = module.render_host_prompt(asset, mode='soulrun', context={'current_time': 'now'},
                                     soulrun_prompt=opening, soulrun_blocks=blocks)
    runtime = json.loads(text)[1]['content']['x_soulbot']
    assert runtime['soulrun'] == {'opening': opening, 'blocks': blocks}
    assert 'heartbeat' not in runtime
    assert 'user_input' not in json.loads(text)[1]['content']
    assert blocks == ['[EXECUTION CONTEXT]\ncache_dir: D:/合成', 'ref://7/_public/node.txt\n']


def test_static_snapshot_is_immutable_and_survives_file_change(tmp_path):
    module = host()
    path = write_document(tmp_path)
    asset = module.load_host_prompt(path)
    old = module.render_host_prompt(asset, mode='text_only', context={})
    path.write_text('broken', encoding='utf-8')
    assert module.render_host_prompt(asset, mode='text_only', context={}) == old
    with pytest.raises((AttributeError, TypeError)):
        asset.sha256 = 'changed'


@pytest.mark.parametrize('mode,program', [('heartbeat', '{"aisop":{"main":"合成"}}'),
                                         ('heartbeat_missing', '')])
def test_heartbeat_runtime_is_mutually_exclusive(tmp_path, mode, program):
    module = host()
    asset = module.load_host_prompt(write_document(tmp_path))
    runtime = json.loads(module.render_host_prompt(asset, mode=mode, context={},
                                                  heartbeat_program=program))[1]['content']['x_soulbot']
    assert 'soulrun' not in runtime
    if program:
        assert runtime['heartbeat']['program'] == program
    else:
        assert 'program' not in runtime.get('heartbeat', {})


def test_runtime_parser_does_not_apply_static_size_limit(tmp_path):
    module = host()
    asset = module.load_host_prompt(write_document(tmp_path))
    large = '中' * 20000
    text = module.render_host_prompt(asset, mode='soulrun', context={}, soulrun_blocks=[large])
    assert module.parse_host_prompt(text)[1]['content']['x_soulbot']['soulrun']['blocks'] == [large]


def test_merge_is_structured_ordered_and_does_not_share_data(tmp_path):
    module = host()
    asset = module.load_host_prompt(write_document(tmp_path))
    text = module.render_host_prompt(asset, mode='text_only', context={})
    peers = [{'name': 'peer', 'description': 'quoted " {state}'}]
    merged = module.merge_host_prompt(text, framework_instructions=['first', 'second'], peers=peers)
    peers[0]['description'] = 'mutated'
    doc = module.parse_host_prompt(merged)
    runtime = doc[1]['content']['x_soulbot']
    assert runtime['framework_instructions'] == ['first', 'second']
    assert runtime['peers'][0]['description'] == 'quoted " {state}'
    runtime['framework_instructions'].clear()
    assert module.parse_host_prompt(merged)[1]['content']['x_soulbot']['framework_instructions'] == ['first', 'second']
    assert 'framework_instructions' not in module.parse_host_prompt(text)[1]['content']['x_soulbot']


@pytest.mark.parametrize('bad', [
    '[]', '{"x":1,"x":2}', '[NaN]', '[Infinity]',
])
def test_strict_json_rejects_bad_sources(tmp_path, bad):
    module = host()
    with pytest.raises(module.HostPromptError):
        module.load_host_prompt(write_document(tmp_path, text=bad))


@pytest.mark.parametrize('mutation', [
    lambda d: d.reverse(),
    lambda d: d[0]['content'].update(protocol='AISOP V1.0.0'),
    lambda d: d[0]['content'].update(loading_mode='normal'),
    lambda d: d[1]['content'].update(aisp_contract='{}'),
    lambda d: d[1]['content']['aisp_contract']['invocation'].update(mode='manual'),
    lambda d: d[1]['content']['functions']['policy'].update(execute_mode='other'),
    lambda d: d[1]['content']['aisop']['main']['policy'].update(next=['missing']),
    lambda d: d[1]['content']['aisp_contract']['non_negotiable'][0].update(enforced_by='missing.step1:sys.assert'),
    lambda d: d[1]['content'].update(x_soulbot={'context': {'user_id': 'forged'}}),
])
def test_invalid_static_contract_fails_closed(tmp_path, mutation):
    module = host()
    doc = document()
    mutation(doc)
    with pytest.raises(module.HostPromptError):
        module.load_host_prompt(write_document(tmp_path, doc))


@pytest.mark.parametrize('size,accepted', [(8192, True), (8193, True), (12288, True), (12289, False)])
def test_raw_byte_boundaries_include_whitespace(tmp_path, size, accepted):
    module = host()
    raw = json.dumps(document(), separators=(',', ':'))
    path = write_document(tmp_path, text=raw + ' ' * (size - len(raw.encode())))
    if accepted:
        asset = module.load_host_prompt(path)
        assert asset.raw_bytes == size
        assert asset.exceeds_target == (size > 8192)
    else:
        with pytest.raises(module.HostPromptError):
            module.load_host_prompt(path)


@pytest.mark.parametrize('size,accepted', [(8192, True), (8193, False)])
def test_compact_boundary_counts_content_not_indentation(tmp_path, size, accepted):
    module = host()
    doc = document()
    raw = json.dumps(doc, ensure_ascii=False, separators=(',', ':'))
    doc[1]['content']['functions']['policy']['step1'] += 'x' * (size - len(raw.encode()))
    path = write_document(tmp_path, doc)
    if accepted:
        assert module.load_host_prompt(path).compact_bytes == size
    else:
        with pytest.raises(module.HostPromptError):
            module.load_host_prompt(path)


@pytest.mark.parametrize('depth,accepted', [(16, True), (17, False)])
def test_static_container_depth_is_explicit(tmp_path, depth, accepted):
    module = host()
    doc = document()
    # Root list / message dict / content dict / extension list = depth four.
    nested = 'leaf'
    for _ in range(depth - 3):
        nested = [nested]
    doc[0]['content']['x_depth_probe'] = nested
    path = write_document(tmp_path, doc)
    if accepted:
        assert module.load_host_prompt(path).depth == depth
    else:
        with pytest.raises(module.HostPromptError):
            module.load_host_prompt(path)


def test_bom_and_unicode_are_measured_in_raw_utf8_bytes(tmp_path):
    module = host()
    doc = document()
    doc[0]['content']['name'] = '中文 🤖'
    raw = ('\ufeff' + json.dumps(doc, ensure_ascii=False, indent=2).replace('\n', '\r\n')).encode()
    path = tmp_path / 'prompt.json'
    path.write_bytes(raw)
    asset = module.load_host_prompt(path)
    assert asset.raw_bytes == len(raw)
    assert module.parse_host_prompt(module.render_host_prompt(asset, mode='text_only', context={}))[0]['content']['name'] == '中文 🤖'


@pytest.mark.parametrize('mode,kwargs', [
    ('unknown', {}), ('heartbeat', {'soulrun_blocks': ['wrong']}),
    ('soulrun', {'heartbeat_program': '{}'}), ('heartbeat_missing', {'heartbeat_program': '{}'}),
])
def test_invalid_runtime_mode_combinations_are_rejected(tmp_path, mode, kwargs):
    module = host()
    asset = module.load_host_prompt(write_document(tmp_path))
    with pytest.raises(module.HostPromptError):
        module.render_host_prompt(asset, mode=mode, context={}, **kwargs)


def test_dump_preserves_graph_order_and_refuses_nonfinite_values():
    module = host()
    doc = document()
    assert list(module.parse_host_prompt(module.dump_host_prompt(doc))[1]['content']['aisop']['main']) == ['policy', 'end_node']
    corrupt = copy.deepcopy(doc)
    corrupt[0]['content']['params']['bad'] = float('nan')
    with pytest.raises(module.HostPromptError):
        module.dump_host_prompt(corrupt)


def test_runtime_rejects_null_extension_and_string_blocks(tmp_path):
    module = host()
    doc = document()
    doc[1]['content']['x_soulbot'] = None
    with pytest.raises(module.HostPromptError):
        module.parse_host_prompt(json.dumps(doc))
    asset = module.load_host_prompt(write_document(tmp_path))
    with pytest.raises(module.HostPromptError):
        module.render_host_prompt(asset, mode='soulrun', context={}, soulrun_blocks='not an array')


def test_scaffold_owns_the_same_asset_and_agent_description(tmp_path):
    from soulbot.templates import scaffold_agent
    from tests import thin_entry

    target = scaffold_agent('IsolatedPrompt', 'basic', tmp_path)
    assert (target / 'prompt.aisp.aisop.json').read_bytes() == ASSET.read_bytes()
    spec = importlib.util.spec_from_file_location('host_prompt_generated', target / 'agent.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.root_agent.description.startswith('IsolatedPrompt: ')
    assert module.root_agent.prompt_format == 'aisp_host'
    module.read_heartbeat_program = lambda directory: (directory / 'heartbeat.aisp.aisop.json', {'synthetic': True})
    value = json.loads(module._router_instruction(thin_entry.context(run_context={'channel': 'heartbeat'})))
    assert value[1]['content']['x_soulbot']['paths']['aiap'] == str((target / 'aiap').resolve())


@pytest.mark.parametrize('bad_asset', [None, '{broken', ' ' * 12289])
def test_missing_or_invalid_asset_fails_before_sdk_prepare(tmp_path, monkeypatch, bad_asset):
    import soulrun

    package = tmp_path / 'missing_asset'
    package.mkdir()
    source = ASSET.parent / 'agent.py'
    (package / 'agent.py').write_bytes(source.read_bytes())
    if bad_asset is not None:
        (package / ASSET.name).write_text(bad_asset, encoding='utf-8')
    calls = []
    monkeypatch.setattr(soulrun, 'run', lambda **kw: calls.append(kw))
    spec = importlib.util.spec_from_file_location('invalid_asset_entry', package / 'agent.py')
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(host().HostPromptError):
        spec.loader.exec_module(module)
    assert calls == []


def test_real_loader_failed_asset_reload_keeps_previous_snapshot(tmp_path, monkeypatch):
    from soulbot.server.agent_loader import AgentLoader
    from tests import thin_entry

    package = tmp_path / 'SnapshotAgent'
    package.mkdir()
    (package / 'agent.py').write_bytes((ASSET.parent / 'agent.py').read_bytes())
    (package / ASSET.name).write_bytes(ASSET.read_bytes())
    monkeypatch.setattr('soulbot.server.agent_loader.attach_engine_hooks', lambda agent, *a, **kw: agent)
    loader = AgentLoader(tmp_path)
    previous = loader.load_agent('SnapshotAgent')
    previous_modules = loader.owned_agent_modules('SnapshotAgent')
    context = thin_entry.context(run_context={'channel': 'heartbeat'})
    old = json.loads(previous.instruction(context))
    (package / ASSET.name).write_text('{bad', encoding='utf-8')
    transaction = loader.begin_reload('SnapshotAgent')
    try:
        with pytest.raises(host().HostPromptError):
            transaction.load()
    finally:
        transaction.rollback()
    current = json.loads(previous.instruction(context))
    old[1]['content']['x_soulbot']['context'].pop('current_time')
    current[1]['content']['x_soulbot']['context'].pop('current_time')
    assert current == old
    assert loader.owned_agent_modules('SnapshotAgent') == previous_modules
    loader.clear_agent_cache('SnapshotAgent')


def test_two_assets_render_without_cross_mutation(tmp_path):
    module = host()
    first = module.load_host_prompt(write_document(tmp_path))
    other = tmp_path / 'other'
    other.mkdir()
    changed = document()
    changed[1]['content']['functions']['policy']['step1'] = 'Other policy'
    second = module.load_host_prompt(write_document(other, changed))
    a = module.parse_host_prompt(module.render_host_prompt(first, mode='text_only', context={'key': 'A'}))
    b = module.parse_host_prompt(module.render_host_prompt(second, mode='text_only', context={'key': 'B'}))
    assert a[1]['content']['functions']['policy']['step1'] == 'Follow Host policy.'
    assert b[1]['content']['functions']['policy']['step1'] == 'Other policy'
    assert a[1]['content']['x_soulbot']['context'] == {'key': 'A'}
    assert b[1]['content']['x_soulbot']['context'] == {'key': 'B'}


def test_request_agent_name_is_bound_without_state_macros():
    module = host()
    asset = module.load_host_prompt(ASSET)
    doc = module.parse_host_prompt(module.render_host_prompt(asset, mode='text_only', context={}, agent_name='Clone中文'))
    assert doc[0]['content']['description'].startswith('Clone中文: ')
    assert '{agent_name}' not in doc[0]['content']['description']
    assert 'agent_name' not in doc[1]['content']['x_soulbot']['context']


def test_unreadable_heartbeat_is_explicit_missing_without_sdk(tmp_path):
    from tests import thin_entry

    module = thin_entry.load('host_prompt_bad_heartbeat')
    unreadable = tmp_path / 'heartbeat.aisp.aisop.json'
    unreadable.write_bytes(b'\xff')
    module._AGENT_DIR = tmp_path
    calls = thin_entry.recording(module)
    doc = json.loads(module._router_instruction(thin_entry.context(run_context={'channel': 'heartbeat'})))
    assert calls == []
    assert doc[0]['content']['params']['host_mode'] == 'heartbeat_missing'
    assert 'heartbeat' not in doc[1]['content']['x_soulbot']


def test_deep_malformed_source_is_a_host_error(tmp_path):
    module = host()
    path = write_document(tmp_path, text='[' * 1500 + '0' + ']' * 1500)
    with pytest.raises(module.HostPromptError):
        module.load_host_prompt(path)


def test_asset_read_is_bounded_before_parsing(tmp_path, monkeypatch):
    module = host()
    path = write_document(tmp_path, text=' ' * 20000)
    original = Path.open
    reads = []

    class Reader:
        def __enter__(self):
            self.stream = original(path, 'rb')
            return self

        def __exit__(self, *args):
            self.stream.close()

        def read(self, size=-1):
            reads.append(size)
            assert size == 12289
            return self.stream.read(size)

    monkeypatch.setattr(Path, 'open', lambda current, *a, **kw: Reader()
                        if current == path else original(current, *a, **kw))
    with pytest.raises(module.HostPromptError, match='raw bytes'):
        module.load_host_prompt(path)
    assert reads == [12289]


def test_runtime_numeric_overflow_is_not_accepted_as_infinity():
    module = host()
    raw = json.dumps(document()).replace('"params": {', '"x_number": 1e999, "params": {', 1)
    with pytest.raises(module.HostPromptError, match='finite'):
        module.parse_host_prompt(raw)


@pytest.mark.parametrize('kind', ['wheel', 'sdist'])
def test_real_distributions_include_the_asset(tmp_path, kind):
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'build', '--no-isolation',
                             '--' + kind, '--outdir', str(tmp_path), str(ROOT)],
                            cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    if kind == 'wheel':
        with zipfile.ZipFile(next(tmp_path.glob('*.whl'))) as archive:
            value = archive.read('soulbot/templates/basic/' + ASSET.name)
            heartbeat = archive.read('soulbot/templates/basic/heartbeat.aisp.aisop.json')
            assert 'soulbot/templates/basic/heartbeat.aisop.json' not in archive.namelist()
    else:
        with tarfile.open(next(tmp_path.glob('*.tar.gz'))) as archive:
            entry = next(item for item in archive.getmembers()
                         if item.name.endswith('/src/soulbot/templates/basic/' + ASSET.name))
            value = archive.extractfile(entry).read()
            entries = archive.getmembers()
            heartbeat_entry = next(item for item in entries
                                   if item.name.endswith('/src/soulbot/templates/basic/heartbeat.aisp.aisop.json'))
            heartbeat = archive.extractfile(heartbeat_entry).read()
            assert not any(item.name.endswith('/src/soulbot/templates/basic/heartbeat.aisop.json') for item in entries)
    assert value == ASSET.read_bytes()
    assert heartbeat == (ASSET.parent / 'heartbeat.aisp.aisop.json').read_bytes()
