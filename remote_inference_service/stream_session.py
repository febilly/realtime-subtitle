"""Shared protocol-v2 full-duplex Opus streaming session for remote inference servers.

Used by both ``server.py`` (Linux / Colab / gpu4039) and ``server_windows.py`` (Windows):
binary Opus frames in -> FireRed VAD -> Qwen3-ASR -> LocalSubtitlePipeline -> Hy-MT ->
``frame`` / ``final_row`` JSON events out.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import threading
import time
from typing import Any, Callable

import numpy as np
from websockets.exceptions import ConnectionClosed

from protocol import (
    PROTOCOL_VERSION,
    REQUIRED_AUDIO_ENCODING,
    STREAM_SERVICE,
    build_translation_prompt,
    finalize_translation,
    history_signature,
    prompt_mode_for,
)


async def handle_text_translation(websocket, init, backend, translate_fn, history_limit):
    """Yakutan v2 text service for smart/dual-output targets outside the audio stream."""
    if init.get("protocol_version") != PROTOCOL_VERSION:
        await websocket.send(json.dumps({"type": "error", "code": "unsupported_protocol"}))
        return
    await websocket.send(json.dumps({"type": "init_ok", "service": "text_translation",
                                     "protocol_version": PROTOCOL_VERSION}))
    async for raw in websocket:
        payload = json.loads(raw) if isinstance(raw, str) else None
        if not isinstance(payload, dict) or payload.get("type") != "translate_text":
            await websocket.send(json.dumps({"type": "error", "code": "unsupported_message"}))
            continue
        source = str(payload.get("source") or "").strip()
        prompt = build_translation_prompt(
            payload, source, model_kind=backend.model_kind, history_limit=history_limit,
        )
        raw_text = await translate_fn(backend, prompt, source) if source else ""
        text, _ = finalize_translation(payload, source, raw_text, model_kind=backend.model_kind)
        await websocket.send(json.dumps({"type": "translation", "text": text}, ensure_ascii=False))


def check_stream_dependencies() -> list[str]:
    """Return human-readable missing dependencies required for v2 Opus streaming."""
    missing: list[str] = []
    try:
        from realtime_subtitle.audio.opus_native import ensure_libopus_available

        ensure_libopus_available()
    except Exception as exc:
        missing.append(f"libopus ({exc})")
    for module_name in ("onnxruntime", "kaldi_native_fbank"):
        try:
            __import__(module_name)
        except Exception:
            missing.append(module_name)
    try:
        from realtime_subtitle.local_inference.model_manager import is_firered_vad_cached

        if not is_firered_vad_cached():
            missing.append("FireRed VAD model files (firered_vad/Stream-VAD)")
    except Exception as exc:
        missing.append(f"FireRed VAD check failed ({exc})")
    return missing


@dataclass
class _ASRState:
    context: str = ""
    draft_tokens: list[int] | None = None

    def __post_init__(self) -> None:
        if self.draft_tokens is None:
            self.draft_tokens = []


class _ServerASREngineAdapter:
    """Duck-typed Qwen3ASREngine adapter backed by the server's shared ASREngineManager."""

    def __init__(
        self,
        manager: Any,
        loop: asyncio.AbstractEventLoop,
        *,
        cancelled: threading.Event,
    ) -> None:
        self._manager = manager
        self._loop = loop
        self._cancelled = cancelled
        self._lock = threading.RLock()
        self._state = _ASRState()
        self._language = "auto"
        self._corpus_text = ""
        self._reset_draft_pending = True

    def set_language(self, language: str) -> None:
        with self._lock:
            self._language = str(language or "auto").strip() or "auto"

    def set_corpus_text(self, text: str | None) -> None:
        with self._lock:
            self._corpus_text = str(text or "").strip()

    def reset_draft(self) -> None:
        with self._lock:
            self._reset_draft_pending = True
            self._state.draft_tokens = []

    def unload(self) -> None:
        # Shared ASREngineManager owns the loaded model weights.
        self.reset_draft()

    def transcribe(self, audio: np.ndarray, *, update_context: bool = True) -> dict[str, Any] | None:
        if self._cancelled.is_set() or self._loop.is_closed():
            return None
        waveform = np.ascontiguousarray(np.asarray(audio, dtype="<f4").reshape(-1))
        if not waveform.size:
            return None
        with self._lock:
            payload = {
                "language": self._language,
                "corpus_text": self._corpus_text,
                "context": "",
                # Never feed completed speech back into ASR prompt history.
                "update_context": False,
                "reset_draft": self._reset_draft_pending,
            }
            self._reset_draft_pending = False
            future = asyncio.run_coroutine_threadsafe(
                self._manager.transcribe("qwen3-asr", self._state, waveform, payload),
                self._loop,
            )
            result, _context, _timing = future.result()
            if update_context:
                self._state.context = ""
                self._state.draft_tokens = []
                self._reset_draft_pending = True
            return result if isinstance(result, dict) else None

    def probe_transcribe(self, audio: np.ndarray) -> dict[str, Any] | None:
        if self._cancelled.is_set() or self._loop.is_closed():
            return None
        waveform = np.ascontiguousarray(np.asarray(audio, dtype="<f4").reshape(-1))
        if not waveform.size:
            return None
        with self._lock:
            payload = {
                "language": self._language,
                "corpus_text": self._corpus_text,
                "context": "",
                "update_context": False,
                "reset_draft": True,
            }
        probe_state = _ASRState()
        future = asyncio.run_coroutine_threadsafe(
            self._manager.transcribe("qwen3-asr", probe_state, waveform, payload),
            self._loop,
        )
        result, _context, _timing = future.result()
        return result if isinstance(result, dict) else None


