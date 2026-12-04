"""Managed API roots are not implicit grants to aliased external directories.

All content, API credentials, SQLite resources and aliases are synthetic. No
package is executed; the trusted copy helper retains its explicit-root API.
"""
from contextlib import asynccontextmanager, closing
from pathlib import Path
import asyncio
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
from types import SimpleNamespace

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import RunConfig
from soulbot.runs import SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.server.api_server import create_app
from soulbot.server.store_client import copy_local_package_dir
from soulbot.sessions import InMemorySessionService


pytestmark = pytest.mark.asyncio
KEY = "public-synthetic-library-roots127-api-key"
CANARY = b"PUBLIC_SYNTHETIC_RESOURCE_127_NOT_A_SECRET\n"
ENTRY = '''from typing import Any
from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
class Agent(BaseAgent):
    entered: Any = None
    release: Any = None
    async def _run_async_impl(self, ctx):
        assert self.entered is not None, "No uncontrolled fixture execution"
        self.entered.set()
        await self.release.wait()
        yield Event(author=self.name, invocation_id=ctx.invocation_id,
                    content=Content(parts=[Part(text="synthetic completion")]))
root_agent = Agent(name="Agent127")
'''


def _alias(link: Path, target: Path) -> None:
    assert not link.exists() and target.is_dir()
    if os.name == "nt":
        command = str(Path(os.environ["SYSTEMROOT"]) / "System32/cmd.exe")
        result = subprocess.run(
            [command, "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True, timeout=15, check=False,
        )
        assert result.returncode == 0, "Synthetic junction creation failed"
        assert link.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    else:
        link.symlink_to(target, target_is_directory=True)
        assert link.is_symlink()


def _package(path: Path, kind: str) -> None:
    path.mkdir(parents=True)
    entry = "main.aisop.json" if kind == "aiap" else "aisp.aisop.json"
    (path / entry).write_text(json.dumps([
        {"role": "system", "content": {"id": "canary127_" + kind, "synthetic_only": True}},
    ]), encoding="utf-8")
    (path / "canary.txt").write_bytes(CANARY)
    data = path / "data"
    data.mkdir()
    with closing(sqlite3.connect(data / "custom.sqlite")) as db:
        db.execute("CREATE TABLE fixture(value TEXT)")
        db.execute("INSERT INTO fixture VALUES ('synthetic')")
        db.commit()
    cached = path.parent / (path.name + ".cached-resource")
    cached.write_bytes(CANARY)
    os.link(cached, data / "hardlinked.txt")
    archive = path / ".version_history/archive"
    archive.mkdir(parents=True)
    (archive / "public-proof.bin").write_bytes(b"immutable synthetic governance bytes\r\n")


def _tree_pin(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in path.rglob("*") if p.is_file()}


@asynccontextmanager
async def _case(tmp_path, monkeypatch, kind, shape="normal"):
    monkeypatch.setenv("SOULBOT_API_KEY", KEY)
    agents = tmp_path / "agents"
    agent = agents / "Agent127"
    agent.mkdir(parents=True)
    (agent / "agent.py").write_text(ENTRY, encoding="utf-8")
    foreign = tmp_path / "external-synthetic"
    foreign.mkdir()
    name = "canary127_" + kind
    source_root = agents / ("aiap_store" if kind == "aiap" else "aisp_store")
    if shape in {"source_root_alias", "source_root_inside"}:
        real_source = foreign if shape == "source_root_alias" else agents / "alternate-store"
        real_source.mkdir(exist_ok=True)
        _alias(source_root, real_source)
        _package(real_source / name, kind)
    else:
        source_root.mkdir()
        _package(source_root / name, kind)
    dest_root = agent / kind
    if shape in {"dest_root_alias", "dest_root_inside"}:
        real_dest = foreign if shape == "dest_root_alias" else agent / "alternate-resources"
        real_dest.mkdir(exist_ok=True)
        _alias(dest_root, real_dest)
    else:
        dest_root.mkdir()
    if shape == "nested_source_alias":
        (foreign / "public-resource.txt").write_bytes(CANARY)
        _alias(source_root / name / "linked-payload", foreign)
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    app = create_app(agents_dir=agents, session_service=InMemorySessionService(),
                     run_manager=manager, dev_ui=False)
    runtime = app.state.soulbot_runtime
    case = SimpleNamespace(
        app=app, manager=manager, runtime=runtime, agents=agents, agent=agent, foreign=foreign,
        name=name, source_root=source_root, source=source_root / name,
        dest_root=dest_root, dest=dest_root / name, headers={"X-SoulBot-API-Key": KEY},
        endpoint=f"/agents/Agent127/{'aisops' if kind == 'aiap' else 'aisps'}/add-from-library",
        library_endpoint="/aisop-library" if kind == "aiap" else "/aisp-library",
        resource_endpoint=f"/agents/Agent127/{'aisops' if kind == 'aiap' else 'aisps'}",
        body={"group" if kind == "aiap" else "skill": name},
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://synthetic") as client:
            case.client = client
            yield case
    finally:
        fixture_agent = runtime.runners["Agent127"].agent
        if fixture_agent.release is not None:
            fixture_agent.release.set()
        await manager.shutdown(timeout=5)


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
@pytest.mark.parametrize("shape", ["normal", "source_root_alias", "dest_root_alias", "nested_source_alias"])
async def test_authorized_install_uses_managed_logical_roots(tmp_path, monkeypatch, kind, shape):
    async with _case(tmp_path, monkeypatch, kind, shape) as case:
        listing = case.resource_endpoint if shape == "dest_root_alias" else case.library_endpoint
        shown = await case.client.get(listing, headers=case.headers)
        source_before = _tree_pin(case.source) if shape != "nested_source_alias" else None
        result = await case.client.post(case.endpoint, json=case.body, headers=case.headers)
        if shape == "normal":
            assert shown.status_code == 200 and result.status_code == 200
            assert _tree_pin(case.dest) == source_before
            assert (case.dest / "canary.txt").read_bytes() == CANARY
            assert (case.dest / "data/hardlinked.txt").read_bytes() == CANARY
        else:
            if shape != "nested_source_alias":
                assert shown.status_code == 400
            assert result.status_code == 400
            assert not case.dest.exists()
            assert not (case.foreign / case.name).exists() or shape == "source_root_alias"


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
@pytest.mark.parametrize("shape", ["normal", "source_root_alias", "dest_root_alias", "nested_source_alias"])
async def test_unauthorized_install_never_copies_material(tmp_path, monkeypatch, kind, shape):
    async with _case(tmp_path, monkeypatch, kind, shape) as case:
        result = await case.client.post(case.endpoint, json=case.body)
        assert result.status_code == 401
        assert not case.dest.exists()


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
@pytest.mark.parametrize("shape", ["source_root_inside", "dest_root_inside"])
async def test_listing_and_install_reject_even_inward_root_aliases(tmp_path, monkeypatch, kind, shape):
    async with _case(tmp_path, monkeypatch, kind, shape) as case:
        listing = case.resource_endpoint if shape == "dest_root_inside" else case.library_endpoint
        assert (await case.client.get(listing, headers=case.headers)).status_code == 400
        assert (await case.client.post(case.endpoint, json=case.body, headers=case.headers)).status_code == 400
        assert not case.dest.exists()


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
@pytest.mark.parametrize("swapped", ["source", "destination"])
async def test_waiting_install_rechecks_roots_inside_mutation_fences(tmp_path, monkeypatch, kind, swapped):
    async with _case(tmp_path, monkeypatch, kind) as case:
        lock = case.runtime.package_mutation_lock
        await lock.acquire()
        held = True
        request = asyncio.create_task(case.client.post(case.endpoint, json=case.body, headers=case.headers))
        try:
            deadline = asyncio.get_running_loop().time() + 5
            while not getattr(lock, "_waiters", None):
                assert asyncio.get_running_loop().time() < deadline, "Request never reached package fence"
                await asyncio.sleep(0)
            logical = case.source_root if swapped == "source" else case.dest_root
            saved = logical.with_name(logical.name + "-original")
            logical.rename(saved)
            if swapped == "source":
                _package(case.foreign / case.name, kind)
            _alias(logical, case.foreign)
            lock.release()
            held = False
            assert (await asyncio.wait_for(request, 5)).status_code == 400
            assert not case.dest.exists()
            if swapped == "destination":
                assert not (case.foreign / case.name).exists()
        finally:
            if held:
                lock.release()
            await asyncio.gather(request, return_exceptions=True)


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
async def test_explicit_trusted_helper_retains_external_root_authority(tmp_path, kind):
    source_root, dest_root = tmp_path / "explicit-source", tmp_path / "explicit-destination"
    source_root.mkdir()
    dest_root.mkdir()
    package = source_root / ("custom_" + kind)
    _package(package, kind)
    destination = dest_root / package.name
    assert copy_local_package_dir(package, destination,
                                  allowed_source_root=source_root, allowed_dest_root=dest_root) >= 4
    assert _tree_pin(package) == _tree_pin(destination)


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
async def test_conflict_does_not_overwrite_custom_resources(tmp_path, monkeypatch, kind):
    async with _case(tmp_path, monkeypatch, kind) as case:
        assert (await case.client.post(case.endpoint, json=case.body, headers=case.headers)).status_code == 200
        before = _tree_pin(case.dest)
        assert (await case.client.post(case.endpoint, json=case.body, headers=case.headers)).status_code == 409
        assert _tree_pin(case.dest) == before


@pytest.mark.parametrize("kind", ["aiap", "aisp"])
async def test_existing_plain_run_does_not_add_a_new_install_busy_policy(tmp_path, monkeypatch, kind):
    async with _case(tmp_path, monkeypatch, kind) as case:
        runner = case.runtime.runners["Agent127"]
        agent = runner.agent
        agent.entered, agent.release = asyncio.Event(), asyncio.Event()
        key = SessionKey(runner.app_name, "synthetic", "active")
        record = await case.manager.start_run(runner=runner, key=key, message="synthetic",
                                               source_channel="test", run_config=RunConfig())
        await asyncio.wait_for(agent.entered.wait(), 5)
        assert (await case.client.post(case.endpoint, json=case.body, headers=case.headers)).status_code == 200
        assert not (await case.manager.get_run(record.run_id, key=key)).status.terminal
        agent.release.set()
