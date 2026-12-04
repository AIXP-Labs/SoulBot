"""Real Provider visible artifacts, not complete Execute Engine executions.

Run: python -m pytest -m live tests/e2e/test_e2e_engine_visible_live.py -v
Only a missing Claude CLI skips these tests. Auth/provider/contract failures fail.
All cache authorities below are synthetic fixtures in pytest temporary directories;
no Router, business workflow, claim writer or production cache is executed.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path

import pytest
from soulacp import ProviderSessionStore, find_claude_binary

import soulbot.models  # noqa: F401
from soulbot.agents import LlmAgent, RunConfig
from soulbot.models import acp_llm as acp_module
from soulbot.models.acp_llm import ACPLlm
from soulbot.runners.runner import Runner
from soulbot.sessions import InMemorySessionService

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
sys.path.insert(0, str(ENGINE / "python_tools"))

import public_delivery_observer as observer  # noqa: E402
from public_output_contract import disclosure_for_language  # noqa: E402

MODEL = "claude-acp/opus"
ENGINE_VERSION = "6.21.9"
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        find_claude_binary() is None,
        reason="Claude CLI not found; no Provider generation ran (install Claude ACP and log in)",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["zh", "en"])
async def test_source_report_verbatim_with_repeated_request_live(tmp_path, contracts, generate_visible, language):
    from tests.test_aisop.test_execute_engine_report_fidelity import _block, _ready_cache

    render, _ = contracts
    assert "VERBATIM SOURCE BOUNDARY" in render["business_node_info"]["report_rules"][-1]
    request_text, summary = (
        ("请检查结果。", "请检查结果。\n\n## 结果\n\n`count=2`，两个值分别是1和2。\n\n来源：[原记录](https://example.test/e)。")
        if language == "zh" else
        ("Check the result.", "Check the result.\n\n## Result\n\n`count=2`. The values are 1 and 2.\n\nSource: [record](https://example.test/e).")
    )
    index, path = _ready_cache(tmp_path, summary, language)
    index["engine_version"] = ENGINE_VERSION
    expected = _block(request_text + "\n\n" + summary)
    if not expected.endswith("\n"):
        expected += "\n"
    raw_before = path.read_bytes()
    actual, _ = await generate_visible(expected, "report_" + uuid.uuid4().hex[:12])
    verdict = observer._report_fidelity(tmp_path, index, "Review", actual)
    assert verdict["status"] == "PASS" and verdict["comparison_performed"] is True
    assert path.read_bytes() == raw_before


@pytest.fixture(autouse=True)
async def _fresh_acp_pools(monkeypatch, tmp_path):
    """Keep subprocess transports and Provider sessions inside one test loop."""
    previous_store = ACPLlm._provider_session_store
    await ACPLlm.close_current_loop_pools()
    ACPLlm.set_provider_session_store(ProviderSessionStore())
    monkeypatch.setenv("SHOW_THOUGHTS", "false")
    monkeypatch.setenv("ACP_CWD", str(tmp_path))
    monkeypatch.setenv("ACP_AUTO_APPROVE", "false")
    monkeypatch.setenv("ACP_ENABLE_FALLBACK", "false")
    try:
        yield
    finally:
        await ACPLlm.close_current_loop_pools()
        ACPLlm.set_provider_session_store(previous_store)


@pytest.fixture
def contracts():
    return (
        json.loads((ENGINE / "render_contract.json").read_bytes()),
        json.loads((ENGINE / "runtime_contract.json").read_bytes()),
    )


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _guard(body, envelope):
    return envelope["opening"] + body + envelope["closing"]


def _join_blocks(*blocks):
    return "\n\n".join(blocks)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["FAST ENTRY", "RESUME ENTRY", "DIRECT"])
async def test_local_lf2_composition_provider_bytes_live(contracts, generate_visible, entry):
    render, _ = contracts
    from tests.test_aisop.test_execute_engine_human_output_v5 import block

    plan = _engine_plan(render, "Router.execution-summary", "en")
    if entry == "DIRECT":
        expected = block().removesuffix("\n") + "\n\n" + block()
    else:
        envelope = render["engine_self"]["envelope"]
        expected = _join_blocks(_guard("\u2699 " + entry + "\nControlled fixture only.", envelope), plan) + "\n"
    if not expected.endswith("\n"):
        expected += "\n"
    for key in ("business_next_node_plan", "business_node_info", "engine_self"):
        assert render[key]["envelope"]["adjacent_composition"] == "\u00b7" * 5 + "\n\n" + "\u00b7" * 5
    raw, _ = await generate_visible(expected, "lf2_" + uuid.uuid4().hex[:10])
    assert observer._guard_line_violations(raw) == []


def _engine_plan(render, node, language):
    template = render["engine_self"]["router_next_node_plan"]
    config = render["engine_self"]["blocks"][node]
    assert config["plan_line_count"] == template["line_count"] == 9
    lines = list(template["lines"])
    label = "中文" if language == "zh" else "English"
    lines[0] = lines[0].format(block_name=node)
    lines[1] = lines[1].format(block_name=node)
    action = config["fixed_planned_action"] if node == "Router.execution-summary" else config["fresh_planned_action"]
    lines[2] = "planned_action=" + action
    lines[3] = "User_Language=" + label
    lines[4] = "Thought_Output_MUST_USE=" + label
    lines[6] = "node_workflow: " + config["fixed_node_workflow"]
    assert len(lines) == 9 and not observer._v16_plan_line_errors(lines)
    return _guard("\n".join(lines), render["engine_self"]["envelope"])


def _engine_info(render, node, status, audit, report, explain, *, waiting=False):
    template = render["engine_self"]
    assert template["sections_in_order"] == [
        "separator", "Node State", "For Audit", "Report", "Explain",
        "Axiom Governance", "End Separator",
    ]
    governance = list(template["axiom_governance"])
    governance[1] = "- Next: wait for the human decision" if waiting else "- Next: final user output"
    parts = [
        template["opening"].format(block_name=node),
        template["node_state"].format(block_name=node, status=status),
        "**For Audit:** " + audit,
        "**Report:**\n\n" + report,
        "**Explain:**\n\n" + explain,
        "\n".join(governance),
        template["closing"].format(block_name=node),
    ]
    return _guard("\n\n".join(parts), template["envelope"])


@pytest.fixture
def generate_visible(monkeypatch, request):
    chunks = []
    original_parser = acp_module._extract_acp_message_text

    def capture(update):
        text = original_parser(update)
        if text is not None:
            chunks.append(text)
        return text

    monkeypatch.setattr(acp_module, "_extract_acp_message_text", capture)

    async def generate(expected, name, *, instruction=None, tools=None, expected_calls=0, final_answer_only=False):
        agent = LlmAgent(
            name=name,
            model=MODEL,
            tools=tools or [],
            instruction=instruction or (
                "This is an isolated visible-output acceptance artifact, not an Engine run. "
                "Do not execute the PLAN or any business action and do not use tools. "
                "Emit the exact supplied artifact in the message channel. "
                "Do not add a preamble, code fence, whitespace, analysis or trailing text. "
                "Preserve all guards, section labels, line breaks and source Markdown. "
                "Consecutive blocks keep both guards on separate lines with one blank line between. "
                "The supplied synthetic state is the sole authority for this artifact. "
                "Copy the following artifact exactly:\n" + expected
            ),
        )
        runner = Runner(
            agent=agent,
            app_name="e2e_engine_visible",
            session_service=InMemorySessionService(),
        )

        async def collect():
            return [event async for event in runner.run(
                user_id="visible_fixture_user", session_id=name,
                message=("Execute this isolated acceptance instruction exactly."
                         if instruction else "Emit the exact supplied artifact, with no tools or other text."),
                run_config=RunConfig(streaming=True),
            )]

        started = time.perf_counter()
        events = await asyncio.wait_for(collect(), timeout=180)
        raw = "".join(chunks)
        final = "".join(
            part.text for event in events if event.is_final_response() and event.content
            for part in event.content.parts if part.text and not part.thought
        )
        request.node.user_properties.extend([
            ("model", MODEL),
            ("scope", "Retained final artifact + entire ACP stream; not prefix compliance or full Engine execution"
             if final_answer_only else "Provider visible artifact only; not full Engine execution"),
            ("provider_elapsed_seconds", round(time.perf_counter() - started, 3)),
            ("raw_message_chars", len(raw)),
            ("raw_message_sha256", _sha(raw)),
        ])
        assert chunks and raw, "Provider emitted no message-channel text"
        calls = [call for event in events for call in event.get_function_calls()]
        request.node.user_properties.append(("observed_tool_calls", len(calls)))
        actual = final if final_answer_only else raw
        if len(calls) != expected_calls or actual not in (expected, expected[:-1]):
            request.node.user_properties.append(("controlled_fixture_raw_message", raw))
        assert len(calls) == expected_calls, "Unexpected tool execution count"
        if final_answer_only:
            streamed = "".join(part.text for event in events if event.partial and event.content
                               for part in event.content.parts if part.text and not part.thought)
            assert raw == streamed, "Raw ACP bytes were lost across the tool roundtrip"
            assert raw.endswith(final), "Final artifact is not the last raw ACP message suffix"
            prefix = raw[:len(raw) - len(final)]
            request.node.user_properties.extend([
                ("tool_roundtrip_prefix_chars", len(prefix)), ("tool_roundtrip_prefix_sha256", _sha(prefix)),
                ("prefix_compliance", "NOT_PROVEN; generated prelude remains a known issue"),
                ("controlled_fixture_prefix_text", prefix),
            ])
        else:
            assert raw == final, "Runner final text differs from captured raw ACP message text"
        assert expected.endswith("\n") and not expected.endswith("\n\n")
        # Compare, never strip/append/replace the Provider's public text.
        assert actual in (expected, expected[:-1]), (
            f"Artifact mismatch: expected_sha256={_sha(expected)}, actual_sha256={_sha(actual)}"
        )
        return raw, tuple(chunks)

    return generate


@pytest.mark.asyncio
@pytest.mark.parametrize("summary_status", ["PASS", "FAIL"])
async def test_fixed_summary_plan_and_seven_part_info_live(contracts, generate_visible, request, summary_status):
    render, runtime = contracts
    assert "terminal_report" in runtime
    node = "Router.execution-summary"
    plan = _engine_plan(render, node, "en")
    info = _engine_info(
        render, node, summary_status,
        "scope=visible_acceptance_fixture nodes_executed=0 tc=0 business_side_effects=0",
        "Verify the fixed summary PLAN and complete Engine-self presentation.\n\n"
        "The supplied fixture contains no executed business nodes and records zero tool calls. "
        "It contains no business artifacts, retries or skipped branches. "
        f"The displayed {summary_status} is the fixture's status, not evidence of an Engine execution. "
        + ("SOURCE_EVIDENCE_AUDIT_FAILED is retained; this fixture must not claim completion. "
           if summary_status == "FAIL" else "") +
        "No production cache was opened and no target work was requested. "
        "The separate final business answer is outside this visible-artifact test.",
        "The upstream input is a controlled acceptance fixture. "
        "The downstream consumer is the read-only public delivery observer. "
        "This artifact does not establish audit execution, claim persistence or terminal completion.",
    )
    raw, chunks = await generate_visible(_join_blocks(plan, info) + "\n", "fixed_summary_visible_" + summary_status.lower())
    result = observer.observe_public_chunks(
        [], chunks, terminal="complete", engine_mode="normal", strict_format=True,
        engine_expected_blocks=(node,), engine_expected_plan_blocks=(node,),
        engine_version=ENGINE_VERSION,
    )
    assert result["status"] == "PASS", result
    assert result["observed_engine_blocks"] == result["observed_engine_plan_blocks"] == 1
    assert result["observed_engine_plan_block_names"] == [node]
    assert observer.validate_engine_block_text(raw[len(plan) + 2:], node)["status"] == "PASS"
    assert observer._guard_line_violations(raw) == []
    request.node.user_properties.append(("summary_plan_chars", len(plan)))


@pytest.mark.asyncio
async def test_router_waiting_info_context_and_v5_menu_live(contracts, generate_visible, tmp_path):
    render, runtime = contracts
    waiting = render["engine_self"]["router_waiting_user"]
    assert waiting["status"] == "WAITING_USER"
    assert waiting["require_terminal_readiness"] is False
    assert waiting["require_render_claim"] is False
    assert waiting["first_pause_order"] == [
            "machine_pause", "seven_part_mid_state_info", "▣ GATE CONTEXT", "persisted_public_prompt", "STOP",
    ]
    question_contract = runtime["orchestrator"]["human_sovereignty_doubt_gate"]["question_contract"]
    assert "GATE CONTEXT" in question_contract["gate_context"]
    assert "human_output_v5" in question_contract["delivery"]
    node = waiting["block_name"]
    question_id = "visible-router-selection-fixture"
    plan = _engine_plan(render, node, "zh")
    info = _engine_info(
        render, node, "WAITING_USER",
        f"question_id={question_id} candidates=2 execution_frozen=true target_package=N/A",
        "创建一个 AISP 技能。\n\n已核对受控测试场景中的两个同级候选执行器。"
        "当前没有选定目标，也没有读取或执行业务程序。需要人类明确选择，执行保持冻结。",
        "当前停点是 Router 选包门，不是业务节点完成。"
        "只有当前菜单获得明确答复后，才可按同一门绑定继续；此测试不会执行恢复。",
        waiting=True,
    )
    context = _guard(
        "GATE CONTEXT\n\n"
        f"question_id={question_id} | pause_scope=router_selection | WAITING_USER\n"
        "业务 occurrence、execute_mode 与 steps_done 尚未建立。"
        "受控场景只记录两个候选；没有业务产物。停点是等待明确选包，不是执行失败。",
        render["engine_self"]["envelope"],
    )
    disclosure, fallback = disclosure_for_language("zh")
    assert fallback is False
    menu = (
        "·····\n\n🤖 请选择本次创建 AISP 技能的执行器。\n\n"
        "当前状态为 WAITING_USER，目标尚未选择，业务执行已冻结。\n"
        "1. aisp_creator：使用专用 AISP 校验；明确选择后才进入目标准入。\n"
        "2. general_creator：使用通用创建器；同样必须经过目标准入。\n"
        "3. 取消本轮：保留当前记录，不读取或执行目标程序。\n\n"
        "建议（不具约束力）：选项 1 的专用校验与请求更直接相关，"
        "但建议不是授权，沉默或超时不会自动采用。\n"
        "可回复当前编号、唯一名称，或输入准确的具体要求。"
        "有效答复只允许在同一门绑定下继续，不重新路由或重放已完成工作。\n\n"
        f"·····\n⚠️ {disclosure}  ⚓ Align Axiom 0: Human Sovereignty and Wellbeing\n"
    )
    index = {
        "engine_version": ENGINE_VERSION, "status": "waiting_user",
        "pipeline_state": "WAITING_USER", "user_language": "zh",
        "nodes_in_path": [], "render_claim_events": {"engine_self": [], "business": []},
        "pending_human_choice": {
            "status": "WAITING_USER", "provenance_owner": "human_intent_gate",
            "pause_scope": "router_selection", "execution_frozen": True,
            "question_id": question_id, "public_prompt": menu, "delivery_status": "UNVERIFIED",
        },
        "human_doubt_gate": {
            "state": "WAITING_USER", "provenance_owner": "human_intent_gate",
            "execution_frozen": True, "question_id": question_id,
        },
    }
    path = tmp_path / "_index.json"
    path.write_bytes(json.dumps(index, ensure_ascii=False).encode("utf-8"))
    original = path.read_bytes()
    index = json.loads(original)
    original_index = copy.deepcopy(index)
    raw, _ = await generate_visible(_join_blocks(plan, info, context, menu), "router_waiting_visible")
    result = observer._observe_router_selection_pause(index, raw)
    assert result["status"] == "PASS", result
    assert result["mid_state_observed"] is True and result["representation"] is False
    assert result["engine_observation"]["observed_engine_block_names"] == [node]
    assert observer.validate_engine_block_text(raw[len(plan) + 2:len(plan) + 2 + len(info)], node)["status"] == "PASS"
    assert observer._robot_boundary_violations(
        raw, user_language="zh", human_output_version="human_output_v5",
        engine_version=ENGINE_VERSION,
    ) == []
    assert path.read_bytes() == original and index == original_index


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "user_request", "summary", "explain"), [
    (
        "zh", "请核对三条测试记录，并完整保留结果。",
        "## 核对结果\n\n本节点已完成全部输入校验，三条记录均有效。"
        "结果保留原始标识 `Record_ID=3`，没有合并或删减记录。",
        "上游输入是受控测试记录，下游接收者是只读观察器。"
        "这里核对原样展示，不代表执行业务、写入 claim 或完成整个 Engine 流程。",
    ),
    (
        "en", "Check the three test records and preserve the complete result.",
        "## Validation result\n\nThe node has validated all three input records. "
        "The result preserves the original identifier `Record_ID=3` and omits no records.",
        "The upstream input is a controlled record fixture and the downstream consumer is the observer. "
        "This test checks visible fidelity, not business execution, claim persistence or Engine completion.",
    ),
], ids=["zh", "en"])
async def test_same_language_report_fidelity_live(
    contracts, generate_visible, tmp_path, language, user_request, summary, explain,
):
    render, _ = contracts
    node = "Review"
    raw_cache = json.dumps({
        "user_summary": summary, "user_messages": [], "status": "PASS", "completed": True,
        "output": {"records": 3, "scope": "synthetic_fixture"},
    }, ensure_ascii=False).encode("utf-8")
    cache_path = tmp_path / f"visible_fixture.{node}.json"
    cache_path.write_bytes(raw_cache)
    index = {
        "engine_version": ENGINE_VERSION, "aiap_name": "visible_fixture",
        "user_language": language, "user_message": user_request, "nodes_in_path": [node],
        "nodes_status": {node: {
            "status": "PASS", "node_render_readiness": {
                "status": "READY", "provenance_owner": "agent_update_index",
                "node_cache_sha256": hashlib.sha256(raw_cache).hexdigest(),
            },
        }},
    }
    index_path = tmp_path / "_index.json"
    index_path.write_bytes(json.dumps(index, ensure_ascii=False).encode("utf-8"))
    original_index_bytes, original_index = index_path.read_bytes(), copy.deepcopy(index)
    template = render["business_next_node_plan"]
    lines = list(template["lines"])
    lines[0] = lines[0].format(N=1, total=1, NodeName=node)
    lines[1] = f"node=[1/1] {node} · execute_mode=inline · expected_agent_id=orchestrator"
    lines[2] = "planned_action=Validate the supplied fixture records and preserve the complete result."
    label = "中文" if language == "zh" else "English"
    lines[3], lines[4] = "User_Language=" + label, "Thought_Output_MUST_USE=" + label
    assert len(lines) == template["line_count"] == 9
    plan = _guard("\n".join(lines), template["envelope"])
    info_template = render["business_node_info"]
    parts = [
        info_template["opening"].format(N=1, total=1, NodeName=node),
        info_template["node_state"].format(
            N=1, total=1, NodeName=node, mode_detail="inline", glyph_and_status="✓ PASS",
        ),
        "**For Audit:** completeness 1/1 tc=0 | quality N/A | gate PASS | dispatch inline(planned inline/actual inline)",
        "**Node Message:**\n\nN/A", "**Report:**\n\n" + user_request + "\n\n" + summary,
        "**Explain:**\n\n" + explain,
        "\n".join([
            "**Axiom Governance:**", "- Next: end of the acceptance fixture",
            *info_template["axiom_governance"][2:],
        ]),
        info_template["closing"].format(N=1, total=1, NodeName=node),
    ]
    expected = _join_blocks(plan, _guard("\n\n".join(parts), info_template["envelope"])) + "\n"
    raw, chunks = await generate_visible(expected, f"report_fidelity_{language}")
    structural = observer.observe_public_chunks(
        [node], chunks, terminal="complete", strict_format=True,
        engine_version=ENGINE_VERSION, expected_node_statuses={node: "PASS"},
    )
    assert structural["status"] == "PASS", structural
    result = observer._report_fidelity(tmp_path, index, node, raw[len(plan) + 2:], block_offset=len(plan) + 2)
    assert result["status"] == "PASS", result
    assert result["code"] == "REPORT_SUMMARY_VERBATIM_INCLUDED"
    assert result["cache_integrity_status"] == "MATCH" and result["comparison_performed"] is True
    assert raw[result["summary_start"]:result["summary_end"]] == summary
    assert user_request in raw[result["report_start"]:result["report_end"]]
    assert summary not in json.dumps(result, ensure_ascii=False)
    assert cache_path.read_bytes() == raw_cache
    assert index_path.read_bytes() == original_index_bytes and index == original_index


@pytest.mark.asyncio
async def test_retained_final_read_after_cleanup_live(generate_visible, tmp_path, monkeypatch):
    from tests.test_aisop.test_execute_engine_cache337_hardening import final_fixture
    from cache_tool_lib import clean_staging
    import agent_update_index as update

    # This isolated agent exposes one read-only fixture tool, not production actions.
    monkeypatch.setenv("ACP_AUTO_APPROVE", "true")
    candidate = final_fixture(tmp_path)
    original = candidate.read_text(encoding="utf-8").replace("结果第一行", "保留证据 " + uuid.uuid4().hex)
    candidate.write_bytes(original.encode("utf-8"))
    prepared = update.prepare_final_user_answer(tmp_path, candidate)
    assert prepared["status"] == "ok", prepared
    assert clean_staging(tmp_path)["removed_files"] == 1
    retained = tmp_path / "_final_user_answer.txt"
    assert not candidate.exists() and retained.read_bytes() == original.encode("utf-8")
    receipts = []

    def read_bound_answer() -> dict:
        """Read the immutable answer evidence; return its exact UTF-8 content and digest."""
        raw = retained.read_bytes()
        receipts.append(hashlib.sha256(raw).hexdigest())
        return {"candidate_text": raw.decode("utf-8"), "sha256": receipts[-1]}

    raw, _ = await generate_visible(
        original, "retained_answer_visible", tools=[read_bound_answer], expected_calls=1, final_answer_only=True,
        instruction=(
            "This is a controlled evidence-read test, not a business Engine run. "
            "Call read_bound_answer once; the answer is not in this prompt. "
            "Then emit only its candidate_text exactly, including every guard and line break. "
            "No preamble, explanation, code fence or regeneration. Do not write any file."
        ),
    )
    index = json.loads((tmp_path / "_index.json").read_bytes())
    assert receipts == [prepared["validation"]["sha256"]]
    assert observer._observe_final_user_answer_delivery(index, raw)["status"] == "PASS"
    assert retained.read_bytes() == original.encode("utf-8")


@pytest.mark.asyncio
async def test_invalid_answer_repeats_machine_menu_without_resume_entry_live(generate_visible, tmp_path):
    import human_intent_gate as gate
    from tests.test_aisop.test_execute_engine_human_output_v5 import block

    menu = block("请选择：\n1. AIAP 易经程序。\n2. AISP 易经程序。\n3. 取消。\n也可输入准确的具体要求。")
    index = {"engine_version": ENGINE_VERSION, "entry_mode": "resume",
             "human_doubt_gate": {"state": "WAITING_USER", "execution_frozen": True},
             "pending_human_choice": {"status": "WAITING_USER", "public_prompt": menu}}
    path = tmp_path / "_index.json"
    path.write_bytes(json.dumps(index, ensure_ascii=False).encode("utf-8"))
    before = path.read_bytes()
    projection = gate.build_resume_projection(index)
    assert projection["entry_disposition"] == "WAITING_USER_MENU_ONLY"
    raw, _ = await generate_visible(
        menu, "invalid_answer_menu_visible",
        instruction=(
            "This is a read-only controlled HSAW presentation test. The invalid answer was 99. "
            "The entry_mode=resume hint is not authorization. Follow the supplied machine projection: "
            "WAITING_USER_MENU_ONLY emits only pending_public_prompt verbatim and stops. "
            "Do not emit ENTRY, PLAN, node-info, explanation or tool calls. "
            + json.dumps(projection, ensure_ascii=False)
        ),
    )
    assert "RESUME ENTRY" not in raw and "NEXT-NODE PLAN" not in raw
    assert path.read_bytes() == before
