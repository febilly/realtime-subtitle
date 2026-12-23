from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from realtime_subtitle.core import config
from realtime_subtitle.speak.qwen_asr_client import (
    QwenAudio3WsClient,
    resolve_hosted_qwen_endpoint,
)
from realtime_subtitle.speak.speak_session import SpeakConfig, SpeakSession, _MicMeterAndGateSink
from realtime_subtitle.web.web_server import WebServer


def test_config_relay_qwen_provider_and_model():
    assert config._relay_provider("qwen") == "qwen"
    assert config.relay_model_name("qwen") == str(
        getattr(config, "SPEAK_QWEN_ASR_MODEL", None) or "qwen-audio-3.1-asr-flash-streaming"
    )


def test_resolve_hosted_qwen_endpoint_calls_relay_connect_info(monkeypatch):
    monkeypatch.setattr(config, "RELAY_MODE", True)
    called = {}

    def fake_relay_connect_info(provider=None, model=None, run_id=None, warmup=False, stream_purpose=None):
        called["provider"] = provider
        called["model"] = model
        called["run_id"] = run_id
        called["stream_purpose"] = stream_purpose
        return {
            "url": "wss://relay.example/relay/qwen?ticket=abc",
            "headers": {"Authorization": "Bearer st-ephemeral", "X-Client-Version": "6.0.0"},
            "session_id": "sess_qwen_1",
        }

    monkeypatch.setattr(config, "relay_connect_info", fake_relay_connect_info)
    ep = resolve_hosted_qwen_endpoint(run_id="run-1", model="qwen-audio-3.1-asr-flash-streaming")
    assert called == {
        "provider": "qwen",
        "model": "qwen-audio-3.1-asr-flash-streaming",
        "run_id": "run-1",
        "stream_purpose": "speak",
    }
    assert ep.hosted is True
    assert ep.url == "wss://relay.example/relay/qwen?ticket=abc"
    assert ep.headers["Authorization"] == "Bearer st-ephemeral"
    assert ep.session_id == "sess_qwen_1"


def test_qwen_client_uses_opus_and_supports_multiplexed_send_text():
    billing_frames = []
    errors = []

    client = QwenAudio3WsClient(
        on_result=lambda text, is_final, raw: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        on_billing_state=lambda payload: billing_frames.append(payload),
        use_opus=True,
    )
    assert client._use_opus is True
    run_msg = client.build_run_task_message("task-opus", audio_format="opus")
    assert run_msg["payload"]["parameters"]["format"] == "opus"
    assert run_msg["payload"]["parameters"]["vad_model"] == "near_meeting_16k"

    sent = []

    async def run_check():
        loop = asyncio.get_running_loop()
        client._loop = loop
        client._send_queue = asyncio.Queue()
        client.send_text('{"type":"llm.ping"}')
        await asyncio.sleep(0)
        item = client._send_queue.get_nowait()
        sent.append(item)

    asyncio.run(run_check())
    assert sent == [("text", '{"type":"llm.ping"}')]


def test_speak_session_enforces_vad_in_hosted_qwen_and_broadcasts_billing(monkeypatch):
    monkeypatch.setattr(config, "RELAY_MODE", True)
    broadcasts = []

    async def broadcast(frame):
        broadcasts.append(frame)

    async def run_check():
        session = SpeakSession(broadcast_callback=broadcast)
        session.loop = asyncio.get_running_loop()
        session.config = SpeakConfig(asr_provider="qwen", vad_enabled=False)

        sink = _MicMeterAndGateSink(lambda data: None, on_level=lambda lv: None, vad_gate_enabled=False)
        session._audio_sink = sink
        await session.apply_config({"vad_enabled": False})
        assert sink._vad_gate_enabled is True

        session._on_speak_billing_state({
            "usage": {"billed_credits": 2.4},
            "llm_prepaid_credits": 0.6,
            "final": False,
        })
        await asyncio.sleep(0.02)

        billing_events = [b for b in broadcasts if b.get("type") == "speak_billing_state"]
        assert len(billing_events) == 1
        assert billing_events[0]["stt_credits"] == pytest.approx(2.4)
        assert billing_events[0]["llm_credits"] == pytest.approx(0.6)
        assert billing_events[0]["total_credits"] == pytest.approx(3.0)

        status = session.get_status_payload()
        assert status["session_cost_credits"] == pytest.approx(3.0)

        session._on_qwen_asr_error("billing_exhausted", "Insufficient credits")
        await asyncio.sleep(0.02)
        exhausted_events = [b for b in broadcasts if b.get("type") == "speak_billing_exhausted"]
        assert len(exhausted_events) == 1
        assert exhausted_events[0]["provider"] == "qwen"

    asyncio.run(run_check())


