"""The balance endpoint's view of subscription quota.

/billing/summary reports a subscription's pools for every model the plan funds.
The client only ever runs one model at a time, so quota attached to a different
model must not reach the UI: it would both display credits this session cannot
spend and count towards whether the session can afford to start.
"""

import importlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from module_stubs import pop_module, set_module


@pytest.fixture
def web_server_runtime():
    previous_config = pop_module("realtime_subtitle.core.config")
    previous_web_server = pop_module("realtime_subtitle.web.web_server")
    try:
        config = importlib.import_module("realtime_subtitle.core.config")
        web_server = importlib.import_module("realtime_subtitle.web.web_server")
        yield config, web_server.WebServer
    finally:
        pop_module("realtime_subtitle.web.web_server")
        pop_module("realtime_subtitle.core.config")
        if previous_web_server is not None:
            set_module("realtime_subtitle.web.web_server", previous_web_server)
        if previous_config is not None:
            set_module("realtime_subtitle.core.config", previous_config)


SUMMARY = {
    "prepaid_balance": 40,
    "apis": [
        {
            "name": "soniox",
            "provider": "soniox",
            "prepaid_balance": 40,
            "subscriptions": [
                {
                    "subscription_id": 1,
                    "plan_name": "Monthly",
                    "model_name": "stt-rt-v5",
                    "period": "daily",
                    "quota_credits": 600,
                    "used_credits": 0,
                    "remaining_credits": 600,
                    "expires_at": "2026-11-02T00:00:00.000Z",
                },
                {
                    "subscription_id": 1,
                    "plan_name": "Monthly",
                    "model_name": "stt-rt-v9",
                    "period": "daily",
                    "quota_credits": 900,
                    "used_credits": 0,
                    "remaining_credits": 900,
                    "expires_at": "2026-11-02T00:00:00.000Z",
                },
            ],
            "models": [
                {
                    "model_name": "stt-rt-v5",
                    "price_per_second": 0.5,
                    "free": {"pools": [{"period": "daily", "remaining": 10}]},
                }
            ],
        }
    ],
}


async def _balance_payload(config, WebServer, monkeypatch, summary, query=None, soniox_model="stt-rt-v5"):
    monkeypatch.setattr(config, "RELAY_AVAILABLE", True, raising=False)
    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "soniox", raising=False)
    monkeypatch.setattr(config, "SONIOX_MODEL", soniox_model, raising=False)
    server = WebServer(MagicMock(), MagicMock())
    server.provider_manager = SimpleNamespace(relay_token="ss_test")
    server._server_request = AsyncMock(return_value=(200, summary))
    request = SimpleNamespace(query=query or {})

    response = await server.account_balance_handler(request)

    return json.loads(response.body.decode("utf-8"))


@pytest.mark.asyncio
async def test_only_pools_that_can_pay_for_the_active_model_are_returned(
    monkeypatch, web_server_runtime
):
    config, WebServer = web_server_runtime

    payload = await _balance_payload(config, WebServer, monkeypatch, SUMMARY)

    assert payload["model"] == "stt-rt-v5"
    assert [pool["model_name"] for pool in payload["subscriptions"]] == ["stt-rt-v5"]
    assert payload["subscriptions"][0]["remaining_credits"] == 600
    assert payload["prepaid_balance"] == 40
    assert payload["price_per_second"] == 0.5


@pytest.mark.asyncio
async def test_a_pool_without_a_model_is_kept(monkeypatch, web_server_runtime):
    config, WebServer = web_server_runtime
    summary = json.loads(json.dumps(SUMMARY))
    summary["apis"][0]["subscriptions"][1].pop("model_name")

    payload = await _balance_payload(config, WebServer, monkeypatch, summary)

    # An unscoped pool funds whatever the API offers, so it cannot be dropped.
    assert len(payload["subscriptions"]) == 2


@pytest.mark.asyncio
async def test_no_subscription_yields_an_empty_list(monkeypatch, web_server_runtime):
    config, WebServer = web_server_runtime
    summary = json.loads(json.dumps(SUMMARY))
    summary["apis"][0]["subscriptions"] = []

    payload = await _balance_payload(config, WebServer, monkeypatch, summary)

    assert payload["subscriptions"] == []


