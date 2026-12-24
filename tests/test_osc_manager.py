import os
import sys
import tempfile
import time
from unittest.mock import MagicMock

import pytest

from module_stubs import monkeypatch_module, pop_module, set_module

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Mock config module with all attributes needed by both projects
mock_config = type(sys)("realtime_subtitle.core.config")
mock_config.IPC_ENABLED = True
mock_config.IPC_HOST = "127.0.0.1"
mock_config.IPC_PORT_RANGE = range(24000, 24010)
mock_config.IPC_DISCOVERY_FILE = os.path.join(tempfile.gettempdir(), "test_rt_discovery.json")
mock_config.IPC_DISCOVERY_TIMEOUT = 30.0
mock_config.IPC_CONNECT_TIMEOUT = 2.0
mock_config.IPC_RECONNECT_MAX_DELAY = 30.0
mock_config.IPC_POLL_INTERVAL = 3.0
mock_config.OSC_COMPAT_MODE = False
mock_config.OSC_TEXT_MAX_LENGTH = 144
mock_config.OSC_SEND_TARGET_PORT = 9000
mock_config.OSC_CLIENT_IP = "127.0.0.1"
mock_config.OSC_SERVER_IP = "127.0.0.1"
mock_config.OSC_COMPAT_LISTEN_PORT = 9001
mock_config.LOCAL_SETTINGS_FILE = os.environ.get(
    "LOCAL_SETTINGS_FILE",
    os.path.join(os.path.dirname(__file__), "..", "build", "test-local-settings.json"),
)
_previous_config = sys.modules.get("realtime_subtitle.core.config")
set_module("realtime_subtitle.core.config", mock_config)

# Mock vrchat_oscquery package and submodules before importing osc_manager
mock_vrchat_common = type(sys)("vrchat_oscquery.common")
mock_vrchat_common.dict_to_dispatcher = lambda d: d
mock_vrchat_common.vrc_client = MagicMock(return_value=MagicMock())
mock_vrchat_common.APP_HOST = "127.0.0.1"
sys.modules["vrchat_oscquery.common"] = mock_vrchat_common

mock_vrchat_threaded = type(sys)("vrchat_oscquery.threaded")
mock_vrchat_threaded.vrc_osc = MagicMock()
sys.modules["vrchat_oscquery.threaded"] = mock_vrchat_threaded

sys.modules["vrchat_oscquery"] = type(sys)("vrchat_oscquery")

from realtime_subtitle.outputs.osc_manager import OSCManager, QueuedMessage
from realtime_subtitle.outputs.osc_sensitive_filter import OscSensitiveWordFilter, phrase_digest
import realtime_subtitle.text.text_processor as text_processor

# Imports above bound the stub; put the real config back so later test
# modules (e.g. llm_refine users) do not inherit it.
if _previous_config is None:
    pop_module("realtime_subtitle.core.config")
else:
    set_module("realtime_subtitle.core.config", _previous_config)


@pytest.fixture(autouse=True)
def _stub_config(monkeypatch):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", mock_config)


def _fresh_osc_manager():
    OSCManager._instance = None
    osc = OSCManager()
    osc.clear_history()
    osc._last_send_time = 0.0
    osc._pending_message = None
    osc._pending_timer = None
    return osc


def test_speak_groups_roll_together_and_previews_are_replaced(monkeypatch):
    osc = _fresh_osc_manager()
    monkeypatch.setattr(osc, "send_text_sync", lambda *_, **kwargs: None)
    send = osc.add_speak_lines_and_send
    assert send(["hello", "你好"]) == "hello\n你好"
    assert send(["draft", "草稿"], ongoing=True, record_history=False).endswith("draft\n草稿")
    assert send(["next", "下句"]) == "hello\n你好\nnext\n下句"
    for i in range(5):
        text = send([f"T{i}", f"S{i}"])
    assert text.splitlines() == ["S0"] + [f"{lang}{i}" for i in range(1, 5) for lang in "TS"]
    text = send(["a" * 120, "b" * 80])
    assert len(text) == 144
    assert text == "a" * 72 + "\n" + "b" * 71
    # Internal history must keep the full untruncated utterance.
    assert osc._message_history[-1].text == "a" * 120 + "\n" + "b" * 80
    osc._message_history[-1].timestamp -= 11
    assert send(["fresh"]) == "fresh"


