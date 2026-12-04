"""The heartbeat channel does not go through the Execute Engine (user decision 2026-09-28, 04 series doc 277).

Production cache/69 (alpha.111): the 00:00 heartbeat prepared an engine run, was told by the system prompt to read the engine entry,
committed its five nodes through next_node / node_commit (each first refused REPORT_NOT_RECEIVED - the heartbeat channel streams no
Report fences) and stopped at SkipOutput, leaving a RUNNING run. The heartbeat turn now prepares no engine run, carries no engine
instruction and executes the Host heartbeat program directly; every other channel is unchanged."""
import json
from pathlib import Path

from tests import thin_entry

ROOT = Path(__file__).resolve().parents[2]
ENGINE_WORDS = ("[EXECUTE ENGINE ENTRY]", "physically read the Execute Engine entry", "FIRST_TOOL_ACTION=complete_physical_read")


def _load_agent():
    return thin_entry.load("heartbeat_agent_template")   # docs/05SoulRun 80 C2: the template is the SoulRun entry


def _context(context):
    return thin_entry.context("inv-hb", context, text="heartbeat wakeup", model="codex-acp/gpt-5.6-sol", session_id="heartbeat_Soul_Agent")


def _recording(agent):
    return thin_entry.recording(agent)


HEARTBEAT = {"origin_channel": "heartbeat", "channel": "heartbeat", "type": "scheduled", "user_id": "u1"}


def test_heartbeat_prepares_no_engine_run_and_carries_no_engine_instruction():
    agent = _load_agent()
    calls = _recording(agent)
    prompt = agent._router_instruction(_context(HEARTBEAT))
    assert calls == []
    doc=json.loads(prompt)
    assert doc[1]['content']['x_soulbot']['heartbeat']['program']
    assert doc[0]['content']['params']['host_mode']=='heartbeat'
    assert not any(word in prompt for word in ENGINE_WORDS)
    assert "[EXECUTION CONTEXT]" not in prompt
    assert "HEARTBEAT" in prompt and "Execute Engine" in prompt   # the heartbeat instruction names what it must not do


def test_heartbeat_without_its_program_still_does_not_enter_the_engine():
    agent = _load_agent()
    calls = _recording(agent)
    agent.read_heartbeat_program = lambda directory: None
    prompt = agent._router_instruction(_context(HEARTBEAT))
    assert calls == []
    assert not any(word in prompt for word in ENGINE_WORDS)
    assert 'heartbeat.aisp.aisop.json' in prompt
    assert 'selected heartbeat program is missing, unreadable, or invalid' in prompt
    doc=json.loads(prompt)
    assert doc[0]['content']['params']['host_mode']=='heartbeat_missing'
    assert 'heartbeat' not in doc[1]['content']['x_soulbot']
    assert "[LOADED AISOP: heartbeat.aisop.json]\n```json" not in prompt   # the instruction names the block; the program itself is absent


def test_web_and_telegram_turns_go_through_soulrun():
    agent = _load_agent()
    calls = _recording(agent)
    for context in ({"channel": "web", "user_id": "u1"}, {"channel": "telegram", "origin_channel": "telegram", "user_id": "u1"}):
        prompt = agent._router_instruction(_context(context))
        doc=json.loads(prompt)
        assert doc[1]['content']['x_soulbot']['soulrun']=={'opening':thin_entry.SYSTEM_PROMPT,'blocks':list(thin_entry.BLOCKS)}
        assert "[LOADED AISOP: heartbeat.aisop.json]" not in prompt
    assert [c["channel"] for c in calls] == ["web", "telegram"]