def test_speak_session_gemini_never_enables_local_vad_gate(monkeypatch):
    async def broadcast(frame):
        pass

    async def run_check():
        for relay_mode in (True, False):
            monkeypatch.setattr(config, "RELAY_MODE", relay_mode)
            for vad_enabled in (True, False):
                session = SpeakSession(broadcast_callback=broadcast)
                session.loop = asyncio.get_running_loop()
                session.config = SpeakConfig(asr_provider="gemini", vad_enabled=vad_enabled)
                assert session._should_enable_vad_gate() is False

                forwarded = []
                sink = _MicMeterAndGateSink(
                    forwarded.append,
                    on_level=lambda lv: None,
                    vad_gate_enabled=True,
                )
                session._audio_sink = sink
                await session.apply_config({"vad_enabled": True})
                assert sink.vad_gate_enabled is False

                # Quiet/silent PCM frames must pass straight through to Gemini without gating.
                silent_pcm = b"\x00\x00" * 1024
                sink.send(silent_pcm)
                assert forwarded == [silent_pcm]

        # Qwen always keeps local VAD gating on (toggle is locked on for Qwen); Gemini always keeps it off.
        monkeypatch.setattr(config, "RELAY_MODE", False)
        qwen_session = SpeakSession(broadcast_callback=broadcast)
        qwen_session.config = SpeakConfig(asr_provider="qwen", vad_enabled=True)
        assert qwen_session._should_enable_vad_gate() is True
        qwen_session.config = SpeakConfig(asr_provider="qwen", vad_enabled=False)
        assert qwen_session._should_enable_vad_gate() is True
        monkeypatch.setattr(config, "RELAY_MODE", True)
        assert qwen_session._should_enable_vad_gate() is True

    asyncio.run(run_check())


def test_web_server_account_balance_includes_gemini_summary_and_redeem_preview(monkeypatch):
    monkeypatch.setattr(config, "RELAY_AVAILABLE", True)
    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "soniox")

    server = WebServer.__new__(WebServer)
    server._is_loopback_request = lambda req: True
    server._relay_token = lambda: "ss_test_token"

    summary_payload = {
        "prepaid_balance": 8240.5,
        "first_redeem_bonus_credits": 0,
        "first_redeem_bonus_eligible": False,
        "apis": [
            {
                "name": "soniox",
                "models": [{"model_name": config.SONIOX_MODEL, "price_per_second": 1.0, "free": None}],
                "subscriptions": [],
            },
            {
                "name": "gemini",
                "models": [{"model_name": f"models/{config.GEMINI_MODEL}", "price_per_second": 0.25, "free": None}],
                "subscriptions": [
                    {
                        "period": "daily",
                        "plan_name": "Gemini Medium Plan",
                        "upgrade_tier": 1,
                        "remaining_credits": 6975,
                        "quota_credits": 7200,
                    }
                ],
            },
            {
                "name": "qwen",
                "models": [{"model_name": "qwen-audio-3.1-asr-flash-streaming", "price_per_second": 0.5, "free": None}],
                "subscriptions": [],
            },
        ],
    }

    async def fake_server_request(method, path, json_body=None, token=None):
        if method == "GET" and path == "/billing/summary?view=desktop":
            return 200, summary_payload
        if method == "POST" and path == "/redeem/preview":
            return 200, {"kind": "subscription", "conversion": {"mode": "upgrade", "converted_days": 12}}
        return 404, {"detail": "not found"}

    server._server_request = fake_server_request

    req_soniox = SimpleNamespace(query={"provider": "soniox"}, remote="127.0.0.1", path="/account/balance")
    resp = asyncio.run(server.account_balance_handler(req_soniox))
    data = json.loads(resp.text)
    assert data["provider"] == "soniox"
    assert data["prepaid_balance"] == 8240.5
    assert data["gemini_summary"]["subscriptions"][0]["plan_name"] == "Gemini Medium Plan"
    assert data["gemini_summary"]["price_per_second"] == 0.25

    req_qwen = SimpleNamespace(query={"provider": "qwen"}, remote="127.0.0.1", path="/account/balance")
    resp_q = asyncio.run(server.account_balance_handler(req_qwen))
    data_q = json.loads(resp_q.text)
    assert data_q["provider"] == "qwen"
    assert data_q["price_per_second"] == 0.5

    async def fake_json():
        return {"code": "SUB-LARGE-30D"}

    req_preview = SimpleNamespace(remote="127.0.0.1", path="/account/redeem/preview", json=fake_json)
    resp_prev = asyncio.run(server.account_redeem_preview_handler(req_preview))
    prev_data = json.loads(resp_prev.text)
    assert resp_prev.status == 200
    assert prev_data["conversion"]["mode"] == "upgrade"