def test_over_144_drops_oldest_single_line_then_keeps_each_lines_tail(monkeypatch):
    osc = _fresh_osc_manager()
    monkeypatch.setattr(osc, "send_text_sync", lambda *_, **kwargs: None)
    send = osc.add_speak_lines_and_send

    # Older utterance has 2 lines (50 + 40 chars); newer utterance has 2 lines (40 + 40 chars).
    # Total = 50 + 40 + 40 + 40 + 3 newlines = 173 > 144.
    # Dropping only the oldest single line leaves 40 + 40 + 40 + 2 newlines = 122 <= 144.
    old_t = "1" * 50
    old_o = "2" * 40
    new_t = "3" * 40
    new_o = "4" * 40
    send([old_t, old_o])
    assert send([new_t, new_o]) == "\n".join([old_o, new_t, new_o])

    # A long preview must not mutate confirmed history when it drops an older line.
    confirmed_before = [m.text for m in osc._message_history]
    preview = send(["5" * 100, "6" * 30], ongoing=True, record_history=False)
    assert len(preview) <= 144
    assert preview == "5" * 100 + "\n" + "6" * 30
    assert [m.text for m in osc._message_history] == confirmed_before

    # Older 2-line utterance must NOT be pre-truncated before its first line is dropped:
    # dropping the first line lets the full second line (90 chars) fit alongside the new line.
    osc.clear_history()
    send(["X" * 80, "Y" * 90])
    assert send(["Z" * 20]) == "Y" * 90 + "\n" + "Z" * 20

    # Latest 3-line utterance over 144 chars allocates budget short-lines-first
    # and keeps the tail of each truncated line without mutating internal history.
    osc.clear_history()
    l1 = "short line"  # 10 chars
    l2 = "HEAD2." + "B" * 100
    l3 = "HEAD3." + "C" * 100
    result = send([l1, l2, l3])
    # Budget = 144 - 2 newlines = 142.
    # l1 gets 10 (<= 47); remaining 132 split evenly: l2 gets 66, l3 gets 66.
    assert len(result) == 144
    assert result.splitlines() == [l1, "B" * 66, "C" * 66]
    assert osc._message_history[-1].text == f"{l1}\n{l2}\n{l3}"

    # Single-line latest utterance over 144 chars keeps its last 144 chars,
    # while internal history stays untruncated.
    osc.clear_history()
    single = "First sentence. " + "D" * 160
    single_result = send([single])
    assert single_result == "D" * 144
    assert osc._message_history[-1].text == single


def test_over_144_mixed_listen_and_speak_keeps_prefixes_and_tail(monkeypatch):
    osc = _fresh_osc_manager()
    sent = []
    monkeypatch.setattr(osc, "send_text_sync", lambda text, ongoing, **kwargs: sent.append(text))

    osc.add_speak_lines_and_send(["O" * 50, "P" * 40], combined_with_others=True)
    # 2 older lines: ">>> O*50" (54) + "\n" + ">>> P*40" (44)
    # New listen line: "S1：" + "L"*50 (53) -> total = 54+1+44+1+53 = 153 > 144.
    # Drop only oldest single line (">>> O*50"), leaving ">>> P*40\nS1：L*50" (98 <= 144).
    osc.add_message_and_send("L" * 50, speaker="1")
    assert sent[-1] == f">>> {'P' * 40}\nS1：{'L' * 50}"

    # Long mixed-mode Speak utterance truncates only on send; internal history stays full
    # and switching out of mixed mode reclaims the ">>> " prefix budget.
    osc.clear_history()
    long_a = "A" * 100
    long_b = "B" * 70
    mixed_text = osc.add_speak_lines_and_send([long_a, long_b], combined_with_others=True)
    assert len(mixed_text) == 144
    # Prefix overhead = 2 * (4 + 1) - 1 = 9 -> budget 135 -> b gets 67, a gets 68.
    assert mixed_text == f">>> {'A' * 68}\n>>> {'B' * 67}"
    assert osc._message_history[-1].text == f"{long_a}\n{long_b}"

    # Re-render without mixed mode reclaims 8 chars of arrow overhead.
    solo_text = osc._build_combined_history_from_messages(
        list(osc._message_history), combined_with_others=False
    )
    assert len(solo_text) == 144
    assert solo_text == f"{'A' * 73}\n{'B' * 70}"

    # Single-line own message over 144 chars preserves >...< and keeps the tail.
    osc.clear_history()
    own_text = "Hello. " + "Z" * 160
    osc.add_message_and_send(own_text, ongoing=False, own=True)
    assert len(sent[-1]) == 144
    assert sent[-1] == f">{'Z' * 142}<"
    assert osc._message_history[-1].text == own_text

    # Single-line Listen message with speaker label keeps prefix and tail.
    osc.clear_history()
    listen_text = "Intro. " + "K" * 160
    osc.add_message_and_send(listen_text, ongoing=False, speaker="2")
    assert len(sent[-1]) == 144
    assert sent[-1] == f"S2：{'K' * 141}"
    assert osc._message_history[-1].text == listen_text


