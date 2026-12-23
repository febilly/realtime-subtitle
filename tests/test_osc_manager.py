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
    assert text.splitlines() == [f"{lang}{i}" for i in range(1, 5) for lang in "TS"]
    text = send(["a" * 120, "b" * 80])
    assert len(text) <= 144
    assert [line[:1] for line in text.splitlines()] == ["a", "b"]
    osc._message_history[-1].timestamp -= 11
    assert send(["fresh"]) == "fresh"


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
    assert len(result) <= 144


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
