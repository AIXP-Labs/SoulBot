#!/usr/bin/env python3
"""
resolve_target.py - Deterministic Evolution Target Resolution + Sovereignty Guard

Purpose (B-4, sovereignty-class):
  Replace the LLM-inferred "AUTHORITATIVE TARGET RESOLUTION" prose rule
  (PipelineStart step1(b), B1 v2.30.0) with a deterministic tool, because the
  prose rule ("NEVER fall back to _index.target as evolution target") has been
  repeatedly ignored by the sub-agent (cache/105: "would have modified the LIVE
  runner"), violating the target != runner invariant.

Responsibility:
  1. READ the run's authoritative operands. Under the v7 engine (a cache
     directory that carries _run_input.json and an _index.json whose
     engine_version starts with "7.") they are _run_input.json: user_message
     (the original user request, recorded by the host), routed.dir (the
     executor / runner) and registry_roots (the program roots the engine
     scanned). Under the v6 engine they are _index.json: user_message, target
     (the runner) and workspace_dir (legacy path, unchanged).
  2. Deterministically extract the explicit evolution target from user_message
     (absolute-path regex first, then '{name}_aiap' name match).
  3. Resolve the extracted target to the actual AISOP directory on disk.
  4. SOVEREIGNTY GUARD: if the resolved target's realpath collapses onto the
     runner's realpath WHILE user_message named a DIFFERENT explicit path
     (user named another target but it landed on the runner) -> HARD_FAIL,
     exit 1 status=OPERAND_AMBIGUITY, do NOT write target. If user_message's
     explicit path IS the runner (legitimate engine-style self-evolution, where
     target == runner) -> ALLOW.
  5. v6: write authoritative _index.target_aiap_dir + pipeline_context.creator_directory
     (PipelineStart / DependencyCheck consume these directly; no LLM inference).
     v7 (doc 13, 2026-09-06): NEVER write _index.json (it is engine-owned and
     schema-closed); print target_aiap_dir + creator_directory and the node
     carries target_aiap_dir in its node-commit payload field target_aiap_dir
     (merged into the index identity group by the engine) and in
     output.pipeline_context.

Scope discipline (sovereignty toolset class — pure stdlib helper):
  - Pure Python stdlib only (argparse, json, os, re, sys). No network, no LLM.
  - READ everything; under v6 WRITE ONLY the _index.json target fields
    (target_aiap_dir, pipeline_context.target_aiap_dir, pipeline_context.creator_directory);
    under v7 WRITE NOTHING.
  - NEVER touches *.aisop.json, AIAP.md, agent_card.json, quality_baseline.json,
    or any governance / snapshot file.

Usage:
    python resolve_target.py --cache_dir <path>
    python resolve_target.py --cache_dir <path> --dry-run
    python resolve_target.py --cache_dir <path> --chosen <aiap_store_program_dir>
        (NEEDS_INTENT_JUDGMENT follow-up: write the upstream-chosen aiap_store
         program as target — tool validates it is inside aiap_store first)

Options:
    --dry-run   Resolve + run sovereignty guard, print the resolution, but do
                NOT write _index.json. Read-only mode for verification reuse.

Target resolution (2026-06-14 spec):
    1. Absolute path/dir in user_message -> VALIDATE it exists on disk -> use.
       A non-existent absolute path is REJECTED (no parent-exists fake-path).
    2. No absolute path -> search ONLY the program roots (v7: the engine's
       registry_roots; v6: aiap_store found by a bounded walk-up from
       workspace_dir) - NEVER the runner workspace_dir or any other directory.
       Exact '{name}_aiap' match in a root -> use (deterministic python strong
       match). 0 or >1 matches -> emit the root candidate set for upstream LLM
       intent judgment (confidence > 80% -> use; <= 80% -> find related
       programs and ask the user).

Exit codes:
    0 = SUCCESS (target resolved + sovereignty guard passed; v6: _index written
        unless --dry-run; v7: nothing written, index_written=false)
    1 = FAILURE — one of:
          OPERAND_AMBIGUITY     (user named other target but it lands on runner)
          NONEXISTENT_TARGET    (explicit absolute path does not exist on disk)
          NO_TARGET_IN_MESSAGE  (nothing parseable AND no aiap_store found)
          CHOSEN_NOT_FOUND      (--chosen path is not an existing directory)
          CHOSEN_OUTSIDE_AIAP_STORE (--chosen is not inside aiap_store)
          INDEX_NOT_FOUND       (_index.json / _run_input.json missing/unreadable)
    2 = NEEDS_INTENT_JUDGMENT (no abs path + no exact aiap_store name; the
        aiap_store candidate set is returned for upstream LLM intent judgment /
        user choice — NEVER auto-defaults to the runner)

Output: JSON to stdout: {status, engine, operand_source, target_aiap_dir, creator_directory,
        source, registry_roots, index_written, carry, ...}.
"""