def test_speak_arrows_follow_mixed_mode_for_history_and_drafts(monkeypatch):
    osc = _fresh_osc_manager()
    sent = []
    monkeypatch.setattr(osc, "send_text_sync", lambda text, ongoing, **kwargs: sent.append(text))
    send = osc.add_speak_lines_and_send
    assert send(["one", "一"]) == "one\n一"
    osc.add_message_and_send("other", speaker="1")
    assert sent[-1] == ">>> one\n>>> 一\nS1：other"
    assert send(["two", "二"], combined_with_others=True) == (
        ">>> one\n>>> 一\nS1：other\n>>> two\n>>> 二"
    )
    assert send(["draft", "草稿"], ongoing=True, record_history=False) == (
        "one\n一\ntwo\n二\ndraft\n草稿"
    )
    assert send(["three", "三"]) == "one\n一\ntwo\n二\nthree\n三"
    long_group = send(["a" * 100, "b" * 100], combined_with_others=True)
    assert len(long_group) <= 144
    assert [line[:5] for line in long_group.splitlines()] == [">>> a", ">>> b"]


def test_add_external_message_sends_message():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_external_message("Hello from yakutan", ongoing=False)

    assert mock_client.send_message.call_count >= 2
    addresses = [call[0][0] for call in mock_client.send_message.call_args_list]
    assert "/chatbox/typing" in addresses
    assert "/chatbox/input" in addresses


def test_add_external_message_with_ongoing():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_external_message("Typing...", ongoing=True)

    input_calls = [call for call in mock_client.send_message.call_args_list if call[0][0] == "/chatbox/input"]
    assert len(input_calls) == 1
    args = input_calls[0][0][1]
    assert args[1] is True
    assert args[2] is False


def _last_chatbox_input_text(mock_client):
    for call in reversed(mock_client.send_message.call_args_list):
        if call[0][0] == "/chatbox/input":
            return call[0][1][0]
    return None


def test_send_preview_messages_renders_multiline_without_recording():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client

    osc.add_message_and_send("已确认句。", ongoing=False, speaker="1")
    assert len(osc._message_history) == 1

    osc._last_send_time = 0.0  # dodge the send cooldown so the preview goes out now
    osc.send_preview_messages_with_history(["在途甲。", "在途乙"], ongoing=True, speaker="1")

    text = _last_chatbox_input_text(mock_client)
    assert text is not None
    # Confirmed history line + the two in-progress preview lines, each on its own line.
    assert "已确认句。" in text
    assert "在途甲。" in text
    assert "在途乙" in text
    assert "\n" in text
    # The preview must NOT be recorded into the confirmed history.
    assert len(osc._message_history) == 1
    assert all("在途" not in msg.text for msg in osc._message_history)


def test_send_preview_messages_ignores_empty():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client

    osc.send_preview_messages_with_history(["", "   ", None], ongoing=True, speaker="1")

    assert mock_client.send_message.call_count == 0
    assert len(osc._message_history) == 0


def test_add_external_message_has_no_speaker_prefix():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_external_message("Hello", ongoing=False)

    input_calls = [call for call in mock_client.send_message.call_args_list if call[0][0] == "/chatbox/input"]
    assert len(input_calls) == 1
    text = input_calls[0][0][1][0]
    assert text == "Hello"
    assert "S" not in text or "：" not in text


def test_add_external_message_empty_ignored():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_external_message("", ongoing=False)
    osc.add_external_message("   ", ongoing=False)

    assert mock_client.send_message.call_count == 0


def test_add_message_and_send_with_speaker_label():
    # Soniox path: a diarized speaker index renders an S{speaker}： prefix.
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_message_and_send("My message", ongoing=False, speaker="1")

    input_calls = [call for call in mock_client.send_message.call_args_list if call[0][0] == "/chatbox/input"]
    assert len(input_calls) == 1
    text = input_calls[0][0][1][0]
    assert text == "S1：My message"


def test_add_message_and_send_without_speaker_is_plain():
    # Gemini path: no speaker provided renders the raw text (no prefix).
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_message_and_send("My message", ongoing=False)

    input_calls = [call for call in mock_client.send_message.call_args_list if call[0][0] == "/chatbox/input"]
    assert len(input_calls) == 1
    text = input_calls[0][0][1][0]
    assert text == "My message"


def test_update_message_replaces_draft_in_history_and_resends():
    # 混合 mode: a fast draft goes out first, then a high/critical refine replaces
    # that same line in place (same speaker prefix, updated text).
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    handle = osc.add_message_and_send("fast draft", ongoing=False, speaker="1")
    assert handle is not None
    assert len(osc._message_history) == 1

    osc._last_send_time = 0.0  # dodge the send cooldown so the update goes out now
    updated = osc.update_message_and_send(handle, "refined text", ongoing=False)

    assert updated is True
    # Still one history entry (replaced in place, not appended).
    assert len(osc._message_history) == 1
    assert osc._message_history[0].text == "refined text"
    text = _last_chatbox_input_text(mock_client)
    assert text == "S1：refined text"