class _ServerRowTranslator:
    """Per-row Hy-MT revision chain backed by the server's shared HyMTBackend."""

    def __init__(
        self,
        backend: Any,
        translate_fn: Callable[[Any, str, str], Any],
        loop: asyncio.AbstractEventLoop,
        *,
        history_limit: int,
        cancelled: threading.Event,
    ) -> None:
        self._backend = backend
        self._translate_fn = translate_fn
        self._loop = loop
        self._history_limit = int(history_limit)
        self._cancelled = cancelled
        self._lock = threading.Lock()
        self._previous_source: str | None = None
        self._previous_translation: str | None = None
        self._prev_context_sig: tuple | None = None
        self._last_source_lang: str | None = None
        self._last_target_lang: str | None = None
        self._last_final = True

    def translate(
        self,
        text: str,
        *,
        source_language: str = "en",
        target_language: str = "zh",
        is_partial: bool = False,
        context_pairs: list[dict[str, str]] | None = None,
    ) -> str:
        from realtime_subtitle.shared.hymt_languages import normalize_hymt_language

        source = str(text or "").strip()
        if not source or self._cancelled.is_set() or self._loop.is_closed():
            return ""

        source_lang = normalize_hymt_language(source_language) or "en"
        target_lang = normalize_hymt_language(target_language) or "zh"
        model_kind = self._backend.model_kind
        is_streamrevise = prompt_mode_for(model_kind) == "streamrevise"
        is_final = not bool(is_partial)

        with self._lock:
            direction_changed = (
                (self._last_source_lang is not None and self._last_source_lang != source_lang)
                or (self._last_target_lang is not None and self._last_target_lang != target_lang)
            )
            if self._last_final or direction_changed:
                self._previous_source = None
                self._previous_translation = None
                self._prev_context_sig = None

            current_sig = history_signature(context_pairs, self._history_limit, model_kind=model_kind)
            context_unchanged = self._prev_context_sig is None or self._prev_context_sig == current_sig

            # Non-StreamRevise models (Hy-MT2) can safely reuse an identical partial as final.
            if (
                is_final
                and not is_streamrevise
                and not self._last_final
                and self._previous_source == source
                and self._previous_translation
                and context_unchanged
                and not direction_changed
            ):
                reused = self._previous_translation
                self._previous_source = None
                self._previous_translation = None
                self._prev_context_sig = None
                self._last_final = True
                return reused

            payload = {
                "source_lang": source_lang,
                "target_lang": target_lang,
                "is_final": is_final,
                "history": context_pairs or [],
                "previous_source": self._previous_source or "",
                "previous_translation": self._previous_translation or "",
            }
            prompt = build_translation_prompt(
                payload,
                source,
                model_kind=model_kind,
                history_limit=self._history_limit,
            )

            future = asyncio.run_coroutine_threadsafe(
                self._translate_fn(self._backend, prompt, source),
                self._loop,
            )
            raw_translation = str(future.result() or "")
            committed, _stop_reason = finalize_translation(
                payload,
                source,
                raw_translation,
                model_kind=model_kind,
                context_unchanged=context_unchanged,
            )
            self._last_source_lang = source_lang
            self._last_target_lang = target_lang
            self._last_final = is_final
            if is_final:
                self._previous_source = None
                self._previous_translation = None
                self._prev_context_sig = None
            else:
                self._previous_source = source
                self._previous_translation = committed
                self._prev_context_sig = current_sig
            return committed

    def close(self) -> None:
        return None


