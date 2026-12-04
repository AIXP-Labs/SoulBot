from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_tool(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate = load_tool("router_selection_gate", "human_intent_gate.py")
registry_list = load_tool("router_registry_list", "list.py")
prepare = load_tool("router_selection_prepare", "prepare_cache.py")
updates = load_tool("router_selection_updates", "agent_update_index.py")
planner = load_tool("router_selection_outer_jit", "generate_dispatch_plan.py")
agent_spec = importlib.util.spec_from_file_location("router_selection_host", ENGINE.parent / "agent.py")
assert agent_spec and agent_spec.loader
host_agent = importlib.util.module_from_spec(agent_spec)
agent_spec.loader.exec_module(host_agent)


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_program(path: Path, *, steps: int = 3) -> None:
    names = ["Start"] + [f"Step{index}" for index in range(2, steps + 1)]
    graph = "graph TD\n" + "\n".join(
        f"{source} --> {target}" for source, target in zip(names, names[1:], strict=False)
    )
    graph += f"\n{names[-1]} --> endNode"
    write_json(
        path,
        [
            {"role": "system", "content": {"version": "1.0.0"}},
            {
                "role": "user",
                "content": {
                    "aisop": {"main": graph},
                    "functions": {
                        name: {"step1": f"execute {name}"} for name in names
                    },
                },
            },
        ],
    )


def persist_snapshot(cache_dir: Path, entries: list[dict]) -> dict:
    result = gate.persist_router_registry_snapshot(cache_dir, entries)
    assert result["status"] == "ok"
    return result["router_registry_snapshot"]


def prepared_router_cache(
    tmp_path: Path, *, engine_version: str = "6.19.16",
) -> tuple[Path, dict[str, dict]]:
    engine = tmp_path / "engine"
    write_json(
        engine / "main.aisop.json",
        [{"role": "system", "content": {"version": engine_version}}],
    )
    aiap_entry = tmp_path / "aiap" / "yijing" / "main.aisop.json"
    aisp_entry = tmp_path / "aisp" / "yijing" / "aisp.aisop.json"
    write_program(aiap_entry, steps=3)
    write_program(aisp_entry, steps=2)
    context = prepare.prepare_execution_context(
        "请用易经占卜",
        engine_aiap_dir=engine,
        session_id="cache-148-regression",
        origin_channel="web",
    )
    assert context is not None
    cache_dir = Path(context["cache_dir"])
    entries = [
        {
            "package_name": "soulbot_yijing_divination",
            "entry_path": str(aiap_entry),
            "workspace_dir": str(aiap_entry.parents[1]),
            "loading_mode": "normal",
            "protocol": "AIAP",
        },
        {
            "package_name": "yijing_aisp",
            "entry_path": str(aisp_entry),
            "workspace_dir": str(aisp_entry.parents[1]),
            "loading_mode": "node",
            "protocol": "AISP",
        },
    ]
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["router_registry_catalog"] = {
        "sha256": "a" * 64,
        "registry_version": "1.0",
        "route_entries": entries,
        "source_sha256": {},
        "captured_at": "2026-08-15T00:00:00+00:00",
        "provenance_owner": "registry_list",
    }
    write_json(index_path, index)
    snapshot = persist_snapshot(cache_dir, entries)
    bindings = {
        entry["protocol"]: {
            **entry,
            "registry_snapshot_sha256": snapshot["sha256"],
        }
        for entry in snapshot["entries"]
    }
    return cache_dir, bindings


def production_registry_entries() -> list[dict]:
    agent_dir = ENGINE.parent
    aiap_dir = agent_dir / "aiap"
    aisp_dir = agent_dir / "aisp"
    entries: list[dict] = []
    aiap_index = json.loads((aiap_dir / "aiap_list.json").read_text(encoding="utf-8-sig"))
    for item in aiap_index["packages"]:
        entries.append(
            {
                "package_name": item["id"].replace("_aiap", ""),
                "entry_path": str(agent_dir / item["path"]),
                "workspace_dir": str(aiap_dir),
                "loading_mode": item.get("loading_mode", "normal"),
                "protocol": "AIAP",
            }
        )
    aisp_index = json.loads((aisp_dir / "aisp_list.json").read_text(encoding="utf-8-sig"))
    for item in aisp_index["skills"]:
        entries.append(
            {
                "package_name": item["id"],
                "entry_path": str(agent_dir / item["path"]),
                "workspace_dir": str(aisp_dir),
                "loading_mode": "node",
                "protocol": "AISP",
            }
        )
    return entries


def choice_payload(bindings: dict[str, dict], *, engine_version: str | None = None) -> dict:
    envelope = gate.human_output_version_for_engine(engine_version)
    question = gate._human_question("易经请求同时匹配 AIAP 与 AISP，请选择。", "zh", envelope)
    prompt = gate._human_prompt(
        f"{question}\n"
        "1. 使用 AIAP 易经程序\n"
        "2. 使用 AISP 易经技能\n"
        "3. 取消任务\n"
        "也可以输入准确的具体要求。",
        "zh", envelope,
    )
    return {
        "question": question,
        "public_prompt": prompt,
        "output_envelope_version": envelope,
        "pause_scope": "router_selection",
        "options": [
            {
                "index": 1,
                "kind": "execute",
                "label": "使用 AIAP 易经程序",
                "intent": "route_aiap",
                "aliases": ["AIAP", "程序"],
                "route_binding": bindings["AIAP"],
            },
            {
                "index": 2,
                "kind": "execute",
                "label": "使用 AISP 易经技能",
                "intent": "route_aisp",
                "aliases": ["AISP", "技能"],
                "route_binding": bindings["AISP"],
            },
            {
                "index": 3,
                "kind": "cancel",
                "label": "取消任务",
                "intent": "cancel",
                "aliases": ["取消"],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {
            "index": 1,
            "rationale": "完整程序适合本次请求。",
            "binding": False,
        },
    }


def package_choice_payload(bindings: dict[str, dict]) -> dict:
    payload = choice_payload(bindings)
    payload.pop("pause_scope")
    payload.pop("allow_free_text")
    payload.pop("numeric_reply_enabled")
    for option in payload["options"]:
        binding = option.pop("route_binding", None)
        if binding:
            option["package_name"] = binding["package_name"]
    return payload


def observe_choice(cache_dir: Path) -> None:
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["pending_human_choice"].update(
        delivery_status="OBSERVED", delivery_channel="web"
    )
    write_json(index_path, index)


def test_aiap_choice_commits_route_and_resumes_first_business_node(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    paused = gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)

    resumed = gate.resume_waiting_execution(
        cache_dir, "1", origin_channel="web"
    )
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    plan = resumed["resume_execution_capsule"]["plan"]

    assert paused["entry_node"] == "RouterSelection"
    assert index["package_name"] == "soulbot_yijing_divination"
    assert index["loading_mode"] == "normal"
    assert index["current_node"] == "Start"
    assert index["expected_engine_self_claims"] == ["Router.execution-summary"]
    assert index["resume_checkpoint"]["entry_node"] == "Start"
    assert index["resume_ticket"]["entry_node"] == "Start"
    assert len(index["route_decisions"]) == 1
    route_decision = index["route_decisions"][0]
    assert route_decision["node"] == "[engine] Router.match"
    assert route_decision["selected"] == {
        "index": 1,
        "protocol": "AIAP",
        "package_name": "soulbot_yijing_divination",
        "entry_node": "Start",
    }
    assert route_decision["registry_snapshot_sha256"] == index[
        "router_registry_snapshot"
    ]["sha256"]
    assert plan["position"] == 1
    assert plan["total"] == 3
    assert plan["User_Language"] == "中文"
    assert plan["Thought_Output_MUST_USE"] == "中文"
    assert "thought_must_use_user_language" not in plan
    assert not any(name.startswith("Router.") for name in index.get("nodes_status", {}))

    rejected = updates.persist_resume_attempt_plan(cache_dir, plan)
    assert rejected["status"] == "error"
    assert "ROUTER_SELECTION_BOOTSTRAP_REQUIRED" in rejected["errors"][0]

    initialized = planner.initialize_outer_jit(
        Path(index["entry_path"]),
        cache_dir,
        ["Start", "Step2", "Step3"],
        execution_policy="normal_inline",
    )
    assert initialized["status"] == "ok", initialized
    prepared = planner.prepare_outer_occurrence(
        Path(index["entry_path"]), cache_dir, "Start"
    )
    assert prepared["status"] == "ok", prepared

    persisted = updates.persist_resume_attempt_plan(cache_dir, plan)
    assert persisted["status"] == "ok", persisted["errors"]
    final = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    assert len(final["route_decisions"]) == 1
    assert final["route_decisions"][0] == route_decision
    assert final["route_selection_resume"]["status"] == "BOOTSTRAPPED"
    assert final["route_selection_resume"]["bootstrap_required"] is False
    assert final["route_selection_resume"]["first_occurrence"] == "Start"


@pytest.mark.parametrize(
    "version,expected_claims",
    [
        ("6.19.16", ["Router.execution-summary"]),
        ("6.21.2", ["Router.execution-summary"]),
        ("6.21.3", ["Router.cache-setup", "Router.execution-summary"]),
        ("6.21.10", ["Router.cache-setup", "Router.execution-summary"]),
        ("6.22.0", ["Router.cache-setup", "Router.execution-summary"]),
        ("7.0.0", ["Router.cache-setup", "Router.execution-summary"]),
    ],
)
@pytest.mark.parametrize("reply,protocol", [("1", "AIAP"), ("2", "AISP")])
def test_selection_claim_order_is_versioned_only_after_human_choice(
    tmp_path, version, expected_claims, reply, protocol,
):
    cache_dir, bindings = prepared_router_cache(tmp_path, engine_version=version)
    index_path = cache_dir / "_index.json"
    before = json.loads(index_path.read_text(encoding="utf-8"))

    paused = gate.pause_with_choice(cache_dir, choice_payload(bindings, engine_version=version))
    assert paused["status"] == "ok", paused
    waiting = json.loads(index_path.read_text(encoding="utf-8"))
    assert waiting["expected_engine_self_claims"] == ["Router.execution-summary"]
    assert not waiting.get("package_name")
    assert "route_selection_resume" not in waiting
    observe_choice(cache_dir)

    resumed = gate.resume_waiting_execution(cache_dir, reply, origin_channel="web")

    assert resumed["status"] == "ok", resumed
    committed = json.loads(index_path.read_text(encoding="utf-8"))
    assert committed["expected_engine_self_claims"] == expected_claims
    assert committed["package_name"] == bindings[protocol]["package_name"]
    assert committed["trace_id"] == before["trace_id"]
    assert committed["route_selection_resume"]["bootstrap_required"] is True
    assert committed["current_node"] == "Start"
    assert not any(name.startswith("Router.") for name in committed.get("nodes_status", {}))
    assert not committed.get("render_claim_events", {}).get("engine_self")


def test_router_selection_resume_projection_is_minimal_and_authoritative(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    projection = gate.build_resume_projection(index)

    assert projection["trace_id"] == index["trace_id"]
    assert projection["package_name"] == "soulbot_yijing_divination"
    assert projection["entry_path"] == index["entry_path"]
    assert projection["workspace_dir"] == index["workspace_dir"]
    assert projection["loading_mode"] == "normal"
    assert projection["engine_file"] == "normal_engine.aisop.json"
    assert projection["current_node"] == "Start"
    assert projection["resume_ticket"]["status"] == "READY"
    assert projection["resume_ticket"]["entry_node"] == "Start"
    assert projection["resume_ticket"]["route_selection"] is True
    assert projection["route_selection_resume"]["status"] == "COMMITTED"
    assert projection["human_doubt_gate"]["state"] == "RESOLVED"
    assert projection["human_doubt_gate"]["execution_frozen"] is False
    assert projection["current_node_state"] is None
    assert projection["current_dispatch"] is None
    assert "user_message" not in projection
    assert "pending_human_choice" not in projection
    assert "nodes_status" not in projection


def test_router_selection_route_decision_is_idempotent(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    selected = index["pending_human_choice"]["options"][0]

    gate._commit_router_selection(index, selected)
    gate._commit_router_selection(index, selected)

    assert len(index["route_decisions"]) == 1
    assert index["route_decisions"][0]["question_id"] == index[
        "pending_human_choice"
    ]["question_id"]


def test_aisp_choice_requires_node_engine_bootstrap_before_plan(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)

    resumed = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    plan = resumed["resume_execution_capsule"]["plan"]

    assert index["package_name"] == "yijing_aisp"
    assert index["loading_mode"] == "node"
    rejected = updates.persist_resume_attempt_plan(cache_dir, plan)
    assert rejected["status"] == "error"
    assert "ROUTER_SELECTION_BOOTSTRAP_REQUIRED" in rejected["errors"][0]

    initialized = planner.initialize_outer_jit(
        Path(index["entry_path"]),
        cache_dir,
        ["Start", "Step2"],
        execution_policy="declared",
    )
    assert initialized["status"] == "ok", initialized
    prepared = planner.prepare_outer_occurrence(
        Path(index["entry_path"]), cache_dir, "Start"
    )
    assert prepared["status"] == "ok", prepared

    persisted = updates.persist_resume_attempt_plan(cache_dir, plan)
    assert persisted["status"] == "ok", persisted["errors"]
    final = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    assert final["route_selection_resume"]["status"] == "BOOTSTRAPPED"
    assert final["current_outer_occurrence"] == "Start"


def test_router_selection_bootstrap_rejects_partial_catalog_state(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)
    resumed = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    plan = resumed["resume_execution_capsule"]["plan"]
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["execution_strategy"] = "outer_jit_subflow_v1"
    write_json(index_path, index)

    rejected = updates.persist_resume_attempt_plan(cache_dir, plan)

    assert rejected["status"] == "error"
    assert "nodes_in_path" in rejected["errors"][0]
    assert "dispatch_plan" in rejected["errors"][0]


def test_router_selection_bootstrap_contract_is_explicit():
    main = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8"))
    normal = json.loads(
        (ENGINE / "normal_engine.aisop.json").read_text(encoding="utf-8")
    )
    node = json.loads((ENGINE / "node_engine.aisop.json").read_text(encoding="utf-8"))
    runtime = json.loads(
        (ENGINE / "runtime_contract.json").read_text(encoding="utf-8")
    )
    render = json.loads(
        (ENGINE / "render_contract.json").read_text(encoding="utf-8")
    )

    functions = main[1]["content"]["functions"]
    assert "ROUTE_SELECTION_CONTINUATION" in functions["resumeExec"]["step1"]
    assert "human_intent_gate.py --cache-dir={cache_dir} --inspect" in functions[
        "entry"
    ]["step1"]
    assert "Reuse the entry precheck resume_projection" in functions["resumeExec"]["step1"]
    assert "VALIDATE_RESUME_AUTHORITY is not authorization" in functions["entry"]["step1"]
    ambiguity = functions["match"]["ambiguity_snapshot"]
    assert "--project-router-choice" in ambiguity
    assert "runtime_contract.orchestrator.human_sovereignty_doubt_gate.question_contract.input_projection" in ambiguity
    assert "never repairs submitted public_prompt" in ambiguity
    projection = runtime['orchestrator']['human_sovereignty_doubt_gate']['question_contract']['input_projection']
    assert 'recommendation:null|{index,rationale}' in projection
    assert 'original pause writer must succeed before rendering' in projection
    assert "ROUTER_SELECTION_BOOTSTRAP_REQUIRED" in functions["resumeExec"]["step2"]
    assert "ROUTE_SELECTION_CONTINUATION" in functions["engineExec"]["step1"]
    for engine in (normal, node):
        program = engine[1]["content"]["functions"]["programExec"]
        assert "ROUTE_SELECTION_CONTINUATION" in program["step1"]
        assert "--outer-jit-init" in program["step2"]
        assert "ROUTER_SELECTION_BOOTSTRAP_REQUIRED" in program["step3"]

    resume = runtime["orchestrator"]["human_answer_resume"]
    assert "ROUTE_SELECTION_CONTINUATION" in resume["entry_validation"]
    assert "ROUTER_SELECTION_BOOTSTRAP_REQUIRED" in resume["entry_validation"]
    assert "cache-setup PLAN/begin/admission/outer-JIT/info/claim" in resume["resume_attempt_plan"]
    assert "before its business PLAN" in resume["resume_attempt_plan"]
    assert "trusted setup claim" in resume["entry_validation"]
    assert "require_setup_claim=False" in resume["entry_validation"]
    assert "business resume gate defaults True" in resume["entry_validation"]
    assert "BOOTSTRAPPED is written later" in resume["entry_validation"]
    assert (
        "ROUTER_SELECTION_BOOTSTRAP_REQUIRED"
        in render["engine_self"]["plan_rule"]
    )


def test_router_selection_operation_compiles_catalog_bindings_and_pauses(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    payload = package_choice_payload(bindings)
    before = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    paused = gate.pause_router_selection(cache_dir, payload)
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert paused["status"] == "ok", paused["errors"]
    assert paused["entry_node"] == "RouterSelection"
    assert index["status"] == "waiting_user"
    assert index["pipeline_state"] == "WAITING_USER"
    assert index["human_doubt_gate"]["execution_frozen"] is True
    assert index["pending_human_choice"]["public_prompt"] == payload["public_prompt"]
    assert json.dumps(payload, ensure_ascii=False, sort_keys=True) == before
    choices = index["pending_human_choice"]["options"]
    assert [item.get("route_binding", {}).get("package_name") for item in choices] == [
        "soulbot_yijing_divination",
        "yijing_aisp",
        None,
    ]
    assert all(
        item["route_binding"]["registry_snapshot_sha256"]
        == index["router_registry_snapshot"]["sha256"]
        for item in choices[:-1]
    )


def test_router_selection_rejects_model_owned_binding_without_freezing(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    payload = package_choice_payload(bindings)
    payload["options"][0]["route_binding"] = bindings["AIAP"]

    result = gate.pause_router_selection(cache_dir, payload)
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert "tool-owned" in result["errors"][0]
    assert index["status"] == "in_progress"
    assert "pending_human_choice" not in index


def test_router_selection_cli_is_one_deterministic_operation(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    payload_file = tmp_path / "router-choice.json"
    write_json(payload_file, package_choice_payload(bindings))

    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(TOOLS / "human_intent_gate.py"),
            f"--cache-dir={cache_dir}",
            f"--pause-router-selection={payload_file}",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)

    assert completed.returncode == 0
    assert result["status"] == "ok", result["errors"]
    assert result["entry_node"] == "RouterSelection"


def test_engine_precompiles_every_production_registry_entry(tmp_path):
    engine = tmp_path / "engine"
    write_json(
        engine / "main.aisop.json",
        [{"role": "system", "content": {"version": "6.19.16"}}],
    )
    context = prepare.prepare_execution_context(
        "hi",
        engine_aiap_dir=engine,
        session_id="fresh-hi-registry-preflight",
        origin_channel="web",
    )
    assert context is not None

    snapshot = persist_snapshot(
        Path(context["cache_dir"]), production_registry_entries()
    )
    unavailable = [
        entry for entry in snapshot["entries"] if entry["binding_status"] != "READY"
    ]
    creator = next(
        entry
        for entry in snapshot["entries"]
        if entry["package_name"] == "aisp_creator_evolution_aisp"
    )

    assert unavailable == []
    assert creator["entry_node"] == "classify_intent"
    assert creator["entry_resolution"] == "unique_jsonflow_root"
    assert creator["resume_plan_fields"]["total"] == 12


def test_fresh_hi_prompt_defers_registry_discovery_to_engine_tool(
    tmp_path, monkeypatch
):
    cache_dir = tmp_path / "cache" / "hi"
    write_json(
        cache_dir / "_index.json",
        {"user_language": "en", "engine_version": "6.19.16"},
    )
    context = {
        "turn_id": "hi-turn",
        "cache_dir": str(cache_dir),
        "cache_name": "hi",
        "trace_id": "hi-trace",
        "conversation_context_path": str(cache_dir / "conversation_context.json"),
        "user_language": "en",
        "session_id": "hi-session",
        "entry_mode": "fresh",
        "router_entry_required": True,
        "human_doubt_gate_state": "CLEAR",
        "execution_frozen": False,
    }
    monkeypatch.setattr(
        host_agent, "_prepare_execution_context", lambda *args, **kwargs: context
    )
    event = SimpleNamespace(
        author="user",
        content=SimpleNamespace(parts=[SimpleNamespace(text="hi")]),
    )
    ctx = SimpleNamespace(
        run_config=None,
        session=SimpleNamespace(id="hi-session", events=[event]),
    )

    prompt = host_agent._router_instruction(ctx)
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    engine_main = (
        ROOT
        / "examples"
        / "simple"
        / "Soul_Agent"
        / "soulrun_aiap"
        / "main.aisop.json"
    ).read_text(encoding="utf-8")

    assert "[Available AIAP packages]" not in prompt
    assert "aisp_creator_evolution_aisp" not in prompt
    assert "python_tools/list.py --json --cache-dir={cache_dir}" not in prompt
    assert "catalog_sha256" not in prompt
    assert "--prepare-router-snapshot" not in prompt
    assert "[EXECUTE ENGINE ENTRY]" in prompt
    assert "entry: aisop.main" in prompt
    assert "python_tools/list.py --json --cache-dir={cache_dir}" in engine_main
    assert "catalog_sha256" in engine_main
    assert "--pause-router-selection" in engine_main
    assert "--prepare-router-snapshot" not in engine_main
    assert "[EXECUTION CONTEXT]" in prompt
    assert "entry_mode: fresh" in prompt
    assert "router_registry_snapshot" not in index
    assert "router_registry_catalog" not in index
    assert "[ROUTER SELECTION FAST ENTRY CAPSULE]" not in prompt
    assert "route_binding_ref:" not in prompt
    assert "unique_jsonflow_root" not in prompt


def test_engine_router_snapshot_cli_executes_without_host_logic(tmp_path):
    engine = tmp_path / "engine"
    write_json(
        engine / "main.aisop.json",
        [{"role": "system", "content": {"version": "6.19.16"}}],
    )
    context = prepare.prepare_execution_context(
        "hi",
        engine_aiap_dir=engine,
        session_id="engine-owned-router-snapshot",
        origin_channel="web",
    )
    assert context is not None
    cache_dir = Path(context["cache_dir"])
    payload = tmp_path / "router_entries.json"
    write_json(payload, {"entries": production_registry_entries()})

    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(TOOLS / "human_intent_gate.py"),
            "--cache-dir",
            str(cache_dir),
            "--prepare-router-snapshot",
            str(payload),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)
    snapshot = result["router_registry_snapshot"]

    assert completed.returncode == 0
    assert result["status"] == "ok"
    assert snapshot["provenance_owner"] == "human_intent_gate"
    assert all(entry["binding_status"] == "READY" for entry in snapshot["entries"])
    creator = next(
        entry
        for entry in snapshot["entries"]
        if entry["package_name"] == "aisp_creator_evolution_aisp"
    )
    assert creator["entry_node"] == "classify_intent"
    assert creator["entry_resolution"] == "unique_jsonflow_root"
    assert creator["resume_plan_fields"]["total"] == 12

def test_malformed_registry_entry_cannot_break_other_routes_or_direct_reply(tmp_path):
    engine = tmp_path / "engine"
    write_json(
        engine / "main.aisop.json",
        [{"role": "system", "content": {"version": "6.19.16"}}],
    )
    good_entry = tmp_path / "registry" / "good" / "main.aisop.json"
    bad_entry = tmp_path / "registry" / "bad" / "main.aisop.json"
    write_program(good_entry, steps=2)
    write_json(
        bad_entry,
        [
            {"role": "system", "content": {"version": "1.0.0"}},
            {
                "role": "user",
                "content": {
                    "functions": {
                        "Alpha": {"step1": "alpha"},
                        "Beta": {"step1": "beta"},
                    }
                },
            },
        ],
    )
    context = prepare.prepare_execution_context(
        "hi",
        engine_aiap_dir=engine,
        session_id="fresh-hi-one-malformed-package",
        origin_channel="web",
    )
    assert context is not None
    cache_dir = Path(context["cache_dir"])
    entries = [
        {
            "package_name": name,
            "entry_path": str(entry),
            "workspace_dir": str(entry.parent.parent),
            "loading_mode": "normal",
            "protocol": "AIAP",
        }
        for name, entry in (("good", good_entry), ("bad", bad_entry))
    ]

    snapshot = persist_snapshot(cache_dir, entries)
    by_name = {entry["package_name"]: entry for entry in snapshot["entries"]}

    assert by_name["good"]["binding_status"] == "READY"
    assert by_name["bad"]["binding_status"] == "UNAVAILABLE"
    assert by_name["bad"]["binding_error_code"] == "DELEGATED_ENTRY_AMBIGUOUS"
    assert json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))[
        "router_registry_snapshot"
    ]["sha256"] == snapshot["sha256"]


def test_aisp_choice_keeps_node_mode_and_preallocated_agent_identity(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)

    resumed = gate.resume_waiting_execution(
        cache_dir, "2", origin_channel="web"
    )
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    plan = resumed["resume_execution_capsule"]["plan"]

    assert index["package_name"] == "yijing_aisp"
    assert index["loading_mode"] == "node"
    assert plan["execute_mode"] == "agent"
    assert plan["expected_agent_id"].startswith("auto-")
    assert plan["position"] == 1
    assert plan["total"] == 2


def test_router_cancel_never_commits_a_route(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)

    cancelled = gate.resume_waiting_execution(
        cache_dir, "3", origin_channel="web"
    )
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert cancelled["state"] == "CANCELLED"
    assert index["status"] == "abandoned"
    assert "route_selection_resume" not in index
    assert not index.get("package_name")
    assert not index.get("route_decisions")


def test_router_binding_must_match_the_engine_snapshot(tmp_path):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    payload = choice_payload(bindings)
    payload["options"][0]["route_binding"]["entry_path"] += ".tampered"

    result = gate.pause_with_choice(cache_dir, payload)

    assert result["status"] == "error"
    assert result["errors"] == ["ROUTER_ROUTE_BINDING_MISMATCH:1"]


def test_v6_19_16_plan_rejects_wrong_language_retired_field_and_bad_coordinate(
    tmp_path,
):
    cache_dir, bindings = prepared_router_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload(bindings))
    observe_choice(cache_dir)
    resumed = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    plan = resumed["resume_execution_capsule"]["plan"]

    wrong_language = {**plan, "Thought_Output_MUST_USE": "English"}
    language_result = updates.persist_resume_attempt_plan(cache_dir, wrong_language)
    retired = {**plan, "thought_must_use_user_language": "yes"}
    retired_result = updates.persist_resume_attempt_plan(cache_dir, retired)
    bad_coordinate = {**plan, "position": 4, "total": 3}
    coordinate_result = updates.persist_resume_attempt_plan(cache_dir, bad_coordinate)

    assert language_result["status"] == "error"
    assert any("Thought_Output_MUST_USE" in item for item in language_result["errors"])
    assert retired_result["status"] == "error"
    assert any("is retired" in item for item in retired_result["errors"])
    assert coordinate_result["status"] == "error"
    assert any("position/total" in item for item in coordinate_result["errors"])
