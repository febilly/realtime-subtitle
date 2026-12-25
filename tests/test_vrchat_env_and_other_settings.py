"""Tests for VRChat environment checks, double-mute clear chatbox, and other settings API."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from realtime_subtitle.outputs import vrchat_env_check
from realtime_subtitle.outputs.osc_manager import OSCManager
from realtime_subtitle.web import web_server as web_mod


def test_env_checks_all_warning_paths(monkeypatch):
    monkeypatch.setattr(vrchat_env_check, "find_window_titles_containing", lambda kw: ["雷神加速器"] if kw == "加速器" else [])

    # 1. Conflict + VRChat not running + accelerator
    monkeypatch.setattr(
        vrchat_env_check,
        "get_udp_port_occupants",
        lambda _port: [{"pid": 123, "name": "OtherApp"}],
    )
    monkeypatch.setattr(vrchat_env_check, "is_vrchat_running", lambda: False)
    warnings = vrchat_env_check.run_vrchat_env_checks(target_port=9000)
    assert [w["code"] for w in warnings] == [
        "udp_port_conflict",
        "vrchat_not_running",
        "accelerator_conflict",
    ]
    assert all(w["focus_key"] for w in warnings)

    # 2. VRChat running, OSCQuery missing -> vrchat_osc_disabled
    monkeypatch.setattr(vrchat_env_check, "get_udp_port_occupants", lambda _port: [])
    monkeypatch.setattr(vrchat_env_check, "is_vrchat_running", lambda: True)
    osc = SimpleNamespace(inspect_vrchat_oscquery=lambda timeout=1.8: {"detected": False, "osc_port": None})
    warnings = vrchat_env_check.run_vrchat_env_checks(osc, target_port=9000, check_accelerator=False)
    assert [w["code"] for w in warnings] == ["vrchat_osc_disabled"]

    # 3. VRChat running, OSCQuery port mismatch -> vrchat_osc_port_mismatch
    osc_mismatch = SimpleNamespace(inspect_vrchat_oscquery=lambda timeout=1.8: {"detected": True, "osc_port": 9001})
    warnings = vrchat_env_check.run_vrchat_env_checks(osc_mismatch, target_port=9000, check_accelerator=False)
    assert [w["code"] for w in warnings] == ["vrchat_osc_port_mismatch"]
    assert warnings[0]["params"]["actual_port"] == 9001

    # 4. VRChat running and listening on target port -> no OSC warnings
    monkeypatch.setattr(
        vrchat_env_check,
        "get_udp_port_occupants",
        lambda _port: [{"pid": 456, "name": "VRChat.exe"}],
    )
    warnings = vrchat_env_check.run_vrchat_env_checks(osc_mismatch, target_port=9000, check_accelerator=False)
    assert warnings == []

    # 5. Disabled toggles suppress corresponding warnings
    monkeypatch.setattr(vrchat_env_check, "get_udp_port_occupants", lambda _port: [{"pid": 1, "name": "Foo"}])
    monkeypatch.setattr(vrchat_env_check, "is_vrchat_running", lambda: False)
    warnings = vrchat_env_check.run_vrchat_env_checks(
        target_port=9000,
        check_vrchat_running=False,
        check_udp_port_conflict=False,
        check_vrchat_osc=False,
        check_accelerator=False,
    )
    assert warnings == []


def test_osc_manager_double_mute_clears_chatbox(monkeypatch):
    mgr = object.__new__(OSCManager)
    mgr.__init__()
    sent = []
    cleared_cb = []
    now = [10.0]

    monkeypatch.setattr(mgr, "send_text_sync", lambda text, ongoing, **kw: sent.append((text, ongoing)))
    monkeypatch.setattr("realtime_subtitle.outputs.osc_manager.time.monotonic", lambda: now[0])
    mgr._last_mute_value = False
    mgr._last_mute_engaged_time = None
    mgr.set_double_mute_clear_enabled(True)
    mgr.add_double_mute_clear_listener(lambda: cleared_cb.append(True))

    # First mute -> arms window, does not clear.
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert sent == []
    assert cleared_cb == []

    # Unmute + mute within 0.8s -> clears chatbox!
    now[0] = 10.2
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 10.5
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert sent == [("", False)]
    assert cleared_cb == [True]

    # Mute again quickly after clear -> does NOT triple-clear because timer reset.
    now[0] = 10.6
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 10.7
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert len(sent) == 1

    # Disabled toggle never clears even within 0.8s.
    mgr.set_double_mute_clear_enabled(False)
    now[0] = 20.0
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 20.1
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    now[0] = 20.2
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 20.3
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_web_server_vrchat_other_settings_persist_and_apply(monkeypatch):
    from realtime_subtitle.core import config as core_config

    saved_updates = {}
    monkeypatch.setattr(web_mod.local_store, "merge", lambda updates: saved_updates.update(updates))
    applied_dm = []
    applied_fb = []
    monkeypatch.setattr(web_mod.osc_manager, "set_double_mute_clear_enabled", lambda v: applied_dm.append(bool(v)))
    monkeypatch.setattr(web_mod.osc_manager, "set_osc_udp_fallback_enabled", lambda v: applied_fb.append(bool(v)))
    prev_reshaper = core_config.ENABLE_ARABIC_RESHAPER
    try:
        server = object.__new__(web_mod.WebServer)
        server._vrchat_other_settings = server._default_vrchat_other_settings()
        server._is_loopback_request = lambda _req: True

        class _FakeReq:
            def __init__(self, body):
                self._body = body

            async def json(self):
                return self._body

        resp = await server.vrchat_other_settings_set_handler(_FakeReq({
            "double_mute_clear_enabled": False,
            "enable_arabic_reshaper": False,
            "osc_udp_fallback_enabled": False,
            "env_check_accelerator": False,
        }))
        data = json.loads(resp.text)
        assert data["status"] == "ok"
        assert data["settings"]["double_mute_clear_enabled"] is False
        assert data["settings"]["enable_arabic_reshaper"] is False
        assert data["settings"]["osc_udp_fallback_enabled"] is False
        assert data["settings"]["env_check_accelerator"] is False
        assert data["settings"]["env_check_vrchat_running"] is True
        assert applied_dm[-1] is False
        assert applied_fb[-1] is False
        assert core_config.ENABLE_ARABIC_RESHAPER is False
        assert "vrchatOtherSettings.v1" in saved_updates
        assert json.loads(saved_updates["vrchatOtherSettings.v1"])["enable_arabic_reshaper"] is False
        assert json.loads(saved_updates["vrchatOtherSettings.v1"])["osc_udp_fallback_enabled"] is False
    finally:
        core_config.ENABLE_ARABIC_RESHAPER = prev_reshaper


def test_double_mute_clear_actually_sends_empty_osc_packet(monkeypatch):
    mgr = object.__new__(OSCManager)
    mgr.__init__()
    udp = MagicMock()
    mgr._client = udp
    usage_hits = []
    mgr.set_message_sent_callback(lambda: usage_hits.append(True))
    now = [100.0]
    monkeypatch.setattr("realtime_subtitle.outputs.osc_manager.time.monotonic", lambda: now[0])
    monkeypatch.setattr(mgr, "_schedule_pending_send_locked", lambda: None)

    # 1. Outside cooldown: double mute immediately sends empty /chatbox/input silently.
    mgr._last_mute_value = False
    mgr._last_send_time = 0.0
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    now[0] = 100.2
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 100.4
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)

    assert udp.send_message.call_args_list == [
        (("/chatbox/typing", False), {}),
        (("/chatbox/input", ["", True, False]), {}),
    ]
    assert usage_hits == []

    # 2. Inside cooldown (right after sending text): queues empty clear and flushes it after cooldown.
    udp.reset_mock()
    mgr._last_send_time = 0.0
    mgr.add_message_and_send("刚发出去的一句话", ongoing=False)
    assert len(usage_hits) == 1
    udp.reset_mock()

    now[0] = 105.0
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 105.1
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    now[0] = 105.2
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    now[0] = 105.3
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)

    assert mgr._pending_message is not None
    assert mgr._pending_message.text == ""
    assert mgr._pending_message.allow_empty is True
    assert udp.send_message.call_count == 0

    mgr._last_send_time = 0.0
    mgr._flush_pending_message()
    assert udp.send_message.call_args_list == [
        (("/chatbox/typing", False), {}),
        (("/chatbox/input", ["", True, False]), {}),
    ]


@pytest.mark.asyncio
async def test_speak_double_mute_clear_suppresses_mute_drain_finalize(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from realtime_subtitle.speak.speak_session import SpeakSession

    mgr = object.__new__(OSCManager)
    mgr.__init__()
    udp = MagicMock()
    mgr._client = udp
    now = [200.0]
    monkeypatch.setattr("realtime_subtitle.outputs.osc_manager.time.monotonic", lambda: now[0])

    session = SpeakSession(AsyncMock(), osc_mgr=mgr)
    session.loop = asyncio.get_running_loop()
    session._running = True
    session.config.follow_vrchat_mute = True
    session.config.tail_protection_ms = 200

    pause_calls = []

    class _FakeAsr:
        def pause(self, *, finalize: bool = False):
            pause_calls.append(finalize)

        def resume(self):
            pass

    class _FakeSink:
        def __init__(self):
            self.muted = False
            self.vrchat_muted = False

        def set_muted(self, muted: bool):
            self.muted = muted

        def set_vrchat_muted(self, muted: bool, stop_after_tail: bool = False):
            self.vrchat_muted = muted

    session._asr_client = _FakeAsr()
    session._audio_sink = _FakeSink()
    mgr.add_mute_listener(session._on_vrchat_mute_changed)
    mgr.add_double_mute_clear_listener(session._on_double_mute_clear)

    mgr._last_mute_value = False
    mgr._last_send_time = 0.0
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    await asyncio.sleep(0)
    now[0] = 200.2
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", False)
    await asyncio.sleep(0)
    now[0] = 200.4
    mgr._handle_mute_self("/avatar/parameters/MuteSelf", True)
    await asyncio.sleep(0)

    assert session._mute_tail_pending is False
    assert session._mute_drain_generation is None
    assert session._audio_sink.muted is True
    assert pause_calls == [False]
    assert udp.send_message.call_args_list[-1] == (("/chatbox/input", ["", True, False]), {})
