"""Unit and integration tests for Cohere Transcribe 2.0 local ASR support.

Never loads real models or allocates GPU VRAM.
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
from email.message import Message
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

import realtime_subtitle.core.config as config
from realtime_subtitle.local_inference import (
    LOCAL_INFERENCE_DISPLAY_NAMES,
    LOCAL_INFERENCE_ENGINES,
    asr_cohere,
    cohere_asr_worker,
    model_manager,
)


class _FakeResponse:
    def __init__(self, data: bytes, *, status: int = 200, content_type: str = "application/octet-stream"):
        self._stream = io.BytesIO(data)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(data))

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_tar_gz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def isolated_models_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(model_manager, "MODELS_DIR", tmp_path)
    monkeypatch.delenv("LOCAL_ASR_MODEL", raising=False)
    monkeypatch.delenv("COHERE_TRANSCRIBE_2_GGUF", raising=False)
    monkeypatch.delenv("REALTIME_SUBTITLE_TRANSCRIBE_BIN_DIR", raising=False)
    monkeypatch.delenv("REALTIME_SUBTITLE_HF_ENDPOINT", raising=False)
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    monkeypatch.setattr(config, "LOCAL_ASR_MODEL", "")
    monkeypatch.setattr(model_manager, "_hf_endpoint_choice", None)
    monkeypatch.setattr(model_manager, "_DOWNLOAD_RETRY_BASE_DELAY_SEC", 0.0)
    monkeypatch.setattr(
        model_manager,
        "_probe_endpoint",
        lambda url, timeout, **kw: url.startswith("https://huggingface.co/"),
    )
    return tmp_path


def test_cohere_registered_in_local_inference_metadata():
    assert "cohere-transcribe-2" in LOCAL_INFERENCE_ENGINES
    assert "Cohere Transcribe 2.0" in LOCAL_INFERENCE_DISPLAY_NAMES["cohere-transcribe-2"]
    assert "Q5_K_M" in LOCAL_INFERENCE_DISPLAY_NAMES["cohere-transcribe-2"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("cohere-transcribe-2", "cohere-transcribe-2"),
        ("cohere-transcribe-2.0", "cohere-transcribe-2"),
        ("COHERE_V2", "cohere-transcribe-2"),
        ("cohere", "cohere-transcribe-2"),
        ("qwen3-asr", "qwen3-asr"),
        ("qwen", "qwen3-asr"),
        ("unknown-asr", None),
        ("", None),
    ],
)
def test_normalize_asr_model_aliases(raw, expected):
    assert model_manager.normalize_asr_model(raw) == expected


def test_asr_model_selection_priority(isolated_models_dir, monkeypatch):
    # Default when nothing downloaded
    assert model_manager.get_selected_asr_model() == "qwen3-asr"

    # Auto-selects cohere-transcribe-2 when only it is installed
    cohere_file = (
        isolated_models_dir
        / model_manager.COHERE_TRANSCRIBE_2_DIR_NAME
        / model_manager.COHERE_TRANSCRIBE_2_MODEL_FILE
    )
    cohere_file.parent.mkdir(parents=True)
    cohere_file.write_bytes(b"GGUFtest")
    assert model_manager.get_selected_asr_model() == "cohere-transcribe-2"

    # Explicit config overrides auto-detection
    monkeypatch.setattr(config, "LOCAL_ASR_MODEL", "qwen3-asr")
    assert model_manager.get_selected_asr_model() == "qwen3-asr"

    # Env override wins over config
    monkeypatch.setenv("LOCAL_ASR_MODEL", "cohere-transcribe-2.0")
    assert model_manager.get_selected_asr_model() == "cohere-transcribe-2"


def test_cohere_download_and_runtime_extraction_and_sha256(isolated_models_dir, monkeypatch):
    runtime_files = (
        {
            "transcribe-native/transcribe.dll": b"MZ_transcribe",
            "transcribe-native/ggml.dll": b"MZ_ggml",
            "transcribe-native/ggml-base.dll": b"MZ_base",
            "transcribe-native/ggml-vulkan.dll": b"MZ_vk",
            "transcribe-native/ggml-cpu-x64.dll": b"MZ_cpu",
            "transcribe-native/contract.json": b'{"version":"0.6.0"}',
            "transcribe-native/licenses/LICENSE": b"MIT",
        }
        if sys.platform == "win32"
        else {
            "transcribe-native/libtranscribe.so": b"ELF_transcribe",
            "transcribe-native/libggml.so": b"ELF_ggml",
            "transcribe-native/libggml-base.so": b"ELF_base",
            "transcribe-native/libggml-vulkan.so": b"ELF_vk",
            "transcribe-native/contract.json": b'{"version":"0.6.0"}',
        }
    )
    archive_bytes = _make_tar_gz(runtime_files)
    model_bytes = b"GGUF" + b"\x01" * 64

    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    monkeypatch.setattr(model_manager, "TRANSCRIBE_CPP_WIN_SHA256", archive_sha)
    monkeypatch.setattr(model_manager, "TRANSCRIBE_CPP_LINUX_X86_64_SHA256", archive_sha)
    monkeypatch.setattr(model_manager, "TRANSCRIBE_CPP_LINUX_AARCH64_SHA256", archive_sha)
    monkeypatch.setattr(
        model_manager,
        "COHERE_TRANSCRIBE_2_MODEL_SHA256",
        hashlib.sha256(model_bytes).hexdigest(),
    )
    monkeypatch.setattr(
        model_manager, "_ordered_hf_endpoints", lambda *a: ["https://hf-mirror.com"]
    )

    urls_seen: list[str] = []

    def fake_urlopen(request, timeout=None):
        urls_seen.append(request.full_url)
        if request.full_url.endswith(".tar.gz"):
            return _FakeResponse(archive_bytes)
        return _FakeResponse(model_bytes)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    stages: list[str] = []
    model_manager.prepare_engine("cohere-transcribe-2", lambda stage, done, total: stages.append(stage))

    assert any("transcribe-native-0.6.0" in u for u in urls_seen)
    expected_hf_url = (
        f"https://hf-mirror.com/{model_manager.COHERE_TRANSCRIBE_2_REPO_ID}/resolve/"
        f"{model_manager.COHERE_TRANSCRIBE_2_REVISION}/{model_manager.COHERE_TRANSCRIBE_2_MODEL_FILE}"
    )
    assert expected_hf_url in urls_seen
    assert "transcribe-runtime" in stages
    assert "cohere-transcribe-2" in stages
    assert model_manager.is_cohere_transcribe_2_ready() is True
    assert model_manager.is_asr_models_ready("cohere-transcribe-2") is True

    status = model_manager.get_all_local_models_status()
    assert status["asr_order"] == ["qwen3-asr", "cohere-transcribe-2"]
    assert status["default_asr_model"] == "qwen3-asr"
    assert status["asr"]["cohere-transcribe-2"]["model_ready"] is True
    assert status["asr"]["cohere-transcribe-2"]["runtime_ready"] is True
    assert status["asr"]["cohere-transcribe-2"]["default"] is False
    assert status["asr_selected"]["engine"] == "cohere-transcribe-2"

    # Delete removes only Cohere GGUF, keeping runtime and other models intact
    deleted = model_manager.delete_local_model("cohere-transcribe-2")
    assert deleted["component"] == "cohere-transcribe-2"
    assert deleted["removed_bytes"] == len(model_bytes)
    assert model_manager.get_cohere_transcribe_2_model_path() is None


def test_cohere_download_rejects_bad_sha256(isolated_models_dir, monkeypatch):
    monkeypatch.setattr(model_manager, "_ensure_transcribe_runtime", lambda progress=None: None)
    monkeypatch.setattr(
        model_manager, "_ordered_hf_endpoints", lambda *a: ["https://huggingface.co"]
    )
    monkeypatch.setattr(
        model_manager, "urlopen", lambda req, timeout=None: _FakeResponse(b"GGUF_tampered")
    )

    with pytest.raises(RuntimeError, match="sha256 mismatch"):
        model_manager.download_cohere_transcribe_2()
    assert model_manager.get_cohere_transcribe_2_model_path() is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("こんにちは、世界！", "ja"),
        ("カタカナテスト", "ja"),
        ("안녕하세요 여러분", "ko"),
        ("今天天气真不错。", "zh"),
        ("مرحبا بالعالم", "ar"),
        ("Καλημέρα κόσμε", "el"),
        ("Xin chào tiếng Việt", "vi"),
        ("Hello world, this is English.", ""),
        ("", ""),
    ],
)
def test_infer_cohere_language_script_heuristic(text, expected):
    assert asr_cohere.infer_cohere_language(text) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("auto", None),
        ("", None),
        ("en", "en"),
        ("en-US", "en"),
        ("zh-Hant", "zh"),
        ("ja_JP", "ja"),
        ("ru", None),  # not in Cohere Transcribe 2's 14 languages -> auto
    ],
)
def test_normalize_cohere_language(raw, expected):
    assert asr_cohere.normalize_cohere_language(raw) == expected


def test_worker_binary_frame_roundtrip_and_serve_streams(monkeypatch):
    # Direct framing roundtrip
    buf = io.BytesIO()
    audio = np.array([0.1, -0.2, 0.3, -0.4], dtype=np.float32)
    cohere_asr_worker.write_frame(buf, {"cmd": "transcribe", "language": "en"}, audio.tobytes())
    buf.seek(0)
    header, payload = cohere_asr_worker.read_frame(buf)
    assert header["cmd"] == "transcribe"
    assert header["language"] == "en"
    np.testing.assert_array_equal(np.frombuffer(payload, dtype=np.float32), audio)
    assert cohere_asr_worker.read_frame(buf) is None

    # Serve streams against a fake runtime
    calls = []

    class FakeRuntime:
        def __init__(self, runtime_dir):
            calls.append(("new", runtime_dir))

        def load(self, model_path, *, device="auto", main_gpu=None, n_threads=0):
            calls.append(("load", model_path, device, main_gpu))
            return {"version": "0.6.0", "device": "Vulkan GPU 0 (Fake)", "backend": "vulkan"}

        def transcribe(self, pcm, *, language=None, transcript_style="clean"):
            calls.append(("transcribe", int(pcm.size), language, transcript_style))
            return {"text": "こんにちは。", "language": "", "timings": {"encode_ms": 12.0, "decode_ms": 8.0}}

        def close(self):
            calls.append(("close",))

    monkeypatch.setattr(cohere_asr_worker, "TranscribeCppRuntime", FakeRuntime)

    in_stream = io.BytesIO()
    out_stream = io.BytesIO()
    cohere_asr_worker.write_frame(
        in_stream,
        {"cmd": "init", "runtime_dir": "/rt", "model_path": "/m.gguf", "device": "auto", "main_gpu": 0},
    )
    cohere_asr_worker.write_frame(
        in_stream,
        {"cmd": "transcribe", "language": "", "transcript_style": "clean"},
        np.zeros(400, dtype=np.float32).tobytes(),
    )
    cohere_asr_worker.write_frame(in_stream, {"cmd": "shutdown"})
    in_stream.seek(0)

    rc = cohere_asr_worker._serve_streams(in_stream, out_stream)
    assert rc == 0
    out_stream.seek(0)
    r1, _ = cohere_asr_worker.read_frame(out_stream)
    r2, _ = cohere_asr_worker.read_frame(out_stream)
    r3, _ = cohere_asr_worker.read_frame(out_stream)
    assert r1 == {"ok": True, "version": "0.6.0", "device": "Vulkan GPU 0 (Fake)", "backend": "vulkan"}
    assert r2["ok"] is True and r2["text"] == "こんにちは。"
    assert r3 == {"ok": True}
    assert ("close",) in calls


def test_cohere_engine_ipc_with_stub_worker_subprocess(tmp_path, monkeypatch):
    # Run an actual child Python process that speaks the exact worker binary protocol
    # without touching transcribe.dll or any GPU.
    fake_worker = tmp_path / "fake_worker.py"
    fake_worker.write_text(
        """
