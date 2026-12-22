"""Shared base for the realtime recognition sessions (Soniox, Gemini).

Everything provider-neutral lives here: lifecycle (start/stop/pause/resume),
audio capture and devices, token helpers, OSC text selection and live
preview, LLM refine/translate plumbing, and the stream rollover / silence
sleep helpers driven by stream_session_runtime.run_stream_session.

Subclasses set PROVIDER_NAME / CONFIG_PREFIX / CLIENT_MODULE / CHUNK_SIZE and
implement the provider hooks (_open_stream_state, _process_stream_response,
_run_session, _close_ws, _request_stream_finalize,
_warmup_response_ends_stream, _two_way_pair) plus their own segmentation.
"""

import asyncio
import importlib
import inspect
import json
import logging
import threading
import time
import uuid
from collections.abc import Sequence
from typing import Optional, Tuple

from websockets import ConnectionClosed, ConnectionClosedOK

import realtime_subtitle.core.config as config
import realtime_subtitle.core.timed_notifications as timed_notifications
from realtime_subtitle.core.config import (
    FFMPEG_PATH,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_REFINE_CONTEXT_MIN_COUNT,
    LLM_REFINE_DEFAULT_MODE,
    LLM_REQUEST_HEADERS,
    LLM_REQUEST_JSON,
    MICROPHONE_DEVICE_ID,
    MUTE_MIC_WHEN_VRCHAT_SELF_MUTED,
    OSC_SEND_TEXT_MODE,
    OUTPUT_DEVICE_ID,
    ROLLOVER_VAD_THRESHOLD,
    SLEEP_IDLE_SECONDS,
    SLEEP_PRE_ROLL_SECONDS,
    SLEEP_SPEECH_GRACE_SECONDS,
    SLEEP_SPEECH_WINDOW_SECONDS,
    SLEEP_VAD_THRESHOLD,
    SLEEP_WAKE_SPEECH_SECONDS,
    SLEEP_WAKE_SPEECH_WINDOW_SECONDS,
    SLEEP_WAKE_VAD_THRESHOLD,
    TWITCH_CHANNEL,
    TWITCH_STREAM_QUALITY,
    USE_TWITCH_AUDIO_STREAM,
    get_llm_api_key,
    normalize_language_code,
)
from realtime_subtitle.audio.audio_capture import AudioStreamer
import realtime_subtitle.audio.audio_preferences as audio_preferences
from realtime_subtitle.audio.audio_router import AudioSendRouter
from realtime_subtitle.hosted.hosted_llm import HostedLlmTransport
from realtime_subtitle.llm.llm_client import LlmConfig, chat_completion
from realtime_subtitle.outputs.osc_manager import osc_manager
from realtime_subtitle.sessions.stream_session_runtime import (
    RealtimeSilenceSender,
    StreamRuntimeSettings,
    StreamSessionHooks,
    StreamState,
    STREAM_ROLLOVER_AUDIO_BUFFER_CHUNKS,
    STREAM_ROLLOVER_FINALIZE_TIMEOUT_SECONDS,
    STREAM_ROLLOVER_FORCE_GUARD_SECONDS,
    STREAM_ROLLOVER_NEAR_LIMIT_RATIO,
    STREAM_ROLLOVER_RECV_TIMEOUT_SECONDS,
    STREAM_ROLLOVER_SILENCE_HOLD_SECONDS,
    STREAM_ROLLOVER_SWITCH_PATIENCE_SECONDS,
    STREAM_ROLLOVER_WARMUP_DRAIN_LIMIT,
    normalize_east_asian_translation_spacing,
    run_stream_session,
)
import realtime_subtitle.llm.llm_refine as llm_refine
import realtime_subtitle.text.sentence_segmentation as sentence_segmentation

# Aliases kept so the moved method bodies read exactly as before.
_StreamState = StreamState
_RealtimeSilenceSender = RealtimeSilenceSender

# IPC server (VRChat companion etc.); injected by server.py.
ipc_server = None

logger = logging.getLogger(__name__)

LLM_REFINE_MODES = ("off", "refine", "translate")

# Soniox control markers, also synthesized by the Gemini adapter.
INTERNAL_TOKEN_TEXTS = {"<end>", "<fin>"}


