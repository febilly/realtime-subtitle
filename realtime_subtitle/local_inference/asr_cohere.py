"""Cohere Transcribe 2.0 local ASR engine backed by transcribe.cpp in a worker process."""
from __future__ import annotations

from collections import deque
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

import numpy as np

import realtime_subtitle.core.config as config
from realtime_subtitle.outputs.child_job import bind_to_app_lifetime
from .cohere_asr_worker import COHERE_MIN_SAMPLES, read_frame, write_frame
from .gpu_devices import describe_device, resolve_device
from .model_manager import (
    get_cohere_transcribe_2_model_path,
    transcribe_bin_dir,
    warn_if_weights_not_resident,
)

logger = logging.getLogger(__name__)
COHERE_SAMPLE_RATE = 16000

# The 14 languages supported by Cohere Transcribe 2.0.
COHERE_LANG_MAP = {
    "en": "English",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "es": "Spanish",
    "pt": "Portuguese",
    "el": "Greek",
    "nl": "Dutch",
    "pl": "Polish",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "vi": "Vietnamese",
    "ar": "Arabic",
}

# Characters strongly distinctive to Vietnamese (not shared by en/fr/de/es/it/pt/nl/pl).
_VIETNAMESE_CHARS = frozenset(
    "ăâđêôơưĂÂĐÊÔƠƯ"
    "ạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ"
    "ẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ"
)


def normalize_cohere_language(language: str | None) -> str | None:
    """Return a supported 2-letter Cohere Transcribe 2.0 language hint, or None for auto."""
    raw = str(language or "").strip().lower().replace("_", "-")
    if not raw or raw == "auto":
        return None
    base = raw.split("-", 1)[0]
    if base in COHERE_LANG_MAP:
        return base
    return None


def infer_cohere_language(text: str) -> str:
    """Best-effort script-based language hint when Cohere runs in auto mode.

    Cohere Transcribe 2.0 does not emit a language token in auto mode
    (``<|unklang|>``), so ``transcribe_detected_language()`` is empty. Inferring
    distinctive scripts keeps two-way translation (e.g. zh/ja/ko/ar/el/vi <-> en)
    working without requiring a separate language-ID model.
    """
    if not text:
        return ""
    has_kana = False
    has_hangul = False
    has_cjk = False
    has_arabic = False
    has_greek = False
    has_viet = False
    for ch in text:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF:
            has_kana = True
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
            has_hangul = True
        elif 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            has_cjk = True
        elif 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F or 0x08A0 <= code <= 0x08FF:
            has_arabic = True
        elif 0x0370 <= code <= 0x03FF or 0x1F00 <= code <= 0x1FFF:
            has_greek = True
        elif ch in _VIETNAMESE_CHARS:
            has_viet = True

    if has_kana:
        return "ja"
    if has_hangul:
        return "ko"
    if has_cjk:
        return "zh"
    if has_arabic:
        return "ar"
    if has_greek:
        return "el"
    if has_viet:
        return "vi"
    return ""


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-cohere-asr-worker"]
    return [sys.executable, "-m", "realtime_subtitle.local_inference.cohere_asr_worker"]