import os, sys, json, struct
import numpy as np

proto_fd = os.dup(1)
os.dup2(2, 1)
print("noisy C stdout log that must not corrupt protocol")
out = os.fdopen(proto_fd, "wb", buffering=0)
inp = sys.stdin.buffer

def read_exact(n):
    buf = bytearray()
    while len(buf) < n:
        c = inp.read(n - len(buf))
        if not c:
            return None
        buf.extend(c)
    return bytes(buf)

def write_msg(msg):
    b = json.dumps(msg).encode("utf-8")
    out.write(struct.pack(">I", len(b)) + b)
    out.flush()

while True:
    raw = read_exact(4)
    if raw is None:
        break
    (hlen,) = struct.unpack(">I", raw)
    hdr = json.loads(read_exact(hlen).decode("utf-8"))
    plen = int(hdr.get("payload_bytes") or 0)
    payload = read_exact(plen) if plen else b""
    cmd = hdr["cmd"]
    if cmd == "init":
        write_msg({"ok": True, "version": "0.6.0", "device": "CPU (stub)", "backend": "cpu"})
    elif cmd == "transcribe":
        arr = np.frombuffer(payload, dtype=np.float32)
        text = "你好世界。" if arr.size >= 400 else ""
        write_msg({"ok": True, "text": text, "language": "", "timings": {"mel_ms": 1.0, "encode_ms": 5.0, "decode_ms": 4.0}})
    elif cmd == "shutdown":
        write_msg({"ok": True})
        break
