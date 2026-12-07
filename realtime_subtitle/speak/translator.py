"""Streaming translation interface and implementations for the Speak pipeline.

Exposes a clean ``SpeakTranslator`` interface whose ``translate()`` method
explicitly distinguishes partial streaming revisions (``is_partial=True``) from
final sentence translations (``is_partial=False``), so hosted relay metering can
later differentiate or price them cleanly.

Implementations:
- ``DeepSeekStreamingTranslator``: async ``aiohttp`` OpenAI-compatible client
  implementing Yakutan's v12 smart-hybrid streaming prompt + completeness rescue
  merge. Reads ``DEEPSEEK_API_KEY`` (falling back to ``LLM_API_KEY``).
- ``LocalSpeakTranslator``: wraps a dedicated ``HyMT2API(backend="local")``
  instance so Speak keeps its own revision chain/history while sharing the
  loaded GGUF model weights in VRAM with Listen via ``acquire_local_engine``.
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


class SpeakTranslator:
    """Abstract streaming translator interface for Speak (BYOK or future hosted)."""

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
    ) -> None:
        cfg = resolve_speak_cloud_llm_config()
        self.api_key = (api_key if api_key is not None else cfg["api_key"]).strip()
        self.base_url = (base_url if base_url is not None else cfg["base_url"]).strip().rstrip("/")
        self.model = (model if model is not None else cfg["model"]).strip()
        self.extra_headers = extra_headers if extra_headers is not None else cfg.get("extra_headers")
        self.extra_json = extra_json if extra_json is not None else cfg.get("extra_json")
        self.timeout_seconds = float(timeout_seconds)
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
        return (
            f"You are a VRChat voice chat translator. Translate the user's message into {descriptor}.\n\n"
            f"- Output ONLY in {descriptor}. No source-language words.\n"
            "- Translate EVERY part completely. Never skip or shorten.\n"
            "- Use friendly spoken style. Avoid robotic or textbook phrasing.\n"
            f"- Formality guide: {formality_guide}\n"
            "- For idioms/slang: translate the meaning naturally.\n"
            "- If the source is a single word or short phrase, keep the translation short too.\n"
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
        parts: List[str] = []
        if context_pairs:
            history_lines = ["Previous completed translations:"]
            for src, tgt in list(context_pairs)[-5:]:
                if src and tgt:
                    history_lines.append(f"- Source: {src}\n  Translation: {tgt}")
            if len(history_lines) > 1:
                parts.append("\n".join(history_lines))

        if previous_translation:
            if is_partial:
                parts.append(
                    f"Your previous translation: {previous_translation.strip()}\n"
                    "Source text has been updated below. Translate the full updated text. "
                    "Keep wording consistent where meaning hasn't changed."
                )
            else:
                parts.append(
                    f"You previously translated part of this as: {previous_translation.strip()}\n"
                    "Now the complete sentence has arrived. Translate the COMPLETE source text below. "
                    "Start your translation the same way as your previous version, then continue."
                )

        parts.append(f"Translate this: {source}")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(parts)},
        ]

        try:
            translated = await self._call_chat(messages)
            if is_partial:
                translated = _strip_trailing_ellipsis(translated)
                return SpeakTranslationResult(text=translated, is_partial=True, backend=self.backend_name)

            if previous_translation and translated and self._needs_completeness_rescue(
                source, translated, previous_translation, previous_source, source_language, target_language
            ):
                rescue_parts = [p for p in parts[:1] if p.startswith("Previous completed")]
                rescue_parts.append(f"Translate this: {source}")
                fresh = await self._call_chat([
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": "\n\n".join(rescue_parts)},
                ])
                if fresh and len(fresh) > len(translated):
                    translated = merge_with_draft(fresh, translated)

            return SpeakTranslationResult(text=translated, is_partial=False, backend=self.backend_name)
        except Exception as exc:
            return SpeakTranslationResult(
                text="",
                is_partial=is_partial,
                backend=self.backend_name,
                error=str(exc),
            )


class LocalSpeakTranslator(SpeakTranslator):
    """Local Hy-MT2/Hy-MT3 translator sharing GGUF weights via HyMT2API registry."""

    backend_name = "local_mt"

    def __init__(self, *, local_device: Optional[str] = None) -> None:
        import realtime_subtitle.core.config as core_config
        from realtime_subtitle.streaming_translation import HyMT2API

        device = local_device or getattr(core_config, "LOCAL_TRANSLATION_DEVICE", "auto")
        self._api = HyMT2API(backend="local", local_device=device)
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
        self._loaded = False
        try:
            await asyncio.to_thread(self._api.close)
        except Exception:
            pass


class SmartLanguageSelector:
    """Tracks recent foreign speech languages from Listen to suggest Speak targets."""

    def __init__(self, window_size: int = 5, min_samples: int = 2) -> None:
        self._history: deque[str] = deque(maxlen=max(1, int(window_size)))
        self._min_samples = max(1, int(min_samples))

    def record(self, lang: Optional[str]) -> None:
        norm = normalize_speak_lang(lang, allow_empty=True)
        if norm and norm != "auto":
            self._history.append(norm)

    def clear(self) -> None:
        self._history.clear()

    def pick_targets(self, self_language: Optional[str], count: int = 1) -> List[str]:
        if len(self._history) < self._min_samples:
            return []
        self_norm = normalize_speak_lang(self_language, allow_empty=True)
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
        picks = smart_selector.pick_targets(source_language, count=2 if (smart_primary and smart_secondary) else 1)
        if smart_primary and picks:
            primary = picks[0]
            if smart_secondary and len(picks) > 1:
                secondary = picks[1]
        elif smart_secondary and picks:
            secondary = picks[0]

    src_base = normalize_speak_lang(source_language, allow_empty=True).split("-")[0].lower()
    prim_base = primary.split("-")[0].lower() if primary else ""

    if src_base and src_base != "auto" and src_base == prim_base:
        fb = normalize_speak_lang(fallback_language, allow_empty=True)
        if fb and fb.split("-")[0].lower() != src_base:
            primary = fb
        else:
            primary = None

    if secondary:
        sec_base = secondary.split("-")[0].lower()
        if (src_base and src_base == sec_base) or (primary and primary.lower() == secondary.lower()):
            secondary = None

    return primary, (secondary or None)
