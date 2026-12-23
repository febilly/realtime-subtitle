"""Tests for BYOK config endpoints, key testing, Soniox v5 removal, and VRChat switch preservation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from realtime_subtitle.core import config
from realtime_subtitle.speak import config as speak_config
from realtime_subtitle.web import web_server as web_server_mod
from realtime_subtitle.web.web_server import WebServer


def _make_dummy_session():
    session = MagicMock()
    session.is_paused = False
    session.get_translation_target_lang.return_value = "zh"
    session.get_llm_refine_mode.return_value = "off"
    session.get_translation_mode.return_value = "hybrid"
    session.get_target_langs.return_value = ("en", "ja")
    session.get_segment_mode.return_value = "punctuation"
    session.get_audio_source.return_value = "system"
    session.get_osc_translation_enabled.return_value = False
    session.get_audio_capture_settings.return_value = {
        "desktop_enabled": True,
        "microphone_enabled": False,
        "desktop_mode": "output",
        "output_device_id": "",
        "microphone_device_id": "",
        "window": None,
        "remember": False,
    }
    return session


def test_soniox_v5_present_with_sunset_notice():
    options = {m["id"]: m for m in config.provider_model_options("soniox")}
    assert "stt-rt-v6" in options
    assert "stt-rt-v5" in options
    assert options["stt-rt-v5"].get("sunset_date") == "2027-01-31"


def test_smart_target_defaults_fallback_to_english():
    from realtime_subtitle.speak.config import SpeakConfig, normalize_speak_lang
    from realtime_subtitle.speak.translator import SmartLanguageSelector, resolve_effective_targets

    assert SpeakConfig().target_language == "en"
    assert normalize_speak_lang("") == "en"
    assert normalize_speak_lang("auto") == "en"

    empty_selector = SmartLanguageSelector(window_size=5, min_samples=2)
    primary, secondary = resolve_effective_targets(
        source_language="zh",
        target_language="ja",
        secondary_target_language="",
        fallback_language="",
        smart_primary=True,
        smart_secondary=False,
        smart_selector=empty_selector,
    )
    assert primary == "en"
    assert secondary is None


@pytest.mark.asyncio
async def test_byok_config_roundtrip_env_fallback_and_validation(monkeypatch):
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda updates=None, removals=None: {})
    monkeypatch.setenv("LLM_BASE_URL", "https://env-llm.example/v1")
    monkeypatch.setenv("LLM_API_KEY", "env-llm-key")
    monkeypatch.setenv("LLM_MODEL", "env-model")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "env-dash-key")

    try:
        config.set_llm_runtime_config(
            api_key="", base_url="", model="", prompt_suffix="",
            temperature="", extra_headers="", extra_json="",
        )
        speak_config.set_dashscope_runtime_config(api_key="", ws_url="", model="")

        ws_srv = WebServer(_make_dummy_session(), MagicMock())
        app = ws_srv.create_app()

        async with TestClient(TestServer(app)) as client:
            r_get = await client.get("/byok-config")
            assert r_get.status == 200
            initial = await r_get.json()
            assert initial["ready"]["llm"] is True
            assert initial["env"]["llm_api_key_present"] is True
            assert initial["env"]["dashscope_api_key_present"] is True

            # Invalid JSON rejected with 400
            r_bad = await client.post("/byok-config", json={"llm_extra_headers": "not-json"})
            assert r_bad.status == 400

            # Valid overrides applied dynamically
            r_post = await client.post(
                "/byok-config",
                json={
                    "dashscope_api_key": "ui-dash-key",
                    "dashscope_model": "qwen-custom-asr",
                    "dashscope_ws_url": "wss://custom.dashscope.example/ws",
                    "llm_base_url": "https://ui-llm.example/v1",
                    "llm_api_key": "ui-llm-key",
                    "llm_model": "ui-model",
                    "llm_temperature": "0.4",
                    "llm_prompt_suffix": "/no_think",
                    "llm_extra_headers": '{"X-Test": "1"}',
                    "llm_extra_json": '{"seed": 42}',
                },
            )
            assert r_post.status == 200
            assert speak_config.resolve_dashscope_api_key() == "ui-dash-key"
            assert speak_config.resolve_dashscope_model() == "qwen-custom-asr"
            assert speak_config.resolve_dashscope_ws_url(False) == "wss://custom.dashscope.example/ws"
            assert config.LLM_BASE_URL == "https://ui-llm.example/v1"
            assert config.get_llm_api_key() == "ui-llm-key"
            assert config.LLM_MODEL == "ui-model"
            assert config.LLM_TEMPERATURE == pytest.approx(0.4)
            assert config.LLM_PROMPT_SUFFIX == "/no_think"
            assert config.LLM_REQUEST_HEADERS == {"X-Test": "1"}
            assert config.LLM_REQUEST_JSON == {"seed": 42}

            # Clearing UI overrides falls back to env vars
            r_clear = await client.post(
                "/byok-config",
                json={
                    "dashscope_api_key": "",
                    "dashscope_model": "",
                    "dashscope_ws_url": "",
                    "llm_base_url": "",
                    "llm_api_key": "",
                    "llm_model": "",
                    "llm_temperature": "",
                    "llm_prompt_suffix": "",
                    "llm_extra_headers": "",
                    "llm_extra_json": "",
                },
            )
            assert r_clear.status == 200
            assert speak_config.resolve_dashscope_api_key() == "env-dash-key"
            assert config.LLM_BASE_URL == "https://env-llm.example/v1"
            assert config.LLM_MODEL == "env-model"
    finally:
        config.set_llm_runtime_config(
            api_key="", base_url="", model="", prompt_suffix="",
            temperature="", extra_headers="", extra_json="",
        )
        speak_config.set_dashscope_runtime_config(api_key="", ws_url="", model="")


@pytest.mark.asyncio
async def test_api_test_key_dispatches_all_services(monkeypatch):
    from realtime_subtitle.llm import llm_client

    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda updates=None, removals=None: {})

    ws_srv = WebServer(_make_dummy_session(), MagicMock())
    monkeypatch.setattr(ws_srv, "_validate_provider_key", MagicMock(return_value=(True, "")))
    monkeypatch.setattr(ws_srv, "_test_dashscope_key", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(llm_client, "chat_completion", AsyncMock(return_value="OK"))

    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        for service, payload in (
            ("soniox", {"service": "soniox", "api_key": "sk-s", "soniox_region": "us"}),
            ("gemini", {"service": "gemini", "api_key": "gk-1"}),
            ("dashscope", {"service": "dashscope", "api_key": "dk-1"}),
            ("llm", {"service": "llm", "base_url": "https://x.test/v1", "api_key": "lk-1", "model": "m"}),
        ):
            r = await client.post("/api/test-key", json=payload)
            assert r.status == 200, f"failed for {service}"
            body = await r.json()
            assert body["status"] == "ok"

        r_bad = await client.post("/api/test-key", json={"service": "unknown"})
        assert r_bad.status == 400


@pytest.mark.asyncio
async def test_vrchat_pack_toggle_preserves_listen_and_speak_states(monkeypatch):
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda updates=None, removals=None: {})

    session = _make_dummy_session()
    session.is_paused = True
    session.resume.return_value = True

    ws_srv = WebServer(session, MagicMock())
    ws_srv.get_api_key = MagicMock(return_value="test-key")
    ws_srv.feature_packs["vrchat"] = True
    ws_srv.listen_enabled = False
    ws_srv.speak_session.config.enabled = True

    async def _fake_apply_config(patch):
        if "enabled" in patch:
            ws_srv.speak_session.config.enabled = bool(patch["enabled"])
        return {}

    ws_srv.speak_session.apply_config = AsyncMock(side_effect=_fake_apply_config)
    app = ws_srv.create_app()

    async with TestClient(TestServer(app)) as client:
        # Turning VRChat pack OFF -> unified recognition is active (effective_listen_enabled=True),
        # while saved listen_enabled=False and saved speak=True are preserved.
        r_off = await client.post("/feature-packs", json={"packs": {"vrchat": False}})
        assert r_off.status == 200
        assert ws_srv.listen_enabled is False
        assert ws_srv.effective_listen_enabled() is True
        assert ws_srv.speak_session.config.enabled is False

        # Turning VRChat pack back ON -> restores saved listen_enabled=False and speak=True.
        r_on = await client.post("/feature-packs", json={"packs": {"vrchat": True}})
        assert r_on.status == 200
        assert ws_srv.listen_enabled is False
        assert ws_srv.effective_listen_enabled() is False
        assert ws_srv.speak_session.config.enabled is True


@pytest.mark.asyncio
async def test_speak_enabled_state_persists_and_restores_once_on_startup(monkeypatch):
    stored = {"vrchatSpeakEnabled": "false"}
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: dict(stored))
    monkeypatch.setattr(
        web_server_mod.local_store,
        "merge",
        lambda updates=None, removals=None: stored.update(updates or {}) or dict(stored),
    )

    ws_srv = WebServer(_make_dummy_session(), MagicMock())
    ws_srv.feature_packs["vrchat"] = True

    async def _fake_apply_config(patch):
        if "enabled" in patch:
            ws_srv.speak_session.config.enabled = bool(patch["enabled"])
        return {"config": ws_srv.speak_session.config.to_dict()}

    ws_srv.speak_session.apply_config = AsyncMock(side_effect=_fake_apply_config)
    app = ws_srv.create_app()

    async with TestClient(TestServer(app)) as client:
        # Turning Speak ON persists vrchatSpeakEnabled=true via /speak/config.
        resp = await client.post("/speak/config", json={"enabled": True})
        assert resp.status == 200
        assert stored["vrchatSpeakEnabled"] == "true"

        # Turning Speak OFF persists vrchatSpeakEnabled=false via /speak/toggle.
        resp = await client.post("/speak/toggle", json={"enabled": False})
        assert resp.status == 200
        assert stored["vrchatSpeakEnabled"] == "false"

        # Turn back ON so a simulated restart sees vrchatSpeakEnabled=true.
        resp = await client.post("/speak/toggle", json={"enabled": True})
        assert resp.status == 200
        assert stored["vrchatSpeakEnabled"] == "true"

    # Simulate app restart reading the persisted store.
    restarted = WebServer(_make_dummy_session(), MagicMock())
    restarted.feature_packs["vrchat"] = True
    restarted._ensure_listen_audio_source_system_for_vrchat = AsyncMock()
    restarted.speak_session.toggle = AsyncMock(
        side_effect=lambda on: setattr(restarted.speak_session.config, "enabled", bool(on))
    )

    assert await restarted.restore_saved_speak_if_needed() is True
    restarted.speak_session.toggle.assert_awaited_once_with(True)
    # Runs at most once per process launch.
    assert await restarted.restore_saved_speak_if_needed() is False
    restarted.speak_session.toggle.assert_awaited_once_with(True)


@pytest.mark.asyncio
async def test_restore_saved_speak_skips_cloud_provider_in_offline_mode(monkeypatch):
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {"vrchatSpeakEnabled": "true"})
    ws_srv = WebServer(_make_dummy_session(), MagicMock())
    ws_srv.feature_packs["vrchat"] = True
    ws_srv.offline_mode = True
    ws_srv.speak_session.config.asr_provider = "qwen"
    ws_srv.speak_session.toggle = AsyncMock()

    assert await ws_srv.restore_saved_speak_if_needed() is False
    ws_srv.speak_session.toggle.assert_not_awaited()


@pytest.mark.asyncio
async def test_announcements_returns_empty_list_when_relay_unavailable(monkeypatch):
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda updates=None, removals=None: {})
    monkeypatch.setattr(config, "RELAY_AVAILABLE", False)

    ws_srv = WebServer(_make_dummy_session(), MagicMock())
    ws_srv._server_request = AsyncMock()
    resp = await ws_srv.account_announcements_handler(SimpleNamespace(remote="127.0.0.1"))
    assert resp.status == 200
    assert resp.text == '{"announcements": []}'
    ws_srv._server_request.assert_not_awaited()


def test_accurate_and_hybrid_behave_like_fast_without_llm_credentials(monkeypatch):
    from realtime_subtitle.sessions import gemini_session as gemini_mod
    from realtime_subtitle.sessions import local_session as local_mod
    from realtime_subtitle.sessions import soniox_session as soniox_mod

    monkeypatch.setattr(soniox_mod, "is_llm_refine_available", lambda: False)
    monkeypatch.setattr(gemini_mod, "is_llm_refine_available", lambda: False)

    soniox = soniox_mod.SonioxSession(MagicMock(), AsyncMock())
    ok, mode, needs_restart = soniox.set_translation_mode("accurate")
    assert ok is True
    assert mode == "accurate"
    assert needs_restart is False
    assert soniox.get_translation_mode() == "accurate"
    assert soniox._translation_suppressed_effectively() is False
    assert soniox._live_osc_preview_suppressed() is False
    ok_seg, _ = soniox.set_segment_mode("translation")
    assert ok_seg is True
    # Explicit "off" stays suppressed even without LLM.
    ok_off, _, needs_restart_off = soniox.set_translation_mode("off")
    assert ok_off is True
    assert needs_restart_off is True
    assert soniox._translation_suppressed_effectively() is True

    gemini = gemini_mod.GeminiSession(MagicMock(), AsyncMock())
    ok_g, mode_g, _ = gemini.set_translation_mode("accurate")
    assert ok_g is True
    assert mode_g == "accurate"
    assert gemini.get_translation_mode() == "accurate"
    assert gemini._live_osc_preview_suppressed() is False

    local = local_mod.LocalInferenceSession(MagicMock(), AsyncMock())
    ok_l, mode_l, _ = local.set_translation_mode("accurate")
    assert ok_l is True
    assert mode_l == "accurate"
    assert local.get_translation_mode() == "accurate"
    assert local._machine_translation_wanted() is True

    # When LLM becomes available later, accurate resumes suppressing built-in translation.
    monkeypatch.setattr(soniox_mod, "is_llm_refine_available", lambda: True)
    monkeypatch.setattr(gemini_mod, "is_llm_refine_available", lambda: True)
    assert local._machine_translation_wanted() is False
    assert gemini._live_osc_preview_suppressed() is True


def test_settings_form_topmost_follows_focus_only_when_main_is_topmost():
    import server as server_mod

    class FakeHandle:
        def __init__(self, val):
            self._val = val

        def ToInt64(self):
            return self._val

    class FakeForm:
        def __init__(self, hwnd, top_most=False):
            self.Handle = FakeHandle(hwnd)
            self.TopMost = top_most
            self.IsDisposed = False

    class FakeUser32:
        def __init__(self, fg=0, owner=0, fg_ex=0):
            self.fg = fg
            self.owner = owner
            self.fg_ex = fg_ex
            self.pos_calls = []

        def GetForegroundWindow(self):
            return self.fg

        def GetWindow(self, hwnd, cmd):
            return self.owner

        def GetWindowLongW(self, hwnd, idx):
            return self.fg_ex

        def SetWindowPos(self, hwnd, insert_after, x, y, cx, cy, flags):
            self.pos_calls.append((hwnd, insert_after, flags))
            return 1

    cf = FakeForm(hwnd=1001, top_most=False)

    # 1. Activated while main is topmost -> temporarily TopMost above main
    u32 = FakeUser32()
    server_mod._sync_settings_form_topmost(cf, active=True, main_on_top=True, user32=u32)
    assert cf.TopMost is True
    assert u32.pos_calls == [(1001, -1, 0x0013)]

    # 2. Deactivated to an owned modal dialog -> stays TopMost
    u32_modal = FakeUser32(fg=2002, owner=1001, fg_ex=0)
    server_mod._sync_settings_form_topmost(cf, active=False, main_on_top=True, user32=u32_modal)
    assert cf.TopMost is True
    assert u32_modal.pos_calls == []

    # 3. Deactivated to another normal app (Chrome) -> drops TopMost and sits behind Chrome
    u32_chrome = FakeUser32(fg=3003, owner=0, fg_ex=0)
    server_mod._sync_settings_form_topmost(cf, active=False, main_on_top=True, user32=u32_chrome)
    assert cf.TopMost is False
    assert u32_chrome.pos_calls == [(1001, 3003, 0x0013)]

    # 4. Re-activated then deactivated to topmost main window -> drops TopMost without reordering
    server_mod._sync_settings_form_topmost(cf, active=True, main_on_top=True, user32=FakeUser32())
    assert cf.TopMost is True
    u32_main = FakeUser32(fg=4004, owner=0, fg_ex=0x00000008)
    server_mod._sync_settings_form_topmost(cf, active=False, main_on_top=True, user32=u32_main)
    assert cf.TopMost is False
    assert u32_main.pos_calls == []

    # 5. Activated when main is NOT topmost -> stays normal (not TopMost)
    u32_normal = FakeUser32()
    server_mod._sync_settings_form_topmost(cf, active=True, main_on_top=False, user32=u32_normal)
    assert cf.TopMost is False
    assert u32_normal.pos_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("paused,offline", [(True, False), (False, True)])
async def test_vrchat_pack_restore_respects_session_state(monkeypatch, paused, offline):
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    monkeypatch.setattr(web_server_mod.local_store, "merge", lambda **kw: {})
    ws = WebServer(_make_dummy_session(), MagicMock())
    ws.feature_packs["vrchat"] = False
    ws._global_paused = paused
    ws.offline_mode = offline
    ws._saved_vrchat_speak_enabled = True
    ws.speak_session.config.asr_provider = "qwen"
    ws.speak_session.toggle = AsyncMock()
    async with TestClient(TestServer(ws.create_app())) as client:
        response = await client.post("/feature-packs", json={"packs": {"vrchat": True}})
        assert response.status == 200
        ws.speak_session.toggle.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["local", "remote", "gemini", "qwen"])
async def test_byok_model_change_refreshes_active_translators(monkeypatch, provider):
    monkeypatch.setattr(web_server_mod.local_store, "load", lambda: {})
    ws = WebServer(_make_dummy_session(), MagicMock())
    ws.speak_session.config.asr_provider = provider
    ws.speak_session.config.enabled = True
    ws.speak_session.refresh_byok_translators = AsyncMock()
    monkeypatch.setattr(config, "RELAY_MODE", False)
    monkeypatch.setattr(config, "is_llm_refine_available", lambda: True)
    current = {"model": "old"}
    monkeypatch.setattr(config, "get_llm_runtime_overrides", lambda: dict(current))
    monkeypatch.setattr(ws, "_apply_byok_config", lambda patch: current.update(model=patch["llm_model"]) or {})
    async with TestClient(TestServer(ws.create_app())) as client:
        response = await client.post("/byok-config", json={"llm_model": "new"})
        assert response.status == 200
        ws.speak_session.refresh_byok_translators.assert_awaited_once()
