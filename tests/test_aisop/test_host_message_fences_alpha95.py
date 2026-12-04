"""alpha.95 (04 series doc 224; isolated cache 48): the model streamed the GiveAdvice advice and its disclaimer as TWO `:::message`
fences; the host overwrote the first with the second and the advice never reached the public block. Now the fences of a visit are
remembered (<file>.fences.json) and joined into the .txt the engine reads: a new fence is appended, the same fence again is kept once,
a re-stream that repeats an existing fence's first line replaces that item; a file older than the visit's serve is replaced as before
(an earlier occurrence's text, alpha.68); without a serve time the writer overwrites as before."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from soulbot.engine_hooks import _ENGINE_DIRS, _join_message_fences, _same_item, write_host_text

NOW = "2026-09-24T00:46:26.549Z"
NOW_EPOCH = datetime.fromisoformat(NOW.replace("Z", "+00:00")).timestamp()


def _engine(tmp_path: Path, session: str, ready_at: str | None = NOW) -> Path:
    engine = tmp_path / "soulrun_aiap"
    cache = engine / ".execution_cache" / "9"
    cache.mkdir(parents=True)
    index = {"session_id": session, "run_state": "RUNNING", "updated_at": NOW}
    if ready_at:
        index["nodes"] = {"GiveAdvice": {"visit": 1, "ready_at": ready_at}, "Mod/helper.H1": {"visit": 1, "ready_at": ready_at}}
    (cache / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    return engine


def test_a_second_fence_in_the_same_visit_is_appended(tmp_path: Path):
    engine = _engine(tmp_path, "sess-a")
    _ENGINE_DIRS["fence_agent_a"] = engine
    path = write_host_text("fence_agent_a", "sess-a", "message", "GiveAdvice", "# 给您的建议\n\n宜静不宜动。\n")
    assert path and path.read_text(encoding="utf-8") == "# 给您的建议\n\n宜静不宜动。\n"
    write_host_text("fence_agent_a", "sess-a", "message", "GiveAdvice", "⚠️ 本内容仅供学习参考。[AI生成内容]\n")
    assert path.read_text(encoding="utf-8") == "# 给您的建议\n\n宜静不宜动。\n\n⚠️ 本内容仅供学习参考。[AI生成内容]\n"
    # the same fence again (a re-stream after a refusal) is kept once
    write_host_text("fence_agent_a", "sess-a", "message", "GiveAdvice", "⚠️ 本内容仅供学习参考。[AI生成内容]\n")
    assert path.read_text(encoding="utf-8") == "# 给您的建议\n\n宜静不宜动。\n\n⚠️ 本内容仅供学习参考。[AI生成内容]\n"
    fences = json.loads(path.with_name(path.name + ".fences.json").read_text(encoding="utf-8"))
    assert fences == ["# 给您的建议\n\n宜静不宜动。", "⚠️ 本内容仅供学习参考。[AI生成内容]"]


def test_a_restreamed_item_with_the_same_first_line_replaces_it(tmp_path: Path):
    engine = _engine(tmp_path, "sess-b")
    _ENGINE_DIRS["fence_agent_b"] = engine
    path = write_host_text("fence_agent_b", "sess-b", "message", "GiveAdvice", "# 给您的建议\n\n第一版。\n")
    write_host_text("fence_agent_b", "sess-b", "message", "GiveAdvice", "⚠️ 声明。\n")
    write_host_text("fence_agent_b", "sess-b", "message", "GiveAdvice", "# 给您的建议\n\n第二版，更完整。\n")
    assert path.read_text(encoding="utf-8") == "# 给您的建议\n\n第二版，更完整。\n\n⚠️ 声明。\n"


def test_a_file_from_before_the_visit_is_replaced_and_other_kinds_still_overwrite(tmp_path: Path):
    engine = _engine(tmp_path, "sess-c")
    _ENGINE_DIRS["fence_agent_c"] = engine
    cache = engine / ".execution_cache" / "9"
    old = cache / "_host_message.GiveAdvice.txt"
    old.write_text("上一次访问的消息。\n", encoding="utf-8")
    stale = NOW_EPOCH - 3600   # written an hour before this visit's serve: an earlier occurrence's text
    os.utime(old, (stale, stale))
    write_host_text("fence_agent_c", "sess-c", "message", "GiveAdvice", "本次的消息。\n")
    assert old.read_text(encoding="utf-8") == "本次的消息。\n"
    write_host_text("fence_agent_c", "sess-c", "report", "GiveAdvice", "报告一。\n")
    write_host_text("fence_agent_c", "sess-c", "report", "GiveAdvice", "报告二。\n")
    assert (cache / "_host_report.GiveAdvice.txt").read_text(encoding="utf-8") == "报告二。\n"   # a Report is one text: last write wins


def test_without_a_visit_time_the_writer_overwrites_as_before(tmp_path: Path):
    engine = _engine(tmp_path, "sess-d", ready_at=None)
    _ENGINE_DIRS["fence_agent_d"] = engine
    path = write_host_text("fence_agent_d", "sess-d", "message", "GiveAdvice", "一。\n")
    write_host_text("fence_agent_d", "sess-d", "message", "GiveAdvice", "二。\n")
    assert path.read_text(encoding="utf-8") == "二。\n"


def test_join_helper_finds_a_sub_node_by_its_qualified_id(tmp_path: Path):
    path = tmp_path / "_host_message.helper.H1.txt"
    path.write_text("第一段。\n", encoding="utf-8")
    index = {"nodes": {"Mod/helper.H1": {"visit": 1, "ready_at": "2000-01-01T00:00:00.000Z"}}}
    assert _join_message_fences(path, index, "Mod/helper.H1", "第二段。\n") == "第一段。\n\n第二段。\n"


def test_a_restream_that_only_changed_emphasis_or_a_few_words_replaces_the_item(tmp_path: Path):
    """isolated cache 51: the corrected continuity line lost its bold and the cast result streamed again nearly unchanged; the
    first-line rule alone appended it and the User Message carried the cast result twice"""
    engine = _engine(tmp_path, "sess-e")
    _ENGINE_DIRS["fence_agent_e"] = engine
    path = write_host_text("fence_agent_e", "sess-e", "message", "GiveAdvice", "您此前曾就「发布时机」相关问题起过卦（**山地剥**，2026-09-23）。\n\n**本次起卦**：艮为山。\n\n旁通参照：互卦 坤为地。\n")
    write_host_text("fence_agent_e", "sess-e", "message", "GiveAdvice", "您此前曾就「发布时机」相关问题起过卦（山地剥，2026-09-23）。\n\n**本次起卦**：艮为山。\n\n旁通参照：互卦 坤为地。\n")
    assert path.read_text(encoding="utf-8") == "您此前曾就「发布时机」相关问题起过卦（山地剥，2026-09-23）。\n\n**本次起卦**：艮为山。\n\n旁通参照：互卦 坤为地。\n"
    write_host_text("fence_agent_e", "sess-e", "message", "GiveAdvice", "⚠️ 声明。\n")
    assert path.read_text(encoding="utf-8").endswith("旁通参照：互卦 坤为地。\n\n⚠️ 声明。\n")
    assert path.read_text(encoding="utf-8").count("您此前曾就") == 1


def test_same_item_rules():
    assert _same_item("**标题**\n正文一。", "标题\n正文二。")                      # same first line without marks
    assert _same_item("a b c d e f g h i j k l m n o p", "a b c d e f g h i j k l m n o q")   # near-identical body
    assert not _same_item("⚠️ 声明。", "# 给您的建议\n\n宜静不宜动。")                 # a different item
    assert not _same_item("短。", "这是一段完全不同而且长得多的文字，和前一段没有关系。")
