"""A03/A04: existing normalization rejects ambiguity without removing aliases."""
from copy import deepcopy

import pytest

from tests.test_aisop.test_execute_engine_choice_projection import gate, semantic, state, tree


@pytest.mark.parametrize('aliases', [
    ['AIAP', '\uff21\uff29\uff21\uff30'],
    ['AIAP', ' aiap '],
])
def test_same_option_nfkc_or_whitespace_duplicate_is_readonly_rejection(tmp_path, aliases):
    cache = state(tmp_path)
    value = semantic()
    value['options'][0]['aliases'] = aliases
    before, original = tree(tmp_path), deepcopy(value)
    with pytest.raises(ValueError):
        gate.project_choice(cache, value)
    assert tree(tmp_path) == before and value == original


def test_cross_option_normalized_alias_conflict_is_rejected(tmp_path):
    cache = state(tmp_path)
    value = semantic()
    value['options'][0]['aliases'] = ['shared']
    value['options'][1]['aliases'] = [' SHARED ']
    before, original = tree(tmp_path), deepcopy(value)
    with pytest.raises(ValueError):
        gate.project_choice(cache, value)
    assert tree(tmp_path) == before and value == original


def test_distinct_aliases_are_preserved_not_silently_removed(tmp_path):
    cache = state(tmp_path)
    value = semantic()
    value['options'][0]['aliases'] = ['detailed']
    value['options'][1]['aliases'] = ['stop']
    before, original = tree(tmp_path), deepcopy(value)
    result = gate.project_choice(cache, value)
    assert result['status'] == 'ok'
    assert [v['aliases'] for v in result['payload']['options']] == [['detailed'], ['stop']]
    assert tree(tmp_path) == before and value == original
