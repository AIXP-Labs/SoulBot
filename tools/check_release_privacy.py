"""Read-only privacy checks for the exact Git tree and built distributions."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tarfile
import unicodedata
import zipfile


# Use this checkout's standard-library-only rules before installing SoulBot.
if __package__:
    from src.soulbot import _private_files
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from src.soulbot import _private_files
    finally:
        sys.path.pop(0)


class ReleasePrivacyError(ValueError):
    """A safe diagnostic without credential values."""


_CREDENTIALS = {
    "pypi_token": re.compile(rb"(?<![A-Za-z0-9_-])pypi-AgEI[A-Za-z0-9_-]{20,}"),
    "provider_key": re.compile(rb"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}"),
    "github_token": re.compile(
        rb"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"
    ),
    "private_key": re.compile(rb"-----BEGIN (?:[A-Z][A-Z0-9]* )?PRIVATE KEY-----"),
    "telegram_token": re.compile(rb"(?<![\w-])[0-9]{7,14}:[A-Za-z0-9_-]{35}(?![\w-])"),
    "google_api_key": re.compile(rb"(?<![\w-])AIza[A-Za-z0-9_-]{35}(?![\w-])"),
    "credential_url": re.compile(
        rb"(?i)\b[a-z][a-z0-9+.-]*://[^\s/<>\"'\\:@]*:[^\s/<>\"'\\@]+@"
        rb"(?:\[[0-9a-f:.%]+\]|[a-z0-9.-]+)(?::[0-9]+)?"
    ),
}
_LOCAL_WORKSPACE = re.compile(
    rb'(?i)[A-Z]:[\\/]{1,2}(?:Users|newworkspace|workspace)[\\/]{1,2}[^\\/\r\n\t:<>"|]*'
)
_POSIX_HOME = re.compile(rb"(?<![A-Za-z0-9])/(?:Users|home)/[^/\\\s]+")
_SQLITE_NAME = re.compile(r"\.(?:db|sqlite3?)(?:-(?:wal|shm|journal))?$")
_SQLITE_DUMP = re.compile(
    rb"(?i)(?:\xef\xbb\xbf)?\s*PRAGMA[ \t]+foreign_keys[ \t]*=[ \t]*OFF;[ \t\r\n]+BEGIN[ \t]+TRANSACTION;"
)
_CAPTURE_NAME = re.compile(r"^_(?:spans|events)(?:-[^/]+)?\.jsonl(?:\.[^/]+)?$")
_LOCAL_ARTIFACT = re.compile(r"\.(?:bak(?:[0-9].*)?|backup.*|log(?:\..*)?|pid|tmp)$")
_RUNTIME_NAMES = {
    ".realbot_schedules.json",
    ".soulbot_schedules.json",
    "pipeline_run_metadata.json",
    "protocol_alignment_result.json",
    "web-acceptance-workspace.json",
    "quota-capture.json",
    "quota_capture.json",
    "quota_payload_capture.json",
}
_COGNITIVE_RECORDS = {
    "adversarial_escalation_log.json", "cognitive_load_thresholds.json", "compliance_history.json",
    "compliance_remediation_log.json", "consolidation_priority_model.json", "dashboard_state.json",
    "emotion_regulation_history.json", "memory_audit_log.json", "metacognition_adjustments.json",
    "metacognitive_state_history.json", "msv_history.json", "parameter_audit_log.json",
    "prediction_error_history.json", "reasoning_history.json", "schema_archive.json",
    "schema_cold.json", "self_model.json", "strategy_effects.json", "strategy_rewards.json",
}
_RUNTIME_DIRECTORIES = {
    ".execution_cache", ".maintenance_evidence", ".soulbot_engine_sessions", ".soulrun_cache", ".pipeline_cache",
}
_EVOLUTION_DIRECTORIES = {".version_history", ".evolution_snapshot"}
_SDIST_ROOT = re.compile(r"soulbot-[0-9][a-z0-9._+!-]*")
_DIAGNOSTIC_FILES = {
    "prod_cancel_turn_64aa5c5e.txt",
    "prod_gate_turn_tail_64aa5c5e.txt",
}
_STORE_PACKAGE_TEMP = re.compile(r"\.[a-z0-9][a-z0-9._-]*_(aiap|aisp)\.(?:copy|download)-[^/]+")
# Exact synthetic credentials in public validation fixtures.
_FIXTURE_SHA256 = {
    ("tests/test_models/test_acp_settings_snapshot.py", "provider_key"): {
        "87057eeb1757e62eda3c4f3f29d98b16e54e538d434eb19aa40b90eb18dedc80",
        "7aba4f17d8341a1959f640b1de673ec1c5ec8c6e9b12c3ccf4a8c8f6ccb98957",
    },
    ("tests/test_connect/test_telegram.py", "credential_url"): {
        "0235bf784c9e9b343ae9135dc38a68d645fe2feb59cc0e8795f35ccee8fa22f0",
    },
    ("tests/test_production/test_origin_write_guard.py", "credential_url"): {
        "8fbc338b51e71b1ac5cbf0403e187317722fc8c58ebf87ca5d0f2a29639057e7",
    },
    ("tests/test_release_support.py", "credential_url"): {
        "5d7e05d7341378d024ebf5ff4a0c087de0b3bbed951feffc9663fbd6e601aa76",
    },
    ("tests/test_server/test_env_assignment90.py", "credential_url"): {
        "a9d04f5feb3c293211d0971706bbcfea49bcb7c6e24fdd3747ac30348e311ff5",
        "ddb440e3090cc015b9f8c8003f5730b954ab899902e3f9351bdd6c0eb2481b82",
        "ff9cb8029e10a1647d6a56b7112f3afe8c5f322bd7b7cfe8d36602ee2d2bddfc",
        "83f4a8e6484aeba4bf6562224f21474c52943a374fe5bc7b6e14d2a5a44a5681",
        "8dc2e1d4cf53baaf0d24ee78f99d4f0dc9680386db0c0ba90d9fbef42256ea60",
    },
    ("tests/test_server/test_env_duplicates93.py", "credential_url"): {
        "a42f6f3a63b9c6b58e1e5b10beed271a1afad14ebc40ae7b568f854f5c9f16e5",
    },
    ("tests/test_server/test_env_secrets.py", "credential_url"): {
        "e55b3900764e16ad2fc8b3e1f171d3d0d647b74f75f7b118b442cceb0c992e14",
        "f77e3d29f74af5091e14032ef5a73f6fafec4e815b8eee375aa3b94fdeab1fab",
        "3bddfe51e86276bcb0cceed94587728e636ec9a9e78259cbb2cfb2b8c0d2aff6",
        "6685d76dbf668fc2db64fad093c70ba84cbcdb7ddb7d573fb9b1d24ff6b33a10",
        "e412b98f4f6ad9739f448055644e5c7733f66ec812a0c7f165047b3be3896838",
        "e63a118d7de51bfff285c5542b31f5e09d649ecf300d5d35950e664017b67842",
    },
}


def display_path(path: str) -> str:
    """Keep paths legible without logging token-shaped names or control characters."""
    payload = path.encode("utf-8", errors="surrogateescape")
    for pattern in (*_CREDENTIALS.values(), _LOCAL_WORKSPACE, _POSIX_HOME):
        payload = pattern.sub(b"<redacted>", payload)
    return json.dumps(payload.decode("utf-8", errors="backslashreplace"))


def private_path_category(path: PurePosixPath, *, allow_evolution_state: bool = False) -> str | None:
    parts = tuple(part.casefold() for part in path.parts)
    name = parts[-1]
    if ".soulbot_runtime" in parts:
        return "runtime_lease"
    if any(part.startswith(".soulbot-store-stage-") for part in parts):
        return "runtime_data"
    if category := _private_files.credential_path_category(parts):
        return category
    # Checkout artifacts: these rules do not change Store import policy.
    if name in {".envrc", ".gitconfig"} or parts[-2:] in {
        (".codex", "config.toml"), (".gemini", "oauth_creds.json"),
    } or parts[-3:] == (".config", "gh", "hosts.yml"):
        return "private_filename"
    if name in {"id_ecdsa", "id_ecdsa_sk"} or name.endswith(".ppk"):
        return "private_key_filename"
    if (".codex", "log") in zip(parts[:-2], parts[1:-1], strict=True):
        return "runtime_data"
    if _RUNTIME_DIRECTORIES.intersection(parts[:-1]):
        return "runtime_data"
    if not allow_evolution_state and _EVOLUTION_DIRECTORIES.intersection(parts[:-1]):
        return "runtime_data"
    if any(_LOCAL_ARTIFACT.search(part) for part in parts):
        return "runtime_data"
    root_parts = parts[1:] if _SDIST_ROOT.fullmatch(parts[0]) else parts
    if root_parts == ("config", "auth.json"):
        return "private_filename"
    if (
        root_parts[:1] in {("data",), ("memory",)}
        or (len(root_parts) > 3 and root_parts[0] == "examples" and root_parts[2] == "data")
        or root_parts[:4] == ("examples", "simple", "soul_agent", "data")
        or root_parts in {("src", "soulbot", "host_release.json"), ("soulbot", "host_release.json")}
        or (len(root_parts) == 1 and name.endswith(".exit"))
    ):
        return "runtime_data"
    if root_parts[:3] == ("examples", "simple", "soul_agent"):
        rel = root_parts[3:]
        if rel in {("aiap", "aiap_list.json"), ("aisp", "aisp_list.json")} or rel[:1] == ("host_operations",):
            return "runtime_data"
        if len(rel) >= 3 and rel[0] in {"aiap", "aisp"} and rel[1].endswith("_" + rel[0]):
            # Only the AIAP initialization schema can be shared from an install.
            if rel[0] != "aiap" or rel[2:] != ("data", "schema.json"):
                return "runtime_data"
    if root_parts[:-1] == ("frontend", "src", "utils", "__fixtures__") and name in _DIAGNOSTIC_FILES:
        return "runtime_data"
    if parts[-3:-1] == ("soulbot_cognitive_cycle_aiap", "memory") and (
        name in _COGNITIVE_RECORDS or (name.startswith("session_") and name.endswith(".json"))
    ):
        return "runtime_data"
    if ("webapp_testing_aisp", "outputs") in zip(parts[:-2], parts[1:-1], strict=True):
        return "runtime_data"
    if re.search(r"\.source-format-[0-9a-f]{32}\.json$", name):
        return "runtime_data"
    if _private_files.has_private_package_state(parts):
        return "runtime_data"
    for parent, part in zip(parts, parts[1:], strict=False):
        match = _STORE_PACKAGE_TEMP.fullmatch(part)
        if match and parent in (match[1], f"{match[1]}_store"):
            return "runtime_data"
    if (
        root_parts == ("pipeline.html",)
        or name in _RUNTIME_NAMES or _SQLITE_NAME.search(name) or _CAPTURE_NAME.fullmatch(name)
        or name.startswith("_acp_stream_trace.jsonl")
    ):
        return "runtime_data"
    return None


def scan_payload(path: str, payload: bytes, *, in_archive: bool = False):
    """Return only categories and line numbers for matching content."""
    if payload.startswith(b"SQLite format 3\0") or _SQLITE_DUMP.match(payload):
        yield "sqlite_data", 1
    name = PurePosixPath(path).name.casefold()
    if payload.startswith((b"\xff\xfe", b"\xfe\xff")):
        # Windows editors may save an environment template or a JSON export as UTF-16.
        payload = payload.decode("utf-16", errors="replace").encode("utf-8")
    yield from _private_files.credential_findings(name, payload)
    patterns = _CREDENTIALS
    if in_archive:
        patterns = {**patterns, "local_workspace": _LOCAL_WORKSPACE, "local_home": _POSIX_HOME}
    for category, pattern in patterns.items():
        fixture_hashes = () if in_archive else _FIXTURE_SHA256.get((path, category), ())
        for match in pattern.finditer(payload):
            if fixture_hashes and hashlib.sha256(match[0]).hexdigest() in fixture_hashes:
                continue
            yield category, payload.count(b"\n", 0, match.start()) + 1


def scan_git_tree(repo: Path, tree: str) -> tuple[int, list[str]]:
    """Scan object contents, leaving the worktree and real index untouched."""
    entries = subprocess.run(
        ["git", "--no-optional-locks", "--no-replace-objects", "ls-tree", "-r", "-z", "--full-tree", tree, "--"],
        cwd=repo, check=True, capture_output=True,
    ).stdout
    findings = []
    count = 0
    with subprocess.Popen(
        ["git", "--no-optional-locks", "--no-replace-objects", "cat-file", "--batch"], cwd=repo,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as git:
        assert git.stdin is not None and git.stdout is not None
        try:
            for entry in filter(None, entries.split(b"\0")):
                metadata, raw_path = entry.split(b"\t", 1)
                mode, kind, object_id = metadata.split()
                path = raw_path.decode("utf-8", errors="surrogateescape")
                label = display_path(path)
                category = private_path_category(PurePosixPath(path))
                if category:
                    findings.append(f"{label} ({category})")
                if kind != b"blob" or mode not in (b"100644", b"100755", b"120000"):
                    findings.append(f"{label} (unscanned_tree_entry)")
                    continue
                git.stdin.write(object_id + b"\n")
                git.stdin.flush()
                header = git.stdout.readline().split()
                if len(header) != 3 or header[:2] != [object_id, b"blob"]:
                    raise ReleasePrivacyError("Git did not return the requested blob")
                size = int(header[2])
                payload = git.stdout.read(size)
                if len(payload) != size or git.stdout.read(1) != b"\n":
                    raise ReleasePrivacyError("Git returned an incomplete blob")
                count += 1
                findings.extend(
                    f"{label}:{line} ({category})" for category, line in scan_payload(path, payload)
                )
                for category, _ in scan_payload(path, raw_path):
                    findings.append(f"{label} ({category}_in_path)")
        finally:
            git.stdin.close()
        if git.wait():
            raise ReleasePrivacyError("Git object scan did not complete")
    return count, findings


def _archive_path(name: str, is_directory: bool) -> PurePosixPath:
    candidate = name.removesuffix("/") if is_directory else name
    parts = candidate.split("/")
    if (
        any(not part or part in {".", ".."} or part.endswith((".", " ")) for part in parts)
        or any(char in '\\:' or ord(char) < 32 or ord(char) == 127 for char in candidate)
    ):
        raise ReleasePrivacyError(f"Invalid archive path: {display_path(name)}")
    return PurePosixPath(candidate)


def archive_files(archive: Path):
    """Yield regular members only after validating the whole member table."""
    seen = {}

    def remember(path: PurePosixPath, directory: bool) -> None:
        key = tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)
        if key in seen:
            raise ReleasePrivacyError(f"Duplicate archive path: {display_path(path.as_posix())}")
        seen[key] = directory

    def check_hierarchy() -> None:
        for key in seen:
            if any(seen.get(key[:length]) is False for length in range(1, len(key))):
                raise ReleasePrivacyError("Archive member has a non-directory parent")

    if archive.name.endswith(".whl"):
        with zipfile.ZipFile(archive) as handle:
            regular = []
            for info in handle.infolist():
                directory = info.is_dir()
                path = _archive_path(info.orig_filename, directory)
                file_type = stat.S_IFMT(info.external_attr >> 16) if info.create_system == 3 else 0
                expected = stat.S_IFDIR if directory else stat.S_IFREG
                if file_type not in (0, expected):
                    raise ReleasePrivacyError(f"Non-regular wheel member: {display_path(path.as_posix())}")
                remember(path, directory)
                if not directory:
                    regular.append((path, info))
            check_hierarchy()
            for path, info in regular:
                yield path, handle.read(info)
    elif archive.name.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as handle:
            regular = []
            for info in handle:
                directory = info.isdir()
                path = _archive_path(info.name, directory)
                if not directory and info.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                    raise ReleasePrivacyError(f"Non-regular sdist member: {display_path(path.as_posix())}")
                remember(path, directory)
                if not directory:
                    regular.append((path, info))
            check_hierarchy()
            for path, info in regular:
                stream = handle.extractfile(info)
                if stream is None:
                    raise ReleasePrivacyError("Unable to read sdist member")
                with stream:
                    yield path, stream.read()
    else:
        raise ReleasePrivacyError("Expected a wheel or .tar.gz sdist")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=Path.cwd(), type=Path)
    parser.add_argument("--tree", default="HEAD")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"(?:HEAD|[0-9a-f]{40}|[0-9a-f]{64})", args.tree):
        parser.error("--tree requires HEAD or a full Git object ID")
    try:
        count, findings = scan_git_tree(args.repo, args.tree)
    except (subprocess.CalledProcessError, OSError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, ReleasePrivacyError) else type(exc).__name__
        print(f"release privacy scan failed ({detail})")
        return 2
    for finding in findings:
        print(finding)
    print(f"release privacy: {count} Git blobs, {len(findings)} finding(s)")
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
