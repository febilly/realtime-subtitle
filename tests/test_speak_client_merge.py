"""Unit tests for the merged Speak client, shared local ASR registry, and new web routes.

Never loads real local ASR/MT models or allocates GPU VRAM.
"""
from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from realtime_subtitle.local_inference import shared_asr
from realtime_subtitle.outputs.osc_manager import OSCManager
from realtime_subtitle.speak.config import (
    SpeakConfig,
    parse_hotwords_entries,
    resolve_speak_cloud_llm_config,
)
from realtime_subtitle.speak.qwen_asr_client import (
    QwenAudio3WsClient,
    QwenEndpointInfo,
    build_vocabulary,
)
from realtime_subtitle.speak.speak_session import SpeakSession
from realtime_subtitle.speak.translator import (
    DeepSeekStreamingTranslator,
    SmartLanguageSelector,
    SpeakTranslationResult,
    SpeakTranslator,
    merge_with_draft,
    resolve_effective_targets,
)
from realtime_subtitle.web.web_server import WebServer


# ── 1. Shared Qwen3-ASR Registry ──────────────────────────────────────

class _FakeWorker:
    def __init__(self, owner):
        self.owner = owner
        self.language = None
        self.corpus_text = None
        self.context = ""
        self.unloaded = False

    def set_language(self, lang):
        self.language = lang

    def set_corpus_text(self, text):
        self.corpus_text = text

    def set_context(self, ctx):
        self.context = ctx

    def reset_draft(self):
        pass

    def transcribe(self, audio, *args, **kwargs):
        with self.owner.active_lock:
            self.owner.active_calls += 1
            self.owner.max_concurrent = max(self.owner.max_concurrent, self.owner.active_calls)
        time.sleep(0.03)
        with self.owner.active_lock:
            self.owner.active_calls -= 1
        return {"text": f"{self.language}:{self.corpus_text}", "language": self.language or "en"}

    def probe_transcribe(self, audio):
        return self.transcribe(audio)

    def unload(self):
        self.unloaded = True


class _FakeOwner:
    def __init__(self):
        self.workers_created = 0
        self.unloaded = False
        self.active_calls = 0
        self.max_concurrent = 0
        self.active_lock = threading.Lock()

    def create_shared_context_worker(self):
        self.workers_created += 1
        return _FakeWorker(self)

    def unload(self):
        self.unloaded = True


def test_shared_qwen_asr_loads_once_isolates_state_and_serializes(monkeypatch):
    shared_asr._registry.clear()
    monkeypatch.setattr(shared_asr, "get_qwen3_asr_files", lambda _dir=None: ("dec.gguf", "enc.gguf"))

    created_owners = []

    def owner_factory():
        owner = _FakeOwner()
        created_owners.append(owner)
        return owner

    h_listen = shared_asr.acquire_shared_qwen_asr(
        source_language="ja", corpus_text="ListenTerm", owner_factory=owner_factory
    )
    h_speak = shared_asr.acquire_shared_qwen_asr(
        source_language="zh", corpus_text="SpeakTerm", owner_factory=owner_factory
    )

    assert len(created_owners) == 1
    owner = created_owners[0]
    assert owner.workers_created == 2
    assert h_listen.language == "ja"
    assert h_speak.language == "zh"

    results = {}

    def run_call(key, handle):
        results[key] = handle.transcribe(b"pcm")

    t1 = threading.Thread(target=run_call, args=("listen", h_listen))
    t2 = threading.Thread(target=run_call, args=("speak", h_speak))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert owner.max_concurrent == 1
    assert results["listen"]["text"] == "ja:ListenTerm"
    assert results["speak"]["text"] == "zh:SpeakTerm"

    # Releasing Listen keeps owner weights resident for Speak
    h_listen.unload()
    assert owner.unloaded is False
    assert shared_asr.get_shared_asr_runtime_status()["loaded"] is True

    # Releasing Speak unloads shared weights
    h_speak.unload()
    assert owner.unloaded is True
    assert shared_asr.get_shared_asr_runtime_status()["loaded"] is False


# ── 2. SpeakConfig & Env Resolution ──────────────────────────────────

