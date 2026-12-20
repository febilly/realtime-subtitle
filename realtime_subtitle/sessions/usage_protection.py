"""Usage-protection duration tracker for Soniox recognition sessions.

Tracks two active-recognition timers within a single use session:
1. ``max_session``: cumulative active recognition duration for the session.
   Silence sleep freezes accumulation while disconnected (no quota spent)
   without resetting the timer; waking resumes from the saved total.
2. ``max_same_lang``: active recognition duration spent while speech matches
   the translation target language (only active when translation is enabled).
   - Starts accumulating once a complete sentence whose source language equals
     the translation target language finishes.
   - Once a complete sentence whose source language differs from the target
     language finishes, a continuous 1-minute (60 s) reset countdown starts
     (the same-language timer keeps running rather than pausing). If 1 full
     minute passes with no target-language original text, the same-language
     timer resets to zero and stops. If target-language original text appears
     before the 1 minute elapses, the reset countdown is cancelled.

When either limit is hit (or recognition is paused/stopped), both timers reset
to zero and recognition stays paused until the user resumes.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from realtime_subtitle.core.config import (
    SONIOX_SAME_LANG_RESET_SECONDS,
    normalize_language_code,
)


class UsageProtectionTracker:
    """Thread-safe duration tracker for Soniox usage protection."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        same_lang_reset_seconds: float = SONIOX_SAME_LANG_RESET_SECONDS,
    ) -> None:
        self._clock = clock
        self._same_lang_reset_seconds = max(0.0, float(same_lang_reset_seconds))
        self._lock = threading.Lock()
        self._active = False
        self._active_since: float | None = None
        self._total_seconds = 0.0
        self._same_lang_seconds = 0.0
        self._same_lang_active = False
        self._diff_lang_reset_active = False
        self._diff_lang_reset_elapsed = 0.0
        self._triggered_limit: str | None = None

    def _now(self, now: float | None) -> float:
        return self._clock() if now is None else float(now)

    def _reset_same_lang_locked(self) -> None:
        self._same_lang_seconds = 0.0
        self._same_lang_active = False
        self._diff_lang_reset_active = False
        self._diff_lang_reset_elapsed = 0.0

    def _advance_locked(
        self,
        now: float,
        *,
        max_same_lang_seconds: float | None = None,
    ) -> None:
        if not self._active:
            return
        delta = 0.0
        if self._active_since is not None:
            delta = max(0.0, now - self._active_since)
            self._total_seconds += delta
        self._active_since = now

        if not self._same_lang_active or delta <= 0.0:
            return

        if not self._diff_lang_reset_active:
            self._same_lang_seconds += delta
            return

        reset_remaining = max(0.0, self._same_lang_reset_seconds - self._diff_lang_reset_elapsed)
        if delta < reset_remaining:
            self._same_lang_seconds += delta
            self._diff_lang_reset_elapsed += delta
            return

        # Reached the 1-minute continuous non-same-language reset boundary.
        # If the same-language limit was already hit *before* the reset point,
        # keep the limit-reaching value so check_limit triggers instead of resetting.
        same_lang_at_reset = self._same_lang_seconds + reset_remaining
        if (
            max_same_lang_seconds is not None
            and max_same_lang_seconds > 0
            and same_lang_at_reset >= max_same_lang_seconds
        ):
            self._same_lang_seconds = same_lang_at_reset
            self._diff_lang_reset_elapsed = self._same_lang_reset_seconds
            return

        self._reset_same_lang_locked()

    def reset(self) -> None:
        """Clear both timers and all tracking state."""
        with self._lock:
            self._active = False
            self._active_since = None
            self._total_seconds = 0.0
            self._reset_same_lang_locked()
            self._triggered_limit = None

    def on_stream_active(self, *, now: float | None = None) -> None:
        """Mark the Soniox stream as actively recognizing audio."""
        ts = self._now(now)
        with self._lock:
            if self._active:
                self._advance_locked(ts)
                return
            self._active = True
            self._active_since = ts

    def on_stream_inactive(self, *, now: float | None = None) -> None:
        """Freeze timers while sleeping on silence or between reconnects."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts)
            self._active = False
            self._active_since = None

    def on_original_text_observed(
        self,
        *,
        source_lang: str,
        target_lang: str,
        translation_active: bool,
        now: float | None = None,
    ) -> None:
        """Cancel an active 1-minute reset countdown when target-language original text appears."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts)
            if not translation_active:
                self._reset_same_lang_locked()
                return
            if not self._same_lang_active or not self._diff_lang_reset_active:
                return
            src = normalize_language_code(source_lang)
            tgt = normalize_language_code(target_lang)
            if src and tgt and src == tgt:
                self._diff_lang_reset_active = False
                self._diff_lang_reset_elapsed = 0.0

    def on_sentence_completed(
        self,
        *,
        source_lang: str,
        target_lang: str,
        translation_active: bool,
        now: float | None = None,
    ) -> None:
        """Update same-language timing after a completed source sentence."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts)
            if not translation_active:
                self._reset_same_lang_locked()
                return

            src = normalize_language_code(source_lang)
            tgt = normalize_language_code(target_lang)
            if not src or not tgt:
                return

            if src == tgt:
                self._same_lang_active = True
                self._diff_lang_reset_active = False
                self._diff_lang_reset_elapsed = 0.0
            elif self._same_lang_active and not self._diff_lang_reset_active:
                self._diff_lang_reset_active = True
                self._diff_lang_reset_elapsed = 0.0

    def on_translation_config_changed(
        self,
        *,
        translation_active: bool,
        target_changed: bool = False,
        now: float | None = None,
    ) -> None:
        """Reset same-language timer when translation turns off or target changes."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts)
            if not translation_active or target_changed:
                self._reset_same_lang_locked()

    def check_limit(
        self,
        *,
        max_session_seconds: float | None,
        max_same_lang_seconds: float | None,
        now: float | None = None,
    ) -> str | None:
        """Return 'max_session' or 'max_same_lang' once a configured limit is hit."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts, max_same_lang_seconds=max_same_lang_seconds)
            if self._triggered_limit is not None:
                return None
            if (
                max_session_seconds is not None
                and max_session_seconds > 0
                and self._total_seconds >= max_session_seconds
            ):
                self._triggered_limit = "max_session"
                return "max_session"
            if (
                max_same_lang_seconds is not None
                and max_same_lang_seconds > 0
                and self._same_lang_seconds >= max_same_lang_seconds
            ):
                self._triggered_limit = "max_same_lang"
                return "max_same_lang"
            return None

    def seconds_until_next_limit(
        self,
        *,
        max_session_seconds: float | None,
        max_same_lang_seconds: float | None,
        now: float | None = None,
    ) -> float | None:
        """Seconds remaining until the earliest active limit or reset deadline, or None."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts, max_same_lang_seconds=max_same_lang_seconds)
            if not self._active or self._triggered_limit is not None:
                return None
            candidates: list[float] = []
            if max_session_seconds is not None and max_session_seconds > 0:
                candidates.append(max(0.0, max_session_seconds - self._total_seconds))
            if self._same_lang_active:
                if max_same_lang_seconds is not None and max_same_lang_seconds > 0:
                    candidates.append(max(0.0, max_same_lang_seconds - self._same_lang_seconds))
                if self._diff_lang_reset_active:
                    candidates.append(
                        max(0.0, self._same_lang_reset_seconds - self._diff_lang_reset_elapsed)
                    )
            return min(candidates) if candidates else None

    def snapshot(self, *, now: float | None = None) -> dict[str, float | bool | str | None]:
        """Return current durations and state (for diagnostics/tests)."""
        ts = self._now(now)
        with self._lock:
            self._advance_locked(ts)
            return {
                "active": self._active,
                "total_seconds": self._total_seconds,
                "same_lang_seconds": self._same_lang_seconds,
                "same_lang_active": self._same_lang_active,
                "diff_lang_reset_active": self._diff_lang_reset_active,
                "diff_lang_reset_elapsed": self._diff_lang_reset_elapsed,
                "triggered_limit": self._triggered_limit,
            }
