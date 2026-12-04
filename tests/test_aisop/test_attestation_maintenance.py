"""Maintenance evidence binds current bytes without inventing a full Creator run."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
TOOL = public_program_path('examples/simple/Soul_Agent/aiap/soulbot_aiap_creator_evolution_aiap/tool_dirs/attestation_advance.py')
RUN_ID = 'maintenance-123e4567e89b42d3a456426614174000'
CHECKS = ('governance_hash', 'code_trust', 'targeted_regression')


@pytest.fixture
def tool():
    spec = importlib.util.spec_from_file_location('attestation_maintenance_test', TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path, value, newline='\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2) + '\n').replace('\n', newline).encode())


def receipt(root, relative):
    raw = (root / relative).read_bytes()
    return {'path': relative, 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}


@pytest.fixture
def package(tmp_path):
    root = tmp_path / 'program'
    root.mkdir()
    historical = ['1.21.0', '1.21.1', '1.21.2', '1.21.3', '1.22.0', '1.22.1', '1.22.2']
    chain = {}
    for i, version in enumerate(historical):
        chain['v' + version] = {
            'version': 'v' + version,
            'from': 'v' + historical[i - 1] if i else None,
            'governance_hash': str(i + 1) * 64,
            'pipeline_run_id': 'historic-creator-run', 'all_pass': True,
        }
    baseline = {
        'version': '1.23.0', 'governance_hash': 'a' * 64,
        'pipeline_run_id': 'historic-creator-run',
        'weighted_score': 4.8169, 'grade': 'S',
        'three_dim_test': {'score_provenance': {'measured_at_version': '1.22.0'}},
        'attestation_chain': chain, 'attestation_chain_length': len(chain),
    }
    write_json(root / 'quality_baseline.json', baseline)
    write_json(root / 'main.aisop.json', [{'role': 'system', 'content': {
        'tool_dirs': [{'path': 'tool_dirs/'}, {'path': 'helpers/'}],
    }}])
    write_json(root / 'second.aisop.json', {'fixture': True})
    for relative in ('tool_dirs/writer.py', 'tool_dirs/nested/data.txt', 'helpers/other.py'):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# synthetic maintenance fixture\n', encoding='utf-8')
    write_json(root / 'mcp_tools/mcp_server.json', {'file_hashes': {}, 'server_enabled': False})
    reports = []
    for check in CHECKS:
        relative = f'maintenance_evidence/reports/{check}.json'
        write_json(root / relative, {
            'check': check, 'status': 'PASS', 'version': baseline['version'],
            'governance_hash': baseline['governance_hash'], 'maintenance_run_id': RUN_ID,
            'details': {'fixture': 'Synthetic report for deterministic unit tests.'},
        })
        reports.append(relative)
    files = ['main.aisop.json', 'second.aisop.json', 'tool_dirs/writer.py',
             'tool_dirs/nested/data.txt', 'helpers/other.py', 'mcp_tools/mcp_server.json', *reports]
    evidence = {
        'schema_version': '1.0', 'scope': 'governance_metadata_alignment',
        'version': baseline['version'], 'governance_hash': baseline['governance_hash'],
        'created_at': datetime.now(timezone.utc).isoformat(), 'maintenance_run_id': RUN_ID,
        'full_evaluation': 'NOT_PERFORMED', 'full_pipeline_completed': False,
        'quality_claim': 'NOT_REASSESSED',
        'files': [receipt(root, relative) for relative in files],
        'checks': [{'name': check, 'status': 'PASS', 'report_path': relative}
                   for check, relative in zip(CHECKS, reports, strict=True)],
    }
    write_json(root / 'maintenance_evidence/current.json', evidence)
    return root, evidence, baseline


def advance(tool, root, path='maintenance_evidence/current.json'):
    assert callable(getattr(tool, 'advance_maintenance', None)), 'Maintenance requires an explicit evidence-aware API.'
    report = {}
    code = tool.advance_maintenance(str(root / 'quality_baseline.json'), path, report)
    return code, report


def verify(tool, root):
    report = {}
    code = tool.verify(str(root / 'quality_baseline.json'), report, readback=False)
    return code, report


def baseline(root):
    return json.loads((root / 'quality_baseline.json').read_text(encoding='utf-8'))


def test_maintenance_adds_only_a_scoped_record_and_preserves_history(tool, package):
    root, evidence, before = package
    code, report = advance(tool, root)
    assert code == 0, report
    after = baseline(root)
    entry = after['attestation_chain'].pop('v1.23.0')
    after['attestation_chain_length'] -= 1
    assert after == before
    assert entry['kind'] == 'maintenance'
    assert entry['all_pass'] is False and entry['pipeline_run_id'] is None
    assert entry['full_pipeline_completed'] is False
    assert entry['full_evaluation'] == 'NOT_PERFORMED'
    assert entry['quality_claim'] == 'NOT_REASSESSED'
    assert entry['maintenance_run_id'] == evidence['maintenance_run_id']
    assert entry['from'] == 'v1.22.2'
    assert report['verification_scope'] == 'governance_metadata_alignment'
    assert report['full_evaluation'] == 'NOT_PERFORMED'
    code, report = verify(tool, root)
    assert code == 0, report
    assert report['verification_scope'] == 'governance_metadata_alignment'
    assert report['full_evaluation'] == 'NOT_PERFORMED'


def test_crlf_and_raw_historical_entry_blocks_are_preserved(tool, package):
    root, _, before = package
    path = root / 'quality_baseline.json'
    write_json(path, before, newline='\r\n')
    raw_before = path.read_bytes()
    assert advance(tool, root)[0] == 0
    raw_after = path.read_bytes()
    assert raw_after.count(b'\n') == raw_after.count(b'\r\n')
    for key, entry in before['attestation_chain'].items():
        block = '\r\n'.join('  ' + line for line in
                              json.dumps({key: entry}, indent=2).splitlines()[1:-1]).encode()
        assert block in raw_before and block in raw_after


def test_identical_evidence_replay_is_idempotent_without_writing(tool, package):
    root, _, _ = package
    assert advance(tool, root)[0] == 0
    path = root / 'quality_baseline.json'
    raw, stamp = path.read_bytes(), path.stat().st_mtime_ns
    code, report = advance(tool, root)
    assert code == 0 and report['maintenance_already_current'] is True
    assert path.read_bytes() == raw and path.stat().st_mtime_ns == stamp


def test_utf8_bom_baseline_is_preserved_and_read_only_verify_accepts_it(tool, package):
    root, _, _ = package
    path = root / 'quality_baseline.json'
    path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
    assert advance(tool, root)[0] == 0
    assert path.read_bytes().startswith(b'\xef\xbb\xbf')
    before = path.read_bytes()
    assert verify(tool, root)[0] == 0
    assert path.read_bytes() == before


@pytest.mark.parametrize('field,value', [
    ('version', '1.22.0'), ('governance_hash', 'b' * 64),
    ('scope', 'full_creator_quality'), ('schema_version', '2.0'),
    ('created_at', '2026-11-04T12:00:00'), ('maintenance_run_id', 'historic-creator-run'),
    ('created_at', '2026-11-04T12+00:00'), ('created_at', '2026-11-04T12:00:00+08:00'),
    ('created_at', '2999-11-04T12:00:00Z'),
    ('all_pass', True), ('pipeline_run_id', 'historic-creator-run'),
    ('full_pipeline_completed', True), ('full_evaluation', 'PASS'), ('quality_claim', 'MEASURED'),
])
def test_invalid_evidence_never_rewrites_baseline(tool, package, field, value):
    root, evidence, _ = package
    evidence[field] = value
    write_json(root / 'maintenance_evidence/current.json', evidence)
    before = (root / 'quality_baseline.json').read_bytes()
    code, report = advance(tool, root)
    assert code == 1, report
    assert (root / 'quality_baseline.json').read_bytes() == before


@pytest.mark.parametrize('mutation', ['missing_required_file', 'duplicate_file', 'wrong_sha', 'wrong_bytes',
                                   'traversal', 'absolute', 'backslash', 'mutable_baseline', 'self_receipt',
                                   'missing_check', 'failed_check', 'mutable_baseline_case_alias',
                                   'self_receipt_case_alias'])
def test_invalid_files_and_checks_fail_closed(tool, package, mutation):
    root, evidence, _ = package
    if mutation == 'missing_required_file':
        evidence['files'] = [item for item in evidence['files'] if item['path'] != 'helpers/other.py']
    elif mutation == 'duplicate_file':
        evidence['files'].append(deepcopy(evidence['files'][0]))
    elif mutation == 'wrong_sha':
        evidence['files'][0]['sha256'] = '0' * 64
    elif mutation == 'wrong_bytes':
        evidence['files'][0]['bytes'] = True
    elif mutation in ('traversal', 'absolute', 'backslash'):
        evidence['files'][0]['path'] = {
            'traversal': '../outside.json', 'absolute': 'C:/outside.json', 'backslash': 'tool_dirs\\writer.py',
        }[mutation]
    elif mutation == 'mutable_baseline':
        evidence['files'].append(receipt(root, 'quality_baseline.json'))
    elif mutation == 'self_receipt':
        evidence['files'].append(receipt(root, 'maintenance_evidence/current.json'))
    elif mutation in ('mutable_baseline_case_alias', 'self_receipt_case_alias'):
        alias = 'QUALITY_BASELINE.JSON' if mutation == 'mutable_baseline_case_alias' else 'MAINTENANCE_EVIDENCE/CURRENT.JSON'
        if not (root / alias).is_file():
            pytest.skip('Filesystem is case sensitive.')
        evidence['files'].append(receipt(root, alias))
    elif mutation == 'missing_check':
        evidence['checks'].pop()
    else:
        evidence['checks'][0]['status'] = 'FAIL'
    write_json(root / 'maintenance_evidence/current.json', evidence)
    before = (root / 'quality_baseline.json').read_bytes()
    code, report = advance(tool, root)
    assert code == 1, report
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_report_must_really_report_pass_for_this_maintenance_run(tool, package):
    root, evidence, _ = package
    path = evidence['checks'][0]['report_path']
    report = json.loads((root / path).read_text(encoding='utf-8'))
    report['status'] = 'FAIL'
    write_json(root / path, report)
    evidence['files'] = [receipt(root, item['path']) for item in evidence['files']]
    write_json(root / 'maintenance_evidence/current.json', evidence)
    assert advance(tool, root)[0] == 1


def test_unlisted_tool_file_cannot_be_hidden_by_a_pass_label(tool, package):
    root, _, _ = package
    (root / 'tool_dirs/unlisted.py').write_text('# changed executable surface\n', encoding='utf-8')
    assert advance(tool, root)[0] == 1


@pytest.mark.parametrize('relative', ['AIAP.md', 'AIAP_cn.md', 'agent_card.json', 'CHANGELOG.md'])
def test_existing_governance_carrier_cannot_be_omitted(tool, package, relative):
    root, _, _ = package
    (root / relative).write_text('Synthetic governance carrier.\n', encoding='utf-8')
    before = (root / 'quality_baseline.json').read_bytes()
    assert advance(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


@pytest.mark.parametrize('relative', ['AIAP.md', 'AIAP_cn.md', 'agent_card.json', 'CHANGELOG.md'])
def test_bound_governance_carrier_tampering_is_detected(tool, package, relative):
    root, evidence, _ = package
    carrier = root / relative
    carrier.write_text('Synthetic original governance carrier.\n', encoding='utf-8')
    evidence['files'].append(receipt(root, relative))
    write_json(root / 'maintenance_evidence/current.json', evidence)
    assert advance(tool, root)[0] == 0
    before = (root / 'quality_baseline.json').read_bytes()
    carrier.write_text('Changed governance carrier.\n', encoding='utf-8')
    assert verify(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_duplicate_json_keys_are_rejected_without_writing(tool, package):
    root, _, _ = package
    path = root / 'maintenance_evidence/current.json'
    path.write_bytes(path.read_bytes().replace(b'"scope":', b'"scope": "ambiguous", "scope":', 1))
    before = (root / 'quality_baseline.json').read_bytes()
    assert advance(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_new_maintenance_identity_cannot_reuse_an_old_recorded_identity(tool, package):
    root, _, _ = package
    data = baseline(root)
    data['attestation_chain']['v1.22.2']['maintenance_run_id'] = RUN_ID
    write_json(root / 'quality_baseline.json', data)
    before = (root / 'quality_baseline.json').read_bytes()
    assert advance(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


@pytest.mark.parametrize('relative', ['maintenance_evidence/current.json', 'tool_dirs/writer.py',
                                    'mcp_tools/mcp_server.json'])
def test_verify_rechecks_evidence_and_artifact_bytes_without_writing(tool, package, relative):
    root, _, _ = package
    assert advance(tool, root)[0] == 0
    before = (root / 'quality_baseline.json').read_bytes()
    target = root / relative
    target.write_bytes(target.read_bytes() + b'\n')
    assert verify(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_missing_evidence_is_rejected_on_advance_and_verify(tool, package):
    root, _, _ = package
    assert advance(tool, root, 'maintenance_evidence/missing.json')[0] == 1
    assert advance(tool, root)[0] == 0
    (root / 'maintenance_evidence/current.json').unlink()
    assert verify(tool, root)[0] == 1


@pytest.mark.parametrize('field,value', [('all_pass', True), ('all_pass', 0),
                                       ('pipeline_run_id', 'historic-creator-run'),
                                       ('quality_claim', 'MEASURED'), ('full_evaluation', 'PASS'),
                                       ('kind', 'full'), ('kind', None)])
def test_maintenance_record_cannot_be_promoted_to_full_quality(tool, package, field, value):
    root, _, _ = package
    assert advance(tool, root)[0] == 0
    data = baseline(root)
    data['attestation_chain']['v1.23.0'][field] = value
    write_json(root / 'quality_baseline.json', data)
    assert verify(tool, root)[0] == 1
    before = (root / 'quality_baseline.json').read_bytes()
    assert tool.advance(str(root / 'quality_baseline.json'), {}) == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


@pytest.mark.parametrize('mutation', ['old_entry', 'scores', 'top_pipeline_id'])
def test_verify_detects_drift_of_the_preserved_old_baseline(tool, package, mutation):
    root, _, _ = package
    assert advance(tool, root)[0] == 0
    data = baseline(root)
    if mutation == 'old_entry':
        data['attestation_chain']['v1.22.2']['pipeline_run_id'] = 'rewritten-history'
    elif mutation == 'scores':
        data['weighted_score'] = 5.0
    else:
        data['pipeline_run_id'] = RUN_ID
    write_json(root / 'quality_baseline.json', data)
    assert verify(tool, root)[0] == 1


def test_default_advance_cannot_upgrade_a_current_maintenance_entry(tool, package):
    root, _, _ = package
    assert advance(tool, root)[0] == 0
    path = root / 'quality_baseline.json'
    before = path.read_bytes()
    assert tool.advance(str(path), {}) == 1
    assert path.read_bytes() == before


def test_existing_current_full_entry_is_not_overwritten(tool, package):
    root, _, _ = package
    data = baseline(root)
    data['attestation_chain']['v1.23.0'] = {'version': 'v1.23.0', 'all_pass': True}
    data['attestation_chain_length'] += 1
    write_json(root / 'quality_baseline.json', data)
    before = (root / 'quality_baseline.json').read_bytes()
    assert advance(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_changed_evidence_path_or_bytes_cannot_rewrite_a_sealed_maintenance_record(tool, package):
    root, _, _ = package
    assert advance(tool, root)[0] == 0
    before = (root / 'quality_baseline.json').read_bytes()
    old = root / 'maintenance_evidence/current.json'
    (root / 'maintenance_evidence/alternate.json').write_bytes(old.read_bytes())
    assert advance(tool, root, 'maintenance_evidence/alternate.json')[0] == 1
    old.write_bytes(old.read_bytes() + b'\n')
    assert advance(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_symlink_artifact_is_not_followed(tool, package, tmp_path):
    root, evidence, _ = package
    outside = tmp_path / 'outside.py'
    outside.write_text('# outside target\n', encoding='utf-8')
    link = root / 'tool_dirs/link.py'
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip('Creating symlinks is unavailable on this platform.')
    evidence['files'].append(receipt(root, 'tool_dirs/link.py'))
    write_json(root / 'maintenance_evidence/current.json', evidence)
    assert advance(tool, root)[0] == 1


def test_hardlink_to_the_mutable_baseline_cannot_be_a_file_receipt(tool, package):
    root, evidence, _ = package
    link = root / 'tool_dirs/baseline_alias.json'
    try:
        link.hardlink_to(root / 'quality_baseline.json')
    except OSError:
        pytest.skip('Creating hardlinks is unavailable on this platform.')
    evidence['files'].append(receipt(root, 'tool_dirs/baseline_alias.json'))
    write_json(root / 'maintenance_evidence/current.json', evidence)
    before = (root / 'quality_baseline.json').read_bytes()
    assert advance(tool, root)[0] == 1
    assert (root / 'quality_baseline.json').read_bytes() == before


def test_cli_maintenance_and_verify_modes_are_mutually_exclusive(package):
    root, _, _ = package
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-B', str(TOOL), '--program_dir', str(root),
                             '--maintenance-evidence', 'maintenance_evidence/current.json'],
                            capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report['verification_scope'] == 'governance_metadata_alignment'
    assert report['full_evaluation'] == 'NOT_PERFORMED'
    before = (root / 'quality_baseline.json').read_bytes()
    result = subprocess.run([sys.executable, '-B', str(TOOL), '--program_dir', str(root),
                             '--verify-only', '--maintenance-evidence', 'maintenance_evidence/current.json'],
                            capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 2
    assert (root / 'quality_baseline.json').read_bytes() == before