""",
        encoding="utf-8",
    )
    fake_model = tmp_path / "cohere-transcribe-2.0-Q5_K_M.gguf"
    fake_model.write_bytes(b"GGUFstub")

    monkeypatch.setattr(asr_cohere, "_worker_command", lambda: [sys.executable, str(fake_worker)])
    monkeypatch.setattr(asr_cohere, "resolve_device", lambda dev: (0, 0, "cpu"))

    engine = asr_cohere.CohereTranscribe2ASREngine(model_path=fake_model, runtime_dir=tmp_path)
    try:
        assert engine.runtime_version == "0.6.0"
        assert engine.transcribe(np.zeros(100, dtype=np.float32)) is None
        res = engine.transcribe(np.zeros(480, dtype=np.float32), update_context=True)
        assert res == {"text": "你好世界。", "language": "zh", "language_name": "Chinese"}
        engine.set_language("ja")
        res_forced = engine.probe_transcribe(np.zeros(480, dtype=np.float32))
        assert res_forced["language"] == "ja"
        assert res_forced["language_name"] == "Japanese"
    finally:
        engine.unload()
        assert engine._proc is None


def test_recognizer_selects_cohere_engine(monkeypatch):
    from realtime_subtitle.local_inference import asr_cohere
    from realtime_subtitle.local_inference import recognizer as recognizer_mod

    created = []

    class FakeCohereEngine:
        def __init__(self, *, corpus_text=None):
            created.append(corpus_text)
            self.language = None

        def set_language(self, lang):
            self.language = lang

        def unload(self):
            pass

    monkeypatch.setattr(recognizer_mod, "is_asr_cached", lambda eng: eng == "cohere-transcribe-2")
    monkeypatch.setattr(asr_cohere, "SharedCohereStream", FakeCohereEngine)

    rec = recognizer_mod.LocalQwenRecognizer(
        Mock(), Mock(), source_language="ja", corpus_text="terms", asr_model="cohere-transcribe-2"
    )
    engine = rec._ensure_engine()
    assert isinstance(engine, FakeCohereEngine)
    assert created == ["terms"]
    assert engine.language == "ja"


@pytest.mark.asyncio
async def test_web_server_select_and_delete_asr_model(isolated_models_dir, monkeypatch):
    from realtime_subtitle.web.web_server import WebServer

    server = object.__new__(WebServer)
    server.session = Mock()
    server.session.thread = Mock(is_alive=Mock(return_value=True))
    server.session.is_paused = False
    server.session.reload_asr = Mock()
    server.session.reload_machine_translation = Mock()
    server._is_loopback_request = Mock(return_value=True)

    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "local")
    monkeypatch.setattr(config, "LOCK_MANUAL_CONTROLS", False)

    class _Req:
        def __init__(self, body):
            self._body = body
            self.remote = "127.0.0.1"

        async def json(self):
            return self._body

    # Select Cohere Transcribe 2.0
    resp = await server.local_inference_select_model_handler(_Req({"asr_model": "cohere-transcribe-2"}))
    assert resp.status == 200
    data = json.loads(resp.text)
    assert data["config"]["asr_model"] == "cohere-transcribe-2"
    assert config.LOCAL_ASR_MODEL == "cohere-transcribe-2"
    server.session.reload_asr.assert_called_once()
    server.session.reload_machine_translation.assert_not_called()

    # Deleting the active ASR model while running returns 409 model_in_use
    resp_del_busy = await server.local_inference_delete_model_handler(_Req({"component": "cohere-transcribe-2"}))
    assert resp_del_busy.status == 409
    assert json.loads(resp_del_busy.text)["code"] == "model_in_use"

    # When paused, deletion succeeds and clears explicit LOCAL_ASR_MODEL
    server.session.is_paused = True
    resp_del_ok = await server.local_inference_delete_model_handler(_Req({"component": "cohere-transcribe-2"}))
    assert resp_del_ok.status == 200
    assert config.LOCAL_ASR_MODEL == ""


def test_cohere_default_transcript_style_is_verbatim():
    assert config.LOCAL_COHERE_TRANSCRIPT_STYLE == "verbatim"


@pytest.mark.parametrize(
    "text,truncated,expected",
    [
        ("normal sentence with no loop.", False, False),
        ("いやいやいやいや。", False, False),  # short natural interjection (4x)
        ("おい" * 10 + "お" * 40, True, True),
        ("ああああああああ", False, True),  # 8x tail single-char loop
        ("no no no no no no no", False, True),  # 7x tail word loop
        ("abc" * 9 + " end.", False, True),  # 9x mid-utterance loop
        ("hello " * 5, True, True),  # truncated + 5x repeat
    ],
)
def test_is_asr_repetition_runaway(text, truncated, expected):
    assert asr_cohere.is_asr_repetition_runaway(text, truncated=truncated, audio_seconds=2.0) is expected


def test_collapse_asr_repetitions():
    looped = "いや" * 20 + "おかしい" + "お" * 60
    collapsed = asr_cohere.collapse_asr_repetitions(looped, max_repeats=3)
    assert collapsed == "いやいやいやおかしいおおお"

    spaced = "wait, " * 12 + "stop."
    collapsed_spaced = asr_cohere.collapse_asr_repetitions(spaced, max_repeats=3)
    assert collapsed_spaced.count("wait") == 3
    assert collapsed_spaced.endswith("stop.")


def test_cohere_engine_filters_runaway_partial_and_marks_runaway_final():
    engine = object.__new__(asr_cohere.CohereTranscribe2ASREngine)
    engine._lock = __import__("threading").RLock()
    engine._proc = object()
    engine.language = None
    engine._request = Mock(
        return_value={
            "ok": True,
            "text": "お" * 80,
            "language": "",
            "timings": {},
            "truncated": True,
        }
    )

    audio = np.zeros(16000, dtype=np.float32)
    # Runaway partial is suppressed so clean live caption stays intact
    assert engine.transcribe(audio, update_context=False) is None
    # Runaway final is collapsed and flagged for recognizer fallback
    final = engine.transcribe(audio, update_context=True)
    assert final is not None
    assert final["text"] == "おおお"
    assert final["repetition_runaway"] is True


def test_recognizer_preserves_dropped_sentence_and_trims_vad_for_cohere():
    from concurrent.futures import Future
    from realtime_subtitle.local_inference import recognizer as recognizer_mod

    emitted: list[tuple[str, bool]] = []

    class _FakeCohereEngine:
        REQUIRES_DROPPED_PREFIX_GUARD = True

        def set_language(self, lang):
            pass

        def set_corpus_text(self, text):
            pass

        def reset_draft(self):
            pass

        def unload(self):
            pass

    rec = recognizer_mod.LocalQwenRecognizer(
        lambda text, is_final, _raw: emitted.append((text, is_final)),
        lambda err: (_ for _ in ()).throw(err),
        engine_factory=_FakeCohereEngine,
        enable_boundary_scout=False,
    )
    rec._ensure_engine()

    # Simulate a contiguous VAD speech buffer of 3.0s
    vad_buf = np.zeros(48000, dtype=np.float32)
    trimmed: list[int] = []
    rec._vad = Mock()
    rec._vad.is_speaking = True
    rec._vad.peek_buffer.side_effect = lambda: (vad_buf, vad_buf.size / 16000.0)
    rec._vad.quietest_offset.side_effect = lambda lo, hi: (lo + hi) // 2

    def _fake_trim(n: int) -> int:
        nonlocal vad_buf
        cut = min(n, vad_buf.size)
        vad_buf = vad_buf[cut:]
        trimmed.append(cut)
        return cut

    rec._vad.trim_prefix.side_effect = _fake_trim

    # Pass 1 (1.5s): Speaker A says a complete sentence
    req1 = recognizer_mod._TranscriptionRequest(
        audio=np.zeros(24000, dtype=np.float32),
        is_final=False,
        present=True,
        voiced_seq=1,
        stream_id=rec._stream_id,
    )
    rec._apply_partial(req1, "Let us begin now.", {"language": "en"}, "Let us begin now.")
    assert emitted == [("Let us begin now.", False)]

    # Pass 2 (2.5s): Speaker B starts immediately and Cohere drops Speaker A's sentence
    req2 = recognizer_mod._TranscriptionRequest(
        audio=np.zeros(40000, dtype=np.float32),
        is_final=False,
        present=True,
        voiced_seq=2,
        stream_id=rec._stream_id,
    )
    rec._apply_partial(req2, "Wait, hold on!", {"language": "en"}, "Wait, hold on!")

    # Speaker A's sentence was finalized instead of disappearing, VAD was trimmed,
    # and Speaker B appears as a fresh live partial.
    assert emitted == [
        ("Let us begin now.", False),
        ("Let us begin now.", True),
        ("Wait, hold on!", False),
    ]
    assert len(trimmed) == 1 and 18000 <= trimmed[0] <= 26400
    assert rec._semantic_stats["dropped_prefix_commits"] == 1

    # Pass 3 (3.5s): Normal refinement of Speaker B's sentence does NOT falsely split
    req3 = recognizer_mod._TranscriptionRequest(
        audio=np.zeros(32000, dtype=np.float32),
        is_final=False,
        present=True,
        voiced_seq=3,
        stream_id=rec._stream_id,
    )
    rec._apply_partial(
        req3,
        "Wait, hold on a moment!",
        {"language": "en"},
        "Wait, hold on a moment!",
    )
    assert emitted[-1] == ("Wait, hold on a moment!", False)
    assert rec._semantic_stats["dropped_prefix_commits"] == 1

    # Final pass: runaway repetition falls back to the last clean partial
    fut: Future = Future()
    fut.set_result(("おおお", {"language": "ja", "repetition_runaway": True}))
    final_req = recognizer_mod._TranscriptionRequest(
        audio=np.zeros(40000, dtype=np.float32),
        is_final=True,
        present=True,
        voiced_seq=4,
        stream_id=rec._stream_id,
        last_partial="Wait, hold on a moment!",
        last_partial_raw={"language": "en"},
        last_partial_audio_samples=32000,
    )
    rec._on_transcription_done(fut, request=final_req)
    assert emitted[-1] == ("Wait, hold on a moment!", True)


def test_recognizer_final_preserves_dropped_previous_sentence_for_cohere():
    from concurrent.futures import Future
    from realtime_subtitle.local_inference import recognizer as recognizer_mod

    emitted: list[tuple[str, bool]] = []

    class _FakeCohereEngine:
        REQUIRES_DROPPED_PREFIX_GUARD = True

        def set_language(self, lang):
            pass

        def set_corpus_text(self, text):
            pass

        def reset_draft(self):
            pass

        def unload(self):
            pass

    rec = recognizer_mod.LocalQwenRecognizer(
        lambda text, is_final, _raw: emitted.append((text, is_final)),
        lambda err: (_ for _ in ()).throw(err),
        engine_factory=_FakeCohereEngine,
        enable_boundary_scout=False,
    )
    rec._ensure_engine()

    fut: Future = Future()
    fut.set_result(("Short reply.", {"language": "en"}))
    final_req = recognizer_mod._TranscriptionRequest(
        audio=np.zeros(40000, dtype=np.float32),
        is_final=True,
        present=True,
        voiced_seq=2,
        stream_id=0,
        last_partial="Earlier complete sentence.",
        last_partial_raw={"language": "en"},
        last_partial_audio_samples=20000,
    )
    rec._on_transcription_done(fut, request=final_req)
    assert emitted == [
        ("Earlier complete sentence.", True),
        ("Short reply.", True),
    ]


def test_cohere_engine_disables_coopmat2_and_warms_vulkan_pipelines(tmp_path, monkeypatch):
    fake_worker = tmp_path / "fake_vk_worker.py"
    fake_worker.write_text(
        """
