"""Unit tests for the merged Speak client, shared local ASR registry, and new web routes.

Never loads real local ASR/MT models or allocates GPU VRAM.
"""
from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock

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
    assert resolve_effective_targets(
        source_language="ja", target_language="zh", secondary_target_language="ja",
        fallback_language="en", smart_primary=False, smart_secondary=False,
    ) == ("zh", "en")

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
    for messages in captured:
        assert "Provisional translation: こん" in messages[1]["content"]
        assert "Rewrite affected parts" in messages[1]["content"]
        assert "[FILLER_ONLY]" in messages[0]["content"]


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
        assert len(session._recent_utterances) == 1
        assert session._recent_utterances[0]["source"] == "你好。明天见！"
        assert session._recent_utterances[0]["translation"] == "[ja]你好。[ja]明天见！"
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
    mgr.send_text_sync = lambda text, ongoing, **kwargs: sent_texts.append((text, ongoing))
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
        await session._process_utterance("你好，世", False, {"language": "zh"}, session._session_generation)
        assert sent_texts[-1] == ("[ja]你好，\n[en]你好，\n你好，", True)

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
        assert len(speak_updates) == 4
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
    mgr.send_text_sync = lambda text, ongoing, **kwargs: sent_texts.append((text, ongoing))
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
    ws_srv.get_api_key = MagicMock(return_value="test-key")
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

        for auto in (True, False):
            response = await client.post("/restart", json={"auto": auto, "translation_mode": "one_way"})
            assert response.status == 200
        ws_srv.speak_session.config.enabled = True
        ws_srv.speak_session.set_paused = AsyncMock()
        assert (await client.post("/resume")).status == 200
        ws_srv.speak_session.set_paused.assert_awaited_once_with(False)
        dummy_session.start.assert_not_called()
        dummy_session.resume.assert_not_called()
        dummy_session.pause.assert_called_once()
        ws_srv.speak_session.config.enabled = False
        dummy_session.is_paused = True
        dummy_session.resume.return_value = False
        assert (await client.post("/listen/enabled", json={"enabled": True})).status == 500
        assert not ws_srv.listen_enabled
        dummy_session.resume.return_value = True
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

        ws_srv.speak_session.config.enabled = True
        async def _fake_apply_config(patch):
            if "enabled" in patch:
                ws_srv.speak_session.config.enabled = bool(patch["enabled"])
            return {}
        ws_srv.speak_session.apply_config = AsyncMock(side_effect=_fake_apply_config)
        disabled = await client.post("/feature-packs", json={"packs": {"vrchat": False}})
        assert disabled.status == 200
        assert not ws_srv.speak_session.config.enabled
        for path in ("/speak/toggle", "/speak/config"):
            stale = await client.post(path, json={"enabled": True})
            assert stale.status == 409
            assert (await stale.json())["code"] == "vrchat_pack_disabled"
        await client.post("/feature-packs", json={"packs": {"vrchat": True}})
        assert ws_srv.speak_session.config.enabled

        ws_srv.offline_mode = True
        for provider in ("gemini", "qwen", "remote"):
            cloud = await client.post("/speak/config", json={"asr_provider": provider})
            assert cloud.status == 409
        ws_srv.speak_session.config.asr_provider = "qwen"
        ws_srv.speak_session.apply_config = AsyncMock(return_value={})
        for path in ("/speak/toggle", "/speak/config"):
            response = await client.post(path, json={"enabled": True})
            assert response.status == 200
            ws_srv.speak_session.apply_config.assert_awaited_with({"enabled": True, "asr_provider": "local"})


@pytest.mark.asyncio
async def test_speak_stream_only_translates_stable_prefix_and_final():
    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock())
    session._running = True
    session._translator = _FakeTranslator()
    for text in ("价格", "价格3.5", "价格3.5元，", "价格3.5元，我", "价格3.5元，我要"):
        await session._process_asr_result(text, False, {"language": "zh"}, 0)
    assert session._translator.calls == [("价格3.5元，", "en", True)]
    await session._process_asr_result("价格3.5元，我要两份。", True, {"language": "zh"}, 0)
    assert session._translator.calls[-1] == ("价格3.5元，我要两份。", "en", False)
    assert session._osc_manager.add_speak_lines_and_send.call_count == 2