@pytest.mark.asyncio
async def test_shared_llm_subscription_is_forwarded_without_model_filtering(
    monkeypatch, web_server_runtime
):
    config, WebServer = web_server_runtime
    summary = json.loads(json.dumps(SUMMARY))
    summary["llm_subscription"] = {"pools": [{
        "subscription_id": "subscription_shared",
        "plan_name": "Monthly",
        "period": "daily",
        "max_credits": 100,
        "remaining": 70,
        "expires_at": "2026-11-02T00:00:00.000Z",
    }]}

    payload = await _balance_payload(config, WebServer, monkeypatch, summary)

    assert payload["llm_subscription"] == summary["llm_subscription"]
    assert [pool["model_name"] for pool in payload["subscriptions"]] == ["stt-rt-v5"]


@pytest.mark.asyncio
async def test_gemini_uses_the_configured_relay_model_for_subscription_filtering(
    monkeypatch, web_server_runtime
):
    config, WebServer = web_server_runtime
    monkeypatch.setattr(config, "GEMINI_MODEL", "gemini-custom-live", raising=False)
    summary = {
        "prepaid_balance": 0,
        "apis": [
            {
                "name": "gemini",
                "provider": "gemini",
                "subscriptions": [
                    {
                        "model_name": "models/gemini-3.5-live-translate-preview",
                        "remaining_credits": 100,
                    },
                    {
                        "model_name": "models/gemini-custom-live",
                        "remaining_credits": 200,
                    },
                ],
                "models": [
                    {
                        "model_name": "models/gemini-custom-live",
                        "price_per_second": 0.75,
                        "free": {"pools": []},
                    }
                ],
            }
        ],
    }

    payload = await _balance_payload(
        config, WebServer, monkeypatch, summary, {"provider": "gemini"}
    )

    assert payload["model"] == "models/gemini-custom-live"
    assert [pool["model_name"] for pool in payload["subscriptions"]] == [
        "models/gemini-custom-live"
    ]
    assert payload["price_per_second"] == 0.75


@pytest.mark.asyncio
async def test_unsettled_session_ids_are_forwarded_when_present(monkeypatch, web_server_runtime):
    config, WebServer = web_server_runtime
    summary = json.loads(json.dumps(SUMMARY))
    summary["active_sessions"] = 1
    summary["unsettled_session_ids"] = ["session_active_1"]

    payload = await _balance_payload(config, WebServer, monkeypatch, summary)

    assert payload["active_sessions"] == 1
    assert payload["unsettled_session_ids"] == ["session_active_1"]

    legacy_payload = await _balance_payload(config, WebServer, monkeypatch, SUMMARY)
    assert "unsettled_session_ids" not in legacy_payload


@pytest.mark.asyncio
async def test_models_of_one_api_share_its_subscription_and_price(monkeypatch, web_server_runtime):
    """Every model the server lists under one API bills on that API's single
    row, so a plan labelled stt-rt-v5 also pays for stt-rt-v6."""
    config, WebServer = web_server_runtime
    summary = json.loads(json.dumps(SUMMARY))
    summary["apis"][0]["models"].append(
        {"model_name": "stt-rt-v6", "price_per_second": 0.5, "free": {"pools": []}}
    )

    payload = await _balance_payload(config, WebServer, monkeypatch, summary, soniox_model="stt-rt-v6")

    assert payload["model"] == "stt-rt-v6"
    assert [pool["model_name"] for pool in payload["subscriptions"]] == ["stt-rt-v5"]
    assert payload["price_per_second"] == 0.5


@pytest.mark.asyncio
async def test_model_the_server_does_not_list_yet_uses_the_api_price(monkeypatch, web_server_runtime):
    config, WebServer = web_server_runtime

    payload = await _balance_payload(config, WebServer, monkeypatch, SUMMARY, soniox_model="stt-rt-v6")

    assert payload["price_per_second"] == 0.5