def test_update_message_no_op_for_unknown_handle():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_message_and_send("only draft", ongoing=False, speaker="1")
    mock_client.send_message.reset_mock()

    # A handle that was never issued (e.g. the draft was pruned) is ignored.
    assert osc.update_message_and_send(999999, "should not send", ongoing=False) is False
    assert osc.update_message_and_send(None, "should not send", ongoing=False) is False
    assert mock_client.send_message.call_count == 0
    assert osc._message_history[0].text == "only draft"


def test_speaker_labels_disabled_hides_prefix():
    # When labels are disabled (Gemini), even an explicit speaker is not prefixed.
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False
    osc.set_speaker_labels_enabled(False)

    osc.add_message_and_send("My message", ongoing=False, speaker="1")

    input_calls = [call for call in mock_client.send_message.call_args_list if call[0][0] == "/chatbox/input"]
    assert len(input_calls) == 1
    text = input_calls[0][0][1][0]
    assert text == "My message"


def test_own_message_wrapped_in_brackets():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_message_and_send("My speech", ongoing=False, own=True)

    input_calls = [call for call in mock_client.send_message.call_args_list if call[0][0] == "/chatbox/input"]
    assert len(input_calls) == 1
    text = input_calls[0][0][1][0]
    assert text == ">My speech<"


def test_sensitive_filter_changes_only_osc_output_and_keeps_raw_history():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._sensitive_word_filter = OscSensitiveWordFilter({
        2: {phrase_digest(["blue", "moon"])},
    })

    osc.add_message_and_send("A Blue moon rises", ongoing=False)

    assert _last_chatbox_input_text(mock_client) == "A **** **** rises"
    assert osc._message_history[0].text == "A Blue moon rises"


def test_sensitive_filter_is_enabled_by_default_and_can_be_disabled():
    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._sensitive_word_filter = OscSensitiveWordFilter({
        1: {phrase_digest(["red"])},
    })

    assert osc.get_sensitive_filter_enabled() is True
    osc.set_sensitive_filter_enabled(False)
    osc.add_message_and_send("red alert", ongoing=False)

    assert _last_chatbox_input_text(mock_client) == "red alert"


def test_sensitive_filter_notice_fires_once_only_after_an_actual_replacement():
    osc = _fresh_osc_manager()
    notices = MagicMock()
    osc._sensitive_word_filter = OscSensitiveWordFilter({
        1: {phrase_digest(["red"])},
    })
    osc.set_sensitive_filter_notice_callback(notices)

    assert osc._prepare_outgoing_text_for_osc("green alert") == "green alert"
    notices.assert_not_called()

    assert osc._prepare_outgoing_text_for_osc("red alert") == "*** alert"
    assert osc._prepare_outgoing_text_for_osc("red again") == "*** again"
    notices.assert_called_once_with()


def test_sensitive_filter_notice_is_suppressed_by_default_off_setting():
    osc = _fresh_osc_manager()
    notices = MagicMock()
    osc._sensitive_word_filter = OscSensitiveWordFilter({
        1: {phrase_digest(["red"])},
    })
    osc.set_sensitive_filter_notice_callback(notices)
    osc.set_sensitive_filter_notice_enabled(False)

    assert osc._prepare_outgoing_text_for_osc("red alert") == "*** alert"
    notices.assert_not_called()

    osc.set_sensitive_filter_notice_enabled(True)
    assert osc._prepare_outgoing_text_for_osc("red again") == "*** again"
    notices.assert_called_once_with()


def test_rtl_text_is_processed_before_osc_send(monkeypatch):
    class FakeArabicReshaper:
        @staticmethod
        def reshape(text):
            return f"reshaped:{text}"

    monkeypatch.setattr(text_processor.config, "ENABLE_ARABIC_RESHAPER", True, raising=False)
    monkeypatch.setattr(text_processor, "_arabic_reshaper", FakeArabicReshaper)
    monkeypatch.setattr(text_processor, "_bidi_get_display", lambda text: f"display:{text}")

    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_message_and_send("مرحبا", ongoing=False)

    text = _last_chatbox_input_text(mock_client)
    assert text == f"{text_processor.RTL_RLI}display:reshaped:مرحبا{text_processor.RTL_PDI}"


def test_rtl_text_processing_can_be_disabled(monkeypatch):
    class FailingArabicReshaper:
        @staticmethod
        def reshape(text):
            raise AssertionError("reshaper should not be called when disabled")

    monkeypatch.setattr(text_processor.config, "ENABLE_ARABIC_RESHAPER", False, raising=False)
    monkeypatch.setattr(text_processor, "_arabic_reshaper", FailingArabicReshaper)

    osc = _fresh_osc_manager()
    mock_client = MagicMock()
    osc._client = mock_client
    osc._udp_send_target = ("127.0.0.1", 9000)
    osc._compat_mode_enabled = lambda: False

    osc.add_message_and_send("مرحبا", ongoing=False)

    text = _last_chatbox_input_text(mock_client)
    assert text == "مرحبا"