@pytest.mark.asyncio
async def test_speak_late_partial_cannot_overwrite_final_or_send_osc():
    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock())
    session._running = True
    session._translator = _FakeTranslator()
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(text, *, is_partial, **kwargs):
        if is_partial:
            started.set()
            await release.wait()
        return SpeakTranslationResult(text, is_partial, "fake")

    session._translator.translate = delayed
    task = asyncio.create_task(session._process_asr_result("以前，我", False, {"language": "zh"}, 0))
    await asyncio.wait_for(started.wait(), 1)
    await session._process_asr_result("以后再说。", True, {"language": "zh"}, 0)
    release.set()
    await task
    session._osc_manager.add_speak_lines_and_send.assert_called_once()
    assert not session._drafts
    assert session._recent_utterances[-1]["translation"] == "以后再说。"


@pytest.mark.asyncio
async def test_speak_filler_does_not_fall_back_to_raw_chatbox():
    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock())
    session._running = True
    session._translator = DeepSeekStreamingTranslator()
    session._translator._call_chat = AsyncMock(return_value="[FILLER_ONLY]")
    await session._process_asr_result("那个……", True, {"language": "zh"}, 0)
    session._osc_manager.add_speak_lines_and_send.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("hosted", [False, True])
async def test_gemini_mic_has_own_stream_turn_and_relay(monkeypatch, hosted):
    import json
    import queue
    from types import SimpleNamespace
    from realtime_subtitle.core import config
    from realtime_subtitle.sessions import gemini_client, gemini_session
    from realtime_subtitle.speak import speak_session

    frames = queue.Queue()
    listen, mic = MagicMock(), MagicMock()
    def receive(timeout):
        try:
            return json.dumps(frames.get(timeout=timeout))
        except queue.Empty:
            raise TimeoutError

    def send(data):
        if isinstance(data, str):
            req = json.loads(data)
            assert req["type"] == "llm.request"
            frames.put({"type": "llm.response", "id": req["id"], "content": "おはよう"})

    mic.recv.side_effect = receive
    mic.send.side_effect = send
    mic.relay_session_id = "mic-session"
    connect = MagicMock(side_effect=[listen, mic])
    monkeypatch.setattr(gemini_client, "connect_live", connect)
    monkeypatch.setattr(config, "RELAY_MODE", hosted)
    monkeypatch.setattr(speak_session, "AudioStreamer", MagicMock())
    other = gemini_session.GeminiSession._open_stream_state(
        SimpleNamespace(sample_rate=16000, relay_run_id="listen-run", _stream_purpose=lambda: "listen"),
        "listen", 1, "pcm_s16le", "one_way", "ko",
    )
    key = MagicMock(return_value="mic-key")
    done, preview = asyncio.Event(), asyncio.Event()

    async def broadcast(frame):
        if frame["type"] == "speak_update" and frame["translation"] and not frame["is_final"]:
            preview.set()
        if frame["type"] == "speak_update" and frame["is_final"]:
            done.set()

    osc = MagicMock()
    session = SpeakSession(broadcast, osc_mgr=osc, gemini_key_resolver=key)
    try:
        await session.apply_config({"enabled": True, "asr_provider": "gemini", "target_language": "zh",
                                    "secondary_target_language": "ja" if hosted else ""})
        assert session._running, session._error_message
        assert connect.call_count == 2
        assert connect.call_args.kwargs["run_id"] != "listen-run"
        assert connect.call_args.kwargs["hosted"] is hosted
        assert connect.call_args.args == ("hosted" if hosted else "mic-key", "one_way", "zh")
        assert key.called is (not hosted)
        session._asr_client.send(b"audio")
        mic.send.assert_called_with(b"audio")
        other.ws.send.assert_not_called()
        frames.put({"serverContent": {"inputTranscription": {"languageCode": "en-US", "text": "Good"}}})
        frames.put({"serverContent": {"outputTranscription": {"text": "早"}}})
        await asyncio.wait_for(preview.wait(), 1)
        frames.put({"serverContent": {"inputTranscription": {"text": " morning"}}})
        frames.put({"serverContent": {"outputTranscription": {"text": "安"}, "turnComplete": True}})
        await asyncio.wait_for(done.wait(), 2)
        row = session._recent_utterances[-1]
        assert row["source"] == "Good morning"
        assert row["translation"] == "早安"
        assert row["secondary_translation"] == ("おはよう" if hosted else "")
        assert osc.add_speak_lines_and_send.call_count == 2
    finally:
        await session.stop()
    mic.close.assert_called_once()
    other.ws.close.assert_not_called()