import os, sys, json, struct
import numpy as np

proto_fd = os.dup(1)
os.dup2(2, 1)
out = os.fdopen(proto_fd, "wb", buffering=0)
inp = sys.stdin.buffer

def read_exact(n):
    buf = bytearray()
    while len(buf) < n:
        c = inp.read(n - len(buf))
        if not c:
            return None
        buf.extend(c)
    return bytes(buf)

def write_msg(msg):
    b = json.dumps(msg).encode("utf-8")
    out.write(struct.pack(">I", len(b)) + b)
    out.flush()

warm_sizes = []
while True:
    raw = read_exact(4)
    if raw is None:
        break
    (hlen,) = struct.unpack(">I", raw)
    hdr = json.loads(read_exact(hlen).decode("utf-8"))
    plen = int(hdr.get("payload_bytes") or 0)
    payload = read_exact(plen) if plen else b""
    cmd = hdr["cmd"]
    if cmd == "init":
        write_msg({
            "ok": True,
            "version": "0.6.0",
            "device": "Vulkan GPU 0 (Stub)",
            "backend": "vulkan",
        })
    elif cmd == "transcribe":
        arr = np.frombuffer(payload, dtype=np.float32)
        warm_sizes.append(int(arr.size))
        write_msg({
            "ok": True,
            "text": f"cm2={os.environ.get('GGML_VK_DISABLE_COOPMAT2', '')};n={len(warm_sizes)}",
            "language": "en",
            "timings": {},
        })
    elif cmd == "shutdown":
        write_msg({"ok": True})
        break
