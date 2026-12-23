import asyncio
import importlib.util
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from module_stubs import monkeypatch_module
import realtime_subtitle.sessions.stream_session_runtime as runtime
from server import ProviderManager


class _FakeWs:
    def __init__(self, index: int = 1):
        self.index = index
        self.relay_session_id = f"sid-{index}"
        self.close_reasons: list[str] = []
        self.closed = threading.Event()

    def send(self, _data):
        pass

    def finalize(self):
        pass

    def recv(self, timeout=None):
        if self.closed.wait(timeout=timeout or 0.05):
            raise Exception("closed")
        raise TimeoutError("timeout")

    def close(self, reason="stream_close"):
        self.close_reasons.append(reason)
        self.closed.set()


class _FakeRouter:
    def __init__(self, *_args, **_kwargs):
        self.targets = []
        self.closed = False
        self._sleep_ready = False
        self._wake_ready = False

    def set_target(self, ws):
        self.targets.append(ws)
        return True

    def clear_target(self, _ws):
        return True

    def switch_target(self, _ws, expected_current=None):
        return True

    def close(self):
        self.closed = True

    def reset_sleep_tracking(self):
        pass

    def set_idle_timeout_seconds(self, _seconds):
        pass

    def sleep_ready(self):
        return self._sleep_ready

    def wake_ready(self):
        return self._wake_ready

    def enter_sleep_buffering(self, _ws):
        self._sleep_ready = False
        return True

    def sleep_confirmed_silence_seconds(self):
        return 30.0

    def buffered_count(self):
        return 0

    def silence_ready(self, min_observed_at=None):
        return False


def _make_settings():
    return runtime.StreamRuntimeSettings(
        provider_name="Gemini",
        key_thread_prefix="gemini-key",
        finalize_thread_prefix="gemini-finalize-",
        recv_timeout_seconds=0.05,
        audio_buffer_chunks=10,
        silence_hold_seconds=0.5,
        rollover_vad_threshold=0.01,
        sleep_idle_seconds=30.0,
        sleep_pre_roll_seconds=0.45,
        sleep_speech_grace_seconds=0.45,
        sleep_speech_window_seconds=0.9,
        sleep_vad_threshold=0.01,
        sleep_wake_speech_seconds=0.65,
        sleep_wake_speech_window_seconds=0.9,
        sleep_wake_vad_threshold=0.01,
    )


def _make_fake_session(broadcast=None):
    events = []

    class _Session:
        sample_rate = 16000
        chunk_size = 1600
        broadcast_callback = broadcast or AsyncMock()
        stop_event = None
        thread = None
        ws = None
        last_sent_count = 0
        last_disconnect_payload = None
        _relay_session_active = False
        _active_relay_session_id = None
        _active_relay_billing_factor = 1.0

        def __init__(self):
            self._stream_close_lock = threading.Lock()
            self.audio_started = 0
            self.audio_stopped = 0
            self.relay_notifications = []
            self.became_active = 0
            self.became_inactive = 0

        def _stream_rollover_seconds(self):
            return None

        def _sleep_idle_seconds(self):
            return 30.0

        def _attach_relay_feature_usage(self, _ws):
            pass

        def _detach_relay_feature_usage(self, _ws=None):
            pass

        def _notify_relay_session(self, _loop, event_type, **_kwargs):
            self.relay_notifications.append(event_type)

        def _notify_relay_stream_event(self, _loop, _event_type, _stream, **_kwargs):
            pass

        def _start_audio_streamer(self, _router):
            self.audio_started += 1

        def _stop_audio_streamer(self):
            self.audio_stopped += 1

        def _on_stream_became_active(self):
            self.became_active += 1

        def _on_stream_became_inactive(self):
            self.became_inactive += 1

        def _fetch_api_key_for_next_stream(self, current_key):
            return current_key

        def _finalize_stream_before_rollover(self, _ws, _tokens, sent_count, _loop):
            return sent_count

        def _handle_relay_control_frame(self, _res, _loop):
            return False

    return _Session(), events


