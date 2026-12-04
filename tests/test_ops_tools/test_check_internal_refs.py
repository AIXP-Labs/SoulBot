"""Internal-reference scanner: detection, legitimate citations, ratchet."""
from __future__ import annotations

import io
from pathlib import Path

from tools.check_internal_refs import _bounded_line, _write_console, main, scan

# Assembled so this test file never trips the scanner itself.
_D = "D" + "oc"
_F = "F" + "ix"
_P = "Pl" + "an"


def _write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.write_text(text, encoding="utf-8")
    return path


class TestContentDetection:
    def test_numbered_forms_are_flagged(self, tmp_path: Path):
        _write(
            tmp_path,
            "a.py",
            "\n".join(
                (
                    f"# {_D} 22 Step 3: legacy note",
                    f"# see ({_D} 26)",
                    f"# {_F} 8/12: carrier",
                    f"# {_P} 18 / 01: scope key",
                    f"# ({'d' + 'oc'} 03) gate",
                )
            ),
        )

        content_hits, _ = scan([tmp_path])

        assert len(content_hits) == 5

    def test_engine_vocabulary_and_dates_pass(self, tmp_path: Path):
        """Design labels, date-stamped notes, and placeholders are not refs."""
        _write(
            tmp_path,
            "vocab.py",
            "\n".join(
                (
                    f"# block's last line ({_P.upper()} RULE line)",
                    f"# LANGUAGE ANCHOR ({_F} C): letter label, not a number",
                    f"# Bug1 {'f' + 'ix'} 2026-06-10 dated note",
                    f"# numbered references ({_D} NN / {_P} NN/MM) placeholder",
                )
            ),
        )

        content_hits, _ = scan([tmp_path])

        assert content_hits == []

    def test_legitimate_citations_pass(self, tmp_path: Path):
        _write(
            tmp_path,
            "b.py",
            "\n".join(
                (
                    "# HONESTY BOUNDARY (§23): spec section, ships with text",
                    "# EU AI Act Art.50 disclosure",
                    "# RFC 8259 §7 string escapes",
                    "# docstring conventions and fixtures are fine",
                    "# plans without numbers are fine",
                )
            ),
        )

        content_hits, filename_hits = scan([tmp_path])

        assert content_hits == []
        assert filename_hits == []

    def test_non_source_suffixes_are_ignored(self, tmp_path: Path):
        _write(tmp_path, "notes.txt", f"{_D} 22 mentioned in a txt file")

        content_hits, _ = scan([tmp_path])

        assert content_hits == []


class TestFilenameDetection:
    def test_numbered_file_names_are_flagged(self, tmp_path: Path):
        flagged = _write(tmp_path, f"test_{'f' + 'ix'}11_sampler.py", "x = 1\n")
        _write(tmp_path, "test_prefix_sampler.py", "x = 1\n")

        _, filename_hits = scan([tmp_path])

        assert filename_hits == [flagged]


class TestRatchet:
    def test_enforce_fails_above_budget(self, tmp_path: Path, capsys):
        _write(tmp_path, "a.py", f"# {_D} 22 leftover\n")

        code = main([str(tmp_path), "--enforce-max", "0", "--quiet"])

        assert code == 1
        assert "FAIL" in capsys.readouterr().err

    def test_enforce_passes_at_budget(self, tmp_path: Path):
        _write(tmp_path, "a.py", f"# {_D} 22 leftover\n")

        assert main([str(tmp_path), "--enforce-max", "1", "--quiet"]) == 0

    def test_clean_tree_reports_zero(self, tmp_path: Path, capsys):
        _write(tmp_path, "clean.py", "# states the constraint itself\n")

        code = main([str(tmp_path), "--enforce-max", "0"])

        assert code == 0
        assert "total 0" in capsys.readouterr().out

    def test_missing_root_is_an_error(self, tmp_path: Path):
        assert main([str(tmp_path / "nope"), "--quiet"]) == 2


class TestConsoleOutput:
    def test_long_hit_is_bounded(self):
        rendered = _bounded_line("x" * 500)

        assert len(rendered) < 300
        assert rendered.endswith("... [truncated]")

    def test_narrow_console_escapes_unencodable_unicode(self):
        buffer = io.BytesIO()
        stream = io.TextIOWrapper(buffer, encoding="ascii", write_through=True)

        _write_console("left ↔ right", stream=stream)

        assert buffer.getvalue().replace(b"\r\n", b"\n") == (
            b"left \\u2194 right\n"
        )
