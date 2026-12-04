"""Public scaffold boundaries, using only synthetic directories and canaries."""
from contextlib import closing

from pathlib import Path
import json
import os
import sqlite3
import stat
import subprocess

from click.testing import CliRunner
from httpx2 import ASGITransport, AsyncClient
import pytest

from soulbot import templates
from soulbot.cli import main
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService

CANARY = b"PUBLIC_SYNTHETIC_CANARY_124_NOT_A_SECRET\n"
KEY = "public-synthetic-api-key-124-not-private"
ENTRY = '''"""{description}"""
from soulbot.agents import BaseAgent
class FixtureAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError("Synthetic scaffold fixture must never run")
        yield None
root_agent = FixtureAgent(name="template_agent")
'''


@pytest.fixture
def source(tmp_path, monkeypatch):
    base = tmp_path / "templates"
    basic, custom, foreign = base / "basic", base / "custom", tmp_path / "foreign"
    for folder, description in [
        (basic, "BASIC_DESCRIPTION_124"),
        (custom, "CUSTOM_DESCRIPTION_124"),
        (foreign, "FOREIGN_DESCRIPTION_124"),
    ]:
        folder.mkdir(parents=True)
        (folder / "agent.py").write_text(ENTRY.format(description=description), encoding="utf-8")
        (folder / "canary124.txt").write_bytes(CANARY)
    (base / "notes").mkdir()
    (foreign / "private_material124.txt").write_bytes(CANARY)
    (foreign / ".env.production").write_bytes(b"REFERENCE_MARKER=PUBLIC_CANARY_124\n")
    (foreign / ".soulbot_engine_sessions").mkdir()
    (foreign / ".soulbot_engine_sessions/ignored124.json").write_text("{}", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    defaults = Path(templates.__file__).with_name("default.env.example").read_bytes()
    monkeypatch.setattr(templates, "TEMPLATES_DIR", base)
    return {
        "root": base,
        "basic": basic,
        "custom": custom,
        "foreign": foreign,
        "output": output,
        "defaults": defaults,
    }


def directory_alias(link, target):
    """Use a real Windows junction or the normal POSIX directory symlink."""
    assert link.parent.is_dir() and target.is_dir()
    if os.name == "nt":
        command = str(Path(os.environ["SYSTEMROOT"]) / "System32/cmd.exe")
        result = subprocess.run(
            [command, "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
            timeout=15,
        )
        assert result.returncode == 0, "Unable to create the owned real junction control"
        assert link.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    else:
        link.symlink_to(target, target_is_directory=True)
        assert link.is_symlink()


def selected(source, value):
    return str(source["foreign"]) if value == "absolute" else value


def canonical_pair(target, expected):
    assert (target / ".env").read_bytes() == expected
    assert (target / ".env.example").read_bytes() == expected
    assert json.loads((target / "aiap/aiap_list.json").read_bytes()) == {
        "aiap_list_version": "1.0",
        "packages": [],
    }
    assert json.loads((target / "aisp/aisp_list.json").read_bytes()) == {
        "aisp_list_version": "1.0",
        "skills": [],
    }


@pytest.mark.parametrize(
    "value",
    [
        "../foreign",
        "absolute",
        "basic/../custom",
        "./basic",
        "..\\foreign",
        "missing",
        "notes",
        ".",
    ],
)
def test_sdk_rejects_non_catalogue_source_before_target_write(source, value):
    with pytest.raises(ValueError):
        templates.scaffold_agent("Rejected124", selected(source, value), source["output"])
    assert not (source["output"] / "Rejected124").exists()


def test_safe_catalogue_custom_data_hardlinks_and_archives_are_preserved(source):
    custom = source["custom"]
    (custom / "data").mkdir()
    resource = custom / "data/reference.json"
    resource.write_bytes(b'{"reference":"PUBLIC_CANARY_124"}\n')
    os.link(resource, custom / "data/hardlinked_reference.json")
    database = custom / "data/reference.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE reference (value TEXT)")
        connection.execute("INSERT INTO reference VALUES (?)", ("PUBLIC_CANARY_124",))
    database_bytes = database.read_bytes()
    archive = custom / ".version_history/archive/reference.json"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b'{"historical_only":true}\n')
    assert {entry["name"] for entry in templates.list_templates()} == {"basic", "custom"}
    target = templates.scaffold_agent("Custom124", "custom", source["output"])
    assert (target / "data/reference.json").read_bytes() == resource.read_bytes()
    assert (target / "data/hardlinked_reference.json").read_bytes() == resource.read_bytes()
    assert (target / "data/reference.db").read_bytes() == database_bytes
    assert (target / ".version_history/archive/reference.json").read_bytes() == archive.read_bytes()
    canonical_pair(target, source["defaults"])