class _StreamConfig:
    """Thread-safe mutable runtime settings for a single subtitle stream connection."""

    def __init__(self, init: dict[str, Any]) -> None:
        self._lock = threading.Lock()
        self.source_language = "auto"
        self.translation = "one_way"
        self.translation_target_lang = "zh"
        self.target_lang_1 = "en"
        self.target_lang_2 = "ja"
        self.translation_enabled = True
        self.machine_translation = True
        self.corpus_text = ""
        self.update(init)

    def update(self, payload: dict[str, Any]) -> None:
        import realtime_subtitle.core.config as config

        with self._lock:
            if "source_language" in payload:
                self.source_language = str(payload.get("source_language") or "auto").strip() or "auto"
            if "translation" in payload:
                self.translation = str(payload.get("translation") or "one_way").strip().lower()
            if "translation_target_lang" in payload:
                target = config.canonicalize_target_lang(payload.get("translation_target_lang"), "local")
                if target:
                    self.translation_target_lang = target
            if "target_lang_1" in payload:
                first = config.canonicalize_target_lang(payload.get("target_lang_1"), "local")
                if first:
                    self.target_lang_1 = first
            if "target_lang_2" in payload:
                second = config.canonicalize_target_lang(payload.get("target_lang_2"), "local")
                if second:
                    self.target_lang_2 = second
            if "translation_enabled" in payload:
                self.translation_enabled = bool(payload.get("translation_enabled"))
            else:
                self.translation_enabled = self.translation != "none"
            if "machine_translation" in payload:
                self.machine_translation = bool(payload.get("machine_translation"))
            elif "translation_enabled" in payload or "translation" in payload:
                self.machine_translation = self.translation_enabled
            if "corpus_text" in payload:
                self.corpus_text = str(payload.get("corpus_text") or "").strip()

    def snapshot(self) -> tuple[str, str, str, str, bool, bool]:
        with self._lock:
            return (
                self.translation,
                self.translation_target_lang,
                self.target_lang_1,
                self.target_lang_2,
                self.translation_enabled,
                self.machine_translation,
            )

    def resolve_target_language(self, detected_source_lang: str) -> str:
        import realtime_subtitle.core.config as config

        mode, target, first, second, _enabled, _mt = self.snapshot()
        if mode != "two_way":
            return target or "zh"
        src = config.normalize_language_code(detected_source_lang)
        if src == config.normalize_language_code(first):
            return second
        if src == config.normalize_language_code(second):
            return first
        return first


