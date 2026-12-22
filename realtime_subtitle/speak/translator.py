"""Streaming translation interface and implementations for the Speak pipeline.

Gemini Live and fixed-target remote sessions carry native translations.
Cloud text translation uses LLM_* or the microphone's hosted transport.
Self-hosted translation uses the shared local engine or a v2 text stream.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiohttp

from .config import normalize_speak_lang, resolve_speak_cloud_llm_config
from realtime_subtitle.llm.terminology import get_terminology_manager

logger = logging.getLogger(__name__)


LANGUAGE_DESCRIPTORS: Dict[str, str] = {
    "zh": "SIMPLIFIED CHINESE",
    "zh-hant": "TRADITIONAL CHINESE",
    "en": "ENGLISH",
    "ja": "JAPANESE",
    "ko": "KOREAN",
    "fr": "FRENCH",
    "de": "GERMAN",
    "es": "SPANISH",
    "ru": "RUSSIAN",
    "pt": "PORTUGUESE",
    "it": "ITALIAN",
    "th": "THAI",
    "vi": "VIETNAMESE",
    "id": "INDONESIAN",
    "ar": "ARABIC",
    "tr": "TURKISH",
    "nl": "DUTCH",
    "pl": "POLISH",
    "uk": "UKRAINIAN",
}

FORMALITY_GUIDES: Dict[str, Dict[str, str]] = {
    "default": {
        "low": "Keep the spoken style casual and relaxed, like close friends chatting.",
        "medium": "Keep the spoken style natural, friendly, and politely conversational.",
        "high": "Use clearly polite, refined, and respectful spoken phrasing.",
    },
    "ja": {
        "low": "For Japanese, use casual spoken Japanese in plain form (タメ口). Avoid desu/masu unless needed.",
        "medium": "For Japanese, use standard everyday polite speech in basic desu/masu style.",
        "high": "For Japanese, use clearly polite and refined teineigo.",
    },
    "ko": {
        "low": "For Korean, use casual spoken Korean in close-friend tone (반말).",
        "medium": "For Korean, use everyday polite spoken Korean in haeyo-che (해요체).",
        "high": "For Korean, use clearly formal polite Korean in habnida-che (합니다체).",
    },
}


def draft_source_tokens(text: str) -> tuple[str, ...]:
    """Yakutan's prefix comparison keeps numbers, contractions and CJK characters intact."""
    return tuple(re.findall(
        r"\d+(?:[.,，]\d+)*|[A-Za-z]+(?:['’][A-Za-z]+)*|[^\s.,，。！？!?、;；…]",
        text,
    ))


def streaming_segment(text: str) -> str:
    """Only translate through punctuation once ASR has started the next clause."""
    for i in range(len(text) - 1, -1, -1):
        if text[i] not in "。？！，、.?!," or not text[i + 1:].strip():
            continue
        if text[i] in ".,，" and i and text[i - 1].isdigit() and text[i + 1].isdigit():
            continue
        segment = text[:i + 1].strip()
        if len(segment.rstrip("。？！，、.?!,… ")) >= 2:
            return segment
    return ""


def merge_with_draft(fresh_translation: str, draft: str) -> str:
    """Merge *draft* opening stability with *fresh_translation* completeness."""
    if not draft or not fresh_translation:
        return fresh_translation
    if fresh_translation.startswith(draft) or draft.startswith(fresh_translation):
        return fresh_translation
    common_len = 0
    for a, b in zip(draft, fresh_translation):
        if a == b:
            common_len += 1
        else:
            break
    if common_len >= max(len(draft) * 0.4, 3):
        return draft[:common_len] + fresh_translation[common_len:]
    return fresh_translation


def _is_cjk(code: str) -> bool:
    norm = str(code or "").strip().lower()
    return norm in ("zh", "zh-hant", "ja", "ko") or norm.startswith(("zh-", "ja-", "ko-"))


def _clean_llm_output(text: str) -> str:
    cleaned = str(text or "").replace("\r\n", "\n")
    while True:
        start = cleaned.find("<think>")
        if start == -1:
            break
        end = cleaned.find("</think>", start)
        if end == -1:
            cleaned = cleaned[:start]
            break
        cleaned = cleaned[:start] + cleaned[end + len("</think>"):]
    return cleaned.strip()


def _strip_trailing_ellipsis(text: str) -> str:
    return re.sub(r"(?:\.{3,}|…+)\s*$", "", str(text or "").rstrip())