import argparse
import json
import os
import re
import sys


def _realpath(p):
    """Normalized real path for robust same-directory comparison.

    Lowercases the drive letter region on Windows so that 'D:\\...' and 'd:/...'
    compare equal; normalizes separators and case-folds for case-insensitive
    filesystems (Windows). On POSIX this is a no-op beyond realpath.
    """
    if not p:
        return ""
    rp = os.path.realpath(os.path.abspath(p))
    rp = os.path.normcase(rp)
    return rp


def _aisop_dir_of(path):
    """Given a path that may point at a file (e.g. main.aisop.json) or a
    directory, return the containing AISOP program directory.

    A path to a .aisop.json file -> its parent directory (by suffix, regardless
    of on-disk existence, so the sovereignty comparison is robust even when the
    runner file is missing). Any other existing file -> its parent directory.
    A directory path -> itself.
    """
    if not path:
        return ""
    # Strip a *.aisop.json operand to its containing dir by suffix — independent
    # of whether the file currently exists on disk (robust runner comparison).
    base = os.path.basename(path)
    if base.endswith(".aisop.json"):
        return os.path.dirname(path)
    if os.path.isfile(path):
        return os.path.dirname(path)
    return path


# Absolute-path regex: Windows drive paths (D:\... or D:/...) and POSIX (/...).
# Captures contiguous path-like runs; trailing punctuation is stripped later.
# The character class [^\s'"，,；;。、：！？（）【】《》「」]+ is a single (non-nested) quantifier — it is
# linear-time-safe and NOT subject to catastrophic backtracking / ReDoS (RF-3,
# Tier1 arxiv 1301.0849 + CVE-2026-40319). stdlib re has no RE2 backend, so the
# regex itself is kept deliberately simple AND the matched input is length-capped
# below (see _PATH_SCAN_CAP) to bound worst-case scan cost over attacker-
# influenceable free-text user_message.
_WIN_ABS_RE = re.compile(r'[A-Za-z]:[\\/][^\s\'"，,:；;。、：！？（）【】《》「」]+')
_POSIX_ABS_RE = re.compile(r'(?<![A-Za-z0-9_\-.~])/[^\s\'"，,:；;。、：！？（）【】《》「」]+')
# '{name}_aiap' bare-name token (no path separators), e.g. soulbot_aiap_creator_evolution_aiap
# --- per-creator constants: the ONLY lines that differ between the three creators' copies of this
# tool (AIAP / AINP / AISP creators, Engine v7 doc 14). Everything below them is shared verbatim.
NAME_SUFFIX = "_aiap"                          # bare-name token suffix of this creator's products
STORE_NAME_DEFAULT = "aiap_store"              # store directory found by a bounded walk-up (v6: from workspace_dir; v7: from the runner)
CHOSEN_OUTSIDE_CODE = "CHOSEN_OUTSIDE_AIAP_STORE"   # --chosen outside every search root

_NAME_RE = re.compile(r'(?<![A-Za-z0-9_\-])([A-Za-z0-9][A-Za-z0-9_\-]*' + re.escape(NAME_SUFFIX) + r')(?![A-Za-z0-9_\-])')
_NAME_AIAP_RE = _NAME_RE   # historical alias

