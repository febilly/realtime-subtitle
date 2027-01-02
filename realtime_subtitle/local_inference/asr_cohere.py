"""Cohere Transcribe 2.0 local ASR engine backed by transcribe.cpp in a worker process."""
from __future__ import annotations

from collections import deque
import logging
import os
from pathlib import Path
import re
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
from .repetition_guard import has_repeated_block, tail_repeats, text_units

logger = logging.getLogger(__name__)
COHERE_SAMPLE_RATE = 16000
# Silent warmup lengths (seconds) covering small, medium, and large ggml-vulkan
# encoder tile buckets so shader pipelines compile once at load instead of
# stalling live captions mid-session.
_VULKAN_WARMUP_SECONDS = (1.0, 3.68, 5.12)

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


_CHAR_LOOP_RE = re.compile(r"(.{1,12}?)\1{4,}", re.DOTALL)
_CHAR_RUNAWAY_RE = re.compile(r"([^\s]{1,12}?)\1{5,}", re.DOTALL)
_WORD_LOOP_RE = re.compile(
    r"(\b[^\W_]+(?:\s+[^\W_]+){0,3}\b)(?:[\s,、。!?！？;；:：]+\1){4,}",
    re.IGNORECASE,
)


def is_asr_repetition_runaway(
    text: str, *, truncated: bool = False, audio_seconds: float = 0.0
) -> bool:
    """Detect Cohere greedy-decode repetition loops (which run to the 512-token cap)."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return False
    units = text_units(cleaned)
    if truncated:
        if len(units) >= 4 and (
            tail_repeats(units, min_count=4) or has_repeated_block(units, min_count=4)
        ):
            return True
        if audio_seconds > 0 and len(units) > max(40, int(audio_seconds * 25)):
            return True
    if _CHAR_RUNAWAY_RE.search(cleaned):
        return True
    if len(units) < 6:
        return False
    if tail_repeats(units, min_count=6):
        return True
    if has_repeated_block(units, min_count=8):
        return True
    return False


def collapse_asr_repetitions(text: str, *, max_repeats: int = 3) -> str:
    """Fold runaway consecutive character/word loops down to a bounded count."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    limit = max(1, int(max_repeats))
    for _ in range(5):
        updated = _WORD_LOOP_RE.sub(lambda m: " ".join([m.group(1)] * limit), cleaned)
        updated = _CHAR_LOOP_RE.sub(lambda m: m.group(1) * limit, updated)
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned.strip()


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-cohere-asr-worker"]
    return [sys.executable, "-m", "realtime_subtitle.local_inference.cohere_asr_worker"]


_WORKER_TIMEOUTS = {"init": 180.0, "transcribe": 60.0, "shutdown": 3.0}


