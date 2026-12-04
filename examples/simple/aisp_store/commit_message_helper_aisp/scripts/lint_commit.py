#!/usr/bin/env python3
"""lint_commit.py - deterministic Conventional Commits 1.0.0 linter / helper.

Offline, no network, no ML inference. Three sub-commands:

  check    Lint a commit message for Conventional Commits 1.0.0 compliance and
           emit a rule/regex-derived verdict as JSON on stdout.
  generate Assemble a Conventional-Commits-compliant message from parts.
  explain  Print the commit-type -> SemVer (MAJOR/MINOR/PATCH) mapping as JSON.

The verdict for `check` is ENTIRELY rule/regex-derived (no free judgement): every
violation carries a stable rule id, so results are reproducible and testable by the
bundled evals suite (evals/commit-cases.json).

The `check` result carries a three-state `verdict` field alongside the
`compliant` field: 'compliant' (a parseable, rule-clean message), 'noncompliant'
(one or more rule violations), or 'skipped' (a merge/revert commit that is exempt by
convention and is therefore neither compliant nor noncompliant — a `skip_reason`
accompanies it). On a 'skipped' verdict `compliant` is null (non-boolean) precisely
because a skipped commit is NEITHER compliant NOR noncompliant, so a read-only
consumer of the legacy field sees an explicit "not checked" rather than a silent
"compliant": true. The legacy `compliant` boolean is preserved on every non-skipped
path (compliant == (len(violations) == 0)) for backward compatibility.

Rule ids (stable, evals-reproducible): header-empty, header-format, type-enum,
type-case, subject-empty, subject-case, subject-full-stop, header-max-length,
body-leading-blank, footer-format, footer-leading-blank.

References (web-verified upstream, Research1/ProtocolAlign/Research2):
  - Conventional Commits 1.0.0 (conventionalcommits.org)
  - Semantic Versioning 2.0.0 (semver.org)
  - commitlint config-conventional (type-enum, type-case, subject rules;
    header-max-length default 100 — this linter uses a stricter house-style 72)
"""
from __future__ import annotations

import argparse
import json
import re
import sys

# --- Conventional Commits 1.0.0 constants -----------------------------------

# commitlint config-conventional type-enum (Research1 F7). Types beyond feat/fix
# carry no implicit SemVer bump unless a BREAKING CHANGE is present.
DEFAULT_TYPES = [
    "build", "chore", "ci", "docs", "feat", "fix",
    "perf", "refactor", "revert", "style", "test",
]

# Rule id `header-max-length`: this rule measures the length of the WHOLE header
# line (`<type>[(scope)][!]: <description>`), so it is named for what it measures.
# commitlint config-conventional's DEFAULT for the header is header-max-length=100;
# we deliberately adopt a STRICTER house-style limit of 72 (a common convention for
# a scannable subject line). This is an intentional tightening, documented here.
HEADER_MAX_LENGTH = 72  # house-style; stricter than commitlint's 100 default (RF-1)

# Header grammar: <type>[optional (scope)][optional !]: <description>
# type/scope are case-insensitive units; '!' before ':' marks a breaking change.
HEADER_RE = re.compile(
    r"^(?P<type>[a-zA-Z]+)"
    r"(?:\((?P<scope>[^()\r\n]+)\))?"
    r"(?P<bang>!)?"
    r": (?P<description>.+)$"
)

# BREAKING CHANGE footer token MUST be uppercase (Research1 F3/F4);
# 'BREAKING-CHANGE' is an accepted synonym.
BREAKING_FOOTER_RE = re.compile(r"^(BREAKING CHANGE|BREAKING-CHANGE): .+", re.MULTILINE)

# Footer token grammar (Conventional Commits 1.0.0 footer, Research/B1): a footer line
# is either the literal 'BREAKING CHANGE' token, or a git-trailer-style token whose
# WORD-TOKENS use '-' instead of whitespace (e.g. 'Reviewed-by', 'Closes'), followed by
# a ': ' separator (or ' #' for an issue reference such as 'Closes #123'), then a value.
# Deliberately STRICT (Q5): no git-trailer white-list; a footer-shaped line that does
# not match this token grammar (e.g. 'Reviewed by: X' with an un-hyphenated space) is a
# footer-format violation.
FOOTER_TOKEN_RE = re.compile(r"^(BREAKING CHANGE|[A-Za-z][A-Za-z0-9-]*)(: | #).+")