# RF-3 length cap (LEVEL_C additive hardening): cap how much of the free-text
# user_message is fed to the path/name regexes. An evolution target path appears
# in the FIRST operand line of the request; capping the scan window bounds the
# worst-case regex cost on a long, attacker-influenceable user_message while
# still covering every realistic target reference. Generous (8192) so multi-line
# directive blocks whose target lives at the top are unaffected.
_PATH_SCAN_CAP = 8192


def _cap(text):
    """Return at most the first _PATH_SCAN_CAP chars of text (RF-3 length cap).

    Bounds the regex scan window over free-text user_message to keep matching
    linear-time-safe regardless of input length. Non-string / empty -> ''.
    """
    if not text:
        return ""
    return text[:_PATH_SCAN_CAP]


def _strip_trailing(p):
    """Strip trailing path separators and stray punctuation from an extracted path."""
    return p.rstrip('\\/ \t\r\n.,;:，。；：、')


def _find_store(workspace_dir, store_name=None):
    """Locate the store directory (STORE_NAME_DEFAULT unless --store-name) via a bounded walk-up from workspace_dir.

    Spec (2026-06-14): when no explicit absolute path is given, the evolution
    target is searched ONLY inside aiap_store — never the runner workspace_dir or
    any other directory. Returns the absolute aiap_store path, or None if none is
    found within the bounded walk-up.
    """
    anc = workspace_dir
    store_name = store_name or STORE_NAME_DEFAULT
    for _ in range(6):  # bounded walk-up
        if not anc:
            break
        store = os.path.join(anc, store_name)
        if os.path.isdir(store):
            return os.path.abspath(store)
        parent = os.path.dirname(anc)
        if parent == anc:
            break
        anc = parent
    return None


def _enumerate_aiap_store_candidates(roots):
    """List every '{name}_aiap' program in the given root(s) with its agent_card
    name/description, for upstream LLM intent judgment. READ-ONLY.

    `roots` is one directory (v6 aiap_store) or a list of directories (v7
    registry_roots). Returns a list of {dir, path, name, description}.
    agent_card name/description (often Chinese) let the upstream judge match
    cross-language user intent.
    """
    out = []
    for root in _as_roots(roots):
        out.extend(_enumerate_one_root(root))
    return out


def _as_roots(roots):
    if not roots:
        return []
    if isinstance(roots, str):
        return [roots]
    return [r for r in roots if r]


def _enumerate_one_root(aiap_store):
    out = []
    if not aiap_store or not os.path.isdir(aiap_store):
        return out
    for entry in sorted(os.listdir(aiap_store)):
        d = os.path.join(aiap_store, entry)
        if not (entry.endswith("_aiap") and os.path.isdir(d)):
            continue
        name, desc = "", ""
        ac = os.path.join(d, "agent_card.json")
        if os.path.isfile(ac):
            try:
                with open(ac, "r", encoding="utf-8") as f:
                    data = json.load(f)
                name = data.get("name") or ""
                desc = data.get("description") or ""
            except Exception:
                pass
        out.append({
            "dir": entry,
            "path": os.path.abspath(d),
            "name": name,
            "description": desc,
        })
    return out


def extract_target_from_message(user_message, roots, store_name=None, runner=None):
    """Two-tuple (resolved_aisop_dir, source) - the pre-doc-14 public shape kept for callers and tests;
    see extract_target_details for the full triple (third positional stays store_name for the AINP variant)."""
    return extract_target_details(user_message, roots, store_name=store_name, runner=runner)[:2]


