"""Private-file rules shared by local Store imports and source release tooling.

Keep this module dependency-free so a checkout can be checked before installation.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
import json
import re

_PACKAGE_STATE = {
    ("soulbot_yijing_divination_aiap", "yijing_history"),
    ("soulbot_yijing_divination_aiap", "yijing_memory"),
    ("soulbot_aibp_bot_aiap", "data"),
    ("soulbot_aivp_bot_aiap", "data"),
}
_STOCK_STATE_FOLDERS = {
    "stock_history", "calibration_history", "stock_alerts", "feature_history", "calibration_evidence", "claim_ledger",
}
_PRIVATE_NAMES = {
    ".claude.json",
    ".credentials.json",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "aiap_store_repos.json",
    "credentials.json",
}
_PRIVATE_DIRECTORIES = {".ssh", ".aws", ".azure", ".claude", ".git"}
_PRIVATE_KEY_SUFFIXES = (".pem", ".key", ".pkcs12", ".p12", ".pfx")
_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
_ENV_SECRET_ASSIGNMENT = re.compile(
    rb"^[ \t]*(?:export[ \t]+)?(?P<quote>'?)(?i:SOULBOT_API_KEY|TELEGRAM_BOT_TOKEN|AIBP_EMAIL_PASSWORD|"
    rb"(?:ANTHROPIC|GEMINI|GOOGLE|OPENAI|OPENCODE|CODEX)_API_KEY)"
    rb"(?P=quote)[ \t]*=(?P<value>.*)$"
)
_ENV_PLACEHOLDER = re.compile(
    rb"(?:x{4}(?: x{4}){3}|x{8,}|replace-me|changeme|"
    rb"(?:your[_-])?(?:api[_-]key|bot[_-]token|app[_-]password)[_-]here)",
    re.IGNORECASE,
)


def has_private_package_state(parts: tuple[str, ...]) -> bool:
    """Match package-specific records without blocking arbitrary business data/."""
    name = parts[-1]
    for i, package in enumerate(parts[:-2]):
        if (package, parts[i + 1]) in _PACKAGE_STATE:
            return True
        if package == "soulbot_chat_aiap" and parts[i + 1] == "memory":
            if parts[i + 2] in {"episodic", "profiles", "working.json"}:
                return True
    if parts[-3:-1] == ("soulbot_cognitive_cycle_aiap", "memory"):
        return name in {"context_manager.json", "schema.json", "pipeline_stage_snapshot.json", "attention_stats.json"}
    if parts[-5:-1] == ("soulbot_memory_aiap", "filebased_memory", "data", "memory"):
        return name.endswith(".md")
    if parts[-2:-1] == ("soulbot_yijing_divination_aiap",):
        return fnmatchcase(name, "_tmp_record_*.json")
    if parts[-2:-1] == ("soulbot_stock_analyzer_aiap",):
        return name == "watchlist.json" or (name.startswith("_tmp_") and name.endswith((".json", ".md")))
    # Pre-2.2 exports remain in the shared Store/Agent parent.
    if len(parts) >= 3 and parts[-2] == "stock_reports":
        return parts[-3] in {"aiap", "aiap_store", "soulbot_stock_analyzer_aiap"} and bool(
            re.fullmatch(r".+_[0-9]{4}-[0-9]{2}-[0-9]{2}\.md", name)
        )
    if len(parts) >= 3 and parts[-3] == "soulbot_stock_analyzer_aiap":
        folder = parts[-2]
        return (
            (folder in _STOCK_STATE_FOLDERS and name.endswith(".json"))
            or (folder == "calibration_evidence" and name.endswith(".json.gz"))
        )
    return False


def credential_path_category(parts: tuple[str, ...]) -> str | None:
    """Classify case-folded relative path components without opening the file."""
    name = parts[-1]
    if _PRIVATE_DIRECTORIES.intersection(parts[:-1]):
        return "private_filename"
    for parent, child in zip(parts[:-2], parts[1:-1], strict=True):
        if (parent, child) == (".config", "gcloud"):
            return "private_filename"
        if parent == ".codex" and child in {"sessions", "archived_sessions"}:
            return "runtime_data"
    if (
        name in _PRIVATE_NAMES
        or fnmatchcase(name, "client_secret_*.apps.googleusercontent.com.json")
        or parts[-2:] in {
            (".codex", "auth.json"), (".codex", "history.jsonl"),
        }
        or parts[-3:] == ("soulbot_aibp_bot_aiap", "python_tools", "token.json")
    ):
        return "private_filename"
    if (name == ".env" or name.startswith(".env.")) and name not in _ENV_TEMPLATES:
        return "private_filename"
    if name.startswith("..env.") and name.endswith(".tmp"):
        return "runtime_data"
    if name.endswith(_PRIVATE_KEY_SUFFIXES) or name.startswith(("id_rsa", "id_ed25519")):
        return "private_key_filename"
    if name.startswith("service-account") and name.endswith(".json"):
        return "private_filename"
    return None


def _env_template_findings(payload: bytes):
    for line_number, line in enumerate(payload.removeprefix(b"\xef\xbb\xbf").splitlines(), 1):
        match = _ENV_SECRET_ASSIGNMENT.fullmatch(line)
        if not match:
            continue
        value = match["value"].strip()
        if value[:1] not in (b'"', b"'"):
            value = re.split(rb"[ \t]+#", value, maxsplit=1)[0].strip()
        else:
            closing = value.find(value[:1], 1)
            if closing > 0 and (not value[closing + 1:].strip() or value[closing + 1:].strip().startswith(b"#")):
                value = value[1:closing].strip()
        if value and not _ENV_PLACEHOLDER.fullmatch(value):
            yield "env_template_credential", line_number


def _has_values(value: object, *keys: str) -> bool:
    return isinstance(value, dict) and all(
        isinstance(value.get(key), str) and value[key].strip() for key in keys
    )


def may_contain_credentials(name: str) -> bool:
    return name.endswith(".json") or name in _ENV_TEMPLATES or name == "default.env.example"


def credential_findings(name: str, payload: bytes):
    """Report categories and line numbers only, including renamed OAuth JSON."""
    if payload.startswith((b"\xff\xfe", b"\xfe\xff")):
        payload = payload.decode("utf-16", errors="replace").encode("utf-8")
    if name in _ENV_TEMPLATES or name == "default.env.example":
        yield from _env_template_findings(payload)
    if name.endswith(".json") and (b'"client_secret"' in payload or b"\\u" in payload):
        try:
            credentials = json.loads(payload)
        except (UnicodeDecodeError, ValueError, RecursionError):
            pass
        else:
            required = ("client_secret", "client_id", "token_uri")
            if _has_values(credentials, "refresh_token", *required):
                yield "oauth_user_credentials", 1
            if isinstance(credentials, dict) and any(
                _has_values(credentials.get(section), *required) for section in ("installed", "web")
            ):
                yield "oauth_client_credentials", 1
