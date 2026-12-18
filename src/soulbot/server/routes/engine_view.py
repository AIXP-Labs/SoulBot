"""Read-only Execute Engine view routes (B mode, 04 series doc 01 §6.3 / doc 09 §2.1).

The v7 engine renders every public block itself into ``<agent>/soulrun_aiap/
.execution_cache/<N>/_public/`` and keeps the run state in ``_index.json``. These routes let the
Web UI show that authoritative view next to the raw ACP stream instead of relying on the model
forwarding blocks verbatim. They never write, never accept client paths, and never read outside
the engine's cache directory of the named agent.
"""

from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from soulbot.engine_identity import cache_user_matches, host_cache_path_safe
from soulbot.engine_paths import ENGINE_DIRNAME, ENGINE_SOURCES, engine_directories, engine_source_id, program_directory
from soulbot.server.host_view_io import (
    HostViewResourceLimit, digest_prefix, has_view_budget, project_host_view, read_json_object,
    read_metadata, text_window, view_budget,
)

CACHE_DIRNAME = ".execution_cache"
PUBLIC_DIRNAME = "_public"
INDEX_FILE = "_index.json"
FINAL_FILE = "_final_user_answer.txt"
MAX_BLOCK_BYTES = 256 * 1024
MAX_RUNS = 200

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CACHE_RE = re.compile(r"^\d{1,9}$")
_BLOCK_RE = re.compile(r"^(?P<kind>plan|pause|prefix|node|menu|final_answer|evidence|ended)(?:\.(?P<ordinal>\d+))?(?:\.(?P<stem>.+?))?(?:\.v(?P<visit>\d+))?(?:\.(?P<digest>[0-9a-f]{64}))?\.txt$")
EVIDENCE_FILE = "_evidence.json"
EVIDENCE_TAIL = 40
_ACTIVE_STATES = ("RUNNING", "WAITING_USER")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _read_index(cache_dir: Path) -> dict | None:
    if not host_cache_path_safe(cache_dir.parent.parent, cache_dir / INDEX_FILE):
        return None
    try:
        path = cache_dir / INDEX_FILE
        # Actions/startup also share this legacy helper. Their execution
        # contracts are unchanged; only an HTTP projection owns this budget.
        data = json.loads(read_metadata(path).decode('utf-8') if has_view_budget() else path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _track(entry: dict) -> str:
    """Engine alpha.84 (04 series doc 176): main, sub and engine nodes never share a count."""
    return "engine" if entry.get("kind") == "engine" else "sub" if entry.get("parent") else "main"


def _track_counts(index: dict, catalog: list) -> dict[str, dict[str, int]]:
    """Per track: catalog entries planned so far and the distinct ones already committed (a revisit is still one node)."""
    entries = {str(c.get("name")): c for c in catalog if isinstance(c, dict) and c.get("name")}
    done = {str(c.get("name")) for c in (index.get("completed") or []) if isinstance(c, dict)}
    tracks = {name: {"planned": 0, "committed": 0} for name in ("main", "sub", "engine")}
    for name, entry in entries.items():
        tracks[_track(entry)]["planned"] += 1
        if name in done:
            tracks[_track(entry)]["committed"] += 1
    return tracks


def _timing(index: dict, nodes: dict) -> dict[str, Any]:
    """Run clock for the Web bar (doc 176 §2.1): the time the run waited for the human at gates is reported apart, so the
    client can show the running total without it - the same basis as the engine's closing accounting."""
    accounting = index.get("accounting") if isinstance(index.get("accounting"), dict) else {}
    waits = [v.get("human_wait_ms") for v in nodes.values() if isinstance(v, dict)]
    return {
        "started_at": index.get("started_at"),
        "ended_at": accounting.get("run_ended_at"),
        "wall_ms": accounting.get("wall_ms"),
        "human_wait_ms": sum(w for w in waits if isinstance(w, (int, float))),
    }


_STOP_STATE_CACHE: dict[str, Any] = {}
_STOP_STATE_LOCK = threading.RLock()


def _stop_state_for(engine_dir: Path):
    """alpha.104: the engine's own read-only stop module, loaded from THIS app's engine dir (several agents may carry
    different engine versions on one sys.path); None when the engine has no lib/stop_state.py."""
    path = program_directory(engine_dir) / "python_tools" / "lib" / "stop_state.py"
    key = str(path)
    with _STOP_STATE_LOCK:
        if key not in _STOP_STATE_CACHE:
            module = None
            if path.is_file():
                spec = importlib.util.spec_from_file_location(f"soulbot_engine_stop_state_{abs(hash(key))}", path)
                if spec and spec.loader:
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
            _STOP_STATE_CACHE[key] = module
        return _STOP_STATE_CACHE[key]


def _stop_status(engine_dir: Path, cache_dir: Path) -> dict:
    """lib.stop_state.stop_status of the run (a read; never writes); a closed shape when the engine has no stop support."""
    module = _stop_state_for(engine_dir)
    if module is None:
        return {"open": False, "stop_id": None, "state": None, "gate": None, "resolved": []}
    try:
        return module.stop_status(cache_dir)
    except HostViewResourceLimit:
        raise
    except Exception:  # noqa: BLE001 - a view never fails on the stop file
        return {"open": False, "stop_id": None, "state": None, "gate": None, "resolved": []}


def _supply_status(engine_dir: Path, cache_dir: Path) -> dict | None:
    """alpha.105 (doc 259 §1.1): lib.stop_state.supply_status of the run (a read; never writes) - the supply record incl.
    authorized_by and resume_mode; None when the run never lost its supply or the engine has no supply_status (alpha.104)."""
    module = _stop_state_for(engine_dir)
    if module is None or not hasattr(module, "supply_status"):
        return None
    try:
        return module.supply_status(cache_dir)
    except HostViewResourceLimit:
        raise
    except Exception:  # noqa: BLE001 - a view never fails on the supply record
        return None


def _resume_mode() -> bool | None:
    """alpha.105 (doc 259 §0.0): the switch as the engine's own reader parses it (prepare_cache.resume_interrupted_enabled, on sys.path since attach_engine_hooks); None without an engine."""
    try:
        return bool(importlib.import_module("prepare_cache").resume_interrupted_enabled())
    except HostViewResourceLimit:
        raise
    except Exception:  # noqa: BLE001 - a view never fails on the switch
        return None


# alpha.104: how a resolved stop question (lifecycle stops[].resolution.kind) is shown as a menu block's gate_state
_STOP_GATE_STATE = {"continue": "ANSWERED", "new_task": "ANSWERED", "end_run": "TERMINATED", "ended": "TERMINATED",
                    "run_terminal": "TERMINATED", "cancel_word": "TERMINATED"}


def _stop_gate_state(stop: dict | None, qid: str) -> str:
    s = stop or {}
    gate = s.get("gate") or {}
    if s.get("open") and s.get("state") == "GATED" and gate.get("question_id") == qid:
        return "WAITING_USER"
    for r in s.get("resolved") or []:
        if r.get("question_id") == qid:
            return _STOP_GATE_STATE.get(str(r.get("kind")), "RESOLVED")
    return "RESOLVED"


def _run_summary(cache_dir: Path, index: dict, stop: dict | None = None, *, supply: dict | None = None,
                 resume_mode: bool | None = None) -> dict[str, Any]:
    program = index.get("program") if isinstance(index.get("program"), dict) else {}
    gate = index.get("gate") if isinstance(index.get("gate"), dict) else {}
    nodes = index.get("nodes") if isinstance(index.get("nodes"), dict) else {}
    catalog = _all_catalog(index)
    s = stop or {}
    q = s.get("gate") or {}
    termination = index.get("run_termination")
    termination = ({k: termination.get(k) if isinstance(termination.get(k), str) else None for k in ("kind", "by", "at")}
                   if isinstance(termination, dict) and isinstance(termination.get("kind"), str) else None)
    return {
        "cache_name": cache_dir.name,
        "source_id": engine_source_id(cache_dir.parent.parent),
        "trace_id": index.get("trace_id"),
        "session_id": index.get("session_id"),
        "engine_version": index.get("engine_version"),
        "run_state": index.get("run_state"),
        "status": index.get("status"),
        "functional_execution_status": index.get("functional_execution_status"),
        "failure_code": index.get("failure_code"),
        "terminal_reason": index.get("terminal_reason"),
        "termination": termination,
        "started_at": index.get("started_at"),
        "updated_at": index.get("updated_at"),
        "user_language": index.get("user_language"),
        "program": {"name": program.get("name"), "entry_file": program.get("entry_file")},
        "route": (index.get("route") or {}).get("package") if isinstance(index.get("route"), dict) else None,
        "current": index.get("current"),
        "gate": {"state": gate.get("state"), "question_id": gate.get("question_id"), "node": gate.get("node")},
        # alpha.104 (doc 256 H4): a human Stop leaves the run RUNNING / WAITING_USER with an open stop record in the lifecycle
        "stopped": bool(s.get("open")),
        "stop": {"stop_id": s.get("stop_id"), "state": s.get("state"), "requested_at": s.get("requested_at"),
                 "question_id": (s.get("gate") or {}).get("question_id"), "gate_delivered": bool(s.get("gate_delivered"))} if s.get("open") else None,
        # alpha.105 (doc 259): the open question (any source) and the supply wait, as the engine's read module projects them
        "question": ({"question_id": q.get("question_id"), "source": q.get("source"), "state": q.get("state"), "delivered_at": q.get("delivered_at"),
                      "opened_at": q.get("opened_at"), "menu_file": f"menu.{q.get('question_id')}.txt"} if q and s.get("open") and s.get("state") == "GATED" else None),
        "supply": supply,
        "resume_mode": resume_mode,   # the switch NOW; supply.resume_mode is the switch when the record was written
        "timing": _timing(index, nodes),
        "counts": {
            "tracks": _track_counts(index, catalog),
            "catalog": len(catalog),
            "completed": len(index.get("completed") or []),
            "sub_nodes": sum(1 for c in catalog if isinstance(c, dict) and c.get("kind") == "sub"),
            "anomalies": len(index.get("anomalies_summary") or []),
            "degraded": sum(1 for v in nodes.values() if isinstance(v, dict) and v.get("status") == "DEGRADED"),
            "failed": sum(1 for v in nodes.values() if isinstance(v, dict) and v.get("status") == "FAILED"),
        },
    }


def _all_catalog(index: dict) -> list[dict]:
    active=index.get('catalog') if isinstance(index.get('catalog'),list) else []
    names={e.get('name') for e in active if isinstance(e,dict)}
    history=index.get('catalog_history') if isinstance(index.get('catalog_history'),dict) else {}
    return active+[e for n,e in history.items() if n not in names and isinstance(e,dict)]


def _catalog_view(index: dict) -> list[dict[str, Any]]:
    nodes = index.get("nodes") if isinstance(index.get("nodes"), dict) else {}
    out = []
    for entry in _all_catalog(index):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        node = nodes.get(name) if isinstance(name, str) else None
        if not isinstance(node, dict):
            node = {}
        out.append({
            "name": name, "kind": entry.get("kind"), "ordinal": entry.get("ordinal"), "parent": entry.get("parent"),
            "depth": entry.get("depth", 0), "status": node.get("status"), "elapsed_ms": node.get("elapsed_ms"),
            "active_elapsed_ms": node.get("active_elapsed_ms"), "logical_tool_calls": node.get("logical_tool_calls"),
            "sources_count": node.get("sources_count"), "module": (node.get("module") or {}).get("status") if isinstance(node.get("module"), dict) else None,
        })
    return out


def _classify(filename: str, catalog: list[dict]) -> dict[str, Any] | None:
    m = _BLOCK_RE.match(filename)
    if not m:
        return None
    kind, ordinal, stem, visit = m.group("kind"), m.group("ordinal"), m.group("stem") or "", m.group("visit")
    if kind == "prefix" and (ordinal is None or not stem or visit is None):
        return None
    if kind == "final_answer":
        kind = "final"
    elif kind == "node" and stem.startswith("sub."):
        kind, stem = "sub", stem[len("sub."):]
    question_id = None
    if kind == "pause":   # alpha.25 (doc 47): pause.NN.<Node>.<qid>.v<visit>.txt — the ⏸ mid-state node info of a gate pause
        node, _, question_id = stem.rpartition(".")
        node = node.removeprefix("sub.")
    node = stem if kind in ("plan", "prefix", "node", "sub") else node if kind == "pause" else ""
    if ordinal is not None:
        def stem_of(name):
            value=name.rsplit('/',1)[-1]
            if '/' in name:
                value='sub.'+value
            if len(value)>100:
                value=value[:88]+'-'+hashlib.sha256(name.encode()).hexdigest()[:8]
            return value.removeprefix('sub.')
        matches=[str(e['name']) for e in catalog if isinstance(e,dict) and e.get('name') and stem_of(str(e['name']))==node.removeprefix('sub.')]
        if len(matches)==1:
            node=matches[0]
    return {"kind": kind, "ordinal": int(ordinal) if ordinal is not None else None, "node": node or None,
            "visit": int(visit) if visit is not None else None, "question_id": stem if kind == "menu" else question_id or None}


# chronological rank inside one node ordinal: the plan is served, a gate may pause the node (mid-state info, then the
# menu), then the node commits
_KIND_ORDER = {"plan": 0, "pause": 1, "menu": 2, "prefix": 2.5, "node": 3, "sub": 3, "final": 9, "evidence": 10, "ended": 11}   # prefix is a partial report, not a terminal claim


def _canonical_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _ledger_errors(events: Any) -> list[str]:
    """Independent re-check of the engine's hash-chained _evidence.json (alpha.22 E2): sequence, prev_hash, entry_hash."""
    if not isinstance(events, list):
        return ["ledger must be an array"]
    errors: list[str] = []
    previous = "GENESIS"
    for expected, event in enumerate(events, start=1):
        label = f"events[{expected - 1}]"
        if not isinstance(event, dict):
            errors.append(f"{label} must be an object")
            continue
        if event.get("sequence") != expected:
            errors.append(f"{label} sequence mismatch")
        if event.get("prev_hash") != previous:
            errors.append(f"{label} prev_hash mismatch")
        if event.get("entry_hash") != _canonical_digest({k: v for k, v in event.items() if k != "entry_hash"}):
            errors.append(f"{label} entry_hash mismatch")
        previous = str(event.get("entry_hash") or "")
    return errors


def _evidence_view(cache_dir: Path, index: dict) -> dict[str, Any] | None:
    """The run's evidence ledger, re-verified here (never trusted from the engine's own accounting alone)."""
    path = cache_dir / EVIDENCE_FILE
    if not host_cache_path_safe(cache_dir.parent.parent, path):
        return None
    accounting = index.get("accounting") if isinstance(index.get("accounting"), dict) else {}
    summary = {k: v for k, v in accounting.items() if isinstance(k, str) and k.startswith("evidence_")}
    try:
        events = json.loads(read_metadata(path).decode('utf-8'))
    except (OSError, ValueError):
        return {"events_total": 0, "ok": False, "errors": ["_evidence.json unreadable"], "tail": [], "summary": summary}
    errors = _ledger_errors(events)
    tail: list[dict[str, Any]] = []
    if isinstance(events, list):
        for event in events[-EVIDENCE_TAIL:]:
            if not isinstance(event, dict):
                continue
            calls = event.get("tool_calls") if isinstance(event.get("tool_calls"), list) else []
            tail.append({
                "sequence": event.get("sequence"), "kind": event.get("kind"), "node": event.get("node"), "at": event.get("at"),
                "entry_hash": str(event.get("entry_hash") or ""), "question_id": event.get("question_id"), "status": event.get("status"),
                "tool_calls": len(calls), "process_verified": sum(1 for c in calls if isinstance(c, dict) and c.get("verified_by") == "engine"),
            })
    return {"events_total": len(events) if isinstance(events, list) else 0, "ok": not errors, "errors": errors[:8], "tail": tail, "summary": summary}
_GATE_STATE = {None: "WAITING_USER", "invalid_retry": "WAITING_USER", "chosen": "ANSWERED", "free_text": "ANSWERED",
               "cancel": "CANCELLED", "terminate": "TERMINATED"}


def _gate_index(index: dict, catalog: list[dict]) -> dict[str, dict[str, Any]]:
    """question_id -> {node, ordinal, gate_state} from the engine's gate history (latest entry per question wins)."""
    # block files number nodes 1-based by catalog position (plan.02.Start = catalog[1]); mirror that here
    ordinals = {str(e.get("name")): position + 1 for position, e in enumerate(catalog) if isinstance(e, dict) and e.get("name")}
    gate = index.get("gate") if isinstance(index.get("gate"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for entry in gate.get("history") or []:
        if not isinstance(entry, dict) or not entry.get("question_id"):
            continue
        node = entry.get("node")
        kind = entry.get("resolution_kind")
        out[str(entry["question_id"])] = {"node": node, "ordinal": ordinals.get(str(node)) if node else None,
                                          "gate_state": _GATE_STATE.get(kind, str(kind).upper())}
    return out


def _blocks(cache_dir: Path, catalog: list[dict], *, with_text: bool, gates: dict[str, dict[str, Any]] | None = None,
            stop: dict | None = None) -> list[dict[str, Any]]:
    public = cache_dir / PUBLIC_DIRNAME
    root = cache_dir.parent.parent
    if not host_cache_path_safe(root, public, directory=True):
        return []
    items: list[dict[str, Any]] = []
    budget = view_budget()

    def candidates():
        folders = [public]
        while folders:
            folder = folders.pop()
            if not host_cache_path_safe(root, folder, directory=True):
                continue
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        budget.entry()
                        path = Path(entry.path)
                        if entry.is_dir(follow_symlinks=False):
                            if host_cache_path_safe(root, path, directory=True):
                                folders.append(path)
                        elif folder == public or entry.name.endswith('.txt'):
                            yield path
            except OSError:
                continue

    for path in candidates():
        if not host_cache_path_safe(root, path):
            continue
        relative = path.relative_to(public).as_posix()
        if '/' in relative:
            m = re.fullmatch(r'pause\.(\d+)\.sub\.(.+)\.(q\d+-[A-Za-z0-9-]+)\.v(\d+)\.txt', relative)
            known = (gates or {}).get(m[3]) if m else None
            if not m or not known or not known.get('node'):
                continue
            try:
                gate_path=cache_dir/f'_gate.{m[3]}.json'
                if not host_cache_path_safe(root, gate_path):
                    continue
                rec = json.loads(read_metadata(gate_path))
                expected = str(known['node']).split('/', 1)[1]
                if (rec.get('node') != known['node'] or rec.get('visit') != int(m[4])
                        or m[2] != expected or not path.resolve().is_relative_to(public.resolve())):
                    continue
            except (OSError, ValueError, IndexError):
                continue
            meta = dict(kind='pause',ordinal=int(m[1]),node=known['node'],visit=int(m[4]),question_id=m[3])
        else:
            meta = _classify(path.name, catalog)
        if meta is None:
            continue
        budget.block()
        if meta["kind"] == "menu":
            qid = meta["question_id"] or ""
            if qid.startswith(("stop-", "supply-", "restart-")):   # alpha.104 / alpha.105: the stop, supply and restart questions live in the lifecycle, not in the gate history
                meta.update({"gate_state": _stop_gate_state(stop, qid), "node": (stop or {}).get("node"), "ordinal": None})
            else:
                known = (gates or {}).get(qid)
                meta.update(known or {"gate_state": "WAITING_USER"})
        try:
            required = ('⏸ WAITING_USER', f" {meta['node']} ", f"gate {meta['question_id']}") if '/' in relative else ()
            size, digest, prefix, info, header, contains_required = digest_prefix(path, MAX_BLOCK_BYTES, required_text=required)
        except OSError:
            continue
        if '/' in relative:
            if not contains_required:
                continue
        if meta['kind'] in ('plan','node','sub','pause'):
            identity=re.match(r'^[^\[]*\[[^\]]+\]\s+([^\s·━┈]+)',header)
            name=identity.group(1) if identity else None
            if name in {e.get('name') for e in catalog if isinstance(e,dict)}:
                meta['node']=name
        item = {"file": f"{PUBLIC_DIRNAME}/{relative}", **meta, "bytes": size, "sha256": digest,
                "mtime": _iso(info.st_mtime), "truncated": size > MAX_BLOCK_BYTES}
        if with_text:
            item["text"] = prefix.decode("utf-8", errors="replace")
        items.append(item)
    items.sort(key=lambda b: (b["ordinal"] if b["ordinal"] is not None else (10**6 if b["kind"] == "final" else 10**6 + 1 if b["kind"] == "evidence" else 10**6 + 2 if b["kind"] == "ended" else 10**5),
                              _KIND_ORDER.get(b["kind"], 5), b["visit"] or 0, b["mtime"], b["file"]))
    return items


def _etag(index: dict, blocks: list[dict], stop: dict | None = None, supply: dict | None = None, question: dict | None = None,
          resume_mode: bool | None = None) -> str:
    probe = (supply or {}).get("probe")
    next_probe_at = probe.get("next_at") if isinstance(probe, dict) else None
    material = json.dumps({"updated_at": index.get("updated_at"), "run_state": index.get("run_state"),
                           "stopped": bool((stop or {}).get("open")),   # alpha.104: the client refreshes when the stop state changes
                           # alpha.105: … and when the supply wait, its authorization source, the open question or the switch changes
                           "supply": (supply or {}).get("state"), "authorized_by": (supply or {}).get("authorized_by"),
                           "probe_next_at": next_probe_at if isinstance(next_probe_at, str) else None,
                           "question": bool(question), "resume_mode": resume_mode,
                           "blocks": [(b["file"], b["sha256"]) for b in blocks]}, sort_keys=True)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def _engine_storage_absent(agent_dir: Path) -> bool:
    """Only a plain agent directory with no engine entries is a fresh layout."""
    if not host_cache_path_safe(agent_dir, agent_dir, directory=True):
        return False
    for name in ENGINE_SOURCES:
        try:
            (agent_dir / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False  # A file or dangling link is not an absent directory.
    return True


def create_engine_view_router(*, agents_dir: Path | None, active_engine_dirs: dict[str, Path] | None = None, runtime=None) -> APIRouter:
    """Build the read-only engine view router bound to one agents directory."""
    router = APIRouter()
    root = Path(agents_dir).resolve() if agents_dir is not None else None

    async def users_for(app_name, user_id, session_id):
        # A standalone directory projector has no Host store. create_app always
        # provides runtime and proves legacy ownership against its actual store.
        return await runtime.engine_session_users(app_name, user_id, session_id) if runtime is not None else {user_id}

    def owned(cache, app_name, user_id, session_id, users):
        return cache_user_matches(cache, session_id, user_id, legacy_users=users,
                                  app_name=(runtime.cli_name or app_name) if runtime is not None else None,
                                  json_reader=read_json_object if has_view_budget() else None)

    def engine_dirs_for(app_name: str, *, allow_empty: bool = False) -> tuple[Path, ...]:
        if root is None:
            raise HTTPException(404, "agents directory is not configured")
        if not _NAME_RE.match(app_name):
            raise HTTPException(400, "Invalid app name")
        # Preserve the logical data-root component for the shared lstat guard.
        candidates = engine_directories(root / app_name)
        for candidate in candidates:
            try:
                candidate.relative_to(root)
            except ValueError:
                raise HTTPException(400, "Invalid app name") from None
        if not candidates and not (allow_empty and _engine_storage_absent(root / app_name)):
            raise HTTPException(404, f"no soulrun_aiap directory for app '{app_name}'")
        return candidates

    def cache_dir_for(app_name: str, cache_name: str, session_id: str, user_id: str, users, source_id: str | None = None, trace_id: str | None = None) -> Path:
        if not _CACHE_RE.match(cache_name):
            raise HTTPException(400, "Invalid cache name")
        if source_id is not None and source_id not in ENGINE_SOURCES.values():
            raise HTTPException(400, 'Invalid engine source identity')
        caches = [p / CACHE_DIRNAME / cache_name for p in engine_dirs_for(app_name)
                  if source_id is None or engine_source_id(p) == source_id]
        matches = [p for p in caches if host_cache_path_safe(p.parent.parent, p, directory=True)
                   and (_read_index(p) or {}).get('session_id') == session_id
                   and owned(p, app_name, user_id, session_id, users)
                   and (trace_id is None or (_read_index(p) or {}).get('trace_id') == trace_id)]
        if len(matches) > 1:
            raise HTTPException(409, 'Ambiguous historical cache identity; no record selected')
        if not matches:
            raise HTTPException(404, f"cache '{cache_name}' not found")
        return matches[0]

    def summary_for(app_name, cache_dir, index, stop, **details):
        row = _run_summary(cache_dir, index, stop, **details)
        row['read_only'] = (active_engine_dirs is not None
                            and active_engine_dirs.get(app_name) != cache_dir.parent.parent)
        return row

    def started_key(path):
        index = _read_index(path) or {}
        try:
            stamp = datetime.fromisoformat(str(index.get('started_at') or '').replace('Z', '+00:00'))
            at = stamp.timestamp() if stamp.tzinfo is not None else 0
        except (ValueError, OverflowError, OSError):
            at = 0
        return at, int(path.name), engine_source_id(path.parent.parent) or ''

    def entries(directory):
        try:
            with os.scandir(directory) as values:
                for entry in values:
                    view_budget().entry()
                    yield Path(entry.path)
        except OSError:
            return

    @router.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/runs")
    async def list_engine_runs(app_name: str, user_id: str, session_id: str, limit: int = Query(20, ge=1, le=MAX_RUNS)):
        """Engine runs of one session, newest first (heartbeat directories without an index are skipped)."""
        users = await users_for(app_name, user_id, session_id)

        def project():
            engines = engine_dirs_for(app_name, allow_empty=runtime is not None and users is not None and user_id in users)
            if not engines:
                return None  # Verify the entry agent in the Host store before returning an empty list.
            dirs = sorted((p for engine_dir in engines
                           if host_cache_path_safe(engine_dir, engine_dir / CACHE_DIRNAME, directory=True)
                           for p in entries(engine_dir / CACHE_DIRNAME)
                           if _CACHE_RE.match(p.name) and host_cache_path_safe(engine_dir, p, directory=True)),
                          key=started_key, reverse=True)
            out = []
            resume_mode = _resume_mode()
            for cache_dir in dirs:
                engine_dir = cache_dir.parent.parent
                index = _read_index(cache_dir)
                if index is None or index.get("session_id") != session_id or not owned(cache_dir, app_name, user_id, session_id, users):
                    continue
                out.append(summary_for(app_name, cache_dir, index, _stop_status(engine_dir, cache_dir),
                                        supply=_supply_status(engine_dir, cache_dir), resume_mode=resume_mode))
                if len(out) >= limit:
                    break
            return out

        runs = await project_host_view(project)
        if runs is not None:
            return runs
        session = await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
        if session.agent_name != app_name:
            raise HTTPException(404, f"Session '{session_id}' not found")
        return []

    @router.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/runs/{cache_name}/view")
    async def engine_run_view(app_name: str, user_id: str, session_id: str, cache_name: str, since: str | None = Query(None, max_length=64),
                        source_id: str | None = Query(None, max_length=32), trace_id: str | None = Query(None, min_length=1, max_length=128)):
        """The authoritative view of one run: index projection + ordered public blocks (text omitted when unchanged since `since`)."""
        users = await users_for(app_name, user_id, session_id)

        def project():
            cache_dir = cache_dir_for(app_name, cache_name, session_id, user_id, users, source_id, trace_id)
            index = _read_index(cache_dir)
            if index is None:
                raise HTTPException(404, f"cache '{cache_name}' has no readable index")
            if index.get("session_id") != session_id:
                raise HTTPException(404, f"cache '{cache_name}' does not belong to session")
            catalog = _all_catalog(index)
            engine_dir = cache_dir.parent.parent
            stop = _stop_status(engine_dir, cache_dir)
            supply = _supply_status(engine_dir, cache_dir)
            resume_mode = _resume_mode()
            blocks = _blocks(cache_dir, catalog, with_text=True, gates=_gate_index(index, catalog), stop=stop)
            summary = summary_for(app_name, cache_dir, index, stop, supply=supply, resume_mode=resume_mode)
            etag = _etag(index, blocks, stop, supply, summary.get("question"), resume_mode)
            etag = hashlib.sha256(f"{summary['source_id']}:{index.get('trace_id')}:{etag}".encode()).hexdigest()[:16]
            server_time = _iso(datetime.now(tz=timezone.utc).timestamp())
            if since and since == etag:
                return {"etag": etag, "unchanged": True, "active": index.get("run_state") in _ACTIVE_STATES, "server_time": server_time}
            final_path = cache_dir / FINAL_FILE
            final_answer = None
            if host_cache_path_safe(cache_dir.parent.parent, final_path):
                try:
                    final_answer = text_window(final_path, 0, MAX_BLOCK_BYTES, translate_newlines=True)[0]
                except (OSError, UnicodeError):
                    final_answer = None
            return {
                "etag": etag, "unchanged": False, "active": index.get("run_state") in _ACTIVE_STATES, "server_time": server_time,
                "run": summary,
                "catalog": _catalog_view(index),
                "accounting": index.get("accounting"),
                "anomalies": [a for a in (index.get("anomalies_summary") or []) if isinstance(a, dict)][-200:],
                "call_stack": index.get("call_stack") or [],
                "blocks": blocks,
                "final_answer": final_answer,
                "evidence": _evidence_view(cache_dir, index),
            }

        return await project_host_view(project)

    @router.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/runs/{cache_name}/reports/{digest}")
    async def execution_report_page(app_name: str, user_id: str, session_id: str, cache_name: str, digest: str,
                              offset: int = Query(0, ge=0), limit: int = Query(16384, ge=1, le=32768),
                              source_id: str | None = Query(None, max_length=32), trace_id: str | None = Query(None, min_length=1, max_length=128)):
        if not _CACHE_RE.fullmatch(cache_name) or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise HTTPException(400, 'Invalid execution report identity')
        users = await users_for(app_name, user_id, session_id)

        def project():
            engines = engine_dirs_for(app_name)
            if not any((p / CACHE_DIRNAME / cache_name).exists() for p in engines):
                return dict(status='CACHE_EXPIRED', text=None, complete=False)
            cache_dir = cache_dir_for(app_name, cache_name, session_id, user_id, users, source_id, trace_id)
            engine_dir = cache_dir.parent.parent
            if not host_cache_path_safe(engine_dir, cache_dir, directory=True):
                raise HTTPException(403, 'Unsafe execution cache')
            index = _read_index(cache_dir)
            if not index or index.get('session_id') != session_id:
                raise HTTPException(404, 'Report does not belong to this session')
            meta = None
            for path in entries(cache_dir):
                if not fnmatch.fnmatch(path.name, '*.Engine.execute-report*.json') or not host_cache_path_safe(engine_dir, path):
                    continue
                try:
                    raw = read_metadata(path)
                    record = json.loads(raw)
                    if not isinstance(record, dict):
                        continue
                    node = record.get('node')
                    visit = record.get('visit')
                    key = node if visit == 1 else f'{node}@v{visit}'
                    if node != 'Engine.execute-report' or hashlib.sha256(raw).hexdigest() != (index.get('nodes', {}).get(key) or {}).get('cache_sha256'):
                        continue
                    last = (record.get('continuations') or [record])[-1]
                    item = last.get('machine', {}).get('execution_report')
                    if item and item.get('full_sha256') == digest:
                        meta = item
                        break
                except (OSError, ValueError, TypeError, AttributeError, KeyError):
                    continue
            if meta is None:
                return dict(status='REPORT_UNBOUND', text=None, complete=False)
            path = cache_dir / '_reports' / f'sha256-{digest}.txt'
            if not host_cache_path_safe(engine_dir, path, missing=True):
                raise HTTPException(403, 'Unsafe report path')
            if not path.is_file():
                return dict(status='REPORT_FILE_MISSING', text=None, complete=False)
            try:
                view_budget().block()
                text, total, actual_digest = text_window(path, offset, limit)
                if actual_digest != digest:
                    return dict(status='REPORT_DIGEST_MISMATCH', text=None, complete=False)
            except (OSError, UnicodeError):
                return dict(status='REPORT_UNREADABLE', text=None, complete=False)
            if offset > total:
                raise HTTPException(400, 'Report offset exceeds its length')
            end = min(total, offset + limit)
            return dict(status='OK', text=text, offset=offset, next_offset=end,
                        total_chars=total, complete=end == total, sha256=digest)

        return await project_host_view(project)

    return router


__all__ = ["create_engine_view_router", "ENGINE_DIRNAME", "CACHE_DIRNAME", "PUBLIC_DIRNAME"]