def test_qwen_gate_sends_enough_quiet_audio_even_when_capture_stalls(monkeypatch):
    from types import SimpleNamespace
    from realtime_subtitle.speak import speak_session

    now = 1.0
    monkeypatch.setattr(speak_session, "time", SimpleNamespace(monotonic=lambda: now))

    class _StubVad:
        def __init__(self):
            self.resets = 0

        def probability(self, frame, sample_rate):
            assert sample_rate == 16000
            return 0.9 if float(abs(frame).mean()) > 0.1 else 0.05

        def reset_states(self):
            self.resets += 1

    sent = []
    vad = _StubVad()
    gate = speak_session._MicMeterAndGateSink(
        sent.append,
        on_level=lambda level: None,
        vad_gate_enabled=True,
        final_silence_s=0.8,
        vad_detector=vad,
    )
    voice = b"\x00\x40" * 1024
    quiet = bytes(len(voice))
    gate.send(voice)
    now += 2  # a delayed device callback does not advance the server's audio clock
    for _ in range(50):
        gate.send(quiet)
    assert sent == [voice] + [quiet] * 25  # 1.6 s, then the gate closes
    gate.send(voice)
    assert sent[-1] == voice
    gate.set_muted(True)
    assert vad.resets == 1
    count = len(sent)
    gate.send(quiet)
    assert len(sent) == count


def test_gemini_mic_language_only_heartbeats_do_not_hold_turn_open(monkeypatch):
    from types import SimpleNamespace
    from realtime_subtitle.speak import gemini_asr_client

    now = 0.0
    monkeypatch.setattr(gemini_asr_client, "time", SimpleNamespace(monotonic=lambda: now))
    rows = []
    mic = gemini_asr_client.GeminiMicClient(
        target="zh", key_resolver=None, on_result=lambda *row: rows.append(row),
        on_error=MagicMock(), on_state=MagicMock(),
    )
    mic.resume()
    mic._receive({"serverContent": {"inputTranscription": {"text": "Good morning."}}})
    now = 2.0
    mic._flush_if_due()
    assert not rows[-1][1]  # still waiting for the translation
    mic._receive({"serverContent": {"outputTranscription": {"text": "早安。"}}})
    now = 3.0
    mic._receive({"serverContent": {"inputTranscription": {"languageCode": "en"}}})
    mic._flush_if_due()
    assert not rows[-1][1]
    now = 3.6
    mic._flush_if_due()
    mic._receive({"serverContent": {"turnComplete": True}})
    assert len(rows) == 3
    assert rows[-1][0:2] == ("Good morning.", True)
    assert rows[-1][2]["native_translation"] == "早安。"
    mic._receive({"serverContent": {"inputTranscription": {"text": "Bye"}}})
    assert rows[-1][0] == "Bye" and not rows[-1][2]["native_translation"]
    now = 8.0
    mic.pause()
    mic.resume()
    mic._flush_if_due()
    assert not rows[-1][1]  # never flush the old stream after mute


def test_remote_mic_reopens_after_mute_and_drops_flushed_rows(monkeypatch):
    from realtime_subtitle.local_inference import remote_client
    from realtime_subtitle.speak.remote_asr_client import RemoteMicClient

    factory, final = MagicMock(), MagicMock()
    monkeypatch.setattr(remote_client, "RemoteSubtitleStreamClient", factory)
    opened, stopped = threading.Event(), threading.Event()
    factory.side_effect = lambda *a, **kw: MagicMock(stop=stopped.set)
    mic = RemoteMicClient("ws://127.0.0.1:18775", init_config={}, timeout=1,
                          on_open=opened.set, on_frame=MagicMock(), on_final=final, on_error=MagicMock())
    mic.start()
    try:
        old = factory.call_args.kwargs["on_final"]
        opened.clear()
        mic.pause()
        assert stopped.wait(1)
        mic.resume()
        assert opened.wait(1)
        assert factory.call_count == 2
        old({"source": "stale"})
        factory.call_args.kwargs["on_final"]({"source": "current"})
        final.assert_called_once_with({"source": "current"})
    finally:
        mic.stop()


