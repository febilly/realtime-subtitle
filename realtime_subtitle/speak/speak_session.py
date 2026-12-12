"""Independent microphone ("Speak") recognition, translation, and OSC session.

Completely decoupled from Listen's ProviderManager and global relay state:
- Owns its own microphone AudioStreamer, ASR client (Qwen-Audio-3.1 WS or
  shared-weight LocalQwenRecognizer), translator (DeepSeek streaming or
  shared-weight HyMT2API), VRChat MuteSelf listener, and error reporting.
- Always sends finalized (and optional partial) spoken output to VRChat chatbox
  via ``osc_manager`` using ``own=True`` so it merges seamlessly with Listen's
  optional OSC subtitles using the existing ``>…<`` history mechanism.
- Broadcasts dedicated WebSocket events (``speak_status``, ``speak_update``,
  ``speak_error``, ``speak_config``) consumed by the main window Speak bar,
  optional inline timeline, settings window, and separate "Me" desktop/VR
  overlays.
"""
from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from realtime_subtitle.audio.audio_capture import AudioStreamer
from realtime_subtitle.outputs.osc_manager import osc_manager
from .config import SpeakConfig, get_speak_env_status, parse_hotwords_entries
from .qwen_asr_client import QwenAudio3WsClient, QwenEndpointInfo
from .translator import (
    DeepSeekStreamingTranslator,
    LocalSpeakTranslator,
    SmartLanguageSelector,
    SpeakTranslator,
    detect_simple_language,
    resolve_effective_targets,
)

logger = logging.getLogger(__name__)


class _MicMeterAndGateSink:
    """AudioStreamer sink that computes live mic RMS level and optional VAD gating."""

    def __init__(
        self,
        downstream_send: Callable[[bytes], None],
        *,
        on_level: Callable[[float], None],
        vad_gate_enabled: bool = False,
        vad_threshold: float = 0.50,
        tail_protection_ms: int = 200,
        pre_roll_ms: int = 400,
        sample_rate: int = 16000,
    ) -> None:
        self._downstream_send = downstream_send
        self._on_level = on_level
        self._vad_gate_enabled = bool(vad_gate_enabled)
        self._vad_threshold = float(vad_threshold)
        self._tail_s = max(0.0, float(tail_protection_ms) / 1000.0)
        self._sample_rate = sample_rate
        self._pre_roll_bytes = int(sample_rate * 2 * (pre_roll_ms / 1000.0))
        self._pre_roll: deque[bytes] = deque()
        self._pre_roll_size = 0
        self._in_speech = False
        self._last_voice_time = 0.0
        self._last_level_emit = 0.0
        self._muted = False

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        if self._muted:
            self._in_speech = False
            self._pre_roll.clear()
            self._pre_roll_size = 0
            self._on_level(0.0)

    def update_vad(self, *, enabled: bool, threshold: float, tail_protection_ms: int) -> None:
        self._vad_gate_enabled = bool(enabled)
        self._vad_threshold = float(threshold)
        self._tail_s = max(0.0, float(tail_protection_ms) / 1000.0)

    def send(self, data: bytes) -> None:
        if not data or self._muted:
            return
        samples = np.frombuffer(data, dtype=np.int16)
        if samples.size == 0:
            return
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)) / 32768.0)
        level = min(1.0, rms * 6.0)
        now = time.monotonic()
        if now - self._last_level_emit >= 0.08:
            self._last_level_emit = now
            self._on_level(level)

        if not self._vad_gate_enabled:
            self._downstream_send(data)
            return

        # Map 0.1..0.95 UI threshold onto an intuitive RMS speech threshold.
        rms_thresh = 0.004 + (self._vad_threshold ** 2) * 0.045
        if rms >= rms_thresh:
            self._last_voice_time = now
            if not self._in_speech:
                self._in_speech = True
                while self._pre_roll:
                    self._downstream_send(self._pre_roll.popleft())
                self._pre_roll_size = 0
            self._downstream_send(data)
            return

        if self._in_speech:
            if now - self._last_voice_time <= max(0.6, self._tail_s):
                self._downstream_send(data)
                return
            self._in_speech = False

        self._pre_roll.append(data)
        self._pre_roll_size += len(data)
        while self._pre_roll and self._pre_roll_size > self._pre_roll_bytes:
            self._pre_roll_size -= len(self._pre_roll.popleft())


