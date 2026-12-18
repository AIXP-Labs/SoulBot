"""Tests for Telegram Bridge connector."""

import asyncio
import time
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from soulbot.connect.telegram import (
    TelegramBridge,
    _chunk_markdown,
    _chunk_plain_text,
    _display_width,
    _edit_html,
    _escape_html,
    _extract_tables,
    _is_transient_telegram_startup_error,
    _pad_to_width,
    _render_table_cards,
    _reply_html,
    _retry_after_seconds,
    _summarize_tool_response,
    _strip_md,
    md_to_html,
)
from soulbot.events import Content, Event, Part


# ---------------------------------------------------------------------------
# md_to_html tests
# ---------------------------------------------------------------------------


class TestEscapeHtml:
    def test_escape_ampersand(self):
        assert _escape_html("A & B") == "A &amp; B"

    def test_escape_lt_gt(self):
        assert _escape_html("<div>") == "&lt;div&gt;"

    def test_no_escape_needed(self):
        assert _escape_html("hello") == "hello"


class TestRetryAfterSeconds:
    def test_accepts_numeric_and_timedelta_values(self):
        assert _retry_after_seconds(12) == 12.0
        assert _retry_after_seconds(timedelta(seconds=45)) == 45.0

    @pytest.mark.parametrize("value", [None, "invalid", 0, -1, float("inf")])
    def test_invalid_values_use_small_safe_delay(self, value):
        assert _retry_after_seconds(value) == 1.0


def test_telegram_startup_retry_classification_matches_real_provider_errors():
    from telegram.error import InvalidToken, TimedOut

    assert _is_transient_telegram_startup_error(TimedOut()) is True
    assert _is_transient_telegram_startup_error(InvalidToken()) is False


class TestToolResponseSummary:
    def test_redacts_sensitive_values_recursively(self):
        summary = _summarize_tool_response({
            "entry_id": "remind_water",
            "status": "active",
            "api_key": "must-not-appear",
            "nested": {
                "access_token": "nested-secret",
                "url": "https://user:password@example.invalid/path",
            },
        })

        assert "remind_water" in summary
        assert "active" in summary
        assert "must-not-appear" not in summary
        assert "nested-secret" not in summary
        assert "user:password" not in summary
        assert summary.count("[REDACTED]") == 3

    def test_redacts_camel_case_and_hyphenated_secret_fields(self):
        summary = _summarize_tool_response({
            "apiKey": "camel-secret",
            "authorization-header": "Bearer header-secret",
            "public-key-name": "visible",
        })

        assert "camel-secret" not in summary
        assert "header-secret" not in summary
        assert "visible" in summary

    def test_large_mapping_iteration_is_bounded(self):
        class BoundedItemsDict(dict):
            def items(self):
                for index, item in enumerate(super().items()):
                    if index >= 20:
                        raise AssertionError("summary consumed more than 20 fields")
                    yield item

        response = BoundedItemsDict((str(index), index) for index in range(100))

        summary = _summarize_tool_response(response)

        assert "80 more fields" in summary

    def test_bounds_large_or_non_json_response_values(self):
        summary = _summarize_tool_response({
            "opaque": object(),
            "items": ["x" * 500 for _ in range(100)],
        })

        assert len(summary) <= 1003
        assert "<object>" in summary


class TestMdToHtml:
    def test_bold(self):
        assert "<b>bold</b>" in md_to_html("**bold**")

    def test_italic(self):
        assert "<i>italic</i>" in md_to_html("*italic*")

    def test_strikethrough(self):
        assert "<s>strike</s>" in md_to_html("~~strike~~")

    def test_link(self):
        result = md_to_html("[click](https://example.com)")
        assert '<a href="https://example.com">click</a>' in result

    def test_heading(self):
        result = md_to_html("# Title")
        assert "<b>Title</b>" in result

    def test_hr(self):
        result = md_to_html("---")
        assert "───" in result

    def test_inline_code(self):
        result = md_to_html("Use `print()` here")
        assert "<code>print()</code>" in result

    def test_code_block(self):
        result = md_to_html("```python\nprint('hi')\n```")
        assert "<pre><code>" in result
        assert "print(&#x27;hi&#x27;)" in result or "print('hi')" in result

    def test_html_escaped_outside_code(self):
        result = md_to_html("a < b & c > d")
        assert "&lt;" in result
        assert "&amp;" in result
        assert "&gt;" in result

    def test_code_block_not_double_escaped(self):
        result = md_to_html("```\na < b\n```")
        assert "&lt;" in result
        assert "&amp;lt;" not in result

    def test_bold_and_italic_combined(self):
        result = md_to_html("**bold** and *italic*")
        assert "<b>bold</b>" in result
        assert "<i>italic</i>" in result

    def test_plain_text(self):
        assert md_to_html("hello world") == "hello world"

    def test_empty_string(self):
        assert md_to_html("") == ""

    def test_multiple_inline_codes(self):
        result = md_to_html("`foo` and `bar`")
        assert "<code>foo</code>" in result
        assert "<code>bar</code>" in result

    def test_table_renders_as_cards(self):
        md = "| H1 | H2 |\n|---|---|\n| A | B |"
        result = md_to_html(md)
        # Card mode: no <pre> for table, uses ◆ and <b>
        assert "◆" in result
        assert "<b>A</b>" in result
        assert "H2: B" in result

    def test_table_multi_row(self):
        md = "| Name | Score |\n|---|---|\n| QQQ | 5.5/10 |\n| SPY | 7.0/10 |"
        result = md_to_html(md)
        assert "◆ <b>QQQ</b>" in result
        assert "◆ <b>SPY</b>" in result
        assert "Score: 5.5/10" in result
        assert "Score: 7.0/10" in result

    def test_table_with_bold_cells(self):
        md = "| **Bold** | Normal |\n|---|---|\n| A | B |"
        result = md_to_html(md)
        # Card mode: first col header "Bold" stripped, data "A" is title
        assert "◆ <b>A</b>" in result
        assert "Normal: B" in result
        assert "**" not in result

    def test_table_not_in_code_block(self):
        md = "```\n| H1 | H2 |\n|---|---|\n| A | B |\n```"
        result = md_to_html(md)
        # Table inside code block should NOT be converted to cards
        assert "◆" not in result
        assert "<pre>" in result  # only the code block's <pre>

    def test_unordered_list(self):
        md = "- Item 1\n- Item 2\n- Item 3"
        result = md_to_html(md)
        assert "• Item 1" in result
        assert "• Item 2" in result
        assert "• Item 3" in result

    def test_nested_list_indentation(self):
        md = "- Parent\n  - Child"
        result = md_to_html(md)
        assert "• Parent" in result
        assert "  • Child" in result

    def test_blockquote(self):
        md = "> This is a quote"
        result = md_to_html(md)
        assert "<blockquote>" in result
        assert "This is a quote" in result
        assert "</blockquote>" in result

    def test_blockquote_multiline_merged(self):
        md = "> Line 1\n> Line 2\n> Line 3"
        result = md_to_html(md)
        # Should be merged into a single blockquote
        assert result.count("<blockquote>") == 1
        assert result.count("</blockquote>") == 1
        assert "Line 1" in result
        assert "Line 3" in result

    def test_mixed_content(self):
        md = (
            "# Title\n\n"
            "**Bold** text\n\n"
            "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
            "- Item 1\n- Item 2\n\n"
            "> Quote here"
        )
        result = md_to_html(md)
        assert "<b>Title</b>" in result
        assert "<b>Bold</b>" in result
        assert "◆" in result  # table rendered as cards
        assert "• Item 1" in result
        assert "<blockquote>" in result


# ---------------------------------------------------------------------------
# Table helper tests
# ---------------------------------------------------------------------------


class TestStripMd:
    def test_strip_bold(self):
        assert _strip_md("**bold**") == "bold"

    def test_strip_italic(self):
        assert _strip_md("*italic*") == "italic"

    def test_strip_strike(self):
        assert _strip_md("~~strike~~") == "strike"

    def test_strip_code(self):
        assert _strip_md("`code`") == "code"

    def test_strip_mixed(self):
        assert _strip_md("**bold** and `code`") == "bold and code"

    def test_no_formatting(self):
        assert _strip_md("plain text") == "plain text"


class TestDisplayWidth:
    def test_ascii(self):
        assert _display_width("hello") == 5

    def test_cjk(self):
        assert _display_width("你好") == 4  # 2 chars × 2 width

    def test_mixed(self):
        assert _display_width("hi你好") == 6  # 2 + 4

    def test_empty(self):
        assert _display_width("") == 0


class TestPadToWidth:
    def test_pad_ascii(self):
        result = _pad_to_width("hi", 5)
        assert result == "hi   "
        assert len(result) == 5

    def test_pad_cjk(self):
        result = _pad_to_width("你好", 6)
        assert result == "你好  "  # 4 display width + 2 spaces

    def test_no_pad_needed(self):
        assert _pad_to_width("hello", 5) == "hello"

    def test_over_width(self):
        assert _pad_to_width("hello", 3) == "hello"  # no truncation


