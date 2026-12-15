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
