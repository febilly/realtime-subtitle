import asyncio
import importlib
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from module_stubs import pop_module, set_module

from realtime_subtitle.sessions.usage_protection import UsageProtectionTracker


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


class _Request:
    def __init__(self, payload=None, remote="127.0.0.1"):
        self._payload = payload
        self.remote = remote

    async def json(self):
        return self._payload


def _json(response):
    return json.loads(response.text)


@pytest.fixture
def real_modules(tmp_path, monkeypatch):
    previous_config = pop_module("realtime_subtitle.core.config")
    previous_web_server = pop_module("realtime_subtitle.web.web_server")
    previous_local_store = pop_module("realtime_subtitle.core.local_store")
    try:
        config = importlib.import_module("realtime_subtitle.core.config")
        monkeypatch.setattr(config, "LOCAL_SETTINGS_FILE", str(tmp_path / "settings.json"))
        local_store = importlib.import_module("realtime_subtitle.core.local_store")
        web_server = importlib.import_module("realtime_subtitle.web.web_server")
        yield config, web_server, local_store
    finally:
        pop_module("realtime_subtitle.web.web_server")
        pop_module("realtime_subtitle.core.config")
        pop_module("realtime_subtitle.core.local_store")
        if previous_local_store is not None:
            set_module("realtime_subtitle.core.local_store", previous_local_store)
        if previous_web_server is not None:
            set_module("realtime_subtitle.web.web_server", previous_web_server)
        if previous_config is not None:
            set_module("realtime_subtitle.core.config", previous_config)


# ------------------------------------------------------------------
# UsageProtectionTracker unit tests
# ------------------------------------------------------------------


def test_tracker_accumulates_across_silence_sleep_without_resetting():
    clock = _FakeClock(0.0)
    tracker = UsageProtectionTracker(clock=clock)

    tracker.on_stream_active()
    clock.advance(600.0)  # 10 min active
    assert tracker.check_limit(max_session_seconds=1800.0, max_same_lang_seconds=None) is None

    # Silence sleep freezes total without resetting it.
    tracker.on_stream_inactive()
    clock.advance(3600.0)  # 60 min silent sleep (0 quota spent)
    assert tracker.check_limit(max_session_seconds=1800.0, max_same_lang_seconds=None) is None
    assert tracker.snapshot()["total_seconds"] == pytest.approx(600.0)

    # Waking up resumes from 10 min.
    tracker.on_stream_active()
    clock.advance(1199.0)
    assert tracker.check_limit(max_session_seconds=1800.0, max_same_lang_seconds=None) is None
    clock.advance(1.0)
    assert tracker.check_limit(max_session_seconds=1800.0, max_same_lang_seconds=None) == "max_session"
    assert tracker.check_limit(max_session_seconds=1800.0, max_same_lang_seconds=None) is None


def test_tracker_same_lang_resets_after_one_continuous_minute_without_target_lang():
    clock = _FakeClock(0.0)
    tracker = UsageProtectionTracker(clock=clock, same_lang_reset_seconds=60.0)

    tracker.on_stream_active()
    clock.advance(20.0)
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(0.0)

    # Complete sentence matching target language starts timing.
    tracker.on_sentence_completed(source_lang="zh-CN", target_lang="zh", translation_active=True)
    clock.advance(120.0)  # 2 min
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(120.0)

    # Complete sentence in a different language starts the 1-minute reset countdown
    # WITHOUT pausing the same-language timer.
    tracker.on_sentence_completed(source_lang="ja", target_lang="zh", translation_active=True)
    clock.advance(30.0)
    snap = tracker.snapshot()
    assert snap["same_lang_active"] is True
    assert snap["same_lang_seconds"] == pytest.approx(150.0)
    assert snap["diff_lang_reset_active"] is True
    assert snap["diff_lang_reset_elapsed"] == pytest.approx(30.0)

    # Another different-language sentence must NOT restart the 1-minute countdown.
    tracker.on_sentence_completed(source_lang="en", target_lang="zh", translation_active=True)
    clock.advance(29.0)  # 59s total without target language
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(179.0)

    # Crossing 60s continuous without target-language original resets timer to 0!
    clock.advance(1.0)
    snap = tracker.snapshot()
    assert snap["same_lang_active"] is False
    assert snap["same_lang_seconds"] == pytest.approx(0.0)
    assert snap["diff_lang_reset_active"] is False
    assert tracker.check_limit(max_session_seconds=None, max_same_lang_seconds=300.0) is None


