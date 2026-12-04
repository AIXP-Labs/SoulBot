from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE_TOOLS = ROOT / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
sys.path.insert(0, str(ENGINE_TOOLS))

from engine_contracts import (  # noqa: E402
    classify_run_mode,
    dispatch_completion_failure,
    governance_completion_failure,
    load_verified_json_contract,
    terminal_completion_failure,
    validate_execute_engine_router,
    verify_governance_directory,
)


def _write_contract(root, payload: bytes = b'{"z": 1, "a": [2, 3]}'):
    path = root / "contract.json"
    path.write_bytes(payload)
    return path, {
        "file": "contract.json",
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def test_verified_contract_preserves_semantics_with_compact_transport(tmp_path):
    path, spec = _write_contract(tmp_path)

    contract = load_verified_json_contract(
        tmp_path,
        spec,
        expected_file="contract.json",
    )

    assert contract.path == path.resolve()
    assert contract.value == {"z": 1, "a": [2, 3]}
    assert contract.compact_json == '{"z":1,"a":[2,3]}'


def test_verified_contract_rejects_digest_mismatch(tmp_path):
    _path, spec = _write_contract(tmp_path)
    spec["sha256"] = "0" * 64

    with pytest.raises(ValueError, match="integrity check failed"):
        load_verified_json_contract(tmp_path, spec, expected_file="contract.json")


@pytest.mark.parametrize(
    ("index", "expected"),
    (
        ({"route": "no_match", "execution_mode": "direct_reply"}, (None, None)),
        (
            {
                "route": "matched",
                "package_name": "fixture",
                "loading_mode": "lite",
                "execution_mode": "lite",
            },
            ("lite", None),
        ),
        (
            {
                "route": "matched",
                "package_name": "fixture",
                "loading_mode": "normal",
                "execution_mode": "pipeline",
            },
            ("normal", None),
        ),
        (
            {
                "route": "matched",
                "package_name": "fixture",
                "loading_mode": "node",
                "execution_mode": "node",
            },
            ("node", None),
        ),
    ),
)
def test_classify_run_mode_accepts_real_direct_lite_normal_and_node_shapes(
    index, expected
):
    assert classify_run_mode(index) == expected


@pytest.mark.parametrize(
    "updates",
    (
        {},
        {"loading_mode": "Normal", "execution_mode": "normal"},
        {"loading_mode": "unknown", "execution_mode": "engine"},
        {"loading_mode": "normal"},
        {"loading_mode": "normal", "execution_mode": "direct_reply"},
    ),
)
def test_classify_run_mode_rejects_matched_missing_or_invalid_modes(updates):
    index = {"route": "matched", "package_name": "fixture", **updates}
    assert classify_run_mode(index) == (None, "RUN_MODE_CLASSIFICATION_INVALID")


def test_classify_run_mode_rejects_non_direct_execution_without_match_anchors():
    assert classify_run_mode({"execution_mode": "node"}) == (
        None,
        "RUN_MODE_CLASSIFICATION_INVALID",
    )


@pytest.mark.parametrize("index", ({}, {"route": ""}, {"route": None}))
def test_classify_run_mode_rejects_missing_explicit_direct_evidence(index):
    assert classify_run_mode(index) == (
        None,
        "RUN_MODE_CLASSIFICATION_INVALID",
    )


def test_classify_run_mode_replays_sanitized_live_cache_shapes():
    fixture = ROOT / "tests/fixtures/execute_engine/run_mode/live_cache_modes.json"
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    for case in cases:
        index = case["index"]
        assert classify_run_mode(index) == (case["expected_mode"], None), case["cache"]

    matched = dict(next(case["index"] for case in cases if case["cache"] == 128))
    matched.pop("loading_mode")
    assert classify_run_mode(matched) == (
        None,
        "RUN_MODE_CLASSIFICATION_INVALID",
    )

    erased = dict(next(case["index"] for case in cases if case["cache"] == 128))
    for key in (
        "aiap_name",
        "package_name",
        "entry_path",
        "engine_file",
        "route",
        "loading_mode",
        "execution_mode",
    ):
        erased.pop(key, None)
    assert classify_run_mode(erased) == (
        None,
        "RUN_MODE_CLASSIFICATION_INVALID",
    )


@pytest.mark.parametrize(
    "spec",
    [
        None,
        {},
        {"file": "../contract.json", "sha256": "0" * 64},
        {"file": "contract.json", "sha256": "not-a-digest"},
    ],
)
def test_verified_contract_rejects_invalid_declarations(tmp_path, spec):
    with pytest.raises(ValueError):
        load_verified_json_contract(tmp_path, spec, expected_file="contract.json")


def test_verified_contract_rejects_duplicate_json_keys(tmp_path):
    _path, spec = _write_contract(tmp_path, b'{"key": 1, "key": 2}')

    with pytest.raises(ValueError, match="invalid Execute Engine JSON contract"):
        load_verified_json_contract(tmp_path, spec, expected_file="contract.json")


def test_router_validator_accepts_the_minimum_executable_shape():
    router = [
        {
            "role": "system",
            "content": {
                "protocol": "AIAP V1.0.0",
                "version": "1.0.0",
                "system_prompt": "Execute the program",
            },
        },
        {"role": "user", "content": {"functions": {"execute": {"step1": "run"}}}},
    ]

    assert validate_execute_engine_router(router) is router


@pytest.mark.parametrize(
    "router",
    [
        None,
        [],
        [{"role": "system", "content": {}}, {"role": "user", "content": {}}],
        [
            {
                "role": "system",
                "content": {
                    "protocol": "AIAP V1.0.0",
                    "version": "1.0.0",
                    "system_prompt": "Execute",
                },
            },
            {"role": "assistant", "content": {"functions": {"execute": {}}}},
        ],
    ],
)
def test_router_validator_rejects_non_executable_shapes(router):
    with pytest.raises(ValueError, match="Execute Engine Router"):
        validate_execute_engine_router(router)


@pytest.mark.parametrize(
    ("index", "expected"),
    (
        ({"execution_mode": "direct_reply"}, None),
        (
            {
                "route": "matched",
                "package_name": "fixture",
                "loading_mode": "lite",
                "execution_mode": "lite",
            },
            None,
        ),
        (
            {
                "route": "matched",
                "package_name": "fixture",
                "loading_mode": "normal",
                "execution_mode": "normal",
            },
            "DISPATCH_AUDIT_REQUIRED",
        ),
        (
            {"route": "matched", "package_name": "fixture"},
            "RUN_MODE_CLASSIFICATION_INVALID",
        ),
        (
            {
                "loading_mode": "normal",
                "execution_mode": "pipeline",
                "package_name": "fixture",
                "dispatch_audit": {
                    "audit_stage": "post-execution",
                    "severity": "CRITICAL",
                },
            },
            "DISPATCH_AUDIT_CRITICAL",
        ),
        (
            {
                "loading_mode": "node",
                "execution_mode": "node",
                "package_name": "fixture",
                "dispatch_audit": {
                    "audit_stage": "post-execution",
                    "severity": "WARN",
                },
            },
            None,
        ),
    ),
)
def test_dispatch_completion_failure_is_mode_scoped(index, expected):
    assert dispatch_completion_failure(index) == expected


def _governance_evidence(*, status="PASS", trace_id="trace"):
    return {
        "status": status,
        "algorithm": "canonical_v1.0",
        "hash_algorithm_version": "1.0",
        "trace_id": trace_id,
        "computed_hash": "a" * 64,
        "files_hashed": ["main.aisop.json"],
        "checks": [
            {"file": name, "status": "PASS"}
            for name in ("AIAP.md", "agent_card.json", "quality_baseline.json")
        ],
        "drift": status != "PASS",
        "provenance_owner": "governance_verify",
    }


@pytest.mark.parametrize(
    ("index", "expected"),
    (
        ({"execution_mode": "direct_reply"}, None),
        (
            {
                "package_name": "fixture",
                "loading_mode": "normal",
                "execution_mode": "normal",
            },
            "GOVERNANCE_HASH_VERIFICATION_REQUIRED",
        ),
        (
            {"route": "matched", "entry_path": "D:/fixture/main.aisop.json"},
            "RUN_MODE_CLASSIFICATION_INVALID",
        ),
        (
            {
                "loading_mode": "node",
                "execution_mode": "hybrid",
                "package_name": "fixture",
                "trace_id": "trace",
                "pipeline_metadata": {
                    "governance_hash_verification": _governance_evidence()
                },
            },
            None,
        ),
        (
            {
                "loading_mode": "lite",
                "execution_mode": "lite",
                "package_name": "fixture",
                "trace_id": "other-trace",
                "pipeline_metadata": {
                    "governance_hash_verification": _governance_evidence()
                },
            },
            "GOVERNANCE_HASH_VERIFICATION_INVALID",
        ),
        (
            {
                "loading_mode": "normal",
                "execution_mode": "engine",
                "package_name": "fixture",
                "trace_id": "trace",
                "pipeline_metadata": {
                    "governance_hash_verification": _governance_evidence(status="FAIL")
                },
            },
            "GOVERNANCE_HASH_DRIFT",
        ),
    ),
)
def test_governance_completion_failure_is_trace_bound(index, expected):
    assert governance_completion_failure(index) == expected


def test_terminal_completion_failure_prioritizes_dispatch_integrity():
    index = {
        "loading_mode": "normal",
        "execution_mode": "normal",
        "package_name": "fixture",
        "dispatch_audit": {
            "audit_stage": "post-execution",
            "severity": "CRITICAL",
        },
    }

    assert terminal_completion_failure(index) == "DISPATCH_AUDIT_CRITICAL"


def test_verify_governance_directory_checks_every_required_copy(tmp_path):
    (tmp_path / "main.aisop.json").write_text(
        '{"aisop":{"main":"graph TD; A-->B"}}',
        encoding="utf-8",
    )
    placeholder = "0" * 64
    (tmp_path / "AIAP.md").write_text(
        f'---\ngovernance_hash: "{placeholder}"\n---\n',
        encoding="utf-8",
    )
    for name in ("agent_card.json", "quality_baseline.json"):
        (tmp_path / name).write_text(
            f'{{"governance_hash":"{placeholder}"}}',
            encoding="utf-8",
        )

    first = verify_governance_directory(tmp_path, trace_id="trace")
    assert first["status"] == "FAIL"
    computed_hash = first["computed_hash"]
    (tmp_path / "AIAP.md").write_text(
        f'---\ngovernance_hash: "{computed_hash}"\n---\n',
        encoding="utf-8",
    )
    for name in ("agent_card.json", "quality_baseline.json"):
        (tmp_path / name).write_text(
            f'{{"governance_hash":"{computed_hash}"}}',
            encoding="utf-8",
        )

    verified = verify_governance_directory(tmp_path, trace_id="trace")

    assert verified["status"] == "PASS"
    assert verified["trace_id"] == "trace"
    assert verified["drift"] is False
    assert {check["file"] for check in verified["checks"]} == {
        "AIAP.md",
        "agent_card.json",
        "quality_baseline.json",
    }
