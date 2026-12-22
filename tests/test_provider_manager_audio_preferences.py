import asyncio
import sys
import importlib.util
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from server import ProviderManager
from module_stubs import monkeypatch_module


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,downgraded", [("local", False), ("soniox", False), ("gemini", True)])
async def test_provider_switch_preserves_two_way_except_for_gemini(monkeypatch, provider, downgraded):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.loop = asyncio.get_running_loop()
    manager.web_server = SimpleNamespace(session=None)
    manager._sync_ipc = AsyncMock()
    monkeypatch.setattr(manager, "_provider_modules", lambda _: (
        SimpleNamespace(), FakeSession, lambda: "env-key",
    ))

    result = await manager.apply_provider(
        provider, api_key="runtime-key", translation_mode="two_way",
        target_lang_1="ja", target_lang_2="zh",
    )

    assert result["started"] is True
    assert result["downgraded_two_way"] is downgraded
    session = manager.web_server.session
    assert session.start_args["translation_mode"] == ("one_way" if downgraded else "two_way")
    if not downgraded:
        assert session.target_langs == ("ja", "zh")


def _get_real_config():
    spec = importlib.util.spec_from_file_location("realtime_subtitle.core.config", "realtime_subtitle/core/config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSession:
    def __init__(self, logger, broadcast_callback):
        self.logger = logger
        self.broadcast_callback = broadcast_callback
        self.audio_source = "system"
        self.microphone_device_id = ""
        self.output_device_id = ""
        self.started = False
        self.stopped = False
        self.translation_target_lang = None
        self.target_langs = None

    def stop(self):
        self.stopped = True

    def start(self, api_key, audio_format, translation_mode, loop, translation_target_lang=None):
        self.started = True
        self.start_args = {
            "api_key": api_key,
            "audio_format": audio_format,
            "translation_mode": translation_mode,
            "translation_target_lang": translation_target_lang,
        }
        return True

    def get_audio_source(self):
        return self.audio_source

    def set_audio_source(self, source):
        self.audio_source = source
        return True, "ok"

    def get_microphone_device_id(self):
        return self.microphone_device_id

    def set_microphone_device_id(self, device_id):
        self.microphone_device_id = str(device_id or "").strip()
        return True, "ok"

    def get_output_device_id(self):
        return self.output_device_id

    def set_output_device_id(self, device_id):
        self.output_device_id = str(device_id or "").strip()
        return True, "ok"

    def set_translation_target_lang(self, target_lang):
        self.translation_target_lang = target_lang
        return True, "ok"

    def set_target_langs(self, lang_1, lang_2):
        self.target_langs = (lang_1, lang_2)
        return True, "ok"

    def set_translation_mode(self, mode):
        self.translation_mode_ui = mode
        # 准确 must be applied BEFORE start() so the stream opens with soniox
        # translation already disabled (correct billing factor).
        self.translation_mode_set_before_start = not self.started
        return True, mode, False


@pytest.mark.asyncio
async def test_provider_switch_preserves_audio_source_and_device_preferences(monkeypatch):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    logger = MagicMock()
    ipc_server = MagicMock()
    osc_manager = MagicMock()
    manager = ProviderManager(logger, ipc_server, osc_manager, AsyncMock())
    manager.loop = asyncio.get_running_loop()

    old_session = FakeSession(logger, manager.broadcast_callback)
    old_session.set_audio_source("microphone")
    old_session.set_microphone_device_id("mic-123")
    old_session.set_output_device_id("out-456")
    manager.web_server = SimpleNamespace(session=old_session, get_api_key=None)

    fake_session_module = SimpleNamespace(ipc_server=None)
    monkeypatch.setattr(
        manager,
        "_provider_modules",
        lambda provider: (fake_session_module, FakeSession, lambda: "env-key"),
    )

    result = await manager.apply_provider("soniox", api_key="runtime-key")

    new_session = manager.web_server.session
    assert result["started"] is True
    assert old_session.stopped is True
    assert new_session.started is True
    assert new_session.get_audio_source() == "microphone"
    assert new_session.get_microphone_device_id() == "mic-123"
    assert new_session.get_output_device_id() == "out-456"
    assert manager.audio_source == "microphone"
    assert manager.microphone_device_id == "mic-123"
    assert manager.output_device_id == "out-456"


@pytest.mark.asyncio
async def test_provider_switch_reapplies_ui_translation_mode(monkeypatch):
    """Regression: apply_provider builds a fresh session object; the unified
    翻译模式 must be re-applied to it before start(), otherwise 准确 is silently
    lost and the new soniox stream opens with translation ON (billed at the
    full rate, stray translation tokens)."""
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    logger = MagicMock()
    manager = ProviderManager(logger, MagicMock(), MagicMock(), AsyncMock())
    manager.loop = asyncio.get_running_loop()
    manager.ui_translation_mode = "accurate"

    old_session = FakeSession(logger, manager.broadcast_callback)
    manager.web_server = SimpleNamespace(session=old_session, get_api_key=None)

    fake_session_module = SimpleNamespace(ipc_server=None)
    monkeypatch.setattr(
        manager,
        "_provider_modules",
        lambda provider: (fake_session_module, FakeSession, lambda: "env-key"),
    )

    result = await manager.apply_provider("soniox", api_key="runtime-key")

    new_session = manager.web_server.session
    assert result["started"] is True
    assert new_session.translation_mode_ui == "accurate"
    assert new_session.translation_mode_set_before_start is True


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["soniox", "gemini", "local"])
async def test_seed_start_defers_only_local_model_loading(monkeypatch, provider):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    monkeypatch.setattr(sys.modules["realtime_subtitle.core.config"], "RELAY_AVAILABLE", False)
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.provider = provider
    manager.loop = asyncio.get_running_loop()
    manager.web_server = SimpleNamespace(session=None)
    manager._sync_ipc = AsyncMock()
    monkeypatch.setattr(manager, "_provider_modules", lambda _: (
        SimpleNamespace(), FakeSession, lambda: "env-key",
    ))

    result = await manager.seed_start()
    session = manager.web_server.session
    assert session.started is (provider != "local")
    assert session.is_paused is (provider == "local")
    assert result["started"] is (provider != "local")
    assert result["setup_required"] is False
    manager._sync_ipc.assert_awaited_once_with(provider != "local")

    if provider == "local":
        # The normal resume path must start this never-started session.
        from realtime_subtitle.sessions.local_session import LocalInferenceSession
        assert LocalInferenceSession.resume(
            session, audio_format="pcm_s16le", translation="one_way",
            loop=manager.loop, translation_target_lang="zh",
        ) is True
        assert session.started is True
        assert session.start_args["api_key"] == "local-on-device"