class TestRenderTableCards:
    def test_simple_table(self):
        lines = ["| A | B |", "|---|---|", "| 1 | 2 |"]
        result = _render_table_cards(lines)
        # Card mode: first col as title, rest as key: value
        assert "◆" in result
        assert "<b>1</b>" in result
        assert "B: 2" in result

    def test_multi_row_table(self):
        lines = [
            "| Name | Score | Signal |",
            "|---|---|---|",
            "| Value | 4/10 | High |",
            "| Growth | 7/10 | Good |",
        ]
        result = _render_table_cards(lines)
        assert "◆ <b>Value</b>" in result
        assert "Score: 4/10" in result
        assert "Signal: High" in result
        assert "◆ <b>Growth</b>" in result
        assert "Score: 7/10" in result
        # Cards separated by newline
        assert result.count("◆") == 2

    def test_empty_table(self):
        result = _render_table_cards([])
        assert result == ""

    def test_header_only_table(self):
        lines = ["| A | B | C |", "|---|---|---|"]
        result = _render_table_cards(lines)
        # Header-only → bold joined text
        assert "<b>" in result
        assert "A" in result and "B" in result

    def test_cjk_content(self):
        lines = ["| 因子 | 评分 | 信号 |", "|---|---|---|", "| Value | 4/10 | 偏高 |"]
        result = _render_table_cards(lines)
        assert "◆ <b>Value</b>" in result
        assert "评分: 4/10" in result
        assert "信号: 偏高" in result

    def test_html_escaping(self):
        lines = ["| Name | Desc |", "|---|---|", "| A<B | x&y |"]
        result = _render_table_cards(lines)
        assert "A&lt;B" in result
        assert "x&amp;y" in result


class TestExtractTables:
    def test_extract_single_table(self):
        text = "Before\n| H1 | H2 |\n|---|---|\n| A | B |\nAfter"
        blocks: list[str] = []
        result = _extract_tables(text, blocks)
        assert len(blocks) == 1
        assert "\x00TABLE0\x00" in result
        assert "Before" in result
        assert "After" in result

    def test_no_table(self):
        text = "Just some text\nWith pipes | in it"
        blocks: list[str] = []
        result = _extract_tables(text, blocks)
        assert len(blocks) == 0
        assert result == text

    def test_multiple_tables(self):
        text = "| A | B |\n|---|---|\n| 1 | 2 |\n\n| X | Y |\n|---|---|\n| 3 | 4 |"
        blocks: list[str] = []
        result = _extract_tables(text, blocks)
        assert len(blocks) == 2
        assert "\x00TABLE0\x00" in result
        assert "\x00TABLE1\x00" in result


class TestChunkMarkdown:
    def test_short_text_single_chunk(self):
        text = "Hello world"
        assert _chunk_markdown(text) == [text]

    def test_split_at_paragraph_boundary(self):
        para1 = "A" * 2000
        para2 = "B" * 2000
        text = para1 + "\n\n" + para2
        chunks = _chunk_markdown(text, limit=2500)
        assert len(chunks) == 2
        assert chunks[0].strip() == para1
        assert chunks[1].strip() == para2

    def test_split_at_newline_when_no_paragraph_break(self):
        line1 = "A" * 2000
        line2 = "B" * 2000
        text = line1 + "\n" + line2
        chunks = _chunk_markdown(text, limit=2500)
        assert len(chunks) == 2

    def test_preserves_all_content(self):
        sections = [f"Section {i}: " + "x" * 500 for i in range(10)]
        text = "\n\n".join(sections)
        chunks = _chunk_markdown(text, limit=1500)
        reassembled = "\n\n".join(c.strip() for c in chunks)
        # All sections should be present
        for s in sections:
            assert s in reassembled

    def test_very_long_single_paragraph(self):
        text = "A" * 8000
        chunks = _chunk_markdown(text, limit=3500)
        # Should still produce chunks (hard-break fallback)
        assert len(chunks) >= 2
        assert all(len(c) <= 3500 for c in chunks)

    def test_table_not_split(self):
        table = "| H1 | H2 |\n|---|---|\n| A | B |\n| C | D |"
        before = "Intro paragraph."
        after = "Conclusion paragraph."
        text = before + "\n\n" + table + "\n\n" + after
        chunks = _chunk_markdown(text, limit=3500)
        # Table should be in a single chunk (it's short)
        found = False
        for chunk in chunks:
            if "| H1 |" in chunk and "| C | D |" in chunk:
                found = True
        assert found, "Table should not be split across chunks"

    def test_returns_at_least_one_chunk(self):
        assert len(_chunk_markdown("")) == 0 or len(_chunk_markdown("x")) == 1


class TestChunkPlainText:
    def test_split_is_byte_for_byte_reversible_at_text_level(self):
        text = "\r\n**raw** | 中文\n```json\n{\"L2\": true}\n```\n"

        chunks = _chunk_plain_text(text, limit=9)

        assert "".join(chunks) == text
        assert all(0 < len(chunk) <= 9 for chunk in chunks)

    def test_empty_text_has_no_transport_message(self):
        assert _chunk_plain_text("") == []


# ---------------------------------------------------------------------------
# _edit_html / _reply_html tests
# ---------------------------------------------------------------------------