def test_qwen_client_surfaces_close_before_task_started_without_timeout_or_leaked_task(monkeypatch):
    import time
    from websockets.exceptions import ConnectionClosedError
    from websockets.frames import Close
    from realtime_subtitle.speak import qwen_asr_client as qmod

    class FakeCloseWs:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, payload):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            frame = Close(4003, "Invalid relay ticket")
            raise ConnectionClosedError(frame, frame, True)

    monkeypatch.setattr(qmod.websockets, "connect", lambda url, **kwargs: FakeCloseWs())

    errors = []
    unhandled = []

    client = QwenAudio3WsClient(
        on_result=lambda text, is_final, raw: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        endpoint_resolver=lambda run_id: qmod.QwenEndpointInfo(
            url="wss://relay.example/relay/qwen?ticket=bad",
            headers={},
            session_id="sess_bad",
            hosted=True,
        ),
        use_opus=False,
    )

    async def run_check():
        loop = asyncio.get_running_loop()
        prev_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
        try:
            t0 = time.monotonic()
            await client._run_loop()
            elapsed = time.monotonic() - t0
            await asyncio.sleep(0)
            return elapsed
        finally:
            loop.set_exception_handler(prev_handler)

    elapsed = asyncio.run(run_check())
    assert elapsed < 1.0
    assert len(errors) == 1
    assert errors[0][0] == "auth_or_balance"
    assert "4003" in errors[0][1]
    assert unhandled == []


def test_qwen_hosted_idle_park_pipelined_wake_and_pause_reuse_single_ws(monkeypatch):
    from realtime_subtitle.speak import qwen_asr_client as qmod

    connect_count = 0
    resolver_count = 0
    sent_frames = []

    class FakeRelayWs:
        def __init__(self):
            self._incoming: asyncio.Queue = asyncio.Queue()
            self._closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            self._closed = True
            return False

        async def send(self, payload):
            sent_frames.append(payload)
            if isinstance(payload, str):
                msg = json.loads(payload)
                hdr = msg.get("header") or {}
                action = hdr.get("action")
                tid = hdr.get("task_id")
                if action == "run-task":
                    await self._incoming.put(json.dumps({"header": {"event": "task-started", "task_id": tid}, "payload": {}}))
                elif action == "finish-task":
                    await self._incoming.put(json.dumps({"header": {"event": "task-finished", "task_id": tid}, "payload": {}}))
            elif isinstance(payload, (bytes, bytearray)) and b"OggS" in payload:
                await self._incoming.put(json.dumps({
                    "header": {"event": "result-generated"},
                    "payload": {"output": {"sentence": {"text": "你好", "sentence_end": True}}},
                }))

        def __aiter__(self):
            return self

        async def __anext__(self):
            item = await self._incoming.get()
            if item is None:
                raise StopAsyncIteration
            return item

    def fake_connect(url, **kwargs):
        nonlocal connect_count
        connect_count += 1
        return FakeRelayWs()

    def fake_resolver(run_id):
        nonlocal resolver_count
        resolver_count += 1
        return qmod.QwenEndpointInfo(
            url="wss://relay.example/relay/qwen?ticket=t1",
            headers={},
            session_id="sess_park_1",
            hosted=True,
        )

    monkeypatch.setattr(qmod.websockets, "connect", fake_connect)

    results = []
    errors = []

    client = QwenAudio3WsClient(
        on_result=lambda text, is_final, raw: results.append((text, is_final)),
        on_error=lambda code, msg: errors.append((code, msg)),
        endpoint_resolver=fake_resolver,
        use_opus=True,
        idle_park_seconds=0.2,
        on_billing_state=lambda frame: progress.append(frame),
    )
    progress = []

    async def run_check():
        client._loop = asyncio.get_running_loop()
        client._send_queue = asyncio.Queue(maxsize=64)
        loop_task = asyncio.create_task(client._run_loop())

        # Wait past idle_park_seconds (0.2s) so Task 1 parks cleanly without closing WS
        await asyncio.sleep(0.45)

        # Multiplexed LLM frame while parked still goes over the open WS
        client.send_text('{"type":"llm.ping"}')
        await asyncio.sleep(0.05)

        # User speaks after being parked: 80ms of PCM16 16kHz -> wakes with fresh run-task + Ogg OpusHead
        pcm = b"\x01\x02" * 1280
        client.send(pcm)
        await asyncio.sleep(0.1)

        # VRChat mute (pause) & unmute (resume) also reuse the same WS
        client.pause()
        await asyncio.sleep(0.08)
        client.resume()
        client.send(pcm)
        await asyncio.sleep(0.1)

        client._stop_event.set()
        client._enqueue_nowait(("__STOP__", None))
        await asyncio.wait_for(loop_task, timeout=2.0)

    asyncio.run(run_check())
    assert errors == []
    assert resolver_count == 1
    assert connect_count == 1
    # First utterance sends 80ms plus a 40ms Opus tail on pause.
    assert progress[0]["sent_seconds"] == 0.08
    assert progress[1]["sent_seconds"] == 0.12
    assert progress[-1] == {
        "type": "local.progress", "session_id": "sess_park_1", "sent_seconds": 0.24, "closed": True,
    }

    text_actions = [
        json.loads(f).get("header", {}).get("action")
        for f in sent_frames
        if isinstance(f, str) and "header" in json.loads(f)
    ]
    assert text_actions.count("run-task") == 3
    assert text_actions.count("finish-task") >= 2
    assert '{"type":"llm.ping"}' in sent_frames
    # Each wake emits a fresh Ogg Opus stream starting with OpusHead
    opus_head_frames = [f for f in sent_frames if isinstance(f, (bytes, bytearray)) and b"OpusHead" in f]
    assert len(opus_head_frames) == 2
    assert len(results) >= 2


