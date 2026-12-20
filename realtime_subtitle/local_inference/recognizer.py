"""Streaming local Qwen3-ASR recognizer for RealtimeSubtitle.

It keeps the proven 512-sample FireRed VAD path, bounded audio queue, serialized inference, partial
refresh policy and final-result reuse, while exposing a small callback API that
fits this application's Provider/AudioStreamer lifecycle.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
import logging
import queue
import threading
import time
from typing import Any, Callable
import unicodedata

import numpy as np

import realtime_subtitle.core.config as config
import realtime_subtitle.text.sentence_segmentation as sentence_segmentation
from . import LOCAL_INFERENCE_DISPLAY_NAMES, get_engine_runtime_issues
from .asr_cohere import CohereTranscribe2ASREngine
from .asr_qwen3 import Qwen3ASREngine
from .boundary_scout import (
    NemotronBoundaryScout,
    align_confirmed_prefix_to_scout,
)
from .model_manager import (
    get_selected_asr_model,
    get_semantic_boundary_model_path,
    is_asr_cached,
    is_asr_models_ready,
    is_firered_vad_cached,
    normalize_asr_model,
)
from .semantic_boundary import (
    BoundaryCommit,
    LocalAgreementBoundaryDetector,
    deduplicate_normalized_replay,
    strip_committed_prefix,
)
from .vad_processor import VADProcessor

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
VAD_CHUNK_SAMPLES = 512
VAD_CHUNK_DURATION = VAD_CHUNK_SAMPLES / SAMPLE_RATE


@dataclass(frozen=True, slots=True)
class _TranscriptionRequest:
    audio: np.ndarray
    is_final: bool
    present: bool
    voiced_seq: int
    stream_id: int
    # Text-level commits: text already finalized from this final's audio, and
    # the partial shown last, used if the final pass no longer lines up.
    committed: str = ""
    committed_trimmed: bool = False
    fallback: str = ""
    # Last live partial before this final was queued (used for repetition
    # runaway fallback and dropped-sentence protection on Cohere).
    last_partial: str = ""
    last_partial_raw: dict | None = None
    last_partial_audio_samples: int = 0


class LocalQwenRecognizer:
    """Local VAD + Qwen3-ASR with streaming partial/final callbacks."""

    def __init__(
        self,
        on_result: Callable[[str, bool, dict | None], None],
        on_error: Callable[[Exception], None],
        *,
        source_language: str = "auto",
        corpus_text: str | None = None,
        asr_model: str | None = None,
        engine_factory: Callable[[], Any] | None = None,
        enable_boundary_scout: bool = True,
        silence_only: bool = False,
    ) -> None:
        self._on_result = on_result
        self._on_error = on_error
        self._source_language = source_language or "auto"
        self._corpus_text = (corpus_text or "").strip()
        self._asr_model = normalize_asr_model(asr_model)
        self._engine_factory = engine_factory
        self._silence_only = silence_only
        self._enable_boundary_scout = bool(enable_boundary_scout)
        self._audio_queue: queue.Queue[bytes] = queue.Queue(maxsize=128)
        # ``send`` must never block behind model inference, but lifecycle
        # transitions still need a short gate around queue admission.  The
        # worker dequeues under ``_lock`` + this gate, so stop/pause cannot drain
        # later chunks before an earlier chunk that the worker has removed but
        # not yet processed.
        self._queue_gate = threading.Lock()
        self._audio_ready = threading.Event()
        self._worker: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._active_future: Future | None = None
        self._waiting_partial: _TranscriptionRequest | None = None
        self._waiting_finals: deque[_TranscriptionRequest] = deque()
        self._running = False
        self._paused = False
        self._lock = threading.RLock()
        self._transcription_idle = threading.Condition(self._lock)
        self._engine: Qwen3ASREngine | None = None
        self._vad = self._create_vad()
        self._pending_samples = np.array([], dtype=np.float32)
        self._last_partial_text = ""
        self._last_emitted_partial_text = ""
        self._last_partial_raw: dict | None = None
        self._last_partial_audio_samples = 0
        self._last_partial_time = 0.0
        self._last_boundary_scan_samples = 0
        self._silence_trigger_armed = True
        self._voiced_chunk_seq = 0
        self._last_partial_voiced_seq = -1
        self._stream_id = 0
        self._timeline_contiguous = True
        self._replayed_committed_text = ""
        self._replay_expected_suffix = ""
        self._replay_max_lexical_chars = 0
        # "text": a stable sentence is finalized at once while its audio stays
        # in the window; later hypotheses have it stripped, and the audio is
        # trimmed separately once enough of it has piled up.  "audio": the
        # original locate-then-cut commit.
        self._commit_mode = self._configured_commit_mode()
        self._window_committed_text = ""
        self._window_committed_seconds = 0.0
        # Whether the window start was cut into committed speech, so its
        # hypotheses may have lost the head of the committed text.
        self._window_trimmed = False
        self._unaligned_partials = 0
        self._boundary_detector = LocalAgreementBoundaryDetector(
            agreement_count=int(
                getattr(config, "LOCAL_SEMANTIC_BOUNDARY_STABLE_UPDATES", 2)
            ),
            min_prefix_nonspace_chars=4,
            min_right_context_nonspace_chars=int(
                getattr(config, "LOCAL_SEMANTIC_BOUNDARY_MIN_RIGHT_CHARS", 2)
            ),
            require_safe_replay_evidence=True,
            prefer_latest=True,
            lexical_agreement=bool(
                getattr(config, "LOCAL_SEMANTIC_BOUNDARY_LEXICAL_AGREEMENT", True)
            ),
        )
        self._boundary_scout: NemotronBoundaryScout | None = None
        self._boundary_scout_disabled = False
        self._scout_window_start_seconds = 0.0
        self._scout_vad_offset_seconds = 0.0
        self._semantic_stats = {
            "commits": 0,
            "trimmed_samples": 0,
            "scout_cuts": 0,
            "qwen_locator_cuts": 0,
            "locator_failures": 0,
            "text_commits": 0,
            "text_trims": 0,
            "trim_rejections": 0,
            "unaligned_hypotheses": 0,
            "dropped_prefix_commits": 0,
        }

    @staticmethod
    def _configured_commit_mode() -> str:
        mode = str(getattr(config, "LOCAL_SEMANTIC_COMMIT_MODE", "text")).strip().lower()
        return "audio" if mode == "audio" else "text"

    @staticmethod
    def _create_vad() -> VADProcessor:
        vad = VADProcessor(
            sample_rate=SAMPLE_RATE,
            threshold=float(config.LOCAL_VAD_THRESHOLD),
            min_speech_duration=float(config.LOCAL_VAD_MIN_SPEECH_DURATION),
            chunk_duration=VAD_CHUNK_DURATION,
            pre_speech_duration=float(config.VAD_PRE_SPEECH_DURATION),
        )
        vad.update_settings(
            {
                "vad_mode": config.LOCAL_VAD_MODE if config.VAD_ENABLED else "disabled",
                "vad_threshold": float(config.LOCAL_VAD_THRESHOLD),
                "min_speech_duration": float(config.LOCAL_VAD_MIN_SPEECH_DURATION),
                "silence_duration": max(0.05, float(config.LOCAL_VAD_SILENCE_DURATION)),
                "pre_speech_duration": float(config.VAD_PRE_SPEECH_DURATION),
            }
        )
        return vad

    @staticmethod
    def _input_cap_samples() -> int:
        return int(max(1.0, float(config.LOCAL_VAD_MAX_SPEECH_DURATION)) * SAMPLE_RATE)

    def set_source_language(self, language: str) -> None:
        with self._lock:
            self._source_language = str(language or "auto").strip() or "auto"
            if self._engine is not None and hasattr(self._engine, "set_language"):
                self._engine.set_language(self._source_language)

    def set_corpus_text(self, text: str | None) -> None:
        with self._lock:
            self._corpus_text = str(text or "").strip()
            if self._engine is not None and hasattr(self._engine, "set_corpus_text"):
                self._engine.set_corpus_text(self._corpus_text or None)

    def _ensure_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        if self._engine_factory is not None:
            engine = self._engine_factory()
            if hasattr(engine, "set_language"):
                engine.set_language(self._source_language)
            if hasattr(engine, "set_corpus_text"):
                engine.set_corpus_text(self._corpus_text or None)
            self._engine = engine
            return engine
        engine_id = self._asr_model or get_selected_asr_model()
        display_name = LOCAL_INFERENCE_DISPLAY_NAMES.get(engine_id, engine_id)
        if not is_asr_cached(engine_id):
            if not is_firered_vad_cached():
                raise RuntimeError("FireRed VAD 文件缺失，安装可能不完整，请重新安装。")
            issues = get_engine_runtime_issues(engine_id)
            if is_asr_models_ready(engine_id) and issues:
                raise RuntimeError(
                    f"{display_name} 模型已找到，但缺少本地推理依赖: " + ", ".join(issues)
                )
            runtime_label = "transcribe.cpp" if engine_id == "cohere-transcribe-2" else "llama.cpp"
            raise RuntimeError(f"{display_name} 模型或 {runtime_label} 运行时尚未就绪。")
        if engine_id == "cohere-transcribe-2":
            engine: Any = CohereTranscribe2ASREngine(corpus_text=self._corpus_text or None)
            engine.set_language(self._source_language)
        else:
            from .shared_asr import acquire_shared_qwen_asr
            engine = acquire_shared_qwen_asr(
                corpus_text=self._corpus_text or None,
                source_language=self._source_language,
            )
        self._engine = engine
        return engine

    def switch_asr_model(self, asr_model: str | None) -> None:
        """Switch to another local ASR model safely on the inference thread."""
        target = normalize_asr_model(asr_model)
        with self._lock:
            self._asr_model = target
            executor = self._executor
            if executor is None:
                old, self._engine = self._engine, None
                if old is not None:
                    old.unload()
                return

        def _swap() -> None:
            try:
                old = None
                with self._lock:
                    old, self._engine = self._engine, None
                if old is not None:
                    try:
                        old.unload()
                    except Exception:
                        logger.debug("Failed to unload previous ASR engine", exc_info=True)
                self._ensure_engine()
            except Exception as error:
                logger.exception("Failed to reload local ASR engine")
                self._on_error(error)

        executor.submit(_swap)

    def _semantic_boundary_enabled(self) -> bool:
        return not self._silence_only and bool(
            getattr(config, "LOCAL_INCREMENTAL_ASR", True)
            and getattr(config, "LOCAL_SEMANTIC_BOUNDARY_ENABLED", False)
        )

    def _ensure_boundary_scout(self) -> NemotronBoundaryScout | None:
        if not self._enable_boundary_scout:
            return None
        if (
            not self._semantic_boundary_enabled()
            or not getattr(config, "LOCAL_SEMANTIC_BOUNDARY_SCOUT_ENABLED", True)
            or self._boundary_scout_disabled
        ):
            return None
        if self._boundary_scout is not None:
            return self._boundary_scout

        model_dir = get_semantic_boundary_model_path(
            getattr(config, "LOCAL_SEMANTIC_BOUNDARY_MODEL_DIR", "")
        )
        if model_dir is None:
            logger.info(
                "[semantic-boundary] Nemotron timestamp sidecar model not found; "
                "using the Qwen prefix locator fallback"
            )
            self._boundary_scout_disabled = True
            return None
        try:
            self._boundary_scout = NemotronBoundaryScout(
                model_dir,
                num_threads=int(
                    getattr(config, "LOCAL_SEMANTIC_BOUNDARY_SCOUT_THREADS", 2)
                ),
                language=self._source_language,
            )
        except Exception as error:
            self._disable_boundary_scout(error)
            return None
        logger.info(
            "[semantic-boundary] Nemotron timestamp sidecar loaded from %s",
            model_dir,
        )
        return self._boundary_scout

    def _disable_boundary_scout(self, error: Exception) -> None:
        if not self._boundary_scout_disabled:
            logger.warning(
                "[semantic-boundary] Timestamp sidecar disabled; "
                "falling back to Qwen prefix location: %s",
                error,
            )
        self._boundary_scout = None
        self._boundary_scout_disabled = True

    def _start_boundary_scout_window(self, audio: np.ndarray) -> None:
        scout = self._ensure_boundary_scout()
        if scout is None:
            return
        try:
            snapshot = scout.reset()
            self._scout_window_start_seconds = snapshot.start_time
            self._scout_vad_offset_seconds = 0.0
            scout.feed(audio)
        except Exception as error:
            self._disable_boundary_scout(error)

    def _feed_boundary_scout(self, audio: np.ndarray) -> None:
        scout = self._boundary_scout
        if scout is None:
            return
        try:
            scout.feed(audio)
        except Exception as error:
            self._disable_boundary_scout(error)

    def _reset_boundary_state(self) -> None:
        self._boundary_detector.reset()
        self._last_boundary_scan_samples = 0

    def _transcribe(self, audio: np.ndarray, *, is_final: bool) -> tuple[str, dict] | None:
        started = time.monotonic()
        result = self._ensure_engine().transcribe(audio, update_context=is_final)
        logger.info(
            "[local-asr] %s %.2fs audio in %.0fms",
            "final" if is_final else "partial",
            audio.size / SAMPLE_RATE,
            (time.monotonic() - started) * 1000,
        )
        if not result:
            return None
        text = str(result.get("text") or "").strip()
        return (text, result) if text else None

    @staticmethod
    def _lexical_text(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
        return "".join(
            char
            for char in normalized
            if not char.isspace()
            and not unicodedata.category(char).startswith("P")
        )

    def _qwen_prefix_locator(
        self, audio: np.ndarray, confirmed_prefix: str
    ) -> float | None:
        """Bracket the end of a confirmed prefix with independent Qwen probes."""
        max_probes = int(
            getattr(config, "LOCAL_SEMANTIC_BOUNDARY_QWEN_LOCATOR_PROBES", 4)
        )
        if max_probes <= 0 or audio.size < SAMPLE_RATE:
            return None
        target = self._lexical_text(confirmed_prefix)
        if len(target) < 4:
            return None

        engine = self._ensure_engine()

        def contains_prefix(sample_count: int) -> bool:
            result = engine.probe_transcribe(audio[:sample_count])
            candidate = str((result or {}).get("text") or "")
            if self._replayed_committed_text:
                candidate = deduplicate_normalized_replay(
                    self._replayed_committed_text,
                    candidate,
                    expected_suffix=self._replay_expected_suffix,
                    max_overlap_lexical_chars=self._replay_max_lexical_chars,
                )
            return self._lexical_text(candidate).startswith(target)

        low = min(audio.size - 1, max(VAD_CHUNK_SAMPLES, SAMPLE_RATE // 2))
        try:
            # A predicate that is already true at 0.5s is not a useful audio
            # bracket; it is likely a language-model completion, so refuse to
            # turn it into a physical cut.
            if contains_prefix(low):
                return None
            high = audio.size
            # The live partial that produced ``confirmed_prefix`` may have used
            # a speculative draft, while locator probes deliberately do not.
            # Require the independent full-window probe to reproduce the
            # prefix before treating the predicate as a valid binary-search
            # bracket.  Otherwise an all-false search would incorrectly leave
            # ``high`` at the end of the window and cut there.
            if not contains_prefix(high):
                return None
            resolution = int(
                max(
                    0.08,
                    float(
                        getattr(
                            config,
                            "LOCAL_SEMANTIC_BOUNDARY_QWEN_LOCATOR_RESOLUTION_MS",
                            160,
                        )
                    )
                    / 1000.0,
                )
                * SAMPLE_RATE
            )
            for _ in range(max_probes):
                if high - low <= resolution:
                    break
                middle = (low + high) // 2
                if contains_prefix(middle):
                    high = middle
                else:
                    low = middle
            if high <= low:
                return None
            return high / SAMPLE_RATE
        except Exception:
            logger.warning(
                "[semantic-boundary] Qwen prefix locator failed",
                exc_info=True,
            )
            return None

    def _locate_boundary_seconds(
        self, commit: BoundaryCommit, audio: np.ndarray
    ) -> tuple[float, str] | None:
        if not self._timeline_contiguous:
            return None

        scout = self._boundary_scout
        if scout is not None:
            try:
                alignment = align_confirmed_prefix_to_scout(
                    commit.prefix, scout.snapshot
                )
            except Exception as error:
                self._disable_boundary_scout(error)
                alignment = None
            if alignment is not None:
                relative = (
                    self._scout_vad_offset_seconds
                    + alignment.cut_seconds
                    - self._scout_window_start_seconds
                )
                if 0.5 <= relative < self._vad.speech_samples / SAMPLE_RATE:
                    return relative, "nemotron_timestamp"

        located = self._qwen_prefix_locator(audio, commit.prefix)
        if located is not None:
            return located, "qwen_prefix_search"
        return None

    def _emit_final(
        self, text: str, raw: dict | None, *, keep_replay: bool = False
    ) -> None:
        if raw is None:
            raw = self._last_partial_raw
        self._finish_stream_state(keep_replay=keep_replay)
        self._on_result(text, True, raw)

    def _finish_stream_state(self, *, keep_replay: bool = False) -> None:
        """End one ASR utterance even if it produced no presentable final."""
        self._last_partial_text = ""
        self._last_emitted_partial_text = ""
        self._last_partial_raw = None
        self._last_partial_audio_samples = 0
        self._last_partial_voiced_seq = -1
        if not keep_replay:
            self._replayed_committed_text = ""
            self._replay_expected_suffix = ""
            self._replay_max_lexical_chars = 0
        self._reset_engine_draft()

    def _deduplicate_replay(
        self, text: str, raw: dict | None
    ) -> tuple[str, dict | None]:
        if not self._replayed_committed_text:
            return text, raw
        deduplicated = deduplicate_normalized_replay(
            self._replayed_committed_text,
            text,
            expected_suffix=self._replay_expected_suffix,
            max_overlap_lexical_chars=self._replay_max_lexical_chars,
        )
        if deduplicated == text:
            return text, raw
        updated_raw = dict(raw or {})
        updated_raw["text"] = deduplicated
        updated_raw["semantic_overlap_removed"] = True
        return deduplicated, updated_raw

    def _commit_semantic_boundary(
        self,
        commit: BoundaryCommit,
        *,
        audio: np.ndarray,
        raw: dict | None,
    ) -> bool:
        location = self._locate_boundary_seconds(commit, audio)
        if location is None:
            self._semantic_stats["locator_failures"] += 1
            self._boundary_detector.reset()
            logger.info(
                "[semantic-boundary] Stable text boundary was not mapped safely; "
                "keeping the existing VAD/timeout path"
            )
            return False

        boundary_seconds, method = location
        peek = self._vad.peek_buffer()
        if peek is None:
            self._boundary_detector.reset()
            return False
        current_audio, _duration = peek
        boundary_sample = int(round(boundary_seconds * SAMPLE_RATE))
        replay_samples = int(
            float(getattr(config, "LOCAL_SEMANTIC_BOUNDARY_REPLAY_MS", 800))
            / 1000.0
            * SAMPLE_RATE
        )
        trim_sample = max(0, boundary_sample - replay_samples)
        # Never turn a dubious locator into a near-empty prefix or tail.
        if trim_sample < SAMPLE_RATE // 2 or boundary_sample >= current_audio.size:
            self._semantic_stats["locator_failures"] += 1
            self._boundary_detector.reset()
            return False

        removed = self._vad.trim_prefix(trim_sample)
        tail_peek = self._vad.peek_buffer()
        if removed <= 0 or tail_peek is None:
            self._semantic_stats["locator_failures"] += 1
            self._boundary_detector.reset()
            return False
        tail_audio, _tail_duration = tail_peek
        boundary_offset = min(
            tail_audio.size, max(0, boundary_sample - removed)
        )

        # Any queued partial still describes the pre-cut window.  Invalidate it
        # before presenting the final-prefix -> suffix-partial barrier.
        self._waiting_partial = None
        self._stream_id += 1
        self._reset_boundary_state()
        self._replayed_committed_text = commit.prefix
        self._replay_expected_suffix = commit.suffix
        lexical_prefix_length = len(self._lexical_text(commit.prefix))
        lexical_per_second = lexical_prefix_length / max(0.5, boundary_seconds)
        self._replay_max_lexical_chars = max(
            4,
            int(
                round(
                    lexical_per_second
                    * (boundary_offset / SAMPLE_RATE)
                    * 2.0
                    + 4
                )
            ),
        )

        scout = self._boundary_scout
        if scout is not None:
            try:
                replay_for_scout = tail_audio[boundary_offset:]
                snapshot = scout.reset(replay_audio=replay_for_scout)
                self._scout_window_start_seconds = snapshot.start_time
                self._scout_vad_offset_seconds = boundary_offset / SAMPLE_RATE
            except Exception as error:
                self._disable_boundary_scout(error)

        self._semantic_stats["commits"] += 1
        self._semantic_stats["trimmed_samples"] += removed
        if method == "nemotron_timestamp":
            self._semantic_stats["scout_cuts"] += 1
        else:
            self._semantic_stats["qwen_locator_cuts"] += 1

        final_raw = dict(raw or {})
        final_raw["text"] = commit.prefix
        # The presentation layer uses this exact known suffix to hand the
        # same subtitle stream from a semantic final to its live replacement.
        final_raw["semantic_suffix_text"] = commit.suffix
        final_raw["semantic_boundary"] = {
            "method": method,
            "agreement_count": commit.agreement_count,
            "boundary_seconds": round(boundary_seconds, 4),
            "decision_window_seconds": round(audio.size / SAMPLE_RATE, 4),
            "trimmed_seconds": round(removed / SAMPLE_RATE, 4),
            "replay_seconds": round(boundary_offset / SAMPLE_RATE, 4),
        }
        logger.info(
            "[semantic-boundary] commit method=%s boundary=%.2fs trim=%.2fs "
            "replay=%.2fs prefix=%r",
            method,
            boundary_seconds,
            removed / SAMPLE_RATE,
            boundary_offset / SAMPLE_RATE,
            commit.prefix,
        )
        try:
            self._emit_final(commit.prefix, final_raw, keep_replay=True)

            # Do not make the user wait for another Qwen pass over the replay
            # tail. The detector's newest hypothesis already contains the
            # suffix, and the queued tail pass can revise it if needed.
            if commit.suffix.strip():
                suffix_raw = dict(raw or {})
                suffix_raw["text"] = commit.suffix
                self._last_partial_text = commit.suffix
                self._last_partial_raw = suffix_raw
                self._last_emitted_partial_text = commit.suffix
                # This is a text handoff, not a fresh recognition snapshot;
                # endpointing must still enqueue the real tail final.
                self._last_partial_voiced_seq = -1
                self._on_result(commit.suffix, False, suffix_raw)
        finally:
            # Preserve the actual replay PCM even if presentation raises. The
            # serialized queue remains the authority for later correction and
            # finalization.
            self._last_partial_time = time.monotonic()
            if tail_audio.size >= int(0.4 * SAMPLE_RATE):
                self._last_boundary_scan_samples = tail_audio.size
                self._enqueue_transcribe(tail_audio, is_final=False, present=True)
        return True

    def _strip_committed(
        self, text: str, raw: dict | None, committed: str, *, trimmed: bool
    ) -> tuple[str | None, dict | None]:
        """Drop the already finalized start of a full-window hypothesis."""
        if not committed:
            return text, raw
        # Matching a rewritten sentence by where it ends is only sound while
        # the window begins where the committed text begins: before any trim,
        # or after a trim that left exactly one committed sentence, which the
        # trim cut shortly before.
        pieces = sentence_segmentation.split_text_at_sentence_boundaries(committed)
        remainder = strip_committed_prefix(
            committed, text, sentence_end_fallback=not trimmed or len(pieces) == 1
        )
        if remainder is None:
            # A trim can cost the hypothesis its first committed words; the
            # later committed sentences must then still be there in full.
            for start in range(1, len(pieces)):
                remainder = strip_committed_prefix("".join(pieces[start:]), text)
                if remainder is not None:
                    break
        if remainder is None or remainder == text:
            return remainder, raw
        updated_raw = dict(raw or {})
        updated_raw["text"] = remainder
        updated_raw["semantic_overlap_removed"] = True
        return remainder, updated_raw

    def _commit_text_boundary(
        self,
        commit: BoundaryCommit,
        *,
        audio: np.ndarray,
        hypothesis: str,
        raw: dict | None,
    ) -> None:
        """Finalize a stable sentence prefix without touching the audio.

        The audio window keeps the committed speech; later hypotheses of the
        same window are aligned against it and only their remainder is shown.
        No probe runs here, so a commit never waits on extra ASR passes and a
        failed locate can no longer hold sentences back or cut real speech.
        """
        self._boundary_detector.reset()
        committed = self._window_committed_text
        self._window_committed_text = (
            f"{committed} {commit.prefix}" if committed else commit.prefix
        )
        # Where the committed speech ends, by its share of the hypothesis' words.
        total = len(self._lexical_text(hypothesis))
        if total:
            share = len(self._lexical_text(self._window_committed_text)) / total
            self._window_committed_seconds = audio.size / SAMPLE_RATE * min(1.0, share)
        self._semantic_stats["commits"] += 1
        self._semantic_stats["text_commits"] += 1

        final_raw = dict(raw or {})
        final_raw["text"] = commit.prefix
        final_raw["semantic_suffix_text"] = commit.suffix
        final_raw["semantic_boundary"] = {
            "method": "text_agreement",
            "agreement_count": commit.agreement_count,
            "decision_window_seconds": round(audio.size / SAMPLE_RATE, 4),
            "committed_seconds": round(self._window_committed_seconds, 4),
        }
        logger.info(
            "[semantic-boundary] text commit window=%.2fs committed~%.2fs prefix=%r",
            audio.size / SAMPLE_RATE,
            self._window_committed_seconds,
            commit.prefix,
        )
        # Not _emit_final: the window and its decoding draft stay alive.
        self._on_result(commit.prefix, True, final_raw)
        suffix_raw = dict(raw or {})
        suffix_raw["text"] = commit.suffix
        self._last_partial_text = commit.suffix
        self._last_partial_raw = suffix_raw
        self._last_emitted_partial_text = commit.suffix
        self._last_partial_audio_samples = int(audio.size)
        if commit.suffix.strip():
            self._on_result(commit.suffix, False, suffix_raw)
        self._maybe_trim_committed_audio()

    def _maybe_trim_committed_audio(self) -> None:
        """Drop audio of committed speech once enough of it has piled up.

        The cut goes shortly before the estimated start of the newest
        committed sentence (and at least ``margin`` before the committed end),
        at the quietest VAD chunk nearby.  That sentence then keeps its audio
        and some left context, so later hypotheses still reproduce it well
        enough to be aligned, even when the words the cut ran through come
        out garbled.  One probe transcribes the audio up to the cut; the cut
        is applied only if that probe is fully contained in the committed
        text and some committed text is still left after it, i.e. by that
        probe the removed audio held only committed speech.
        """
        if not self._timeline_contiguous:
            return
        min_seconds = float(getattr(config, "LOCAL_SEMANTIC_TRIM_MIN_SECONDS", 6.0))
        if self._window_committed_seconds < min_seconds:
            return
        peek = self._vad.peek_buffer()
        if peek is None:
            return
        current_audio, _duration = peek
        margin = float(getattr(config, "LOCAL_SEMANTIC_TRIM_MARGIN_SECONDS", 2.0))
        committed = self._window_committed_text
        newest = sentence_segmentation.split_text_at_sentence_boundaries(committed)[-1]
        total = max(1, len(self._lexical_text(committed)))
        newest_start = self._window_committed_seconds * (
            1.0 - len(self._lexical_text(newest)) / total
        )
        first_target = min(newest_start - 0.5, self._window_committed_seconds - margin)
        engine = self._ensure_engine()
        for attempt in range(2):
            target = first_target - 1.5 * attempt
            if target < 2.0:
                break
            cut = self._vad.quietest_offset(
                int((target - 0.4) * SAMPLE_RATE), int(target * SAMPLE_RATE)
            )
            if cut <= SAMPLE_RATE or cut >= current_audio.size:
                break
            try:
                probe = engine.probe_transcribe(current_audio[:cut])
            except Exception:
                logger.warning("[semantic-boundary] trim probe failed", exc_info=True)
                return
            probe_text = str((probe or {}).get("text") or "")
            remainder = strip_committed_prefix(probe_text, self._window_committed_text)
            if (
                not self._lexical_text(probe_text)
                or remainder is None
                or len(self._lexical_text(remainder)) < 4
            ):
                self._semantic_stats["trim_rejections"] += 1
                continue
            removed = self._vad.trim_prefix(cut)
            if removed <= 0:
                return
            # The queued partial and the decoding draft describe the pre-trim
            # window.
            self._waiting_partial = None
            self._stream_id += 1
            self._reset_engine_draft()
            self._window_committed_text = remainder
            self._window_committed_seconds = max(
                0.0, self._window_committed_seconds - removed / SAMPLE_RATE
            )
            self._last_boundary_scan_samples = max(
                0, self._last_boundary_scan_samples - removed
            )
            self._last_partial_audio_samples = max(
                0, self._last_partial_audio_samples - removed
            )
            self._window_trimmed = True
            self._semantic_stats["text_trims"] += 1
            self._semantic_stats["trimmed_samples"] += removed
            logger.info(
                "[semantic-boundary] trim %.2fs; committed audio left ~%.2fs, text left=%r",
                removed / SAMPLE_RATE,
                self._window_committed_seconds,
                remainder,
            )
            return

    def _final_text_after_commits(
        self, text: str, raw: dict | None, request: _TranscriptionRequest
    ) -> tuple[str, dict | None]:
        stripped, raw = self._strip_committed(
            text, raw, request.committed, trimmed=request.committed_trimmed
        )
        if not stripped and request.fallback.strip():
            # The full-window pass no longer lines up with, or adds nothing
            # to, the finalized text.  Finalize what is on screen instead of
            # leaving it pending or dropping it.
            if stripped is None:
                self._semantic_stats["unaligned_hypotheses"] += 1
            return request.fallback, dict(raw or {}, text=request.fallback)
        return stripped or "", raw

    def _partial_text_after_commits(
        self, text: str, raw: dict | None
    ) -> tuple[str | None, dict | None]:
        stripped, stripped_raw = self._strip_committed(
            text, raw, self._window_committed_text, trimmed=self._window_trimmed
        )
        if stripped is not None:
            self._unaligned_partials = 0
            return stripped, stripped_raw
        self._semantic_stats["unaligned_hypotheses"] += 1
        self._unaligned_partials += 1
        if self._unaligned_partials < 3:
            # Keep the current display; the next pass usually realigns.
            logger.info(
                "[semantic-boundary] hypothesis does not continue committed text "
                "%r; holding display: %r",
                self._window_committed_text[-80:],
                text[:120],
            )
            return None, raw
        # Persistently unaligned: stop hiding text rather than freeze the
        # live caption.  Worst case the committed sentence shows twice.
        logger.warning(
            "[semantic-boundary] hypotheses stopped matching committed text %r; "
            "showing them in full",
            self._window_committed_text,
        )
        self._window_committed_text = ""
        self._window_committed_seconds = 0.0
        self._window_trimmed = False
        self._unaligned_partials = 0
        return text, raw

    def _is_dropped_sentence(
        self,
        prev_text: str,
        new_text: str,
        prev_samples: int,
        new_samples: int,
    ) -> bool:
        """Detect when an unanchored ASR (e.g. Cohere) drops a complete prior
        sentence after a second speaker enters the same VAD window."""
        if not getattr(self._engine, "REQUIRES_DROPPED_PREFIX_GUARD", False):
            return False
        prev_clean = str(prev_text or "").strip()
        new_clean = str(new_text or "").strip()
        if not prev_clean or not new_clean:
            return False
        if prev_samples <= 0 or (new_samples - prev_samples) < int(0.35 * SAMPLE_RATE):
            return False
        prev_lex = self._lexical_text(prev_clean)
        new_lex = self._lexical_text(new_clean)
        if len(prev_lex) < 2 or not new_lex:
            return False
        prev_trimmed = prev_clean.rstrip(sentence_segmentation.CLOSING_QUOTE_CHARS)
        ends_sentence = bool(
            prev_trimmed and prev_trimmed[-1] in sentence_segmentation.SENTENCE_END_CHARS
        )
        if not ends_sentence and len(prev_lex) < 6:
            return False
        matched = sum(
            block.size
            for block in SequenceMatcher(None, prev_lex, new_lex, autojunk=False).get_matching_blocks()
        )
        return (matched / len(prev_lex)) < 0.25

    def _commit_dropped_previous_partial(
        self,
        prev_text: str,
        prev_raw: dict | None,
        prev_samples: int,
    ) -> int:
        """Finalize a sentence that the newest hypothesis dropped, and trim its
        audio from the VAD buffer so the new speaker decodes cleanly alone."""
        final_raw = dict(prev_raw or {})
        final_raw["text"] = prev_text
        self._semantic_stats["dropped_prefix_commits"] += 1
        self._boundary_detector.reset()
        self._last_emitted_partial_text = ""
        logger.info(
            "[local-asr] previous sentence dropped by new hypothesis; "
            "finalizing prev=%r (at %.2fs)",
            prev_text[:80],
            prev_samples / SAMPLE_RATE,
        )
        self._on_result(prev_text, True, final_raw)

        removed = 0
        if self._timeline_contiguous and self._vad.is_speaking:
            peek = self._vad.peek_buffer()
            if peek is not None:
                current_audio, _duration = peek
                lo = max(0, prev_samples - int(0.35 * SAMPLE_RATE))
                hi = min(current_audio.size, prev_samples + int(0.15 * SAMPLE_RATE))
                cut = self._vad.quietest_offset(lo, hi) if hi > lo else prev_samples
                if (
                    cut >= int(0.3 * SAMPLE_RATE)
                    and (current_audio.size - cut) >= int(0.25 * SAMPLE_RATE)
                ):
                    removed = self._vad.trim_prefix(cut)
                    if removed > 0:
                        self._waiting_partial = None
                        self._stream_id += 1
                        self._reset_engine_draft()
                        self._window_committed_text = ""
                        self._window_committed_seconds = 0.0
                        self._window_trimmed = False
                        self._unaligned_partials = 0
                        self._last_boundary_scan_samples = max(
                            0, current_audio.size - removed
                        )
                        self._semantic_stats["trimmed_samples"] += removed
                        logger.info(
                            "[local-asr] trimmed %.2fs of finalized speaker audio after drop",
                            removed / SAMPLE_RATE,
                        )
        if removed == 0 and self._commit_mode == "text":
            committed = self._window_committed_text
            self._window_committed_text = (
                f"{committed} {prev_text}" if committed else prev_text
            )
            self._window_committed_seconds = max(
                self._window_committed_seconds, prev_samples / SAMPLE_RATE
            )
        return removed

    def _apply_partial(
        self,
        request: _TranscriptionRequest,
        text: str,
        raw: dict | None,
        full_text: str,
    ) -> None:
        removed = 0
        if text and self._is_dropped_sentence(
            self._last_partial_text,
            text,
            self._last_partial_audio_samples,
            request.audio.size,
        ):
            removed = self._commit_dropped_previous_partial(
                self._last_partial_text,
                self._last_partial_raw,
                self._last_partial_audio_samples,
            )

        self._last_partial_voiced_seq = request.voiced_seq
        self._last_partial_raw = raw
        self._last_partial_text = text
        self._last_partial_audio_samples = max(0, int(request.audio.size) - removed)
        decision: BoundaryCommit | None = None
        if (
            text
            and self._semantic_boundary_enabled()
            and self._vad.is_speaking
            and request.audio.size >= self._semantic_cut_min_samples()
        ):
            decision = self._boundary_detector.observe(text)

        # Present the complete current hypothesis before any physical
        # boundary lookup. The Qwen-prefix locator can run several
        # independent probes, so it must never delay source text we already
        # know.
        if request.present and text and text != self._last_emitted_partial_text:
            self._last_emitted_partial_text = text
            self._on_result(text, False, raw)
        if decision is None:
            return
        if self._commit_mode == "text":
            self._commit_text_boundary(
                decision, audio=request.audio, hypothesis=full_text, raw=raw
            )
        else:
            self._commit_semantic_boundary(decision, audio=request.audio, raw=raw)

    def _on_transcription_done(
        self, future: Future, *, request: _TranscriptionRequest
    ) -> None:
        failure: Exception | None = None
        try:
            payload = future.result()
        except Exception as error:  # runtime safety
            logger.exception("Local Qwen ASR failed")
            failure = error
            payload = None

        with self._lock:
            try:
                if payload is None and request.is_final and request.fallback.strip():
                    # A text-mode final pass that came back empty must still
                    # finalize the rows already on screen.
                    payload = ("", None)
                if payload is not None:
                    text, raw = payload
                    if request.is_final:
                        req_last_partial = str(getattr(request, "last_partial", "") or "")
                        req_last_partial_raw = getattr(request, "last_partial_raw", None)
                        req_last_partial_samples = int(
                            getattr(request, "last_partial_audio_samples", 0) or 0
                        )
                        if (
                            isinstance(raw, dict)
                            and raw.get("repetition_runaway")
                            and req_last_partial.strip()
                        ):
                            logger.warning(
                                "[local-asr] final hit repetition runaway; "
                                "reusing last clean partial %r",
                                req_last_partial[:80],
                            )
                            fallback_raw = dict(req_last_partial_raw or raw)
                            fallback_raw["text"] = req_last_partial
                            fallback_raw.pop("repetition_runaway", None)
                            text, raw = req_last_partial, fallback_raw
                        elif self._commit_mode == "text":
                            text, raw = self._final_text_after_commits(text, raw, request)
                        else:
                            text, raw = self._deduplicate_replay(text, raw)
                        if text:
                            if self._is_dropped_sentence(
                                req_last_partial,
                                text,
                                req_last_partial_samples,
                                request.audio.size,
                            ):
                                prev_raw = dict(req_last_partial_raw or {})
                                prev_raw["text"] = req_last_partial
                                self._semantic_stats["dropped_prefix_commits"] += 1
                                logger.info(
                                    "[local-asr] final dropped previous sentence; "
                                    "finalizing prev=%r before final=%r",
                                    req_last_partial[:80],
                                    text[:80],
                                )
                                self._on_result(req_last_partial, True, prev_raw)
                            self._emit_final(text, raw)
                    elif request.stream_id == self._stream_id:
                        full_text = text
                        if self._commit_mode == "text":
                            text, raw = self._partial_text_after_commits(text, raw)
                        else:
                            text, raw = self._deduplicate_replay(text, raw)
                        if text is not None:
                            self._apply_partial(request, text, raw, full_text)
                elif request.is_final or request.stream_id == self._stream_id:
                    self._last_partial_voiced_seq = -1
            except Exception as error:
                failure = error
                logger.exception("Local Qwen ASR result callback failed")
            finally:
                if request.is_final:
                    # A semantic cut's pre-roll belongs only to the suffix
                    # utterance closed by this final request.  End that replay
                    # epoch even when ASR returns None/empty or raises, or the
                    # next independent utterance could lose a coincidentally
                    # matching prefix.
                    self._finish_stream_state()
                # One bad presentation callback must not strand later finals or
                # leave stop() waiting forever on a non-empty FIFO.
                self._try_start_transcribe_locked()

        if failure is not None:
            try:
                self._on_error(failure)
            except Exception:
                logger.exception("Local Qwen ASR error callback failed")

    def _try_start_transcribe_locked(self) -> None:
        if self._executor is None:
            self._transcription_idle.notify_all()
            return
        if self._active_future is not None and not self._active_future.done():
            return
        if self._waiting_finals:
            request = self._waiting_finals.popleft()
        elif self._waiting_partial is not None:
            request, self._waiting_partial = self._waiting_partial, None
        else:
            self._active_future = None
            self._transcription_idle.notify_all()
            return
        self._active_future = self._executor.submit(
            self._transcribe, request.audio, is_final=request.is_final
        )
        self._active_future.add_done_callback(
            lambda done, req=request: self._on_transcription_done(done, request=req)
        )

    def _wait_for_transcriptions(self) -> None:
        """Let the serialized partial/final request chain drain before shutdown."""
        with self._transcription_idle:
            while (
                self._waiting_finals
                or self._waiting_partial is not None
                or (
                    self._active_future is not None
                    and not self._active_future.done()
                )
            ):
                self._transcription_idle.wait(timeout=0.2)

    def _enqueue_transcribe(
        self,
        audio: np.ndarray,
        *,
        is_final: bool,
        present: bool = True,
        stream_id: int | None = None,
        committed: str = "",
        committed_trimmed: bool = False,
        fallback: str = "",
        last_partial: str = "",
        last_partial_raw: dict | None = None,
        last_partial_audio_samples: int = 0,
    ) -> None:
        if audio.size == 0:
            return
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qwen-asr")
            request_stream_id = self._stream_id if stream_id is None else int(stream_id)
            request = _TranscriptionRequest(
                audio=audio.copy(),
                is_final=is_final,
                present=bool(present),
                voiced_seq=self._voiced_chunk_seq,
                stream_id=request_stream_id,
                committed=committed,
                committed_trimmed=committed_trimmed,
                fallback=fallback,
                last_partial=last_partial,
                last_partial_raw=last_partial_raw,
                last_partial_audio_samples=last_partial_audio_samples,
            )
            if is_final:
                self._waiting_finals.append(request)
                if (
                    self._waiting_partial is not None
                    and self._waiting_partial.stream_id == request_stream_id
                ):
                    self._waiting_partial = None
            else:
                previous = self._waiting_partial
                if previous is not None and previous.stream_id == request_stream_id:
                    request = _TranscriptionRequest(
                        audio=request.audio,
                        is_final=False,
                        present=request.present or previous.present,
                        voiced_seq=request.voiced_seq,
                        stream_id=request.stream_id,
                    )
                self._waiting_partial = request
            self._try_start_transcribe_locked()

    def _semantic_cut_min_samples(self) -> int:
        # Prefix location runs extra ASR probes. Amortize that work over a
        # useful audio span, then cut at the latest confirmed sentence end.
        # A shorter user-configured hard cap should still leave time to cut.
        # A text-level commit runs no probe, so it only needs real speech.
        if self._commit_mode == "text":
            seconds = max(0.5, float(getattr(config, "LOCAL_SEMANTIC_TEXT_COMMIT_MIN_AUDIO_SECONDS", 1.5)))
        else:
            seconds = max(1.0, float(getattr(config, "LOCAL_SEMANTIC_BOUNDARY_MIN_AUDIO_SECONDS", 8.0)))
        return min(int(seconds * SAMPLE_RATE), max(SAMPLE_RATE, self._input_cap_samples() // 2))

    def _maybe_emit_partial(self) -> None:
        if not config.LOCAL_INCREMENTAL_ASR or self._audio_queue.qsize() >= 8:
            return
        silence = self._vad.current_silence_duration
        if silence <= 0:
            self._silence_trigger_armed = True
        window_samples = self._vad.speech_samples
        if window_samples < SAMPLE_RATE:
            return
        now = time.monotonic()
        elapsed = now - self._last_partial_time
        min_interval = float(config.LOCAL_INCREMENTAL_MIN_UPDATE_INTERVAL)
        fallback = max(min_interval, float(config.LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL))
        trigger_silence = float(config.LOCAL_INCREMENTAL_TRIGGER_SILENCE_MS) / 1000.0
        silence_hit = trigger_silence > 0 and self._silence_trigger_armed and silence >= trigger_silence
        present = (silence_hit and elapsed >= min_interval) or (
            not silence_hit and elapsed >= fallback
        )

        scan_due = False
        if self._semantic_boundary_enabled():
            scan_interval = float(
                getattr(config, "LOCAL_SEMANTIC_BOUNDARY_SCAN_INTERVAL", 1.0)
            )
            if self._boundary_detector.has_provisional_boundary:
                scan_interval = min(
                    scan_interval,
                    float(
                        getattr(
                            config,
                            "LOCAL_SEMANTIC_BOUNDARY_CONFIRM_INTERVAL",
                            0.35,
                        )
                    ),
                )
            else:
                # Ordinary scans must not bypass the pause-first update
                # cadence. A known boundary may still get a quick confirming
                # scan so safe audio trimming does not wait another full gap.
                scan_interval = max(scan_interval, fallback)
            scan_interval_samples = int(
                scan_interval * SAMPLE_RATE
            )
            scan_due = (
                window_samples - self._last_boundary_scan_samples
                >= max(VAD_CHUNK_SAMPLES, scan_interval_samples)
            )
        # Semantic scans are live source hypotheses, not invisible background
        # work. Their result may revise the displayed text and is also what
        # supplies the second agreement observation for a safe commit.
        present = present or scan_due
        if not present:
            return
        # Building the VAD snapshot copies the full growing window. Do it only
        # after the time/size gates above say that an ASR request is due.
        peek = self._vad.peek_buffer()
        if peek is None:
            return
        audio, _duration = peek
        if present and silence_hit:
            self._silence_trigger_armed = False
        if present:
            self._last_partial_time = now
        if scan_due or present:
            self._last_boundary_scan_samples = audio.size
        self._enqueue_transcribe(audio, is_final=False, present=present)

    def _try_reuse_partial_as_final(self) -> str | None:
        if not config.LOCAL_INCREMENTAL_ASR:
            return None
        if self._voiced_chunk_seq != self._last_partial_voiced_seq:
            return None
        return self._last_partial_text.strip() or None

    def _reset_engine_draft(self) -> None:
        if self._engine is not None:
            try:
                self._engine.reset_draft()
            except Exception:
                logger.debug("Failed to reset Qwen ASR draft", exc_info=True)

    def _finish_vad_segment(self, segment: np.ndarray) -> None:
        old_stream_id = self._stream_id
        self._stream_id += 1
        if (
            self._waiting_partial is not None
            and self._waiting_partial.stream_id == old_stream_id
        ):
            self._waiting_partial = None
        self._reset_boundary_state()
        self._last_partial_time = time.monotonic()
        self._silence_trigger_armed = True
        self._timeline_contiguous = True
        committed = self._window_committed_text
        committed_trimmed = self._window_trimmed
        self._window_committed_text = ""
        self._window_committed_seconds = 0.0
        self._window_trimmed = False
        self._unaligned_partials = 0

        reused = self._try_reuse_partial_as_final()
        if reused is not None:
            self._emit_final(reused, self._last_partial_raw)
        else:
            self._enqueue_transcribe(
                segment,
                is_final=True,
                present=True,
                stream_id=old_stream_id,
                committed=committed,
                committed_trimmed=committed_trimmed,
                fallback=self._last_partial_text if committed else "",
                last_partial=self._last_partial_text,
                last_partial_raw=self._last_partial_raw,
                last_partial_audio_samples=self._last_partial_audio_samples,
            )

    def _process_chunk(self, chunk: np.ndarray) -> None:
        if self._vad.is_speaking and self._vad.speech_samples >= self._input_cap_samples():
            # Close the capped window before consuming this real chunk.  The
            # old zero-padding approach discarded live speech until the VAD
            # accumulated enough fake silence to endpoint.
            capped = self._vad.force_flush()
            if capped is not None:
                self._finish_vad_segment(capped)
        was_speaking = self._vad.is_speaking
        segment = self._vad.process_chunk(chunk)
        if self._vad.is_speaking and self._vad._silence_counter == 0:
            self._voiced_chunk_seq += 1
        if segment is not None:
            self._finish_vad_segment(segment)
            return
        if self._vad.is_speaking:
            if not was_speaking:
                self._last_partial_time = time.monotonic()
                peek = self._vad.peek_buffer()
                if peek is not None:
                    self._start_boundary_scout_window(peek[0])
            else:
                self._feed_boundary_scout(chunk)
            self._maybe_emit_partial()

    def _feed_samples(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        if self._pending_samples.size:
            samples = np.concatenate([self._pending_samples, samples])
        offset = 0
        while offset + VAD_CHUNK_SAMPLES <= len(samples):
            self._process_chunk(samples[offset : offset + VAD_CHUNK_SAMPLES])
            offset += VAD_CHUNK_SAMPLES
        self._pending_samples = samples[offset:].copy()

    @staticmethod
    def _pcm_to_float32(data: bytes) -> np.ndarray:
        return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0

    def _drain_audio_queue_locked(self) -> None:
        chunks: list[np.ndarray] = []
        while True:
            try:
                chunks.append(self._pcm_to_float32(self._audio_queue.get_nowait()))
            except queue.Empty:
                break
        if chunks:
            self._feed_samples(np.concatenate(chunks))

    def _finalize_current_segment_locked(self) -> None:
        if self._pending_samples.size:
            padded = np.pad(self._pending_samples, (0, VAD_CHUNK_SAMPLES - len(self._pending_samples)))
            self._process_chunk(padded)
            self._pending_samples = np.array([], dtype=np.float32)
        segment = self._vad.force_flush() if self._vad.is_speaking else self._vad.flush()
        if segment is not None:
            self._finish_vad_segment(segment)
        self._last_partial_time = time.monotonic()
        self._silence_trigger_armed = True

    def _worker_loop(self) -> None:
        try:
            while True:
                self._audio_ready.wait(timeout=0.2)
                with self._lock:
                    with self._queue_gate:
                        if not self._running:
                            return
                        if self._paused:
                            self._audio_ready.clear()
                            continue
                        try:
                            data = self._audio_queue.get_nowait()
                        except queue.Empty:
                            self._audio_ready.clear()
                            continue
                        if self._audio_queue.empty():
                            self._audio_ready.clear()
                    self._feed_samples(self._pcm_to_float32(data))
        except Exception as error:
            logger.exception("Local audio worker failed")
            self._on_error(error)

    def start(self) -> None:
        with self._lock:
            self._ensure_engine()
            self._ensure_boundary_scout()
            if self._running:
                return
            with self._queue_gate:
                # Never carry capture bytes from an earlier stopped/error
                # session into a new ASR timeline.
                self._audio_queue = queue.Queue(maxsize=128)
                self._audio_ready.clear()
                self._paused = False
                self._running = True
            self._stream_id = 0
            self._pending_samples = np.array([], dtype=np.float32)
            self._reset_engine_draft()
            self._last_partial_text = ""
            self._last_emitted_partial_text = ""
            self._last_partial_raw = None
            self._last_partial_audio_samples = 0
            self._last_partial_time = time.monotonic()
            self._last_boundary_scan_samples = 0
            self._silence_trigger_armed = True
            self._voiced_chunk_seq = 0
            self._last_partial_voiced_seq = -1
            self._timeline_contiguous = True
            self._replayed_committed_text = ""
            self._replay_expected_suffix = ""
            self._replay_max_lexical_chars = 0
            self._commit_mode = self._configured_commit_mode()
            self._window_committed_text = ""
            self._window_committed_seconds = 0.0
            self._window_trimmed = False
            self._unaligned_partials = 0
            self._reset_boundary_state()
            self._waiting_partial = None
            self._waiting_finals.clear()
            self._active_future = None
            for name in self._semantic_stats:
                self._semantic_stats[name] = 0
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qwen-asr")
            self._worker = threading.Thread(target=self._worker_loop, name="LocalQwenAudio", daemon=True)
            self._worker.start()

    def stop(self) -> None:
        # Close admission before draining.  A send already inside the tiny gate
        # completes first and is therefore included in the drain; later sends
        # observe ``_running=False`` and are rejected.
        with self._queue_gate:
            self._running = False
            self._paused = False
        self._audio_ready.set()
        with self._lock:
            self._drain_audio_queue_locked()
            self._finalize_current_segment_locked()
        if self._worker is not None:
            self._worker.join(timeout=5.0)
            self._worker = None
        if self._executor is not None:
            # A final queued by ``_finalize_current_segment_locked`` can sit
            # behind an already-running partial.  Keep the executor accepting
            # callback-scheduled work until that FIFO chain is truly empty.
            self._wait_for_transcriptions()
            self._executor.shutdown(wait=True)
            self._executor = None
        self._active_future = None
        self._waiting_partial = None
        self._waiting_finals.clear()
        with self._lock:
            if self._engine is not None:
                try:
                    self._engine.unload()
                finally:
                    self._engine = None
            logger.info("[semantic-boundary] session stats: %s", self._semantic_stats)
            self._boundary_scout = None
            self._vad.reset()
            self._reset_boundary_state()

    def pause(self) -> None:
        with self._queue_gate:
            self._paused = True
        with self._lock:
            self._drain_audio_queue_locked()
            self._finalize_current_segment_locked()

    def resume(self) -> None:
        with self._queue_gate:
            self._paused = False
        self._audio_ready.set()

    def send(self, data: bytes) -> None:
        """WebSocket-compatible sink used directly by AudioStreamer."""
        if not data:
            return
        with self._queue_gate:
            if not self._running or self._paused:
                return
            try:
                self._audio_queue.put_nowait(data)
            except queue.Full:
                self._timeline_contiguous = False
                logger.warning(
                    "[local-asr] Audio queue overflow: semantic audio trimming is "
                    "disabled until the next VAD segment"
                )
                try:
                    self._audio_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._audio_queue.put_nowait(data)
                except queue.Full:
                    return
            self._audio_ready.set()