class CohereTranscribe2ASREngine:
    """Speech-to-text using Cohere Transcribe 2.0 (Q5_K_M GGUF) via transcribe.cpp."""

    # Cohere re-decodes the full window from scratch with no speculative draft
    # bias; tell the recognizer to finalize & trim when a second speaker causes
    # a previously complete live sentence to be dropped on the next pass.
    REQUIRES_DROPPED_PREFIX_GUARD = True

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
        self._draft_tokens: list[int] = []
        self._lock = threading.RLock()
        self._references = 0
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_lines: deque[str] = deque(maxlen=40)
        self._stderr_thread: threading.Thread | None = None

        from .cpu_threads import device_runs_on_cpu, resolve_cpu_threads

        requested_device = getattr(config, "LOCAL_INFERENCE_DEVICE", "auto")
        n_gpu_layers, main_gpu, effective_device = resolve_device(requested_device)
        self.device = effective_device

        cohere_n_threads = 0
        if device_runs_on_cpu(effective_device):
            mt_peer_device = (
                getattr(config, "LOCAL_TRANSLATION_DEVICE", "auto")
                if getattr(config, "LOCAL_INFERENCE_BACKEND", "local") == "local"
                else None
            )
            cohere_n_threads, _ = resolve_cpu_threads(
                this_device=effective_device,
                peer_device=mt_peer_device,
            )

        def start_and_init() -> dict[str, Any]:
            self._spawn_worker()
            init_payload: dict[str, Any] = {
                "cmd": "init",
                "runtime_dir": self.runtime_dir,
                "model_path": self.model_path,
                "device": "cpu" if n_gpu_layers == 0 else effective_device,
                "main_gpu": None if n_gpu_layers == 0 else main_gpu,
            }
            if cohere_n_threads > 0:
                init_payload["n_threads"] = cohere_n_threads
            return self._request(init_payload)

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
        self.draft_bias_supported = bool(info.get("draft_bias_supported"))
        logger.info(
            "Cohere Transcribe 2.0 loaded: model=%s runtime=%s (device=%s -> %s, draft_bias=%s)",
            Path(self.model_path).name,
            self.runtime_version or "transcribe.cpp",
            requested_device,
            self.active_device,
            "on" if self.draft_bias_supported else "off",
        )
        if str(info.get("backend") or "").lower() == "vulkan":
            self._warmup_vulkan_pipelines()

    def _warmup_vulkan_pipelines(self) -> None:
        """Pre-compile ggml-vulkan encoder shader buckets at startup."""
        started = time.monotonic()
        try:
            for seconds in _VULKAN_WARMUP_SECONDS:
                silence = np.zeros(int(round(seconds * COHERE_SAMPLE_RATE)), dtype=np.float32)
                self._request(
                    {
                        "cmd": "transcribe",
                        "language": "",
                        "transcript_style": "verbatim",
                        "draft_tokens": [],
                        "draft_bias": 0.0,
                        "bias_tail": 0,
                        "repetition_guard": False,
                    },
                    silence.tobytes(),
                )
        except TimeoutError:
            self.unload()
            raise
        except Exception as exc:
            logger.warning("Cohere Transcribe 2.0 Vulkan warmup failed (continuing): %s", exc)
            return
        logger.info(
            "Cohere Transcribe 2.0 Vulkan shader warmup finished in %.0f ms",
            (time.monotonic() - started) * 1000.0,
        )

    def _spawn_worker(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        env = os.environ.copy()
        env["GGML_VK_ENABLE_MEMORY_PRIORITY"] = "1"
        env.pop("GGML_VK_ALLOW_SYSMEM_FALLBACK", None)
        env["GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM"] = "1"
        # VK_NV_cooperative_matrix2 causes 2-12s per-shape shader compile stalls
        # on cold Vulkan caches across variable ASR clip lengths; standard Vulkan
        # shaders match steady-state latency (~100ms) with ~4x faster cold compile.
        env.setdefault("GGML_VK_DISABLE_COOPMAT2", "1")
        if sys.platform.startswith("linux"):
            existing_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = (
                f"{self.runtime_dir}{os.pathsep}{existing_ld}" if existing_ld else self.runtime_dir
            )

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
        cmd = header["cmd"]
        timeout = _WORKER_TIMEOUTS[cmd]
        timed_out = threading.Event()

        def abort() -> None:
            timed_out.set()
            try:
                proc.kill()  # unblocks both a stalled pipe write and a partial read
            except OSError:
                pass

        watchdog = threading.Timer(timeout, abort)
        watchdog.daemon = True
        watchdog.start()
        try:
            try:
                write_frame(proc.stdin, header, payload)
                response_frame = read_frame(proc.stdout)
            finally:
                watchdog.cancel()
                watchdog.join()
                if timed_out.is_set():
                    raise TimeoutError(f"{cmd} timed out after {timeout:g}s")
        except TimeoutError:
            raise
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
        """Clear previous-partial draft tokens at sentence boundaries."""
        with self._lock:
            self._draft_tokens = []

    def to_device(self, device: str) -> bool:
        _ = device
        return False

    def probe_transcribe(self, audio: np.ndarray) -> dict | None:
        """Transcribe an audio prefix without disturbing live streaming draft state."""
        with self._lock:
            saved_draft = list(getattr(self, "_draft_tokens", ()))
            try:
                self._draft_tokens = []
                return self.transcribe(audio, update_context=False)
            finally:
                self._draft_tokens = saved_draft

    def transcribe(self, audio: np.ndarray, *, update_context: bool = True) -> dict | None:
        with self._lock:
            if self._proc is None or len(audio) < COHERE_MIN_SAMPLES:
                return None

            samples = np.ascontiguousarray(audio, dtype=np.float32)
            style = str(
                getattr(config, "LOCAL_COHERE_TRANSCRIPT_STYLE", "verbatim") or "verbatim"
            ).strip().lower()
            if style not in ("clean", "verbatim"):
                style = "verbatim"

            use_draft = bool(getattr(config, "LOCAL_SPECULATIVE_DECODE", True))
            draft_tokens = list(getattr(self, "_draft_tokens", ())) if use_draft else []
            draft_bias = max(
                0.0,
                float(
                    getattr(
                        config,
                        "LOCAL_COHERE_ASR_DRAFT_BIAS",
                        getattr(config, "LOCAL_QWEN_ASR_DRAFT_BIAS", 1.0),
                    )
                ),
            )
            bias_tail = max(
                0,
                int(
                    getattr(
                        config,
                        "LOCAL_COHERE_ASR_DRAFT_BIAS_TAIL_TOKENS",
                        getattr(config, "LOCAL_QWEN_ASR_DRAFT_BIAS_TAIL_TOKENS", 6),
                    )
                ),
            )

            started = time.monotonic()
            resp = self._request(
                {
                    "cmd": "transcribe",
                    "language": self.language or "",
                    "transcript_style": style,
                    "draft_tokens": draft_tokens,
                    "draft_bias": draft_bias if draft_tokens else 0.0,
                    "bias_tail": bias_tail,
                    "repetition_guard": True,
                },
                samples.tobytes(),
            )
            elapsed_ms = (time.monotonic() - started) * 1000.0
            timings = resp.get("timings") or {}
            draft_stats = resp.get("draft_stats") or {}
            audio_sec = samples.size / COHERE_SAMPLE_RATE
            if getattr(config, "LOCAL_QWEN_LOG_PIPELINE_TIMING", False):
                logger.info(
                    "[cohere-transcribe-2] timing audio=%.2fs total=%.0fms mel=%.0fms encode=%.0fms decode=%.0fms "
                    "passes=%s draft=%s/%s biased=%s",
                    audio_sec,
                    elapsed_ms,
                    float(timings.get("mel_ms") or 0.0),
                    float(timings.get("encode_ms") or 0.0),
                    float(timings.get("decode_ms") or 0.0),
                    int(draft_stats.get("passes") or 0),
                    int(draft_stats.get("accepted") or 0),
                    int(draft_stats.get("drafted") or 0),
                    int(draft_stats.get("biased") or 0),
                )

            text = str(resp.get("text") or "").strip()
            if not text:
                self._draft_tokens = []
                return None

            truncated = bool(resp.get("truncated"))
            stopped_on_repetition = bool(resp.get("stopped_on_repetition"))
            runaway = stopped_on_repetition or is_asr_repetition_runaway(
                text, truncated=truncated, audio_seconds=audio_sec
            )
            if runaway:
                self._draft_tokens = []
                logger.warning(
                    "[cohere-transcribe-2] runaway repetition detected "
                    "(final=%s truncated=%s native_stop=%s chars=%d audio=%.2fs)",
                    update_context,
                    truncated,
                    stopped_on_repetition,
                    len(text),
                    audio_sec,
                )
                if not update_context:
                    return None
                text = collapse_asr_repetitions(text)
                if not text:
                    return None

            raw_tokens = resp.get("tokens")
            if update_context or runaway or truncated:
                self._draft_tokens = []
            elif isinstance(raw_tokens, list):
                self._draft_tokens = [int(tok) for tok in raw_tokens]
            else:
                self._draft_tokens = []

            detected = normalize_cohere_language(resp.get("language")) or self.language or infer_cohere_language(text)
            result: dict[str, Any] = {
                "text": text,
                "language": detected,
                "language_name": COHERE_LANG_MAP.get(detected, ""),
            }
            if runaway:
                result["repetition_runaway"] = True
            return result

    def unload(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin is not None and proc.stdout is not None:
                    try:
                        self._request({"cmd": "shutdown"})
                    except Exception:
                        pass
            finally:
                self._proc = None
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
                finally:
                    for pipe in (proc.stdin, proc.stdout, proc.stderr):
                        if pipe is not None:
                            try:
                                pipe.close()
                            except OSError:
                                pass
            logger.info("Cohere Transcribe 2.0 engine unloaded")

_registry_lock = threading.Lock()
_workers: dict[tuple[str, str, str], CohereTranscribe2ASREngine] = {}


class SharedCohereStream:
    """One worker per model/runtime/device, with per-stream decoding state."""

    def __init__(self, *, corpus_text: str | None = None) -> None:
        self._key = (str(get_cohere_transcribe_2_model_path()), str(transcribe_bin_dir()),
                     str(getattr(config, "LOCAL_INFERENCE_DEVICE", "auto")))
        with _registry_lock:
            worker = _workers.get(self._key)
            if worker is None or worker._proc is None or worker._proc.poll() is not None:
                worker = CohereTranscribe2ASREngine(corpus_text=corpus_text)
                _workers[self._key] = worker
            worker._references += 1
            self._worker = worker
        self._closed = False
        self.language: str | None = None
        self._draft_tokens: list[int] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._worker, name)

    def set_language(self, language: str) -> None:
        with self._worker._lock:
            self.language = normalize_cohere_language(language)

    def set_corpus_text(self, text: str | None) -> None:
        # Cohere does not accept a prompt.
        pass

    def reset_draft(self) -> None:
        with self._worker._lock:
            self._draft_tokens = []

    def transcribe(self, audio: np.ndarray, *, update_context: bool = True) -> dict | None:
        return self._decode(audio, update_context, probe=False)

    def probe_transcribe(self, audio: np.ndarray) -> dict | None:
        return self._decode(audio, False, probe=True)

    def _decode(self, audio: np.ndarray, update_context: bool, *, probe: bool) -> dict | None:
        worker = self._worker
        with worker._lock:
            if self._closed:
                return None
            worker.language = self.language
            worker._draft_tokens = self._draft_tokens
            try:
                if probe:
                    return worker.probe_transcribe(audio)
                return worker.transcribe(audio, update_context=update_context)
            finally:
                self._draft_tokens = worker._draft_tokens
                worker._draft_tokens = []
                worker.language = None

    def unload(self) -> None:
        with _registry_lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            worker._references -= 1
            if not worker._references:
                if _workers.get(self._key) is worker:
                    del _workers[self._key]
                worker.unload()
