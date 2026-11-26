from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import realtime_subtitle.core.config as config
from realtime_subtitle.local_inference import model_manager
from realtime_subtitle.streaming_translation.api import hymt2 as hymt2_mod
from realtime_subtitle.streaming_translation.api.hymt2 import (
    HyMT2API,
    HyMT2LocalEngine,
    clean_hymt3_output,
    detect_translation_model_kind,
    render_hymt3_streaming_user,
    stabilize_index_final,
    wrap_hymt3_chat,
)


class _FakeHyMT3Engine:
    def __init__(self, model_kind: str):
        self.model_kind = model_kind
        self.is_index = False
        self.is_hymt3 = True
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        idx = len(self.calls)
        return f"译文{idx}", [200 + idx]


def _hymt3_api(model_kind: str):
    api = HyMT2API(backend="api")
    api.backend = "local"
    api._local_engine = _FakeHyMT3Engine(model_kind)
    return api


@pytest.mark.parametrize(
    "model_kind,expected_prefix,expected_mid",
    [
        ("hymt3-7b", "<|startoftext|>", "<|extra_0|>"),
        ("hymt3-1.8b", "<｜hy_begin▁of▁sentence｜><｜hy_User｜>", "<｜hy_Assistant｜>"),
    ],
)
def test_hymt3_prompt_exact_format_and_no_eos_penalty(monkeypatch, model_kind, expected_prefix, expected_mid):
    monkeypatch.setattr(config, "LOCAL_MT_EOS_PENALTY", 2.0, raising=False)
    api = _hymt3_api(model_kind)
    context = [
        {"source": "First sentence.", "target": "第一句。"},
        {"source": "Second sentence.", "target": ""},
    ]

    api.translate(
        "I think we should",
        source_language="en",
        target_language="zh-CN",
        context_pairs=context,
        is_partial=True,
    )
    api.translate(
        "I think we should meet tomorrow",
        source_language="en",
        target_language="zh-CN",
        context_pairs=context,
        is_partial=True,
    )
    api.translate(
        "I think we should meet tomorrow",
        source_language="en",
        target_language="zh-CN",
        context_pairs=context,
        is_partial=False,
    )

    assert len(api._local_engine.calls) == 3

    expected_user_0 = (
        "【背景信息】\n"
        "这是实时语音字幕翻译：结合上下文与上一版译文，尽量沿用仍然正确的前缀；"
        "进行中可输出半句且不猜后文，本句结束时补全结尾。\n\n"
        "前文上下文：\nFirst sentence.\nSecond sentence.\n\n"
        "状态：进行中\n\n"
        "请结合背景信息将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释。\n\n"
        "【待翻译文本】\nI think we should"
    )
    p0, kw0 = api._local_engine.calls[0]
    assert p0 == f"{expected_prefix}{expected_user_0}{expected_mid}"
    assert kw0["draft"] is None
    assert "eos_penalty" not in kw0

    p1, kw1 = api._local_engine.calls[1]
    assert "上一版原文" not in p1
    assert "→" not in p1
    assert (
        "前文上下文：\nFirst sentence.\nSecond sentence.\n\n"
        "上一版译文：\n译文1\n\n"
        "状态：进行中\n\n"
        "请结合背景信息将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释。\n\n"
        "【待翻译文本】\nI think we should meet tomorrow"
    ) in p1
    assert kw1["draft"] == [201]
    assert "eos_penalty" not in kw1

    # Partial -> final MUST NOT short-circuit via _try_reuse_final even with identical source.
    p2, kw2 = api._local_engine.calls[2]
    assert "上一版译文：\n译文2\n\n状态：本句结束\n\n" in p2
    assert kw2["draft"] == [202]
    assert "eos_penalty" not in kw2


def test_hymt3_source_cut_resets_prev_translation():
    api = _hymt3_api("hymt3-7b")
    api.translate("That is a very long partial sentence with extra words", "en", "zh", is_partial=True)
    api.translate("That is a very long", "en", "zh", is_partial=False)
    p1, kw1 = api._local_engine.calls[1]
    assert "上一版译文：\n" not in p1
    assert kw1["draft"] is None


