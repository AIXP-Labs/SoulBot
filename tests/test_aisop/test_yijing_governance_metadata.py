"""Check current MCP metadata against AISOP canonical v1.0 and actual tool bytes.

The canonical digest covers AISOP documents only. Tool digests in the MCP
manifest are checked separately; a manifest reference is not a byte signature.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
PACKAGES = (
    public_program_path('examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap'),
    ROOT / 'examples/simple/aiap_store/soulbot_yijing_divination_aiap',
)
if os.environ.get('SOULBOT_STORAGE_STAGE'):
    PACKAGES = tuple(Path(os.environ['SOULBOT_STORAGE_STAGE']) / name for name in ('active', 'stock'))


def _canonical_program_digest(package: Path) -> str:
    """Independently implement the documented canonical v1.0 wire format."""
    documents = sorted(package.glob('*.aisop.json'), key=lambda path: path.name)
    assert documents, 'CANONICAL_PROGRAM_DOCUMENTS_MISSING'
    chunks = [json.dumps(json.loads(path.read_text(encoding='utf-8')),
                         ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
              for path in documents]
    return hashlib.sha256(b'\x1e'.join(chunks)).hexdigest()


def _assert_current_mcp_metadata(package: Path) -> None:
    manifest = json.loads((package / 'mcp_tools/mcp_server.json').read_text(encoding='utf-8'))
    assert manifest['governance']['governance_hash_canonical_version'] == '1.0'
    expected = _canonical_program_digest(package)
    assert manifest['governance']['governance_hash'] == expected, (
        f'MCP_GOVERNANCE_HASH_MISMATCH:{package.name}:expected={expected}'
    )
    assert manifest['file_hashes'], 'MCP_FILE_HASHES_MISSING'
    for name, receipt in manifest['file_hashes'].items():
        raw = (package / name).read_bytes()
        assert receipt['sha256'] == hashlib.sha256(raw).hexdigest(), f'MCP_FILE_HASH_MISMATCH:{name}'
        assert receipt['bytes'] == len(raw), f'MCP_FILE_SIZE_MISMATCH:{name}'


@pytest.mark.parametrize('package', PACKAGES, ids=['active', 'stock'])
def test_yijing_mcp_governance_and_tool_manifest_match_current_files(package: Path) -> None:
    _assert_current_mcp_metadata(package)


def _clean_package_fixture(package: Path, target: Path) -> Path:
    """Stage only declared sources; never copy live history, memory or env files."""
    target.mkdir()
    for path in package.glob('*.aisop.json'):
        shutil.copyfile(path, target / path.name)
    manifest = json.loads((package / 'mcp_tools/mcp_server.json').read_text(encoding='utf-8'))
    for name in manifest['file_hashes']:
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(package / name, path)
    manifest['governance']['governance_hash'] = _canonical_program_digest(target)
    (target / 'mcp_tools').mkdir()
    (target / 'mcp_tools/mcp_server.json').write_text(json.dumps(manifest), encoding='utf-8')
    _assert_current_mcp_metadata(target)
    return target


@pytest.mark.parametrize('package', PACKAGES, ids=['active', 'stock'])
@pytest.mark.parametrize('changed,error', [
    ('program_body', 'MCP_GOVERNANCE_HASH_MISMATCH'),
    ('manifest_governance', 'MCP_GOVERNANCE_HASH_MISMATCH'),
    ('manifest_file_hash', 'MCP_FILE_HASH_MISMATCH'),
    ('manifest_file_size', 'MCP_FILE_SIZE_MISMATCH'),
])
def test_yijing_governance_check_rejects_changed_program_or_manifest(
    package: Path, tmp_path: Path, changed: str, error: str
) -> None:
    staged = _clean_package_fixture(package, tmp_path / 'program')
    if changed == 'program_body':
        path = staged / 'main.aisop.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        document[0]['content']['description'] += '\nSynthetic unapproved body change.'
    else:
        path = staged / 'mcp_tools/mcp_server.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        if changed == 'manifest_governance':
            document['governance']['governance_hash'] = '0' * 64
        elif changed == 'manifest_file_hash':
            document['file_hashes']['tool_dirs/save_record.py']['sha256'] = '0' * 64
        else:
            document['file_hashes']['tool_dirs/save_record.py']['bytes'] += 1
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(AssertionError, match=error):
        _assert_current_mcp_metadata(staged)
