"""
Gemini会话模块 - 管理与Gemini Live Translation服务的WebSocket会话
"""
import asyncio
import math
import re
import time
from typing import Optional

import realtime_subtitle.core.config as config  # noqa: F401  (tests reach the config stub through this module)
from realtime_subtitle.core.config import (
    GEMINI_STREAM_DURATION_SECONDS,
    is_llm_refine_available,
    normalize_language_code,
    GEMINI_FULLWIDTH_PUNCT_FIX,
    TARGET_LANG_1,
    TARGET_LANG_2,
)
from realtime_subtitle.audio.audio_router import AudioSendRouter
from realtime_subtitle.sessions.stream_session_runtime import StreamState as _StreamState
import realtime_subtitle.sessions.gemini_client as gemini_client
import realtime_subtitle.text.sentence_segmentation as sentence_segmentation
from realtime_subtitle.outputs.osc_manager import osc_manager
from realtime_subtitle.outputs.osc_draft import OscDraftPublisher
from realtime_subtitle.sessions.realtime_session_base import RealtimeSessionBase

# Half-width ASCII punctuation -> full-width, applied only when wedged between
# two CJK (Han) characters (see fix_fullwidth_punctuation_between_cjk).
HALFWIDTH_TO_FULLWIDTH_PUNCT = {",": "，", ".": "。", "?": "？", "!": "！"}
# Absorbing the other side's next queued sentence(s) into a closing pair must
# bring its translation/source length at least 1.5x closer to the recent ratio.
_GEMINI_RESYNC_GAIN = math.log(1.5)
_GEMINI_RATIO_DECAY = 0.8
# A row is skipped as already translated with the previous one when counting
# its source in brings the previous pair at least this much closer to the
# recent ratio.
_GEMINI_ABSORB_GAIN = math.log(1.5)
# ... or at least this much closer when the incoming translated sentence is
# complete and fits the next row's source _GEMINI_FIT_GAIN better than this
# row's (it is the next row's translation).
_GEMINI_ABSORB_WEAK_GAIN = math.log(1.1)
_GEMINI_FIT_GAIN = math.log(2.0)
# A translation that reached a sentence end after its source ended takes this
# long without new translated text to count as complete (only finalization,
# i.e. LLM refine and OSC, waits for it; the display never does).
_GEMINI_TRANSLATION_SETTLE_SECONDS = 1.5
# When the next source sentence has already started, translated text after a
# finished-looking translation still continues it only if that translation is
# at most 1/_GEMINI_SPLIT_RATIO of the length the recent ratio predicts and its
# source has at least _GEMINI_SPLIT_MIN_SOURCE letters (short sentences make
# the ratio too noisy; the same floor guards _gemini_row_absorbed). Gemini
# often translates one source sentence as two.
_GEMINI_SPLIT_RATIO = 2.0
_GEMINI_SPLIT_MIN_SOURCE = 8
# A sentence whose source ended without any translation stops waiting for one
# this long after a later source sentence has started (Gemini sometimes leaves
# a short sentence untranslated or folds it into its neighbour's translation).
_GEMINI_UNTRANSLATED_SECONDS = 4.0

_CJK_JA_CHAR_CLASS = (
    r"㐀-䶿一-鿿豈-﫿" # CJK Ideographs (Han characters)
    r"\u3040-\u309F"  # Hiragana
    r"\u30A0-\u30FF"  # Katakana
    r"\u31F0-\u31FF"  # Katakana phonetic extensions
    r"\uFF66-\uFF9D"  # Halfwidth Katakana
)
FULLWIDTH_PUNCT_AFTER_CJK_JA_RE = re.compile(
    rf"(?<=[{_CJK_JA_CHAR_CLASS}])([,.?!])"
)
# Gemini streams sentence-ending punctuation as its own chunk with a leading
# space (e.g. "…ごめん" then " 。"), which renders as "…ごめん 。". A space directly
# before East Asian punctuation is always spurious, so strip it. Only ASCII /
# ideographic spaces are removed (not newlines).
EAST_ASIAN_PUNCT_NO_LEADING_SPACE = "。、，！？：；．…‥｡､」』）】〕》〉〗〙｣"
SPACE_BEFORE_EAST_ASIAN_PUNCT_RE = re.compile(
    rf"[ \t　]+(?=[{EAST_ASIAN_PUNCT_NO_LEADING_SPACE}])"
)


