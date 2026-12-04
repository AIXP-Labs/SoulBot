"""Branch-aware completeness regressions for the bundled Execute Engine."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = (
    ROOT
    / "examples"
    / "simple"
    / "Soul_Agent"
    / "soulrun_aiap"
    / "python_tools"
)
DISPATCH_AUDIT = TOOL_DIR / "dispatch_audit.py"


def load_dispatch_audit():
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    spec = importlib.util.spec_from_file_location(
        "execute_engine_dispatch_audit_completeness",
        DISPATCH_AUDIT,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_program(
    path: Path,
    graph: str,
    nodes: list[str],
    *,
    function_overrides: dict[str, dict] | None = None,
) -> None:
    functions = {node: {"step1": f"Execute {node}"} for node in nodes}
    functions.update(function_overrides or {})
    payload = [
        {"role": "system", "content": {"name": "fixture"}},
        {
            "role": "user",
            "content": {
                "aisop": {"main": graph},
                "functions": functions,
            },
        },
    ]
    path.write_text(json.dumps(payload), encoding="utf-8")


def write_index(cache_dir: Path, nodes_in_path: list[str]) -> None:
    cache_dir.mkdir()
    (cache_dir / "_index.json").write_text(
        json.dumps({"nodes_in_path": nodes_in_path, "nodes_status": {}}),
        encoding="utf-8",
    )


def test_dotted_error_only_node_is_not_unconditional_main_path(tmp_path):
    dispatch_audit = load_dispatch_audit()
    entry = tmp_path / "main.aisop.json"
    cache = tmp_path / "cache"
    write_program(
        entry,
        """graph TD
Start[Start] --> Work[Work]
Work --> endNode((End))
Work -.-> ErrorHandler[Error]
ErrorHandler --> endNode
""",
        ["Start", "Work", "ErrorHandler"],
    )
    write_index(cache, ["Start", "Work"])

    counts, violations = dispatch_audit.verify_nodes_in_path_completeness(
        str(cache),
        str(entry),
    )

    assert violations == []
    assert counts["completeness_violations"] == 0
    assert counts["entry_path_omissions"] == 0
    assert counts["conditional_edge_nodes_exempt"] == 1
    assert counts["conditional_edge_exempt_nodes"] == ["ErrorHandler"]


def test_labeled_dotted_error_edge_is_also_conditional(tmp_path):
    dispatch_audit = load_dispatch_audit()
    entry = tmp_path / "main.aisop.json"
    cache = tmp_path / "cache"
    write_program(
        entry,
        """graph TD
Start[Start] --> Work[Work]
Work --> endNode((End))
Work -. failure .-> ErrorHandler[Error]
ErrorHandler --> endNode
""",
        ["Start", "Work", "ErrorHandler"],
    )
    write_index(cache, ["Start", "Work"])

    counts, violations = dispatch_audit.verify_nodes_in_path_completeness(
        str(cache),
        str(entry),
    )

    assert violations == []
    assert counts["conditional_edge_exempt_nodes"] == ["ErrorHandler"]


def test_solid_inbound_prevents_conditional_exemption(tmp_path):
    dispatch_audit = load_dispatch_audit()
    entry = tmp_path / "main.aisop.json"
    cache = tmp_path / "cache"
    write_program(
        entry,
        """graph TD
Start[Start] --> Handler[Handler]
Work[Work] -.-> Handler
Handler --> endNode((End))
""",
        ["Start", "Work", "Handler"],
    )
    write_index(cache, ["Start"])

    counts, violations = dispatch_audit.verify_nodes_in_path_completeness(
        str(cache),
        str(entry),
    )

    assert counts["conditional_edge_nodes_exempt"] == 0
    assert counts["entry_path_omissions"] >= 1
    assert any(item["node"] == "Handler" for item in violations)


def test_cli_escalates_unconditional_entry_omission_to_critical(tmp_path):
    entry = tmp_path / "main.aisop.json"
    cache = tmp_path / "cache"
    write_program(
        entry,
        """graph TD
Start[Start] --> Work[Work]
Work --> endNode((End))
""",
        ["Start", "Work"],
    )
    write_index(cache, ["Work"])

    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(DISPATCH_AUDIT),
            f"--cache_dir={cache}",
            "--completeness-check",
            f"--entry_path={entry}",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    result = json.loads(completed.stdout)

    assert completed.returncode == 2
    assert result["severity"] == "CRITICAL"
    assert result["entry_path_omissions"] == 1
    assert result["audit_version"] == "6.20.1"  # bumped with the sub node audit face


def test_reconverged_unselected_branch_and_plain_error_edges_are_exempt(tmp_path):
    dispatch_audit = load_dispatch_audit()
    entry = tmp_path / "main.aisop.json"
    cache = tmp_path / "cache"
    write_program(
        entry,
        """graph TD
Start[Start] --> NLU{Intent}
NLU -->|divine| CastHexagram[Cast]
NLU -->|interpret| InterpretHexagram[Interpret]
NLU -->|change| AnalyzeChange[Change]
CastHexagram --> InterpretHexagram
InterpretHexagram --> GiveAdvice[Advice]
AnalyzeChange --> GiveAdvice
GiveAdvice --> SaveRecord[Save]
SaveRecord --> endNode((End))
Start --> ErrorHandler[Error]
NLU --> ErrorHandler
CastHexagram --> ErrorHandler
InterpretHexagram --> ErrorHandler
AnalyzeChange --> ErrorHandler
GiveAdvice --> ErrorHandler
SaveRecord --> ErrorHandler
ErrorHandler --> endNode
""",
        [
            "Start",
            "NLU",
            "CastHexagram",
            "InterpretHexagram",
            "AnalyzeChange",
            "GiveAdvice",
            "SaveRecord",
            "ErrorHandler",
        ],
        function_overrides={
            "AnalyzeChange": {
                "step1": "Required: user_input, intent. Analyze change."
            }
        },
    )
    write_index(
        cache,
        ["Start", "NLU", "CastHexagram", "InterpretHexagram", "GiveAdvice", "SaveRecord"],
    )

    counts, violations = dispatch_audit.verify_nodes_in_path_completeness(
        str(cache),
        str(entry),
    )

    assert violations == []
    assert counts["completeness_violations"] == 0
    assert counts["branches_exempt"] >= 1
    assert counts["conditional_edge_exempt_nodes"] == ["ErrorHandler"]


def test_required_user_input_text_is_not_a_sovereignty_gate(tmp_path):
    dispatch_audit = load_dispatch_audit()
    entry = tmp_path / "main.aisop.json"
    cache = tmp_path / "cache"
    write_program(
        entry,
        """graph TD
Start[Start] --> AnalyzeChange[Change]
AnalyzeChange --> endNode((End))
""",
        ["Start", "AnalyzeChange"],
        function_overrides={
            "AnalyzeChange": {
                "step1": "Required: user_input, intent. Analyze change."
            }
        },
    )
    write_index(cache, ["Start"])

    counts, violations = dispatch_audit.verify_nodes_in_path_completeness(
        str(cache),
        str(entry),
    )

    assert counts["gate_omissions"] == 0
    assert len(violations) == 1
    assert violations[0]["node"] == "AnalyzeChange"
    assert violations[0]["severity"] == "WARN"
    assert violations[0]["is_gate_node"] is False