class TestEditHtml:
    @pytest.mark.asyncio
    async def test_edit_html_success(self):
        bot = AsyncMock()
        bot.edit_message_text = AsyncMock()
        result = await _edit_html(bot, 123, 456, "**hello**")
        assert result is True
        bot.edit_message_text.assert_called_once()
        call_kwargs = bot.edit_message_text.call_args[1]
        assert call_kwargs["chat_id"] == 123
        assert call_kwargs["message_id"] == 456
        assert "<b>hello</b>" in call_kwargs["text"]

    @pytest.mark.asyncio
    async def test_edit_html_not_modified(self):
        bot = AsyncMock()
        bot.edit_message_text = AsyncMock(
            side_effect=Exception("Bad Request: message is not modified")
        )
        result = await _edit_html(bot, 123, 456, "same text")
        assert result is True

    @pytest.mark.asyncio
    async def test_edit_html_fallback_to_plain(self):
        bot = AsyncMock()
        call_count = 0

        async def _side_effect(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise Exception("HTML parse error")

        bot.edit_message_text = AsyncMock(side_effect=_side_effect)
        result = await _edit_html(bot, 123, 456, "text")
        assert result is True
        assert bot.edit_message_text.call_count == 2
        second_call = bot.edit_message_text.call_args_list[1][1]
        assert "parse_mode" not in second_call

    @pytest.mark.asyncio
    async def test_edit_html_both_fail(self):
        bot = AsyncMock()
        bot.edit_message_text = AsyncMock(side_effect=Exception("network error"))
        result = await _edit_html(bot, 123, 456, "text")
        assert result is False


class TestReplyHtml:
    @pytest.mark.asyncio
    async def test_reply_html_success(self):
        message = AsyncMock()
        message.reply_text = AsyncMock(return_value="sent")
        result = await _reply_html(message, "**bold**")
        assert result == "sent"
        call_args = message.reply_text.call_args[0]
        assert "<b>bold</b>" in call_args[0]

    @pytest.mark.asyncio
    async def test_reply_html_fallback(self):
        message = AsyncMock()
        call_count = 0

        async def _side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise Exception("HTML error")
            return "sent_plain"

        message.reply_text = AsyncMock(side_effect=_side_effect)
        result = await _reply_html(message, "text")
        assert result == "sent_plain"
        assert message.reply_text.call_count == 2


# ---------------------------------------------------------------------------
# Helper: make mock runners
# ---------------------------------------------------------------------------


def _make_runner(name: str, model: str = "claude-acp/sonnet", desc: str = ""):
    runner = MagicMock()
    runner.agent = MagicMock()
    runner.agent.name = name
    runner.agent.model = model
    runner.agent.description = desc
    runner.app_name = name
    return runner


# ---------------------------------------------------------------------------
# TelegramBridge — single agent tests
# ---------------------------------------------------------------------------


class TestTelegramBridge:
    def _make_bridge(self):
        runner = _make_runner("test_agent", desc="Test agent")
        session_service = AsyncMock()
        return TelegramBridge(
            runner=runner,
            bot_token="fake-token-123",
            session_service=session_service,
            allowed_user_ids={12345, 67890},
        )

    def test_init_single_agent(self):
        bridge = self._make_bridge()
        assert bridge.bot_token == "fake-token-123"
        assert bridge.multi_agent is False
        assert bridge.default_agent == "test_agent"
        assert len(bridge.runners) == 1
        assert "test_agent" in bridge.runners

    def test_invalid_runner_registry_is_rejected(self):
        runner = _make_runner("test_agent")
        with pytest.raises(ValueError, match="at least one"):
            TelegramBridge(
                runner=runner,
                bot_token="token",
                session_service=AsyncMock(),
                runners={},
            )
        with pytest.raises(ValueError, match="default_agent"):
            TelegramBridge(
                runner=runner,
                bot_token="token",
                session_service=AsyncMock(),
                runners={"test_agent": runner},
                default_agent="missing",
            )

    def test_allowed_identities_are_isolated_per_telegram_user(self):
        bridge = self._make_bridge()
        first = MagicMock()
        first.effective_user.id = 12345
        second = MagicMock()
        second.effective_user.id = 67890

        assert bridge._resolve_update_user_id(first) == "telegram:12345"
        assert bridge._resolve_update_user_id(second) == "telegram:67890"

    def test_transient_user_state_is_lru_bounded(self):
        runner = _make_runner("test_agent")
        bridge = TelegramBridge(
            runner=runner,
            bot_token="token",
            session_service=AsyncMock(),
            max_tracked_users=2,
            allowed_user_ids={1, 2, 3},
        )

        def update(user_id: int):
            value = MagicMock()
            value.effective_user.id = user_id
            return value

        first = bridge._resolve_update_user_id(update(1))
        second = bridge._resolve_update_user_id(update(2))
        bridge._user_agent[second] = "test_agent"
        bridge._user_session[second] = "session-2"
        bridge._user_chat_cache[second] = 2

        bridge._resolve_update_user_id(update(1))  # refresh first
        third = bridge._resolve_update_user_id(update(3))

        assert list(bridge._user_recency) == [first, third]
        assert second not in bridge._user_agent
        assert second not in bridge._user_session
        assert second not in bridge._user_chat_cache

    @pytest.mark.parametrize("value", [0, -1, True, "10"])
    def test_invalid_max_tracked_users_is_rejected(self, value):
        with pytest.raises(ValueError, match="positive integer"):
            TelegramBridge(
                runner=_make_runner("test_agent"),
                bot_token="token",
                session_service=AsyncMock(),
                max_tracked_users=value,
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("config_env", [
        {},
        {"TELEGRAM_ALLOWED_USER_IDS": ""},
        {"TELEGRAM_ALLOW_ALL_USERS": "false"},
    ])
    async def test_empty_allowlist_denies_commands_callbacks_and_messages(self, config_env):
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="token",
            session_service=AsyncMock(),
            config_env=config_env,
        )
        update = MagicMock()
        update.effective_user.id = 12345
        update.message = MagicMock(text="sample", reply_text=AsyncMock())
        update.callback_query = MagicMock(
            data="agent:missing", answer=AsyncMock(), edit_message_text=AsyncMock(),
        )
        context = MagicMock()

        await bridge._handle_help(update, context)
        await bridge._handle_callback(update, context)
        await bridge._enqueue_message(update, context)
        await bridge._handle_message(update, context)

        update.message.reply_text.assert_not_awaited()
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_text.assert_not_awaited()
        context.application.create_task.assert_not_called()
        assert bridge.session_service.mock_calls == []
        assert not bridge._user_recency
        assert not bridge._user_chat_cache

    def test_public_access_requires_explicit_opt_in_and_keeps_identity_isolated(self):
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="token",
            session_service=AsyncMock(),
            config_env={"TELEGRAM_ALLOW_ALL_USERS": "true"},
        )
        first = MagicMock()
        first.effective_user.id = 12345
        second = MagicMock()
        second.effective_user.id = 67890
        assert bridge._resolve_update_user_id(first) == "telegram:12345"
        assert bridge._resolve_update_user_id(second) == "telegram:67890"

    def test_public_opt_in_never_overrides_a_configured_allowlist(self):
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="token",
            session_service=AsyncMock(),
            config_env={"TELEGRAM_ALLOW_ALL_USERS": "true", "TELEGRAM_ALLOWED_USER_IDS": "12345"},
        )
        update = MagicMock()
        update.effective_user.id = 99999
        assert bridge._resolve_update_user_id(update) is None

    def test_allowlist_rejects_unknown_user(self):
        runner = _make_runner("test_agent")
        bridge = TelegramBridge(
            runner=runner,
            bot_token="token",
            session_service=AsyncMock(),
            allowed_user_ids={12345},
        )
        allowed = MagicMock()
        allowed.effective_user.id = 12345
        denied = MagicMock()
        denied.effective_user.id = 99999

        assert bridge._resolve_update_user_id(allowed) == "telegram:12345"
        assert bridge._resolve_update_user_id(denied) is None

    def test_shared_identity_requires_exactly_one_allowed_user(self):
        runner = _make_runner("test_agent")
        with pytest.raises(ValueError, match="exactly one"):
            TelegramBridge(
                runner=runner,
                bot_token="token",
                session_service=AsyncMock(),
                shared_user=True,
            )

        bridge = TelegramBridge(
            runner=runner,
            bot_token="token",
            session_service=AsyncMock(),
            allowed_user_ids={12345},
            shared_user=True,
        )
        update = MagicMock()
        update.effective_user.id = 12345
        assert bridge._resolve_update_user_id(update) == "default"

    def test_agent_config_env_enables_shared_identity_without_process_env(self):
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="token",
            session_service=AsyncMock(),
            config_env={
                "TELEGRAM_ALLOWED_USER_IDS": "12345",
                "SOULBOT_TELEGRAM_SHARED_USER": "true",
                "SOULBOT_TELEGRAM_MAX_TRACKED_USERS": "25",
            },
        )
        update = MagicMock()
        update.effective_user.id = 12345

        assert bridge._resolve_update_user_id(update) == "default"
        assert bridge._max_tracked_users == 25

    def test_build_application(self):
        bridge = self._make_bridge()

        mock_app = MagicMock()
        mock_builder_cls = MagicMock()
        mock_builder = mock_builder_cls.return_value
        mock_builder.token.return_value = mock_builder
        mock_builder.post_init.return_value = mock_builder
        mock_builder.post_shutdown.return_value = mock_builder
        mock_builder.request.return_value = mock_builder
        mock_builder.get_updates_request.return_value = mock_builder
        mock_builder.build.return_value = mock_app

        mock_telegram_ext = MagicMock()
        mock_telegram_ext.ApplicationBuilder = mock_builder_cls
        mock_telegram_ext.CommandHandler = MagicMock()
        mock_telegram_ext.CallbackQueryHandler = MagicMock()
        mock_telegram_ext.MessageHandler = MagicMock()
        mock_telegram_ext.filters = MagicMock()

        with (
            patch.dict("sys.modules", {"telegram.ext": mock_telegram_ext}),
            patch("telegram.request.HTTPXRequest") as request_cls,
        ):
            result = bridge.build_application()

        assert result is mock_app
        assert bridge.app is mock_app
        mock_builder_cls.return_value.token.assert_called_once_with("fake-token-123")
        mock_app.add_error_handler.assert_called_once_with(
            bridge._handle_application_error
        )
        # 13 handlers: 10 commands, callback, queued text, unknown command.
        assert mock_app.add_handler.call_count == 13
        text_handler_call = mock_telegram_ext.MessageHandler.call_args_list[0]
        assert text_handler_call.args[1] == bridge._enqueue_message
        assert "block" not in text_handler_call.kwargs
        assert request_cls.call_count == 2
        request_cls.assert_any_call(connect_timeout=5.0, read_timeout=30.0)

    def test_build_application_uses_agent_scoped_proxy_and_timeouts(self):
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="fake-token-123",
            session_service=AsyncMock(),
            config_env={
                "TELEGRAM_PROXY": "http://127.0.0.1:7890",
                "TELEGRAM_CONNECT_TIMEOUT_SECONDS": "7.5",
                "TELEGRAM_READ_TIMEOUT_SECONDS": "45",
                "TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS": "1,2,3",
            },
        )

        mock_app = MagicMock()
        mock_builder_cls = MagicMock()
        mock_builder = mock_builder_cls.return_value
        for method in (
            "token",
            "post_init",
            "post_shutdown",
            "request",
            "get_updates_request",
        ):
            getattr(mock_builder, method).return_value = mock_builder
        mock_builder.build.return_value = mock_app
        mock_telegram_ext = MagicMock(
            ApplicationBuilder=mock_builder_cls,
            CommandHandler=MagicMock(),
            CallbackQueryHandler=MagicMock(),
            MessageHandler=MagicMock(),
            filters=MagicMock(),
        )

        with (
            patch.dict("sys.modules", {"telegram.ext": mock_telegram_ext}),
            patch("telegram.request.HTTPXRequest") as request_cls,
        ):
            bridge.build_application()

        assert bridge._startup_retry_delays == (1.0, 2.0, 3.0)
        assert request_cls.call_count == 2
        request_cls.assert_any_call(
            proxy="http://127.0.0.1:7890",
            connect_timeout=7.5,
            read_timeout=45.0,
        )

    @pytest.mark.asyncio
    async def test_message_entry_resolves_session_before_scheduling_long_run(self):
        bridge = self._make_bridge()
        bridge._user_session["telegram:12345"] = "session-before-command"
        bridge._handle_message = AsyncMock()
        scheduled = []

        def create_task(coroutine, **kwargs):
            scheduled.append((coroutine, kwargs))

        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        context = MagicMock()
        context.application.create_task = MagicMock(side_effect=create_task)

        await bridge._enqueue_message(update, context)

        assert len(scheduled) == 1
        coroutine, task_kwargs = scheduled[0]
        assert task_kwargs == {"update": update, "name": "telegram-agent-run"}
        await coroutine
        bridge._handle_message.assert_awaited_once_with(
            update,
            context,
            user_id="telegram:12345",
            session_id="session-before-command",
        )

    @pytest.mark.asyncio
    async def test_post_init_registers_every_supported_base_command(self):
        bridge = self._make_bridge()
        application = MagicMock()
        application.bot.set_my_commands = AsyncMock()

        await bridge._post_init(application)

        commands = application.bot.set_my_commands.await_args.args[0]
        assert [command.command for command in commands] == [
            "start",
            "help",
            "clear",
            "history",
            "sessions",
            "new",
            "load_history",
            "session",
        ]

    @pytest.mark.asyncio
    async def test_help_lists_commands_and_unknown_command_is_actionable(self):
        bridge = self._make_bridge()
        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.message = MagicMock(reply_text=AsyncMock())

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_help(update, MagicMock())
            await bridge._handle_unknown_command(update, MagicMock())

        help_text = update.message.reply_text.await_args_list[0].args[0]
        unknown_text = update.message.reply_text.await_args_list[1].args[0]
        assert "/load_history" in help_text
        assert "/session &lt;number&gt;" in help_text
        assert "Unknown command" in unknown_text
        assert "/help" in unknown_text

    @pytest.mark.asyncio
    async def test_polling_network_error_is_classified_as_recoverable(
        self,
        caplog,
    ):
        from telegram.error import NetworkError

        bridge = self._make_bridge()
        context = MagicMock(error=NetworkError("Bad Gateway"))

        with caplog.at_level("WARNING", logger="soulbot.connect.telegram"):
            await bridge._handle_application_error(None, context)

        assert "automatic retry remains active" in caplog.text
        assert "Telegram update handler failed" not in caplog.text

    @pytest.mark.asyncio
    async def test_polling_conflict_stops_bridge_once_with_actionable_log(
        self,
        caplog,
    ):
        from telegram.error import Conflict

        bridge = self._make_bridge()
        application = MagicMock()
        context = MagicMock(
            error=Conflict("terminated by another getUpdates request"),
            application=application,
        )

        with caplog.at_level("ERROR", logger="soulbot.connect.telegram"):
            await bridge._handle_application_error(None, context)
            await bridge._handle_application_error(None, context)

        application.stop_running.assert_called_once_with()
        assert caplog.text.count("Telegram polling conflict:") == 1
        assert "stop the duplicate poller" in caplog.text
        assert "Telegram update handler failed" not in caplog.text

    @pytest.mark.asyncio
    async def test_non_network_application_error_remains_an_error(
        self,
        caplog,
    ):
        bridge = self._make_bridge()
        context = MagicMock(error=RuntimeError("handler failed"))

        with caplog.at_level("ERROR", logger="soulbot.connect.telegram"):
            await bridge._handle_application_error(MagicMock(), context)

        assert "Telegram update handler failed" in caplog.text

    @pytest.mark.asyncio
    async def test_handle_start_single(self):
        bridge = self._make_bridge()
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        mock_constants = MagicMock()
        with patch.dict("sys.modules", {"telegram.constants": mock_constants}):
            await bridge._handle_start(update, context)

        update.message.reply_text.assert_called_once()
        text = update.message.reply_text.call_args[0][0]
        assert "test_agent" in text

    @pytest.mark.asyncio
    async def test_handle_clear(self):
        bridge = self._make_bridge()
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        await bridge._handle_clear(update, context)

        update.message.reply_text.assert_called_once()
        reply = update.message.reply_text.call_args[0][0].lower()
        assert "new session" in reply or "started" in reply

    @pytest.mark.asyncio
    async def test_handle_clear_session_not_found(self):
        bridge = self._make_bridge()
        bridge.session_service.delete_session = AsyncMock(
            side_effect=Exception("not found")
        )
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        await bridge._handle_clear(update, context)
        update.message.reply_text.assert_called_once()

    @pytest.mark.asyncio
    async def test_handle_history_no_session(self):
        bridge = self._make_bridge()
        bridge.session_service.get_session = AsyncMock(return_value=None)

        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        await bridge._handle_history(update, context)

        update.message.reply_text.assert_called_once()
        assert "no" in update.message.reply_text.call_args[0][0].lower()

    @pytest.mark.asyncio
    async def test_handle_history_with_events(self):
        bridge = self._make_bridge()

        mock_part = MagicMock()
        mock_part.text = "Hello, how are you?"
        mock_content = MagicMock()
        mock_content.parts = [mock_part]
        mock_event = MagicMock()
        mock_event.partial = False
        mock_event.internal = False
        mock_event.synthetic = False
        mock_event.content = mock_content
        mock_event.author = "user"

        mock_session = MagicMock()
        mock_session.events = [mock_event]
        bridge.session_service.get_session = AsyncMock(return_value=mock_session)

        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        mock_constants = MagicMock()
        with patch.dict("sys.modules", {"telegram.constants": mock_constants}):
            await bridge._handle_history(update, context)

        update.message.reply_text.assert_called_once()
        text = update.message.reply_text.call_args[0][0]
        assert "You" in text
        assert "Hello" in text

    @pytest.mark.asyncio
    async def test_handle_history_hides_internal_and_synthetic_events(self):
        bridge = self._make_bridge()
        mock_session = MagicMock()
        mock_session.events = [
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="visible")]),
            ),
            Event(
                author="child",
                internal=True,
                content=Content(role="model", parts=[Part(text="internal")]),
            ),
            Event(
                author="user",
                synthetic=True,
                content=Content(role="user", parts=[Part(text="host resume")]),
            ),
        ]
        bridge.session_service.get_session = AsyncMock(return_value=mock_session)
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_history(update, MagicMock())

        text = update.message.reply_text.call_args[0][0]
        assert "visible" in text
        assert "internal" not in text
        assert "host resume" not in text

    @pytest.mark.asyncio
    async def test_history_service_is_scoped_to_current_session(self):
        from soulbot.history.base_history_service import ChatMessage

        history_service = AsyncMock()
        history_service.for_app = MagicMock(return_value=history_service)
        history_service.app_name = "test_agent"
        history_service.get_recent_session_history = AsyncMock(return_value=[
            ChatMessage(
                user_id="telegram:12345",
                agent="test_agent",
                session_id="session-current",
                role="user",
                content="current only",
                created_at=1,
            ),
        ])
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="fake-token-123",
            session_service=AsyncMock(),
            history_service=history_service,
            allowed_user_ids={12345},
        )
        bridge._user_session["telegram:12345"] = "session-current"
        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.message = MagicMock(reply_text=AsyncMock())

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_history(update, MagicMock())

        history_service.get_recent_session_history.assert_awaited_once_with(
            "session-current",
            user_id="telegram:12345",
            agent="test_agent",
            limit=20,
        )
        history_service.for_app.assert_called_once_with("test_agent")
        assert "current only" in update.message.reply_text.await_args.args[0]

    @pytest.mark.asyncio
    async def test_history_backend_failure_is_not_reported_as_empty_history(self):
        history_service = AsyncMock()
        history_service.for_app = MagicMock(return_value=history_service)
        history_service.app_name = "test_agent"
        history_service.get_recent_session_history = AsyncMock(
            side_effect=RuntimeError("database unavailable")
        )
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="fake-token-123",
            session_service=AsyncMock(),
            history_service=history_service,
            allowed_user_ids={12345},
        )
        bridge._user_session["telegram:12345"] = "session-current"
        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.message = MagicMock(reply_text=AsyncMock())

        await bridge._handle_history(update, MagicMock())

        reply = update.message.reply_text.await_args.args[0]
        history_service.for_app.assert_called_once_with("test_agent")
        assert "Unable to read" in reply
        assert "No conversation history" not in reply

    def test_stop_not_running(self):
        bridge = self._make_bridge()
        bridge.stop()

    @pytest.mark.asyncio
    async def test_post_shutdown_awaits_callbacks_and_unsubscribes(self):
        bus = MagicMock()
        first = AsyncMock()
        second = AsyncMock()
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="token",
            session_service=AsyncMock(),
            bus=bus,
            on_shutdown=[first, second],
        )
        bridge._bus_subscribed = True

        await bridge._post_shutdown(None)

        first.assert_awaited_once_with()
        second.assert_awaited_once_with()
        bus.unsubscribe.assert_called_once_with(
            "schedule.executed", bridge._on_schedule_executed,
        )
        assert bridge._bus_subscribed is False

    @pytest.mark.asyncio
    async def test_post_shutdown_continues_after_callback_failure(self):
        async def fail():
            raise RuntimeError("private shutdown detail")

        later = AsyncMock()
        bridge = TelegramBridge(
            runner=_make_runner("test_agent"),
            bot_token="token",
            session_service=AsyncMock(),
            on_shutdown=[fail, later],
        )

        await bridge._post_shutdown(None)

        later.assert_awaited_once_with()

    def test_stop_requests_loop_exit_and_joins_thread(self):
        bridge = self._make_bridge()
        loop = MagicMock()
        loop.is_closed.return_value = False
        thread = MagicMock()
        thread.is_alive.side_effect = [True, False]
        bridge._loop = loop
        bridge._thread = thread

        bridge.stop()

        loop.call_soon_threadsafe.assert_called_once_with(loop.stop)
        thread.join.assert_called_once_with(timeout=10)

    @staticmethod
    def _wait_for_state(bridge, expected, timeout=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if bridge._connection_state == expected:
                return
            time.sleep(0.01)
        pytest.fail(
            f"Telegram state did not become {expected}; "
            f"last state={bridge._connection_state}"
        )

    def test_thread_configuration_failure_is_reported_without_blocking_web(self):
        bridge = self._make_bridge()
        bridge.build_application = MagicMock(
            side_effect=ValueError("invalid Telegram configuration")
        )

        started = time.monotonic()
        bridge.start_in_thread()
        elapsed = time.monotonic() - started
        self._wait_for_state(bridge, "OFFLINE")

        assert elapsed < 0.5
        assert isinstance(bridge._startup_error, ValueError)
        assert bridge._loop is None
        assert bridge._thread is None

    def test_polling_initialization_failure_retries_three_times(self):
        bridge = self._make_bridge()
        bridge._startup_retry_delays = (0.0, 0.0, 0.0)
        apps = []

        def build():
            app = MagicMock()
            app.initialize = AsyncMock(
                side_effect=ConnectionError("Telegram unavailable")
            )
            app.shutdown = AsyncMock()
            bridge.app = app
            apps.append(app)

        bridge.build_application = MagicMock(side_effect=build)

        bridge.start_in_thread()
        self._wait_for_state(bridge, "OFFLINE")

        assert bridge.build_application.call_count == 4
        assert len(apps) == 4
        assert all(app.initialize.await_count == 1 for app in apps)
        assert isinstance(bridge._startup_error, ConnectionError)
        assert bridge._thread is None

    def test_polling_initialization_recovers_on_second_attempt(self):
        bridge = self._make_bridge()
        bridge._startup_retry_delays = (0.0, 0.0, 0.0)
        apps = []

        def build():
            app = MagicMock()
            app.shutdown = AsyncMock()
            if not apps:
                app.initialize = AsyncMock(
                    side_effect=ConnectionError("Telegram unavailable")
                )
            else:
                app.initialize = AsyncMock()
                app.bot.set_my_commands = AsyncMock()

                def run_polling(**_kwargs):
                    loop = asyncio.get_event_loop()
                    loop.run_until_complete(bridge._post_init(app))
                    bridge._stop_requested.wait(2)

                app.run_polling.side_effect = run_polling
            bridge.app = app
            apps.append(app)

        bridge.build_application = MagicMock(side_effect=build)

        bridge.start_in_thread()
        assert bridge._startup_ready.wait(timeout=2)

        assert bridge._connection_state == "ONLINE"
        assert bridge.build_application.call_count == 2
        assert bridge._startup_error is None
        bridge.stop()
        assert bridge._connection_state == "STOPPED"

    def test_stop_requested_during_build_prevents_polling(self):
        bridge = self._make_bridge()
        app = MagicMock()

        def build():
            bridge.app = app
            bridge._stop_requested.set()

        bridge.build_application = build

        bridge.start_in_thread()
        thread = bridge._thread
        if thread is not None:
            thread.join(timeout=1)

        assert bridge._loop is None
        assert thread is None or not thread.is_alive()
        assert bridge._connection_state == "STOPPED"
        app.run_polling.assert_not_called()


# ---------------------------------------------------------------------------
# TelegramBridge — multi-agent tests
# ---------------------------------------------------------------------------


class TestMultiAgentBridge:
    def _make_multi_bridge(self):
        runner_a = _make_runner("agent_a", desc="Agent A")
        runner_b = _make_runner("agent_b", desc="Agent B")
        runner_c = _make_runner("agent_c", desc="Agent C")
        session_service = AsyncMock()
        runners = {
            "agent_a": runner_a,
            "agent_b": runner_b,
            "agent_c": runner_c,
        }
        return TelegramBridge(
            runner=runner_a,
            bot_token="fake-token",
            session_service=session_service,
            runners=runners,
            default_agent="agent_a",
            allowed_user_ids={12345, 99999},
        )

    def test_init_multi_agent(self):
        bridge = self._make_multi_bridge()
        assert bridge.multi_agent is True
        assert bridge.default_agent == "agent_a"
        assert len(bridge.runners) == 3

    def test_get_runner_for_user_default(self):
        bridge = self._make_multi_bridge()
        runner = bridge._get_runner_for_user("user1")
        assert runner.agent.name == "agent_a"

    def test_get_runner_for_user_after_switch(self):
        bridge = self._make_multi_bridge()
        bridge._user_agent["user1"] = "agent_b"
        runner = bridge._get_runner_for_user("user1")
        assert runner.agent.name == "agent_b"

    def test_get_agent_name_for_user(self):
        bridge = self._make_multi_bridge()
        assert bridge._get_agent_name_for_user("user1") == "agent_a"
        bridge._user_agent["user1"] = "agent_c"
        assert bridge._get_agent_name_for_user("user1") == "agent_c"

    @pytest.mark.asyncio
    async def test_handle_start_multi(self):
        bridge = self._make_multi_bridge()
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        mock_constants = MagicMock()
        mock_telegram = MagicMock()
        with patch.dict("sys.modules", {
            "telegram.constants": mock_constants,
            "telegram": mock_telegram,
        }):
            await bridge._handle_start(update, context)

        update.message.reply_text.assert_called_once()
        text = update.message.reply_text.call_args[0][0]
        assert "agent_a" in text
        assert "agent_b" in text
        assert "agent_c" in text
        # Shows current default agent
        assert "Current" in text or "current" in text
        # Should have reply_markup (InlineKeyboard)
        assert "reply_markup" in update.message.reply_text.call_args[1]

    @pytest.mark.asyncio
    async def test_handle_agents(self):
        bridge = self._make_multi_bridge()
        bridge._user_agent["12345"] = "agent_b"

        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        mock_constants = MagicMock()
        mock_telegram = MagicMock()
        with patch.dict("sys.modules", {
            "telegram.constants": mock_constants,
            "telegram": mock_telegram,
        }):
            await bridge._handle_agents(update, context)

        text = update.message.reply_text.call_args[0][0]
        assert "agent_b" in text
        assert "(current)" in text

    @pytest.mark.asyncio
    async def test_handle_agents_single_agent(self):
        runner = _make_runner("solo_agent")
        bridge = TelegramBridge(
            runner=runner, bot_token="tok", session_service=AsyncMock(),
            allowed_user_ids={12345},
        )

        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()

        mock_constants = MagicMock()
        with patch.dict("sys.modules", {"telegram.constants": mock_constants}):
            await bridge._handle_agents(update, context)

        text = update.message.reply_text.call_args[0][0]
        assert "solo_agent" in text

    @pytest.mark.asyncio
    async def test_handle_agent_switch_command(self):
        bridge = self._make_multi_bridge()
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.args = ["agent_c"]

        mock_constants = MagicMock()
        with patch.dict("sys.modules", {"telegram.constants": mock_constants}):
            await bridge._handle_agent_switch(update, context)

        assert bridge._user_agent["telegram:12345"] == "agent_c"
        text = update.message.reply_text.call_args[0][0]
        assert "agent_c" in text

    @pytest.mark.asyncio
    async def test_handle_agent_switch_unknown(self):
        bridge = self._make_multi_bridge()
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.args = ["nonexistent"]

        await bridge._handle_agent_switch(update, context)

        text = update.message.reply_text.call_args[0][0]
        assert "Unknown" in text or "nonexistent" in text

    @pytest.mark.asyncio
    async def test_handle_agent_switch_no_args(self):
        """No args → should show agent list (delegate to _handle_agents)."""
        bridge = self._make_multi_bridge()
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.args = []

        mock_constants = MagicMock()
        mock_telegram = MagicMock()
        with patch.dict("sys.modules", {
            "telegram.constants": mock_constants,
            "telegram": mock_telegram,
        }):
            await bridge._handle_agent_switch(update, context)

        # Should list agents
        text = update.message.reply_text.call_args[0][0]
        assert "agent_a" in text

    @pytest.mark.asyncio
    async def test_handle_callback_agent_select(self):
        bridge = self._make_multi_bridge()
        query = AsyncMock()
        query.data = "agent:agent_b"
        query.from_user = MagicMock()
        query.from_user.id = 99999
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()

        update = MagicMock()
        update.callback_query = query
        context = MagicMock()

        mock_constants = MagicMock()
        with patch.dict("sys.modules", {"telegram.constants": mock_constants}):
            await bridge._handle_callback(update, context)

        query.answer.assert_called_once()
        assert bridge._user_agent["telegram:99999"] == "agent_b"
        query.edit_message_text.assert_called_once()
        text = query.edit_message_text.call_args[0][0]
        assert "agent_b" in text

    @pytest.mark.asyncio
    async def test_handle_callback_unknown_agent(self):
        bridge = self._make_multi_bridge()
        query = AsyncMock()
        query.data = "agent:nonexistent"
        query.from_user = MagicMock()
        query.from_user.id = 99999
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()

        update = MagicMock()
        update.callback_query = query
        context = MagicMock()

        await bridge._handle_callback(update, context)

        query.answer.assert_called_once()
        assert "99999" not in bridge._user_agent

    @pytest.mark.asyncio
    async def test_handle_callback_non_agent(self):
        bridge = self._make_multi_bridge()
        query = AsyncMock()
        query.data = "other:data"
        query.answer = AsyncMock()

        update = MagicMock()
        update.callback_query = query
        context = MagicMock()

        await bridge._handle_callback(update, context)
        query.answer.assert_called_once()

    @pytest.mark.asyncio
    async def test_switch_agent_drops_previous_agent_session_selection(self):
        bridge = self._make_multi_bridge()
        bridge._user_session["user1"] = "existing-session"
        await bridge._switch_agent("user1", "agent_b")

        assert bridge._user_agent["user1"] == "agent_b"
        assert "user1" not in bridge._user_session

    @pytest.mark.asyncio
    async def test_message_uses_default_agent(self):
        """In multi-agent mode, unselected user auto-routes to default agent."""
        bridge = self._make_multi_bridge()
        # User 55555 has NOT selected an agent
        runner = bridge._get_runner_for_user("55555")
        # Should fall back to default_agent ("agent_a")
        assert runner.agent.name == "agent_a"

    def test_build_agent_keyboard(self):
        bridge = self._make_multi_bridge()

        mock_button = MagicMock()
        mock_markup = MagicMock()
        mock_telegram = MagicMock()
        mock_telegram.InlineKeyboardButton = mock_button
        mock_telegram.InlineKeyboardMarkup = mock_markup

        with patch.dict("sys.modules", {"telegram": mock_telegram}):
            bridge._build_agent_keyboard("user1")

        # Should create buttons for each agent
        assert mock_button.call_count == 3
        mock_markup.assert_called_once()


# ---------------------------------------------------------------------------
# Token scanning tests
# ---------------------------------------------------------------------------


class TestScanTelegramTokens:
    """Tests for _scan_telegram_tokens (reads from AgentLoader env cache)."""

    def test_scan_single_agent_with_token(self, tmp_path):
        from soulbot.cli import _scan_telegram_tokens
        from soulbot.server.agent_loader import AgentLoader

        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n")
        (agent_dir / ".env").write_text("TELEGRAM_BOT_TOKEN=tok123\n")

        loader = AgentLoader(tmp_path)
        result = _scan_telegram_tokens(loader)
        assert "tok123" in result
        assert result["tok123"] == ["my_agent"]

    def test_scan_no_token_agents_with_root(self, tmp_path):
        from soulbot.cli import _scan_telegram_tokens
        from soulbot.server.agent_loader import AgentLoader

        (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=root_tok\n")
        agent_dir = tmp_path / "bare_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n")
        (agent_dir / ".env").write_text("CLAUDE_CLI=true\n")  # no token

        loader = AgentLoader(tmp_path)
        result = _scan_telegram_tokens(loader, root_token="root_tok")
        assert "root_tok" in result
        assert result["root_tok"] == ["bare_agent"]

    def test_scan_no_token_no_root(self, tmp_path):
        from soulbot.cli import _scan_telegram_tokens
        from soulbot.server.agent_loader import AgentLoader

        agent_dir = tmp_path / "bare_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n")
        (agent_dir / ".env").write_text("CLAUDE_CLI=true\n")

        loader = AgentLoader(tmp_path)
        result = _scan_telegram_tokens(loader)
        assert len(result) == 0

    def test_scan_agent_inherits_root_token(self, tmp_path):
        """Agent without own token inherits root token → goes to shared group."""
        from soulbot.cli import _scan_telegram_tokens
        from soulbot.server.agent_loader import AgentLoader

        (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=root_tok\n")
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n")
        # No agent .env at all → inherits root

        loader = AgentLoader(tmp_path)
        result = _scan_telegram_tokens(loader, root_token="root_tok")
        assert "root_tok" in result
        assert "my_agent" in result["root_tok"]

    def test_scan_groups_same_token(self, tmp_path):
        from soulbot.cli import _scan_telegram_tokens
        from soulbot.server.agent_loader import AgentLoader

        for name in ["agent_x", "agent_y"]:
            d = tmp_path / name
            d.mkdir()
            (d / "agent.py").write_text("x = 1\n")
            (d / ".env").write_text("TELEGRAM_BOT_TOKEN=shared_tok\n")

        loader = AgentLoader(tmp_path)
        result = _scan_telegram_tokens(loader)
        assert "shared_tok" in result
        assert len(result["shared_tok"]) == 2

    def test_scan_mixed_tokens(self, tmp_path):
        """Independent + shared tokens coexist."""
        from soulbot.cli import _scan_telegram_tokens
        from soulbot.server.agent_loader import AgentLoader

        (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=root_tok\n")

        # Agent with own token
        a = tmp_path / "vip_agent"
        a.mkdir()
        (a / "agent.py").write_text("x = 1\n")
        (a / ".env").write_text("TELEGRAM_BOT_TOKEN=vip_tok\n")

        # Agent without token (inherits root)
        b = tmp_path / "basic_agent"
        b.mkdir()
        (b / "agent.py").write_text("x = 1\n")

        loader = AgentLoader(tmp_path)
        result = _scan_telegram_tokens(loader, root_token="root_tok")
        assert result["vip_tok"] == ["vip_agent"]
        assert result["root_tok"] == ["basic_agent"]

    def test_bridge_config_comes_from_agent_env(self, tmp_path):
        from soulbot.cli import _resolve_telegram_bridge_config_env
        from soulbot.server.agent_loader import AgentLoader

        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n")
        (agent_dir / ".env").write_text(
            "TELEGRAM_ALLOWED_USER_IDS=12345\n"
            "SOULBOT_TELEGRAM_SHARED_USER=true\n"
            "SOULBOT_TELEGRAM_MAX_TRACKED_USERS=50\n"
            "TELEGRAM_PROXY=http://127.0.0.1:7890\n"
            "TELEGRAM_CONNECT_TIMEOUT_SECONDS=7.5\n"
            "TELEGRAM_READ_TIMEOUT_SECONDS=45\n"
            "TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS=10,30,60\n"
        )

        config = _resolve_telegram_bridge_config_env(
            AgentLoader(tmp_path),
            ["my_agent"],
        )

        assert config == {
            "TELEGRAM_ALLOWED_USER_IDS": "12345",
            "SOULBOT_TELEGRAM_SHARED_USER": "true",
            "SOULBOT_TELEGRAM_MAX_TRACKED_USERS": "50",
            "TELEGRAM_PROXY": "http://127.0.0.1:7890",
            "TELEGRAM_CONNECT_TIMEOUT_SECONDS": "7.5",
            "TELEGRAM_READ_TIMEOUT_SECONDS": "45",
            "TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS": "10,30,60",
        }

    def test_shared_token_keeps_explicit_public_policy_agent_scoped(self):
        from soulbot.cli import _resolve_telegram_bridge_config_env

        loader = MagicMock()
        loader.get_agent_env.side_effect = [{}, {"TELEGRAM_ALLOW_ALL_USERS": "false"}]
        assert _resolve_telegram_bridge_config_env(loader, ["a", "b"]) == {}

        loader.get_agent_env.side_effect = [
            {"TELEGRAM_ALLOW_ALL_USERS": "true"}, {"TELEGRAM_ALLOW_ALL_USERS": "yes"},
        ]
        assert _resolve_telegram_bridge_config_env(loader, ["a", "b"]) == {
            "TELEGRAM_ALLOW_ALL_USERS": "true",
        }

        loader.get_agent_env.side_effect = [{}, {"TELEGRAM_ALLOW_ALL_USERS": "true"}]
        with pytest.raises(ValueError, match="TELEGRAM_ALLOW_ALL_USERS"):
            _resolve_telegram_bridge_config_env(loader, ["a", "b"])

    def test_shared_token_rejects_conflicting_access_policy(self, tmp_path):
        from soulbot.cli import _resolve_telegram_bridge_config_env
        from soulbot.server.agent_loader import AgentLoader

        for name, shared in (("agent_x", "true"), ("agent_y", "false")):
            agent_dir = tmp_path / name
            agent_dir.mkdir()
            (agent_dir / "agent.py").write_text("x = 1\n")
            (agent_dir / ".env").write_text(
                "TELEGRAM_BOT_TOKEN=shared\n"
                "TELEGRAM_ALLOWED_USER_IDS=12345\n"
                f"SOULBOT_TELEGRAM_SHARED_USER={shared}\n"
            )

        with pytest.raises(ValueError, match="identical Telegram access settings"):
            _resolve_telegram_bridge_config_env(
                AgentLoader(tmp_path),
                ["agent_x", "agent_y"],
            )


# ---------------------------------------------------------------------------
# CLI command tests
# ---------------------------------------------------------------------------


class TestTelegramCLI:
    def test_telegram_help(self):
        from click.testing import CliRunner
        from soulbot.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["telegram", "--help"])
        assert result.exit_code == 0
        assert "Telegram" in result.output or "telegram" in result.output

    def test_telegram_no_token(self, tmp_path, monkeypatch):
        from unittest.mock import patch
        from click.testing import CliRunner
        from soulbot.cli import main

        # Ensure no real token leaks from cwd/.env or system env
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

        agent_dir = tmp_path / "test_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(
            "from soulbot.agents import LlmAgent\n"
            "root_agent = LlmAgent(name='test', model='claude-acp/sonnet')\n",
            encoding="utf-8",
        )
        (agent_dir / ".env").write_text("CLAUDE_CLI=true\n", encoding="utf-8")

        # Prevent load_dotenv from loading the real cwd/.env
        with patch("soulbot.cli.load_dotenv"):
            runner = CliRunner()
            result = runner.invoke(main, ["telegram", str(agent_dir)])
        assert result.exit_code != 0
        assert "TELEGRAM_BOT_TOKEN" in result.output

    def test_web_telegram_option_help(self):
        from click.testing import CliRunner
        from soulbot.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["web", "--help"])
        assert result.exit_code == 0
        assert "--telegram" in result.output