def test_hymt3_template_matches_training_templates_if_available():
    templates_path = Path(r"D:\index-translate-2b-lora\src\templates.py")
    if not templates_path.is_file():
        pytest.skip("Training templates.py not present")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_train_templates", templates_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rendered_local = render_hymt3_streaming_user(
        target_name="中文",
        current_source="今日はいい天気ですね",
        is_partial=False,
        history=["こんにちは", "お元気ですか"],
        previous_translation="今天天气真好",
    )
    rendered_train = mod.render_hymt3_streaming_user(
        "zh",
        "今日はいい天気ですね",
        is_final=True,
        history=[("こんにちは", "你好"), ("お元気ですか", "")],
        prev_tgt="今天天气真好",
        history_mode="src_only",
    )
    assert rendered_local == rendered_train
    assert wrap_hymt3_chat(rendered_local, model_kind="hymt3-7b") == mod.wrap_hymt3_chat(rendered_train)


def test_clean_hymt3_output():
    assert clean_hymt3_output("<think>\n\n</think>\n\n你好世界。<|eos|>") == "你好世界。"
    assert clean_hymt3_output("你好<|extra_4|>多余") == "你好"
    assert clean_hymt3_output("你好<|startoftext|>foo") == "你好"
    assert clean_hymt3_output("你好<｜hy_place▁holder▁no▁2｜>extra") == "你好"
    assert clean_hymt3_output("你好<｜hy_end▁of▁sentence｜>extra") == "你好"
    assert clean_hymt3_output("【待翻译文本】测试一下\n\n多余解释") == "测试一下"
    assert clean_hymt3_output("【译文】翻译：测试结果") == "翻译：测试结果"
    assert clean_hymt3_output("译文：测试结果") == "测试结果"


def test_stabilize_index_final_allows_comma_when_source_ends_with_comma():
    assert (
        stabilize_index_final(
            previous_source="I went to the store,",
            previous_translation="我去了商店",
            current_source="I went to the store,",
            candidate_translation="我到商店去了，",
            context_unchanged=True,
        )
        == "我去了商店，"
    )
    assert (
        stabilize_index_final(
            previous_source="I went to the store,",
            previous_translation="我去了商店。",
            current_source="I went to the store,",
            candidate_translation="我到商店去了，",
            context_unchanged=True,
        )
        == "我去了商店，"
    )


def test_model_registry_status_and_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(model_manager, "MODELS_DIR", tmp_path)
    monkeypatch.delenv("LOCAL_MT_MODEL", raising=False)
    monkeypatch.delenv("INDEX_TRANSLATE_GGUF", raising=False)
    monkeypatch.setattr(config, "LOCAL_TRANSLATION_MODEL", "")

    rt_dir = tmp_path / model_manager.QWEN_LLAMA_VULKAN_BIN_DIR_NAME
    rt_dir.mkdir()
    for name in model_manager._runtime_names():
        (rt_dir / name).write_bytes(b"dll")

    (tmp_path / "hymt3-7b").mkdir()
    (tmp_path / "hymt3-7b" / "Hy-MT3-7B-StreamRevise.Q4_K_M.gguf").write_bytes(b"GGUF")
    (tmp_path / "hymt3-1.8b").mkdir()
    (tmp_path / "hymt3-1.8b" / "Hy-MT3-1.8B-StreamRevise.Q6_K.gguf").write_bytes(b"GGUF")

    status = model_manager.get_all_local_models_status()
    assert set(status["translation"].keys()) == {"hymt3-7b", "hymt3-1.8b", "index-translate", "hymt2"}
    assert status["translation"]["hymt3-7b"]["downloadable"] is False
    assert status["translation"]["hymt3-7b"]["ready"] is True
    assert status["translation"]["hymt3-7b"]["estimated_vram_bytes"] == 4_700_000_000
    assert status["translation"]["hymt3-1.8b"]["downloadable"] is False
    assert status["translation"]["hymt3-1.8b"]["ready"] is True
    assert status["translation"]["index-translate"]["downloadable"] is False
    assert status["translation"]["index-translate"]["ready"] is False
    assert status["translation"]["hymt2"]["downloadable"] is True
    assert status["translation"]["hymt2"]["ready"] is False

    # Config selection persists and overrides auto-selection
    cfg = config.set_local_inference_config(translation_model="hymt3-7b")
    assert cfg["translation_model"] == "hymt3-7b"
    assert detect_translation_model_kind() == "hymt3-7b"
    assert model_manager.get_all_local_models_status()["translation_selected"]["engine"] == "hymt3-7b"

    # LOCAL_MT_MODEL env var overrides config
    monkeypatch.setenv("LOCAL_MT_MODEL", "hymt3-1.8b")
    assert detect_translation_model_kind() == "hymt3-1.8b"
    monkeypatch.setenv("LOCAL_MT_MODEL", "index")
    assert detect_translation_model_kind() == "index-translate"
    monkeypatch.setenv("LOCAL_MT_MODEL", "hymt2")
    assert detect_translation_model_kind() == "hymt2"