# Merge/revert convention short-circuit (A3). A conventional git merge commit or a
# git-default revert commit ('Revert "<subject>"') is exempt by convention and is
# neither compliant nor noncompliant — it is skipped. NOTE: REVERT_DEFAULT_RE matches
# ONLY the git-default quoted form; a DELIBERATE conventional 'revert: undo x' (colon
# form; 'revert' is already a DEFAULT_TYPE) is NOT matched here and is linted normally.
MERGE_RE = re.compile(
    r"^(Merge (branch|pull request|remote-tracking branch|tag)|Merge .+ into .+|Auto(matic)?[- ]merge)"
)
REVERT_DEFAULT_RE = re.compile(r'^Revert ".*"')

# type -> SemVer mapping (Research1 F6, cross-validated conventionalcommits + semver).
TYPE_SEMVER = {
    "feat": "MINOR",
    "fix": "PATCH",
}


def _split_message(message: str):
    """Split a raw commit message into (header, rest) by lines.

    `rest` is every line after the header (line[0]), verbatim. Body/footer
    isolation (A2) is a further, non-destructive analysis performed by
    `_split_footer(rest)`; this function's return shape and behaviour are
    unchanged so body-leading-blank and BREAKING-CHANGE detection stay
    byte-equivalent to the pre-A2 baseline.

    Per Conventional Commits: body begins one blank line after the description;
    footers begin one blank line after the body.
    """
    # Normalise line endings; keep internal structure.
    normalized = message.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    header = lines[0] if lines else ""
    rest = lines[1:]
    return header, rest


def _is_strict_footer(line: str) -> bool:
    """True iff `line` is a strictly valid footer TOKEN line.

    A strict footer token line either matches the git-trailer-style token grammar
    (FOOTER_TOKEN_RE) or the 'BREAKING CHANGE' footer (BREAKING_FOOTER_RE). This is
    the anchor that STARTS a footer entry; a footer VALUE may then continue over
    subsequent lines (see `_is_continuation`).
    """
    return bool(FOOTER_TOKEN_RE.match(line) or BREAKING_FOOTER_RE.match(line))


def _is_continuation(line: str) -> bool:
    """True iff `line` is a folded/wrapped continuation of a preceding footer value.

    Per Conventional Commits 1.0.0, a footer VALUE MAY contain newlines; parsing of
    one footer entry only terminates at the next valid footer token (or a
    separator). Two continuation shapes are recognised (R2-1):
      (a) an RFC822-style FOLDED line — a non-blank line beginning with leading
          whitespace (space/tab); OR
      (b) a plain non-blank wrapped line that immediately follows a footer entry
          (a strict footer token line or an earlier continuation of it).
    Shape (a) is decidable from the line alone; shape (b) is decided by the caller
    from positional context (it must directly follow an in-progress footer entry),
    so this predicate reports ONLY the leading-whitespace fold. A wholly-blank line
    is never a continuation (a blank line terminates the footer block).
    """
    return line.strip() != "" and (line[:1] == " " or line[:1] == "\t")


def _is_footer_shaped(line: str) -> bool:
    """A line is 'footer-shaped' if it looks like a footnote token line.

    Footer-shaped means it either matches the strict footer token grammar, the
    BREAKING-CHANGE footer, OR merely LOOKS like a footer (carries a ':' or '#')
    without matching the strict token grammar — the latter is what a footer-format
    violation is raised for. A pure prose line (no ':' and no '#') is NOT footer-
    shaped and is treated as body prose, never mis-flagged.
    """
    if _is_strict_footer(line):
        return True
    # Looks-like-a-footnote heuristic: has a ':' or '#' but failed the strict grammar.
    return (":" in line) or ("#" in line)


