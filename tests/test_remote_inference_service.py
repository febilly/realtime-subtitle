"""Unit and end-to-end protocol-v2 Opus streaming tests for the remote inference service."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import sys
import threading
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import numpy as np
import pytest
from websockets.asyncio.server import serve as async_serve
from websockets.sync.client import connect as sync_connect

ROOT = Path(__file__).resolve().parents[1]
RS_DIR = ROOT / "remote_inference_service"
for _p in (str(ROOT), str(RS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _load_rs_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, RS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


import protocol  # noqa: E402
import stream_session  # noqa: E402
linux_server = _load_rs_module("remote_inference_service_server", "server.py")
server_windows = _load_rs_module("remote_inference_service_server_windows", "server_windows.py")
import winutils  # noqa: E402
from realtime_subtitle.audio.opus_audio import FRAME_SAMPLES  # noqa: E402
from realtime_subtitle.local_inference.model_manager import qwen3_required_paths  # noqa: E402
from realtime_subtitle.local_inference.remote_client import (  # noqa: E402
    PROTOCOL_VERSION,
    REQUIRED_AUDIO_ENCODING,
    STREAM_SERVICE,
    RemoteSubtitleStreamClient,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_default_translation_model_and_protocol_v2():
    assert protocol.PROTOCOL_VERSION == 2
    assert protocol.STREAM_SERVICE == "subtitle_stream"
    assert protocol.REQUIRED_AUDIO_ENCODING == "opus"
    assert protocol.DEFAULT_TRANSLATION_MODEL == "hymt3-7b"
    with patch.object(sys, "argv", ["server.py"]):
        args = linux_server.parse_args()
        assert args.translation_model == "hymt3-7b"
        assert args.warmup is True
        assert args.auth_token == ""
    with patch.object(sys, "argv", ["server.py", "--no-warmup", "--auth-token", "secret123"]):
        args = linux_server.parse_args()
        assert args.warmup is False
        assert args.auth_token == "secret123"
    with patch.object(sys, "argv", ["server_windows.py"]):
        args = server_windows.parse_args()
        assert args.translation_model == "hymt3-7b"
        assert args.host == "127.0.0.1"
        assert args.port == 18775
        assert args.warmup == "auto"
        assert args.microbatch is False


def test_hymt3_7b_prompt_format_matches_streamrevise_template():
    payload = {
        "source_lang": "en",
        "target_lang": "zh",
        "is_final": False,
        "history": [["First line.", "第一行。"], {"source": "Second line.", "target": ""}],
        "previous_source": "Hello",
        "previous_translation": "你好",
    }
    prompt = protocol.build_translation_prompt(payload, "Hello world", model_kind="hymt3-7b")
    assert prompt.startswith("<|startoftext|>【背景信息】\n")
    assert prompt.endswith("<|extra_0|>")
    assert "前文上下文：\nFirst line.\nSecond line." in prompt
    assert "→" not in prompt
    assert "上一版原文" not in prompt
    assert "上一版译文：\n你好" in prompt
    assert "状态：进行中" in prompt
    assert "【待翻译文本】\nHello world" in prompt

    final_prompt = protocol.build_translation_prompt(
        {**payload, "is_final": True}, "Hello world", model_kind="hymt3-7b"
    )
    assert "状态：本句结束" in final_prompt


def test_hymt3_7b_source_cut_clears_previous_translation_and_stabilizes_final():
    cut_payload = {
        "source_lang": "en",
        "target_lang": "zh",
        "is_final": True,
        "previous_source": "This is a much longer partial sentence with trailing clause",
        "previous_translation": "这是一个长得多的半句并且带着后半句",
    }
    prompt = protocol.build_translation_prompt(cut_payload, "This is a much longer", model_kind="hymt3-7b")
    assert "上一版译文：\n" not in prompt
    assert "这是一个长得多的半句" not in prompt
    committed, reason = protocol.finalize_translation(
        cut_payload, "This is a much longer", "", model_kind="hymt3-7b"
    )
    assert committed == ""
    assert reason == "final"

    stable_payload = {
        "source_lang": "en",
        "target_lang": "zh",
        "is_final": True,
        "previous_source": "I went to the store",
        "previous_translation": "我去了商店",
    }
    committed, reason = protocol.finalize_translation(
        stable_payload, "I went to the store", "我到商店去了。", model_kind="hymt3-7b", context_unchanged=True
    )
    assert committed == "我去了商店。"
    assert reason == "final"


def test_hymt3_output_cleaning_and_stop_sequences():
    assert protocol.clean_translation_output("你好世界。<|eos|>extra", model_kind="hymt3-7b") == "你好世界。"
    assert protocol.clean_translation_output("你好<|extra_4|>tail", model_kind="hymt3-7b") == "你好"
    assert protocol.clean_translation_output("<WAIT>", model_kind="hymt3-7b") == ""
    stops = protocol.stop_sequences_for("hymt3-7b")
    assert "<|eos|>" in stops and "<|extra_4|>" in stops


def test_model_status_detects_hymt3_7b_and_reports_hymt2_compat_key(tmp_path):
    deps = {name: ModuleType(name) for name in ("gguf", "soundfile")}
    with patch.dict(sys.modules, deps):
        status = server_windows._model_status(tmp_path, translation_model="hymt3-7b")
        assert status["qwen3-asr"]["ready"] is False
        assert status["hymt2"]["ready"] is False
        assert status["hymt3-7b"]["ready"] is False

        hymt3_dir = tmp_path / "hymt3-7b"
        hymt3_dir.mkdir(parents=True)
        (hymt3_dir / "Hy-MT3-7B-StreamRevise-v3e-r16-lr1e4.Q4_K_M.gguf").write_bytes(b"GGUF")
        # Windows in-process engine requires runtime DLLs/SOs too.
        status = server_windows._model_status(tmp_path, translation_model="hymt3-7b")
        assert status["hymt2"]["ready"] is False

        for path in qwen3_required_paths(tmp_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")

        win_status = server_windows._model_status(tmp_path, translation_model="hymt3-7b")
        assert win_status["qwen3-asr"]["ready"] is True
        assert win_status["hymt2"]["ready"] is True
        assert win_status["hymt2"]["model_kind"] == "hymt3-7b"
        assert win_status["hymt3-7b"]["ready"] is True

        linux_status = linux_server._model_status(tmp_path, translation_model="hymt3-7b")
        assert linux_status["qwen3-asr"]["ready"] is True
        assert linux_status["hymt2"]["ready"] is True
        assert linux_status["hymt3-7b"]["ready"] is True


class _FakeASRManager:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def transcribe(self, name, state, audio, payload):
        self.calls.append({"name": name, "samples": int(audio.size), "payload": dict(payload)})
        return {"text": getattr(self, "text", "Hello world."), "language": "en"}, "", {"run_ms": 1.0}


class _FakeHyMTBackend:
    model_kind = "hymt3-7b"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete(self, prompt: str, repeat_penalty: float = 1.0, max_new_tokens: int = 0) -> str:
        self.prompts.append(prompt)
        return "你好世界。" if "状态：本句结束" in prompt else "你好世界"


def test_end_to_end_opus_stream_server_pipeline_and_handshake_validation(monkeypatch):
    import realtime_subtitle.core.config as config

    # Use energy VAD with a low threshold so synthetic audio triggers cleanly without ONNX latency.
    monkeypatch.setattr(config, "VAD_ENABLED", True)
    monkeypatch.setattr(config, "LOCAL_VAD_MODE", "energy")
    monkeypatch.setattr(config, "LOCAL_VAD_THRESHOLD", 0.01)
    monkeypatch.setattr(config, "LOCAL_VAD_MIN_SPEECH_DURATION", 0.05)
    monkeypatch.setattr(config, "LOCAL_VAD_SILENCE_DURATION", 0.15)
    monkeypatch.setattr(config, "LOCAL_INCREMENTAL_ASR", False)

    asr_manager = _FakeASRManager()
    hymt_backend = _FakeHyMTBackend()

    async def fake_translate(backend, prompt, source):
        return await backend.complete(prompt)

    port = _free_port()
    ready = threading.Event()
    stop_holder: dict[str, object] = {}

    def run_server():
        async def _serve():
            stop_future = asyncio.get_running_loop().create_future()
            stop_holder["loop"] = asyncio.get_running_loop()
            stop_holder["future"] = stop_future

            async def handler(ws):
                init = json.loads(await ws.recv())
                await stream_session.handle_subtitle_stream(
                    ws,
                    init,
                    asr_manager=asr_manager,
                    hymt_backend=hymt_backend,
                    translate_fn=fake_translate,
                    history_limit=5,
                    model_name="Hy-MT3-7B-Fake",
                )

            async with async_serve(handler, "127.0.0.1", port):
                ready.set()
                await stop_future

        asyncio.run(_serve())

    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()
    assert ready.wait(timeout=5.0)
    url = f"ws://127.0.0.1:{port}"

    try:
        # 1. Rejects v1 or non-Opus init requests cleanly (mandatory Opus).
        with sync_connect(url, open_timeout=3) as ws:
            ws.send(json.dumps({"type": "init", "protocol_version": 1, "service": "asr"}))
            err = json.loads(ws.recv(timeout=3))
            assert err["type"] == "error" and err["code"] == "unsupported_protocol"

        with sync_connect(url, open_timeout=3) as ws:
            ws.send(json.dumps({
                "type": "init",
                "protocol_version": PROTOCOL_VERSION,
                "service": STREAM_SERVICE,
                "audio_encoding": "pcm_s16le",
                "sample_rate": 16000,
            }))
            err = json.loads(ws.recv(timeout=3))
            assert err["type"] == "error" and err["code"] == "unsupported_audio_encoding"

        with sync_connect(url, open_timeout=3) as ws:
            ws.send(json.dumps({
                "type": "init", "protocol_version": PROTOCOL_VERSION,
                "service": STREAM_SERVICE, "audio_encoding": "opus",
                "segmentation_mode": "unknown",
            }))
            assert json.loads(ws.recv(timeout=3))["code"] == "unsupported_segmentation_mode"

        # 2. Full-duplex Opus roundtrip: client encodes PCM -> Opus -> server decodes -> VAD -> ASR -> Hy-MT3 -> client!
        frames: list[dict] = []
        finals: list[dict] = []
        errors: list[object] = []

        client = RemoteSubtitleStreamClient(
            url,
            init_config={
                "source_language": "auto",
                "translation": "one_way",
                "translation_target_lang": "zh",
                "translation_enabled": True,
                "machine_translation": True,
            },
            on_frame=frames.append,
            on_final=finals.append,
            on_error=errors.append,
            timeout=5.0,
            stop_timeout=8.0,
        )
        info = client.start()
        assert info["translation_model"] == "hymt3-7b"
        assert info["audio_encoding"] == REQUIRED_AUDIO_ENCODING
        assert info["segmentation_mode"] == "sentence"

        # Feed 0.4s of 440Hz tone (voiced speech) + 0.3s of silence so VAD endpoints cleanly.
        t = np.arange(FRAME_SAMPLES * 10, dtype=np.float32) / 16000.0
        voiced = (np.sin(2 * np.pi * 440.0 * t) * 16000.0).astype("<i2").tobytes()
        silence = np.zeros(FRAME_SAMPLES * 8, dtype="<i2").tobytes()
        client.send(voiced)
        client.send(silence)
        client.stop()

        assert errors == []
        assert len(asr_manager.calls) >= 1
        assert len(hymt_backend.prompts) >= 1
        assert any("状态：本句结束" in p for p in hymt_backend.prompts)
        assert len(finals) == 1
        assert finals[0]["source"] == "Hello world."
        assert finals[0]["translation"] == "你好世界。"
        assert finals[0]["is_final"] is True
        assert any(
            row.get("translation") == "你好世界。"
            for frame in frames
            for row in frame.get("local_segments", [])
        )

        asr_manager.text = "Hello world. Still talking!"
        finals.clear()
        client = RemoteSubtitleStreamClient(
            url, init_config={"segmentation_mode": "silence", "translation_enabled": False},
            on_frame=frames.append, on_final=finals.append, on_error=errors.append,
        )
        assert client.start()["segmentation_mode"] == "silence"
        client.send(voiced)
        client.send(silence)
        client.stop()
        assert errors == []
        assert [row["source"] for row in finals] == [asr_manager.text]
    finally:
        loop = stop_holder.get("loop")
        fut = stop_holder.get("future")
        if loop is not None and fut is not None:
            loop.call_soon_threadsafe(fut.set_result, None)
        server_thread.join(timeout=5.0)


def test_stream_config_two_way_resolution_and_runtime_toggle():
    cfg = stream_session._StreamConfig({
        "translation": "two_way",
        "target_lang_1": "en",
        "target_lang_2": "ja",
        "translation_enabled": True,
        "machine_translation": True,
    })
    assert cfg.resolve_target_language("en") == "ja"
    assert cfg.resolve_target_language("ja") == "en"
    assert cfg.resolve_target_language("fr") == "en"

    cfg.update({"machine_translation": False})
    assert cfg.snapshot()[4] is True   # translation_enabled stays True (for cloud LLM accurate mode)
    assert cfg.snapshot()[5] is False  # machine_translation disabled (server skips Hy-MT)

    cfg.update({"translation": "one_way", "translation_target_lang": "zh-Hant", "machine_translation": True})
    assert cfg.resolve_target_language("en") == "zh-hant"
    assert cfg.snapshot()[5] is True


def test_validate_auth_path_and_ws_upgrade_rejection():
    assert protocol.validate_auth_path("/", "") is True
    assert protocol.validate_auth_path("/s/tok_abc", "tok_abc") is True
    assert protocol.validate_auth_path("/s/tok_abc/", "tok_abc") is True
    assert protocol.validate_auth_path("/?token=tok_abc", "tok_abc") is True
    assert protocol.validate_auth_path("/", "tok_abc") is False
    assert protocol.validate_auth_path("/s/wrong", "tok_abc") is False
    assert protocol.validate_auth_path("/s/tok_abc/extra", "tok_abc") is False

    port = _free_port()
    ready = threading.Event()
    stop_holder: dict[str, object] = {}

    def run_srv():
        async def _serve():
            stop_fut = asyncio.get_running_loop().create_future()
            stop_holder["loop"] = asyncio.get_running_loop()
            stop_holder["fut"] = stop_fut

            async def handler(ws):
                raw = await ws.recv()
                msg = json.loads(raw)
                if msg.get("type") == "health":
                    await ws.send(json.dumps({
                        "type": "health_ok",
                        "protocol_version": PROTOCOL_VERSION,
                        "service": STREAM_SERVICE,
                        "audio_encoding": REQUIRED_AUDIO_ENCODING,
                        "ready": True,
                    }))

            async with async_serve(
                handler,
                "127.0.0.1",
                port,
                process_request=linux_server.make_auth_process_request("tok_secret_42"),
            ):
                ready.set()
                await stop_fut

        asyncio.run(_serve())

    t = threading.Thread(target=run_srv, daemon=True)
    t.start()
    assert ready.wait(timeout=5.0)
    try:
        from realtime_subtitle.local_inference.remote_client import probe_remote_server

        bad = probe_remote_server(f"ws://127.0.0.1:{port}", timeout=3.0)
        assert bad["ready"] is False
        assert "401" in bad["error"]

        wrong = probe_remote_server(f"ws://127.0.0.1:{port}/s/nope", timeout=3.0)
        assert wrong["ready"] is False
        assert "401" in wrong["error"]

        good = probe_remote_server(f"ws://127.0.0.1:{port}/s/tok_secret_42", timeout=3.0)
        assert good["ready"] is True
        assert good["protocol_version"] == PROTOCOL_VERSION
    finally:
        stop_holder["loop"].call_soon_threadsafe(stop_holder["fut"].set_result, None)
        t.join(timeout=5.0)


def test_winutils_port_and_ip_checks():
    ips = winutils.get_local_ips()
    assert ips and all(":" not in ip for ip in ips)
    free_port = _free_port()
    assert winutils.check_port_in_use(free_port) is False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        assert winutils.check_port_in_use(int(srv.getsockname()[1])) is True


@pytest.mark.asyncio
async def test_speak_remote_text_service_keeps_drafts_without_local_model(monkeypatch):
    from realtime_subtitle.core import config
    from realtime_subtitle.speak.translator import RemoteSpeakTranslator

    backend = _FakeHyMTBackend()

    async def handler(ws):
        init = json.loads(await ws.recv())
        assert init["service"] == "text_translation"
        await stream_session.handle_text_translation(
            ws, init, backend, lambda model, prompt, source: model.complete(prompt), 3,
        )

    async with async_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(config, "LOCAL_INFERENCE_SERVER_URL", f"ws://127.0.0.1:{port}")
        translator = RemoteSpeakTranslator()
        try:
            partial = await translator.translate("Hi,", source_language="en", target_language="zh",
                                                 is_partial=True)
            final = await translator.translate("Hi, world.", source_language="en", target_language="zh",
                                               is_partial=False, previous_source="Hi,",
                                               previous_translation=partial.text)
            assert partial.text == "你好世界"
            assert final.text == "你好世界。"
            assert partial.text in backend.prompts[-1]
        finally:
            await translator.close()
