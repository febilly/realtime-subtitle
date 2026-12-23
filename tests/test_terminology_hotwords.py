from unittest.mock import AsyncMock

import pytest

from realtime_subtitle.llm.terminology import TerminologyManager
from realtime_subtitle.speak.config import SpeakConfig
from realtime_subtitle.speak.hot_words import load_hotword_entries
from realtime_subtitle.speak.qwen_asr_client import QwenAudio3WsClient
from realtime_subtitle.speak.speak_session import SpeakSession
from realtime_subtitle.speak.translator import DeepSeekStreamingTranslator


def test_terminology_manager_matches_bundled_ja_terms():
    manager = TerminologyManager()
    hints = manager.get_terminology_hints("我想换个模型", "ja")
    assert hints is not None
    assert "Terminology hints" in hints
    assert "'模型'" in hints
    assert "アバター" in hints
    assert manager.get_terminology_hints("hello", "ja") is None


def test_terminology_manager_private_overrides_and_language_alias(tmp_path):
    public = tmp_path / "public"
    private = tmp_path / "private"
    public.mkdir()
    private.mkdir()
    (public / "zh-cn.csv").write_text(
        "keywords,instruction\n"
        "模型; avatar,Use X for avatars\n"
        "# comment,ignored\n"
        ",\n",
        encoding="utf-8",
    )
    (private / "zh-cn.csv").write_text(
        "keywords,instruction\n地图;世界,Use Y for worlds\n",
        encoding="utf-8",
    )
    manager = TerminologyManager(str(public), str(private))
    hints = manager.get_terminology_hints("avatar 地图", "zh-Hans")
    assert hints is not None
    assert "'avatar': Use X for avatars" in hints
    assert "'地图': Use Y for worlds" in hints
    assert manager.get_terminology_hints("模型", "en") is None


@pytest.mark.asyncio
async def test_speak_translator_injects_terminology_only_when_enabled(tmp_path, monkeypatch):
    public = tmp_path / "terminology"
    public.mkdir()
    (public / "ja.csv").write_text(
        "keywords,instruction\n模型,Use 'アバター' for VRChat avatars.\n",
        encoding="utf-8",
    )
    manager = TerminologyManager(str(public), str(tmp_path / "private"))
    monkeypatch.setattr(
        "realtime_subtitle.speak.translator.get_terminology_manager",
        lambda: manager,
    )
    captured = []

    class _StubTranslator(DeepSeekStreamingTranslator):
        async def _call_chat(self, messages):
            captured.append(messages)
            return "アバター"

    enabled = _StubTranslator(
        api_key="test-key",
        base_url="https://example.invalid/v1",
        model="test-model",
        terminology_enabled=True,
    )
    await enabled.translate("模型", source_language="zh", target_language="ja", is_partial=False)
    assert "Terminology hints" in captured[-1][1]["content"]
    assert "'アバター'" in captured[-1][1]["content"]

    disabled = _StubTranslator(
        api_key="test-key",
        base_url="https://example.invalid/v1",
        model="test-model",
        terminology_enabled=False,
    )
    await disabled.translate("模型", source_language="zh", target_language="ja", is_partial=False)
    assert "Terminology hints" not in captured[-1][1]["content"]


def test_load_hotword_entries_reads_public_and_private(tmp_path):
    public = tmp_path / "public"
    private = tmp_path / "private"
    public.mkdir()
    private.mkdir()
    (public / "zh-cn.txt").write_text("头显\n# comment\n\n摸摸\n", encoding="utf-8")
    (public / "en.txt").write_text("VRChat\n", encoding="utf-8")
    (private / "en.txt").write_text("VRChat\nMyWorld\n", encoding="utf-8")

    entries = load_hotword_entries(str(public), str(private))
    assert [entry["text"] for entry in entries] == ["头显", "摸摸", "VRChat", "MyWorld"]
    assert all(entry["weight"] == 4 for entry in entries)


def test_bundled_hotwords_available():
    texts = {entry["text"] for entry in load_hotword_entries()}
    assert {"VRChat", "头显", "全追"} <= texts