# Characters of scripts written without spaces between words (Han, kana) plus
# CJK / full-width punctuation. Gemini 4 Live Translate transcribes Japanese
# with a space between every word ("思い出せ ない 。"); no Chinese or Japanese
# text needs a space between two of these.
_CJK_SPACING_CHAR_CLASS = (
    _CJK_JA_CHAR_CLASS
    + r"ー"         # Katakana-Hiragana prolonged sound mark
    + r"　-〿"  # CJK symbols and punctuation
    + r"！-･"  # Full-width forms and half-width CJK punctuation
)
_SPACE = r"[ \t　]+"
SPACE_BETWEEN_CJK_RE = re.compile(
    rf"(?<=[{_CJK_SPACING_CHAR_CLASS}]){_SPACE}(?=[{_CJK_SPACING_CHAR_CLASS}0-9,.?!])"
    rf"|(?<=[0-9]){_SPACE}(?=[{_CJK_SPACING_CHAR_CLASS}])"
)
# Japanese is written without spaces around embedded Latin words either
# ("Steam OSを使う"), unlike Chinese where that space is a style choice.
SPACE_BETWEEN_LATIN_AND_CJK_RE = re.compile(
    rf"(?<=[A-Za-z]){_SPACE}(?=[{_CJK_SPACING_CHAR_CLASS}])"
    rf"|(?<=[{_CJK_SPACING_CHAR_CLASS}]){_SPACE}(?=[A-Za-z])"
)
# A space right after a CJK sentence / clause mark ("没错， Valve") is spurious
# whatever follows it.
SPACE_AFTER_EAST_ASIAN_PUNCT_RE = re.compile(rf"(?<=[。、，！？：；｡､]){_SPACE}")
CJK_SPACING_CHAR_RE = re.compile(rf"[{_CJK_SPACING_CHAR_CLASS}]")


def strip_spaces_between_cjk(
    text: str, prev_char: Optional[str] = None, language: Optional[str] = None,
) -> str:
    """Remove word spaces Gemini puts between Han / kana characters.

    ``prev_char`` is the last character of the previous chunk of the same
    stream, so a chunk that starts with a space after CJK text is fixed too.
    A trailing space after CJK text is dropped as well: whether it separates
    two CJK words is only known with the next chunk, and a space between CJK
    and Latin text is optional anyway. For Japanese (``language`` "ja") the
    spaces around embedded Latin words go as well.
    """
    value = "" if text is None else str(text)
    if not value:
        return value
    prefix = prev_char or ""
    combined = SPACE_BETWEEN_CJK_RE.sub("", prefix + value)
    combined = SPACE_AFTER_EAST_ASIAN_PUNCT_RE.sub("", combined)
    if language == "ja":
        combined = SPACE_BETWEEN_LATIN_AND_CJK_RE.sub("", combined)
    stripped = combined.rstrip(" \t　")
    if stripped != combined and stripped and CJK_SPACING_CHAR_RE.fullmatch(stripped[-1]):
        combined = stripped
    if prefix and combined.startswith(prefix):
        return combined[len(prefix):]
    return combined


def fix_fullwidth_punctuation_after_cjk_ja(text: str, prev_char: Optional[str] = None) -> str:
    """Convert a half-width , . ? ! to its full-width form when it is preceded
    by a CJK (Han) or Japanese (Hiragana/Katakana) character. If prev_char is provided,
    it is treated as the character preceding text (to handle chunk boundaries)."""
    value = "" if text is None else str(text)
    if not GEMINI_FULLWIDTH_PUNCT_FIX or not value:
        return value

    if prev_char:
        combined = prev_char + value
        fixed = FULLWIDTH_PUNCT_AFTER_CJK_JA_RE.sub(
            lambda m: HALFWIDTH_TO_FULLWIDTH_PUNCT[m.group(1)], combined
        )
        return fixed[len(prev_char):]
    else:
        return FULLWIDTH_PUNCT_AFTER_CJK_JA_RE.sub(
            lambda m: HALFWIDTH_TO_FULLWIDTH_PUNCT[m.group(1)], value
        )


def strip_space_before_east_asian_punctuation(text: str) -> str:
    """Remove spaces/tabs that sit immediately before East Asian punctuation,
    e.g. "…ごめん 。" -> "…ごめん。"."""
    value = "" if text is None else str(text)
    if not value:
        return value
    return SPACE_BEFORE_EAST_ASIAN_PUNCT_RE.sub("", value)


def normalize_gemini_text(
    text: str, prev_char: Optional[str] = None, language: Optional[str] = None,
) -> str:
    """Apply all per-token cleanups to Gemini's returned source/translation text."""
    value = strip_spaces_between_cjk(text, prev_char, language)
    value = strip_space_before_east_asian_punctuation(value)
    return fix_fullwidth_punctuation_after_cjk_ja(value, prev_char)


