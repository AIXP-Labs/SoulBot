"""The agent template as SoulBot ships it (docs/05SoulRun 80 C2): a SoulRun entry, the same file as the example agent's.

Tests load it from its file and replace its one call into SoulRun (``_soulrun``) with a recorder, so what the template
decides itself - the turn's facts (human or machine turn, its origin and invocation), the heartbeat, the model and the
tools it declares - is tested without preparing an engine run. The engine's own wording, which the older template built
itself, lives in SoulRun and is tested there, case by case, against the samples recorded from that template."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "src/soulbot/templates/basic/agent.py"
BLOCKS = ("[EXECUTION CONTEXT]\ncache_dir: D:/x/.execution_cache/7", "[SOULRUN TURN BLOCK]")
SYSTEM_PROMPT = "SOULRUN OPENING INSTRUCTION"


def load(name: str = "thin_entry_template"):
    spec = importlib.util.spec_from_file_location(name, TEMPLATE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def recording(module, *, system_prompt: str | None = SYSTEM_PROMPT) -> list[dict]:
    """Replace the entry's soulrun call; every call's keyword arguments are kept, in order."""
    calls: list[dict] = []

    def soulrun(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(blocks=BLOCKS, system_prompt=system_prompt)

    module._soulrun = soulrun
    return calls


def context(invocation_id: str = "inv-7", run_context: dict | None = None, *, text: str = "继续",
            model: str = "claude-acp/claude-opus-5", session_id: str = "sess-1",
            human_turn: bool = False) -> SimpleNamespace:
    """A turn as the runner hands it to the instruction: the agent bound to its run data, the user's event."""
    events = [SimpleNamespace(author="user", invocation_id=invocation_id,
                              content=SimpleNamespace(parts=[SimpleNamespace(text=text)]))]
    return SimpleNamespace(agent=SimpleNamespace(model=model, _engine_data_root=Path("D:/x/agent/.soulrun_cache")),
                           invocation_id=invocation_id,
                           human_turn=human_turn,
                           run_config=SimpleNamespace(context={"channel": "web", "user_id": "u1"} if run_context is None else run_context),
                           session=SimpleNamespace(id=session_id, user_id="u1", events=events))