def test_tracker_same_lang_original_text_cancels_one_minute_reset_countdown():
    clock = _FakeClock(0.0)
    tracker = UsageProtectionTracker(clock=clock, same_lang_reset_seconds=60.0)
    tracker.on_stream_active()

    tracker.on_sentence_completed(source_lang="zh", target_lang="zh", translation_active=True)
    clock.advance(120.0)

    # Different-language sentence starts 1-minute reset countdown.
    tracker.on_sentence_completed(source_lang="ja", target_lang="zh", translation_active=True)
    clock.advance(45.0)
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(165.0)

    # Observing target-language original text before 60s cancels the reset countdown.
    tracker.on_original_text_observed(source_lang="zh", target_lang="zh", translation_active=True)
    snap = tracker.snapshot()
    assert snap["same_lang_active"] is True
    assert snap["diff_lang_reset_active"] is False

    # Continues timing cleanly until hitting the 5-minute (300s) limit.
    clock.advance(135.0)  # 165 + 135 = 300s
    assert tracker.check_limit(max_session_seconds=None, max_same_lang_seconds=300.0) == "max_same_lang"


def test_tracker_same_lang_triggers_if_limit_hit_before_one_minute_reset():
    clock = _FakeClock(0.0)
    tracker = UsageProtectionTracker(clock=clock, same_lang_reset_seconds=60.0)
    tracker.on_stream_active()

    tracker.on_sentence_completed(source_lang="zh", target_lang="zh", translation_active=True)
    clock.advance(5.0)
    tracker.on_sentence_completed(source_lang="ja", target_lang="zh", translation_active=True)

    # With 15s test limit, hitting 15s happens 10s later (before the 60s reset).
    clock.advance(10.0)
    assert tracker.check_limit(max_session_seconds=None, max_same_lang_seconds=15.0) == "max_same_lang"


def test_tracker_same_lang_only_active_when_translation_enabled():
    clock = _FakeClock(0.0)
    tracker = UsageProtectionTracker(clock=clock)
    tracker.on_stream_active()

    # Translation disabled -> completing a sentence does not start same-lang timing.
    tracker.on_sentence_completed(source_lang="zh", target_lang="zh", translation_active=False)
    clock.advance(1000.0)
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(0.0)
    assert tracker.check_limit(max_session_seconds=None, max_same_lang_seconds=15.0) is None

    # Enable, start timing, then disable translation -> resets immediately.
    tracker.on_sentence_completed(source_lang="zh", target_lang="zh", translation_active=True)
    clock.advance(10.0)
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(10.0)
    tracker.on_translation_config_changed(translation_active=False)
    assert tracker.snapshot()["same_lang_seconds"] == pytest.approx(0.0)
    assert tracker.snapshot()["same_lang_active"] is False


def test_tracker_unlimited_never_triggers_and_reset_clears_state():
    clock = _FakeClock(0.0)
    tracker = UsageProtectionTracker(clock=clock)
    tracker.on_stream_active()
    tracker.on_sentence_completed(source_lang="zh", target_lang="zh", translation_active=True)
    clock.advance(100000.0)

    assert tracker.check_limit(max_session_seconds=0, max_same_lang_seconds=0) is None
    assert tracker.seconds_until_next_limit(max_session_seconds=0, max_same_lang_seconds=0) is None

    tracker.reset()
    snap = tracker.snapshot()
    assert snap["total_seconds"] == 0.0
    assert snap["same_lang_seconds"] == 0.0
    assert snap["same_lang_active"] is False
    assert snap["active"] is False


# ------------------------------------------------------------------
# Config validation & WebServer API tests
# ------------------------------------------------------------------