def test_speak_config_combinations_and_hotwords(monkeypatch):
    cfg = SpeakConfig()
    assert cfg.asr_provider == "qwen"
    assert cfg.effective_translation_backend() == "cloud"

    # Local ASR is pure local (local ASR + local MT, no secondary translation toggle)
    assert cfg.apply_patch({"asr_provider": "local"}) is True
    assert cfg.effective_translation_backend() == "local"

    # ASR-only disables translation
    cfg.apply_patch({"mode": "asr_only"})
    assert cfg.effective_translation_backend() == "none"

    entries = parse_hotwords_entries("# comment\nVRChat:5\nYakutan\nSuperWord:50\n")
    assert entries == [
        {"text": "VRChat", "weight": 5},
        {"text": "Yakutan", "weight": 4},
        {"text": "SuperWord", "weight": 50},
    ]

    # Cloud translation strictly reuses existing LLM_* settings (ignores DEEPSEEK_API_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ignored")
    monkeypatch.setenv("LLM_API_KEY", "sk-llm-key-1, sk-llm-key-2")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("LLM_REQUEST_JSON", '{"thinking": {"type": "disabled"}}')
    resolved = resolve_speak_cloud_llm_config()
    assert resolved["ready"] is True
    assert resolved["api_key"] == "sk-llm-key-1"
    assert resolved["source"] == "LLM_API_KEY"
    assert resolved["model"] == "deepseek-chat"
    assert resolved["extra_json"] == {"thinking": {"type": "disabled"}}


# ── 3. Qwen WS Protocol & Relay Readiness ────────────────────────────

def test_qwen_ws_protocol_frames_and_vocabulary():
    vocab = build_vocabulary([
        {"text": "VRChat", "weight": 50},
        {"text": "Subtitle", "weight": 9},
        "a b c d e f g h",  # >7 words -> skipped
    ])
    assert vocab == {"VRChat": 50, "Subtitle": 5}

    client = QwenAudio3WsClient(
        on_result=lambda *_: None,
        on_error=lambda *_: None,
        endpoint_resolver=lambda run_id: QwenEndpointInfo(
            url="wss://relay.invalid/qwen",
            headers={"Authorization": "Bearer relay-tok"},
            session_id=f"sid-{run_id}",
            hosted=True,
        ),
        source_language="zh",
        max_sentence_silence_ms=900,
        hot_words=[{"text": "VRChat", "weight": 5}],
        context_provider=lambda: ["对方：Hello", "自己：你好"],
    )
    msg = client.build_run_task_message("task-1")
    assert msg["header"]["action"] == "run-task"
    assert msg["header"]["streaming"] == "duplex"
    assert msg["payload"]["model"] == "qwen-audio-3.1-asr-flash-streaming"
    assert msg["payload"]["parameters"]["language_hints"] == ["zh"]
    assert msg["payload"]["parameters"]["vocabulary"] == {"VRChat": 5}
    assert len(msg["payload"]["input"]["context"]) == 2

    fin = client.build_finish_task_message("task-1")
    assert fin["header"]["action"] == "finish-task"


# ── 4. Translator & Smart Language Selection ─────────────────────────

def test_smart_language_fallback_and_draft_merge():
    selector = SmartLanguageSelector(window_size=5, min_samples=2)
    selector.record("ja")
    selector.record("ja")
    selector.record("ko")

    primary, secondary = resolve_effective_targets(
        source_language="zh",
        target_language="en",
        secondary_target_language="",
        fallback_language="en",
        smart_primary=True,
        smart_secondary=True,
        smart_selector=selector,
    )
    assert primary == "ja"
    assert secondary == "ko"

    # Speaking the same language as target switches to fallback
    p2, s2 = resolve_effective_targets(
        source_language="ja",
        target_language="ja",
        secondary_target_language="",
        fallback_language="en",
        smart_primary=False,
        smart_secondary=False,
    )
    assert p2 == "en"
    assert s2 is None

    assert merge_with_draft("Hello world today", "Hello world") == "Hello world today"


@pytest.mark.asyncio
async def test_deepseek_translator_distinguishes_partial_vs_final():
    captured = []

    class _StubDeepSeek(DeepSeekStreamingTranslator):
        async def _call_chat(self, messages):
            captured.append(messages)
            return "こんにちは"

    tr = _StubDeepSeek(api_key="test-key", base_url="https://api.deepseek.com/v1", model="deepseek-chat")
    r_partial = await tr.translate(
        "你好", source_language="zh", target_language="ja", is_partial=True, previous_translation="こん"
    )
    r_final = await tr.translate(
        "你好呀", source_language="zh", target_language="ja", is_partial=False, previous_translation="こん"
    )
    assert r_partial.is_partial is True
    assert r_final.is_partial is False
    assert "Source text has been updated below" in captured[0][1]["content"]
    assert "Now the complete sentence has arrived" in captured[1][1]["content"]


# ── 5. SpeakSession -> OSC (own=True) & WebSocket Broadcasts ─────────

class _FakeTranslator(SpeakTranslator):
    backend_name = "fake"

    def __init__(self):
        self.calls = []

    async def translate(self, text, *, source_language, target_language, is_partial, **kwargs):
        self.calls.append((text, target_language, is_partial))
        return SpeakTranslationResult(text=f"[{target_language}]{text}", is_partial=is_partial, backend="fake")