# ---------------------------------------------------------------------------
# ACP verbatim response streaming
# ---------------------------------------------------------------------------


class TestACPVerbatimStreaming:
    """ACP text is one plain stream; SoulBot control events stay invisible."""

    @pytest.fixture(autouse=True)
    async def owned_stream_managers(self):
        self._owned_stream_managers = []
        try:
            yield
        finally:
            errors = []
            try:
                for manager in reversed(self._owned_stream_managers):
                    try:
                        await manager.shutdown()
                    except Exception as error:
                        errors.append(error)
                if errors:
                    raise ExceptionGroup("Owned streaming test managers failed to shut down", errors)
            finally:
                self._owned_stream_managers.clear()

    def _make_bridge(self):
        runner = _make_runner("test_agent")
        session_service = AsyncMock()
        session_service.get_session = AsyncMock(return_value=MagicMock())
        session_service.create_session = AsyncMock(return_value=MagicMock())
        bridge = TelegramBridge(
            runner=runner,
            bot_token="fake-token-123",
            session_service=session_service,
            allowed_user_ids={12345},
        )
        if bridge._owns_run_manager:
            self._owned_stream_managers.append(bridge._run_manager)
        return bridge

    def _make_event(self, parts, partial=False, error_code=None):
        from soulbot.events import Event, Content

        return Event(
            author="test_agent",
            content=Content(parts=parts),
            partial=partial,
            error_code=error_code,
        )

    @pytest.mark.asyncio
    async def test_function_call_is_not_injected_into_acp_text(self):
        """SoulBot must not synthesize a tool summary around ACP output."""
        from soulbot.events import Part, FunctionCall

        bridge = self._make_bridge()

        # Build events: first a function_call, then a final text response
        fc_event = self._make_event([
            Part(function_call=FunctionCall(name="schedule.add", args={"time": 10})),
        ])
        text_event = self._make_event([Part(text="Done!")])

        async def fake_run(**kwargs):
            yield fc_event
            yield text_event

        bridge.runners["test_agent"].run = fake_run

        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock(return_value=MagicMock(
            chat_id=123, message_id=456,
        ))
        context = MagicMock()
        context.bot = AsyncMock()
        context.bot.edit_message_text = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        calls = context.bot.edit_message_text.call_args_list
        assert calls[-1].kwargs["text"] == "Done!"
        assert "parse_mode" not in calls[-1].kwargs
        assert "schedule.add" not in " ".join(str(c) for c in calls)

    @pytest.mark.asyncio
    async def test_run_context_carries_explicit_telegram_origin(self):
        from soulbot.events import Content, Event, Part

        bridge = self._make_bridge()
        captured = {}

        async def fake_run(**kwargs):
            captured.update(kwargs)
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text="Done!")]),
                partial=False,
            )

        bridge.runners["test_agent"].run = fake_run
        placeholder = MagicMock(chat_id=123, message_id=456)
        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.effective_chat = MagicMock(id=123)
        update.message = MagicMock(
            text="hello",
            reply_text=AsyncMock(return_value=placeholder),
        )
        context = MagicMock()
        context.bot = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        run_context = captured["run_config"].context
        assert run_context["channel"] == "telegram"
        assert run_context["origin_channel"] == "telegram"
        assert run_context["origin_user"] == "telegram:12345"

    @pytest.mark.asyncio
    async def test_function_response_is_not_injected_into_acp_text(self):
        """Structured tool results are control events, not ACP response text."""
        from soulbot.events import Part, FunctionCall, FunctionResponse

        bridge = self._make_bridge()

        fc_event = self._make_event([
            Part(function_call=FunctionCall(name="schedule.add", args={})),
        ])
        fr_event = self._make_event([
            Part(function_response=FunctionResponse(
                name="schedule.add",
                response={"entry_id": "remind_water", "status": "active"},
            )),
        ])
        text_event = self._make_event([Part(text="Reminder set!")])

        async def fake_run(**kwargs):
            yield fc_event
            yield fr_event
            yield text_event

        bridge.runners["test_agent"].run = fake_run

        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock(return_value=MagicMock(
            chat_id=123, message_id=456,
        ))
        context = MagicMock()
        context.bot = AsyncMock()
        context.bot.edit_message_text = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        calls = context.bot.edit_message_text.call_args_list
        all_text = " ".join(str(c) for c in calls)
        assert calls[-1].kwargs["text"] == "Reminder set!"
        assert "parse_mode" not in calls[-1].kwargs
        assert "remind_water" not in all_text
        assert "active" not in all_text

    @pytest.mark.asyncio
    async def test_partial_stream_and_final_snapshot_render_once_verbatim(self):
        from soulbot.events import Content, Event, Part

        bridge = self._make_bridge()
        chunks = [
            "I'll start\r\n",
            "**Router** | 中文\n",
            "```json\n{\"L2\": true}\n```\n",
        ]
        raw = "".join(chunks)

        async def fake_run(**kwargs):
            for chunk in chunks:
                yield Event(
                    author="test_agent",
                    content=Content(parts=[Part(text=chunk)]),
                    partial=True,
                )
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text=raw)]),
                partial=False,
            )

        bridge.runners["test_agent"].run = fake_run
        placeholder = MagicMock(chat_id=123, message_id=456)
        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.effective_chat = MagicMock(id=123)
        update.message = MagicMock(
            text="hello",
            reply_text=AsyncMock(return_value=placeholder),
        )
        context = MagicMock()
        context.bot = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        assert update.message.reply_text.call_count == 1
        assert context.bot.edit_message_text.call_args_list[-1].kwargs["text"] == raw
        assert all(
            "parse_mode" not in call.kwargs
            for call in context.bot.edit_message_text.call_args_list
        )

    @pytest.mark.asyncio
    async def test_multi_turn_node_report_and_explain_are_delivered_verbatim(
        self,
        monkeypatch,
    ):
        from soulbot.connect import telegram as telegram_module
        from soulbot.events import Content, Event, FunctionCall, FunctionResponse, Part

        bridge = self._make_bridge()
        plan = "▶ NEXT-NODE PLAN — [2/15] NLU\n"
        node_info = (
            "━━━━━━━━━━ [2/15] NLU ━━━━━━━━━━\n"
            "**Report:**\n完整的第二节点报告。\n"
            "**Explain:**\n完整的第二节点解释。\n"
            "━━━━━━━━━━ end [2/15] NLU ━━━━━━━━━━\n"
        )
        expected = plan + node_info

        async def fake_run(**kwargs):
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text=plan)]),
                partial=True,
            )
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text=plan)]),
                partial=False,
            )
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(function_call=FunctionCall(
                    name="cache.write", args={}
                ))]),
                partial=False,
            )
            for piece in (node_info[:45], node_info[45:]):
                yield Event(
                    author="test_agent",
                    content=Content(parts=[Part(text=piece)]),
                    partial=True,
                )
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text=node_info)]),
                partial=False,
            )
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(function_response=FunctionResponse(
                    name="cache.write", response={"status": "ok"}
                ))]),
                partial=False,
            )

        bridge.runners["test_agent"].run = fake_run
        monkeypatch.setattr(telegram_module, "_CHUNK_LIMIT", 70)

        placeholder = MagicMock(chat_id=123, message_id=456)
        reply_count = 0
        physical_messages: list[tuple[MagicMock, str]] = []

        async def reply_text(*args, **kwargs):
            nonlocal reply_count
            reply_count += 1
            if reply_count == 1:
                message = placeholder
            else:
                message = MagicMock(
                    chat_id=123,
                    message_id=456 + reply_count,
                )
            physical_messages.append((message, args[0]))
            return message

        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.effective_chat = MagicMock(id=123)
        update.message = MagicMock(
            text="分析股票 bac",
            reply_text=AsyncMock(side_effect=reply_text),
        )
        context = MagicMock()
        context.bot = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        final_text_by_id = {
            message.message_id: text
            for message, text in physical_messages
        }
        for call in context.bot.edit_message_text.call_args_list:
            final_text_by_id[call.kwargs["message_id"]] = call.kwargs["text"]
        delivered = "".join(
            final_text_by_id[message.message_id]
            for message, _ in physical_messages
        )
        assert delivered == expected
        assert "**Report:**\n完整的第二节点报告。" in delivered
        assert "**Explain:**\n完整的第二节点解释。" in delivered

    @pytest.mark.asyncio
    async def test_legacy_reasoning_event_uses_same_response_message(self):
        from soulbot.events import Content, Event, Part, ProviderReasoningDelta

        bridge = self._make_bridge()

        async def fake_run(**kwargs):
            yield Event(
                author="test_agent",
                reasoning=ProviderReasoningDelta(
                    text="thought\n",
                    update_type="agent_thought_chunk",
                    sequence=0,
                ),
                partial=True,
            )
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text="answer")]),
                partial=False,
            )

        bridge.runners["test_agent"].run = fake_run
        placeholder = MagicMock(chat_id=123, message_id=456)
        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.effective_chat = MagicMock(id=123)
        update.message = MagicMock(
            text="hello",
            reply_text=AsyncMock(return_value=placeholder),
        )
        context = MagicMock()
        context.bot = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        assert update.message.reply_text.call_count == 1
        assert (
            context.bot.edit_message_text.call_args_list[-1].kwargs["text"]
            == "thought\nanswer"
        )

    @pytest.mark.asyncio
    async def test_consumer_failure_does_not_cancel_stream_producer(self, monkeypatch):
        from soulbot.events import Content, Event, Part

        bridge = self._make_bridge()
        producer_cancelled = asyncio.Event()
        producer_completed = asyncio.Event()
        first_edit_failed = asyncio.Event()
        failed_edits = []
        delivered_edits = []

        async def fake_run(**kwargs):
            try:
                yield Event(
                    author="test_agent",
                    content=Content(parts=[Part(text="streaming")]),
                    partial=True,
                )
                await first_edit_failed.wait()
                yield Event(
                    author="test_agent",
                    content=Content(parts=[Part(text="streaming complete")]),
                    partial=False,
                )
                producer_completed.set()
            except asyncio.CancelledError:
                producer_cancelled.set()
                raise

        bridge.runners["test_agent"].run = fake_run
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = 12345
        update.message = AsyncMock()
        update.message.reply_text = AsyncMock(return_value=MagicMock(
            chat_id=123, message_id=456,
        ))
        context = MagicMock()
        context.bot = AsyncMock()

        async def edit_after_one_failure(_bot, _chat_id, _message_id, text):
            if not first_edit_failed.is_set():
                failed_edits.append(text)
                first_edit_failed.set()
                raise RuntimeError("transport failed")
            delivered_edits.append(text)
            return True

        monkeypatch.setattr(
            "soulbot.connect.telegram._edit_plain",
            edit_after_one_failure,
        )
        monkeypatch.setattr(
            "soulbot.connect.telegram._DELIVERY_RETRY_INTERVAL_SECONDS",
            0.0,
        )

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await asyncio.wait_for(bridge._handle_message(update, context), timeout=5)

        assert failed_edits == ["streaming"]
        assert producer_completed.is_set()
        assert not producer_cancelled.is_set()
        assert delivered_edits[-1] == "streaming complete"

    @pytest.mark.asyncio
    async def test_telegram_limit_splits_without_changing_text(
        self,
        monkeypatch,
    ):
        from soulbot.connect import telegram as telegram_module
        from soulbot.events import Content, Event, Part

        bridge = self._make_bridge()
        body = "A" * 30 + "B" * 30 + "C" * 140

        async def fake_run(**kwargs):
            yield Event(
                author="test_agent",
                content=Content(parts=[Part(text=body)]),
                partial=False,
            )

        bridge.runners["test_agent"].run = fake_run
        monkeypatch.setattr(telegram_module, "_CHUNK_LIMIT", 30)

        placeholder = MagicMock(chat_id=123, message_id=456)
        reply_count = 0

        async def reply_text(*args, **kwargs):
            nonlocal reply_count
            reply_count += 1
            if reply_count == 1:
                return placeholder
            return MagicMock(chat_id=123, message_id=456 + reply_count)

        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.effective_chat = MagicMock(id=123)
        update.message = MagicMock(text="hello", reply_text=AsyncMock(side_effect=reply_text))
        context = MagicMock()
        context.bot = AsyncMock()

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await bridge._handle_message(update, context)

        first_chunk = context.bot.edit_message_text.call_args_list[-1].kwargs["text"]
        remaining_chunks = [
            call.args[0]
            for call in update.message.reply_text.call_args_list[1:]
        ]
        assert first_chunk + "".join(remaining_chunks) == body
        assert all(len(chunk) <= 30 for chunk in [first_chunk, *remaining_chunks])
        assert all(
            "parse_mode" not in call.kwargs
            for call in update.message.reply_text.call_args_list
        )

    @pytest.mark.asyncio
    async def test_telegram_retries_second_chunk_without_overwriting_first(
        self,
        monkeypatch,
    ):
        from soulbot.connect import telegram as telegram_module

        bridge = self._make_bridge()
        first_chunk = "A" * 30
        second_chunk = "B" * 20
        body = first_chunk + second_chunk

        async def fake_run(**kwargs):
            yield self._make_event([Part(text=body)])

        bridge.runners["test_agent"].run = fake_run
        monkeypatch.setattr(telegram_module, "_CHUNK_LIMIT", len(first_chunk))
        monkeypatch.setattr(telegram_module, "_DELIVERY_RETRY_INTERVAL_SECONDS", 0.0)
        monkeypatch.setattr(telegram_module, "_DELIVERY_FINAL_RETRY_DELAYS_SECONDS", (0.0, 0.0))

        first_message = MagicMock(chat_id=123, message_id=456)
        second_message = MagicMock(chat_id=123, message_id=789)
        delivered = {}
        send_attempts = []
        first_chunk_at_failure = []

        async def edit_message_text(*, chat_id, message_id, text):
            delivered[message_id] = text

        async def reply_text(text):
            send_attempts.append(text)
            if len(send_attempts) == 1:
                return first_message
            if len(send_attempts) == 2:
                first_chunk_at_failure.append(delivered.get(first_message.message_id))
                raise RuntimeError("second chunk send failed")
            delivered[second_message.message_id] = text
            return second_message

        update = MagicMock()
        update.effective_user = MagicMock(id=12345)
        update.message = MagicMock(text="hello", reply_text=AsyncMock(side_effect=reply_text))
        context = MagicMock()
        context.bot.edit_message_text = AsyncMock(side_effect=edit_message_text)

        with patch.dict("sys.modules", {"telegram.constants": MagicMock()}):
            await asyncio.wait_for(bridge._handle_message(update, context), timeout=5)

        assert first_chunk_at_failure == [first_chunk]
        assert send_attempts == ["...", second_chunk, second_chunk]
        context.bot.edit_message_text.assert_awaited_once_with(
            chat_id=123,
            message_id=first_message.message_id,
            text=first_chunk,
        )
        assert list(delivered) == [first_message.message_id, second_message.message_id]
        assert "".join(delivered.values()) == body