@dataclass
class SpeakTranslationResult:
    text: str
    is_partial: bool
    backend: str
    error: Optional[str] = None
    filler_only: bool = False


class SpeakTranslator:
    """Streaming translator interface for microphone speech."""

    backend_name: str = "base"

    async def translate(
        self,
        text: str,
        *,
        source_language: str,
        target_language: str,
        is_partial: bool,
        previous_source: Optional[str] = None,
        previous_translation: Optional[str] = None,
        context_pairs: Optional[Sequence[Tuple[str, str]]] = None,
        formality: str = "medium",
    ) -> SpeakTranslationResult:
        raise NotImplementedError

    def reset_sentence(self) -> None:
        pass

    async def close(self) -> None:
        pass


class DeepSeekStreamingTranslator(SpeakTranslator):
    """DeepSeek / OpenAI-compatible smart-hybrid streaming translator."""

    backend_name = "deepseek"

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        extra_json: Optional[Dict[str, Any]] = None,
        timeout_seconds: float = 20.0,
        hosted_transport=None,
        terminology_enabled: bool = False,
    ) -> None:
        cfg = {} if hosted_transport is not None else resolve_speak_cloud_llm_config()
        self.api_key = (api_key if api_key is not None else cfg.get("api_key", "")).strip()
        self.base_url = (base_url if base_url is not None else cfg.get("base_url", "")).strip().rstrip("/")
        self.model = (model if model is not None else cfg.get("model", "")).strip()
        self.extra_headers = extra_headers if extra_headers is not None else cfg.get("extra_headers")
        self.extra_json = extra_json if extra_json is not None else cfg.get("extra_json")
        self.timeout_seconds = float(timeout_seconds)
        self._hosted_transport = hosted_transport
        self._terminology_enabled = bool(terminology_enabled)
        self._session: Optional[aiohttp.ClientSession] = None

    def _endpoint_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=16, keepalive_timeout=30)
            )
        return self._session

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None and not session.closed:
            await session.close()

    @staticmethod
    def _build_system_prompt(target_language: str, formality: str) -> str:
        norm_target = str(target_language or "en").strip().lower()
        descriptor = LANGUAGE_DESCRIPTORS.get(norm_target, norm_target.upper())
        lang_key = "ja" if norm_target.startswith("ja") else ("ko" if norm_target.startswith("ko") else "default")
        form_guides = FORMALITY_GUIDES[lang_key]
        formality_guide = form_guides.get(formality, form_guides["medium"])
        ja_fragment_rule = (
            "- For Japanese, do not add です/だ to standalone 1-2 word fragments or noun phrases "
            "(e.g., '明天' -> '明日', '黑猫' -> '黒い猫', not '明日です'/'黒い猫です'). "
            "If the source is an actual sentence—even a short one—apply the formality guide as usual "
            "(e.g., '今天很冷' -> '今日は寒いです' in polite speech).\n"
            if lang_key == "ja"
            else ""
        )
        return (
            f"You are a VRChat voice chat translator. Translate the user's message into {descriptor}.\n\n"
            f"- Output the translation in {descriptor}.\n"
            '- Translate the message after "Translate this:". Each new message can change topics. '
            "Use background for references, ambiguous meanings and terminology. "
            "Preserve the specific people, objects and actions in the message, even if they differ from expectations. "
            'For example, "pack the sail, leave the sale to me" refers to a boat sail and a transaction.\n'
            "- Preserve meaning, including negation, names, numbers, uncertainty and changes of mind. "
            "Translate the clear content of unfinished speech, even a single word.\n"
            "- Omit filler anywhere in the sentence, including between clauses. Skip 'uh', 'um', 'you know', 'like', "
            "'I mean', '那个', '就是说', 'えっと', 'あの', 'まあ' and 'なんか' when they only fill time. "
            "Skip # pause markers. Never replace a filler with 嗯, 呃, 那个 or another hesitation, even in short fragments.\n"
            "- Collapse stutters, false starts and empty repetition into one natural phrase. "
            "For example, 'えっと、これ、これが、まあ、僕の目標です' means 'これが僕の目標です'. "
            "Keep emphasis, answers, contrasts and meaningful uses such as 'Do you know Maya?', 'I like it', "
            "'looks like rain', 'like twenty people', 'あの人' and 'Friday, no, Saturday'.\n"
            "- Translate a standalone acknowledgment ('嗯', 'うん', 'uh-huh') as a reply. "
            "After dropping fillers, translate whatever remains ('えーっと、明日' means '明日'). "
            f"Only if nothing remains, output exactly [FILLER_ONLY].\n"
            "- Use friendly spoken style. Avoid robotic or textbook phrasing.\n"
            f"- Formality guide: {formality_guide}\n"
            "- For idioms/slang: translate the meaning naturally.\n"
            "- If the source is a single word or short phrase, keep the translation a word or phrase too; "
            "do not expand it into a full sentence.\n"
            f"{ja_fragment_rule}"
            "- Output the translation only. No labels, notes, or commentary."
        )

    @staticmethod
    def _needs_completeness_rescue(
        source_text: str,
        translation: str,
        previous_translation: str,
        previous_source: Optional[str],
        source_language: str,
        target_language: str,
    ) -> bool:
        cross = _is_cjk(source_language) != _is_cjk(target_language)
        ratio_threshold = 0.15 if cross else 0.5
        if len(translation) / max(len(source_text), 1) < ratio_threshold:
            return True
        prev_src_len = len(previous_source) if previous_source else len(previous_translation)
        source_added = len(source_text) - prev_src_len
        if (
            len(source_text) / max(prev_src_len, 1) >= 1.3
            and source_added >= 3
            and len(translation) / max(len(previous_translation), 1) < 1.05
        ):
            return True
        return False

    async def _call_chat(self, messages: List[Dict[str, str]]) -> str:
        if self._hosted_transport is not None:
            return _clean_llm_output(await self._hosted_transport.chat(
                messages, temperature=0.2, max_tokens=512, timeout_seconds=self.timeout_seconds, retries=0,
            ))
        if not self.api_key or not self.base_url or not self.model:
            raise RuntimeError(
                "LLM_API_KEY, LLM_BASE_URL, and LLM_MODEL must be configured in environment variables."
            )
        session = await self._get_session()
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 512,
            "stream": False,
        }
        if isinstance(self.extra_json, dict):
            payload.update(self.extra_json)
        headers: Dict[str, str] = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if isinstance(self.extra_headers, dict):
            for k, v in self.extra_headers.items():
                headers[str(k)] = str(v)
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with session.post(
            self._endpoint_url(), json=payload, headers=headers, timeout=timeout
        ) as resp:
            body = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}: {body[:300]}")
            data = json.loads(body)
        choices = data.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
        return _clean_llm_output(content)

    async def translate(
        self,
        text: str,
        *,
        source_language: str,
        target_language: str,
        is_partial: bool,
        previous_source: Optional[str] = None,
        previous_translation: Optional[str] = None,
        context_pairs: Optional[Sequence[Tuple[str, str]]] = None,
        formality: str = "medium",
    ) -> SpeakTranslationResult:
        source = str(text or "").strip()
        if not source:
            return SpeakTranslationResult(text="", is_partial=is_partial, backend=self.backend_name)

        system_prompt = self._build_system_prompt(target_language, formality)
        hints = ""
        if self._terminology_enabled:
            hints = get_terminology_manager().get_terminology_hints(source, target_language) or ""
        parts: List[str] = []
        if context_pairs:
            history_lines = ["Previous completed translations:"]
            for src, tgt in list(context_pairs)[-5:]:
                if src and tgt:
                    history_lines.append(f"- Source: {src}\n  Translation: {tgt}")
            if len(history_lines) > 1:
                parts.append("\n".join(history_lines))

        if hints:
            parts.append(hints)

        if previous_translation and previous_source:
            prefix = draft_source_tokens(previous_source)
            if not prefix or draft_source_tokens(source)[:len(prefix)] != prefix:
                previous_translation = None

        if previous_translation:
            parts.append(
                f"Provisional translation: {previous_translation.strip()}\n"
                "Translate the entire latest transcript below. Any part may have changed, including the start. "
                "Rewrite affected parts and remove unsupported details. Reuse wording only where accurate, "
                "natural and free of empty fillers."
            )

        parts.append(f"Translate this: {source}")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(parts)},
        ]

        try:
            translated = await self._call_chat(messages)
            if translated == "[FILLER_ONLY]":
                return SpeakTranslationResult("", is_partial, self.backend_name, filler_only=True)
            if is_partial:
                translated = _strip_trailing_ellipsis(translated)
                return SpeakTranslationResult(text=translated, is_partial=True, backend=self.backend_name)

            if previous_translation and translated and self._needs_completeness_rescue(
                source, translated, previous_translation, previous_source, source_language, target_language
            ):
                rescue_parts = [p for p in parts[:1] if p.startswith("Previous completed")]
                if hints:
                    rescue_parts.append(hints)
                rescue_parts.append(f"Translate this: {source}")
                fresh = await self._call_chat([
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": "\n\n".join(rescue_parts)},
                ])
                if fresh and fresh != "[FILLER_ONLY]" and len(fresh) > len(translated):
                    translated = merge_with_draft(fresh, translated)

            return SpeakTranslationResult(text=translated, is_partial=False, backend=self.backend_name)
        except Exception as exc:
            return SpeakTranslationResult(
                text="",
                is_partial=is_partial,
                backend=self.backend_name,
                error=str(exc),
            )