def test_config_validation_and_snapping(real_modules):
    config, _web_server, _local_store = real_modules
    assert config.SONIOX_MAX_SESSION_DEFAULT_SECONDS == 180 * 60
    assert config.SONIOX_MAX_SAME_LANG_DEFAULT_SECONDS == 30 * 60
    assert config.SONIOX_USAGE_LIMIT_TEST_SECONDS == 15

    assert config.SONIOX_MAX_SESSION_MIN_MINUTES == 5
    assert config.SONIOX_MAX_SAME_LANG_MIN_MINUTES == 5
    assert config.validate_soniox_usage_limit_seconds(0) == 0
    assert config.validate_soniox_usage_limit_seconds("unlimited") == 0
    assert config.validate_soniox_usage_limit_seconds(15) == 15
    assert config.validate_soniox_usage_limit_seconds(300) == 300
    assert config.validate_soniox_usage_limit_seconds(60) == 300  # clamped to 5 min minimum
    assert config.validate_soniox_usage_limit_seconds(1800) == 1800
    assert config.validate_soniox_usage_limit_seconds(10800) == 10800
    assert config.validate_soniox_usage_limit_seconds(36000) == 36000
    # 1-minute fine precision from Ctrl-drag is preserved exactly across 5..600 min.
    assert config.validate_soniox_usage_limit_seconds(7 * 60) == 7 * 60
    assert config.validate_soniox_usage_limit_seconds(121 * 60) == 121 * 60
    assert config.validate_soniox_usage_limit_seconds(241 * 60) == 241 * 60
    assert config.validate_soniox_usage_limit_seconds(999999) == 36000

    for bad in (True, False, -5, "abc", float("nan"), float("inf")):
        with pytest.raises(ValueError):
            config.validate_soniox_usage_limit_seconds(bad)


@pytest.mark.asyncio
async def test_usage_protection_http_endpoints_persist_and_restore(real_modules):
    config, web_server, local_store = real_modules
    prev = config.get_soniox_usage_protection_config()
    try:
        server = web_server.WebServer(MagicMock(), MagicMock())
        with patch.object(web_server, "LOCK_MANUAL_CONTROLS", False):
            resp = await server.soniox_usage_protection_set_handler(
                _Request({"max_session_seconds": 15, "max_same_lang_seconds": 300})
            )
            assert resp.status == 200
            assert _json(resp) == {
                "status": "ok",
                "max_session_seconds": 15,
                "max_same_lang_seconds": 300,
            }

            get_resp = await server.soniox_usage_protection_get_handler(_Request())
            assert _json(get_resp) == {
                "status": "ok",
                "max_session_seconds": 15,
                "max_same_lang_seconds": 300,
            }

            stored = json.loads(local_store.load()["sonioxUsageProtection.v1"])
            assert stored == {"max_session_seconds": 15, "max_same_lang_seconds": 300}

            config.set_soniox_usage_protection_config(max_session_seconds=10800, max_same_lang_seconds=1800)
            server2 = web_server.WebServer(MagicMock(), MagicMock())
            assert server2 is not None
            assert config.get_soniox_usage_protection_config() == {
                "max_session_seconds": 15,
                "max_same_lang_seconds": 300,
            }

            bad = await server.soniox_usage_protection_set_handler(
                _Request({"max_session_seconds": -10})
            )
            assert bad.status == 400
            forbidden = await server.soniox_usage_protection_set_handler(
                _Request({"max_session_seconds": 1800}, remote="203.0.113.5")
            )
            assert forbidden.status == 403
    finally:
        config.set_soniox_usage_protection_config(**prev)


@pytest.mark.asyncio
async def test_handle_usage_limit_pause_broadcasts_and_tracks_pause_kind(real_modules):
    _config, web_server, _local_store = real_modules
    fake_session = MagicMock()
    fake_session.is_paused = False
    fake_session.thread = None
    server = web_server.WebServer(fake_session, MagicMock())
    server.broadcast_to_clients = AsyncMock()
    server.speak_session.config.enabled = True
    server.speak_session.set_paused = AsyncMock()

    await server.handle_usage_limit_pause("max_same_lang")

    assert server._global_paused is True
    assert server._usage_limit_pause_kind == "max_same_lang"
    assert fake_session.is_paused is True
    fake_session.stop.assert_called_once()
    fake_session.reset_usage_protection.assert_called_once()
    server.speak_session.set_paused.assert_awaited_once_with(True)
    server.broadcast_to_clients.assert_awaited_once_with({
        "type": "recognition_paused",
        "paused": True,
        "reason": "usage_limit",
        "limit_kind": "max_same_lang",
        "listen_enabled": True,
        "speak_enabled": True,
    })


