"""Unit tests for Speak's remove_trailing_period option (ported from Yakutan)."""

import asyncio
from unittest.mock import MagicMock

import pytest

from realtime_subtitle.speak.config import SpeakConfig
from realtime_subtitle.speak.speak_session import SpeakSession


def test_speak_config_remove_trailing_period_default_and_patch():
    cfg = SpeakConfig()
    assert cfg.remove_trailing_period is False
    assert cfg.to_dict()["remove_trailing_period"] is False

    needs_restart = cfg.apply_patch({"remove_trailing_period": True})
    assert needs_restart is False
    assert cfg.remove_trailing_period is True
    assert cfg.to_dict()["remove_trailing_period"] is True

    cfg.apply_patch({"remove_trailing_period": False})
    assert cfg.remove_trailing_period is False


def test_strip_trailing_period_matches_yakutan_rules():
    assert SpeakSession._strip_trailing_period("") == ""
    assert SpeakSession._strip_trailing_period("你好。") == "你好"
    assert SpeakSession._strip_trailing_period("Hello.  ") == "Hello"
    assert SpeakSession._strip_trailing_period("Full width．") == "Full width"
    assert SpeakSession._strip_trailing_period("Hello...") == "Hello.."
    assert SpeakSession._strip_trailing_period("Really?") == "Really?"
    assert SpeakSession._strip_trailing_period("真的吗！") == "真的吗！"


def test_build_chatbox_lines_respects_remove_trailing_period():
    session = SpeakSession(lambda _p: asyncio.sleep(0), osc_mgr=MagicMock())
    session.config.show_original_in_chatbox = True

    # Default off preserves trailing periods.
    assert session._build_chatbox_lines(
        source="你好。",
        translated_source="你好。",
        translation="Hello.",
        secondary_translation="こんにちは。",
        is_final=True,
        expect_translation=True,
    ) == ["Hello.", "こんにちは。", "你好。"]

    # Enabled removes one trailing period from every chatbox line.
    session.config.remove_trailing_period = True
    assert session._build_chatbox_lines(
        source="你好。",
        translated_source="你好。",
        translation="Hello.",
        secondary_translation="こんにちは。",
        is_final=True,
        expect_translation=True,
    ) == ["Hello", "こんにちは", "你好"]

    # ASR-only mode also strips trailing period when enabled.
    assert session._build_chatbox_lines(
        source="テスト．",
        translated_source="テスト．",
        translation="",
        secondary_translation="",
        is_final=True,
        expect_translation=False,
    ) == ["テスト"]


@pytest.mark.asyncio
async def test_emit_update_strips_only_trailing_period_for_grouped_sentences():
    broadcasts = []
    sent_lines = []

    class _DummyOsc:
        def add_speak_lines_and_send(self, lines, **_kwargs):
            sent_lines.append(list(lines))
            return True

    async def broadcast(payload):
        broadcasts.append(payload)

    session = SpeakSession(broadcast, osc_mgr=_DummyOsc())
    session._running = True
    session._can_send_osc = lambda: True
    session.config.remove_trailing_period = True
    session.config.show_original_in_chatbox = True
    group = {}

    await session._emit_update(
        utterance_id="u1",
        source="你好。",
        source_language="zh",
        translation="Hello.",
        translated_source="你好。",
        target_language="en",
        secondary_translation="",
        secondary_target_language="",
        is_final=True,
        expect_translation=True,
        send_osc=True,
        group=group,
        last=False,
    )
    await session._emit_update(
        utterance_id="u2",
        source="很高兴认识你。",
        source_language="zh",
        translation="Nice to meet you.",
        translated_source="很高兴认识你。",
        target_language="en",
        secondary_translation="",
        secondary_target_language="",
        is_final=True,
        expect_translation=True,
        send_osc=True,
        group=group,
        last=True,
    )

    assert sent_lines == [
        ["Hello", "你好"],
        ["Nice to meet you", "很高兴认识你"],
    ]
    updates = [b for b in broadcasts if b.get("type") == "speak_update"]
    assert updates[-1]["source"] == "你好。很高兴认识你"
    assert updates[-1]["translation"] == "Hello. Nice to meet you"