def test_truncate_text():
    osc = _fresh_osc_manager()
    long_text = "A" * 200
    result = osc._truncate_text(long_text, max_length=144)
    assert result == "A" * 144

    # Drops earlier sentences on punctuation and keeps the tail.
    punctuated = "First sentence. " + "B" * 160
    assert osc._truncate_text(punctuated, max_length=144) == "B" * 144

    # Wrapped RTL text drops older lines and keeps the tail of the last line.
    rtl_wrapped = f"{text_processor.RTL_RLI}{'1' * 90}{text_processor.RTL_PDI}\n{text_processor.RTL_RLI}start. {'2' * 160}{text_processor.RTL_PDI}"
    rtl_result = osc._truncate_text(rtl_wrapped, max_length=144)
    assert len(rtl_result) == 144
    assert rtl_result == f"{text_processor.RTL_RLI}{'2' * 142}{text_processor.RTL_PDI}"


def test_build_combined_history_respects_max_lines():
    osc = _fresh_osc_manager()
    now = time.time()
    for i in range(15):
        osc._message_history.append(type("Msg", (), {"text": f"msg{i}", "timestamp": now, "speaker": "1"})())
    combined = osc._build_combined_history_locked()
    lines = combined.split("\n")
    assert len(lines) <= 9


@pytest.mark.asyncio
async def test_vrchat_disconnect_and_stop_server_clear_mute_state():
    osc = _fresh_osc_manager()
    received = []
    osc.set_mute_callback(received.append)

    # Not connected initially
    assert osc.is_vrchat_connected() is False
    assert osc.get_last_mute_value() is None

    # VRChat connects and sends MuteSelf=True
    osc._on_vrchat_service_added("VRChat-Client-1234._oscjson._tcp.local.")
    osc._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert osc.is_vrchat_connected() is True
    assert osc.get_last_mute_value() is True
    assert received == [True]

    # VRChat service disappears -> clears connected state and unmutes mic
    osc._on_vrchat_service_removed("VRChat-Client-1234._oscjson._tcp.local.")
    assert osc.is_vrchat_connected() is False
    assert osc.get_last_mute_value() is None
    assert received == [True, False]

    # Also verify stop_server clears connected/muted state
    osc._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert osc.is_vrchat_connected() is True
    await osc.stop_server()
    assert osc.is_vrchat_connected() is False
    assert osc.get_last_mute_value() is None
    assert received[-1] is False


@pytest.mark.asyncio
async def test_concurrent_start_server_does_not_deadlock_event_loop():
    import asyncio
    import threading

    osc = _fresh_osc_manager()
    entered = threading.Event()
    release = threading.Event()
    fake_httpd = MagicMock()
    calls = 0

    def blocking_start():
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(timeout=2.0)
        return fake_httpd

    osc._start_oscquery_service_blocking = blocking_start

    first = asyncio.create_task(osc.start_server("RealtimeSubtitle"))
    assert await asyncio.to_thread(entered.wait, 2.0)

    # A second start_server() on the same event loop must return immediately
    # instead of deadlocking on the synchronous lock held across await.
    second = asyncio.create_task(osc.start_server("RealtimeSubtitle"))
    await asyncio.wait_for(second, timeout=1.0)

    release.set()
    await asyncio.wait_for(first, timeout=2.0)

    assert calls == 1
    assert osc._oscquery_httpd is fake_httpd
    await osc.stop_server()
    fake_httpd.shutdown.assert_called_once_with()
    fake_httpd.server_close.assert_called_once_with()


@pytest.mark.asyncio
async def test_stop_server_while_start_server_in_flight_cleans_up_stale_httpd():
    import asyncio
    import threading

    osc = _fresh_osc_manager()
    entered = threading.Event()
    release = threading.Event()
    fake_httpd = MagicMock()

    def blocking_start():
        entered.set()
        assert release.wait(timeout=2.0)
        return fake_httpd

    osc._start_oscquery_service_blocking = blocking_start

    start_task = asyncio.create_task(osc.start_server("RealtimeSubtitle"))
    assert await asyncio.to_thread(entered.wait, 2.0)

    await asyncio.wait_for(osc.stop_server(), timeout=1.0)
    release.set()
    await asyncio.wait_for(start_task, timeout=2.0)

    assert osc._oscquery_httpd is None
    fake_httpd.shutdown.assert_called_once_with()
    fake_httpd.server_close.assert_called_once_with()