@pytest.mark.asyncio
async def test_speak_revising_back_to_a_draft_invalidates_replacement():
    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock())
    session._running = True
    session._translator = _FakeTranslator()

    async def partial(text):
        await session._process_asr_result(text, False, {"language": "zh"}, 0)

    await partial("去东京，明")
    await asyncio.gather(partial("去京都，明天"), partial("去东京，明天"))
    assert session._translator.calls == [("去东京，", "en", True)]
    assert session._osc_manager.add_speak_lines_and_send.call_count == 1
    latest = [call.args[0] for call in session._broadcast_callback.await_args_list
              if call.args[0]["type"] == "speak_update"][-1]
    assert latest["translation"] == "[en]去东京，"
    assert latest["source"] == "去东京，明天"


@pytest.mark.asyncio
async def test_remote_mic_uses_bundled_translation_without_local_model(monkeypatch):
    from realtime_subtitle.local_inference import remote_client
    from realtime_subtitle.speak import speak_session

    factory = MagicMock()
    monkeypatch.setattr(remote_client, "RemoteSubtitleStreamClient", factory)
    monkeypatch.setattr(speak_session, "AudioStreamer", MagicMock())
    local = MagicMock(side_effect=AssertionError("remote must not load local MT"))
    monkeypatch.setattr(speak_session, "LocalSpeakTranslator", local)
    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock())
    try:
        await session.apply_config({"enabled": True, "asr_provider": "remote",
                                    "local_translation_mode": "fast",
                                    "target_language": "ja", "fallback_language": "en"})
        assert session._running, session._error_message
        options = factory.call_args.kwargs
        assert options["init_config"]["machine_translation"]
        assert options["init_config"]["translation"] == "two_way"
        session._translator.translate = AsyncMock()
        options["on_final"]({"source": "おはよう", "source_language": "ja",
                             "target_language": "en", "translation": "Good morning"})
        for _ in range(20):
            if session._recent_utterances:
                break
            await asyncio.sleep(0)
        assert session._recent_utterances[-1]["translation"] == "Good morning"
        local.assert_not_called()
        session._translator.translate.assert_not_awaited()
    finally:
        await session.stop()


def test_deepseek_system_prompt_ja_short_fragment_copula_rule():
    ja_prompt = DeepSeekStreamingTranslator._build_system_prompt("ja", "medium")
    assert "do not expand it into a full sentence" in ja_prompt
    assert "do not add です/だ to standalone 1-2 word fragments or noun phrases" in ja_prompt
    assert "apply the formality guide as usual" in ja_prompt

    en_prompt = DeepSeekStreamingTranslator._build_system_prompt("en", "medium")
    assert "do not expand it into a full sentence" in en_prompt
    assert "do not add です/だ" not in en_prompt


@pytest.mark.asyncio
async def test_manual_restart_clears_speak_recent_utterances(monkeypatch):
    from realtime_subtitle.web import web_server as web_server_mod

    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda updates=None, removals=None: {})

    dummy_session = MagicMock()
    dummy_session.is_paused = False
    dummy_session.get_translation_target_lang.return_value = "zh"
    dummy_session.get_target_langs.return_value = ("en", "ja")
    dummy_session.start.return_value = True

    ws_srv = WebServer(dummy_session, MagicMock())
    ws_srv.get_api_key = MagicMock(return_value="test-key")
    broadcasts = []

    async def fake_broadcast(msg):
        broadcasts.append(msg)

    ws_srv.broadcast_to_clients = fake_broadcast
    app = ws_srv.create_app()

    sample_frame = {
        "type": "speak_update",
        "utterance_id": "spk-1",
        "source": "测试",
        "translation": "test",
        "is_final": True,
    }

    async with TestClient(TestServer(app)) as client:
        # Auto restart preserves Speak recent utterances
        ws_srv.speak_session._recent_utterances.append(sample_frame)
        res_auto = await client.post("/restart", json={"auto": True})
        assert res_auto.status == 200
        assert len(ws_srv.speak_session._recent_utterances) == 1

        # Manual restart with Listen enabled clears Speak recent utterances and broadcasts clear
        broadcasts.clear()
        res_manual = await client.post("/restart", json={"auto": False})
        assert res_manual.status == 200
        assert len(ws_srv.speak_session._recent_utterances) == 0
        assert any(m.get("type") == "clear" and not m.get("preserve_existing") for m in broadcasts)

        # Manual restart when Listen is disabled (Speak-only) still clears Speak recent utterances and broadcasts clear
        ws_srv.listen_enabled = False
        ws_srv.speak_session._recent_utterances.append(sample_frame)
        broadcasts.clear()
        res_speak_only = await client.post("/restart", json={"auto": False})
        assert res_speak_only.status == 200
        assert len(ws_srv.speak_session._recent_utterances) == 0
        assert any(m.get("type") == "clear" and not m.get("preserve_existing") for m in broadcasts)


