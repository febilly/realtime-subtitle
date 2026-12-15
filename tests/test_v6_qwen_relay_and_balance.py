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

    def fake_relay_connect_info(provider=None, model=None, run_id=None, warmup=False):
        called["provider"] = provider
        called["model"] = model
        called["run_id"] = run_id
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
        if method == "GET" and path == "/billing/summary":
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
    )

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