@pytest.mark.asyncio
async def test_open_settings_forwards_focus_and_ignores_unknown_values(real_modules):
    _config, web_server, _local_store = real_modules
    server = web_server.WebServer(MagicMock(), MagicMock())
    server.broadcast_to_clients = AsyncMock()
    opened_calls = []

    def fake_open(section, focus=""):
        opened_calls.append((section, focus))
        return True

    server.set_open_settings_callback(fake_open)
    with patch.object(web_server, "LOCK_MANUAL_CONTROLS", False):
        resp = await server.open_settings_handler(
            _Request({"section": "listen", "focus": "max_same_lang"})
        )
        assert resp.status == 200
        body = _json(resp)
        assert body["opened"] is True
        assert body["focus"] == "max_same_lang"
        assert body["url"] == "/settings#listen?focus=max_same_lang"
        assert opened_calls == [("listen", "max_same_lang")]
        server.broadcast_to_clients.assert_awaited_with({
            "type": "settings_navigate",
            "section": "listen",
            "focus": "max_same_lang",
        })

        resp2 = await server.open_settings_handler(
            _Request({"section": "listen", "focus": "evil<script>"})
        )
        assert _json(resp2)["focus"] == ""
        assert _json(resp2)["url"] == "/settings#listen"


def test_settings_window_manager_includes_focus_arg():
    from realtime_subtitle.web.settings_window import SettingsWindowManager

    mgr = SettingsWindowManager("http://127.0.0.1:8765")
    cmd = mgr._build_command(section="listen", focus="max_session")
    assert "--section" in cmd and "listen" in cmd
    assert "--focus" in cmd and "max_session" in cmd


# ------------------------------------------------------------------
# SonioxSession run_stream_session integration test
# ------------------------------------------------------------------


