"""Scaffolding must create public defaults without replacing local configuration."""
from __future__ import annotations

import os
from importlib.resources import files
from pathlib import Path
import stat

import pytest

from soulbot.templates import generate_agent_env, scaffold_agent


ROOT = Path(__file__).resolve().parents[2]
NAMES = (".env", ".env.example")
SYNTHETIC_CODEX_ENV = b"CODEX_CLI=true\nCLAUDE_CLI=false\n# synthetic local config\n"


def _defaults() -> bytes:
    return files("soulbot.templates").joinpath("default.env.example").read_bytes()


@pytest.mark.parametrize("existing", [(".env",), (".env.example",), NAMES], ids=["env", "example", "both"])
def test_refuses_existing_files_without_rewriting_or_creating_the_other(tmp_path, existing):
    target = tmp_path / "agent"
    target.mkdir()
    expected = {}
    for name in existing:
        body = SYNTHETIC_CODEX_ENV if name == ".env" else b"# synthetic custom public example\n"
        (target / name).write_bytes(body)
        expected[name] = body

    with pytest.raises(FileExistsError):
        generate_agent_env(target)

    assert set(path.name for path in target.iterdir()) == set(existing)
    assert {name: (target / name).read_bytes() for name in existing} == expected


@pytest.mark.parametrize("name", NAMES)
def test_refuses_existing_directory_before_creating_the_other(tmp_path, name):
    target = tmp_path / "agent"
    target.mkdir()
    collision = target / name
    collision.mkdir()
    marker = collision / "marker.txt"
    marker.write_bytes(b"synthetic directory contents\n")

    with pytest.raises(FileExistsError):
        generate_agent_env(target)

    assert list(target.iterdir()) == [collision]
    assert collision.is_dir()
    assert marker.read_bytes() == b"synthetic directory contents\n"


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("kind", ["file", "directory", "dangling"])
def test_refuses_existing_symlink_without_following_or_creating_the_other(tmp_path, name, kind):
    target = tmp_path / "agent"
    target.mkdir()
    outside = tmp_path / "link_destination"
    if kind == "file":
        outside.write_bytes(SYNTHETIC_CODEX_ENV)
    elif kind == "directory":
        outside.mkdir()
        (outside / "marker.txt").write_bytes(b"synthetic directory contents\n")
    collision = target / name
    try:
        collision.symlink_to(outside, target_is_directory=kind == "directory")
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Creating this test's symlink is unavailable: {type(exc).__name__}")
    original_link = os.readlink(collision)

    with pytest.raises(FileExistsError):
        generate_agent_env(target)

    assert list(target.iterdir()) == [collision]
    assert collision.is_symlink()
    assert os.readlink(collision) == original_link
    if kind == "file":
        assert outside.read_bytes() == SYNTHETIC_CODEX_ENV
    elif kind == "directory":
        assert (outside / "marker.txt").read_bytes() == b"synthetic directory contents\n"
    else:
        assert not outside.exists()


def test_fresh_env_pair_matches_the_packaged_utf8_lf_resource(tmp_path):
    expected = _defaults()
    assert expected.decode("utf-8").encode("utf-8") == expected
    assert b"\r" not in expected
    assert expected.endswith(b"\n")

    generate_agent_env(tmp_path)

    assert (tmp_path / ".env").read_bytes() == expected
    assert (tmp_path / ".env.example").read_bytes() == expected


def test_public_example_matches_the_packaged_resource():
    public_example = ROOT / "examples/simple/Soul_Agent/.env.example"
    assert public_example.read_bytes() == _defaults()


def test_real_scaffold_creates_env_pair_from_the_packaged_resource(tmp_path):
    target = scaffold_agent("FreshEnvAlignment120", "basic", tmp_path)

    assert (target / "agent.py").is_file()
    assert (target / ".env").read_bytes() == _defaults()
    assert (target / ".env.example").read_bytes() == _defaults()


def test_existing_agent_scaffold_preserves_local_codex_config_and_public_example(tmp_path):
    target = tmp_path / "ExistingEnvAlignment120"
    target.mkdir()
    example = b"# synthetic local example with custom comments\n"
    (target / ".env").write_bytes(SYNTHETIC_CODEX_ENV)
    (target / ".env.example").write_bytes(example)

    with pytest.raises(FileExistsError):
        scaffold_agent(target.name, "basic", tmp_path)

    assert set(path.name for path in target.iterdir()) == set(NAMES)
    assert (target / ".env").read_bytes() == SYNTHETIC_CODEX_ENV
    assert (target / ".env.example").read_bytes() == example


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are not a Windows DACL contract")
def test_fresh_private_env_is_owner_only_even_with_permissive_umask(tmp_path):
    previous_umask = os.umask(0)
    try:
        generate_agent_env(tmp_path)
    finally:
        os.umask(previous_umask)

    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