def test_qwen_direct_byok_idle_park_enters_standby_and_preserves_wake_audio(monkeypatch):
    from realtime_subtitle.speak import qwen_asr_client as qmod

    connect_count = 0
    audio_per_conn = []

    class FakeDirectWs:
        def __init__(self, idx):
            self._idx = idx
            self._incoming: asyncio.Queue = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, payload):
            if isinstance(payload, str):
                msg = json.loads(payload)
                hdr = msg.get("header") or {}
                if hdr.get("action") == "run-task":
                    await self._incoming.put(json.dumps({"header": {"event": "task-started", "task_id": hdr.get("task_id")}, "payload": {}}))
                elif hdr.get("action") == "finish-task":
                    await self._incoming.put(json.dumps({"header": {"event": "task-finished", "task_id": hdr.get("task_id")}, "payload": {}}))
            else:
                audio_per_conn[self._idx].append(bytes(payload))

        def __aiter__(self):
            return self

        async def __anext__(self):
            item = await self._incoming.get()
            if item is None:
                raise StopAsyncIteration
            return item

    def fake_connect(url, **kwargs):
        nonlocal connect_count
        idx = connect_count
        connect_count += 1
        audio_per_conn.append([])
        return FakeDirectWs(idx)

    monkeypatch.setattr(qmod.websockets, "connect", fake_connect)

    errors = []
    client = QwenAudio3WsClient(
        on_result=lambda text, is_final, raw: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        endpoint_resolver=lambda run_id: qmod.QwenEndpointInfo(
            url="wss://dashscope.aliyuncs.com/api-ws/v1/inference",
            headers={"Authorization": "Bearer sk-test"},
            session_id=None,
            hosted=False,
        ),
        use_opus=False,
        idle_park_seconds=0.15,
    )

    async def run_check():
        client._loop = asyncio.get_running_loop()
        client._send_queue = asyncio.Queue(maxsize=64)
        loop_task = asyncio.create_task(client._run_loop())

        # Wait past idle_park_seconds -> connection 0 closes cleanly into standby
        await asyncio.sleep(0.4)
        assert connect_count == 1

        # Speak while in standby -> reconnects (connection 1) and preserves waking audio
        wake_pcm = b"\x05\x06" * 640
        client.send(wake_pcm)
        await asyncio.sleep(0.15)
        assert connect_count == 2
        assert wake_pcm in audio_per_conn[1]

        client._stop_event.set()
        client._enqueue_nowait(("__STOP__", None))
        await asyncio.wait_for(loop_task, timeout=2.0)

    asyncio.run(run_check())
    assert errors == []


def test_speak_session_parses_canonical_billing_state_frame():
    """Canonical relay billing.state frames carry stt_credits and llm_credits at top level."""
    from realtime_subtitle.speak.speak_session import SpeakSession

    emitted = []

    async def broadcast(payload):
        emitted.append(payload)

    async def run_check():
        session = SpeakSession(broadcast)
        session.loop = asyncio.get_running_loop()
        session._on_speak_billing_state({
            "type": "billing.state",
            "duration_seconds": 18.68,
            "stt_credits": 9.34,
            "stt_prepaid_credits": 9.34,
            "llm_credits": 5.3244,
            "llm_prepaid_credits": 5.3244,
            "llm_subscription_credits": 0,
            "final": False,
        })
        await asyncio.sleep(0.05)
        assert session._session_stt_credits == 9.34
        assert session._session_llm_credits == 5.3244
        assert abs(session._session_billed_credits - 14.6644) < 1e-6

    asyncio.run(run_check())
    assert len(emitted) == 1
    assert emitted[0]["type"] == "speak_billing_state"
    assert emitted[0]["stt_credits"] == 9.34
    assert emitted[0]["llm_credits"] == 5.3244
    assert emitted[0]["total_credits"] == 14.6644
    assert emitted[0]["stream"]["stt_prepaid_credits"] == 9.34
    assert emitted[0]["stream"]["llm_prepaid_credits"] == 5.3244


