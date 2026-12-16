"""Selectable recognition models per provider (config side)."""

import importlib

import pytest
from module_stubs import pop_module, set_module


@pytest.fixture
def fresh_config(monkeypatch):
    def load(**env):
        for name in ("SONIOX_MODEL", "GEMINI_MODEL"):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        pop_module("realtime_subtitle.core.config")
        return importlib.import_module("realtime_subtitle.core.config")

    previous = pop_module("realtime_subtitle.core.config")
    try:
        yield load
    finally:
        pop_module("realtime_subtitle.core.config")
        if previous is not None:
            set_module("realtime_subtitle.core.config", previous)


def test_default_provider_models(fresh_config):
    config = fresh_config()

    assert config.SONIOX_MODEL == "stt-rt-v5"
    assert config.default_provider_model("soniox") == "stt-rt-v5"
    assert config.GEMINI_MODEL == "gemini-4-live-translate"
    assert config.default_provider_model("gemini") == "gemini-4-live-translate"
    assert config.relay_model_name("soniox") == "stt-rt-v5"
    assert config.relay_model_name("gemini") == "models/gemini-4-live-translate"
    options = config.provider_model_options("gemini")
    assert [(o["id"], o["latest"]) for o in options] == [
        ("gemini-4-live-translate", True),
        ("gemini-3.5-live-translate-preview", False),
    ]


def test_switching_models_accepts_only_offered_ones(fresh_config):
    config = fresh_config()

    soniox_options = config.provider_model_options("soniox")
    assert [(o["id"], o["latest"], o.get("sunset_date")) for o in soniox_options] == [
        ("stt-rt-v6", True, None),
        ("stt-rt-v5", False, "2027-01-31"),
    ]
    assert config.set_provider_model("soniox", "stt-rt-v6") == "stt-rt-v6"
    assert config.SONIOX_MODEL == "stt-rt-v6"
    assert config.set_provider_model("soniox", "stt-rt-v99") == "stt-rt-v6"
    assert config.set_provider_model("soniox", "stt-rt-v5") == "stt-rt-v5"
    assert config.SONIOX_MODEL == "stt-rt-v5"
    assert config.set_provider_model("gemini", "models/gemini-3.5-live-translate-preview") == (
        "gemini-3.5-live-translate-preview"
    )
    assert config.relay_model_name("gemini") == "models/gemini-3.5-live-translate-preview"
    assert config.set_provider_model("local", "stt-rt-v6") is None


def test_a_model_pinned_in_env_stays_selectable(fresh_config):
    config = fresh_config(GEMINI_MODEL="models/gemini-custom-live")

    assert config.GEMINI_MODEL == "gemini-custom-live"
    assert config.provider_model_options("gemini")[-1] == {
        "id": "gemini-custom-live", "label": "gemini-custom-live", "latest": False,
    }
    config.set_provider_model("gemini", "gemini-4-live-translate")
    assert config.set_provider_model("gemini", "gemini-custom-live") == "gemini-custom-live"
