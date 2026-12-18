"""Pagination for the restricted SoulRun tool, without a live connector or CLI."""

import hashlib
import json

import pytest

from soulbot.models import soulrun_mcp as bridge


def serve(tmp_path, text):
    (tmp_path / "_index.json").write_text("{}", encoding="utf-8")
    run = bridge.Run.__new__(bridge.Run)
    run.cache = tmp_path
    run.seen = []
    run.more = None
    run.issued = set()
    run.run = lambda script, argv: (0, text if run.op == "next-node" else "ok")

    def call(args):
        bridge.command(args, "Engine.final-answer", run.issued, run.seen, run.more)
        return run.execute(args, "Engine.final-answer")

    return call


@pytest.mark.parametrize("length", [25500, 25501, 51000, 51001, 76500, 76501])
def test_pages_announce_the_full_read_before_the_second_call(tmp_path, length):
    text = "卦😀" * (length // 2) + "x" * (length % 2)
    call = serve(tmp_path, text)
    sig = hashlib.sha256(text.encode()).hexdigest()
    pages = (length + 25499) // 25500
    reply = call({"op": "next-node"})
    parts = []
    for page in range(1, pages):
        header, body = reply.split("\n", 1)
        progress = f"page {page} of {pages}, " if pages > 2 else ""
        prefix = f"[CLI STDOUT CONTINUES: {progress}after this page call "
        assert header.startswith(prefix) and header.endswith("]")
        request = json.loads(header[len(prefix) : -1])
        assert request == {"op": "page", "offset": page * 25500, "sha256": sig}
        assert len(body) == 25500
        parts.append(body)
        reply = call(request)
    assert "".join([*parts, reply]) == text


def test_unread_third_page_still_blocks_commit(tmp_path):
    call = serve(tmp_path, "a" * 51001)
    first = call({"op": "next-node"})
    second_request = json.loads(first.split("\n", 1)[0].split("call ")[1][:-1])
    second = call(second_request)
    third_request = json.loads(second.split("\n", 1)[0].split("call ")[1][:-1])
    commit = {"op": "node-commit", "payload": {"node": "Engine.final-answer", "schema_version": 1}}
    with pytest.raises(ValueError, match="^unread_page$"):
        call(commit)
    wrong_type = dict(third_request, offset=51000.0)
    for bad in (second_request, wrong_type, dict(third_request, sha256="0" * 64)):
        with pytest.raises(ValueError, match="^page$"):
            call(bad)
    assert call(third_request) == "a"
    with pytest.raises(ValueError, match="^page$"):
        call(third_request)
    assert call(commit) == "ok"


@pytest.mark.parametrize("size,pages", [(7000, 2), (9000, 3)])
def test_pages_use_compacted_json_and_keep_the_cli_suffix(tmp_path, size, pages):
    value = {"items": ["日 a"] * size}
    suffix = "\n[read the remaining report]\n"
    pretty = json.dumps(value, ensure_ascii=False, indent=2) + suffix
    expected = json.dumps(value, ensure_ascii=False, separators=(",", ":")) + suffix
    assert len(pretty) > 51000
    call = serve(tmp_path, pretty)
    first = call({"op": "next-node"})
    head, _ = first.split("\n", 1)
    assert ("page 1 of 3" in head) == (pages == 3)
    chunks = []
    reply = first
    for _ in range(pages - 1):
        header, body = reply.split("\n", 1)
        chunks.append(body)
        reply = call(json.loads(header.split("call ")[1][:-1]))
    assert "".join([*chunks, reply]) == expected
