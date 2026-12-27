"""Independent microphone ("Speak") recognition, translation, and OSC session.

Owns its microphone, recognizer, translation context and VRChat mute state.
Listen can share model weights and credentials, never the audio or connection.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from realtime_subtitle.audio.audio_capture import AudioStreamer
from realtime_subtitle.outputs.osc_manager import osc_manager
from .config import SpeakConfig, get_speak_env_status, parse_hotwords_entries
from .hot_words import load_hotword_entries
from .qwen_asr_client import QwenAudio3WsClient, QwenEndpointInfo
from .translator import (
    DeepSeekStreamingTranslator,
    LocalSpeakTranslator,
    RemoteSpeakTranslator,
    SpeakTranslationResult,
    draft_source_tokens,
    streaming_segment,
    SmartLanguageSelector,
    SpeakTranslator,
    detect_simple_language,
    resolve_effective_targets,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Draft:
    source: str
    targets: tuple
    translations: tuple[str, str]


def _join_fragment(previous: str, current: str) -> str:
    if not previous or not current:
        return previous or current
    separator = "" if previous[-1] in "。！？，、；：…）］】》」』" else " "
    return previous + separator + current


class _MicMeterAndGateSink:
    """AudioStreamer sink that computes live mic RMS level and optional FireRedVAD gating."""

    _VAD_HOP_SAMPLES = 512

    def __init__(
        self,
        downstream_send: Callable[[bytes], None],
        *,
        on_level: Callable[[float], None],
        on_gate_closed: Optional[Callable[[], None]] = None,
        on_mute_tail_done: Optional[Callable[[], None]] = None,
        vad_gate_enabled: bool = False,
        vad_threshold: float = 0.50,
        tail_protection_ms: int = 200,
        pre_roll_ms: int = 400,
        final_silence_s: float = 0.5,
        sample_rate: int = 16000,
        vad_detector: Optional[Any] = None,
    ) -> None:
        self._downstream_send = downstream_send
        self._on_level = on_level
        self._on_gate_closed = on_gate_closed
        self._on_mute_tail_done = on_mute_tail_done
        self._vad_gate_enabled = bool(vad_gate_enabled)
        self._vad_threshold = float(vad_threshold)
        self._tail_s = max(0.0, float(tail_protection_ms) / 1000.0)
        self._final_silence_s = final_silence_s
        self._sample_rate = sample_rate
        self._pre_roll_bytes = int(sample_rate * 2 * (pre_roll_ms / 1000.0))
        self._pre_roll: deque[bytes] = deque()
        self._pre_roll_size = 0
        self._in_speech = False
        self._quiet_samples = 0
        self._last_level_emit = 0.0
        self._muted = False
        self._vrchat_muted = False
        self._vrchat_mute_stop_after_tail = False
        self._vrchat_mute_tail_samples = 0
        self._vrchat_mute_tail_total_samples = 0
        self._speech_epoch = 0
        self._last_loud_at = 0.0
        self._vad_lock = threading.Lock()
        self._vad_backend: Optional[Any] = vad_detector
        self._vad_unavailable = False
        self._vad_hop_bytes = self._VAD_HOP_SAMPLES * 2
        self._vad_pending = bytearray()
        self._last_vad_speech = False

    def _ensure_vad_locked(self) -> Optional[Any]:
        if self._vad_backend is not None:
            return self._vad_backend
        if self._vad_unavailable:
            return None
        try:
            if int(self._sample_rate) != 16000:
                raise RuntimeError(f"FireRed VAD expects 16 kHz audio, got {self._sample_rate}")
            from realtime_subtitle.local_inference.model_manager import (
                firered_vad_cmvn_path,
                firered_vad_onnx_path,
            )
            from realtime_subtitle.local_inference.vad_processor import FireRedStreamVAD

            self._vad_backend = FireRedStreamVAD(
                str(firered_vad_onnx_path()),
                str(firered_vad_cmvn_path()),
            )
            return self._vad_backend
        except Exception as exc:
            logger.warning(
                "[Speak] FireRed VAD unavailable for mic gate, falling back to RMS threshold: %s",
                exc,
            )
            self._vad_unavailable = True
            return None

    def preload_vad(self) -> bool:
        """Eagerly load FireRedVAD off the audio capture thread when gating is enabled."""
        with self._vad_lock:
            if not self._vad_gate_enabled:
                return False
            return self._ensure_vad_locked() is not None

    def _reset_vad_stream_locked(self) -> None:
        self._vad_pending.clear()
        self._last_vad_speech = False
        if self._vad_backend is not None and hasattr(self._vad_backend, "reset_states"):
            self._vad_backend.reset_states()

    def _detect_speech_locked(self, data: bytes, rms: float) -> bool:
        vad = self._ensure_vad_locked()
        if vad is None:
            # Fallback when FireRedVAD cannot be loaded (e.g. non-16kHz or missing runtime/model).
            rms_thresh = 0.004 + (self._vad_threshold ** 2) * 0.045
            return rms >= rms_thresh

        self._vad_pending.extend(data)
        processed_any = False
        saw_speech = False
        while len(self._vad_pending) >= self._vad_hop_bytes:
            frame = bytes(self._vad_pending[: self._vad_hop_bytes])
            del self._vad_pending[: self._vad_hop_bytes]
            float_frame = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
            prob = float(vad.probability(float_frame, self._sample_rate))
            processed_any = True
            if prob >= self._vad_threshold:
                saw_speech = True
        if processed_any:
            self._last_vad_speech = saw_speech
        return self._last_vad_speech

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    @property
    def speech_epoch(self) -> int:
        return self._speech_epoch

    @property
    def last_loud_at(self) -> float:
        return self._last_loud_at

    @property
    def vad_gate_enabled(self) -> bool:
        return self._vad_gate_enabled

    def mark_utterance_finalized(self) -> None:
        """Stop forwarding remaining tail silence once ASR has already finalized the utterance."""
        with self._vad_lock:
            if self._in_speech and self._quiet_samples > 0:
                self._in_speech = False
                self._quiet_samples = 0

    def set_muted(self, muted: bool) -> None:
        with self._vad_lock:
            self._muted = bool(muted)
            if self._muted:
                self._in_speech = False
                self._quiet_samples = 0
                self._pre_roll.clear()
                self._pre_roll_size = 0
                self._vrchat_mute_stop_after_tail = False
                self._vrchat_mute_tail_samples = 0
                self._vrchat_mute_tail_total_samples = 0
                self._reset_vad_stream_locked()
        if muted:
            self._on_level(0.0)

    def set_vrchat_muted(
        self,
        muted: bool,
        *,
        skip_tail: bool = False,
        stop_after_tail: bool = False,
    ) -> None:
        """Keep real audio for ``tail_protection_ms`` after VRChat mute.

        When ``stop_after_tail`` is False (Gemini), switches to continuous digital
        silence frames afterwards. When True (Qwen/Local/Remote), hard-mutes at
        the end of the tail and triggers ``on_mute_tail_done``.
        """
        with self._vad_lock:
            new_muted = bool(muted)
            if new_muted == self._vrchat_muted:
                return
            self._vrchat_muted = new_muted
            if new_muted:
                self._vrchat_mute_stop_after_tail = bool(stop_after_tail)
                tail_total = 0 if skip_tail else int(self._sample_rate * self._tail_s)
                self._vrchat_mute_tail_samples = 0
                self._vrchat_mute_tail_total_samples = tail_total
                if tail_total == 0:
                    self._in_speech = False
                    self._quiet_samples = 0
                    self._pre_roll.clear()
                    self._pre_roll_size = 0
                    self._reset_vad_stream_locked()
                    if self._vrchat_mute_stop_after_tail:
                        self._muted = True
            else:
                self._vrchat_mute_stop_after_tail = False
                self._vrchat_mute_tail_samples = 0
                self._vrchat_mute_tail_total_samples = 0
                self._in_speech = False
                self._quiet_samples = 0
                self._pre_roll.clear()
                self._pre_roll_size = 0
                self._reset_vad_stream_locked()
        if new_muted:
            self._on_level(0.0)

    def update_vad(self, *, enabled: bool, threshold: float, tail_protection_ms: int) -> None:
        with self._vad_lock:
            new_enabled = bool(enabled)
            if new_enabled != self._vad_gate_enabled:
                self._in_speech = False
                self._quiet_samples = 0
                self._pre_roll.clear()
                self._pre_roll_size = 0
                self._reset_vad_stream_locked()
            self._vad_gate_enabled = new_enabled
            self._vad_threshold = float(threshold)
            self._tail_s = max(0.0, float(tail_protection_ms) / 1000.0)
            if self._vrchat_muted and self._vrchat_mute_tail_total_samples > 0:
                self._vrchat_mute_tail_total_samples = int(self._sample_rate * self._tail_s)

    def send(self, data: bytes) -> None:
        if not data or self._muted:
            return
        samples = np.frombuffer(data, dtype=np.int16)
        if samples.size == 0:
            return
        now = time.monotonic()
        if not self._vrchat_muted:
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)) / 32768.0)
            level = min(1.0, rms * 6.0)
            if now - self._last_level_emit >= 0.08:
                self._last_level_emit = now
                self._on_level(level)
        else:
            rms = 0.0

        to_send: list[bytes] = []
        gate_closed = False
        mute_tail_done = False
        with self._vad_lock:
            if self._muted:
                return
            if self._vrchat_muted:
                remaining_tail = self._vrchat_mute_tail_total_samples - self._vrchat_mute_tail_samples
                if remaining_tail > 0:
                    self._vrchat_mute_tail_samples += samples.size
                    if remaining_tail >= samples.size:
                        to_send.append(data)
                    else:
                        keep_bytes = remaining_tail * 2
                        if self._vrchat_mute_stop_after_tail:
                            to_send.append(data[:keep_bytes])
                        else:
                            to_send.append(data[:keep_bytes] + b"\x00" * (len(data) - keep_bytes))
                    if self._vrchat_mute_tail_samples >= self._vrchat_mute_tail_total_samples:
                        self._in_speech = False
                        self._quiet_samples = 0
                        self._pre_roll.clear()
                        self._pre_roll_size = 0
                        self._reset_vad_stream_locked()
                        if self._vrchat_mute_stop_after_tail:
                            self._muted = True
                            mute_tail_done = True
                elif self._vrchat_mute_stop_after_tail:
                    self._muted = True
                    mute_tail_done = True
                else:
                    to_send.append(b"\x00" * len(data))
            elif not self._vad_gate_enabled:
                to_send.append(data)
            else:
                if self._detect_speech_locked(data, rms):
                    self._quiet_samples = 0
                    self._last_loud_at = now
                    if not self._in_speech:
                        self._in_speech = True
                        self._speech_epoch += 1
                        while self._pre_roll:
                            to_send.append(self._pre_roll.popleft())
                        self._pre_roll_size = 0
                    to_send.append(data)
                elif self._in_speech:
                    # DashScope measures silence in received audio, not wall time.
                    # Keep raw mic audio during tail protection so quiet trailing
                    # consonants are not clipped, then feed clean digital silence so
                    # ambient room/fan noise cannot stall DashScope's endpoint VAD.
                    real_tail_samples = int(self._sample_rate * max(0.35, self._tail_s))
                    total_tail_samples = int(
                        self._sample_rate * max(self._final_silence_s + 0.8, self._tail_s)
                    )
                    if self._quiet_samples < total_tail_samples:
                        use_silence = self._quiet_samples >= real_tail_samples
                        self._quiet_samples += samples.size
                        to_send.append(b"\x00" * len(data) if use_silence else data)
                    else:
                        self._in_speech = False
                        self._quiet_samples = 0
                        gate_closed = True
                        self._pre_roll.append(data)
                        self._pre_roll_size += len(data)
                        while self._pre_roll and self._pre_roll_size > self._pre_roll_bytes:
                            self._pre_roll_size -= len(self._pre_roll.popleft())
                else:
                    self._pre_roll.append(data)
                    self._pre_roll_size += len(data)
                    while self._pre_roll and self._pre_roll_size > self._pre_roll_bytes:
                        self._pre_roll_size -= len(self._pre_roll.popleft())

        for chunk in to_send:
            self._downstream_send(chunk)
        if gate_closed and callable(self._on_gate_closed):
            try:
                self._on_gate_closed()
            except Exception:
                pass
        if mute_tail_done and callable(self._on_mute_tail_done):
            try:
                self._on_mute_tail_done()
            except Exception:
                pass


class SpeakSession:
    """Manages the full Speak pipeline independently of the Listen session."""

    def __init__(
        self,
        broadcast_callback: Callable[[Dict[str, Any]], Any],
        *,
        osc_mgr=None,
        gemini_key_resolver: Optional[Callable[[], str]] = None,
        endpoint_resolver: Optional[Callable[[str], QwenEndpointInfo]] = None,
        translator_factory: Optional[Callable[[str], SpeakTranslator]] = None,
        is_others_sending_osc: Optional[Callable[[], bool]] = None,
        transcript_recorder=None,
        can_send_osc: Optional[Callable[[], bool]] = None,
        feature_usage=None,
    ) -> None:
        self._broadcast_callback = broadcast_callback
        self._osc_manager = osc_mgr if osc_mgr is not None else osc_manager
        self._endpoint_resolver = endpoint_resolver
        self._gemini_key_resolver = gemini_key_resolver
        self._gemini_transport = None
        self._qwen_transport = None
        self._local_llm_transport = None
        self._local_relay_link = None
        self._draining_clients = []
        self._local_llm_translator: Optional[SpeakTranslator] = None
        self._local_secondary_llm_translator: Optional[SpeakTranslator] = None
        self._translator_config_key: Any = None
        self._session_relay_mode: Optional[bool] = None
        self._session_stt_credits = 0.0
        self._session_llm_credits = 0.0
        self._session_billed_credits = 0.0
        self._remote_bundled = False
        self._remote_order = float("-inf")
        self._translator_factory = translator_factory
        self._is_others_sending_osc = is_others_sending_osc
        self._transcript_recorder = transcript_recorder
        self._can_send_osc_checker = can_send_osc
        self._feature_usage = feature_usage
        self._transcript_run_start_monotonic = time.monotonic()

        self.config = SpeakConfig()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._lifecycle_lock = asyncio.Lock()

        self._running = False
        self._paused = False
        self._sleeping = False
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
        self._drafts = deque(maxlen=12)
        self._final_lock = asyncio.Lock()
        self._asr_revision = 0
        self._preview_revision = 0
        self._pending_segment = None
        self._latest_source = ""
        self._latest_source_lang = ""
        self._latest_source_task_id = ""
        self._finalizing_uid: Optional[str] = None
        self._partial_flush_task: Optional[asyncio.Task] = None
        self._partial_flush_gate_delay_s = 1.5
        self._partial_flush_idle_delay_s: Optional[float] = None
        self._partial_flush_grace_s = 1.5
        self._mute_flush_grace_s = 2.5
        self._mute_drain_generation: Optional[int] = None
        self._mute_drain_id = 0
        self._mute_keep_alive = False
        self._mute_tail_pending = False
        self._mute_tail_token = 0
        self._mute_tail_task: Optional[asyncio.Task] = None
        self._suppress_next_mute_drain = False
        self._fallback_finalized: deque[Tuple[float, str, str]] = deque(maxlen=16)
        self._session_billing_by_id: Dict[str, Tuple[float, float]] = {}
        self._billing_run = 0
        self._context_pairs: deque[Tuple[str, str]] = deque(maxlen=8)
        self._secondary_context = deque(maxlen=8)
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

    def clear_recent_utterances(self) -> None:
        """Clear cached recent Speak utterances so WS reconnects do not replay cleared subtitles."""
        self._recent_utterances.clear()

    # ── Status & snapshots ────────────────────────────────────────────

    def get_status_payload(self) -> Dict[str, Any]:
        return {
            "type": "speak_status",
            "side": "speak",
            "enabled": bool(self.config.enabled),
            "running": bool(self._running),
            "paused": bool(self._paused),
            "sleeping": bool(self._sleeping),
            "state": self._state,
            "asr_provider": self.config.asr_provider,
            "effective_translation_backend": self.config.effective_translation_backend(),
            "local_translation_mode": self.config.local_translation_mode,
            "gemini_translation_mode": self.config.gemini_translation_mode,
            "gemini_model": self.config.gemini_model,
            "sleep_idle_seconds": int(self.config.sleep_idle_seconds),
            "target_language": self.config.target_language,
            "secondary_target_language": self.config.secondary_target_language,
            "mode": self.config.mode,
            "muted_by_vrchat": bool(self._muted_by_vrchat),
            "mic_level": round(float(self._mic_level), 3),
            "last_speech_ts": self._last_speech_ts,
            "error_code": self._error_code,
            "error": self._error_message,
            "relay_session_id": getattr(self._asr_client, "relay_session_id", None),
            "session_stt_credits": round(float(self._session_stt_credits), 4),
            "session_llm_credits": round(float(self._session_llm_credits), 4),
            "session_cost_credits": round(float(self._session_billed_credits), 4),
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

    def _should_enable_vad_gate(self) -> bool:
        """Local mic FireRedVAD gate is always on for Qwen ASR and always off for Gemini."""
        return self.config.asr_provider == "qwen"

    def _qwen_hotword_entries(self) -> List[Dict[str, Any]]:
        """Bundled + manual hotwords, enabled only for the Qwen ASR + LLM path."""
        if self.config.asr_provider != "qwen" or not self.config.hotwords_enabled:
            return []
        # Manual entries first so an explicit `term:weight` can override the
        # bundled default weight for the same term.
        return parse_hotwords_entries(self.config.hotwords) + load_hotword_entries()

    async def apply_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        async with self._lifecycle_lock:
            was_enabled = self.config.enabled
            previous = self.config.to_dict()
            needs_restart = self.config.apply_patch(patch) or bool(patch.get("restart_stream"))
            if (self._session_relay_mode and self.config.asr_provider == "qwen"
                    and previous["mode"] != self.config.mode):
                # The socket binds its LLM transport at construction time.
                needs_restart = True
            if any(previous[k] != getattr(self.config, k) for k in (
                "target_language", "secondary_target_language", "mode", "fallback_language",
                "smart_target_primary", "smart_target_secondary", "formality",
            )):
                self._invalidate_mute_drain()
                self._session_generation += 1
                self._reset_utterance()
                self._context_pairs.clear()
                self._secondary_context.clear()
            if previous["follow_vrchat_mute"] != self.config.follow_vrchat_mute and self._running:
                self._apply_vrchat_mute(self.config.follow_vrchat_mute and self._osc_manager.get_last_mute_value() is True)

            if self._audio_sink is not None:
                self._audio_sink.update_vad(
                    enabled=self._should_enable_vad_gate(),
                    threshold=self.config.vad_threshold,
                    tail_protection_ms=self.config.tail_protection_ms,
                )

            if isinstance(self._asr_client, QwenAudio3WsClient):
                self._asr_client.set_hotwords(self._qwen_hotword_entries())
            if (
                previous.get("sleep_idle_seconds") != self.config.sleep_idle_seconds
                and self._asr_client is not None
                and hasattr(self._asr_client, "set_sleep_idle_seconds")
            ):
                self._asr_client.set_sleep_idle_seconds(float(self.config.sleep_idle_seconds))

            if self.config.enabled and not was_enabled:
                await self._start_locked()
            elif not self.config.enabled and was_enabled:
                await self._stop_locked()
            elif self.config.enabled and needs_restart and self._running:
                await self._stop_locked()
                await self._start_locked()
            elif self.config.enabled and self._running:
                if self.config.asr_provider == "remote":
                    next_bundled = self._should_use_remote_bundled()
                    if next_bundled != self._remote_bundled:
                        # Structural switch between bundled remote MT and v2 text_translation.
                        await self._stop_locked()
                        await self._start_locked()
                    else:
                        await self._ensure_translators_locked()
                        self._push_remote_config_locked()
                else:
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
            if self._running:
                self._apply_vrchat_mute(self.config.follow_vrchat_mute and self._muted_by_vrchat)
            await self._broadcast(self.get_status_payload())
            return self.get_full_state()

    def set_others_sending_osc_checker(self, checker: Optional[Callable[[], bool]]) -> None:
        self._is_others_sending_osc = checker

    def set_transcript_recorder(self, recorder) -> None:
        self._transcript_recorder = recorder

    def _check_external_can_send_osc(self) -> bool:
        if callable(self._can_send_osc_checker):
            try:
                if not self._can_send_osc_checker():
                    return False
            except Exception:
                return False
        return True

    def _can_send_osc(self) -> bool:
        if self._osc_manager is None or not self._running or self._paused:
            return False
        if self._muted_by_vrchat and not self._mute_keep_alive:
            return False
        return self._check_external_can_send_osc()

    def _can_send_osc_for_drain(self, drain_id: int) -> bool:
        if self._osc_manager is None or not self._running or self._paused:
            return False
        if self._muted_by_vrchat and drain_id != self._mute_drain_id:
            return False
        return self._check_external_can_send_osc()

    def _record_transcript_final(self, payload: Dict[str, Any]) -> None:
        recorder = self._transcript_recorder
        if recorder is None:
            return
        try:
            raw_source = str(payload.get("source") or "").strip()
            if not raw_source:
                return
            uid = str(payload.get("utterance_id") or "").strip()
            if not uid:
                uid = f"spk-{uuid.uuid4().hex[:10]}"
            elif not uid.startswith("spk-"):
                uid = f"spk-{uid}"
            trans_parts = [
                str(payload.get("translation") or "").strip(),
                str(payload.get("secondary_translation") or "").strip(),
            ]
            translation_text = "\n".join(p for p in trans_parts if p)
            run_wall = getattr(recorder, "_run_started_wall", None)
            if run_wall is not None:
                from datetime import datetime
                end_ms = max(0, int((datetime.now() - run_wall).total_seconds() * 1000))
            else:
                end_ms = max(0, int((time.monotonic() - self._transcript_run_start_monotonic) * 1000))
            start_ms = max(0, end_ms - 1000)
            recorder.record_sentence(
                uid,
                start_ms,
                end_ms,
                f"[Me] {raw_source}",
                source_language=str(payload.get("source_language") or ""),
                translation=translation_text,
            )
        except Exception:
            logger.debug("[Speak] Failed to record transcript entry", exc_info=True)

    async def refresh_byok_translators(self) -> None:
        async with self._lifecycle_lock:
            if not self._running or self._session_relay_mode or self.config.mode == "asr_only":
                return
            if self.config.asr_provider in ("local", "remote") and self.config.local_translation_mode in ("fast", "off"):
                return
            self._invalidate_mute_drain()
            self._session_generation += 1
            self._reset_utterance()
            if self.config.asr_provider == "remote" and self._should_use_remote_bundled() != self._remote_bundled:
                await self._stop_locked()
                await self._start_locked()
            else:
                await self._ensure_translators_locked(refresh_byok=True)
                if self.config.asr_provider == "remote":
                    self._push_remote_config_locked()
            await self._broadcast(self.get_status_payload())

    async def stop(self, *, expected_client=None) -> bool:
        async with self._lifecycle_lock:
            if expected_client is not None and expected_client is not self._asr_client:
                return False
            self.config.enabled = False
            await self._stop_locked()
            await self._broadcast({"type": "speak_config", "config": self.config.to_dict()})
            await self._broadcast(self.get_status_payload())
            return not self._draining_clients

    def _effective_local_translation_flags(self) -> tuple[bool, bool]:
        """Return (use_mt, use_llm) for local/remote Speak following local_translation_mode.

        Mirrors Listen's LocalInferenceSession:
        - off: (False, False)
        - fast: (True, False)
        - hybrid: (True, llm_available)
        - accurate: (False, True) if llm_available else (True, False)
        """
        from realtime_subtitle.core import config as core_config

        c = self.config
        if c.mode == "asr_only" or c.asr_provider not in ("local", "remote"):
            return False, False
        mode = str(getattr(c, "local_translation_mode", "hybrid") or "hybrid").strip().lower()
        if mode == "off":
            return False, False
        llm_ok = bool(core_config.is_llm_refine_available())
        if mode == "accurate":
            return (False, True) if llm_ok else (True, False)
        if mode == "hybrid":
            return True, llm_ok
        return True, False

    def _effective_gemini_translation_flags(self) -> tuple[bool, bool, bool]:
        """Return (use_native, use_llm_refine, use_llm_only) for Gemini Speak."""
        from realtime_subtitle.core import config as core_config

        c = self.config
        if c.mode == "asr_only" or c.asr_provider != "gemini":
            return False, False, False
        mode = str(getattr(c, "gemini_translation_mode", "fast") or "fast").strip().lower()
        llm_ok = bool(core_config.is_llm_refine_available())
        if mode == "accurate" and llm_ok:
            return False, False, True
        if mode == "hybrid" and llm_ok:
            return True, True, False
        return True, False, False

    def _should_use_remote_bundled(self) -> bool:
        c = self.config
        use_mt, _use_llm = self._effective_local_translation_flags()
        return bool(
            use_mt and not (
                c.smart_target_primary or c.smart_target_secondary or c.secondary_target_language
            )
        )

    def _remote_stream_config(self) -> Dict[str, Any]:
        c = self.config
        use_mt, _use_llm = self._effective_local_translation_flags()
        bundled = self._remote_bundled and use_mt
        translation = (
            "two_way"
            if c.fallback_language and c.fallback_language != c.target_language
            else "one_way"
        )
        return {
            "source_language": c.source_language or "auto",
            "translation": translation if bundled else "none",
            "translation_enabled": bundled,
            "machine_translation": bundled,
            "translation_target_lang": c.target_language,
            "target_lang_1": c.target_language,
            "target_lang_2": c.fallback_language or c.target_language,
        }

    def _push_remote_config_locked(self) -> None:
        asr = self._asr_client
        if self.config.asr_provider == "remote" and asr is not None and hasattr(asr, "update_config"):
            try:
                asr.update_config(self._remote_stream_config())
            except Exception:
                logger.debug("[Speak] Failed to push remote config update", exc_info=True)

    def reload_asr(self) -> None:
        """Reload the local ASR model in place when the selected model changes."""
        from realtime_subtitle.core import config as core_config

        if self.config.asr_provider != "local":
            return
        asr = self._asr_client
        if asr is None or not hasattr(asr, "switch_asr_model"):
            return
        asr.switch_asr_model(core_config.get_local_asr_model())

    def reload_machine_translation(self) -> None:
        """Reload the local MT model in place without restarting local ASR."""
        if self.config.asr_provider != "local":
            return
        use_mt, _use_llm = self._effective_local_translation_flags()
        if not use_mt:
            return
        loop = self.loop
        if loop is None or loop.is_closed() or not self._running:
            return
        fut = asyncio.run_coroutine_threadsafe(self._reload_local_mt_async(), loop)
        fut.add_done_callback(self._log_future_exception)

    async def _reload_local_mt_async(self) -> None:
        async with self._lifecycle_lock:
            if not self._running or self.config.asr_provider != "local":
                return
            use_mt, _use_llm = self._effective_local_translation_flags()
            if not use_mt:
                return
            old_primary, old_secondary = self._translator, self._secondary_translator
            self._translator = None
            self._secondary_translator = None
            for tr in (old_primary, old_secondary):
                if tr is not None:
                    try:
                        await tr.close()
                    except Exception:
                        pass
            if self._translator_factory is not None:
                self._translator = self._translator_factory("local")
                self._secondary_translator = self._translator_factory("local")
            else:
                self._translator = LocalSpeakTranslator()
                self._secondary_translator = LocalSpeakTranslator()

    def _on_hosted_llm_disabled(self, reason: str) -> None:
        """Mirror Listen's hosted LLM exhaustion degradation in place."""
        fallback_mode: Optional[str] = None
        if self.config.asr_provider in ("local", "remote"):
            cur = str(self.config.local_translation_mode or "hybrid").strip().lower()
            if cur == "off":
                return
            fallback_mode = "off" if cur == "accurate" else "fast"
            self.config.local_translation_mode = fallback_mode
        elif self.config.asr_provider == "gemini":
            cur = str(self.config.gemini_translation_mode or "fast").strip().lower()
            if cur == "fast":
                return
            fallback_mode = "fast"
            self.config.gemini_translation_mode = fallback_mode
        else:
            return
        self._broadcast_async({
            "type": "translation_mode_fallback",
            "side": "speak",
            "mode": fallback_mode,
            "reason": str(reason or ""),
            "needs_restart": False,
        })
        self._broadcast_async({"type": "speak_config", "config": self.config.to_dict()})
        self._broadcast_async(self.get_status_payload())
        loop = self.loop
        if loop is not None and not loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(self._apply_llm_disabled_translators(), loop)
            fut.add_done_callback(self._log_future_exception)

    async def _apply_llm_disabled_translators(self) -> None:
        async with self._lifecycle_lock:
            if not self._running:
                return
            await self._ensure_translators_locked()
            if self.config.asr_provider == "remote":
                self._push_remote_config_locked()

    def _handle_local_relay_frame(self, data: Any) -> None:
        transport = self._local_llm_transport
        if transport is not None and isinstance(data, dict):
            transport.handle_frame(data)

    def _on_local_relay_state(self, connected: bool, terminal_tag: Optional[str]) -> None:
        if terminal_tag:
            logger.warning("[Speak] Hosted LLM relay for local mode stopped: %s", terminal_tag)
            # Match Listen's error code & message so the frontend deduplicates when
            # Listen and Speak are both active on the same hosted outage.
            self._broadcast_async({
                "type": "error",
                "side": "speak",
                "code": "relay_error",
                "message": f"托管服务器连接已断开（{terminal_tag}），LLM 翻译不可用",
            })
            self._on_hosted_llm_disabled(terminal_tag)
            return
        transport = self._local_llm_transport
        link = self._local_relay_link
        if connected and transport is not None and link is not None and self.loop is not None:
            transport.configure(self.loop, link.send)

    def _start_local_relay_link_locked(self) -> None:
        from realtime_subtitle.core import config as core_config
        from realtime_subtitle.hosted.local_relay import LocalRelayLink

        if (
            self.config.asr_provider not in ("local", "remote")
            or self._local_llm_transport is None
            or self._local_relay_link is not None
            or not core_config.RELAY_MODE
            or not core_config.RELAY_TOKEN
            or self.loop is None
        ):
            return
        link = LocalRelayLink(
            self._handle_local_relay_frame,
            self._on_local_relay_state,
            run_id=uuid.uuid4().hex,
            stream_purpose="speak",
        )
        self._local_relay_link = link
        self._local_llm_transport.configure(self.loop, link.send)
        link.start()

    async def _ensure_translators_locked(self, *, refresh_byok: bool = False) -> None:
        from realtime_subtitle.core import config as core_config
        from realtime_subtitle.hosted.hosted_llm import HostedLlmTransport

        wanted = self.config.effective_translation_backend()
        if wanted in ("local", "remote"):
            use_mt, use_llm = self._effective_local_translation_flags()
            key = (wanted, use_mt, use_llm, bool(core_config.RELAY_MODE))
            if not refresh_byok and key == self._translator_config_key and (not (use_mt or use_llm) or self._translator is not None):
                if self._running and self._local_llm_transport is not None and self._local_relay_link is None:
                    self._start_local_relay_link_locked()
                return
            # Align with Listen: switching fast <-> hybrid keeps the loaded MT
            # engine (Hy-MT2) alive in place and only toggles the LLM refine layer.
            prev_key = self._translator_config_key
            can_reuse_mt = (
                isinstance(prev_key, tuple)
                and len(prev_key) == 4
                and prev_key[0] == wanted
                and prev_key[1] is True
                and use_mt is True
                and self._translator is not None
                and self._translator_backend == wanted
            )
            if can_reuse_mt:
                # Update only the LLM refine layer and optional relay link.
                for attr in ("_local_llm_translator", "_local_secondary_llm_translator"):
                    tr = getattr(self, attr, None)
                    setattr(self, attr, None)
                    if tr is not None:
                        try:
                            await tr.close()
                        except Exception:
                            pass
                if not use_llm:
                    link, self._local_relay_link = self._local_relay_link, None
                    if link is not None:
                        try:
                            await asyncio.to_thread(link.stop)
                        except Exception:
                            pass
                    if self._local_llm_transport is not None:
                        self._local_llm_transport.reset()
                        self._local_llm_transport = None
                else:
                    if core_config.RELAY_MODE:
                        if self._local_llm_transport is None:
                            self._local_llm_transport = HostedLlmTransport()
                            self._local_llm_transport.on_llm_cost = self._on_speak_llm_cost
                            self._local_llm_transport.on_disabled = self._on_hosted_llm_disabled
                    else:
                        link, self._local_relay_link = self._local_relay_link, None
                        if link is not None:
                            try:
                                await asyncio.to_thread(link.stop)
                            except Exception:
                                pass
                        if self._local_llm_transport is not None:
                            self._local_llm_transport.reset()
                            self._local_llm_transport = None
                    self._local_llm_translator = DeepSeekStreamingTranslator(
                        hosted_transport=self._local_llm_transport, terminology_enabled=True,
                    )
                    self._local_secondary_llm_translator = DeepSeekStreamingTranslator(
                        hosted_transport=self._local_llm_transport, terminology_enabled=True,
                    )
                    if self._running and self._local_llm_transport is not None and self._local_relay_link is None:
                        self._start_local_relay_link_locked()
                self._translator_config_key = key
                return

            await self._close_translators_locked()
            self._translator_backend = wanted
            self._translator_config_key = key
            if not use_mt and not use_llm:
                return
            if use_llm and core_config.RELAY_MODE:
                self._local_llm_transport = HostedLlmTransport()
                self._local_llm_transport.on_llm_cost = self._on_speak_llm_cost
                self._local_llm_transport.on_disabled = self._on_hosted_llm_disabled
            if use_mt:
                if self._translator_factory is not None:
                    self._translator = self._translator_factory(wanted)
                    self._secondary_translator = self._translator_factory(wanted)
                elif wanted == "remote":
                    self._translator = RemoteSpeakTranslator()
                    self._secondary_translator = RemoteSpeakTranslator()
                else:
                    self._translator = LocalSpeakTranslator()
                    self._secondary_translator = LocalSpeakTranslator()
                if use_llm:
                    self._local_llm_translator = DeepSeekStreamingTranslator(
                        hosted_transport=self._local_llm_transport, terminology_enabled=True,
                    )
                    self._local_secondary_llm_translator = DeepSeekStreamingTranslator(
                        hosted_transport=self._local_llm_transport, terminology_enabled=True,
                    )
            else:
                # Accurate mode: cloud LLM translates directly, no local/remote MT loaded.
                self._translator = DeepSeekStreamingTranslator(
                    hosted_transport=self._local_llm_transport, terminology_enabled=True,
                )
                self._secondary_translator = DeepSeekStreamingTranslator(
                    hosted_transport=self._local_llm_transport, terminology_enabled=True,
                )
            if self._running and self._local_llm_transport is not None:
                self._start_local_relay_link_locked()
            return

        if wanted == "gemini":
            use_native, use_llm_refine, use_llm_only = self._effective_gemini_translation_flags()
            key = ("gemini", use_native, use_llm_refine, use_llm_only, bool(core_config.RELAY_MODE))
            if not refresh_byok and key == self._translator_config_key and self._translator is not None:
                return
            prev_key = self._translator_config_key
            can_reuse_gemini = (
                isinstance(prev_key, tuple)
                and len(prev_key) == 5
                and not refresh_byok
                and prev_key[0] == "gemini"
                and prev_key[4] == bool(core_config.RELAY_MODE)
                and self._translator is not None
                and self._translator_backend == "gemini"
            )
            if can_reuse_gemini:
                for attr in ("_local_llm_translator", "_local_secondary_llm_translator"):
                    tr = getattr(self, attr, None)
                    setattr(self, attr, None)
                    if tr is not None:
                        try:
                            await tr.close()
                        except Exception:
                            pass
                if use_llm_refine:
                    self._local_llm_translator = DeepSeekStreamingTranslator(
                        hosted_transport=self._gemini_transport, terminology_enabled=False,
                    )
                    self._local_secondary_llm_translator = DeepSeekStreamingTranslator(
                        hosted_transport=self._gemini_transport, terminology_enabled=False,
                    )
                self._translator_config_key = key
                return
            await self._close_translators_locked()
            self._translator_config_key = key
            self._gemini_transport = HostedLlmTransport() if core_config.RELAY_MODE else None
            if self._gemini_transport:
                self._gemini_transport.on_llm_cost = self._on_speak_llm_cost
                self._gemini_transport.on_disabled = self._on_hosted_llm_disabled
            self._translator = DeepSeekStreamingTranslator(
                hosted_transport=self._gemini_transport, terminology_enabled=False,
            )
            self._secondary_translator = DeepSeekStreamingTranslator(
                hosted_transport=self._gemini_transport, terminology_enabled=False,
            )
            if use_llm_refine:
                self._local_llm_translator = DeepSeekStreamingTranslator(
                    hosted_transport=self._gemini_transport, terminology_enabled=False,
                )
                self._local_secondary_llm_translator = DeepSeekStreamingTranslator(
                    hosted_transport=self._gemini_transport, terminology_enabled=False,
                )
            self._translator_backend = "gemini"
            return

        key = (wanted, bool(core_config.RELAY_MODE)) if wanted == "cloud" else (wanted,)
        if (
            not refresh_byok
            and wanted == self._translator_backend
            and key == self._translator_config_key
            and (wanted == "none" or self._translator is not None)
        ):
            return
        await self._close_translators_locked()
        self._translator_config_key = key
        if wanted == "none":
            self._translator_backend = "none"
            return
        if self._translator_factory is not None:
            self._translator = self._translator_factory(wanted)
            self._secondary_translator = self._translator_factory(wanted)
        elif wanted == "remote":
            self._translator = RemoteSpeakTranslator()
            self._secondary_translator = RemoteSpeakTranslator()
        elif wanted == "local":
            self._translator = LocalSpeakTranslator()
            self._secondary_translator = LocalSpeakTranslator()
        else:
            self._qwen_transport = HostedLlmTransport() if core_config.RELAY_MODE else None
            if self._qwen_transport:
                self._qwen_transport.on_llm_cost = self._on_speak_llm_cost
                self._qwen_transport.on_disabled = self._on_hosted_llm_disabled
            self._translator = DeepSeekStreamingTranslator(
                hosted_transport=self._qwen_transport, terminology_enabled=True,
            )
            self._secondary_translator = DeepSeekStreamingTranslator(
                hosted_transport=self._qwen_transport, terminology_enabled=True,
            )
        self._translator_backend = wanted

    async def _drain_client(self, client) -> None:
        try:
            await asyncio.to_thread(client.stop)
            thread = getattr(client, "_thread", None)
            if not isinstance(thread, threading.Thread) or not thread.is_alive():
                return
        except Exception:
            logger.warning("[Speak] Client shutdown failed", exc_info=True)
        self._draining_clients.append(client)

    async def _close_translators_locked(self) -> None:
        link, self._local_relay_link = self._local_relay_link, None
        if link is not None:
            await self._drain_client(link)
        if self._local_llm_transport is not None:
            self._local_llm_transport.reset()
            self._local_llm_transport = None
        if self._gemini_transport is not None:
            self._gemini_transport.reset()
            self._gemini_transport = None
        if self._qwen_transport is not None:
            self._qwen_transport.reset()
            self._qwen_transport = None
        for attr in ("_translator", "_secondary_translator", "_local_llm_translator", "_local_secondary_llm_translator"):
            tr = getattr(self, attr, None)
            setattr(self, attr, None)
            if tr is not None:
                try:
                    await tr.close()
                except Exception:
                    pass
        self._translator_backend = "none"
        self._translator_config_key = None

    async def sync_relay_mode(self) -> bool:
        """Rebuild active Speak transports/streams after RELAY_MODE changes."""
        from realtime_subtitle.core import config as core_config

        async with self._lifecycle_lock:
            if not self.config.enabled or not self._running:
                return False
            current_relay = bool(core_config.RELAY_MODE)
            if self._session_relay_mode == current_relay:
                return False
            if self.config.asr_provider in ("qwen", "gemini"):
                await self._stop_locked()
                await self._start_locked()
                await self._broadcast(self.get_status_payload())
                return True
            if self.config.asr_provider in ("local", "remote"):
                self._session_relay_mode = current_relay
                await self._ensure_translators_locked()
                return True
            return False

    async def _start_locked(self) -> None:
        from realtime_subtitle.core import config as core_config

        if self._running:
            return
        if self.loop is None:
            self.loop = asyncio.get_running_loop()

        self._session_generation += 1
        self._session_relay_mode = bool(core_config.RELAY_MODE)
        self._error_code = ""
        self._error_message = ""
        self._session_stt_credits = 0.0
        self._session_llm_credits = 0.0
        self._session_billed_credits = 0.0
        self._session_billing_by_id.clear()
        self._billing_run += 1
        self._fallback_finalized.clear()
        self._reset_utterance()
        self._remote_order = float("-inf")
        self._remote_bundled = False
        self._state = "connecting"

        try:
            await self._ensure_translators_locked()

            if self.config.asr_provider == "gemini":
                from .gemini_asr_client import GeminiMicClient

                asr = GeminiMicClient(
                    target=self.config.target_language if self.config.mode == "translate" else "",
                    key_resolver=self._gemini_key_resolver,
                    on_result=self._handle_asr_result,
                    on_error=self._on_qwen_asr_error,
                    on_state=self._on_asr_state_change,
                    on_billing_state=self._on_speak_billing_state,
                    on_drain_done=self._on_asr_drain_done,
                    transport=self._gemini_transport,
                    feature_usage=self._feature_usage,
                    model=self.config.gemini_model,
                    sleep_idle_seconds=float(self.config.sleep_idle_seconds),
                )
                if self._gemini_transport:
                    self._gemini_transport.configure(self.loop, asr.send)
                muted = self.config.follow_vrchat_mute and self._osc_manager.get_last_mute_value() is True
                self._asr_client = asr
                await asyncio.to_thread(asr.start, paused=self._paused or muted)
                self._state = "listening"
            elif self.config.asr_provider == "local":
                from realtime_subtitle.local_inference.recognizer import LocalQwenRecognizer

                # LocalQwenRecognizer acquires weights from shared_asr registry,
                # sharing VRAM with Listen while keeping isolated KV/VAD state.
                asr = LocalQwenRecognizer(
                    self._on_local_asr_result,
                    self._on_local_asr_error,
                    source_language=self.config.source_language or "auto",
                    corpus_text=None,
                    enable_boundary_scout=True,
                )
                await asyncio.to_thread(asr.start)
                self._asr_client = asr
                self._state = "listening"
            elif self.config.asr_provider == "remote":
                import realtime_subtitle.core.config as core_config
                from .remote_asr_client import RemoteMicClient

                use_mt, _use_llm = self._effective_local_translation_flags()
                self._remote_bundled = self._should_use_remote_bundled()
                if use_mt and not self._remote_bundled:
                    from realtime_subtitle.local_inference.remote_client import probe_remote_server
                    status = await asyncio.to_thread(
                        probe_remote_server, core_config.LOCAL_INFERENCE_SERVER_URL,
                        timeout=core_config.LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS,
                    )
                    if not status.get("text_translation"):
                        raise RuntimeError(status.get("error") or
                                           "Smart and dual outputs require a v2 server with text_translation")
                asr = RemoteMicClient(
                    core_config.LOCAL_INFERENCE_SERVER_URL,
                    init_config={
                        "segmentation_mode": "sentence",
                        "corpus_text": "",
                        **self._remote_stream_config(),
                    },
                    on_open=self._on_remote_open,
                    on_frame=self._on_remote_frame,
                    on_final=lambda row: self._on_remote_row(row, True),
                    on_error=self._on_local_asr_error,
                    on_disconnect=self._on_remote_disconnect,
                    on_drain_done=self._on_asr_drain_done,
                    timeout=core_config.LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS,
                )
                muted = self.config.follow_vrchat_mute and self._osc_manager.get_last_mute_value() is True
                self._asr_client = asr
                await asyncio.to_thread(asr.start, paused=self._paused or muted)
                self._state = "listening"
            else:
                asr = QwenAudio3WsClient(
                    on_result=self._on_qwen_asr_result,
                    on_error=self._on_qwen_asr_error,
                    on_state_change=self._on_asr_state_change,
                    on_billing_state=self._on_speak_billing_state,
                    on_task_ended=self._on_asr_task_ended,
                    endpoint_resolver=self._endpoint_resolver,
                    transport=self._qwen_transport,
                    source_language=self.config.source_language or "auto",
                    max_sentence_silence_ms=int(round(self.config.vad_silence_duration * 1000)),
                    hot_words=self._qwen_hotword_entries(),
                    context_provider=self._get_asr_context_snapshot,
                    use_international=self.config.use_international_endpoint,
                    use_opus=True,
                    sleep_idle_seconds=float(self.config.sleep_idle_seconds),
                )
                if self._qwen_transport is not None:
                    self._qwen_transport.configure(self.loop, asr.send_text)
                asr.start(self.loop)
                self._asr_client = asr

            effective_vad_enabled = self._should_enable_vad_gate()
            sink = _MicMeterAndGateSink(
                self._asr_client.send,
                on_level=self._on_mic_level,
                on_gate_closed=self._on_vad_gate_closed,
                on_mute_tail_done=self._on_mic_mute_tail_done,
                final_silence_s=self.config.vad_silence_duration,
                vad_gate_enabled=effective_vad_enabled,
                vad_threshold=self.config.vad_threshold,
                tail_protection_ms=self.config.tail_protection_ms,
            )
            self._audio_sink = sink
            if effective_vad_enabled:
                await asyncio.to_thread(sink.preload_vad)

            streamer = AudioStreamer(
                sink,
                initial_source="microphone",
                sample_rate=16000,
                chunk_size=1600,
                microphone_device_id=self.config.microphone_device_id,
            )
            self._audio_streamer = streamer

            if not self._mute_listener_registered:
                self._osc_manager.add_mute_listener(self._on_vrchat_mute_changed)
                if hasattr(self._osc_manager, "add_double_mute_clear_listener"):
                    self._osc_manager.add_double_mute_clear_listener(self._on_double_mute_clear)
                self._mute_listener_registered = True

            # Ensure OSCQuery is running (and probes VRChat's current MuteSelf)
            # even when Speak starts before Listen.
            want_osc_mute = bool(self.config.follow_vrchat_mute) or bool(
                getattr(self._osc_manager, "get_double_mute_clear_enabled", lambda: False)()
            )
            if want_osc_mute and self.loop is not None and not self.loop.is_closed():
                start_osc = getattr(self._osc_manager, "start_server", None)
                if callable(start_osc) and self._osc_manager.get_last_mute_value() is None:
                    task = self.loop.create_task(start_osc(app_name="RealtimeSubtitle"))
                    task.add_done_callback(self._log_future_exception)

            # Apply current VRChat mute or global pause state immediately.
            current_mute = self._osc_manager.get_last_mute_value()
            if self._paused or (self.config.follow_vrchat_mute and current_mute is True):
                self._apply_vrchat_mute(self.config.follow_vrchat_mute and current_mute is True)
            elif self.config.asr_provider in ("gemini", "remote"):
                asr.resume()
            streamer.start()

            self._running = True
            if self.config.asr_provider in ("local", "remote") and self._local_llm_transport is not None:
                self._start_local_relay_link_locked()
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
        self._invalidate_mute_drain()
        self._session_generation += 1
        self._running = False
        had_active_utterance = bool(self._current_utterance_id)
        self._reset_utterance()
        if had_active_utterance:
            try:
                self._osc_manager.set_typing_sync(False)
            except Exception:
                pass
        self._cancel_speak_osc()
        if self._audio_sink is not None:
            self._audio_sink.set_muted(True)
        self._mic_level = 0.0
        self._cancel_mute_tail()
        self._muted_by_vrchat = False
        self._mute_keep_alive = False
        self._suppress_next_mute_drain = False

        if self._mute_listener_registered:
            self._osc_manager.remove_mute_listener(self._on_vrchat_mute_changed)
            if hasattr(self._osc_manager, "remove_double_mute_clear_listener"):
                self._osc_manager.remove_double_mute_clear_listener(self._on_double_mute_clear)
            self._mute_listener_registered = False

        streamer, self._audio_streamer = self._audio_streamer, None
        if streamer is not None:
            try:
                await asyncio.to_thread(streamer.stop)
            except Exception:
                pass
        self._audio_sink = None

        pending, self._draining_clients = self._draining_clients, []
        for client in pending:
            await self._drain_client(client)
        asr, self._asr_client = self._asr_client, None
        if asr is not None:
            await self._drain_client(asr)

        await self._close_translators_locked()
        self._session_relay_mode = None
        self._sleeping = False
        self._state = "idle"

    # ── VRChat MuteSelf handling ──────────────────────────────────────

    def _on_double_mute_clear(self) -> None:
        if not self._running:
            return
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._discard_utterance_on_clear)

    def _discard_utterance_on_clear(self) -> None:
        self._cancel_mute_tail()
        self._invalidate_mute_drain()
        self._session_generation += 1
        self._reset_utterance()
        if self.config.follow_vrchat_mute:
            self._suppress_next_mute_drain = True

    def _on_vrchat_mute_changed(self, muted: bool) -> None:
        if not self._running or not self.config.follow_vrchat_mute:
            return
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._apply_vrchat_mute, bool(muted))

    def _cancel_speak_osc(self) -> None:
        cancel = getattr(self._osc_manager, "cancel_pending_speak", None)
        if cancel is not None:
            cancel()

    def _invalidate_mute_drain(self) -> None:
        self._mute_drain_generation = None
        self._mute_drain_id += 1

    def _end_mute_drain(self, generation: Optional[int] = None) -> None:
        if generation is None or self._mute_drain_generation == generation:
            self._mute_drain_generation = None

    @staticmethod
    def _pause_asr(asr: Any, *, finalize: bool) -> None:
        pause = getattr(asr, "pause", None)
        if not callable(pause):
            return
        if finalize:
            try:
                sig = inspect.signature(pause)
                if "finalize" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    pause(finalize=True)
                    return
            except (TypeError, ValueError):
                pass
        pause()

    def _cancel_mute_tail(self) -> None:
        self._mute_tail_pending = False
        self._mute_tail_token += 1
        task, self._mute_tail_task = self._mute_tail_task, None
        if task is not None and not task.done():
            try:
                if task is asyncio.current_task():
                    return
            except RuntimeError:
                pass
            task.cancel()

    def _on_mic_mute_tail_done(self) -> None:
        loop = self.loop
        if loop is None or loop.is_closed() or not self._running:
            return
        token = self._mute_tail_token
        loop.call_soon_threadsafe(self._finish_mute_tail, token)

    def _schedule_mute_tail_watchdog(self, token: int, delay: float) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        task = loop.create_task(self._mute_tail_watchdog(token, float(delay)))
        task.add_done_callback(self._log_future_exception)
        self._mute_tail_task = task

    async def _mute_tail_watchdog(self, token: int, delay: float) -> None:
        try:
            await asyncio.sleep(max(0.01, delay))
        except asyncio.CancelledError:
            return
        if self._mute_tail_task is asyncio.current_task():
            self._mute_tail_task = None
        self._finish_mute_tail(token)

    def _finish_mute_tail(self, token: int) -> None:
        if not self._mute_tail_pending or token != self._mute_tail_token:
            return
        self._cancel_mute_tail()
        self._mute_keep_alive = False
        if not self._running or self._paused or not self._muted_by_vrchat:
            return
        self._begin_mute_drain()

    def _begin_mute_drain(self) -> None:
        self._cancel_speak_osc()
        self._cancel_partial_flush()
        self._preview_revision += 1
        self._mute_drain_id += 1
        drain_id = self._mute_drain_id
        drain_gen = self._session_generation
        self._mute_drain_generation = drain_gen
        drain_uid = self._current_utterance_id
        if drain_uid or self._latest_source:
            try:
                self._osc_manager.set_typing_sync(False)
            except Exception:
                pass
        if self._audio_sink is not None:
            self._audio_sink.set_vrchat_muted(False)
            self._audio_sink.set_muted(True)
        asr = self._asr_client
        if asr is not None:
            try:
                self._pause_asr(asr, finalize=True)
            except Exception:
                logger.debug("[Speak] Mute transition error", exc_info=True)
        self._state = "muted"
        self._broadcast_async(self.get_status_payload())
        has_finalizing_asr = asr is not None and callable(getattr(asr, "pause", None))
        delay = self._mute_flush_grace_s if has_finalizing_asr else 0.0
        self._schedule_mute_flush(drain_uid, drain_gen, drain_id, delay=delay)

    def _apply_vrchat_mute(self, muted: bool) -> None:
        was_muted = self._muted_by_vrchat
        self._muted_by_vrchat = bool(muted)
        effective_mute = self._paused or self._muted_by_vrchat
        suppress_drain = bool(effective_mute and self._suppress_next_mute_drain)
        self._suppress_next_mute_drain = False
        if (
            effective_mute
            and not self._paused
            and self._running
            and self._mute_tail_pending
        ):
            return
        keep_alive_silence = bool(
            effective_mute
            and not self._paused
            and self._running
            and self.config.asr_provider == "gemini"
            and (
                self._mute_keep_alive
                or (not was_muted and self._audio_sink is not None and self._asr_client is not None)
            )
        )
        if keep_alive_silence:
            self._cancel_mute_tail()
            self._mute_keep_alive = True
            if self._audio_sink is not None:
                self._audio_sink.set_muted(False)
                self._audio_sink.set_vrchat_muted(True, stop_after_tail=False)
            self._state = "muted"
            self._broadcast_async(self.get_status_payload())
            return

        should_tail_then_drain = bool(
            effective_mute
            and not self._paused
            and not was_muted
            and not suppress_drain
            and self._running
            and self._audio_sink is not None
            and self._asr_client is not None
            and int(self.config.tail_protection_ms) > 0
        )
        if should_tail_then_drain:
            self._cancel_mute_tail()
            self._mute_keep_alive = True
            self._mute_tail_pending = True
            token = self._mute_tail_token
            self._audio_sink.set_muted(False)
            self._audio_sink.set_vrchat_muted(True, stop_after_tail=True)
            self._state = "muted"
            self._broadcast_async(self.get_status_payload())
            self._schedule_mute_tail_watchdog(
                token, float(self.config.tail_protection_ms) / 1000.0 + 0.06
            )
            return

        self._cancel_mute_tail()
        self._mute_keep_alive = False
        should_drain = bool(
            effective_mute
            and not self._paused
            and not was_muted
            and not suppress_drain
            and self._running
        )
        if should_drain:
            self._begin_mute_drain()
            return
        if effective_mute:
            self._cancel_speak_osc()
            self._invalidate_mute_drain()
            had_active = bool(self._current_utterance_id or self._latest_source)
            self._session_generation += 1
            self._reset_utterance()
            if had_active:
                try:
                    self._osc_manager.set_typing_sync(False)
                except Exception:
                    pass
        else:
            # Unmuted: clear mute-drain marker while keeping the current generation
            # alive so any in-flight final can still complete normally.
            self._end_mute_drain()
            if self._current_utterance_id and self._latest_source and self.config.asr_provider == "qwen":
                self._schedule_partial_flush(self._current_utterance_id, self._session_generation)

        if self._audio_sink is not None:
            self._audio_sink.set_vrchat_muted(False)
            self._audio_sink.set_muted(effective_mute)
        asr = self._asr_client
        if asr is not None:
            try:
                if effective_mute:
                    self._pause_asr(asr, finalize=False)
                elif hasattr(asr, "resume"):
                    asr.resume()
            except Exception:
                logger.debug("[Speak] Mute transition error", exc_info=True)
        if self._paused:
            self._state = "paused"
        else:
            self._state = "muted" if self._muted_by_vrchat else "listening"
        self._broadcast_async(self.get_status_payload())

    def _schedule_mute_flush(
        self,
        uid: Optional[str],
        generation: int,
        drain_id: int,
        *,
        delay: float,
    ) -> None:
        self._cancel_partial_flush()
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        task = loop.create_task(
            self._mute_flush_watchdog(uid, generation, drain_id, float(delay))
        )
        task.add_done_callback(self._log_future_exception)
        self._partial_flush_task = task

    async def _mute_flush_watchdog(
        self,
        uid: Optional[str],
        generation: int,
        drain_id: int,
        delay: float,
    ) -> None:
        if delay > 0:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
        if (
            not self._muted_by_vrchat
            or self._mute_drain_generation != generation
            or self._mute_drain_id != drain_id
            or not self._accepts_generation(generation, is_final=True)
        ):
            return
        if self._final_lock.locked() or (uid is not None and self._finalizing_uid == uid):
            return
        latest = self._latest_source.strip()
        if not latest or (uid is not None and self._current_utterance_id != uid):
            self._end_mute_drain(generation)
            return
        active_uid = self._current_utterance_id
        fallback_tid = self._latest_source_task_id
        fallback_lang = self._latest_source_lang
        norm_latest = self._norm_dedupe_text(latest)
        if norm_latest:
            self._fallback_finalized.append((time.monotonic(), fallback_tid, norm_latest))
        logger.info("[Speak] Finalizing utterance on VRChat mute (uid=%s)", active_uid)
        if self._partial_flush_task is asyncio.current_task():
            self._partial_flush_task = None
        await self._process_asr_result(
            latest,
            True,
            {
                "language": fallback_lang,
                "task_id": fallback_tid,
                "_fallback_final": True,
                "_mute_drain_id": drain_id,
            },
            generation,
        )
        self._end_mute_drain(generation)

    def _on_asr_drain_done(self) -> None:
        loop = self.loop
        if loop is None or loop.is_closed() or not self._running:
            return
        gen = self._session_generation
        loop.call_soon_threadsafe(self._schedule_drain_done_finalize, gen)

    def _schedule_drain_done_finalize(self, generation: int) -> None:
        if not self._muted_by_vrchat or self._mute_drain_generation != generation:
            return
        if self._final_lock.locked() or self._finalizing_uid is not None:
            return
        if not self._latest_source.strip():
            self._end_mute_drain(generation)
            return
        self._schedule_mute_flush(
            self._current_utterance_id, generation, self._mute_drain_id, delay=0.1
        )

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

    def _on_speak_llm_cost(self, cost: Dict[str, Any]) -> None:
        sid = getattr(self._asr_client, "relay_session_id", None)
        if sid:
            self._on_speak_billing_state({"type": "local.llm", "session_id": sid, **cost})

    def _on_speak_billing_state(self, frame: Dict[str, Any]) -> None:
        if not isinstance(frame, dict):
            return

        sid = str(
            frame.get("session_id")
            or frame.get("sessionId")
            or getattr(self._asr_client, "relay_session_id", None)
            or "default"
        )
        envelope = {
            "type": "speak_billing_state", "side": "speak",
            "provider": self.config.asr_provider, "session_id": sid,
            "billing_run": self._billing_run,
        }
        frame_type = frame.get("type")
        if frame_type == "session_connected":
            self._sleeping = False
            self._broadcast_async({
                **envelope,
                "stream": {
                    "type": "session_connected",
                    "session_id": sid,
                    "billing_factor": float(frame.get("billing_factor") or 1.0),
                },
            })
            self._broadcast_async(self.get_status_payload())
            return
        if frame_type == "session_idle":
            self._sleeping = True
            self._broadcast_async({
                **envelope,
                "stream": {
                    "type": "session_idle",
                    "session_id": sid,
                    "closed": True,
                },
            })
            self._broadcast_async(self.get_status_payload())
            return
        if frame_type in ("local.progress", "local.llm"):
            self._broadcast_async({**envelope, "stream": frame})
            return

        def _nonneg_float(value: Any) -> Optional[float]:
            if value is None or isinstance(value, bool):
                return None
            try:
                num = float(value)
            except (TypeError, ValueError):
                return None
            return max(0.0, num) if num == num else None

        usage = frame.get("usage") if isinstance(frame.get("usage"), dict) else {}
        stt_candidates = (
            frame.get("stt_credits"),
            usage.get("billed_credits"),
            frame.get("billed_credits"),
            frame.get("stt_prepaid_credits"),
        )
        stt_credits = 0.0
        for candidate in stt_candidates:
            parsed = _nonneg_float(candidate)
            if parsed is not None:
                stt_credits = parsed
                break

        direct_llm = _nonneg_float(frame.get("llm_credits"))
        if direct_llm is not None:
            llm_credits = direct_llm
        else:
            llm_prepaid = _nonneg_float(
                frame.get("llm_prepaid_credits")
                if frame.get("llm_prepaid_credits") is not None
                else frame.get("llmPrepaidCredits")
            ) or 0.0
            llm_sub = 0.0
            raw_llm_sub = (
                frame.get("llm_subscription_credits")
                if frame.get("llm_subscription_credits") is not None
                else frame.get("llmSubscriptionCredits")
            )
            numeric_llm_sub = _nonneg_float(raw_llm_sub)
            if numeric_llm_sub is not None:
                llm_sub = numeric_llm_sub
            elif isinstance(raw_llm_sub, dict):
                for periods in raw_llm_sub.values():
                    if isinstance(periods, dict):
                        for amount in periods.values():
                            parsed_amount = _nonneg_float(amount)
                            if parsed_amount is not None:
                                llm_sub += parsed_amount
            llm_credits = max(0.0, llm_prepaid + llm_sub)

        self._session_billing_by_id[sid] = (stt_credits, llm_credits)
        total_stt = sum(item[0] for item in self._session_billing_by_id.values())
        total_llm = sum(item[1] for item in self._session_billing_by_id.values())
        self._session_stt_credits = total_stt
        self._session_llm_credits = total_llm
        self._session_billed_credits = total_stt + total_llm
        self._broadcast_async({
            **envelope,
            # Keep the run totals for older pages. Settlement is per socket.
            "stream": {
                "stt_credits": stt_credits, "llm_credits": llm_credits,
                **{key: frame[key] for key in (
                    "duration_seconds", "sent_seconds", "price_per_second", "peer_usage", "settled_session_id",
                    "stt_free_credits", "stt_subscription_credits", "stt_prepaid_credits",
                    "llm_subscription_credits", "llm_prepaid_credits", "final",
                ) if key in frame},
            },
            "stt_credits": round(total_stt, 4),
            "llm_credits": round(total_llm, 4),
            "total_credits": round(self._session_billed_credits, 4),
            "final": bool(frame.get("final")),
        })

    def _on_qwen_asr_error(self, code: str, message: str) -> None:
        self._error_code = code
        self._error_message = message
        self._state = "error"
        self._broadcast_async({
            "type": "speak_error",
            "side": "speak",
            "provider": self.config.asr_provider,
            "code": code,
            "message": message,
        })
        if code == "billing_exhausted":
            self._broadcast_async({
                "type": "speak_billing_exhausted",
                "side": "speak",
                "provider": self.config.asr_provider,
                "message": message,
            })
        self._broadcast_async(self.get_status_payload())
        if code in ("missing_api_key", "auth_or_balance", "billing_exhausted") and self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.stop(expected_client=self._asr_client), self.loop)

    def _on_local_asr_result(self, text: str, is_final: bool, raw: Optional[dict]) -> None:
        self._handle_asr_result(text, is_final, raw or {})

    def _on_remote_open(self):
        self._remote_order = float("-inf")
        self._on_asr_state_change("listening")

    def _on_remote_frame(self, frame: dict) -> None:
        # Final rows arrive separately, including on a graceful stop.
        for row in frame.get("local_segments") or ():
            if isinstance(row, dict) and not row.get("is_final"):
                self._on_remote_row(row, False)

    def _on_remote_row(self, row: dict, final: bool) -> None:
        order = row.get("order")
        if isinstance(order, (int, float)):
            if not final and order < self._remote_order:
                return
            self._remote_order = max(self._remote_order, order)
        raw = {"language": row.get("source_language")}
        if self._remote_bundled:
            raw.update(native_target=row.get("target_language") or self.config.target_language,
                       native_translation=row.get("translation") or "")
        self._on_local_asr_result(row.get("source") or "", final, raw)

    def _on_local_asr_error(self, error: Exception | str) -> None:
        self._on_qwen_asr_error("local_asr_error", str(error))

    def _on_remote_disconnect(self, _error: Exception | None) -> None:
        """Align with Listen: stop the Speak remote session once on disconnect."""
        if not self._running:
            return
        loop = self.loop
        if loop is not None and not loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(self.stop(expected_client=self._asr_client), loop)
            fut.add_done_callback(self._log_future_exception)

    @staticmethod
    def _log_future_exception(fut: Any) -> None:
        try:
            if fut.cancelled():
                return
            exc = fut.exception()
        except BaseException:
            return
        if exc is not None and not isinstance(exc, asyncio.CancelledError):
            logger.warning("[Speak] Background task failed: %s", exc, exc_info=exc)

    def _on_vad_gate_closed(self) -> None:
        loop = self.loop
        if loop is None or loop.is_closed() or not self._running:
            return
        loop.call_soon_threadsafe(self._arm_partial_flush_after_gate_close)

    def _arm_partial_flush_after_gate_close(self) -> None:
        if self.config.asr_provider != "qwen":
            return
        if not self._running or self._paused or (self._muted_by_vrchat and not self._mute_keep_alive):
            return
        if self._current_utterance_id and self._latest_source:
            self._schedule_partial_flush(
                self._current_utterance_id,
                self._session_generation,
                delay=self._partial_flush_gate_delay_s,
            )

    def _on_asr_task_ended(self) -> None:
        if self.config.asr_provider != "qwen":
            return
        loop = self.loop
        if loop is None or loop.is_closed() or not self._running:
            return
        gen = self._session_generation
        loop.call_soon_threadsafe(self._schedule_task_ended_finalize, gen)

    def _schedule_task_ended_finalize(self, generation: int) -> None:
        if self.config.asr_provider != "qwen":
            return
        is_mute_drain = self._muted_by_vrchat and self._mute_drain_generation == generation
        if not is_mute_drain and not self._active(generation):
            return
        if self._final_lock.locked() or self._finalizing_uid is not None:
            return
        uid = self._current_utterance_id
        if is_mute_drain:
            if not self._latest_source.strip():
                self._end_mute_drain(generation)
                return
            self._schedule_mute_flush(uid, generation, self._mute_drain_id, delay=0.25)
            return
        if not uid or not self._latest_source:
            if self._state == "speaking":
                self._state = "listening"
                self._broadcast_async(self.get_status_payload())
            return
        self._schedule_partial_flush(uid, generation, delay=0.25, trigger_asr_flush=False)

    def _cancel_partial_flush(self) -> None:
        task, self._partial_flush_task = self._partial_flush_task, None
        if task is not None and not task.done():
            try:
                if task is asyncio.current_task():
                    return
            except RuntimeError:
                pass
            task.cancel()

    def _schedule_partial_flush(
        self,
        uid: str,
        generation: int,
        *,
        delay: Optional[float] = None,
        trigger_asr_flush: bool = True,
    ) -> None:
        if self.config.asr_provider != "qwen":
            return
        self._cancel_partial_flush()
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        if delay is None:
            gate_closed = bool(
                self._audio_sink is not None
                and self._audio_sink.vad_gate_enabled
                and not self._audio_sink.in_speech
            )
            if gate_closed:
                delay = self._partial_flush_gate_delay_s
            elif self._partial_flush_idle_delay_s is not None:
                delay = self._partial_flush_idle_delay_s
            else:
                delay = max(self.config.vad_silence_duration + 2.2, 3.0)
        task = loop.create_task(
            self._partial_flush_watchdog(uid, generation, float(delay), trigger_asr_flush)
        )
        task.add_done_callback(self._log_future_exception)
        self._partial_flush_task = task

    def _is_actively_speaking(self) -> bool:
        sink = self._audio_sink
        if sink is None or not sink.vad_gate_enabled:
            return False
        return bool(sink.in_speech and (time.monotonic() - sink.last_loud_at) < 1.2)

    @staticmethod
    def _norm_dedupe_text(text: str) -> str:
        return "".join(draft_source_tokens(str(text or "").strip().lower()))

    def _is_duplicate_late_final(self, text: str, raw: Dict[str, Any]) -> bool:
        if self._current_utterance_id is not None:
            return False
        now = time.monotonic()
        tid = str(raw.get("task_id") or "")
        norm = self._norm_dedupe_text(text)
        if not norm:
            return False
        for ts, f_tid, f_norm in reversed(self._fallback_finalized):
            if now - ts > 8.0:
                break
            if f_tid and tid and f_tid != tid:
                continue
            if norm == f_norm or norm.startswith(f_norm) or f_norm.startswith(norm):
                return True
        return False

    async def _partial_flush_watchdog(
        self,
        uid: str,
        generation: int,
        delay: float,
        trigger_asr_flush: bool,
    ) -> None:
        try:
            await asyncio.sleep(max(0.05, delay))
        except asyncio.CancelledError:
            return
        while trigger_asr_flush and self._is_actively_speaking():
            if (
                not self._active(generation)
                or self._current_utterance_id != uid
                or self._final_lock.locked()
                or self._finalizing_uid == uid
            ):
                return
            try:
                await asyncio.sleep(0.4)
            except asyncio.CancelledError:
                return
        if not self._active(generation) or self._current_utterance_id != uid:
            return
        if self._final_lock.locked() or self._finalizing_uid == uid:
            return

        if trigger_asr_flush and self._asr_client is not None and hasattr(self._asr_client, "flush_utterance"):
            try:
                self._asr_client.flush_utterance()
            except Exception:
                logger.debug("[Speak] flush_utterance failed", exc_info=True)
            # Wait briefly for DashScope's authoritative sentence_end=True before falling back.
            deadline = time.monotonic() + max(0.2, self._partial_flush_grace_s)
            while time.monotonic() < deadline:
                try:
                    await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    return
                if (
                    not self._active(generation)
                    or self._current_utterance_id != uid
                    or self._final_lock.locked()
                    or self._finalizing_uid == uid
                ):
                    return

        if (
            not self._active(generation)
            or self._current_utterance_id != uid
            or self._final_lock.locked()
            or self._finalizing_uid == uid
        ):
            return
        if trigger_asr_flush and self._is_actively_speaking():
            return
        latest = self._latest_source.strip()
        if not latest:
            if self._state == "speaking":
                self._state = "listening"
                await self._broadcast(self.get_status_payload())
            return
        logger.info("[Speak] Finalizing stale partial utterance after silence (uid=%s)", uid)
        fallback_tid = self._latest_source_task_id
        norm_latest = self._norm_dedupe_text(latest)
        if norm_latest:
            self._fallback_finalized.append((time.monotonic(), fallback_tid, norm_latest))
        if self._partial_flush_task is asyncio.current_task():
            self._partial_flush_task = None
        await self._process_asr_result(
            latest,
            True,
            {"language": self._latest_source_lang, "task_id": fallback_tid, "_fallback_final": True},
            generation,
        )

    def _handle_asr_result(self, text: str, is_final: bool, raw: Dict[str, Any]) -> None:
        cleaned = str(text or "").strip()
        if not cleaned or not self._running or self._paused:
            return
        gen = self._session_generation
        if self._muted_by_vrchat and not self._mute_keep_alive:
            if self._mute_drain_generation != gen:
                return
            if not is_final:
                self._latest_source = cleaned
                lang = str(raw.get("language") or "").strip()
                if lang and lang != "auto":
                    self._latest_source_lang = lang
                if raw.get("task_id"):
                    self._latest_source_task_id = str(raw.get("task_id"))
                return
            raw = {**raw, "_mute_drain_id": self._mute_drain_id}
        if is_final and self._audio_sink is not None:
            self._audio_sink.mark_utterance_finalized()
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        fut = asyncio.run_coroutine_threadsafe(
            self._process_asr_result(cleaned, is_final, raw, gen),
            loop,
        )
        fut.add_done_callback(self._log_future_exception)

    # ── Translation + OSC + WebSocket publishing ──────────────────────

    def _reset_utterance(self):
        self._cancel_partial_flush()
        self._preview_revision += 1
        self._pending_segment = None
        self._latest_source = ""
        self._latest_source_lang = ""
        self._latest_source_task_id = ""
        self._current_utterance_id = None
        self._drafts.clear()

    def _matching_draft(self, source, targets):
        tokens = draft_source_tokens(source)
        best, longest = None, 0
        for draft in self._drafts:
            if draft.targets != targets:
                continue
            prefix = draft_source_tokens(draft.source)
            if prefix and len(prefix) >= longest and tokens[:len(prefix)] == prefix:
                best, longest = draft, len(prefix)
        return best

    def _latest_draft(self, targets):
        for draft in reversed(self._drafts):
            if draft.targets == targets:
                return draft
        return None

    def _translates_full_partial(self) -> bool:
        """Local/remote MT (Hy-MT) is built for fast incremental revisions.

        Unlike cloud LLM translation (which waits for a punctuation-bounded
        clause via ``streaming_segment``), local/remote MT translates every
        pause-triggered ASR partial immediately—matching Listen's
        ``LocalSubtitlePipeline`` and bundled remote Speak.
        """
        return (
            getattr(self._translator, "backend_name", None) in ("local_mt", "remote_mt")
            or (
                self._translator_backend in ("local", "remote")
                and self._translator is not None
                and not isinstance(self._translator, DeepSeekStreamingTranslator)
            )
        )

    def _active(self, generation):
        return (
            generation == self._session_generation
            and self._running
            and not self._paused
            and (not self._muted_by_vrchat or self._mute_keep_alive)
        )

    def _accepts_generation(self, generation: int, *, is_final: bool = False) -> bool:
        if generation != self._session_generation or not self._running or self._paused:
            return False
        if not self._muted_by_vrchat or self._mute_keep_alive:
            return True
        return bool(is_final and self._mute_drain_generation == generation)

    async def _process_asr_result(self, text: str, final: bool, raw: dict, generation: int) -> None:
        from realtime_subtitle.text.sentence_segmentation import split_text_at_sentence_boundaries

        if not self._accepts_generation(generation, is_final=final):
            return
        self._asr_revision += 1
        revision = self._asr_revision
        if not final:
            if self._final_lock.locked():
                async with self._final_lock:
                    if revision != self._asr_revision:
                        return
            await self._process_utterance(text, False, raw, generation)
            return

        # Invalidate even a running preview *before* waiting for this final.
        if (
            self.config.asr_provider == "qwen"
            and not raw.get("_fallback_final")
            and self._is_duplicate_late_final(text, raw)
        ):
            logger.debug("[Speak] Ignoring duplicate late Qwen final after fallback")
            return
        self._cancel_partial_flush()
        self._preview_revision += 1
        self._finalizing_uid = self._current_utterance_id
        try:
            async with self._final_lock:
                # Native translations are aligned to whole turns, never split a
                # translated turn into N sources carrying the same translation.
                sentences = [text] if "native_target" in raw else split_text_at_sentence_boundaries(text)
                sentences = [s.strip() for s in sentences if s.strip()]
                group = {} if len(sentences) > 1 else None
                for index, sentence in enumerate(sentences):
                    await self._process_utterance(
                        sentence, True, raw, generation, group=group, last=index == len(sentences) - 1,
                    )
        finally:
            self._finalizing_uid = None

    async def _process_utterance(self, source_text, is_final, raw, generation, *, group=None, last=True):
        if not self._accepts_generation(generation, is_final=is_final):
            return
        if not self._current_utterance_id:
            self._current_utterance_id = f"spk-{uuid.uuid4().hex[:10]}"
        uid = self._current_utterance_id
        self._last_speech_ts = time.time()
        if self._paused:
            self._state = "paused"
        elif self._muted_by_vrchat:
            self._state = "muted"
        else:
            self._state = "listening" if is_final else "speaking"
        c = self.config
        detected = str(raw.get("language") or "").strip()
        if not detected or detected == "auto":
            detected = c.source_language if c.source_language != "auto" else detect_simple_language(source_text)
        targets = (None, None)
        if c.mode != "asr_only" and self._translator is not None:
            targets = resolve_effective_targets(
                source_language=detected, target_language=c.target_language,
                secondary_target_language=c.secondary_target_language, fallback_language=c.fallback_language,
                smart_primary=c.smart_target_primary, smart_secondary=c.smart_target_secondary,
                smart_selector=self._smart_selector,
            )
        primary, secondary = targets
        native = raw.get("native_target")
        native_text = raw.get("native_translation") or ""
        if (
            self.config.asr_provider == "gemini"
            and native is not None
            and self._effective_gemini_translation_flags()[2]
        ):
            # Accurate mode: skip Gemini's built-in translation and translate via LLM directly.
            native = None
            native_text = ""
        prev_latest = self._latest_source
        self._latest_source = source_text
        self._latest_source_lang = detected
        if raw.get("task_id"):
            self._latest_source_task_id = str(raw.get("task_id"))
        if (
            self.config.asr_provider == "qwen"
            and not is_final
            and (
                source_text != prev_latest
                or self._partial_flush_task is None
                or self._partial_flush_task.done()
            )
        ):
            self._schedule_partial_flush(uid, generation)
        segment = source_text
        if not is_final and primary:
            # A source update is cheap. Cloud LLM translation waits for a
            # punctuation-bounded clause, whereas local/remote MT (Hy-MT) and
            # native-translated rows translate every partial immediately.
            full_partial = self._translates_full_partial()
            segment = source_text if full_partial else streaming_segment(source_text)
            if native is not None:
                segment = source_text if (native == primary or self._remote_bundled) and native_text else ""
            pending = (native_text if native is not None else segment, targets, detected) if segment else None
            changed = self._pending_segment != pending
            if changed:
                self._preview_revision += 1
                self._pending_segment = pending
            revision = self._preview_revision
            previous = self._matching_draft(source_text, targets)
            display_draft = previous or (self._latest_draft(targets) if full_partial else None)
            if display_draft is None and self._can_send_osc():
                try:
                    self._osc_manager.set_typing_sync(True)
                except Exception:
                    pass
            await self._emit_update(
                utterance_id=uid, source=source_text, source_language=detected,
                translated_source=display_draft.source if display_draft else "",
                translation=display_draft.translations[0] if display_draft else "",
                secondary_translation=display_draft.translations[1] if display_draft else "",
                target_language=primary, secondary_target_language=secondary or "",
                is_final=False, expect_translation=True, send_osc=False,
            )
            if not changed or not segment:
                return
            if previous and previous.source == segment and native is None:
                return
            if native is None:
                await asyncio.sleep(0.020)
            if revision != self._preview_revision or not self._active(generation):
                return
        else:
            self._preview_revision += 1
            revision = self._preview_revision
            self._pending_segment = None

        draft = self._matching_draft(segment, targets)

        async def translate(index, target, translator, history):
            if not target or translator is None:
                return None
            if native is not None:
                if native == target or self._remote_bundled:
                    return SpeakTranslationResult(native_text, not is_final, c.asr_provider)
                if not is_final:
                    return None
            return await translator.translate(
                segment, source_language=detected, target_language=target, is_partial=not is_final,
                previous_source=draft.source if draft else None,
                previous_translation=draft.translations[index] if draft else None,
                context_pairs=list(history), formality=c.formality,
            )

        results = await asyncio.gather(
            translate(0, primary, self._translator, self._context_pairs),
            translate(1, secondary, self._secondary_translator, self._secondary_context),
            return_exceptions=True,
        )
        if (not self._accepts_generation(generation, is_final=is_final)
                or self._current_utterance_id != uid
                or (not is_final and revision != self._preview_revision)):
            return
        texts = ["", ""]
        filler = False
        for i, result in enumerate(results):
            if isinstance(result, BaseException):
                self._emit_translation_error(str(result))
            elif result is not None:
                if result.error:
                    self._emit_translation_error(result.error)
                else:
                    texts[i] = result.text
                    filler |= result.filler_only
        translation, second = texts
        is_mute_drain_final = bool(
            is_final and self._muted_by_vrchat and self._mute_drain_generation == generation
        )
        if is_final and self._local_llm_translator is not None and (translation or second):
            await self._emit_update(
                utterance_id=uid, source=source_text,
                source_language=detected, translated_source=segment, translation=translation,
                target_language=primary or "", secondary_translation=second,
                secondary_target_language=secondary or "", is_final=False,
                expect_translation=bool(primary),
                send_osc=(c.send_partial_to_chatbox and not is_mute_drain_final),
                group=group, last=last,
            )

            async def refine(target, llm_tr, mt_text, history):
                if not target or not mt_text or llm_tr is None:
                    return None
                return await llm_tr.translate(
                    segment, source_language=detected, target_language=target, is_partial=False,
                    previous_source=segment, previous_translation=mt_text,
                    context_pairs=list(history), formality=c.formality,
                )

            refined_results = await asyncio.gather(
                refine(primary, self._local_llm_translator, translation, self._context_pairs),
                refine(secondary, self._local_secondary_llm_translator, second, self._secondary_context),
                return_exceptions=True,
            )
            if not self._accepts_generation(generation, is_final=is_final) or self._current_utterance_id != uid:
                return
            for i, res in enumerate(refined_results):
                if isinstance(res, BaseException):
                    logger.warning("[Speak] Hybrid LLM refine failed: %s", res)
                elif res is not None and not res.error and not res.filler_only and res.text:
                    texts[i] = res.text
            translation, second = texts
        mute_drain_id = raw.get("_mute_drain_id") if is_final else None
        if mute_drain_id is None and is_final and self._muted_by_vrchat and self._mute_drain_generation == generation:
            mute_drain_id = self._mute_drain_id
        if is_final:
            self._asr_context_lines.append((time.monotonic(), f"自己：{source_text[:380]}"))
            if translation:
                self._context_pairs.append((source_text, translation))
            if second:
                self._secondary_context.append((source_text, second))
            self._reset_utterance()
            for translator in (
                self._translator,
                self._secondary_translator,
                self._local_llm_translator,
                self._local_secondary_llm_translator,
            ):
                if translator is not None:
                    translator.reset_sentence()
        elif translation or second:
            self._drafts.append(_Draft(segment, targets, (translation, second)))

        if filler and not any(texts) and self._can_send_osc():
            try:
                self._osc_manager.set_typing_sync(False)
            except Exception:
                pass
        await self._emit_update(
            utterance_id=uid, source=source_text if is_final else self._latest_source,
            source_language=detected, translated_source=segment, translation=translation,
            target_language=primary or "", secondary_translation=second,
            secondary_target_language=secondary or "", is_final=is_final,
            expect_translation=bool(primary), send_osc=(is_final or c.send_partial_to_chatbox)
            and not (filler and not any(texts)), group=group, last=last,
            mute_drain_id=mute_drain_id,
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

    @staticmethod
    def _strip_trailing_period(text: str) -> str:
        """Remove a single trailing sentence-final period (matching Yakutan)."""
        if not text:
            return text
        trimmed = text.rstrip()
        if trimmed.endswith(("。", ".", "．")):
            return trimmed[:-1].rstrip()
        return text

    def _apply_remove_trailing_period(self, text: str) -> str:
        if not text or not getattr(self.config, "remove_trailing_period", False):
            return text
        return self._strip_trailing_period(text)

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
        fmt = self._apply_remove_trailing_period
        if not expect_translation:
            return [fmt(source)] if source else []

        lines: List[str] = []
        if translation:
            lines.append(fmt(translation))
        if secondary_translation:
            lines.append(fmt(secondary_translation))

        if not lines:
            # Translation missing: on final fall back to source; on partial wait (typing indicator only).
            return [fmt(source)] if (is_final and source) else []

        if self.config.show_original_in_chatbox:
            matched_source = (translated_source or source).strip()
            if matched_source:
                lines.append(fmt(matched_source))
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
        group: Optional[dict] = None,
        last: bool = True,
        mute_drain_id: Optional[int] = None,
    ) -> None:
        sent_to_osc = False
        can_send_fn = (
            (lambda _id=mute_drain_id: self._can_send_osc_for_drain(_id))
            if (is_final and mute_drain_id is not None)
            else self._can_send_osc
        )
        if send_osc and can_send_fn():
            lines = self._build_chatbox_lines(
                source=source,
                translated_source=translated_source,
                translation=translation,
                secondary_translation=secondary_translation,
                is_final=is_final,
                expect_translation=expect_translation,
            )
            if lines:
                combined_with_others = False
                if callable(self._is_others_sending_osc):
                    try:
                        combined_with_others = bool(self._is_others_sending_osc())
                    except Exception as exc:
                        logger.warning("[Speak] Failed to check others OSC state: %s", exc)
                try:
                    if hasattr(self._osc_manager, "add_speak_lines_and_send"):
                        res = self._osc_manager.add_speak_lines_and_send(
                            lines,
                            ongoing=not is_final,
                            combined_with_others=combined_with_others,
                            record_history=is_final,
                            can_send=can_send_fn,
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
        # Keep OSC sentence-based, but share one row across the web, Qt and
        # VR overlays for a multi-sentence utterance (one line per output).
        if group is not None:
            payload["utterance_id"] = group.setdefault("id", utterance_id)
            for key in ("source", "translated_source", "translation", "secondary_translation"):
                group[key] = _join_fragment(group.get(key, ""), payload[key])
                payload[key] = group[key]
            payload["is_final"] = last
        if getattr(self.config, "remove_trailing_period", False):
            for key in ("source", "translated_source", "translation", "secondary_translation"):
                payload[key] = self._strip_trailing_period(payload[key])
        if payload["is_final"]:
            self._recent_utterances.append(payload)
            self._record_transcript_final(payload)
        await self._broadcast(payload)
        await self._broadcast(self.get_status_payload())