def test_stop_during_open_stream_skips_audio_and_session_connected():
    session, _ = _make_fake_session()
    stop_event = threading.Event()
    session.stop_event = stop_event
    opened_ws = _FakeWs(1)
    ws_seen_while_open = {}

    def open_stream(_api_key, index, _audio_format, _translation, _target_lang):
        ws_seen_while_open["session_ws"] = session.ws
        # Simulate stop() arriving while connect_live() is still in flight.
        stop_event.set()
        return runtime.StreamState(
            ws=opened_ws,
            index=index,
            api_key="k",
            started_at=time.monotonic(),
            all_final_tokens=[],
        )

    hooks = runtime.StreamSessionHooks(
        open_stream=open_stream,
        close_stream=lambda stream, reason="stream_close": stream.ws.close(reason),
        process_response=lambda _res, _tokens, sent, _loop: (sent, False, None),
        adjust_receive_timeout=lambda t: t,
        on_receive_timeout=lambda: None,
        should_rollover_finished=lambda *_args: False,
        finished_rollover_description=lambda _r: "",
    )

    runtime.run_stream_session(
        session,
        "k",
        "pcm_s16le",
        "one_way",
        "zh",
        object(),
        settings=_make_settings(),
        hooks=hooks,
        audio_router_factory=_FakeRouter,
        stop_event=stop_event,
    )

    assert ws_seen_while_open["session_ws"] is None
    assert opened_ws.close_reasons == ["user_stop"]
    assert session.ws is None
    assert session.audio_started == 0
    assert session.became_active == 0
    assert "session_connected" not in session.relay_notifications
    assert session.last_disconnect_payload is None


def test_stop_before_worker_runs_does_not_lose_stop_event(monkeypatch):
    from realtime_subtitle.sessions.realtime_session_base import RealtimeSessionBase

    open_called = threading.Event()
    worker_release = threading.Event()
    worker_entered = threading.Event()

    class _MinimalSession(RealtimeSessionBase):
        PROVIDER_NAME = "Gemini"

        def _open_stream_state(self, *_args, **_kwargs):
            open_called.set()
            return runtime.StreamState(
                ws=_FakeWs(1), index=1, api_key="k", started_at=time.monotonic(), all_final_tokens=[],
            )

        def _close_ws(self, ws, reason):
            ws.close(reason)

        def _process_stream_response(self, _res, _tokens, sent, _loop):
            return sent, False, None

        def _stream_rollover_seconds(self):
            return None

        def _sleep_idle_seconds(self):
            return 30.0

        def _audio_router_factory(self):
            return _FakeRouter

        def set_translation_target_lang(self, lang):
            self.translation_target_lang = lang
            return True, "ok"

    session = _MinimalSession(MagicMock(enabled=False, log_file=None), AsyncMock())
    session._ensure_vrchat_mute_listener = lambda: None
    session._start_audio_streamer = MagicMock()
    session._stop_audio_streamer = MagicMock()

    real_run = runtime.run_stream_session

    def delayed_run(*args, **kwargs):
        worker_entered.set()
        worker_release.wait(timeout=5.0)
        return real_run(*args, **kwargs)

    import realtime_subtitle.sessions.realtime_session_base as base_mod

    monkeypatch.setattr(base_mod, "run_stream_session", delayed_run)

    assert session.start("fake-key", "pcm_s16le", "one_way", object(), translation_target_lang="zh") is True
    assert session.stop_event is not None
    assert worker_entered.wait(timeout=2.0)

    stop_done = threading.Event()

    def do_stop():
        session.stop()
        stop_done.set()

    stopper = threading.Thread(target=do_stop, daemon=True)
    stopper.start()
    time.sleep(0.1)
    assert session.stop_event.is_set() is True

    worker_release.set()
    stopper.join(timeout=3.0)
    assert stop_done.is_set()
    assert open_called.is_set() is False
    session._start_audio_streamer.assert_not_called()
    assert session.thread is None