def test_speak_config_hotwords_enabled_patch():
    config = SpeakConfig()
    assert config.hotwords_enabled is True
    config.apply_patch({"hotwords_enabled": False})
    assert config.hotwords_enabled is False
    assert config.to_dict()["hotwords_enabled"] is False


def test_speak_session_qwen_hotwords_only_when_enabled_and_qwen():
    session = SpeakSession(AsyncMock())
    session.config.asr_provider = "qwen"
    session.config.hotwords_enabled = True
    session.config.hotwords = "CustomWord:50\n# comment"

    entries = session._qwen_hotword_entries()
    assert entries[0] == {"text": "CustomWord", "weight": 50}
    assert any(entry["text"] == "VRChat" for entry in entries)

    session.config.hotwords_enabled = False
    assert session._qwen_hotword_entries() == []

    session.config.hotwords_enabled = True
    session.config.asr_provider = "local"
    assert session._qwen_hotword_entries() == []


def test_llm_refine_prompts_include_terminology_only_when_enabled():
    from realtime_subtitle.llm import llm_refine

    translate_enabled = llm_refine.build_translate_messages(
        "我想换个模型", [], target_lang="ja", terminology_enabled=True
    )[1]["content"]
    assert "Terminology hints" in translate_enabled
    assert "'模型'" in translate_enabled

    translate_disabled = llm_refine.build_translate_messages(
        "我想换个模型", [], target_lang="ja"
    )[1]["content"]
    assert "Terminology hints" not in translate_disabled

    refine_enabled = llm_refine.build_refine_messages(
        "我想换个模型", "モデルを変えたい", [], target_lang="ja", terminology_enabled=True
    )[1]["content"]
    assert "Terminology hints" in refine_enabled
    assert "Draft:\nモデルを変えたい" in refine_enabled


def test_only_qwen_listen_session_enables_terminology():
    from realtime_subtitle.sessions.gemini_session import GeminiSession
    from realtime_subtitle.sessions.local_session import LocalInferenceSession
    from realtime_subtitle.sessions.soniox_session import SonioxSession

    assert LocalInferenceSession.TERMINOLOGY_ENABLED is True
    assert SonioxSession.TERMINOLOGY_ENABLED is False
    assert GeminiSession.TERMINOLOGY_ENABLED is False


@pytest.mark.asyncio
async def test_local_session_forwards_terminology_flag_to_llm_refine(monkeypatch):
    from realtime_subtitle.llm import llm_refine
    from realtime_subtitle.sessions.local_session import LocalInferenceSession

    captured = {}

    async def fake_translate(chat, source, context_items, *, target_lang=None, terminology_enabled=False):
        captured["terminology_enabled"] = terminology_enabled
        return {"status": "ok", "translation": "ok"}

    monkeypatch.setattr(llm_refine, "perform_translate", fake_translate)
    session = object.__new__(LocalInferenceSession)
    session._llm_chat = AsyncMock()
    session.translation_target_lang = "ja"

    result = await session._perform_translate("模型", [])
    assert result["translation"] == "ok"
    assert captured["terminology_enabled"] is True


@pytest.mark.asyncio
async def test_speak_apply_config_updates_qwen_vocabulary_toggle():
    async def broadcast(_payload):
        pass

    session = SpeakSession(broadcast)
    session.config.enabled = False
    session.config.asr_provider = "qwen"
    client = QwenAudio3WsClient(on_result=lambda *_: None, on_error=lambda *_: None)
    session._asr_client = client

    await session.apply_config({"hotwords": "Custom:50", "hotwords_enabled": True})
    assert client._vocabulary["Custom"] == 50
    assert client._vocabulary["VRChat"] == 4

    await session.apply_config({"hotwords_enabled": False})
    assert client._vocabulary == {}


@pytest.mark.asyncio
async def test_speak_session_enables_terminology_only_for_qwen_llm_path(monkeypatch):
    from realtime_subtitle.core import config

    monkeypatch.setattr(config, "RELAY_MODE", False)
    session = SpeakSession(AsyncMock())
    try:
        session.config.asr_provider = "qwen"
        await session._ensure_translators_locked()
        assert session._translator._terminology_enabled is True

        session.config.asr_provider = "gemini"
        await session._ensure_translators_locked()
        assert session._translator._terminology_enabled is False
    finally:
        await session._close_translators_locked()