def _split_footer(rest):
    """Isolate a trailing footer block from `rest` (the post-header lines).

    Returns (footer_lines, footer_preceded_by_blank, continuation_flags):
      - footer_lines: the trailing footer block (a maximal trailing run of footer
        ENTRIES, where an entry is a strict footer token line PLUS any folded/
        wrapped continuation lines belonging to its value). Empty list when no
        footer block is present.
      - footer_preceded_by_blank: whether that footer block is separated from the
        preceding body by a blank line (False signals footer-leading-blank).
      - continuation_flags: a parallel bool list (len == len(footer_lines)); True at
        index i means footer_lines[i] is a continuation of the previous footer value
        (so B1 footer-format must NOT re-validate it as its own token line, R2-1).

    Isolation rules (A2 + R2-1), designed so ordinary body prose is never
    mis-flagged AND a multi-line footer value is not split:
      * The block is the maximal trailing run of footer-SHAPED lines, EXCEPT that a
        folded/wrapped continuation of a footer value does not terminate the run and
        is absorbed into the preceding entry (Conventional Commits: a footer value
        MAY contain newlines; parsing terminates only at the next valid token). This
        both (i) keeps a multi-line footer value intact and (ii) subsumes R2-2 — a
        multi-paragraph body whose last line merely contains a ':' is body prose,
        not a footer, once continuations are resolved.
      * The run is only recognised as a footer block when it is ANCHORED by at least
        one strictly valid footer token (FOOTER_TOKEN_RE / BREAKING_FOOTER_RE);
        otherwise a lone prose line that merely contains a ':' or '#' is treated as
        body prose and no footer is isolated ("否则视为 body prose 不误判").
    """
    # Trim trailing wholly-blank lines (they carry no footer content).
    end = len(rest)
    while end > 0 and rest[end - 1].strip() == "":
        end -= 1
    if end == 0:
        return [], False, []
    # Walk backwards over the maximal trailing run of footer-SHAPED lines,
    # transparently crossing folded/wrapped continuation lines so a multi-line
    # footer value is not split (R2-1). A leading-whitespace fold NEVER terminates
    # the walk; a plain non-blank line that is not itself footer-shaped is admitted
    # only as a value continuation, i.e. when a strict footer token still precedes
    # it within the block (resolved below during the forward continuation pass).
    start = end
    while start > 0:
        prev = rest[start - 1]
        if prev.strip() == "":
            break  # a blank line terminates the footer block
        if _is_footer_shaped(prev) or _is_continuation(prev):
            start -= 1
            continue
        # A plain (non footer-shaped, non-folded) non-blank line: it can only belong
        # to the footer block as a wrapped continuation of a footer value that starts
        # BELOW it. Admit it provisionally; the forward pass decides if a strict
        # footer token anchors it. If nothing anchors it, it is body prose and the
        # block is re-trimmed to start at the first anchored entry.
        start -= 1
    footer_block = rest[start:end]
    if not footer_block:
        return [], False, []

    # Forward continuation pass: classify each line as a footer ENTRY start (strict
    # token) or a CONTINUATION of the entry above it, and drop any leading lines that
    # precede the FIRST strict footer token (they are body prose, not footer).
    continuation = [False] * len(footer_block)
    seen_token = False
    first_token_idx = None
    for i, line in enumerate(footer_block):
        if _is_strict_footer(line):
            seen_token = True
            if first_token_idx is None:
                first_token_idx = i
            continuation[i] = False
        elif seen_token:
            # A folded fold (leading whitespace) OR a plain wrapped line following an
            # in-progress footer entry is a value continuation (R2-1 shapes a/b).
            continuation[i] = True
        else:
            # Before the first strict token: not part of any footer entry. Marked so
            # it is trimmed off the front below.
            continuation[i] = False

    if first_token_idx is None:
        # No strict footer token anchors the run: it may still sit in canonical footer
        # POSITION (blank-separated trailing block of footnote-like lines) so B1 can
        # flag it — mirror the pre-R2-1 anchored/position gate below.
        anchored = False
    else:
        # Trim any body-prose lines that precede the first strict footer token; a
        # footer block begins at its first token.
        if first_token_idx > 0:
            start += first_token_idx
            footer_block = footer_block[first_token_idx:]
            continuation = continuation[first_token_idx:]
        anchored = True

    if not footer_block:
        return [], False, []

    preceded_by_blank = start > 0 and rest[start - 1].strip() == ""
    has_preceding_content = any(line.strip() != "" for line in rest[:start])
    # Recognise the run as a footer block when EITHER:
    #  (a) it is ANCHORED by at least one strictly valid footer token
    #      (FOOTER_TOKEN_RE / BREAKING_FOOTER_RE) — this catches a footer glued to a
    #      body (B2) since a valid token still pins the block; OR
    #  (b) it sits in canonical FOOTER POSITION — a trailing block separated from the
    #      body by a blank line — in which case its footnote-like lines are validated
    #      by B1 even if malformed (e.g. a lone 'Reviewed by: X').
    # A run that is neither anchored nor blank-separated from a body is treated as
    # body prose and NOT isolated ("否则视为 body prose 不误判"), avoiding false
    # positives on ordinary body sentences that merely contain a ':' or '#'.
    in_footer_position = has_preceding_content and preceded_by_blank
    if not (anchored or in_footer_position):
        return [], False, []
    # When there is no preceding body, the footer sits right under the header; there is
    # no body to be glued to, so the leading-blank requirement is reported satisfied.
    if not has_preceding_content:
        return footer_block, True, continuation
    return footer_block, preceded_by_blank, continuation