def test_parse_and_extract_oscquery_mute_value():
    osc = _fresh_osc_manager()
    assert osc._parse_mute_value(True) is True
    assert osc._parse_mute_value(False) is False
    assert osc._parse_mute_value(1) is True
    assert osc._parse_mute_value(0) is False
    assert osc._parse_mute_value("muted") is True
    assert osc._parse_mute_value("off") is False
    assert osc._parse_mute_value("unknown") is None

    assert osc._extract_mute_from_node({"VALUE": [True]}) is True
    assert osc._extract_mute_from_node({"VALUE": [False], "TYPE": "T"}) is False
    assert osc._extract_mute_from_node({"TYPE": "T"}) is True
    assert osc._extract_mute_from_node({"TYPE": "F"}) is False
    assert osc._extract_mute_from_node({}) is None

    tree = {
        "CONTENTS": {
            "avatar": {
                "CONTENTS": {
                    "parameters": {
                        "CONTENTS": {
                            "MuteSelf": {"VALUE": [True], "TYPE": "T"},
                        }
                    }
                }
            }
        }
    }
    node = osc._find_oscquery_node(tree, "/avatar/parameters/MuteSelf")
    assert osc._extract_mute_from_node(node) is True


def test_fetch_mute_state_falls_back_to_root_tree():
    osc = _fresh_osc_manager()
    calls = []

    def fake_http_get_json(url, timeout):
        calls.append(url)
        if url.endswith("/avatar/parameters/MuteSelf"):
            raise OSError("leaf unavailable")
        return {
            "CONTENTS": {
                "avatar": {
                    "CONTENTS": {
                        "parameters": {
                            "CONTENTS": {
                                "MuteSelf": {"TYPE": "T"},
                            }
                        }
                    }
                }
            }
        }

    osc._http_get_json = fake_http_get_json
    assert osc._fetch_mute_state_from_endpoint("127.0.0.1", 55555, 1.0) is True
    assert calls == [
        "http://127.0.0.1:55555/avatar/parameters/MuteSelf",
        "http://127.0.0.1:55555/",
    ]


@pytest.mark.asyncio
async def test_probe_initial_mute_state_applies_and_does_not_trigger_double_mute_clear():
    osc = _fresh_osc_manager()
    received = []
    clears = []
    osc.set_mute_callback(received.append)
    osc.add_double_mute_clear_listener(lambda: clears.append(True))
    osc.clear_chatbox = lambda: clears.append("clear")
    osc._probe_mute_state_blocking = lambda timeout: True

    result = await osc.probe_initial_mute_state(timeout=1.0)
    assert result is True
    assert osc.get_last_mute_value() is True
    assert osc.is_vrchat_connected() is True
    assert received == [True]
    # Probing initial MuteSelf=True must not arm double-mute clear.
    assert osc._last_mute_engaged_time is None
    assert clears == []

    # A duplicate live MuteSelf=True is ignored, and unmuting notifies immediately.
    osc._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert received == [True]
    osc._handle_mute_self("/avatar/parameters/MuteSelf", False)
    assert received == [True, False]


@pytest.mark.asyncio
async def test_probe_initial_mute_state_yields_to_live_event():
    import asyncio
    import threading

    osc = _fresh_osc_manager()
    received = []
    osc.set_mute_callback(received.append)
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(timeout):
        entered.set()
        assert release.wait(timeout=2.0)
        return True

    osc._probe_mute_state_blocking = slow_probe
    probe_task = asyncio.create_task(osc.probe_initial_mute_state(timeout=1.0))
    assert await asyncio.to_thread(entered.wait, 2.0)

    # Live MuteSelf=False arrives before the probe finishes -> live value wins.
    osc._handle_mute_self("/avatar/parameters/MuteSelf", False)
    release.set()
    result = await asyncio.wait_for(probe_task, timeout=2.0)
    assert result is None
    assert osc.get_last_mute_value() is False
    assert received == [False]


@pytest.mark.asyncio
async def test_start_server_automatically_probes_initial_mute_state():
    import asyncio

    osc = _fresh_osc_manager()
    fake_httpd = MagicMock()
    received = []
    osc.set_mute_callback(received.append)
    osc._start_oscquery_service_blocking = lambda: fake_httpd
    probe_calls = 0

    def fake_probe(timeout):
        nonlocal probe_calls
        probe_calls += 1
        return True

    osc._probe_mute_state_blocking = fake_probe

    await osc.start_server("RealtimeSubtitle")
    probe_task = osc._mute_probe_task
    assert probe_task is not None
    await asyncio.wait_for(probe_task, timeout=2.0)

    assert probe_calls == 1
    assert osc.is_vrchat_connected() is True
    assert osc.get_last_mute_value() is True
    assert received == [True]

    await osc.stop_server()