""",
        encoding="utf-8",
    )
    fake_model = tmp_path / "cohere-transcribe-2.0-Q5_K_M.gguf"
    fake_model.write_bytes(b"GGUFstub")

    monkeypatch.delenv("GGML_VK_DISABLE_COOPMAT2", raising=False)
    monkeypatch.setattr(asr_cohere, "_worker_command", lambda: [sys.executable, str(fake_worker)])
    monkeypatch.setattr(asr_cohere, "resolve_device", lambda dev: (0, 0, "auto"))

    engine = asr_cohere.CohereTranscribe2ASREngine(model_path=fake_model, runtime_dir=tmp_path)
    try:
        res = engine.transcribe(np.zeros(480, dtype=np.float32), update_context=True)
        # Warmup ran 3 silent passes before the live call, and disabled NV_coopmat2.
        assert res is not None
        assert res["text"] == f"cm2=1;n={len(asr_cohere._VULKAN_WARMUP_SECONDS) + 1}"
    finally:
        engine.unload()


def test_cohere_engine_draft_bias_lifecycle_and_probe_isolation(monkeypatch):
    engine = object.__new__(asr_cohere.CohereTranscribe2ASREngine)
    engine._lock = __import__("threading").RLock()
    engine._proc = object()
    engine.language = "ja"
    engine._draft_tokens = []

    sent_headers = []
    responses = iter(
        [
            {"ok": True, "text": "今日は", "language": "ja", "timings": {}, "tokens": [10, 20, 30], "draft_stats": {"passes": 4}},
            {"ok": True, "text": "今日はいい天気", "language": "ja", "timings": {}, "tokens": [10, 20, 30, 40], "draft_stats": {"drafted": 3, "accepted": 3, "biased": 1, "passes": 2}},
            {"ok": True, "text": "今日は", "language": "ja", "timings": {}, "tokens": [99], "draft_stats": {}},
            {"ok": True, "text": "今日はいい天気です。", "language": "ja", "timings": {}, "tokens": [10, 20, 30, 40, 50], "draft_stats": {"drafted": 4, "accepted": 4, "biased": 0, "passes": 2}},
            {"ok": True, "text": "次の文", "language": "ja", "timings": {}, "tokens": [70, 71], "draft_stats": {}},
        ]
    )

    def fake_request(header, _payload=b""):
        sent_headers.append(dict(header))
        return next(responses)

    engine._request = fake_request
    monkeypatch.setattr(config, "LOCAL_SPECULATIVE_DECODE", True)
    monkeypatch.setattr(config, "LOCAL_COHERE_ASR_DRAFT_BIAS", 1.25)
    monkeypatch.setattr(config, "LOCAL_COHERE_ASR_DRAFT_BIAS_TAIL_TOKENS", 5)

    audio = np.zeros(16000, dtype=np.float32)

    # 1. First partial: no draft yet -> bias 0.0; stores returned tokens
    r1 = engine.transcribe(audio, update_context=False)
    assert r1["text"] == "今日は"
    assert sent_headers[0]["draft_tokens"] == []
    assert sent_headers[0]["draft_bias"] == 0.0
    assert engine._draft_tokens == [10, 20, 30]

    # 2. Second partial: forwards previous tokens + bias + tail
    r2 = engine.transcribe(audio, update_context=False)
    assert r2["text"] == "今日はいい天気"
    assert sent_headers[1]["draft_tokens"] == [10, 20, 30]
    assert sent_headers[1]["draft_bias"] == 1.25
    assert sent_headers[1]["bias_tail"] == 5
    assert sent_headers[1]["repetition_guard"] is True
    assert engine._draft_tokens == [10, 20, 30, 40]

    # 3. probe_transcribe runs without draft and preserves live draft tokens
    rp = engine.probe_transcribe(audio)
    assert rp["text"] == "今日は"
    assert sent_headers[2]["draft_tokens"] == []
    assert sent_headers[2]["draft_bias"] == 0.0
    assert engine._draft_tokens == [10, 20, 30, 40]

    # 4. Final pass uses draft then clears it
    r3 = engine.transcribe(audio, update_context=True)
    assert r3["text"] == "今日はいい天気です。"
    assert sent_headers[3]["draft_tokens"] == [10, 20, 30, 40]
    assert engine._draft_tokens == []

    # 5. Next sentence starts with empty draft; reset_draft clears explicit draft
    engine.transcribe(audio, update_context=False)
    assert sent_headers[4]["draft_tokens"] == []
    assert engine._draft_tokens == [70, 71]
    engine.reset_draft()
    assert engine._draft_tokens == []


def test_cohere_engine_native_repetition_stop_clears_draft():
    engine = object.__new__(asr_cohere.CohereTranscribe2ASREngine)
    engine._lock = __import__("threading").RLock()
    engine._proc = object()
    engine.language = "ja"
    engine._draft_tokens = [1, 2, 3]
    engine._request = Mock(
        return_value={
            "ok": True,
            "text": "あいうえお",
            "language": "ja",
            "timings": {},
            "truncated": True,
            "stopped_on_repetition": True,
            "tokens": [],
        }
    )

    audio = np.zeros(16000, dtype=np.float32)
    assert engine.transcribe(audio, update_context=False) is None
    assert engine._draft_tokens == []

    final_res = engine.transcribe(audio, update_context=True)
    assert final_res is not None
    assert final_res.get("repetition_runaway") is True
    assert engine._draft_tokens == []


def test_worker_serve_streams_forwards_draft_bias_fields(monkeypatch):
    captured = []

    class FakeRuntime:
        def __init__(self, _runtime_dir):
            pass

        def load(self, _model_path, **_kw):
            return {"version": "0.6.0", "device": "Vulkan GPU 0", "backend": "vulkan", "draft_bias_supported": True}

        def transcribe(self, _pcm, **kwargs):
            captured.append(kwargs)
            return {
                "text": "hello",
                "language": "en",
                "timings": {},
                "truncated": False,
                "stopped_on_repetition": False,
                "tokens": [5, 6],
                "draft_stats": {"drafted": 2, "accepted": 2, "biased": 1, "passes": 1},
            }

        def close(self):
            pass

    monkeypatch.setattr(cohere_asr_worker, "TranscribeCppRuntime", FakeRuntime)

    in_stream = io.BytesIO()
    out_stream = io.BytesIO()
    cohere_asr_worker.write_frame(in_stream, {"cmd": "init", "runtime_dir": "/rt", "model_path": "/m.gguf"})
    cohere_asr_worker.write_frame(
        in_stream,
        {
            "cmd": "transcribe",
            "language": "en",
            "transcript_style": "verbatim",
            "draft_tokens": [5, 6],
            "draft_bias": 1.0,
            "bias_tail": 6,
            "repetition_guard": True,
        },
        np.zeros(400, dtype=np.float32).tobytes(),
    )
    cohere_asr_worker.write_frame(in_stream, {"cmd": "shutdown"})
    in_stream.seek(0)

    assert cohere_asr_worker._serve_streams(in_stream, out_stream) == 0
    out_stream.seek(0)
    r1, _ = cohere_asr_worker.read_frame(out_stream)
    r2, _ = cohere_asr_worker.read_frame(out_stream)
    assert r1["draft_bias_supported"] is True
    assert r2["tokens"] == [5, 6]
    assert r2["draft_stats"]["biased"] == 1
    assert captured == [
        {
            "language": "en",
            "transcript_style": "verbatim",
            "draft_tokens": [5, 6],
            "draft_bias": 1.0,
            "bias_tail": 6,
            "repetition_guard": True,
        }
    ]


def test_transcribe_archive_spec_windows_and_linux_architectures(monkeypatch):
    monkeypatch.setattr(model_manager.sys, "platform", "win32")
    assert model_manager._transcribe_archive_spec() == (
        model_manager.TRANSCRIBE_CPP_WIN_ARCHIVE,
        model_manager.TRANSCRIBE_CPP_WIN_SHA256,
    )

    monkeypatch.setattr(model_manager.sys, "platform", "linux")
    for arch in ("x86_64", "amd64", "AMD64"):
        monkeypatch.setattr(model_manager.platform, "machine", lambda a=arch: a)
        assert model_manager._transcribe_archive_spec() == (
            model_manager.TRANSCRIBE_CPP_LINUX_X86_64_ARCHIVE,
            model_manager.TRANSCRIBE_CPP_LINUX_X86_64_SHA256,
        )

    for arch in ("aarch64", "arm64", "ARM64"):
        monkeypatch.setattr(model_manager.platform, "machine", lambda a=arch: a)
        assert model_manager._transcribe_archive_spec() == (
            model_manager.TRANSCRIBE_CPP_LINUX_AARCH64_ARCHIVE,
            model_manager.TRANSCRIBE_CPP_LINUX_AARCH64_SHA256,
        )

    monkeypatch.setattr(model_manager.platform, "machine", lambda: "riscv64")
    with pytest.raises(RuntimeError, match="Unsupported Linux architecture"):
        model_manager._transcribe_archive_spec()

    monkeypatch.setattr(model_manager.sys, "platform", "darwin")
    with pytest.raises(RuntimeError, match="only supported on Windows and Linux"):
        model_manager._transcribe_archive_spec()


def test_transcribe_runtime_downloads_from_hf_first_and_falls_back_to_github(
    isolated_models_dir, monkeypatch
):
    if sys.platform != "win32":
        pytest.skip("Windows-specific HF mirror + GitHub fallback test")

    runtime_files = {
        "transcribe-native/transcribe.dll": b"MZ_t",
        "transcribe-native/ggml.dll": b"MZ_g",
        "transcribe-native/ggml-base.dll": b"MZ_b",
        "transcribe-native/ggml-vulkan.dll": b"MZ_v",
        "transcribe-native/contract.json": b'{"version":"0.6.0-1"}',
    }
    archive_bytes = _make_tar_gz(runtime_files)
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    monkeypatch.setattr(model_manager, "TRANSCRIBE_CPP_WIN_SHA256", archive_sha)
    monkeypatch.setattr(
        model_manager, "_ordered_hf_endpoints", lambda *a: ["https://hf-mirror.com"]
    )

    # 1. HF mirror succeeds -> never touches GitHub
    seen_hf: list[str] = []

    def fake_urlopen_hf(request, timeout=None):
        seen_hf.append(request.full_url)
        return _FakeResponse(archive_bytes)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_hf)
    dest1 = isolated_models_dir / "rt_hf"
    model_manager._download_transcribe_runtime(dest1)
    assert model_manager._transcribe_runtime_ready(dest1)
    assert len(seen_hf) == 1
    assert seen_hf[0].startswith(
        f"https://hf-mirror.com/{model_manager.LOCAL_RUNTIME_REPO}/resolve/"
        f"{model_manager.TRANSCRIBE_RUNTIME_REVISION}/"
    )

    # 2. HF fails -> falls back to GitHub release
    seen_fb: list[str] = []

    def fake_urlopen_fallback(request, timeout=None):
        seen_fb.append(request.full_url)
        if "hf-mirror.com" in request.full_url:
            raise OSError("HF mirror down")
        return _FakeResponse(archive_bytes)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_fallback)
    dest2 = isolated_models_dir / "rt_gh"
    model_manager._download_transcribe_runtime(dest2)
    assert model_manager._transcribe_runtime_ready(dest2)
    assert any("hf-mirror.com" in u for u in seen_fb)
    assert any("github.com/febilly/transcribe.cpp/releases/download/" in u for u in seen_fb)


@pytest.mark.parametrize(
    "machine,archive_attr,sha_attr",
    [
        ("x86_64", "TRANSCRIBE_CPP_LINUX_X86_64_ARCHIVE", "TRANSCRIBE_CPP_LINUX_X86_64_SHA256"),
        ("aarch64", "TRANSCRIBE_CPP_LINUX_AARCH64_ARCHIVE", "TRANSCRIBE_CPP_LINUX_AARCH64_SHA256"),
    ],
)
def test_transcribe_runtime_linux_hf_first_github_fallback_and_sha256(
    isolated_models_dir, monkeypatch, machine, archive_attr, sha_attr
):
    monkeypatch.setattr(model_manager.sys, "platform", "linux")
    monkeypatch.setattr(model_manager.platform, "machine", lambda: machine)

    runtime_files = {
        f"transcribe-native-linux-{machine}-cpu-vulkan/libtranscribe.so": b"ELF_t",
        f"transcribe-native-linux-{machine}-cpu-vulkan/libggml.so": b"ELF_g",
        f"transcribe-native-linux-{machine}-cpu-vulkan/libggml-base.so": b"ELF_b",
        f"transcribe-native-linux-{machine}-cpu-vulkan/libggml-vulkan.so": b"ELF_v",
        f"transcribe-native-linux-{machine}-cpu-vulkan/contract.json": b'{"version":"0.6.0-1"}',
    }
    archive_bytes = _make_tar_gz(runtime_files)
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    expected_archive = getattr(model_manager, archive_attr)

    monkeypatch.setattr(model_manager, sha_attr, archive_sha)
    monkeypatch.setattr(
        model_manager, "_ordered_hf_endpoints", lambda *a: ["https://hf-mirror.com"]
    )

    # 1. HF mirror succeeds -> never touches GitHub
    seen_hf: list[str] = []

    def fake_urlopen_hf(request, timeout=None):
        seen_hf.append(request.full_url)
        return _FakeResponse(archive_bytes)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_hf)
    dest_hf = isolated_models_dir / f"rt_linux_hf_{machine}"
    model_manager._download_transcribe_runtime(dest_hf)
    assert model_manager._transcribe_runtime_ready(dest_hf)
    assert (dest_hf / "contract.json").is_file()
    assert seen_hf == [
        f"https://hf-mirror.com/{model_manager.LOCAL_RUNTIME_REPO}/resolve/"
        f"{model_manager.TRANSCRIBE_RUNTIME_REVISION}/{expected_archive}"
    ]

    # 2. HF fails -> falls back to febilly/transcribe.cpp GitHub Release
    seen_fb: list[str] = []

    def fake_urlopen_fb(request, timeout=None):
        seen_fb.append(request.full_url)
        if "hf-mirror.com" in request.full_url:
            raise OSError("HF mirror down")
        return _FakeResponse(archive_bytes)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_fb)
    dest_gh = isolated_models_dir / f"rt_linux_gh_{machine}"
    model_manager._download_transcribe_runtime(dest_gh)
    assert model_manager._transcribe_runtime_ready(dest_gh)
    assert any("hf-mirror.com" in u for u in seen_fb)
    assert (
        f"https://github.com/febilly/transcribe.cpp/releases/download/"
        f"{model_manager.TRANSCRIBE_CPP_RELEASE_TAG}/{expected_archive}"
    ) in seen_fb

    # 3. Tampered gzip archive fails SHA256 verification on both HF and GitHub
    tampered_archive = _make_tar_gz({"transcribe-native/libtranscribe.so": b"TAMPERED"})
    monkeypatch.setattr(
        model_manager, "urlopen", lambda req, timeout=None: _FakeResponse(tampered_archive)
    )
    dest_bad = isolated_models_dir / f"rt_linux_bad_{machine}"
    with pytest.raises(OSError, match="sha256 mismatch"):
        model_manager._download_transcribe_runtime(dest_bad)
    assert not model_manager._transcribe_runtime_ready(dest_bad)


def test_extract_transcribe_archive_preserves_linux_symlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(model_manager.sys, "platform", "linux")
    archive_path = tmp_path / "linux-rt.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
        reg_data = b"ELF_real"
        info = tarfile.TarInfo(name="transcribe-native-linux-x86_64-cpu-vulkan/libtranscribe.so.0.6.0")
        info.size = len(reg_data)
        tar.addfile(info, io.BytesIO(reg_data))

        sym = tarfile.TarInfo(name="transcribe-native-linux-x86_64-cpu-vulkan/libtranscribe.so")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "libtranscribe.so.0.6.0"
        tar.addfile(sym)

        contract = b'{"version":"0.6.0-1"}'
        cinfo = tarfile.TarInfo(name="transcribe-native-linux-x86_64-cpu-vulkan/contract.json")
        cinfo.size = len(contract)
        tar.addfile(cinfo, io.BytesIO(contract))

    symlinks_created: list[tuple[str, str]] = []
    monkeypatch.setattr(
        model_manager.os,
        "symlink",
        lambda src, dst: symlinks_created.append((str(src), Path(dst).name)),
    )

    dest = tmp_path / "extracted"
    model_manager._extract_transcribe_archive(archive_path, dest)
    assert (dest / "libtranscribe.so.0.6.0").read_bytes() == b"ELF_real"
    assert (dest / "contract.json").read_bytes() == b'{"version":"0.6.0-1"}'
    assert symlinks_created == [("libtranscribe.so.0.6.0", "libtranscribe.so")]

def test_shared_cohere_isolates_stream_state_and_unloads_last(monkeypatch):
    import threading
    worker = Mock(_references=0, _lock=threading.RLock())
    worker._proc.poll.return_value = None
    factory = Mock(return_value=worker)
    monkeypatch.setattr(asr_cohere, "CohereTranscribe2ASREngine", factory)

    def decode(audio, update_context):
        before = worker.language, worker._draft_tokens
        worker._draft_tokens = [audio]
        return before

    worker.transcribe.side_effect = decode
    listen = asr_cohere.SharedCohereStream()
    speak = asr_cohere.SharedCohereStream()
    try:
        factory.assert_called_once()
        listen.set_language("ja")
        speak.set_language("en")
        assert listen.transcribe(11) == ("ja", [])
        assert speak.transcribe(22) == ("en", [])
        assert listen.transcribe(33) == ("ja", [11])
        listen.unload()
        worker.unload.assert_not_called()
        assert speak.transcribe(44) == ("en", [22])
    finally:
        listen.unload()
        speak.unload()
    worker.unload.assert_called_once()


def test_hung_cohere_worker_is_killed(tmp_path, monkeypatch):
    model = tmp_path / "test.gguf"
    model.write_bytes(b"stub")
    monkeypatch.setattr(asr_cohere, "_worker_command", lambda: [sys.executable, "-c", "import time; time.sleep(20)"])
    monkeypatch.setattr(asr_cohere, "resolve_device", lambda dev: (0, 0, "cpu"))
    monkeypatch.setitem(asr_cohere._WORKER_TIMEOUTS, "init", 0.3)
    monkeypatch.setitem(asr_cohere._WORKER_TIMEOUTS, "shutdown", 0.3)
    with pytest.raises(TimeoutError, match="init timed out"):
        asr_cohere.CohereTranscribe2ASREngine(model_path=model, runtime_dir=tmp_path)