@pytest.mark.parametrize(
    "name", [".env.local", ".env.production", ".env.development.local", ".ENV.LOCAL"]
)
def test_instance_dotenv_variants_do_not_flow_into_new_agent(source, name):
    (source["basic"] / name).write_bytes(CANARY)
    target = templates.scaffold_agent("Fresh124", "basic", source["output"])
    assert not (target / name).exists()
    canonical_pair(target, source["defaults"])


def test_source_env_pair_is_replaced_by_canonical_public_defaults(source):
    for name in [".env", ".env.example"]:
        (source["basic"] / name).write_bytes(CANARY)
    target = templates.scaffold_agent("Canonical124", "basic", source["output"])
    canonical_pair(target, source["defaults"])


@pytest.mark.parametrize("shape", ["catalogue", "nested"])
def test_real_directory_alias_is_hidden_and_rejected_before_copy(source, shape):
    if shape == "catalogue":
        directory_alias(source["root"] / "alias", source["foreign"])
        template = "alias"
    else:
        directory_alias(source["basic"] / "payload", source["foreign"])
        template = "basic"
    listed = templates.list_templates()
    assert template not in {entry["name"] for entry in listed}
    assert "FOREIGN_DESCRIPTION_124" not in json.dumps(listed)
    with pytest.raises(ValueError):
        templates.scaffold_agent("Alias124", template, source["output"])
    assert not (source["output"] / "Alias124").exists()


def test_ignored_runtime_alias_does_not_block_safe_copy_or_flow_back(source):
    directory_alias(source["basic"] / ".soulbot_engine_sessions", source["foreign"])
    assert "basic" in {entry["name"] for entry in templates.list_templates()}
    target = templates.scaffold_agent("Ignored124", "basic", source["output"])
    assert not (target / ".soulbot_engine_sessions").exists()
    assert not (target / "private_material124.txt").exists()
    canonical_pair(target, source["defaults"])


async def app_for(source, tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    app = create_app(
        agents_dir=agents,
        session_service=InMemorySessionService(),
        run_manager=manager,
        dev_ui=False,
    )
    return app, manager, agents


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["../foreign", "absolute", "alias"])
async def test_authenticated_api_rejects_untrusted_source_before_target_write(
    source, value, tmp_path, monkeypatch
):
    monkeypatch.setenv("SOULBOT_API_KEY", KEY)
    if value == "alias":
        directory_alias(source["root"] / "alias", source["foreign"])
    template = selected(source, value)
    assert len(template) <= 128
    app, manager, agents = await app_for(source, tmp_path)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://synthetic"
        ) as client:
            response = await client.post(
                "/agents/create",
                headers={"X-SoulBot-API-Key": KEY},
                json={"name": "ApiRejected124", "template": template},
            )
            assert response.status_code == 400
            assert not (agents / "ApiRejected124").exists()
            assert not app.state.soulbot_agents
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("template", ["basic", "custom"])
async def test_api_auth_and_safe_template_creation_remain_valid(
    source, template, tmp_path, monkeypatch
):
    monkeypatch.setenv("SOULBOT_API_KEY", KEY)
    app, manager, agents = await app_for(source, tmp_path)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://synthetic"
        ) as client:
            rejected = await client.post(
                "/agents/create", json={"name": "NoAuth124", "template": template}
            )
            assert rejected.status_code == 401
            assert not (agents / "NoAuth124").exists()
            response = await client.post(
                "/agents/create",
                headers={"X-SoulBot-API-Key": KEY},
                json={"name": "ApiSafe124", "template": template},
            )
            assert response.status_code == 200
            assert response.json() == {"name": "ApiSafe124", "status": "created"}
            canonical_pair(agents / "ApiSafe124", source["defaults"])
            listed = await client.get("/templates", headers={"X-SoulBot-API-Key": KEY})
            assert {entry["name"] for entry in listed.json()} == {"basic", "custom"}
    finally:
        await manager.shutdown()


def test_cli_keeps_its_existing_template_choice_restriction(source):
    runner = CliRunner()
    denied = runner.invoke(
        main,
        [
            "create",
            "CliRejected124",
            "--template",
            "../foreign",
            "--output-dir",
            str(source["output"]),
        ],
    )
    assert denied.exit_code == 2
    assert not (source["output"] / "CliRejected124").exists()
    accepted = runner.invoke(
        main, ["create", "CliSafe124", "--template", "basic", "--output-dir", str(source["output"])]
    )
    assert accepted.exit_code == 0, accepted.output
    canonical_pair(source["output"] / "CliSafe124", source["defaults"])


@pytest.mark.parametrize("existing", [".env", ".env.example"])
def test_generate_env_refuses_existing_synthetic_state_without_overwrite(tmp_path, existing):
    (tmp_path / existing).write_bytes(CANARY)
    with pytest.raises(FileExistsError):
        templates.generate_agent_env(tmp_path)
    assert (tmp_path / existing).read_bytes() == CANARY
    assert set(p.name for p in tmp_path.iterdir()) == {existing}
