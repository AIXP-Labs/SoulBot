"""Telegram Bridge — route Telegram messages to SoulBot Agent Runner.

Provides a TelegramBridge class that:
- Receives messages via Telegram Long Polling
- Routes them through Runner.run(stream=True)
- Streams ACP response text without filtering or reformatting
- Uses Telegram-compatible HTML for command and management responses
- Supports multi-agent routing via /agents command + InlineKeyboard

Usage::

    # Single agent
    bridge = TelegramBridge(
        runner=runner, bot_token=token, session_service=svc, allowed_user_ids={owner_id},
    )
    bridge.start_in_thread()

    # Multi-agent routing
    bridge = TelegramBridge(
        runner=runners["default"],
        bot_token=token,
        session_service=svc,
        runners=runners,
        default_agent="default",
        allowed_user_ids={owner_id},
    )
    bridge.start_in_thread()
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import os
import re
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import suppress
from itertools import islice
from typing import TYPE_CHECKING, Any, Optional

from ..privacy import is_credential_url, is_secret_key, public_exception_summary
from ..sessions.constants import DEFAULT_USER_ID

if TYPE_CHECKING:
    from ..runners.runner import Runner
    from ..sessions.base_session_service import BaseSessionService

logger = logging.getLogger(__name__)

_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_ENV_VALUES = frozenset({"0", "false", "no", "off", ""})
_DEFAULT_MAX_TRACKED_USERS = 10_000
_MAX_TOOL_SUMMARY_DEPTH = 3
_MAX_TOOL_SUMMARY_ITEMS = 20
_MAX_TOOL_SUMMARY_STRING_CHARS = 256
_MAX_TOOL_SUMMARY_CHARS = 1000
_STREAM_UPDATE_INTERVAL_SECONDS = 5.0
_DELIVERY_RETRY_INTERVAL_SECONDS = 1.0
_DELIVERY_FINAL_RETRY_DELAYS_SECONDS = (1.0, 3.0, 10.0)
_DEFAULT_TELEGRAM_CONNECT_TIMEOUT_SECONDS = 5.0
_DEFAULT_TELEGRAM_READ_TIMEOUT_SECONDS = 30.0
_DEFAULT_TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS = (10.0, 30.0, 60.0)
_TELEGRAM_TOKEN_URL = re.compile(
    r"(https://api\.telegram\.org/(?:file/)?bot)[^/\s?#\"']+", re.IGNORECASE
)

_BASE_COMMAND_SPECS = (
    ("start", "Show the current agent", "/start"),
    ("help", "List available commands", "/help"),
    ("clear", "Start a new session", "/clear"),
    ("history", "Show current session history", "/history"),
    ("sessions", "List current Agent sessions", "/sessions [page]"),
    ("new", "Create a new session", "/new"),
    ("load_history", "Import recent agent history", "/load_history"),
    ("session", "Switch session by number", "/session &lt;number&gt;"),
)
_MULTI_AGENT_COMMAND_SPECS = (
    ("agents", "Show and switch agents", "/agents"),
    ("agent", "Switch agent by name", "/agent &lt;name&gt;"),
)


def _redact_telegram_request_log(record: logging.LogRecord) -> bool:
    """Replace Telegram API path credentials before any handler sees the record."""
    try:
        message = record.getMessage()
    except (TypeError, ValueError):
        return False
    redacted = _TELEGRAM_TOKEN_URL.sub(r"\1[REDACTED]", message)
    if redacted != message:
        record.msg = redacted
        record.args = ()
    return True


def _sanitize_tool_response(value: Any, *, field_name: str = "", depth: int = 0) -> Any:
    if field_name and is_secret_key(field_name):
        return "[REDACTED]"
    if isinstance(value, str):
        if is_credential_url(value):
            return "[REDACTED]"
        if len(value) > _MAX_TOOL_SUMMARY_STRING_CHARS:
            return value[:_MAX_TOOL_SUMMARY_STRING_CHARS] + "..."
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= _MAX_TOOL_SUMMARY_DEPTH:
        return f"<{type(value).__name__}>"
    if isinstance(value, dict):
        items = list(islice(value.items(), _MAX_TOOL_SUMMARY_ITEMS))
        result = {
            str(key): _sanitize_tool_response(
                item,
                field_name=str(key),
                depth=depth + 1,
            )
            for key, item in items
        }
        if len(value) > len(items):
            result["..."] = f"{len(value) - len(items)} more fields"
        return result
    if isinstance(value, (list, tuple)):
        result = [
            _sanitize_tool_response(item, depth=depth + 1)
            for item in value[:_MAX_TOOL_SUMMARY_ITEMS]
        ]
        if len(value) > _MAX_TOOL_SUMMARY_ITEMS:
            result.append(f"<{len(value) - _MAX_TOOL_SUMMARY_ITEMS} more items>")
        return result
    return f"<{type(value).__name__}>"


def _summarize_tool_response(response: Any) -> str:
    """Return a bounded, privacy-safe tool response for chat visibility."""
    if response in (None, "", {}, []):
        return ""
    try:
        rendered = json.dumps(
            _sanitize_tool_response(response),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return "<unavailable response>"
    if len(rendered) > _MAX_TOOL_SUMMARY_CHARS:
        return rendered[:_MAX_TOOL_SUMMARY_CHARS] + "..."
    return rendered


def _config_value(
    name: str,
    config_env: Mapping[str, str] | None,
) -> str | None:
    return os.environ.get(name) if config_env is None else config_env.get(name)


def _parse_env_flag(
    name: str,
    default: bool = False,
    *,
    config_env: Mapping[str, str] | None = None,
) -> bool:
    raw = _config_value(name, config_env)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUE_ENV_VALUES:
        return True
    if normalized in _FALSE_ENV_VALUES:
        return False
    raise ValueError(f"{name} must be one of: 1, 0, true, false, yes, no, on, off")


def _parse_allowed_user_ids(raw: str) -> frozenset[int]:
    if not raw.strip():
        return frozenset()
    values: set[int] = set()
    for item in raw.split(","):
        normalized = item.strip()
        if not re.fullmatch(r"[1-9][0-9]{0,19}", normalized):
            raise ValueError("TELEGRAM_ALLOWED_USER_IDS must be comma-separated positive integers")
        values.add(int(normalized))
    return frozenset(values)


def _parse_positive_env_int(
    name: str,
    default: int,
    *,
    config_env: Mapping[str, str] | None = None,
) -> int:
    raw = _config_value(name, config_env)
    if raw is None:
        return default
    normalized = raw.strip()
    if not re.fullmatch(r"[1-9][0-9]{0,8}", normalized):
        raise ValueError(f"{name} must be a positive integer")
    return int(normalized)


def _parse_positive_env_float(
    name: str,
    default: float,
    *,
    config_env: Mapping[str, str] | None = None,
) -> float:
    raw = _config_value(name, config_env)
    if raw is None:
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        value = 0.0
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return value


def _parse_retry_delays(
    name: str,
    default: tuple[float, ...],
    *,
    config_env: Mapping[str, str] | None = None,
) -> tuple[float, ...]:
    raw = _config_value(name, config_env)
    if raw is None:
        return default
    parts = [part.strip() for part in raw.split(",")]
    if not parts or len(parts) > 8 or any(not part for part in parts):
        raise ValueError(
            f"{name} must contain 1-8 comma-separated non-negative seconds"
        )
    try:
        values = tuple(float(part) for part in parts)
    except ValueError:
        values = ()
    if not values or any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError(
            f"{name} must contain 1-8 comma-separated non-negative seconds"
        )
    return values


def _is_transient_telegram_startup_error(exc: BaseException) -> bool:
    """Return whether a failed Telegram bootstrap can be retried safely."""
    network_errors: tuple[type[BaseException], ...] = (
        ConnectionError,
        TimeoutError,
        OSError,
    )
    try:
        from telegram.error import NetworkError
    except ImportError:  # pragma: no cover - Telegram is present at runtime
        pass
    else:
        network_errors = (NetworkError, *network_errors)
    return isinstance(exc, network_errors)


def _retry_after_seconds(value: Any) -> float:
    """Normalize PTB RetryAfter values from numeric or timedelta modes."""
    total_seconds = getattr(value, "total_seconds", None)
    if callable(total_seconds):
        value = total_seconds()
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(seconds) or seconds <= 0:
        return 1.0
    return seconds


# ---------------------------------------------------------------------------
# Markdown → Telegram HTML
# ---------------------------------------------------------------------------


def _escape_html(text: str) -> str:
    """Escape HTML special characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------------------