def test_old_thread_finally_does_not_clobber_newer_run_state():
    session, _ = _make_fake_session()
    old_stop_event = threading.Event()
    old_stop_event.set()
    new_stop_event = threading.Event()
    new_ws = _FakeWs(2)
    new_thread = threading.Thread(target=lambda: None)

    session.stop_event = new_stop_event
    session.ws = new_ws
    session.thread = new_thread

    hooks = runtime.StreamSessionHooks(
        open_stream=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not open")),
        close_stream=lambda stream, reason="stream_close": stream.ws.close(reason),
        process_response=lambda _res, _tokens, sent, _loop: (sent, False, None),
        adjust_receive_timeout=lambda t: t,
        on_receive_timeout=lambda: None,
        should_rollover_finished=lambda *_args: False,
        finished_rollover_description=lambda _r: "",
    )

    runtime.run_stream_session(
        session,
        "k",
        "pcm_s16le",
        "one_way",
        "zh",
        object(),
        settings=_make_settings(),
        hooks=hooks,
        audio_router_factory=_FakeRouter,
        stop_event=old_stop_event,
    )

    assert session.stop_event is new_stop_event
    assert session.ws is new_ws
    assert session.thread is new_thread


def test_reopen_after_silence_respects_stop_event():
    session, _ = _make_fake_session()
    stop_event = threading.Event()
    session.stop_event = stop_event
    first_ws = _FakeWs(1)
    second_ws = _FakeWs(2)
    routers = []

    def make_router(*args, **kwargs):
        r = _FakeRouter(*args, **kwargs)
        r._sleep_ready = True
        r._wake_ready = True
        routers.append(r)
        return r

    calls = {"count": 0}

    def open_stream(_api_key, index, _audio_format, _translation, _target_lang):
        calls["count"] += 1
        if calls["count"] == 1:
            return runtime.StreamState(
                ws=first_ws, index=index, api_key="k", started_at=time.monotonic(), all_final_tokens=[],
            )
        # Stop arrives during wake reconnect.
        stop_event.set()
        return runtime.StreamState(
            ws=second_ws, index=index, api_key="k", started_at=time.monotonic(), all_final_tokens=[],
        )

    hooks = runtime.StreamSessionHooks(
        open_stream=open_stream,
        close_stream=lambda stream, reason="stream_close": stream.ws.close(reason),
        process_response=lambda _res, _tokens, sent, _loop: (sent, False, None),
        adjust_receive_timeout=lambda t: t,
        on_receive_timeout=lambda: None,
        should_rollover_finished=lambda *_args: False,
        finished_rollover_description=lambda _r: "",
    )

    runtime.run_stream_session(
        session,
        "k",
        "pcm_s16le",
        "one_way",
        "zh",
        object(),
        settings=_make_settings(),
        hooks=hooks,
        audio_router_factory=make_router,
        stop_event=stop_event,
    )

    assert calls["count"] == 2
    assert first_ws.close_reasons == ["silence_sleep"]
    assert second_ws.close_reasons == ["user_stop"]
    assert routers[0].targets == [first_ws]
    assert session.became_active == 1


def _get_real_config():
    spec = importlib.util.spec_from_file_location("realtime_subtitle.core.config", "realtime_subtitle/core/config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_apply_provider_returns_busy_without_mutating_state_when_old_session_does_not_stop(monkeypatch):
    cfg = _get_real_config()
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", cfg)
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.provider = "soniox"
    manager.mode = "direct"
    manager.target_lang = "zh"
    manager.ui_translation_mode = "hybrid"
    manager.loop = asyncio.get_running_loop()
    old_session = SimpleNamespace(
        get_audio_source=lambda: "system",
        get_microphone_device_id=lambda: "",
        get_output_device_id=lambda: "",
    )
    manager.web_server = SimpleNamespace(session=old_session)
    manager._sync_ipc = AsyncMock()
    manager._provider_modules = MagicMock(side_effect=AssertionError("must not construct new session"))

    with patch("realtime_subtitle.sessions.lifecycle.stop_session", new=AsyncMock(return_value=False)):
        result = await manager.apply_provider(
            "gemini",
            mode="relay",
            relay_token="tok",
            target_lang="en",
            ui_translation_mode="fast",
        )

    assert result["started"] is False
    assert result["busy"] is True
    assert manager.provider == "soniox"
    assert manager.mode == "direct"
    assert manager.target_lang == "zh"
    assert manager.ui_translation_mode == "hybrid"
    assert manager.web_server.session is old_session
    manager._provider_modules.assert_not_called()
    manager._sync_ipc.assert_not_awaited()
