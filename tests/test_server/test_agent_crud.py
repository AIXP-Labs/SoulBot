"""Tests for Agent CRUD endpoints (GET /templates, POST /agents/create, DELETE /agents/{name})."""

import asyncio
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import LlmAgent
from soulbot.server.api_server import create_app


@pytest.fixture(autouse=True)
def _soulrun_agents_bound_without_their_engine(monkeypatch):
    """docs/05SoulRun 80 C2: agents made from the template run on SoulRun. This test process already holds the
    directory-mode engine the other host tests load (tests/engine_root.py), so binding a SoulRun agent here would be a
    second engine and is refused (ENGINE_NAME_CLASH), as a host must. These tests are about the agent API, so a SoulRun
    agent is bound to its run data only; its real binding is tested in a fresh process (test_basic_alignment)."""
    from soulbot.server import agent_loader

    real = agent_loader.attach_engine_hooks

    def attach(agent, agent_dir, *, register_engine=True):
        if agent.engine_backend != "soulrun":
            return real(agent, agent_dir, register_engine=register_engine)
        agent._engine_data_root = Path(agent_dir).resolve() / ".soulrun_cache"
        return agent

    monkeypatch.setattr(agent_loader, "attach_engine_hooks", attach)


@pytest.fixture
def agents_dir(tmp_path: Path):
    """Create a minimal agents directory with one pre-existing agent."""
    agent_dir = tmp_path / "existing_agent"
    agent_dir.mkdir()
    (agent_dir / "agent.py").write_text(
        'from soulbot.agents import LlmAgent\n'
        'root_agent = LlmAgent(name="existing_agent", model="test")\n',
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def client(agents_dir: Path):
    app = create_app(agents_dir=agents_dir)
    return TestClient(app)


class TestGetTemplates:
    def test_returns_list(self, client: TestClient):
        resp = client.get("/templates")
        assert resp.status_code == 200
        templates = resp.json()
        assert isinstance(templates, list)
        names = [t["name"] for t in templates]
        assert "basic" in names

    def test_template_has_fields(self, client: TestClient):
        resp = client.get("/templates")
        for tpl in resp.json():
            assert "name" in tpl
            assert "description" in tpl


class TestRuntimeRegistry:
    def test_explicit_registry_is_enriched_from_agents_directory(
        self,
        agents_dir: Path,
    ):
        registry = {"supplied_agent": LlmAgent(name="supplied_agent", model="test")}

        app = create_app(agents=registry, agents_dir=agents_dir, dev_ui=False)

        assert app.state.soulbot_agents is registry
        assert set(registry) == {"supplied_agent", "existing_agent"}
        assert set(app.state.soulbot_runners) == set(registry)

    @pytest.mark.asyncio
    async def test_reload_import_runs_off_event_loop_and_serializes_delete(
        self,
        agents_dir: Path,
        monkeypatch,
    ):
        from soulbot.server.agent_loader import AgentLoader

        app = create_app(agents_dir=agents_dir, dev_ui=False)
        original_load = AgentLoader.load_agent
        load_started = threading.Event()
        allow_load = threading.Event()
        import_threads: list[int] = []

        def blocked_load(loader, name):
            import_threads.append(threading.get_ident())
            load_started.set()
            allow_load.wait(timeout=2)
            return original_load(loader, name)

        monkeypatch.setattr(AgentLoader, "load_agent", blocked_load)
        event_loop_thread = threading.get_ident()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            reload_task = asyncio.create_task(
                client.post("/agents/existing_agent/reload")
            )
            assert await asyncio.to_thread(load_started.wait, 1)
            delete_task = asyncio.create_task(
                client.delete("/agents/existing_agent")
            )
            await asyncio.sleep(0.03)
            assert delete_task.done() is False
            allow_load.set()
            reload_response, delete_response = await asyncio.gather(
                reload_task,
                delete_task,
            )

        assert import_threads[-1] != event_loop_thread
        assert reload_response.status_code == 200
        assert delete_response.status_code == 200
        assert "existing_agent" not in app.state.soulbot_agents

    @pytest.mark.asyncio
    async def test_cancelled_reload_holds_mutation_lock_until_worker_finishes(
        self,
        agents_dir: Path,
        monkeypatch,
    ):
        from soulbot.server.agent_loader import AgentLoader

        app = create_app(agents_dir=agents_dir, dev_ui=False)
        original_load = AgentLoader.load_agent
        load_started = threading.Event()
        allow_load = threading.Event()

        def blocked_load(loader, name):
            load_started.set()
            allow_load.wait(timeout=2)
            return original_load(loader, name)

        monkeypatch.setattr(AgentLoader, "load_agent", blocked_load)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            reload_task = asyncio.create_task(
                client.post("/agents/existing_agent/reload")
            )
            assert await asyncio.to_thread(load_started.wait, 1)
            reload_task.cancel()
            delete_task = asyncio.create_task(
                client.delete("/agents/existing_agent")
            )
            await asyncio.sleep(0.03)
            assert delete_task.done() is False
            allow_load.set()
            with pytest.raises(asyncio.CancelledError):
                await reload_task
            delete_response = await delete_task

        assert delete_response.status_code == 200
        assert "existing_agent" not in app.state.soulbot_agents

    def test_env_endpoint_rejects_symlink_agent_directory(
        self,
        agents_dir: Path,
        tmp_path: Path,
    ):
        outside = tmp_path / "outside_agent"
        outside.mkdir()
        (outside / ".env").write_text("SECRET=outside\n", encoding="utf-8")
        linked = agents_dir / "linked_agent"
        try:
            linked.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink unavailable: {exc}")
        app = create_app(
            agents_dir=agents_dir,
            agents={"linked_agent": LlmAgent(name="linked_agent", model="test")},
            dev_ui=False,
        )

        response = TestClient(app).get("/agents/linked_agent/env")

        assert response.status_code == 400
        assert "Symbolic-link" in response.json()["detail"]


class TestCreateAgent:
    def test_create_basic(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "test_bot", "template": "basic"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "test_bot"
        assert data["status"] == "created"
        # Verify agent is now in the list
        apps = client.get("/list-apps").json()
        assert "test_bot" in apps

    def test_created_runner_keeps_shared_runtime_dependencies(
        self, agents_dir: Path, monkeypatch,
    ):
        from soulbot.bus import EventBus
        from soulbot.commands import CommandExecutor
        from soulbot.server import api_server

        constructed: list[dict] = []
        real_runner = api_server.Runner

        class RecordingRunner(real_runner):
            def __init__(self, *args, **kwargs):
                constructed.append(dict(kwargs))
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(api_server, "Runner", RecordingRunner)
        bus = EventBus()
        executor = CommandExecutor()
        app = create_app(
            agents_dir=agents_dir,
            bus=bus,
            cmd_executor=executor,
        )

        response = TestClient(app).post(
            "/agents/create", json={"name": "wired_agent", "template": "basic"},
        )

        assert response.status_code == 200
        assert constructed[-1]["bus"] is bus
        assert constructed[-1]["cmd_executor"] is executor

    def test_runner_construction_failure_does_not_publish_phantom_agent(
        self, agents_dir: Path, monkeypatch,
    ):
        from soulbot.server import api_server
        from soulbot.server.agent_loader import AgentLoader

        registries: list[dict] = []
        cleared_agents: list[str] = []
        real_runner = api_server.Runner
        real_clear_agent_cache = AgentLoader.clear_agent_cache

        def recording_clear_agent_cache(loader, name):
            cleared_agents.append(name)
            real_clear_agent_cache(loader, name)

        class FailingRunner(real_runner):
            def __init__(self, *args, **kwargs):
                registries.append(kwargs["agents_registry"])
                if kwargs["agent"].name == "broken_agent":
                    raise RuntimeError("controlled construction failure")
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(api_server, "Runner", FailingRunner)
        monkeypatch.setattr(
            AgentLoader,
            "clear_agent_cache",
            recording_clear_agent_cache,
        )
        app = create_app(agents_dir=agents_dir)

        response = TestClient(app).post(
            "/agents/create", json={"name": "broken_agent", "template": "basic"},
        )

        assert response.status_code == 500
        assert "broken_agent" not in registries[0]
        assert not (agents_dir / "broken_agent").exists()
        assert cleared_agents == ["broken_agent"]

    def test_create_invalid_template(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "my_agent", "template": "normal"})
        assert resp.status_code == 400

    def test_invalid_name_starts_with_number(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "1agent"})
        assert resp.status_code == 400

    def test_invalid_name_special_chars(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "my-agent"})
        assert resp.status_code == 400

    def test_invalid_name_empty(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": ""})
        assert resp.status_code == 400

    def test_invalid_name_path_traversal(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "../hack"})
        assert resp.status_code == 400

    def test_reserved_user_name(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "user"})
        assert resp.status_code == 400

    def test_total_name_length_matches_shared_scaffold_contract(
        self, client: TestClient,
    ):
        name = "A" * 50 + "_Agent"

        response = client.post(
            "/agents/create", json={"name": name, "template": "basic"},
        )

        assert len(name) == 56
        assert response.status_code == 200

    def test_invalid_template(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "test_bot", "template": "nonexistent"})
        assert resp.status_code == 400

    def test_duplicate_name(self, client: TestClient):
        # Create first
        resp1 = client.post("/agents/create", json={"name": "dup_test"})
        assert resp1.status_code == 200
        # Create duplicate
        resp2 = client.post("/agents/create", json={"name": "dup_test"})
        assert resp2.status_code == 409

    def test_existing_agent_conflict(self, client: TestClient):
        resp = client.post("/agents/create", json={"name": "existing_agent"})
        assert resp.status_code == 409


