"""Semantic HSAW projection is read-only and preserves the original write gates."""

import importlib.util
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from tests.test_aisop.test_execute_engine_human_resume import prepared_cache, write_json
from tests.test_aisop.test_execute_engine_router_selection_resume import prepared_router_cache

ROOT = Path(__file__).resolve().parents[2]
ENGINE = Path(
    os.environ.get(
        "HSAW_PROJECTION_ENGINE", ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
    )
)
spec = importlib.util.spec_from_file_location(
    "choice_projection_gate", ENGINE / "python_tools/human_intent_gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def semantic():
    return dict(
        question="如何继续？\n尚未执行，不自动选项。",
        options=[
            dict(kind="resume", label="继续", intent="恢复原步骤，不重放"),
            dict(kind="cancel", label="取消", intent="保留已完成的效果"),
        ],
        closing="没有足够证据作建议。你也可给出具体要求。",
        recommendation=None,
        reason_code="NODE_RUNTIME_DOUBT",
        pause_scope="business_node",
    )


def state(tmp_path, language="zh", version="6.25.0", router=False):
    if router:
        cache, _ = prepared_router_cache(tmp_path, engine_version=version)
    else:
        _, cache = prepared_cache(tmp_path)
    index = json.loads((cache / "_index.json").read_bytes())
    index.update(engine_version=version, user_language=language)
    write_json(cache / "_index.json", index)
    return cache


def tree(path):
    return {
        str(p.relative_to(path)): (p.stat().st_mtime_ns, p.read_bytes())
        for p in path.rglob("*")
        if p.is_file()
    }


def cli(cache, file, router=False):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(ENGINE / "python_tools/human_intent_gate.py"),
            "--cache-dir",
            str(cache),
            "--project-router-choice" if router else "--project-choice",
            str(file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


@pytest.mark.parametrize(
    "language", ["zh", "zh-Hant", "en", "ja", "ko", "fr", "de", "es", "pt", "it", "ru", "ar", "hi"]
)
def test_projection_preserves_text_and_existing_localized_envelope(tmp_path, language):
    cache = state(tmp_path, language)
    value = semantic()
    value["question"] += '\n"quoted" / D:\\newworkspace\\aiap\\file.json'
    before, original = tree(tmp_path), deepcopy(value)
    result = gate.project_choice(cache, value)
    assert result["status"] == "ok"
    payload = result["payload"]
    assert payload["question"] == gate._human_question(
        value["question"], language, payload["output_envelope_version"]
    )
    assert not gate._choice_payload_errors_for_index(
        json.loads((cache / "_index.json").read_bytes()), payload
    )
    for n, item in enumerate(value["options"], 1):
        assert f"{n}. {item['label']}\n{item['intent']}" in payload["public_prompt"]
    assert value["closing"] in payload["public_prompt"]
    assert payload["allow_free_text"] is payload["numeric_reply_enabled"] is True
    assert payload["recommendation"] is None
    assert result == gate.project_choice(cache, value)
    assert tree(tmp_path) == before and value == original


@pytest.mark.parametrize("version", ["6.19.16", "6.20.40", "6.21.0", "6.24.0", "6.25.0"])
def test_versioned_shell_uses_existing_owner(tmp_path, version):
    cache = state(tmp_path, version=version)
    result = gate.project_choice(cache, semantic())
    assert result["payload"]["output_envelope_version"] == gate.human_output_version_for_engine(
        version
    )
    assert not gate._choice_payload_errors_for_index(
        json.loads((cache / "_index.json").read_bytes()), result["payload"]
    )


@pytest.mark.parametrize("size", [2, 12])
def test_valid_option_bounds_and_nonbinding_recommendation(tmp_path, size):
    cache = state(tmp_path)
    value = semantic()
    value["options"] = [
        dict(kind="resume", label=f"继续{i}", intent=f"动作{i}") for i in range(size - 1)
    ] + [value["options"][-1]]
    value["recommendation"] = dict(index=1, rationale="证据支持第一项；建议非绑定。")
    value["closing"] = "建议1：" + value["recommendation"]["rationale"] + " 请给出具体要求。"
    result = gate.project_choice(cache, value)
    assert result["payload"]["recommendation"] == {**value["recommendation"], "binding": False}
    assert [o["index"] for o in result["payload"]["options"]] == list(range(1, size + 1))


@pytest.mark.parametrize(
    "case",
    [
        "missing_question",
        "empty_question",
        "empty_closing",
        "free_text",
        "too_few",
        "too_many",
        "no_cancel",
        "two_cancels",
        "cancel_first",
        "kind",
        "empty_label",
        "empty_intent",
        "alias_duplicate",
        "alias_type",
        "index",
        "route_binding",
        "public_prompt",
        "question_id",
        "defect",
        "validation_dispute",
        "rec_binding",
        "rec_bool",
        "rec_cancel",
        "rec_missing_text",
        "rec_extra",
        "unknown",
        "package_on_business",
    ],
)
def test_rejects_invalid_or_owned_input_without_writes(tmp_path, case):
    cache = state(tmp_path)
    value = semantic()
    if case == "missing_question":
        value.pop("question")
    elif case == "empty_question":
        value["question"] = " "
    elif case == "empty_closing":
        value["closing"] = ""
    elif case == "free_text":
        value["closing"] = "No additional choices."
    elif case == "too_few":
        value["options"] = value["options"][-1:]
    elif case == "too_many":
        value["options"] = value["options"][:1] * 12 + value["options"][-1:]
    elif case == "no_cancel":
        value["options"][-1]["kind"] = "resume"
    elif case == "two_cancels":
        value["options"][0]["kind"] = "cancel"
    elif case == "cancel_first":
        value["options"].reverse()
    elif case == "kind":
        value["options"][0]["kind"] = "approve"
    elif case == "empty_label":
        value["options"][0]["label"] = ""
    elif case == "empty_intent":
        value["options"][0]["intent"] = None
    elif case == "alias_duplicate":
        value["options"][0]["aliases"] = ["AIAP", "aiap"]
    elif case == "alias_type":
        value["options"][0]["aliases"] = [5]
    elif case in {"index", "route_binding"}:
        value["options"][0][case] = 1
    elif case == "package_on_business":
        value["options"][0]["package_name"] = "surprise"
    elif case.startswith("rec_"):
        value["recommendation"] = dict(index=1, rationale="建议非绑定。")
        value["closing"] += "建议非绑定。"
        if case == "rec_binding":
            value["recommendation"]["binding"] = True
        elif case == "rec_bool":
            value["recommendation"]["index"] = True
        elif case == "rec_cancel":
            value["recommendation"]["index"] = 2
        elif case == "rec_missing_text":
            value["closing"] = "具体要求"
        elif case == "rec_extra":
            value["recommendation"]["selected"] = True
    else:
        value[case] = {}
    before, original = tree(tmp_path), deepcopy(value)
    with pytest.raises((ValueError, TypeError)):
        gate.project_choice(cache, value)
    assert tree(tmp_path) == before and value == original


def router_semantic():
    value = semantic()
    value.pop("pause_scope")
    value["options"][0].update(kind="execute", package_name="soulbot_yijing_divination")
    value["options"].insert(
        1, dict(kind="execute", label="AISP", intent="轻量帮助", package_name="yijing_aisp")
    )
    return value


def test_router_projection_never_reads_program_or_mints_binding(tmp_path, monkeypatch):
    cache = state(tmp_path, router=True)
    before = tree(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("Projection must not compile/write a router snapshot or acquire a lock")

    monkeypatch.setattr(gate, "persist_router_registry_snapshot", forbidden)
    monkeypatch.setattr(gate, "resolve_resume_entry", forbidden)
    monkeypatch.setattr(gate, "_FileLock", forbidden)
    result = gate.project_choice(cache, router_semantic(), router=True)
    assert "route_binding" not in result["payload"]["options"][0]
    assert "--pause-router-selection" in result["submit_command"]
    assert tree(tmp_path) == before


@pytest.mark.parametrize(
    "case", ["missing_catalog", "unknown", "duplicate", "terminal_package", "binding"]
)
def test_router_rejects_ambiguous_and_caller_bound_routes(tmp_path, case):
    cache = state(tmp_path, router=True)
    value = router_semantic()
    if case == "missing_catalog":
        index = json.loads((cache / "_index.json").read_bytes())
        index.pop("router_registry_catalog")
        write_json(cache / "_index.json", index)
    elif case == "unknown":
        value["options"][0]["package_name"] = "absent"
    elif case == "duplicate":
        value["options"][1]["package_name"] = value["options"][0]["package_name"]
    elif case == "terminal_package":
        value["options"][-1]["package_name"] = "yijing_aisp"
    else:
        value["options"][0]["route_binding"] = {}
    before = tree(tmp_path)
    with pytest.raises((ValueError, TypeError)):
        gate.project_choice(cache, value, router=True)
    assert tree(tmp_path) == before


@pytest.mark.parametrize("router", [False, True])
def test_real_cli_projects_then_original_writer_freezes(tmp_path, router):
    cache = state(tmp_path, router=router)
    file = tmp_path / "input.json"
    write_json(file, router_semantic() if router else semantic())
    before = tree(tmp_path)
    result = cli(cache, file, router)
    assert result.returncode == 0, result.stdout + result.stderr
    assert tree(tmp_path) == before
    projected = json.loads(result.stdout)
    file.write_text(
        json.dumps(projected["payload"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(ENGINE / "python_tools/human_intent_gate.py"),
            "--cache-dir",
            str(cache),
            "--pause-router-selection" if router else "--pause-with-choice",
            str(file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    stored = json.loads((cache / "_index.json").read_bytes())
    assert stored["pipeline_state"] == stored["human_doubt_gate"]["state"] == "WAITING_USER"
    assert stored["human_doubt_gate"]["execution_frozen"] is True
    assert stored["pending_human_choice"]["public_prompt"] == projected["payload"]["public_prompt"]


@pytest.mark.parametrize(
    "raw", ['{"question":"x","question":"y"}', '{"question":NaN}', '{"x":Infinity}', "[]"]
)
def test_strict_json_cli_errors_do_not_create_missing_cache(tmp_path, raw):
    file = tmp_path / "bad.json"
    file.write_text(raw, encoding="utf-8")
    before = tree(tmp_path)
    result = cli(tmp_path / "absent", file)
    assert result.returncode == 1
    assert "input_reference" in json.loads(result.stdout)
    assert tree(tmp_path) == before


def test_missing_and_damaged_index_no_mutation(tmp_path):
    with pytest.raises((OSError, ValueError)):
        gate.project_choice(tmp_path, semantic())
    assert not list(tmp_path.iterdir())
    (tmp_path / "_index.json").write_bytes(b"{broken")
    before = tree(tmp_path)
    with pytest.raises(ValueError):
        gate.project_choice(tmp_path, semantic())
    assert tree(tmp_path) == before


@pytest.mark.parametrize("answer", ["1", "3", "4"])
def test_original_answer_gate_retains_resume_terminate_cancel(tmp_path, answer):
    from tests.test_aisop.test_execute_engine_router_selection_resume import observe_choice

    cache = state(tmp_path, router=True)
    value = router_semantic()
    value["options"].insert(
        2, dict(kind="terminate", label="停止本轮", intent="停止并保留全部证据")
    )
    payload = gate.project_choice(cache, value, router=True)["payload"]
    assert gate.pause_router_selection(cache, payload)["status"] == "ok"
    observe_choice(cache)
    for invalid in ["", "99"]:
        gate.resume_waiting_execution(cache, invalid, origin_channel="web")
        waiting = json.loads((cache / "_index.json").read_bytes())
        assert waiting["human_doubt_gate"]["execution_frozen"] is True
        assert waiting["pending_human_choice"]["public_prompt"] == payload["public_prompt"]
    assert gate.resume_waiting_execution(cache, answer, origin_channel="web")["status"] == "ok"
    index = json.loads((cache / "_index.json").read_bytes())
    if answer == "1":
        assert index["package_name"] == "soulbot_yijing_divination"
        assert index["resume_ticket"]["entry_node"] == "Start"
        assert index["resume_ticket"]["status"] == "READY"
    else:
        assert index["pipeline_state"] == "ABANDONED"
        assert index.get("resume_ticket", {}).get("status") != "READY"


def test_original_writer_rechecks_current_catalog(tmp_path):
    cache = state(tmp_path, router=True)
    payload = gate.project_choice(cache, router_semantic(), router=True)["payload"]
    index = json.loads((cache / "_index.json").read_bytes())
    index["router_registry_catalog"]["route_entries"] = []
    write_json(cache / "_index.json", index)
    assert gate.pause_router_selection(cache, payload)["status"] == "error"
    assert not json.loads((cache / "_index.json").read_bytes()).get("pending_human_choice")


@pytest.mark.parametrize(
    "field,value", [("engine_version", None), ("engine_version", "bad"), ("user_language", "")]
)
def test_missing_owner_metadata_is_not_guessed(tmp_path, field, value):
    cache = state(tmp_path)
    index = json.loads((cache / "_index.json").read_bytes())
    index[field] = value
    write_json(cache / "_index.json", index)
    before = tree(tmp_path)
    with pytest.raises(ValueError):
        gate.project_choice(cache, semantic())
    assert tree(tmp_path) == before


def test_projected_payload_still_cannot_pause_terminal_run(tmp_path):
    cache = state(tmp_path)
    index = json.loads((cache / "_index.json").read_bytes())
    index.update(status="completed", pipeline_state="COMPLETED")
    write_json(cache / "_index.json", index)
    before = tree(tmp_path)
    result = gate.project_choice(cache, semantic())
    assert result["status"] == "ok"
    assert "no pause" in result["authority"]
    assert gate.pause_with_choice(cache, result["payload"])["status"] == "error"
    assert tree(tmp_path) == before