# Table rendering helpers (inspired by OpenClaw "code" table mode)
# ---------------------------------------------------------------------------


def _strip_md(text: str) -> str:
    """Strip Markdown inline formatting for plain-text display."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"\1", text)
    text = re.sub(r"~~(.+?)~~", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text


def _display_width(text: str) -> int:
    """Display width — CJK fullwidth chars count as 2."""
    w = 0
    for ch in text:
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 2
        else:
            w += 1
    return w


def _pad_to_width(text: str, target: int) -> str:
    """Right-pad *text* with spaces to reach *target* display columns."""
    return text + " " * max(0, target - _display_width(text))


_TABLE_SEP_RE = re.compile(
    r"^\s*\|?[\s:]*-{2,}[\s:]*(\|[\s:]*-{2,}[\s:]*)*\|?\s*$"
)


def _render_table_cards(table_lines: list[str]) -> str:
    """Render Markdown table as card-list HTML (mobile-friendly, no ``<pre>``)."""
    rows: list[list[str]] = []
    for line in table_lines:
        stripped = line.strip()
        if _TABLE_SEP_RE.match(stripped):
            continue  # skip separator row
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        cells = [_strip_md(c.strip()) for c in stripped.split("|")]
        rows.append(cells)

    if not rows:
        return ""

    headers = rows[0]
    data_rows = rows[1:] if len(rows) > 1 else []

    if not data_rows:
        # Header-only table → just bold the cells
        return "<b>" + _escape_html(" · ".join(headers)) + "</b>"

    out: list[str] = []
    for row in data_rows:
        # First column value as card title
        title = _escape_html(row[0]) if row else ""
        pairs: list[str] = []
        for ci in range(1, len(headers)):
            key = _escape_html(headers[ci]) if ci < len(headers) else ""
            val = _escape_html(row[ci]) if ci < len(row) else ""
            pairs.append(f"{key}: {val}")
        if pairs:
            out.append(f"◆ <b>{title}</b>\n  {' · '.join(pairs)}")
        else:
            out.append(f"◆ <b>{title}</b>")

    return "\n".join(out)


def _extract_tables(text: str, table_blocks: list[str]) -> str:
    """Find Markdown tables, convert to card-list HTML, replace with placeholders."""
    lines = text.split("\n")
    result: list[str] = []
    i = 0
    while i < len(lines):
        if (
            "|" in lines[i]
            and i + 1 < len(lines)
            and _TABLE_SEP_RE.match(lines[i + 1])
        ):
            tbl: list[str] = [lines[i], lines[i + 1]]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                tbl.append(lines[i])
                i += 1
            idx = len(table_blocks)
            table_blocks.append(_render_table_cards(tbl))
            result.append(f"\x00TABLE{idx}\x00")
        else:
            result.append(lines[i])
            i += 1
    return "\n".join(result)


# ---------------------------------------------------------------------------
# Markdown-aware chunking (Telegram 4096 char limit)
# ---------------------------------------------------------------------------

# Telegram hard limit is 4096 chars for the *rendered* message.
# HTML tags add overhead, so we use a lower raw-text limit.
_CHUNK_LIMIT = 3500


def _chunk_markdown(text: str, limit: int = _CHUNK_LIMIT) -> list[str]:
    """Split Markdown text into chunks at natural boundaries.

    Split priority:
    1. Double newline (paragraph break)
    2. Single newline
    3. Hard break at *limit*

    Each chunk is self-contained Markdown that can be independently
    converted to Telegram HTML.
    """
    if len(text) <= limit:
        return [text]

    # Split text at paragraph boundaries, keeping separators
    sections = re.split(r"(\n\n+)", text)

    chunks: list[str] = []
    current = ""

    for section in sections:
        if not current:
            current = section
        elif len(current) + len(section) <= limit:
            current += section
        else:
            if current.strip():
                chunks.append(current.rstrip())
            current = section.lstrip("\n")

    if current.strip():
        chunks.append(current.rstrip())

    # Handle chunks still too long (e.g. a single massive paragraph)
    final: list[str] = []
    for chunk in chunks:
        if len(chunk) <= limit:
            final.append(chunk)
        else:
            lines = chunk.split("\n")
            sub = ""
            for line in lines:
                # Single line longer than limit → hard-break
                if len(line) > limit:
                    if sub.strip():
                        final.append(sub)
                        sub = ""
                    for j in range(0, len(line), limit):
                        final.append(line[j : j + limit])
                elif not sub:
                    sub = line
                elif len(sub) + 1 + len(line) <= limit:
                    sub += "\n" + line
                else:
                    if sub.strip():
                        final.append(sub)
                    sub = line
            if sub.strip():
                final.append(sub)

    return final if final else [text[:limit]]


def _chunk_plain_text(text: str, limit: int = _CHUNK_LIMIT) -> list[str]:
    """Split transport text without changing, trimming, or reordering it."""
    if not text:
        return []
    if limit < 1:
        raise ValueError("limit must be positive")
    return [text[offset : offset + limit] for offset in range(0, len(text), limit)]


# ---------------------------------------------------------------------------
# Markdown → Telegram HTML (enhanced)
# ---------------------------------------------------------------------------


def md_to_html(text: str) -> str:
    """Convert Markdown to Telegram-compatible HTML.

    Telegram supports: <b> <i> <code> <pre> <a> <s> <blockquote>

    Processing order:
    1. Extract and protect code blocks (``````...``````)
    2. Extract and convert Markdown tables → card-list HTML
    3. Extract and protect inline code (`...`)
    4. Escape HTML special characters in remaining text
    5. Apply Markdown → HTML conversions
    6. Convert unordered lists (- item → • item)
    7. Convert blockquotes (> text → <blockquote>)
    8. Restore code blocks, tables, and inline code
    """
    # Step 1: Extract code blocks → <pre><code>
    code_blocks: list[str] = []

    def _save_code_block(m: re.Match) -> str:
        idx = len(code_blocks)
        code_blocks.append(
            f"<pre><code>{_escape_html(m.group(1).strip())}</code></pre>"
        )
        return f"\x00CODEBLOCK{idx}\x00"

    text = re.sub(r"```(?:\w*)\n(.*?)```", _save_code_block, text, flags=re.DOTALL)

    # Step 2: Extract and convert Markdown tables → <pre> aligned blocks
    table_blocks: list[str] = []
    text = _extract_tables(text, table_blocks)

    # Step 3: Extract inline code → <code>
    inline_codes: list[str] = []

    def _save_inline_code(m: re.Match) -> str:
        idx = len(inline_codes)
        inline_codes.append(f"<code>{_escape_html(m.group(1))}</code>")
        return f"\x00INLINE{idx}\x00"

    text = re.sub(r"`([^`]+)`", _save_inline_code, text)

    # Step 4: Escape remaining HTML
    text = _escape_html(text)

    # Step 5: Markdown → HTML conversions
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)                    # **bold**
    text = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"<i>\1</i>", text)        # *italic*
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)                        # ~~strike~~
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text) # [text](url)
    text = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", text, flags=re.MULTILINE)  # heading
    text = re.sub(r"^-{3,}$", "───", text, flags=re.MULTILINE)             # --- → line

    # Step 6: Convert unordered lists (- item → • item)
    text = re.sub(r"^(\s*)-\s+", r"\1• ", text, flags=re.MULTILINE)

    # Step 7: Convert blockquotes (&gt; after HTML escaping)
    text = re.sub(
        r"^&gt;\s?(.+)$", r"<blockquote>\1</blockquote>", text, flags=re.MULTILINE
    )
    text = re.sub(r"</blockquote>\n<blockquote>", "\n", text)  # merge consecutive

    # Step 8: Restore protected blocks
    for idx, block in enumerate(code_blocks):
        text = text.replace(f"\x00CODEBLOCK{idx}\x00", block)
    for idx, block in enumerate(table_blocks):
        text = text.replace(f"\x00TABLE{idx}\x00", block)
    for idx, code in enumerate(inline_codes):
        text = text.replace(f"\x00INLINE{idx}\x00", code)

    return text


# ---------------------------------------------------------------------------
# Telegram HTML helpers
# ---------------------------------------------------------------------------


async def _notify_flood_control(bot: Any, chat_id: int, retry_after: Any) -> None:
    """Notify user about Telegram flood control wait time."""
    retry_after = math.ceil(_retry_after_seconds(retry_after))
    if retry_after < 60:
        wait_text = f"{retry_after} seconds"
    elif retry_after < 3600:
        minutes = retry_after // 60
        wait_text = f"{minutes} min"
    else:
        hours = retry_after // 3600
        minutes = (retry_after % 3600) // 60
        wait_text = f"{hours}h {minutes}m" if minutes else f"{hours}h"
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=f"\u26a0\ufe0f Telegram rate limit reached. Will resume in ~{wait_text}.",
        )
    except Exception as exc:
        logger.debug(
            "Failed to send Telegram flood-control notice: %s",
            public_exception_summary(exc),
        )


async def _edit_html(bot: Any, chat_id: int, message_id: int, text: str) -> bool:
    """Edit a message with HTML rendering, falling back to plain text."""
    from telegram.constants import ParseMode
    from telegram.error import RetryAfter

    html = md_to_html(text)
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=message_id,
            text=html, parse_mode=ParseMode.HTML,
        )
        return True
    except RetryAfter as e:
        logger.warning("Telegram flood control: retry after %ss", e.retry_after)
        await _notify_flood_control(bot, chat_id, e.retry_after)
        await asyncio.sleep(_retry_after_seconds(e.retry_after))
        return False
    except Exception as e:
        if "not modified" in str(e).lower():
            return True
        # HTML parse failure → fallback to plain text
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=message_id, text=text,
            )
            return True
        except RetryAfter as e2:
            logger.warning("Telegram flood control: retry after %ss", e2.retry_after)
            await _notify_flood_control(bot, chat_id, e2.retry_after)
            await asyncio.sleep(_retry_after_seconds(e2.retry_after))
            return False
        except Exception as exc:
            logger.debug(
                "Telegram plain-text edit fallback failed: %s",
                public_exception_summary(exc),
            )
            return False


async def _reply_html(message: Any, text: str) -> Any:
    """Reply with HTML rendering, falling back to plain text."""
    from telegram.constants import ParseMode
    from telegram.error import RetryAfter

    html = md_to_html(text)
    try:
        return await message.reply_text(html, parse_mode=ParseMode.HTML)
    except RetryAfter as e:
        logger.warning("Telegram flood control on reply: retry after %ss", e.retry_after)
        await _notify_flood_control(message.get_bot(), message.chat_id, e.retry_after)
        await asyncio.sleep(_retry_after_seconds(e.retry_after))
        return await message.reply_text(html, parse_mode=ParseMode.HTML)
    except Exception:
        return await message.reply_text(text)


async def _edit_plain(bot: Any, chat_id: int, message_id: int, text: str) -> bool:
    """Edit one ACP stream message as literal Telegram plain text."""
    from telegram.error import RetryAfter

    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
        )
        return True
    except RetryAfter as exc:
        logger.warning("Telegram flood control: retry after %ss", exc.retry_after)
        await asyncio.sleep(_retry_after_seconds(exc.retry_after))
        return False
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return True
        raise


async def _reply_plain(message: Any, text: str) -> Any:
    """Send one literal ACP stream chunk, retrying Telegram flood control."""
    from telegram.error import RetryAfter

    while True:
        try:
            return await message.reply_text(text)
        except RetryAfter as exc:
            logger.warning(
                "Telegram flood control on reply: retry after %ss",
                exc.retry_after,
            )
            await asyncio.sleep(_retry_after_seconds(exc.retry_after))


# ---------------------------------------------------------------------------
# TelegramBridge
# ---------------------------------------------------------------------------


class TelegramBridge:
    """Bridge Telegram messages to SoulBot Agent Runner(s).

    Supports two modes:
    - **Single agent**: one Runner, messages go directly to it.
    - **Multi-agent routing**: multiple Runners, user selects via
      ``/agents`` command or InlineKeyboard buttons.

    Args:
        runner: The default Runner instance.
        bot_token: Telegram Bot API token (from @BotFather).
        session_service: Shared session service.
        runners: Optional dict ``{agent_name: Runner}`` for multi-agent mode.
        default_agent: Name of the default agent (used when user hasn't chosen).
    """

    def __init__(
        self,
        runner: "Runner",
        bot_token: str,
        session_service: "BaseSessionService",
        runners: dict[str, "Runner"] | None = None,
        default_agent: str | None = None,
        bus: Optional[Any] = None,
        on_startup: list | None = None,
        on_shutdown: list | None = None,
        history_service: Optional[Any] = None,
        allowed_user_ids: set[int] | frozenset[int] | None = None,
        shared_user: bool | None = None,
        max_tracked_users: int | None = None,
        config_env: Mapping[str, str] | None = None,
        run_manager: Any | None = None,
    ) -> None:
        self.runner = runner
        self.bot_token = bot_token
        self.session_service = session_service

        self._allowed_user_ids = (
            frozenset(allowed_user_ids)
            if allowed_user_ids is not None
            else _parse_allowed_user_ids(
                _config_value("TELEGRAM_ALLOWED_USER_IDS", config_env) or ""
            )
        )
        self._allow_all_users = _parse_env_flag(
            "TELEGRAM_ALLOW_ALL_USERS", config_env=config_env,
        )
        self._shared_user = (
            shared_user
            if shared_user is not None
            else _parse_env_flag(
                "SOULBOT_TELEGRAM_SHARED_USER",
                config_env=config_env,
            )
        )
        if self._shared_user and len(self._allowed_user_ids) != 1:
            raise ValueError(
                "SOULBOT_TELEGRAM_SHARED_USER requires exactly one "
                "TELEGRAM_ALLOWED_USER_IDS entry"
            )
        self._max_tracked_users = (
            _parse_positive_env_int(
                "SOULBOT_TELEGRAM_MAX_TRACKED_USERS",
                _DEFAULT_MAX_TRACKED_USERS,
                config_env=config_env,
            )
            if max_tracked_users is None
            else max_tracked_users
        )
        if (
            isinstance(self._max_tracked_users, bool)
            or not isinstance(self._max_tracked_users, int)
            or self._max_tracked_users < 1
        ):
            raise ValueError("max_tracked_users must be a positive integer")

        # Multi-agent support
        self.runners: dict[str, "Runner"] = (
            dict(runners) if runners is not None else {runner.agent.name: runner}
        )
        if not self.runners:
            raise ValueError("runners must contain at least one agent")
        self.default_agent = default_agent or runner.agent.name
        if self.default_agent not in self.runners:
            raise ValueError("default_agent must identify an entry in runners")
        self.multi_agent = len(self.runners) > 1

        # User → current agent name mapping
        self._user_agent: dict[str, str] = {}

        # User → current session_id mapping
        self._user_session: dict[str, str] = {}

        # User → chat_id cache (for scheduled task delivery)
        self._user_chat_cache: dict[str, int] = {}

        # Bounds all transient per-user maps. Evicted identities recover their
        # Agent/session from durable storage on the next update.
        self._user_recency: OrderedDict[str, None] = OrderedDict()

        # EventBus (optional, for schedule.executed subscription)
        self._bus = bus
        self._bus_subscribed = False

        # Startup coroutines (e.g. cron.start) — run in _post_init
        self._on_startup = on_startup or []
        self._on_shutdown = on_shutdown or []

        # Chat history service
        self._history_service = history_service

        if run_manager is None:
            from ..runs import SQLiteRunStore, SessionRunManager

            run_manager = SessionRunManager(
                SQLiteRunStore(":memory:"),
                enable_heartbeat=False,
            )
            self._owns_run_manager = True
        else:
            self._owns_run_manager = False
        self._run_manager = run_manager

        self._proxy_url = (
            _config_value("TELEGRAM_PROXY", config_env)
            or os.environ.get("TELEGRAM_PROXY")
            or os.environ.get("HTTPS_PROXY")
        )
        self._connect_timeout = _parse_positive_env_float(
            "TELEGRAM_CONNECT_TIMEOUT_SECONDS",
            _DEFAULT_TELEGRAM_CONNECT_TIMEOUT_SECONDS,
            config_env=config_env,
        )
        self._read_timeout = _parse_positive_env_float(
            "TELEGRAM_READ_TIMEOUT_SECONDS",
            _DEFAULT_TELEGRAM_READ_TIMEOUT_SECONDS,
            config_env=config_env,
        )
        self._startup_retry_delays = _parse_retry_delays(
            "TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS",
            _DEFAULT_TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS,
            config_env=config_env,
        )

        self.app: Any = None  # telegram.ext.Application
        self._running = False
        self._connection_state = "STOPPED"
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_requested = threading.Event()
        self._startup_ready = threading.Event()
        self._polling_conflict_seen = threading.Event()
        self._startup_error: Exception | None = None
        self._lifecycle_lock = threading.Lock()

    @property
    def connection_state(self) -> str:
        """Return STOPPED, STARTING, RETRYING, ONLINE, or OFFLINE."""
        return self._connection_state

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the supervisor thread; return whether it is still alive."""
        thread = self._thread
        if thread is None:
            return False
        thread.join(timeout=timeout)
        return thread.is_alive()

    # ------------------------------------------------------------------
    # Multi-agent helpers
    # ------------------------------------------------------------------

    def _resolve_update_user_id(self, update: Any) -> str | None:
        """Return an isolated SoulBot identity for an authorized Telegram user."""
        telegram_user = getattr(update, "effective_user", None)
        raw_id = getattr(telegram_user, "id", None)
        if not isinstance(raw_id, int) or isinstance(raw_id, bool):
            query = getattr(update, "callback_query", None)
            raw_id = getattr(getattr(query, "from_user", None), "id", None)
        if not isinstance(raw_id, int) or isinstance(raw_id, bool) or raw_id <= 0:
            logger.warning("Rejected Telegram update without a valid user identity")
            return None
        if raw_id not in self._allowed_user_ids and (
            self._allowed_user_ids or not self._allow_all_users
        ):
            logger.warning("Rejected Telegram update from a user outside the allowlist")
            return None
        user_id = DEFAULT_USER_ID if self._shared_user else f"telegram:{raw_id}"
        self._touch_user_state(user_id)
        return user_id

    def _touch_user_state(self, user_id: str) -> None:
        """Refresh an identity and evict the least recently active cache row."""
        self._user_recency[user_id] = None
        self._user_recency.move_to_end(user_id)
        while len(self._user_recency) > self._max_tracked_users:
            evicted, _ = self._user_recency.popitem(last=False)
            self._user_agent.pop(evicted, None)
            self._user_session.pop(evicted, None)
            self._user_chat_cache.pop(evicted, None)

    def _get_runner_for_user(self, user_id: str) -> "Runner":
        """Get the Runner bound to a user (or default)."""
        agent_name = self._user_agent.get(user_id, self.default_agent)
        return self.runners.get(agent_name, self.runner)

    def _get_agent_name_for_user(self, user_id: str) -> str:
        """Get the agent name bound to a user (or default)."""
        return self._user_agent.get(user_id, self.default_agent)

    async def _ensure_user_agent_loaded(self, user_id: str) -> None:
        """Restore the user's last active agent (+ session) from DB when
        the in-memory cache is cold (e.g. first message after restart).

        Cross-restart continuity hook. Idempotent: warm-cache calls no-op.
        MUST run before any handler reads `_user_agent` (directly or via
        `_get_agent_name_for_user` / `_get_runner_for_user`); otherwise
        `/start`, `/agents`, and first-message routing fall back to
        `default_agent` regardless of the user's last session.

        `list_all_sessions(app_name, user_id)` queries across every agent
        (multi-agent runners share app_name) ordered by last_update_time
        DESC. Top row's `last_agent` (or fallback `agent_name` for legacy
        rows) is the user's most recent active agent.
        """
        if not self.multi_agent or user_id in self._user_agent:
            return
        try:
            any_runner = next(iter(self.runners.values()))
            all_sessions = await self.session_service.list_all_sessions(
                any_runner.app_name, user_id
            )
            if not all_sessions:
                return
            latest = all_sessions[0]
            restored_agent = latest.last_agent or latest.agent_name
            if restored_agent and restored_agent in self.runners:
                self._user_agent[user_id] = restored_agent
                # Warm session cache so subsequent _get_session_id_for_user
                # skips its own DB roundtrip.
                if user_id not in self._user_session:
                    self._user_session[user_id] = latest.id
                logger.info(
                    "Telegram last-agent restore completed for agent=%s",
                    restored_agent,
                )
        except Exception as e:
            logger.warning(
                "last_agent restore failed: %s",
                public_exception_summary(e),
            )

    async def _get_session_id_for_user(self, user_id: str) -> str:
        """Get or auto-resume the session_id for a user.

        Cold-cache path (after restart or first message): restore last
        active agent via `_ensure_user_agent_loaded`, then look up the
        session for that agent. Warm-cache path: return cached session
        id immediately.
        """
        if user_id in self._user_session:
            return self._user_session[user_id]

        # Cold-cache: restore last active agent + session from DB.
        await self._ensure_user_agent_loaded(user_id)
        if user_id in self._user_session:
            return self._user_session[user_id]

        runner = self._get_runner_for_user(user_id)
        agent_name = self._get_agent_name_for_user(user_id)

        try:
            sessions = await self.session_service.list_sessions(
                runner.app_name, user_id, agent_name=agent_name
            )
            if sessions:
                sid = sessions[0].id
                if isinstance(sid, str) and sid:
                    self._user_session[user_id] = sid
                    return sid
        except Exception as exc:
            logger.warning(
                "Telegram session restore failed; starting a new session: %s",
                public_exception_summary(exc),
            )

        # No existing session — use a default ID; Runner will create it
        import uuid
        sid = str(uuid.uuid4())
        self._user_session[user_id] = sid
        return sid

    # ------------------------------------------------------------------
    # Application builder
    # ------------------------------------------------------------------

    def build_application(self) -> Any:
        """Build the Telegram Application and register handlers."""
        try:
            from telegram.ext import (
                ApplicationBuilder,
                CallbackQueryHandler,
                CommandHandler,
                MessageHandler,
                filters,
            )
        except ImportError:
            raise ImportError(
                "python-telegram-bot is required for Telegram support. "
                "Install with: pip install 'python-telegram-bot>=20.0'"
            ) from None

        # Filters on the emitting loggers cover both direct and root handlers.
        # The filter stores no tokens and stays active for all bridges in the process.
        for name in ("httpx", "telegram.Bot", "telegram.ext.ExtBot"):
            logging.getLogger(name).addFilter(_redact_telegram_request_log)

        builder = (
            ApplicationBuilder()
            .token(self.bot_token)
            .post_init(self._post_init)
            .post_shutdown(self._post_shutdown)
        )

        # Use the Agent-scoped Telegram settings. Process proxy variables remain
        # a backwards-compatible fallback when the bridge is built directly.
        from telegram.request import HTTPXRequest

        request_options: dict[str, Any] = {
            "connect_timeout": self._connect_timeout,
            "read_timeout": self._read_timeout,
        }
        if self._proxy_url:
            request_options["proxy"] = self._proxy_url
            logger.info("Telegram proxy configured")
        builder = builder.request(HTTPXRequest(**request_options)).get_updates_request(
            HTTPXRequest(**request_options)
        )

        self.app = builder.build()
        self.app.add_error_handler(self._handle_application_error)
        self.app.add_handler(CommandHandler("start", self._handle_start))
        self.app.add_handler(CommandHandler("help", self._handle_help))
        self.app.add_handler(CommandHandler("clear", self._handle_clear))
        self.app.add_handler(CommandHandler("history", self._handle_history))
        self.app.add_handler(CommandHandler("sessions", self._handle_sessions))
        self.app.add_handler(CommandHandler("new", self._handle_new_session))
        self.app.add_handler(CommandHandler("load_history", self._handle_import))
        self.app.add_handler(CommandHandler("session", self._handle_session_switch))
        self.app.add_handler(CommandHandler("agents", self._handle_agents))
        self.app.add_handler(CommandHandler("agent", self._handle_agent_switch))
        self.app.add_handler(CallbackQueryHandler(self._handle_callback))
        self.app.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self._enqueue_message)
        )
        self.app.add_handler(
            MessageHandler(filters.COMMAND, self._handle_unknown_command)
        )
        return self.app

    async def _handle_application_error(self, update: Any, context: Any) -> None:
        """Classify Telegram errors; retry networks and fail fast on conflicts."""
        from telegram.error import Conflict, NetworkError

        error = getattr(context, "error", None)
        if not isinstance(error, BaseException):
            logger.error("Telegram application reported an unknown error")
            return

        summary = public_exception_summary(error)
        if isinstance(error, Conflict):
            if self._polling_conflict_seen.is_set():
                return
            self._polling_conflict_seen.set()
            logger.error(
                "Telegram polling conflict: this bot token is already being "
                "polled by another process or service. Stopping this Telegram "
                "bridge; stop the duplicate poller, then restart SoulBot."
            )
            application = getattr(context, "application", None) or self.app
            stop_running = getattr(application, "stop_running", None)
            if not callable(stop_running):
                logger.error(
                    "Telegram polling conflict could not stop cleanly: "
                    "Application.stop_running is unavailable"
                )
                return
            try:
                result = stop_running()
                if inspect.isawaitable(result):
                    await result
            except Exception as stop_exc:
                logger.error(
                    "Telegram polling conflict could not stop cleanly: %s",
                    public_exception_summary(stop_exc),
                )
            return
        if isinstance(error, NetworkError):
            if update is None:
                logger.warning(
                    "Telegram polling network error; automatic retry remains active: %s",
                    summary,
                )
            else:
                logger.warning("Telegram network operation failed: %s", summary)
            return

        logger.error("Telegram update handler failed: %s", summary)

    async def _post_init(self, application: Any) -> None:
        """Register bot commands with Telegram and run startup coroutines."""
        from telegram import BotCommand

        commands = [
            BotCommand(name, description)
            for name, description, _usage in self._command_specs()
        ]
        await application.bot.set_my_commands(commands)

        if self._bus and not self._bus_subscribed:
            self._bus.subscribe("schedule.executed", self._on_schedule_executed)
            self._bus_subscribed = True

        # Run startup coroutines (e.g. CronScheduler.start)
        for coro_fn in self._on_startup:
            try:
                await coro_fn()
            except Exception as exc:
                logger.error(
                    "Startup callback failed: %s",
                    public_exception_summary(exc),
                )
        self._startup_error = None
        self._connection_state = "ONLINE"
        self._running = True
        self._startup_ready.set()
        logger.info("Telegram Bot polling online")

    async def _post_shutdown(self, _application: Any) -> None:
        """Run owned cleanup callbacks and release the EventBus subscription."""
        for callback in self._on_shutdown:
            try:
                result = callback()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.warning(
                    "Shutdown callback failed: %s",
                    public_exception_summary(exc),
                )
        if self._bus and self._bus_subscribed:
            self._bus.unsubscribe("schedule.executed", self._on_schedule_executed)
            self._bus_subscribed = False
        if self._owns_run_manager:
            try:
                await self._run_manager.shutdown()
            except Exception as exc:
                logger.warning(
                    "Run manager shutdown failed: %s",
                    public_exception_summary(exc),
                )
        try:
            from ..models.acp_llm import ACPLlm

            await ACPLlm.close_current_loop_pools()
        except Exception as exc:
            logger.warning(
                "ACP pool shutdown failed: %s",
                public_exception_summary(exc),
            )

    # ------------------------------------------------------------------
    # InlineKeyboard builder
    # ------------------------------------------------------------------

    def _build_agent_keyboard(self, user_id: str) -> Any:
        """Build InlineKeyboard with agent selection buttons."""
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        current = self._get_agent_name_for_user(user_id)
        buttons = []
        row: list[Any] = []
        for name, r in self.runners.items():
            label = r.agent.name
            if name == current:
                label = f"🤖 {label}"
            row.append(InlineKeyboardButton(label, callback_data=f"agent:{name}"))
            if len(row) >= 2:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)
        return InlineKeyboardMarkup(buttons)

    # ------------------------------------------------------------------
    # Command handlers
    # ------------------------------------------------------------------

    def _command_specs(self) -> tuple[tuple[str, str, str], ...]:
        specs = _BASE_COMMAND_SPECS
        if self.multi_agent:
            specs += _MULTI_AGENT_COMMAND_SPECS
        return specs

    def _command_help_html(self) -> str:
        lines = ["<b>SoulBot commands</b>", ""]
        for _name, description, usage in self._command_specs():
            lines.append(f"<code>{usage}</code> — {_escape_html(description)}")
        return "\n".join(lines)

    async def _handle_help(self, update: Any, context: Any) -> None:
        """/help — show every command available in the current mode."""
        from telegram.constants import ParseMode

        if self._resolve_update_user_id(update) is None:
            return
        await update.message.reply_text(
            self._command_help_html(),
            parse_mode=ParseMode.HTML,
        )

    async def _handle_unknown_command(self, update: Any, context: Any) -> None:
        """Return an actionable response instead of dropping unknown commands."""
        from telegram.constants import ParseMode

        if self._resolve_update_user_id(update) is None:
            return
        await update.message.reply_text(
            "Unknown command. Use /help to list available commands.\n\n"
            + self._command_help_html(),
            parse_mode=ParseMode.HTML,
        )

    async def _handle_start(self, update: Any, context: Any) -> None:
        """/start — show agent info or agent selection menu."""
        from telegram.constants import ParseMode

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return

        if self.multi_agent:
            # Restore last-active agent from DB if cache is cold (post-restart).
            await self._ensure_user_agent_loaded(user_id)
            # Multi-agent: show current agent + selection menu
            current = self._get_agent_name_for_user(user_id)
            lines = [
                "<b>SoulBot</b>",
                "",
                f"Current: <b>{_escape_html(current)}</b>",
                "",
                "Available Agents:",
            ]
            for name, r in self.runners.items():
                desc = r.agent.description or ""
                marker = " (current)" if name == current else ""
                lines.append(f"  • <b>{_escape_html(name)}</b>{marker}: {_escape_html(desc)}")
            lines.append("")
            lines.append("Use /agents to switch agents and /help for all commands.")

            await update.message.reply_text(
                "\n".join(lines),
                parse_mode=ParseMode.HTML,
                reply_markup=self._build_agent_keyboard(user_id),
            )
        else:
            # Single agent: show info
            agent = self.runner.agent
            lines = [
                f"<b>{_escape_html(agent.name)}</b>",
                "",
                f"Model: <code>{_escape_html(agent.model or 'default')}</code>",
            ]
            if agent.description:
                lines.append(f"Description: {_escape_html(agent.description)}")
            lines.append("")
            lines.append("Send a message to start chatting.")
            lines.append("Use /help to list all commands.")

            await update.message.reply_text(
                "\n".join(lines), parse_mode=ParseMode.HTML,
            )

    async def _handle_agents(self, update: Any, context: Any) -> None:
        """/agents — list available agents with selection buttons."""
        from telegram.constants import ParseMode

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return

        if not self.multi_agent:
            agent = self.runner.agent
            await update.message.reply_text(
                f"Current agent: <b>{_escape_html(agent.name)}</b>",
                parse_mode=ParseMode.HTML,
            )
            return

        await self._ensure_user_agent_loaded(user_id)
        current = self._get_agent_name_for_user(user_id)

        lines = ["<b>Available Agents:</b>", ""]
        for name, r in self.runners.items():
            marker = " (current)" if name == current else ""
            desc = r.agent.description or ""
            lines.append(
                f"  • <b>{_escape_html(name)}</b>{marker}\n"
                f"    {_escape_html(desc)}"
            )

        await update.message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=self._build_agent_keyboard(user_id),
        )

    async def _handle_agent_switch(self, update: Any, context: Any) -> None:
        """/agent <name> — switch to a specific agent."""
        from telegram.constants import ParseMode

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return

        if not self.multi_agent:
            await update.message.reply_text("Only one agent available.")
            return

        args = context.args
        if not args:
            await self._handle_agents(update, context)
            return

        target = args[0]
        if target not in self.runners:
            names = ", ".join(self.runners.keys())
            await update.message.reply_text(f"Unknown agent: {target}\nAvailable: {names}")
            return

        await self._switch_agent(user_id, target)

        agent = self.runners[target].agent
        await update.message.reply_text(
            f"Switched to <b>{_escape_html(agent.name)}</b>\n"
            f"{_escape_html(agent.description or '')}",
            parse_mode=ParseMode.HTML,
        )

    async def _handle_callback(self, update: Any, context: Any) -> None:
        """Handle InlineKeyboard button clicks."""
        from telegram.constants import ParseMode

        query = update.callback_query
        await query.answer()

        if not query.data or not query.data.startswith("agent:"):
            return

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        agent_name = query.data.split(":", 1)[1]
        if agent_name not in self.runners:
            await query.edit_message_text("Agent not found.")
            return
        await self._switch_agent(user_id, agent_name)

        agent = self.runners[agent_name].agent
        await query.edit_message_text(
            f"Connected to <b>{_escape_html(agent.name)}</b>\n"
            f"Model: <code>{_escape_html(agent.model or 'default')}</code>\n"
            f"{_escape_html(agent.description or '')}\n\n"
            f"Send a message to start chatting.",
            parse_mode=ParseMode.HTML,
        )

    async def _switch_agent(self, user_id: str, agent_name: str) -> None:
        """Switch Agent and restore that Agent's own latest Session lazily."""
        previous_agent = self._get_agent_name_for_user(user_id)
        self._user_agent[user_id] = agent_name
        if previous_agent != agent_name:
            self._user_session.pop(user_id, None)
        logger.info("Telegram user switched to agent: %s", agent_name)

    async def _handle_clear(self, update: Any, context: Any) -> None:
        """/clear — start a new session (old session kept in history)."""
        import uuid as _uuid

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        # Restore last-active agent first so the next message routes there,
        # not to default_agent. Without this, setting _user_session below
        # makes _get_session_id_for_user short-circuit past the restore.
        await self._ensure_user_agent_loaded(user_id)
        # Switch to a new session (old session preserved for /sessions)
        new_sid = str(_uuid.uuid4())
        self._user_session[user_id] = new_sid
        await update.message.reply_text("New session started. Send a message to begin.")

    async def _handle_history(self, update: Any, context: Any) -> None:
        """/history — show recent conversation history (from SQLite)."""
        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        await self._ensure_user_agent_loaded(user_id)
        agent_name = self._get_agent_name_for_user(user_id)
        history_app = self._get_runner_for_user(user_id).app_name

        # Prefer durable history, scoped to the selected Session exactly as
        # the command and user guide promise.
        if self._history_service:
            session_id = await self._get_session_id_for_user(user_id)
            try:
                from ..history import history_for_app
                scoped = history_for_app(self._history_service, history_app)
                messages = await scoped.get_recent_session_history(
                    session_id,
                    user_id=user_id,
                    agent=agent_name,
                    limit=20,
                )
            except Exception as exc:
                logger.warning(
                    "Telegram history query failed: %s",
                    public_exception_summary(exc),
                )
                await update.message.reply_text(
                    "Unable to read conversation history. Please try again."
                )
                return

            if not messages:
                await update.message.reply_text("No conversation history.")
                return

            from datetime import datetime
            from telegram.constants import ParseMode

            lines: list[str] = []
            for m in messages:
                dt = datetime.fromtimestamp(m.created_at).strftime("%H:%M")
                role = "You" if m.role == "user" else "Bot"
                snippet = m.content[:100]
                if len(m.content) > 100:
                    snippet += "..."
                lines.append(
                    f"[{_escape_html(dt)}] "
                    f"<b>{_escape_html(role)}</b>: {_escape_html(snippet)}"
                )

            await update.message.reply_text(
                "\n".join(lines), parse_mode=ParseMode.HTML,
            )
            return

        # Fallback: read from session events
        session_id = await self._get_session_id_for_user(user_id)
        runner = self._get_runner_for_user(user_id)
        session = await self.session_service.get_session(
            runner.app_name, user_id, session_id,
        )
        if session is None or not session.events:
            await update.message.reply_text("No conversation history.")
            return

        lines = []
        count = 0
        for ev in reversed(session.events):
            if (
                ev.partial
                or ev.internal
                or ev.synthetic
                or not ev.content
                or not ev.content.parts
            ):
                continue
            for part in ev.content.parts:
                # doc 293: preview the delivered message, never the reasoning.
                if part.text and getattr(part, "thought", None) is not True:
                    role = "You" if ev.author == "user" else ev.author
                    snippet = part.text[:100]
                    if len(part.text) > 100:
                        snippet += "..."
                    lines.append(f"<b>{_escape_html(role)}</b>: {_escape_html(snippet)}")
                    count += 1
                    break
            if count >= 10:
                break

        lines.reverse()
        if not lines:
            await update.message.reply_text("No conversation history.")
            return

        from telegram.constants import ParseMode

        await update.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.HTML,
        )

    # ------------------------------------------------------------------
    # Session management commands
    # ------------------------------------------------------------------

    async def _handle_sessions(self, update: Any, context: Any) -> None:
        """/sessions [page] — list the current Agent's sessions."""
        from datetime import datetime
        from telegram.constants import ParseMode

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        await self._ensure_user_agent_loaded(user_id)
        runner = self._get_runner_for_user(user_id)
        agent_name = self._get_agent_name_for_user(user_id)
        try:
            sessions = await self.session_service.list_sessions(
                runner.app_name,
                user_id,
                agent_name=agent_name,
            )
        except Exception as exc:
            logger.warning(
                "Telegram session listing failed: %s",
                public_exception_summary(exc),
            )
            await update.message.reply_text(
                "Unable to list sessions. Please try again."
            )
            return

        if not sessions:
            await update.message.reply_text(
                f"No sessions found for {agent_name}. Send a message to start."
            )
            return

        raw_args = getattr(context, "args", None)
        args = raw_args if isinstance(raw_args, (list, tuple)) else []
        try:
            page = int(args[0]) if args else 1
        except (TypeError, ValueError):
            await update.message.reply_text("Usage: /sessions [page]")
            return

        page_size = 20
        page_count = max(1, (len(sessions) + page_size - 1) // page_size)
        if page < 1 or page > page_count:
            await update.message.reply_text(
                f"Invalid page. Available pages: 1-{page_count}."
            )
            return

        start = (page - 1) * page_size
        visible_sessions = sessions[start:start + page_size]
        current_sid = self._user_session.get(user_id)
        lines = [
            f"<b>Sessions for {_escape_html(agent_name)}:</b>",
            f"Page {page}/{page_count} · Total {len(sessions)}",
            "",
        ]
        for idx, s in enumerate(visible_sessions, start + 1):
            dt = datetime.fromtimestamp(s.last_update_time).strftime("%m-%d %H:%M")
            title = s.title or s.id[:8]
            marker = " (current)" if s.id == current_sid else ""
            lines.append(
                f"  {idx}. [{_escape_html(dt)}] "
                f"<b>{_escape_html(title)}</b>{marker}"
            )
        lines.append("")
        lines.append("/session &lt;number&gt; to switch | /new to create")
        if page_count > 1:
            lines.append("/sessions &lt;page&gt; to view another page")

        await update.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.HTML,
        )

    async def _handle_new_session(self, update: Any, context: Any) -> None:
        """/new — create a new session."""
        import uuid as _uuid

        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        await self._ensure_user_agent_loaded(user_id)
        new_sid = str(_uuid.uuid4())
        self._user_session[user_id] = new_sid
        await update.message.reply_text(
            "New session created. Send a message to begin.\n"
            "Use /load_history to import previous chat history."
        )

    async def _handle_import(self, update: Any, context: Any) -> None:
        """/load_history — import recent history into the current session."""
        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return

        if not self._history_service:
            await update.message.reply_text("History service not available.")
            return

        await self._ensure_user_agent_loaded(user_id)
        agent_name = self._get_agent_name_for_user(user_id)
        session_id = await self._get_session_id_for_user(user_id)
        runner = self._get_runner_for_user(user_id)

        # Get or create the session
        session = await self.session_service.get_session(
            runner.app_name, user_id, session_id,
        )
        if session is None:
            session = await self.session_service.create_session(
                runner.app_name, user_id, agent_name=agent_name,
                session_id=session_id,
            )

        from ..history import import_history_to_session

        try:
            imported = await import_history_to_session(
                self._history_service, self.session_service, session,
                user_id, agent_name,
            )
        except Exception as exc:
            logger.warning(
                "History import failed: %s",
                public_exception_summary(exc),
            )
            await update.message.reply_text("Failed to import history.")
            return

        if imported == 0:
            await update.message.reply_text(
                f"No previous history found for {agent_name}."
            )
        else:
            await update.message.reply_text(
                f"Imported {imported} messages into current session."
            )

    async def _handle_session_switch(self, update: Any, context: Any) -> None:
        """/session <number> — switch to a session by its list number."""
        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        args = context.args
        if not args:
            await self._handle_sessions(update, context)
            return

        try:
            idx = int(args[0])
        except (ValueError, IndexError):
            await update.message.reply_text("Usage: /session <number>")
            return

        await self._ensure_user_agent_loaded(user_id)
        runner = self._get_runner_for_user(user_id)
        agent_name = self._get_agent_name_for_user(user_id)
        try:
            sessions = await self.session_service.list_sessions(
                runner.app_name,
                user_id,
                agent_name=agent_name,
            )
        except Exception as exc:
            logger.warning(
                "Telegram session switch listing failed: %s",
                public_exception_summary(exc),
            )
            await update.message.reply_text(
                "Unable to list sessions. Please try again."
            )
            return

        if idx < 1 or idx > len(sessions):
            await update.message.reply_text(
                f"Invalid session number. Use /sessions to see available (1-{len(sessions)})."
            )
            return

        target = sessions[idx - 1]
        self._user_session[user_id] = target.id

        title = target.title or target.id[:8]
        await update.message.reply_text(
            f"Switched to session: {title} (agent: {agent_name})"
        )

    # ------------------------------------------------------------------
    # Message handler (core: producer-consumer streaming)
    # ------------------------------------------------------------------

    async def _on_schedule_executed(self, event: Any) -> None:
        """Handle schedule.executed events — deliver results to Telegram users."""
        data = event.data
        origin_channel = data.get("origin_channel", "")

        # Only handle telegram and heartbeat origins
        if origin_channel not in ("telegram", "heartbeat"):
            return

        result = data.get("result", "")
        if not result:
            return

        if origin_channel == "heartbeat":
            await self._broadcast_heartbeat(data)
            return

        # Telegram origin — deliver to the originating user
        origin_user = data.get("origin_user", "")
        chat_id = self._user_chat_cache.get(origin_user)
        if not chat_id:
            logger.warning("Schedule result has no cached Telegram chat destination")
            return

        entry_id = data.get("entry_id", "")
        from_agent = data.get("from_agent", "")
        to_agent = data.get("to_agent", "")
        header = f"[Schedule: {entry_id}]" if entry_id else "[Schedule]"
        if from_agent and to_agent and from_agent != to_agent:
            header = f"**{to_agent}** (from {from_agent}) {header}"
        elif to_agent:
            header = f"**{to_agent}** {header}"
        text = f"{header}\n{result[:4000]}"

        if self.app and self.app.bot:
            from telegram.constants import ParseMode

            html = md_to_html(text)
            try:
                await self.app.bot.send_message(
                    chat_id=chat_id, text=html, parse_mode=ParseMode.HTML,
                )
            except Exception:
                try:
                    await self.app.bot.send_message(chat_id=chat_id, text=text)
                except Exception as exc:
                    logger.error(
                        "Failed to send schedule result: %s",
                        public_exception_summary(exc),
                    )

    async def _broadcast_heartbeat(self, data: dict) -> None:
        """Broadcast a registered Agent's heartbeat to this bridge's chats."""
        to_agent = data.get("to_agent")
        if not isinstance(to_agent, str) or to_agent not in self.runners:
            return

        result = data.get("result", "")[:4000]
        header = f"**{to_agent}** [Heartbeat]"
        text = f"{header}\n{result}"

        if not self.app or not self.app.bot:
            return

        from telegram.constants import ParseMode

        html = md_to_html(text)
        for chat_id in set(self._user_chat_cache.values()):
            try:
                await self.app.bot.send_message(
                    chat_id=chat_id, text=html, parse_mode=ParseMode.HTML,
                )
            except Exception:
                try:
                    await self.app.bot.send_message(chat_id=chat_id, text=text)
                except Exception as exc:
                    logger.warning(
                        "Failed to broadcast heartbeat: %s",
                        public_exception_summary(exc),
                    )

    async def _enqueue_message(self, update: Any, context: Any) -> None:
        """Resolve routing in update order, then track the long run separately."""
        user_id = self._resolve_update_user_id(update)
        if user_id is None:
            return
        session_id = await self._get_session_id_for_user(user_id)
        coroutine = self._handle_message(
            update,
            context,
            user_id=user_id,
            session_id=session_id,
        )
        create_task = getattr(getattr(context, "application", None), "create_task", None)
        if callable(create_task):
            create_task(coroutine, update=update, name="telegram-agent-run")
            return
        # Direct embedding and unit-test contexts may not expose Application.
        await coroutine

    async def _handle_message(
        self,
        update: Any,
        context: Any,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
    ) -> None:
        """Route one message and stream ACP text without presentation transforms."""
        from telegram.constants import ChatAction
        from ..events import Event
        from ..input_origin import _interactive_run_config
        from ..runs import SessionKey

        user_message = update.message.text
        admitted_user_id = self._resolve_update_user_id(update)
        if admitted_user_id is None or (user_id is not None and user_id != admitted_user_id):
            return
        user_id = admitted_user_id
        if session_id is None:
            session_id = await self._get_session_id_for_user(user_id)

        # Cache user_id → chat_id for scheduled task delivery
        self._user_chat_cache[user_id] = update.effective_chat.id

        runner = self._get_runner_for_user(user_id)
        logger.info(
            "Telegram message received (agent=%s, chars=%d)",
            runner.agent.name,
            len(user_message),
        )

        # Send typing indicator
        try:
            await context.bot.send_chat_action(
                chat_id=update.effective_chat.id, action=ChatAction.TYPING,
            )
        except Exception as exc:
            logger.debug(
                "Telegram typing indicator failed: %s",
                public_exception_summary(exc),
            )

        # The placeholder is edited in place. It is never part of the ACP text.
        placeholder = await update.message.reply_text("...")

        try:
            # This buffer is append-only. The ACP adapter has already applied
            # the typed SHOW_THOUGHTS disclosure policy; Telegram never guesses,
            # filters, or rewrites the ordinary Content it receives.
            buffer: dict[str, Any] = {
                "text": "",
                "done": False,
                "error": None,
                "_turn_partial": "",
            }
            buffer_changed = asyncio.Event()

            # Producer: append every visible response delta in receive order.
            async def producer() -> None:
                try:
                    key = SessionKey(runner.app_name, user_id, session_id)
                    record = await self._run_manager.start_run(
                        runner=runner,
                        key=key,
                        message=user_message,
                        source_channel="telegram",
                        run_config=_interactive_run_config(
                            runner,
                            user_id=user_id,
                            session_id=session_id,
                            streaming=True,
                            max_message_length=3000,
                            context={
                                "channel": "telegram",
                                "user_id": user_id,
                                "origin_channel": "telegram",
                                "origin_user": user_id,
                            },
                        ),
                    )
                    async for durable_event in self._run_manager.subscribe(
                        record.run_id,
                        key=record.key,
                    ):
                        event = Event.model_validate_json(durable_event.event_json)
                        if event.reasoning is not None and event.reasoning.text:
                            reasoning_text = event.reasoning.text
                            buffer["text"] += reasoning_text

                        if event.partial and event.content and event.content.parts:
                            for part in event.content.parts:
                                if part.text:
                                    buffer["text"] += part.text
                                    buffer["_turn_partial"] += part.text

                        if event.error_code:
                            buffer["error"] = (
                                f"{event.error_code}: {event.error_message or ''}"
                            )

                        if (
                            not event.partial
                            and event.content
                            and event.content.parts
                        ):
                            final_text = ""
                            for part in event.content.parts:
                                if part.text:
                                    final_text += part.text
                            if final_text:
                                partial_text = buffer["_turn_partial"]
                                if not partial_text:
                                    buffer["text"] += final_text
                                elif final_text.startswith(partial_text):
                                    buffer["text"] += final_text[len(partial_text) :]
                                elif not partial_text.startswith(final_text):
                                    logger.debug(
                                        "Ignoring non-verbatim final snapshot after "
                                        "ACP partial delivery (partial_chars=%d, "
                                        "final_chars=%d)",
                                        len(partial_text),
                                        len(final_text),
                                    )

                        # A complete event closes the current LLM turn. Tool
                        # control events are intentionally not synthesized into
                        # user-visible text.
                        if not event.partial:
                            buffer["_turn_partial"] = ""
                        buffer_changed.set()
                except Exception as e:
                    error_summary = public_exception_summary(e)
                    logger.error("Telegram producer error: %s", error_summary)
                    buffer["error"] = error_summary
                finally:
                    buffer["done"] = True
                    buffer_changed.set()

            # Consumer: update the same message with the complete raw prefix.
            # Telegram's hard message limit is the only allowed split point;
            # joining all physical messages always reconstructs buffer["text"].
            async def consumer() -> None:
                messages: list[Any] = [placeholder]
                rendered: list[str] = [""]
                consecutive_failures = 0
                final_failures = 0

                while True:
                    buffer_changed.clear()
                    current = buffer["text"]
                    if buffer["done"] and buffer["error"]:
                        separator = "\n\n" if current else ""
                        current += f"{separator}Error: {buffer['error']}"
                    if buffer["done"] and not current:
                        current = "(empty response)"

                    try:
                        chunks = _chunk_plain_text(current, _CHUNK_LIMIT)
                        all_rendered = True
                        for index, chunk in enumerate(chunks):
                            if index >= len(messages):
                                messages.append(await _reply_plain(update.message, chunk))
                                rendered.append(chunk)
                                continue
                            if rendered[index] == chunk:
                                continue
                            changed = await _edit_plain(
                                context.bot,
                                messages[index].chat_id,
                                messages[index].message_id,
                                chunk,
                            )
                            if changed:
                                rendered[index] = chunk
                            else:
                                all_rendered = False

                        if buffer["done"] and all_rendered and len(rendered) >= len(chunks):
                            delivered = "".join(rendered[: len(chunks)])
                            if delivered != current:
                                raise RuntimeError(
                                    "Telegram delivery reconciliation failed"
                                )
                            logger.info(
                                "Telegram ACP delivery completed (chars=%d, chunks=%d)",
                                len(current),
                                len(chunks),
                            )
                            break
                        consecutive_failures = 0
                        final_failures = 0
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        consecutive_failures += 1
                        logger.warning(
                            "Telegram ACP delivery attempt failed; execution continues "
                            "(attempt=%d, done=%s): %s",
                            consecutive_failures,
                            buffer["done"],
                            public_exception_summary(exc),
                        )
                        if buffer["done"]:
                            final_failures += 1
                            if final_failures >= len(
                                _DELIVERY_FINAL_RETRY_DELAYS_SECONDS
                            ):
                                logger.error(
                                    "Telegram ACP delivery remained incomplete after "
                                    "%d final attempts (received_chars=%d)",
                                    final_failures,
                                    len(current),
                                )
                                break
                            await asyncio.sleep(
                                _DELIVERY_FINAL_RETRY_DELAYS_SECONDS[
                                    final_failures - 1
                                ]
                            )
                            continue
                        await asyncio.sleep(
                            min(
                                consecutive_failures
                                * _DELIVERY_RETRY_INTERVAL_SECONDS,
                                10.0,
                            )
                        )
                        continue
                    try:
                        await asyncio.wait_for(
                            buffer_changed.wait(),
                            timeout=_STREAM_UPDATE_INTERVAL_SECONDS,
                        )
                    except asyncio.TimeoutError:
                        pass

            # Channel delivery is subordinate to execution. A Telegram edit or
            # send failure is retried by the consumer and must never cancel ACP.
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(producer())
                tasks.create_task(consumer())

        except Exception as e:
            error_summary = public_exception_summary(e)
            logger.error("Telegram handler error: %s", error_summary)
            try:
                await context.bot.edit_message_text(
                    chat_id=placeholder.chat_id,
                    message_id=placeholder.message_id,
                    text=f"Error: {error_summary}",
                )
            except Exception as notify_exc:
                logger.warning(
                    "Telegram error notification failed: %s",
                    public_exception_summary(notify_exc),
                )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start_in_thread(self) -> None:
        """Start Telegram Long Polling in a supervised background thread.

        Creates an independent event loop so it doesn't block
        the main asyncio loop (e.g. uvicorn). Network bootstrap failures retry
        with bounded, interruptible backoff while Web startup continues.
        """

        def _run() -> None:
            attempts = len(self._startup_retry_delays) + 1
            terminal_state: str | None = None
            try:
                for attempt_index in range(attempts):
                    if self._stop_requested.is_set():
                        break

                    self._startup_ready.clear()
                    self._connection_state = (
                        "STARTING" if attempt_index == 0 else "RETRYING"
                    )
                    retry_delay: float | None = None
                    loop = asyncio.new_event_loop()
                    self._loop = loop
                    asyncio.set_event_loop(loop)
                    app: Any = None
                    try:
                        self.build_application()
                        app = self.app
                        if self._stop_requested.is_set():
                            break

                        # Probe initialization ourselves so a transient getMe
                        # timeout is handled by this supervisor without PTB's
                        # full bootstrap traceback. run_polling sees the app as
                        # initialized and proceeds to post_init/polling.
                        loop.run_until_complete(app.initialize())
                        if self._stop_requested.is_set():
                            break

                        from telegram import Update

                        app.run_polling(
                            allowed_updates=Update.ALL_TYPES,
                            bootstrap_retries=0,
                            close_loop=False,
                        )
                        if self._stop_requested.is_set():
                            break
                        if self._polling_conflict_seen.is_set():
                            terminal_state = "OFFLINE"
                            break
                        raise RuntimeError("Telegram polling stopped unexpectedly")
                    except Exception as exc:
                        self._startup_ready.clear()
                        self._running = False
                        if self._stop_requested.is_set():
                            break

                        self._startup_error = exc
                        transient = _is_transient_telegram_startup_error(exc)
                        if transient and attempt_index < len(
                            self._startup_retry_delays
                        ):
                            retry_delay = self._startup_retry_delays[attempt_index]
                            self._connection_state = "RETRYING"
                            logger.warning(
                                "Telegram startup network error on attempt %d/%d: "
                                "%s; retrying in %.0fs",
                                attempt_index + 1,
                                attempts,
                                public_exception_summary(exc),
                                retry_delay,
                            )
                        else:
                            terminal_state = "OFFLINE"
                            logger.error(
                                "Telegram startup failed after %d/%d attempts: %s. "
                                "Web remains available; check Telegram network/proxy settings.",
                                attempt_index + 1,
                                attempts,
                                public_exception_summary(exc),
                            )
                    finally:
                        if app is not None and not loop.is_closed():
                            with suppress(Exception):
                                loop.run_until_complete(app.shutdown())
                        if not loop.is_closed():
                            loop.close()
                        self.app = None
                        self._loop = None

                    if retry_delay is None:
                        break
                    if self._stop_requested.wait(retry_delay):
                        break
            finally:
                self._running = False
                self._startup_ready.clear()
                if self._stop_requested.is_set():
                    terminal_state = "STOPPED"
                with self._lifecycle_lock:
                    if self._thread is threading.current_thread():
                        self._thread = None
                    if terminal_state is not None:
                        self._connection_state = terminal_state

        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested.clear()
            self._startup_ready.clear()
            self._polling_conflict_seen.clear()
            self._startup_error = None
            self._connection_state = "STARTING"
            self._loop = None
            self._thread = threading.Thread(
                target=_run, daemon=True, name="telegram-bot",
            )
            thread = self._thread
            thread.start()

    def stop(self) -> None:
        """Stop Telegram Bot polling."""
        self._stop_requested.set()
        self._running = False
        self._connection_state = "STOPPED"
        self._startup_ready.clear()
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                # run_polling() owns the loop and performs updater.stop(),
                # Application.stop(), shutdown(), and post_shutdown() in its
                # finally block once run_forever() returns.
                loop.call_soon_threadsafe(loop.stop)
            except Exception as exc:
                logger.warning(
                    "Telegram shutdown did not complete cleanly: %s",
                    public_exception_summary(exc),
                )
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread_alive = thread.is_alive()
            if thread_alive:
                thread.join(timeout=10)
                thread_alive = thread.is_alive()
                if thread_alive:
                    logger.warning(
                        "Telegram polling thread did not stop within 10 seconds"
                    )
            if not thread_alive:
                with self._lifecycle_lock:
                    if self._thread is thread:
                        self._thread = None
        logger.info("Telegram Bot stopped")