class TestDeleteAgent:
    def test_delete_existing(self, client: TestClient):
        # Create then delete
        client.post("/agents/create", json={"name": "to_delete"})
        resp = client.delete("/agents/to_delete")
        assert resp.status_code == 200
        assert resp.json()["status"] == "deleted"
        # Verify removed from list
        apps = client.get("/list-apps").json()
        assert "to_delete" not in apps

    def test_delete_not_found(self, client: TestClient):
        resp = client.delete("/agents/nonexistent")
        assert resp.status_code == 404

    def test_delete_invalid_name(self, client: TestClient):
        resp = client.delete("/agents/Bad-Name!")
        assert resp.status_code == 400

    def test_delete_failure_keeps_runtime_registration(
        self, client: TestClient, agents_dir: Path, monkeypatch,
    ):
        client.post("/agents/create", json={"name": "undeletable"})

        def fail_delete(path):
            raise OSError("private filesystem detail")

        monkeypatch.setattr("soulbot.server.api_server.shutil.rmtree", fail_delete)
        resp = client.delete("/agents/undeletable")

        assert resp.status_code == 500
        assert resp.json()["detail"].endswith("OSError")
        assert "private filesystem detail" not in resp.text
        assert "undeletable" in client.get("/list-apps").json()
        assert (agents_dir / "undeletable").is_dir()