def check_message(message: str, types=None) -> dict:
    """Rule/regex-derived compliance verdict for a commit message.

    Returns a JSON-serialisable dict. Every return carries a three-state
    `verdict` field. On a 'skipped' verdict `compliant` is null (non-boolean:
    skipped is neither compliant nor noncompliant); the legacy `compliant`
    boolean is preserved on every non-skipped path
    (compliant == (len(violations) == 0)):

      { "compliant": bool|null,     # true/false on non-skipped; null when skipped
        "verdict": str,             # 'compliant' | 'noncompliant' | 'skipped'
        "skip_reason": str,         # only present when verdict == 'skipped'
        "violations": [ {rule, message} ],
        "parsed": {...} }
    """
    types = types or DEFAULT_TYPES
    violations = []
    header, rest = _split_message(message)

    parsed = {
        "type": None,
        "scope": None,
        "breaking": False,
        "description": None,
    }

    # A3 merge/revert convention short-circuit — BEFORE any rule. A conventional git
    # merge commit or a git-default revert ('Revert "..."') is exempt by convention;
    # it is neither compliant nor noncompliant, so return a skipped verdict. A
    # deliberate conventional 'revert: undo x' (colon form) is NOT matched here
    # (REVERT_DEFAULT_RE is the quoted form only) and falls through to normal linting.
    if MERGE_RE.match(header):
        return {
            "compliant": None,
            "verdict": "skipped",
            "skip_reason": "merge-commit-convention",
            "violations": [],
            "parsed": parsed,
        }
    if REVERT_DEFAULT_RE.match(header):
        return {
            "compliant": None,
            "verdict": "skipped",
            "skip_reason": "revert-default-convention",
            "violations": [],
            "parsed": parsed,
        }

    if header.strip() == "":
        violations.append({"rule": "header-empty", "message": "Commit header must not be empty."})
        return {"compliant": False, "verdict": "noncompliant", "violations": violations, "parsed": parsed}

    m = HEADER_RE.match(header)
    if not m:
        violations.append({
            "rule": "header-format",
            "message": "Header must match '<type>[optional scope][!]: <description>' with a single ': ' separator.",
        })
        # Without a parseable header we cannot run the subject-level rules.
        return {"compliant": False, "verdict": "noncompliant", "violations": violations, "parsed": parsed}

    ctype = m.group("type")
    scope = m.group("scope")
    bang = m.group("bang") is not None
    description = m.group("description")

    parsed["type"] = ctype
    parsed["scope"] = scope
    parsed["breaking"] = bang or bool(BREAKING_FOOTER_RE.search("\n".join(rest)))
    parsed["description"] = description

    # type-enum (case-insensitive unit per Research1 F4).
    if ctype.lower() not in [t.lower() for t in types]:
        violations.append({
            "rule": "type-enum",
            "message": f"Type '{ctype}' is not in the allowed set: {', '.join(types)}.",
        })

    # type-case: lower-case (commitlint config-conventional type-case=lower-case, RF-2).
    # The type is matched case-insensitively for type-enum, but the convention is that
    # the type itself is written lower-case, so 'Feat'/'FIX' are flagged here.
    if ctype != ctype.lower():
        violations.append({
            "rule": "type-case",
            "message": f"Type '{ctype}' should be lower-case (type-case: lower-case).",
        })

    # subject-empty-never.
    if description.strip() == "":
        violations.append({"rule": "subject-empty", "message": "Description (subject) must not be empty."})
    else:
        # subject-case: lower-case (commitlint config-conventional default).
        first = description.strip()[0]
        if first.isalpha() and first.isupper():
            violations.append({
                "rule": "subject-case",
                "message": "Description should start lower-case (subject-case: lower-case).",
            })
        # subject-full-stop-never.
        if description.rstrip().endswith("."):
            violations.append({
                "rule": "subject-full-stop",
                "message": "Description must not end with a period '.'.",
            })

    # header-max-length: measured over the whole header line (RF-1 rename; the id now
    # matches what it measures — the full header, not just the description/subject).
    if len(header) > HEADER_MAX_LENGTH:
        violations.append({
            "rule": "header-max-length",
            "message": f"Header length {len(header)} exceeds {HEADER_MAX_LENGTH} characters.",
        })

    # blank-line-before-body: if there is content after the header, line[1] must be blank.
    if rest and rest[0].strip() != "":
        violations.append({
            "rule": "body-leading-blank",
            "message": "Body must begin one blank line after the description.",
        })

    # Footer-block analysis (A2 isolation + B1 footer-format + B2 footer-leading-blank).
    footer_lines, footer_preceded_by_blank, footer_continuation = _split_footer(rest)
    if footer_lines:
        # B2 footer-leading-blank: a footer block glued directly under the body (no
        # separating blank line) mirrors body-leading-blank in wording.
        if not footer_preceded_by_blank:
            violations.append({
                "rule": "footer-leading-blank",
                "message": "Footer must begin one blank line after the body.",
            })
        # B1 footer-format: each footer ENTRY-START line must match the strict token
        # grammar (BREAKING CHANGE, or '<Token>: <value>' / '<Token> #<ref>' with
        # hyphen-joined word tokens). A footnote-like line that fails the grammar
        # (e.g. 'Reviewed by: X' with an un-hyphenated space) is a footer-format
        # violation. Folded/wrapped CONTINUATION lines of a footer value are part of
        # the value (R2-1), not their own token line, so they are skipped here.
        for line, is_cont in zip(footer_lines, footer_continuation, strict=True):
            if is_cont:
                continue
            if FOOTER_TOKEN_RE.match(line) or BREAKING_FOOTER_RE.match(line):
                continue
            violations.append({
                "rule": "footer-format",
                "message": (
                    f"Footer line {line!r} is not a valid footer: use "
                    "'<token>: <value>' (hyphen-joined token, e.g. 'Reviewed-by: X') "
                    "or '<token> #<ref>' (e.g. 'Closes #123'), or a 'BREAKING CHANGE:' footer."
                ),
            })

    return {
        "compliant": len(violations) == 0,
        "verdict": "compliant" if len(violations) == 0 else "noncompliant",
        "violations": violations,
        "parsed": parsed,
    }


