"""A Windows junction must be rejected before traversing the target directory."""
import os
import subprocess
import pytest
from .test_alpha149_nested_pause import _blocks

@pytest.mark.skipif(os.name!='nt',reason='Windows NTFS junction boundary')
def test_public_junction_is_not_traversed(tmp_path):
    cache=tmp_path/'soulrun_aiap/.execution_cache/1'
    cache.mkdir(parents=True)
    private=tmp_path/'private'
    private.mkdir()
    (private/'node.01.Start.v1.txt').write_text('private text',encoding='utf-8')
    link=cache/'_public'
    quoted_link=str(link).replace("'","''")
    quoted_target=str(private).replace("'","''")
    result=subprocess.run(['powershell','-NoProfile','-Command',
        f"New-Item -ItemType Junction -Path '{quoted_link}' -Target '{quoted_target}' | Out-Null"],capture_output=True,text=True)
    if result.returncode:
        pytest.skip('junction creation unavailable: '+result.stderr[:100])
    try:
        assert link.lstat().st_file_attributes & 0x400
        assert _blocks(cache,[],with_text=True)==[]
    finally:
        # Unlink just our directory entry; never recursively remove its target.
        os.rmdir(link)
    assert (private/'node.01.Start.v1.txt').read_text('utf-8')=='private text'