def test_soniox_session_auto_pauses_cleanly_on_15s_same_lang_limit(monkeypatch):
    import realtime_subtitle.sessions.soniox_session as module

    clock = _FakeClock(0.0)
    broadcasts = []
    limit_events = []

    class FakeRouter:
        def __init__(self, *args, **kwargs):
            pass

        def set_target(self, _ws):
            return True

        def close(self):
            return None

    class FakeWs:
        def __init__(self):
            self.calls = 0

        def recv(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                clock.advance(2.0)
                return json.dumps({
                    "tokens": [
                        {
                            "text": "你好。",
                            "is_final": True,
                            "speaker": "1",
                            "language": "zh",
                            "translation_status": "original",
                        }
                    ],
                })
            clock.advance(16.0)
            raise TimeoutError()

    monkeypatch.setattr(module, "AudioSendRouter", FakeRouter)
    monkeypatch.setattr(module.config, "SONIOX_MAX_SESSION_SECONDS", 0)
    monkeypatch.setattr(module.config, "SONIOX_MAX_SAME_LANG_SECONDS", 15)

    async def fake_broadcast(payload):
        broadcasts.append(payload)

    loop = asyncio.new_event_loop()
    try:
        session = module.SonioxSession(MagicMock(enabled=False), fake_broadcast)
        session._usage_protection = UsageProtectionTracker(clock=clock)
        session.translation = "one_way"
        session.translation_target_lang = "zh"
        session._start_audio_streamer = MagicMock()
        session._stop_audio_streamer = MagicMock()
        session._close_stream_state = MagicMock()
        session._stream_rollover_seconds = MagicMock(return_value=None)
        session._sleep_idle_seconds = MagicMock(return_value=None)
        session.set_usage_limit_callback(lambda kind: limit_events.append(kind))
        session._open_stream_state = MagicMock(return_value=module._StreamState(
            ws=FakeWs(),
            index=1,
            api_key="key",
            started_at=0.0,
            ready_at=0.0,
            all_final_tokens=[],
        ))

        session._run_session("key", "pcm_s16le", "one_way", "zh", loop)
        loop.run_until_complete(asyncio.sleep(0))

        assert limit_events == ["max_same_lang"]
        assert session.is_paused is True
        assert session.last_disconnect_payload is None
        snap = session._usage_protection.snapshot()
        assert snap["total_seconds"] == 0.0
        assert snap["same_lang_seconds"] == 0.0
        assert snap["same_lang_active"] is False
    finally:
        loop.close()


# ------------------------------------------------------------------
# Desktop & VR Overlay top-right resume badge tests
# ------------------------------------------------------------------


def test_desktop_overlay_shows_top_right_usage_limit_badge_and_resumes_on_click(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    import realtime_subtitle.outputs.overlay_window as overlay_module

    _app = QApplication.instance() or QApplication([])
    ini_path = str(tmp_path / "overlay.ini")
    monkeypatch.setattr(
        overlay_module,
        "QSettings",
        lambda *_args, **_kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
    )
    monkeypatch.setattr(overlay_module.OverlayWindow, "_init_ws", lambda self: None)

    posted = []
    window = overlay_module.OverlayWindow("http://127.0.0.1:1")
    monkeypatch.setattr(window, "_post", lambda path, payload=None: posted.append(path) or True)
    try:
        window.resize(640, 200)
        assert window.btn_usage_limit_resume.isHidden() is True

        # Manual pause does NOT show the usage-limit tag.
        window._on_message(json.dumps({"type": "recognition_paused", "paused": True}))
        assert window.btn_usage_limit_resume.isHidden() is True

        # Usage-limit pause shows the top-right tag.
        window._on_message(json.dumps({
            "type": "recognition_paused",
            "paused": True,
            "reason": "usage_limit",
            "limit_kind": "max_session",
        }))
        assert window.btn_usage_limit_resume.isHidden() is False
        assert window.btn_usage_limit_resume.y() == 8
        assert window.btn_usage_limit_resume.x() + window.btn_usage_limit_resume.width() == window.width() - 8

        # Clicking the tag hides it and resumes recognition via POST /resume.
        started_threads = []
        orig_thread = overlay_module.threading.Thread

        class _InlineThread:
            def __init__(self, target=None, args=(), daemon=True):
                self._target = target
                self._args = args

            def start(self):
                started_threads.append(self._args)
                if self._target:
                    self._target(*self._args)

        monkeypatch.setattr(overlay_module.threading, "Thread", _InlineThread)
        window.btn_usage_limit_resume.click()
        monkeypatch.setattr(overlay_module.threading, "Thread", orig_thread)

        assert window.btn_usage_limit_resume.isHidden() is True
        assert window.is_paused is False
        assert posted == ["/resume"]
    finally:
        window._hover_timer.stop()
        window.deleteLater()


def test_vr_overlay_laser_hits_and_clicks_usage_limit_badge(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, QSettings
    from PySide6.QtWidgets import QApplication
    import realtime_subtitle.outputs.overlay_window as overlay_module
    import realtime_subtitle.outputs.vr_overlay as vr_module

    _app = QApplication.instance() or QApplication([])
    ini_path = str(tmp_path / "vr_overlay.ini")
    monkeypatch.setattr(
        overlay_module,
        "QSettings",
        lambda *_args, **_kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
    )
    monkeypatch.setattr(overlay_module.OverlayWindow, "_init_ws", lambda self: None)

    class _DummyVr:
        connected = False

        def set_visible(self, _v):
            pass

        def disconnect(self):
            pass

    monkeypatch.setattr(vr_module, "VrBackend", lambda *a, **kw: _DummyVr())

    win = vr_module.VrOverlayWindow("http://127.0.0.1:1")
    posted = []
    monkeypatch.setattr(win, "_post", lambda path, payload=None: posted.append(path) or True)
    try:
        win.resize(640, 200)
        win._on_message(json.dumps({
            "type": "recognition_paused",
            "paused": True,
            "reason": "usage_limit",
            "limit_kind": "max_same_lang",
        }))
        assert win.btn_usage_limit_resume.isHidden() is False
        assert win.button_bar.isVisible() is False

        # Even without button_bar visible, VR laser hit-test targets the badge.
        badge_center = win.btn_usage_limit_resume.geometry().center()
        assert win._button_at(badge_center) is win.btn_usage_limit_resume

        class _InlineThread:
            def __init__(self, target=None, args=(), daemon=True):
                self._target = target
                self._args = args

            def start(self):
                if self._target:
                    self._target(*self._args)

        monkeypatch.setattr(overlay_module.threading, "Thread", _InlineThread)
        win._on_laser_down(QPoint(badge_center), device=1)
        assert win._pressed_button is win.btn_usage_limit_resume
        win._on_laser_up(QPoint(badge_center))

        assert win.btn_usage_limit_resume.isHidden() is True
        assert posted == ["/resume"]
    finally:
        win._hover_timer.stop()
        if hasattr(win, "_frame_timer"):
            win._frame_timer.stop()
        if hasattr(win, "_safety_timer"):
            win._safety_timer.stop()
        win.deleteLater()
