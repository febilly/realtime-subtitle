"""Dedicated Gemini Live microphone stream. Never uses the Listen session or its audio."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid

from realtime_subtitle.core import config
from realtime_subtitle.sessions import gemini_client
from realtime_subtitle.sessions.gemini_session import (
    DEFAULT_GEMINI_STREAM_DURATION_SECONDS,
    _GEMINI_TRANSLATION_SETTLE_SECONDS,
    _GEMINI_UNTRANSLATED_SECONDS,
    normalize_gemini_text,
)
from realtime_subtitle.text import gemini_alignment
from realtime_subtitle.text.sentence_segmentation import (
    is_sentence_ending_punctuation,
    split_text_at_sentence_boundaries,
)


logger = logging.getLogger(__name__)

# Wait briefly for an in-flight sentence to finish before forcing the swap.
_ROLLOVER_FORCE_GUARD_SECONDS = 15.0
# Retry delay for transient disconnects (first reconnect is fast and silent).
_RECONNECT_BACKOFF_SECONDS = (0.2, 1.0, 2.0, 4.0, 8.0)
# Only surface a toast after this many consecutive transient failures.
_ERROR_TOAST_THRESHOLD = 3
# Audio chunk size aligned with Listen (16 kHz / 100 ms).
_CHUNK_SIZE = 1600
_SAMPLE_RATE = 16000


def _configured_rollover_seconds() -> float | None:
    configured = getattr(config, "GEMINI_STREAM_DURATION_SECONDS", None)
    if configured is None:
        return DEFAULT_GEMINI_STREAM_DURATION_SECONDS
    try:
        value = float(configured)
    except Exception:
        return DEFAULT_GEMINI_STREAM_DURATION_SECONDS
    return value if value > 0 else DEFAULT_GEMINI_STREAM_DURATION_SECONDS


def _normalize_sleep_idle_seconds(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num <= 0:
        return None
    return max(5.0, min(600.0, num))


def _close_code_and_reason(exc: BaseException) -> tuple[int | None, str]:
    rcvd = getattr(exc, "rcvd", None)
    code = getattr(rcvd, "code", None) if rcvd is not None else getattr(exc, "code", None)
    reason = str(getattr(rcvd, "reason", "") or "") if rcvd is not None else ""
    return code, reason


def _join_sentences(parts: list[str]) -> str:
    joined = ""
    for part in parts:
        piece = str(part or "").strip()
        if not piece:
            continue
        if not joined:
            joined = piece
        elif joined[-1] in "。！？，、；：…）］】》」』":
            joined += piece
        else:
            joined += f" {piece}"
    return joined


def _pair_turn_sentences(source: str, output: str) -> list[tuple[str, str]]:
    """Split a completed Gemini turn into aligned (source, translation) sentence rows.

    Reuses ``split_text_at_sentence_boundaries`` and ``gemini_alignment.solve_alignment_dp``
    so multi-sentence turns match Listen's segmentation without duplicating a whole-turn
    translation across multiple rows.
    """
    src_text = str(source or "").strip()
    out_text = str(output or "").strip()
    if not src_text:
        return []
    src_parts = [p.strip() for p in split_text_at_sentence_boundaries(src_text) if p.strip()]
    if len(src_parts) <= 1:
        return [(src_text, out_text)]
    if not out_text:
        return [(part, "") for part in src_parts]
    tgt_parts = [p.strip() for p in split_text_at_sentence_boundaries(out_text) if p.strip()]
    if len(tgt_parts) == len(src_parts):
        return list(zip(src_parts, tgt_parts))
    if len(tgt_parts) <= 1:
        # Gemini merged the turn into one translation: keep the turn intact so
        # we never duplicate one translation across N source rows.
        return [(src_text, out_text)]

    rows = [
        {
            "source": [{"text": part}],
            "source_closed": True,
            "expects_translation": True,
            "untranslated_closed": False,
        }
        for part in src_parts
    ]
    units = [{"tokens": [{"text": part}]} for part in tgt_parts]
    cost, owners = gemini_alignment.solve_alignment_dp(rows, units, [None] * len(units))
    if not owners or cost >= 1e17:
        return [(src_text, out_text)]

    grouped_units: dict[int, list[str]] = {}
    for unit_idx, row_idx in sorted(owners.items()):
        grouped_units.setdefault(row_idx, []).append(tgt_parts[unit_idx])

    # Emit split rows when DP mapped every source sentence to its own unit(s)
    # (1-to-1 or 1-to-N splits). If DP merged multiple source sentences into one
    # translation (or skipped a sentence), keep the turn intact so we never show
    # a combined translation on one line with an empty neighbor.
    if len(grouped_units) != len(src_parts):
        return [(src_text, out_text)]
    return [
        (src_parts[idx], _join_sentences(grouped_units[idx]))
        for idx in range(len(src_parts))
    ]


def _consume_sentence_prefix(full_text: str, prefix: str) -> str:
    """Drop the already-emitted leading sentence from an open turn buffer."""
    idx = full_text.find(prefix)
    if idx < 0:
        return full_text
    return full_text[idx + len(prefix):].lstrip()


class GeminiMicClient:
    def __init__(
        self,
        *,
        target,
        key_resolver,
        on_result,
        on_error,
        on_state,
        on_billing_state=None,
        on_drain_done=None,
        transport=None,
        feature_usage=None,
        audio_router_factory=None,
        model: str = "",
        sleep_idle_seconds: float | None = 120.0,
        rollover_seconds: float | None = None,
        rollover_guard_seconds: float = _ROLLOVER_FORCE_GUARD_SECONDS,
    ):
        self.target = target
        self.model = str(model or "").strip()
        self._key_resolver = key_resolver or gemini_client.get_api_key
        self._on_result = on_result
        self._on_error = on_error
        self._on_state = on_state
        self._on_billing_state = on_billing_state
        self._on_drain_done = on_drain_done
        self._transport = transport
        self._feature_usage = feature_usage
        self._audio_router_factory = audio_router_factory
        self._audio_router = None
        self._router_lock = threading.Lock()
        self._sleeping = False
        self._sleep_idle_seconds = _normalize_sleep_idle_seconds(sleep_idle_seconds)
        self._sleep_enabled = self._sleep_idle_seconds is not None
        self._resume_reopen_failures = 0
        self._hosted = bool(config.RELAY_MODE)
        self._run_id = uuid.uuid4().hex
        self._rollover_seconds = (
            _configured_rollover_seconds()
            if rollover_seconds is None
            else (float(rollover_seconds) if rollover_seconds > 0 else None)
        )
        self._rollover_guard_seconds = max(0.0, float(rollover_guard_seconds))
        self._stream_lock = threading.Lock()
        self._stream = None
        self._stream_started_at = 0.0
        self._warmup_lock = threading.Lock()
        self._warmup_stream = None
        self._warmup_in_flight = False
        self._warmup_retry_at = 0.0
        self._stop = threading.Event()
        self._active = threading.Event()
        self._drain_lock = threading.Lock()
        self._drain_pending_finalize = False
        self._drain_deadline = 0.0
        self._turn_epoch = 0
        self._stream_epoch = 0
        self._consecutive_errors = 0
        self._stream_healthy_seconds = 2.0
        self._thread = threading.Thread(target=self._run, daemon=True, name="GeminiMic")
        self._reset_turn()

    @property
    def relay_session_id(self):
        with self._stream_lock:
            return getattr(self._stream, "relay_session_id", None)

    @property
    def is_sleeping(self) -> bool:
        return bool(self._sleeping)

    def _build_audio_router(self, sleep_idle_seconds: float):
        factory = self._audio_router_factory
        if factory is None:
            from realtime_subtitle.audio.audio_router import AudioSendRouter

            factory = AudioSendRouter
        return factory(
            max_buffered_chunks=200,
            sample_rate=_SAMPLE_RATE,
            chunk_size=_CHUNK_SIZE,
            silence_hold_seconds=0.5,
            vad_speech_threshold=float(getattr(config, "ROLLOVER_VAD_THRESHOLD", 0.5)),
            sleep_idle_seconds=float(sleep_idle_seconds),
            sleep_pre_roll_seconds=float(getattr(config, "SLEEP_PRE_ROLL_SECONDS", 0.45)),
            sleep_speech_grace_seconds=float(getattr(config, "SLEEP_SPEECH_GRACE_SECONDS", 0.5)),
            sleep_speech_window_seconds=float(getattr(config, "SLEEP_SPEECH_WINDOW_SECONDS", 0.75)),
            sleep_vad_threshold=getattr(config, "SLEEP_VAD_THRESHOLD", None),
            sleep_wake_speech_seconds=getattr(config, "SLEEP_WAKE_SPEECH_SECONDS", None),
            sleep_wake_speech_window_seconds=getattr(config, "SLEEP_WAKE_SPEECH_WINDOW_SECONDS", None),
            sleep_wake_vad_threshold=getattr(config, "SLEEP_WAKE_VAD_THRESHOLD", None),
        )

    def set_sleep_idle_seconds(self, seconds: float | None) -> None:
        """Hot-update Speak Gemini auto-sleep timeout (0/None disables)."""
        normalized = _normalize_sleep_idle_seconds(seconds)
        self._sleep_idle_seconds = normalized
        with self._router_lock:
            router = self._audio_router
        if router is not None and normalized is not None and hasattr(router, "set_idle_timeout_seconds"):
            router.set_idle_timeout_seconds(normalized)

    def _ensure_audio_router(self):
        sleep_idle = self._sleep_idle_seconds
        if sleep_idle is None:
            return None
        with self._router_lock:
            if self._audio_router is None:
                self._audio_router = self._build_audio_router(sleep_idle)
            elif hasattr(self._audio_router, "set_idle_timeout_seconds"):
                self._audio_router.set_idle_timeout_seconds(sleep_idle)
            return self._audio_router

    def _close_audio_router(self) -> None:
        with self._router_lock:
            router, self._audio_router = self._audio_router, None
        if router is not None:
            try:
                router.close()
            except Exception:
                logger.debug("Failed to close Gemini mic audio router", exc_info=True)

    def _report_billing(self, payload: dict) -> None:
        if callable(self._on_billing_state):
            try:
                self._on_billing_state(payload)
            except Exception:
                logger.debug("Failed to report Gemini microphone billing event", exc_info=True)

    def _attach_feature_usage(self, stream) -> None:
        reporter = self._feature_usage
        if reporter is not None and stream is not None and hasattr(reporter, "attach_speak_stream"):
            try:
                reporter.attach_speak_stream(stream)
            except Exception:
                logger.debug("Failed to attach Speak feature usage", exc_info=True)

    def _detach_feature_usage(self, stream=None) -> None:
        reporter = self._feature_usage
        if reporter is not None and hasattr(reporter, "detach_speak_stream"):
            try:
                reporter.detach_speak_stream(stream)
            except Exception:
                logger.debug("Failed to detach Speak feature usage", exc_info=True)

    def _reset_turn(self):
        self._source = self._output = self._language = ""
        self._deadline = None

    def _emit_row(self, source: str, output: str, final: bool) -> None:
        src = str(source or "").strip()
        if not src:
            return
        self._on_result(src, final, {
            "language": self._language,
            "native_target": self.target,
            "native_translation": str(output or "").strip(),
        })

    def _emit_completed_prefix_sentences(self) -> bool:
        """Emit completed leading sentence pairs mid-turn when both streams moved on."""
        if not self._source.strip():
            return False
        emitted_any = False
        while True:
            src_parts = [p.strip() for p in split_text_at_sentence_boundaries(self._source) if p.strip()]
            if len(src_parts) < 2:
                break
            if self.target:
                tgt_parts = [p.strip() for p in split_text_at_sentence_boundaries(self._output) if p.strip()]
                if len(tgt_parts) < 2:
                    break
                s_head, t_head = src_parts[0], tgt_parts[0]
                s_w = gemini_alignment.semantic_weight(s_head)
                t_w = gemini_alignment.semantic_weight(t_head)
                # Guard against premature split if Gemini merged or split asymmetrically.
                if s_w > 0 and t_w > 0:
                    ratio = t_w / s_w
                    if ratio < 0.35 or ratio > 2.8:
                        break
                self._emit_row(s_head, t_head, True)
                self._source = _consume_sentence_prefix(self._source, s_head)
                self._output = _consume_sentence_prefix(self._output, t_head)
                emitted_any = True
            else:
                s_head = src_parts[0]
                self._emit_row(s_head, "", True)
                self._source = _consume_sentence_prefix(self._source, s_head)
                emitted_any = True
        return emitted_any

    def _emit(self, final):
        if not self._source.strip():
            if final:
                self._reset_turn()
            return
        if not final:
            self._emit_completed_prefix_sentences()
            if self._source.strip():
                self._emit_row(self._source, self._output, False)
            return
        pairs = _pair_turn_sentences(self._source, self._output if self.target else "")
        for src, out in pairs:
            self._emit_row(src, out, True)
        self._reset_turn()

    def _flush_if_due(self):
        if (self._deadline is not None and time.monotonic() >= self._deadline
                and self._active.is_set() and not self._stop.is_set()
                and self._stream_epoch == self._turn_epoch):
            self._emit(True)

    def _connect(self):
        return gemini_client.connect_live(
            "hosted" if self._hosted else self._key_resolver(),
            "one_way" if self.target else "none", self.target or None,
            run_id=self._run_id, hosted=self._hosted,
            model=self.model or None,
            stream_purpose="speak",
        )

    def _close_stream(self, stream, reason: str) -> None:
        if stream is None:
            return
        self._detach_feature_usage(stream)
        try:
            stream.close(reason)
        except Exception:
            logger.debug("Failed to close Gemini microphone stream", exc_info=True)
        sid = getattr(stream, "relay_session_id", None)
        if sid:
            self._report_billing({"type": "local.progress", "session_id": sid, "closed": True})

    def _close_stream_async(self, stream, reason: str) -> None:
        if stream is None:
            return
        threading.Thread(
            target=self._close_stream,
            args=(stream, reason),
            daemon=True,
            name="GeminiMicClose",
        ).start()

    def _set_active_stream(self, stream):
        with self._stream_lock:
            previous = self._stream
            self._stream = stream
            self._stream_started_at = time.monotonic() if stream is not None else 0.0
        if stream is not None:
            self._attach_feature_usage(stream)
            sid = getattr(stream, "relay_session_id", None)
            if sid and self._hosted:
                self._report_billing({
                    "type": "session_connected",
                    "session_id": sid,
                    "billing_factor": 1.0,
                })
        return previous

    def _take_warmup_stream(self):
        with self._warmup_lock:
            warm, self._warmup_stream = self._warmup_stream, None
            return warm

    def _discard_warmup_stream(self, reason: str = "mic_stop") -> None:
        warm = self._take_warmup_stream()
        if warm is not None:
            self._close_stream(warm, reason)

    def _start_warmup(self) -> None:
        with self._warmup_lock:
            if self._warmup_in_flight or self._warmup_stream is not None:
                return
            self._warmup_in_flight = True
        expected_epoch = self._turn_epoch

        def _worker():
            new_stream = None
            try:
                new_stream = self._connect()
            except Exception as exc:
                logger.warning(
                    "[Speak/Gemini] Background rollover connect failed (%s); will retry",
                    type(exc).__name__,
                )
                with self._warmup_lock:
                    self._warmup_in_flight = False
                    self._warmup_retry_at = time.monotonic() + 2.0
                return
            keep = False
            with self._warmup_lock:
                self._warmup_in_flight = False
                if (
                    not self._stop.is_set()
                    and self._active.is_set()
                    and not self._sleeping
                    and self._turn_epoch == expected_epoch
                    and self._warmup_stream is None
                ):
                    self._warmup_stream = new_stream
                    keep = True
            if not keep:
                self._close_stream(
                    new_stream,
                    "mic_stop" if self._stop.is_set() else "mic_rollover_cancel",
                )

        threading.Thread(target=_worker, daemon=True, name="GeminiMicWarmup").start()

    def _should_start_warmup(self, now: float) -> bool:
        if self._rollover_seconds is None or self._sleeping:
            return False
        if self._stream_started_at <= 0:
            return False
        if now < self._warmup_retry_at:
            return False
        return (now - self._stream_started_at) >= self._rollover_seconds

    def _maybe_swap_to_warmup(self, now: float):
        with self._warmup_lock:
            ready = self._warmup_stream is not None
        if not ready:
            return None
        elapsed = now - self._stream_started_at
        turn_idle = not self._source.strip() and self._deadline is None
        force_swap = self._rollover_seconds is not None and elapsed >= (
            self._rollover_seconds + self._rollover_guard_seconds
        )
        if not turn_idle and not force_swap:
            return None
        warm = self._take_warmup_stream()
        if warm is None:
            return None
        if not turn_idle:
            self._emit(True)
        else:
            self._reset_turn()
        old_stream = self._set_active_stream(warm)
        router = self._audio_router
        if router is not None and old_stream is not None:
            router.switch_target(warm, expected_current=old_stream)
        self._consecutive_errors = 0
        logger.info("[Speak/Gemini] Seamlessly rolled over microphone stream after %.1fs", elapsed)
        self._close_stream_async(old_stream, "mic_rollover")
        self._on_state("listening")
        return warm

    def _enter_silence_sleep(self, current_stream) -> bool:
        router = self._audio_router
        if router is None or current_stream is None:
            return False
        self._discard_warmup_stream("silence_sleep")
        if self._source.strip():
            self._emit(True)
        else:
            self._reset_turn()
        if not router.enter_sleep_buffering(current_stream):
            return False
        self._sleeping = True
        self._resume_reopen_failures = 0
        old_stream = self._set_active_stream(None)
        sid = getattr(old_stream, "relay_session_id", None) if old_stream is not None else None
        logger.info(
            "[Speak/Gemini] No speech detected for %.1fs; entering silence sleep.",
            router.sleep_confirmed_silence_seconds(),
        )
        self._close_stream(old_stream, "silence_sleep")
        if sid and self._hosted:
            self._report_billing({"type": "session_idle", "session_id": sid})
        return True

    def start(self, *, paused=False):
        if not paused:
            stream = self._connect()
            self._set_active_stream(stream)
            router = self._ensure_audio_router()
            if router is not None:
                router.set_target(stream)
            self._active.set()
        self._thread.start()

    def _is_draining(self) -> bool:
        with self._drain_lock:
            return self._drain_deadline > 0.0

    def _notify_drain_done(self) -> None:
        if callable(self._on_drain_done):
            try:
                self._on_drain_done()
            except Exception:
                pass

    def pause(self, *, finalize: bool = False):
        self._active.clear()
        self._sleeping = False
        self._discard_warmup_stream("mic_stop")
        with self._stream_lock:
            cur = self._stream
        router = self._audio_router
        if router is not None:
            if cur is not None:
                router.clear_target(cur)
            router.reset_sleep_tracking()
        if (
            finalize
            and cur is not None
            and not self._stop.is_set()
            and self._stream_epoch == self._turn_epoch
        ):
            with self._drain_lock:
                self._drain_pending_finalize = True
                self._drain_deadline = time.monotonic() + 1.5
            return
        with self._drain_lock:
            self._drain_pending_finalize = False
            self._drain_deadline = 0.0
        self._turn_epoch += 1

    def resume(self):
        with self._drain_lock:
            if self._drain_deadline > 0.0:
                self._drain_pending_finalize = False
                self._drain_deadline = 0.0
                self._turn_epoch += 1
        self._active.set()

    def stop(self):
        self._stop.set()
        self._sleeping = False
        with self._drain_lock:
            self._drain_pending_finalize = False
            self._drain_deadline = 0.0
        self._active.set()
        self._discard_warmup_stream("mic_stop")
        self._close_audio_router()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def send(self, data):
        with self._stream_lock:
            stream = self._stream
        if isinstance(data, str):
            if (self._active.is_set() and not self._stop.is_set() and stream is not None
                    and self._stream_epoch == self._turn_epoch):
                stream.send(data)
                return
            raise RuntimeError("Gemini microphone stream is offline")
        if not self._active.is_set() or self._stop.is_set() or self._stream_epoch != self._turn_epoch:
            return
        router = self._audio_router
        if router is not None and self._sleep_enabled:
            router.send(data)
            return
        if stream is not None:
            try:
                stream.send(data)
            except Exception:
                # recv observes the same disconnect and owns the reconnect.
                pass

    def _receive(self, frame):
        if self._transport and self._transport.handle_frame(frame):
            return
        if isinstance(frame, dict) and frame.get("type") == "billing.state":
            self._report_billing(frame)
            return
        if frame.get("error"):
            raise RuntimeError("Gemini Live returned an error")
        content = frame.get("serverContent") or frame.get("server_content") or {}
        original = content.get("inputTranscription") or content.get("input_transcription") or {}
        translated = content.get("outputTranscription") or content.get("output_transcription") or {}
        if original.get("text"):
            lang = original.get("languageCode") or original.get("language_code")
            self._language = config.normalize_language_code(lang) or self._language
            self._source += normalize_gemini_text(original["text"], self._source[-1:], self._language)
        if self.target and translated.get("text"):
            self._output += normalize_gemini_text(translated["text"], self._output[-1:], self.target)
        final = bool(content.get("turnComplete") or content.get("turn_complete")
                     or frame.get("goAway") is not None or frame.get("go_away") is not None)
        if final:
            self._emit(True)
        elif original.get("text") or (self.target and translated.get("text")):
            # Live Translate may send only languageCode heartbeats in silence,
            # with no turnComplete. Only text advances the settling deadline.
            complete = is_sentence_ending_punctuation(self._source) and (
                not self.target or is_sentence_ending_punctuation(self._output)
            )
            self._deadline = time.monotonic() + (
                _GEMINI_TRANSLATION_SETTLE_SECONDS if complete else _GEMINI_UNTRANSLATED_SECONDS
            )
            self._emit(False)

    def _is_fatal_error(self, exc: Exception) -> tuple[str | None, str]:
        close_code, _close_reason = _close_code_and_reason(exc)
        status_code = getattr(exc, "status_code", None)
        msg = str(exc) or type(exc).__name__
        low = msg.lower()
        if (
            close_code == 4001
            or status_code == 402
            or "4001" in low
            or "exhausted" in low
            or "insufficient" in low
        ):
            return "billing_exhausted", msg
        if (
            close_code in (4003, 4004)
            or status_code in (401, 403)
            or "(401)" in low
            or "(403)" in low
            or "4003" in low
            or any(tok in low for tok in ("unauthorized", "forbidden", "invalid api key", "invalidapi", "quota"))
        ):
            return "auth_or_balance", msg
        return None, msg

    def _run(self):
        while True:
            self._active.wait()
            silent_rollover = False
            went_to_sleep = False
            did_drain = False
            try:
                if self._stop.is_set():
                    return
                current_sleep_enabled = self._sleep_idle_seconds is not None
                if current_sleep_enabled != self._sleep_enabled:
                    self._sleep_enabled = current_sleep_enabled
                    if current_sleep_enabled:
                        router = self._ensure_audio_router()
                        with self._stream_lock:
                            cur = self._stream
                        if router is not None and cur is not None:
                            router.set_target(cur)
                    elif self._audio_router is not None:
                        self._audio_router.reset_sleep_tracking()

                if self._sleeping:
                    router = self._audio_router
                    wake_because_disabled = not self._sleep_enabled
                    if router is not None and not router.wake_ready() and not wake_because_disabled:
                        self._stop.wait(0.05)
                        continue
                    try:
                        resumed = self._connect()
                    except Exception as exc:
                        fatal_code, msg = self._is_fatal_error(exc)
                        if fatal_code is not None:
                            self._on_error(fatal_code, msg)
                            return
                        self._resume_reopen_failures += 1
                        if self._resume_reopen_failures < _ERROR_TOAST_THRESHOLD and not self._stop.is_set():
                            logger.warning(
                                "[Speak/Gemini] Failed to wake from silence sleep (%d/%d): %s; retrying...",
                                self._resume_reopen_failures,
                                _ERROR_TOAST_THRESHOLD,
                                type(exc).__name__,
                            )
                            self._stop.wait(1.0)
                            continue
                        raise
                    if self._stop.is_set() or not self._active.is_set():
                        self._close_stream(resumed, "mic_stop")
                        continue
                    self._stream_epoch = self._turn_epoch
                    self._set_active_stream(resumed)
                    if router is not None:
                        router.set_target(resumed)
                    self._sleeping = False
                    self._resume_reopen_failures = 0
                    self._consecutive_errors = 0
                    logger.info("[Speak/Gemini] Speech detected after silence; resumed microphone stream.")
                    self._on_state("listening")

                with self._stream_lock:
                    current_stream = self._stream
                if current_stream is None:
                    self._stream_epoch = self._turn_epoch
                    warm = self._take_warmup_stream()
                    if warm is not None:
                        self._set_active_stream(warm)
                        current_stream = warm
                    else:
                        if self._consecutive_errors == 0:
                            self._on_state("connecting")
                        new_stream = self._connect()
                        self._set_active_stream(new_stream)
                        current_stream = new_stream
                    if self._sleep_enabled:
                        router = self._ensure_audio_router()
                        if router is not None:
                            router.set_target(current_stream)
                self._on_state("listening")
                while ((self._active.is_set() or self._is_draining()) and not self._stop.is_set()
                       and self._stream_epoch == self._turn_epoch):
                    now = time.monotonic()
                    with self._drain_lock:
                        drain_deadline = self._drain_deadline
                        need_finalize = self._drain_pending_finalize
                        if need_finalize:
                            self._drain_pending_finalize = False
                    draining = drain_deadline > 0.0
                    if draining:
                        did_drain = True
                        if need_finalize:
                            try:
                                if hasattr(current_stream, "finalize"):
                                    current_stream.finalize()
                            except Exception:
                                logger.debug("[Speak/Gemini] Stream finalize on mute failed", exc_info=True)
                        if now >= drain_deadline:
                            if self._source.strip():
                                self._emit(True)
                            with self._drain_lock:
                                self._drain_deadline = 0.0
                            break
                    current_sleep_enabled = self._sleep_idle_seconds is not None
                    if current_sleep_enabled != self._sleep_enabled:
                        self._sleep_enabled = current_sleep_enabled
                        if current_sleep_enabled:
                            router = self._ensure_audio_router()
                            if router is not None:
                                router.set_target(current_stream)
                        elif self._audio_router is not None:
                            self._audio_router.reset_sleep_tracking()
                    if (
                        self._consecutive_errors > 0
                        and self._stream_started_at > 0
                        and (now - self._stream_started_at) >= self._stream_healthy_seconds
                    ):
                        self._consecutive_errors = 0
                    self._flush_if_due()
                    if (
                        not draining
                        and self._sleep_enabled
                        and self._audio_router is not None
                        and self._audio_router.sleep_ready()
                        and self._enter_silence_sleep(current_stream)
                    ):
                        went_to_sleep = True
                        break
                    if not draining and self._should_start_warmup(now):
                        self._start_warmup()
                    swapped = None if draining else self._maybe_swap_to_warmup(now)
                    if swapped is not None:
                        current_stream = swapped
                    try:
                        raw = current_stream.recv(timeout=0.25)
                    except TimeoutError:
                        continue
                    if ((not self._active.is_set() and not self._is_draining()) or self._stop.is_set()
                            or self._stream_epoch != self._turn_epoch):
                        break
                    frame = json.loads(raw)
                    self._consecutive_errors = 0
                    self._receive(frame)
                    if draining:
                        content = frame.get("serverContent") or frame.get("server_content") or {}
                        turn_done = bool(
                            content.get("turnComplete")
                            or content.get("turn_complete")
                            or frame.get("goAway") is not None
                            or frame.get("go_away") is not None
                        )
                        if turn_done:
                            with self._drain_lock:
                                self._drain_deadline = 0.0
                            break
                        continue
                    if "goAway" in frame or "go_away" in frame:
                        silent_rollover = True
                        logger.info("[Speak/Gemini] Server sent goAway; seamlessly rolling over stream")
                        warm = self._take_warmup_stream()
                        if warm is not None:
                            old_stream = self._set_active_stream(warm)
                            if self._audio_router is not None and old_stream is not None:
                                self._audio_router.switch_target(warm, expected_current=old_stream)
                            self._close_stream_async(old_stream, "mic_rollover")
                            current_stream = warm
                            silent_rollover = False
                            self._on_state("listening")
                            continue
                        break
            except Exception as exc:
                if not self._stop.is_set() and self._active.is_set():
                    fatal_code, msg = self._is_fatal_error(exc)
                    if fatal_code is not None:
                        self._on_error(fatal_code, msg)
                        return
                    self._consecutive_errors += 1
                    close_code, close_reason = _close_code_and_reason(exc)
                    delay = _RECONNECT_BACKOFF_SECONDS[
                        min(self._consecutive_errors - 1, len(_RECONNECT_BACKOFF_SECONDS) - 1)
                    ]
                    logger.warning(
                        "[Speak/Gemini] Stream disconnected (%s, code=%s, reason=%s), reconnecting in %.1fs (attempt %d)",
                        type(exc).__name__,
                        close_code,
                        close_reason or "-",
                        delay,
                        self._consecutive_errors,
                    )
                    if self._consecutive_errors >= _ERROR_TOAST_THRESHOLD:
                        detail = f"Gemini Live: {type(exc).__name__}"
                        if close_code is not None:
                            detail = f"{detail} ({close_code})"
                        self._on_error("gemini_stream", detail)
                    else:
                        self._on_state("connecting")
                    self._stop.wait(delay)
            finally:
                if did_drain:
                    with self._drain_lock:
                        self._drain_pending_finalize = False
                        self._drain_deadline = 0.0
                    if not self._stop.is_set():
                        self._notify_drain_done()
                if not went_to_sleep:
                    old_stream = self._set_active_stream(None)
                    self._reset_turn()
                    if old_stream is not None:
                        if self._audio_router is not None:
                            self._audio_router.clear_target(old_stream)
                        reason = (
                            "mic_stop"
                            if self._stop.is_set()
                            else ("mic_rollover" if silent_rollover else "mic_reconnect")
                        )
                        self._close_stream(old_stream, reason)
                if self._stop.is_set():
                    self._discard_warmup_stream("mic_stop")