@pytest.mark.asyncio
async def test_seed_start_waits_for_hosted_sign_in_before_fetching_temp_key(monkeypatch):
    config = _get_real_config()
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", config)
    monkeypatch.setattr(config, "RELAY_AVAILABLE", True)
    monkeypatch.delenv("SONIOX_API_KEY", raising=False)
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.provider = "soniox"
    manager.relay_token = ""
    manager.apply_provider = AsyncMock()

    result = await manager.seed_start()

    assert result == {
        "started": False,
        "setup_required": True,
        "downgraded_two_way": False,
        "error": None,
    }
    assert manager.setup_required is True
    manager.apply_provider.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("env_key_value", ["", "sk-local-env-key"])
async def test_seed_start_ignores_env_key_when_saved_mode_is_relay(monkeypatch, env_key_value):
    import json
    from realtime_subtitle.core import local_store

    config = _get_real_config()
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", config)
    monkeypatch.setattr(config, "RELAY_AVAILABLE", True)
    if env_key_value:
        monkeypatch.setenv("SONIOX_API_KEY", env_key_value)
    else:
        monkeypatch.delenv("SONIOX_API_KEY", raising=False)
    monkeypatch.setattr(
        local_store,
        "load",
        lambda: {"subtitleServer.v1": json.dumps({"mode": "relay", "token": "ss_saved"})},
    )
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.provider = "soniox"
    manager.relay_token = ""
    manager.apply_provider = AsyncMock()

    result = await manager.seed_start()

    assert result == {
        "started": False,
        "setup_required": True,
        "downgraded_two_way": False,
        "error": None,
    }
    assert manager.setup_required is True
    manager.apply_provider.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "relay"])
async def test_restoring_local_settings_stays_paused_until_manual_start(monkeypatch, mode):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.loop = asyncio.get_running_loop()
    manager.web_server = SimpleNamespace(session=None)
    manager._sync_ipc = AsyncMock()
    monkeypatch.setattr(manager, "_provider_modules", lambda _: (
        SimpleNamespace(), FakeSession, lambda: "env-key",
    ))
    result = await manager.apply_provider("local", mode=mode, start_paused=True)
    assert result["started"] is False
    assert result["setup_required"] is False
    assert manager.web_server.session.started is False
    assert manager.web_server.session.is_paused is True

    # Explicit settings changes retain the normal activation behavior.
    result = await manager.apply_provider("local", mode=mode)
    assert result["started"] is True
    assert manager.web_server.session.is_paused is False