@pytest.mark.asyncio
async def test_start_server_when_already_running_with_unknown_mute_reprobes_without_deadlock():
    import asyncio

    osc = _fresh_osc_manager()
    fake_httpd = MagicMock()
    received = []
    osc.set_mute_callback(received.append)
    osc._start_oscquery_service_blocking = lambda: fake_httpd
    results = iter([None, True])
    osc._probe_mute_state_blocking = lambda timeout: next(results)

    await osc.start_server("RealtimeSubtitle")
    first_probe = osc._mute_probe_task
    assert first_probe is not None
    await asyncio.wait_for(first_probe, timeout=2.0)
    assert osc.get_last_mute_value() is None

    # Second call while already running and MuteSelf still unknown re-probes cleanly.
    await asyncio.wait_for(osc.start_server("RealtimeSubtitle"), timeout=1.0)
    second_probe = osc._mute_probe_task
    assert second_probe is not None
    await asyncio.wait_for(second_probe, timeout=2.0)
    assert osc.get_last_mute_value() is True
    assert received == [True]

    await osc.stop_server()


@pytest.mark.asyncio
async def test_oscquery_start_failure_triggers_udp_fallback_and_stop_cleans_up():
    osc = _fresh_osc_manager()
    fake_server = MagicMock()
    created = []

    def fail_start():
        raise RuntimeError("mdns bind failed")

    osc._start_oscquery_service_blocking = fail_start
    osc._get_udp_port_occupants = lambda port: []

    def fake_create(host, port):
        created.append((host, port))
        return fake_server

    osc._create_udp_fallback_server = fake_create

    await osc.start_server("RealtimeSubtitle")
    assert created == [("127.0.0.1", 9001)]
    assert osc.is_udp_fallback_active() is True

    await osc.stop_server()
    assert osc.is_udp_fallback_active() is False
    fake_server.shutdown.assert_called_once_with()
    fake_server.server_close.assert_called_once_with()


@pytest.mark.asyncio
async def test_oscquery_timeout_while_vrchat_running_starts_udp_fallback():
    import asyncio

    osc = _fresh_osc_manager()
    fake_httpd = MagicMock()
    fake_server = MagicMock()
    created = []

    osc._osc_udp_fallback_timeout_seconds = 0.05
    osc._osc_udp_fallback_retry_seconds = 0.05
    osc._start_oscquery_service_blocking = lambda: fake_httpd
    osc._probe_mute_state_blocking = lambda timeout: None
    osc._is_vrchat_running = lambda: True
    osc._get_udp_port_occupants = lambda port: []
    osc._create_udp_fallback_server = lambda host, port: (created.append((host, port)), fake_server)[1]

    await osc.start_server("RealtimeSubtitle")
    task = osc._osc_udp_fallback_task
    assert task is not None
    await asyncio.wait_for(task, timeout=2.0)

    assert created == [("127.0.0.1", 9001)]
    assert osc.is_udp_fallback_active() is True

    await osc.stop_server()
    fake_server.shutdown.assert_called_once_with()


@pytest.mark.asyncio
async def test_udp_fallback_skips_when_port_occupied_or_disabled():
    import asyncio

    # 1. Occupied via occupant scan
    osc = _fresh_osc_manager()
    created = []
    osc._start_oscquery_service_blocking = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    osc._get_udp_port_occupants = lambda port: [{"pid": 999, "name": "OtherOsc"}]
    osc._create_udp_fallback_server = lambda host, port: created.append((host, port))

    await osc.start_server("RealtimeSubtitle")
    assert created == []
    assert osc.is_udp_fallback_active() is False

    # 2. Occupied via OSError on bind
    osc2 = _fresh_osc_manager()
    osc2._start_oscquery_service_blocking = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    osc2._get_udp_port_occupants = lambda port: []
    osc2._create_udp_fallback_server = lambda host, port: (_ for _ in ()).throw(OSError("in use"))

    await osc2.start_server("RealtimeSubtitle")
    assert osc2.is_udp_fallback_active() is False

    # 3. Disabled via toggle
    osc3 = _fresh_osc_manager()
    osc3.set_osc_udp_fallback_enabled(False)
    osc3._start_oscquery_service_blocking = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    osc3._get_udp_port_occupants = lambda port: []
    osc3._create_udp_fallback_server = lambda host, port: created.append((host, port))

    await osc3.start_server("RealtimeSubtitle")
    assert created == []
    assert osc3.is_udp_fallback_active() is False

    # 4. Connected via OSCQuery before timeout -> never binds fallback
    osc4 = _fresh_osc_manager()
    osc4._osc_udp_fallback_timeout_seconds = 0.05
    osc4._osc_udp_fallback_retry_seconds = 0.05
    osc4._start_oscquery_service_blocking = lambda: MagicMock()
    osc4._probe_mute_state_blocking = lambda timeout: True
    osc4._is_vrchat_running = lambda: True
    osc4._get_udp_port_occupants = lambda port: []
    osc4._create_udp_fallback_server = lambda host, port: created.append((host, port))

    await osc4.start_server("RealtimeSubtitle")
    await asyncio.wait_for(osc4._mute_probe_task, timeout=2.0)
    await asyncio.sleep(0.1)
    assert created == []
    assert osc4.is_udp_fallback_active() is False
    await osc4.stop_server()