@pytest.mark.asyncio
async def test_speak_multi_sentence_final_rolls_in_source_order(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    mgr = OSCManager()
    mgr.clear_history()
    sent = Mock()
    monkeypatch.setattr(mgr, "send_text_sync", sent)
    session = SpeakSession(AsyncMock(), osc_mgr=mgr)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session.config.target_language = "ja"
    session._translator = _FakeTranslator()
    try:
        await session._process_asr_result("你好。明天见！", True, {"language": "zh"}, session._session_generation)
        assert [call.args[0] for call in sent.call_args_list] == [
            "[ja]你好。\n你好。",
            "[ja]你好。\n你好。\n[ja]明天见！\n明天见！",
        ]
    finally:
        mgr.clear_history()


@pytest.mark.asyncio
async def test_speak_session_osc_formats_single_vs_combined_and_sync():
    broadcasts = []

    async def broadcast(frame):
        broadcasts.append(frame)

    mgr = OSCManager()
    sent_texts = []
    typing_calls = []
    mgr.clear_history()
    orig_send = mgr.send_text_sync
    orig_typing = mgr.set_typing_sync
    mgr.send_text_sync = lambda text, ongoing: sent_texts.append((text, ongoing))
    mgr.set_typing_sync = lambda val: typing_calls.append(val)

    try:
        fake_tr = _FakeTranslator()
        others_sending = {"value": False}

        session = SpeakSession(
            broadcast,
            osc_mgr=mgr,
            translator_factory=lambda _backend: fake_tr,
            is_others_sending_osc=lambda: others_sending["value"],
        )
        session.loop = asyncio.get_running_loop()
        session._running = True
        session.config.enabled = True
        session.config.target_language = "ja"
        session.config.secondary_target_language = "en"
        session.config.show_original_in_chatbox = True
        session._translator = fake_tr
        session._secondary_translator = fake_tr

        # Each language has its own prefix. A preview is never committed.
        await session._process_utterance("你好", False, {"language": "zh"}, session._session_generation)
        assert sent_texts[-1] == ("[ja]你好\n[en]你好\n你好", True)

        await session._process_utterance("你好世界", True, {"language": "zh"}, session._session_generation)
        assert sent_texts[-1] == ("[ja]你好世界\n[en]你好世界\n你好世界", False)
        # The partial was replaced by the final.
        assert "你好\n" not in sent_texts[-1][0]

        # Case 3 (both Listen and Speak sending): merges with others' history, every Speak line starts with ">>> "
        others_sending["value"] = True
        mgr.add_message_and_send("大家好", ongoing=False, speaker="1", own=False)
        session.config.secondary_target_language = ""
        await session._process_utterance("马上到", True, {"language": "zh"}, session._session_generation)
        combined_text, combined_ongoing = sent_texts[-1]
        assert combined_ongoing is False
        assert combined_text == ">>> [ja]你好世界\n>>> [en]你好世界\n>>> 你好世界\nS1：大家好\n>>> [ja]马上到\n>>> 马上到"

        speak_updates = [b for b in broadcasts if b.get("type") == "speak_update"]
        assert len(speak_updates) == 3
        assert speak_updates[-1]["is_self"] is True
        assert speak_updates[-1]["side"] == "speak"
    finally:
        mgr.send_text_sync = orig_send
        mgr.set_typing_sync = orig_typing
        mgr.clear_history()


@pytest.mark.asyncio
async def test_speak_session_never_sends_bare_source_before_translation():
    mgr = OSCManager()
    sent_texts = []
    typing_calls = []
    orig_send = mgr.send_text_sync
    orig_typing = mgr.set_typing_sync
    mgr.send_text_sync = lambda text, ongoing: sent_texts.append((text, ongoing))
    mgr.set_typing_sync = lambda val: typing_calls.append(val)

    class _EmptyTranslator(SpeakTranslator):
        async def translate(self, text, **kwargs):
            return SpeakTranslationResult(text="", is_partial=kwargs["is_partial"], backend="empty")

    try:
        async def _noop(_):
            pass

        session = SpeakSession(_noop, osc_mgr=mgr)
        session.loop = asyncio.get_running_loop()
        session._running = True
        session.config.enabled = True
        session.config.target_language = "ja"
        session._translator = _EmptyTranslator()

        # Partial with empty translation -> only typing indicator, no bare source sent
        await session._process_utterance("测试中", False, {"language": "zh"}, session._session_generation)
        assert sent_texts == []
        assert True in typing_calls

        # Final with failed/empty translation -> falls back to source so sentence isn't lost
        await session._process_utterance("测试完毕", True, {"language": "zh"}, session._session_generation)
        assert sent_texts == [("测试完毕", False)]
    finally:
        mgr.send_text_sync = orig_send
        mgr.set_typing_sync = orig_typing


@pytest.mark.asyncio
async def test_speak_remote_asr_requests_sentences_and_delivers_final_once(monkeypatch):
    from unittest.mock import Mock
    from realtime_subtitle.local_inference import remote_client
    from realtime_subtitle.speak import speak_session

    client = Mock()
    monkeypatch.setattr(remote_client, "RemoteSubtitleStreamClient", client)
    monkeypatch.setattr(speak_session, "AudioStreamer", Mock())
    session = SpeakSession(Mock(), osc_mgr=OSCManager())
    session._on_local_asr_result = Mock()
    try:
        await session.apply_config({"asr_provider": "remote", "mode": "asr_only", "enabled": True})
        options = client.call_args.kwargs
        assert options["init_config"]["segmentation_mode"] == "sentence"
        assert not options["init_config"]["translation_enabled"]
        row = {"source": "First. Second!", "source_language": "en"}
        options["on_frame"]({"local_segments": [row]})
        options["on_frame"]({"local_segments": [dict(row, is_final=True)]})
        options["on_final"](row)
        assert [c.args for c in session._on_local_asr_result.call_args_list] == [
            ("First. Second!", False, {"language": "en"}),
            ("First. Second!", True, {"language": "en"}),
        ]
    finally:
        await session.stop()


def test_osc_manager_multi_mute_listeners():
    mgr = OSCManager()
    seen = []

    def listener_a(val):
        seen.append(("a", val))

    def listener_b(val):
        seen.append(("b", val))

    mgr.add_mute_listener(listener_a)
    mgr.add_mute_listener(listener_b)
    try:
        mgr._notify_mute_callback(True)
        assert ("a", True) in seen
        assert ("b", True) in seen
    finally:
        mgr.remove_mute_listener(listener_a)
        mgr.remove_mute_listener(listener_b)


# ── 6. WebServer New Routes (/settings, /open-settings, /speak/*) ────

@pytest.mark.asyncio
async def test_web_server_speak_and_settings_routes(monkeypatch):
    from realtime_subtitle.web import web_server as web_server_mod

    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda updates=None, removals=None: {})

    dummy_session = MagicMock()
    dummy_session.is_paused = False
    dummy_session.get_translation_target_lang.return_value = "zh"
    dummy_session.get_llm_refine_mode.return_value = "off"
    dummy_session.get_translation_mode.return_value = "hybrid"
    dummy_session.get_target_langs.return_value = ("en", "ja")
    dummy_session.get_segment_mode.return_value = "punctuation"
    dummy_session.get_audio_source.return_value = "system"
    dummy_session.get_audio_capture_settings.return_value = {
        "desktop_enabled": True, "microphone_enabled": False, "desktop_mode": "output",
        "output_device_id": "", "microphone_device_id": "", "window": None, "remember": False,
    }

    ws_srv = WebServer(dummy_session, MagicMock())
    ws_srv.feature_packs["vrchat"] = True
    opened_sections = []
    ws_srv.set_open_settings_callback(lambda sec: (opened_sections.append(sec) or True))
    app = ws_srv.create_app()

    async with TestClient(TestServer(app)) as client:
        r_cfg = await client.get("/speak/config")
        assert r_cfg.status == 200
        data = await r_cfg.json()
        assert data["status"]["type"] == "speak_status"
        assert data["config"]["asr_provider"] == "qwen"

        r_patch = await client.post("/speak/config", json={"asr_provider": "local", "target_language": "ko"})
        assert r_patch.status == 200
        patched = await r_patch.json()
        assert patched["config"]["asr_provider"] == "local"
        assert patched["config"]["target_language"] == "ko"
        assert patched["config"]["effective_translation_backend"] == "local"

        # Independent persistent listen_enabled switch + 409 on /resume when both switches are off
        r_listen_off = await client.post("/listen/enabled", json={"enabled": False})
        assert r_listen_off.status == 200
        assert (await r_listen_off.json())["enabled"] is False
        r_resume_blocked = await client.post("/resume")
        assert r_resume_blocked.status == 409

        r_listen_on = await client.post("/listen/enabled", json={"enabled": True})
        assert r_listen_on.status == 200
        assert (await r_listen_on.json())["enabled"] is True

        r_lang = await client.post("/speak/target-language", json={"target_language": "en"})
        assert r_lang.status == 200
        assert (await r_lang.json())["config"]["target_language"] == "en"

        r_open = await client.post("/open-settings", json={"section": "speak"})
        assert r_open.status == 200
        assert (await r_open.json())["opened"] is True
        assert opened_sections == ["speak"]

        r_settings = await client.get("/settings")
        assert r_settings.status == 200
        html = await r_settings.text()
        assert "pageSpeak" in html and "settings-page.js" in html

        r_top = await client.get("/window-on-top")
        assert r_top.status == 200
        assert "on_top" in (await r_top.json())

        r_so = await client.get("/speak-overlay")
        assert r_so.status == 200
        assert (await r_so.json())["available"] is False
