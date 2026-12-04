"""The template, installed example and generated Agent share one SoulRun entry.

Private pilot workspaces are not required repository or distribution material.
"""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory

from soulbot.templates import scaffold_agent


def assert_backend_entry_copies(root: Path):
    basic=root/'src/soulbot/templates/basic/agent.py'
    production=root/'examples/simple/Soul_Agent/agent.py'
    with TemporaryDirectory(prefix='soulbot-entry-contract-') as directory:
        fresh=scaffold_agent('EntryContract','basic',Path(directory))
        assert (fresh/'agent.py').read_bytes()==basic.read_bytes()
        assert (fresh/'prompt.aisp.aisop.json').read_bytes()==(basic.parent/'prompt.aisp.aisop.json').read_bytes()
    assert production.read_bytes()==basic.read_bytes()
    assert (production.parent/'prompt.aisp.aisop.json').read_bytes()==(basic.parent/'prompt.aisp.aisop.json').read_bytes()
    parsed=ast.parse(production.read_text(encoding='utf-8'))
    agent_call=next(n.value for n in parsed.body if isinstance(n,ast.Assign)
                    and any(isinstance(t,ast.Name) and t.id=='root_agent' for t in n.targets))
    options = {keyword.arg: keyword.value for keyword in agent_call.keywords}
    assert ast.literal_eval(options["engine_backend"]) == "soulrun"
    assert ast.literal_eval(options["prompt_format"]) == "aisp_host"
    history_policy = ast.parse(
        '"default" if _resolve_model().startswith(("claude-acp/", "codex-acp/")) else "current_turn"',
        mode="eval",
    ).body
    assert ast.dump(options["include_contents"]) == ast.dump(history_policy)
    assert any(isinstance(n,ast.ImportFrom) and n.module=='soulrun'
               and any(name.name=='run' and name.asname=='_soulrun' for name in n.names) for n in parsed.body)