@pytest.mark.asyncio
async def test_disabling_udp_fallback_stops_active_server_and_reenabling_reschedules():
    import asyncio

    osc = _fresh_osc_manager()
    fake_httpd = MagicMock()
    fake_server = MagicMock()
    osc._osc_udp_fallback_timeout_seconds = 0.05
    osc._osc_udp_fallback_retry_seconds = 0.05
    osc._start_oscquery_service_blocking = lambda: fake_httpd
    osc._probe_mute_state_blocking = lambda timeout: None
    osc._is_vrchat_running = lambda: True
    osc._get_udp_port_occupants = lambda port: []
    osc._create_udp_fallback_server = lambda host, port: fake_server

    await osc.start_server("RealtimeSubtitle")
    await asyncio.wait_for(osc._osc_udp_fallback_task, timeout=2.0)
    assert osc.is_udp_fallback_active() is True

    osc.set_osc_udp_fallback_enabled(False)
    assert osc.is_udp_fallback_active() is False
    await asyncio.sleep(0.05)
    fake_server.shutdown.assert_called_once_with()

    # Re-enabling while OSCQuery is still running and disconnected reschedules monitor.
    fake_server2 = MagicMock()
    osc._create_udp_fallback_server = lambda host, port: fake_server2
    osc.set_osc_udp_fallback_enabled(True)
    assert osc._osc_udp_fallback_task is not None
    await asyncio.wait_for(osc._osc_udp_fallback_task, timeout=2.0)
    assert osc.is_udp_fallback_active() is True

    await osc.stop_server()


def test_create_udp_fallback_server_receives_mute_self_and_is_exclusive():
    import socket
    from pythonosc.udp_client import SimpleUDPClient

    osc = _fresh_osc_manager()
    received = []
    osc.set_mute_callback(received.append)

    server = osc._create_udp_fallback_server("127.0.0.1", 0)
    port = server.server_address[1]
    try:
        # Second bind on the same loopback port must fail (never steal).
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            with pytest.raises(OSError):
                probe.bind(("127.0.0.1", port))
        finally:
            probe.close()

        client = SimpleUDPClient("127.0.0.1", port)
        client.send_message("/avatar/parameters/MuteSelf", True)
        deadline = time.monotonic() + 2.0
        while not received and time.monotonic() < deadline:
            time.sleep(0.02)
        assert received == [True]
        assert osc.is_vrchat_connected() is True
    finally:
        osc._shutdown_udp_fallback_server(server)


@pytest.mark.asyncio
async def test_late_oscquery_connection_releases_active_udp_fallback():
    import asyncio

    # 1. Even if fallback already delivered MuteSelf=True, a subsequent duplicate
    #    MuteSelf=True from OSCQuery releases port 9001 without re-notifying.
    osc = _fresh_osc_manager()
    received = []
    osc.set_mute_callback(received.append)
    fake_server = MagicMock()
    osc._osc_udp_fallback_timeout_seconds = 0.05
    osc._osc_udp_fallback_retry_seconds = 0.05
    osc._start_oscquery_service_blocking = lambda: MagicMock()
    osc._probe_mute_state_blocking = lambda timeout: None
    osc._is_vrchat_running = lambda: True
    osc._get_udp_port_occupants = lambda port: []
    osc._create_udp_fallback_server = lambda host, port: fake_server

    await osc.start_server("RealtimeSubtitle")
    await asyncio.wait_for(osc._osc_udp_fallback_task, timeout=2.0)
    assert osc.is_udp_fallback_active() is True

    osc._handle_udp_fallback_mute_self("/avatar/parameters/MuteSelf", True)
    assert received == [True]
    assert osc.is_udp_fallback_active() is True

    osc._handle_oscquery_mute_self("/avatar/parameters/MuteSelf", True)
    assert received == [True]
    assert osc.is_udp_fallback_active() is False
    await asyncio.sleep(0.05)
    fake_server.shutdown.assert_called_once_with()
    fake_server.server_close.assert_called_once_with()
    await osc.stop_server()

    # 2. A successful OSCQuery initial probe also releases an active fallback server.
    osc2 = _fresh_osc_manager()
    received2 = []
    osc2.set_mute_callback(received2.append)
    fake_server2 = MagicMock()
    osc2._osc_udp_fallback_server = fake_server2
    osc2._probe_mute_state_blocking = lambda timeout: False

    result = await osc2.probe_initial_mute_state(timeout=1.0)
    assert result is False
    assert received2 == [False]
    assert osc2.is_udp_fallback_active() is False
    await asyncio.sleep(0.05)
    fake_server2.shutdown.assert_called_once_with()
    fake_server2.server_close.assert_called_once_with()