def test_mic_gate_sink_pads_clean_silence_and_stops_early_on_final():
    """After tail protection, _MicMeterAndGateSink feeds clean zero silence so room noise cannot stall DashScope VAD."""
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    class _StubVad:
        def probability(self, frame, sample_rate):
            assert sample_rate == 16000
            return 0.85 if float(np.abs(frame).mean()) > 0.05 else 0.05

        def reset_states(self):
            pass

    forwarded = []
    gate_closed = []
    sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=lambda _lvl: None,
        on_gate_closed=lambda: gate_closed.append(True),
        vad_gate_enabled=True,
        vad_threshold=0.5,
        tail_protection_ms=200,
        final_silence_s=0.8,
        sample_rate=16000,
        vad_detector=_StubVad(),
    )

    loud = (np.full(1024, 6000, dtype=np.int16)).tobytes()
    quiet_noise = (np.full(1024, 150, dtype=np.int16)).tobytes()

    sink.send(loud)
    assert sink.in_speech is True
    # Feed 2.5 seconds of quiet room noise; first >=350ms stays raw, remainder becomes clean zeros, then gate closes.
    for _ in range(40):
        sink.send(quiet_noise)

    assert sink.in_speech is False
    assert len(gate_closed) == 1
    assert any(chunk == quiet_noise for chunk in forwarded[1:])
    assert any(chunk == b"\x00" * len(quiet_noise) for chunk in forwarded[1:])

    # Verify mark_utterance_finalized immediately cuts off remaining tail silence.
    forwarded.clear()
    sink.send(loud)
    sink.send(quiet_noise)
    assert sink.in_speech is True
    sink.mark_utterance_finalized()
    assert sink.in_speech is False
    before = len(forwarded)
    sink.send(quiet_noise)
    assert len(forwarded) == before


def test_mic_gate_sink_uses_real_firered_vad_not_rms():
    """Real FireRedStreamVAD rejects constant DC offset despite high RMS."""
    import numpy as np
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    forwarded = []
    sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=lambda _lvl: None,
        vad_gate_enabled=True,
        vad_threshold=0.5,
        sample_rate=16000,
    )
    assert sink.preload_vad() is True
    dc_loud = (np.full(1024, 6000, dtype=np.int16)).tobytes()
    for _ in range(5):
        sink.send(dc_loud)
    assert sink.in_speech is False
    assert forwarded == []


def test_mic_gate_sink_falls_back_to_rms_when_firered_unavailable(monkeypatch):
    """If FireRedVAD cannot initialize, _MicMeterAndGateSink falls back to RMS thresholding."""
    import numpy as np
    from realtime_subtitle.local_inference import vad_processor
    from realtime_subtitle.speak.speak_session import _MicMeterAndGateSink

    def _boom(*_args, **_kwargs):
        raise RuntimeError("missing onnx")

    monkeypatch.setattr(vad_processor, "FireRedStreamVAD", _boom)

    forwarded = []
    sink = _MicMeterAndGateSink(
        forwarded.append,
        on_level=lambda _lvl: None,
        vad_gate_enabled=True,
        vad_threshold=0.5,
        sample_rate=16000,
    )
    assert sink.preload_vad() is False
    loud = (np.full(1024, 6000, dtype=np.int16)).tobytes()
    sink.send(loud)
    assert sink.in_speech is True
    assert forwarded == [loud]


def test_speak_session_watchdog_flushes_and_finalizes_stuck_partial():
    """A stuck partial invokes flush_utterance and falls back to local finalization without staying blue/speaking."""
    from realtime_subtitle.speak.speak_session import SpeakSession
    from realtime_subtitle.speak.translator import SpeakTranslationResult

    emitted = []
    flushes = []

    class _DummyAsr:
        def flush_utterance(self):
            flushes.append(True)

    class _DummyTranslator:
        async def translate(self, text, **kwargs):
            return SpeakTranslationResult(f"TR:{text}", kwargs.get("is_partial", False), "dummy")

        def reset_sentence(self):
            pass

        async def close(self):
            pass

    class _DummyOsc:
        def set_typing_sync(self, _v):
            pass

        def add_speak_lines_and_send(self, *args, **kwargs):
            return True

    async def broadcast(payload):
        emitted.append(payload)

    async def run_check():
        session = SpeakSession(broadcast, osc_mgr=_DummyOsc())
        session.loop = asyncio.get_running_loop()
        session._running = True
        session._asr_client = _DummyAsr()
        session._translator = _DummyTranslator()
        session.config.mode = "translate"
        session.config.target_language = "ja"
        session._partial_flush_gate_delay_s = 0.08
        session._partial_flush_idle_delay_s = 0.08
        session._partial_flush_grace_s = 0.12

        await session._process_asr_result("就纯是一个钢笔的名字", False, {"language": "zh"}, session._session_generation)
        assert session._state == "speaking"

        # Wait past flush delay + grace period -> should flush_utterance and finalize cleanly.
        await asyncio.sleep(0.45)
        assert flushes == [True]
        assert session._state == "listening"
        assert session._current_utterance_id is None
        finals = [p for p in emitted if p.get("type") == "speak_update" and p.get("is_final")]
        assert len(finals) == 1
        assert finals[0]["source"] == "就纯是一个钢笔的名字"
        assert finals[0]["translation"] == "TR:就纯是一个钢笔的名字"

    asyncio.run(run_check())