def test_overlay_model_speak_does_not_split_unfinished_listen_sentence():
    from realtime_subtitle.outputs.overlay_window import SubtitleModel

    model = SubtitleModel()
    model.apply_update({
        "final_tokens": [{"text": "三角形の辺の長さがね、", "is_final": True, "speaker": "1", "language": "ja"}],
        "non_final_tokens": [{"text": "三角形は", "is_final": False, "speaker": "1", "language": "ja"}],
    })
    model.apply_update({
        "local_segments": [{
            "id": "speak:spk-1",
            "order": 1,
            "revision": 1,
            "source": "好像是这样的。",
            "source_language": "zh",
            "translation": "そうみたいですね。",
            "target_language": "ja",
            "is_final": True,
        }],
    })
    model.apply_update({
        "final_tokens": [
            {"text": "三角形はできないんだけど。", "is_final": True, "speaker": "1", "language": "ja"},
            {"is_separator": True, "is_final": True},
        ],
        "non_final_tokens": [],
    })
    model.apply_update({
        "final_tokens": [{"text": "じゃ四角形の場合は", "is_final": True, "speaker": "1", "language": "ja"}],
        "non_final_tokens": [],
    })

    blocks = model.build_blocks()
    sources = [
        "".join(
            "".join(tok.get("text", "") for tok in s.get("original", []))
            for s in b.get("sentences", [])
        )
        for b in blocks
    ]
    assert sources == [
        "三角形の辺の長さがね、三角形はできないんだけど。",
        "好像是这样的。",
        "じゃ四角形の場合は",
    ]


