import asyncio
import concurrent.futures
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from module_stubs import monkeypatch_module

def _install_gemini_session_import_mocks(monkeypatch):
    monkeypatch_module(monkeypatch, "realtime_subtitle.sessions.gemini_session", None)
    # The shared base binds osc_manager/config at import: reload it with the stubs.
    monkeypatch_module(monkeypatch, "realtime_subtitle.sessions.realtime_session_base", None)
    # Re-import the shared LLM helper fresh so it binds to this test's mocked
    # config / llm_client rather than a version cached by an earlier test.
    monkeypatch_module(monkeypatch, "realtime_subtitle.llm.llm_refine", None)
    config = ModuleType("realtime_subtitle.core.config")
    config.GEMINI_STREAM_DURATION_SECONDS = None
    config.GEMINI_USES_TEMP_API_KEY = False
    config.GEMINI_TEMP_KEY_URL = None
    config.GEMINI_SLEEP_ON_SILENCE = False
    config.SLEEP_IDLE_SECONDS = 30.0
    config.SLEEP_PRE_ROLL_SECONDS = 1.0
    config.SLEEP_SPEECH_GRACE_SECONDS = 0.5
    config.SLEEP_SPEECH_WINDOW_SECONDS = 0.75
    config.SLEEP_WAKE_SPEECH_SECONDS = 0.5
    config.SLEEP_WAKE_SPEECH_WINDOW_SECONDS = 0.75
    config.SLEEP_VAD_THRESHOLD = 0.2
    config.SLEEP_WAKE_VAD_THRESHOLD = 0.2
    config.ROLLOVER_VAD_THRESHOLD = 0.6
    config.USE_TWITCH_AUDIO_STREAM = False
    config.MICROPHONE_DEVICE_ID = ""
    config.OUTPUT_DEVICE_ID = ""
    config.MUTE_MIC_WHEN_VRCHAT_SELF_MUTED = False
    config.TWITCH_CHANNEL = ""
    config.TWITCH_STREAM_QUALITY = "audio_only"
    config.FFMPEG_PATH = "ffmpeg"
    config.is_llm_refine_available = lambda: False
    config.llm_is_hosted = lambda: False
    config.llm_context_bounds = lambda: (1, 1)
    config.llm_timeout_seconds = lambda: 60.0
    config.llm_max_output_tokens = lambda: 128
    config.RELAY_MODE = False
    config.take_relay_notices = MagicMock(return_value=[])
    config.LLM_REFINE_CONTEXT_MIN_COUNT = 1
    config.LLM_REFINE_CONTEXT_MAX_COUNT = 1
    config.LLM_PROMPT_SUFFIX = ""
    config.LLM_REFINE_MAX_TOKENS = 128
    config.LLM_BASE_URL = ""
    config.LLM_MODEL = ""
    config.LLM_TEMPERATURE = 0.2
    config.LLM_REQUEST_HEADERS = {}
    config.LLM_REQUEST_JSON = {}
    config.get_llm_api_key = lambda: ""
    config.normalize_language_code = lambda value: (value or "").strip().lower().split("-")[0].split("_")[0]
    config.GEMINI_FULLWIDTH_PUNCT_FIX = True
    config.OSC_SEND_TEXT_MODE = "smart"
    config.LLM_REFINE_DEFAULT_MODE = "off"
    config.TARGET_LANG_1 = "en"
    config.TARGET_LANG_2 = "zh"
    config.TRANSLATION_TARGET_LANG = "zh"
    config.describe_target_language = lambda lang: lang
    config.LOCAL_SETTINGS_FILE = "__nonexistent_test_settings__.json"
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", config)

    gemini_client = ModuleType("realtime_subtitle.sessions.gemini_client")
    gemini_client.connect_live = MagicMock()
    gemini_client.get_api_key = MagicMock(return_value="key")
    monkeypatch_module(monkeypatch, "realtime_subtitle.sessions.gemini_client", gemini_client)

    audio_capture = ModuleType("realtime_subtitle.audio.audio_capture")
    audio_capture.AudioStreamer = MagicMock()
    monkeypatch_module(monkeypatch, "realtime_subtitle.audio.audio_capture", audio_capture)

    osc_manager = ModuleType("realtime_subtitle.outputs.osc_manager")
    osc_manager.osc_manager = MagicMock()
    monkeypatch_module(monkeypatch, "realtime_subtitle.outputs.osc_manager", osc_manager)

    timed_notifications = ModuleType("realtime_subtitle.core.timed_notifications")
    timed_notifications.record_usage = MagicMock()
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.timed_notifications", timed_notifications)

    llm_client = ModuleType("realtime_subtitle.llm.llm_client")
    llm_client.LlmConfig = MagicMock()
    llm_client.chat_completion = MagicMock()
    llm_client.extract_answer_tag = lambda text: text
    llm_client.LlmError = RuntimeError
    monkeypatch_module(monkeypatch, "realtime_subtitle.llm.llm_client", llm_client)


def _run_immediately_factory():
    def run_immediately(coro, _loop):
        asyncio.run(coro)
        future = concurrent.futures.Future()
        future.set_result(None)
        return future

    return run_immediately


