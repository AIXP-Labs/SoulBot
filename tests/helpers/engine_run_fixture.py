"""Build recovery-test indexes using the Engine, not a hand-written legacy schema."""
import json
from pathlib import Path


_PROGRAM = [
    {"role": "system", "content": {
        "protocol": "AIAP V1.0.0", "axiom_0": "Human_Sovereignty_and_Wellbeing",
        "id": "fixture.main", "name": "Recovery Fixture", "version": "1.0.0",
        "flow_format": "mermaid", "loading_mode": "normal", "trust_level": 3,
        "description": "A deterministic local fixture without tools.",
    }},
    {"role": "user", "content": {
        "instruction": "ASSERT RUN aisop.main", "user_input": "{user_input}",
        "aisop": {"main": "graph TD\n    Start[Fixture] --> endNode((End))"},
        "functions": {"Start": {"step1": "Return the fixed synthetic result."}},
    }},
]


def write_recovery_index(cache: Path, *, session, started_at, updated_at=None, state="RUNNING",
                         trace_id=None):
    from lib import engine_core as engine

    entry = cache.parent.parent / "fixture_program" / "main.aisop.json"
    if not entry.exists():
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(json.dumps(_PROGRAM), encoding="utf-8")
    engine.init_run(cache, entry_path=str(entry), session_id=session, trace_id=trace_id,
                    user_message="请生成合成测试回执。")
    store = engine.RunStore(cache)
    frame = engine.serve(cache)
    reply = frame["payload_skeleton"]
    reply.update(output=entry.parent.name,
                 route={"package": entry.parent.name, "rationale": "One synthetic program."},
                 user_summary="Selected the fixture.", explain="No other program is available.")
    outcome = engine.commit(cache, "Router.match", json.dumps(reply))
    assert outcome["status"] == "COMMITTED", outcome
    frame = engine.serve(cache)
    reply = frame["payload_skeleton"]
    reply.update(output="Start", outer_nodes_in_path=["Start"],
                 user_summary="Run one fixture step.", explain="Single declared node.")
    outcome = engine.commit(cache, "Router.cache-setup", json.dumps(reply))
    assert outcome["status"] == "COMMITTED", outcome
    assert engine.serve(cache)["node"]["name"] == "Start"
    index = store.read_index()
    index["started_at"] = started_at
    if updated_at is not None:
        index["updated_at"] = updated_at
        index.setdefault("host", {})["last_turn_at"] = updated_at
    if state != "RUNNING":
        # The directory scan tests only need a terminal index. Do not claim a
        # terminal publication or forge a final-answer receipt for this row.
        assert state in {"COMPLETED", "ABANDONED"}
        index["run_state"] = state
    store.write_index(index)
    return store.read_index()