@pytest.mark.asyncio
async def test_speak_local_mode_follows_local_translation_mode(monkeypatch):
    from realtime_subtitle.core import config as core_config
    from realtime_subtitle.speak import speak_session

    monkeypatch.setattr(core_config, "RELAY_MODE", False)
    local_mt_calls = []

    class FakeMT:
        def __init__(self):
            local_mt_calls.append(self)

        async def translate(self, text, **kwargs):
            return SpeakTranslationResult(f"mt:{text}", kwargs.get("is_partial", False), "local_mt")

        def reset_sentence(self):
            pass

        async def close(self):
            pass

    class FakeLLM:
        def __init__(self, hosted_transport=None, terminology_enabled=True):
            self.hosted_transport = hosted_transport
            self.fail = False

        async def translate(self, text, **kwargs):
            if self.fail:
                return SpeakTranslationResult("", kwargs.get("is_partial", False), "cloud_llm", error="boom")
            return SpeakTranslationResult(f"llm:{text}", kwargs.get("is_partial", False), "cloud_llm")

        def reset_sentence(self):
            pass

        async def close(self):
            pass

    monkeypatch.setattr(speak_session, "LocalSpeakTranslator", FakeMT)
    monkeypatch.setattr(speak_session, "DeepSeekStreamingTranslator", FakeLLM)

    session = SpeakSession(AsyncMock(), osc_mgr=MagicMock())
    session.config.asr_provider = "local"
    session.config.mode = "translate"
    session._running = True
    session.loop = asyncio.get_running_loop()

    # 1. off: neither MT nor LLM created
    monkeypatch.setattr(core_config, "is_llm_refine_available", lambda: True)
    session.config.local_translation_mode = "off"
    await session._ensure_translators_locked()
    assert session._translator is None
    assert session._local_llm_translator is None
    assert len(local_mt_calls) == 0

    # 2. fast: MT only even when LLM is available
    session.config.local_translation_mode = "fast"
    await session._ensure_translators_locked()
    assert isinstance(session._translator, FakeMT)
    assert session._local_llm_translator is None

    # 3. accurate + LLM available: LLM only, no MT created
    local_mt_calls.clear()
    session.config.local_translation_mode = "accurate"
    await session._ensure_translators_locked()
    assert isinstance(session._translator, FakeLLM)
    assert session._local_llm_translator is None
    assert len(local_mt_calls) == 0

    # 4. accurate + LLM unavailable: falls back to fast (MT only)
    monkeypatch.setattr(core_config, "is_llm_refine_available", lambda: False)
    await session._ensure_translators_locked()
    assert isinstance(session._translator, FakeMT)
    assert session._local_llm_translator is None

    # 5. hybrid + LLM unavailable: MT only (behaves like fast)
    session.config.local_translation_mode = "hybrid"
    await session._ensure_translators_locked()
    assert isinstance(session._translator, FakeMT)
    assert session._local_llm_translator is None

    # 6. hybrid + LLM available: emits MT draft first, then refined LLM final
    monkeypatch.setattr(core_config, "is_llm_refine_available", lambda: True)
    await session._ensure_translators_locked()
    assert isinstance(session._translator, FakeMT)
    assert isinstance(session._local_llm_translator, FakeLLM)

    events = []

    async def capture(payload):
        events.append(payload)

    session._broadcast_callback = capture
    session.config.target_language = "en"
    session.config.source_language = "zh"
    await session._process_utterance("你好", True, {"language": "zh"}, session._session_generation)
    speak_updates = [e for e in events if e.get("type") == "speak_update"]
    assert len(speak_updates) >= 2
    assert speak_updates[0]["translation"] == "mt:你好"
    assert speak_updates[0]["is_final"] is False
    assert speak_updates[-1]["translation"] == "llm:你好"
    assert speak_updates[-1]["is_final"] is True

    # 7. hybrid LLM error preserves MT translation
    events.clear()
    session._local_llm_translator.fail = True
    await session._process_utterance("谢谢", True, {"language": "zh"}, session._session_generation)
    speak_updates = [e for e in events if e.get("type") == "speak_update"]
    assert speak_updates[-1]["translation"] == "mt:谢谢"
    assert speak_updates[-1]["is_final"] is True

    await session._close_translators_locked()

def test_mute_discards_pending_speak_but_preserves_listen(monkeypatch):
    mgr = object.__new__(OSCManager)
    mgr.__init__()
    sent = []
    monkeypatch.setattr(mgr, "_send_message_immediately", lambda text, ongoing: sent.append(text))
    monkeypatch.setattr(mgr, "_schedule_pending_send_locked", lambda: None)
    session = SpeakSession(AsyncMock(), osc_mgr=mgr)
    session._running = True
    mgr._last_send_time = time.time()
    mgr.add_speak_lines_and_send(["draft"], can_send=session._can_send_osc, record_history=False)
    assert mgr._pending_message is not None
    session._apply_vrchat_mute(True)
    assert mgr._pending_message is None
    mgr.send_text_sync("listen", False)
    session._apply_vrchat_mute(True)
    mgr._last_send_time = 0
    mgr._flush_pending_message()
    assert sent == ["listen"]
    mgr.add_speak_lines_and_send(["secret"], ongoing=False)
    mgr.add_message_and_send("others", ongoing=False)
    assert "secret" in mgr._pending_message.text
    session._apply_vrchat_mute(True)
    mgr._last_send_time = 0
    mgr._flush_pending_message()
    assert "others" in sent[-1] and "secret" not in sent[-1]