def extract_target_details(user_message, roots, store_name=None, runner=None):
    """Deterministically extract the explicit evolution target from user_message.

    Resolution order (matches B1 v2.30.0 prose, now deterministic):
      (1) Absolute path in user_message that resolves to an AISOP directory.
      (2) '{name}_aiap' bare name -> exact directory match inside `roots`
          (v7: the engine's registry_roots list; v6: the aiap_store directory
          found from workspace_dir - pass the store path, or the workspace_dir
          for backward compatibility).

    Returns a triple (resolved_aisop_dir, source, extra) where source is one of
    'explicit_abs_path' | 'name_scan' | 'abs_nonexistent' | None, and extra is a dict
    {twins, runner_named_bare, excluded_runner_candidate} describing the bare-name scan
    (doc 14: twins = basenames found in more than one search root, first root wins;
    runner_named_bare = the runner itself was one of several bare-name hits and was
    dropped so the remaining single hit is the target - D6). resolved_aisop_dir is
    None when no explicit target can be parsed.
    """
    extra = {"twins": [], "runner_named_bare": False, "excluded_runner_candidate": None}
    if not user_message:
        return None, None, extra

    # RF-3: cap the scan window over the free-text message before running any
    # regex (linear-time-safe bound; the target operand is always near the top).
    scan_text = _cap(user_message)

    # (1) Absolute path candidates. Prefer ones that contain '_aiap' or that
    # resolve to an existing directory / .aisop.json file.
    candidates = []
    for m in _WIN_ABS_RE.finditer(scan_text):
        candidates.append(m.group(0))
    for m in _POSIX_ABS_RE.finditer(scan_text):
        candidates.append(m.group(0))

    # Only TRUE absolute paths count as an explicit-path operand. A relative
    # fragment (e.g. free text caught with full-width parens like 'render_claim
    # （…）') must NEVER be abspath()'d into a CWD-relative target — that was the
    # fake-path fail-open (residual ②, 2026-06-14). Bare '{name}_aiap' names are
    # handled by the aiap_store search below, not here.
    abs_candidates = []
    for raw in candidates:
        cand = _strip_trailing(raw)
        if not cand or not os.path.isabs(cand):
            continue
        abs_candidates.append((cand, _aisop_dir_of(cand)))

    abs_miss = False
    if abs_candidates:
        # Q2 (2026-06-14): an explicit absolute path MUST validate as an EXISTING
        # directory on disk. '_aiap'-named existing dirs first, then any existing.
        for cand, aisop_dir in abs_candidates:
            if (NAME_SUFFIX in os.path.basename(cand) or NAME_SUFFIX in os.path.basename(aisop_dir)) and os.path.isdir(aisop_dir):
                return os.path.abspath(aisop_dir), "explicit_abs_path", extra
        for cand, aisop_dir in abs_candidates:
            if os.path.isdir(aisop_dir):
                return os.path.abspath(aisop_dir), "explicit_abs_path", extra
        # Absolute path(s) given but NONE exist: NOT a valid explicit target.
        # doc 333 tier-fallthrough law (DEF-A058F2472894A2F3): a first-tier
        # misparse has no terminal authority - the deterministic tier-2
        # aiap_store exact-name search still runs; only when it also fails does
        # the run stop as NONEXISTENT_TARGET (fail-closed belongs to
        # no-tier-resolves). NEVER accept a non-existent path because its
        # parent exists (parent-only fake-path fail-open stays removed).
        abs_miss = True

    # (2) No absolute path operand. Per spec (2026-06-14): the target is searched
    # ONLY in aiap_store — NEVER the runner workspace_dir or any other directory
    # (unless the user gave an explicit absolute path/dir, handled above). This
    # enforces sovereignty (a bare name can never resolve onto the runner) AND
    # scopes intent judgment to the aiap_store program set.
    search_roots = _search_roots(roots, runner, store_name)
    if not search_roots:
        return (None, "abs_nonexistent", extra) if abs_miss else (None, None, extra)
    # python STRONG match (混合, deterministic first): an exact '{name}' + NAME_SUFFIX dir
    # that lives in one of the roots and is named in the message. Roots are searched in
    # order and each basename is taken from the FIRST root it appears in (registry root
    # before store twin); later duplicates are recorded as twins, never as ambiguity.
    names = []
    for m in _NAME_RE.finditer(scan_text):
        nm = m.group(1)
        if nm not in names:
            names.append(nm)
    matched = []   # [(basename, path)] in root order, one entry per basename
    for root in search_roots:
        for nm in names:
            cand = os.path.join(root, nm)
            if not os.path.isdir(cand):
                continue
            if any(b == nm for b, _ in matched):
                if nm not in extra["twins"]:
                    extra["twins"].append(nm)
                continue
            matched.append((nm, os.path.abspath(cand)))
    # D6 (doc 14): the user named the runner AND other program(s) by bare name, e.g.
    # "use <creator> to evolve <target>". The runner is the executor operand, never the
    # target of that sentence: drop it; if exactly one hit remains it is the target.
    runner_rp = _realpath(_aisop_dir_of(runner)) if runner else ""
    if len(matched) > 1 and runner_rp:
        non_runner = [(b, c) for b, c in matched if _realpath(c) != runner_rp]
        if len(non_runner) == 1 and len(non_runner) < len(matched):
            extra["runner_named_bare"] = True
            extra["excluded_runner_candidate"] = [c for b, c in matched if _realpath(c) == runner_rp][0]
            return non_runner[0][1], "name_scan", extra
    if len(matched) == 1:
        return matched[0][1], "name_scan", extra
    # 0 or >1 exact matches -> NO deterministic strong match. With a tier-1
    # miss on record the honest terminal answer stays NONEXISTENT_TARGET;
    # otherwise defer to upstream LLM intent judgment over the aiap_store
    # candidate set (main() emits NEEDS_INTENT_JUDGMENT with the list).
    return (None, "abs_nonexistent", extra) if abs_miss else (None, None, extra)