class RemoteSpeakTranslator(SpeakTranslator):
    """One ordered v2 text channel per output language, separate from the audio socket."""

    backend_name = "remote_mt"

    def __init__(self):
        from realtime_subtitle.core import config
        from realtime_subtitle.local_inference.remote_client import normalize_server_url

        self._url = normalize_server_url(config.LOCAL_INFERENCE_SERVER_URL)
        self._timeout = config.LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS
        self._lock = asyncio.Lock()
        self._ws = None

    async def _request(self, payload, expected):
        await self._ws.send(json.dumps(payload, ensure_ascii=False))
        reply = json.loads(await asyncio.wait_for(self._ws.recv(), timeout=self._timeout))
        if reply.get("type") != expected:
            raise RuntimeError(reply.get("message") or reply.get("code") or "Invalid remote MT response")
        return reply

    async def translate(self, text, *, source_language, target_language, is_partial,
                        previous_source=None, previous_translation=None, context_pairs=None, **kwargs):
        from realtime_subtitle.local_inference.remote_client import PROTOCOL_VERSION, connect_remote_async

        async with self._lock:
            try:
                if self._ws is None:
                    self._ws = await connect_remote_async(self._url, open_timeout=self._timeout, close_timeout=1)
                    hello = await self._request({
                        "type": "init", "service": "text_translation", "protocol_version": PROTOCOL_VERSION,
                    }, "init_ok")
                    if hello.get("service") != "text_translation" or hello.get("protocol_version") != PROTOCOL_VERSION:
                        raise RuntimeError("Remote server does not support v2 text_translation")
                response = await self._request({
                    "type": "translate_text", "source": text, "source_lang": source_language,
                    "target_lang": target_language, "is_final": not is_partial,
                    "previous_source": previous_source or "",
                    "previous_translation": previous_translation or "",
                    "history": [pair[0] for pair in context_pairs or ()],
                }, "translation")
                return SpeakTranslationResult(response.get("text") or "", is_partial, self.backend_name)
            except (Exception, asyncio.CancelledError):
                await self.close()
                raise

    async def close(self):
        ws, self._ws = self._ws, None
        if ws is not None:
            await ws.close()


