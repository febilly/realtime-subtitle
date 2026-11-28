"""Unit tests for the ported remote inference service (Hy-MT3 7B default)."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import threading
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest
from websockets.sync.server import serve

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
linux_server = _load_rs_module("remote_inference_service_server", "server.py")
server_windows = _load_rs_module("remote_inference_service_server_windows", "server_windows.py")
import winutils  # noqa: E402
from realtime_subtitle.local_inference.model_manager import qwen3_required_paths  # noqa: E402
from realtime_subtitle.streaming_translation.api.hymt2 import HyMT2API  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_default_translation_model_is_hymt3_7b():
    assert protocol.DEFAULT_TRANSLATION_MODEL == "hymt3-7b"
    with patch.object(sys, "argv", ["server.py"]):
        assert linux_server.parse_args().translation_model == "hymt3-7b"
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


def test_remote_client_runs_final_pass_when_remote_server_is_hymt3_7b():
    calls = []

    def handler(ws):
        init = json.loads(ws.recv())
        assert init["type"] == "init"
        ws.send(json.dumps({
            "type": "init_ok",
            "service": "hymt2",
            "protocol_version": 1,
            "model": "Hy-MT3-7B-StreamRevise-v3e-r16-lr1e4.Q4_K_M",
            "model_kind": "hymt3-7b",
            "hypothesis_mode": "sentence_revision",
            "source_token_join_mode": "verbatim",
            "prompt_mode": "streamrevise",
        }))
        for raw in ws:
            msg = json.loads(raw)
            calls.append(msg)
            text = "你好。" if msg.get("is_final") else "你好"
            ws.send(json.dumps({
                "type": "translation",
                "seq": msg["seq"],
                "committed_text": text,
                "buffer_text": "",
            }))

    with serve(handler, "127.0.0.1", 0) as srv:
        thread = threading.Thread(target=srv.serve_forever)
        thread.start()
        url = f"ws://127.0.0.1:{srv.socket.getsockname()[1]}"
        translator = HyMT2API(backend="remote", websocket_url=url, max_retries=0)
        try:
            assert translator.translate("Hello", "en", "zh", is_partial=True) == "你好"
            # Identical source on final MUST still hit the remote Hy-MT3 7B server.
            assert translator.translate("Hello", "en", "zh", is_partial=False) == "你好。"
            assert len(calls) == 2
            assert calls[0]["is_final"] is False
            assert calls[1]["is_final"] is True
        finally:
            translator.close()
            srv.shutdown()
            thread.join(3)


def test_winutils_port_and_ip_checks():
    ips = winutils.get_local_ips()
    assert ips and all(":" not in ip for ip in ips)
    free_port = _free_port()
    assert winutils.check_port_in_use(free_port) is False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        assert winutils.check_port_in_use(int(srv.getsockname()[1])) is True
