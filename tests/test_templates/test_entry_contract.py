"""The active entry contract must be strict without a private pilot fixture."""

from pathlib import Path

import pytest

import tests.agent_entry_contract as contract

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def entry_root(tmp_path):
    content = (ROOT / "src/soulbot/templates/basic/agent.py").read_bytes()
    for relative in (
        "src/soulbot/templates/basic/agent.py",
        "examples/simple/Soul_Agent/agent.py",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        (path.parent / 'prompt.aisp.aisop.json').write_bytes(
            (ROOT / 'src/soulbot/templates/basic/prompt.aisp.aisop.json').read_bytes())
    return tmp_path


def test_active_entry_contract_needs_no_private_pilot(entry_root):
    assert not (entry_root / "pilot_agents").exists()
    contract.assert_backend_entry_copies(entry_root)


@pytest.mark.parametrize("side", ["src/soulbot/templates/basic", "examples/simple/Soul_Agent"])
def test_required_entry_missing_still_fails(entry_root, side):
    (entry_root / side / "agent.py").unlink()
    with pytest.raises(FileNotFoundError):
        contract.assert_backend_entry_copies(entry_root)


@pytest.mark.parametrize("side", ["src/soulbot/templates/basic", "examples/simple/Soul_Agent"])
def test_required_entry_drift_still_fails(entry_root, side):
    path = entry_root / side / "agent.py"
    path.write_bytes(path.read_bytes() + b"\n# synthetic entry drift\n")
    with pytest.raises(AssertionError):
        contract.assert_backend_entry_copies(entry_root)


def test_generated_entry_drift_still_fails(entry_root, monkeypatch):
    original = contract.scaffold_agent

    def drifted_scaffold(*args, **kwargs):
        fresh = original(*args, **kwargs)
        path = fresh / "agent.py"
        path.write_bytes(path.read_bytes() + b"\n# synthetic generated drift\n")
        return fresh

    monkeypatch.setattr(contract, "scaffold_agent", drifted_scaffold)
    with pytest.raises(AssertionError):
        contract.assert_backend_entry_copies(entry_root)
