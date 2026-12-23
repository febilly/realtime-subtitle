import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from websockets.sync.server import serve

from realtime_subtitle.audio.opus_audio import FRAME_SAMPLES, RawOpusDecoder, RawOpusEncoder
from realtime_subtitle.local_inference.remote_client import (
    PROTOCOL_VERSION,
    REQUIRED_AUDIO_ENCODING,
    STREAM_SERVICE,
    RemoteSubtitleStreamClient,
    normalize_server_url,
    probe_remote_server,
    remote_readiness_error,
)


@pytest.fixture
def endpoint():
    state = SimpleNamespace(
        init_payloads=[],
        controls=[],
        binary_packets=[],
        connections=0,
        health_override=None,
    )

    def handler(ws):
        state.connections += 1
        initial = json.loads(ws.recv())
        if initial["type"] == "health":
            reply = state.health_override or {
                "type": "health_ok",
                "protocol_version": PROTOCOL_VERSION,
                "service": STREAM_SERVICE,
                "audio_encoding": REQUIRED_AUDIO_ENCODING,
                "ready": True,
                "translation_model": "hymt3-7b",
                "models": {
                    "qwen3-asr": {"ready": True},
                    "hymt2": {"ready": True},
                    "hymt3-7b": {"ready": True},
                },
            }
            ws.send(json.dumps(reply))
            return
        state.init_payloads.append(initial)
        ws.send(json.dumps({
            "type": "init_ok",
            "protocol_version": PROTOCOL_VERSION,
            "service": STREAM_SERVICE,
            "audio_encoding": REQUIRED_AUDIO_ENCODING,
            "sample_rate": 16000,
            "translation_model": "hymt3-7b",
            "model": "Hy-MT3-7B-StreamRevise-Q4_K_M",
        }))
        for raw in ws:
            if isinstance(raw, (bytes, bytearray)):
                state.binary_packets.append(bytes(raw))
                if len(state.binary_packets) == 1:
                    ws.send(json.dumps({
                        "type": "frame",
                        "frame": {
                            "type": "update",
                            "local_segments": [{
                                "id": "local-test-1",
                                "source": "Hello.",
                                "translation": "你好。",
                                "source_language": "en",
                                "target_language": "zh",
                                "order": 1.0,
                                "requires_translation": True,
                                "revision": 1,
                                "is_final": False,
                                "first_seen_at": 12.34,
                            }],
                            "local_removed_segment_ids": [],
                        },
                    }))
            else:
                msg = json.loads(raw)
                state.controls.append(msg)
                if msg.get("type") == "stop":
                    ws.send(json.dumps({
                        "type": "final_row",
                        "row": {
                            "id": "local-test-1",
                            "source": "Hello.",
                            "translation": "你好。",
                            "source_language": "en",
                            "target_language": "zh",
                            "order": 1.0,
                            "requires_translation": True,
                            "revision": 2,
                            "is_final": True,
                            "first_seen_at": 12.34,
                        },
                    }))
                    ws.send(json.dumps({"type": "stopped"}))
                    return

    with serve(handler, "127.0.0.1", 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        state.url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        try:
            yield state
        finally:
            server.shutdown()
            thread.join(3)


@pytest.mark.parametrize("value,expected", [
    ("127.0.0.1:18775", "ws://127.0.0.1:18775"),
    ("https://example.com/", "wss://example.com"),
    ("", ""),
])
def test_url_normalization(value, expected):
    assert normalize_server_url(value) == expected


@pytest.mark.parametrize("value", ["file:///tmp/model", "ws://", "ws://user:password@host", "ws://host:90000"])
def test_url_rejects_invalid_endpoints(value):
    with pytest.raises(ValueError):
        normalize_server_url(value)


def test_raw_opus_encoder_and_decoder_roundtrip():
    t = np.arange(FRAME_SAMPLES * 2, dtype=np.float32) / 16000.0
    pcm = (np.sin(2 * np.pi * 440.0 * t) * 12000.0).astype("<i2").tobytes()
    encoder = RawOpusEncoder(16000)
    decoder = RawOpusDecoder(16000)
    try:
        packets = encoder.encode(pcm)
        assert len(packets) == 2
        assert all(0 < len(pkt) < FRAME_SAMPLES * 2 for pkt in packets)
        decoded = b"".join(decoder.decode(pkt) for pkt in packets)
        assert len(decoded) == len(pcm)
    finally:
        encoder.close()
        decoder.close()


def test_probe_accepts_v2_opus_and_rejects_v1(endpoint):
    ok = probe_remote_server(endpoint.url)
    assert ok["ready"] is True
    assert ok["protocol_version"] == PROTOCOL_VERSION
    assert ok["audio_encoding"] == REQUIRED_AUDIO_ENCODING

    endpoint.health_override = {
        "type": "health_ok",
        "protocol_version": 1,
        "ready": True,
        "models": {"qwen3-asr": {"ready": True}, "hymt2": {"ready": True}},
    }
    rejected = probe_remote_server(endpoint.url)
    assert rejected["ready"] is False
    assert "protocol v2" in rejected["error"]


def test_readiness_checks_required_models_and_opus_encoding():
    status = {
        "ready": False,
        "audio_encoding": "opus",
        "translation_model": "hymt3-7b",
        "models": {"qwen3-asr": {"ready": True}, "hymt3-7b": {"ready": True}},
    }
    assert remote_readiness_error(status, translation_enabled=True) == ""
    status["models"]["hymt3-7b"]["ready"] = False
    assert remote_readiness_error(status, translation_enabled=False) == ""
    assert "hymt3-7b" in remote_readiness_error(status, translation_enabled=True)
    assert "Opus" in remote_readiness_error({**status, "audio_encoding": "pcm_s16le"}, translation_enabled=False)


def test_stream_client_sends_opus_packets_config_updates_and_drains_on_stop(endpoint):
    frames = []
    finals = []
    errors = []
    got_frame = threading.Event()

    def on_frame(frame):
        frames.append(frame)
        got_frame.set()

    client = RemoteSubtitleStreamClient(
        endpoint.url,
        init_config={
            "source_language": "auto",
            "translation": "one_way",
            "translation_target_lang": "zh",
            "translation_enabled": True,
            "machine_translation": True,
        },
        on_frame=on_frame,
        on_final=finals.append,
        on_error=errors.append,
        timeout=5.0,
        stop_timeout=5.0,
    )
    info = client.start()
    assert info["protocol_version"] == PROTOCOL_VERSION
    assert info["audio_encoding"] == REQUIRED_AUDIO_ENCODING

    # Send 1.5 Opus frames: 1 packet immediately + 1 zero-padded packet on stop().
    pcm = np.zeros(FRAME_SAMPLES + FRAME_SAMPLES // 2, dtype="<i2").tobytes()
    client.send(pcm)
    assert got_frame.wait(timeout=3.0)
    client.update_config({"machine_translation": False, "translation_target_lang": "ja"})
    client.stop()

    assert errors == []
    assert len(endpoint.init_payloads) == 1
    assert endpoint.init_payloads[0]["audio_encoding"] == "opus"
    assert len(endpoint.binary_packets) == 2

    decoder = RawOpusDecoder(16000)
    try:
        for packet in endpoint.binary_packets:
            assert len(decoder.decode(packet)) == FRAME_SAMPLES * 2
    finally:
        decoder.close()

    assert any(c.get("type") == "config_update" and c.get("translation_target_lang") == "ja" for c in endpoint.controls)
    assert endpoint.controls[-1] == {"type": "stop"}
    assert len(frames) == 1 and frames[0]["local_segments"][0]["source"] == "Hello."
    assert len(finals) == 1 and finals[0]["is_final"] is True


def test_remote_session_checks_service_without_requiring_local_models(monkeypatch):
    import realtime_subtitle.sessions.local_session as module

    monkeypatch.setattr(module, "get_all_local_models_status", Mock(side_effect=AssertionError("local models checked")))
    session = module.LocalInferenceSession(Mock(), Mock())
    session._inference_backend = "remote"
    session._server_url = "ws://127.0.0.1:18775"
    session._check_models(True)
    monkeypatch.setattr(
        "realtime_subtitle.local_inference.remote_client.probe_remote_server",
        lambda url: {"ready": True, "protocol_version": PROTOCOL_VERSION, "audio_encoding": "opus"},
    )
    session._check_models(True, prepare_remote=True)


def test_remote_session_hot_updates_config_and_stamps_client_clock():
    import realtime_subtitle.sessions.local_session as module

    published = []
    finalized = []
    updates = []

    session = module.LocalInferenceSession(Mock(), Mock())
    session._inference_backend = "remote"
    session._remote_stream = SimpleNamespace(update_config=updates.append)
    session._publish_local_frame = published.append
    session._finalize_local_row = finalized.append

    ok, _ = session.set_translation_target_lang("ja")
    assert ok is True
    assert updates[-1]["translation_target_lang"] == "ja"

    ok, mode, needs_restart = session.set_translation_mode("off")
    assert (ok, mode, needs_restart) == (True, "off", False)
    assert updates[-1]["translation_enabled"] is False
    assert updates[-1]["machine_translation"] is False

    session._on_remote_frame({
        "type": "update",
        "local_segments": [{"id": "row-1", "source": "Hi", "is_final": False, "first_seen_at": 1.0}],
        "local_removed_segment_ids": [],
    })
    stamped = published[0]["local_segments"][0]["first_seen_at"]
    assert stamped != 1.0
    session._on_remote_final({"id": "row-1", "source": "Hi", "is_final": True, "first_seen_at": 2.0})
    assert finalized[0]["first_seen_at"] == stamped


def test_remote_session_wraps_connection_refused_and_uses_remote_error_code(monkeypatch):
    import realtime_subtitle.sessions.local_session as module

    broadcasts = []

    async def broadcast(frame):
        broadcasts.append(frame)

    session = module.LocalInferenceSession(Mock(), broadcast)
    session._inference_backend = "remote"
    session._server_url = "ws://127.0.0.1:18775"
    monkeypatch.setattr(
        "realtime_subtitle.local_inference.remote_client.probe_remote_server",
        lambda url: {"ready": False, "error": "[WinError 10061] connection refused"},
    )
    with pytest.raises(RuntimeError, match=r"远程推理服务器.*127\.0\.0\.1:18775.*10061"):
        session._check_models(True, prepare_remote=True)

    async def exercise():
        session.loop = asyncio.get_running_loop()
        session._broadcast_local_error("connection refused")
        session._broadcast_local_error("relay dropped", code="relay_error")
        await asyncio.sleep(0)

    asyncio.run(exercise())
    assert broadcasts == [
        {"type": "error", "code": "local_remote_error", "message": "connection refused"},
        {"type": "error", "code": "relay_error", "message": "relay dropped"},
    ]


def test_trycloudflare_fallback_target_matches_only_wss_quick_tunnel_subdomains():
    from realtime_subtitle.local_inference.remote_client import (
        TRYCLOUDFLARE_EDGE_HOST,
        _trycloudflare_fallback_target,
    )

    assert _trycloudflare_fallback_target("wss://alpha-beta.trycloudflare.com/s/tok") == (
        TRYCLOUDFLARE_EDGE_HOST,
        "alpha-beta.trycloudflare.com",
        443,
    )
    assert _trycloudflare_fallback_target("wss://Alpha-Beta.TryCloudflare.com:8443/s/tok") == (
        TRYCLOUDFLARE_EDGE_HOST,
        "alpha-beta.trycloudflare.com",
        8443,
    )
    assert _trycloudflare_fallback_target("ws://alpha-beta.trycloudflare.com/s/tok") is None
    assert _trycloudflare_fallback_target("wss://trycloudflare.com/s/tok") is None
    assert _trycloudflare_fallback_target("wss://a.b.trycloudflare.com/s/tok") is None
    assert _trycloudflare_fallback_target("wss://example.com/s/tok") is None


def test_connect_remote_sync_falls_back_to_trycloudflare_edge_on_dns_and_proxy_errors(monkeypatch):
    import socket
    from websockets.exceptions import ProxyError
    import realtime_subtitle.local_inference.remote_client as rc

    fake_sock = Mock()
    fake_ws = object()
    connect_calls = []

    def fake_create_connection(addr, timeout=None):
        connect_calls.append(("create_connection", addr, timeout))
        return fake_sock

    def fake_sync_connect(url, **kwargs):
        connect_calls.append(("sync_connect", url, kwargs))
        if "sock" not in kwargs:
            raise socket.gaierror(11001, "getaddrinfo failed")
        return fake_ws

    monkeypatch.setattr(rc.socket, "create_connection", fake_create_connection)
    monkeypatch.setattr(rc, "sync_connect", fake_sync_connect)

    url = "wss://beach-coat.trycloudflare.com/s/tok123"
    assert rc.connect_remote_sync(url, open_timeout=7.0, close_timeout=1) is fake_ws
    assert connect_calls[0][0] == "sync_connect"
    assert connect_calls[1][0] == "create_connection"
    assert connect_calls[1][1] == ("trycloudflare.com", 443)
    assert connect_calls[2][0] == "sync_connect"
    assert connect_calls[2][1] == url
    assert connect_calls[2][2]["sock"] is fake_sock
    assert connect_calls[2][2]["server_hostname"] == "beach-coat.trycloudflare.com"

    # Also falls back on ProxyError (e.g. proxy received NXDOMAIN).
    connect_calls.clear()

    def fake_proxy_fail(url, **kwargs):
        connect_calls.append(("sync_connect", url, kwargs))
        if "sock" not in kwargs:
            raise ProxyError("proxy DNS failed")
        return fake_ws

    monkeypatch.setattr(rc, "sync_connect", fake_proxy_fail)
    assert rc.connect_remote_sync(url, open_timeout=7.0) is fake_ws
    assert len(connect_calls) == 3


def test_connect_remote_sync_preserves_primary_dns_error_when_edge_resets_unknown_tunnel(monkeypatch):
    import socket
    import realtime_subtitle.local_inference.remote_client as rc

    fake_sock = Mock()

    def fake_sync_connect(url, **kwargs):
        if "sock" not in kwargs:
            raise socket.gaierror(11001, "getaddrinfo failed")
        raise ConnectionResetError()

    monkeypatch.setattr(rc.socket, "create_connection", lambda addr, timeout=None: fake_sock)
    monkeypatch.setattr(rc, "sync_connect", fake_sync_connect)

    with pytest.raises(socket.gaierror, match="11001"):
        rc.connect_remote_sync("wss://dead-tunnel.trycloudflare.com/s/tok", open_timeout=5.0)
    fake_sock.close.assert_called_once()

    # Non-trycloudflare hosts do not trigger edge fallback.
    create_mock = Mock(side_effect=AssertionError("unexpected edge fallback"))
    monkeypatch.setattr(rc.socket, "create_connection", create_mock)
    with pytest.raises(socket.gaierror):
        rc.connect_remote_sync("wss://unknown.example.com/s/tok", open_timeout=5.0)


def test_connect_remote_async_supports_context_manager_and_await_with_edge_fallback(monkeypatch):
    import socket
    import realtime_subtitle.local_inference.remote_client as rc

    calls = []

    class FakeWs:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    def fake_async_connect(url, **kwargs):
        calls.append((url, kwargs))

        async def _connect():
            if "host" not in kwargs:
                raise socket.gaierror(11001, "getaddrinfo failed")
            return FakeWs()

        return _connect()

    monkeypatch.setattr(rc, "async_connect", fake_async_connect)

    url = "wss://beach-coat.trycloudflare.com/s/tok123"

    async def exercise():
        async with rc.connect_remote_async(url, open_timeout=6.0, ping_interval=20) as ws1:
            assert isinstance(ws1, FakeWs)
            assert ws1.closed is False
        assert ws1.closed is True

        ws2 = await rc.connect_remote_async(url, open_timeout=6.0, close_timeout=1)
        assert isinstance(ws2, FakeWs)
        assert ws2.closed is False

    asyncio.run(exercise())
    assert len(calls) == 4
    fallback_kwargs = calls[1][1]
    assert fallback_kwargs["host"] == "trycloudflare.com"
    assert fallback_kwargs["port"] == 443
    assert fallback_kwargs["server_hostname"] == "beach-coat.trycloudflare.com"
    assert fallback_kwargs["proxy"] is None
    assert fallback_kwargs["ping_interval"] == 20