class TestHotReload:
    def test_created_agent_accessible(self, client: TestClient):
        """Created agent should be immediately accessible via /apps/{name}."""
        client.post("/agents/create", json={"name": "hot_agent"})
        resp = client.get("/apps/hot_agent")
        assert resp.status_code == 200
        info = resp.json()
        assert info["name"] == "hot_agent"

    def test_deleted_agent_inaccessible(self, client: TestClient):
        """Deleted agent should no longer be accessible."""
        client.post("/agents/create", json={"name": "temp_agent"})
        client.delete("/agents/temp_agent")
        resp = client.get("/apps/temp_agent")
        assert resp.status_code == 404

    def test_reload_runner_failure_preserves_old_shared_agent(
        self, agents_dir: Path, monkeypatch,
    ):
        from soulbot.server import api_server

        registries: list[dict] = []
        fail_reload = False
        real_runner = api_server.Runner

        class ControlledRunner(real_runner):
            def __init__(self, *args, **kwargs):
                registries.append(kwargs["agents_registry"])
                if fail_reload:
                    raise RuntimeError("controlled reload construction failure")
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(api_server, "Runner", ControlledRunner)
        app = create_app(agents_dir=agents_dir)
        client = TestClient(app)
        shared_registry = registries[0]
        old_agent = shared_registry["existing_agent"]
        fail_reload = True

        response = client.post("/agents/existing_agent/reload")

        assert response.status_code == 500
        assert shared_registry["existing_agent"] is old_agent


