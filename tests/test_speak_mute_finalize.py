"""Regression tests for finalizing active Speak utterances on VRChat MuteSelf."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from realtime_subtitle.speak.speak_session import SpeakSession
from realtime_subtitle.speak.translator import SpeakTranslationResult


class _DummyTranslator:
    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls = []
        self.resets = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.wait_for_release = False

    async def translate(self, text, **kwargs):
        self.calls.append((text, kwargs.get("target_language"), kwargs.get("is_partial")))
        self.started.set()
        if self.wait_for_release and not kwargs.get("is_partial"):
            await self.release.wait()
        elif self.delay:
            await asyncio.sleep(self.delay)
        return SpeakTranslationResult(f"TR:{text}", kwargs.get("is_partial", False), "dummy")

    def reset_sentence(self) -> None:
        self.resets += 1

    async def close(self) -> None:
        pass


class _DummyOsc:
    def __init__(self) -> None:
        self.sent = []
        self.typing = []
        self.cancelled = 0

    def cancel_pending_speak(self) -> None:
        self.cancelled += 1

    def set_typing_sync(self, value: bool) -> None:
        self.typing.append(bool(value))

    def add_speak_lines_and_send(self, lines, **kwargs):
        self.sent.append((list(lines), dict(kwargs)))
        return "\n".join(lines)


class _DummyFinalizeAsr:
    def __init__(self) -> None:
        self.pause_calls = []
        self.resumed = 0

    def pause(self, *, finalize: bool = False) -> None:
        self.pause_calls.append(bool(finalize))

    def resume(self) -> None:
        self.resumed += 1


@pytest.mark.asyncio
async def test_vrchat_mute_waits_for_final_translates_and_sends_osc():
    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session.config.asr_provider = "qwen"
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False
    session._mute_flush_grace_s = 1.0

    await session._process_asr_result("今天天气", False, {"language": "zh", "task_id": "t1"}, session._session_generation)
    session._apply_vrchat_mute(True)

    assert asr.pause_calls == [True]
    assert session._state == "muted"
    assert osc.cancelled == 1
    assert False in osc.typing

    # Authoritative server final arrives shortly after muting.
    session._handle_asr_result("今天天气真好。", True, {"language": "zh", "task_id": "t1"})
    await asyncio.sleep(0.08)

    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["source"] == "今天天气真好。"
    assert finals[0]["translation"] == "TR:今天天气真好。"
    assert finals[0]["sent_to_osc"] is True
    assert session._state == "muted"
    assert len(osc.sent) == 1
    lines, kwargs = osc.sent[0]
    assert lines == ["TR:今天天气真好。"]
    assert kwargs["ongoing"] is False
    assert kwargs["record_history"] is True
    # Delayed OSC rate-limit flush still passes while muted, until manual pause/stop.
    assert kwargs["can_send"]() is True
    await session.set_paused(True)
    assert kwargs["can_send"]() is False


@pytest.mark.asyncio
async def test_vrchat_mute_accepts_final_even_before_first_partial():
    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session.config.asr_provider = "qwen"
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False
    session._mute_flush_grace_s = 1.0

    session._apply_vrchat_mute(True)
    session._handle_asr_result("谢谢", True, {"language": "zh", "task_id": "t-short"})
    await asyncio.sleep(0.08)

    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["source"] == "谢谢"
    assert finals[0]["translation"] == "TR:谢谢"
    assert finals[0]["sent_to_osc"] is True
    assert session._state == "muted"
    assert osc.sent[0][0] == ["TR:谢谢"]


@pytest.mark.asyncio
async def test_vrchat_mute_fallback_translates_sends_osc_and_dedupes_late_final():
    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session.config.asr_provider = "qwen"
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False
    session._mute_flush_grace_s = 0.08

    await session._process_asr_result("就纯是一个名字", False, {"language": "zh", "task_id": "t-fb"}, session._session_generation)
    session._apply_vrchat_mute(True)
    await asyncio.sleep(0.22)

    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["source"] == "就纯是一个名字"
    assert finals[0]["translation"] == "TR:就纯是一个名字"
    assert finals[0]["sent_to_osc"] is True
    assert session._state == "muted"
    assert osc.sent[0][0] == ["TR:就纯是一个名字"]

    # After unmuting, a late duplicate final for the same task is suppressed.
    session._apply_vrchat_mute(False)
    await session._process_asr_result("就纯是一个名字", True, {"language": "zh", "task_id": "t-fb"}, session._session_generation)
    finals_after = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals_after) == 1


@pytest.mark.asyncio
async def test_vrchat_mute_keeps_in_flight_final_translation_alive():
    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()
    tr.wait_for_release = True

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session.config.asr_provider = "qwen"
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False

    task = asyncio.create_task(
        session._process_asr_result("正在翻译的话", True, {"language": "zh", "task_id": "t-inflight"}, session._session_generation)
    )
    await asyncio.wait_for(tr.started.wait(), timeout=1.0)
    session._apply_vrchat_mute(True)
    tr.release.set()
    await asyncio.wait_for(task, timeout=1.0)

    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["translation"] == "TR:正在翻译的话"
    assert finals[0]["sent_to_osc"] is True
    assert session._state == "muted"
    assert osc.sent[0][1]["can_send"]() is True


@pytest.mark.asyncio
async def test_vrchat_mute_silent_non_final_updates_fallback_without_blue_flash():
    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session.config.asr_provider = "qwen"
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False
    session._mute_flush_grace_s = 1.0

    await session._process_asr_result("今天天气", False, {"language": "zh", "task_id": "t-nf"}, session._session_generation)
    partials_before = len([e for e in events if e.get("type") == "speak_update" and not e.get("is_final")])

    session._apply_vrchat_mute(True)
    # Newer non-final arrives right before task-finished (no sentence_end=True).
    session._handle_asr_result("今天天气真好", False, {"language": "zh", "task_id": "t-nf"})
    session._on_asr_task_ended()
    await asyncio.sleep(0.4)

    partials_after = len([e for e in events if e.get("type") == "speak_update" and not e.get("is_final")])
    assert partials_after == partials_before
    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["source"] == "今天天气真好"
    assert finals[0]["translation"] == "TR:今天天气真好"
    assert finals[0]["sent_to_osc"] is True


@pytest.mark.asyncio
async def test_manual_pause_discards_without_finalizing_or_sending_osc():
    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session.config.asr_provider = "qwen"
    session.config.mode = "translate"
    session.config.target_language = "en"

    await session._process_asr_result("手动暂停测试", False, {"language": "zh"}, session._session_generation)
    await session.set_paused(True)
    await asyncio.sleep(0.08)

    assert asr.pause_calls == [False]
    assert session._state == "paused"
    assert [e for e in events if e.get("type") == "speak_update" and e.get("is_final")] == []
    assert osc.sent == []


@pytest.mark.parametrize("finalize,expected_count", [(True, 1), (False, 0)])
def test_qwen_pause_finalize_controls_final_result_delivery(monkeypatch, finalize, expected_count):
    from realtime_subtitle.speak import qwen_asr_client as qmod

    connect_count = 0

    class FakeRelayWs:
        def __init__(self):
            self._incoming = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, payload):
            if isinstance(payload, str):
                msg = json.loads(payload)
                hdr = msg.get("header") or {}
                tid = hdr.get("task_id")
                if hdr.get("action") == "run-task":
                    await self._incoming.put(json.dumps({
                        "header": {"event": "task-started", "task_id": tid},
                        "payload": {},
                    }))
                elif hdr.get("action") == "finish-task":
                    await self._incoming.put(json.dumps({
                        "header": {"event": "result-generated", "task_id": tid},
                        "payload": {"output": {"sentence": {"text": "说完就静音", "sentence_end": True}}},
                    }))
                    await self._incoming.put(json.dumps({
                        "header": {"event": "task-finished", "task_id": tid},
                        "payload": {},
                    }))

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self._incoming.get()

    def fake_connect(url, **kwargs):
        nonlocal connect_count
        connect_count += 1
        return FakeRelayWs()

    monkeypatch.setattr(qmod.websockets, "connect", fake_connect)

    results = []
    client = qmod.QwenAudio3WsClient(
        on_result=lambda text, is_final, raw: results.append((text, is_final)),
        on_error=lambda code, msg: pytest.fail(f"unexpected error: {code} {msg}"),
        endpoint_resolver=lambda _rid: qmod.QwenEndpointInfo(
            url="wss://relay.example/relay/qwen?ticket=t1",
            headers={},
            session_id="sess_mute_finalize",
            hosted=True,
        ),
        use_opus=False,
        idle_park_seconds=10.0,
    )

    async def run_check():
        client._loop = asyncio.get_running_loop()
        client._send_queue = asyncio.Queue(maxsize=64)
        loop_task = asyncio.create_task(client._run_loop())
        await asyncio.sleep(0.08)
        client.send(b"\x01\x02" * 1600)
        await asyncio.sleep(0.08)
        client.pause(finalize=finalize)
        await asyncio.sleep(0.12)
        client._stop_event.set()
        client._enqueue_nowait(("__STOP__", None))
        await asyncio.wait_for(loop_task, timeout=2.0)

    asyncio.run(run_check())
    assert connect_count == 1
    assert len(results) == expected_count
    if expected_count:
        assert results[0] == ("说完就静音", True)


def test_remote_mic_pause_finalize_forwards_flushed_finals_only(monkeypatch):
    from realtime_subtitle.local_inference import remote_client
    from realtime_subtitle.speak.remote_asr_client import RemoteMicClient

    frames = []
    finals = []
    drain_done = threading.Event()
    opened = threading.Event()
    captured = {}

    class FakeStream:
        def __init__(self, _url, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

        def stop(self):
            captured["on_frame"]({"local_segments": [{"source": "half", "is_final": False}]})
            captured["on_final"]({"source": "完整句子"})

    monkeypatch.setattr(remote_client, "RemoteSubtitleStreamClient", FakeStream)
    mic = RemoteMicClient(
        "ws://127.0.0.1:18775",
        init_config={},
        timeout=1,
        on_open=opened.set,
        on_frame=frames.append,
        on_final=finals.append,
        on_error=lambda err: pytest.fail(f"unexpected error: {err}"),
        on_drain_done=drain_done.set,
    )
    mic.start()
    try:
        assert opened.wait(1)
        mic.pause(finalize=True)
        assert drain_done.wait(1)
        assert frames == []
        assert finals == [{"source": "完整句子"}]
        # After drain finishes, late rows from the old stream are dropped again.
        captured["on_final"]({"source": "stale"})
        assert finals == [{"source": "完整句子"}]
    finally:
        mic.stop()


def test_gemini_mic_pause_finalize_sends_audio_stream_end_and_emits_turn(monkeypatch):
    from realtime_subtitle.speak import gemini_asr_client

    rows = []
    drain_done = threading.Event()
    finalized = threading.Event()
    closed = threading.Event()

    class FakeStream:
        def __init__(self):
            self._queue = [
                json.dumps({"serverContent": {"inputTranscription": {"text": "Hello"}}}),
            ]

        def send(self, _data):
            pass

        def finalize(self):
            finalized.set()
            self._queue.append(json.dumps({
                "serverContent": {
                    "inputTranscription": {"text": " world."},
                    "outputTranscription": {"text": "你好世界。"},
                    "turnComplete": True,
                }
            }))

        def recv(self, timeout=None):
            if self._queue:
                return self._queue.pop(0)
            time.sleep(min(timeout or 0.05, 0.05))
            raise TimeoutError()

        def close(self, _reason=""):
            closed.set()

    monkeypatch.setattr(gemini_asr_client.gemini_client, "connect_live", lambda *a, **kw: FakeStream())
    mic = gemini_asr_client.GeminiMicClient(
        target="zh",
        key_resolver=lambda: "k",
        on_result=lambda text, is_final, raw: rows.append((text, is_final, raw.get("native_translation"))),
        on_error=lambda code, msg: pytest.fail(f"unexpected error: {code} {msg}"),
        on_state=lambda _state: None,
        on_drain_done=drain_done.set,
        sleep_idle_seconds=0,
    )
    mic.start()
    try:
        # Wait until initial partial is processed.
        deadline = time.monotonic() + 1.0
        while not rows and time.monotonic() < deadline:
            time.sleep(0.02)
        assert rows[-1][0] == "Hello"
        mic.pause(finalize=True)
        assert finalized.wait(1.0)
        assert drain_done.wait(1.5)
        assert closed.wait(1.0)
        assert rows[-1][0] == "Hello world."
        assert rows[-1][1] is True
        assert rows[-1][2] == "你好世界。"
    finally:
        mic.stop()


def test_gemini_mic_pause_finalize_emits_partial_on_deadline(monkeypatch):
    from realtime_subtitle.speak import gemini_asr_client

    rows = []
    drain_done = threading.Event()
    finalized = threading.Event()
    now = [0.0]
    monkeypatch.setattr(gemini_asr_client, "time", SimpleNamespace(monotonic=lambda: now[0]))

    class FakeStream:
        def __init__(self):
            self._queue = [
                json.dumps({"serverContent": {"inputTranscription": {"text": "Wait here"}}}),
            ]

        def send(self, _data):
            pass

        def finalize(self):
            finalized.set()
            now[0] += 2.0  # Advance past the 1.5s drain deadline without turnComplete.

        def recv(self, timeout=None):
            if self._queue:
                return self._queue.pop(0)
            time.sleep(0.02)
            raise TimeoutError()

        def close(self, _reason=""):
            pass

    monkeypatch.setattr(gemini_asr_client.gemini_client, "connect_live", lambda *a, **kw: FakeStream())
    mic = gemini_asr_client.GeminiMicClient(
        target="zh",
        key_resolver=lambda: "k",
        on_result=lambda text, is_final, raw: rows.append((text, is_final)),
        on_error=lambda code, msg: pytest.fail(f"unexpected error: {code} {msg}"),
        on_state=lambda _state: None,
        on_drain_done=drain_done.set,
        sleep_idle_seconds=0,
    )
    mic.start()
    try:
        deadline = time.monotonic() + 1.0
        while not rows and time.monotonic() < deadline:
            time.sleep(0.01)
        mic.pause(finalize=True)
        assert finalized.wait(1.0)
        assert drain_done.wait(1.5)
        assert rows[-1] == ("Wait here", True)
    finally:
        mic.stop()


def test_mic_sink_vrchat_mute_keeps_tail_then_streams_continuous_silence():
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    forwarded = []
    levels = []

    class _FakeVad:
        def __init__(self):
            self.resets = 0

        def probability(self, _frame, _sr):
            return 0.9

        def reset_states(self):
            self.resets += 1

    vad = _FakeVad()
    sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=levels.append,
        vad_gate_enabled=True,
        tail_protection_ms=150,  # 2400 samples @ 16kHz = 1.5 chunks of 1600
        sample_rate=16000,
        vad_detector=vad,
    )
    voice = (np.full(1600, 4000, dtype=np.int16)).tobytes()
    zero_chunk = b"\x00" * len(voice)

    sink.send(voice)
    assert forwarded == [voice]
    forwarded.clear()
    levels.clear()

    sink.set_vrchat_muted(True)
    assert levels == [0.0]

    # First 100ms chunk stays real audio.
    sink.send(voice)
    # Second chunk keeps first 50ms (800 samples = 1600 bytes) real audio, pads rest with zeros.
    sink.send(voice)
    # Subsequent chunks continuously stream pure digital silence at line rate.
    sink.send(voice)
    sink.send(voice)

    assert forwarded[0] == voice
    assert forwarded[1] == voice[:1600] + b"\x00" * 1600
    assert forwarded[2] == zero_chunk
    assert forwarded[3] == zero_chunk
    assert vad.resets == 1
    assert levels == [0.0]

    # Unmuting resumes real audio and VAD cleanly.
    forwarded.clear()
    sink.set_vrchat_muted(False)
    sink.send(voice)
    assert forwarded == [voice]
    assert vad.resets == 2


@pytest.mark.asyncio
async def test_speak_session_gemini_vrchat_mute_streams_silence_without_pausing_asr():
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    forwarded = []

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = _DummyTranslator()
    session._audio_sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=session._on_mic_level,
        vad_gate_enabled=False,
        tail_protection_ms=200,
        sample_rate=16000,
    )
    session.config.asr_provider = "gemini"
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False

    voice = (np.full(1600, 4000, dtype=np.int16)).tobytes()
    zero_chunk = b"\x00" * len(voice)

    await session._process_asr_result(
        "你好",
        False,
        {"language": "zh", "native_target": "en", "native_translation": "Hello"},
        session._session_generation,
    )
    session._apply_vrchat_mute(True)

    # Gemini live session must NOT pause/disconnect ASR or discard pending OSC.
    assert asr.pause_calls == []
    assert osc.cancelled == 0
    assert session._state == "muted"

    # 200ms tail keeps real audio, then digital silence streams continuously at line rate.
    session._audio_sink.send(voice)
    session._audio_sink.send(voice)
    session._audio_sink.send(voice)
    session._audio_sink.send(voice)
    assert forwarded == [voice, voice, zero_chunk, zero_chunk]

    # Final from Gemini after hearing silence still emits and sends OSC.
    session._handle_asr_result(
        "你好世界。",
        True,
        {"language": "zh", "native_target": "en", "native_translation": "Hello world."},
    )
    await asyncio.sleep(0.08)

    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["source"] == "你好世界。"
    assert finals[0]["translation"] == "Hello world."
    assert finals[0]["sent_to_osc"] is True
    assert session._state == "muted"
    assert osc.sent[-1][0] == ["Hello world."]
    assert osc.sent[-1][1]["ongoing"] is False

    # Unmuting returns immediately to listening and real mic audio.
    forwarded.clear()
    session._apply_vrchat_mute(False)
    assert session._state == "listening"
    session._audio_sink.send(voice)
    assert forwarded == [voice]

    # Manual pause while muted still hard-mutes and pauses ASR.
    session._apply_vrchat_mute(True)
    forwarded.clear()
    await session.set_paused(True)
    assert asr.pause_calls == [False]
    session._audio_sink.send(voice)
    assert forwarded == []
    assert session._state == "paused"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["qwen", "local", "remote"])
async def test_speak_session_non_gemini_providers_still_finalize_on_mute_with_sink(provider):
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    tr = _DummyTranslator()
    forwarded = []

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._translator = tr
    session._audio_sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=session._on_mic_level,
        on_mute_tail_done=session._on_mic_mute_tail_done,
        vad_gate_enabled=False,
        tail_protection_ms=200,
        sample_rate=16000,
    )
    session.config.asr_provider = provider
    session.config.mode = "translate"
    session.config.target_language = "en"
    session.config.show_original_in_chatbox = False
    session.config.tail_protection_ms = 200
    session._mute_flush_grace_s = 1.0

    await session._process_asr_result("今天天气", False, {"language": "zh", "task_id": "t-p"}, session._session_generation)
    session._apply_vrchat_mute(True)

    # Immediately on mute: state shows muted, but ASR is NOT paused yet during the 200ms tail.
    assert session._state == "muted"
    assert asr.pause_calls == []
    assert osc.cancelled == 0

    voice = (np.full(1600, 4000, dtype=np.int16)).tobytes()
    # First 200ms of real mic audio are kept; the 3rd chunk after tail ends is dropped.
    session._audio_sink.send(voice)
    assert asr.pause_calls == []
    session._audio_sink.send(voice)
    session._audio_sink.send(voice)
    await asyncio.sleep(0.02)

    assert forwarded == [voice, voice]
    assert asr.pause_calls == [True]
    assert osc.cancelled == 1
    assert session._state == "muted"

    session._handle_asr_result("今天天气真好。", True, {"language": "zh", "task_id": "t-p"})
    await asyncio.sleep(0.08)

    finals = [e for e in events if e.get("type") == "speak_update" and e.get("is_final")]
    assert len(finals) == 1
    assert finals[0]["source"] == "今天天气真好。"
    assert finals[0]["translation"] == "TR:今天天气真好。"
    assert finals[0]["sent_to_osc"] is True
    assert session._state == "muted"
    assert osc.sent[-1][0] == ["TR:今天天气真好。"]


def test_mic_sink_vrchat_mute_stop_after_tail_exact_boundary():
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    forwarded = []
    tail_done = []
    sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=lambda _lvl: None,
        on_mute_tail_done=lambda: tail_done.append(True),
        vad_gate_enabled=False,
        tail_protection_ms=150,  # 2400 samples = 4800 bytes
        sample_rate=16000,
    )
    voice = (np.full(1600, 4000, dtype=np.int16)).tobytes()
    sink.set_vrchat_muted(True, stop_after_tail=True)
    sink.send(voice)
    assert tail_done == []
    sink.send(voice)
    assert tail_done == [True]
    sink.send(voice)
    assert tail_done == [True]
    assert forwarded == [voice, voice[:1600]]


@pytest.mark.asyncio
async def test_speak_session_unmute_during_tail_cancels_finalize_cleanly():
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    events = []
    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    forwarded = []

    async def broadcast(payload):
        events.append(payload)

    session = SpeakSession(broadcast, osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._audio_sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=session._on_mic_level,
        on_mute_tail_done=session._on_mic_mute_tail_done,
        vad_gate_enabled=False,
        tail_protection_ms=200,
        sample_rate=16000,
    )
    session.config.asr_provider = "qwen"
    session.config.tail_protection_ms = 200

    voice = (np.full(1600, 4000, dtype=np.int16)).tobytes()
    session._apply_vrchat_mute(True)
    session._audio_sink.send(voice)  # only 100ms elapsed
    session._apply_vrchat_mute(False)  # unmute before tail finishes
    await asyncio.sleep(0.30)  # past tail watchdog deadline

    assert asr.pause_calls == []
    assert osc.cancelled == 0
    assert session._state == "listening"
    session._audio_sink.send(voice)
    assert forwarded == [voice, voice]


@pytest.mark.asyncio
async def test_speak_session_non_gemini_tail_zero_finalizes_immediately():
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    osc = _DummyOsc()
    asr = _DummyFinalizeAsr()
    session = SpeakSession(lambda _p: asyncio.sleep(0), osc_mgr=osc)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session._asr_client = asr
    session._audio_sink = _MicMeterAndGateSink(
        lambda _b: None,
        on_level=session._on_mic_level,
        on_mute_tail_done=session._on_mic_mute_tail_done,
        vad_gate_enabled=False,
        tail_protection_ms=0,
        sample_rate=16000,
    )
    session.config.asr_provider = "qwen"
    session.config.tail_protection_ms = 0

    session._apply_vrchat_mute(True)
    assert asr.pause_calls == [True]
    assert osc.cancelled == 1
    assert session._state == "muted"