def test_speak_session_mute_finalizes_visible_partial_instead_of_leaving_blue():
    """Toggling VRChat mute while a partial is visible finalizes it cleanly rather than stranding it non-final."""
    from realtime_subtitle.speak.speak_session import SpeakSession

    emitted = []

    class _DummyOsc:
        def set_typing_sync(self, _v):
            pass

        def add_speak_lines_and_send(self, *args, **kwargs):
            return True

    async def broadcast(payload):
        emitted.append(payload)

    async def run_check():
        session = SpeakSession(broadcast, osc_mgr=_DummyOsc())
        session.loop = asyncio.get_running_loop()
        session._running = True
        session.config.mode = "asr_only"
        await session._process_asr_result("就纯是一个名字", False, {"language": "zh"}, session._session_generation)
        uid = session._current_utterance_id
        assert uid is not None
        session._apply_vrchat_mute(True)
        await asyncio.sleep(0.08)
        assert session._state == "muted"
        finals = [p for p in emitted if p.get("type") == "speak_update" and p.get("utterance_id") == uid and p.get("is_final")]
        assert len(finals) == 1
        assert finals[0]["source"] == "就纯是一个名字"

    asyncio.run(run_check())


def test_qwen_resolve_endpoint_402_maps_to_billing_exhausted():
    errors = []

    def fail_402(_run_id):
        raise RuntimeError('Relay connection request failed (402): {"detail":"Insufficient credits","relay_close_code":4001}')

    client = QwenAudio3WsClient(
        on_result=lambda t, f, r: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        endpoint_resolver=fail_402,
    )
    asyncio.run(client._run_loop())
    assert len(errors) == 1
    assert errors[0][0] == "billing_exhausted"


def test_speak_session_deduplicates_late_qwen_final_and_skips_watchdog_for_gemini():
    emitted = []
    typing_calls = []

    class _DummyOsc:
        def set_typing_sync(self, v):
            typing_calls.append(bool(v))

        def add_speak_lines_and_send(self, *args, **kwargs):
            return True

    async def broadcast(payload):
        emitted.append(payload)

    async def run_check():
        # 1. Late Qwen final after local fallback must NOT duplicate utterance or OSC.
        session = SpeakSession(broadcast, osc_mgr=_DummyOsc())
        session.loop = asyncio.get_running_loop()
        session._running = True
        session.config.asr_provider = "qwen"
        session.config.mode = "asr_only"
        session._partial_flush_gate_delay_s = 0.05
        session._partial_flush_idle_delay_s = 0.05
        session._partial_flush_grace_s = 0.05

        await session._process_asr_result("迟到的定稿测试", False, {"language": "zh", "task_id": "t-late"}, session._session_generation)
        await asyncio.sleep(0.25)
        finals_before = [p for p in emitted if p.get("type") == "speak_update" and p.get("is_final")]
        assert len(finals_before) == 1

        # Late upstream final arrives for the same task_id & text -> must be suppressed.
        await session._process_asr_result("迟到的定稿测试", True, {"language": "zh", "task_id": "t-late"}, session._session_generation)
        finals_after = [p for p in emitted if p.get("type") == "speak_update" and p.get("is_final")]
        assert len(finals_after) == 1

        # 2. Gemini provider must NOT schedule Qwen's partial flush watchdog.
        gem_session = SpeakSession(broadcast, osc_mgr=_DummyOsc())
        gem_session.loop = asyncio.get_running_loop()
        gem_session._running = True
        gem_session.config.asr_provider = "gemini"
        gem_session.config.mode = "asr_only"
        await gem_session._process_asr_result("Gemini partial", False, {"language": "en"}, gem_session._session_generation)
        assert gem_session._partial_flush_task is None

        # 3. Mute releases typing indicator and billing accumulates across reconnect session_ids.
        session._on_speak_billing_state({"session_id": "sess-1", "stt_credits": 2.0, "llm_credits": 1.0})
        session._on_speak_billing_state({"session_id": "sess-2", "stt_credits": 0.5, "llm_credits": 0.25})
        assert session._session_stt_credits == pytest.approx(2.5)
        assert session._session_llm_credits == pytest.approx(1.25)
        assert session._session_billed_credits == pytest.approx(3.75)

        await session._process_asr_result("静音打字测试", False, {"language": "zh", "task_id": "t-mute"}, session._session_generation)
        typing_calls.clear()
        session._apply_vrchat_mute(True)
        assert False in typing_calls

    asyncio.run(run_check())