class CohereTranscribe2ASREngine:
    """Speech-to-text using Cohere Transcribe 2.0 (Q5_K_M GGUF) via transcribe.cpp."""

    def __init__(
        self,
        model_path: str | Path | None = None,
        *,
        runtime_dir: str | Path | None = None,
        corpus_text: str | None = None,
    ) -> None:
        resolved_model = Path(model_path) if model_path else get_cohere_transcribe_2_model_path()
        if resolved_model is None or not resolved_model.is_file():
            raise RuntimeError("Cohere Transcribe 2.0 model file is not downloaded")
        resolved_runtime = Path(runtime_dir) if runtime_dir else transcribe_bin_dir()

        self.model_path = str(resolved_model.resolve())
        self.model_dir = str(resolved_model.resolve().parent)
        self.runtime_dir = str(resolved_runtime.resolve())
        self.language: str | None = None
        self._corpus_text = (corpus_text or "").strip()
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_lines: deque[str] = deque(maxlen=40)
        self._stderr_thread: threading.Thread | None = None

        requested_device = getattr(config, "LOCAL_INFERENCE_DEVICE", "auto")
        n_gpu_layers, main_gpu, effective_device = resolve_device(requested_device)
        self.device = effective_device

        def start_and_init() -> dict[str, Any]:
            self._spawn_worker()
            return self._request(
                {
                    "cmd": "init",
                    "runtime_dir": self.runtime_dir,
                    "model_path": self.model_path,
                    "device": "cpu" if n_gpu_layers == 0 else effective_device,
                    "main_gpu": None if n_gpu_layers == 0 else main_gpu,
                }
            )

        try:
            if n_gpu_layers > 0:
                with warn_if_weights_not_resident("Cohere Transcribe 2.0", self.model_path):
                    info = start_and_init()
            else:
                info = start_and_init()
        except Exception:
            self.unload()
            raise

        self.active_device = str(info.get("device") or describe_device(effective_device))
        self.runtime_version = str(info.get("version") or "")
        logger.info(
            "Cohere Transcribe 2.0 loaded: model=%s runtime=%s (device=%s -> %s)",
            Path(self.model_path).name,
            self.runtime_version or "transcribe.cpp",
            requested_device,
            self.active_device,
        )

    def _spawn_worker(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        env = os.environ.copy()
        env["GGML_VK_ENABLE_MEMORY_PRIORITY"] = "1"
        env.pop("GGML_VK_ALLOW_SYSMEM_FALLBACK", None)
        env["GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM"] = "1"

        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": env,
            "cwd": str(repo_root),
            "bufsize": 0,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        proc = subprocess.Popen(_worker_command(), **kwargs)
        bind_to_app_lifetime(proc.pid)
        self._proc = proc
        self._stderr_lines.clear()

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            try:
                for raw in iter(proc.stderr.readline, b""):
                    line = raw.decode("utf-8", "replace").rstrip()
                    if line:
                        self._stderr_lines.append(line)
                        logger.debug("[cohere-asr-worker] %s", line)
            except Exception:
                pass

        self._stderr_thread = threading.Thread(
            target=_drain_stderr,
            name="CohereASRWorkerStderr",
            daemon=True,
        )
        self._stderr_thread.start()

    def _request(self, header: dict[str, Any], payload: bytes = b"") -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Cohere Transcribe 2.0 worker is not running")
        try:
            write_frame(proc.stdin, header, payload)
            response_frame = read_frame(proc.stdout)
        except Exception as exc:
            tail = " | ".join(list(self._stderr_lines)[-5:])
            detail = f" ({tail})" if tail else ""
            raise RuntimeError(f"Cohere Transcribe 2.0 worker communication failed: {exc}{detail}") from exc
        if response_frame is None:
            rc = proc.poll()
            tail = " | ".join(list(self._stderr_lines)[-5:])
            detail = f": {tail}" if tail else ""
            raise RuntimeError(f"Cohere Transcribe 2.0 worker exited unexpectedly (rc={rc}){detail}")
        resp, _ = response_frame
        if not resp.get("ok"):
            raise RuntimeError(str(resp.get("error") or "Cohere Transcribe 2.0 worker error"))
        return resp

    def set_language(self, language: str) -> None:
        self.language = normalize_cohere_language(language)

    def set_corpus_text(self, text: str | None) -> None:
        # Cohere Transcribe 2.0 does not accept prompt/context conditioning.
        self._corpus_text = (text or "").strip()

    def set_context(self, context: str) -> None:
        _ = context

    def reset_draft(self) -> None:
        # No speculative draft cache in transcribe.cpp Cohere v2.
        return None

    def to_device(self, device: str) -> bool:
        _ = device
        return False

    def probe_transcribe(self, audio: np.ndarray) -> dict | None:
        return self.transcribe(audio, update_context=False)

    def transcribe(self, audio: np.ndarray, *, update_context: bool = True) -> dict | None:
        with self._lock:
            if self._proc is None or len(audio) < COHERE_MIN_SAMPLES:
                return None

            samples = np.ascontiguousarray(audio, dtype=np.float32)
            style = str(getattr(config, "LOCAL_COHERE_TRANSCRIPT_STYLE", "clean") or "clean").strip().lower()
            if style not in ("clean", "verbatim"):
                style = "clean"

            started = time.monotonic()
            resp = self._request(
                {
                    "cmd": "transcribe",
                    "language": self.language or "",
                    "transcript_style": style,
                },
                samples.tobytes(),
            )
            elapsed_ms = (time.monotonic() - started) * 1000.0
            timings = resp.get("timings") or {}
            if getattr(config, "LOCAL_QWEN_LOG_PIPELINE_TIMING", False):
                logger.info(
                    "[cohere-transcribe-2] timing audio=%.2fs total=%.0fms mel=%.0fms encode=%.0fms decode=%.0fms",
                    samples.size / COHERE_SAMPLE_RATE,
                    elapsed_ms,
                    float(timings.get("mel_ms") or 0.0),
                    float(timings.get("encode_ms") or 0.0),
                    float(timings.get("decode_ms") or 0.0),
                )

            text = str(resp.get("text") or "").strip()
            if not text:
                return None

            detected = normalize_cohere_language(resp.get("language")) or self.language or infer_cohere_language(text)
            return {
                "text": text,
                "language": detected,
                "language_name": COHERE_LANG_MAP.get(detected, ""),
            }

    def unload(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin is not None and proc.stdout is not None:
                    try:
                        write_frame(proc.stdin, {"cmd": "shutdown"})
                        read_frame(proc.stdout)
                    except Exception:
                        pass
            finally:
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            logger.info("Cohere Transcribe 2.0 engine unloaded")
