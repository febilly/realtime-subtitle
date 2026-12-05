import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

# Imported here so the web_module fixture's sys.modules restore cannot drop it
# between tests, which would leave monkeypatch patching a stale module.
import realtime_subtitle.local_inference.remote_client
from module_stubs import patch_modules, pop_module


@pytest.fixture
def web_module():
    # Legacy suites leave a minimal config stub in sys.modules at collection.
    # Import the actual handler against the retained real session config.
    from realtime_subtitle.sessions.local_session import config
    # Restore the module cache too: later legacy suites intentionally import
    # WebServer against their own aiohttp/config stubs.
    with patch_modules({"realtime_subtitle.core.config": config}):
        pop_module("realtime_subtitle.web.web_server")
        import realtime_subtitle.web.web_server as web_server
        yield web_server


@pytest.mark.parametrize("payload", [None, [], {"server_url": "file:///private"}, {"server_url": ""}])
def test_probe_rejects_invalid_payload_before_network(monkeypatch, payload, web_module):
    module = web_module
    probe = Mock(side_effect=AssertionError("invalid endpoint reached network"))
    monkeypatch.setattr("realtime_subtitle.local_inference.remote_client.probe_remote_server", probe)
    monkeypatch.setattr(module, "LOCK_MANUAL_CONTROLS", False)
    monkeypatch.setattr(module, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status)))
    request = SimpleNamespace(json=AsyncMock(return_value=payload))
    instance = SimpleNamespace(_is_loopback_request=lambda request: True)
    _, status = asyncio.run(module.WebServer.local_inference_probe_handler(instance, request))
    assert status == 400
    probe.assert_not_called()


def test_probe_uses_bounded_ws_health_and_normalizes_required_model_status(monkeypatch, web_module):
    module = web_module
    probe = Mock(return_value={"ready": False, "models": {"qwen3-asr": {"ready": True}, "hymt2": {"ready": True}}})
    monkeypatch.setattr("realtime_subtitle.local_inference.remote_client.probe_remote_server", probe)
    monkeypatch.setattr(module, "LOCK_MANUAL_CONTROLS", False)
    monkeypatch.setattr(module, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status)))
    request = SimpleNamespace(json=AsyncMock(return_value={"server_url": "http://127.0.0.1:18775/"}))
    instance = SimpleNamespace(_is_loopback_request=lambda request: True)
    data, status = asyncio.run(module.WebServer.local_inference_probe_handler(instance, request))
    assert status == 200 and data["remote_status"]["ready"]
    assert data["server_url"] == "ws://127.0.0.1:18775"
    probe.assert_called_once_with("ws://127.0.0.1:18775", timeout=10)
    instance._is_loopback_request = lambda request: False
    _, status = asyncio.run(module.WebServer.local_inference_probe_handler(instance, request))
    assert status == 403 and probe.call_count == 1


def test_bad_remote_config_does_not_partially_switch_backend(monkeypatch):
    from realtime_subtitle.sessions.local_session import config
    monkeypatch.setattr(config, "LOCAL_INFERENCE_BACKEND", "local")
    monkeypatch.setattr(config, "LOCAL_INFERENCE_SERVER_URL", "ws://127.0.0.1:18775")
    with pytest.raises(ValueError):
        config.set_local_inference_config(backend="remote", server_url="file:///private")
    assert config.LOCAL_INFERENCE_BACKEND == "local"
    with pytest.raises(ValueError):
        config.set_local_inference_config(backend="remote", remote_timeout_seconds=float("nan"))
    assert config.LOCAL_INFERENCE_BACKEND == "local"


def test_relay_setup_returns_400_for_local_startup_error_instead_of_forcing_login(monkeypatch, web_module):
    module = web_module
    monkeypatch.setattr(module, "LOCK_MANUAL_CONTROLS", False)
    monkeypatch.setattr(module.config, "RELAY_AVAILABLE", True)
    monkeypatch.setattr(module, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status)))

    manager = SimpleNamespace(
        boot_id="boot-1",
        relay_token="ss_token",
        provider="local",
        mode="relay",
        translation_mode="one_way",
        setup_required=True,
        apply_provider=AsyncMock(return_value={
            "started": False,
            "setup_required": True,
            "error": "Qwen3-ASR 未就绪",
        }),
    )
    instance = SimpleNamespace(
        provider_manager=manager,
        offline_mode=False,
        _is_loopback_request=lambda request: True,
        _validate_relay_token=AsyncMock(return_value=(True, None, {}, False)),
        _setup_response=module.WebServer._setup_response,
    )
    request = SimpleNamespace(json=AsyncMock(return_value={
        "provider": "local",
        "mode": "relay",
        "token": "ss_token",
        "local_config": {"backend": "local"},
    }))

    data, status = asyncio.run(module.WebServer.setup_handler(instance, request))
    assert status == 400
    assert data["status"] == "error"
    assert data["message"] == "Qwen3-ASR 未就绪"
    assert "setup_required" not in data


def test_default_remote_timeout_is_10_seconds():
    import inspect
    from realtime_subtitle.sessions.local_session import config
    from realtime_subtitle.local_inference import remote_client

    assert config.LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS == 10.0
    assert inspect.signature(remote_client.probe_remote_server).parameters["timeout"].default == 10.0
    assert inspect.signature(remote_client.RemoteSubtitleStreamClient.__init__).parameters["timeout"].default == 10.0
