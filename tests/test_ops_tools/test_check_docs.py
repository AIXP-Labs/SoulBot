"""Documentation validator regression tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tools.check_docs import main, scan, scan_integrity_manifest, scan_path


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_accepts_existing_relative_link_and_fragment(tmp_path: Path):
    target = _write(tmp_path / "guide.md", "# Install Here\n")
    source = _write(tmp_path / "README.md", "[install](guide.md#install-here)\n")

    assert scan([source, target]) == []


def test_reports_missing_target_and_fragment(tmp_path: Path):
    target = _write(tmp_path / "guide.md", "# Existing\n")
    source = _write(
        tmp_path / "README.md",
        "[file](missing.md)\n[section](guide.md#absent)\n",
    )

    findings = scan([source, target])

    assert [(item.line, item.kind) for item in findings] == [
        (1, "link"),
        (2, "anchor"),
    ]


def test_ignores_links_inside_fenced_examples(tmp_path: Path):
    source = _write(
        tmp_path / "README.md",
        "```markdown\n[illustrative](not-a-real-file.md)\n```\n",
    )

    assert scan_path(source) == []


def test_reports_unterminated_fence_without_treating_indented_code_as_fence(
    tmp_path: Path,
):
    unterminated = _write(
        tmp_path / "unterminated.md",
        "# Example\n```python\nprint('open')\n",
    )
    indented = _write(
        tmp_path / "indented.md",
        "    ```text\nThis remains ordinary Markdown.\n",
    )

    findings = scan_path(unterminated)

    assert [(item.line, item.kind) for item in findings] == [(2, "fence")]
    assert scan_path(indented) == []


def test_validates_python_fences_but_not_explicit_pseudocode(tmp_path: Path):
    invalid = _write(
        tmp_path / "invalid.md",
        "# Example\n```python\ncall(keyword=True, ...)\n```\n",
    )
    pseudocode = _write(
        tmp_path / "pseudocode.md",
        "```text\nresult -> not Python\n```\n",
    )

    findings = scan_path(invalid)

    assert [(item.line, item.kind) for item in findings] == [(3, "python")]
    assert scan_path(pseudocode) == []


def test_reports_machine_path_and_secret_shape(tmp_path: Path):
    token = "pypi-AgEI" + "x" * 24
    source = _write(
        tmp_path / "README.md",
        f"Local: C:\\Users\\private\\repo\nToken: {token}\n",
    )

    findings = scan_path(source)

    assert {item.kind for item in findings} == {"local-path", "secret"}


def test_validates_integrity_manifest_size_hash_and_path_boundary(tmp_path: Path):
    target = _write(tmp_path / "snapshot" / "guide.md", "# Guide\n")
    payload = target.read_bytes()
    manifest = tmp_path / "snapshot" / "MANIFEST.sha256.json"
    valid = {
        "files": [
            {
                "path": "guide.md",
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        ]
    }
    _write(manifest, json.dumps(valid))
    assert scan_integrity_manifest(manifest) == []

    valid["files"][0]["bytes"] += 1
    valid["files"][0]["sha256"] = "0" * 64
    valid["files"].append(
        {"path": "../outside.md", "bytes": 0, "sha256": "0" * 64}
    )
    _write(manifest, json.dumps(valid))

    assert {item.kind for item in scan_integrity_manifest(manifest)} == {
        "manifest-path",
        "manifest-sha256",
        "manifest-size",
    }


def test_explicit_anchor_and_duplicate_heading_are_supported(tmp_path: Path):
    target = _write(
        tmp_path / "guide.md",
        '<a id="custom"></a>\n# Repeat\n# Repeat\n',
    )
    source = _write(
        tmp_path / "README.md",
        "[custom](guide.md#custom) [duplicate](guide.md#repeat-1)\n",
    )

    assert scan([source, target]) == []


def test_github_slug_preserves_space_on_each_side_of_removed_punctuation(
    tmp_path: Path,
):
    target = _write(tmp_path / "guide.md", "# Safety & Privacy\n# A + B\n")
    source = _write(
        tmp_path / "README.md",
        "[ampersand](guide.md#safety--privacy) [plus](guide.md#a--b)\n",
    )

    assert scan([source, target]) == []


def test_cli_returns_nonzero_for_findings(tmp_path: Path, capsys):
    source = _write(tmp_path / "README.md", "[missing](nope.md)\n")

    assert main([str(source), "--quiet"]) == 1
    assert "1 finding(s)" in capsys.readouterr().out
