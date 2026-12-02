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
# How long a pair whose translation looks cut short waits for the rest of it.
_GEMINI_RESYNC_WAIT_SECONDS = 2.5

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


def normalize_gemini_text(text: str, prev_char: Optional[str] = None) -> str:
    """Apply all per-token cleanups to Gemini's returned source/translation text."""
    value = strip_space_before_east_asian_punctuation(text)
    return fix_fullwidth_punctuation_after_cjk_ja(value, prev_char)


class GeminiSession(RealtimeSessionBase):
    """Gemini会话管理器"""

    PROVIDER_NAME = "Gemini"
    CONFIG_PREFIX = "GEMINI"
    CLIENT_MODULE = "realtime_subtitle.sessions.gemini_client"
    # Gemini Live Translation specifies 100 ms PCM chunks at 16 kHz.
    CHUNK_SIZE = 1600

    def __init__(self, logger, broadcast_callback):
        super().__init__(logger, broadcast_callback)
        # Each transcription batch can contain several sentences. Hold the next
        # sentence on either side until the current source/translation pair closes.
        self._gemini_token_queues: dict[str, list[dict]] = {"original": [], "translation": []}
        self._gemini_sentence_done: set[str] = set()
        # Decayed (source, translation) alnum-char totals of recent pairs.
        self._gemini_ratio_history: tuple[float, float] = (0.0, 0.0)
        self._gemini_pair_wait_started: float | None = None
        self._last_input_language = ""
        self._last_char_original = None
        self._last_char_translation = None

    # --- RealtimeSessionBase hooks ---

    def _clear_segmentation_state(self) -> None:
        super()._clear_segmentation_state()
        for queue in self._gemini_token_queues.values():
            queue.clear()
        self._gemini_sentence_done.clear()
        self._gemini_pair_wait_started = None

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
    
    def _process_token_for_sentence(self, token: dict) -> None:
        """缓存 token 供后续断句/改进使用。"""
        text = token.get("text", "")
        if self._is_internal_token(text):
            return

        speaker = str(token.get("speaker", "?"))
        translation_status = token.get("translation_status", "original")

        if speaker not in self._sentence_buffers:
            self._sentence_buffers[speaker] = {
                "original_tokens": [],
                "translation_tokens": [],
            }

        buffer = self._sentence_buffers[speaker]

        if translation_status == "translation":
            buffer["translation_tokens"].append(token)
        else:
            buffer["original_tokens"].append(token)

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

    def _consume_gemini_sentence(self, status: str, outgoing: list[dict]) -> bool:
        """Move one side's queued tokens into the open sentence until it ends.

        Marks ``status`` done when its sentence ends. Returns whether any token
        was consumed.
        """
        queue = self._gemini_token_queues[status]
        progressed = False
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
                self._gemini_sentence_done.add(status)
                break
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
            self._process_token_for_sentence(token)
            outgoing.append(token)
            progressed = True
            if ending:
                self._gemini_sentence_done.add(status)
                break
        return progressed

    @staticmethod
    def _gemini_text_weight(text: str) -> int:
        return sum(1 for char in text if char.isalnum())

    def _gemini_length_ratio(self, buffer: dict) -> float | None:
        """Translation/source length ratio of recent pairs plus all text seen
        but not yet finalized (so the very first sentence has an estimate)."""
        source = self._gemini_ratio_history[0] + self._gemini_text_weight(
            self._join_token_texts(buffer.get("original_tokens") or [])
            + self._join_token_texts(self._gemini_token_queues["original"])
        )
        translation = self._gemini_ratio_history[1] + self._gemini_text_weight(
            self._join_token_texts(buffer.get("translation_tokens") or [])
            + self._join_token_texts(self._gemini_token_queues["translation"])
        )
        if source <= 0 or translation <= 0:
            return None
        return translation / source

    def _gemini_queued_sentence_weights(self, status: str, buffer: dict) -> list[int]:
        text = self._join_token_texts(self._gemini_token_queues[status])
        if not text:
            return []
        key = "translation_tokens" if status == "translation" else "original_tokens"
        context = self._join_token_texts(buffer.get(key) or [])
        weights = []
        offset = 0
        for piece in sentence_segmentation.split_text_at_sentence_boundaries(context + text):
            piece_start = max(offset - len(context), 0)
            offset += len(piece)
            piece_end = offset - len(context)
            if piece_end > piece_start:
                weights.append(self._gemini_text_weight(text[piece_start:piece_end]))
        return weights

    def _resync_gemini_pair(self, speaker: str, outgoing: list[dict]) -> str:
        """Decide whether a pair whose both sides ended may close.

        Gemini often renders one source sentence as two translated sentences
        (Japanese "…と思って…" -> Chinese "…我是这么想的。然后…"), or the
        reverse. Pairing purely by sentence count would close the pair on the
        first half and push every later sentence one line out of step. When the
        closing pair's lengths are far off the recent translation/source ratio
        and the short side's queued text brings them back in line, that text
        belongs to this pair.

        Returns "close", "open" (text was absorbed and the short side is
        mid-sentence again) or "wait" (the translation looks cut short and the
        rest of it has not arrived yet; the line stays open, so whatever
        arrives meanwhile joins it).
        """
        buffer = self._sentence_buffers.get(speaker) or {}
        source_weight = self._gemini_text_weight(self._join_token_texts(buffer.get("original_tokens") or []))
        translation_weight = self._gemini_text_weight(self._join_token_texts(buffer.get("translation_tokens") or []))
        ratio = self._gemini_length_ratio(buffer)
        if not ratio or source_weight <= 0 or translation_weight <= 0:
            return "close"

        def deviation(src: float, tgt: float) -> float:
            return abs(math.log(tgt / (ratio * src)))

        before = deviation(source_weight, translation_weight)
        if before < _GEMINI_RESYNC_GAIN:
            return "close"
        short_side = "translation" if translation_weight < ratio * source_weight else "original"
        src, tgt = float(source_weight), float(translation_weight)
        best, take = before, 0
        for count, weight in enumerate(self._gemini_queued_sentence_weights(short_side, buffer), start=1):
            if short_side == "translation":
                tgt += weight
            else:
                src += weight
            candidate = deviation(src, tgt)
            if candidate < best:
                best, take = candidate, count
        # Sentence lengths are noisy (numbers, names), so only re-pair when the
        # absorbed text makes the pair clearly more proportionate.
        if take and before - best >= _GEMINI_RESYNC_GAIN:
            # The sentence end on the short side was a split the other side
            # did not make: drop any boundary still waiting on it.
            self._pending_boundaries.clear_key(speaker, short_side)
            for _ in range(take):
                self._gemini_sentence_done.discard(short_side)
                if not self._consume_gemini_sentence(short_side, outgoing):
                    break
            self._gemini_pair_wait_started = None
            return "close" if short_side in self._gemini_sentence_done else "open"

        # Translation trails the source, so a premature translation period is
        # often followed by its second half only after the source has closed.
        # Delay the line break while everything queued is still one unfinished
        # translated sentence that would not overshoot the expected length.
        if short_side != "translation":
            return "close"
        queued = self._join_token_texts(self._gemini_token_queues["translation"])
        if queued and (
            self._is_sentence_ending_punctuation(queued) or tgt >= ratio * source_weight
        ):
            return "close"
        now = time.monotonic()
        if self._gemini_pair_wait_started is None:
            self._gemini_pair_wait_started = now
        if now - self._gemini_pair_wait_started >= _GEMINI_RESYNC_WAIT_SECONDS:
            return "close"
        return "wait"

    def _record_gemini_pair_lengths(self, buffer: dict) -> None:
        source = self._gemini_text_weight(self._join_token_texts(buffer.get("original_tokens") or []))
        translation = self._gemini_text_weight(self._join_token_texts(buffer.get("translation_tokens") or []))
        if source <= 0 or translation <= 0:
            return
        history = self._gemini_ratio_history
        self._gemini_ratio_history = (
            history[0] * _GEMINI_RATIO_DECAY + source,
            history[1] * _GEMINI_RATIO_DECAY + translation,
        )

    def _drain_gemini_sentence_tokens(self, *, hard_end: bool) -> list[dict]:
        """Pair sentences inside a batch; release any remaining tail at once."""
        outgoing: list[dict] = []
        speaker = "1"  # Gemini's transcription stream has a single speaker.
        while True:
            progressed = False
            for status in self._gemini_token_queues:
                if status in self._gemini_sentence_done:
                    continue
                progressed = self._consume_gemini_sentence(status, outgoing) or progressed

            buffer = self._sentence_buffers.get(speaker) or {}
            source_tokens = buffer.get("original_tokens") or []
            expects_translation = self._expects_translation_stream(source_tokens)
            pair_done = "original" in self._gemini_sentence_done and (
                "translation" in self._gemini_sentence_done or not expects_translation
            )
            if pair_done and expects_translation:
                decision = self._resync_gemini_pair(speaker, outgoing)
                if decision == "open":
                    continue
                if decision == "wait":
                    pair_done = False
            if pair_done:
                self._gemini_pair_wait_started = None
                self._record_gemini_pair_lengths(buffer)
                if self._trigger_sentence_finalization(speaker):
                    outgoing.append(self._make_separator_token("punctuation"))
                self._gemini_sentence_done.clear()
                continue
            if progressed:
                continue
            # Nothing is held back across responses: text shown once never
            # moves, and showing it promptly beats pairing it exactly. When one
            # side already ended its sentence and runs ahead, its next text
            # joins the open line, which then closes once both sides end.
            released = False
            for status, queue in self._gemini_token_queues.items():
                if queue and status in self._gemini_sentence_done:
                    self._gemini_sentence_done.discard(status)
                    self._pending_boundaries.clear_key(speaker, status)
                    released = True
            if not released:
                break

        if hard_end:
            # A turn boundary also closes unpunctuated or differently punctuated
            # source/translation tails. No held text may leak into the next turn.
            if {"original", "translation"} <= self._gemini_sentence_done:
                # A pair still waiting for a cut-short translation closes as is.
                self._record_gemini_pair_lengths(self._sentence_buffers.get(speaker) or {})
                if self._trigger_sentence_finalization(speaker):
                    outgoing.append(self._make_separator_token("punctuation"))
            self._gemini_pair_wait_started = None
            for queue in self._gemini_token_queues.values():
                for token in queue:
                    self._process_token_for_sentence(token)
                    outgoing.append(token)
                queue.clear()
            if self._trigger_sentence_finalization(speaker):
                outgoing.append(self._make_separator_token("punctuation"))
            self._gemini_sentence_done.clear()
            self._pending_boundaries.clear_speaker(speaker)
        return outgoing

    def _trigger_sentence_finalization(self, speaker: str) -> bool:
        """触发句子完成处理"""
        buffer = self._sentence_buffers.get(speaker)
        if not buffer:
            return False

        original_tokens = buffer.get("original_tokens") or []
        translation_tokens = buffer.get("translation_tokens") or []

        if not original_tokens:
            return False

        if not translation_tokens and self._expects_translation_stream(original_tokens):
            return False

        self._sentence_buffers.pop(speaker, None)
        self._clear_pending_boundaries_for_speaker(speaker)
        self._reset_osc_live_state(speaker)

        self._llm_sentence_counter += 1
        sentence_id = f"{self._llm_sentence_session_id}-{self._llm_sentence_counter}"
        for token in original_tokens + translation_tokens:
            if isinstance(token, dict):
                token["llm_sentence_id"] = sentence_id

        if not self.loop:
            return False

        asyncio.run_coroutine_threadsafe(
            self._finalize_sentence_async(speaker, original_tokens, translation_tokens, sentence_id),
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
            fixed_text = normalize_gemini_text(raw_text, self._last_char_original)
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
            fixed_text = normalize_gemini_text(raw_text, self._last_char_translation)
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
        outgoing_final_tokens = [self._minify_token(t, is_final=True) for t in emitted_tokens]
        self._maybe_send_live_osc_translation(non_final_tokens)

        if emitted_tokens and not self.is_paused:
            self.logger.write_to_log([t for t in emitted_tokens if not t.get("is_separator")])

        # 如果有新的数据，发送给前端（暂停时也显示，只是不记录）
        if self._broadcast_token_update(loop, outgoing_final_tokens, [], non_final_tokens):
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
