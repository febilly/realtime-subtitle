"""Regression tests for Stage 2 dual-stream, OSC, Staging protocol, and switch-matrix fixes."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from realtime_subtitle.core.transcript_recorder import TranscriptRecorder
from realtime_subtitle.outputs.osc_draft import OscDraftPublisher
from realtime_subtitle.outputs.osc_manager import OSCManager
from realtime_subtitle.sessions.realtime_session_base import RealtimeSessionBase
from realtime_subtitle.speak.gemini_asr_client import GeminiMicClient
from realtime_subtitle.speak.qwen_asr_client import QwenAudio3WsClient, QwenEndpointInfo
from realtime_subtitle.speak.speak_session import SpeakSession
from realtime_subtitle.speak.translator import SpeakTranslationResult, SpeakTranslator
from realtime_subtitle.web.web_server import WebServer


class _DummySession(RealtimeSessionBase):
    PROVIDER_NAME = "Dummy"

    def __init__(self):
        super().__init__(logger=MagicMock(), broadcast_callback=AsyncMock())
        self.is_paused = False
        self._audio_source = "system"

    def get_audio_source(self):
        return self._audio_source

    def set_audio_source(self, source):
        self._audio_source = source
        return True, f"switched to {source}"

    def pause(self):
        self.is_paused = True
        return True

    def resume(self, **kwargs):
        self.is_paused = False
        return True


class _StubTranslator(SpeakTranslator):
    async def translate(self, text, **kwargs):
        return SpeakTranslationResult(
            text=f"[tr:{kwargs.get('target_language', '')}] {text}",
            is_partial=kwargs.get("is_partial", False),
            backend="stub",
        )


class _EmptyTranslator(SpeakTranslator):
    async def translate(self, text, **kwargs):
        return SpeakTranslationResult(
            text="",
            is_partial=kwargs.get("is_partial", False),
            backend="empty",
            filler_only=True,
        )


def _make_webserver(session=None, stored_settings=None):
    sess = session if session is not None else _DummySession()
    with patch("realtime_subtitle.web.web_server.local_store.load", return_value=dict(stored_settings or {})):
        ws = WebServer(session=sess, logger=MagicMock())
    ws.get_api_key = lambda: "dummy"
    ws.broadcast_to_clients = AsyncMock()
    return ws


# ---------------------------------------------------------------------------
# Defect 1: WebServer._is_others_sending_osc() crash + SpeakSession guard
# ---------------------------------------------------------------------------

def test_1_webserver_is_others_sending_osc_uses_session_and_vrchat_pack():
    session = _DummySession()
    session.set_vrchat_pack_enabled(True)
    session.set_osc_translation_enabled(True)

    ws = _make_webserver(
        session=session,
        stored_settings={"featurePacks.v1": json.dumps({"version": 1, "confirmed": True, "enabled": {"vrchat": True}})},
    )
    ws.listen_enabled = True
    ws._global_paused = False
    session.is_paused = False

    assert ws._is_others_sending_osc() is True

    session.set_osc_translation_enabled(False)
    assert ws._is_others_sending_osc() is False

    session.set_osc_translation_enabled(True)
    ws.feature_packs["vrchat"] = False
    assert ws._is_others_sending_osc() is False


@pytest.mark.asyncio
async def test_1_speak_session_emit_update_survives_is_others_callback_exception():
    broadcasts = []

    async def on_broadcast(frame):
        broadcasts.append(frame)

    fake_osc = MagicMock()
    fake_osc.add_speak_lines_and_send.return_value = "hello"

    def boom():
        raise AttributeError("simulated broken callback")

    speak = SpeakSession(on_broadcast, osc_mgr=fake_osc, is_others_sending_osc=boom)
    speak.loop = asyncio.get_running_loop()
    speak._running = True
    speak.config.enabled = True

    await speak._emit_update(
        utterance_id="spk-test1",
        source="你好",
        source_language="zh",
        translation="Hello",
        target_language="en",
        secondary_translation="",
        secondary_target_language="",
        is_final=True,
        expect_translation=True,
        send_osc=True,
    )

    speak_updates = [b for b in broadcasts if b.get("type") == "speak_update"]
    assert len(speak_updates) == 1
    assert speak_updates[0]["translation"] == "Hello"
    fake_osc.add_speak_lines_and_send.assert_called_once()


# ---------------------------------------------------------------------------
# Defect 2: QwenAudio3WsClient._run_loop() must not block event loop
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_2_qwen_resolve_endpoint_does_not_block_event_loop():
    def slow_resolver(_run_id: str) -> QwenEndpointInfo:
        time.sleep(0.25)
        raise RuntimeError("401 unauthorized")

    errors = []
    client = QwenAudio3WsClient(
        on_result=lambda *_args: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        endpoint_resolver=slow_resolver,
    )

    max_lag_ms = 0.0
    stop_monitor = asyncio.Event()

    async def monitor():
        nonlocal max_lag_ms
        while not stop_monitor.is_set():
            t0 = time.monotonic()
            await asyncio.sleep(0.02)
            lag_ms = (time.monotonic() - t0 - 0.02) * 1000.0
            if lag_ms > max_lag_ms:
                max_lag_ms = lag_ms

    mon_task = asyncio.create_task(monitor())
    try:
        client.start(asyncio.get_running_loop())
        await asyncio.sleep(0.35)
    finally:
        stop_monitor.set()
        await mon_task
        client.stop()

    assert errors and errors[0][0] == "auth_or_balance"
    assert max_lag_ms < 120.0, f"Event loop stalled for {max_lag_ms:.1f}ms during _resolve_endpoint()"


# ---------------------------------------------------------------------------
# Defect 3: GeminiMicClient stops on terminal 401/403 and WS 4003
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: type("WsClosed", (Exception,), {"code": 4003})("forbidden"),
        lambda: type("Http401", (Exception,), {"status_code": 401})("HTTP 401 Unauthorized"),
        lambda: type("Http403", (Exception,), {"status_code": 403})("HTTP 403 Forbidden"),
    ],
)
def test_3_gemini_mic_client_stops_on_terminal_auth_errors(exc_factory):
    errors = []
    connect_calls = 0

    class _FakeStream:
        def recv(self, timeout=0.25):
            raise exc_factory()

        def close(self, reason=""):
            pass

    def fake_connect():
        nonlocal connect_calls
        connect_calls += 1
        return _FakeStream()

    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_args: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        on_state=lambda _state: None,
    )
    client._connect = fake_connect
    client._active.set()

    t = threading.Thread(target=client._run, daemon=True)
    t.start()
    t.join(timeout=1.5)

    assert not t.is_alive(), "GeminiMicClient._run did not exit on terminal auth error"
    assert connect_calls == 1
    assert len(errors) == 1
    assert errors[0][0] == "auth_or_balance"


# ---------------------------------------------------------------------------
# Defect 4: OSCManager._pending_timer leak after OSC off / Speak stop
# ---------------------------------------------------------------------------

def test_4_osc_manager_cancel_pending_prevents_delayed_udp_send():
    mgr = OSCManager()
    mgr.clear_history()
    sent = []
    orig_send = mgr._send_message_immediately
    orig_cooldown = mgr._cooldown_seconds
    mgr._cooldown_seconds = 0.25
    mgr._last_send_time = 0.0
    mgr._send_message_immediately = lambda text, ongoing: sent.append((text, ongoing))
    try:
        mgr.add_message_and_send("first", ongoing=False, speaker="1")
        mgr.add_message_and_send("second", ongoing=False, speaker="1")
        assert len(sent) == 1
        assert mgr._pending_timer is not None

        assert hasattr(mgr, "cancel_pending")
        mgr.cancel_pending()
        assert mgr._pending_timer is None
        assert mgr._pending_message is None

        time.sleep(0.35)
        assert len(sent) == 1, f"Pending UDP leaked after cancel_pending: {sent}"
    finally:
        mgr._send_message_immediately = orig_send
        mgr._cooldown_seconds = orig_cooldown
        mgr.clear_history()


@pytest.mark.asyncio
async def test_4_speak_stop_cancels_pending_osc_timer():
    mgr = OSCManager()
    if mgr._pending_timer is not None:
        mgr._pending_timer.cancel()
        mgr._pending_timer = None
    mgr._pending_message = None
    mgr.clear_history()
    sent = []
    orig_send = mgr._send_message_immediately
    orig_cooldown = mgr._cooldown_seconds
    mgr._cooldown_seconds = 0.25
    mgr._last_send_time = 0.0
    mgr._send_message_immediately = lambda text, ongoing: sent.append((text, ongoing))
    try:
        speak = SpeakSession(AsyncMock(), osc_mgr=mgr)
        speak._running = True
        speak.config.enabled = True

        mgr.add_speak_lines_and_send(["one"], ongoing=False, combined_with_others=False)
        mgr.add_speak_lines_and_send(["two"], ongoing=False, combined_with_others=False)
        assert len(sent) == 1
        assert mgr._pending_timer is not None

        await speak.stop()
        assert mgr._pending_timer is None
        time.sleep(0.35)
        assert len(sent) == 1, f"Pending UDP leaked after Speak stop: {sent}"
    finally:
        mgr._send_message_immediately = orig_send
        mgr._cooldown_seconds = orig_cooldown
        mgr.clear_history()


# ---------------------------------------------------------------------------
# Defect 5: Disabling vrchat pack suppresses Listen OSC and cancels timer
# ---------------------------------------------------------------------------

def test_5_vrchat_pack_off_suppresses_get_osc_translation_enabled_and_cancels_timer():
    mgr = OSCManager()
    mgr.clear_history()
    orig_send = mgr._send_message_immediately
    orig_cooldown = mgr._cooldown_seconds
    mgr._cooldown_seconds = 0.3
    mgr._last_send_time = 0.0
    sent = []
    mgr._send_message_immediately = lambda text, ongoing: sent.append((text, ongoing))
    try:
        session = _DummySession()
        session.set_vrchat_pack_enabled(True)
        session.set_osc_translation_enabled(True)
        assert session.get_osc_translation_enabled() is True

        mgr.add_message_and_send("msg1", ongoing=False, speaker="1")
        mgr.add_message_and_send("msg2", ongoing=False, speaker="1")
        assert mgr._pending_timer is not None

        session.set_vrchat_pack_enabled(False)
        assert session.get_osc_translation_enabled() is False
        assert mgr._pending_timer is None

        time.sleep(0.35)
        assert len(sent) == 1

        session.set_vrchat_pack_enabled(True)
        assert session.get_osc_translation_enabled() is True
    finally:
        mgr._send_message_immediately = orig_send
        mgr._cooldown_seconds = orig_cooldown
        mgr.clear_history()


# ---------------------------------------------------------------------------
# Defect 6: OscDraftPublisher TOCTOU race
# ---------------------------------------------------------------------------

def test_6_osc_draft_publisher_rechecks_enabled_getter_before_publish_final():
    fake_mgr = MagicMock()
    osc_state = {"enabled": True}

    pub = OscDraftPublisher(
        fake_mgr,
        enabled=osc_state["enabled"],
        enabled_getter=lambda: osc_state["enabled"],
        wants_draft=False,
        speaker="1",
    )
    # Flip OSC off while LLM is in flight
    osc_state["enabled"] = False
    pub.publish_final("精修后不应泄漏", no_change=False)

    fake_mgr.add_message_and_send.assert_not_called()
    fake_mgr.update_message_and_send.assert_not_called()


# ---------------------------------------------------------------------------
# Defect 7: Listen pause/stop must not wipe Speak OSC history
# ---------------------------------------------------------------------------

def test_7_clear_others_history_preserves_speak_messages():
    mgr = OSCManager()
    mgr.clear_history()
    orig_send = mgr._send_message_immediately
    mgr._send_message_immediately = lambda text, ongoing: None
    try:
        mgr.add_message_and_send("listen line", ongoing=False, speaker="1")
        mgr.add_speak_lines_and_send(["speak line"], ongoing=False, combined_with_others=True)
        assert len(mgr._message_history) == 2

        assert hasattr(mgr, "clear_others_history")
        mgr.clear_others_history()
        assert len(mgr._message_history) == 1
        assert mgr._message_history[0].prefix is not None
        assert "speak line" in mgr._message_history[0].text

        # Zero-arg clear_history() still clears all
        mgr.clear_history()
        assert len(mgr._message_history) == 0
    finally:
        mgr._send_message_immediately = orig_send
        mgr.clear_history()


# ---------------------------------------------------------------------------
# Defect 8: SpeakSession records finals to TranscriptRecorder
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_8_speak_session_writes_final_to_transcript_recorder():
    recorder = TranscriptRecorder()
    recorder.set_pack_enabled(True)
    recorder.begin_run()

    fake_osc = MagicMock()
    fake_osc.add_speak_lines_and_send.return_value = "Hello"

    speak = SpeakSession(
        AsyncMock(),
        osc_mgr=fake_osc,
        translator_factory=lambda _backend: _StubTranslator(),
        transcript_recorder=recorder,
    )
    speak.loop = asyncio.get_running_loop()
    speak._running = True
    speak.config.enabled = True
    speak.config.target_language = "en"
    speak._translator = _StubTranslator()

    await speak._process_utterance("大家好", True, {"language": "zh"}, speak._session_generation)

    entries = recorder.get_entries()
    assert len(entries) == 1
    assert entries[0].sentence_id.startswith("spk-")
    assert "大家好" in entries[0].original
    assert "[tr:en] 大家好" in entries[0].translation


# ---------------------------------------------------------------------------
# Defect 9: Switch matrix consistency
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_9a_listen_enabled_false_rejected_when_vrchat_pack_off():
    session = _DummySession()
    ws = _make_webserver(
        session=session,
        stored_settings={"featurePacks.v1": json.dumps({"version": 1, "confirmed": True, "enabled": {"vrchat": False}})},
    )
    req = MagicMock()
    req.remote = "127.0.0.1"
    req.path = "/listen/enabled"
    req.json = AsyncMock(return_value={"enabled": False})

    resp = await ws.listen_enabled_post_handler(req)
    assert resp.status == 409
    assert session.is_paused is False


@pytest.mark.asyncio
async def test_9b_vrchat_on_resets_listen_mix_source_to_system():
    session = _DummySession()
    session.set_audio_source("mix")
    ws = _make_webserver(
        session=session,
        stored_settings={"featurePacks.v1": json.dumps({"version": 1, "confirmed": True, "enabled": {"vrchat": False}})},
    )
    req = MagicMock()
    req.remote = "127.0.0.1"
    req.path = "/feature-packs"
    req.json = AsyncMock(return_value={"packs": {"vrchat": True}})

    with patch("realtime_subtitle.web.web_server.local_store.load", return_value={}), \
         patch("realtime_subtitle.web.web_server.local_store.merge"):
        resp = await ws.feature_packs_post_handler(req)

    assert resp.status == 200
    assert session.get_audio_source() == "system"


@pytest.mark.asyncio
async def test_9b2_vrchat_startup_and_toggle_persists_system_audio_over_legacy_mix(monkeypatch):
    """Upgrading or launching with VRChat pack enabled must coerce saved mix/mic
    audioCapturePreferences back to desktop-only system audio and persist it,
    and POST /audio-source must not re-enable mic while VRChat pack is on."""
    import realtime_subtitle.audio.audio_preferences as audio_preferences

    legacy_prefs = {
        "desktop_enabled": True,
        "microphone_enabled": True,
        "desktop_mode": "output",
        "output_device_id": "out-1",
        "microphone_device_id": "mic-1",
        "follow_vrchat_mic_mute": False,
        "window": None,
        "remember": True,
    }
    store = {
        "featurePacks.v1": json.dumps({"version": 1, "confirmed": True, "enabled": {"vrchat": True}}),
        audio_preferences.STORE_KEY: json.dumps(legacy_prefs),
    }

    def fake_load():
        return dict(store)

    def fake_merge(updates=None, removals=None):
        if isinstance(updates, dict):
            for k, v in updates.items():
                store[str(k)] = "" if v is None else str(v)
        for k in (removals or []):
            store.pop(str(k), None)
        return dict(store)

    monkeypatch.setattr("realtime_subtitle.core.local_store.load", fake_load)
    monkeypatch.setattr("realtime_subtitle.core.local_store.merge", fake_merge)

    # 1. Startup with VRChat pack ON and legacy mix prefs immediately coerces to system and persists.
    session = RealtimeSessionBase(logger=MagicMock(), broadcast_callback=AsyncMock())
    assert session.get_audio_source() == "mix"
    ws = WebServer(session=session, logger=MagicMock())
    ws.broadcast_to_clients = AsyncMock()
    assert session.get_audio_source() == "system"
    settings = session.get_audio_capture_settings()
    assert settings["desktop_enabled"] is True
    assert settings["microphone_enabled"] is False
    assert settings["output_device_id"] == "out-1"
    persisted = json.loads(store[audio_preferences.STORE_KEY])
    assert persisted["desktop_enabled"] is True
    assert persisted["microphone_enabled"] is False

    # 2. POST /audio-source cannot re-enable mic/mix while VRChat pack is ON.
    req = MagicMock()
    req.remote = "127.0.0.1"
    req.path = "/audio-source"
    req.json = AsyncMock(return_value={"settings": dict(legacy_prefs)})
    resp = await ws.set_audio_source_handler(req)
    assert resp.status == 200
    assert session.get_audio_source() == "system"
    assert json.loads(store[audio_preferences.STORE_KEY])["microphone_enabled"] is False

    # 3. Turn VRChat pack OFF -> allow mix -> turn VRChat pack ON -> resets & persists system.
    req_off = MagicMock()
    req_off.remote = "127.0.0.1"
    req_off.path = "/feature-packs"
    req_off.json = AsyncMock(return_value={"packs": {"vrchat": False}})
    assert (await ws.feature_packs_post_handler(req_off)).status == 200

    req_mix = MagicMock()
    req_mix.remote = "127.0.0.1"
    req_mix.path = "/audio-source"
    req_mix.json = AsyncMock(return_value={"settings": dict(legacy_prefs)})
    assert (await ws.set_audio_source_handler(req_mix)).status == 200
    assert session.get_audio_source() == "mix"
    assert json.loads(store[audio_preferences.STORE_KEY])["microphone_enabled"] is True

    ws.broadcast_to_clients.reset_mock()
    req_on = MagicMock()
    req_on.remote = "127.0.0.1"
    req_on.path = "/feature-packs"
    req_on.json = AsyncMock(return_value={"packs": {"vrchat": True}})
    assert (await ws.feature_packs_post_handler(req_on)).status == 200
    assert session.get_audio_source() == "system"
    assert json.loads(store[audio_preferences.STORE_KEY])["microphone_enabled"] is False
    ws.broadcast_to_clients.assert_any_await({"type": "audio_source_changed"})


def test_9c_provider_manager_syncs_ui_translation_mode_when_rejected():
    # Verify server.py syncs ui_translation_mode when set_translation_mode returns (False, ...)
    import server as server_mod

    pm = server_mod.ProviderManager.__new__(server_mod.ProviderManager)
    pm.ui_translation_mode = "off"

    class _FakeGeminiSession:
        def set_translation_mode(self, mode):
            return False, f"Invalid translation mode: {mode}", False

        def get_translation_mode(self):
            return "hybrid"

    new_session = _FakeGeminiSession()
    # Exercise the exact helper / logic from ProviderManager
    res = new_session.set_translation_mode(pm.ui_translation_mode)
    assert isinstance(res, tuple) and res[0] is False
    assert hasattr(server_mod.ProviderManager, "_apply_ui_translation_mode")
    pm._apply_ui_translation_mode(new_session)
    assert pm.ui_translation_mode == "hybrid"


@pytest.mark.asyncio
async def test_9d_learning_languages_post_persists_to_local_store():
    ws = _make_webserver()
    req = MagicMock()
    req.remote = "127.0.0.1"
    req.path = "/learning-languages"
    req.json = AsyncMock(return_value={"languages": {"ja": True, "zh": False, "ko": True}})

    merged_calls = []
    with patch("realtime_subtitle.web.web_server.local_store.merge", side_effect=lambda **kw: merged_calls.append(kw)):
        resp = await ws.learning_languages_post_handler(req)

    assert resp.status == 200
    assert merged_calls, "Expected local_store.merge to be called by POST /learning-languages"
    saved_raw = merged_calls[-1]["updates"]["learningLanguages.v1"]
    assert json.loads(saved_raw) == {"ja": True, "zh": False, "ko": True}


# ---------------------------------------------------------------------------
# Defect 10: SpeakSession /chatbox/typing guard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_10_speak_session_typing_guarded_when_osc_disallowed():
    typing_calls = []
    fake_osc = MagicMock()
    fake_osc.set_typing_sync.side_effect = lambda val: typing_calls.append(val)

    osc_allowed = {"value": False}
    speak = SpeakSession(
        AsyncMock(),
        osc_mgr=fake_osc,
        translator_factory=lambda _backend: _EmptyTranslator(),
        can_send_osc=lambda: osc_allowed["value"],
    )
    speak.loop = asyncio.get_running_loop()
    speak._running = True
    speak.config.enabled = True
    speak.config.target_language = "en"
    speak._translator = _EmptyTranslator()

    await speak._process_utterance("测试中", False, {"language": "zh"}, speak._session_generation)
    await speak._process_utterance("嗯", True, {"language": "zh"}, speak._session_generation)

    assert typing_calls == [], f"Expected no /chatbox/typing calls when OSC disallowed, got {typing_calls}"


# ---------------------------------------------------------------------------
# Feature: Speak display toggles (show_self_in_main / show_self_in_overlay)
# ---------------------------------------------------------------------------

def test_11a_speak_config_show_self_defaults_and_non_restart_patch():
    from realtime_subtitle.speak.config import SpeakConfig

    cfg = SpeakConfig()
    assert cfg.show_self_in_main is True
    assert cfg.show_self_in_overlay is True
    assert cfg.show_self_in_obs is False
    d = cfg.to_dict()
    assert d["show_self_in_main"] is True
    assert d["show_self_in_overlay"] is True
    assert d["show_self_in_obs"] is False

    needs_restart = cfg.apply_patch({
        "show_self_in_main": False,
        "show_self_in_overlay": False,
        "show_self_in_obs": True,
    })
    assert needs_restart is False
    assert cfg.show_self_in_main is False
    assert cfg.show_self_in_overlay is False
    assert cfg.show_self_in_obs is True


def test_11b_overlay_model_hides_and_restores_speak_segments_only():
    from realtime_subtitle.outputs.overlay_window import SubtitleModel

    model = SubtitleModel()
    model._apply_local_segments({"local_segments": [
        {
            "id": "listen-1",
            "revision": 1,
            "source": "Hello from friend",
            "translation": "来自朋友的问候",
            "source_language": "en",
            "target_language": "zh",
            "is_final": True,
            "requires_translation": True,
        },
        {
            "id": "speak:u1",
            "revision": 1,
            "source": "我自己说的话",
            "translation": "What I said myself",
            "source_language": "zh",
            "target_language": "en",
            "is_final": True,
            "requires_translation": True,
        },
    ]})

    # Default: both listen and speak segments render
    tokens_on = model._local_render_tokens()
    texts_on = [tk.get("text", "") for tk in tokens_on if not tk.get("is_separator")]
    assert "Hello from friend" in texts_on
    assert "我自己说的话" in texts_on

    # Hide self in overlay: speak: segment is suppressed, listen segment remains
    model.show_self_segments = False
    tokens_off = model._local_render_tokens()
    texts_off = [tk.get("text", "") for tk in tokens_off if not tk.get("is_separator")]
    assert "Hello from friend" in texts_off
    assert "我自己说的话" not in texts_off
    assert "What I said myself" not in texts_off

    # Re-enable: speak: segment is immediately restored
    model.show_self_segments = True
    tokens_restored = model._local_render_tokens()
    texts_restored = [tk.get("text", "") for tk in tokens_restored if not tk.get("is_separator")]
    assert "我自己说的话" in texts_restored

