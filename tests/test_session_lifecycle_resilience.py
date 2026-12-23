import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import realtime_subtitle.core.config as config
import realtime_subtitle.web.web_server as ws_module
from realtime_subtitle.web.web_server import WebServer


class _AlwaysAliveThread:
    def is_alive(self):
        return True


class _FlakyThreadSession:
    """Simulates the run thread clearing session.thread between two reads."""

    def __init__(self):
        self.thread_reads = 0
        self.is_paused = False

    @property
    def thread(self):
        self.thread_reads += 1
        return _AlwaysAliveThread() if self.thread_reads == 1 else None


class _DrainingSession:
    """Session whose stop() returns while a previous run thread still drains."""

    def __init__(self, *, drain_seconds=0.25, start_delay=0.08):
        self.thread = None
        self.translation = "one_way"
        self.is_paused = False
        self.drain_seconds = drain_seconds
        self.start_delay = start_delay
        self.stop_calls = 0
        self.start_calls = 0
        self.start_saw_alive = None

    def stop(self):
        self.stop_calls += 1

        def drain():
            time.sleep(self.drain_seconds)
            self.thread = None

        thread = threading.Thread(target=drain, daemon=True)
        self.thread = thread
        thread.start()

    def start(self, api_key, audio_format, translation, loop, translation_target_lang=None):
        self.start_calls += 1
        thread = self.thread
        self.start_saw_alive = bool(thread is not None and thread.is_alive())
        time.sleep(self.start_delay)
        return not self.start_saw_alive

    def get_translation_target_lang(self):
        return "zh"

    def set_translation_target_lang(self, lang):
        return True, "ok"


def _make_restart_server(session):
    ws = WebServer.__new__(WebServer)
    ws.session = session
    ws.logger = MagicMock()
    ws.websocket_clients = set()
    ws.listen_enabled = True
    ws._global_paused = False
    ws.feature_packs = {"vrchat": True}
    ws.speak_session = None
    ws.provider_manager = None
    ws._fallback_lifecycle_lock = asyncio.Lock()
    ws.get_api_key = lambda: "local-on-device"
    ws.broadcast_to_clients = AsyncMock()
    return ws


def test_is_local_session_running_snapshots_thread_once(monkeypatch):
    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "local")
    session = _FlakyThreadSession()
    ws = WebServer.__new__(WebServer)
    ws.session = session

    assert ws._is_local_session_running() is True
    assert session.thread_reads == 1


@pytest.mark.asyncio
async def test_restart_waits_for_draining_thread_without_blocking_loop(monkeypatch):
    monkeypatch.setattr(ws_module.web, "json_response", lambda data, status=200: (data, status))
    session = _DrainingSession()
    ws = _make_restart_server(session)
    request = SimpleNamespace(remote="127.0.0.1", json=AsyncMock(return_value={"auto": True}))

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        data, status = await ws.restart_handler(request)
    finally:
        heartbeat_task.cancel()

    assert status == 200
    assert data["status"] == "ok"
    assert session.stop_calls == 1
    assert session.start_calls == 1
    assert session.start_saw_alive is False
    assert "ignored" not in str(data)
    assert ticks >= 5


@pytest.mark.asyncio
async def test_settings_page_serves_shell_when_initial_snapshot_fails(monkeypatch):
    monkeypatch.setattr(ws_module, "LOCK_MANUAL_CONTROLS", False)
    ws = WebServer.__new__(WebServer)
    ws._build_fast_settings_initial_data = AsyncMock(side_effect=RuntimeError("mid-restart"))
    request = SimpleNamespace(remote="127.0.0.1", host="127.0.0.1:8000", url=None)

    response = await ws.settings_page_handler(request)

    assert response.status == 200
    text = response.body.decode("utf-8")
    assert "window.__INITIAL_SETTINGS_DATA__=null;" in text


@pytest.mark.asyncio
async def test_speak_full_state_runs_off_event_loop():
    class SlowSpeak:
        def get_full_state(self):
            time.sleep(0.2)
            return {"config": {}, "status": {}}

    ws = WebServer.__new__(WebServer)
    ws.speak_session = SlowSpeak()

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        state = await ws._speak_full_state_async()
    finally:
        heartbeat_task.cancel()

    assert state == {"config": {}, "status": {}}
    assert ticks >= 5


@pytest.mark.asyncio
async def test_local_inference_status_handles_thread_race_and_offloads_model_scan(monkeypatch):
    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "local")
    monkeypatch.setattr(ws_module.web, "json_response", lambda data, status=200: (data, status))
    session = _FlakyThreadSession()
    ws = WebServer.__new__(WebServer)
    ws.session = session
    ws._local_inference_config_payload = lambda: {}

    monkeypatch.setattr(
        "realtime_subtitle.local_inference.gpu_devices.probe_gpu_devices",
        lambda refresh=False: [],
    )

    def slow_models_status():
        time.sleep(0.2)
        return {
            "asr": {"qwen3-asr": {"ready": True}},
            "translation": {},
        }

    monkeypatch.setattr(
        "realtime_subtitle.local_inference.model_manager.get_all_local_models_status",
        slow_models_status,
    )
    monkeypatch.setattr(
        "realtime_subtitle.streaming_translation.get_local_engine_runtime_status",
        lambda: {"loaded": False, "loading": False, "engines": []},
    )

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        data, status = await ws.local_inference_status_handler(SimpleNamespace(query={}))
    finally:
        heartbeat_task.cancel()

    assert status == 200
    assert data["status"] == "ok"
    assert data["runtime"]["session_running"] is True
    assert data["models"]["asr"]["qwen3-asr"]["ready"] is True
    assert session.thread_reads == 1
    assert ticks >= 5
