"""Tests for AisopLoader."""

import json
import pytest

from soulbot.aisop.loader import MAX_AISOP_FILE_BYTES, AisopLoader


def _write_aisop(directory, name, data):
    """Helper to write a .aisop.json file."""
    path = directory / f"{name}.aisop.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


class TestAisopLoader:
    def test_load_all(self, tmp_path):
        _write_aisop(tmp_path, "main", {"name": "main", "description": "Main"})
        _write_aisop(tmp_path, "support", {"name": "support", "description": "Support"})

        loader = AisopLoader(tmp_path)
        blueprints = loader.load_all()
        assert len(blueprints) == 2
        assert "main" in blueprints
        assert "support" in blueprints

    def test_load_single(self, tmp_path):
        _write_aisop(tmp_path, "hello", {"name": "hello", "workflow": "graph TD\n  A-->B"})

        loader = AisopLoader(tmp_path)
        bp = loader.load("hello")
        assert bp.name == "hello"
        assert "A-->B" in bp.workflow

    def test_load_caches(self, tmp_path):
        _write_aisop(tmp_path, "cached", {"name": "cached"})

        loader = AisopLoader(tmp_path)
        bp1 = loader.load("cached")
        bp2 = loader.load("cached")
        assert bp1 is bp2  # same object from cache

    def test_load_not_found(self, tmp_path):
        loader = AisopLoader(tmp_path)
        with pytest.raises(FileNotFoundError, match="not found"):
            loader.load("nonexistent")

    def test_load_all_empty_dir(self, tmp_path):
        loader = AisopLoader(tmp_path)
        result = loader.load_all()
        assert result == {}

    def test_load_all_nonexistent_dir(self, tmp_path):
        loader = AisopLoader(tmp_path / "no_such_dir")
        result = loader.load_all()
        assert result == {}

    def test_reload_all(self, tmp_path):
        _write_aisop(tmp_path, "main", {"name": "main", "version": "1.0"})

        loader = AisopLoader(tmp_path)
        loader.load_all()
        assert loader.blueprints["main"].version == "1.0"

        # Modify file
        _write_aisop(tmp_path, "main", {"name": "main", "version": "2.0"})

        count = loader.reload_all()
        assert count == 1
        assert loader.blueprints["main"].version == "2.0"

    def test_bom_file(self, tmp_path):
        """UTF-8 BOM should be handled gracefully."""
        path = tmp_path / "bom.aisop.json"
        content = json.dumps({"name": "bom_test"})
        path.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))

        loader = AisopLoader(tmp_path)
        blueprints = loader.load_all()
        assert "bom_test" in blueprints

    def test_blueprints_property(self, tmp_path):
        _write_aisop(tmp_path, "test", {"name": "test"})
        loader = AisopLoader(tmp_path)
        loader.load_all()

        # Returns a copy
        bp = loader.blueprints
        assert "test" in bp
        bp.clear()
        assert "test" in loader.blueprints  # original unaffected

    def test_invalid_json_skipped(self, tmp_path):
        (tmp_path / "bad.aisop.json").write_text("not json", encoding="utf-8")
        _write_aisop(tmp_path, "good", {"name": "good"})

        loader = AisopLoader(tmp_path)
        blueprints = loader.load_all()
        assert len(blueprints) == 1
        assert "good" in blueprints

    @pytest.mark.parametrize(
        "payload",
        [
            '{"name":"bad","version":NaN}',
            '{"name":"first","name":"second"}',
        ],
    )
    def test_executable_blueprint_rejects_ambiguous_json(self, tmp_path, payload):
        (tmp_path / "bad.aisop.json").write_text(payload, encoding="utf-8")
        loader = AisopLoader(tmp_path)

        with pytest.raises(ValueError):
            loader.load("bad")

    @pytest.mark.parametrize(
        "name",
        ["../outside", "..\\outside", "a..b", ".hidden", "x" * 129],
    )
    def test_load_rejects_unsafe_name(self, tmp_path, name):
        loader = AisopLoader(tmp_path)

        with pytest.raises(ValueError, match="Blueprint name"):
            loader.load(name)

    def test_oversized_blueprint_is_rejected(self, tmp_path):
        path = tmp_path / "large.aisop.json"
        path.write_bytes(b" " * (MAX_AISOP_FILE_BYTES + 1))

        loader = AisopLoader(tmp_path)

        with pytest.raises(ValueError, match="byte limit"):
            loader.load("large")

    def test_malformed_message_list_is_rejected(self, tmp_path):
        path = tmp_path / "bad.aisop.json"
        path.write_text('[{"role":"system"}, "invalid"]', encoding="utf-8")

        loader = AisopLoader(tmp_path)

        with pytest.raises(ValueError, match="messages must be objects"):
            loader.load("bad")

    @pytest.mark.parametrize(
        ("messages", "error"),
        [
            (
                [
                    {"role": "system", "content": {}},
                    {"role": "system", "content": {}},
                ],
                "must not be repeated",
            ),
            ([{"role": "assistant", "content": {}}], "role must be"),
            ([{"role": "system", "content": "text"}], "content must be an object"),
            (
                [
                    {"role": "system", "content": {}},
                    {"role": "user", "content": {"aisop": {}, "aisip": {}}},
                ],
                "AISIP inputs are retired",
            ),
            (
                [{"role": "user", "content": {"functions": []}}],
                "functions must be an object",
            ),
            (
                [{"role": "system", "content": {"tools": {}}}],
                "tools must be a list",
            ),
            (
                [{"role": "system", "content": {"tools": [1]}}],
                "tool entries must be strings or objects",
            ),
            (
                [{"role": "user", "content": {"aisop": "invalid"}}],
                "'aisop' flow must be an object",
            ),
            (
                [{"role": "user", "content": {"aisop": {"main": []}}}],
                "'aisop.main' must be a string or object",
            ),
        ],
    )
    def test_message_list_rejects_ambiguous_or_lossy_input(
        self,
        tmp_path,
        messages,
        error,
    ):
        _write_aisop(tmp_path, "bad", messages)

        with pytest.raises(ValueError, match=error):
            AisopLoader(tmp_path).load("bad")

    def test_system_only_message_list_remains_supported(self, tmp_path):
        _write_aisop(
            tmp_path,
            "standard",
            [{"role": "system", "content": {"description": "A standard"}}],
        )

        blueprint = AisopLoader(tmp_path).load("standard")

        assert blueprint.name == "standard"
        assert blueprint.description == "A standard"

    @pytest.mark.parametrize(
        ("filename", "content_key", "error"),
        [
            ("wrong.aisop.json", "aisip", "AISIP inputs are retired"),
            ("wrong.aisip.json", "aisop", "must end with .aisop.json"),
        ],
    )
    def test_retired_protocol_keys_and_extensions_are_rejected(
        self,
        tmp_path,
        filename,
        content_key,
        error,
    ):
        path = tmp_path / filename
        path.write_text(
            json.dumps([{"role": "user", "content": {content_key: {}}}]),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match=error):
            AisopLoader(tmp_path)._load_file(path)

    def test_retired_content_is_rejected_even_in_a_canonical_file(self, tmp_path):
        path = tmp_path / "bad.aisop.json"
        path.write_text(
            json.dumps([{"role": "user", "content": {"aisip": []}}]),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="AISIP inputs are retired"):
            AisopLoader(tmp_path).load("bad")

    def test_system_only_retired_file_is_not_a_canonical_fallback(self, tmp_path):
        path = tmp_path / "standard.aisip.json"
        path.write_text(
            json.dumps([{"role": "system", "content": {"description": "Standard"}}]),
            encoding="utf-8",
        )

        with pytest.raises(FileNotFoundError, match="only AISOP"):
            AisopLoader(tmp_path).load("standard")

    def test_structured_aisop_flow_is_preserved(self, tmp_path):
        flow = {"start": {"next": ["finish"]}, "finish": {}}
        _write_aisop(
            tmp_path,
            "structured",
            [
                {"role": "system", "content": {"flow_format": "jsonflow"}},
                {"role": "user", "content": {"aisop": {"main": flow}}},
            ],
        )

        blueprint = AisopLoader(tmp_path).load("structured")

        assert blueprint.protocol == "aisop"
        assert blueprint.workflow == ""
        assert blueprint.flow == flow

    def test_symbolic_link_blueprint_is_rejected(self, tmp_path):
        outside = tmp_path.parent / f"{tmp_path.name}-outside.aisop.json"
        outside.write_text('{"name":"outside"}', encoding="utf-8")
        link = tmp_path / "linked.aisop.json"
        try:
            link.symlink_to(outside)
        except OSError:
            pytest.skip("symbolic-link creation is unavailable")

        loader = AisopLoader(tmp_path)

        with pytest.raises(ValueError, match="Symbolic-link"):
            loader.load("linked")
