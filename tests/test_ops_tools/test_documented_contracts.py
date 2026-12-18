"""Small regressions for maintained documentation and distribution boundaries."""

import ast
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _commands(path):
    blocks = re.findall(
        r"^```(?:bash|powershell|toml)\s*\n(.*?)^```",
        path.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    return [
        "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
        for block in blocks
    ]


@pytest.mark.parametrize("stem", ["README", "CONTRIBUTING", "DEPENDENCIES"])
def test_shared_bilingual_commands_match(stem):
    assert _commands(ROOT / f"{stem}.md") == _commands(ROOT / f"{stem}_CN.md")


def _readme_pair():
    return [(ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "README_CN.md")]


def _technical_sections(text):
    prose = re.sub(r"^```[^\n]*\n.*?^```[^\n]*", "", text, flags=re.M | re.S)
    headings = list(re.finditer(r"^(#{2,3}) [^\n]+", prose, re.M))
    return [
        (
            len(heading.group(1)),
            set(re.findall(r"`([^`\n]+)`", prose[heading.end():headings[i + 1].start() if i + 1 < len(headings) else len(prose)])),
        )
        for i, heading in enumerate(headings)
    ]


def test_readme_section_structure_and_technical_terms_match():
    english, chinese = _readme_pair()
    sections = _technical_sections(english)
    assert sections
    assert sections == _technical_sections(chinese)


def test_readme_api_routes_and_methods_match_in_order():
    english, chinese = _readme_pair()
    pattern = r"^\| (`/[^\n]+?) \| (GET|POST|DELETE|PATCH|PUT) \|"
    routes = re.findall(pattern, english, re.M)
    assert routes
    assert routes == re.findall(pattern, chinese, re.M)


def test_readme_env_example_values_match():
    english, chinese = _readme_pair()

    def values(text):
        blocks = re.findall(r"^```env\s*\n(.*?)^```", text, re.M | re.S)
        assert blocks
        return [
            [value for line in block.splitlines() if (value := line.split("#", 1)[0].strip())]
            for block in blocks
        ]

    assert values(english) == values(chinese)


def test_readme_language_switch_and_distribution_link():
    from hatchling.builders.wheel import WheelBuilder

    english, chinese = _readme_pair()
    metadata = WheelBuilder(str(ROOT)).metadata
    base = f"https://github.com/AIXP-Labs/SoulBot/blob/v{metadata.version}"
    assert english.splitlines().count(f"[中文文档]({base}/README_CN.md) | English") == 1
    assert chinese.splitlines().count(f"[English]({base}/README.md) | 中文文档") == 1
    assert metadata.core.readme_content_type == "text/markdown"
    assert metadata.core.readme == english


def test_readme_link_targets_and_order_match():
    english, chinese = _readme_pair()

    def links(text):
        targets = re.findall(r"\]\(([^)\s]+)\)", text)
        assert targets
        return [
            target.replace("README_CN.md", "README.md").replace(
                "DEPENDENCIES_CN.md", "DEPENDENCIES.md"
            )
            for target in targets
        ]

    assert links(english) == links(chinese)


def test_readme_table_numeric_facts_match():
    english, chinese = _readme_pair()

    def numbers(text):
        return [
            re.findall(r"\d+(?:[.,]\d+)*", line)
            for line in text.splitlines() if line.startswith("|")
        ]

    assert numbers(english) == numbers(chinese)


def test_readme_python_examples_match_except_localized_text():
    class LocalizedText(ast.NodeTransformer):
        def visit_FunctionDef(self, node):
            if ast.get_docstring(node) is not None:
                node.body = node.body[1:]
            return self.generic_visit(node)

        def visit_keyword(self, node):
            if node.arg in {"instruction", "description"} and isinstance(node.value, ast.Constant):
                assert isinstance(node.value.value, str)
                node.value = ast.Constant(value="localized prose")
            return self.generic_visit(node)

    def examples(text):
        blocks = re.findall(r"^```python\s*\n(.*?)^```", text, re.M | re.S)
        assert blocks
        return [ast.dump(LocalizedText().visit(ast.parse(block))) for block in blocks]

    english, chinese = _readme_pair()
    assert examples(english) == examples(chinese)


def test_contribution_extras_are_declared():
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["optional-dependencies"]
    for name in ("CONTRIBUTING.md", "CONTRIBUTING_CN.md"):
        groups = re.findall(r"\.\[([^\]]+)\]", (ROOT / name).read_text(encoding="utf-8"))
        assert groups
        for group in groups:
            assert set(group.split(",")) <= set(declared)
    assert "distributed" not in declared


def test_sdist_adds_only_explicit_document_paths():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    included = config["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    for path in (
        "/CODE_OF_CONDUCT.md", "/CONTRIBUTING.md", "/CONTRIBUTING_CN.md",
        "/GOVERNANCE.md", "/GUIDE.md", "/SECURITY.md", "/docs/README.md",
        "/docs/guide/01-function-call-guide.md", "/docs/guide/02-soulbot-cmd-guide.md",
        "/docs/guide/03-acp-native-tool-bridge.md", "/frontend/README.md",
    ):
        assert path in included
        assert (ROOT / path.lstrip("/")).is_file()
    assert not {"/frontend", "/docs", "/examples", "/tests", "/.github"} & set(included)


def test_release_examples_preserve_existing_archives():
    for name in ("INSTALL.md", "DEPENDENCIES.md", "DEPENDENCIES_CN.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "rm -rf dist build" not in text
        assert "twine upload dist/*" not in text
        assert "build --outdir" in text