@pytest.fixture
async def telegram_schedule_delivery():
    from types import SimpleNamespace

    from soulbot.bus import BusEvent, EventBus
    from soulbot.bus.events import SCHEDULE_EXECUTED

    bus = EventBus()

    def make_bridge(default_name, runner_names, user_id, chat_id):
        runners = {
            name: SimpleNamespace(agent=SimpleNamespace(name=name))
            for name in runner_names
        }
        bridge = TelegramBridge(
            runner=runners[default_name],
            bot_token=f"synthetic-{default_name}",
            session_service=object(),
            runners=runners,
            default_agent=default_name,
            bus=bus,
            allowed_user_ids={user_id},
            shared_user=False,
            max_tracked_users=2,
            config_env={},
            run_manager=object(),
        )
        bot = SimpleNamespace(set_my_commands=AsyncMock(), send_message=AsyncMock())
        bridge.app = SimpleNamespace(bot=bot)
        bridge._user_chat_cache[f"telegram:{user_id}"] = chat_id
        return bridge, bot

    owner, owner_bot = make_bridge("owner_default", ("owner_default", "heartbeat_owner"), 101, 1001)
    other, other_bot = make_bridge("other_agent", ("other_agent",), 202, 2002)

    async def publish(data):
        return await bus.publish(BusEvent(type=SCHEDULE_EXECUTED, data=data, source="scheduler"))

    try:
        await owner._post_init(owner.app)
        await other._post_init(other.app)
        yield publish, owner_bot, other_bot
    finally:
        await other._post_shutdown(other.app)
        await owner._post_shutdown(owner.app)