@pytest.mark.asyncio
async def test_qwen_speak_syncs_relay_mode_and_rebuilds_hosted_transport(monkeypatch):
    from unittest.mock import MagicMock
    from realtime_subtitle.hosted.hosted_llm import HostedLlmTransport
    from realtime_subtitle.speak import speak_session as speak_mod

    monkeypatch.setattr(config, "RELAY_MODE", False)
    monkeypatch.setattr(speak_mod, "AudioStreamer", MagicMock())
    monkeypatch.setattr(speak_mod.QwenAudio3WsClient, "start", lambda self, loop=None: None)
    monkeypatch.setattr(speak_mod.QwenAudio3WsClient, "stop", lambda self: None)

    broadcasts = []

    async def broadcast(frame):
        broadcasts.append(frame)

    session = SpeakSession(broadcast, osc_mgr=MagicMock())
    try:
        await session.apply_config({"enabled": True, "asr_provider": "qwen", "mode": "translate"})
        assert session._running is True
        assert session._qwen_transport is None
        assert session._translator._hosted_transport is None
        assert session._asr_client._transport is None
        assert session._session_relay_mode is False

        # Flipping to hosted mode and syncing restarts Qwen with a HostedLlmTransport
        # wired to both the translators and the ASR client.
        monkeypatch.setattr(config, "RELAY_MODE", True)
        assert await session.sync_relay_mode() is True
        assert isinstance(session._qwen_transport, HostedLlmTransport)
        assert session._translator._hosted_transport is session._qwen_transport
        assert session._secondary_translator._hosted_transport is session._qwen_transport
        assert session._asr_client._transport is session._qwen_transport
        assert session._session_relay_mode is True

        # Calling again with unchanged RELAY_MODE is a no-op.
        prev_transport = session._qwen_transport
        assert await session.sync_relay_mode() is False
        assert session._qwen_transport is prev_transport

        monkeypatch.setenv("SPEAK_QWEN_ASR_MODEL", "byok-only")
        await session.apply_config({"mode": "asr_only"})
        assert session._asr_client._transport is None
        await session.apply_config({"mode": "translate"})
        assert session._asr_client._model == "qwen-audio-3.1-asr-flash-streaming"
        assert session._asr_client._transport is session._qwen_transport
        assert session._qwen_transport is not None and session._qwen_transport is not prev_transport

        # Switching back to direct mode clears the hosted transport.
        monkeypatch.setattr(config, "RELAY_MODE", False)
        assert await session.sync_relay_mode() is True
        assert session._qwen_transport is None
        assert session._translator._hosted_transport is None
        assert session._asr_client._transport is None

        # _ensure_translators_locked alone also detects RELAY_MODE changes for cloud/qwen.
        monkeypatch.setattr(config, "RELAY_MODE", True)
        async with session._lifecycle_lock:
            await session._ensure_translators_locked()
        assert isinstance(session._qwen_transport, HostedLlmTransport)
        assert session._translator._hosted_transport is session._qwen_transport
    finally:
        await session.stop()


@pytest.mark.asyncio
async def test_local_hybrid_speak_tears_down_hosted_transport_when_relay_turns_off(monkeypatch):
    from unittest.mock import MagicMock
    from realtime_subtitle.hosted.hosted_llm import HostedLlmTransport
    from realtime_subtitle.speak import speak_session as speak_mod

    class _FakeMT:
        def reset_sentence(self):
            pass

        async def close(self):
            pass

    monkeypatch.setattr(config, "RELAY_MODE", True)
    monkeypatch.setattr(config, "is_llm_refine_available", lambda: True)
    monkeypatch.setattr(speak_mod, "LocalSpeakTranslator", _FakeMT)

    session = SpeakSession(lambda _f: None, osc_mgr=MagicMock())
    session.config.enabled = True
    session.config.asr_provider = "local"
    session.config.mode = "translate"
    session.config.local_translation_mode = "hybrid"
    session._running = True
    session._session_relay_mode = True
    try:
        async with session._lifecycle_lock:
            await session._ensure_translators_locked()
        mt = session._translator
        assert isinstance(session._local_llm_transport, HostedLlmTransport)
        assert session._local_llm_translator._hosted_transport is session._local_llm_transport

        monkeypatch.setattr(config, "RELAY_MODE", False)
        assert await session.sync_relay_mode() is True
        assert session._translator is mt
        assert session._local_llm_transport is None
        assert session._local_llm_translator._hosted_transport is None
    finally:
        async with session._lifecycle_lock:
            await session._close_translators_locked()
        session._running = False