class GeminiSession(RealtimeSessionBase):
    """Gemini会话管理器"""

    PROVIDER_NAME = "Gemini"
    CONFIG_PREFIX = "GEMINI"
    CLIENT_MODULE = "realtime_subtitle.sessions.gemini_client"
    # Gemini Live Translation specifies 100 ms PCM chunks at 16 kHz.
    CHUNK_SIZE = 1600
    # Gemini's transcription streams carry no speaker separation.
    _GEMINI_SPEAKER = "1"

    def __init__(self, logger, broadcast_callback):
        super().__init__(logger, broadcast_callback)
        # Tokens of the latest response, split at sentence boundaries before
        # they are routed to their rows.
        self._gemini_token_queues: dict[str, list[dict]] = {"original": [], "translation": []}
        # Sentences ("rows") not finalized yet, oldest first (see
        # _new_gemini_row).
        self._gemini_rows: list[dict] = []
        # Whether the display line currently open has source text, i.e. the
        # next source sentence needs a line break first.
        self._gemini_line_has_source = False
        # The row that received translated text last (kept after it is
        # finalized; see _gemini_row_absorbed).
        self._gemini_last_translated_row: dict | None = None
        # Decayed (source, translation) alnum-char totals of recent pairs.
        self._gemini_ratio_history: tuple[float, float] = (0.0, 0.0)
        self._last_input_language = ""
        self._last_char_original = None
        self._last_char_translation = None

    # --- RealtimeSessionBase hooks ---

    def _clear_segmentation_state(self) -> None:
        super()._clear_segmentation_state()
        for queue in self._gemini_token_queues.values():
            queue.clear()
        self._gemini_rows = []
        self._gemini_line_has_source = False
        self._gemini_last_translated_row = None

    def _reset_run_state(self) -> None:
        self._last_input_language = ""
        self._last_char_original = None
        self._last_char_translation = None

    def _close_ws(self, ws, reason: str) -> None:
        ws.close(reason)

    def _request_stream_finalize(self, ws) -> None:
        ws.finalize()

    def _warmup_response_ends_stream(self, stream: _StreamState, res) -> bool:
        if isinstance(res, dict) and res.get("error"):
            error = res.get("error") or {}
            print(f"⚠️  Gemini warmup error {error.get('code')}: {error.get('message', '')}")
            return True
        if isinstance(res, dict) and ("goAway" in res or "go_away" in res):
            print(f"⚠️  Gemini warmup stream #{stream.index} received goAway")
            return True
        return False

    def _two_way_pair(self) -> tuple[str, str]:
        return TARGET_LANG_1, TARGET_LANG_2

    def _live_osc_preview_suppressed(self) -> bool:
        return self.get_llm_refine_mode() == "translate"

    def set_translation_target_lang(self, lang: str) -> tuple[bool, str]:
        from realtime_subtitle.core.config import canonicalize_language_code, is_supported_language_code

        canonical = canonicalize_language_code(lang)
        if not is_supported_language_code(canonical):
            return False, f"Unsupported translation target language: {lang}"

        previous = self.translation_target_lang
        self.translation_target_lang = canonical
        if previous != canonical:
            print(f"🌐 Translation target language updated: {previous} -> {canonical}")
        return True, "ok"
    
    # --- Sentence pairing ------------------------------------------------
    #
    # Gemini streams the source transcript and its translation as two
    # independent text streams, and the translation trails the source (Gemini
    # 4 Live Translate by up to ~2.5 s per sentence). Every source sentence
    # opens its own display line as soon as it starts. Each token is stamped
    # with the id of the sentence ("row") it belongs to when it arrives, so a
    # translation that is still streaming keeps filling its own line while the
    # next source sentence already shows below it: the frontends place
    # translated text by that id, not by position. Nothing is held back and no
    # shown text moves; a translated sentence assigned to the wrong row is the
    # accepted cost.

    def _new_gemini_row(self) -> dict:
        self._llm_sentence_counter += 1
        row = {
            "id": f"{self._llm_sentence_session_id}-{self._llm_sentence_counter}",
            "source": [],
            "translation": [],
            "source_closed": False,
            "translation_closed": False,
            # The translation reached a sentence end. Whether the next
            # translated text still belongs here is decided when it arrives
            # (see _gemini_translation_continues).
            "translation_ended": False,
            "translation_ended_at": None,
            "source_closed_at": None,
            # Source weight of later rows whose translation turned out to be
            # in this row (see _gemini_row_absorbed).
            "covered_source": 0,
            # _gemini_ratio() just before this row's own lengths entered it.
            "ratio_before": None,
        }
        self._gemini_rows.append(row)
        return row

    def _gemini_buffer(self) -> dict:
        """Context of the open sentence on each side (sentence-boundary
        decisions and the live OSC preview read it)."""
        return self._sentence_buffers.setdefault(
            self._GEMINI_SPEAKER, {"original_tokens": [], "translation_tokens": []},
        )

    def _gemini_source_row(self) -> dict:
        for row in self._gemini_rows:
            if not row["source_closed"]:
                return row
        return self._new_gemini_row()

    def _gemini_open_translation_row(self) -> dict | None:
        for row in self._gemini_rows:
            if not row["translation_closed"]:
                return row
        return None

    def _gemini_translation_row(self, incoming: str = "") -> dict:
        """Row the next translated text (``incoming``) belongs to: the oldest
        row whose translation is not complete (sentences pair up in order)."""
        while True:
            row = self._gemini_open_translation_row()
            if row is None:
                # The translation runs ahead of the source: its row exists
                # before the source sentence that will fill it.
                return self._new_gemini_row()
            if not row["translation"] and self._gemini_row_absorbed(row, incoming):
                row["translation_closed"] = True
                continue
            if row["translation_ended"] and not self._gemini_translation_continues(row):
                row["translation_closed"] = True
                continue
            row["translation_ended"] = False
            row["translation_ended_at"] = None
            return row

    def _gemini_translation_continues(self, row: dict) -> bool:
        """Whether new translated text continues ``row``, whose translation
        already reached a sentence end."""
        if not row["source_closed"]:
            # The source is still speaking: more translation will follow.
            return True
        index = self._gemini_rows.index(row)
        if not any(later["source"] for later in self._gemini_rows[index + 1:]):
            # The translation trails its source, so text that arrives before
            # the next source sentence has started cannot be its translation.
            return True
        ratio = self._gemini_ratio()
        source = self._gemini_row_weight(row, "source")
        translation = self._gemini_row_weight(row, "translation")
        if not ratio or source < _GEMINI_SPLIT_MIN_SOURCE or translation <= 0:
            return False
        return ratio * source >= _GEMINI_SPLIT_RATIO * translation

    def _gemini_expects_translation(self, source_tokens: list[dict]) -> bool:
        if (self.translation or "none") == "none":
            return False
        # Same-language speech is echoed as "translation" when echo is on.
        if getattr(config, "GEMINI_ECHO_TARGET_LANGUAGE", False):
            return True
        return self._expects_translation_stream(source_tokens)

    @staticmethod
    def _gemini_text_weight(text: str) -> int:
        return sum(1 for char in text if char.isalnum())

    def _gemini_row_weight(self, row: dict, side: str) -> int:
        return self._gemini_text_weight(self._join_token_texts(row[side]))

    def _gemini_ratio(self) -> float | None:
        """Translation/source length ratio of recent completed pairs."""
        source, translation = self._gemini_ratio_history
        if source <= 0 or translation <= 0:
            return None
        return translation / source

    def _gemini_row_absorbed(self, row: dict, incoming: str = "") -> bool:
        """Whether the translation of ``row`` already came with the previous
        translated row.

        One translated sentence often covers two source sentences. Then the
        previous row's translation is far longer than the recent ratio
        predicts for its source, and counting this row's source in brings it
        clearly back in line. Checked when the next translated text arrives,
        once this row's source is complete; skipping the row keeps every
        later sentence paired with its own translation.
        """
        previous = self._gemini_last_translated_row
        if previous is None or not row["source_closed"]:
            return False
        # The ratio from before the previous row was finalized: its own
        # (possibly over-long) pair must not move the yardstick.
        ratio = previous["ratio_before"] if previous["ratio_before"] is not None else self._gemini_ratio()
        translation = self._gemini_row_weight(previous, "translation")
        source = self._gemini_row_weight(previous, "source") + previous["covered_source"]
        extra = self._gemini_row_weight(row, "source")
        if not ratio or translation <= 0 or source < _GEMINI_SPLIT_MIN_SOURCE or extra <= 0:
            return False

        def deviation(src: float) -> float:
            return abs(math.log(translation / (ratio * src)))

        gain = deviation(source) - deviation(source + extra)
        if gain < _GEMINI_ABSORB_GAIN and not (
            gain >= _GEMINI_ABSORB_WEAK_GAIN and self._gemini_incoming_fits_next_row(row, incoming, ratio)
        ):
            return False
        previous["covered_source"] += extra
        return True

    def _gemini_incoming_fits_next_row(self, row: dict, incoming: str, ratio: float) -> bool:
        """Whether a complete translated sentence that would start ``row``
        fits the next row's source far better than this row's."""
        if not incoming.strip() or not self._is_sentence_ending_punctuation(incoming.rstrip()):
            return False
        index = self._gemini_rows.index(row)
        following = next((later for later in self._gemini_rows[index + 1:] if later["source_closed"]), None)
        weight = self._gemini_text_weight(incoming)
        if following is None or weight <= 0:
            return False

        def deviation(candidate: dict) -> float:
            return abs(math.log(weight / (ratio * max(1, self._gemini_row_weight(candidate, "source")))))

        return deviation(row) - deviation(following) >= _GEMINI_FIT_GAIN

    def _end_gemini_sentence(self, status: str, outgoing: list[dict]) -> None:
        """One side reached the end of a sentence."""
        buffer = self._gemini_buffer()
        now = time.monotonic()
        if status == "original":
            buffer["original_tokens"] = []
            row = next((r for r in self._gemini_rows if not r["source_closed"]), None)
            if row is None or not row["source"]:
                return
            row["source_closed"] = True
            row["source_closed_at"] = now
            # The line break comes with the source sentence end; the
            # translation keeps filling this line by its id.
            outgoing.append(self._make_separator_token("punctuation"))
            self._gemini_line_has_source = False
            if not self._gemini_expects_translation(row["source"]):
                row["translation_closed"] = True
            return
        buffer["translation_tokens"] = []
        row = self._gemini_open_translation_row()
        if row is None or not row["translation"]:
            return
        row["translation_ended"] = True
        row["translation_ended_at"] = now

    def _route_gemini_token(self, status: str, token: dict, outgoing: list[dict]) -> None:
        buffer = self._gemini_buffer()
        if status == "original":
            row = self._gemini_source_row()
            if not row["source"]:
                if self._gemini_line_has_source:
                    # The previous source sentence ended without a boundary
                    # (it was closed by a timeout or a turn end).
                    outgoing.append(self._make_separator_token("punctuation"))
                self._gemini_line_has_source = True
            row["source"].append(token)
            buffer["original_tokens"].append(token)
        else:
            row = self._gemini_translation_row(str(token.get("text") or ""))
            row["translation"].append(token)
            buffer["translation_tokens"].append(token)
            self._gemini_last_translated_row = row
        token["llm_sentence_id"] = row["id"]
        outgoing.append(token)

    def _split_queued_gemini_token(self, queue: list[dict]) -> None:
        """Split a batch with buffered context, preserving every character.

        Context keeps a decimal, abbreviation or quote opened in an earlier
        response from being mistaken for a sentence boundary in this response.
        """
        token = queue[0]
        text = str(token.get("text") or "")
        context = self._sentence_context_text_for_token({**token, "text": ""})
        pieces = sentence_segmentation.split_text_at_sentence_boundaries(context + text)
        offset = 0
        start = 0
        tokens = []
        for piece in pieces:
            offset += len(piece)
            end = offset - len(context)
            if end > start:
                tokens.append({**token, "text": text[start:end]})
                start = end
        queue[:1] = tokens

    def _consume_gemini_side(self, status: str, outgoing: list[dict]) -> None:
        """Route one side's queued tokens to their rows, sentence by sentence."""
        queue = self._gemini_token_queues[status]
        while queue:
            self._split_queued_gemini_token(queue)
            token = queue[0]
            # A whole batch may continue an abbreviation and then carry
            # on with ordinary words ("a." + "m. tomorrow. Next"). The
            # pending-boundary helper expects one small token, so resolve
            # that wait against the abbreviation prefix of this batch.
            previous = self._sentence_context_text_for_token({**token, "text": ""})
            probe = token
            if sentence_segmentation.text_ends_with_abbreviation_prefix(previous):
                for index, char in enumerate(token["text"]):
                    if char == "." and sentence_segmentation.text_continues_abbreviation(
                        previous, token["text"][:index + 1],
                    ):
                        probe = {**token, "text": token["text"][:index + 1]}
                        break
            if self._pending_boundaries.flush_before_token(probe):
                self._end_gemini_sentence(status, outgoing)
                continue
            context = self._sentence_context_text_for_token(token)
            ending = self._pending_boundaries.is_token_sentence_ending(
                queue, 0, context_text=context,
                is_internal_token=self._is_internal_token, source_as_output=True,
            )
            self._pending_boundaries.mark_after_token(
                queue, 0, context_text=context,
                is_internal_token=self._is_internal_token, source_as_output=True,
            )
            queue.pop(0)
            self._route_gemini_token(status, token, outgoing)
            if ending:
                self._end_gemini_sentence(status, outgoing)

    def _close_due_gemini_rows(self, now: float) -> None:
        for row in self._gemini_rows:
            settled = self._gemini_settle_deadline(row)
            if settled is not None and now >= settled:
                row["translation_closed"] = True
                continue
            deadline = self._gemini_untranslated_deadline(row)
            if deadline is not None and now >= deadline:
                # Gemini left this sentence untranslated (or merged it into a
                # neighbour's translation): stop routing translation to it.
                row["translation_closed"] = True

    def _gemini_settle_deadline(self, row: dict) -> float | None:
        """When a finished-looking translation counts as complete although
        no next translated text decided it (see _GEMINI_TRANSLATION_SETTLE_SECONDS)."""
        if row["translation_closed"] or not row["translation_ended"] or not row["source_closed"]:
            return None
        return max(row["translation_ended_at"], row["source_closed_at"]) + _GEMINI_TRANSLATION_SETTLE_SECONDS

    def _gemini_untranslated_deadline(self, row: dict) -> float | None:
        """When a row whose source ended without any translation stops
        waiting for one. Only once a later source sentence exists: until
        then, any translation that arrives is this row's."""
        if not row["source_closed"] or row["translation"] or row["translation_closed"]:
            return None
        index = self._gemini_rows.index(row)
        if not any(later["source"] for later in self._gemini_rows[index + 1:]):
            return None
        return row["source_closed_at"] + _GEMINI_UNTRANSLATED_SECONDS

    def _gemini_seconds_until_deadline(self) -> float | None:
        """Time until a row timeout is due, so a quiet stream still closes it."""
        deadlines = []
        for row in self._gemini_rows:
            for deadline in (self._gemini_settle_deadline(row), self._gemini_untranslated_deadline(row)):
                if deadline is not None:
                    deadlines.append(deadline)
        if not deadlines:
            return None
        return max(0.001, min(deadlines) - time.monotonic())

    def _finalize_complete_gemini_rows(self) -> None:
        while self._gemini_rows and self._gemini_rows[0]["source_closed"] and self._gemini_rows[0]["translation_closed"]:
            row = self._gemini_rows.pop(0)
            self._finalize_gemini_row(row)
        if not self._gemini_rows:
            self._reset_osc_live_state(self._GEMINI_SPEAKER)

    def _drain_gemini_sentence_tokens(self, *, hard_end: bool) -> list[dict]:
        """Route queued tokens; finalize rows whose both sides are done."""
        outgoing: list[dict] = []
        # Source first: the translation of a batch follows its source.
        self._consume_gemini_side("original", outgoing)
        self._consume_gemini_side("translation", outgoing)
        self._close_due_gemini_rows(time.monotonic())

        if hard_end:
            # A turn boundary closes everything, punctuated or not. No open
            # sentence may leak into the next turn.
            for row in self._gemini_rows:
                if row["source"] or row["translation"]:
                    row["source_closed"] = True
                    row["translation_closed"] = True
            self._gemini_rows = [row for row in self._gemini_rows if row["source"] or row["translation"]]
            if self._gemini_line_has_source:
                outgoing.append(self._make_separator_token("punctuation"))
                self._gemini_line_has_source = False
            self._sentence_buffers.pop(self._GEMINI_SPEAKER, None)
            self._pending_boundaries.clear_speaker(self._GEMINI_SPEAKER)

        self._finalize_complete_gemini_rows()
        return outgoing

    def _adjust_receive_timeout(self, receive_timeout: float | None) -> float | None:
        deadline = self._gemini_seconds_until_deadline()
        if deadline is None:
            return receive_timeout
        if receive_timeout is None:
            return deadline
        return min(receive_timeout, deadline)

    def _on_receive_timeout(self) -> None:
        if self._gemini_seconds_until_deadline() is None or not self.loop:
            return
        self._emit_gemini_tokens(self._drain_gemini_sentence_tokens(hard_end=False), self.loop)

    def _emit_gemini_tokens(self, emitted_tokens: list[dict], loop, non_final_tokens=None) -> bool:
        outgoing_final_tokens = [self._minify_token(t, is_final=True) for t in emitted_tokens]
        for token in outgoing_final_tokens:
            if token.get("llm_sentence_id"):
                # The backend assigned this id on purpose: place the token in
                # the row with that id even after that row looks complete.
                token["pair_by_id"] = True
        if emitted_tokens and not self.is_paused:
            self.logger.write_to_log([t for t in emitted_tokens if not t.get("is_separator")])
        # 暂停时也显示，只是不记录
        return self._broadcast_token_update(loop, outgoing_final_tokens, [], non_final_tokens or [])

    def _finalize_gemini_row(self, row: dict) -> bool:
        """LLM refine, OSC and transcript for one finished row."""
        original_tokens = row["source"]
        translation_tokens = row["translation"]
        source = self._gemini_row_weight(row, "source") + row["covered_source"]
        translation = self._gemini_row_weight(row, "translation")
        row["ratio_before"] = self._gemini_ratio()
        if source > 0 and translation > 0:
            history = self._gemini_ratio_history
            self._gemini_ratio_history = (
                history[0] * _GEMINI_RATIO_DECAY + source,
                history[1] * _GEMINI_RATIO_DECAY + translation,
            )
        if not original_tokens or not self.loop:
            return False
        asyncio.run_coroutine_threadsafe(
            self._finalize_sentence_async(
                self._GEMINI_SPEAKER, original_tokens, translation_tokens, row["id"],
            ),
            self.loop,
        )
        return True

    async def _finalize_sentence_async(self, speaker: str, original_tokens: list, translation_tokens: list, sentence_id: str | None = None):
        """异步执行 LLM 改进与 OSC 发送"""
        source = self._join_token_texts(original_tokens)
        translation = self._join_token_texts(translation_tokens)

        if not source:
            return

        self._broadcast_foreign_speech(source, original_tokens)

        fallback_to_source = not translation and self._can_use_source_as_translation(original_tokens)
        display_translation = translation if translation else (source if fallback_to_source else "")

        mode = self.get_llm_refine_mode()
        start_ms, end_ms = self._extract_wall_timing_ms(original_tokens)
        source_lang = self._infer_source_language(original_tokens) or ""
        llm_active = is_llm_refine_available() and mode != "off" and bool(translation)
        initial_translation = "" if (llm_active and mode == "translate") else translation
        self._record_transcript_sentence(
            sentence_id,
            start_ms,
            end_ms,
            source,
            source_language=source_lang,
            translation=initial_translation,
        )

        if not display_translation:
            return

        context_items = self._get_dynamic_context_items()

        utterance_target_lang = (
            self._osc_translation_language_for_comparison(original_tokens)
            or normalize_language_code(self.get_translation_target_lang())
        )

        # 混合: push the fast built-in draft to the chatbox immediately (before the
        # LLM), so viewers never wait on refine latency; a high/critical refine
        # replaces that same line afterwards. 准确 publishes once, after the LLM.
        osc_pub = OscDraftPublisher(
            osc_manager,
            enabled=self.get_osc_translation_enabled(),
            wants_draft=(mode != "translate"),
        )
        osc_pub.send_draft(self._select_osc_text(display_translation, source, original_tokens))

        refined_translation = display_translation
        no_change = True

        if llm_active:
            try:
                if mode == "refine":
                    refine_kwargs = self._target_lang_kwargs(self._perform_refine, utterance_target_lang)

                    result = await self._perform_refine(
                        source, translation, context_items, **refine_kwargs
                    )
                    if result.get("status") == "ok" and not result.get("no_change"):
                        refined_translation = result.get("refined_translation") or translation
                        no_change = False
                elif mode == "translate":
                    translate_kwargs = self._target_lang_kwargs(self._perform_translate, utterance_target_lang)

                    result = await self._perform_translate(
                        source, context_items, **translate_kwargs
                    )
                    if result.get("status") == "ok":
                        translated = (result.get("translation") or "").strip()
                        if translated:
                            refined_translation = translated
                        else:
                            refined_translation = translation
                        no_change = False
            except Exception as error:
                if mode == "translate":
                    refined_translation = translation
                    no_change = False
                print(f"LLM refine error: {error}")

        await self.broadcast_callback({
            "type": "refine_result",
            "sentence_id": sentence_id,
            "source": source,
            "original_translation": display_translation,
            "refined_translation": refined_translation if not no_change else None,
            "no_change": no_change,
        })

        if not no_change:
            effective_trans = "" if fallback_to_source else refined_translation
            self._update_transcript_translation(sentence_id, effective_trans)

        osc_pub.publish_final(
            self._select_osc_text(refined_translation, source, original_tokens),
            no_change=no_change,
        )

        self._remember_refine_context({"source": source, "translation": refined_translation})

    def set_translation_mode(self, mode: str) -> tuple[bool, str, bool]:
        """Apply the unified 翻译模式 (fast/accurate/hybrid), mirroring the soniox
        session. 混合 shows the built-in draft and refines it in place (internal
        refine); 准确 does a full LLM translate. Gemini always keeps its built-in
        translation on, so no stream restart is ever needed here."""
        normalized = str(mode or "").strip().lower()
        mapping = {"fast": "off", "accurate": "translate", "hybrid": "refine"}
        if normalized not in mapping:
            return False, f"Invalid translation mode: {mode}", False
        self._llm_refine_mode = mapping[normalized]
        self._suppress_soniox_translation = False
        if mapping[normalized] != "off":
            self._hosted_llm.reset()
        return True, normalized, False

    def get_translation_mode(self) -> str:
        if self._llm_refine_mode == "refine":
            return "hybrid"
        if self._llm_refine_mode == "translate":
            return "accurate"
        return "fast"

    def _stream_rollover_seconds(self) -> float | None:
        if GEMINI_STREAM_DURATION_SECONDS is None:
            return None
        try:
            value = float(GEMINI_STREAM_DURATION_SECONDS)
        except Exception:
            return None
        if value <= 0:
            return None
        return value

    def _open_stream_state(
        self,
        api_key: str,
        stream_index: int,
        audio_format: str,
        translation: str,
        translation_target_lang: str,
        *,
        warming: bool = False,
    ) -> _StreamState:
        if audio_format not in ("pcm_s16le", "auto"):
            raise ValueError(f"Unsupported audio_format: {audio_format}")
        label = f"stream #{stream_index}"
        purpose = " warmup" if warming else ""
        print(f"Connecting to Gemini ({label}{purpose})...")
        ws = gemini_client.connect_live(
            api_key,
            translation=translation,
            translation_target_lang=translation_target_lang,
            sample_rate=self.sample_rate,
            run_id=self.relay_run_id,
        )
        state = _StreamState(
            ws=ws,
            index=stream_index,
            api_key=api_key,
            started_at=time.monotonic(),
            ready_at=time.monotonic(),
            all_final_tokens=[],
            relay_session_id=getattr(ws, "relay_session_id", None),
            relay_billing_factor=1.0,
        )
        print(f"Session started ({label}{purpose}).")
        return state

    def _convert_gemini_message(self, res: dict) -> dict:
        """将Gemini Live API消息转换为内部token流格式。

        返回字段：
        - tokens: Soniox风格token列表（全部is_final=True，单一说话人"1"）
        - endpoint_detected: turnComplete（说话回合结束）
        - translation_complete: generationComplete（本回合译文输出完毕）
        - finished / go_away: 服务端即将关闭流
        - error_code / error_message
        """
        out = {
            "tokens": [],
            "endpoint_detected": False,
            "translation_complete": False,
            "finished": False,
            "go_away": False,
            "error_code": None,
            "error_message": "",
        }
        if not isinstance(res, dict):
            return out

        error = res.get("error")
        if error:
            if isinstance(error, dict):
                out["error_code"] = error.get("code", "unknown")
                out["error_message"] = str(error.get("message", ""))
            else:
                out["error_code"] = "unknown"
                out["error_message"] = str(error)
            return out

        if "goAway" in res or "go_away" in res:
            out["finished"] = True
            out["go_away"] = True

        server_content = res.get("serverContent") or res.get("server_content") or {}
        if not isinstance(server_content, dict):
            return out

        def _make_token(text: str, translation_status: str, language: str | None, source_language: str | None) -> dict:
            return {
                "text": text,
                "is_final": True,
                "speaker": "1",
                "translation_status": translation_status,
                "language": language,
                "source_language": source_language,
                "_seen_at": time.monotonic(),
            }

        input_transcription = (
            server_content.get("inputTranscription")
            or server_content.get("input_transcription")
            or {}
        )
        if isinstance(input_transcription, dict) and input_transcription.get("text"):
            language = normalize_language_code(
                input_transcription.get("languageCode")
                or input_transcription.get("language_code")
                or ""
            )
            if language:
                self._last_input_language = language
            else:
                language = self._last_input_language or None
            raw_text = str(input_transcription["text"])
            fixed_text = normalize_gemini_text(raw_text, self._last_char_original, language)
            if fixed_text:
                self._last_char_original = fixed_text[-1]
            out["tokens"].append(
                _make_token(
                    fixed_text,
                    "original",
                    language or None,
                    None,
                )
            )

        output_transcription = (
            server_content.get("outputTranscription")
            or server_content.get("output_transcription")
            or {}
        )
        if (
            isinstance(output_transcription, dict)
            and output_transcription.get("text")
            and (self.translation or "none") != "none"
        ):
            language = normalize_language_code(
                output_transcription.get("languageCode")
                or output_transcription.get("language_code")
                or ""
            ) or normalize_language_code(self.get_translation_target_lang()) or None
            raw_text = str(output_transcription["text"])
            fixed_text = normalize_gemini_text(raw_text, self._last_char_translation, language)
            if fixed_text:
                self._last_char_translation = fixed_text[-1]
            out["tokens"].append(
                _make_token(
                    fixed_text,
                    "translation",
                    language,
                    self._last_input_language or None,
                )
            )

        if server_content.get("generationComplete") or server_content.get("generation_complete"):
            out["translation_complete"] = True
            self._last_char_translation = None

        if server_content.get("turnComplete") or server_content.get("turn_complete"):
            out["endpoint_detected"] = True
            # Internal marker token consumed by segmentation, never displayed.
            out["tokens"].append(_make_token("<end>", "original", None, None))
            self._last_char_original = None
            self._last_char_translation = None

        # Translated audio chunks (modelTurn parts) are intentionally ignored:
        # this app renders subtitles only.
        return out

    def _process_stream_response(
        self,
        res: dict,
        all_final_tokens: list[dict],
        sent_count: int,
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[int, bool, str | None]:
        """Process one Gemini response. Returns sent count, should end stream, reason."""
        converted = self._convert_gemini_message(res)

        if converted.get("error_code") is not None:
            message = converted.get("error_message", "")
            reason = f"server error {converted['error_code']}: {message}"
            print(f"Error: {converted['error_code']} - {message}")
            return sent_count, True, reason

        # Parse tokens from current response.
        non_final_tokens: list[dict] = []

        for token in converted.get("tokens", []):
            text = token.get("text")
            if text:
                if token.get("is_final"):
                    # Final tokens累积添加
                    all_final_tokens.append(token)
                elif not self._is_internal_token(text):
                    # Non-final tokens每次重置
                    non_final_tokens.append(token)

        # 计算新增的final tokens（增量部分）
        new_final_tokens = all_final_tokens[sent_count:]
        endpoint_detected = bool(converted.get("endpoint_detected", False))

        hard_end = endpoint_detected or any(t.get("text") == "<end>" for t in new_final_tokens)
        for token in new_final_tokens:
            if not token.get("text") or self._is_internal_token(token):
                continue
            status = "translation" if token.get("translation_status") == "translation" else "original"
            self._gemini_token_queues[status].append(token)

        emitted_tokens = self._drain_gemini_sentence_tokens(hard_end=hard_end)
        self._maybe_send_live_osc_translation(non_final_tokens)

        # 如果有新的数据，发送给前端
        if self._emit_gemini_tokens(emitted_tokens, loop, non_final_tokens):
            # 更新已发送的计数
            sent_count = len(all_final_tokens)
            self.last_sent_count = sent_count

        if new_final_tokens:
            sent_count = len(all_final_tokens)
            self.last_sent_count = sent_count

        # Session finished / server requested shutdown (goAway).
        if converted.get("finished"):
            if converted.get("go_away"):
                print("Session received goAway from server.")
                return sent_count, True, "server goAway"
            print("Session finished.")
            return sent_count, True, "session finished"

        return sent_count, False, None

    
    def _audio_router_factory(self):
        return AudioSendRouter

    def _should_rollover_finished(self, reason: str, started_at, rollover_seconds) -> bool:
        return reason == "server goAway" or self._stream_is_near_rollover_limit(started_at, rollover_seconds)

    def _finished_rollover_description(self, reason: str) -> str:
        return f"({reason})"
