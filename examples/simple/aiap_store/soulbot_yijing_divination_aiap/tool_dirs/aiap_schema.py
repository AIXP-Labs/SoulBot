#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aiap_schema.py — AISOP 结构自检工具 (AISOP structural self-check)

PURPOSE
    Validate a .aisop.json file against the AIAP V1.0.0 structural contract
    deterministically, so ValidateStep can take a real measurement instead of
    falling back to the `fallback_cognitive` path (deferred advisory OBS-R3,
    landed as C7 in v1.22.0).

    The distinction matters: `fallback_cognitive` means "no tool was available,
    so a language model eyeballed the file". That is not a schema check and it is
    not reproducible. This tool gives the same answer every time, and a human can
    re-run it.

WHAT IT CHECKS
    R1  Top-level shape        — a 2-element array: [ {role: system}, {role: user} ].
    R2  Required system fields — protocol, id, version, trust_level, loading_mode,
                                 tools, system_prompt, fractal_exempt, output_mode,
                                 json_schema (AIAP_Protocol REQUIRED set).
    R3  Type masks             — version matches ^\\d+\\.\\d+\\.\\d+$, trust_level is an
                                 int 0..4, loading_mode in {normal, node, lite},
                                 token_estimate is a string when present,
                                 tools is a list, fractal_exempt is a bool OR a
                                 non-empty justification string.

                                 On fractal_exempt: a first draft of this tool
                                 required a bool and reported BLOCKING against every
                                 program it was run on. Measurement settled it —
                                 all 13 AIAP programs in this workspace carry a
                                 justification string ("11 functional nodes in 1
                                 sub_mermaid ..."), which is strictly more useful
                                 than a bare true/false because it records the node
                                 accounting behind the exemption. The convention was
                                 right and the rule was wrong, so the rule changed.
                                 An empty string is still a finding: that is a claim
                                 with no justification behind it.
    R4  User block             — instruction, aisop, functions all present;
                                 aisop.main exists and is a non-empty string.
    R5  Mermaid <-> functions  — every Mermaid node id has a function of that name
                                 (phantoms) and every function appears as a Mermaid
                                 node (orphans). Start/endNode terminals excluded.
    R6  [ASSERT] Required      — every step text containing "[ASSERT]" also carries a
                                 "Required:" clause. Advisory (never fails the run).
    R7  Version self-labels    — any "v<semver>" embedded in name/summary/description
                                 agrees with system.version. Advisory.

INTERFACE
    python aiap_schema.py <file.aisop.json> [--json] [--strict]

    Reads exactly the one file named on the command line. Writes no files, opens
    no network connection, and imports nothing outside the standard library.

EXIT CODES AND DIAGNOSTICS
    0  PASS      — no blocking finding (advisories may still be reported).
    1  FINDINGS  — at least one blocking finding (R1-R5), or, with --strict, at
                   least one advisory finding (R6-R7).
    2  usage     — bad arguments, unreadable path, or invalid JSON.
    3  internal  — anything else. Never a bare traceback.

    Non-zero exits from 2 and 3 write one machine-readable line to stderr:

        aiap_schema: {"error": {"code": <int>, "kind": "<usage|internal>",
                      "message": "<text>", "exception": "<ClassName|null>"}}

    Findings themselves are a RESULT, not an error: they go to stdout (human table,
    or a JSON report with --json) so the caller can record them.

SECURITY CONSTRAINTS
    - Pure standard library only: json, argparse, sys, re, pathlib.
    - READ-ONLY. Zero file writes, zero network, zero subprocess.
    - Reads only the single path given on the command line; no directory walking,
      no glob, no traversal.
"""

import argparse
import json
import pathlib
import re
import sys

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
SELF_LABEL_RE = re.compile(r"v(\d+\.\d+\.\d+)")

REQUIRED_SYSTEM_FIELDS = (
    "protocol",
    "id",
    "version",
    "trust_level",
    "loading_mode",
    "tools",
    "system_prompt",
    "fractal_exempt",
    "output_mode",
    "json_schema",
)

LOADING_MODES = ("normal", "node", "lite")

# Mermaid terminals that legitimately have no same-named function.
MERMAID_TERMINALS = ("endNode", "End", "start", "Stop")

# Sub-graph entry/exit markers: a node id whose job is to name where a sub-mermaid
# begins or ends, the way 'Start' does in main. Convention observed in soulbot_chat
# (DispatchEntry, PostProcessEntry) and the AIAP_Standard library (SubEnd).
_ENTRY_MARKER_RE = re.compile(r"(Entry|Start|Begin|SubEnd|Exit)$")

BLOCKING = "BLOCKING"
ADVISORY = "ADVISORY"


def _diagnose(message, code, exception=None):
    """Write one machine-readable diagnostic line to stderr; return the exit code.

    stdout is reserved for the report, so a diagnostic never lands there. A broken
    stderr must not mask the original failure, so the write is best-effort.
    """
    payload = {
        "error": {
            "code": code,
            "kind": "usage" if code == EXIT_USAGE else "internal",
            "message": str(message),
            "exception": type(exception).__name__ if exception is not None else None,
        }
    }
    try:
        sys.stderr.write("aiap_schema: " + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - never let diagnostics hide the real error
        pass
    return code


def _finding(rule, severity, message, where=None):
    return {"rule": rule, "severity": severity, "message": message, "where": where}


def _mermaid_node_ids(graph):
    """Extract node identifiers from a Mermaid flowchart.

    Deliberately conservative: an identifier is only recognised where Mermaid
    itself requires one — immediately before a shape opener, or on either side of
    an edge. Guessing beyond that would invent phantom nodes and produce findings
    that are artefacts of this parser rather than of the file.
    """
    ids = set()
    if not isinstance(graph, str):
        return ids
    for raw_line in graph.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("%%") or line.startswith("graph ") or line.startswith("flowchart "):
            continue
        # strip edge labels: -->|text| and -- text -->
        line = re.sub(r"\|[^|]*\|", "|", line)
        line = re.sub(r"--\s+[^->]+\s+-->", "-->", line)
        # a declaration: Id[label] / Id{label} / Id((label)) / Id([label]) / Id>label]
        for m in re.finditer(r"([A-Za-z_][A-Za-z0-9_.]*)\s*[\[\{\(>]", line):
            ids.add(m.group(1))
        # bare ids on either side of an arrow
        for part in re.split(r"-{2,}>|==+>|-\.->", line):
            token = part.strip().strip("|").strip()
            token = re.sub(r"[\[\{\(>].*$", "", token).strip()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", token):
                ids.add(token)
    return ids


def validate(doc):
    """Return (findings, facts). Never raises for a structurally odd document."""
    findings = []
    facts = {}

    # ---- R1 top-level shape
    if not isinstance(doc, list) or len(doc) != 2:
        findings.append(_finding(
            "R1", BLOCKING,
            "An .aisop.json must be a 2-element array [system_block, user_block]; got %s of length %s."
            % (type(doc).__name__, len(doc) if isinstance(doc, list) else "n/a"),
        ))
        return findings, facts

    sys_block, user_block = doc[0], doc[1]
    for label, block, expected_role in (("system", sys_block, "system"), ("user", user_block, "user")):
        if not isinstance(block, dict) or "content" not in block:
            findings.append(_finding("R1", BLOCKING,
                                     "The %s block must be an object carrying a 'content' key." % label))
            return findings, facts
        if block.get("role") != expected_role:
            findings.append(_finding("R1", BLOCKING,
                                     "The %s block declares role=%r; expected %r."
                                     % (label, block.get("role"), expected_role)))

    sysc = sys_block["content"]
    userc = user_block["content"]
    if not isinstance(sysc, dict) or not isinstance(userc, dict):
        findings.append(_finding("R1", BLOCKING, "Both 'content' values must be objects."))
        return findings, facts

    facts["id"] = sysc.get("id")
    facts["version"] = sysc.get("version")
    facts["trust_level"] = sysc.get("trust_level")
    facts["loading_mode"] = sysc.get("loading_mode")

    # ---- R2 required system fields
    missing = [f for f in REQUIRED_SYSTEM_FIELDS if f not in sysc]
    for f in missing:
        findings.append(_finding("R2", BLOCKING,
                                 "Required system field %r is absent." % f,
                                 "system.content.%s" % f))
    facts["required_fields_present"] = len(REQUIRED_SYSTEM_FIELDS) - len(missing)
    facts["required_fields_total"] = len(REQUIRED_SYSTEM_FIELDS)

    # ---- R3 type masks
    version = sysc.get("version")
    if version is not None and not (isinstance(version, str) and SEMVER_RE.match(version)):
        findings.append(_finding("R3", BLOCKING,
                                 "version must be a string matching MAJOR.MINOR.PATCH; got %r." % (version,),
                                 "system.content.version"))
    tl = sysc.get("trust_level")
    if tl is not None and not (isinstance(tl, int) and not isinstance(tl, bool) and 0 <= tl <= 4):
        findings.append(_finding("R3", BLOCKING,
                                 "trust_level must be an integer 0..4; got %r." % (tl,),
                                 "system.content.trust_level"))
    lm = sysc.get("loading_mode")
    if lm is not None and lm not in LOADING_MODES:
        findings.append(_finding("R3", BLOCKING,
                                 "loading_mode must be one of %s; got %r." % (list(LOADING_MODES), lm),
                                 "system.content.loading_mode"))
    if "token_estimate" in sysc and not isinstance(sysc["token_estimate"], str):
        findings.append(_finding("R3", BLOCKING,
                                 "token_estimate must be a string; got %s."
                                 % type(sysc["token_estimate"]).__name__,
                                 "system.content.token_estimate"))
    if "fractal_exempt" in sysc:
        fe = sysc["fractal_exempt"]
        # Three forms are in real use across this workspace and all three are valid:
        #   bool                                  — the bare protocol form
        #   non-empty justification string        — 13/13 top-level programs
        #   {enabled, node_count, reason} object  — soulbot_chat leaf modules
        # Only an empty claim is a finding.
        if isinstance(fe, bool):
            pass
        elif isinstance(fe, str):
            if not fe.strip():
                findings.append(_finding("R3", BLOCKING,
                                         "fractal_exempt is an empty string — an exemption asserted "
                                         "with no justification behind it.",
                                         "system.content.fractal_exempt"))
        elif isinstance(fe, dict):
            if not fe:
                findings.append(_finding("R3", BLOCKING,
                                         "fractal_exempt is an empty object — an exemption asserted "
                                         "with no justification behind it.",
                                         "system.content.fractal_exempt"))
        else:
            findings.append(_finding("R3", BLOCKING,
                                     "fractal_exempt must be a boolean, a non-empty justification "
                                     "string, or a justification object; got %s."
                                     % type(fe).__name__,
                                     "system.content.fractal_exempt"))
    if "tools" in sysc and not isinstance(sysc["tools"], list):
        findings.append(_finding("R3", BLOCKING,
                                 "tools must be a list; got %s." % type(sysc["tools"]).__name__,
                                 "system.content.tools"))

    # ---- R4 user block
    for key in ("instruction", "aisop", "functions"):
        if key not in userc:
            findings.append(_finding("R4", BLOCKING,
                                     "Required user field %r is absent." % key,
                                     "user.content.%s" % key))
    aisop = userc.get("aisop")
    functions = userc.get("functions")
    if aisop is not None and not isinstance(aisop, dict):
        findings.append(_finding("R4", BLOCKING, "aisop must be an object of named graphs.",
                                 "user.content.aisop"))
        aisop = None
    if functions is not None and not isinstance(functions, dict):
        findings.append(_finding("R4", BLOCKING, "functions must be an object of named functions.",
                                 "user.content.functions"))
        functions = None
    if isinstance(aisop, dict):
        main = aisop.get("main")
        if not (isinstance(main, str) and main.strip()):
            findings.append(_finding("R4", BLOCKING, "aisop.main must be a non-empty string.",
                                     "user.content.aisop.main"))
    facts["function_count"] = len(functions) if isinstance(functions, dict) else None
    facts["graph_count"] = len(aisop) if isinstance(aisop, dict) else None

    # ---- R5 Mermaid <-> functions sync
    if isinstance(aisop, dict) and isinstance(functions, dict):
        declared = set(functions)
        node_ids = set()
        for graph in aisop.values():
            node_ids |= _mermaid_node_ids(graph)
        node_ids -= set(MERMAID_TERMINALS)
        phantoms = sorted(node_ids - declared)
        orphans = sorted(declared - node_ids)
        for p in phantoms:
            # A sub-graph's entry marker names the graph's entry point, exactly as
            # 'Start' does in main. Measured in soulbot_chat (DispatchEntry,
            # PostProcessEntry) and in the AIAP_Standard library (SubEnd). Reporting
            # these as hard phantoms would make the tool fire on correct programs, so
            # they are reported as advisory instead of suppressed: the reviewer still
            # sees them, but they do not block.
            entry_marker = _ENTRY_MARKER_RE.search(p) is not None
            findings.append(_finding(
                "R5", ADVISORY if entry_marker else BLOCKING,
                "Mermaid node %r has no function of that name%s."
                % (p, " — looks like a sub-graph entry/exit marker rather than a real phantom"
                   if entry_marker else " (phantom)"),
                "user.content.aisop",
            ))
        for o in orphans:
            findings.append(_finding("R5", BLOCKING,
                                     "Function %r appears in no Mermaid graph (orphan)." % o,
                                     "user.content.functions.%s" % o))
        facts["mermaid_nodes"] = len(node_ids)
        facts["phantoms"] = len([p for p in phantoms if not _ENTRY_MARKER_RE.search(p)])
        facts["entry_markers"] = len([p for p in phantoms if _ENTRY_MARKER_RE.search(p)])
        facts["orphans"] = len(orphans)

    # ---- R6 [ASSERT] Required clauses (advisory)
    if isinstance(functions, dict):
        bare = []
        for fname, fbody in functions.items():
            if not isinstance(fbody, dict):
                continue
            for step, text in fbody.items():
                if isinstance(text, str) and "[ASSERT]" in text and "Required:" not in text:
                    bare.append("%s.%s" % (fname, step))
        for b in bare:
            findings.append(_finding("R6", ADVISORY,
                                     "[ASSERT] without a 'Required:' clause — the assertion states "
                                     "that a predecessor ran but not what data it must have produced.",
                                     "user.content.functions.%s" % b))
        facts["assert_without_required"] = len(bare)

    # ---- R7 version self-labels (advisory)
    if isinstance(version, str):
        stale = []
        for field in ("name", "summary", "description"):
            val = sysc.get(field)
            if not isinstance(val, str):
                continue
            for m in SELF_LABEL_RE.finditer(val):
                if m.group(1) != version:
                    stale.append((field, m.group(1)))
        # only the name field is an unambiguous self-label; summary/description may
        # legitimately mention an older version when describing when a feature landed.
        for field, found in stale:
            sev = BLOCKING if field == "name" else ADVISORY
            findings.append(_finding(
                "R7", sev,
                "system.content.%s embeds version label v%s while system.version is %s."
                % (field, found, version),
                "system.content.%s" % field,
            ))
        facts["stale_self_labels"] = len(stale)

    return findings, facts


def render_text(path, findings, facts):
    blocking = [f for f in findings if f["severity"] == BLOCKING]
    advisory = [f for f in findings if f["severity"] == ADVISORY]
    out = []
    out.append("aiap_schema %s" % path)
    out.append("  id=%s  version=%s  trust_level=%s  loading_mode=%s"
               % (facts.get("id"), facts.get("version"), facts.get("trust_level"),
                  facts.get("loading_mode")))
    if facts.get("required_fields_total"):
        out.append("  required system fields: %s/%s"
                   % (facts.get("required_fields_present"), facts.get("required_fields_total")))
    if facts.get("function_count") is not None:
        out.append("  functions=%s  mermaid_nodes=%s  phantoms=%s  orphans=%s"
                   % (facts.get("function_count"), facts.get("mermaid_nodes"),
                      facts.get("phantoms"), facts.get("orphans")))
    out.append("  BLOCKING=%d  ADVISORY=%d" % (len(blocking), len(advisory)))
    for f in blocking + advisory:
        out.append("  [%s][%s] %s%s"
                   % (f["rule"], f["severity"], f["message"],
                      ("  <- %s" % f["where"]) if f["where"] else ""))
    if not findings:
        out.append("  PASS — no findings.")
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Validate a .aisop.json against the AIAP V1.0.0 structural contract."
    )
    parser.add_argument("path", help="Path to the .aisop.json file to validate.")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="Emit a JSON report instead of a human-readable table.")
    parser.add_argument("--strict", action="store_true",
                        help="Treat advisory findings (R6, R7) as blocking for the exit code.")
    args = parser.parse_args(argv)

    try:
        path = pathlib.Path(args.path)
        if not path.is_file():
            return _diagnose("not a readable file: %s" % args.path, EXIT_USAGE)
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return _diagnose("cannot read %s: %s" % (args.path, exc), EXIT_USAGE, exc)
    except UnicodeDecodeError as exc:
        return _diagnose("%s is not valid UTF-8: %s" % (args.path, exc), EXIT_USAGE, exc)

    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _diagnose("%s is not valid JSON: %s" % (args.path, exc), EXIT_USAGE, exc)

    try:
        findings, facts = validate(doc)
    except Exception as exc:  # noqa: BLE001 - classify, never leak a traceback
        return _diagnose("validation failed: %s" % exc, EXIT_INTERNAL, exc)

    blocking = [f for f in findings if f["severity"] == BLOCKING]
    advisory = [f for f in findings if f["severity"] == ADVISORY]

    try:
        if args.as_json:
            report = {
                "file": str(path),
                "status": "PASS" if not blocking and not (args.strict and advisory) else "FINDINGS",
                "facts": facts,
                "blocking_count": len(blocking),
                "advisory_count": len(advisory),
                "findings": findings,
            }
            sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(render_text(str(path), findings, facts))
        sys.stdout.write("\n")
        sys.stdout.flush()
    except BrokenPipeError as exc:
        return _diagnose("stdout closed before the report was delivered", EXIT_INTERNAL, exc)
    except Exception as exc:  # noqa: BLE001
        return _diagnose("failed to write report: %s" % exc, EXIT_INTERNAL, exc)

    if blocking or (args.strict and advisory):
        return EXIT_FINDINGS
    return EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        sys.exit(_diagnose("interrupted", EXIT_INTERNAL))
    except Exception as exc:  # noqa: BLE001
        sys.exit(_diagnose("unhandled internal error: %s" % exc, EXIT_INTERNAL, exc))