class LocalSpeakTranslator(SpeakTranslator):
    """Local Hy-MT2/Hy-MT3 translator sharing GGUF weights via HyMT2API registry."""

    backend_name = "local_mt"

    def __init__(self, *, local_device: Optional[str] = None) -> None:
        import realtime_subtitle.core.config as core_config
        from realtime_subtitle.streaming_translation import HyMT2API

        device = local_device or getattr(core_config, "LOCAL_TRANSLATION_DEVICE", "auto")
        self._api = HyMT2API(backend="local", local_device=device)
        self._lock = asyncio.Lock()
        self._loaded = False

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self._api.load_local_engine()
            self._loaded = True

    def reset_sentence(self) -> None:
        self._api.reset_session()

    async def translate(
        self,
        text: str,
        *,
        source_language: str,
        target_language: str,
        is_partial: bool,
        previous_source: Optional[str] = None,
        previous_translation: Optional[str] = None,
        context_pairs: Optional[Sequence[Tuple[str, str]]] = None,
        formality: str = "medium",
    ) -> SpeakTranslationResult:
        source = str(text or "").strip()
        if not source:
            return SpeakTranslationResult(text="", is_partial=is_partial, backend=self.backend_name)
        pairs = [{"source": s, "target": t} for s, t in (context_pairs or ())]

        def _run() -> str:
            self.ensure_loaded()
            return self._api.translate(
                source,
                source_language=source_language or "auto",
                target_language=target_language,
                context_pairs=pairs,
                is_partial=is_partial,
                detected_source_language=source_language if source_language != "auto" else None,
            )

        try:
            # Loading and updating a draft share HyMT session state.
            async with self._lock:
                out = await asyncio.to_thread(_run)
            if str(out).startswith("[ERROR]"):
                return SpeakTranslationResult(
                    text="",
                    is_partial=is_partial,
                    backend=self.backend_name,
                    error=str(out)[len("[ERROR]"):].strip(),
                )
            return SpeakTranslationResult(text=str(out or "").strip(), is_partial=is_partial, backend=self.backend_name)
        except Exception as exc:
            return SpeakTranslationResult(
                text="",
                is_partial=is_partial,
                backend=self.backend_name,
                error=str(exc),
            )

    async def close(self) -> None:
        async with self._lock:
            self._loaded = False
            await asyncio.to_thread(self._api.close)


