from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"


def load_json(name: str):
    return json.loads((ENGINE / name).read_text(encoding="utf-8"))


def test_product_or_protocol_wording_is_not_executor_naming() -> None:
    gate = load_json("runtime_contract.json")["orchestrator"][
        "human_sovereignty_doubt_gate"
    ]
    authority = " ".join(str(value) for value in gate.values())

    assert "product/artifact/protocol wording is not executor naming" in authority
    assert "exact registered package id" in authority
    assert "unique registered alias" in authority


def test_aiap_and_aisp_candidates_are_peers_and_freeze_before_target_read() -> None:
    runtime = load_json("runtime_contract.json")
    gate = runtime["orchestrator"]["human_sovereignty_doubt_gate"]
    authority = " ".join(str(value) for value in gate.values())
    main = load_json("main.aisop.json")[1]["content"]["functions"]
    uncertain = main["match"]["uncertain"]

    assert "peer AIAP/AISP candidates" in authority
    assert "no protocol priority" in authority
    assert "before target read" in uncertain
    assert "classifier cannot break ties" in uncertain
    assert "--pause-with-choice" in uncertain
    assert "STOP" in uncertain


def test_recommendation_is_a_conditional_non_binding_obligation() -> None:
    gate = load_json("runtime_contract.json")["orchestrator"][
        "human_sovereignty_doubt_gate"
    ]
    recommendation = gate["question_contract"]["recommendation"]

    assert "Required" in recommendation
    assert "evidence favors an option" in recommendation
    assert "state no honest recommendation" in recommendation
    assert "binding=false" in recommendation
    assert "silence/timeout never adopts it" in recommendation


def test_classifier_is_only_a_single_package_error_recovery_path() -> None:
    functions = load_json("main.aisop.json")[1]["content"]["functions"]
    classifier = " ".join(str(value) for value in functions["classify"].values())

    assert "ERROR-RECOVERY ONLY" in classifier
    assert "never to break a multi-candidate tie" in classifier
    assert "One recovered package routes" in classifier
    assert "No covert auto-pick" in classifier
    assert "ROLE UNDER  " not in classifier
    assert "under the  ask-principle" not in classifier
