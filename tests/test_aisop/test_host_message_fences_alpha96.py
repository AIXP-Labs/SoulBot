"""alpha.96 (04 series doc 228; production cache 13 of doc 227): the pre-gate preface (163 characters) and the post-gate text (2,555
characters) of one CastHexagram visit shared their first line; the alpha.95 first-line rule replaced the preface and its second paragraph
never reached the final answer. A re-stream keeps a comparable size: only then may the first-line rule or the similarity rule call the new
fence the same item. Texts far apart in size are two items and are joined."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from soulbot.engine_hooks import _ENGINE_DIRS, _same_item, write_host_text

NOW = "2026-09-24T07:50:30.666Z"
NOW_EPOCH = datetime.fromisoformat(NOW.replace("Z", "+00:00")).timestamp()
FIRST = "您此前曾就「执行引擎本月推送发布」相关问题起过卦（雷天大壮，2026-09-22）。如愿在该脉络下继续，我会为您重新起卦；这是连续性提示，不替代本次起卦、不预判结果。[AI生成内容]"
PREFACE = FIRST + "\n\n这个主题你此前也起过卦。「初筮告，再三渎」说的不只是一次会话之内——同一件事反复问，多半不是卦在变，是心还没定。不妨先让已有的卦象沉淀一下。\n"
BODY = FIRST + "\n\n## 24 小时内六卦总览（本轮未起新卦）\n\n依您所择，本轮不动用随机源、不掷币、不写盘。\n\n" + "\n".join(
    f"| {i} | 2026-09-2{i % 4} | 执行引擎本月发布 | 卦 {i} | 无 | 静卦 |" for i in range(1, 30)) + "\n\n静卦的含义在此处相当具体：卦象不预言好转或恶化。\n"


def _engine(tmp_path: Path, session: str) -> Path:
    engine = tmp_path / "soulrun_aiap"
    cache = engine / ".execution_cache" / "13"
    cache.mkdir(parents=True)
    index = {"session_id": session, "run_state": "RUNNING", "updated_at": NOW, "nodes": {"CastHexagram": {"visit": 1, "ready_at": NOW}}}
    (cache / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    return engine


def test_a_long_post_gate_text_sharing_the_first_line_is_appended_not_replacing(tmp_path: Path):
    engine = _engine(tmp_path, "sess-96a")
    _ENGINE_DIRS["fence_agent_96a"] = engine
    path = write_host_text("fence_agent_96a", "sess-96a", "message", "CastHexagram", PREFACE)
    assert len(PREFACE.strip()) < 200 < 600 < len(BODY.strip())
    write_host_text("fence_agent_96a", "sess-96a", "message", "CastHexagram", BODY)
    text = path.read_text(encoding="utf-8")
    assert text == PREFACE.strip("\n") + "\n\n" + BODY.strip("\n") + "\n"
    assert "「初筮告，再三渎」" in text and text.count("六卦总览") == 1
    fences = json.loads(path.with_name(path.name + ".fences.json").read_text(encoding="utf-8"))
    assert [len(f) for f in fences] == [len(PREFACE.strip("\n")), len(BODY.strip("\n"))]


def test_a_restream_of_comparable_size_with_the_same_first_line_still_replaces(tmp_path: Path):
    engine = _engine(tmp_path, "sess-96b")
    _ENGINE_DIRS["fence_agent_96b"] = engine
    path = write_host_text("fence_agent_96b", "sess-96b", "message", "CastHexagram", "# 给您的建议\n\n第一版。\n")
    write_host_text("fence_agent_96b", "sess-96b", "message", "CastHexagram", "⚠️ 声明。\n")
    write_host_text("fence_agent_96b", "sess-96b", "message", "CastHexagram", "# 给您的建议\n\n第二版，更完整。\n")
    assert path.read_text(encoding="utf-8") == "# 给您的建议\n\n第二版，更完整。\n\n⚠️ 声明。\n"


def test_same_item_rules_with_the_length_guard():
    assert not _same_item(PREFACE, BODY)                                          # the same first line, 15x the size: two items
    assert _same_item("**标题**\n正文一。", "标题\n正文二。")                      # the same first line without marks, comparable size
    assert _same_item("a b c d e f g h i j k l m n o p", "a b c d e f g h i j k l m n o q")   # near-identical body
    assert not _same_item("⚠️ 声明。", "# 给您的建议\n\n宜静不宜动。")                 # a different item
    assert not _same_item("短。", "这是一段完全不同而且长得多的文字，和前一段没有关系。")