class TestListAisops:
    def test_no_aisop_dir(self, client: TestClient):
        """Agent without aiap/ directory returns empty list."""
        resp = client.get("/agents/existing_agent/aisops")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_not_found_agent(self, client: TestClient):
        resp = client.get("/agents/nonexistent/aisops")
        assert resp.status_code == 404

    def test_with_aisop_files(self, client: TestClient, agents_dir: Path):
        """Agent with aisop files returns parsed summaries."""
        import json
        # Create aisop directory with a test file
        aisop_dir = agents_dir / "existing_agent" / "aiap"
        aisop_dir.mkdir(parents=True)
        aisop_file = aisop_dir / "main.aisop.json"
        aisop_file.write_text(json.dumps([
            {
                "role": "system",
                "content": {
                    "protocol": "AISOP V1.0.0",
                    "name": "Test AISOP",
                    "version": "1.0.0",
                    "summary": "A test aisop file",
                    "tools": ["shell", "file_system"],
                }
            },
            {"role": "user", "content": {"instruction": "test"}}
        ]), encoding="utf-8")

        resp = client.get("/agents/existing_agent/aisops")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["name"] == "Test AISOP"
        assert data[0]["version"] == "1.0.0"
        assert data[0]["summary"] == "A test aisop file"
        assert data[0]["protocol"] == "AISOP V1.0.0"
        assert data[0]["tools"] == ["shell", "file_system"]
        assert data[0]["group"] is None

    def test_grouped_aisop_files(self, client: TestClient, agents_dir: Path):
        """Nested subfolder AIOSPs should have group set."""
        import json
        sub_dir = agents_dir / "existing_agent" / "aiap" / "my_group"
        sub_dir.mkdir(parents=True)
        (sub_dir / "detail.aisop.json").write_text(json.dumps([
            {"role": "system", "content": {"name": "Detail", "version": "0.1"}},
            {"role": "user", "content": {}}
        ]), encoding="utf-8")

        resp = client.get("/agents/existing_agent/aisops")
        assert resp.status_code == 200
        grouped = [a for a in resp.json() if a["group"] == "my_group"]
        assert len(grouped) == 1
        assert grouped[0]["name"] == "Detail"

    @pytest.mark.parametrize(
        "payload",
        [
            '[{"role":"system","content":"invalid"}]',
            '[{"role":"system","content":{"name":NaN}}]',
            '[{"role":"system","content":{"name":"one","name":"two"}}]',
        ],
    )
    def test_malformed_aisop_is_skipped_without_breaking_listing(
        self,
        client: TestClient,
        agents_dir: Path,
        payload: str,
    ):
        aisop_dir = agents_dir / "existing_agent" / "aiap"
        aisop_dir.mkdir(parents=True, exist_ok=True)
        (aisop_dir / "bad.aisop.json").write_text(payload, encoding="utf-8")

        response = client.get("/agents/existing_agent/aisops")

        assert response.status_code == 200
        assert response.json() == []

    def test_non_executable_example_is_not_listed(
        self,
        client: TestClient,
        agents_dir: Path,
    ):
        aisop_dir = agents_dir / "existing_agent" / "aiap"
        aisop_dir.mkdir(parents=True)
        (aisop_dir / "candidate.aisop.json").write_text(
            json.dumps({
                "name": "candidate",
                "status": "non_executable_example",
            }),
            encoding="utf-8",
        )

        response = client.get("/agents/existing_agent/aisops")

        assert response.status_code == 200
        assert response.json() == []

    def test_symbolic_link_aisop_is_not_read(
        self,
        client: TestClient,
        agents_dir: Path,
        tmp_path: Path,
    ):
        outside = tmp_path / "outside.aisop.json"
        outside.write_text(
            '[{"role":"system","content":{"name":"Private Outside"}}]',
            encoding="utf-8",
        )
        aisop_dir = agents_dir / "existing_agent" / "aiap"
        aisop_dir.mkdir(parents=True)
        try:
            (aisop_dir / "linked.aisop.json").symlink_to(outside)
        except OSError:
            pytest.skip("symbolic-link creation is unavailable")

        response = client.get("/agents/existing_agent/aisops")

        assert response.status_code == 200
        assert response.json() == []