def _search_roots(roots, runner=None, store_name=None):
    """The ordered list of directories a bare '{name}' + NAME_SUFFIX operand is searched in.

    v7 (doc 14 §1.2): the engine's registry_roots (existing ones, in the given order) FIRST, then the
    store located by the bounded walk-up from the runner directory (if any and not already listed).
    Registry roots come first so a runtime package wins over its store twin (same basename in both).
    v6 compatibility: a single string is the workspace_dir and only the store found from it is used."""
    if isinstance(roots, str):
        store = _find_store(roots, store_name)
        return [store] if store else []
    out = [os.path.abspath(r) for r in _as_roots(roots) if os.path.isdir(r)]
    store = _find_store(runner, store_name) if runner else None
    if store and _realpath(store) not in {_realpath(r) for r in out}:
        out.append(store)
    return out


def _store_root(roots, runner=None, store_name=None):
    """The store directory that _search_roots appended (or None)."""
    if isinstance(roots, str):
        return _find_store(roots, store_name)
    return _find_store(runner, store_name) if runner else None


def load_operands(cache_dir):
    """The run's authoritative operands and the engine generation they come from.

    v7 (doc 13): _run_input.json + _index.json engine_version 7.x ->
      {"engine": "v7", "operand_source": "_run_input.json", "user_message", "runner", "roots": [...]}
    v6: _index.json -> {"engine": "v6", "operand_source": "_index.json", "user_message", "runner",
      "roots": workspace_dir (string; aiap_store located by walk-up), "index_data", "index_path"}
    """
    index_data, index_path = load_index(cache_dir)
    run_input_path = os.path.join(cache_dir, "_run_input.json")
    engine_version = str(index_data.get("engine_version") or "")
    if os.path.isfile(run_input_path):
        with open(run_input_path, "r", encoding="utf-8") as f:
            run_input = json.load(f)
        routed = run_input.get("routed") or {}
        roots = [r for r in (run_input.get("registry_roots") or []) if isinstance(r, str)]
        if not roots:
            roots = sorted({os.path.dirname(s["dir"]) for s in (run_input.get("snapshot") or []) if isinstance(s, dict) and s.get("dir")})
        return {
            "engine": "v7", "operand_source": "_run_input.json",
            "user_message": run_input.get("user_message") or "",
            "runner": routed.get("dir") or "",
            "roots": roots,
            "index_data": index_data, "index_path": index_path,
        }
    return {
        "engine": "v6", "operand_source": "_index.json",
        "user_message": index_data.get("user_message") or index_data.get("initial_user_message") or "",
        "runner": index_data.get("target") or "",
        "roots": (index_data.get("workspace") or index_data.get("workspace_dir")
                  or (index_data.get("pipeline_context") or {}).get("workspace_dir") or ""),
        "index_data": index_data, "index_path": index_path,
    }


