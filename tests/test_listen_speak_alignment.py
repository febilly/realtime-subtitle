"""Regression tests for Listen/Speak alignment across Gemini and Local/Remote providers.

All tests use mocks/fakes — never loads real local ASR/MT models or allocates GPU VRAM.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

import realtime_subtitle.core.config as config
from realtime_subtitle.hosted.feature_usage import FeatureUsageReporter
from realtime_subtitle.sessions import gemini_session
from realtime_subtitle.sessions.stream_session_runtime import (
    StreamRuntimeSettings,
    StreamSessionHooks,
    StreamState,
    run_stream_session,
)
from realtime_subtitle.speak.config import SpeakConfig
from realtime_subtitle.speak.gemini_asr_client import GeminiMicClient, _pair_turn_sentences
from realtime_subtitle.speak.remote_asr_client import RemoteMicClient
from realtime_subtitle.speak.speak_session import SpeakSession
from realtime_subtitle.speak.translator import SpeakTranslationResult, SpeakTranslator


class _FakeStream:
    def __init__(self, sid: str, *, frames=None, exc=None):
        self.relay_session_id = sid
        self._frames = list(frames or [])
        self._exc = exc
        self.sent = []
        self.close_reasons = []
        self.closed = threading.Event()

    def send(self, data):
        self.sent.append(data)

    def recv(self, timeout=0.25):
        if self._frames:
            return json.dumps(self._frames.pop(0))
        if self._exc is not None:
            exc, self._exc = self._exc, None
            raise exc
        if self.closed.wait(timeout=timeout):
            raise RuntimeError("closed")
        raise TimeoutError()

    def close(self, reason=""):
        self.close_reasons.append(reason)
        self.closed.set()


class _FakeRouter:
    def __init__(self, *args, **kwargs):
        self.target = None
        self.sleep_flag = False
        self.wake_flag = False
        self.buffering = False
        self.buffered = []
        self.closed = False

    def set_target(self, target):
        self.target = target
        for chunk in self.buffered:
            target.send(chunk)
        self.buffered.clear()
        self.buffering = False
        return True

    def switch_target(self, target, expected_current=None):
        self.target = target
        return True

    def clear_target(self, target):
        if self.target is target:
            self.target = None

    def enter_sleep_buffering(self, target):
        if self.target is target:
            self.target = None
        self.buffering = True
        return True

    def sleep_ready(self):
        return self.sleep_flag

    def wake_ready(self):
        return self.wake_flag

    def sleep_confirmed_silence_seconds(self):
        return 30.0

    def reset_sleep_tracking(self):
        self.sleep_flag = False
        self.wake_flag = False

    def send(self, data):
        if self.buffering or self.target is None:
            self.buffered.append(data)
        else:
            self.target.send(data)

    def close(self):
        self.closed = True


class _StubTranslator(SpeakTranslator):
    def __init__(self, label: str):
        self.label = label
        self.calls = []
        self.closed = False

    async def translate(self, text, *, source_language, target_language, is_partial, previous_translation=None, **kwargs):
        self.calls.append((text, target_language, is_partial, previous_translation))
        base = f"{self.label}:{text}" if not previous_translation else f"{self.label}({previous_translation})"
        return SpeakTranslationResult(text=base, is_partial=is_partial, backend=self.label)

    async def close(self):
        self.closed = True


# ── 1. Gemini sentence splitting & pairing ────────────────────────────

def test_pair_turn_sentences_exact_and_merged_fallback():
    # 1:1 exact match splits into clean sentence rows
    assert _pair_turn_sentences(
        "你好。今天天气真好。",
        "Hello. The weather is great today.",
    ) == [
        ("你好。", "Hello."),
        ("今天天气真好。", "The weather is great today."),
    ]
    # Merged 2-to-1 single translation stays intact (never duplicates translation)
    assert _pair_turn_sentences(
        "你好。明天见。",
        "Hi, see you tomorrow.",
    ) == [
        ("你好。明天见。", "Hi, see you tomorrow."),
    ]
    # Untranslated multi-sentence turn splits cleanly
    assert _pair_turn_sentences("First. Second.", "") == [
        ("First.", ""),
        ("Second.", ""),
    ]


def test_gemini_mic_emits_prefix_sentence_mid_turn():
    emitted = []
    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda text, final, raw: emitted.append((text, final, raw["native_translation"])),
        on_error=lambda *_a: None,
        on_state=lambda *_a: None,
        rollover_seconds=0,
    )
    client._language = "zh"
    client._source = "你好。今天"
    client._output = "Hello. Today"
    client._emit(False)
    assert emitted[0] == ("你好。", True, "Hello.")
    assert emitted[1] == ("今天", False, "Today")


# ── 2. Gemini Speak silence sleep & billing events ────────────────────

def test_gemini_mic_silence_sleep_and_wake(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_SLEEP_ON_SILENCE", True)
    monkeypatch.setattr(config, "SLEEP_IDLE_SECONDS", 5.0)
    monkeypatch.setattr(config, "RELAY_MODE", True)

    streams = [_FakeStream("sid-1"), _FakeStream("sid-2")]
    connected = []
    billing = []
    routers = []

    def fake_router_factory(*args, **kwargs):
        r = _FakeRouter(*args, **kwargs)
        routers.append(r)
        return r

    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_a: None,
        on_error=lambda *_a: None,
        on_state=lambda *_a: None,
        on_billing_state=lambda f: billing.append(f),
        audio_router_factory=fake_router_factory,
        sleep_idle_seconds=5.0,
        rollover_seconds=0,
    )
    client._connect = lambda: (connected.append(streams[len(connected)]), streams[len(connected) - 1])[1]
    client.start(paused=False)
    try:
        assert len(routers) == 1
        router = routers[0]
        # Trigger sleep
        router.sleep_flag = True
        deadline = time.monotonic() + 3.0
        while not client.is_sleeping:
            assert time.monotonic() < deadline, "did not enter silence sleep"
            time.sleep(0.02)
        assert "silence_sleep" in streams[0].close_reasons
        assert any(b.get("type") == "session_idle" and b.get("session_id") == "sid-1" for b in billing)

        # Buffer speech while sleeping, then wake
        client.send(b"preroll")
        router.sleep_flag = False
        router.wake_flag = True
        deadline = time.monotonic() + 3.0
        while client.is_sleeping or len(connected) < 2:
            assert time.monotonic() < deadline, "did not wake from silence sleep"
            time.sleep(0.02)
        assert b"preroll" in streams[1].sent
        assert any(b.get("type") == "session_connected" and b.get("session_id") == "sid-2" for b in billing)
    finally:
        client.stop()


# ── 3. Gemini Listen default rollover & silent reconnect ──────────────

def test_gemini_listen_default_rollover_and_silent_reconnect(monkeypatch):
    monkeypatch.setattr(gemini_session, "GEMINI_STREAM_DURATION_SECONDS", None)
    sess = gemini_session.GeminiSession(logger=MagicMock(), broadcast_callback=AsyncMock())
    assert sess._stream_rollover_seconds() == gemini_session.DEFAULT_GEMINI_STREAM_DURATION_SECONDS
    assert sess._max_transient_reconnects() == 2

    monkeypatch.setattr(gemini_session, "GEMINI_STREAM_DURATION_SECONDS", 120.0)
    assert sess._stream_rollover_seconds() == 120.0


def test_stream_runtime_silent_reconnect_on_transient_close(monkeypatch):
    broadcasts = []

    class _Sess:
        PROVIDER_NAME = "Gemini"
        sample_rate = 16000
        chunk_size = 1600
        ws = None
        thread = None
        stop_event = None
        last_sent_count = 0
        last_disconnect_payload = None
        _stream_close_lock = threading.Lock()
        _active_relay_session_id = None
        _active_relay_billing_factor = 1.0
        _relay_session_active = False

        async def broadcast_callback(self, payload):
            broadcasts.append(payload)

        def _stream_rollover_seconds(self):
            return None

        def _sleep_idle_seconds(self):
            return None

        def _max_transient_reconnects(self):
            return 2

        def _attach_relay_feature_usage(self, _ws):
            pass

        def _detach_relay_feature_usage(self, _ws=None):
            pass

        def _notify_relay_session(self, *_a, **_kw):
            pass

        def _notify_relay_stream_event(self, *_a, **_kw):
            pass

        def _start_audio_streamer(self, _router):
            pass

        def _stop_audio_streamer(self):
            pass

        def _fetch_api_key_for_next_stream(self, cur):
            return cur

        def _handle_relay_control_frame(self, _data, _loop):
            return False

    ws1 = _FakeStream("s1", exc=ConnectionClosedError(Close(1006, "abnormal"), None))
    ws2 = _FakeStream("s2", frames=[{"ok": True}], exc=ConnectionClosedError(Close(1006, "abnormal"), None))
    opened = []
    closed_reasons = []
    stop_event = threading.Event()
    sess = _Sess()

    def open_stream(api_key, idx, *_a):
        ws = ws1 if idx == 1 else ws2
        opened.append(idx)
        return StreamState(ws=ws, index=idx, api_key=api_key, started_at=time.monotonic(), all_final_tokens=[])

    def close_stream(state, reason="stream_close"):
        closed_reasons.append((state.index, reason))
        state.ws.close(reason)

    def process_response(_res, _tokens, sent, _loop):
        stop_event.set()
        return sent, False, None

    settings = StreamRuntimeSettings(
        provider_name="Gemini",
        key_thread_prefix="g-key",
        finalize_thread_prefix="g-fin-",
        recv_timeout_seconds=0.1,
        audio_buffer_chunks=10,
        silence_hold_seconds=0.5,
        rollover_vad_threshold=0.5,
        sleep_idle_seconds=30.0,
        sleep_pre_roll_seconds=0.45,
        sleep_speech_grace_seconds=0.5,
        sleep_speech_window_seconds=0.75,
        sleep_vad_threshold=0.5,
        sleep_wake_speech_seconds=0.5,
        sleep_wake_speech_window_seconds=0.75,
        sleep_wake_vad_threshold=0.5,
    )
    hooks = StreamSessionHooks(
        open_stream=open_stream,
        close_stream=close_stream,
        process_response=process_response,
        adjust_receive_timeout=lambda t: t,
        on_receive_timeout=lambda: None,
        should_rollover_finished=lambda *_a: False,
        finished_rollover_description=lambda r: str(r),
    )

    loop = asyncio.new_event_loop()
    try:
        run_stream_session(
            sess,
            "key",
            "pcm_s16le",
            "one_way",
            "en",
            loop,
            settings=settings,
            hooks=hooks,
            audio_router_factory=_FakeRouter,
            stop_event=stop_event,
        )
    finally:
        loop.close()

    assert opened == [1, 2]
    assert (1, "reconnect") in closed_reasons
    assert not any(b.get("type") == "session_disconnected" for b in broadcasts)


# ── 4. FeatureUsageReporter Speak fallback ────────────────────────────

def test_feature_usage_reporter_speak_fallback_never_steals_listen(monkeypatch):
    monkeypatch.setattr(config, "RELAY_MODE", True)
    listen_ws = MagicMock()
    speak_ws = MagicMock()
    reporter = FeatureUsageReporter(
        get_enabled_packs=lambda: {"vrchat": True},
        get_active_stream_features=lambda: ["osc"],
    )
    # Speak-only session sends on speak_ws
    reporter.attach_speak_stream(speak_ws)
    assert reporter.report_feature_used("desktop_overlay") is True
    assert any("desktop_overlay" in call.args[0] for call in speak_ws.send.call_args_list)

    # Once Listen attaches, reports go to listen_ws instead of speak_ws
    speak_ws.send.reset_mock()
    reporter.attach_stream(listen_ws)
    assert reporter.report_feature_used("obs") is True
    assert any("obs" in call.args[0] for call in listen_ws.send.call_args_list)
    assert speak_ws.send.call_count == 0


# ── 5. SpeakConfig & Local/Remote hot switching ───────────────────────

def test_speak_config_hot_switch_no_restart_for_local_mode_and_remote_route():
    cfg = SpeakConfig(asr_provider="local", local_translation_mode="hybrid")
    assert cfg.apply_patch({"local_translation_mode": "fast"}) is False
    assert cfg.apply_patch({"local_translation_mode": "accurate"}) is False
    assert cfg.apply_patch({"local_translation_mode": "off"}) is False

    rcfg = SpeakConfig(asr_provider="remote", target_language="en")
    assert rcfg.apply_patch({"target_language": "ja"}) is False
    assert rcfg.apply_patch({"local_translation_mode": "fast"}) is False

    gcfg = SpeakConfig(asr_provider="gemini", gemini_translation_mode="fast")
    assert gcfg.apply_patch({"gemini_translation_mode": "hybrid"}) is False
    assert gcfg.apply_patch({"gemini_translation_mode": "accurate"}) is False


@pytest.mark.asyncio
async def test_speak_local_mt_kept_alive_between_fast_and_hybrid_and_freed_on_accurate(monkeypatch):
    monkeypatch.setattr(config, "RELAY_MODE", False)
    monkeypatch.setattr(config, "is_llm_refine_available", lambda: True)
    created = []

    def factory(_backend):
        tr = _StubTranslator(f"mt{len(created)}")
        created.append(tr)
        return tr

    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock(), translator_factory=factory)
    session.loop = asyncio.get_running_loop()
    session.config.asr_provider = "local"
    session.config.local_translation_mode = "fast"
    session._running = True

    await session._ensure_translators_locked()
    mt_primary = session._translator
    assert mt_primary is not None and not mt_primary.closed
    assert session._local_llm_translator is None

    # Switching fast -> hybrid keeps loaded MT instance alive
    session.config.local_translation_mode = "hybrid"
    await session._ensure_translators_locked()
    assert session._translator is mt_primary
    assert not mt_primary.closed
    assert session._local_llm_translator is not None

    # Switching hybrid -> accurate releases MT immediately
    session.config.local_translation_mode = "accurate"
    await session._ensure_translators_locked()
    assert mt_primary.closed is True
    assert session._local_llm_translator is None


@pytest.mark.asyncio
async def test_speak_gemini_modes_and_hosted_llm_fallback(monkeypatch):
    monkeypatch.setattr(config, "RELAY_MODE", False)
    monkeypatch.setattr(config, "is_llm_refine_available", lambda: True)
    broadcasts = []

    async def broadcast(frame):
        broadcasts.append(frame)

    session = SpeakSession(broadcast, osc_mgr=MagicMock())
    session.loop = asyncio.get_running_loop()
    session._running = True
    session.config.enabled = True
    session.config.asr_provider = "gemini"
    session.config.target_language = "en"
    session.config.gemini_translation_mode = "accurate"
    llm = _StubTranslator("llm")
    session._translator = llm
    session._secondary_translator = llm

    # In accurate mode, native Gemini translation is skipped in favor of LLM
    await session._process_asr_result(
        "你好",
        True,
        {"language": "zh", "native_target": "en", "native_translation": "NativeHi"},
        session._session_generation,
    )
    assert llm.calls
    assert session._recent_utterances[-1]["translation"] == "llm:你好"

    # Hosted LLM disabled degrades Gemini accurate -> fast without restart
    session._on_hosted_llm_disabled("insufficient_balance")
    await asyncio.sleep(0.05)
    assert session.config.gemini_translation_mode == "fast"
    assert any(
        b.get("type") == "translation_mode_fallback" and b.get("side") == "speak" and b.get("mode") == "fast"
        for b in broadcasts
    )


@pytest.mark.asyncio
async def test_speak_local_relay_terminal_broadcasts_error_and_degrades(monkeypatch):
    monkeypatch.setattr(config, "RELAY_MODE", False)
    broadcasts = []

    async def broadcast(frame):
        broadcasts.append(frame)

    session = SpeakSession(broadcast, osc_mgr=MagicMock())
    session.loop = asyncio.get_running_loop()
    session._running = True
    session.config.asr_provider = "local"
    session.config.local_translation_mode = "accurate"

    session._on_local_relay_state(False, "forbidden")
    await asyncio.sleep(0.05)
    assert session.config.local_translation_mode == "off"
    assert any(b.get("type") == "error" and b.get("code") == "relay_error" for b in broadcasts)
    assert any(b.get("type") == "translation_mode_fallback" and b.get("mode") == "off" for b in broadcasts)


# ── 6. RemoteMicClient stop-once disconnect & update_config ───────────

def test_remote_mic_client_update_config_and_stop_once(monkeypatch):
    import realtime_subtitle.local_inference.remote_client as remote_client_mod

    created = []

    class _FakeRemoteStream:
        def __init__(self, url, **kwargs):
            self.kwargs = kwargs
            self.updates = []
            self.stopped = False
            created.append(self)

        def start(self):
            pass

        def send(self, _data):
            pass

        def update_config(self, updates):
            self.updates.append(updates)

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(remote_client_mod, "RemoteSubtitleStreamClient", _FakeRemoteStream)

    errors = []
    disconnected = []
    client = RemoteMicClient(
        "ws://example.invalid",
        init_config={"translation_target_lang": "en"},
        timeout=5.0,
        on_open=lambda: None,
        on_frame=lambda _f: None,
        on_final=lambda _r: None,
        on_error=lambda e: errors.append(e),
        on_disconnect=lambda e: disconnected.append(e),
    )
    client.start(paused=False)
    try:
        client.update_config({"translation_target_lang": "ja"})
        assert created[0].updates == [{"translation_target_lang": "ja"}]
        assert client._config["translation_target_lang"] == "ja"

        # Trigger disconnect: stops once and notifies on_disconnect without retrying
        created[0].kwargs["on_disconnect"](RuntimeError("drop"))
        client._thread.join(timeout=2.0)
        assert not client._thread.is_alive()
        assert len(created) == 1
        assert len(disconnected) == 1
        assert errors == []
    finally:
        client.stop()


# ── 7. Independent Listen/Speak sleep defaults & Qwen auto-sleep ──────

def test_sleep_defaults_listen_30s_speak_120s_and_hot_update():
    assert SpeakConfig().sleep_idle_seconds == 120
    cfg = SpeakConfig()
    assert cfg.apply_patch({"sleep_idle_seconds": 0}) is False
    assert cfg.sleep_idle_seconds == 0
    assert cfg.apply_patch({"sleep_idle_seconds": 45}) is False
    assert cfg.sleep_idle_seconds == 45

    prev_enabled = config.get_sleep_on_silence_enabled()
    prev_idle = config.get_sleep_idle_seconds()
    try:
        config.set_sleep_idle_seconds(60.0)
        assert config.get_sleep_idle_seconds() == 60.0
    finally:
        config.set_sleep_idle_seconds(prev_idle)
        config.set_sleep_on_silence_enabled(prev_enabled)


@pytest.mark.asyncio
async def test_qwen_auto_sleep_closes_idle_hosted_ws_and_emits_session_idle(monkeypatch):
    from realtime_subtitle.speak.qwen_asr_client import QwenAudio3WsClient, QwenEndpointInfo

    billing = []
    sent = []

    class _FakeWs:
        def __init__(self):
            self._frames = [
                json.dumps({"header": {"event": "task-started", "task_id": "t1"}}),
            ]
            self._closed = asyncio.Event()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            self._closed.set()

        async def send(self, data):
            sent.append(data)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._frames:
                return self._frames.pop(0)
            await self._closed.wait()
            raise StopAsyncIteration

    import realtime_subtitle.speak.qwen_asr_client as qwen_mod
    monkeypatch.setattr(qwen_mod.websockets, "connect", lambda *_a, **_kw: _FakeWs())

    client = QwenAudio3WsClient(
        on_result=lambda *_a: None,
        on_error=lambda *_a: None,
        on_billing_state=lambda f: billing.append(f),
        idle_park_seconds=0.0,
        sleep_idle_seconds=5.0,
        use_opus=False,
    )
    # Use a short synthetic threshold directly to keep the test fast.
    client._sleep_idle_seconds = 0.08
    client._send_queue = asyncio.Queue(maxsize=16)

    outcome = await client._run_single_connection(
        QwenEndpointInfo(url="wss://example.invalid", headers={}, session_id="qwen-s1", hosted=True)
    )
    assert outcome == "standby"
    assert any(b.get("type") == "session_idle" and b.get("session_id") == "qwen-s1" for b in billing)


@pytest.mark.asyncio
async def test_listen_gemini_mode_change_does_not_sync_to_speak(monkeypatch):
    from realtime_subtitle.web.web_server import WebServer

    class _Req:
        remote = "127.0.0.1"
        path = "/translation-mode"
        def __init__(self, body):
            self._body = body
        async def json(self):
            return self._body

    sess = MagicMock()
    sess.set_translation_mode.return_value = (True, "accurate", False)
    sess.get_translation_mode.return_value = "accurate"
    with patch("realtime_subtitle.web.web_server.local_store.load", return_value={}):
        ws = WebServer(session=sess, logger=MagicMock())
    ws.speak_session.config.asr_provider = "gemini"
    ws.speak_session.config.gemini_translation_mode = "fast"

    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "gemini")
    resp = await ws.translation_mode_set_handler(_Req({"mode": "accurate"}))
    assert resp.status == 200
    assert ws.speak_session.config.gemini_translation_mode == "fast"


def test_speak_gemini_model_override_independent_from_listen(monkeypatch):
    from realtime_subtitle.sessions import gemini_client

    monkeypatch.setattr(config, "GEMINI_MODEL", "gemini-default-model")
    default_msg = gemini_client.get_setup_message("one_way", "en")
    custom_msg = gemini_client.get_setup_message("one_way", "en", model="gemini-alt-model")
    assert default_msg["setup"]["model"] == "models/gemini-default-model"
    assert custom_msg["setup"]["model"] == "models/gemini-alt-model"

    cfg = SpeakConfig(asr_provider="gemini")
    assert cfg.apply_patch({"gemini_model": "gemini-alt-model"}) is True
    assert cfg.gemini_model == "gemini-alt-model"




def test_relay_connect_url_includes_stream_purpose_and_ignores_invalid():
    with patch.object(config, "SUBTITLE_SERVER_URL", "https://relay.example"):
        assert "stream_purpose=listen" in config._relay_connect_url("soniox", stream_purpose="listen")
        assert "stream_purpose=speak" in config._relay_connect_url("qwen", stream_purpose="speak")
        assert "stream_purpose=general" in config._relay_connect_url("gemini", stream_purpose="general")
        assert "stream_purpose=" not in config._relay_connect_url("soniox", stream_purpose="unknown")
        assert "stream_purpose=" not in config._relay_connect_url("soniox")


def test_session_stream_purpose_tracks_vrchat_pack():
    from realtime_subtitle.sessions.realtime_session_base import RealtimeSessionBase

    sess = object.__new__(RealtimeSessionBase)
    sess._vrchat_pack_enabled = True
    assert sess._stream_purpose() == "listen"
    sess._vrchat_pack_enabled = False
    assert sess._stream_purpose() == "general"


def test_speak_gemini_and_qwen_report_speak_stream_purpose():
    from realtime_subtitle.speak.qwen_asr_client import resolve_hosted_qwen_endpoint

    captured = {}

    def _fake_relay_connect(provider=None, **kwargs):
        captured["provider"] = provider
        captured["kwargs"] = kwargs
        return {"url": "wss://relay.example/ws", "headers": {}, "session_id": "s1"}

    with patch.object(config, "relay_connect_info", side_effect=_fake_relay_connect):
        resolve_hosted_qwen_endpoint(run_id="abc12345", model="qwen3-asr")
    assert captured["provider"] == "qwen"
    assert captured["kwargs"]["stream_purpose"] == "speak"

    with patch.object(config, "RELAY_MODE", True):
        mic = GeminiMicClient(
            target="en",
            key_resolver=lambda: "k",
            on_result=lambda *a, **k: None,
            on_error=lambda *a, **k: None,
            on_state=lambda *a, **k: None,
        )
    with patch("realtime_subtitle.speak.gemini_asr_client.gemini_client.connect_live") as mock_connect:
        mic._connect()
    assert mock_connect.call_args.kwargs["stream_purpose"] == "speak"
