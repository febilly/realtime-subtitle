import json

from realtime_subtitle.core.soniox_key_setup import soniox_auth_headers, validate_soniox_api_key


class _AcceptedWebSocket:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def send(self, payload):
        self.payload = payload

    def recv(self, timeout=None):
        raise TimeoutError()


class _RejectedWebSocket(_AcceptedWebSocket):
    def recv(self, timeout=None):
        return json.dumps({"error_code": "unauthorized", "error_message": "bad key"})


def test_validate_soniox_api_key_accepts_quiet_open_stream():
    calls = []
    sockets = []

    def connect(url, **kwargs):
        calls.append((url, kwargs))
        ws = _AcceptedWebSocket()
        sockets.append(ws)
        return ws

    ok, error = validate_soniox_api_key("test-key", "wss://example.invalid", connect_func=connect)

    assert ok is True
    assert error is None
    assert calls == [
        ("wss://example.invalid", {"additional_headers": {"Authorization": "Bearer test-key"}}),
    ]
    # The key goes only in the handshake; Soniox rejects a start-frame-only key
    # from 2027-01-15 and a different start-frame key with 400.
    start_frame = json.loads(sockets[0].payload)
    assert "api_key" not in start_frame
    assert "test-key" not in sockets[0].payload


def test_validate_soniox_api_key_rejects_error_response():
    ok, error = validate_soniox_api_key(
        "bad-key",
        "wss://example.invalid",
        connect_func=lambda url, **kwargs: _RejectedWebSocket(),
    )

    assert ok is False
    assert error == "bad key"


def test_soniox_auth_headers_strips_whitespace():
    assert soniox_auth_headers("  snx_temp_abc\n") == {"Authorization": "Bearer snx_temp_abc"}
