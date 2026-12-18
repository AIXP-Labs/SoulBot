"""Synchronous Codex access to one active web run. No shell or path from the model."""

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import stat
import tempfile
import threading
from concurrent.futures import Future
from contextlib import contextmanager
from types import MappingProxyType
from pathlib import Path
from soulacp import PermissionRequest, PermissionDecision
from mcp.types import TextContent

from .acp_tool_bridge import ACPToolBridge, ACPToolSpec, _MCP_REQUEST_REF
from .codex_request_binding import execution_frame, checked_context
from ..engine_identity import cache_user_matches, current_owner, host_cache_path_safe

TOOL = "soulrun_command"
SERVER = "soulbot_host_tools"
BASE = ("next-node", "node-commit", "program", "engine-node", "page")
_POLICY = {}
_POLICY_LOCK = threading.Lock()


@contextmanager
def package_policy(agent_dir, factory):
    """Host-side install only. Never import scripts discovered by the model or a package."""
    root = Path(agent_dir).resolve(strict=True)
    with _POLICY_LOCK:
        check(root not in _POLICY, "ambiguous_policy")
        _POLICY[root] = factory
    try:
        yield
    finally:
        with _POLICY_LOCK:
            del _POLICY[root]


def digest(b):
    return hashlib.sha256(b).hexdigest()


def audit(**row):
    """Optional observation hook. Never include raw arguments, messages or credentials."""


def check(cond, code):
    if not cond:
        raise ValueError(code)


def flat(v):
    if type(v) in (MappingProxyType, dict):
        check(all(type(x) is str for x in v), "key_type")
        return {k: flat(t) for k, t in v.items()}
    if type(v) in (list, tuple):
        return [flat(x) for x in v]
    check(type(v) in (str, int, bool, float, type(None)), "value_type")
    return v