class TestDeleteAisop:
    def _setup_aisop(self, agents_dir: Path, filename: str = "detail.aisop.json",
                     group: str | None = None):
        """Helper to create an AISOP file."""
        import json
        if group:
            d = agents_dir / "existing_agent" / "aiap" / group
        else:
            d = agents_dir / "existing_agent" / "aiap"
        d.mkdir(parents=True, exist_ok=True)
        f = d / filename
        f.write_text(json.dumps([
            {"role": "system", "content": {"name": "Test", "version": "1.0"}},
            {"role": "user", "content": {}}
        ]), encoding="utf-8")
        return f

    def test_delete_non_main(self, client: TestClient, agents_dir: Path):
        self._setup_aisop(agents_dir, "detail.aisop.json")
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/detail.aisop.json"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "deleted"
        # Verify file removed
        assert not (agents_dir / "existing_agent" / "aiap" / "detail.aisop.json").exists()

    def test_delete_main_blocked(self, client: TestClient, agents_dir: Path):
        self._setup_aisop(agents_dir, "main.aisop.json")
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/main.aisop.json"})
        assert resp.status_code == 400
        assert "main.aisop.json" in resp.json()["detail"]

    def test_delete_grouped_main_blocked(self, client: TestClient, agents_dir: Path):
        self._setup_aisop(agents_dir, "main.aisop.json", group="sub_group")
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/sub_group/main.aisop.json"})
        assert resp.status_code == 400

    def test_delete_group_folder(self, client: TestClient, agents_dir: Path):
        """Delete an entire group folder."""
        self._setup_aisop(agents_dir, "main.aisop.json", group="sub_group")
        self._setup_aisop(agents_dir, "detail.aisop.json", group="sub_group")
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/sub_group"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "deleted"
        # Verify folder removed
        assert not (agents_dir / "existing_agent" / "aiap" / "sub_group").exists()

    def test_delete_group_not_found(self, client: TestClient, agents_dir: Path):
        (agents_dir / "existing_agent" / "aiap").mkdir(parents=True, exist_ok=True)
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/nonexistent_group"})
        assert resp.status_code == 404

    def test_delete_invalid_path(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "not_aiap/file.json"})
        assert resp.status_code == 400

    def test_delete_path_traversal(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/../../../etc/passwd.aisop.json"})
        assert resp.status_code == 400

    def test_delete_not_found_file(self, client: TestClient, agents_dir: Path):
        (agents_dir / "existing_agent" / "aiap").mkdir(parents=True, exist_ok=True)
        resp = client.post("/agents/existing_agent/aisops/delete",
                           json={"path": "aiap/nonexistent.aisop.json"})
        assert resp.status_code == 404

    def test_delete_not_found_agent(self, client: TestClient):
        resp = client.post("/agents/nonexistent/aisops/delete",
                           json={"path": "aiap/detail.aisop.json"})
        assert resp.status_code == 404

    def test_delete_rejects_symbolic_link_group(
        self, client: TestClient, agents_dir: Path,
    ):
        aiap_dir = agents_dir / "existing_agent" / "aiap"
        real_group = aiap_dir / "real_group"
        real_group.mkdir(parents=True)
        (real_group / "main.aisop.json").write_text("[]", encoding="utf-8")
        link = aiap_dir / "linked_group"
        try:
            link.symlink_to(real_group, target_is_directory=True)
        except (NotImplementedError, OSError):
            pytest.skip("symbolic-link creation is unavailable")

        resp = client.post(
            "/agents/existing_agent/aisops/delete",
            json={"path": "aiap/linked_group"},
        )

        assert resp.status_code == 400
        assert real_group.is_dir()


class TestAisopLibrary:
    def test_no_library_dir(self, client: TestClient):
        """No aiap_store directory returns empty list."""
        resp = client.get("/aisop-library")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_with_library_packages(self, client: TestClient, agents_dir: Path):
        """Library with AISOP packages returns parsed summaries."""
        import json
        lib_dir = agents_dir / "aiap_store"
        pkg_dir = lib_dir / "stock_tracker_aisop"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "main.aisop.json").write_text(json.dumps([
            {
                "role": "system",
                "content": {
                    "protocol": "AISOP V1.0.0",
                    "name": "Stock Tracker",
                    "version": "1.0.0",
                    "summary": "Track stock prices",
                    "tools": ["google_search"],
                }
            },
            {"role": "user", "content": {"instruction": "test"}}
        ]), encoding="utf-8")

        resp = client.get("/aisop-library")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["name"] == "Stock Tracker"
        assert data[0]["group"] == "stock_tracker_aisop"
        assert data[0]["tools"] == ["google_search"]

    def test_multiple_packages(self, client: TestClient, agents_dir: Path):
        """Multiple library packages are all returned."""
        import json
        lib_dir = agents_dir / "aiap_store"
        for pkg in ["pkg_a_aisop", "pkg_b_aisop"]:
            d = lib_dir / pkg
            d.mkdir(parents=True, exist_ok=True)
            (d / "main.aisop.json").write_text(json.dumps([
                {"role": "system", "content": {"name": pkg, "version": "1.0"}},
                {"role": "user", "content": {}}
            ]), encoding="utf-8")

        resp = client.get("/aisop-library")
        assert resp.status_code == 200
        groups = {a["group"] for a in resp.json()}
        assert "pkg_a_aisop" in groups
        assert "pkg_b_aisop" in groups