@pytest.mark.asyncio
async def test_restoring_soniox_can_stay_paused(monkeypatch):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.loop = asyncio.get_running_loop()
    manager.web_server = SimpleNamespace(session=None)
    manager._sync_ipc = AsyncMock()
    monkeypatch.setattr(manager, "_provider_modules", lambda _: (
        SimpleNamespace(), FakeSession, lambda: "env-key",
    ))

    result = await manager.apply_provider("soniox", api_key="runtime-key", start_paused=True)

    assert result["started"] is False
    assert result["setup_required"] is False
    assert manager.web_server.session.started is False
    assert manager.web_server.session.is_paused is True
    manager._sync_ipc.assert_awaited_once_with(False)


@pytest.mark.asyncio
async def test_provider_hot_switch_waits_for_old_drain_and_keeps_loop_responsive(monkeypatch):
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", _get_real_config())
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.loop = asyncio.get_running_loop()
    manager._sync_ipc = AsyncMock()

    class DrainingOldSession(FakeSession):
        def stop(self):
            super().stop()
            self.thread = None

            def drain():
                time.sleep(0.2)
                self.thread = None

            thread = threading.Thread(target=drain, daemon=True)
            self.thread = thread
            thread.start()

    old_session = DrainingOldSession(MagicMock(), AsyncMock())
    manager.web_server = SimpleNamespace(session=old_session)
    old_drained_before_new_session = {}

    class SlowStartNewSession(FakeSession):
        def __init__(self, logger, broadcast_callback):
            super().__init__(logger, broadcast_callback)
            thread = old_session.thread
            old_drained_before_new_session["value"] = not (
                thread is not None and thread.is_alive()
            )

        def start(self, api_key, audio_format, translation_mode, loop, translation_target_lang=None):
            time.sleep(0.15)
            return super().start(
                api_key, audio_format, translation_mode, loop,
                translation_target_lang=translation_target_lang,
            )

    monkeypatch.setattr(manager, "_provider_modules", lambda _: (
        SimpleNamespace(), SlowStartNewSession, lambda: "env-key",
    ))

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        result = await manager.apply_provider("soniox", api_key="runtime-key")
    finally:
        heartbeat_task.cancel()

    assert result["started"] is True
    assert old_session.stopped is True
    assert old_drained_before_new_session["value"] is True
    assert ticks >= 5


@pytest.mark.asyncio
async def test_listen_off_survives_seed_and_hot_switch_without_key_or_stream(monkeypatch):
    config = _get_real_config()
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", config)
    monkeypatch.setattr(config, "RELAY_AVAILABLE", False)
    manager = ProviderManager(MagicMock(), MagicMock(), MagicMock(), AsyncMock())
    manager.loop = asyncio.get_running_loop()
    manager.provider = "soniox"
    manager.web_server = SimpleNamespace(session=None, listen_enabled=False)
    manager._sync_ipc = AsyncMock()
    key = MagicMock(side_effect=AssertionError("must not fetch a key"))
    monkeypatch.setattr(manager, "_provider_modules", lambda _: (SimpleNamespace(), FakeSession, key))
    for action in (manager.seed_start, lambda: manager.apply_provider("gemini")):
        result = await action()
        assert result["started"] is False
        assert manager.web_server.session.is_paused
        assert not manager.web_server.session.started
        manager._sync_ipc.assert_awaited_with(False)
    key.assert_not_called()


@pytest.mark.asyncio
async def test_sync_ipc_starts_in_transcribe_only_mode(monkeypatch):
    config = _get_real_config()
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", config)
    monkeypatch.setattr(config, "IPC_ENABLED", True)

    ipc_server = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    manager = ProviderManager(MagicMock(), ipc_server, MagicMock(), AsyncMock())
    manager.translation_mode = "none"

    await manager._sync_ipc(True)
    ipc_server.start.assert_awaited_once()
    assert manager._ipc_started is True

    await manager._sync_ipc(False)
    ipc_server.stop.assert_awaited_once()
    assert manager._ipc_started is False

    ipc_server.start.reset_mock()
    monkeypatch.setattr(config, "IPC_ENABLED", False)
    await manager._sync_ipc(True)
    ipc_server.start.assert_not_awaited()
    assert manager._ipc_started is False