def enc(v):
    return json.dumps(flat(v), allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def command(a, n, issued, seen, more):
    check(type(a) is dict and type(a.get("op")) is str, "op")
    op = a["op"]

    def keys(*req, opts=()):
        check(set(req) <= set(a) - {"op"} <= set(req) | set(opts), "keys")

    def simple(x):
        return type(x) is str and re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9./_#:@-]{0,250}", x) and ".." not in x

    if op == "page":
        keys("offset", "sha256")
        check(more and more[:2] == (a["sha256"], a["offset"]) and type(a["offset"]) is int, "page")
        return
    check(not more, "unread_page")
    if not seen:
        check(op == "next-node" and len(a) == 1, "first")
    if op == "next-node":
        keys(
            opts=(
                "read_input_ref",
                "read_program_contract",
                "contract",
                "read_report_context",
                "context_sha256",
                "input_field",
                "input_path",
                "offset",
                "limit",
            )
        )
        readers = set(a) & {"read_input_ref", "read_program_contract", "contract", "read_report_context"}
        check(len(a) == 1 or len(readers) == 1, "reader")
        for x in readers:
            check(
                type(a[x]) is str and a[x] and a[x] in issued and not a[x].startswith("-") and len(a[x]) <= 4096,
                "ref",
            )
        if "input_field" in a:
            check(
                "read_input_ref" in a
                and a["input_field"]
                in ("output", "vars", "user_summary", "user_messages", "source_support", "output_mapping_error"),
                "input_field",
            )
        if "input_path" in a:
            check("read_input_ref" in a and re.fullmatch(r"[\w.\[\]-]{1,200}", a["input_path"]), "input_path")
        if "context_sha256" in a:
            check(
                "read_report_context" in a
                and a["context_sha256"] in issued
                and re.fullmatch("[a-f0-9]{64}", a["context_sha256"]),
                "context",
            )
    elif op == "node-commit":
        keys("payload", opts=("node",))
        v = a["payload"]
        check(
            type(v) is dict
            and type(v.get("schema_version")) is int
            and v["schema_version"] == 1
            and v.get("node") == a.get("node", n) == n
            and "payload" not in v
            and "cache_dir" not in v,
            "node",
        )
    elif op == "program":
        keys(opts=("node", "field", "doc", "offset", "limit"))
        check(n != "Router.match" and not ("node" in a and "field" in a), "program")
        for x in ("node", "field", "doc"):
            if x in a:
                check(simple(a[x]), "name")
        if "limit" in a or "offset" in a:
            check("field" in a, "field")
    elif op == "engine-node":
        keys("node")
        check(simple(a["node"]) and a["node"] in issued, "engine_node")
    else:
        raise ValueError("not_listed")
    for key, minimum in [("offset", 0), ("limit", 1)]:
        if key in a:
            check(type(a[key]) is int and minimum <= a[key] <= (12000 if key == "limit" else 10000000), "range")


PAGE_CHARS = 25500


def page_text(text):
    """Avoid a tiny third page of pretty-printed JSON. Keep exact literals and the CLI suffix."""
    if len(text) <= PAGE_CHARS * 2 or not text.startswith("{"):
        return text
    try:
        _, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return text
    return re.sub(r'"(?:[^"\\]|\\.)*"|[ \r\n\t]+',
                  lambda m: m[0] if m[0].startswith('"') else "", text[:end]) + text[end:]


def required_group(txt, cache):
    from soulrun import _slim

    try:
        body = txt.lstrip()
        reply, end = json.JSONDecoder().raw_decode(body)
    except ValueError:
        return None
    if not isinstance(reply, dict):
        return None
    plan = reply.get("next_plan") or reply
    if not isinstance(plan, dict):
        return None
    node = plan.get("node")
    if not isinstance(node, dict) or not isinstance(node.get("name"), str):
        return None
    suffix = body[end:].replace(chr(13) + chr(10), chr(10)).strip()
    for key in _slim.groups_for(reply):
        if suffix == _slim.not_printed([key], cache).strip():
            return node["name"], key
    return None


def spec(policy):
    extra = list(policy.ops) if policy else []
    check(not set(extra).intersection(BASE) and len(extra) == len(set(extra)), "operation_conflict")
    desc = (
        "Synchronous local SoulRun CLI, already bound to this web run, cache and agent; no shell. Start with op=next-node alone. "
        "op=node-commit sends the complete current node payload via --payload-stdin. "
        "Its next_plan is the next served node. op=program, engine-node or next-node readers use underscore names for CLI options. "
        "Check every reply, including op=page, for a CLI STDOUT CONTINUES header. "
        "Follow each header with the exact page call shown. Join all bodies before another command. "
        "Results are immediate, not deferred. "
        + (policy.description if policy else "No package operations are registered.")
    )
    props = {
        f: {"type": "string"}
        for f in (
            "node",
            "field",
            "doc",
            "read_input_ref",
            "read_program_contract",
            "contract",
            "read_report_context",
            "context_sha256",
            "input_field",
            "input_path",
            "sha256",
        )
    }
    props.update(
        op={"type": "string", "enum": ["next-node", "node-commit", "program", "engine-node", "page"] + extra},
        offset={"type": "integer", "minimum": 0},
        limit={"type": "integer", "minimum": 1, "maximum": 12000},
        payload={"type": "object", "additionalProperties": True},
    )
    names = [
        "schema_version",
        "node",
        "status",
        "output",
        "user_summary",
        "user_messages",
        "steps",
        "evidence",
        "anomalies",
        "degraded_reason",
        "explain",
    ]
    props["payload"] = {
        "description": "Complete the current payload_skeleton, keeping node-specific fields and replacing examples.",
        "type": "object",
        "properties": {
            "schema_version": {"type": "integer", "enum": [1]},
            "node": {"type": "string", "description": "exact current full node name"},
            "status": {"type": "string"},
            "output": {},
            "user_summary": {"type": "string"},
            "user_messages": {"type": "array", "items": {}},
            "steps": {"type": "object"},
            "evidence": {"type": "object"},
            "anomalies": {"type": "array", "items": {}},
            "degraded_reason": {},
            "explain": {"type": "string"},
            "route": {"type": "object"},
            "outer_nodes_in_path": {"type": "array", "items": {"type": "string"}},
            "semantics": {"type": "object"},
            "gate": {
                "description": (
                    "Use the current plan's gate flags (next_plan after commit). When required, replace the example "
                    "with a real question and choices. Only for an untriggered advisory with required=false, "
                    "omit gate and supply gate_not_triggered_reason."
                ),
            },
        },
        "required": names,
        "additionalProperties": True,
    }
    if policy:
        check(not set(props).intersection(policy.properties), "schema_conflict")
        props.update(policy.properties)
    return ACPToolSpec(
        TOOL, desc, {"type": "object", "properties": props, "required": ["op"], "additionalProperties": False}
    )


def for_request(request, model, settings):
    from ..engine_hooks import _ENGINE_CONTEXT
    from .aisp_prompt import _parse

    scope = _ENGINE_CONTEXT.get()
    meta = request.metadata
    owner = current_owner(meta.get("session_id"))
    if (
        not scope
        or scope[0] != meta.get("agent_name")
        or not scope[1]
        or scope[1].name != ".soulrun_cache"
        or owner is None
        or settings._native_permission_binding is not None
        or settings.auto_approve_permissions
        or settings.enable_fallback
        or settings.mcp_servers_json
    ):
        return None
    doc = _parse(request.system_instruction)
    sdk = doc[1]["content"]["x_soulbot"].get("soulrun")
    if not sdk or doc[0]["content"]["params"]["host_mode"] != "soulrun":
        return None
    if not any(isinstance(x, str) and x.startswith("[EXECUTE ENGINE ENTRY]\n") for x in sdk.get("blocks", [])):
        return None
    frame = execution_frame(request.system_instruction, prompt_format="aisp_host")
    if frame.get("origin_channel") != "web":
        return None
    root = scope[1]
    cache = root / ".execution_cache" / frame["cache_name"]
    check(root.is_absolute() and root.resolve() == root and Path(frame["cache_dir"]) == cache, "wrong_cache")
    check(owner[0] == meta.get("user_id") and owner[3] == meta.get("app_name"), "wrong_user")
    return Run(cache, owner, meta, model, frame)


def plain_file(root, path):
    check(path.is_relative_to(root) and ".." not in path.parts, "outside")
    for p in (
        root,
        *(root.joinpath(*path.relative_to(root).parts[:i]) for i in range(1, len(path.relative_to(root).parts) + 1)),
    ):
        st = p.lstat()
        check(not getattr(st, "st_file_attributes", 0) & 0x400, "reparse")
        check(stat.S_ISDIR(st.st_mode) if p != path else stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "alias")
    check(path.resolve() == path, "redirect")


class Run:
    def __init__(self, cache, owner, meta, model, frame):
        self.cache = cache
        self.agent = cache.parents[2]
        self.owner_scope = owner
        self.meta = {k: meta[k] for k in ("session_id", "agent_name", "user_id")}
        self.model = model
        self.frame = frame
        self.pending = None
        self.lock = threading.Lock()
        self._inflight = None
        self.ids = set()
        self.seen = []
        self.more = None
        self.issued = set()
        self.auth = {}
        self.live = {}
        self.rpc_seen = set()
        self.run_input = None
        self.plan = None
        self.capability = None
        self.required_read = None
        self.index(initial=True)
        if self.run_input is None:
            self._input()
        with _POLICY_LOCK:
            factory = _POLICY.get(self.agent)
        self.policy = factory(self.agent, self.cache) if factory else None
        self.spec = spec(self.policy)

    def index(self, *, initial=False):
        user, sid, legacy, app = self.owner_scope
        root = self.cache.parent.parent
        f = self.cache / "_index.json"
        check(
            host_cache_path_safe(root, f)
            and cache_user_matches(self.cache, sid, user, legacy_users=legacy, app_name=app),
            "owner",
        )
        raw = f.read_bytes()
        i = json.loads(raw)
        self.stamp = digest(raw)
        if initial:
            # Bind the opening frame to this snapshot. Entry mode may change during the run.
            for key in ("requested_model", "entry_mode"):
                value = self.frame.get(key)
                check(isinstance(value, str) and value.strip() and value == i["host"].get(key), "binding")
        if self.more:
            check(self.page_stamp == self.stamp, "stale_page")
        if self.more and i["run_state"] in ("WAITING_USER", "COMPLETED", "FAILED", "ABANDONED"):
            check(
                i["trace_id"] == self.frame["trace_id"] and i["session_id"] == sid and self.page_stamp == self.stamp,
                "terminal_page",
            )
        else:
            checked_context(self.frame, self.meta, root, {"engine_dir": root}, i)
        check(i["host"]["origin_channel"] == "web" and i["host"]["requested_model"] == self.model, "binding")
        self.visit = (i.get("current") or {}).get("visit")
        name = (i.get("current") or {}).get("name")
        self.package = None
        if name and name != "Router.match" and i["route"].get("package") not in (None, "no_match"):
            entry = self.entry(i["route"]["package"])
            check(Path(i["program"]["entry_path"]) == entry, "entry")
            self.package = entry.parent
        return name

    def _input(self, committed=None):
        source = self.cache / "_run_input.json"
        check(host_cache_path_safe(self.cache.parent.parent, source), "snapshot")
        data = source.read_bytes()
        doc = json.loads(data)
        if self.run_input is not None and self.run_input != digest(data):
            # SoulRun fills only "routed" on a successful Router.match commit.
            # Pin every other field and require the same selected entry in the index.
            check(committed and self.before_route is not None, "changed_snapshot")
            idx = json.loads((self.cache / "_index.json").read_bytes())
            check(idx["route"]["package"] == committed, "changed_package")
            route = doc["routed"]
            before = dict(doc, routed=None)
            check(digest(enc(before)) == self.before_route, "changed_snapshot")
            item, = [r for r in before["snapshot"] if r["package"] == committed]
            expected = {"dir": item["dir"], "entry_file": item["entry_file"],
                        "execution_loading_mode": idx["program"]["execution_loading_mode"]}
            check(enc(route) == enc(expected) and
                  Path(idx["program"]["entry_path"]) == Path(item["dir"]) / item["entry_file"], "route_binding")
        self.before_route = digest(enc(doc)) if doc["routed"] is None else None
        self.run_input = digest(data)
        return doc

    def entry(self, name):
        match = [r for r in self._input()["snapshot"] if r["package"] == name]
        check(len(match) == 1, "unlisted")
        item = match[0]
        base = self.agent / {"AIAP": "aiap", "AISP": "aisp"}[item["protocol"]]
        path = Path(item["dir"]) / item["entry_file"]
        check(path.is_relative_to(base) and ".." not in path.parts and path.suffix == ".json", "outside_package")
        plain_file(self.agent, path)
        return path

    def validate(self, a):
        n = self.index()
        if self.package is None:
            self._input()
        op = a.get("op")
        if op not in BASE or op == "node-commit":
            check(self.plan and self.plan["node"]["name"] == n
                  and enc(self.plan["node"]["position"]["visit"]) == enc(self.visit), "unserved")
        if op not in BASE:
            check(
                self.policy
                and op in self.policy.ops
                and not self.more
                and self.seen
                and self.package
                and self.plan
                and self.plan["node"]["name"] == n,
                "operation",
            )
            check(not any(step.get("permission") == "denied" for step in self.plan.get("steps", [])), "denied")
            self.policy.validate(a, n, self.package, self.plan)
            return n
        command(a, n, self.issued, self.seen, self.more)
        if op == "node-commit":
            v = a["payload"]
            check("target_aiap_dir" not in v, "target")
            # Copying the served example would open a live menu, even with a non-trigger reason.
            example = (self.plan.get("payload_skeleton") or {}).get("gate")
            if isinstance(example, dict) and example.get("question") == "…?":
                check(enc(v.get("gate")) != enc(example), "gate_example")
            evidence = v.get("evidence") or {}
            sources = evidence.get("sources") or []
            check(type(sources) is list and "sources_address" not in evidence and "@ref" not in evidence, "sources")
            for src in sources:
                check(type(src) is dict and "@ref" not in src, "source")
                if "path" in src:
                    path = Path(src["path"])
                    if not path.is_absolute():
                        check(self.package and len(path.parts) == 1 and not path.anchor
                              and not os.path.lexists(self.cache / path), "shadow")
                        path = self.package / path
                    allowed = getattr(self.policy, "sources", {})
                    check(path in allowed and self.package, "source_path")
                    plain_file(self.package, path)
                    check(digest(path.read_bytes()) == allowed[path], "source_hash")
            for art in evidence.get("artifacts", []):
                path = Path(art["path"])
                allowed = getattr(self.policy, "artifacts", {})
                check(path in allowed, "artifact")
                plain_file(self.package, path)
                check(digest(path.read_bytes()) == allowed[path], "artifact_hash")
            if n == "Router.match" and not (v.get("gate") and not v.get("route")):
                check(type(v.get("route")) is dict and v["route"].get("package") == v.get("output"), "route")
                if v["output"] != "no_match":
                    rows = self.plan["input_authority"]["registry_snapshot"]
                    check(sum(r.get("package") == v["output"] for r in rows) == 1, "unserved_package")
                    self.entry(v["output"])
        if op == "program":
            check(self.package is not None, "program")
        if a["op"] == "engine-node":
            check(getattr(self, "required_read", None) == (n, a["node"]), "engine_group")
        for cmd in ("read_input_ref", "read_program_contract", "read_report_context"):
            if cmd in a:
                check(a[cmd] in self.auth.get(cmd, {}), "unknown_ref")
                if cmd == "read_report_context":
                    check(self.auth[cmd][a[cmd]] == a.get("context_sha256"), "context_pair")
        return n

    def owns(self, c):
        reg = BRIDGE._get_registration(self.secret)
        return (
            reg.active
            and reg.client_ref() is self.owner is c
            and c.config.mcp_servers == [BRIDGE.server_definition(self.secret)]
            and c.config.permission_handler == c._soulrun_permission
            and not c.config.auto_approve_permissions
            and not c.config.enable_fallback
            and c._soulrun_turn is self
            and c.session_id == self.native_sid
        )

    async def approve(self, r):
        try:
            check(type(r) is PermissionRequest, "request_type")
            c = self.owner
            turn, stop = c._permission_handler_tasks[asyncio.current_task()]
            check(
                self.owns(c)
                and turn is c._permission_turn
                and turn.active
                and not turn.cancelled
                and not stop.is_set(),
                "owner",
            )
            e = r.context
            cid = r.tool_call.get("toolCallId")
            check(
                r.metadata == {"is_mcp_tool_approval": True}
                and c.validate_permission_context(r)
                and e
                and e.provider == "codex",
                "no_trusted_mcp",
            )
            check(
                e.session_id == r.session_id == c.session_id
                and type(cid) is str
                and cid
                and cid == e.tool_call_id
                and cid not in self.ids,
                "identity",
            )
            check(
                e.server_name == SERVER and e.tool_name == TOOL and self.live.get(cid) == enc(e.arguments), "source"
            )
            allow = [o.option_id for o in r.options if o.kind == "allow_once"]
            check(len(allow) == 1, "options")
            a = flat(e.arguments)
            with self.lock:
                check(self._inflight is None and self.pending is None and len(self.ids) < 64, "concurrent_or_limit")
                n = self.validate(a)
                self.ids.add(cid)
                self.issued_at = self.stamp
                self.pending = (turn, c.session_id, cid, enc(a), n, turn.origins[cid].request_id, allow[0], False)
                audit(stage="permit", cid=digest(cid.encode()), args=digest(enc(a)), node=n, op=a["op"])
            return r.allow_once(allow[0])
        except Exception as ex:
            audit(
                stage="denied",
                reason=str(ex)[:45]
                if type(ex) is ValueError and re.fullmatch("[a-z_]+", str(ex))
                else type(ex).__name__,
            )
            return r.cancelled() if type(r) is PermissionRequest else PermissionDecision("cancelled")

    def arm(self, client, mid, result):
        with self.lock:
            if self.pending and self.pending[5] == mid:
                turn, sid, cid, b, n, _, allow, armed = self.pending
                check(
                    not armed
                    and self.owns(client)
                    and client._permission_origin_current(turn)
                    and client._permission_turn is turn
                    and client.session_id == sid
                    and self.live.get(cid) == b
                    and result["outcome"] == {"outcome": "selected", "optionId": allow},
                    "not_selected",
                )
                self.pending = self.pending[:-1] + (True,)

    def update(self, c, sid, u):
        if c is not self.owner or sid != c.session_id:
            return
        cid = u.get("toolCallId")
        raw = u.get("rawInput")
        if cid in self.live and (
            u.get("sessionUpdate") == "tool_call"
            or u.get("kind", "execute") != "execute"
            or (u.get("_meta") or {}).get("is_mcp_tool_call", True) is not True
            or u.get("status") in ("failed", "completed")
            or (
                "rawInput" in u
                and (
                    type(raw) is not dict
                    or set(raw) != {"server", "tool", "arguments"}
                    or raw["server"] != SERVER
                    or raw["tool"] != TOOL
                    or enc(raw["arguments"]) != self.live[cid]
                )
            )
        ):
            self.live.pop(cid, None)
            if self.pending and self.pending[2] == cid:
                self.pending = None
            return
        if (
            u.get("sessionUpdate") == "tool_call"
            and (u.get("_meta") or {}).get("is_mcp_tool_call") is True
            and isinstance(raw, dict)
            and raw.get("server") == SERVER
            and raw.get("tool") == TOOL
        ):
            self.live[cid] = enc(raw.get("arguments")) if cid not in self.live else None
        elif cid in self.live and (
            u.get("status") in ("failed", "completed")
            or (
                raw is not None
                and (
                    not isinstance(raw, dict)
                    or raw.get("server") != SERVER
                    or raw.get("tool") != TOOL
                    or enc(raw.get("arguments")) != self.live[cid]
                )
            )
        ):
            self.live.pop(cid, None)

    def _current(self, client, permit):
        turn, sid, cid, encoded = permit[:4]
        return (
            client is not None and self.owner is client and self.owns(client)
            and client._permission_origin_current(turn) and turn is client._permission_turn
            and turn.active and not turn.cancelled and client.session_id == sid
            and self.live.get(cid) == encoded
        )

    def handle_call(self, token, name, args, *, expected=None):
        done = None
        try:
            with self.lock:
                c, permit = self.owner, self.pending
                check(self._inflight is None and (expected is None or permit is expected), "stale_permit")
                check(token == self.secret and name == TOOL and permit and self.owns(c), "unapproved")
                turn, sid, cid, b, n, mid, allow, armed = permit
                self.pending = None
                check(armed and self._current(c, permit) and b == enc(args), "mismatch")
                ref = _MCP_REQUEST_REF.get()
                check(ref and ref not in self.rpc_seen, "rpc")
                self.rpc_seen.add(ref)
                done = self._inflight = Future()
            # Reserve before I/O. Revocation and other clients must not wait on the command.
            check(self.validate(args) == n and self.stamp == self.issued_at, "stale")
            check(self._current(c, permit), "revoked")
            output = self.execute(args, n)
            with self.lock:
                check(self._current(c, permit), "revoked")
                audit(
                    stage="executed",
                    cid=digest(cid.encode()),
                    args=digest(b),
                    op=args["op"],
                    node=n,
                    result=digest(output.encode()),
                    size=len(output),
                )
                result = [TextContent(type="text", text=output)]
                if not self.more and self.capability is not None:
                    # Separate, typed host affordance. No change to the official CLI result or approval.
                    audit(stage="capability", cid=digest(cid.encode()), sha256=digest(self.capability))
                    result.append(TextContent(type="text", text=self.capability.decode()))
                    self.capability = None
                return result
        except Exception as ex:
            audit(
                stage="rejected",
                reason=str(ex)[:45]
                if type(ex) is ValueError and re.fullmatch("[a-z_]+", str(ex))
                else type(ex).__name__,
            )
            raise ValueError("unverified command refused") from None
        finally:
            if done is not None:
                with self.lock:
                    self._inflight = None
                    done.set_result(None)

    def run(self, script, argv):
        env = {
            k: os.environ[k]
            for k in ("SystemRoot", "WINDIR", "SystemDrive", "COMSPEC", "PATHEXT", "LANG", "LC_ALL")
            if k in os.environ
        }
        with tempfile.TemporaryDirectory(prefix="soulrun-") as folder:
            env.update(HOME=folder, USERPROFILE=folder, TEMP=folder, TMP=folder, APPDATA=folder, LOCALAPPDATA=folder)
            env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), os.defpath])
            p = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(script), *argv],
                input=self.stdin,
                cwd=folder,
                env=env,
                capture_output=True,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        audit(
            stage="process",
            op=self.op,
            code=p.returncode,
            node=self.node,
            bytes=len(p.stdout),
            stdout=digest(p.stdout),
            stdin=digest(self.stdin),
        )
        return p.returncode, p.stdout.decode("utf8")

    def execute(self, a, n):
        import soulrun

        op = a["op"]
        self.op = op
        self.node = n
        self.stdin = b""
        if op == "page":
            sig, offset, txt = self.more
        else:
            offset = 0
            ca = ["--cache-dir", str(self.cache)]
            argv = []
            if op in ("next-node", "program"):
                argv += (["--cmd", "next-node"] if op == "next-node" else ["--program"]) + ca
                for f, z in a.items():
                    if f != "op":
                        argv += ["--" + f.replace("_", "-"), str(z)]
            elif op == "engine-node":
                argv += ["--engine-node", a["node"], *ca]
            elif op == "node-commit":
                argv += ["--cmd", "node-commit", *ca, "--node", n, "--payload-stdin"]
                self.stdin = json.dumps(a["payload"], ensure_ascii=False, allow_nan=False).encode("utf8")
            if op in BASE:
                code, txt = self.run(Path(soulrun.__file__).with_name("_launch.py"), argv)
                if not code and op == "node-commit" and n == "Router.match":
                    self._input((a["payload"].get("route") or {}).get("package"))
                if op in ("next-node", "node-commit", "engine-node"):
                    self.required_read = required_group(txt, self.cache) if op != "engine-node" and not code else None
                try:
                    row = json.JSONDecoder().raw_decode(txt.lstrip())[0]
                except ValueError:
                    row = {}
                plan = (row.get("next_plan") or row) if isinstance(row, dict) else {}
                if not code and isinstance(plan, dict) and "input_authority" in plan and "node" in plan:
                    self.plan = plan
                    offer = getattr(self.policy, "capability_for", None)
                    if offer:
                        cap = offer(flat(plan))
                        if cap is not None:
                            check(type(cap) is dict and cap.get("op") in self.policy.ops, "unlisted_capability")
                            self.capability = enc({"host_mcp": TOOL, "current_node": plan["node"]["name"], "available": cap})
                    au = plan["input_authority"] or {}
                    self.current_refs = {
                        r["node"]
                        for r in au.get("input_refs") or []
                        if r.get("visit") == 1 and r.get("revision") == 0 and "node" in r
                    }
                    self.auth = {
                        "read_input_ref": {
                            r["ref"]
                            for r in au.get("input_refs") or []
                            if isinstance(r, dict) and type(r.get("ref")) is str
                        },
                        "read_program_contract": {
                            r["ref"]
                            for r in (au.get("program_contracts") or {}).get("items", [])
                            if isinstance(r, dict) and type(r.get("ref")) is str
                        },
                        "read_report_context": {
                            key: item["sha256"]
                            for key, item in (au.get("report_context") or {}).items()
                            if type(item) is dict and "sha256" in item
                        },
                    }
                    self.issued = set().union(*self.auth.values(), self.auth["read_report_context"].values())
                    for group, sections in (plan.get("contracts") or {}).get("given", {}).items():
                        self.issued.add(group)
                        if type(sections) is list:
                            for item in sections:
                                if type(item) is str:
                                    self.issued.update([group + "." + item, group + "#" + item])
                if self.required_read:
                    self.issued.add(self.required_read[1])
                if code:
                    txt += "\\n[exit " + str(code) + "]"
            else:
                txt = self.policy.execute(a, n, self.package, self.plan, self.run)
            self.seen.append(op)
            if op in ("next-node", "node-commit") and not code:
                txt = page_text(txt)
            sig = digest(txt.encode())
        end = min(len(txt), offset + PAGE_CHARS)
        self.more = None if end == len(txt) else (sig, end, txt)
        if self.more:
            self.page_stamp = digest((self.cache / "_index.json").read_bytes())
            # A client may plan its remaining calls from the first header alone.
            pages = (len(txt) + PAGE_CHARS - 1) // PAGE_CHARS
            progress = f"page {offset // PAGE_CHARS + 1} of {pages}, " if pages > 2 else ""
            return (
                f"[CLI STDOUT CONTINUES: {progress}after this page call "
                + json.dumps({"op": "page", "offset": end, "sha256": sig})
                + "]\n"
                + txt[offset:end]
            )
        return txt[offset:end]