class TestAddFromLibrary:
    def _setup_lib_pkg(self, agents_dir: Path, pkg: str = "stock_aisop"):
        import json
        d = agents_dir / "aiap_store" / pkg
        d.mkdir(parents=True, exist_ok=True)
        (d / "main.aisop.json").write_text(json.dumps([
            {"role": "system", "content": {"name": pkg, "version": "1.0"}},
            {"role": "user", "content": {}}
        ]), encoding="utf-8")

    def test_add_success(self, client: TestClient, agents_dir: Path):
        self._setup_lib_pkg(agents_dir)
        resp = client.post("/agents/existing_agent/aisops/add-from-library",
                           json={"group": "stock_aisop"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "added"
        # Verify copied
        assert (agents_dir / "existing_agent" / "aiap" / "stock_aisop" / "main.aisop.json").is_file()

    def test_add_shows_in_agent_aisops(self, client: TestClient, agents_dir: Path):
        self._setup_lib_pkg(agents_dir)
        client.post("/agents/existing_agent/aisops/add-from-library",
                     json={"group": "stock_aisop"})
        resp = client.get("/agents/existing_agent/aisops")
        assert resp.status_code == 200
        groups = {a["group"] for a in resp.json()}
        assert "stock_aisop" in groups

    def test_add_duplicate(self, client: TestClient, agents_dir: Path):
        self._setup_lib_pkg(agents_dir)
        client.post("/agents/existing_agent/aisops/add-from-library",
                     json={"group": "stock_aisop"})
        resp = client.post("/agents/existing_agent/aisops/add-from-library",
                           json={"group": "stock_aisop"})
        assert resp.status_code == 409

    def test_add_not_found_pkg(self, client: TestClient, agents_dir: Path):
        resp = client.post("/agents/existing_agent/aisops/add-from-library",
                           json={"group": "nonexistent_aisop"})
        assert resp.status_code == 404

    def test_add_not_found_agent(self, client: TestClient):
        resp = client.post("/agents/nonexistent/aisops/add-from-library",
                           json={"group": "stock_aisop"})
        assert resp.status_code == 404

    def test_add_path_traversal(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisops/add-from-library",
                           json={"group": "../etc"})
        assert resp.status_code == 400


# --- AISP skills -----------------------------------------------------------

def _write_aisp_skill(root: Path, skill_id: str = "demo_aisp",
                      risk: str = "low", wtu=None):
    """Create a minimal conformant-shaped AISP skill folder under *root*."""
    import json
    d = root / skill_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "aisp.aisop.json").write_text(json.dumps([
        {"role": "system", "content": {
            "protocol": "AISP V1.0.0", "id": skill_id,
            "name": skill_id.replace("_", " ").title(),
            "version": "1.0.0", "summary": f"{skill_id} summary",
        }},
        {"role": "user", "content": {"aisp_contract": {
            "risk_level": risk,
            "invocation": {"when_to_use": wtu or ["when X", "when Y"]},
        }}},
    ]), encoding="utf-8")
    return d


class TestListAisps:
    def test_no_aisp_dir(self, client: TestClient):
        resp = client.get("/agents/existing_agent/aisps")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_not_found_agent(self, client: TestClient):
        resp = client.get("/agents/nonexistent/aisps")
        assert resp.status_code == 404

    def test_with_aisp_skill(self, client: TestClient, agents_dir: Path):
        _write_aisp_skill(agents_dir / "existing_agent" / "aisp",
                          "lucky_aisp", risk="medium", wtu=["a", "b", "c"])
        resp = client.get("/agents/existing_agent/aisps")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        s = data[0]
        assert s["id"] == "lucky_aisp"
        assert s["version"] == "1.0.0"
        assert s["protocol"] == "AISP V1.0.0"
        assert s["risk_level"] == "medium"
        assert s["when_to_use"] == ["a", "b", "c"]
        assert s["path"] == "aisp/lucky_aisp"

    def test_shared_dir_excluded(self, client: TestClient, agents_dir: Path):
        aisp_dir = agents_dir / "existing_agent" / "aisp"
        _write_aisp_skill(aisp_dir, "real_aisp")
        (aisp_dir / "_shared").mkdir(parents=True)
        (aisp_dir / "_shared" / "README.md").write_text("shared", encoding="utf-8")
        (aisp_dir / "aisp_list.py").write_text("# generator", encoding="utf-8")
        resp = client.get("/agents/existing_agent/aisps")
        ids = {s["id"] for s in resp.json()}
        assert ids == {"real_aisp"}  # _shared / aisp_list.py never listed

    def test_malformed_skill_is_skipped_without_breaking_listing(
        self,
        client: TestClient,
        agents_dir: Path,
    ):
        skill = agents_dir / "existing_agent" / "aisp" / "broken_aisp"
        skill.mkdir(parents=True)
        (skill / "aisp.aisop.json").write_text(
            '[{"role":"system","content":"invalid"}]',
            encoding="utf-8",
        )

        response = client.get("/agents/existing_agent/aisps")

        assert response.status_code == 200
        assert response.json() == []


class TestDeleteAisp:
    def test_delete_success(self, client: TestClient, agents_dir: Path):
        d = _write_aisp_skill(agents_dir / "existing_agent" / "aisp", "gone_aisp")
        resp = client.post("/agents/existing_agent/aisps/delete",
                           json={"path": "aisp/gone_aisp"})
        assert resp.status_code == 200
        assert not d.exists()

    def test_delete_bad_prefix(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisps/delete",
                           json={"path": "aiap/foo_aisp"})
        assert resp.status_code == 400

    def test_delete_non_aisp_folder(self, client: TestClient, agents_dir: Path):
        (agents_dir / "existing_agent" / "aisp" / "_shared").mkdir(parents=True)
        resp = client.post("/agents/existing_agent/aisps/delete",
                           json={"path": "aisp/_shared"})
        assert resp.status_code == 400  # not a *_aisp folder

    def test_delete_traversal(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisps/delete",
                           json={"path": "aisp/../../etc_aisp"})
        assert resp.status_code == 400

    def test_delete_not_found(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisps/delete",
                           json={"path": "aisp/missing_aisp"})
        assert resp.status_code == 404

    def test_delete_rejects_symbolic_link_skill(
        self, client: TestClient, agents_dir: Path,
    ):
        aisp_dir = agents_dir / "existing_agent" / "aisp"
        real_skill = _write_aisp_skill(aisp_dir, "real_aisp")
        link = aisp_dir / "linked_aisp"
        try:
            link.symlink_to(real_skill, target_is_directory=True)
        except (NotImplementedError, OSError):
            pytest.skip("symbolic-link creation is unavailable")

        resp = client.post(
            "/agents/existing_agent/aisps/delete",
            json={"path": "aisp/linked_aisp"},
        )

        assert resp.status_code == 400
        assert real_skill.is_dir()


class TestAddAispFromLibrary:
    def test_add_success(self, client: TestClient, agents_dir: Path):
        _write_aisp_skill(agents_dir / "aisp_store", "shop_aisp")
        resp = client.post("/agents/existing_agent/aisps/add-from-library",
                           json={"skill": "shop_aisp"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "added"
        assert (agents_dir / "existing_agent" / "aisp" / "shop_aisp"
                / "aisp.aisop.json").is_file()

    def test_add_shows_in_agent(self, client: TestClient, agents_dir: Path):
        _write_aisp_skill(agents_dir / "aisp_store", "shop_aisp")
        client.post("/agents/existing_agent/aisps/add-from-library",
                    json={"skill": "shop_aisp"})
        resp = client.get("/agents/existing_agent/aisps")
        assert "shop_aisp" in {s["id"] for s in resp.json()}

    def test_add_duplicate(self, client: TestClient, agents_dir: Path):
        _write_aisp_skill(agents_dir / "aisp_store", "shop_aisp")
        client.post("/agents/existing_agent/aisps/add-from-library",
                    json={"skill": "shop_aisp"})
        resp = client.post("/agents/existing_agent/aisps/add-from-library",
                           json={"skill": "shop_aisp"})
        assert resp.status_code == 409

    def test_add_bad_suffix(self, client: TestClient, agents_dir: Path):
        (agents_dir / "aisp_store" / "notaskill").mkdir(parents=True)
        resp = client.post("/agents/existing_agent/aisps/add-from-library",
                           json={"skill": "notaskill"})
        assert resp.status_code == 400  # must end with _aisp

    def test_add_not_found(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisps/add-from-library",
                           json={"skill": "ghost_aisp"})
        assert resp.status_code == 404

    def test_add_traversal(self, client: TestClient):
        resp = client.post("/agents/existing_agent/aisps/add-from-library",
                           json={"skill": "../etc_aisp"})
        assert resp.status_code == 400
