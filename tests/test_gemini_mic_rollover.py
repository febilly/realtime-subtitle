import json
import threading
import time
from types import SimpleNamespace

from realtime_subtitle.speak.gemini_asr_client import GeminiMicClient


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


def test_proactive_rollover_swaps_quietly_and_routes_audio():
    streams = [_FakeStream("sid-1"), _FakeStream("sid-2")]
    connected = []
    errors = []
    states = []
    billing = []

    def fake_connect():
        s = streams[len(connected)]
        connected.append(s)
        return s

    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_args: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        on_state=lambda st: states.append(st),
        on_billing_state=lambda f: billing.append(f),
        rollover_seconds=0.1,
        rollover_guard_seconds=5.0,
    )
    client._connect = fake_connect
    client.start(paused=False)
    try:
        client.send(b"before")
        deadline = time.monotonic() + 3.0
        while len(connected) < 2 or client.relay_session_id != "sid-2":
            assert time.monotonic() < deadline, "did not roll over in time"
            time.sleep(0.02)
        client.send(b"after")
        assert streams[0].sent == [b"before"]
        assert streams[1].sent == [b"after"]
        assert streams[0].closed.wait(timeout=2.0)
        assert "mic_rollover" in streams[0].close_reasons
        assert any(b.get("session_id") == "sid-1" and b.get("closed") for b in billing)
        assert errors == []
    finally:
        client.stop()


def test_proactive_rollover_waits_for_turn_then_forces_swap():
    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_args: None,
        on_error=lambda *_args: None,
        on_state=lambda *_args: None,
        rollover_seconds=10.0,
        rollover_guard_seconds=2.0,
    )
    results = []
    client._on_result = lambda *args: results.append(args)
    old_stream = _FakeStream("sid-old")
    new_stream = _FakeStream("sid-new")
    client._stream = old_stream
    client._stream_started_at = 100.0
    client._warmup_stream = new_stream
    client._source = "hello"
    client._deadline = 120.0

    # Within guard window: waits for the active turn to finish.
    assert client._maybe_swap_to_warmup(111.0) is None
    assert client._stream is old_stream
    assert results == []

    # Past guard window: flushes the active turn and forces the swap.
    assert client._maybe_swap_to_warmup(112.5) is new_stream
    assert client._stream is new_stream
    assert results and results[-1][0] == "hello" and results[-1][1] is True
    assert old_stream.closed.wait(timeout=2.0)
    assert "mic_rollover" in old_stream.close_reasons


def test_goaway_rolls_over_silently_without_error_toast():
    streams = [
        _FakeStream("sid-1", frames=[{"goAway": {}}]),
        _FakeStream("sid-2"),
    ]
    idx = {"n": 0}
    errors = []
    swapped = threading.Event()

    def fake_connect():
        s = streams[idx["n"]]
        idx["n"] += 1
        if idx["n"] == 2:
            swapped.set()
        return s

    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_args: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        on_state=lambda _st: None,
    )
    client._connect = fake_connect
    client.start(paused=False)
    try:
        assert swapped.wait(timeout=2.0)
        assert "mic_rollover" in streams[0].close_reasons
        assert errors == []
    finally:
        client.stop()


def test_transient_disconnect_reconnects_silently_and_only_toasts_after_threshold(monkeypatch):
    import realtime_subtitle.speak.gemini_asr_client as mod

    monkeypatch.setattr(mod, "_RECONNECT_BACKOFF_SECONDS", (0.01, 0.01, 0.01))

    class _FakeClosed(Exception):
        def __init__(self, code=1006, reason="abnormal closure"):
            super().__init__(reason)
            self.rcvd = SimpleNamespace(code=code, reason=reason)

    errors = []
    streams = [
        _FakeStream("sid-1", exc=_FakeClosed(1006, "drop 1")),
        _FakeStream("sid-2", exc=_FakeClosed(1006, "drop 2")),
        _FakeStream("sid-3", exc=_FakeClosed(1011, "drop 3")),
        _FakeStream("sid-4"),
    ]
    idx = {"n": 0}
    fourth_ready = threading.Event()

    def fake_connect():
        s = streams[idx["n"]]
        idx["n"] += 1
        if idx["n"] == 4:
            fourth_ready.set()
        return s

    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_args: None,
        on_error=lambda code, msg: errors.append((code, msg)),
        on_state=lambda _st: None,
    )
    client._connect = fake_connect
    client.start(paused=False)
    try:
        assert fourth_ready.wait(timeout=3.0)
        assert len(errors) == 1
        assert errors[0][0] == "gemini_stream"
        assert "1011" in errors[0][1]
    finally:
        client.stop()


def test_warmup_completed_after_stop_is_discarded_and_reported():
    entered = threading.Event()
    release = threading.Event()
    late_stream = _FakeStream("sid-late")
    billing = []

    def slow_connect():
        entered.set()
        release.wait(timeout=3.0)
        return late_stream

    client = GeminiMicClient(
        target="en",
        key_resolver=lambda: "dummy",
        on_result=lambda *_args: None,
        on_error=lambda *_args: None,
        on_state=lambda *_args: None,
        on_billing_state=lambda f: billing.append(f),
    )
    client._connect = slow_connect
    client._active.set()
    client._start_warmup()
    assert entered.wait(timeout=2.0)

    client.stop()
    release.set()
    assert late_stream.closed.wait(timeout=2.0)
    assert "mic_stop" in late_stream.close_reasons
    assert any(b.get("session_id") == "sid-late" and b.get("closed") for b in billing)