def test_stream_key_refresh_skips_temp_key_fetch_in_relay_mode(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    get_api_key = sys.modules["realtime_subtitle.sessions.gemini_client"].get_api_key
    get_api_key.side_effect = AssertionError("should not fetch temp key")
    module.config.RELAY_MODE = True
    module.config.GEMINI_USES_TEMP_API_KEY = True
    module.config.GEMINI_TEMP_KEY_URL = None
    session = module.GeminiSession(MagicMock(), MagicMock())

    assert session._fetch_api_key_for_next_stream("relay-placeholder") == "relay-placeholder"
    get_api_key.assert_not_called()


def test_stream_key_refresh_skips_permanent_and_missing_temp_key_sources(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    get_api_key = sys.modules["realtime_subtitle.sessions.gemini_client"].get_api_key
    get_api_key.side_effect = AssertionError("should not fetch temp key")
    session = module.GeminiSession(MagicMock(), MagicMock())

    module.config.GEMINI_USES_TEMP_API_KEY = False
    module.config.GEMINI_TEMP_KEY_URL = "https://keys.example"
    assert session._fetch_api_key_for_next_stream("permanent-key") == "permanent-key"

    module.config.GEMINI_USES_TEMP_API_KEY = True
    module.config.GEMINI_TEMP_KEY_URL = None
    assert session._fetch_api_key_for_next_stream("current-key") == "current-key"
    get_api_key.assert_not_called()


def test_stream_key_refresh_fetches_configured_temporary_key(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    get_api_key = sys.modules["realtime_subtitle.sessions.gemini_client"].get_api_key
    get_api_key.return_value = "next-key"
    module.config.GEMINI_USES_TEMP_API_KEY = True
    module.config.GEMINI_TEMP_KEY_URL = "https://keys.example"
    session = module.GeminiSession(MagicMock(), MagicMock())

    assert session._fetch_api_key_for_next_stream("current-key") == "next-key"
    assert session.api_key == "next-key"
    get_api_key.assert_called_once_with()


def test_gemini_input_transcription_becomes_original_token(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    logger = MagicMock()
    session = module.GeminiSession(logger, broadcast)
    session.translation = "one_way"

    count, should_end, reason = session._process_stream_response(
        {
            "serverContent": {
                "inputTranscription": {"text": "hello ", "languageCode": "en-US"},
            }
        },
        [],
        0,
        object(),
    )
    assert count == 1
    assert should_end is False
    assert reason is None
    token = updates[-1]["final_tokens"][0]
    assert token["text"] == "hello "
    assert token["translation_status"] == "original"
    assert token["language"] == "en"
    assert token["is_final"] is True


def test_gemini_output_transcription_becomes_translation_token(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"

    all_final = []
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "hello", "languageCode": "en"}}},
        all_final,
        0,
        object(),
    )
    count, should_end, _ = session._process_stream_response(
        {"serverContent": {"outputTranscription": {"text": "你好"}}},
        all_final,
        1,
        object(),
    )
    assert count == 2
    assert should_end is False
    token = updates[-1]["final_tokens"][0]
    assert token["text"] == "你好"
    assert token["translation_status"] == "translation"
    assert token["source_language"] == "en"


def test_gemini_turn_complete_emits_internal_end_marker_not_displayed(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    logger = MagicMock()
    session = module.GeminiSession(logger, broadcast)
    session.translation = "one_way"

    count, should_end, reason = session._process_stream_response(
        {
            "serverContent": {
                "inputTranscription": {"text": "hello", "languageCode": "en"},
                "turnComplete": True,
            }
        },
        [],
        0,
        object(),
    )
    assert count == 2  # "hello" + internal "<end>"
    assert should_end is False
    assert reason is None
    assert [t["text"] for t in updates[-1]["final_tokens"] if not t.get("is_separator")] == ["hello"]
    logger.write_to_log.assert_called_once()
    logged_tokens = logger.write_to_log.call_args.args[0]
    assert [t["text"] for t in logged_tokens] == ["hello"]


def test_split_into_sentence_lines(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    session = module.GeminiSession(MagicMock(), lambda *_: None)
    split = session._split_into_sentence_lines

    assert split("看得人是脊背发凉。事发江西") == ["看得人是脊背发凉。", "事发江西"]
    assert split("甲。乙丙！丁") == ["甲。", "乙丙！", "丁"]
    assert split("在睡觉。") == ["在睡觉。"]
    assert split("等等…好") == ["等等…好"]      # ellipsis trails off, no split
    assert split("no punct tail") == ["no punct tail"]
    assert split("版本 3.10 已发布。下一句") == ["版本 3.10 已发布。", "下一句"]
    assert split("Meet at 9 a.m. tomorrow.") == ["Meet at 9 a.m. tomorrow."]
    assert split("He said hello.\" Next") == ["He said hello.\"", "Next"]
    assert split("") == []


def test_gemini_go_away_requests_stream_end(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    async def broadcast(_data):
        return None

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"

    _count, should_end, reason = session._process_stream_response(
        {"goAway": {"timeLeft": "10s"}},
        [],
        0,
        object(),
    )
    assert should_end is True
    assert reason == "server goAway"


@pytest.mark.parametrize("relay_mode", [False, True])
def test_gemini_go_away_switches_to_replacement_stream_in_direct_and_relay_modes(monkeypatch, relay_mode):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.core.config as config
    import realtime_subtitle.sessions.gemini_session as module

    config.RELAY_MODE = relay_mode
    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    async def broadcast(_data):
        return None

    class FakeRouter:
        def __init__(self, *args, **kwargs):
            self.target = None

        def set_target(self, ws):
            self.target = ws
            return True

        def clear_target(self, expected_current=None):
            if self.target is expected_current:
                self.target = None
            return True

        def close(self):
            return None

    class FirstWs:
        def recv(self, timeout=None):
            return '{"goAway":{"timeLeft":"10s"}}'

        def close(self):
            return None

    class ReplacementWs:
        def __init__(self, session):
            self.session = session

        def recv(self, timeout=None):
            self.session.stop_event.set()
            raise TimeoutError()

        def close(self):
            return None

    monkeypatch.setattr(module, "AudioSendRouter", FakeRouter)

    session = module.GeminiSession(MagicMock(), broadcast)
    session._start_audio_streamer = MagicMock()
    session._stop_audio_streamer = MagicMock()
    session._close_stream_state = MagicMock()

    first = module._StreamState(
        ws=FirstWs(),
        index=1,
        api_key="key",
        started_at=module.time.monotonic(),
        ready_at=module.time.monotonic(),
        all_final_tokens=[],
    )
    replacement = module._StreamState(
        ws=ReplacementWs(session),
        index=2,
        api_key="key",
        started_at=module.time.monotonic(),
        ready_at=module.time.monotonic(),
        all_final_tokens=[],
    )

    session._open_stream_state = MagicMock(return_value=first)
    session._open_and_switch_to_replacement_stream = MagicMock(return_value=(replacement, "key", 2))

    session._run_session("key", "pcm_s16le", "one_way", "zh", object())

    session._open_and_switch_to_replacement_stream.assert_called_once()


def test_translation_none_mode_drops_output_transcription(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "none"

    count, _should_end, _reason = session._process_stream_response(
        {"serverContent": {"outputTranscription": {"text": "ignored"}}},
        [],
        0,
        object(),
    )
    assert count == 0
    assert not updates


def test_stream_rollover_prepare_age_uses_fixed_patience_window(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    async def broadcast(_data):
        return None

    session = module.GeminiSession(MagicMock(), broadcast)

    assert session._stream_rollover_switch_patience(170.0) == 25.0
    assert session._stream_rollover_prepare_age(170.0) == 143.0
    assert session._stream_rollover_switch_patience(30.0) == 15.0
    assert session._stream_rollover_prepare_age(30.0) == 13.0
    assert session._stream_rollover_switch_patience(10.0) == 5.0
    assert session._stream_rollover_prepare_age(10.0) == 4.0


def test_close_stream_state_forwards_reason_to_ws(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    close_calls = []

    class FakeWs:
        def close(self, reason="stream_close"):
            close_calls.append(reason)

    session = module.GeminiSession(MagicMock(), MagicMock())
    stream = module._StreamState(
        ws=FakeWs(),
        index=1,
        api_key="key",
        started_at=module.time.monotonic(),
        ready_at=module.time.monotonic(),
        all_final_tokens=[],
    )

    session._close_stream_state(stream, "silence_sleep")
    session._close_stream_state(stream, "rollover")
    session._close_stream_state(stream, "user_stop")
    session._close_stream_state(stream)

    # Reason must reach the close frame so the relay can classify deliberate
    # silence-sleep / rollover / stop closes separately from drops.
    assert close_calls == ["silence_sleep", "rollover", "user_stop", "stream_close"]


def test_run_session_finally_does_not_overwrite_user_stop_reason(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    close_calls = []

    class FakeRouter:
        def __init__(self, *args, **kwargs):
            pass

        def set_target(self, _ws):
            return True

        def close(self):
            return None

    class FakeWs:
        def recv(self, timeout=None):
            session.stop()
            raise TimeoutError()

        def close(self, reason="stream_close"):
            close_calls.append(reason)

    monkeypatch.setattr(module, "AudioSendRouter", FakeRouter)

    session = module.GeminiSession(MagicMock(), MagicMock())
    session.thread = MagicMock()
    session.thread.is_alive.return_value = True
    session._start_audio_streamer = MagicMock()
    session._stop_audio_streamer = MagicMock()
    session._open_stream_state = MagicMock(return_value=module._StreamState(
        ws=FakeWs(),
        index=1,
        api_key="key",
        started_at=module.time.monotonic(),
        ready_at=module.time.monotonic(),
        all_final_tokens=[],
    ))

    session._run_session("key", "pcm_s16le", "one_way", "zh", object())

    assert close_calls
    assert set(close_calls) == {"user_stop"}


def test_rollover_warmup_does_not_finalize_frontend_non_final(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    monkeypatch.setattr(module, "GEMINI_STREAM_DURATION_SECONDS", 30.0)

    async def broadcast(_data):
        return None

    class FakeWs:
        def recv(self, timeout=None):
            raise TimeoutError()

        def close(self):
            return None

    class FakeRouter:
        def __init__(self, *args, **kwargs):
            self.target = None

        def set_target(self, ws):
            self.target = ws
            return True

        def switch_target(self, ws, expected_current=None):
            self.target = ws
            return True

        def silence_ready(self, min_observed_at=None):
            return False

        def consecutive_silence_seconds(self):
            return 0.0

        def close(self):
            return None

    class FakeSilenceSender:
        error = None

        def start(self):
            return None

        def stop(self):
            return None

    monkeypatch.setattr(module, "AudioSendRouter", FakeRouter)

    session = module.GeminiSession(MagicMock(), broadcast)
    session._start_audio_streamer = MagicMock()
    session._stop_audio_streamer = MagicMock()
    session._fetch_api_key_for_next_stream = MagicMock(return_value="next-key")
    session._make_rollover_silence_sender = MagicMock(return_value=FakeSilenceSender())
    session._should_prepare_rollover_stream = MagicMock(return_value=True)
    session._should_force_rollover_switch = MagicMock(return_value=False)
    session._broadcast_preserve_existing_subtitles = MagicMock()

    opened_warming_flags = []

    def open_stream(api_key, stream_index, audio_format, translation, translation_target_lang, *, warming=False):
        opened_warming_flags.append(warming)
        return module._StreamState(
            ws=FakeWs(),
            index=stream_index,
            api_key=api_key,
            started_at=module.time.monotonic(),
            ready_at=module.time.monotonic(),
            all_final_tokens=[],
        )

    def drain_warmup(_stream):
        session.stop_event.set()
        return True

    session._open_stream_state = MagicMock(side_effect=open_stream)
    session._drain_warmup_stream = MagicMock(side_effect=drain_warmup)

    session._run_session("key", "pcm_s16le", "one_way", "zh", object())

    assert opened_warming_flags == [False, True]
    session._broadcast_preserve_existing_subtitles.assert_not_called()


def test_fix_fullwidth_punctuation_after_cjk_ja(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    fix = module.fix_fullwidth_punctuation_after_cjk_ja

    # Half-width punctuation preceded by CJK/JA character becomes full-width.
    assert fix("你好,世界。") == "你好，世界。"
    assert fix("好?真的!对") == "好？真的！对"
    # Consecutive occurrences each convert
    assert fix("中,中,中") == "中，中，中"
    # Japanese Hiragana / Katakana
    assert fix("ごめん,") == "ごめん，"
    assert fix("ゲーム.") == "ゲーム。"
    # At least one non-CJK/JA neighbor leaves the punctuation untouched (or if not preceded by CJK/JA).
    assert fix("价格3.14元") == "价格3.14元"
    assert fix("他说hello,world") == "他说hello,world"
    assert fix("A,B") == "A,B"
    assert fix("http://a.b/c 中") == "http://a.b/c 中"
    # The following character is ignored, so "中,。" becomes "中，。" because ',' is preceded by '中'
    assert fix("中,。") == "中，。"
    # Boundary case using prev_char
    assert fix(",世界", prev_char="中") == "，世界"
    assert fix(",世界", prev_char="A") == ",世界"
    # No matching pattern / empty input.
    assert fix("没标点中文") == "没标点中文"
    assert fix("") == ""
    assert fix(None) == ""


def test_fix_fullwidth_punctuation_disabled_is_noop(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    monkeypatch.setattr(module, "GEMINI_FULLWIDTH_PUNCT_FIX", False)
    assert module.fix_fullwidth_punctuation_after_cjk_ja("你好,世界") == "你好,世界"


def test_boundary_punctuation_conversion_success_streaming(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []
    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"

    # Chunk 1: Ends with CJK character "你好"
    tokens = []
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "你好", "languageCode": "zh"}}},
        tokens,
        0,
        object(),
    )
    # Chunk 2: Starts with a half-width comma "," and followed by CJK "世界"
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": ",世界", "languageCode": "zh"}}},
        tokens,
        1,
        object(),
    )

    emitted_texts = []
    for update in updates:
        for t in update.get("final_tokens", []):
            if t.get("text") and t.get("text") != "<end>":
                emitted_texts.append(t["text"])

    assert "你好" in emitted_texts
    assert "，世界" in emitted_texts


def test_strip_space_before_east_asian_punctuation(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    strip = module.strip_space_before_east_asian_punctuation

    # Gemini streams the period as its own " 。" chunk; the leading space goes.
    assert strip(" 。") == "。"
    assert strip("ごめん 。") == "ごめん。"
    assert strip("その時寝てるぴ 。") == "その時寝てるぴ。"
    assert strip("中文 ，下一句") == "中文，下一句"
    assert strip("x  。") == "x。"          # collapse multiple spaces
    assert strip("ぴ　。") == "ぴ。"          # full-width space too
    # Spaces not before East Asian punctuation are untouched.
    assert strip("英文 word") == "英文 word"
    assert strip("a . b") == "a . b"
    assert strip("正常。无空格") == "正常。无空格"
    assert strip("") == ""
    assert strip(None) == ""


def test_normalize_gemini_text_combines_both_fixes(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    # Space-before-punct strip and half-width->full-width fix both apply.
    assert module.normalize_gemini_text("ごめん 。") == "ごめん。"
    assert module.normalize_gemini_text("你好,世界") == "你好，世界"

    # The disable flag only gates the full-width conversion; space strip stays on.
    monkeypatch.setattr(module, "GEMINI_FULLWIDTH_PUNCT_FIX", False)
    assert module.normalize_gemini_text("你好,世界 。") == "你好,世界。"


def test_input_transcription_applies_fullwidth_punct_fix(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"

    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "你好,世界 。", "languageCode": "zh"}}},
        [],
        0,
        object(),
    )
    token = updates[-1]["final_tokens"][0]
    assert token["translation_status"] == "original"
    # Half-width comma -> full-width, and the spurious space before 。 is stripped.
    assert token["text"] == "你好，世界。"


def _separator_in_updates(updates):
    return any(
        token.get("is_separator")
        for update in updates
        for token in update.get("final_tokens", [])
    )


@pytest.fixture
def gemini_segmentation_session(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.loop = object()
    all_final = []

    def feed(source=None, translation=None, *, language="en", end=False):
        content = {}
        if source is not None:
            content["inputTranscription"] = {"text": source, "languageCode": language}
        if translation is not None:
            content["outputTranscription"] = {"text": translation}
        if end:
            content["turnComplete"] = True
        session._process_stream_response(
            {"serverContent": content}, all_final, len(all_final), object(),
        )

    return session, updates, feed


def _gemini_emitted_lines(updates):
    """Lines as the frontends show them (static/js/render-model.js): source
    text by line breaks, translated text in the line whose source carries the
    same llm_sentence_id (else the latest line)."""
    lines = []
    current = None
    ended_with_separator_seen = False
    for update in updates:
        if update.get("type") == "subtitle_realign":
            for item in update.get("updates", []):
                sentence_id = item.get("sentence_id")
                target = next(
                    (line for line in reversed(lines) if sentence_id and line["_id"] == sentence_id),
                    None,
                )
                if target is not None:
                    target["translation"] = "".join(
                        str(tok.get("text") or "") for tok in item.get("translation_tokens", [])
                    )
            continue
        for token in update.get("final_tokens", []):
            if token.get("is_separator"):
                ended_with_separator_seen = True
                current = None
                continue
            if token["translation_status"] == "translation":
                sentence_id = token.get("llm_sentence_id")
                target = next(
                    (line for line in reversed(lines) if sentence_id and line["_id"] == sentence_id),
                    None,
                ) or (lines[-1] if lines else None)
                if target is None:
                    target = {"original": "", "translation": "", "_id": None}
                    lines.append(target)
                target["translation"] += token["text"]
                continue
            if current is None:
                current = {"original": "", "translation": "", "_id": token.get("llm_sentence_id")}
                lines.append(current)
            current["original"] += token["text"]
    result = [{"original": line["original"], "translation": line["translation"]} for line in lines]
    # A line break after the last source text opens an (empty) next line.
    if (current is None and ended_with_separator_seen) or not result:
        result.append({"original": "", "translation": ""})
    return result


def test_gemini_batch_middle_boundaries_keep_sentence_pairs_aligned(gemini_segmentation_session):
    session, updates, feed = gemini_segmentation_session
    feed("That was 2021. The world is different. Still changing", "那是2021年。世界不同了。仍在变化")

    assert _gemini_emitted_lines(updates) == [
        {"original": "That was 2021.", "translation": "那是2021年。"},
        {"original": " The world is different.", "translation": "世界不同了。"},
        {"original": " Still changing", "translation": "仍在变化"},
    ]
    results = [u for u in updates if u.get("type") == "refine_result"]
    assert [(u["source"], u["original_translation"]) for u in results] == [
        ("That was 2021.", "那是2021年。"),
        ("The world is different.", "世界不同了。"),
    ]
    for result in results:
        tokens = [t for u in updates for t in u.get("final_tokens", [])
                  if t.get("llm_sentence_id") == result["sentence_id"]]
        assert tokens
        for token in tokens:
            text = result["source"] if token["translation_status"] == "original" else result["original_translation"]
            assert token["text"].strip() in text


def _gemini_emitted_text(updates, status):
    return "".join(
        t["text"] for u in updates for t in u.get("final_tokens", [])
        if not t.get("is_separator") and t.get("translation_status") == status
    )


def test_gemini_next_source_sentence_opens_its_own_line_at_once(gemini_segmentation_session):
    """Each source sentence shows on its own line as soon as it arrives; the
    translation that trails it fills each line by its sentence id."""
    session, updates, feed = gemini_segmentation_session
    feed("That was 2021. The world is different. Still changing")
    assert _gemini_emitted_lines(updates) == [
        {"original": "That was 2021.", "translation": ""},
        {"original": " The world is different.", "translation": ""},
        {"original": " Still changing", "translation": ""},
    ]
    feed(translation="那是2021年。世界不同了。仍在变化")
    assert _gemini_emitted_lines(updates) == [
        {"original": "That was 2021.", "translation": "那是2021年。"},
        {"original": " The world is different.", "translation": "世界不同了。"},
        {"original": " Still changing", "translation": "仍在变化"},
    ]


def test_gemini_translation_running_ahead_displays_at_once_and_realigns_on_source(gemini_segmentation_session):
    """Translated text is never held back: when it runs ahead of the source it
    displays at once on the open line, then realigns once the rest of the
    source sentences arrive so later rows do not stay blank or drift."""
    session, updates, feed = gemini_segmentation_session
    feed("That was")
    feed(translation="那是2021年。世界不同了。仍在变化")
    assert _gemini_emitted_text(updates, "translation") == "那是2021年。世界不同了。仍在变化"
    feed(" 2021. The world is different. Still changing")
    assert any(u.get("type") == "subtitle_realign" for u in updates)
    assert _gemini_emitted_lines(updates) == [
        {"original": "That was 2021.", "translation": "那是2021年。"},
        {"original": " The world is different.", "translation": "世界不同了。"},
        {"original": " Still changing", "translation": "仍在变化"},
    ]


def test_gemini_realigns_when_short_skipped_row_initially_caught_next_translation(
    gemini_segmentation_session, gemini_clock,
):
    """A short source fragment folded into the previous translation may catch
    the first chunk of the next sentence's translation before that next
    sentence grows. Once the next sentence and its translation stream together,
    GeminiSession realigns via subtitle_realign so drift stops immediately."""
    session, updates, feed = gemini_segmentation_session
    feed(
        "If you only memorize words, it does not truly improve your speaking ability.",
        "如果你只背单词，这并不能真正提高你的口语水平。",
    )
    gemini_clock["now"] += 0.5
    feed(" That much.")
    gemini_clock["now"] += 0.4
    # First short translation chunk arrives before the next source sentence starts:
    # it displays immediately on row 2 instead of being held back.
    feed(translation="相反，")
    assert _gemini_emitted_lines(updates)[1] == {"original": " That much.", "translation": "相反，"}

    gemini_clock["now"] += 0.3
    feed(" Instead, it is better to spend time", "最好把时间花在")
    gemini_clock["now"] += 1.0
    feed(" practicing listening and real conversation.", "练习听力和真实对话上。")
    gemini_clock["now"] += 0.8
    feed(" That works much better.", "这样效果好得多。")

    assert any(u.get("type") == "subtitle_realign" for u in updates)
    lines = _gemini_emitted_lines(updates)
    assert lines[:4] == [
        {
            "original": "If you only memorize words, it does not truly improve your speaking ability.",
            "translation": "如果你只背单词，这并不能真正提高你的口语水平。",
        },
        {"original": " That much.", "translation": ""},
        {
            "original": " Instead, it is better to spend time practicing listening and real conversation.",
            "translation": "相反，最好把时间花在练习听力和真实对话上。",
        },
        {"original": " That works much better.", "translation": "这样效果好得多。"},
    ]


def test_gemini_short_polite_phrases_do_not_swallow_next_translation_and_drift(
    gemini_segmentation_session, gemini_clock,
):
    """Short CJK translations of longer kana/English polite phrases (e.g.
    'Thank you.' -> '谢谢。') must not trigger false 1-to-2 merges that shift
    all subsequent rows off by one."""
    session, updates, feed = gemini_segmentation_session
    feed("こんにちは、今日はテストです。", "你好，今天是测试。", language="ja")
    gemini_clock["now"] += 0.5
    feed("Thank you.", language="en")
    feed(" Thank you.", "谢谢。", language="en")
    feed(translation="谢谢。")
    gemini_clock["now"] += 0.5
    feed(" So nice of you.", "你太好了。", language="en")
    gemini_clock["now"] += 0.5
    feed(" No, I do not know.", "不，我不知道。", language="en")

    lines = _gemini_emitted_lines(updates)
    assert lines[:5] == [
        {"original": "こんにちは、今日はテストです。", "translation": "你好，今天是测试。"},
        {"original": "Thank you.", "translation": "谢谢。"},
        {"original": " Thank you.", "translation": "谢谢。"},
        {"original": " So nice of you.", "translation": "你太好了。"},
        {"original": " No, I do not know.", "translation": "不，我不知道。"},
    ]


def test_gemini_late_translation_tail_fills_its_own_line(gemini_segmentation_session):
    session, updates, feed = gemini_segmentation_session
    feed("First sentence. Next sentence", "第一")
    feed(translation="句。下一句")
    assert _gemini_emitted_lines(updates) == [
        {"original": "First sentence.", "translation": "第一句。"},
        {"original": " Next sentence", "translation": "下一句"},
    ]
    tokens = [t for u in updates for t in u.get("final_tokens", []) if not t.get("is_separator")]
    assert all(t.get("pair_by_id") and t.get("llm_sentence_id") for t in tokens)


def test_gemini_translation_continues_until_the_next_source_sentence_starts(gemini_segmentation_session):
    """Gemini may render one source sentence as two translated ones. Before
    the next source sentence has started, more translated text can only
    belong to the sentence just spoken."""
    session, updates, feed = gemini_segmentation_session
    session._gemini_ratio_history = (100.0, 40.0)
    feed("I thought living together would be fun.", "我以为住在一起会很开心。")
    feed(translation="那时候是这么想的。")
    feed(" Next story.", "下一个故事。")
    assert _gemini_emitted_lines(updates) == [
        {"original": "I thought living together would be fun.",
         "translation": "我以为住在一起会很开心。那时候是这么想的。"},
        {"original": " Next story.", "translation": "下一个故事。"},
        {"original": "", "translation": ""},
    ]


@pytest.fixture
def gemini_clock(monkeypatch):
    import realtime_subtitle.sessions.gemini_session as module

    clock = {"now": 1000.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])
    return clock


def test_gemini_finished_translation_settles_for_refine_after_a_quiet_moment(
    gemini_segmentation_session, gemini_clock,
):
    session, updates, feed = gemini_segmentation_session
    feed("First sentence.", "第一句。")
    # More translation could still follow; only finalization waits for it.
    assert not [u for u in updates if u.get("type") == "refine_result"]
    assert session._adjust_receive_timeout(None) == pytest.approx(1.5)
    assert session._adjust_receive_timeout(1.0) == pytest.approx(1.0)
    gemini_clock["now"] += 1.5
    session._on_receive_timeout()
    results = [u for u in updates if u.get("type") == "refine_result"]
    assert [(r["source"], r["original_translation"]) for r in results] == [("First sentence.", "第一句。")]
    assert session._adjust_receive_timeout(None) is None


def test_gemini_untranslated_sentence_stops_waiting_for_its_translation(
    gemini_segmentation_session, gemini_clock,
):
    session, updates, feed = gemini_segmentation_session
    feed("Hm.")
    feed(" Next one.")
    gemini_clock["now"] += 4.0
    session._on_receive_timeout()
    feed(translation="下一个。")
    assert _gemini_emitted_lines(updates)[:2] == [
        {"original": "Hm.", "translation": ""},
        {"original": " Next one.", "translation": "下一个。"},
    ]


@pytest.mark.parametrize(("source", "prev", "language", "expected"), [
    # Gemini 4 Live Translate puts a space between Japanese words.
    ("思い出せ ない 。", None, "ja", "思い出せない。"),
    ("ね 。 そう 、", None, "ja", "ね。そう、"),
    ("ボボボボ は 3", None, "ja", "ボボボボは3"),
    ("角 と いう より", "3", "ja", "角というより"),
    (" は", "ね", "ja", "は"),
    ("ちょっと 左 黒いか ?", None, "ja", "ちょっと左黒いか？"),
    ("Steam OS を 使う", None, "ja", "Steam OSを使う"),
    # A space after a CJK clause mark is spurious whatever follows.
    (" Bobobobo的鼻毛", "，", "zh", "Bobobobo的鼻毛"),
    # Spaces between Latin words, around Latin words in Chinese, and in
    # Korean stay.
    (" more professional", "s", "en", " more professional"),
    ("VS Code 启动了", None, "zh", "VS Code 启动了"),
    ("나는 학교에 3 개", None, "ko", "나는 학교에 3 개"),
])
def test_normalize_gemini_text_strips_word_spaces_in_cjk(monkeypatch, source, prev, language, expected):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    assert module.normalize_gemini_text(source, prev, language) == expected


def test_gemini_japanese_source_word_spaces_are_removed_across_chunks(gemini_segmentation_session):
    session, updates, feed = gemini_segmentation_session
    feed("ボボボボ は 3", language="ja")
    feed("角 と いう より", language="ja")
    feed("台形 。", "与其说是三角形，不如说是梯形。", language="ja")
    assert _gemini_emitted_lines(updates)[0]["original"] == "ボボボボは3角というより台形。"


@pytest.mark.parametrize(("chunks", "expected"), [
    (["That was 2021. The world is different"], ["That was 2021.", " The world is different"]),
    (["Version 3.14 works! Next"], ["Version 3.14 works!", " Next"]),
    (["Meet Dr. Smith at 9 a.m. tomorrow. Next"], ["Meet Dr. Smith at 9 a.m. tomorrow.", " Next"]),
    (["Meet at 9 a.", "m. tomorrow. Next"], ["Meet at 9 a.m. tomorrow.", " Next"]),
    (["Value 3.", "14 works. Next"], ["Value 3.14 works.", " Next"]),
    (["He said “Hello", ". Welcome” today. Next"], ["He said “Hello. Welcome” today.", " Next"]),
    (["Wait... really? Next"], ["Wait... really?", " Next"]),
    (["第一句。第二句！尾巴"], ["第一句。", "第二句！", "尾巴"]),
])
def test_gemini_batch_splitting_preserves_context_and_text(gemini_segmentation_session, chunks, expected):
    session, updates, feed = gemini_segmentation_session
    session.translation_target_lang = "en"
    for chunk in chunks:
        feed(chunk)
    lines = _gemini_emitted_lines(updates)
    assert [line["original"] for line in lines] == expected
    assert "".join(line["original"] for line in lines) == "".join(chunks)


def test_gemini_translation_split_keeps_streaming_and_stays_in_one_line(gemini_segmentation_session):
    """Gemini renders one Japanese sentence as two Chinese ones. The second
    half must show at once while the source sentence is still open, on the
    same line, instead of pushing every later pair out of step."""
    session, updates, feed = gemini_segmentation_session
    session.translation_target_lang = "zh"
    feed("そうそう、それでね、最初は一緒に住んだら楽しいだろうなって思ってて", "对对，然后呢，一开始觉得住在一起应该会很开心，我是这么想的。",
         language="ja")
    feed("このまま", "然后呢，同居之后，", language="ja")
    assert _gemini_emitted_text(updates, "translation").endswith("我是这么想的。然后呢，同居之后，")
    feed("同棲してから一週間ぐらいで、もう無理かもって思うようになりました。", "大概一个星期就觉得可能不行了。",
         language="ja")
    feed("次の話です。", "下面是另一件事。", language="ja")
    assert _gemini_emitted_lines(updates) == [
        {
            "original": "そうそう、それでね、最初は一緒に住んだら楽しいだろうなって思っててこのまま"
                        "同棲してから一週間ぐらいで、もう無理かもって思うようになりました。",
            "translation": "对对，然后呢，一开始觉得住在一起应该会很开心，我是这么想的。"
                           "然后呢，同居之后，大概一个星期就觉得可能不行了。",
        },
        {"original": "次の話です。", "translation": "下面是另一件事。"},
        {"original": "", "translation": ""},
    ]


def test_gemini_cut_short_translation_waits_for_its_late_second_half(gemini_segmentation_session):
    """The translation's premature period arrives before the source closes and
    its second half only after: the line break waits for that second half."""
    session, updates, feed = gemini_segmentation_session
    session.translation_target_lang = "zh"
    # An earlier pair gives the session its usual length ratio.
    feed("今日はね、最近あった同棲の話をしようと思います。", "今天呢，我想聊聊最近同居的事。", language="ja")
    feed("そうそう、それでね、最初は一緒に住んだら楽しいだろうなって思ってて", "对对，然后呢，我是这么想的。", language="ja")
    feed("同棲してから一週間ぐらいで、もう無理かもって思うようになりました。", language="ja")
    feed(translation="同居之后，大概一个星期就觉得一起住在一块可能已经不行了。")
    feed("次の話です。", "下面是另一件事。", language="ja")
    lines = _gemini_emitted_lines(updates)[1:]
    assert lines[0]["translation"] == "对对，然后呢，我是这么想的。同居之后，大概一个星期就觉得一起住在一块可能已经不行了。"
    assert lines[1] == {"original": "次の話です。", "translation": "下面是另一件事。"}


def test_gemini_source_split_covered_by_one_translation_keeps_later_pairs_aligned(gemini_segmentation_session):
    """Gemini may render two source sentences as one translated sentence. The
    second source line then gets no translation of its own, and the next
    translated sentence still lands on its own source line."""
    session, updates, feed = gemini_segmentation_session
    session.translation_target_lang = "zh"
    session._gemini_ratio_history = (100.0, 35.0)
    feed("I moved in with him last spring. ", "去年春天我搬去和他住，")
    feed("Within a week I was already tired of it.", language="en")
    assert _gemini_emitted_text(updates, "original").endswith("Within a week I was already tired of it.")
    feed(translation="结果一个星期我就已经厌倦了。")
    feed(" Next story.", "下一个故事。")
    lines = [{k: " ".join(v.split()) for k, v in line.items()} for line in _gemini_emitted_lines(updates)]
    assert lines[:3] == [
        {"original": "I moved in with him last spring.", "translation": "去年春天我搬去和他住，结果一个星期我就已经厌倦了。"},
        {"original": "Within a week I was already tired of it.", "translation": ""},
        {"original": "Next story.", "translation": "下一个故事。"},
    ]


def test_gemini_turn_end_flushes_unmatched_queued_tail(gemini_segmentation_session):
    session, updates, feed = gemini_segmentation_session
    feed("First. Last fragment", "第一段还没完")
    feed(translation="但回合结束", end=True)
    lines = _gemini_emitted_lines(updates)
    assert "".join(line["original"] for line in lines) == "First. Last fragment"
    assert "".join(line["translation"] for line in lines) == "第一段还没完但回合结束"
    assert not any(session._gemini_token_queues.values())
    assert not session._sentence_buffers
    assert not session._gemini_rows


def test_gemini_reset_discards_queued_next_sentence(gemini_segmentation_session):
    session, updates, feed = gemini_segmentation_session
    feed("First. Stale tail", "第一")
    session._clear_segmentation_state()
    updates.clear()
    feed("New sentence.", "新句子。")
    assert _gemini_emitted_lines(updates) == [
        {"original": "New sentence.", "translation": "新句子。"},
        {"original": "", "translation": ""},
    ]


def test_same_language_source_punctuation_triggers_segmentation(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.loop = object()  # required by _trigger_sentence_finalization

    # Speech is already in the target language (zh): there is no translation
    # token, but the source ends with 。 -> it must still segment.
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "你好世界。", "languageCode": "zh"}}},
        [],
        0,
        object(),
    )
    assert _separator_in_updates(updates)


def test_same_language_decimal_does_not_segment_across_gemini_batches(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "en"
    session.loop = object()

    all_final_tokens = []
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "Back during the CS 1.", "languageCode": "en"}}},
        all_final_tokens,
        0,
        object(),
    )
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": " 5.", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": " Next sentence", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )

    final_tokens = [t for u in updates for t in u.get("final_tokens", [])]
    kinds = ["SEP" if t.get("is_separator") else t.get("text") for t in final_tokens]
    assert kinds == ["Back during the CS 1.", " 5.", "SEP", " Next sentence"], kinds


