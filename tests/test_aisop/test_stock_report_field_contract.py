"""Stock report contracts; use STOCK_PACKAGE_ROOT to test an isolated release."""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from jsonschema import Draft202012Validator, ValidationError

from tests.public_programs import public_program_path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path(os.environ.get('STOCK_PACKAGE_ROOT',
    public_program_path('examples/simple/Soul_Agent/aiap/soulbot_stock_analyzer_aiap')))


def read(name):
    return json.loads((PACKAGE / name).read_text(encoding='utf-8'))


def functions(name):
    return read(name)[1]['content']['functions']


def schema():
    return read('analysis.aisop.json')[0]['content']['json_schema']['properties'][
        'analysis_report']['properties']['fundamental_summary']


def partial():
    return {'pe': None, 'eps': 3.0, 'revenue_growth': '5%', 'rating': None,
            'field_issues': [{'field': 'pe', 'code': 'UNRESOLVED_SOURCE_CONFLICT',
                              'source_ids': ['S1', 'S2'],
                              'evidence_refs': ['input:FundamentalAnalysis@1#output.valuation'],
                              'detail': 'Synthetic fixture: conflicting PE values.'}]}


def test_report_entry_requires_real_analysis_but_not_an_undeclared_wrapper():
    text = functions('analysis.aisop.json')['GenerateReport']['step1']
    assert 'Required: stock_symbol, analysis_type, analysis_results.' not in text
    assert 'COMMITTED_ANALYSIS_INPUTS' in text
    assert 'At least one analysis node executed' in text
    # v2.4.0 C1 (04 series doc 289, instruction 1): Required lists field names only; the precondition it used to carry
    # ("readable committed output from at least one executed analysis node") is stated in the COMMITTED_ANALYSIS_INPUTS paragraph.
    required = text.split('Required: ', 1)[1].split('. ', 1)[0]
    assert [name.strip() for name in required.split(',')] == ['stock_symbol', 'analysis_type']
    committed = text.split('COMMITTED_ANALYSIS_INPUTS', 1)[1].split(' | ', 1)[0]
    assert '本步的前提是「至少一个已执行分析节点的已提交输出可读」' in committed


@pytest.mark.parametrize('field', ['pe', 'eps', 'revenue_growth', 'rating'])
def test_unavailable_metrics_are_individually_nullable(field):
    assert 'null' in schema()['properties'][field]['type']


@pytest.mark.parametrize('value', [None, {}, partial(),
    {'pe': 10.0, 'eps': 2.0, 'revenue_growth': '8%', 'rating': 'good'},
    {'pe': None, 'eps': None, 'revenue_growth': None, 'rating': None},
    {'pe': -2.5, 'eps': -1.0, 'revenue_growth': '-10%', 'rating': None}])
def test_valid_old_and_partial_summaries(value):
    Draft202012Validator(schema()).validate(value)


@pytest.mark.parametrize('value', [{'pe': 'unknown'}, {'eps': True},
    {'revenue_growth': {}}, {'rating': 3}, {'field_issues': 'PE conflict'},
    {'field_issues': [{'field': 'pe', 'code': 'UNRESOLVED_SOURCE_CONFLICT'}]},
    {'field_issues': [{'field': 'wrong', 'code': 'MISSING_DATA', 'source_ids': [],
                       'evidence_refs': [], 'detail': 'invalid field'}]},
    {'field_issues': [{'field': 'pe', 'code': 'MADE_UP', 'source_ids': [],
                       'evidence_refs': [], 'detail': 'invalid issue code'}]}])
def test_invalid_shapes_do_not_pass_module_schema(value):
    with pytest.raises(ValidationError):
        Draft202012Validator(schema()).validate(value)


@pytest.mark.parametrize('filename,node,field', [
    ('analysis.aisop.json', 'FundamentalAnalysis', 'constraints'),
    ('analysis.aisop.json', 'GenerateReport', 'step4'),
    ('main.aisop.json', 'DelegateAnalysis', 'step2'),
    ('main.aisop.json', 'SaveHistory', 'step1')])
def test_producer_report_consumer_and_history_share_field_contract(filename, node, field):
    text = functions(filename)[node][field]
    assert 'FIELD_LOCAL_AVAILABILITY' in text and 'field_issues' in text


@pytest.mark.parametrize('name', ['main.aisop.json', 'analysis.aisop.json', 'features.aisop.json'])
def test_module_schema_readability_and_current_identity(name):
    data = read(name)
    version = read('agent_card.json')['version']
    assert data[0]['content']['version'] == version
    assert f'v{version}' in data[0]['content']['name']
    assert (PACKAGE / name).read_bytes() == (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    Draft202012Validator.check_schema(data[0]['content']['json_schema'])
    assert 'SoulBot-StockAnalyzer/2.3.7' not in json.dumps(data)


def test_signature_tool_identity_matches_package_without_resigning_history():
    tree = ast.parse((PACKAGE / 'python_tools/sign_disclosure.py').read_text(encoding='utf-8'))
    constants = {n.targets[0].id: ast.literal_eval(n.value)
                 for n in tree.body if isinstance(n, ast.Assign)
                 and isinstance(n.targets[0], ast.Name)
                 and n.targets[0].id in {'TOOL_VERSION', 'CLAIM_GENERATOR'}}
    version = read('agent_card.json')['version']
    assert constants == {'TOOL_VERSION': version, 'CLAIM_GENERATOR': f'SoulBot-StockAnalyzer/{version}'}


def test_manual_patch_does_not_claim_a_new_quality_measurement():
    quality = read('quality_baseline.json')
    release = quality['evolution_history']['v2.3.8']
    assert release['measured'] is False
    assert release['changes'] == len(release['level_b']) + len(release['level_c'])
    if quality['version'] == '2.3.8':
        assert quality['three_dim_test']['measured_this_cycle'] is False
        assert quality['three_dim_test']['measured_at_version'] == '2.3.7'
        assert quality['release_assessment']['creator_pipeline'] == 'NOT_RUN'
        assert quality['release_assessment']['provider_live'] == 'NOT_RUN'


@pytest.mark.parametrize('fundamentals', [partial(), None,
    {'pe': 10, 'eps': 2, 'revenue_growth': '5%', 'rating': 'good'}])
def test_history_cli_keeps_partial_full_and_etf_values(tmp_path, fundamentals):
    package = tmp_path / 'stock'
    tools = package / 'python_tools'
    tools.mkdir(parents=True)
    tool = tools / 'persist_stock_artifact.py'
    shutil.copy2(PACKAGE / 'python_tools' / tool.name, tool)
    source = package / '_tmp_history.json'
    payload = {'analysis_type': 'etf' if fundamentals is None else 'full',
               'fundamental_summary': fundamentals, 'overall_rating': None}
    source.write_text(json.dumps(payload), encoding='utf-8')
    result = subprocess.run([sys.executable, '-B', str(tool), '--kind', 'history',
                             '--symbol=TEST', '--payload-file=' + str(source)],
                            capture_output=True, encoding='utf-8', timeout=20,
                            env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)
    saved = Path(receipt['path'])
    value = json.loads(saved.read_text(encoding='utf-8'))
    for key, expected in payload.items():
        assert value[key] == expected
    assert hashlib.sha256(saved.read_bytes()).hexdigest() == receipt['sha256']
    assert not source.exists()