@pytest.mark.asyncio
async def test_heartbeat_result_reaches_only_telegram_bridge_owning_target(telegram_schedule_delivery):
    publish, owner_bot, other_bot = telegram_schedule_delivery

    delivered = await publish({
        "entry_id": "hb_heartbeat_owner",
        "origin_channel": "heartbeat",
        "origin_user": "",
        "from_agent": "heartbeat_owner",
        "to_agent": "heartbeat_owner",
        "result": "Synthetic heartbeat result",
    })

    assert delivered == 2
    owner_bot.send_message.assert_awaited_once()
    message = owner_bot.send_message.await_args.kwargs
    assert message["chat_id"] == 1001
    assert "Synthetic heartbeat result" in message["text"]
    other_bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target_fields",
    [
        pytest.param({"to_agent": "unknown_agent"}, id="unknown"),
        pytest.param({}, id="missing"),
        pytest.param({"to_agent": " "}, id="blank"),
        pytest.param({"to_agent": "HEARTBEAT_OWNER"}, id="case-variant"),
        pytest.param({"to_agent": []}, id="non-string"),
    ],
)
async def test_heartbeat_result_with_unowned_target_is_not_sent(telegram_schedule_delivery, target_fields):
    publish, owner_bot, other_bot = telegram_schedule_delivery

    delivered = await publish({
        "entry_id": "hb_unknown_agent",
        "origin_channel": "heartbeat",
        "origin_user": "",
        "result": "Synthetic unowned heartbeat",
        **target_fields,
    })

    assert delivered == 2
    owner_bot.send_message.assert_not_awaited()
    other_bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_telegram_schedule_result_remains_routed_to_the_origin_chat(telegram_schedule_delivery):
    publish, owner_bot, other_bot = telegram_schedule_delivery

    delivered = await publish({
        "entry_id": "telegram_schedule",
        "origin_channel": "telegram",
        "origin_user": "telegram:101",
        "from_agent": "owner_default",
        "to_agent": "other_agent",
        "result": "Synthetic one-user schedule result",
    })

    assert delivered == 2
    owner_bot.send_message.assert_awaited_once()
    message = owner_bot.send_message.await_args.kwargs
    assert message["chat_id"] == 1001
    assert "Synthetic one-user schedule result" in message["text"]
    other_bot.send_message.assert_not_awaited()