class SmartLanguageSelector:
    """Tracks recent foreign speech languages from Listen to suggest Speak targets."""

    def __init__(self, window_size: int = 5, min_samples: int = 2) -> None:
        self._history: deque[str] = deque(maxlen=max(1, int(window_size)))
        self._min_samples = max(1, int(min_samples))

    def record(self, lang: Optional[str]) -> None:
        norm = normalize_speak_lang(lang, allow_empty=True, allow_auto=True)
        if norm and norm != "auto":
            self._history.append(norm)

    def clear(self) -> None:
        self._history.clear()

    def pick_targets(self, self_language: Optional[str], count: int = 1) -> List[str]:
        if len(self._history) < self._min_samples:
            return []
        self_norm = normalize_speak_lang(self_language, allow_empty=True, allow_auto=True)
        candidates = [lang for lang in self._history if not self_norm or lang.lower() != self_norm.lower()]
        if not candidates:
            return []
        counts = Counter(candidates)
        last_idx = {lang: i for i, lang in enumerate(candidates)}
        ranked = sorted(counts.items(), key=lambda item: (-item[1], -last_idx[item[0]]))
        return [lang for lang, _ in ranked[:max(1, count)]]


def detect_simple_language(text: str) -> str:
    """Lightweight script-based language heuristic when ASR doesn't report language."""
    s = str(text or "")
    if not s:
        return "auto"
    if re.search(r"[\u3040-\u309f\u30a0-\u30ff]", s):
        return "ja"
    if re.search(r"[\uac00-\ud7af\u1100-\u11ff]", s):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", s):
        return "zh"
    if re.search(r"[\u0400-\u04ff]", s):
        return "ru"
    if re.search(r"[\u0600-\u06ff]", s):
        return "ar"
    if re.search(r"[\u0e00-\u0e7f]", s):
        return "th"
    if re.search(r"[A-Za-z]", s):
        return "en"
    return "auto"


def resolve_effective_targets(
    *,
    source_language: str,
    target_language: str,
    secondary_target_language: str,
    fallback_language: str,
    smart_primary: bool,
    smart_secondary: bool,
    smart_selector: Optional[SmartLanguageSelector] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve (primary_target, secondary_target) applying smart & fallback rules."""
    primary = normalize_speak_lang(target_language)
    secondary = normalize_speak_lang(secondary_target_language, allow_empty=True)

    if smart_selector is not None and (smart_primary or smart_secondary):
        picks = smart_selector.pick_targets(source_language, count=2 if smart_secondary else 1)
        if smart_secondary:
            secondary = None
        if smart_primary:
            primary = picks[0] if picks else "en"
            if smart_secondary and len(picks) > 1:
                secondary = picks[1]
        elif smart_secondary and picks:
            secondary = next((lang for lang in picks if lang != primary), None)

    src_base = (source_language or "").lower().split("-")[0]
    fallback = normalize_speak_lang(fallback_language, allow_empty=True)
    if fallback.lower().split("-")[0] == src_base:
        fallback = ""

    def resolve(target):
        if target and src_base and target.lower().split("-")[0] == src_base:
            return fallback or None
        return target or None

    primary, secondary = resolve(primary), resolve(secondary)
    if secondary == primary:
        secondary = None
    if not primary:
        primary, secondary = secondary, None
    return primary, (secondary or None)