class RealtimeSessionBase:
    """Provider-neutral realtime session; see the module docstring."""

    PROVIDER_NAME = "Realtime"
    # Config key prefix for SLEEP_ON_SILENCE / USES_TEMP_API_KEY / TEMP_KEY_URL.
    CONFIG_PREFIX = ""
    # Module whose get_api_key() mints a fresh temporary key at rollover.
    CLIENT_MODULE = ""
    # Audio samples per captured chunk (16 kHz).
    CHUNK_SIZE = 1600
    # Whether the live OSC preview is kept per speaker.
    OSC_PREVIEW_BY_SPEAKER = False
    # Only the Qwen ASR + LLM path uses Yakutan's translation terminology.
    TERMINOLOGY_ENABLED = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def __init__(self, logger, broadcast_callback):
        self.stop_event = None
        self.thread = None
        self.last_sent_count = 0
        self.logger = logger
        self.broadcast_callback = broadcast_callback
        self.is_paused = False  # 暂停状态标志
        self.ws = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.api_key: Optional[str] = None
        self.audio_format: Optional[str] = None
        self.translation: Optional[str] = None
        self.translation_target_lang: str = "en"
        self.relay_run_id: Optional[str] = None
        self._relay_session_active = False
        self._active_relay_session_id: Optional[str] = None
        self._active_relay_billing_factor: float = 1.0
        self.last_disconnect_payload: Optional[dict] = None
        self.sample_rate = 16000
        self.chunk_size = self.CHUNK_SIZE
        self.audio_source = "twitch" if USE_TWITCH_AUDIO_STREAM else "system"
        self.microphone_device_id = str(MICROPHONE_DEVICE_ID or "").strip()
        self.output_device_id = str(OUTPUT_DEVICE_ID or "").strip()
        self.audio_streamer: Optional[object] = None
        self.audio_lock = threading.Lock()
        self._audio_capture_settings = audio_preferences.load()
        if not USE_TWITCH_AUDIO_STREAM:
            self.audio_source = audio_preferences.source(self._audio_capture_settings)
            self.microphone_device_id = self._audio_capture_settings["microphone_device_id"]
            self.output_device_id = self._audio_capture_settings["output_device_id"]
        self._stream_close_lock = threading.Lock()
        self._vrchat_pack_enabled = True
        self._vrchat_self_muted = bool(
            MUTE_MIC_WHEN_VRCHAT_SELF_MUTED
            and getattr(osc_manager, "is_vrchat_connected", lambda: False)()
            and getattr(osc_manager, "get_last_mute_value", lambda: False)()
        )
        self.osc_translation_enabled = False
        # Display sentence buffer per speaker: feeds line-break decisions only.
        self._sentence_buffers: dict[str, dict] = {}
        self._pending_boundaries = sentence_segmentation.PendingBoundaryState()
        self._llm_sentence_session_id = f"llm-{time.time_ns()}"
        self._llm_sentence_counter = 0
        self._osc_live_last_text_by_speaker: dict[str, str] = {}
        self._refine_context_history: list[dict] = []
        self._llm_context_cycle_count = int(LLM_REFINE_CONTEXT_MIN_COUNT)
        default_mode = str(LLM_REFINE_DEFAULT_MODE or "").strip().lower()
        if default_mode not in LLM_REFINE_MODES:
            default_mode = "refine"
        self._llm_refine_mode = default_mode
        self._osc_send_text_mode = str(OSC_SEND_TEXT_MODE or "smart").strip().lower()
        # 准确 (accurate) mode: the provider runs STT-only and the LLM does the
        # translation, so its built-in translation is suppressed. Gemini always
        # translates, so the flag stays False there.
        self._suppress_soniox_translation = False
        # Hosted (relay) LLM transport: LLM calls ride the STT relay socket.
        self._hosted_llm = HostedLlmTransport()
        self._hosted_llm.on_llm_cost = self._on_hosted_llm_cost
        self._hosted_llm.on_disabled = self._on_hosted_llm_disabled

        try:
            from realtime_subtitle.core.config import TRANSLATION_TARGET_LANG
            self.translation_target_lang = str(TRANSLATION_TARGET_LANG)
        except Exception:
            self.translation_target_lang = "en"

        if MUTE_MIC_WHEN_VRCHAT_SELF_MUTED:
            osc_manager.set_mute_callback(self._handle_vrchat_mute_self)

        self._ipc_lock = threading.Lock()
        self._ipc_ongoing_text = ""
        self._ipc_pending_finals: list[str] = []
        self._has_active_listen_non_final = False
        self.transcript_recorder = None
        self.feature_usage = None
        self._run_start_monotonic = time.monotonic()
        self._transcript_has_opened_stream = False
        self._preserve_transcript_run_once = False
        self._preserve_usage_protection_once = False

    def set_transcript_recorder(self, recorder) -> None:
        self.transcript_recorder = recorder

    def set_feature_usage_reporter(self, reporter) -> None:
        self.feature_usage = reporter

    def mark_preserve_transcript_run_once(self) -> None:
        self._preserve_transcript_run_once = True
        self._preserve_usage_protection_once = True

    def _consume_preserve_transcript_run(self) -> bool:
        preserve = bool(self._preserve_transcript_run_once)
        self._preserve_transcript_run_once = False
        return preserve

    def _consume_preserve_usage_protection(self) -> bool:
        preserve = bool(self._preserve_usage_protection_once)
        self._preserve_usage_protection_once = False
        return preserve

    def _begin_transcript_run(self) -> None:
        recorder = getattr(self, "transcript_recorder", None)
        if recorder is not None:
            recorder.begin_run()

    def _continue_transcript_run(self) -> None:
        recorder = getattr(self, "transcript_recorder", None)
        if recorder is not None:
            recorder.continue_run()

    def _end_transcript_run(self) -> None:
        recorder = getattr(self, "transcript_recorder", None)
        if recorder is not None:
            recorder.end_run()

    def _record_transcript_sentence(
        self,
        sentence_id: str | None,
        start_ms: int,
        end_ms: int,
        original: str,
        source_language: str = "",
        translation: str = "",
    ) -> None:
        recorder = getattr(self, "transcript_recorder", None)
        if recorder is None or not sentence_id:
            return
        recorder.record_sentence(
            sentence_id,
            start_ms,
            end_ms,
            original,
            source_language=source_language,
            translation=translation,
        )

    def _update_transcript_translation(self, sentence_id: str | None, translation: str) -> None:
        recorder = getattr(self, "transcript_recorder", None)
        if recorder is None or not sentence_id:
            return
        recorder.update_translation(sentence_id, translation)

    def _retract_transcript_sentence(self, sentence_id: str | None) -> None:
        recorder = getattr(self, "transcript_recorder", None)
        if recorder is None or not sentence_id:
            return
        recorder.retract_sentence(sentence_id)

    def _extract_wall_timing_ms(
        self,
        original_tokens: list[dict],
        *,
        finalized_at: float | None = None,
    ) -> tuple[int, int]:
        now = time.monotonic() if finalized_at is None else finalized_at
        run_start = getattr(self, "_run_start_monotonic", now)
        seen_times = [
            float(t["_seen_at"])
            for t in (original_tokens or [])
            if isinstance(t, dict) and isinstance(t.get("_seen_at"), (int, float))
        ]
        if seen_times:
            start_at = min(seen_times)
            end_at = max(max(seen_times), now)
        else:
            start_at = now
            end_at = now
        start_ms = max(0, int(round((start_at - run_start) * 1000)))
        end_ms = max(start_ms, int(round((end_at - run_start) * 1000)))
        return start_ms, end_ms

    def _clear_segmentation_state(self) -> None:
        """Drop all in-flight sentence/line-break state (start and stop)."""
        self._sentence_buffers.clear()
        self._pending_boundaries.clear()

    def _reset_run_state(self) -> None:
        """Provider-specific per-run state reset at start()."""

    def start(
        self,
        api_key: Optional[str],
        audio_format: str,
        translation: str,
        loop: asyncio.AbstractEventLoop,
        translation_target_lang: Optional[str] = None,
    ):
        """启动新的识别会话"""
        thread = self.thread
        if thread is not None and thread.is_alive():
            print(f"⚠️  {self.PROVIDER_NAME} session already running, start request ignored")
            return False

        if not api_key:
            print(f"❌ Cannot start {self.PROVIDER_NAME} session: API key is missing.")
            self.api_key = None # Clear any previous invalid key
            return False

        self.last_sent_count = 0
        self.is_paused = False
        self.last_disconnect_payload = None
        self.api_key = api_key
        self.audio_format = audio_format
        self.translation = translation
        self.loop = loop
        self._clear_segmentation_state()
        self._llm_sentence_session_id = f"llm-{time.time_ns()}"
        self._llm_sentence_counter = 0
        # One id for this whole run. Silence sleep and stream rollover each open
        # a fresh relay stream underneath; without this the server counts them as
        # separate short sessions.
        self.relay_run_id = uuid.uuid4().hex
        self._refine_context_history.clear()
        self._llm_context_cycle_count = int(LLM_REFINE_CONTEXT_MIN_COUNT)
        if not self._consume_preserve_transcript_run():
            self._run_start_monotonic = time.monotonic()
            self._transcript_has_opened_stream = False
            self._begin_transcript_run()
        else:
            self._continue_transcript_run()
        self._reset_run_state()
        self._reset_osc_live_state()

        self._ensure_vrchat_mute_listener()

        if translation_target_lang is not None:
            self.set_translation_target_lang(translation_target_lang)
        if hasattr(osc_manager, "clear_others_history"):
            osc_manager.clear_others_history()
        else:
            osc_manager.clear_history()

        # 初始化日志文件（如果启用且还没有创建）
        if self.logger.enabled and self.logger.log_file is None:
            self.logger.init_log_file()

        run_stop_event = threading.Event()
        with self._stream_close_lock:
            self.stop_event = run_stop_event
        self.thread = threading.Thread(
            target=self._run_session,
            args=(api_key, audio_format, translation, self.translation_target_lang, loop),
            kwargs={"stop_event": run_stop_event},
            daemon=True,
        )
        self.thread.start()
        return True

    def _run_session(
        self,
        api_key: str,
        audio_format: str,
        translation: str,
        translation_target_lang: str,
        loop: asyncio.AbstractEventLoop,
        stop_event: Optional[threading.Event] = None,
    ) -> None:
        """Session thread body: the shared stream lifecycle (rollover, silence
        sleep) of stream_session_runtime, wired to this provider's hooks."""
        prefix = self.PROVIDER_NAME.lower()
        settings = StreamRuntimeSettings(
            provider_name=self.PROVIDER_NAME,
            key_thread_prefix=f"{prefix}-key",
            finalize_thread_prefix=f"{prefix}-finalize-",
            recv_timeout_seconds=STREAM_ROLLOVER_RECV_TIMEOUT_SECONDS,
            audio_buffer_chunks=STREAM_ROLLOVER_AUDIO_BUFFER_CHUNKS,
            silence_hold_seconds=STREAM_ROLLOVER_SILENCE_HOLD_SECONDS,
            rollover_vad_threshold=ROLLOVER_VAD_THRESHOLD,
            sleep_idle_seconds=float(SLEEP_IDLE_SECONDS),
            sleep_pre_roll_seconds=SLEEP_PRE_ROLL_SECONDS,
            sleep_speech_grace_seconds=SLEEP_SPEECH_GRACE_SECONDS,
            sleep_speech_window_seconds=SLEEP_SPEECH_WINDOW_SECONDS,
            sleep_vad_threshold=SLEEP_VAD_THRESHOLD,
            sleep_wake_speech_seconds=SLEEP_WAKE_SPEECH_SECONDS,
            sleep_wake_speech_window_seconds=SLEEP_WAKE_SPEECH_WINDOW_SECONDS,
            sleep_wake_vad_threshold=SLEEP_WAKE_VAD_THRESHOLD,
        )
        hooks = StreamSessionHooks(
            open_stream=self._open_stream_state,
            close_stream=self._close_stream_state,
            process_response=self._process_stream_response,
            adjust_receive_timeout=self._adjust_receive_timeout,
            on_receive_timeout=self._on_receive_timeout,
            should_rollover_finished=self._should_rollover_finished,
            finished_rollover_description=self._finished_rollover_description,
        )
        run_stream_session(
            self,
            api_key,
            audio_format,
            translation,
            translation_target_lang,
            loop,
            settings=settings,
            hooks=hooks,
            audio_router_factory=self._audio_router_factory(),
            stop_event=stop_event,
        )

    def stop(self):
        """停止当前会话"""
        self._relay_session_active = False
        self.last_disconnect_payload = None
        with self._stream_close_lock:
            if self.stop_event:
                self.stop_event.set()

        self._stop_audio_streamer()

        with self._stream_close_lock:
            if self.ws:
                self._detach_relay_feature_usage(self.ws)
                try:
                    # The one close the user actually asked for: a short session
                    # tagged this way is a deliberate stop, not a failure.
                    self._close_ws(self.ws, "user_stop")
                except Exception as close_error:
                    print(f"⚠️  Error while closing {self.PROVIDER_NAME} connection: {close_error}")
                finally:
                    self.ws = None

        thread = self.thread

        if thread and thread.is_alive():
            thread.join(timeout=3.0)
            if thread.is_alive():
                print(f"⚠️  {self.PROVIDER_NAME} session thread did not terminate within timeout")

        # Only forget the thread we joined: a concurrent start() may already
        # have replaced it, and clearing that one would orphan a live stream.
        if thread and not thread.is_alive() and self.thread is thread:
            self.thread = None

        if self.thread is None:
            with self._stream_close_lock:
                if self.thread is None:
                    self.stop_event = None
            if hasattr(osc_manager, "clear_others_history"):
                osc_manager.clear_others_history()
            else:
                osc_manager.clear_history()
            self._clear_segmentation_state()
            self._reset_osc_live_state()
            with self._ipc_lock:
                self._ipc_ongoing_text = ""
                self._ipc_pending_finals.clear()
            self._has_active_listen_non_final = False
        self._end_transcript_run()
        self._on_session_stopped(preserve_run=bool(self._preserve_usage_protection_once))

    def pause(self):
        """暂停识别"""
        self._preserve_usage_protection_once = False
        if self.is_paused:
            self._on_session_stopped(preserve_run=False)
            print("Pause requested but session already paused")
            return False

        self.is_paused = True
        print("⏸️  Recognition paused (connection closing)")
        self.stop()
        return True

    def resume(self, api_key: Optional[str] = None, audio_format: Optional[str] = None,
               translation: Optional[str] = None, loop: Optional[asyncio.AbstractEventLoop] = None,
               translation_target_lang: Optional[str] = None):
        """恢复识别"""
        if not self.is_paused:
            print("Resume requested but session is not paused")
            return False

        if api_key:
            self.api_key = api_key
        if audio_format:
            self.audio_format = audio_format
        if translation:
            self.translation = translation
        if loop:
            self.loop = loop

        if translation_target_lang is not None:
            ok, message = self.set_translation_target_lang(translation_target_lang)
            if not ok:
                print(f"⚠️  {message}")

        if not all([self.api_key, self.audio_format, self.translation, self.loop]):
            print("❌ Cannot resume: missing session configuration")
            return False

        started = self.start(
            self.api_key,
            self.audio_format,
            self.translation,
            self.loop,
            translation_target_lang=self.translation_target_lang,
        )
        if started:
            print("▶️  Recognition resumed (new connection)")
        return started

    def update_ipc_message(self, text: str, ongoing: bool) -> None:
        safe_text = (text or "").strip()
        if not safe_text:
            return
        with self._ipc_lock:
            if ongoing:
                self._ipc_ongoing_text = safe_text
            else:
                self._ipc_pending_finals.append(safe_text)
                self._ipc_ongoing_text = ""
        self._flush_ipc_update(ongoing=ongoing)

    def _flush_ipc_update(self, *, ongoing: bool) -> None:
        """Immediately push IPC subtitle updates when an event loop is live."""
        loop = getattr(self, "loop", None)
        callback = getattr(self, "broadcast_callback", None)
        if loop is None or loop.is_closed() or not callable(callback):
            return
        has_listen_non_final = bool(getattr(self, "_has_active_listen_non_final", False))
        if not ongoing:
            with self._ipc_lock:
                pending_finals = list(self._ipc_pending_finals)
                self._ipc_pending_finals.clear()
            if not pending_finals:
                return
            payload: dict = {
                "type": "update",
                "final_tokens": [
                    self._minify_token({
                        "text": item,
                        "speaker": "0",
                        "translation_status": "original",
                        "is_final": True,
                    }, is_final=True)
                    for item in pending_finals
                ],
            }
            if not has_listen_non_final:
                payload["non_final_tokens"] = []
        else:
            if has_listen_non_final:
                return
            with self._ipc_lock:
                ongoing_text = self._ipc_ongoing_text
            if not ongoing_text:
                return
            payload = {
                "type": "update",
                "non_final_tokens": [
                    self._minify_token({
                        "text": ongoing_text,
                        "speaker": "0",
                        "translation_status": "original",
                        "is_final": False,
                    }, is_final=False)
                ],
            }
        coro = callback(payload)
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is loop:
            loop.create_task(coro)
        else:
            asyncio.run_coroutine_threadsafe(coro, loop)

    def get_translation_target_lang(self) -> str:
        return str(self.translation_target_lang or "en")

    # ------------------------------------------------------------------
    # Provider hooks
    # ------------------------------------------------------------------

    def _audio_router_factory(self):
        """The AudioSendRouter class, resolved in the provider module at call
        time (tests patch it there)."""
        raise NotImplementedError

    def _adjust_receive_timeout(self, receive_timeout: float | None) -> float | None:
        """Shorten the stream receive timeout (e.g. to wake at a deadline)."""
        return receive_timeout

    def _on_receive_timeout(self) -> None:
        """Called when a receive times out with nothing to process."""

    def _should_rollover_finished(self, reason: str, started_at, rollover_seconds) -> bool:
        """Whether a finished stream should roll over instead of ending."""
        return self._stream_is_near_rollover_limit(started_at, rollover_seconds)

    def _finished_rollover_description(self, reason: str) -> str:
        return "near configured duration"

    def _close_ws(self, ws, reason: str) -> None:
        """Close a provider WebSocket with a short reason tag."""
        raise NotImplementedError

    def _request_stream_finalize(self, ws) -> None:
        """Ask the provider to finalize pending tokens (before rollover)."""
        raise NotImplementedError

    def _warmup_response_ends_stream(self, stream: StreamState, res) -> bool:
        """Whether a response read while draining a warmup stream ends it."""
        raise NotImplementedError

    def _two_way_pair(self) -> tuple[str, str]:
        """The configured two-way language pair (un-normalized)."""
        raise NotImplementedError

    def _live_osc_preview_suppressed(self) -> bool:
        """Whether there is no live translation to preview over OSC."""
        return False

    def _on_llm_refine_mode_changed(self, mode: str) -> None:
        """React to a new LLM refine mode (after it is stored)."""

    def _on_stream_became_active(self) -> None:
        """Called when the active provider stream opens or wakes from silence sleep."""

    def _on_stream_became_inactive(self) -> None:
        """Called when the active provider stream sleeps or exits."""

    def _on_session_stopped(self, *, preserve_run: bool = False) -> None:
        """Called at the end of stop() to reset or freeze per-session trackers."""

    def _check_usage_limit(self, loop: asyncio.AbstractEventLoop) -> bool:
        """Return True when a provider usage limit triggered an auto-pause."""
        return False

    # ------------------------------------------------------------------
    # Audio capture and devices
    # ------------------------------------------------------------------

    def get_audio_source(self) -> str:
        """返回当前配置的音频源"""
        with self.audio_lock:
            return self.audio_source

    def get_audio_capture_settings(self):
        with self.audio_lock:
            settings = dict(self._audio_capture_settings)
            if settings["desktop_mode"] == "window" and self.audio_streamer and hasattr(self.audio_streamer, "get_window"):
                settings["window"] = self.audio_streamer.get_window()
                self._audio_capture_settings["window"] = settings["window"]
            settings.update(desktop_enabled=self.audio_source in ("system", "mix"),
                            microphone_enabled=self.audio_source in ("microphone", "mix"),
                            output_device_id=self.output_device_id,
                            microphone_device_id=self.microphone_device_id)
            return settings

    def set_audio_capture_settings(self, value, *, persist=False, validate_window=True):
        if USE_TWITCH_AUDIO_STREAM:
            return False, "Twitch streaming mode is enabled; audio source switching is disabled."
        try:
            settings = audio_preferences.normalize(value, validate_window=validate_window)
            if persist:
                audio_preferences.save(settings)
        except (ValueError, OSError) as error:
            return False, str(error)
        with self.audio_lock:
            self._audio_capture_settings = settings
            self.audio_source = audio_preferences.source(settings)
            self.microphone_device_id = settings["microphone_device_id"]
            self.output_device_id = settings["output_device_id"]
            if self.audio_streamer:
                self.audio_streamer.configure_capture(settings)
        self._sync_vrchat_mic_mute_state()
        self._ensure_vrchat_mute_listener()
        return True, "Audio capture settings applied"

    def set_audio_source(self, source: str) -> Tuple[bool, str]:
        """切换音频源。

        返回 (是否成功, 描述信息)
        """
        if USE_TWITCH_AUDIO_STREAM:
            return False, "Twitch streaming mode is enabled; audio source switching is disabled."

        if source not in ("system", "microphone", "mix"):
            return False, "Invalid audio source (expected 'system', 'microphone' or 'mix')."

        with self.audio_lock:
            previous_source = self.audio_source
            self.audio_source = source
            streamer = self.audio_streamer

        if streamer:
            try:
                changed = streamer.set_source(source)
                if changed:
                    print(f"🎚️  Audio source switched from '{previous_source}' to '{source}'")
                if changed:
                    return True, f"Audio source switched to '{source}'."
                return True, f"Audio source already set to '{source}'."
            except ValueError as error:
                return False, str(error)

        if source != previous_source:
            print(f"🎚️  Audio source set to '{source}' (will apply on next session)")

        return True, f"Audio source saved as '{source}'. The change will apply when a session is active."

    def get_microphone_device_id(self) -> str:
        with self.audio_lock:
            if self.audio_streamer and hasattr(self.audio_streamer, "get_microphone_device_id"):
                self.microphone_device_id = self.audio_streamer.get_microphone_device_id()
            return str(self.microphone_device_id or "")

    def set_microphone_device_id(self, device_id: str) -> Tuple[bool, str]:
        """Set the microphone device used by microphone and mixed capture."""
        if USE_TWITCH_AUDIO_STREAM:
            return False, "Twitch streaming mode is enabled; microphone device switching is disabled."

        next_id = str(device_id or "").strip()
        with self.audio_lock:
            previous_id = self.microphone_device_id
            self.microphone_device_id = next_id
            streamer = self.audio_streamer

        if streamer and hasattr(streamer, "set_microphone_device_id"):
            changed = bool(streamer.set_microphone_device_id(next_id))
            if changed:
                print("🎙️  Microphone device switched")
                return True, "Microphone device switched."
            return True, "Microphone device already selected."

        if next_id != previous_id:
            print("🎙️  Microphone device saved (will apply on next session)")
        return True, "Microphone device saved. The change will apply when a session is active."

    def get_output_device_id(self) -> str:
        with self.audio_lock:
            if self.audio_streamer and hasattr(self.audio_streamer, "get_output_device_id"):
                self.output_device_id = self.audio_streamer.get_output_device_id()
            return str(self.output_device_id or "")

    def set_output_device_id(self, device_id: str) -> Tuple[bool, str]:
        if USE_TWITCH_AUDIO_STREAM:
            return False, "Twitch streaming mode is enabled; output device switching is disabled."
        next_id = str(device_id or "").strip()
        with self.audio_lock:
            self.output_device_id = next_id
            streamer = self.audio_streamer
        changed = bool(streamer.set_output_device_id(next_id)) if streamer and hasattr(streamer, "set_output_device_id") else False
        return True, "Output device switched." if changed else "Output device saved."

    def _start_audio_streamer(self, ws) -> None:
        with self.audio_lock:
            existing_streamer = self.audio_streamer
            self.audio_streamer = None

        if existing_streamer:
            existing_streamer.stop()

        if USE_TWITCH_AUDIO_STREAM:
            from realtime_subtitle.audio.twitch_audio_streamer import TwitchAudioStreamer

            streamer = TwitchAudioStreamer(
                ws,
                channel=TWITCH_CHANNEL,
                quality=TWITCH_STREAM_QUALITY,
                ffmpeg_path=FFMPEG_PATH,
                sample_rate=self.sample_rate,
                chunk_size=self.chunk_size,
            )
        else:
            effective_mute_follow = self._effective_mute_mic_when_vrchat_muted()
            streamer = AudioStreamer(
                ws,
                initial_source=self.get_audio_source(),
                sample_rate=self.sample_rate,
                chunk_size=self.chunk_size,
                mute_mic_when_vrchat_muted=effective_mute_follow,
                microphone_device_id=self.get_microphone_device_id(),
                output_device_id=self.get_output_device_id(),
                desktop_mode=self._audio_capture_settings["desktop_mode"],
                window=self._audio_capture_settings["window"],
            )
            streamer.set_vrchat_mic_muted(bool(self._vrchat_self_muted) if effective_mute_follow else False)

        with self.audio_lock:
            if not USE_TWITCH_AUDIO_STREAM:
                # An Apply can arrive while the replacement recorder is being
                # constructed. Install the latest complete selection atomically.
                latest = dict(self._audio_capture_settings)
                latest.update(desktop_enabled=self.audio_source in ("system", "mix"),
                              microphone_enabled=self.audio_source in ("microphone", "mix"),
                              output_device_id=self.output_device_id,
                              microphone_device_id=self.microphone_device_id)
                streamer.configure_capture(latest)
                effective_mute_follow = self._effective_mute_mic_when_vrchat_muted()
                if hasattr(streamer, "set_mute_mic_when_vrchat_muted"):
                    streamer.set_mute_mic_when_vrchat_muted(effective_mute_follow)
                if hasattr(streamer, "set_vrchat_mic_muted"):
                    streamer.set_vrchat_mic_muted(bool(self._vrchat_self_muted) if effective_mute_follow else False)
            self.audio_streamer = streamer

        streamer.start()

    def _record_star_usage(self, *, local_model=False):
        if self.is_paused or time.monotonic() < getattr(self, "_next_star_usage_check", 0):
            return
        self._next_star_usage_check = time.monotonic() + 60
        try:
            timed_notifications.record_usage(
                relay_mode=bool(config.RELAY_MODE), local_model=local_model,
            )
        except OSError:
            logger.warning("Failed to record Star reminder usage", exc_info=True)

    def _stop_audio_streamer(self) -> None:
        with self.audio_lock:
            streamer = self.audio_streamer
            self.audio_streamer = None

        if streamer:
            streamer.stop()

    def set_vrchat_pack_enabled(self, enabled: bool) -> None:
        self._vrchat_pack_enabled = bool(enabled)
        if not self._vrchat_pack_enabled:
            if hasattr(osc_manager, "cancel_pending"):
                osc_manager.cancel_pending()
            if hasattr(osc_manager, "clear_others_history"):
                osc_manager.clear_others_history()
            else:
                osc_manager.clear_history()
            self._reset_osc_live_state()
        self._sync_vrchat_mic_mute_state()
        if self._vrchat_pack_enabled:
            self._ensure_vrchat_mute_listener()

    def _effective_mute_mic_when_vrchat_muted(self) -> bool:
        settings = getattr(self, "_audio_capture_settings", None) or {}
        follow = bool(settings.get("follow_vrchat_mic_mute", False))
        vrchat_pack = bool(getattr(self, "_vrchat_pack_enabled", True))
        return bool(MUTE_MIC_WHEN_VRCHAT_SELF_MUTED) and vrchat_pack and follow

    def _stream_purpose(self) -> str:
        """Report 'listen' when the VRChat pack separates Listen/Speak, else 'general'."""
        return "listen" if getattr(self, "_vrchat_pack_enabled", True) else "general"

    def _sync_vrchat_mic_mute_state(self) -> None:
        effective = self._effective_mute_mic_when_vrchat_muted()
        with self.audio_lock:
            streamer = self.audio_streamer
        if streamer is not None:
            if hasattr(streamer, "set_mute_mic_when_vrchat_muted"):
                streamer.set_mute_mic_when_vrchat_muted(effective)
            if hasattr(streamer, "set_vrchat_mic_muted"):
                streamer.set_vrchat_mic_muted(bool(self._vrchat_self_muted) if effective else False)

    def _ensure_vrchat_mute_listener(self) -> None:
        if not MUTE_MIC_WHEN_VRCHAT_SELF_MUTED or USE_TWITCH_AUDIO_STREAM:
            return
        if not getattr(self, "_vrchat_pack_enabled", True):
            return
        loop = getattr(self, "loop", None)
        if not isinstance(loop, asyncio.AbstractEventLoop) or loop.is_closed():
            return
        try:
            if hasattr(osc_manager, "set_mute_callback"):
                osc_manager.set_mute_callback(self._handle_vrchat_mute_self)
            asyncio.run_coroutine_threadsafe(osc_manager.start_server(app_name="RealtimeSubtitle"), loop)
        except Exception as error:
            print(f"⚠️  Failed to start OSC listener for MuteSelf: {error}")

    def _handle_vrchat_mute_self(self, mute_value) -> None:
        muted = bool(mute_value)
        self._vrchat_self_muted = muted

        with self.audio_lock:
            streamer = self.audio_streamer

        if streamer and hasattr(streamer, "set_vrchat_mic_muted"):
            try:
                effective = self._effective_mute_mic_when_vrchat_muted()
                streamer.set_vrchat_mic_muted(muted if effective else False)
            except Exception as error:
                print(f"⚠️  Failed to update microphone mute state from OSC: {error}")

    # ------------------------------------------------------------------
    # Tokens, languages and sentence helpers
    # ------------------------------------------------------------------

    def _is_internal_token(self, token_or_text) -> bool:
        if isinstance(token_or_text, dict):
            text = token_or_text.get("text")
        else:
            text = token_or_text
        return text in INTERNAL_TOKEN_TEXTS

    @staticmethod
    def _token_speaker(token: dict) -> str | None:
        """The token's speaker label, or None when the provider sent none."""
        speaker = token.get("speaker")
        return str(speaker) if (speaker is not None and speaker != "") else None

    def _last_token_speaker(self, tokens: list[dict], where=None) -> str | None:
        """Speaker of the last token (matching `where`, if given) that has one."""
        for token in reversed(tokens):
            if where is not None and not where(token):
                continue
            speaker = self._token_speaker(token)
            if speaker:
                return speaker
        return None

    def _any_buffered_speaker(self) -> str | None:
        """Fallback speaker: the first one with an open display sentence."""
        return next(iter(self._sentence_buffers.keys()), None)

    def _make_separator_token(self, separator_type: str) -> dict:
        return {
            "is_separator": True,
            "is_final": True,
            "separator_type": separator_type,
        }

    def _minify_token(self, token: dict, *, is_final: Optional[bool] = None) -> dict:
        """将 token 精简为前端需要的字段以减少带宽。"""
        if token.get("is_separator"):
            return {
                "is_separator": True,
                "is_final": True,
                "separator_type": token.get("separator_type", "translation"),
            }

        value: dict = {
            "text": token.get("text", ""),
            "speaker": token.get("speaker", "?"),
            "translation_status": token.get("translation_status", "original"),
            "language": token.get("language"),
            "source_language": token.get("source_language"),
        }
        llm_sentence_id = token.get("llm_sentence_id")
        if llm_sentence_id:
            value["llm_sentence_id"] = str(llm_sentence_id)
        if is_final is None:
            value["is_final"] = bool(token.get("is_final", False))
        else:
            value["is_final"] = bool(is_final)
        return value

    def _minify_non_final_token(self, token: dict) -> dict:
        value = self._minify_token(token, is_final=False)
        if self._non_final_token_awaits_translation(token):
            value["awaits_translation"] = True
        return value

    def _non_final_token_awaits_translation(self, token: dict) -> bool:
        """Whether a line break after this not-yet-final source token will
        wait for its translation. The frontend then does not predict a break
        there: the final break may never come (see docs/segmentation.md)."""
        return False

    def _join_token_texts(self, tokens: list[dict]) -> str:
        return "".join(
            str(t.get("text", ""))
            for t in (tokens or [])
            if t.get("text") is not None and not self._is_internal_token(t)
        ).strip()

    def _infer_source_language(self, tokens: list[dict]) -> str:
        for token in reversed(tokens or []):
            source_language = normalize_language_code(token.get("source_language") or "")
            if source_language:
                return source_language
            language = normalize_language_code(token.get("language") or "")
            if language:
                return language
        return ""

    def _two_way_partner_lang(self, lang: str) -> str:
        """Return the other language in the two-way pair, or '' if unknown."""
        code = normalize_language_code(lang or "")
        pair = self._two_way_pair()
        l1 = normalize_language_code(pair[0])
        l2 = normalize_language_code(pair[1])
        if not (l1 and l2):
            return ""
        if code == l1:
            return l2
        if code == l2:
            return l1
        return ""

    def _osc_translation_language_for_comparison(self, source_tokens: list[dict]) -> str:
        """
        Language code used for smart OSC / finalize: "recognition language == this ⇒ use source
        when there is no translation text".

        - one_way / none / etc.: fixed session translation target (TRANSLATION_TARGET_LANG).
        - two_way: per-utterance target is the partner of the detected source within
          TARGET_LANG_1/TARGET_LANG_2; if source is outside the pair, use the primary language.
        """
        mode = (self.translation or "").strip().lower()
        t_sess = normalize_language_code(self.get_translation_target_lang())

        if mode != "two_way":
            return t_sess

        pair = self._two_way_pair()
        l1 = normalize_language_code(pair[0])
        l2 = normalize_language_code(pair[1])
        fallback = l1 or t_sess

        source_lang = self._infer_source_language(source_tokens)
        if not (l1 and l2) or not source_lang:
            return fallback
        partner = self._two_way_partner_lang(source_lang)
        return partner or fallback

    def _expects_translation_stream(self, source_tokens: list[dict]) -> bool:
        """Whether the provider will stream a translation for this source text.

        When it will not, the source itself drives line breaks (and, for
        Soniox, semantic pairing): same-language speech has no translation."""
        return not self._can_use_source_as_translation(source_tokens)

    def _can_use_source_as_translation(self, source_tokens: list[dict]) -> bool:
        mode = (self.translation or "").strip().lower()
        # In two-way translation mode, speech is translated bidirectionally between the two languages.
        # Source text must never be treated as translation output.
        if mode == "two_way":
            return False

        source_lang = self._infer_source_language(source_tokens)
        if not source_lang:
            return False

        t_sess = normalize_language_code(self.get_translation_target_lang())
        return bool(t_sess and source_lang == t_sess)

    def _is_sentence_ending_punctuation(self, text: str) -> bool:
        """检测是否为句末标点"""
        return sentence_segmentation.is_sentence_ending_punctuation(text)

    def _is_sentence_ender_at(self, value: str, index: int) -> bool:
        return sentence_segmentation.is_sentence_ender_at(value, index)

    def _split_into_sentence_lines(self, text: str) -> list[str]:
        """Split in-progress text into per-sentence lines for the OSC preview,
        e.g. "甲。乙丙！丁" -> ["甲。", "乙丙！", "丁"]. A run of ending punctuation
        stays attached to its sentence; the trailing partial (if any) is the last
        line."""
        return sentence_segmentation.split_into_sentence_lines(text)

    def _sentence_context_text_for_token(self, token: dict) -> str:
        speaker = str(token.get("speaker", "?"))
        buffer = self._sentence_buffers.get(speaker) or {}
        token_text = str(token.get("text") or "")
        if token.get("translation_status") == "translation":
            return f"{self._join_token_texts(buffer.get('translation_tokens') or [])}{token_text}"
        return f"{self._join_token_texts(buffer.get('original_tokens') or [])}{token_text}"

    def _token_text_is_sentence_ending(
        self,
        tokens: list[dict],
        index: int,
        *,
        source_as_output: bool = False,
        lookahead_tokens: Sequence[dict] = (),
    ) -> bool:
        token = tokens[index]
        return self._pending_boundaries.is_token_sentence_ending(
            tokens,
            index,
            context_text=self._sentence_context_text_for_token(token),
            is_internal_token=self._is_internal_token,
            source_as_output=source_as_output,
            lookahead_tokens=lookahead_tokens,
        )

    def _clear_pending_boundaries_for_speaker(self, speaker: str) -> None:
        self._pending_boundaries.clear_speaker(speaker)

    # ------------------------------------------------------------------
    # OSC output and IPC
    # ------------------------------------------------------------------

    def get_osc_translation_enabled(self) -> bool:
        if not getattr(self, "_vrchat_pack_enabled", True):
            return False
        return bool(self.osc_translation_enabled)

    def set_osc_translation_enabled(self, enabled: bool):
        """开启或关闭翻译结果通过 OSC 发送"""
        value = bool(enabled)
        self.osc_translation_enabled = value
        if not value:
            if hasattr(osc_manager, "cancel_pending"):
                osc_manager.cancel_pending()
            if hasattr(osc_manager, "clear_others_history"):
                osc_manager.clear_others_history()
            else:
                osc_manager.clear_history()
            self._reset_osc_live_state()
        
        if ipc_server and hasattr(ipc_server, "broadcast_osc_state"):
            try:
                if callable(getattr(ipc_server, "is_others_sending_osc", None)):
                    asyncio.create_task(ipc_server.broadcast_osc_state())
                else:
                    asyncio.create_task(ipc_server.broadcast_osc_state(value))
            except Exception as e:
                logger.warning("[IPC] Failed to broadcast OSC state: %s", e)

    def _select_osc_text(self, translation_text: str, source_text: str, source_tokens: list[dict]) -> str:
        mode = str(self._osc_send_text_mode or "smart").strip().lower()
        translation_value = normalize_east_asian_translation_spacing((translation_text or "").strip())
        source_value = (source_text or "").strip()

        if (self.translation or "").strip().lower() == "two_way":
            # In two-way translation mode, OSC must always send the translated text.
            return translation_value

        if mode == "translation_only":
            return translation_value
        if mode == "source_only":
            return source_value

        if translation_value:
            return translation_value
        if source_value and self._can_use_source_as_translation(source_tokens):
            return source_value
        return ""

    def _take_ipc_tokens(self) -> tuple[list[dict], list[dict]]:
        """Drain pending IPC messages as speaker-"0" tokens (final, non-final)."""
        ipc_final_tokens = []
        ipc_non_final_tokens = []
        with self._ipc_lock:
            pending_finals = list(self._ipc_pending_finals)
            self._ipc_pending_finals.clear()
            ongoing_text = self._ipc_ongoing_text
        for pending in pending_finals:
            ipc_final_tokens.append(self._minify_token({
                "text": pending,
                "speaker": "0",
                "translation_status": "original",
                "is_final": True,
            }, is_final=True))
        if ongoing_text:
            ipc_non_final_tokens.append(self._minify_token({
                "text": ongoing_text,
                "speaker": "0",
                "translation_status": "original",
                "is_final": False,
            }, is_final=False))
        return ipc_final_tokens, ipc_non_final_tokens

    def _broadcast_token_update(
        self,
        loop: asyncio.AbstractEventLoop,
        outgoing_final_tokens: list[dict],
        separator_tokens: list[dict],
        non_final_tokens: list[dict],
    ) -> bool:
        """Send one "update" frame (IPC messages mixed in as speaker 0) when
        there is anything to show. Returns whether a frame was sent."""
        visible_non_final_tokens = [
            self._minify_non_final_token(t) for t in non_final_tokens if not self._is_internal_token(t)
        ]
        self._has_active_listen_non_final = bool(visible_non_final_tokens)
        ipc_final_tokens, ipc_non_final_tokens = self._take_ipc_tokens()
        if not (outgoing_final_tokens or separator_tokens or non_final_tokens
                or ipc_final_tokens or ipc_non_final_tokens):
            return False
        asyncio.run_coroutine_threadsafe(
            self.broadcast_callback({
                "type": "update",
                "final_tokens": outgoing_final_tokens + [self._minify_token(t) for t in separator_tokens] + ipc_final_tokens,
                "non_final_tokens": visible_non_final_tokens + ipc_non_final_tokens
            }),
            loop
        )
        return True

    def _reset_osc_live_state(self, speaker: Optional[str] = None) -> None:
        live_map = getattr(self, "_osc_live_last_text_by_speaker", None)
        if not isinstance(live_map, dict):
            return
        if speaker is None:
            live_map.clear()
            return
        live_map.pop(str(speaker), None)

    def _maybe_send_live_osc_translation(self, non_final_tokens: list[dict]) -> None:
        """在非 Pure LLM 模式下，实时发送最新翻译（ongoing=True）。"""
        if not self.get_osc_translation_enabled():
            return
        if self._live_osc_preview_suppressed():
            return

        non_final_translation_by_speaker: dict[str, list[str]] = {}
        non_final_original_by_speaker: dict[str, list[dict]] = {}
        for token in non_final_tokens or []:
            text = token.get("text")
            if text is None or self._is_internal_token(text):
                continue
            speaker = str(token.get("speaker", "?"))
            if token.get("translation_status") == "translation":
                non_final_translation_by_speaker.setdefault(speaker, []).append(str(text))
            else:
                non_final_original_by_speaker.setdefault(speaker, []).append(token)

        active_speakers = (
            set(self._sentence_buffers.keys())
            | set(non_final_translation_by_speaker.keys())
            | set(non_final_original_by_speaker.keys())
        )

        for speaker in active_speakers:
            buffer = self._sentence_buffers.get(speaker) or {}
            final_translation_tokens = buffer.get("translation_tokens") or []
            final_original_tokens = buffer.get("original_tokens") or []

            final_translation_text = self._join_token_texts(final_translation_tokens)
            non_final_translation_text = "".join(non_final_translation_by_speaker.get(speaker, []))
            translation_text = f"{final_translation_text}{non_final_translation_text}".strip()

            source_tokens = list(final_original_tokens) + list(non_final_original_by_speaker.get(speaker, []))
            source_text = self._join_token_texts(source_tokens)
            current_text = self._select_osc_text(translation_text, source_text, source_tokens)
            if not current_text:
                continue

            # Speculatively split the in-progress text into per-sentence preview
            # lines so a completed sentence shows on its own line as soon as the
            # period appears. These stay in the unconfirmed preview layer (not
            # recorded to history) and keep updating as the non-final text is
            # revised; only finalize commits a sentence to history.
            preview_lines = self._split_into_sentence_lines(current_text)
            dedup_key = "\n".join(preview_lines)
            if self._osc_live_last_text_by_speaker.get(speaker) == dedup_key:
                continue

            self._osc_live_last_text_by_speaker[speaker] = dedup_key

            try:
                if self.OSC_PREVIEW_BY_SPEAKER:
                    osc_manager.send_preview_messages_with_history(preview_lines, ongoing=True, speaker=speaker)
                else:
                    osc_manager.send_preview_messages_with_history(preview_lines, ongoing=True)
            except Exception as error:
                print(f"OSC live send failed: {error}")

        for speaker in list(self._osc_live_last_text_by_speaker.keys()):
            if speaker not in active_speakers:
                self._osc_live_last_text_by_speaker.pop(speaker, None)

    def _broadcast_foreign_speech(self, source: str, original_tokens: list[dict]) -> None:
        """Fire-and-forget the finalized source sentence to IPC clients."""
        server = ipc_server
        if not (server and hasattr(server, "broadcast_foreign_speech")):
            return
        try:
            detected_lang = self._infer_source_language(original_tokens)
            asyncio.create_task(server.broadcast_foreign_speech(source, detected_lang))
        except Exception as e:
            print(f"⚠️ [IPC] Failed to fire-and-forget broadcast: {e}")

    # ------------------------------------------------------------------
    # LLM refine / translate plumbing
    # ------------------------------------------------------------------

    def get_llm_refine_mode(self) -> str:
        return self._llm_refine_mode

    def set_llm_refine_mode(self, mode: str) -> tuple[bool, str]:
        value = (mode or "").strip().lower()
        if value not in LLM_REFINE_MODES:
            return False, f"Invalid LLM refine mode: {mode}"

        self._llm_refine_mode = value
        self._reset_osc_live_state()
        self._on_llm_refine_mode_changed(value)
        return True, "ok"

    def _context_bounds(self) -> tuple[int, int]:
        """Effective (min, max) context item counts (server-delivered in relay mode)."""
        return config.llm_context_bounds()

    def _get_dynamic_context_items(self) -> list[dict]:
        """Return context items with cyclical window: min -> ... -> max -> min."""
        history = list(self._refine_context_history)
        if not history:
            return []

        bound_min, bound_max = self._context_bounds()
        min_count = max(0, int(bound_min))
        max_count = max(min_count, int(bound_max))
        if max_count == 0:
            return []

        if len(history) < min_count:
            return history

        current = int(self._llm_context_cycle_count)
        current = max(min_count, min(current, max_count))

        use_count = min(current, len(history))
        items = [] if use_count == 0 else history[-use_count:]

        if current >= max_count:
            self._llm_context_cycle_count = min_count
        else:
            self._llm_context_cycle_count = current + 1

        return items

    async def _llm_chat(self, system_prompt: str, user_prompt: str, *, temperature: float, max_tokens: int) -> str:
        """One chat completion — via the relay in hosted mode, or a local key in
        own-key mode. Raises HostedLlmError / LlmError on failure."""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if config.llm_is_hosted():
            self._hosted_llm.configure(self.loop, self._hosted_llm_send)
            return await self._hosted_llm.chat(
                messages,
                temperature=float(temperature),
                max_tokens=int(config.llm_max_output_tokens()),
                timeout_seconds=config.llm_timeout_seconds(),
            )
        llm_config = LlmConfig(
            base_url=(config.LLM_BASE_URL or "").strip(),
            api_key=config.get_llm_api_key(),
            model=(config.LLM_MODEL or "").strip(),
            extra_headers=config.LLM_REQUEST_HEADERS or None,
            extra_json=config.LLM_REQUEST_JSON or None,
        )
        return await chat_completion(
            llm_config,
            messages,
            temperature=float(temperature),
            max_tokens=int(max_tokens),
            timeout_seconds=config.llm_timeout_seconds(),
        )

    async def _perform_refine(self, source: str, translation: str, context_items: list, target_lang: str | None = None) -> dict:
        """执行 LLM 翻译改进（共享逻辑见 llm_refine.perform_refine）。"""
        return await llm_refine.perform_refine(
            self._llm_chat,
            source,
            translation,
            context_items,
            target_lang=target_lang if (isinstance(target_lang, str) and target_lang.strip())
            else self.get_translation_target_lang(),
            terminology_enabled=bool(self.TERMINOLOGY_ENABLED),
        )

    async def _perform_translate(self, source: str, context_items: list, target_lang: str | None = None) -> dict:
        """执行 LLM 直接翻译。`target_lang` overrides the session target — used for
        two-way, where each utterance translates into its partner language."""
        return await llm_refine.perform_translate(
            self._llm_chat,
            source,
            context_items,
            target_lang=target_lang if (isinstance(target_lang, str) and target_lang.strip())
            else self.get_translation_target_lang(),
            terminology_enabled=bool(self.TERMINOLOGY_ENABLED),
        )

    @staticmethod
    def _target_lang_kwargs(fn, target_lang: str) -> dict:
        """{"target_lang": ...} when `fn` accepts it (tests swap in doubles
        with the older signature), else {}."""
        try:
            sig = inspect.signature(fn)
        except Exception:
            return {"target_lang": target_lang}
        if "target_lang" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return {"target_lang": target_lang}
        return {}

    def _remember_refine_context(self, item: dict) -> None:
        """Append a finished sentence to the LLM context history, trimmed to
        the current maximum context size."""
        self._refine_context_history.append(item)
        max_history = max(0, int(self._context_bounds()[1]))
        if max_history == 0:
            self._refine_context_history.clear()
        elif len(self._refine_context_history) > max_history:
            self._refine_context_history = self._refine_context_history[-max_history:]

    def _hosted_llm_send(self, text: str) -> None:
        """Send a text frame on the current active relay stream (LLM multiplex)."""
        ws = self.ws
        if ws is not None:
            ws.send(text)

    def _on_hosted_llm_credits(self, credits: float) -> None:
        """Relay reported credits for a hosted LLM request; forward to the UI so
        it can fold the cost into the running session total."""
        self._on_hosted_llm_cost({"credits": float(credits)})

    def _on_hosted_llm_cost(self, payload: dict) -> None:
        """Relay reported credits (and optional prepaid/subscription breakdown)
        for a hosted LLM request; forward to the UI."""
        if not self.loop or not isinstance(payload, dict):
            return
        credits = payload.get("credits")
        if not isinstance(credits, (int, float)) or credits <= 0:
            return
        frame = {"type": "llm_cost", "credits": float(credits)}
        if self._active_relay_session_id:
            frame["session_id"] = self._active_relay_session_id
        if isinstance(payload.get("prepaid_credits"), (int, float)):
            frame["prepaid_credits"] = max(0.0, float(payload["prepaid_credits"]))
        if isinstance(payload.get("subscription_credits"), (int, float)):
            frame["subscription_credits"] = max(0.0, float(payload["subscription_credits"]))
        try:
            self.loop.create_task(self.broadcast_callback(frame))
        except Exception:
            pass

    def _handle_relay_control_frame(self, data: dict, loop: asyncio.AbstractEventLoop | None = None) -> bool:
        """Consume relay-injected control frames (billing.state, llm.*) before
        provider STT parsing."""
        if not isinstance(data, dict):
            return False
        if data.get("type") == "billing.state":
            target_loop = loop or self.loop
            if target_loop is not None and not target_loop.is_closed():
                frame = {
                    "type": "relay_billing_state",
                    "peer_usage": data.get("peer_usage"),
                    "settled_session_id": data.get("settled_session_id"),
                    "session_id": data.get("session_id") or self._active_relay_session_id,
                    "duration_seconds": data.get("duration_seconds", 0),
                    "price_per_second": data.get("price_per_second", 0),
                    "stt_credits": data.get("stt_credits", 0),
                    "stt_free_credits": data.get("stt_free_credits") or {},
                    "stt_subscription_credits": data.get("stt_subscription_credits", 0),
                    "stt_prepaid_credits": data.get("stt_prepaid_credits", 0),
                    "llm_credits": data.get("llm_credits", 0),
                    "llm_prepaid_credits": data.get("llm_prepaid_credits", 0),
                    "llm_subscription_credits": data.get("llm_subscription_credits", 0),
                    "final": bool(data.get("final", False)),
                }
                try:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_callback(frame),
                        target_loop,
                    )
                except Exception:
                    pass
            return True
        return self._hosted_llm.handle_frame(data)

    def _on_hosted_llm_disabled(self, reason: str) -> None:
        """Prepaid exhausted: disable LLM refinement and tell the UI where to land.

        Accurate mode already runs without the provider's built-in translation,
        so turning translation off needs no stream restart. Other modes return
        to the provider's built-in fast translation, as before.
        """
        previous_mode = self.get_translation_mode()
        if previous_mode == "off":
            return
        self._llm_refine_mode = "off"
        if previous_mode == "accurate" and self._suppress_soniox_translation:
            fallback_mode = "off"
            needs_restart = False
        else:
            fallback_mode = "fast"
            needs_restart = self._suppress_soniox_translation
            self._suppress_soniox_translation = False
        if not self.loop:
            return
        try:
            self.loop.create_task(self.broadcast_callback({
                "type": "translation_mode_fallback",
                "mode": fallback_mode,
                "reason": str(reason or ""),
                "needs_restart": bool(needs_restart),
            }))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Stream rollover / silence sleep
    # ------------------------------------------------------------------

    def _provider_config(self, suffix: str):
        """Read a provider config flag dynamically (hot-switch can change it)."""
        import realtime_subtitle.core.config as live_config
        return getattr(live_config, f"{self.CONFIG_PREFIX}_{suffix}")

    def _sleep_idle_seconds(self) -> float | None:
        # Read dynamically: the active key and slider timeout can change at runtime.
        if not self._provider_config("SLEEP_ON_SILENCE"):
            return None
        try:
            import realtime_subtitle.core.config as live_config
            value = float(getattr(live_config, "SLEEP_IDLE_SECONDS", SLEEP_IDLE_SECONDS))
        except Exception:
            return None
        if value <= 0:
            return None
        return value

    def _stream_is_near_rollover_limit(self, started_at: float | None, rollover_seconds: float | None) -> bool:
        if started_at is None or rollover_seconds is None:
            return False
        return (time.monotonic() - started_at) >= (rollover_seconds * STREAM_ROLLOVER_NEAR_LIMIT_RATIO)

    def _stream_rollover_prepare_age(self, rollover_seconds: float) -> float:
        return max(0.0, self._stream_rollover_force_age(rollover_seconds) - self._stream_rollover_switch_patience(rollover_seconds))

    def _stream_rollover_switch_patience(self, rollover_seconds: float) -> float:
        return max(0.0, min(STREAM_ROLLOVER_SWITCH_PATIENCE_SECONDS, rollover_seconds * 0.5))

    def _stream_rollover_force_age(self, rollover_seconds: float) -> float:
        guard_seconds = min(
            STREAM_ROLLOVER_FORCE_GUARD_SECONDS,
            max(0.5, rollover_seconds * 0.1),
        )
        return max(0.0, rollover_seconds - guard_seconds)

    def _should_prepare_rollover_stream(
        self,
        started_at: float | None,
        rollover_seconds: float | None,
    ) -> bool:
        if started_at is None or rollover_seconds is None:
            return False
        return (time.monotonic() - started_at) >= self._stream_rollover_prepare_age(rollover_seconds)

    def _should_force_rollover_switch(
        self,
        started_at: float | None,
        rollover_seconds: float | None,
    ) -> bool:
        if started_at is None or rollover_seconds is None:
            return False
        return (time.monotonic() - started_at) >= self._stream_rollover_force_age(rollover_seconds)

    def _make_rollover_silence_sender(self, ws) -> RealtimeSilenceSender:
        bytes_per_chunk = int(self.chunk_size) * 2
        chunk_interval_seconds = int(self.chunk_size) / max(1, int(self.sample_rate))
        return RealtimeSilenceSender(
            ws,
            bytes_per_chunk=bytes_per_chunk,
            chunk_interval_seconds=chunk_interval_seconds,
            session_stop_event=self.stop_event,
            thread_name=f"{self.PROVIDER_NAME}RolloverSilence",
        )

    def _close_stream_state(
        self,
        stream: StreamState | None,
        reason: str = "stream_close",
    ) -> None:
        """Close a stream, telling the relay why it ended.

        `reason` rides the WebSocket close frame, which is the only channel the
        server can use to tell a deliberate stop from a dropped connection. Keep
        it a short tag — the server stores `^[a-z0-9][a-z0-9_-]{0,39}$` and
        discards anything else.
        """
        if stream is None:
            return
        if stream.silence_sender is not None:
            stream.silence_sender.stop()
            stream.silence_sender = None
        try:
            self._close_ws(stream.ws, reason)
        except Exception as close_error:
            print(f"⚠️  Error closing {self.PROVIDER_NAME} stream #{stream.index}: {close_error}")

    def _drain_warmup_stream(self, stream: StreamState) -> bool:
        """Read and discard silence warmup responses. Returns False if stream ended."""
        for _ in range(STREAM_ROLLOVER_WARMUP_DRAIN_LIMIT):
            try:
                message = stream.ws.recv(timeout=0.001)
            except TimeoutError:
                return True
            except ConnectionClosedOK:
                return False
            except ConnectionClosed as error:
                print(f"⚠️  {self.PROVIDER_NAME} warmup stream #{stream.index} closed: {error}")
                return False
            except Exception as error:
                print(f"⚠️  Error reading {self.PROVIDER_NAME} warmup stream #{stream.index}: {error}")
                return False

            try:
                res = json.loads(message)
            except Exception as error:
                print(f"⚠️  Failed to parse {self.PROVIDER_NAME} warmup response: {error}")
                continue

            if isinstance(res, dict) and self._handle_relay_control_frame(res, self.loop):
                continue

            if self._warmup_response_ends_stream(stream, res):
                return False

        return True

    def _prepare_warmup_stream(
        self,
        current_api_key: str,
        stream_index: int,
        audio_format: str,
        translation: str,
        translation_target_lang: str,
    ) -> _StreamState:
        """Run in background thread: fetch key + connect WebSocket + send config.

        All blocking operations (HTTP request for temp key, WebSocket connect,
        send config) happen here so the main session loop stays responsive.
        Returns a _StreamState with a pre-created silence_sender (not started).
        """
        next_api_key = self._fetch_api_key_for_next_stream(current_api_key)
        ws_state = self._open_stream_state(
            next_api_key, stream_index, audio_format, translation,
            translation_target_lang, warming=True,
        )
        ws_state.silence_sender = self._make_rollover_silence_sender(ws_state.ws)
        return ws_state

    def _fetch_api_key_for_next_stream(self, current_api_key: str) -> str:
        """Refresh temp keys between stream rollovers while preserving permanent keys."""
        import realtime_subtitle.core.config as live_config

        if live_config.RELAY_MODE:
            return current_api_key
        if not self._provider_config("USES_TEMP_API_KEY"):
            return current_api_key
        if not self._provider_config("TEMP_KEY_URL"):
            return current_api_key

        try:
            get_api_key = importlib.import_module(self.CLIENT_MODULE).get_api_key
            next_key = get_api_key()
        except Exception as error:
            print(f"⚠️  Failed to refresh {self.PROVIDER_NAME} API key for stream rollover: {error}")
            return current_api_key

        next_key = (next_key or "").strip()
        if next_key:
            self.api_key = next_key
            return next_key
        return current_api_key

    def _open_and_switch_to_replacement_stream(
        self,
        audio_router: AudioSendRouter,
        old_stream: StreamState,
        current_api_key: str,
        stream_index: int,
        audio_format: str,
        translation: str,
        translation_target_lang: str,
        loop: asyncio.AbstractEventLoop,
        reason: str,
    ) -> tuple[StreamState, str, int] | None:
        next_stream_index = stream_index + 1
        replacement_stream: StreamState | None = None
        try:
            next_api_key = self._fetch_api_key_for_next_stream(current_api_key)
            replacement_stream = self._open_stream_state(
                next_api_key,
                next_stream_index,
                audio_format,
                translation,
                translation_target_lang,
            )
            self._broadcast_preserve_existing_subtitles(loop)
            print(
                f"🔁 Switching {self.PROVIDER_NAME} audio from stream #{old_stream.index} "
                f"to stream #{replacement_stream.index} at {reason}."
            )
            if not audio_router.switch_target(
                replacement_stream.ws,
                expected_current=old_stream.ws,
            ):
                self._close_stream_state(replacement_stream)
                return None

            old_stream.sent_count = self._finalize_stream_before_rollover(
                old_stream.ws,
                old_stream.all_final_tokens,
                old_stream.sent_count,
                loop,
            )
            self._notify_relay_stream_event(loop, "relay_stream_ended", old_stream)
            self._close_stream_state(old_stream, "rollover")
            self._active_relay_session_id = replacement_stream.relay_session_id
            self._active_relay_billing_factor = replacement_stream.relay_billing_factor
            self._notify_relay_stream_event(loop, "relay_stream_started", replacement_stream, warmup=False)
            return replacement_stream, next_api_key, next_stream_index
        except Exception as error:
            if replacement_stream is not None:
                self._close_stream_state(replacement_stream)
            print(f"⚠️  Failed to switch {self.PROVIDER_NAME} stream at {reason}: {error}")
            return None

    def _finalize_stream_before_rollover(
        self,
        ws,
        all_final_tokens: list[dict],
        sent_count: int,
        loop: asyncio.AbstractEventLoop,
    ) -> int:
        """Ask the provider to finalize pending tokens before switching streams."""
        try:
            self._request_stream_finalize(ws)
        except Exception as error:
            print(f"⚠️  Failed to request {self.PROVIDER_NAME} finalization before stream rollover: {error}")
            return sent_count

        deadline = time.monotonic() + STREAM_ROLLOVER_FINALIZE_TIMEOUT_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                message = ws.recv(timeout=remaining)
            except TimeoutError:
                break
            except ConnectionClosedOK:
                break
            except Exception as error:
                print(f"⚠️  Error while waiting for {self.PROVIDER_NAME} rollover finalization: {error}")
                break

            try:
                res = json.loads(message)
            except Exception as error:
                print(f"⚠️  Failed to parse {self.PROVIDER_NAME} finalization response: {error}")
                continue

            if isinstance(res, dict) and self._handle_relay_control_frame(res, loop):
                continue

            sent_count, should_end, _reason = self._process_stream_response(
                res,
                all_final_tokens,
                sent_count,
                loop,
            )
            if should_end:
                break

        return sent_count

    def _finalize_and_close_stream(self, old_stream: _StreamState, loop: asyncio.AbstractEventLoop) -> None:
        """Finalize and close an old stream after rollover, in a background thread.

        This avoids blocking the main loop on old-stream finalization so that
        the new stream's responses are processed without delay.
        """
        try:
            old_stream.sent_count = self._finalize_stream_before_rollover(
                old_stream.ws, old_stream.all_final_tokens, old_stream.sent_count, loop,
            )
        except Exception as error:
            print(f"⚠️  Error finalizing old stream #{old_stream.index}: {error}")
        self._notify_relay_stream_event(loop, "relay_stream_ended", old_stream)
        self._close_stream_state(old_stream, "rollover")

    def _broadcast_preserve_existing_subtitles(self, loop: asyncio.AbstractEventLoop) -> None:
        try:
            asyncio.run_coroutine_threadsafe(
                self.broadcast_callback({
                    "type": "clear",
                    "message": "Recognition reconnecting...",
                    "preserve_existing": True,
                }),
                loop,
            )
        except Exception as error:
            print(f"⚠️  Failed to notify clients about stream rollover: {error}")

    def _attach_relay_feature_usage(self, ws) -> None:
        import realtime_subtitle.core.config as live_config

        reporter = getattr(self, "feature_usage", None)
        if reporter is None:
            return
        if not getattr(live_config, "RELAY_MODE", False):
            reporter.detach_stream()
            return
        reporter.attach_stream(ws)

    def _detach_relay_feature_usage(self, ws=None) -> None:
        reporter = getattr(self, "feature_usage", None)
        if reporter is not None:
            reporter.detach_stream(ws)

    def _notify_relay_stream_event(
        self,
        loop: asyncio.AbstractEventLoop | None,
        event: str,
        stream: _StreamState | None,
        *,
        warmup: bool = False,
    ) -> None:
        """Notify the frontend when an individual relay stream starts or ends
        (e.g. rollover warmup overlap or stream close before D1 finalization)."""
        import realtime_subtitle.core.config as live_config

        if not getattr(live_config, "RELAY_MODE", False) or stream is None:
            return
        session_id = getattr(stream, "relay_session_id", None)
        if not session_id:
            return
        if event == "relay_stream_ended":
            if getattr(stream, "relay_ended_notified", False):
                return
            stream.relay_ended_notified = True
        target_loop = loop or self.loop
        if target_loop is None or target_loop.is_closed():
            return
        frame = {
            "type": event,
            "session_id": session_id,
            "provider": getattr(live_config, "TRANSLATION_PROVIDER", self.PROVIDER_NAME.lower()),
            "billing_factor": float(getattr(stream, "relay_billing_factor", 1.0)),
        }
        if event == "relay_stream_started":
            frame["warmup"] = bool(warmup)
        try:
            asyncio.run_coroutine_threadsafe(
                self.broadcast_callback(frame),
                target_loop,
            )
        except Exception as error:
            print(f"⚠️  Failed to notify clients about {event}: {error}")

    def _notify_relay_session(
        self,
        loop: asyncio.AbstractEventLoop,
        event: str,
        *,
        session_id: Optional[str] = None,
        billing_factor: Optional[float] = None,
    ) -> None:
        """Tell clients when the billed relay link goes live/idle.

        The frontend "this session" cost meter only counts while we are
        actually connected to the relay (and thus being billed). Emitted only
        in hosted/relay mode; direct mode ignores these events.
        """
        import realtime_subtitle.core.config as live_config

        if not getattr(live_config, "RELAY_MODE", False):
            return
        self._relay_session_active = (event == "session_connected")
        if event == "session_connected":
            self._active_relay_session_id = session_id
            if isinstance(billing_factor, (int, float)):
                self._active_relay_billing_factor = float(billing_factor)
        else:
            if session_id is None or self._active_relay_session_id == session_id:
                self._active_relay_session_id = None
        payload = {"type": event}
        if session_id:
            payload["session_id"] = session_id
        if event == "session_connected":
            payload["provider"] = getattr(live_config, "TRANSLATION_PROVIDER", self.PROVIDER_NAME.lower())
            if isinstance(billing_factor, (int, float)):
                payload["billing_factor"] = float(billing_factor)
        try:
            asyncio.run_coroutine_threadsafe(
                self.broadcast_callback(payload),
                loop,
            )
        except Exception as error:
            print(f"⚠️  Failed to notify clients about relay session {event}: {error}")
        if event != "session_connected":
            return
        for notice in live_config.take_relay_notices():
            try:
                asyncio.run_coroutine_threadsafe(
                    self.broadcast_callback({"type": "server_notice", "notice": notice}),
                    loop,
                )
            except Exception as error:
                print(f"⚠️  Failed to forward server notice: {error}")
