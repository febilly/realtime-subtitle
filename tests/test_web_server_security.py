import json
import sys
import os
import asyncio
from unittest.mock import MagicMock, AsyncMock, call, patch
import pytest
from module_stubs import patch_modules, pop_module, set_module

try:
    import numpy
except ImportError:
    pass

def ensure_real_config():
    if "realtime_subtitle.core.config" not in sys.modules or not hasattr(sys.modules["realtime_subtitle.core.config"], "get_resource_path"):
        import importlib.util
        config_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "realtime_subtitle", "core", "config.py")
        spec = importlib.util.spec_from_file_location("realtime_subtitle.core.config", config_path)
        real_config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(real_config)
        set_module("realtime_subtitle.core.config", real_config)
    return sys.modules["realtime_subtitle.core.config"]

# Add root to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def async_test(coro):
    def wrapper(*args, **kwargs):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro(*args, **kwargs))
        finally:
            loop.close()
    return wrapper

class TestWebServerSecurity:
    @pytest.fixture(autouse=True)
    def restore_sys_modules(self, monkeypatch):
        from realtime_subtitle.core import local_store
        monkeypatch.setattr(local_store, "load", lambda: {})
        monkeypatch.setattr(local_store, "merge", lambda **kwargs: {})
        orig_config = sys.modules.get("realtime_subtitle.core.config")
        # These tests patch aiohttp in sys.modules and expect web_server to bind
        # the mock, so a copy cached by an earlier test module must not be reused.
        orig_web_server = pop_module("realtime_subtitle.web.web_server")
        yield
        if orig_config is not None:
            set_module("realtime_subtitle.core.config", orig_config)
        else:
            pop_module("realtime_subtitle.core.config")
        if orig_web_server is not None:
            set_module("realtime_subtitle.web.web_server", orig_web_server)
        else:
            pop_module("realtime_subtitle.web.web_server")

    def mock_session(self):
        session = MagicMock()
        session.get_audio_source.return_value = "system"
        session.set_audio_source.return_value = (True, "ok")
        session.get_microphone_device_id.return_value = ""
        session.set_microphone_device_id.return_value = (True, "ok")
        session.get_output_device_id.return_value = ""
        session.set_output_device_id.return_value = (True, "ok")
        return session

    @async_test
    async def test_output_device_updates_provider_manager_preference(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            session = self.mock_session()
            session.get_output_device_id.return_value = "out-1"
            ws = WebServer(session, self.mock_logger())
            ws.provider_manager = MagicMock()
            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"id": "out-1"}
            with patch.object(ws_module, "list_output_devices", return_value={
                "available": True, "default": {"id": "out-0", "name": "Default"},
                "devices": [{"id": "out-1", "name": "USB"}],
            }):
                web.json_response.side_effect = lambda data, status=200: (data, status)
                response, status = await ws.output_device_set_handler(request)

            assert status == 200
            assert response["id"] == "out-1"
            session.set_output_device_id.assert_called_once_with("out-1")
            assert ws.provider_manager.output_device_id == "out-1"

    def mock_logger(self):
        return MagicMock()

    @async_test
    async def test_audio_capture_settings_apply_atomically_and_update_provider_snapshot(self):
        with patch_modules({"aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
                                      "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock()}):
            import realtime_subtitle.web.web_server as module
            module.LOCK_MANUAL_CONTROLS = False
            session = self.mock_session()
            session.set_audio_capture_settings.return_value = (True, "ok")
            settings = {"desktop_enabled": True, "microphone_enabled": True, "remember": True}
            session.get_audio_capture_settings.return_value = settings
            server = module.WebServer(session, self.mock_logger())
            server.provider_manager = MagicMock()
            server.broadcast_to_clients = AsyncMock()
            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"settings": settings}
            module.web.json_response.side_effect = lambda data, status=200: (data, status)
            data, status = await server.set_audio_source_handler(request)
            assert status == 200
            assert data["settings"] == settings
            session.set_audio_capture_settings.assert_called_once_with(settings, persist=True)
            server.provider_manager._capture_audio_preferences.assert_called_once_with(session)
            server.broadcast_to_clients.assert_awaited_once_with({"type": "audio_source_changed"})

            server.broadcast_to_clients.reset_mock()
            session.set_audio_capture_settings.return_value = (False, "Selected audio window is unavailable")
            _, status = await server.set_audio_source_handler(request)
            assert status == 400
            server.broadcast_to_clients.assert_not_awaited()

    @async_test
    async def test_missing_saved_window_status_is_reported_before_capture_starts(self):
        with patch_modules({"aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
                                      "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock()}):
            import realtime_subtitle.web.web_server as module
            target = {"executable": "C:\\player.exe", "title": "Player"}
            settings = {"desktop_enabled": True, "desktop_mode": "window", "window": target}
            session = self.mock_session()
            session.audio_streamer = None
            session.get_audio_capture_settings.return_value = settings
            server = module.WebServer.__new__(module.WebServer)
            server.session = session
            request = AsyncMock()
            request.remote = "127.0.0.1"
            module.web.json_response.side_effect = lambda data, status=200: (data, status)
            with patch("realtime_subtitle.audio.window_audio.resolve_window", side_effect=[None, target]) as resolve:
                missing, status = await server.get_audio_source_handler(request)
                assert status == 200
                assert missing["capture_error"] == "Selected audio window is unavailable"
                assert missing["settings"]["window"] == target
                available, _ = await server.get_audio_source_handler(request)
                assert available["capture_error"] == ""
                assert resolve.call_args_list == [call(target, restore=True), call(target, restore=True)]
            session.set_audio_capture_settings.assert_not_called()

    @async_test
    async def test_audio_capture_details_and_window_list_are_localhost_only(self):
        with patch_modules({"aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
                                      "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock()}):
            import realtime_subtitle.web.web_server as module
            session = self.mock_session()
            server = module.WebServer(session, self.mock_logger())
            request = AsyncMock()
            request.remote = "192.168.1.5"
            module.web.json_response.side_effect = lambda data, status=200: (data, status)
            data, status = await server.get_audio_source_handler(request)
            assert status == 200
            assert "settings" not in data
            session.get_audio_capture_settings.assert_not_called()
            _, status = await server.audio_windows_handler(request)
            assert status == 403

    @async_test
    async def test_set_audio_source_valid(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            m_session = self.mock_session()
            m_logger = self.mock_logger()
            ws = WebServer(m_session, m_logger)

            # Prepare request
            payload = {"source": "microphone"}
            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = payload

            # Mock web.json_response
            web.json_response.side_effect = lambda data, status=200: (data, status)

            # Call handler
            response_data, status = await ws.set_audio_source_handler(request)

            # Verify
            assert status == 200
            assert response_data["status"] == "ok"
            m_session.set_audio_source.assert_called_once_with("microphone")

    @async_test
    async def test_set_audio_source_updates_provider_manager_preference(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            m_session = self.mock_session()
            m_session.get_audio_source.return_value = "microphone"
            ws = WebServer(m_session, self.mock_logger())
            ws.provider_manager = MagicMock()
            ws.provider_manager.audio_source = "system"

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"source": "microphone"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.set_audio_source_handler(request)

            assert status == 200
            assert response_data["source"] == "microphone"
            assert ws.provider_manager.audio_source == "microphone"

    def mock_manager(self):
        manager = MagicMock()
        manager.boot_id = "deadbeef"
        manager.provider = "gemini"
        manager.translation_mode = "one_way"
        manager.setup_required = True
        manager.apply_provider = AsyncMock(return_value={
            "started": False,
            "setup_required": True,
            "downgraded_two_way": False,
            "error": None,
        })
        return manager

    @async_test
    async def test_setup_rejected_from_non_loopback(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            ws.provider_manager = self.mock_manager()

            request = AsyncMock()
            request.remote = "10.0.0.5"
            request.json.return_value = {"provider": "gemini"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.setup_handler(request)

            assert status == 403
            assert response_data["status"] == "error"
            ws.provider_manager.apply_provider.assert_not_called()

    @async_test
    async def test_setup_rejected_when_locked(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = True
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            ws.provider_manager = self.mock_manager()

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"provider": "gemini"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.setup_handler(request)

            assert status == 403
            ws.provider_manager.apply_provider.assert_not_called()
            ws_module.LOCK_MANUAL_CONTROLS = False

    @async_test
    async def test_setup_applies_provider_from_loopback(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            ws.provider_manager = manager

            request = AsyncMock()
            request.remote = "127.0.0.1"
            # No api_key -> skip validation, provider switch only.
            request.json.return_value = {"provider": "gemini"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.setup_handler(request)

            assert status == 200
            assert response_data["status"] == "ok"
            assert response_data["boot_id"] == "deadbeef"
            manager.apply_provider.assert_awaited_once()

    @async_test
    async def test_setup_returns_503_when_provider_switch_busy(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            manager.apply_provider = AsyncMock(return_value={
                "started": False,
                "setup_required": False,
                "downgraded_two_way": False,
                "busy": True,
                "error": "Previous recognition session is still shutting down; please retry.",
            })
            ws.provider_manager = manager

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"provider": "gemini"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.setup_handler(request)

            assert status == 503
            assert response_data["status"] == "error"

    @async_test
    async def test_setup_forwards_target_lang_and_ui_translation_mode(self):
        config_mock = MagicMock()
        config_mock.canonicalize_language_code = lambda v: "ja" if v == "jp" else v
        config_mock.is_supported_language_code = lambda v: v in ("zh", "en", "ja")
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": config_mock,
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            ws.provider_manager = manager

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {
                "provider": "gemini",
                "target_lang": "jp",
                "ui_translation_mode": "fast",
            }
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.setup_handler(request)

            assert status == 200
            assert response_data["status"] == "ok"
            assert manager.apply_provider.await_args.kwargs["target_lang"] == "ja"
            assert manager.apply_provider.await_args.kwargs["ui_translation_mode"] == "fast"

    @async_test
    async def test_local_startup_setup_stays_paused_in_both_connection_modes(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            web.json_response.side_effect = lambda data, status=200: (data, status)
            for mode in ("direct", "relay"):
                ws = WebServer(self.mock_session(), self.mock_logger())
                manager = self.mock_manager()
                ws.provider_manager = manager
                ws._validate_relay_token = AsyncMock(return_value=(True, None, {}, False))
                request = AsyncMock()
                request.remote = "127.0.0.1"
                request.json.return_value = {
                    "provider": "local", "mode": mode,
                    "start_paused": True, "token": "saved-token",
                }
                _, status = await ws.setup_handler(request)
                assert status == 200
                assert manager.apply_provider.await_args.kwargs["start_paused"] is True

    @async_test
    async def test_first_resume_starts_ipc_for_deferred_local_session(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            session = self.mock_session()
            session.is_paused = True
            session.resume.return_value = True
            ws = WebServer(session, self.mock_logger())
            ws.get_api_key = lambda: "local-on-device"
            ws.provider_manager = self.mock_manager()
            ws.provider_manager._sync_ipc = AsyncMock()
            ws.broadcast_to_clients = AsyncMock()
            request = AsyncMock()
            request.remote = "127.0.0.1"
            web.json_response.side_effect = lambda data, status=200: (data, status)

            _, status = await ws.resume_handler(request)
            assert status == 200
            session.resume.assert_called_once()
            ws.provider_manager._sync_ipc.assert_awaited_once_with(True)

    @async_test
    async def test_resume_keeps_the_applied_two_way_mode(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            ws_module.TRANSLATION_MODE = "one_way"
            session = self.mock_session()
            session.is_paused = True
            session.resume.return_value = True
            ws = WebServer(session, self.mock_logger())
            ws.get_api_key = lambda: "local-on-device"
            ws.provider_manager = self.mock_manager()
            ws.provider_manager.translation_mode = "two_way"
            ws.provider_manager._sync_ipc = AsyncMock()
            ws.broadcast_to_clients = AsyncMock()
            request = AsyncMock()
            request.remote = "127.0.0.1"
            web.json_response.side_effect = lambda data, status=200: (data, status)

            _, status = await ws.resume_handler(request)
            assert status == 200
            assert session.resume.call_args.kwargs["translation"] == "two_way"

    @async_test
    async def test_pause_and_usage_limit_stop_ipc_and_sync_osc_state(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            session = self.mock_session()
            session.is_paused = False
            session.pause.return_value = True
            ws = WebServer(session, self.mock_logger())
            ws.provider_manager = self.mock_manager()
            ws.provider_manager._sync_ipc = AsyncMock()
            ws.ipc_server = MagicMock()
            ws.ipc_server.broadcast_osc_state = AsyncMock()
            ws.broadcast_to_clients = AsyncMock()
            request = AsyncMock()
            request.remote = "127.0.0.1"
            web.json_response.side_effect = lambda data, status=200: (data, status)

            _, status = await ws.pause_handler(request)
            assert status == 200
            ws.provider_manager._sync_ipc.assert_awaited_once_with(False)
            ws.ipc_server.broadcast_osc_state.assert_awaited_once_with()

            ws.provider_manager._sync_ipc.reset_mock()
            ws.ipc_server.broadcast_osc_state.reset_mock()
            from unittest.mock import patch
            with patch.object(ws_module, "stop_session", new=AsyncMock()):
                await ws.handle_usage_limit_pause("max_session")
            ws.provider_manager._sync_ipc.assert_awaited_once_with(False)
            ws.ipc_server.broadcast_osc_state.assert_awaited_once_with()

    @async_test
    async def test_listen_toggle_syncs_ipc_osc_state_after_updating_flag(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            session = self.mock_session()
            session.is_paused = False
            session.get_osc_translation_enabled.return_value = True
            ws = WebServer(session, self.mock_logger())
            ws.feature_packs = {"vrchat": True, "obs": False, "transcript": False}
            ws.listen_enabled = False
            ws._global_paused = False
            ws.provider_manager = self.mock_manager()
            ws.provider_manager._sync_ipc = AsyncMock()
            observed = []

            async def record_osc():
                observed.append(ws._is_others_sending_osc())

            ws.ipc_server = MagicMock()
            ws.ipc_server.broadcast_osc_state = AsyncMock(side_effect=record_osc)
            ws.broadcast_to_clients = AsyncMock()
            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"enabled": True}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            _, status = await ws.listen_enabled_post_handler(request)
            assert status == 200
            assert observed == [True]

    @async_test
    async def test_setup_invalid_provider(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            ws.provider_manager = self.mock_manager()

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"provider": "bogus"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.setup_handler(request)

            assert status == 400
            ws.provider_manager.apply_provider.assert_not_called()

    @async_test
    async def test_restart_reports_error_without_ignoring_when_session_start_fails(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            session = self.mock_session()
            session.get_translation_target_lang.return_value = "zh"
            session.get_target_langs.return_value = ("en", "zh")
            session.start.return_value = False
            ws = WebServer(session, self.mock_logger())
            ws.get_api_key = MagicMock(return_value="relay-token")
            ws.provider_manager = MagicMock()
            ws.provider_manager.translation_mode = "one_way"
            ws.provider_manager._sync_ipc = AsyncMock()
            ws.broadcast_to_clients = AsyncMock()

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"auto": True}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.restart_handler(request)

            assert status == 503
            assert response_data["message"] == "Recognition session could not start; please retry."
            assert "ignored" not in response_data["message"]
            session.stop.assert_called_once_with()
            session.start.assert_called_once()
            ws.provider_manager._sync_ipc.assert_not_awaited()

    @async_test
    async def test_restart_waits_for_provider_hot_switch_lifecycle_lock(self):
        """Regression: the startup relay setup (apply_provider) and a /restart
        overlapped; each started a stream and both stayed live, so the UI
        flickered between two interleaved hypotheses. /restart must not touch
        the session while the provider manager holds the lifecycle lock."""
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            session = self.mock_session()
            session.get_translation_target_lang.return_value = "zh"
            session.get_target_langs.return_value = ("en", "zh")
            session.start.return_value = True
            ws = WebServer(session, self.mock_logger())
            ws.get_api_key = MagicMock(return_value="relay-token")
            ws.provider_manager = MagicMock()
            ws.provider_manager.translation_mode = "none"
            ws.provider_manager.lifecycle_lock = asyncio.Lock()
            ws.provider_manager._sync_ipc = AsyncMock()
            ws.broadcast_to_clients = AsyncMock()

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"auto": True, "translation_mode": "none"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            await ws.provider_manager.lifecycle_lock.acquire()
            restart = asyncio.ensure_future(ws.restart_handler(request))
            for _ in range(5):
                await asyncio.sleep(0)
            assert not restart.done()
            session.stop.assert_not_called()
            session.start.assert_not_called()

            ws.provider_manager.lifecycle_lock.release()
            _response_data, status = await restart

            assert status == 200
            session.stop.assert_called_once_with()
            session.start.assert_called_once()

    @async_test
    async def test_account_web_login_url_uses_short_web_login_code(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.RELAY_AVAILABLE = True
            config.SUBTITLE_SERVER_URL = "https://subtitle.example"
            config.relay_rest_url.side_effect = lambda path="": "https://subtitle.example" + (path if str(path).startswith("/") else "/" + str(path))
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            manager.relay_token = "ss_token"
            ws.provider_manager = manager
            ws._server_request = AsyncMock(return_value=(200, {
                "web_login_code": "WEB-123",
                "expires_at": "2026-06-22T00:01:00.000Z",
            }))

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.query = {}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.account_web_login_url_handler(request)

            assert status == 200
            assert response_data["url"] == "https://subtitle.example/app/#/login?web_login_code=WEB-123"
            ws._server_request.assert_awaited_once_with("POST", "/me/web-login-code", token="ss_token")

    @async_test
    async def test_account_web_login_url_can_open_allowed_pages_after_login(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.RELAY_AVAILABLE = True
            config.SUBTITLE_SERVER_URL = "https://subtitle.example"
            config.relay_rest_url.side_effect = lambda path="": "https://subtitle.example" + (path if str(path).startswith("/") else "/" + str(path))
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            manager.relay_token = "ss_token"
            ws.provider_manager = manager
            ws._server_request = AsyncMock(return_value=(200, {
                "web_login_code": "WEB-123",
                "expires_at": "2026-06-22T00:01:00.000Z",
            }))

            web.json_response.side_effect = lambda data, status=200: (data, status)

            for next_path in ("/invite", "/tickets"):
                request = AsyncMock()
                request.remote = "127.0.0.1"
                request.query = {"next": next_path}

                response_data, status = await ws.account_web_login_url_handler(request)

                assert status == 200
                assert response_data["url"] == (
                    "https://subtitle.example/app/#/login?web_login_code=WEB-123"
                    f"&next=%2F{next_path.lstrip('/')}"
                )

    @async_test
    async def test_browser_and_login_urls_always_use_official_url_even_when_relay_mirror_active(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.RELAY_AVAILABLE = True
            config.RELAY_MODE = False
            config.SUBTITLE_SERVER_URL = "https://official.example"
            config.current_server_url.return_value = "https://relay-mirror.example"
            config.relay_rest_url.side_effect = (
                lambda path="": "https://relay-mirror.example"
                + (path if str(path).startswith("/") else "/" + str(path))
            )
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            manager.relay_token = "ss_token"
            ws.provider_manager = manager
            ws._server_request = AsyncMock(return_value=(200, {
                "web_login_code": "WEB-999",
                "expires_at": "2026-06-22T00:01:00.000Z",
            }))

            web.json_response.side_effect = lambda data, status=200: (data, status)

            # 1. Opening user web page in browser must use the official main URL.
            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.query = {}
            response_data, status = await ws.account_web_login_url_handler(request)
            assert status == 200
            assert response_data["url"] == "https://official.example/app/#/login?web_login_code=WEB-999"

            # 2. Dashboard link shown on the browser login callback page must use the official main URL.
            assert ws._dashboard_url() == "https://official.example/app/#/"

            # 3. /account/status must expose the official main URL to the UI.
            ws._server_request = AsyncMock(return_value=(200, {"display_name": "Alice", "trust_rank": "user"}))
            status_data, status_code = await ws.account_status_handler(request)
            assert status_code == 200
            assert status_data["server_url"] == "https://official.example"
            assert status_data["server_official_url"] == "https://official.example"

    @async_test
    async def test_account_ticket_proxies_use_the_saved_relay_token(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.RELAY_AVAILABLE = True
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws = WebServer(self.mock_session(), self.mock_logger())
            manager = self.mock_manager()
            manager.relay_token = "ss_token"
            ws.provider_manager = manager
            ws._server_request = AsyncMock(side_effect=[
                (200, {"tickets": [{"id": "ticket_abc"}]}),
                (200, {"unread_ticket_count": 1, "admin_initiated_count": 1}),
                (200, {"messages": [{"sender": "admin"}]}),
            ])
            web.json_response.side_effect = lambda data, status=200: (data, status)

            list_request = AsyncMock()
            list_request.remote = "127.0.0.1"
            detail_request = AsyncMock()
            detail_request.remote = "127.0.0.1"
            detail_request.match_info = {"ticket_id": "ticket_abc"}

            list_data, list_status = await ws.account_tickets_handler(list_request)
            unread_data, unread_status = await ws.account_ticket_unread_summary_handler(list_request)
            detail_data, detail_status = await ws.account_ticket_detail_handler(detail_request)

            assert list_status == 200
            assert list_data["tickets"][0]["id"] == "ticket_abc"
            assert unread_status == 200
            assert unread_data["admin_initiated_count"] == 1
            assert detail_status == 200
            assert detail_data["messages"][0]["sender"] == "admin"
            assert ws._server_request.await_args_list == [
                call("GET", "/me/tickets", token="ss_token"),
                call("GET", "/me/tickets/unread-summary", token="ss_token"),
                call("GET", "/me/tickets/ticket_abc", token="ss_token"),
            ]

    @async_test
    async def test_ui_config_exposes_client_version_policy(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.RELAY_AVAILABLE = True
            config.SUBTITLE_SERVER_URL = "https://subtitle.example"
            config.CLIENT_VERSION = "1.2.3"
            config.TRANSLATION_PROVIDER = "soniox"
            config.SONIOX_REGION = "us"
            config.SONIOX_CUSTOM_URL = ""
            config.ENABLE_SPEAKER_DIARIZATION = True
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            session = self.mock_session()
            session.get_translation_target_lang.return_value = "en"
            session.get_llm_refine_mode.return_value = "off"
            ws = WebServer(session, self.mock_logger())
            ws._server_request = AsyncMock(return_value=(200, {
                "client_latest_version": "1.4.0",
                "client_minimum_version": "1.1.0",
                "client_update_url": "https://subtitle.example/download",
                "client_update_notes": "Bug fixes",
            }))

            web.json_response.side_effect = lambda data, status=200: (data, status)
            response_data, status = await ws.ui_config_handler(AsyncMock())

            assert status == 200
            assert response_data["client_version"] == "1.2.3"
            assert response_data["client_latest_version"] == "1.4.0"
            assert response_data["client_minimum_version"] == "1.1.0"
            assert response_data["client_update_url"] == "https://subtitle.example/download"
            assert response_data["client_update_notes"] == "Bug fixes"

    @async_test
    async def test_set_audio_source_invalid(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.core.config as config
            config.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            m_session = self.mock_session()
            m_logger = self.mock_logger()
            ws = WebServer(m_session, m_logger)

            # Prepare request with invalid source
            payload = {"source": "invalid_source"}
            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = payload

            # Mock web.json_response
            web.json_response.side_effect = lambda data, status=200: (data, status)

            # After fix, it should NOT call set_audio_source
            m_session.set_audio_source.return_value = (False, "Invalid audio source")

            # Call handler
            response_data, status = await ws.set_audio_source_handler(request)

            # Verify
            assert status == 400
            assert response_data["status"] == "error"
            assert response_data["message"] == "Invalid audio source"
            m_session.set_audio_source.assert_not_called()

    @async_test
    async def test_overlay_rejected_when_locked(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = True
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            manager = MagicMock()
            manager.open.return_value = True
            ws = WebServer(self.mock_session(), self.mock_logger())
            ws.overlay_manager = manager

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"action": "toggle"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.overlay_post_handler(request)

            assert status == 403
            assert response_data["status"] == "error"
            manager.open.assert_not_called()
            ws_module.LOCK_MANUAL_CONTROLS = False

    @async_test
    async def test_microphone_device_rejected_when_locked(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = True
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            session = self.mock_session()
            ws = WebServer(session, self.mock_logger())

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"id": "mic-1"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.microphone_device_set_handler(request)

            assert status == 403
            assert response_data["status"] == "error"
            session.set_microphone_device_id.assert_not_called()
            ws_module.LOCK_MANUAL_CONTROLS = False

    @async_test
    async def test_microphone_device_updates_provider_manager_preference(self):
        with patch_modules({
            "aiohttp": MagicMock(),
            "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(),
            "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            ws_module.LOCK_MANUAL_CONTROLS = False
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            session = self.mock_session()
            session.get_microphone_device_id.return_value = "mic-1"
            ws = WebServer(session, self.mock_logger())
            ws.provider_manager = MagicMock()
            ws.provider_manager.microphone_device_id = ""
            ws._microphone_payload = lambda: {
                "available": True,
                "default": None,
                "devices": [{"id": "mic-1", "name": "Mic 1", "is_default": False}],
                "selected_id": "",
            }

            request = AsyncMock()
            request.remote = "127.0.0.1"
            request.json.return_value = {"id": "mic-1"}
            web.json_response.side_effect = lambda data, status=200: (data, status)

            response_data, status = await ws.microphone_device_set_handler(request)

            assert status == 200
            assert response_data["id"] == "mic-1"
            assert ws.provider_manager.microphone_device_id == "mic-1"
            session.set_microphone_device_id.assert_called_once_with("mic-1")


    @async_test
    async def test_shutdown_rejected_from_non_loopback(self):
        """W-03: /shutdown rejected from non-loopback remote via test client."""
        ensure_real_config()
        from aiohttp.test_utils import TestClient, TestServer
        from aiohttp import web
        import realtime_subtitle.web.web_server as ws_module

        session = self.mock_session()
        logger = self.mock_logger()
        shutdown_cb = MagicMock()
        ws = ws_module.WebServer(session, logger)
        ws.set_shutdown_callback(shutdown_cb)

        # Middleware to simulate remote IP on the aiohttp request
        @web.middleware
        async def simulate_remote_mw(request, handler):
            simulated = request.headers.get("X-Simulate-Remote")
            if simulated:
                try:
                    request._cache["remote"] = simulated
                except Exception:
                    pass
            return await handler(request)

        app = web.Application(middlewares=[
            simulate_remote_mw,
            ws_module.cache_bypass_middleware,
        ])
        app.router.add_post("/shutdown", ws.shutdown_handler)

        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # 1. Non-loopback request is rejected with 403
            resp = await client.post("/shutdown", headers={"X-Simulate-Remote": "10.0.0.5"})
            assert resp.status == 403
            data = await resp.json()
            assert data["status"] == "error"
            assert data["message"] == "localhost only"
            shutdown_cb.assert_not_called()

            # 2. Loopback request is accepted with 200
            resp2 = await client.post("/shutdown")
            assert resp2.status == 200
            data2 = await resp2.json()
            assert data2["status"] == "ok"
        finally:
            await client.close()

    @async_test
    async def test_all_control_endpoints_rejected_from_non_loopback(self):
        """W-03: every control endpoint and every account/credential read endpoint must
        reject non-loopback requests with 403.

        Built with a real TranscriptLogger instead of a mock: the rejection path logs
        through self.logger, and TranscriptLogger has neither .warning nor .error, so a
        mock would mask a crash on that path.
        """
        ensure_real_config()
        import realtime_subtitle.web.web_server as ws_module
        import realtime_subtitle.core.logger as logger_module

        session = self.mock_session()
        ws = ws_module.WebServer(session, logger_module.TranscriptLogger(enabled=False))
        ws.set_shutdown_callback(MagicMock())

        non_loopback_remote = "192.168.1.100"

        endpoints = [
            # session / audio control
            ("/shutdown", ws.shutdown_handler),
            ("/restart", ws.restart_handler),
            ("/pause", ws.pause_handler),
            ("/resume", ws.resume_handler),
            ("/audio-source", ws.set_audio_source_handler),
            ("/microphone-device", ws.microphone_device_set_handler),
            ("/output-device", ws.output_device_set_handler),
            ("/osc-translation", ws.osc_translation_set_handler),
            ("/furigana", ws.furigana_handler),
            ("/overlay", ws.overlay_post_handler),
            ("/vr-overlay", ws.vr_overlay_post_handler),
            # recognition / display preferences
            ("/segment-mode", ws.segment_mode_set_handler),
            ("/speaker-labels", ws.speaker_labels_set_handler),
            ("/llm-refine", ws.llm_refine_set_handler),
            ("/subtitle-font", ws.subtitle_font_post_handler),
            ("/subtitle-font/download", ws.subtitle_font_download_handler),
            ("/subtitle-font/download/cancel", ws.subtitle_font_download_cancel_handler),
            ("/window-on-top", ws.window_on_top_handler),
            ("/window-theme", ws.window_theme_handler),
            # account / credential status
            ("/api-key-status", ws.api_key_status_handler),
            ("/api/ipc_status", ws.ipc_status_handler),
            ("/account/registration-info", ws.account_registration_info_handler),
            ("/account/status", ws.account_status_handler),
            ("/account/balance", ws.account_balance_handler),
            ("/account/pricing", ws.account_pricing_handler),
            ("/account/usage", ws.account_usage_handler),
            ("/account/invite", ws.account_invite_handler),
        ]

        for path, handler in endpoints:
            req = AsyncMock(remote=non_loopback_remote, path=path)
            resp = await handler(req)
            assert resp.status == 403, f"{path} did not return 403"
            data = json.loads(resp.body.decode("utf-8")) if hasattr(resp, "body") else {}
            assert data.get("status") == "error", f"{path} did not return error status"
            assert data.get("message") == "localhost only", f"{path} did not return 'localhost only'"

    @async_test
    async def test_settings_unsaved_discarded_broadcasts_for_loopback_only(self):
        with patch_modules({
            "aiohttp": MagicMock(), "aiohttp.web": MagicMock(),
            "realtime_subtitle.core.config": MagicMock(), "realtime_subtitle.llm.llm_client": MagicMock(),
        }):
            import realtime_subtitle.web.web_server as ws_module
            from realtime_subtitle.web.web_server import WebServer
            import aiohttp.web as web

            ws_module.LOCK_MANUAL_CONTROLS = False
            ws = WebServer(self.mock_session(), self.mock_logger())
            ws.broadcast_to_clients = AsyncMock()
            web.json_response.side_effect = lambda data, status=200: (data, status)

            remote_req = AsyncMock(remote="192.168.1.50")
            resp, status = await ws.settings_unsaved_discarded_handler(remote_req)
            assert status == 403
            ws.broadcast_to_clients.assert_not_awaited()

            local_req = AsyncMock(remote="127.0.0.1")
            resp, status = await ws.settings_unsaved_discarded_handler(local_req)
            assert status == 200
            assert resp == {"status": "ok"}
            ws.broadcast_to_clients.assert_awaited_once_with({"type": "settings_unsaved_discarded"})

            ws_module.LOCK_MANUAL_CONTROLS = True
            ws.broadcast_to_clients.reset_mock()
            resp, status = await ws.settings_unsaved_discarded_handler(local_req)
            assert status == 403
            ws.broadcast_to_clients.assert_not_awaited()