class SpeakSession:
    """Manages the full Speak pipeline independently of the Listen session."""

    def __init__(
        self,
        broadcast_callback: Callable[[Dict[str, Any]], Any],
        *,
        osc_mgr=None,
        endpoint_resolver: Optional[Callable[[str], QwenEndpointInfo]] = None,
        translator_factory: Optional[Callable[[str], SpeakTranslator]] = None,
        is_others_sending_osc: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._broadcast_callback = broadcast_callback
        self._osc_manager = osc_mgr if osc_mgr is not None else osc_manager
        self._endpoint_resolver = endpoint_resolver
        self._translator_factory = translator_factory
        self._is_others_sending_osc = is_others_sending_osc

        self.config = SpeakConfig()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._lifecycle_lock = asyncio.Lock()

        self._running = False
        self._paused = False
        self._state = "idle"  # idle | connecting | listening | speaking | muted | paused | error
        self._error_code = ""
        self._error_message = ""
        self._muted_by_vrchat = False
        self._mic_level = 0.0
        self._last_speech_ts: Optional[float] = None
        self._session_generation = 0

        self._asr_client: Any = None
        self._audio_streamer: Optional[AudioStreamer] = None
        self._audio_sink: Optional[_MicMeterAndGateSink] = None
        self._translator: Optional[SpeakTranslator] = None
        self._translator_backend: str = "none"
        self._secondary_translator: Optional[SpeakTranslator] = None

        self._current_utterance_id: Optional[str] = None
        self._last_partial_source = ""
        self._last_translated_source = ""
        self._last_partial_translation = ""
        self._last_partial_secondary = ""
        self._last_partial_translate_time = 0.0
        self._final_lock = asyncio.Lock()
        self._asr_revision = 0
        self._translate_seq = 0
        self._applied_seq = 0

        self._context_pairs: deque[Tuple[str, str]] = deque(maxlen=8)
        self._asr_context_lines: deque[Tuple[float, str]] = deque(maxlen=12)
        self._recent_utterances: deque[Dict[str, Any]] = deque(maxlen=50)
        self._smart_selector = SmartLanguageSelector(window_size=5, min_samples=2)
        self._mute_listener_registered = False

    # ── External context hooks (from Listen) ──────────────────────────

    def record_foreign_speech(self, source_text: str, detected_language: Optional[str] = None) -> None:
        """Feed Listen's recognized speech into Speak's smart language & ASR context."""
        text = str(source_text or "").strip()
        if text:
            self._asr_context_lines.append((time.monotonic(), f"对方：{text[:380]}"))
        lang = detected_language or detect_simple_language(text)
        if lang and lang != "auto":
            self._smart_selector.record(lang)

    def _get_asr_context_snapshot(self) -> List[str]:
        cutoff = time.monotonic() - 120.0
        kept = [line for ts, line in self._asr_context_lines if ts >= cutoff]
        return kept[-5:]

    # ── Status & snapshots ────────────────────────────────────────────

    def get_status_payload(self) -> Dict[str, Any]:
        return {
            "type": "speak_status",
            "side": "speak",
            "enabled": bool(self.config.enabled),
            "running": bool(self._running),
            "paused": bool(self._paused),
            "state": self._state,
            "asr_provider": self.config.asr_provider,
            "effective_translation_backend": self.config.effective_translation_backend(),
            "target_language": self.config.target_language,
            "secondary_target_language": self.config.secondary_target_language,
            "mode": self.config.mode,
            "muted_by_vrchat": bool(self._muted_by_vrchat),
            "mic_level": round(float(self._mic_level), 3),
            "last_speech_ts": self._last_speech_ts,
            "error_code": self._error_code,
            "error": self._error_message,
            "relay_session_id": getattr(self._asr_client, "relay_session_id", None),
        }

    def get_full_state(self) -> Dict[str, Any]:
        return {
            "config": self.config.to_dict(),
            "status": self.get_status_payload(),
            "env": get_speak_env_status(),
            "recent": list(self._recent_utterances),
        }

    # ── Broadcasting helpers ──────────────────────────────────────────

    def _broadcast_async(self, payload: Dict[str, Any]) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast_callback(payload), loop)
        except Exception:
            pass

    async def _broadcast(self, payload: Dict[str, Any]) -> None:
        try:
            coro = self._broadcast_callback(payload)
            if asyncio.iscoroutine(coro):
                await coro
        except Exception:
            logger.debug("[Speak] Broadcast failed", exc_info=True)

    # ── Lifecycle & config ────────────────────────────────────────────

    async def apply_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        async with self._lifecycle_lock:
            was_enabled = self.config.enabled
            needs_restart = self.config.apply_patch(patch)

            if self._audio_sink is not None:
                self._audio_sink.update_vad(
                    enabled=self.config.vad_enabled and self.config.asr_provider == "qwen",
                    threshold=self.config.vad_threshold,
                    tail_protection_ms=self.config.tail_protection_ms,
                )

            if isinstance(self._asr_client, QwenAudio3WsClient):
                self._asr_client.set_hotwords(parse_hotwords_entries(self.config.hotwords))
            elif self._asr_client is not None and hasattr(self._asr_client, "set_corpus_text"):
                self._asr_client.set_corpus_text(self.config.hotwords or None)

            if self.config.enabled and not was_enabled:
                await self._start_locked()
            elif not self.config.enabled and was_enabled:
                await self._stop_locked()
            elif self.config.enabled and needs_restart and self._running:
                await self._stop_locked()
                await self._start_locked()
            elif self.config.enabled and self._running:
                await self._ensure_translators_locked()

            await self._broadcast({"type": "speak_config", "config": self.config.to_dict()})
            await self._broadcast(self.get_status_payload())
            return self.get_full_state()

    async def toggle(self, enabled: bool) -> Dict[str, Any]:
        return await self.apply_config({"enabled": bool(enabled)})

    async def set_target_language(self, lang: str) -> Dict[str, Any]:
        return await self.apply_config({"target_language": lang})

    async def set_paused(self, paused: bool) -> Dict[str, Any]:
        """Temporarily pause/resume Speak audio input without changing config.enabled."""
        async with self._lifecycle_lock:
            self._paused = bool(paused)
            effective_mute = self._paused or (self.config.follow_vrchat_mute and self._muted_by_vrchat)
            if self._audio_sink is not None:
                self._audio_sink.set_muted(effective_mute)
            if self._running:
                if self._paused:
                    self._state = "paused"
                elif self.config.follow_vrchat_mute and self._muted_by_vrchat:
                    self._state = "muted"
                else:
                    self._state = "listening"
            await self._broadcast(self.get_status_payload())
            return self.get_full_state()

    def set_others_sending_osc_checker(self, checker: Optional[Callable[[], bool]]) -> None:
        self._is_others_sending_osc = checker

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            self.config.enabled = False
            await self._stop_locked()

    async def _ensure_translators_locked(self) -> None:
        wanted = self.config.effective_translation_backend()
        if wanted == self._translator_backend and (wanted == "none" or self._translator is not None):
            return
        await self._close_translators_locked()
        if wanted == "none":
            self._translator_backend = "none"
            return
        if self._translator_factory is not None:
            self._translator = self._translator_factory(wanted)
            self._secondary_translator = self._translator_factory(wanted)
        elif wanted == "local":
            self._translator = LocalSpeakTranslator()
            self._secondary_translator = LocalSpeakTranslator()
        else:
            self._translator = DeepSeekStreamingTranslator()
            self._secondary_translator = DeepSeekStreamingTranslator()
        self._translator_backend = wanted

    async def _close_translators_locked(self) -> None:
        for attr in ("_translator", "_secondary_translator"):
            tr = getattr(self, attr, None)
            setattr(self, attr, None)
            if tr is not None:
                try:
                    await tr.close()
                except Exception:
                    pass
        self._translator_backend = "none"

    async def _start_locked(self) -> None:
        if self._running:
            return
        if self.loop is None:
            self.loop = asyncio.get_running_loop()

        self._session_generation += 1
        self._error_code = ""
        self._error_message = ""
        self._current_utterance_id = None
        self._last_partial_source = ""
        self._last_partial_translation = ""
        self._last_partial_secondary = ""
        self._state = "connecting"

        try:
            await self._ensure_translators_locked()

            if self.config.asr_provider == "local":
                from realtime_subtitle.local_inference.recognizer import LocalQwenRecognizer

                # LocalQwenRecognizer acquires weights from shared_asr registry,
                # sharing VRAM with Listen while keeping isolated KV/VAD state.
                asr = LocalQwenRecognizer(
                    self._on_local_asr_result,
                    self._on_local_asr_error,
                    source_language=self.config.source_language or "auto",
                    corpus_text=self.config.hotwords or None,
                    enable_boundary_scout=False,
                )
                await asyncio.to_thread(asr.start)
                self._asr_client = asr
                self._state = "listening"
            elif self.config.asr_provider == "remote":
                import realtime_subtitle.core.config as core_config
                from realtime_subtitle.local_inference.remote_client import RemoteSubtitleStreamClient

                asr = RemoteSubtitleStreamClient(
                    core_config.LOCAL_INFERENCE_SERVER_URL,
                    init_config={
                        "segmentation_mode": "sentence",
                        "source_language": self.config.source_language or "auto",
                        "corpus_text": self.config.hotwords or "",
                        "translation": "none",
                        "translation_enabled": False,
                        "machine_translation": False,
                    },
                    on_frame=self._on_remote_frame,
                    on_final=lambda row: self._on_remote_row(row, True),
                    on_error=self._on_local_asr_error,
                    timeout=core_config.LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS,
                )
                await asyncio.to_thread(asr.start)
                self._asr_client = asr
                self._state = "listening"
            else:
                asr = QwenAudio3WsClient(
                    on_result=self._on_qwen_asr_result,
                    on_error=self._on_qwen_asr_error,
                    on_state_change=self._on_asr_state_change,
                    endpoint_resolver=self._endpoint_resolver,
                    source_language=self.config.source_language or "auto",
                    max_sentence_silence_ms=int(round(self.config.vad_silence_duration * 1000)),
                    hot_words=parse_hotwords_entries(self.config.hotwords),
                    context_provider=self._get_asr_context_snapshot,
                    use_international=self.config.use_international_endpoint,
                )
                asr.start(self.loop)
                self._asr_client = asr

            sink = _MicMeterAndGateSink(
                self._asr_client.send,
                on_level=self._on_mic_level,
                vad_gate_enabled=self.config.vad_enabled and self.config.asr_provider == "qwen",
                vad_threshold=self.config.vad_threshold,
                tail_protection_ms=self.config.tail_protection_ms,
            )
            self._audio_sink = sink

            streamer = AudioStreamer(
                sink,
                initial_source="microphone",
                sample_rate=16000,
                chunk_size=1024,
                microphone_device_id=self.config.microphone_device_id,
            )
            streamer.start()
            self._audio_streamer = streamer

            if not self._mute_listener_registered:
                self._osc_manager.add_mute_listener(self._on_vrchat_mute_changed)
                self._mute_listener_registered = True

            # Apply current VRChat mute or global pause state immediately.
            current_mute = self._osc_manager.get_last_mute_value()
            if self.config.follow_vrchat_mute and current_mute is True:
                self._apply_vrchat_mute(True)
            if self._paused:
                if self._audio_sink is not None:
                    self._audio_sink.set_muted(True)
                self._state = "paused"

            self._running = True
            logger.info(
                "[Speak] Session started (asr=%s, translation=%s)",
                self.config.asr_provider,
                self.config.effective_translation_backend(),
            )
        except Exception as exc:
            logger.warning("[Speak] Failed to start session: %s", exc)
            await self._stop_locked()
            self.config.enabled = False
            self._state = "error"
            self._error_code = "start_failed"
            self._error_message = str(exc)
            await self._broadcast({
                "type": "speak_error",
                "side": "speak",
                "code": self._error_code,
                "message": self._error_message,
            })

    async def _stop_locked(self) -> None:
        self._session_generation += 1
        self._running = False
        self._mic_level = 0.0
        self._muted_by_vrchat = False

        if self._mute_listener_registered:
            self._osc_manager.remove_mute_listener(self._on_vrchat_mute_changed)
            self._mute_listener_registered = False

        streamer, self._audio_streamer = self._audio_streamer, None
        if streamer is not None:
            try:
                await asyncio.to_thread(streamer.stop)
            except Exception:
                pass
        self._audio_sink = None

        asr, self._asr_client = self._asr_client, None
        if asr is not None:
            try:
                await asyncio.to_thread(asr.stop)
            except Exception:
                pass

        await self._close_translators_locked()
        self._state = "idle"

    # ── VRChat MuteSelf handling ──────────────────────────────────────

    def _on_vrchat_mute_changed(self, muted: bool) -> None:
        if not self._running or not self.config.follow_vrchat_mute:
            return
        self._apply_vrchat_mute(bool(muted))

    def _apply_vrchat_mute(self, muted: bool) -> None:
        self._muted_by_vrchat = bool(muted)
        effective_mute = self._paused or self._muted_by_vrchat
        if self._audio_sink is not None:
            self._audio_sink.set_muted(effective_mute)
        asr = self._asr_client
        if asr is not None:
            try:
                if effective_mute and hasattr(asr, "pause"):
                    asr.pause()
                elif not effective_mute and hasattr(asr, "resume"):
                    asr.resume()
            except Exception:
                logger.debug("[Speak] Mute transition error", exc_info=True)
        if self._paused:
            self._state = "paused"
        else:
            self._state = "muted" if self._muted_by_vrchat else "listening"
        self._broadcast_async(self.get_status_payload())

    # ── Audio level & ASR callbacks ───────────────────────────────────

    def _on_mic_level(self, level: float) -> None:
        self._mic_level = level
        if self._running and not self._muted_by_vrchat and not self._paused:
            self._broadcast_async({
                "type": "speak_level",
                "level": round(level, 3),
            })

    def _on_asr_state_change(self, state: str) -> None:
        if not self._running:
            return
        if self._paused:
            self._state = "paused"
        elif self._muted_by_vrchat:
            self._state = "muted"
        else:
            self._state = state
            if state == "listening":
                self._error_code = ""
                self._error_message = ""
        self._broadcast_async(self.get_status_payload())

    def _on_qwen_asr_result(self, text: str, is_final: bool, raw: Dict[str, Any]) -> None:
        self._handle_asr_result(text, is_final, raw)

    def _on_qwen_asr_error(self, code: str, message: str) -> None:
        self._error_code = code
        self._error_message = message
        self._state = "error"
        self._broadcast_async({
            "type": "speak_error",
            "side": "speak",
            "code": code,
            "message": message,
        })
        self._broadcast_async(self.get_status_payload())
        if code in ("missing_api_key", "auth_or_balance") and self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.stop(), self.loop)

    def _on_local_asr_result(self, text: str, is_final: bool, raw: Optional[dict]) -> None:
        self._handle_asr_result(text, is_final, raw or {})

    def _on_remote_frame(self, frame: dict) -> None:
        # Final rows arrive separately, including on a graceful stop.
        for row in frame.get("local_segments") or ():
            if isinstance(row, dict) and not row.get("is_final"):
                self._on_remote_row(row, False)

    def _on_remote_row(self, row: dict, final: bool) -> None:
        self._on_local_asr_result(
            row.get("source") or "", final, {"language": row.get("source_language")}
        )

    def _on_local_asr_error(self, error: Exception | str) -> None:
        self._on_qwen_asr_error("local_asr_error", str(error))

    def _handle_asr_result(self, text: str, is_final: bool, raw: Dict[str, Any]) -> None:
        cleaned = str(text or "").strip()
        if not cleaned or not self._running:
            return
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        gen = self._session_generation
        asyncio.run_coroutine_threadsafe(
            self._process_asr_result(cleaned, is_final, raw, gen),
            loop,
        )

    # ── Translation + OSC + WebSocket publishing ──────────────────────

    async def _process_asr_result(self, text: str, final: bool, raw: dict, generation: int) -> None:
        from realtime_subtitle.text.sentence_segmentation import split_text_at_sentence_boundaries

        if generation != self._session_generation or not self._running:
            return
        self._asr_revision += 1
        revision = self._asr_revision
        if not final:
            # Only the newest draft waiting behind a final is still useful.
            if self._final_lock.locked():
                async with self._final_lock:
                    if revision != self._asr_revision:
                        return
            await self._process_utterance(text, False, raw, generation)
            return
        # A VAD or cloud final can contain several sentences. Translate them
        # in order so a faster later sentence cannot overtake an earlier one.
        async with self._final_lock:
            for sentence in split_text_at_sentence_boundaries(text):
                if sentence.strip():
                    await self._process_utterance(sentence.strip(), True, raw, generation)

    async def _process_utterance(
        self,
        source_text: str,
        is_final: bool,
        raw: Dict[str, Any],
        generation: int,
    ) -> None:
        if generation != self._session_generation or not self._running:
            return

        if self._current_utterance_id is None:
            self._current_utterance_id = f"spk-{uuid.uuid4().hex[:10]}"
        utterance_id = self._current_utterance_id

        self._last_speech_ts = time.time()
        self._state = "listening" if is_final else "speaking"

        detected_lang = (
            str(raw.get("language") or "").strip()
            or (self.config.source_language if self.config.source_language != "auto" else "")
            or detect_simple_language(source_text)
        )

        # Debounce rapid partial translations to avoid flooding the LLM / GPU.
        now = time.monotonic()
        if not is_final:
            if source_text == self._last_partial_source:
                return
            if now - self._last_partial_translate_time < 0.35 and len(source_text) - len(self._last_partial_source) < 4:
                # Signal typing in VRChat without prematurely pushing untranslated source.
                if self.config.mode != "asr_only" and self.config.send_partial_to_chatbox:
                    try:
                        self._osc_manager.set_typing_sync(True)
                    except Exception:
                        pass
                await self._emit_update(
                    utterance_id=utterance_id,
                    source=source_text,
                    source_language=detected_lang,
                    translation=self._last_partial_translation,
                    translated_source=self._last_translated_source,
                    target_language=self.config.target_language,
                    secondary_translation=self._last_partial_secondary,
                    secondary_target_language=self.config.secondary_target_language,
                    is_final=False,
                    expect_translation=self.config.mode != "asr_only",
                    send_osc=False,
                )
                return
            self._last_partial_translate_time = now

        self._translate_seq += 1
        seq = self._translate_seq

        primary_target: Optional[str] = None
        secondary_target: Optional[str] = None
        translation_text = ""
        secondary_text = ""
        expect_translation = False

        if self.config.mode != "asr_only" and self._translator is not None:
            primary_target, secondary_target = resolve_effective_targets(
                source_language=detected_lang,
                target_language=self.config.target_language,
                secondary_target_language=self.config.secondary_target_language,
                fallback_language=self.config.fallback_language,
                smart_primary=self.config.smart_target_primary,
                smart_secondary=self.config.smart_target_secondary,
                smart_selector=self._smart_selector,
            )
            expect_translation = bool(primary_target)

            # While translating a partial utterance with no translation yet, show typing indicator.
            if expect_translation and not is_final and not self._last_partial_translation:
                try:
                    self._osc_manager.set_typing_sync(True)
                except Exception:
                    pass

            tasks = []
            if primary_target:
                tasks.append(
                    self._translator.translate(
                        source_text,
                        source_language=detected_lang,
                        target_language=primary_target,
                        is_partial=not is_final,
                        previous_source=self._last_partial_source or None,
                        previous_translation=self._last_partial_translation or None,
                        context_pairs=list(self._context_pairs),
                        formality=self.config.formality,
                    )
                )
            if secondary_target and self._secondary_translator is not None:
                tasks.append(
                    self._secondary_translator.translate(
                        source_text,
                        source_language=detected_lang,
                        target_language=secondary_target,
                        is_partial=not is_final,
                        previous_source=self._last_partial_source or None,
                        previous_translation=self._last_partial_secondary or None,
                        context_pairs=list(self._context_pairs),
                        formality=self.config.formality,
                    )
                )

            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)
                if generation != self._session_generation:
                    return
                if seq < self._applied_seq and not is_final:
                    return

                res0 = results[0]
                if isinstance(res0, Exception):
                    self._emit_translation_error(str(res0))
                elif res0.error:
                    self._emit_translation_error(res0.error)
                else:
                    translation_text = res0.text

                if len(results) > 1:
                    res1 = results[1]
                    if isinstance(res1, Exception):
                        self._emit_translation_error(str(res1))
                    elif res1.error:
                        self._emit_translation_error(res1.error)
                    else:
                        secondary_text = res1.text

        if generation != self._session_generation:
            return
        if seq < self._applied_seq and not is_final:
            return
        self._applied_seq = seq

        translated_source = source_text if translation_text else self._last_translated_source

        if is_final:
            self._asr_context_lines.append((time.monotonic(), f"自己：{source_text[:380]}"))
            if translation_text:
                self._context_pairs.append((source_text, translation_text))
            self._current_utterance_id = None
            self._last_partial_source = ""
            self._last_translated_source = ""
            self._last_partial_translation = ""
            self._last_partial_secondary = ""
            if self._translator is not None:
                self._translator.reset_sentence()
            if self._secondary_translator is not None:
                self._secondary_translator.reset_sentence()
        else:
            self._last_partial_source = source_text
            if translation_text:
                self._last_translated_source = source_text
                self._last_partial_translation = translation_text
            if secondary_text:
                self._last_partial_secondary = secondary_text

        await self._emit_update(
            utterance_id=utterance_id,
            source=source_text,
            source_language=detected_lang,
            translation=translation_text,
            translated_source=translated_source,
            target_language=primary_target or "",
            secondary_translation=secondary_text,
            secondary_target_language=secondary_target or "",
            is_final=is_final,
            expect_translation=expect_translation,
            send_osc=is_final or self.config.send_partial_to_chatbox,
        )

    def _emit_translation_error(self, message: str) -> None:
        self._error_code = "translation_error"
        self._error_message = message
        self._broadcast_async({
            "type": "speak_error",
            "side": "speak",
            "code": "translation_error",
            "message": message,
        })

    def _build_chatbox_lines(
        self,
        *,
        source: str,
        translated_source: str,
        translation: str,
        secondary_translation: str,
        is_final: bool,
        expect_translation: bool,
    ) -> List[str]:
        """Build chatbox lines (one line per language, no parentheses).

        - In translate mode when translation is expected:
          * Never send bare source text before translation arrives (returns [] so
            caller only sends VRChat's native typing indicator).
          * Pair translation strictly with ``translated_source`` (the exact source
            revision that produced it).
          * Only fall back to ``source`` on ``is_final`` if translation failed.
        - In asr_only or same-language "do not translate": send ``[source]``.
        """
        if not expect_translation:
            return [source] if source else []

        lines: List[str] = []
        if translation:
            lines.append(translation)
        if secondary_translation:
            lines.append(secondary_translation)

        if not lines:
            # Translation missing: on final fall back to source; on partial wait (typing indicator only).
            return [source] if (is_final and source) else []

        if self.config.show_original_in_chatbox:
            matched_source = (translated_source or source).strip()
            if matched_source:
                lines.append(matched_source)
        return lines

    def _format_chatbox_text(
        self,
        source: str,
        translation: str,
        secondary_translation: str,
        *,
        is_final: bool = True,
        expect_translation: Optional[bool] = None,
        translated_source: str = "",
    ) -> str:
        exp = (self.config.mode != "asr_only") if expect_translation is None else bool(expect_translation)
        lines = self._build_chatbox_lines(
            source=source,
            translated_source=translated_source or source,
            translation=translation,
            secondary_translation=secondary_translation,
            is_final=is_final,
            expect_translation=exp,
        )
        return "\n".join(lines)

    async def _emit_update(
        self,
        *,
        utterance_id: str,
        source: str,
        source_language: str,
        translation: str,
        translated_source: str = "",
        target_language: str,
        secondary_translation: str,
        secondary_target_language: str,
        is_final: bool,
        expect_translation: bool = False,
        send_osc: bool,
    ) -> None:
        sent_to_osc = False
        if send_osc:
            lines = self._build_chatbox_lines(
                source=source,
                translated_source=translated_source,
                translation=translation,
                secondary_translation=secondary_translation,
                is_final=is_final,
                expect_translation=expect_translation,
            )
            if lines:
                combined_with_others = bool(
                    callable(self._is_others_sending_osc) and self._is_others_sending_osc()
                )
                try:
                    if hasattr(self._osc_manager, "add_speak_lines_and_send"):
                        res = self._osc_manager.add_speak_lines_and_send(
                            lines,
                            ongoing=not is_final,
                            combined_with_others=combined_with_others,
                            record_history=is_final,
                        )
                        sent_to_osc = bool(res)
                    else:
                        chatbox_text = "\n".join(lines)
                        if is_final:
                            self._osc_manager.add_message_and_send(chatbox_text, ongoing=False, own=True)
                        else:
                            self._osc_manager.send_preview_message_with_history(chatbox_text, ongoing=True, own=True)
                        sent_to_osc = True
                except Exception as exc:
                    logger.warning("[Speak] Failed to send OSC chatbox message: %s", exc)
            elif not is_final:
                try:
                    self._osc_manager.set_typing_sync(True)
                except Exception:
                    pass

        payload = {
            "type": "speak_update",
            "side": "speak",
            "is_self": True,
            "utterance_id": utterance_id,
            "source": source,
            "translated_source": translated_source or source,
            "source_language": source_language,
            "translation": translation,
            "target_language": target_language,
            "secondary_translation": secondary_translation,
            "secondary_target_language": secondary_target_language,
            "is_final": bool(is_final),
            "sent_to_osc": sent_to_osc,
            "timestamp": time.time(),
        }
        if is_final:
            self._recent_utterances.append(payload)
        await self._broadcast(payload)
        await self._broadcast(self.get_status_payload())
