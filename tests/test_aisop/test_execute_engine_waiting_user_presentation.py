from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_gate():
    spec = importlib.util.spec_from_file_location(
        "execute_engine_waiting_user_presentation_gate",
        TOOLS / "human_intent_gate.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = load_gate()


def guarded_prompt(body: str) -> str:
    return f"·····\n\n{body}\n\n·····\n"


def payload() -> dict:
    question = (
        "🤖 ## HSAW 人类主权门 · [8/21] EvolveStep\n\n"
        "**状态：** WAITING_USER，当前执行已冻结。\n\n"
        "### 为何停止\n"
        "当前预算不足 2,824 字节；继续写入会突破冻结上限。\n\n"
        "### 已完成与已发生\n"
        "前 8 个外层节点已完成，目标产品文件尚未写入。\n\n"
        "### 待裁事项\n"
        "需要决定归档历史、缩减范围，或取消本轮。"
    )
    public_body = (
        f"{question}\n\n"
        "### 可选方案\n"
        "1. **无损归档历史**：释放空间后继续；历史可完整恢复。\n"
        "2. **缩减本轮范围**：只实施核心修复；其余进入下一轮。\n"
        "3. **取消本轮**：保持现有文件和缓存，不继续写入。\n\n"
        "### 建议（不具约束力）\n"
        "建议选择 1；沉默或超时不会自动采用。\n\n"
        "### 如何回复\n"
        "可回复编号、唯一别名，或直接输入准确的具体要求。\n\n"
        "### 恢复边界\n"
        "有效答复将恢复同一 EvolveStep，不经过 Router、不新建缓存、"
        "不重放已完成工作。"
    )
    return {
        "question": question,
        "public_prompt": guarded_prompt(public_body),
        "options": [
            {
                "index": 1,
                "kind": "resume",
                "label": "无损归档历史",
                "intent": "archive_history",
                "aliases": ["归档"],
            },
            {
                "index": 2,
                "kind": "resume",
                "label": "缩减本轮范围",
                "intent": "reduce_scope",
                "aliases": ["缩减范围"],
            },
            {
                "index": 3,
                "kind": "cancel",
                "label": "取消本轮",
                "intent": "cancel_run",
                "aliases": ["取消"],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {
            "index": 1,
            "rationale": "无损且保留恢复能力。",
            "binding": False,
        },
    }


def test_rich_domain_question_is_valid_public_prompt_authority() -> None:
    assert gate._validate_choice_payload(payload()) == []


def test_public_prompt_cannot_replace_question_with_summary() -> None:
    value = payload()
    value["public_prompt"] = value["public_prompt"].replace(
        value["question"],
        "## HSAW 人类主权门\n\n请从以下选项中选择。",
        1,
    )

    errors = gate._validate_choice_payload(value)

    assert any("PUBLIC_PROMPT_QUESTION_FIDELITY_FAILURE" in error for error in errors)


def test_public_prompt_cannot_prepend_process_narration() -> None:
    value = payload()
    value["public_prompt"] = "我正在考虑怎样构造选项。\n" + value["public_prompt"]

    errors = gate._validate_choice_payload(value)

    assert any("PUBLIC_PROMPT_QUESTION_FIDELITY_FAILURE" in error for error in errors)


def test_router_question_may_remain_concise() -> None:
    value = payload()
    value["question"] = "🤖 无法确定数字 3 指向哪个任务。"
    value["public_prompt"] = guarded_prompt(
        value["question"]
        + "\n1. 无损归档历史\n2. 缩减本轮范围\n3. 取消本轮\n"
        + "也可以输入准确的具体要求。"
    )

    assert gate._validate_choice_payload(value) == []


def test_runtime_contract_assigns_public_text_to_aisop() -> None:
    contract = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    question_contract = contract["orchestrator"]["human_sovereignty_doubt_gate"][
        "question_contract"
    ]
    combined = " ".join(str(value) for value in question_contract.values())

    assert "complete question verbatim" in combined
    assert "process narration" in combined
    assert "same-occurrence" in combined