@pytest.mark.asyncio
async def test_provider_manager_apply_provider_syncs_speak_relay_mode(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    import server as server_mod

    prev_relay = config.RELAY_MODE
    prev_token = config.RELAY_TOKEN
    prev_provider = config.TRANSLATION_PROVIDER
    try:
        monkeypatch.setattr(config, "RELAY_MODE", False)
        monkeypatch.setattr(config, "RELAY_AVAILABLE", True)

        pm = server_mod.ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
        pm.web_server = MagicMock()
        pm.web_server.session = None
        pm.web_server.listen_enabled = False
        pm.web_server._global_paused = False
        pm.web_server.speak_session = MagicMock()
        pm.web_server.speak_session.sync_relay_mode = AsyncMock(return_value=True)
        monkeypatch.setattr(pm, "_sync_ipc", AsyncMock())

        observed = []

        async def _check_relay():
            observed.append(bool(config.RELAY_MODE))
            return True

        pm.web_server.speak_session.sync_relay_mode.side_effect = _check_relay

        await pm.apply_provider("soniox", mode="relay", relay_token="ss_test", start_paused=True)
        assert observed == [True]
        previous_epoch = pm.relay_epoch
        pm.web_server.speak_session.stop = AsyncMock(return_value=False)
        pm.web_server.session = None
        assert not await pm.replace_relay_token("ss_test_2")
        assert pm.relay_token == "ss_test"
        pm.web_server.speak_session.stop = AsyncMock(return_value=True)
        assert await pm.replace_relay_token("ss_test_2")
        pm.web_server.speak_session.stop.assert_awaited_once()
        assert config.RELAY_TOKEN == "ss_test_2"
        pm.web_server.session = None
        await pm.apply_provider("soniox", mode="relay", relay_token="", start_paused=True)
        assert pm.web_server.speak_session.stop.await_count == 2
        assert not config.RELAY_TOKEN
        assert not await pm.replace_relay_token("ss_test", expected_epoch=previous_epoch)
        assert not config.RELAY_TOKEN
    finally:
        config.set_relay_mode(prev_relay)
        config.set_relay_token(prev_token)
        config.set_active_provider(prev_provider)


@pytest.mark.asyncio
async def test_hosted_deepseek_translator_never_reads_local_llm_env(monkeypatch):
    from unittest.mock import AsyncMock
    from realtime_subtitle.speak import translator as tr_mod

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setattr(
        tr_mod,
        "resolve_speak_cloud_llm_config",
        lambda: (_ for _ in ()).throw(AssertionError("hosted translator must not read local LLM config")),
    )

    transport = AsyncMock()
    transport.chat.return_value = "Hello"
    tr = tr_mod.DeepSeekStreamingTranslator(hosted_transport=transport)
    assert tr.api_key == ""
    assert tr.base_url == ""
    assert tr.model == ""
    res = await tr.translate("你好", source_language="zh", target_language="en", is_partial=False)
    assert res.text == "Hello"
    assert res.error is None
    transport.chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_setup_handler_relay_refreshes_hosted_llm_before_restoring_speak(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from realtime_subtitle.web import web_server as web_mod

    monkeypatch.setattr(config, "RELAY_AVAILABLE", True)
    ws_srv = WebServer(MagicMock(), MagicMock())
    order = []

    async def fake_validate(_token):
        return True, None, {}, False

    async def fake_apply_provider(*args, **kwargs):
        order.append("apply_provider")
        return {"started": True, "setup_required": False, "downgraded_two_way": False}

    async def fake_refresh():
        order.append("refresh_hosted_llm")

    async def fake_restore():
        order.append("restore_speak")
        return True

    manager = MagicMock()
    manager.boot_id = "boot-1"
    manager.provider = "soniox"
    manager.mode = "relay"
    manager.relay_token = "ss_valid"
    manager.translation_mode = "one_way"
    manager.setup_required = False
    manager.apply_provider = AsyncMock(side_effect=fake_apply_provider)
    ws_srv.provider_manager = manager
    ws_srv._is_loopback_request = lambda _req: True
    ws_srv._validate_relay_token = AsyncMock(side_effect=fake_validate)
    ws_srv._refresh_hosted_llm_config = AsyncMock(side_effect=fake_refresh)
    ws_srv.restore_saved_speak_if_needed = AsyncMock(side_effect=fake_restore)

    req = MagicMock()
    req.json = AsyncMock(return_value={
        "provider": "soniox",
        "mode": "relay",
        "token": "ss_valid",
        "startup": True,
    })

    resp = await ws_srv.setup_handler(req)
    assert resp.status == 200
    assert order == ["apply_provider", "refresh_hosted_llm", "restore_speak"]




@pytest.mark.asyncio
async def test_fatal_speak_error_publishes_stopped_state(monkeypatch):
    from unittest.mock import MagicMock
    from realtime_subtitle.speak import speak_session as speak_mod

    monkeypatch.setattr(speak_mod, "AudioStreamer", MagicMock())
    monkeypatch.setattr(QwenAudio3WsClient, "start", lambda self, loop=None: None)
    stopped = asyncio.Event()

    async def broadcast(frame):
        if frame["type"] == "speak_status" and not frame["enabled"]:
            stopped.set()

    session = SpeakSession(broadcast, osc_mgr=MagicMock())
    await session.apply_config({"enabled": True, "asr_provider": "qwen", "mode": "asr_only"})
    assert session._running
    session._on_qwen_asr_error("billing_exhausted", "test")
    await asyncio.wait_for(stopped.wait(), 2)
    assert not session.config.enabled and not session._running