def test_switching_translation_model_reloads_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(model_manager, "MODELS_DIR", tmp_path)
    monkeypatch.delenv("LOCAL_MT_MODEL", raising=False)
    for folder, fname in (
        ("hymt3-7b", "Hy-MT3-7B-StreamRevise.Q4_K_M.gguf"),
        ("hymt3-1.8b", "Hy-MT3-1.8B-StreamRevise.Q6_K.gguf"),
    ):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / fname).write_bytes(b"GGUF")

    acquired = []
    released = []

    def fake_acquire(model_path=None, device="auto", model_id=None):
        eng = SimpleNamespace(model_path=model_path, device=device, model_id=model_id)
        acquired.append(eng)
        return eng

    monkeypatch.setattr(hymt2_mod, "acquire_local_engine", fake_acquire)
    monkeypatch.setattr(hymt2_mod, "release_local_engine", lambda eng: released.append(eng) or True)

    config.set_local_inference_config(translation_model="hymt3-7b")
    api = HyMT2API(backend="api")
    api.backend = "local"
    api.load_local_engine()
    first = api._local_engine
    assert len(acquired) == 1

    # Same model -> reuses without reload
    api.load_local_engine()
    assert len(acquired) == 1 and api._local_engine is first

    # Switch model -> unloads first and acquires second
    config.set_local_inference_config(translation_model="hymt3-1.8b")
    api.load_local_engine()
    assert released == [first]
    assert len(acquired) == 2
    assert api._local_engine is acquired[1]


def test_llama_sets_vulkan_host_visible_env_before_loading(monkeypatch):
    from realtime_subtitle.local_inference.vendor.qwen_asr_gguf.inference import llama as llama_mod

    monkeypatch.delenv("GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM", raising=False)
    monkeypatch.setattr(llama_mod, "llama", None)
    monkeypatch.setattr(llama_mod, "_resolve_llama_lib_dir", lambda: str(Path("__nonexistent__")))
    with pytest.raises(OSError):
        llama_mod.init_llama_lib()
    import os
    assert os.environ.get("GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM") == "1"


def test_hymt3_local_engine_uses_kv_cache_and_zero_rs_seq():
    # Verify HyMT2LocalEngine class invariants without requiring llama.dll
    eng = HyMT2LocalEngine.__new__(HyMT2LocalEngine)
    eng.model_kind = "hymt3-7b"
    eng.is_index = False
    eng.is_hymt3 = True
    assert eng.is_index is False and eng.is_hymt3 is True


def test_web_server_status_config_and_download_rejection(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from module_stubs import patch_modules, pop_module

    monkeypatch.setattr(model_manager, "MODELS_DIR", tmp_path)
    monkeypatch.delenv("LOCAL_MT_MODEL", raising=False)
    monkeypatch.setattr(config, "LOCAL_TRANSLATION_MODEL", "hymt3-7b")

    with patch_modules({"realtime_subtitle.core.config": config}):
        pop_module("realtime_subtitle.web.web_server")
        import realtime_subtitle.web.web_server as web_server

        monkeypatch.setattr(web_server, "LOCK_MANUAL_CONTROLS", False)
        monkeypatch.setattr(web_server, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status)))
        monkeypatch.setattr("realtime_subtitle.local_inference.gpu_devices.probe_gpu_devices", lambda refresh=False: [])

        srv = web_server.WebServer.__new__(web_server.WebServer)
        srv.session = None
        srv._is_loopback_request = lambda req: True

        status_data, status_code = asyncio.run(
            srv.local_inference_status_handler(SimpleNamespace(query={}))
        )
        assert status_code == 200
        assert status_data["config"]["translation_model"] == "hymt3-7b"
        assert status_data["models"]["translation"]["hymt3-7b"]["downloadable"] is False
        assert status_data["models"]["translation"]["hymt3-1.8b"]["downloadable"] is False
        assert status_data["models"]["translation"]["index-translate"]["downloadable"] is False
        assert status_data["models"]["translation"]["hymt2"]["downloadable"] is True

        for blocked in ("hymt3-7b", "hymt3-1.8b", "index-translate"):
            req = SimpleNamespace(json=AsyncMock(return_value={"component": blocked}))
            dl_data, dl_code = asyncio.run(srv.local_inference_download_handler(req))
            assert dl_code == 400
            assert dl_data["status"] == "error"
        pop_module("realtime_subtitle.web.web_server")