def test_same_language_am_pm_does_not_segment_across_gemini_batches(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "en"
    session.loop = object()

    all_final_tokens = []
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "Meet at 9 a.", "languageCode": "en"}}},
        all_final_tokens,
        0,
        object(),
    )
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "m.", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": " tomorrow.", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )

    final_tokens = [t for u in updates for t in u.get("final_tokens", [])]
    kinds = ["SEP" if t.get("is_separator") else t.get("text") for t in final_tokens]
    assert kinds == ["Meet at 9 a.", "m.", " tomorrow.", "SEP"], kinds


def test_same_language_closing_quote_stays_with_previous_gemini_sentence(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "en"
    session.loop = object()

    all_final_tokens = []
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "He said hello", "languageCode": "en"}}},
        all_final_tokens,
        0,
        object(),
    )
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": ".", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )
    sent_count, *_ = session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "\"", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": " Next sentence", "languageCode": "en"}}},
        all_final_tokens,
        sent_count,
        object(),
    )

    final_tokens = [t for u in updates for t in u.get("final_tokens", [])]
    kinds = ["SEP" if t.get("is_separator") else t.get("text") for t in final_tokens]
    assert kinds == ["He said hello", ".", "\"", "SEP", " Next sentence"], kinds


def test_translation_ahead_of_source_keeps_full_source_together(monkeypatch):
    """Regression: Gemini often emits the sentence's final source tokens a beat
    after the translation. The line break must wait for the source to reach its
    own sentence end, otherwise the trailing source characters spill onto the
    next line (and the LLM gets a truncated source)."""
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    clock = {"now": 1000.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])
    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.loop = object()

    def _refine_sources():
        return [u.get("source") for u in updates if u.get("type") == "refine_result"]

    # 1) Partial source + partial translation (no sentence end yet).
    session._process_stream_response(
        {"serverContent": {
            "inputTranscription": {"text": "これを作りまし", "languageCode": "ja"},
            "outputTranscription": {"text": "制作这个"},
        }},
        [], 0, object(),
    )
    assert not _separator_in_updates(updates)

    # 2) Translation reaches its sentence end BEFORE the source does. The cut must
    #    be deferred — no separator, no finalized sentence yet.
    session._process_stream_response(
        {"serverContent": {"outputTranscription": {"text": "吧。"}}},
        [], 0, object(),
    )
    assert not _separator_in_updates(updates), "cut fired before the source was complete"
    assert _refine_sources() == []

    # 3) The trailing source tokens arrive and complete the sentence -> now cut,
    #    and the finalized source must contain the WHOLE sentence.
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "ょう。", "languageCode": "ja"}}},
        [], 0, object(),
    )
    assert _separator_in_updates(updates)
    # Refine waits a moment for a possible second translated sentence.
    clock["now"] += 1.5
    session._on_receive_timeout()
    sources = _refine_sources()
    assert sources, "sentence was never finalized"
    assert sources[-1].endswith("。")
    assert "作りまし" in sources[-1] and sources[-1].endswith("ょう。"), sources[-1]