class RestrictedBridge(ACPToolBridge):
    instructions = "Synchronous SoulRun gateway. Use soulrun_command for this active run. Each call returns its real result immediately. PLAN is progress, not a turn boundary. Stop for a human gate or terminal result."

    def _bound_run(self, token):
        reg = self._get_registration(token)
        client = reg.client_ref()
        turn = getattr(client, "_soulrun_turn", None)
        check(turn and turn.owner is client, "inactive")
        return turn

    def handle_call(self, token, name, args):
        return self._bound_run(token).handle_call(token, name, args)

    async def dispatch_call(self, token, name, arguments):
        # Capture both identities before queueing. A delayed request cannot
        # claim a newer grant on a pooled client, even with identical args.
        run = self._bound_run(token)
        client, permit = run.owner, run.pending
        check(permit and permit[-1], "unapproved")
        try:
            result = await asyncio.to_thread(run.handle_call, token, name, arguments, expected=permit)
            check(run._current(client, permit), "revoked")
            return result
        except asyncio.CancelledError:
            with run.lock:
                if run.pending is permit:
                    run.pending = None
                run.live.pop(permit[2], None)
            raise


BRIDGE = RestrictedBridge()


class ClientMixin:
    _soulrun_turn = None

    async def _soulrun_permission(self, request):
        run = self._soulrun_turn
        if run is None:
            return PermissionDecision("cancelled")
        return await run.approve(request)

    def _handle_stream_update(self, msg):
        result = super()._handle_stream_update(msg)
        run = self._soulrun_turn
        if run:
            params = msg.get("params") or {}
            run.update(self, params.get("sessionId"), params.get("update") or {})
        return result

    async def _send_host_result(self, mid, result):
        run = self._soulrun_turn
        permit = run.pending if run else None
        if not permit or permit[5] != mid:
            return await super()._send_host_result(mid, result)
        try:
            check(self._permission_origin_current(permit[0]), "expired")
            await super()._send_host_result(mid, result)
            if run.pending is not permit:
                return
            if result.get("outcome") == {"outcome": "selected", "optionId": permit[6]}:
                run.arm(self, mid, result)
            else:
                run.pending = None
        except BaseException:
            if run.pending is permit:
                run.pending = None
            raise


def begin(run, c, token, sid):
    check(c.session_id == sid and sid and c._soulrun_turn is None, "session")
    check(BRIDGE.get_specs(token) == (run.spec,), "tools")
    run.secret = token
    run.owner = c
    run.native_sid = sid
    c._soulrun_turn = run


async def end(run, c):
    # Revoke before waiting. Only the worker that owns this command signals
    # completion, after communicate() and temporary-directory cleanup.
    with run.lock:
        if c._soulrun_turn is run:
            c._soulrun_turn = None
        run.pending = None
        run.live.clear()
        run.owner = None
        done = run._inflight
    if done is None:
        return
    drained = asyncio.wrap_future(done)
    cancelled = None
    while not drained.done():
        try:
            await asyncio.shield(drained)
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled
