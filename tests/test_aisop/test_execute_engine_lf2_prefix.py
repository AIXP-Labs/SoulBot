"""Next-segment LF2 ownership preserves canonical content and historical gates."""
import json

import pytest

from tests.test_aisop.test_execute_engine_cache361_hardening import _business_block, _ready_cache, observer
from tests.test_aisop.test_execute_engine_cache382_boundary_provenance import _boundary, _direct_index, _human_block


def candidate(kind):
    text = _business_block().rstrip('\n')
    if kind == 'engine':
        text = text.replace('━━━━━━━━━━ [1/1] Start ━━━━━━━━━━', '═══ [engine] Router.cache-setup ═══')
        text = text.replace('[1/1] Start PASS', '[engine] Router.cache-setup PASS')
        text = text.replace('━━━━━━━━━━ end [1/1] Start ━━━━━━━━━━', '═══ end [engine] Router.cache-setup ═══')
        text = text.replace('**Node Message:**\n\nN/A\n\n', '')
    return text


def validate(text, kind, root):
    if kind == 'engine':
        return observer.validate_engine_block_text(text, 'Router.cache-setup', cache_dir=root)
    return observer.validate_business_block_text(text, 'Start', cache_dir=root)


@pytest.mark.parametrize('kind', ['business', 'engine'])
@pytest.mark.parametrize('version,prefix,expected', [
    ('6.21.19', '', True), ('6.21.19', '\n\n', False),
    ('6.21.20', '', True), ('6.21.20', '\n\n', True),
    ('6.21.20', '\n', False), ('6.21.20', '\n\n\n', False),
    ('6.21.20', ' \n\n', False), ('6.21.20', 'narration\n\n', False),
    ('6.21.20', '\ufeff\n\n', False), ('6.21.20', '\r\n\r\n', False),
])
def test_candidate_prefix_is_exact_versioned_and_read_only(tmp_path, kind, version, prefix, expected):
    _ready_cache(tmp_path)
    path = tmp_path / '_index.json'
    index = json.loads(path.read_bytes())
    index['engine_version'] = version
    path.write_text(json.dumps(index), encoding='utf-8')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    text = prefix + candidate(kind)
    original = text.encode()
    result = validate(text, kind, tmp_path)
    assert (result['status'] == 'PASS') == expected, result
    assert result['mutates_public_text'] is False
    assert text.encode() == original
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize('kind', ['business', 'engine'])
@pytest.mark.parametrize('edit', ['missing_ag', 'missing_guard', 'extra_text', 'double_block'])
def test_prefix_never_excuses_bad_content(tmp_path, kind, edit):
    _ready_cache(tmp_path)
    p = tmp_path / '_index.json'
    index = json.loads(p.read_bytes())
    index['engine_version'] = '6.21.20'
    p.write_text(json.dumps(index), encoding='utf-8')
    text = candidate(kind)
    if edit == 'missing_ag':
        text = text.replace('**Axiom Governance:**', '**Other:**')
    elif edit == 'missing_guard':
        text = text[:-5]
    elif edit == 'extra_text':
        text += '\nextra'
    else:
        text += '\n\n' + text
    assert validate('\n\n' + text, kind, tmp_path)['status'] == 'FAIL'


def test_prefix_never_excuses_report_rewrite(tmp_path):
    _ready_cache(tmp_path)
    p = tmp_path / '_index.json'
    index = json.loads(p.read_bytes())
    index['engine_version'] = '6.21.20'
    p.write_text(json.dumps(index), encoding='utf-8')
    text = '\n\n' + _business_block(report='Different result.')
    result = validate(text, 'business', tmp_path)
    assert result['status'] == 'FAIL'
    assert result['report_fidelity']['status'] != 'PASS'


@pytest.mark.parametrize('channel', ['thought', 'message'])
@pytest.mark.parametrize('gap,valid', [('', False), ('\n\n', True)])
def test_l2b_observes_next_part_owned_gap_without_repair(tmp_path, channel, gap, valid):
    _direct_index(tmp_path)
    p = tmp_path / '_index.json'
    index = json.loads(p.read_bytes())
    index['engine_version'] = '6.21.20'
    p.write_text(json.dumps(index), encoding='utf-8')
    previous = 'Visible prior segment.'
    following = gap + _human_block()
    visible = previous + following
    message = visible if channel == 'message' else following
    original = visible.encode()
    result = observer.observe_persisted_response(tmp_path, message, entry_observation_text=visible,
        message_boundaries=_boundary(message, visible, [
            {'channel': channel, 'start': 0, 'end': len(previous)},
            {'channel': 'message', 'start': len(previous), 'end': len(visible)}]))
    codes = [c for event in result.get('boundary_evidence', []) for c in event['codes']]
    assert ('HUMAN_OUTPUT_OPENING_GUARD_NOT_STANDALONE' not in codes) == valid
    assert visible.encode() == original


@pytest.mark.parametrize('kind', ['business', 'engine'])
def test_missing_or_invalid_authority_cannot_enable_prefix(tmp_path, kind):
    p = tmp_path / '_index.json'
    for raw in ('{}', '{broken', '[]'):
        p.write_text(raw, encoding='utf-8')
        assert validate('\n\n' + candidate(kind), kind, tmp_path)['status'] == 'FAIL'