def test_cross_language_source_punctuation_does_not_segment(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.loop = object()

    # Source is English (!= target zh): the line breaks at the source sentence
    # end at once, and the translation that follows still fills that line.
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "hello world.", "languageCode": "en"}}},
        [],
        0,
        object(),
    )
    assert _separator_in_updates(updates)
    assert not [u for u in updates if u.get("type") == "refine_result"]
    session._process_stream_response(
        {"serverContent": {"outputTranscription": {"text": "你好世界。"}}},
        [],
        0,
        object(),
    )
    assert _gemini_emitted_lines([u for u in updates if u.get("type") == "update"])[0] == {
        "original": "hello world.", "translation": "你好世界。",
    }


def test_output_transcription_applies_fullwidth_punct_fix(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"

    session._process_stream_response(
        {"serverContent": {"outputTranscription": {"text": "这是,翻译 。", "languageCode": "zh"}}},
        [],
        0,
        object(),
    )
    token = updates[-1]["final_tokens"][0]
    assert token["translation_status"] == "translation"
    assert token["text"] == "这是，翻译。"


def test_gemini_translation_mode_maps_onto_internal_llm_mode(monkeypatch):
    # Gemini mirrors soniox's 3-mode model: 混合→refine, 准确→translate, 快速→off.
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    session = module.GeminiSession(MagicMock(), MagicMock())

    ok, normalized, needs_restart = session.set_translation_mode("hybrid")
    assert (ok, normalized, needs_restart) == (True, "hybrid", False)
    assert session._llm_refine_mode == "refine"
    assert session.get_translation_mode() == "hybrid"

    session.set_translation_mode("accurate")
    assert session._llm_refine_mode == "translate"
    assert session.get_translation_mode() == "accurate"

    session.set_translation_mode("fast")
    assert session._llm_refine_mode == "off"
    assert session.get_translation_mode() == "fast"

    assert session.set_translation_mode("refine")[0] is False
    assert session.set_translation_mode("nonsense")[0] is False


def test_gemini_smart_osc_sends_source_when_same_language_without_translation(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    async def broadcast(data):
        pass

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()
    session.set_osc_translation_enabled(True)

    original_tokens = [{"text": "你好。", "translation_status": "original",
                        "language": "zh", "is_final": True, "speaker": "1"}]
    asyncio.run(session._finalize_sentence_async("1", original_tokens, [], "sid-same"))

    module.osc_manager.add_message_and_send.assert_called_once()
    args, kwargs = module.osc_manager.add_message_and_send.call_args
    assert args[0] == "你好。"


def test_gemini_smart_osc_prefers_translation_when_present(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    async def broadcast(data):
        pass

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()
    session.set_osc_translation_enabled(True)

    original_tokens = [{"text": "Hello.", "translation_status": "original",
                        "language": "en", "is_final": True, "speaker": "1"}]
    translation_tokens = [{"text": "你好。", "translation_status": "translation",
                           "language": "zh", "is_final": True, "speaker": "1"}]
    asyncio.run(session._finalize_sentence_async("1", original_tokens, translation_tokens, "sid-tr"))

    module.osc_manager.add_message_and_send.assert_called_once()
    args, kwargs = module.osc_manager.add_message_and_send.call_args
    assert args[0] == "你好。"


def test_gemini_hybrid_finalize_refines_draft_and_updates_osc(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    monkeypatch.setattr(module, "is_llm_refine_available", lambda: True)

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()
    session.set_translation_mode("hybrid")
    session.set_osc_translation_enabled(True)

    calls = []

    async def fake_refine(source, translation, context_items):
        calls.append(("refine", source, translation))
        return {"status": "ok", "no_change": False, "refined_translation": "改进后的译文。"}

    session._perform_refine = fake_refine

    original_tokens = [{"text": "Hello there.", "translation_status": "original",
                        "language": "en", "is_final": True, "speaker": "0"}]
    translation_tokens = [{"text": "你好。", "translation_status": "translation",
                           "language": "zh", "is_final": True, "speaker": "0"}]

    asyncio.run(session._finalize_sentence_async("0", original_tokens, translation_tokens, "sid-1"))

    assert calls == [("refine", "Hello there.", "你好。")]
    refined = [u for u in updates if u.get("type") == "refine_result"]
    assert refined[-1]["refined_translation"] == "改进后的译文。"
    # 混合: the fast draft goes out first, then the refine replaces it in place.
    assert module.osc_manager.add_message_and_send.call_count == 1
    assert module.osc_manager.update_message_and_send.call_count == 1


def test_gemini_hybrid_finalize_keeps_draft_when_refine_no_change(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    monkeypatch.setattr(module, "is_llm_refine_available", lambda: True)

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()
    session.set_translation_mode("hybrid")
    session.set_osc_translation_enabled(True)

    async def fake_refine(source, translation, context_items):
        return {"status": "ok", "no_change": True}

    session._perform_refine = fake_refine

    original_tokens = [{"text": "Hello there.", "translation_status": "original",
                        "language": "en", "is_final": True, "speaker": "0"}]
    translation_tokens = [{"text": "你好。", "translation_status": "translation",
                           "language": "zh", "is_final": True, "speaker": "0"}]

    asyncio.run(session._finalize_sentence_async("0", original_tokens, translation_tokens, "sid-1"))

    refined = [u for u in updates if u.get("type") == "refine_result"]
    assert refined[-1]["no_change"] is True
    # Draft sent once; no update because the LLM left it unchanged.
    assert module.osc_manager.add_message_and_send.call_count == 1
    assert module.osc_manager.update_message_and_send.call_count == 0


def test_gemini_hybrid_finalize_falls_back_to_translate_when_draft_mismatched(monkeypatch):
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    monkeypatch.setattr(module, "is_llm_refine_available", lambda: True)

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()
    session.set_translation_mode("hybrid")
    session.set_osc_translation_enabled(True)

    calls = []

    async def fake_refine(source, translation, context_items):
        calls.append(("refine", source, translation))
        return {"status": "ok", "no_change": True}

    async def fake_translate(source, context_items):
        calls.append(("translate", source))
        return {"status": "ok", "translation": "没那么多。"}

    session._perform_refine = fake_refine
    session._perform_translate = fake_translate

    original_tokens = [{"text": "That much.", "translation_status": "original",
                        "language": "en", "is_final": True, "speaker": "1"}]
    mismatched_translation = [{
        "text": "相反，最好利用这段时间来提高你的听力技能，或者也许有更多的机会去真正说英语。",
        "translation_status": "translation",
        "language": "zh", "is_final": True, "speaker": "1",
    }]

    asyncio.run(session._finalize_sentence_async("1", original_tokens, mismatched_translation, "sid-m"))

    assert calls == [("translate", "That much.")]
    refined = [u for u in updates if u.get("type") == "refine_result"]
    assert refined[-1]["no_change"] is False
    assert refined[-1]["refined_translation"] == "没那么多。"
    # Mismatched draft was not pushed to OSC; only the clean LLM translation was published.
    assert module.osc_manager.add_message_and_send.call_count == 1
    assert module.osc_manager.update_message_and_send.call_count == 0


def test_gemini_settle_timeout_does_not_evict_translation_onto_later_rows(monkeypatch):
    """Regression: settling a row after 1.5s must not mark it ineligible for
    its own translation in DP and snowball-evict its translation onto later rows."""
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    monkeypatch.setattr(module, "is_llm_refine_available", lambda: False)

    clock = {"now": 100.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()

    def send(original=None, translation=None, dt=0.4):
        clock["now"] += dt
        content = {}
        if original is not None:
            content["inputTranscription"] = {"text": original, "languageCode": "en"}
        if translation is not None:
            content["outputTranscription"] = {"text": translation}
        session._process_stream_response({"serverContent": content}, [], 0, object())

    # Row 0 finishes source + translation; row 1 starts.
    send("The first sentence finished clearly.", "第一句话已经清楚地说完了。", dt=0.4)
    send(" Now the second sentence is arriving", dt=0.4)
    # 1.6s passes so row 0 reaches its 1.5s settle timeout while row 1 is still open.
    send(" and keeps talking for a while.", dt=1.6)
    session._on_receive_timeout()
    send(" Third sentence starts here.", "现在第二句话正在陆续到达并且说了一会儿。", dt=0.4)
    send(" Fourth open fragment", "第三句话从这里开始。", dt=0.4)

    realigns = [u for u in updates if u.get("type") == "subtitle_realign"]
    assert realigns == []
    lines = _gemini_emitted_lines(updates)
    non_empty = [
        {"original": l["original"].strip(), "translation": l["translation"].strip()}
        for l in lines if l["original"].strip() or l["translation"].strip()
    ]
    assert non_empty == [
        {"original": "The first sentence finished clearly.", "translation": "第一句话已经清楚地说完了。"},
        {"original": "Now the second sentence is arriving and keeps talking for a while.",
         "translation": "现在第二句话正在陆续到达并且说了一会儿。"},
        {"original": "Third sentence starts here.", "translation": "第三句话从这里开始。"},
        {"original": "Fourth open fragment", "translation": ""},
    ]


def test_gemini_lagging_english_stream_with_pauses_stays_one_to_one(monkeypatch):
    """Regression for continuous English->Chinese speech with 2-4s translation
    lag and periodic settle timeouts: punctuated translated sentences must stay
    paired 1-to-1 instead of piling onto the final open source row."""
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    monkeypatch.setattr(module, "is_llm_refine_available", lambda: False)

    clock = {"now": 200.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()

    pairs = [
        ("When the signal changes right before the corner, drivers hesitate about what to do.",
         "当信号灯在拐角前变化时，司机们会犹豫该怎么做。"),
        ("And the group was totally split.", "而且大家的意见完全分歧。"),
        ("About half chose to brake and half chose to go.", "大约一半人选择刹车，一半人选择通过。"),
        ("Surprisingly, almost everyone who sped up came from the same region.",
         "令人惊讶的是，几乎所有加速的人都来自同一个地区。"),
        ("Even one person can react differently each time.", "即使是同一个人，每次的反应也可能不同。"),
        ("That reminds me of when the rule was first introduced.", "这让我想起这项规则刚推出的时候。"),
    ]

    # Interleave source ~2 sentences ahead of translation with realistic 0.5-1.6s steps.
    events = [
        ("src", pairs[0][0], 0.5),
        ("src", " " + pairs[1][0], 0.5),
        ("trn", pairs[0][1][:14], 0.5),
        ("src", " " + pairs[2][0], 0.5),
        ("trn", pairs[0][1][14:], 0.5),
        ("src", " " + pairs[3][0], 1.6),  # triggers 1.5s settle check on row 0
        ("trn", pairs[1][1], 0.4),
        ("src", " " + pairs[4][0], 0.6),
        ("trn", pairs[2][1], 1.6),        # triggers 1.5s settle check on row 1
        ("src", " " + pairs[5][0], 0.5),
        ("trn", pairs[3][1], 0.5),
        ("src", " I bet people originally thought", 0.5),
        ("trn", pairs[4][1], 0.5),
        ("trn", pairs[5][1], 0.5),
    ]
    for kind, text, dt in events:
        clock["now"] += dt
        if kind == "src":
            content = {"inputTranscription": {"text": text, "languageCode": "en"}}
        else:
            content = {"outputTranscription": {"text": text}}
        session._process_stream_response({"serverContent": content}, [], 0, object())
        session._on_receive_timeout()

    assert [u for u in updates if u.get("type") == "subtitle_realign"] == []
    lines = _gemini_emitted_lines(updates)
    non_empty = [
        {"original": l["original"].strip(), "translation": l["translation"].strip()}
        for l in lines if l["original"].strip() or l["translation"].strip()
    ]
    expected = [{"original": src, "translation": trn} for src, trn in pairs] + [
        {"original": "I bet people originally thought", "translation": ""}
    ]
    assert non_empty == expected


def test_gemini_untranslated_timeout_distinguishes_short_filler_from_lagging_sentence(monkeypatch):
    """Short untranslated fillers close at 4s, while a full lagging sentence
    with no later translation yet waits up to 12s before giving up."""
    _install_gemini_session_import_mocks(monkeypatch)
    import realtime_subtitle.sessions.gemini_session as module

    updates = []

    async def broadcast(data):
        updates.append(data)

    monkeypatch.setattr(module.asyncio, "run_coroutine_threadsafe", _run_immediately_factory())
    monkeypatch.setattr(module, "is_llm_refine_available", lambda: False)

    clock = {"now": 500.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])

    session = module.GeminiSession(MagicMock(), broadcast)
    session.translation = "one_way"
    session.translation_target_lang = "zh"
    session.loop = object()

    # Case 1: Full sentence lagging 5s with no later translation yet must still receive its translation.
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "This full sentence takes five seconds to translate.", "languageCode": "en"}}},
        [], 0, object(),
    )
    clock["now"] += 0.5
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": " And the next sentence starts.", "languageCode": "en"}}},
        [], 0, object(),
    )
    clock["now"] += 5.0
    session._on_receive_timeout()
    assert session._gemini_rows[0]["untranslated_closed"] is False
    session._process_stream_response(
        {"serverContent": {"outputTranscription": {"text": "这句完整的话花了五秒才翻译出来。"}}},
        [], 0, object(),
    )
    assert session._gemini_rows[0]["translation"]

    # Case 2: Short filler ("Uh.") closes untranslated after 4s once a later source exists.
    session._clear_segmentation_state()
    clock["now"] = 600.0
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": "Uh.", "languageCode": "en"}}},
        [], 0, object(),
    )
    clock["now"] += 0.5
    session._process_stream_response(
        {"serverContent": {"inputTranscription": {"text": " Next real sentence.", "languageCode": "en"}}},
        [], 0, object(),
    )
    clock["now"] += 4.5
    session._on_receive_timeout()
    assert len(session._gemini_rows) == 1
    assert "".join(t["text"] for t in session._gemini_rows[0]["source"]).strip() == "Next real sentence."