@pytest.mark.asyncio
async def test_speak_local_mt_translates_partials_immediately_without_waiting_for_vad_final():
    """Local/remote MT (Hy-MT) must translate every pause-triggered ASR partial
    immediately—matching Listen—instead of waiting for streaming_segment or
    VAD silence finalization, while cloud LLM keeps clause gating."""
    from realtime_subtitle.speak.translator import DeepSeekStreamingTranslator

    mgr = OSCManager()
    sent_texts = []
    orig_send = mgr.send_text_sync
    orig_typing = mgr.set_typing_sync
    mgr.send_text_sync = lambda text, ongoing, **kwargs: sent_texts.append((text, ongoing))
    mgr.set_typing_sync = lambda _val: None

    class _FakeLocalMT(SpeakTranslator):
        backend_name = "local_mt"

        def __init__(self):
            self.calls = []

        async def translate(self, text, *, target_language, is_partial, **kwargs):
            self.calls.append((text, target_language, is_partial))
            return SpeakTranslationResult(text=f"mt[{target_language}]:{text}", is_partial=is_partial, backend=self.backend_name)

    class _FakeRemoteMT(_FakeLocalMT):
        backend_name = "remote_mt"

    class _FakeCloudLLM(DeepSeekStreamingTranslator):
        def __init__(self):
            self.calls = []

        async def translate(self, text, *, target_language, is_partial, **kwargs):
            self.calls.append((text, target_language, is_partial))
            return SpeakTranslationResult(text=f"llm[{target_language}]:{text}", is_partial=is_partial, backend="deepseek")

    try:
        events = []

        async def capture(payload):
            events.append(payload)

        # 1. Local MT translates an unpunctuated partial immediately (UI + Chatbox preview).
        local_mt = _FakeLocalMT()
        session = SpeakSession(capture, osc_mgr=mgr)
        session.loop = asyncio.get_running_loop()
        session._running = True
        session.config.enabled = True
        session.config.asr_provider = "local"
        session.config.target_language = "ja"
        session.config.show_original_in_chatbox = True
        session.config.send_partial_to_chatbox = True
        session._translator = local_mt
        session._translator_backend = "local"

        await session._process_utterance("今天天气不错", False, {"language": "zh"}, session._session_generation)
        assert local_mt.calls == [("今天天气不错", "ja", True)]
        speak_updates = [e for e in events if e.get("type") == "speak_update"]
        assert speak_updates[-1]["translation"] == "mt[ja]:今天天气不错"
        assert speak_updates[-1]["is_final"] is False
        assert sent_texts[-1] == ("mt[ja]:今天天气不错\n今天天气不错", True)

        # 2. Growing partial translates the full latest text (not truncated at comma).
        events.clear()
        await session._process_utterance("今天天气不错，我们去公园", False, {"language": "zh"}, session._session_generation)
        assert local_mt.calls[-1] == ("今天天气不错，我们去公园", "ja", True)
        speak_updates = [e for e in events if e.get("type") == "speak_update"]
        # Interim source update keeps previous translation (no blank flash).
        assert speak_updates[0]["source"] == "今天天气不错，我们去公园"
        assert speak_updates[0]["translation"] == "mt[ja]:今天天气不错"
        assert speak_updates[-1]["translation"] == "mt[ja]:今天天气不错，我们去公园"

        # 3. Non-prefix ASR revision also keeps previous translation in interim frame.
        events.clear()
        await session._process_utterance("今天天晴了", False, {"language": "zh"}, session._session_generation)
        assert local_mt.calls[-1] == ("今天天晴了", "ja", True)
        speak_updates = [e for e in events if e.get("type") == "speak_update"]
        assert speak_updates[0]["translation"] == "mt[ja]:今天天气不错，我们去公园"
        assert speak_updates[-1]["translation"] == "mt[ja]:今天天晴了"

        # 4. Non-bundled remote MT also translates full partials immediately.
        remote_mt = _FakeRemoteMT()
        session._reset_utterance()
        session.config.asr_provider = "remote"
        session._translator = remote_mt
        session._translator_backend = "remote"
        await session._process_utterance("测试一下。", False, {"language": "zh"}, session._session_generation)
        assert remote_mt.calls == [("测试一下。", "ja", True)]

        # 5. Accurate mode (cloud LLM) still gates partials through streaming_segment.
        cloud_llm = _FakeCloudLLM()
        session._reset_utterance()
        session.config.asr_provider = "local"
        session.config.local_translation_mode = "accurate"
        session._translator = cloud_llm
        session._translator_backend = "local"
        await session._process_utterance("今天天气不错", False, {"language": "zh"}, session._session_generation)
        assert cloud_llm.calls == []
    finally:
        mgr.send_text_sync = orig_send
        mgr.set_typing_sync = orig_typing
        mgr.clear_history()
