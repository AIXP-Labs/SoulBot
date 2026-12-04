"""alpha.27 R1 (04 series doc 53): the host expands `⟦engine:<cache>/<file>⟧` reference lines from the engine's public files."""
from pathlib import Path

from soulbot.agents import LlmAgent
from soulbot.engine_hooks import ENGINE_REF_RE, attach_engine_hooks, engine_dir_for, expand_engine_refs

BLOCK = "\n·····\n\n━━━━━━━━━━ [3/9] Start ━━━━━━━━━━\n**Node State: [3/9] Start (inline) ✓ COMMITTED**\n\n·····\n"
MENU = "\n·····\n\n🤖 ▣ GATE — 需要你的决定 / your decision is required\n· question_id: q001-abcd · node: Router.match · source: router_candidates\n\n·····\n⚠️AI生成内容 ⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev\n"


def _engine(tmp_path: Path) -> Path:
    engine = tmp_path / "soulrun_aiap"
    pub = engine / ".execution_cache" / "21" / "_public"
    pub.mkdir(parents=True)
    (pub / "node.03.Start.v1.txt").write_text(BLOCK, encoding="utf-8")
    (pub / "menu.q001-abcd.txt").write_text(MENU, encoding="utf-8")
    (engine / ".execution_cache" / "21" / "_index.json").write_text("{}", encoding="utf-8")
    return engine


def test_reference_lines_expand_to_the_public_block_text(tmp_path: Path):
    engine = _engine(tmp_path)
    text = "已读取。\n\n⟦engine:21/node.03.Start.v1.txt⟧\n\n继续。\n⟦engine:21/menu.q001-abcd.txt⟧\n"
    out = expand_engine_refs(text, engine)
    assert "⟦engine:" not in out
    assert out.startswith("已读取。\n\n\n·····\n\n━━━━━━━━━━ [3/9] Start")
    assert "继续。\n\n·····\n\n🤖 ▣ GATE" in out
    assert out.rstrip("\n").endswith("⚓Align Axiom 0: Human Sovereignty and Wellbeing · HSAW.dev")
    assert expand_engine_refs("plain", engine) == "plain"
    # glued references (production cache/24) and a reference inside a sentence expand too
    glued = expand_engine_refs("⟦engine:21/node.03.Start.v1.txt⟧⟦engine:21/menu.q001-abcd.txt⟧", engine)
    assert "⟦engine:" not in glued and glued.count("·····") == 4 and "🤖 ▣ GATE" in glued
    inline = expand_engine_refs("see ⟦engine:21/node.03.Start.v1.txt⟧ here", engine)
    annotated = expand_engine_refs("⟦engine:21/node.03.Start.v1.txt （node info） ⟧\n", engine)   # cache/28: annotation inside the brackets
    assert "⟦engine:" not in annotated and "━━━━━━━━━━ [3/9] Start" in annotated
    inner = expand_engine_refs("⟦engine:21/node.03.Start （node info）.v1.txt⟧\n", engine)   # cache/29: the note inside the name
    assert "⟦engine:" not in inner and "━━━━━━━━━━ [3/9] Start" in inner
    assert expand_engine_refs("⟦engine:21/(note only)⟧\n", engine) == "⟦engine:21/(note only)⟧\n"
    assert inline.startswith("see \n·····") and inline.endswith("·····\n here")


def test_unknown_unsafe_or_private_references_stay_as_written(tmp_path: Path):
    engine = _engine(tmp_path)
    for line in ("⟦engine:21/node.09.Missing.v1.txt⟧", "⟦engine:99/node.03.Start.v1.txt⟧", "⟦engine:21/_index.json⟧",
                 "⟦engine:21/..\\_index.txt⟧", "⟦engine:21/notes.txt⟧"):
        assert expand_engine_refs(line + "\n", engine) == line + "\n", line
    assert expand_engine_refs("⟦engine:21/../secret.txt⟧\n", engine) == "⟦engine:21/../secret.txt⟧\n"   # the path check happens at expansion
    assert expand_engine_refs("⟦engine:21/node.03.Start.v1.txt⟧\n", None) == "⟦engine:21/node.03.Start.v1.txt⟧\n"


def test_plan_content_addressed_snapshot_preserves_both_historical_refs(tmp_path: Path):
    import hashlib

    engine = _engine(tmp_path)
    public = engine / ".execution_cache" / "21" / "_public"
    original = "\nPLAN Start resume=fresh\n"
    resumed = "\nPLAN Start resume=same_occurrence\n"
    first_name = "plan.03.Start.v1.txt"
    second_name = f"plan.03.Start.v1.{hashlib.sha256(resumed.encode()).hexdigest()}.txt"
    (public / first_name).write_bytes(original.encode())
    (public / second_name).write_bytes(resumed.encode())
    refs = f"⟦engine:21/{first_name}⟧\n\n⟦engine:21/{second_name}⟧"
    assert len(ENGINE_REF_RE.findall(refs)) == 2
    assert expand_engine_refs(refs, engine) == original + "\n\n" + resumed
    assert expand_engine_refs(f"⟦engine:21/{first_name}⟧", engine) == original


def test_attach_engine_hooks_registers_the_engine_dir_for_the_agent(tmp_path: Path):
    # the live agent directory: attaching the hooks imports the engine's python_tools, so a stub directory is not enough
    agent_dir = Path(__file__).resolve().parents[2] / "examples" / "simple" / "Soul_Agent"
    agent = LlmAgent(name="demo_agent_ref", model="test")
    attach_engine_hooks(agent, agent_dir)
    assert engine_dir_for("demo_agent_ref") == (agent_dir / "soulrun_aiap").resolve()
    assert engine_dir_for("nobody") is None
    # an agent without an engine directory is left alone
    bare = LlmAgent(name="demo_agent_bare", model="test")
    attach_engine_hooks(bare, tmp_path / "elsewhere")
    assert engine_dir_for("demo_agent_bare") is None