async def handle_subtitle_stream(
    websocket,
    init: dict[str, Any],
    *,
    asr_manager: Any,
    hymt_backend: Any,
    translate_fn: Callable[[Any, str, str], Any],
    history_limit: int,
    model_name: str,
    log_fn: Callable[[str, str], None] | None = None,
    log_err_fn: Callable[[str, str], None] | None = None,
) -> None:
    """Serve one protocol-v2 full-duplex Opus subtitle stream session."""
    from realtime_subtitle.audio.opus_audio import RawOpusDecoder
    from realtime_subtitle.local_inference.recognizer import LocalQwenRecognizer
    from realtime_subtitle.local_inference.subtitle_pipeline import LocalSubtitlePipeline
    from realtime_subtitle.shared.hymt_languages import normalize_hymt_language

    if int(init.get("protocol_version") or 0) != PROTOCOL_VERSION:
        await websocket.send(json.dumps({
            "type": "error",
            "code": "unsupported_protocol",
            "message": f"protocol_version {PROTOCOL_VERSION} is required",
        }))
        return
    if str(init.get("service") or "") != STREAM_SERVICE:
        await websocket.send(json.dumps({
            "type": "error",
            "code": "unsupported_service",
            "message": f"service '{STREAM_SERVICE}' is required",
        }))
        return
    if str(init.get("audio_encoding") or "").strip().lower() != REQUIRED_AUDIO_ENCODING:
        await websocket.send(json.dumps({
            "type": "error",
            "code": "unsupported_audio_encoding",
            "message": "audio_encoding must be 'opus'",
        }))
        return
    if int(init.get("sample_rate") or 16000) != 16000:
        await websocket.send(json.dumps({
            "type": "error",
            "code": "unsupported_sample_rate",
            "message": "sample_rate must be 16000",
        }))
        return

    segmentation_mode = init.get("segmentation_mode", "sentence")
    if segmentation_mode not in ("sentence", "silence"):
        await websocket.send(json.dumps({
            "type": "error", "code": "unsupported_segmentation_mode",
            "message": "segmentation_mode must be 'sentence' or 'silence'",
        }))
        return

    decoder = RawOpusDecoder(16000)
    loop = asyncio.get_running_loop()
    outgoing: asyncio.Queue[str | None] = asyncio.Queue()
    disconnected = threading.Event()
    stream_cfg = _StreamConfig(init)
    model_kind = hymt_backend.model_kind

    def enqueue_json(payload: dict[str, Any]) -> None:
        if disconnected.is_set() or loop.is_closed():
            return
        text = json.dumps(payload, ensure_ascii=False)
        try:
            loop.call_soon_threadsafe(outgoing.put_nowait, text)
        except RuntimeError:
            pass

    def on_frame(frame: dict[str, Any]) -> None:
        enqueue_json({"type": "frame", "frame": frame})

    def on_final(row: dict[str, Any]) -> None:
        enqueue_json({"type": "final_row", "row": row})

    def on_error(error: Exception | str) -> None:
        message = str(error)
        if log_err_fn is not None:
            log_err_fn("流式", message)
        enqueue_json({"type": "error", "code": "stream_error", "message": message})

    pipeline = LocalSubtitlePipeline(
        lambda: _ServerRowTranslator(
            hymt_backend,
            translate_fn,
            loop,
            history_limit=history_limit,
            cancelled=disconnected,
        ),
        on_frame,
        on_final,
        on_error,
        silence_only=segmentation_mode == "silence",
    )
    pipeline.set_machine_translation(stream_cfg.snapshot()[5])

    def on_recognition(text: str, is_final: bool, raw: dict | None) -> None:
        if not text:
            return
        detected = normalize_hymt_language((raw or {}).get("language")) or "en"
        target_lang = stream_cfg.resolve_target_language(detected)
        translation_enabled = stream_cfg.snapshot()[4]
        pipeline.update(
            text,
            is_final,
            detected,
            target_lang,
            translation_enabled=translation_enabled,
            semantic_suffix=(raw or {}).get("semantic_suffix_text") if is_final else None,
        )

    recognizer = LocalQwenRecognizer(
        on_recognition,
        on_error,
        source_language=stream_cfg.source_language,
        corpus_text=stream_cfg.corpus_text,
        engine_factory=lambda: _ServerASREngineAdapter(asr_manager, loop, cancelled=disconnected),
        enable_boundary_scout=False,
        silence_only=segmentation_mode == "silence",
    )

    async def sender_loop() -> None:
        while True:
            item = await outgoing.get()
            if item is None:
                return
            try:
                await websocket.send(item)
            except Exception:
                disconnected.set()
                return

    started_at = time.monotonic()
    graceful_stop = False
    sender_task: asyncio.Task | None = None
    try:
        recognizer.start()
        await websocket.send(json.dumps({
            "segmentation_mode": segmentation_mode,
            "type": "init_ok",
            "protocol_version": PROTOCOL_VERSION,
            "service": STREAM_SERVICE,
            "audio_encoding": REQUIRED_AUDIO_ENCODING,
            "sample_rate": 16000,
            "translation_model": model_kind,
            "model": model_name,
            "prompt_mode": prompt_mode_for(model_kind),
        }, ensure_ascii=False))
        sender_task = asyncio.create_task(sender_loop())
        if log_fn is not None:
            log_fn("流式", f"已建立 Opus 流式字幕会话 (翻译模型: {model_name})")

        async for raw in websocket:
            if isinstance(raw, (bytes, bytearray)):
                try:
                    pcm = decoder.decode(raw)
                except Exception as exc:
                    on_error(f"Opus 解码失败: {exc}")
                    continue
                if pcm:
                    recognizer.send(pcm)
                continue

            try:
                payload = json.loads(raw)
            except Exception:
                on_error("收到无效 JSON 控制消息")
                continue
            if not isinstance(payload, dict):
                on_error("控制消息必须为 JSON 对象")
                continue
            msg_type = payload.get("type")
            if msg_type == "config_update":
                stream_cfg.update(payload)
                pipeline.set_machine_translation(stream_cfg.snapshot()[5])
                if "source_language" in payload:
                    recognizer.set_source_language(stream_cfg.source_language)
                if "corpus_text" in payload:
                    recognizer.set_corpus_text(stream_cfg.corpus_text)
            elif msg_type == "stop":
                graceful_stop = True
                break
            else:
                enqueue_json({
                    "type": "error",
                    "code": "unsupported_message",
                    "message": f"unsupported message type: {msg_type!r}",
                })
    except ConnectionClosed:
        disconnected.set()
    finally:
        decoder.close()
        if not graceful_stop:
            disconnected.set()
        try:
            await asyncio.to_thread(recognizer.stop)
        except Exception as exc:
            if log_err_fn is not None:
                log_err_fn("流式", f"停止识别器失败: {exc}")
        try:
            await asyncio.to_thread(pipeline.close)
        except Exception as exc:
            if log_err_fn is not None:
                log_err_fn("流式", f"关闭字幕管线失败: {exc}")
        if sender_task is not None:
            if graceful_stop and not disconnected.is_set():
                enqueue_json({"type": "stopped"})
            try:
                outgoing.put_nowait(None)
            except Exception:
                pass
            await asyncio.gather(sender_task, return_exceptions=True)
        if log_fn is not None:
            elapsed = round(time.monotonic() - started_at, 1)
            log_fn("流式", f"Opus 流式字幕会话已结束 (时长: {elapsed}s)")