def generate_message(ctype: str, description: str, scope=None, body=None,
                     footer=None, breaking=False) -> str:
    """Assemble a Conventional-Commits-compliant message from parts."""
    header = ctype
    if scope:
        header += f"({scope})"
    if breaking:
        header += "!"
    header += f": {description}"

    parts = [header]
    if body:
        parts.append("")  # blank line before body
        parts.append(body)
    footer_lines = []
    if breaking and (not footer or "BREAKING CHANGE" not in footer):
        footer_lines.append(f"BREAKING CHANGE: {description}")
    if footer:
        footer_lines.append(footer)
    if footer_lines:
        parts.append("")  # blank line before footer
        parts.extend(footer_lines)
    return "\n".join(parts)


def explain_mapping() -> dict:
    """Explain commit-type -> SemVer mapping (deterministic table)."""
    return {
        "mapping": {
            "feat": "MINOR (backward-compatible new functionality)",
            "fix": "PATCH (backward-compatible bug fix)",
            "BREAKING CHANGE": "MAJOR (backward-incompatible change; any type)",
            "other_types": "no implicit SemVer bump unless BREAKING CHANGE is present",
        },
        "notes": [
            "MAJOR version zero (0.y.z) is initial development; anything MAY change.",
            "A BREAKING CHANGE is signalled by a 'BREAKING CHANGE:' footer (uppercase) or '!' before the ':' in the header.",
            "Types other than feat/fix (build, chore, ci, docs, perf, refactor, revert, style, test) do not, by themselves, trigger a release.",
            "Build metadata (X.Y.Z+meta) is IGNORED when determining precedence; a pre-release (X.Y.Z-alpha) has LOWER precedence than the associated normal version (1.0.0-alpha < 1.0.0).",
        ],
        "source": ["Conventional Commits 1.0.0", "Semantic Versioning 2.0.0"],
    }


def _emit(obj: dict, exit_code: int = 0) -> int:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return exit_code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic Conventional Commits helper/linter.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Lint a commit message for compliance.")
    p_check.add_argument("--message", required=True, help="The commit message to check.")

    p_gen = sub.add_parser("generate", help="Assemble a compliant commit message.")
    p_gen.add_argument("--type", required=True, dest="ctype")
    p_gen.add_argument("--description", required=True)
    p_gen.add_argument("--scope", default=None)
    p_gen.add_argument("--body", default=None)
    p_gen.add_argument("--footer", default=None)
    p_gen.add_argument("--breaking", action="store_true")

    sub.add_parser("explain", help="Explain type -> SemVer mapping.")

    args = parser.parse_args(argv)

    if args.command == "check":
        result = check_message(args.message)
        # Exit 0 always for check: the verdict is IN the JSON (compliant true/false).
        return _emit(result, 0)
    if args.command == "generate":
        msg = generate_message(
            args.ctype, args.description, scope=args.scope, body=args.body,
            footer=args.footer, breaking=args.breaking,
        )
        # Re-run check to prove the generated message is compliant (self-validation).
        verdict = check_message(msg)
        return _emit({"message": msg, "self_check": verdict}, 0)
    if args.command == "explain":
        return _emit(explain_mapping(), 0)

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