def load_index(cache_dir):
    """Read _index.json from cache_dir. Returns (data, path) or raises."""
    index_path = os.path.join(cache_dir, "_index.json")
    if not os.path.isfile(index_path):
        raise FileNotFoundError(index_path)
    with open(index_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data, index_path


def write_index_targets(index_path, index_data, target_aiap_dir):
    """Write ONLY the target fields back to _index.json via atomic .tmp+rename.

    Writes:
      - _index.target_aiap_dir
      - _index.pipeline_context.target_aiap_dir
      - _index.pipeline_context.creator_directory
    Preserves everything else verbatim.
    """
    index_data["target_aiap_dir"] = target_aiap_dir
    pc = index_data.get("pipeline_context")
    if not isinstance(pc, dict):
        # DEF-C369: an absent pipeline_context silently dropped both fields;
        # create it so the success JSON and _index never diverge.
        pc = {}
        index_data["pipeline_context"] = pc
    pc["target_aiap_dir"] = target_aiap_dir
    # DEF-5630: creator_directory names the creator RUNNING this tool - the
    # parent of tool_dirs/ - never the package being evolved.
    pc["creator_directory"] = os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )
    tmp_path = index_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="") as f:
        json.dump(index_data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp_path, index_path)


def _utf8_stdout():
    # The JSON report is printed with ensure_ascii=False (candidate names/descriptions are often Chinese).
    # On a Windows console whose locale encoding is GBK that print raised UnicodeEncodeError and the
    # caller saw an empty report (found by the engine's test_creator_boundary.py, 2026-09-06).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main():
    _utf8_stdout()
    parser = argparse.ArgumentParser(
        description="Deterministic evolution target resolution + sovereignty guard "
                    "(target != runner operand integrity)."
    )
    parser.add_argument(
        "--cache_dir",
        required=True,
        help="Absolute path to the execution cache directory containing _index.json",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Resolve + run sovereignty guard and print result, but do NOT write "
             "_index.json. Read-only mode for verification reuse.",
    )
    parser.add_argument(
        "--chosen",
        default=None,
        help="Absolute path of the aiap_store program selected by UPSTREAM intent "
             "judgment (the NEEDS_INTENT_JUDGMENT follow-up: confidence > 80%, or a "
             "user pick). The tool VALIDATES it is an EXISTING directory INSIDE "
             "aiap_store (NEVER the runner / any other dir), runs the sovereignty "
             "guard, then writes the target — so the tool stays the SOLE AUTHORITY "
             "for the target write even on the intent-judgment path.",
    )
    parser.add_argument(
        "--store-name",
        default=None,
        help="Name of the store directory searched (bounded walk-up; v6: from workspace_dir, v7: from the "
             "runner directory, appended AFTER the engine's registry_roots). Default: " + STORE_NAME_DEFAULT + ".",
    )
    args = parser.parse_args()

    cache_dir = os.path.abspath(args.cache_dir)
    dry_run = args.dry_run
    store_name = args.store_name or STORE_NAME_DEFAULT

    creator_directory = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    report = {
        "status": "SUCCESS",
        "cache_dir": cache_dir,
        "mode": "dry_run" if dry_run else "resolve_and_write",
        "engine": None,
        "operand_source": None,
        "target_aiap_dir": None,
        "creator_directory": None,
        "source": None,
        "runner": None,
        "registry_roots": [],
        "search_roots": [],
        "store_root": None,
        "store_name": store_name,
        "twins": [],
        "runner_named_bare": False,
        "excluded_runner_candidate": None,
    }

    # Step 1: Load the run's operands (v7: _run_input.json; v6: _index.json)
    try:
        operands = load_operands(cache_dir)
    except Exception as e:
        report["status"] = "INDEX_NOT_FOUND"
        report["error"] = f"Cannot read the run's operands: {e}"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(1)

    user_message = operands["user_message"]
    runner_target = operands["runner"]
    roots = operands["roots"]
    index_data, index_path = operands["index_data"], operands["index_path"]
    v7 = operands["engine"] == "v7"
    if v7:
        dry_run = True   # doc 13: the v7 index is engine-owned; this tool never writes it
        report["mode"] = "resolve_v7_print_only"
        report["index_written"] = False   # every v7 outcome, not only SUCCESS
    report["engine"] = operands["engine"]
    report["operand_source"] = operands["operand_source"]
    report["registry_roots"] = [os.path.abspath(r) for r in _as_roots(roots) if os.path.isdir(r)] if not isinstance(roots, str) else []
    report["search_roots"] = _search_roots(roots, runner_target, store_name)
    report["store_root"] = _store_root(roots, runner_target, store_name)
    report["runner"] = runner_target

    # Step 2: UPSTREAM-CHOSEN target (NEEDS_INTENT_JUDGMENT follow-up) OR
    # deterministic extraction from user_message. --chosen keeps the tool the SOLE
    # AUTHORITY for the write: it validates the path is an EXISTING dir INSIDE
    # aiap_store (never the runner / any other dir) before writing.
    if args.chosen:
        chosen = os.path.abspath(args.chosen)
        search_roots = _search_roots(roots, runner_target, store_name)
        if not os.path.isdir(chosen):
            report["status"] = "CHOSEN_NOT_FOUND"
            report["error"] = f"--chosen path does not exist as a directory: {chosen}"
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(1)
        chosen_rp = _realpath(chosen)
        inside = False
        for root in search_roots:
            root_rp = _realpath(root)
            if root_rp and (chosen_rp == root_rp or chosen_rp.startswith(root_rp + os.sep)):
                inside = True
                break
        if not inside:
            report["status"] = CHOSEN_OUTSIDE_CODE
            report["error"] = (
                "--chosen must be a program directory INSIDE a search root (v7: registry_roots + store; v6: the store) "
                "(sovereignty: never the runner or any other directory)."
            )
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(1)
        resolved_dir, source = chosen, "intent_chosen"
    else:
        resolved_dir, source, extra = extract_target_details(user_message, roots, store_name=store_name, runner=runner_target)
        report["twins"] = extra["twins"]
        report["runner_named_bare"] = extra["runner_named_bare"]
        report["excluded_runner_candidate"] = extra["excluded_runner_candidate"]

    # Q2 (2026-06-14): explicit absolute path given but it does NOT exist on disk
    # -> fail-closed. NEVER accept a non-existent path (old parent-exists fake-path
    # fail-open removed). Surface for user adjudication.
    if source == "abs_nonexistent":
        report["status"] = "NONEXISTENT_TARGET"
        report["error"] = (
            "Explicit absolute path operand does not exist on disk. The target must "
            "be a validated EXISTING directory — refusing a non-existent path. "
            "Escalate to user."
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(1)

    if resolved_dir is None:
        search_roots = _search_roots(roots, runner_target, store_name)
        if not search_roots:
            # QR2 (2026-06-15): no absolute path AND no aiap_store directory found
            # to search -> nothing to resolve, and nothing to judge intent over.
            # Emit NO_TARGET_IN_MESSAGE (the docstring exit-1 status) instead of
            # NEEDS_INTENT_JUDGMENT over an EMPTY candidate set. NEVER default to
            # the runner -> escalate to user.
            report["status"] = "NO_TARGET_IN_MESSAGE"
            report["error"] = (
                "No absolute path operand and no aiap_store directory found to "
                "search — cannot resolve an evolution target. NEVER default to the "
                "runner — escalate to user."
            )
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(1)
        # aiap_store exists but no absolute path + no deterministic strong name
        # match -> hand the aiap_store candidate set to upstream LLM intent
        # judgment (混合: python strong-match first, LLM semantic when none;
        # confidence > 80% -> use, <= 80% -> find related programs and ask user).
        # Candidates come ONLY from aiap_store. NEVER default to the runner.
        report["status"] = "NEEDS_INTENT_JUDGMENT"
        report["aiap_store"] = search_roots[0] if len(search_roots) == 1 else search_roots
        report["candidates"] = _enumerate_aiap_store_candidates(search_roots)
        report["error"] = (
            "No absolute path and no exact '{name}_aiap' match. Deferring to upstream "
            "intent judgment over aiap_store candidates (confidence > 80% -> use; "
            "<= 80% -> find related programs and ask the user). NEVER default to runner."
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(2)

    report["source"] = source
    # Step 3: resolved_dir is already a validated EXISTING aisop directory
    # (explicit_abs_path or aiap_store name_scan) — no further existence check.
    target_abs = os.path.abspath(resolved_dir)
    report["target_aiap_dir"] = target_abs
    # DEF-5630: creator_directory names the creator RUNNING this tool (the parent of
    # tool_dirs/), never the package being evolved (the v6 report contradicted its
    # own index write here; doc 13 aligns the report with the write).
    report["creator_directory"] = creator_directory

    # Step 4: SOVEREIGNTY GUARD (target != runner operand integrity).
    runner_aisop_dir = _aisop_dir_of(runner_target)
    target_rp = _realpath(target_abs)
    runner_rp = _realpath(runner_aisop_dir)
    lands_on_runner = bool(runner_rp) and (target_rp == runner_rp)

    # Did the user_message explicitly name the runner itself? If so, target==runner
    # is legitimate engine-style self-evolution and MUST be allowed.
    user_named_runner = False
    if runner_rp:
        runner_scan_text = _cap(user_message)  # RF-3 length cap (same bound)
        for m in _WIN_ABS_RE.finditer(runner_scan_text):
            if _realpath(_aisop_dir_of(_strip_trailing(m.group(0)))) == runner_rp:
                user_named_runner = True
                break
        if not user_named_runner:
            for m in _POSIX_ABS_RE.finditer(runner_scan_text):
                if _realpath(_aisop_dir_of(_strip_trailing(m.group(0)))) == runner_rp:
                    user_named_runner = True
                    break

    report["lands_on_runner"] = lands_on_runner
    report["user_named_runner"] = user_named_runner

    if lands_on_runner and not user_named_runner:
        # User named a DIFFERENT explicit target, yet it collapsed onto the runner.
        # HARD_FAIL — do NOT write target; surface for user adjudication.
        report["status"] = "OPERAND_AMBIGUITY"
        report["error"] = (
            "SOVEREIGNTY GUARD: resolved target realpath == runner realpath, but "
            "user_message named a different explicit target. Refusing to default the "
            "operand onto the runner (target != runner). Escalate to user."
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(1)
    # else: either target != runner (normal), or user explicitly named the runner
    # (legitimate engine-style self-evolution) -> ALLOW.

    # Step 5: v6 only - write authoritative target fields to _index.json (unless dry-run).
    # v7 (doc 13): the index is engine-owned; the node carries the result instead.
    if v7:
        report["index_written"] = False
        report["carry"] = {
            "target_aiap_dir": target_abs,
            "creator_directory": creator_directory,
            "note": ("v7 engine: put target_aiap_dir into the node-commit payload field target_aiap_dir "
                     "(the engine merges it into the index identity group) and into output.pipeline_context; "
                     "this tool wrote nothing."),
        }
    elif not dry_run:
        try:
            write_index_targets(index_path, index_data, target_abs)
            report["index_written"] = True
        except Exception as e:
            report["status"] = "FAILURE"
            report["error"] = f"Failed to write _index.json target fields: {e}"
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(1)
    else:
        report["index_written"] = False

    print(json.dumps(report, indent=2, ensure_ascii=False))
    sys.exit(0)


if __name__ == "__main__":
    main()
