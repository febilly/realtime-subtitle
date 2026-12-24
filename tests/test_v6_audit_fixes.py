"""Regression tests for v6 audit fixes:
1. POST /feature-packs persistence & strict validation + GET /ui-config feature_packs.
2. POST /api/test-key env-key precedence (use_env=True and empty api_key).
3. /local-inference/probe translation_enabled & timeout + LocalSubtitleSession._check_models timeout.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import realtime_subtitle.local_inference.remote_client  # noqa: F401
from module_stubs import patch_modules, pop_module


@pytest.fixture
def web_module():
    from realtime_subtitle.sessions.local_session import config as real_config

    with patch_modules({"realtime_subtitle.core.config": real_config}):
        pop_module("realtime_subtitle.web.web_server")
        import realtime_subtitle.web.web_server as web_server

        yield web_server


def _make_dummy_session():
    session = MagicMock()
    session.is_paused = False
    session.get_audio_source.return_value = "system"
    session.get_target_langs.return_value = ("zh", "en")
    session.get_translation_target_lang.return_value = "zh"
    session.get_llm_refine_mode.return_value = "off"
    session.get_translation_mode.return_value = "fast"
    session.get_segment_mode.return_value = "sentence"
    session.translation = "one_way"
    return session


# ---------------------------------------------------------------------------
# 1. POST /feature-packs persistence & validation + GET /ui-config
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_feature_packs_post_persists_to_local_store(monkeypatch, web_module):
    stored = {
        "featurePacks.v1": json.dumps({
            "version": 1,
            "confirmed": False,
            "isUpgrade": True,
            "enabled": {"vrchat": True, "learning": True, "obs": False, "transcript": False},
        }),
    }
    merge_calls = []

    def fake_merge(updates=None, removals=None):
        merge_calls.append((updates, removals))
        if updates:
            stored.update(updates)
        return dict(stored)

    monkeypatch.setattr(web_module.local_store, "load", lambda: dict(stored))
    monkeypatch.setattr(web_module.local_store, "merge", fake_merge)

    ws_srv = web_module.WebServer(_make_dummy_session(), MagicMock())
    ws_srv.broadcast_to_clients = AsyncMock()

    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/feature-packs",
            json={"packs": {"vrchat": False, "obs": True}},
        )
        assert resp.status == 200
        body = await resp.json()
        expected = {"vrchat": False, "learning": True, "obs": True, "transcript": False}
        assert body == {"status": "ok", "packs": expected}

    assert "featurePacks.v1" in stored
    persisted = json.loads(stored["featurePacks.v1"])
    assert persisted["confirmed"] is True
    assert persisted["version"] == 1
    assert persisted["isUpgrade"] is True
    assert persisted["enabled"] == expected
    assert any(u and "featurePacks.v1" in u for u, _ in merge_calls)


@pytest.mark.asyncio
async def test_feature_packs_post_preserves_unconfirmed_startup_sync(monkeypatch, web_module):
    stored = {}
    merge_calls = []

    def fake_merge(updates=None, removals=None):
        merge_calls.append((updates, removals))
        if updates:
            stored.update(updates)
        return dict(stored)

    monkeypatch.setattr(web_module.local_store, "load", lambda: dict(stored))
    monkeypatch.setattr(web_module.local_store, "merge", fake_merge)

    ws_srv = web_module.WebServer(_make_dummy_session(), MagicMock())
    ws_srv.broadcast_to_clients = AsyncMock()

    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/feature-packs",
            json={
                "packs": {"vrchat": False, "learning": False, "obs": False, "transcript": False},
                "confirmed": False,
                "isUpgrade": False,
            },
        )
        assert resp.status == 200

    persisted = json.loads(stored["featurePacks.v1"])
    assert persisted == {
        "version": 1,
        "confirmed": False,
        "isUpgrade": False,
        "enabled": {"vrchat": False, "learning": False, "obs": False, "transcript": False},
    }


@pytest.mark.asyncio
async def test_feature_packs_post_ignores_unconfirmed_sync_after_confirmed(monkeypatch, web_module):
    original_packs = {"vrchat": True, "learning": False, "obs": True, "transcript": False}
    stored = {
        "featurePacks.v1": json.dumps({
            "version": 1,
            "confirmed": True,
            "isUpgrade": False,
            "enabled": original_packs,
        }),
    }
    merge_mock = MagicMock()

    monkeypatch.setattr(web_module.local_store, "load", lambda: dict(stored))
    monkeypatch.setattr(web_module.local_store, "merge", merge_mock)

    ws_srv = web_module.WebServer(_make_dummy_session(), MagicMock())
    ws_srv.broadcast_to_clients = AsyncMock()

    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        ws_srv.broadcast_to_clients.reset_mock()
        resp = await client.post(
            "/feature-packs",
            json={
                "packs": {"vrchat": False, "learning": False, "obs": False, "transcript": False},
                "confirmed": False,
                "isUpgrade": False,
            },
        )
        assert resp.status == 200
        body = await resp.json()
        assert body == {"status": "ok", "packs": original_packs}

    assert ws_srv.get_feature_packs_state() == original_packs
    merge_mock.assert_not_called()
    ws_srv.broadcast_to_clients.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_payload",
    [
        {"packs": "not-a-dict"},
        {"packs": ["vrchat"]},
        {"packs": None},
        {"packs": {}},
        {},
        {"packs": {"unknown_pack": True}},
        {"packs": {"vrchat": True, "unknown_pack": False}},
        {"packs": {"vrchat": "true"}},
        {"packs": {"vrchat": 1}},
        {"packs": {"vrchat": None}},
        {"packs": {"vrchat": True, "obs": "false"}},
    ],
)
async def test_feature_packs_post_rejects_invalid_packs(monkeypatch, web_module, bad_payload):
    merge_mock = MagicMock()
    monkeypatch.setattr(web_module.local_store, "load", lambda: {})
    monkeypatch.setattr(web_module.local_store, "merge", merge_mock)

    ws_srv = web_module.WebServer(_make_dummy_session(), MagicMock())
    ws_srv.broadcast_to_clients = AsyncMock()
    before = ws_srv.get_feature_packs_state()

    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/feature-packs", json=bad_payload)
        assert resp.status == 400
        body = await resp.json()
        assert body["status"] == "error"

    assert ws_srv.get_feature_packs_state() == before
    merge_mock.assert_not_called()


@pytest.mark.asyncio
async def test_ui_config_includes_feature_packs(monkeypatch, web_module):
    monkeypatch.setattr(
        web_module.local_store,
        "load",
        lambda: {
            "featurePacks.v1": json.dumps({
                "version": 1,
                "confirmed": True,
                "isUpgrade": False,
                "enabled": {"vrchat": True, "learning": False, "obs": True, "transcript": False},
            }),
        },
    )
    monkeypatch.setattr(web_module.config, "RELAY_AVAILABLE", False)
    monkeypatch.setattr(web_module.config, "RELAY_MODE", False)

    ws_srv = web_module.WebServer(_make_dummy_session(), MagicMock())
    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/ui-config")
        assert resp.status == 200
        data = await resp.json()
        assert data["feature_packs"] == {
            "vrchat": True,
            "learning": False,
            "obs": True,
            "transcript": False,
        }


# ---------------------------------------------------------------------------
# 2. POST /api/test-key env-key testing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_test_key_prefers_env_key_on_use_env_or_empty_api_key(monkeypatch, web_module):
    monkeypatch.setattr(web_module.local_store, "load", lambda: {})
    monkeypatch.setattr(web_module.local_store, "merge", lambda updates=None, removals=None: {})
    monkeypatch.setenv("SONIOX_API_KEY", "env-soniox-key")
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")

    ws_srv = web_module.WebServer(_make_dummy_session(), MagicMock())
    ws_srv.provider_manager = SimpleNamespace(
        relay_token="",
        runtime_keys={"soniox": "old-ui-soniox-key", "gemini": "old-ui-gemini-key"},
    )
    validate_mock = MagicMock(return_value=(True, ""))
    monkeypatch.setattr(ws_srv, "_validate_provider_key", validate_mock)

    app = ws_srv.create_app()
    async with TestClient(TestServer(app)) as client:
        # (a) Explicit use_env=True must test env key even when runtime_keys & api_key exist
        r1 = await client.post(
            "/api/test-key",
            json={"service": "soniox", "api_key": "typed-key", "use_env": True},
        )
        assert r1.status == 200
        assert validate_mock.call_args.args[:2] == ("soniox", "env-soniox-key")

        # (b) Empty api_key="" with env key present must test env key (not masked by runtime_keys)
        validate_mock.reset_mock()
        r2 = await client.post(
            "/api/test-key",
            json={"service": "soniox", "api_key": ""},
        )
        assert r2.status == 200
        assert validate_mock.call_args.args[:2] == ("soniox", "env-soniox-key")

        # Same for gemini
        validate_mock.reset_mock()
        r3 = await client.post(
            "/api/test-key",
            json={"service": "gemini", "api_key": ""},
        )
        assert r3.status == 200
        assert validate_mock.call_args.args[:2] == ("gemini", "env-gemini-key")

        # (c) Non-empty api_key without use_env preserves existing behavior
        validate_mock.reset_mock()
        r4 = await client.post(
            "/api/test-key",
            json={"service": "soniox", "api_key": "explicit-user-key"},
        )
        assert r4.status == 200
        assert validate_mock.call_args.args[:2] == ("soniox", "explicit-user-key")

        # (d) use_env=True when env key is absent must fail with 400 (do not fall back to runtime_keys)
        monkeypatch.delenv("SONIOX_API_KEY", raising=False)
        validate_mock.reset_mock()
        r5 = await client.post(
            "/api/test-key",
            json={"service": "soniox", "use_env": True},
        )
        assert r5.status == 400
        validate_mock.assert_not_called()

        # (e) Empty api_key="" without env key still falls back to runtime_keys
        r6 = await client.post(
            "/api/test-key",
            json={"service": "soniox", "api_key": ""},
        )
        assert r6.status == 200
        assert validate_mock.call_args.args[:2] == ("soniox", "old-ui-soniox-key")


# ---------------------------------------------------------------------------
# 3. /local-inference/probe translation_enabled & timeout + LocalSubtitleSession
# ---------------------------------------------------------------------------


def test_probe_supports_translation_enabled_and_timeout(monkeypatch, web_module):
    module = web_module
    asr_only_status = {
        "ready": True,
        "models": {"qwen3-asr": {"ready": True}, "hymt2": {"ready": False}},
    }
    probe = Mock(return_value=asr_only_status)
    monkeypatch.setattr("realtime_subtitle.local_inference.remote_client.probe_remote_server", probe)
    monkeypatch.setattr(module, "LOCK_MANUAL_CONTROLS", False)
    monkeypatch.setattr(module, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status)))

    instance = SimpleNamespace(_is_loopback_request=lambda request: True)

    # translation_enabled=False + custom timeout=25 -> ASR-only server is ready
    req_asr_only = SimpleNamespace(
        json=AsyncMock(return_value={
            "server_url": "ws://127.0.0.1:18775",
            "translation_enabled": False,
            "timeout": 25,
        })
    )
    data, status = asyncio.run(module.WebServer.local_inference_probe_handler(instance, req_asr_only))
    assert status == 200
    assert data["remote_status"]["ready"] is True
    assert "error" not in data["remote_status"]
    probe.assert_called_once_with("ws://127.0.0.1:18775", timeout=25.0)

    # Default (translation_enabled omitted) -> requires translation readiness
    probe.reset_mock()
    req_default = SimpleNamespace(
        json=AsyncMock(return_value={"server_url": "ws://127.0.0.1:18775"})
    )
    data_def, status_def = asyncio.run(module.WebServer.local_inference_probe_handler(instance, req_default))
    assert status_def == 200
    assert data_def["remote_status"]["ready"] is False
    probe.assert_called_once_with("ws://127.0.0.1:18775", timeout=10)


@pytest.mark.parametrize(
    "bad_extra",
    [
        {"timeout": 0},
        {"timeout": 0.5},
        {"timeout": 61},
        {"timeout": -5},
        {"timeout": float("nan")},
        {"timeout": float("inf")},
        {"timeout": True},
        {"timeout": "invalid"},
        {"translation_enabled": "false"},
    ],
)
def test_probe_rejects_invalid_timeout_or_translation_enabled(monkeypatch, web_module, bad_extra):
    module = web_module
    probe = Mock(side_effect=AssertionError("invalid probe params reached network"))
    monkeypatch.setattr("realtime_subtitle.local_inference.remote_client.probe_remote_server", probe)
    monkeypatch.setattr(module, "LOCK_MANUAL_CONTROLS", False)
    monkeypatch.setattr(module, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status)))

    payload = {"server_url": "ws://127.0.0.1:18775", **bad_extra}
    request = SimpleNamespace(json=AsyncMock(return_value=payload))
    instance = SimpleNamespace(_is_loopback_request=lambda request: True)
    _, status = asyncio.run(module.WebServer.local_inference_probe_handler(instance, request))
    assert status == 400
    probe.assert_not_called()


def test_local_session_check_models_uses_configured_remote_timeout(monkeypatch):
    from realtime_subtitle.sessions.local_session import LocalInferenceSession

    probe = Mock(return_value={"ready": True, "models": {"qwen3-asr": {"ready": True}, "hymt2": {"ready": True}}})
    monkeypatch.setattr("realtime_subtitle.local_inference.remote_client.probe_remote_server", probe)

    session = object.__new__(LocalInferenceSession)
    session._inference_backend = "remote"
    session._server_url = "ws://127.0.0.1:18775"
    session._remote_timeout = 37.5

    session._check_models(translation_enabled=True, prepare_remote=True)
    probe.assert_called_once_with("ws://127.0.0.1:18775", timeout=37.5)
