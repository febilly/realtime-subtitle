"""
Configuration file - stores all configuration options and constants.
"""
import json
import os
import sys
import locale
import threading
from typing import Optional
from urllib.parse import urlencode
import requests
from dotenv import load_dotenv
from realtime_subtitle.shared.hymt_languages import (
    HYMT2_LANGUAGE_CODES_ORDERED,
    HYMT2_LANGUAGE_NAMES,
    normalize_hymt_language,
)

# Make console output resilient: on Windows a redirected stdout/stderr uses
# the ANSI code page (e.g. GBK), where the emoji used throughout the logs
# raises UnicodeEncodeError and can crash the app during import (seen in a
# packaged-exe smoke test with output redirected to a file). UTF-8 with
# errors="replace" keeps every print safe. Runs before any module print.
for _output_stream in (sys.stdout, sys.stderr):
    try:
        _output_stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ======================== Supported languages (per provider) ========================
# Providers accept different target-language sets.
# The active set/list is selected by TRANSLATION_PROVIDER (resolved further below).

# Soniox-supported languages (ISO 639-1). Source: https://soniox.com/docs/stt/concepts/supported-languages
SONIOX_SUPPORTED_LANGUAGE_CODES = {
    "af", "sq", "ar", "az", "eu", "be", "bn", "bs", "bg", "ca",
    "zh", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "gl",
    "de", "el", "gu", "he", "hi", "hu", "id", "it", "ja", "kn",
    "kk", "ko", "lv", "lt", "mk", "ms", "ml", "mr", "no", "fa",
    "pl", "pt", "pa", "ro", "ru", "sr", "sk", "sl", "es", "sw",
    "sv", "tl", "ta", "te", "th", "tr", "uk", "ur", "vi", "cy",
}

# Gemini Live Translation supported languages (normalized to primary subtag).
# Source: https://ai.google.dev/gemini-api/docs/live-api/live-translate
GEMINI_SUPPORTED_LANGUAGE_CODES = {
    "af", "ak", "sq", "am", "ar", "hy", "az", "eu", "be", "bn",
    "bg", "my", "ca", "zh", "hr", "cs", "da", "nl", "en", "et",
    "fil", "fi", "fr", "gl", "ka", "de", "el", "gu", "ha", "he",
    "hi", "hu", "is", "id", "it", "ja", "jv", "kn", "kk", "km",
    "rw", "ko", "lo", "lv", "lt", "mk", "ms", "ml", "mr", "mn",
    "ne", "no", "nb", "fa", "pl", "pt", "pa", "ro", "ru", "sr",
    "sd", "si", "sk", "sl", "es", "su", "sw", "sv", "ta", "te",
    "th", "tr", "uk", "ur", "uz", "vi", "zu",
    # Legacy alias kept for backward compatibility (mapped to "fil" for Gemini)
    "tl",
}

# Ordered language-code lists used to drive the frontend dropdown. The display
# codes can carry meaningful BCP-47 variants (e.g. Gemini splits zh into
# zh-hans/zh-hant); validation still normalizes them to the primary subtag.
SONIOX_LANGUAGE_CODES_ORDERED = [
    "af", "sq", "ar", "az", "eu", "be", "bn", "bs", "bg", "ca",
    "zh", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "gl",
    "de", "el", "gu", "he", "hi", "hu", "id", "it", "ja", "kn",
    "kk", "ko", "lv", "lt", "mk", "ms", "ml", "mr", "no", "fa",
    "pl", "pt", "pa", "ro", "ru", "sr", "sk", "sl", "es", "sw",
    "sv", "tl", "ta", "te", "th", "tr", "uk", "ur", "vi", "cy",
]

GEMINI_LANGUAGE_CODES_ORDERED = [
    "af", "ak", "sq", "am", "ar", "hy", "az", "eu", "be", "bn",
    "bg", "my", "ca", "zh-hans", "zh-hant", "hr", "cs", "da", "nl", "en",
    "et", "fil", "fi", "fr", "gl", "ka", "de", "el", "gu", "ha",
    "he", "hi", "hu", "is", "id", "it", "ja", "jv", "kn", "kk",
    "km", "rw", "ko", "lo", "lv", "lt", "mk", "ms", "ml", "mr",
    "mn", "ne", "no", "fa", "pl", "pt", "pa", "ro", "ru", "sr",
    "sd", "si", "sk", "sl", "es", "su", "sw", "sv", "ta", "te",
    "th", "tr", "uk", "ur", "uz", "vi", "zu",
]

# Translation targets follow Hy-MT2 base coverage, not the ASR source-language
# intersection. StreamRevise directions beyond Chinese/English/Japanese have
# not been quality-validated. Keep Traditional Chinese as a distinct target.
LOCAL_SUPPORTED_LANGUAGE_CODES = set(HYMT2_LANGUAGE_NAMES)
LOCAL_LANGUAGE_CODES_ORDERED = list(HYMT2_LANGUAGE_CODES_ORDERED)

# ISO 639-1 (normalized) -> Gemini BCP-47 target language code mapping.
# Codes not listed here are passed through unchanged.
GEMINI_LANGUAGE_CODE_MAP = {
    "zh": "zh-Hans",   # default to Simplified Chinese; use TARGET_LANG="zh-Hant" for Traditional
    "pt": "pt-BR",
    "tl": "fil",
}

# Full BCP-47 overrides: if the raw configured language (before normalization)
# matches one of these, use it as-is for Gemini.
GEMINI_BCP47_PASSTHROUGH = {"zh-hans": "zh-Hans", "zh-hant": "zh-Hant", "pt-br": "pt-BR", "pt-pt": "pt-PT"}

# Locales that should resolve to Traditional Chinese
_TRADITIONAL_CHINESE_LOCALES = {"zh_tw", "zh_hk", "zh_mo", "zh-tw", "zh-hk", "zh-mo"}


def normalize_language_code(lang: str) -> str:
    """Normalize language code to ISO 639-1 lowercase where possible.

    Examples:
    - 'zh_CN' -> 'zh'
    - 'en-US' -> 'en'
    - ' JA '  -> 'ja'
    """
    if lang is None:
        return ""
    value = str(lang).strip().lower()
    if not value:
        return ""

    # common separators
    for sep in ("_", "-"):
        if sep in value:
            value = value.split(sep, 1)[0]
            break

    return value


def canonicalize_language_code(lang: str) -> str:
    """Normalize a language code while preserving meaningful BCP-47 variants.

    Examples: 'zh-Hant' -> 'zh-hant', 'zh_TW' -> 'zh-hant', 'zh_CN'/'zh' -> 'zh-hans',
    'pt-BR' -> 'pt-br', 'en-US' -> 'en'. (Used by the Gemini provider.)
    """
    raw = str(lang or "").strip().lower()
    if raw in GEMINI_BCP47_PASSTHROUGH:
        return raw
    if raw in _TRADITIONAL_CHINESE_LOCALES:
        return "zh-hant"
    code = normalize_language_code(raw)
    if code == "zh":
        return "zh-hans"
    return code


def to_gemini_language_code(lang: str) -> str:
    """Convert a configured/normalized language code into a Gemini BCP-47 code."""
    raw = str(lang or "").strip()
    passthrough = GEMINI_BCP47_PASSTHROUGH.get(raw.lower())
    if passthrough:
        return passthrough
    code = normalize_language_code(raw)
    return GEMINI_LANGUAGE_CODE_MAP.get(code, code or "en")


def get_supported_language_codes(provider: str | None = None) -> set:
    """Return the validation set of supported (normalized) codes for a provider."""
    p = (provider or globals().get("TRANSLATION_PROVIDER") or "soniox")
    if p == "gemini":
        return GEMINI_SUPPORTED_LANGUAGE_CODES
    if p == "local":
        return LOCAL_SUPPORTED_LANGUAGE_CODES
    return SONIOX_SUPPORTED_LANGUAGE_CODES


def get_language_codes_ordered(provider: str | None = None) -> list:
    """Return the ordered list of display language codes for the frontend dropdown."""
    p = (provider or globals().get("TRANSLATION_PROVIDER") or "soniox")
    if p == "gemini":
        return list(GEMINI_LANGUAGE_CODES_ORDERED)
    if p == "local":
        return list(LOCAL_LANGUAGE_CODES_ORDERED)
    return list(SONIOX_LANGUAGE_CODES_ORDERED)


def is_supported_language_code(lang: str, provider: str | None = None) -> bool:
    p = provider or globals().get("TRANSLATION_PROVIDER") or "soniox"
    code = normalize_hymt_language(lang) if p == "local" else normalize_language_code(lang)
    return bool(code) and code in get_supported_language_codes(provider)


def canonicalize_target_lang(lang: str, provider: str | None = None) -> str:
    """Canonicalize a target language for the given provider (variant-aware for Gemini)."""
    p = (provider or globals().get("TRANSLATION_PROVIDER") or "soniox")
    if p == "local":
        return normalize_hymt_language(lang)
    return canonicalize_language_code(lang) if p == "gemini" else normalize_language_code(lang)


def _system_default_locale() -> str:
    """Best-effort system default locale (e.g. 'zh_CN', 'en_US', 'zh-CN').

    Replaces the deprecated ``locale.getdefaultlocale()`` (removal planned for
    Python 3.15) with the same resolution order: LC_ALL/LC_CTYPE/LANG/
    LANGUAGE environment variables, then (on Windows) the user default locale
    via the Win32 API (which returns a BCP-47 name like 'zh-CN').
    ``locale.getlocale()`` is only a last-resort fallback: on Windows it
    returns the native setlocale form (e.g. 'Chinese (Simplified)_China'),
    which cannot be mapped to an ISO language code.
    """
    for env_var in ("LC_ALL", "LC_CTYPE", "LANG", "LANGUAGE"):
        value = (os.environ.get(env_var) or "").strip()
        if value:
            # Strip encoding ('zh_CN.UTF-8') and modifier ('zh_CN@pinyin').
            return value.split(".", 1)[0].split("@", 1)[0] or value
    if sys.platform == "win32":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, len(buffer)):
                return buffer.value or ""
        except Exception:
            pass
    try:
        value = (locale.getlocale() or (None, None))[0]
        if value:
            return str(value)
    except Exception:
        pass
    return ""


def system_prefers_12_hour_clock() -> Optional[bool]:
    """Return True for 12-hour, False for 24-hour, or None if unknown.

    On Windows, queries ``LOCALE_ITIME`` for the user's default locale (without
    ``LOCALE_NOUSEROVERRIDE`` so custom short-time overrides in Settings are
    respected). Other platforms return ``None`` so the frontend falls back to
    ``Intl.DateTimeFormat``'s resolved locale preference.
    """
    if sys.platform == "win32":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(16)
            if ctypes.windll.kernel32.GetLocaleInfoEx(None, 0x00000023, buffer, len(buffer)):
                if buffer.value == "0":
                    return True
                if buffer.value == "1":
                    return False
        except Exception:
            pass
    return None


def is_system_traditional_chinese() -> bool:
    """Return True if the host system locale is set to Traditional Chinese."""
    try:
        for env_var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
            val = (os.environ.get(env_var) or "").strip().lower()
            if any(loc in val for loc in _TRADITIONAL_CHINESE_LOCALES) or "traditional" in val:
                return True
        try:
            loc = str(locale.getlocale()[0] or "").lower()
        except Exception:
            loc = ""
        if not loc:
            loc = _system_default_locale().lower()
        if any(loc.startswith(t) or loc == t for t in _TRADITIONAL_CHINESE_LOCALES) or "traditional" in loc or "tw" in loc or "hk" in loc or "mo" in loc or "hant" in loc:
            return True
    except Exception:
        pass
    return False


# English display names for language codes, used to enrich LLM translate/refine
# prompts so the model is told the full language name, not just the code.
# Mirrors the English names in the frontend LANGUAGE_NAME_MAP (static/app.js).
LANGUAGE_ENGLISH_NAMES = {
    "af": "Afrikaans", "ak": "Akan", "sq": "Albanian", "am": "Amharic",
    "ar": "Arabic", "hy": "Armenian", "az": "Azerbaijani", "eu": "Basque",
    "be": "Belarusian", "bn": "Bengali", "bs": "Bosnian", "bg": "Bulgarian",
    "my": "Burmese", "ca": "Catalan",
    "zh": "Chinese (Traditional)" if is_system_traditional_chinese() else "Chinese (Simplified)",
    "zh-hans": "Chinese (Simplified)", "zh-hant": "Chinese (Traditional)",
    "hr": "Croatian", "cs": "Czech", "da": "Danish", "nl": "Dutch",
    "en": "English", "et": "Estonian", "fil": "Filipino", "fi": "Finnish",
    "fr": "French", "gl": "Galician", "ka": "Georgian", "de": "German",
    "el": "Greek", "gu": "Gujarati", "ha": "Hausa", "he": "Hebrew",
    "hi": "Hindi", "hu": "Hungarian", "is": "Icelandic", "id": "Indonesian",
    "it": "Italian", "ja": "Japanese", "jv": "Javanese", "kn": "Kannada",
    "kk": "Kazakh", "km": "Khmer", "rw": "Kinyarwanda", "ko": "Korean",
    "lo": "Lao", "lv": "Latvian", "lt": "Lithuanian", "mk": "Macedonian",
    "ms": "Malay", "ml": "Malayalam", "mr": "Marathi", "mn": "Mongolian",
    "ne": "Nepali", "no": "Norwegian", "fa": "Persian", "pl": "Polish",
    "pt": "Portuguese", "pa": "Punjabi", "ro": "Romanian", "ru": "Russian",
    "sr": "Serbian", "sd": "Sindhi", "si": "Sinhala", "sk": "Slovak",
    "sl": "Slovenian", "es": "Spanish", "su": "Sundanese", "sw": "Swahili",
    "sv": "Swedish", "tl": "Tagalog", "ta": "Tamil", "te": "Telugu",
    "th": "Thai", "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu",
    "uz": "Uzbek", "vi": "Vietnamese", "cy": "Welsh", "zu": "Zulu",
    "bo": "Tibetan", "ug": "Uyghur", "yue": "Cantonese",
}


def language_english_name(lang: str) -> str:
    """Return the English name for a language code, or '' when unknown.

    Tries the raw code first (so BCP-47 variants like 'zh-hant' resolve to
    'Chinese (Traditional)'), then falls back to the normalized primary subtag.
    """
    raw = str(lang or "").strip().lower()
    if not raw:
        return ""
    if raw == "zh":
        return "Chinese (Traditional)" if is_system_traditional_chinese() else "Chinese (Simplified)"
    if raw in LANGUAGE_ENGLISH_NAMES:
        return LANGUAGE_ENGLISH_NAMES[raw]
    norm = normalize_language_code(raw)
    if norm == "zh":
        return "Chinese (Traditional)" if is_system_traditional_chinese() else "Chinese (Simplified)"
    return LANGUAGE_ENGLISH_NAMES.get(norm, "")


def describe_target_language(lang: str) -> str:
    """Human-readable target-language description for LLM prompts.

    Returns e.g. 'zh (Chinese)' so the model gets both the code and the name.
    Falls back to just the code, or 'unknown' when empty.
    """
    raw = str(lang or "").strip()
    if not raw:
        return "unknown"
    name = language_english_name(raw)
    return f"{raw} ({name})" if name else raw

# Load .env here so env vars are available when other modules import this config.
load_dotenv()


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    value = str(value).strip().lower()
    if value in ("1", "true", "yes", "y", "on"):
        return True
    if value in ("0", "false", "no", "n", "off"):
        return False
    return default


def _env_optional_bool(name: str) -> bool | None:
    """Parse an optional boolean env var. Returns None when unset/unrecognized."""
    value = os.environ.get(name)
    if value is None:
        return None
    value = str(value).strip().lower()
    if value in ("1", "true", "yes", "y", "on"):
        return True
    if value in ("0", "false", "no", "n", "off"):
        return False
    return None


def _derive_sleep_on_silence(uses_temp: bool, override: bool | None) -> bool:
    """Effective silence-sleep flag for a given key type.

    Temporary (dispenser) keys never sleep on silence: their streams have a hard
    lifetime managed by the rollover mechanism, so the cost saver is reserved for
    persistent/real keys. The explicit env/CLI override only applies to real keys.
    """
    if uses_temp:
        return False
    return override if override is not None else True


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        return int(str(value).strip())
    except Exception:
        return default


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        return float(str(value).strip())
    except Exception:
        return default


def _env_optional_float(name: str) -> float | None:
    value = os.environ.get(name)
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(str(value).strip())
    except Exception:
        print(f"⚠️  {name} is not a valid number, ignoring")
        return None


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None else str(value)


def _env_json(name: str, default: dict | None = None) -> dict:
    """Parse an environment variable as a JSON object (dict).

    Returns the default (or empty dict) if the env var is unset, empty, or invalid.
    """
    if default is None:
        default = {}
    value = os.environ.get(name)
    if not value:
        return default
    try:
        parsed = json.loads(str(value).strip())
        if isinstance(parsed, dict):
            return parsed
        print(f"⚠️  {name} is not a JSON object, ignoring")
        return default
    except json.JSONDecodeError:
        print(f"⚠️  {name} is not valid JSON, ignoring")
        return default

# ======================== Translation provider selection ========================
# Which STT/translation backend to use: "soniox" | "gemini" | "local".
# Normally resolved interactively at startup (see provider_setup.py) and persisted
# to .env as TRANSLATION_PROVIDER. If unset/invalid here, default to "soniox".
_TRANSLATION_PROVIDER_RAW = _env_str("TRANSLATION_PROVIDER", "")
TRANSLATION_PROVIDER = str(_TRANSLATION_PROVIDER_RAW).strip().lower()
if TRANSLATION_PROVIDER not in ("soniox", "gemini", "local"):
    if _TRANSLATION_PROVIDER_RAW.strip():
        print(f"⚠️  Invalid TRANSLATION_PROVIDER: {_TRANSLATION_PROVIDER_RAW}, fallback to: soniox")
    TRANSLATION_PROVIDER = "soniox"


# ======================== Local Qwen3-ASR + Hy-MT2 ========================
# These settings intentionally live in the shared configuration module so the
# Web UI can update them without restarting the HTTP server.  Models and native
# runtimes are resolved lazily by local_inference.model_manager.
VAD_ENABLED = _env_bool("LOCAL_VAD_ENABLED", True)
_LOCAL_VAD_MODE_RAW = _env_str("LOCAL_VAD_MODE", "firered").strip().lower()
if _LOCAL_VAD_MODE_RAW in ("firered", "energy", "disabled"):
    LOCAL_VAD_MODE = _LOCAL_VAD_MODE_RAW
else:
    if _LOCAL_VAD_MODE_RAW:
        print(f"⚠️  Invalid LOCAL_VAD_MODE: {_LOCAL_VAD_MODE_RAW}, fallback to: firered")
    LOCAL_VAD_MODE = "firered"
LOCAL_VAD_THRESHOLD = min(1.0, max(0.0, _env_float("LOCAL_VAD_THRESHOLD", 0.5)))
LOCAL_VAD_MIN_SPEECH_DURATION = max(0.05, _env_float("LOCAL_VAD_MIN_SPEECH_DURATION", 1.0))
LOCAL_VAD_MAX_SPEECH_DURATION = max(
    LOCAL_VAD_MIN_SPEECH_DURATION,
    _env_float("LOCAL_VAD_MAX_SPEECH_DURATION", 30.0),
)
LOCAL_VAD_SILENCE_DURATION = max(0.05, _env_float("LOCAL_VAD_SILENCE_DURATION", 0.8))
VAD_PRE_SPEECH_DURATION = max(0.0, _env_float("LOCAL_VAD_PRE_SPEECH_DURATION", 0.5))

LOCAL_INFERENCE_DEVICE = _env_str("LOCAL_INFERENCE_DEVICE", "auto").strip().lower() or "auto"
LOCAL_ASR_MODEL = _env_str("LOCAL_ASR_MODEL", "").strip().lower()
LOCAL_COHERE_TRANSCRIPT_STYLE = (
    "clean"
    if _env_str("LOCAL_COHERE_TRANSCRIPT_STYLE", "verbatim").strip().lower() == "clean"
    else "verbatim"
)
LOCAL_QWEN_ENCODER_DEVICE = (
    _env_str("LOCAL_QWEN_ENCODER_DEVICE", "auto").strip().lower() or "auto"
)
LOCAL_TRANSLATION_DEVICE = _env_str("LOCAL_TRANSLATION_DEVICE", "auto").strip().lower() or "auto"
LOCAL_TRANSLATION_MODEL = _env_str("LOCAL_MT_MODEL", "").strip().lower()
LOCAL_INFERENCE_BACKEND = "remote" if _env_str("LOCAL_INFERENCE_BACKEND", "local").strip().lower() == "remote" else "local"
LOCAL_INFERENCE_SERVER_URL = _env_str("LOCAL_INFERENCE_SERVER_URL", "ws://127.0.0.1:18775").strip()
LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS = max(1.0, _env_float("LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS", 10.0))

LOCAL_INCREMENTAL_ASR = _env_bool("LOCAL_INCREMENTAL_ASR", True)
LOCAL_INCREMENTAL_TRIGGER_SILENCE_MS = max(
    0, _env_int("LOCAL_INCREMENTAL_TRIGGER_SILENCE_MS", 10)
)
LOCAL_INCREMENTAL_MIN_UPDATE_INTERVAL = max(
    0.1, _env_float("LOCAL_INCREMENTAL_MIN_UPDATE_INTERVAL", 0.3)
)
LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL = max(
    LOCAL_INCREMENTAL_MIN_UPDATE_INTERVAL,
    _env_float("LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL", 4.0),
)

# Continuous-speech semantic commits. Qwen hypotheses are presented as they
# are scanned; only a punctuation boundary that is internal, has right context
# and remains stable across revisions is committed.
LOCAL_SEMANTIC_BOUNDARY_ENABLED = _env_bool("LOCAL_SEMANTIC_BOUNDARY_ENABLED", True)
# "text": finalize a stable sentence immediately and keep its audio in the
# window (later hypotheses have it stripped); trim that audio separately with
# one verifying probe. "audio": locate the boundary with several probes and
# cut before finalizing (the original behaviour).
LOCAL_SEMANTIC_COMMIT_MODE = (
    "audio"
    if _env_str("LOCAL_SEMANTIC_COMMIT_MODE", "text").strip().lower() == "audio"
    else "text"
)
LOCAL_SEMANTIC_TEXT_COMMIT_MIN_AUDIO_SECONDS = max(
    0.5, _env_float("LOCAL_SEMANTIC_TEXT_COMMIT_MIN_AUDIO_SECONDS", 1.5)
)
# Text mode: trim once this much committed speech sits in the window, cutting
# this far before its estimated end.
LOCAL_SEMANTIC_TRIM_MIN_SECONDS = max(
    2.0, _env_float("LOCAL_SEMANTIC_TRIM_MIN_SECONDS", 6.0)
)
LOCAL_SEMANTIC_TRIM_MARGIN_SECONDS = max(
    0.3, _env_float("LOCAL_SEMANTIC_TRIM_MARGIN_SECONDS", 2.0)
)
LOCAL_SEMANTIC_BOUNDARY_MIN_AUDIO_SECONDS = max(
    1.0, _env_float("LOCAL_SEMANTIC_BOUNDARY_MIN_AUDIO_SECONDS", 8.0)
)
LOCAL_SEMANTIC_BOUNDARY_SCAN_INTERVAL = max(
    0.5, _env_float("LOCAL_SEMANTIC_BOUNDARY_SCAN_INTERVAL", 1.0)
)
LOCAL_SEMANTIC_BOUNDARY_CONFIRM_INTERVAL = max(
    0.2, _env_float("LOCAL_SEMANTIC_BOUNDARY_CONFIRM_INTERVAL", 0.35)
)
LOCAL_SEMANTIC_BOUNDARY_STABLE_UPDATES = max(
    2, _env_int("LOCAL_SEMANTIC_BOUNDARY_STABLE_UPDATES", 2)
)
LOCAL_SEMANTIC_BOUNDARY_MIN_RIGHT_CHARS = max(
    1, _env_int("LOCAL_SEMANTIC_BOUNDARY_MIN_RIGHT_CHARS", 2)
)
# Agree on a stable prefix by its words, so a comma/period revision inside it
# does not restart agreement. The boundary itself must still agree.
LOCAL_SEMANTIC_BOUNDARY_LEXICAL_AGREEMENT = _env_bool(
    "LOCAL_SEMANTIC_BOUNDARY_LEXICAL_AGREEMENT", True
)
LOCAL_SEMANTIC_BOUNDARY_REPLAY_MS = max(
    160, _env_int("LOCAL_SEMANTIC_BOUNDARY_REPLAY_MS", 800)
)
LOCAL_SEMANTIC_BOUNDARY_SCOUT_ENABLED = _env_bool(
    "LOCAL_SEMANTIC_BOUNDARY_SCOUT_ENABLED", False
)
LOCAL_SEMANTIC_BOUNDARY_MODEL_DIR = _env_str(
    "LOCAL_SEMANTIC_BOUNDARY_MODEL_DIR", ""
).strip()
LOCAL_SEMANTIC_BOUNDARY_SCOUT_THREADS = max(
    1, _env_int("LOCAL_SEMANTIC_BOUNDARY_SCOUT_THREADS", 2)
)
LOCAL_SEMANTIC_BOUNDARY_QWEN_LOCATOR_PROBES = max(
    0, _env_int("LOCAL_SEMANTIC_BOUNDARY_QWEN_LOCATOR_PROBES", 4)
)
LOCAL_SEMANTIC_BOUNDARY_QWEN_LOCATOR_RESOLUTION_MS = max(
    80, _env_int("LOCAL_SEMANTIC_BOUNDARY_QWEN_LOCATOR_RESOLUTION_MS", 160)
)

# Qwen3-ASR size ("1.7B" or "0.6B"); files per size are in model_manager.QWEN3_ASR_VARIANTS.
LOCAL_QWEN_ASR_MODEL = _env_str("LOCAL_QWEN_ASR_MODEL", "1.7B").strip() or "1.7B"
# Experiments only: other decoder / mmproj file names in the same model folder.
LOCAL_QWEN_ASR_DECODER_FILE = _env_str("LOCAL_QWEN_ASR_DECODER_FILE", "").strip()
LOCAL_QWEN_ASR_MMPROJ_FILE = _env_str("LOCAL_QWEN_ASR_MMPROJ_FILE", "").strip()
LOCAL_QWEN_ASR_N_CTX = max(512, _env_int("LOCAL_QWEN_ASR_N_CTX", 2048))
# Q8_0 KV cache for the ASR decoder (half the f16 size).
LOCAL_QWEN_ASR_KV_Q8 = _env_bool("LOCAL_QWEN_ASR_KV_Q8", True)
LOCAL_QWEN_CONTEXT_MAX_TOKENS = max(0, _env_int("LOCAL_QWEN_CONTEXT_MAX_TOKENS", 1024))
LOCAL_QWEN_LOG_PIPELINE_TIMING = _env_bool("LOCAL_QWEN_LOG_PIPELINE_TIMING", True)
LOCAL_SPECULATIVE_DECODE = _env_bool("LOCAL_SPECULATIVE_DECODE", True)
# 0 = greedy. Sampling the same growing audio at a temperature re-rolls every
# near-tie (comma vs period, homophones) on each partial.
LOCAL_QWEN_ASR_TEMPERATURE = max(0.0, _env_float("LOCAL_QWEN_ASR_TEMPERATURE", 0.0))
# Keep a token from the previous partial when its logit is within this margin
# of the model's pick (1.0 = still kept while the model rates it >= 37% as
# likely). 0 disables. Needs LOCAL_SPECULATIVE_DECODE and greedy decoding.
# Replays: 0 left ~2x the pending rows; 2.0 locked in a few early mishearings.
LOCAL_QWEN_ASR_DRAFT_BIAS = max(0.0, _env_float("LOCAL_QWEN_ASR_DRAFT_BIAS", 1.0))
# The newest previous-partial tokens were heard mid-word; leave them free.
LOCAL_QWEN_ASR_DRAFT_BIAS_TAIL_TOKENS = max(
    0, _env_int("LOCAL_QWEN_ASR_DRAFT_BIAS_TAIL_TOKENS", 6)
)
LOCAL_COHERE_ASR_DRAFT_BIAS = max(
    0.0, _env_float("LOCAL_COHERE_ASR_DRAFT_BIAS", LOCAL_QWEN_ASR_DRAFT_BIAS)
)
LOCAL_COHERE_ASR_DRAFT_BIAS_TAIL_TOKENS = max(
    0, _env_int("LOCAL_COHERE_ASR_DRAFT_BIAS_TAIL_TOKENS", LOCAL_QWEN_ASR_DRAFT_BIAS_TAIL_TOKENS)
)
LOCAL_MT_PROMPT_CACHE = _env_bool("LOCAL_MT_PROMPT_CACHE", True)
# Q8_0 KV cache for Hy-MT2. Saves 60 MB but changed 16 of 180 translations, some for the worse.
LOCAL_MT_KV_Q8 = _env_bool("LOCAL_MT_KV_Q8", False)
# When the source grew but Hy-MT2 is about to stop right after reproducing the
# previous translation verbatim, lower the stop tokens' logits by this much so it
# goes on to translate the new part. 0 disables. Swept on 180 zh/en/ja streams
# (2250 steps): omissions fixed 35/52/64% at 1/2/3, invented-content steps
# 0.13/0.18/0.49%. 3 nearly triples the hallucinations, so 2.
LOCAL_MT_EOS_PENALTY = max(0.0, _env_float("LOCAL_MT_EOS_PENALTY", 2.0))
# If it still ends on the previous translation although the source gained at least
# LOCAL_MT_FRESH_MIN_ADD content units (CJK chars / words), translate once more
# without the previous source/translation in the prompt and keep it if it says more.
# Same 180 streams: labeled omissions 134 -> 35 with the EOS penalty (60 without),
# but a reviewer found ~1 in 3 of the real fixes rewords earlier text wrongly
# (grandma -> aunt, 8 minutes -> 80%), mostly from Japanese. Off by default.
LOCAL_MT_FRESH_RETRY = _env_bool("LOCAL_MT_FRESH_RETRY", False)
LOCAL_MT_FRESH_MIN_ADD = max(1, _env_int("LOCAL_MT_FRESH_MIN_ADD", 2))

# Conservative estimates used only for GPU auto-selection.
QWEN3_ASR_VRAM_MB = max(0, _env_int("QWEN3_ASR_VRAM_MB", 1530))
QWEN3_ASR_ENCODER_VRAM_MB = max(0, _env_int("QWEN3_ASR_ENCODER_VRAM_MB", 510))
HYMT2_VRAM_MB = max(0, _env_int("HYMT2_VRAM_MB", 1200))


def sanitize_local_device(value: str) -> str:
    """Normalize a llama.cpp local-device selector."""
    from realtime_subtitle.local_inference.gpu_devices import sanitize_device
    return sanitize_device(value)


def sanitize_local_asr_model(value: str | None) -> str:
    """Normalize a local ASR model id; empty/'auto' clears explicit selection."""
    raw = str(value or "").strip().lower()
    if not raw or raw == "auto":
        return ""
    from realtime_subtitle.local_inference.model_manager import normalize_asr_model
    normalized = normalize_asr_model(raw)
    if normalized is None:
        raise ValueError(f"Unsupported local ASR model: {value}")
    return normalized


def get_local_asr_model() -> str:
    """Return the active local ASR model id (env override > config > auto)."""
    from realtime_subtitle.local_inference.model_manager import get_selected_asr_model
    return get_selected_asr_model()


def sanitize_local_translation_model(value: str | None) -> str:
    """Normalize a local translation model id; empty/'auto' clears explicit selection."""
    raw = str(value or "").strip().lower()
    if not raw or raw == "auto":
        return ""
    from realtime_subtitle.local_inference.model_manager import normalize_translation_model
    normalized = normalize_translation_model(raw)
    if normalized is None:
        raise ValueError(f"Unsupported local translation model: {value}")
    return normalized


def get_local_translation_model() -> str:
    """Return the active local translation model id (env override > config > auto)."""
    from realtime_subtitle.local_inference.model_manager import get_selected_translation_model
    return get_selected_translation_model()


def sanitize_qwen_encoder_device(value: str) -> str:
    """Normalize the ONNX encoder execution-provider selector."""
    normalized = str(value or "auto").strip().lower()
    if normalized == "directml":
        normalized = "gpu"
    return normalized if normalized in {"auto", "cpu", "gpu"} else "auto"


# Ranges the settings sliders offer; values from the UI are clamped to them.
LOCAL_VAD_SILENCE_DURATION_RANGE = (0.4, 2.0)
LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL_RANGE = (1.0, 8.0)


def _clamped_seconds(value, value_range: tuple[float, float]) -> float:
    number = float(value)
    if number != number:  # NaN
        raise ValueError("Invalid duration")
    low, high = value_range
    return round(min(high, max(low, number)), 2)


def set_local_inference_config(
    *,
    backend: str | None = None,
    server_url: str | None = None,
    remote_timeout_seconds: float | None = None,
    asr_device: str | None = None,
    asr_model: str | None = None,
    encoder_device: str | None = None,
    translation_device: str | None = None,
    translation_model: str | None = None,
    vad_silence_duration: float | None = None,
    incremental_max_update_interval: float | None = None,
) -> dict:
    """Apply inference location, device and timing choices for the next session."""
    global LOCAL_INFERENCE_DEVICE, LOCAL_ASR_MODEL, LOCAL_QWEN_ENCODER_DEVICE, LOCAL_TRANSLATION_DEVICE
    global LOCAL_TRANSLATION_MODEL
    global LOCAL_INFERENCE_BACKEND, LOCAL_INFERENCE_SERVER_URL, LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS
    global LOCAL_VAD_SILENCE_DURATION, LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL
    silence = (None if vad_silence_duration is None
               else _clamped_seconds(vad_silence_duration, LOCAL_VAD_SILENCE_DURATION_RANGE))
    max_interval = (None if incremental_max_update_interval is None
                    else _clamped_seconds(incremental_max_update_interval,
                                          LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL_RANGE))
    selected_backend = LOCAL_INFERENCE_BACKEND if backend is None else str(backend).strip().lower()
    if selected_backend not in {"local", "remote"}:
        raise ValueError("Invalid inference backend")
    from realtime_subtitle.local_inference.remote_client import normalize_server_url
    selected_url = normalize_server_url(LOCAL_INFERENCE_SERVER_URL if server_url is None else server_url)
    if selected_backend == "remote" and not selected_url:
        raise ValueError("远程推理服务器地址为空")
    selected_timeout = (LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS if remote_timeout_seconds is None
                        else float(remote_timeout_seconds))
    if not 1 <= selected_timeout <= 600:
        raise ValueError("远程推理超时须在 1–600 秒之间")
    selected_asr_model = (
        LOCAL_ASR_MODEL
        if asr_model is None
        else sanitize_local_asr_model(asr_model)
    )
    selected_translation_model = (
        LOCAL_TRANSLATION_MODEL
        if translation_model is None
        else sanitize_local_translation_model(translation_model)
    )
    LOCAL_INFERENCE_BACKEND = selected_backend
    LOCAL_INFERENCE_SERVER_URL = selected_url
    LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS = selected_timeout
    if asr_device is not None:
        LOCAL_INFERENCE_DEVICE = sanitize_local_device(asr_device)
    if asr_model is not None:
        LOCAL_ASR_MODEL = selected_asr_model
    if encoder_device is not None:
        LOCAL_QWEN_ENCODER_DEVICE = sanitize_qwen_encoder_device(encoder_device)
    if translation_device is not None:
        LOCAL_TRANSLATION_DEVICE = sanitize_local_device(translation_device)
    if translation_model is not None:
        LOCAL_TRANSLATION_MODEL = selected_translation_model
    if silence is not None:
        LOCAL_VAD_SILENCE_DURATION = silence
    if max_interval is not None:
        LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL = max(LOCAL_INCREMENTAL_MIN_UPDATE_INTERVAL, max_interval)
    return {
        "backend": LOCAL_INFERENCE_BACKEND,
        "server_url": LOCAL_INFERENCE_SERVER_URL,
        "remote_timeout_seconds": LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS,
        "asr_device": LOCAL_INFERENCE_DEVICE,
        "asr_model": get_local_asr_model(),
        "encoder_device": LOCAL_QWEN_ENCODER_DEVICE,
        "translation_device": LOCAL_TRANSLATION_DEVICE,
        "translation_model": get_local_translation_model(),
        "vad_silence_duration": LOCAL_VAD_SILENCE_DURATION,
        "incremental_max_update_interval": LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL,
    }


def _env_optional_bool_any(names: tuple[str, ...]) -> bool | None:
    for name in names:
        value = _env_optional_bool(name)
        if value is not None:
            return value
    return None


# Active validation set (selected by the resolved provider).
SUPPORTED_LANGUAGE_CODES = get_supported_language_codes(TRANSLATION_PROVIDER)

# Shared local VAD/silence-sleep tuning. These values feed the same
# AudioSendRouter for every provider. Old provider-specific names
# (SONIOX_SLEEP_*, GEMINI_SLEEP_*, ...) are only reported by legacy_env.py.
SLEEP_IDLE_SECONDS = max(1.0, _env_float("SLEEP_IDLE_SECONDS", 30.0))
SLEEP_PRE_ROLL_SECONDS = max(0.0, _env_float("SLEEP_PRE_ROLL_SECONDS", 0.45))
SLEEP_SPEECH_GRACE_SECONDS = max(
    0.0,
    _env_float("SLEEP_SPEECH_GRACE_SECONDS", 0.45),
)
SLEEP_SPEECH_WINDOW_SECONDS = max(
    SLEEP_SPEECH_GRACE_SECONDS,
    _env_float("SLEEP_SPEECH_WINDOW_SECONDS", 0.9),
)
SLEEP_WAKE_SPEECH_SECONDS = max(
    SLEEP_SPEECH_GRACE_SECONDS,
    _env_float("SLEEP_WAKE_SPEECH_SECONDS", 0.65),
)
SLEEP_WAKE_SPEECH_WINDOW_SECONDS = max(
    SLEEP_WAKE_SPEECH_SECONDS,
    _env_float("SLEEP_WAKE_SPEECH_WINDOW_SECONDS", 0.9),
)
SLEEP_VAD_THRESHOLD = min(
    1.0,
    max(0.0, _env_float("SLEEP_VAD_THRESHOLD", 0.5)),
)
SLEEP_WAKE_VAD_THRESHOLD = min(
    1.0,
    max(0.0, _env_float("SLEEP_WAKE_VAD_THRESHOLD", 0.6)),
)
ROLLOVER_VAD_THRESHOLD = min(
    1.0,
    max(0.0, _env_float("ROLLOVER_VAD_THRESHOLD", 0.8)),
)

# Soniox API configuration
SONIOX_WEBSOCKET_URL = _env_str("SONIOX_WEBSOCKET_URL", "wss://stt-rt.soniox.com/transcribe-websocket")

# Soniox regional endpoints (UI-selectable). Default region is United States.
SONIOX_REGION_URLS = {
    "us": "wss://stt-rt.soniox.com/transcribe-websocket",
    "eu": "wss://stt-rt.eu.soniox.com/transcribe-websocket",
    "jp": "wss://stt-rt.jp.soniox.com/transcribe-websocket",
}


def _infer_soniox_region(url: str) -> str:
    for region, region_url in SONIOX_REGION_URLS.items():
        if region_url == url:
            return region
    return "us"


# Active region; inferred from any explicit URL override so a custom endpoint is preserved.
SONIOX_REGION = _infer_soniox_region(SONIOX_WEBSOCKET_URL)

# True when SONIOX_WEBSOCKET_URL is explicitly set in the environment (.env),
# i.e. the backend pins a Soniox address. The UI uses this to disable region
# selection and show a "custom" label, regardless of which URL was provided.
SONIOX_CUSTOM_URL = bool(os.environ.get("SONIOX_WEBSOCKET_URL", "").strip())

# Selectable recognition models, newest first. Labels are product names and are
# not translated.
SONIOX_MODEL_OPTIONS = (
    ("stt-rt-v6", "Soniox STT v6"),
    ("stt-rt-v5", "Soniox STT v5"),
)
MODEL_SUNSET_DATES = {
    "stt-rt-v5": "2027-01-31",
}
GEMINI_MODEL_OPTIONS = (
    ("gemini-4-live-translate", "Gemini 4 Live Translate"),
    ("gemini-3.5-live-translate-preview", "Gemini 3.5 Live Translate"),
)
PROVIDER_MODEL_OPTIONS = {"soniox": SONIOX_MODEL_OPTIONS, "gemini": GEMINI_MODEL_OPTIONS}
DEFAULT_PROVIDER_MODELS = {
    "soniox": "stt-rt-v5",
    "gemini": GEMINI_MODEL_OPTIONS[0][0],
}

# Active Soniox model. SONIOX_MODEL in .env may name any model (also one not
# listed above); the UI can switch it at runtime via set_provider_model().
SONIOX_MODEL = _env_str("SONIOX_MODEL", DEFAULT_PROVIDER_MODELS["soniox"])
_ENV_SONIOX_MODEL = SONIOX_MODEL

SONIOX_TEMP_KEY_URL = os.environ.get("SONIOX_TEMP_KEY_URL")
SONIOX_USES_TEMP_API_KEY = not bool(os.environ.get("SONIOX_API_KEY", "").strip())

# Optional stream rollover for temporary API keys whose websocket streams have
# a hard lifetime. Set this in .env to proactively start a fresh stream.
_SONIOX_STREAM_DURATION_SECONDS_RAW = _env_optional_float("SONIOX_STREAM_DURATION_SECONDS")
if _SONIOX_STREAM_DURATION_SECONDS_RAW is not None and _SONIOX_STREAM_DURATION_SECONDS_RAW <= 0:
    print("⚠️  SONIOX_STREAM_DURATION_SECONDS must be greater than 0, ignoring")
    _SONIOX_STREAM_DURATION_SECONDS_RAW = None
SONIOX_STREAM_DURATION_SECONDS = _SONIOX_STREAM_DURATION_SECONDS_RAW

# Optional cost saver: close the Soniox websocket after long local silence and
# reopen it when local VAD sees speech again. Only enabled for persistent/real
# keys (temporary dispenser keys keep their streams open). The active key type
# can change at runtime via provider/key hot-switch, so this is recomputed in
# set_uses_temp_api_key().
_SONIOX_SLEEP_ON_SILENCE_OVERRIDE = _env_optional_bool_any(("SONIOX_SLEEP_ON_SILENCE", "SLEEP_ON_SILENCE"))
_RUNTIME_SLEEP_ON_SILENCE_OVERRIDE: bool | None = None
SONIOX_SLEEP_ON_SILENCE = _derive_sleep_on_silence(
    SONIOX_USES_TEMP_API_KEY, _SONIOX_SLEEP_ON_SILENCE_OVERRIDE
)

# Gemini Live API configuration
GEMINI_WEBSOCKET_URL = _env_str(
    "GEMINI_WEBSOCKET_URL",
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
)
# Active Gemini model, without the "models/" prefix. Same rules as SONIOX_MODEL.
GEMINI_MODEL = _env_str("GEMINI_MODEL", DEFAULT_PROVIDER_MODELS["gemini"]).removeprefix("models/")
_ENV_GEMINI_MODEL = GEMINI_MODEL
GEMINI_TEMP_KEY_URL = os.environ.get("GEMINI_TEMP_KEY_URL")
GEMINI_USES_TEMP_API_KEY = not bool(os.environ.get("GEMINI_API_KEY", "").strip())

# GEMINI_ECHO_TARGET_LANGUAGE is fixed off; see its definition after the OSC
# mode block below.

# Optional stream rollover: proactively start a fresh Live API stream before the
# configured lifetime is reached (Gemini Live sessions also have hard limits).
_GEMINI_STREAM_DURATION_SECONDS_RAW = _env_optional_float("GEMINI_STREAM_DURATION_SECONDS")
if _GEMINI_STREAM_DURATION_SECONDS_RAW is not None and _GEMINI_STREAM_DURATION_SECONDS_RAW <= 0:
    print("⚠️  GEMINI_STREAM_DURATION_SECONDS must be greater than 0, ignoring")
    _GEMINI_STREAM_DURATION_SECONDS_RAW = None
GEMINI_STREAM_DURATION_SECONDS = _GEMINI_STREAM_DURATION_SECONDS_RAW

# Optional cost saver: close the Gemini websocket after long local silence and
# reopen it when local VAD sees speech again. By default, sleep only when a
# persistent GEMINI_API_KEY is configured.
_GEMINI_SLEEP_ON_SILENCE_OVERRIDE = _env_optional_bool_any(("GEMINI_SLEEP_ON_SILENCE", "SLEEP_ON_SILENCE"))
GEMINI_SLEEP_ON_SILENCE = _derive_sleep_on_silence(
    GEMINI_USES_TEMP_API_KEY, _GEMINI_SLEEP_ON_SILENCE_OVERRIDE
)


def get_sleep_on_silence_enabled(provider: str | None = None) -> bool:
    """Return the requested auto-sleep preference before key-type gating."""
    if _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE is not None:
        return _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE
    p = str(provider or TRANSLATION_PROVIDER or "soniox").strip().lower()
    override = (
        _GEMINI_SLEEP_ON_SILENCE_OVERRIDE
        if p == "gemini"
        else _SONIOX_SLEEP_ON_SILENCE_OVERRIDE
    )
    return override if override is not None else True


def get_sleep_idle_seconds() -> float:
    """Return the active Listen auto-sleep idle timeout in seconds."""
    try:
        value = float(SLEEP_IDLE_SECONDS)
    except Exception:
        return 30.0
    return max(5.0, min(600.0, value)) if value > 0 else 30.0


def set_sleep_idle_seconds(seconds: float) -> float:
    """Hot-apply the Listen auto-sleep idle timeout (clamped 5..600 s)."""
    global SLEEP_IDLE_SECONDS
    value = float(seconds)
    if value != value:
        raise ValueError("Invalid idle_seconds")
    SLEEP_IDLE_SECONDS = max(5.0, min(600.0, value))
    return SLEEP_IDLE_SECONDS


def set_sleep_on_silence_enabled(enabled: bool) -> bool:
    """Hot-apply the shared auto-sleep preference to both providers."""
    global _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE
    global SONIOX_SLEEP_ON_SILENCE, GEMINI_SLEEP_ON_SILENCE

    _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE = bool(enabled)
    SONIOX_SLEEP_ON_SILENCE = _derive_sleep_on_silence(
        SONIOX_USES_TEMP_API_KEY, _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE
    )
    GEMINI_SLEEP_ON_SILENCE = _derive_sleep_on_silence(
        GEMINI_USES_TEMP_API_KEY, _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE
    )
    return _RUNTIME_SLEEP_ON_SILENCE_OVERRIDE

# ============ Subtitle-server relay (hosted mode) ============
# When a server URL is configured, the app can run in "relay" (hosted) mode:
# instead of connecting directly to Soniox/Gemini with the user's own upstream
# key, it authenticates to a subtitle-server instance (VRChat profile proof) and
# relays all STT/translation traffic through it. The server URL is read only from
# the environment (.env) and is never editable from the UI.
SUBTITLE_SERVER_URL = _env_str("SUBTITLE_SERVER_URL", "").strip().rstrip("/")
RELAY_AVAILABLE = bool(SUBTITLE_SERVER_URL)
# Test the hosted startup retry/offline flow without changing the server URL.
SIMULATE_HOSTED_OFFLINE = _env_bool("SIMULATE_HOSTED_OFFLINE", False)
# Relay mirrors of the site (hosted build only). The bundled list is written at
# packaging time and used only until the server has sent its own list once.
SUBTITLE_SERVER_MIRRORS = _env_str("SUBTITLE_SERVER_MIRRORS", "").strip()
# After the first route answers, how long to keep waiting for a better one
# (the official site first, then mirrors by priority).
SERVER_ROUTE_GRACE_SECONDS = 2.0
# Per-route probe timeout; a route that has not answered by then is down.
SERVER_ROUTE_PROBE_TIMEOUT_SECONDS = 8.0
# Minimum spacing between automatic re-races after network failures.
SERVER_ROUTE_RERACE_MIN_INTERVAL_SECONDS = 30.0
# Test the relay-mirror fallback: treat the official site as unreachable when
# choosing the route (requests already sent to it are not blocked).
SIMULATE_OFFICIAL_UNREACHABLE = _env_bool("SIMULATE_OFFICIAL_UNREACHABLE", False)
CLIENT_VERSION = "6.1.2"
CLIENT_VERSION_HEADER = "X-Client-Version"

# Optional pre-configured account token (long-lived ss_ key). Read-only fallback;
# the UI login flow / localStorage override take priority at runtime.
SUBTITLE_SERVER_TOKEN = _env_str("SUBTITLE_SERVER_TOKEN", "").strip()

# Runtime relay state (hot-switchable, like provider/key). RELAY_MODE selects
# whether sessions connect through the relay; RELAY_TOKEN is the active account
# token used only when requesting a short-lived relay connect ticket.
RELAY_MODE = False
RELAY_TOKEN = SUBTITLE_SERVER_TOKEN

# When enabled, a half-width , . ? or ! in Gemini's returned text (source or
# translation) is converted to its full-width form (，。？！) whenever it sits
# directly between two CJK (Han) characters, e.g. "你好,世界" -> "你好，世界".
# Requiring CJK on both sides avoids touching decimals, URLs, abbreviations, etc.
GEMINI_FULLWIDTH_PUNCT_FIX = _env_bool("GEMINI_FULLWIDTH_PUNCT_FIX", True)

# When enabled, Arabic/Hebrew text is reshaped and bidi-reordered before being
# sent to the VRChat OSC chatbox. The browser subtitle UI keeps the original
# logical text and uses CSS direction handling instead.
ENABLE_ARABIC_RESHAPER = _env_bool("ENABLE_ARABIC_RESHAPER", True)

# Auto use system language
# True: detect system locale and use it as translation target language
# False: use manually specified TARGET_LANG below
USE_SYSTEM_LANGUAGE = _env_bool("USE_SYSTEM_LANGUAGE", True)

# Manually specified target language (used when USE_SYSTEM_LANGUAGE=False)
TARGET_LANG = _env_str("TARGET_LANG", "ja")
# Optional explicit overrides for the primary and secondary two-way languages.
_TARGET_LANG_1_RAW = _env_str("TARGET_LANG_1", "")
_TARGET_LANG_2_RAW = _env_str("TARGET_LANG_2", "")

# Translation mode: none | one_way | two_way
# - none: disable translation
# - one_way: one-way translation (target language decided by TRANSLATION_TARGET_LANG)
# - two_way: two-way translation (language pair decided by TARGET_LANG_1/TARGET_LANG_2)
_TRANSLATION_MODE_RAW = _env_str("TRANSLATION_MODE", "one_way")
TRANSLATION_MODE = str(_TRANSLATION_MODE_RAW).strip().lower()
if TRANSLATION_MODE not in ("none", "one_way", "two_way"):
    print(f"⚠️  Invalid TRANSLATION_MODE: {_TRANSLATION_MODE_RAW}, fallback to: one_way")
    TRANSLATION_MODE = "one_way"

# OSC text selection mode for translation sending
# - smart: send translation when available; if translation is unavailable and source language equals target language, send source text
# - translation_only: send translation text only
# - source_only: send source text only (regardless of language)
_OSC_SEND_TEXT_MODE_RAW = _env_str("OSC_SEND_TEXT_MODE", "smart")
OSC_SEND_TEXT_MODE = str(_OSC_SEND_TEXT_MODE_RAW).strip().lower()
if OSC_SEND_TEXT_MODE not in ("smart", "translation_only", "source_only"):
    print(f"⚠️  Invalid OSC_SEND_TEXT_MODE: {_OSC_SEND_TEXT_MODE_RAW}, fallback to: smart")
    OSC_SEND_TEXT_MODE = "smart"

# Whether Gemini should echo (parrot) audio that is already in the target
# language. Disabled: Gemini stays silent for speech already in the target
# language and only emits the input transcription. OSC "smart" mode still
# sends the source transcript for that speech via the source-as-translation
# fallback (see RealtimeSessionBase._can_use_source_as_translation).
GEMINI_ECHO_TARGET_LANGUAGE = False

# Auto-open built-in WebView (enabled by default)
# True: create embedded webview window on startup
# False: only print URL in console; open browser manually, and closing webpage won't exit app
AUTO_OPEN_WEBVIEW = _env_bool("AUTO_OPEN_WEBVIEW", True)

# UI lock: hide manual-control buttons and disable related backend operations
# True: frontend hides restart/pause/auto-restart/audio-source/OSC translation controls;
#       backend rejects /pause, /resume, manual /restart, /audio-source toggle,
#       and /osc-translation toggle; frontend also forces auto-restart-on-disconnect
# False: show and allow manual controls as normal
LOCK_MANUAL_CONTROLS = _env_bool("LOCK_MANUAL_CONTROLS", False)

# Twitch audio streaming transcription (disabled by default)
# True: use streamlink to pull Twitch stream, then ffmpeg extracts audio to 16kHz mono PCM for STT
# False: use local system audio/microphone capture
USE_TWITCH_AUDIO_STREAM = _env_bool("USE_TWITCH_AUDIO_STREAM", False)

# Whether to mute the microphone component in outgoing audio when VRChat MuteSelf=true
# - True (default):
#   - microphone mode: send silent frames (keep cadence, do not pause)
#   - mix mode: zero out mic component only; system component continues
# - False: ignore VRChat MuteSelf state
MUTE_MIC_WHEN_VRCHAT_SELF_MUTED = _env_bool("MUTE_MIC_WHEN_VRCHAT_SELF_MUTED", True)

# Optional microphone device ID. Empty means "current system default".
MICROPHONE_DEVICE_ID = _env_str("MICROPHONE_DEVICE_ID", "").strip()

# Optional speaker/output device ID used for system loopback capture.
# Empty means "current system default".
OUTPUT_DEVICE_ID = _env_str("OUTPUT_DEVICE_ID", "").strip()

# Mix audio weights (effective only when audio source is mix)
# Convention:
# - "self" = microphone
# - "others" = system/speaker loopback
#
# You only need to set one variable; the other is auto-calculated as 1 - value.
_MIX_OWN_VOLUME_RAW = _env_float("MIX_OWN_VOLUME", 0.5)
MIX_OWN_VOLUME = min(1.0, max(0.0, _MIX_OWN_VOLUME_RAW))
MIX_OTHER_VOLUME = 1.0 - MIX_OWN_VOLUME

# Speaker diarization switch (Soniox only; enabled by default for Soniox).
# True: enable diarization (frontend shows speaker labels, OSC output gets S0/S1 prefixes)
# False: disable diarization (frontend hides speaker labels)
# Gemini Live Translation does not support diarization, so it is forced off there.
if TRANSLATION_PROVIDER == "gemini":
    if _env_bool("ENABLE_SPEAKER_DIARIZATION", False):
        print("⚠️  ENABLE_SPEAKER_DIARIZATION is not supported by Gemini Live Translation; ignoring")
    ENABLE_SPEAKER_DIARIZATION = False
else:
    ENABLE_SPEAKER_DIARIZATION = _env_bool("ENABLE_SPEAKER_DIARIZATION", True)

# Hide speaker labels (disabled by default)
# True: frontend hides speaker index labels (even if diarization is enabled)
# False: show speaker labels normally
HIDE_SPEAKER_LABELS = _env_bool("HIDE_SPEAKER_LABELS", False)

# Enable chroma (green) theme (disabled by default)
# When enabled: chroma theme appears in the theme cycle; switching to it also
#               removes window always-on-top, switching away restores it.
# When disabled: chroma theme is hidden from the theme cycle entirely.
ENABLE_CHROMA_THEME = _env_bool("ENABLE_CHROMA_THEME", False)

# Default sentence segmentation mode: 'translation' | 'endpoint' | 'punctuation'
# - translation: based on Soniox <end> marker
# - endpoint: based on Soniox endpoint_detected flag
# - punctuation: based on sentence-ending punctuation (default)
DEFAULT_SEGMENT_MODE = _env_str("DEFAULT_SEGMENT_MODE", "punctuation")

# Repair short speaker interruptions in noisy VRChat rooms. Soniox real-time
# diarization can temporarily split A's sentence as A1 -> short B -> A2; when
# timestamps prove B was brief and A resumes quickly, the UI retracts A1 and the
# LLM receives A1+A2 as one source sentence.
SONIOX_INTERRUPT_REPAIR_ENABLED = _env_bool("SONIOX_INTERRUPT_REPAIR_ENABLED", True)

# Soniox usage protection limits (seconds). 0 means unlimited; 15s is the
# leftmost testing stop. Both hosted and own-key modes share these limits.
SONIOX_USAGE_LIMIT_TEST_SECONDS = 15
SONIOX_MAX_SESSION_MIN_MINUTES = 5
SONIOX_MAX_SAME_LANG_MIN_MINUTES = 5
SONIOX_USAGE_LIMIT_MIN_MINUTES = 5
SONIOX_USAGE_LIMIT_MAX_MINUTES = 600
SONIOX_USAGE_LIMIT_STEP_MINUTES = 5
SONIOX_MAX_SESSION_DEFAULT_MINUTES = 180
SONIOX_MAX_SAME_LANG_DEFAULT_MINUTES = 30
SONIOX_MAX_SESSION_DEFAULT_SECONDS = SONIOX_MAX_SESSION_DEFAULT_MINUTES * 60
SONIOX_MAX_SAME_LANG_DEFAULT_SECONDS = SONIOX_MAX_SAME_LANG_DEFAULT_MINUTES * 60
SONIOX_SAME_LANG_RESET_SECONDS = 60.0


def validate_soniox_usage_limit_seconds(
    value,
    *,
    min_minutes: int = SONIOX_USAGE_LIMIT_MIN_MINUTES,
) -> int:
    """Validate and normalize a Soniox usage-protection limit in seconds.

    Allowed values:
    - 0 (unlimited)
    - 15 (testing stop)
    - integer minutes in [min_minutes, 600] (in seconds; supports 1-min Ctrl fine adjustment)
    """
    if isinstance(value, bool):
        raise ValueError("Usage limit must be a number of seconds")
    if isinstance(value, str):
        stripped = value.strip().lower()
        if stripped in ("0", "unlimited", "off", "none"):
            return 0
        try:
            number = float(stripped)
        except ValueError as exc:
            raise ValueError("Usage limit must be a number of seconds") from exc
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        raise ValueError("Usage limit must be a number of seconds")
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError("Usage limit must be a finite number")
    if number < 0:
        raise ValueError("Usage limit cannot be negative")
    if number == 0:
        return 0
    if round(number) == SONIOX_USAGE_LIMIT_TEST_SECONDS:
        return SONIOX_USAGE_LIMIT_TEST_SECONDS
    minutes = int(round(number / 60.0))
    clamped_minutes = max(int(min_minutes), min(SONIOX_USAGE_LIMIT_MAX_MINUTES, minutes))
    return clamped_minutes * 60


def normalize_soniox_usage_limit_seconds(
    value,
    default: int,
    *,
    min_minutes: int = SONIOX_MAX_SESSION_MIN_MINUTES,
) -> int:
    """Parse a usage-protection limit (seconds) from env/storage, falling back to default."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return int(default)
    try:
        return validate_soniox_usage_limit_seconds(value, min_minutes=min_minutes)
    except ValueError:
        return int(default)


def _env_usage_limit_seconds(
    seconds_env: str,
    legacy_minutes_env: str,
    default_seconds: int,
    *,
    min_minutes: int,
) -> int:
    raw_seconds = os.environ.get(seconds_env)
    if raw_seconds is not None and str(raw_seconds).strip():
        return normalize_soniox_usage_limit_seconds(
            raw_seconds, default_seconds, min_minutes=min_minutes
        )
    raw_minutes = os.environ.get(legacy_minutes_env)
    if raw_minutes is not None and str(raw_minutes).strip():
        try:
            mins = float(str(raw_minutes).strip())
            if mins <= 0:
                return 0 if mins == 0 else int(default_seconds)
            return normalize_soniox_usage_limit_seconds(
                mins * 60.0, default_seconds, min_minutes=min_minutes
            )
        except ValueError:
            return int(default_seconds)
    return int(default_seconds)


SONIOX_MAX_SESSION_SECONDS = _env_usage_limit_seconds(
    "SONIOX_MAX_SESSION_SECONDS",
    "SONIOX_MAX_SESSION_MINUTES",
    SONIOX_MAX_SESSION_DEFAULT_SECONDS,
    min_minutes=SONIOX_MAX_SESSION_MIN_MINUTES,
)
SONIOX_MAX_SAME_LANG_SECONDS = _env_usage_limit_seconds(
    "SONIOX_MAX_SAME_LANG_SECONDS",
    "SONIOX_MAX_SAME_LANG_MINUTES",
    SONIOX_MAX_SAME_LANG_DEFAULT_SECONDS,
    min_minutes=SONIOX_MAX_SAME_LANG_MIN_MINUTES,
)


def get_soniox_usage_protection_config() -> dict[str, int]:
    """Return current Soniox usage-protection limits in seconds (0 = unlimited)."""
    return {
        "max_session_seconds": int(SONIOX_MAX_SESSION_SECONDS),
        "max_same_lang_seconds": int(SONIOX_MAX_SAME_LANG_SECONDS),
    }


def set_soniox_usage_protection_config(
    *,
    max_session_seconds=None,
    max_same_lang_seconds=None,
) -> dict[str, int]:
    """Validate and hot-apply Soniox usage-protection limits (in seconds)."""
    global SONIOX_MAX_SESSION_SECONDS, SONIOX_MAX_SAME_LANG_SECONDS
    next_session = (
        SONIOX_MAX_SESSION_SECONDS
        if max_session_seconds is None
        else validate_soniox_usage_limit_seconds(
            max_session_seconds, min_minutes=SONIOX_MAX_SESSION_MIN_MINUTES
        )
    )
    next_same_lang = (
        SONIOX_MAX_SAME_LANG_SECONDS
        if max_same_lang_seconds is None
        else validate_soniox_usage_limit_seconds(
            max_same_lang_seconds, min_minutes=SONIOX_MAX_SAME_LANG_MIN_MINUTES
        )
    )
    SONIOX_MAX_SESSION_SECONDS = next_session
    SONIOX_MAX_SAME_LANG_SECONDS = next_same_lang
    return get_soniox_usage_protection_config()
# Keep the timing gates bounded: this repair retracts a sentence that may
# already be visible, so duration, adjacency, overlap, and whitelist evidence
# are evaluated together. Deployments can still override either time window.
SONIOX_INTERRUPT_MAX_DURATION_MS = max(0, _env_int("SONIOX_INTERRUPT_MAX_DURATION_MS", 800))
SONIOX_INTERRUPT_RESUME_GAP_MS = max(0, _env_int("SONIOX_INTERRUPT_RESUME_GAP_MS", 800))
SONIOX_INTERRUPT_FILLER_WHITELIST_ENABLED = _env_bool("SONIOX_INTERRUPT_FILLER_WHITELIST_ENABLED", True)
SONIOX_INTERRUPT_FILLER_WHITELIST = _env_str(
    "SONIOX_INTERRUPT_FILLER_WHITELIST",
    (
        "啊,阿,呀,哎,唉,诶,欸,嗯,恩,唔,呃,额,呜,哦,噢,喔,嗷,哼,嗯嗯,呃呃,"
        "哦哦,啊啊,哎呀,哎哟,"
        "uh,uhh,uh-huh,um,umm,erm,er,ah,oh,o,ooh,oooh,eh,huh,hm,hmm,mm,mmm,"
        "yeah,yep,ya,yes,mhm,mhmm,"
        "うん,ううん,うーん,うわ,え,ええ,あ,ああ,お,おお,ほう,へえ,ふむ,ん,あの,えっと,まあ,えへ,えへへ,"
        "はい,はいはい,そう,そうそう,そうそうそう,そっか,なるほど,"
        "어,어어,음,응,응응,아,아아,오,에,으음,흠,네,네네,맞아,맞아맞아"
    ),
)

# Twitch channel name (without https://www.twitch.tv/ prefix)
TWITCH_CHANNEL = _env_str("TWITCH_CHANNEL", "")

# Preferred stream quality (usually: audio_only / best)
TWITCH_STREAM_QUALITY = _env_str("TWITCH_STREAM_QUALITY", "audio_only")

# ffmpeg executable path (default expects ffmpeg in PATH)
FFMPEG_PATH = _env_str("FFMPEG_PATH", "ffmpeg")

# Server configuration
# When SERVER_PORT=0, an available port is selected automatically
# When AUTO_OPEN_WEBVIEW=True, force bind to 127.0.0.1;
# when disabled, default bind to 0.0.0.0 for LAN access
SERVER_HOST = _env_str("SERVER_HOST", "0.0.0.0")
SERVER_PORT = _env_int("SERVER_PORT", 8080)

# LLM (OpenAI-compatible) config: used for minimal edits on completed translated segments.
# Notes:
# - LLM_BASE_URL example: https://openrouter.ai/api/v1
# - LLM_API_KEY is used for authentication
# - LLM_MODEL example: openai/gpt-oss-120b:google-vertex
LLM_BASE_URL = _env_str("LLM_BASE_URL", "")
LLM_API_KEY = _env_str("LLM_API_KEY", "")
LLM_MODEL = _env_str("LLM_MODEL", "openai/gpt-oss-120b:google-vertex")

# Default LLM translation mode: off | refine | translate
# Effective only when browser has no stored history, or when LOCK_MANUAL_CONTROLS is enabled
_LLM_DEFAULT_MODE_RAW = _env_str("LLM_REFINE_DEFAULT_MODE", "")
_LLM_DEFAULT_MODE = str(_LLM_DEFAULT_MODE_RAW).strip().lower()
if _LLM_DEFAULT_MODE not in ("off", "refine", "translate"):
    _LLM_DEFAULT_MODE = "refine"
LLM_REFINE_DEFAULT_MODE = _LLM_DEFAULT_MODE

# Optional suffix appended to the end of the LLM prompt.
# Default: empty string (no suffix). Example: "/no_think"
LLM_PROMPT_SUFFIX = _env_str("LLM_PROMPT_SUFFIX", "")

# LLM temperature (0.0-2.0). Lower is more deterministic.
LLM_TEMPERATURE = min(2.0, max(0.0, _env_float("LLM_TEMPERATURE", 0.2)))

# How the frontend visualizes refine edits (diff between the original and the
# refined translation). One of:
# - "off":                 show the refined translation as-is, no diff (default)
# - "additions":           word/char diff with added text highlighted in green
# - "additions_deletions": same as "additions" but deleted text is also shown in
#                          red with strikethrough
# - "two_lines":           no inline diff; the full original translation is shown
#                          on one line (red background) and the refined translation
#                          on the next line (green background)
_LLM_REFINE_DIFF_MODE_RAW = _env_str("LLM_REFINE_DIFF_MODE", "off")
_LLM_REFINE_DIFF_MODE = str(_LLM_REFINE_DIFF_MODE_RAW).strip().lower()
if _LLM_REFINE_DIFF_MODE not in ("off", "additions", "additions_deletions", "two_lines"):
    _LLM_REFINE_DIFF_MODE = "off"
LLM_REFINE_DIFF_MODE = _LLM_REFINE_DIFF_MODE

# Context item range used for LLM refine / translate (completed recent source lines).
# Strategy:
# - each request starts from min count and increases by +1 up to max count
# - after reaching max, next request resets to min and then grows again
# This keeps prefixes relatively stable while periodically controlling context length.
_LLM_REFINE_CONTEXT_MIN_COUNT_RAW = _env_int("LLM_REFINE_CONTEXT_MIN_COUNT", 0)
_LLM_REFINE_CONTEXT_MAX_COUNT_RAW = _env_int("LLM_REFINE_CONTEXT_MAX_COUNT", 0)

LLM_REFINE_CONTEXT_MIN_COUNT = max(0, _LLM_REFINE_CONTEXT_MIN_COUNT_RAW)
LLM_REFINE_CONTEXT_MAX_COUNT = max(LLM_REFINE_CONTEXT_MIN_COUNT, _LLM_REFINE_CONTEXT_MAX_COUNT_RAW)

# Maximum output tokens for LLM refine.
# Note: max_tokens limits vary across providers/models.
LLM_REFINE_MAX_TOKENS = min(8192, max(1, _env_int("LLM_REFINE_MAX_TOKENS", 1024)))

# Optional extra HTTP headers to include in every LLM request.
# Set as a JSON object string, e.g.: {"X-Custom-Header": "value", "X-API-Version": "2"}
# These are merged into (and may override) the default Authorization/Content-Type headers.
LLM_REQUEST_HEADERS = _env_json("LLM_REQUEST_HEADERS")

# Optional extra JSON body fields to merge into every LLM request payload.
# Set as a JSON object string, e.g.: {"provider": {"order": ["google-vertex"]}}
# These are merged into the top-level request body (may override standard fields).
LLM_REQUEST_JSON = _env_json("LLM_REQUEST_JSON")


def _parse_llm_api_keys(raw: str) -> list[str]:
        """Parse LLM_API_KEY which may contain multiple keys separated by commas.

        Example:
            "keyA, keyB,keyC" -> ["keyA", "keyB", "keyC"]
        """
        if raw is None:
                return []
        parts = [p.strip() for p in str(raw).split(",")]
        # Filter empties and common placeholder values.
        keys = [p for p in parts if p and p != "LLM_API_KEY"]
        return keys


_LLM_API_KEYS: list[str] = _parse_llm_api_keys(LLM_API_KEY)
_LLM_API_KEY_LOCK = threading.Lock()
_LLM_API_KEY_INDEX = 0

_ENV_LLM_BASE_URL = LLM_BASE_URL
_ENV_LLM_API_KEY = LLM_API_KEY
_ENV_LLM_MODEL = LLM_MODEL
_ENV_LLM_PROMPT_SUFFIX = LLM_PROMPT_SUFFIX
_ENV_LLM_TEMPERATURE = LLM_TEMPERATURE
_ENV_LLM_REQUEST_HEADERS = dict(LLM_REQUEST_HEADERS)
_ENV_LLM_REQUEST_JSON = dict(LLM_REQUEST_JSON)

_LLM_RUNTIME_OVERRIDES: dict = {
    "api_key": "",
    "base_url": "",
    "model": "",
    "prompt_suffix": "",
    "temperature": None,
    "extra_headers": None,
    "extra_json": None,
}


def _coerce_optional_json_dict(value, field_name: str) -> dict | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return dict(value) if value else None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field_name} must be a valid JSON object") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    return dict(parsed) if parsed else None


def set_llm_runtime_config(
    *,
    api_key=None,
    base_url=None,
    model=None,
    prompt_suffix=None,
    temperature=None,
    extra_headers=None,
    extra_json=None,
) -> dict:
    """Apply runtime UI overrides for OpenAI-compatible LLM settings.

    Empty/None values fall back to environment variables (.env).
    """
    global LLM_API_KEY, _LLM_API_KEYS, _LLM_API_KEY_INDEX
    global LLM_BASE_URL, LLM_MODEL, LLM_PROMPT_SUFFIX, LLM_TEMPERATURE
    global LLM_REQUEST_HEADERS, LLM_REQUEST_JSON

    if api_key is not None:
        _LLM_RUNTIME_OVERRIDES["api_key"] = str(api_key).strip()
    if base_url is not None:
        _LLM_RUNTIME_OVERRIDES["base_url"] = str(base_url).strip()
    if model is not None:
        _LLM_RUNTIME_OVERRIDES["model"] = str(model).strip()
    if prompt_suffix is not None:
        _LLM_RUNTIME_OVERRIDES["prompt_suffix"] = str(prompt_suffix).strip()
    if temperature is not None:
        raw_temp = str(temperature).strip()
        if not raw_temp:
            _LLM_RUNTIME_OVERRIDES["temperature"] = None
        else:
            val = float(raw_temp)
            if val != val or not (0.0 <= val <= 2.0):
                raise ValueError("LLM temperature must be between 0.0 and 2.0")
            _LLM_RUNTIME_OVERRIDES["temperature"] = round(val, 3)
    if extra_headers is not None:
        _LLM_RUNTIME_OVERRIDES["extra_headers"] = _coerce_optional_json_dict(
            extra_headers, "LLM_REQUEST_HEADERS"
        )
    if extra_json is not None:
        _LLM_RUNTIME_OVERRIDES["extra_json"] = _coerce_optional_json_dict(
            extra_json, "LLM_REQUEST_JSON"
        )

    effective_key = _LLM_RUNTIME_OVERRIDES["api_key"] or os.environ.get("LLM_API_KEY", _ENV_LLM_API_KEY)
    LLM_API_KEY = str(effective_key or "")
    with _LLM_API_KEY_LOCK:
        _LLM_API_KEYS = _parse_llm_api_keys(LLM_API_KEY)
        _LLM_API_KEY_INDEX = 0

    LLM_BASE_URL = _LLM_RUNTIME_OVERRIDES["base_url"] or os.environ.get("LLM_BASE_URL", _ENV_LLM_BASE_URL).strip()
    LLM_MODEL = _LLM_RUNTIME_OVERRIDES["model"] or os.environ.get("LLM_MODEL", _ENV_LLM_MODEL).strip()
    LLM_PROMPT_SUFFIX = (
        _LLM_RUNTIME_OVERRIDES["prompt_suffix"]
        if _LLM_RUNTIME_OVERRIDES["prompt_suffix"]
        else os.environ.get("LLM_PROMPT_SUFFIX", _ENV_LLM_PROMPT_SUFFIX)
    )
    if _LLM_RUNTIME_OVERRIDES["temperature"] is not None:
        LLM_TEMPERATURE = float(_LLM_RUNTIME_OVERRIDES["temperature"])
    else:
        LLM_TEMPERATURE = min(2.0, max(0.0, _env_float("LLM_TEMPERATURE", _ENV_LLM_TEMPERATURE)))
    LLM_REQUEST_HEADERS = (
        dict(_LLM_RUNTIME_OVERRIDES["extra_headers"])
        if _LLM_RUNTIME_OVERRIDES["extra_headers"] is not None
        else _env_json("LLM_REQUEST_HEADERS", dict(_ENV_LLM_REQUEST_HEADERS))
    )
    LLM_REQUEST_JSON = (
        dict(_LLM_RUNTIME_OVERRIDES["extra_json"])
        if _LLM_RUNTIME_OVERRIDES["extra_json"] is not None
        else _env_json("LLM_REQUEST_JSON", dict(_ENV_LLM_REQUEST_JSON))
    )
    return get_llm_runtime_overrides()


def get_llm_runtime_overrides() -> dict:
    return {
        "api_key": _LLM_RUNTIME_OVERRIDES["api_key"],
        "base_url": _LLM_RUNTIME_OVERRIDES["base_url"],
        "model": _LLM_RUNTIME_OVERRIDES["model"],
        "prompt_suffix": _LLM_RUNTIME_OVERRIDES["prompt_suffix"],
        "temperature": _LLM_RUNTIME_OVERRIDES["temperature"],
        "extra_headers": (
            dict(_LLM_RUNTIME_OVERRIDES["extra_headers"])
            if _LLM_RUNTIME_OVERRIDES["extra_headers"] is not None
            else None
        ),
        "extra_json": (
            dict(_LLM_RUNTIME_OVERRIDES["extra_json"])
            if _LLM_RUNTIME_OVERRIDES["extra_json"] is not None
            else None
        ),
    }


def get_llm_env_status() -> dict:
    """Return non-secret environment fallback info for LLM settings."""
    env_keys = _parse_llm_api_keys(os.environ.get("LLM_API_KEY", ""))
    env_base_url = os.environ.get("LLM_BASE_URL", "").strip()
    env_model = os.environ.get("LLM_MODEL", "").strip()
    env_prompt_suffix = os.environ.get("LLM_PROMPT_SUFFIX", "").strip()
    env_temp = _env_optional_float("LLM_TEMPERATURE")
    env_headers = _env_json("LLM_REQUEST_HEADERS")
    env_json = _env_json("LLM_REQUEST_JSON")
    return {
        "api_key_present": bool(env_keys),
        "base_url": env_base_url,
        "model": env_model,
        "prompt_suffix": env_prompt_suffix,
        "temperature": env_temp,
        "extra_headers": env_headers or None,
        "extra_json": env_json or None,
    }


def get_llm_api_key() -> str:
    """Return one configured LLM API key.

    Supports multiple keys via comma-separated LLM_API_KEY and returns them in round-robin.
    """
    global _LLM_API_KEY_INDEX

    keys = _LLM_API_KEYS
    if not keys:
        return ""
    if len(keys) == 1:
        return keys[0]

    with _LLM_API_KEY_LOCK:
        key = keys[_LLM_API_KEY_INDEX % len(keys)]
        _LLM_API_KEY_INDEX += 1
        return key


def get_llm_api_keys() -> list[str]:
    """Return all configured LLM API keys (after parsing/stripping)."""
    return list(_LLM_API_KEYS)


# ======================== Hosted (relay) LLM tuning ========================
# In relay/hosted mode the LLM upstream config, context window, timeout and
# input cap are delivered by the subtitle-server (GET /billing/llm-config) rather
# than read from the local .env. Populated via set_hosted_llm_config().
HOSTED_LLM_AVAILABLE = False
HOSTED_LLM_CONTEXT_MIN = int(LLM_REFINE_CONTEXT_MIN_COUNT)
HOSTED_LLM_CONTEXT_MAX = int(LLM_REFINE_CONTEXT_MAX_COUNT)
HOSTED_LLM_TIMEOUT_SECONDS = 8.0
HOSTED_LLM_MAX_INPUT_TOKENS = 10000
HOSTED_LLM_MAX_OUTPUT_TOKENS = 200
# STT billing factor the server applies to soniox 准确 (accurate) mode, where
# soniox's built-in translation is disabled. Defaults to 1.0 (no discount) until
# the server delivers the real value, so the client never under-estimates cost.
HOSTED_SONIOX_NO_TRANSLATION_FACTOR = 1.0


def set_hosted_llm_config(cfg) -> None:
    """Store the server-delivered hosted LLM tuning (relay mode)."""
    global HOSTED_LLM_AVAILABLE, HOSTED_LLM_CONTEXT_MIN, HOSTED_LLM_CONTEXT_MAX
    global HOSTED_LLM_TIMEOUT_SECONDS, HOSTED_LLM_MAX_INPUT_TOKENS, HOSTED_LLM_MAX_OUTPUT_TOKENS
    global HOSTED_SONIOX_NO_TRANSLATION_FACTOR
    if not isinstance(cfg, dict):
        return
    HOSTED_LLM_AVAILABLE = bool(cfg.get("available"))
    try:
        cmin = int(cfg.get("context_min", HOSTED_LLM_CONTEXT_MIN))
        cmax = int(cfg.get("context_max", HOSTED_LLM_CONTEXT_MAX))
        HOSTED_LLM_CONTEXT_MIN = max(0, cmin)
        HOSTED_LLM_CONTEXT_MAX = max(HOSTED_LLM_CONTEXT_MIN, cmax)
    except Exception:
        pass
    try:
        HOSTED_LLM_TIMEOUT_SECONDS = max(1.0, float(cfg.get("timeout_seconds", HOSTED_LLM_TIMEOUT_SECONDS)))
    except Exception:
        pass
    try:
        HOSTED_LLM_MAX_INPUT_TOKENS = max(1, int(cfg.get("max_input_tokens", HOSTED_LLM_MAX_INPUT_TOKENS)))
    except Exception:
        pass
    try:
        HOSTED_LLM_MAX_OUTPUT_TOKENS = max(1, int(cfg.get("max_output_tokens", HOSTED_LLM_MAX_OUTPUT_TOKENS)))
    except Exception:
        pass
    try:
        factor = float(cfg.get("soniox_no_translation_factor", HOSTED_SONIOX_NO_TRANSLATION_FACTOR))
        if factor > 0:
            HOSTED_SONIOX_NO_TRANSLATION_FACTOR = min(1.0, factor)
    except Exception:
        pass


def llm_is_hosted() -> bool:
    """Whether LLM calls should go through the relay instead of a local key."""
    return bool(RELAY_MODE)


def llm_context_bounds() -> tuple[int, int]:
    """Effective (min, max) context item counts for LLM refine/translate."""
    if RELAY_MODE:
        return (int(HOSTED_LLM_CONTEXT_MIN), int(HOSTED_LLM_CONTEXT_MAX))
    return (int(LLM_REFINE_CONTEXT_MIN_COUNT), int(LLM_REFINE_CONTEXT_MAX_COUNT))


def llm_timeout_seconds() -> float:
    """Per-request LLM timeout. Hosted mode uses the server value; own-key mode a
    generous timeout (no client-side retry there)."""
    return float(HOSTED_LLM_TIMEOUT_SECONDS) if RELAY_MODE else 60.0


def llm_max_output_tokens() -> int:
    return int(HOSTED_LLM_MAX_OUTPUT_TOKENS) if RELAY_MODE else int(LLM_REFINE_MAX_TOKENS)


def is_llm_refine_available() -> bool:
    """Whether LLM refine/translate can run. In relay mode this reflects the
    server-advertised hosted availability; in own-key mode the local config."""
    if RELAY_MODE:
        return bool(HOSTED_LLM_AVAILABLE)
    keys = get_llm_api_keys()
    base_url = (LLM_BASE_URL or "").strip()
    model = (LLM_MODEL or "").strip()
    if not keys:
        return False
    if not base_url or not model:
        return False
    return True


def get_resource_path(relative_path):
    """Get absolute path to a resource file (works in dev and PyInstaller builds)."""
    if hasattr(sys, '_MEIPASS'):
        # Temporary folder created by PyInstaller
        return os.path.join(sys._MEIPASS, relative_path)
    # Development environment
    return os.path.join(os.path.abspath('.'), relative_path)


def get_system_language(provider: str | None = None) -> str:
    """
    Get the system language code for the active provider.
    Soniox returns an ISO 639-1 code ('zh', 'en', ...); Gemini preserves BCP-47
    variants where meaningful ('zh-hant', ...).
    """
    p = provider or TRANSLATION_PROVIDER
    try:
        # Get system locale (getdefaultlocale replacement; see helper).
        system_locale = _system_default_locale()  # e.g. 'zh_CN', 'en_US', 'zh-CN'

        if system_locale:
            lang_code = canonicalize_target_lang(system_locale, p)
            if is_supported_language_code(lang_code, p):
                print(f"🌐 Detected system language: {system_locale} -> {lang_code}")
                return lang_code
            print(f"⚠️  Detected system language not supported: {system_locale} -> {lang_code}, fallback to: en")
            return "en"
        else:
            print("⚠️  Unable to detect system language, using default: en")
            return "en"
    except Exception as e:
        print(f"⚠️  Failed to get system language: {e}, using default: en")
        return "en"


def _compute_two_way_languages(provider: str | None = None) -> tuple[str, str]:
    """Default to the backend system language, paired with English or Japanese."""
    p = provider or TRANSLATION_PROVIDER
    primary = canonicalize_target_lang(_TARGET_LANG_1_RAW, p)
    if not is_supported_language_code(primary, p):
        primary = get_system_language(p)
    secondary = canonicalize_target_lang(_TARGET_LANG_2_RAW, p)
    if (not is_supported_language_code(secondary, p)
            or normalize_language_code(secondary) == normalize_language_code(primary)):
        secondary = "ja" if normalize_language_code(primary) == "en" else "en"
    return primary, secondary


TARGET_LANG_1, TARGET_LANG_2 = _compute_two_way_languages()


# Decide translation target language based on configuration
if USE_SYSTEM_LANGUAGE:
    TRANSLATION_TARGET_LANG = get_system_language()
else:
    normalized_target = canonicalize_target_lang(TARGET_LANG)
    if is_supported_language_code(normalized_target):
        TRANSLATION_TARGET_LANG = normalized_target
    else:
        print(f"⚠️  Config TARGET_LANG not supported: {TARGET_LANG} -> {normalized_target}, fallback to: en")
        TRANSLATION_TARGET_LANG = "en"

print(f"✅ Translation provider: {TRANSLATION_PROVIDER}")
print(f"✅ Translation target language set to: {TRANSLATION_TARGET_LANG}")


# ======================== Provider capabilities ========================
# Feature matrix used by the backend (/ui-config) and frontend to gate UI.
PROVIDER_CAPABILITIES = {
    "soniox": {
        "segment_mode": True,
        "speaker_diarization": True,
        "two_way_translation": True,
    },
    "gemini": {
        "segment_mode": False,
        "speaker_diarization": False,
        "two_way_translation": False,
    },
    "local": {
        "segment_mode": False,
        "speaker_diarization": False,
        "two_way_translation": True,
    },
}


def get_capabilities(provider: str | None = None) -> dict:
    """Return a copy of the capability flags for the given (or active) provider."""
    p = provider or TRANSLATION_PROVIDER
    return dict(PROVIDER_CAPABILITIES.get(p, PROVIDER_CAPABILITIES["soniox"]))


# ======================== Runtime provider switching ========================
# The active provider can be switched at runtime (hot-switch) from the Web UI.
# Recompute the module-level values that depend on it so /ui-config and freshly
# created sessions reflect the new provider immediately.

def _compute_enable_speaker_diarization(provider: str) -> bool:
    """Diarization is Soniox-only."""
    if provider in ("gemini", "local"):
        return False
    return _env_bool("ENABLE_SPEAKER_DIARIZATION", True)


def _compute_translation_target_lang(provider: str) -> str:
    """Resolve the default one-way target language for the given provider."""
    if USE_SYSTEM_LANGUAGE:
        return get_system_language(provider)
    normalized = canonicalize_target_lang(TARGET_LANG, provider)
    if is_supported_language_code(normalized, provider):
        return normalized
    return "en"


def set_active_provider(provider: str) -> str:
    """Switch the active translation provider and recompute dependent values.

    Returns the normalized provider name. Safe to call repeatedly (hot-switch).
    """
    global TRANSLATION_PROVIDER, SUPPORTED_LANGUAGE_CODES
    global ENABLE_SPEAKER_DIARIZATION, TRANSLATION_TARGET_LANG
    global TARGET_LANG_1, TARGET_LANG_2

    p = str(provider or "").strip().lower()
    if p not in ("soniox", "gemini", "local"):
        p = "soniox"

    TRANSLATION_PROVIDER = p
    os.environ["TRANSLATION_PROVIDER"] = p
    SUPPORTED_LANGUAGE_CODES = get_supported_language_codes(p)
    ENABLE_SPEAKER_DIARIZATION = _compute_enable_speaker_diarization(p)
    TRANSLATION_TARGET_LANG = _compute_translation_target_lang(p)
    TARGET_LANG_1, TARGET_LANG_2 = _compute_two_way_languages(p)
    return p


def set_uses_temp_api_key(provider: str, uses_temp: bool) -> None:
    """Record whether the active key for a provider is a dispenser temp key.

    The silence-sleep cost saver is disabled by default for temporary keys. The
    active key can change at runtime via hot-switch (localStorage override vs.
    dispenser temp key) without re-importing config, so the derived
    *_SLEEP_ON_SILENCE value must be recomputed here. An explicit env/CLI
    override always wins and is left untouched. Safe to call repeatedly.
    """
    global SONIOX_USES_TEMP_API_KEY, GEMINI_USES_TEMP_API_KEY
    global SONIOX_SLEEP_ON_SILENCE, GEMINI_SLEEP_ON_SILENCE

    p = str(provider or "").strip().lower()
    uses_temp = bool(uses_temp)
    if p == "gemini":
        GEMINI_USES_TEMP_API_KEY = uses_temp
        GEMINI_SLEEP_ON_SILENCE = _derive_sleep_on_silence(
            uses_temp, get_sleep_on_silence_enabled("gemini")
        )
    else:
        SONIOX_USES_TEMP_API_KEY = uses_temp
        SONIOX_SLEEP_ON_SILENCE = _derive_sleep_on_silence(
            uses_temp, get_sleep_on_silence_enabled("soniox")
        )


def set_soniox_region(region: str) -> str:
    """Select a Soniox regional endpoint (us | eu | jp) and update the websocket URL.

    Returns the normalized region. Safe to call repeatedly (hot-switch).
    """
    global SONIOX_WEBSOCKET_URL, SONIOX_REGION

    r = str(region or "").strip().lower()
    if r not in SONIOX_REGION_URLS:
        r = "us"
    SONIOX_REGION = r
    SONIOX_WEBSOCKET_URL = SONIOX_REGION_URLS[r]
    return r


def _normalize_provider_model(provider: str, model) -> str:
    value = str(model or "").strip()
    if provider == "gemini" and value.startswith("models/"):
        value = value[len("models/"):]
    return value


def provider_model_options(provider: str) -> list[dict]:
    """Models the UI offers for ``provider``: the built-in list, newest first,
    plus a model pinned in .env that the list does not know."""
    options = []
    for index, (model_id, label) in enumerate(PROVIDER_MODEL_OPTIONS.get(provider, ())):
        entry = {"id": model_id, "label": label, "latest": index == 0}
        sunset_date = MODEL_SUNSET_DATES.get(model_id)
        if sunset_date:
            entry["sunset_date"] = sunset_date
        options.append(entry)
    env_model = {"soniox": _ENV_SONIOX_MODEL, "gemini": _ENV_GEMINI_MODEL}.get(provider)
    if env_model and all(option["id"] != env_model for option in options):
        options.append({"id": env_model, "label": env_model, "latest": False})
    return options


def default_provider_model(provider: str) -> str | None:
    """Default recognition model for ``provider`` when the user made no explicit choice."""
    return DEFAULT_PROVIDER_MODELS.get(provider)


def get_provider_model(provider: str) -> str | None:
    if provider == "soniox":
        return SONIOX_MODEL
    if provider == "gemini":
        return GEMINI_MODEL
    return None


def set_provider_model(provider: str, model) -> str | None:
    """Select the recognition model of ``provider`` (hot-switch).

    Unknown names are ignored and the current model is kept. Returns the
    active model.
    """
    global SONIOX_MODEL, GEMINI_MODEL

    value = _normalize_provider_model(provider, model)
    if value and any(option["id"] == value for option in provider_model_options(provider)):
        if provider == "soniox":
            SONIOX_MODEL = value
        elif provider == "gemini":
            GEMINI_MODEL = value
    return get_provider_model(provider)


def relay_model_name(provider: str) -> str | None:
    """Model name the subtitle-server relay expects for ``provider``."""
    if provider == "gemini":
        return f"models/{GEMINI_MODEL}"
    if provider == "soniox":
        return SONIOX_MODEL
    if provider == "qwen":
        return str(globals().get("SPEAK_QWEN_ASR_MODEL") or "qwen-audio-3.1-asr-flash-streaming")
    if provider == "local":
        return "local"
    return None


def set_relay_mode(enabled) -> bool:
    """Enable/disable subtitle-server relay (hosted) mode. Hot-switchable."""
    global RELAY_MODE
    RELAY_MODE = bool(enabled)
    return RELAY_MODE


def set_relay_token(token) -> str:
    """Set the active relay account token (ss_ key). Hot-switchable."""
    global RELAY_TOKEN
    RELAY_TOKEN = str(token or "").strip()
    return RELAY_TOKEN


def _relay_provider(provider: str | None = None) -> str:
    p = (provider or globals().get("TRANSLATION_PROVIDER") or "soniox")
    p = str(p).strip().lower()
    if p not in ("soniox", "gemini", "qwen", "local"):
        p = "soniox"
    return p


# Server notices this client can show; the server decides when and what.
RELAY_NOTICES_SUPPORTED = ("soniox_quota",)
_relay_notices: list = []
_relay_notices_lock = threading.Lock()


def _queue_relay_notices(notices) -> None:
    if not isinstance(notices, list):
        return
    clean = [
        notice for notice in notices
        if isinstance(notice, dict) and notice.get("id") in RELAY_NOTICES_SUPPORTED
    ]
    if clean:
        with _relay_notices_lock:
            _relay_notices.extend(clean)


def take_relay_notices() -> list:
    """Notices from the latest relay connect responses, each handed out once."""
    with _relay_notices_lock:
        notices = list(_relay_notices)
        _relay_notices.clear()
    return notices


def _relay_connect_url(
    provider: str | None = None,
    model: str | None = None,
    translation: str | None = None,
    run_id: str | None = None,
    audio_codec: str | None = None,
    stream_purpose: str | None = None,
) -> str:
    """REST endpoint used to mint a short-lived provider relay connection."""
    p = _relay_provider(provider)
    url = relay_rest_url(f"/relay/{p}/connect")
    params = {}
    if model:
        params["model"] = str(model)
    if translation:
        params["translation"] = str(translation)
    if run_id:
        params["run_id"] = str(run_id)
    if audio_codec:
        params["audio_codec"] = str(audio_codec)
    normalized_purpose = str(stream_purpose or "").strip().lower()
    if normalized_purpose in ("listen", "speak", "general"):
        params["stream_purpose"] = normalized_purpose
    params["billing_sync"] = "1"
    if p != "soniox":
        # Starting on another engine lets the server suggest trying Soniox.
        params["notices"] = ",".join(RELAY_NOTICES_SUPPORTED)
    if params:
        url += "?" + urlencode(params)
    return url


def relay_connect_info(
    provider: str | None = None,
    model: str | None = None,
    translation: str | None = None,
    run_id: str | None = None,
    audio_codec: str | None = None,
    stream_purpose: str | None = None,
) -> dict:
    """Request the actual relay WebSocket URL from subtitle-server.

    The server registers the full relay session directly with the selected
    backend (Durable Object or VPS) and returns only an opaque one-time ticket in
    the WebSocket URL. The account token is sent only to this REST endpoint, not
    to the relay backend WebSocket.

    `run_id` ties the several streams one recognition run opens (silence sleep,
    stream rollover) back together into a single run on the server.
    """
    if not SUBTITLE_SERVER_URL:
        raise RuntimeError("SUBTITLE_SERVER_URL is required for hosted relay mode")
    if SIMULATE_HOSTED_OFFLINE:
        raise RuntimeError("Hosted server connection unavailable (SIMULATE_HOSTED_OFFLINE)")

    token = str(RELAY_TOKEN or "").strip()
    if not token:
        raise RuntimeError("Relay account token is missing; please sign in again")

    url = _relay_connect_url(
        provider,
        model=model,
        translation=translation,
        run_id=run_id,
        audio_codec=audio_codec,
        stream_purpose=stream_purpose,
    )
    try:
        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
    except requests.RequestException as exc:
        if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
            report_server_network_failure()
        raise RuntimeError(f"Failed to request relay connection: {exc}") from exc

    if response.status_code != 200:
        detail = (response.text or "").strip()
        if len(detail) > 300:
            detail = detail[:300] + "..."
        from realtime_subtitle.hosted.relay_errors import RelayConnectionRequestError
        raise RelayConnectionRequestError(
            response.status_code,
            detail or response.reason,
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Relay connection response is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise RuntimeError("Relay connection response must be a JSON object")

    ws_url = data.get("url")
    if not isinstance(ws_url, str) or not ws_url.strip():
        raise RuntimeError("Relay connection response is missing url")

    relay_headers = data.get("headers") or {}
    if not isinstance(relay_headers, dict):
        raise RuntimeError("Relay connection response headers must be an object")

    clean_headers = {}
    for key, value in relay_headers.items():
        header_name = str(key).strip()
        if not header_name or value is None:
            continue
        clean_headers[header_name] = str(value)

    result = dict(data)
    result["url"] = ws_url.strip()
    result["headers"] = clean_headers
    _queue_relay_notices(data.get("notices"))
    return result


_server_router = None
_server_router_lock = threading.Lock()


def server_router():
    """The startup route chooser (official site vs relay mirrors); None when not hosted."""
    global _server_router
    if not SUBTITLE_SERVER_URL or SIMULATE_HOSTED_OFFLINE:
        return None
    with _server_router_lock:
        if _server_router is None:
            from realtime_subtitle.hosted.server_route import ServerRouter
            _server_router = ServerRouter(
                SUBTITLE_SERVER_URL,
                bundled_mirrors=SUBTITLE_SERVER_MIRRORS,
                cache_path=os.path.join(get_app_data_dir(), "server_mirrors.json"),
                grace_seconds=SERVER_ROUTE_GRACE_SECONDS,
                probe_timeout_seconds=SERVER_ROUTE_PROBE_TIMEOUT_SECONDS,
                rerace_min_interval_seconds=SERVER_ROUTE_RERACE_MIN_INTERVAL_SECONDS,
                simulate_official_down=SIMULATE_OFFICIAL_UNREACHABLE,
            )
        return _server_router


def start_server_route() -> None:
    router = server_router()
    if router is not None:
        router.start()


def wait_server_route(timeout: float | None = None) -> None:
    router = server_router()
    if router is not None:
        router.wait_ready(
            SERVER_ROUTE_PROBE_TIMEOUT_SECONDS + SERVER_ROUTE_GRACE_SECONDS + 1.0
            if timeout is None else timeout
        )


def report_server_network_failure() -> None:
    router = server_router()
    if router is not None:
        router.report_network_failure()


def current_server_url() -> str:
    """Route chosen so far, without waiting for the startup race (UI hints)."""
    router = server_router()
    return SUBTITLE_SERVER_URL if router is None else router.active_base


def active_server_url() -> str:
    """Base URL of the route chosen this run (official site or a relay mirror)."""
    router = server_router()
    if router is None:
        return SUBTITLE_SERVER_URL
    wait_server_route()
    return router.active_base


def relay_rest_url(path: str = "") -> str:
    """REST URL on subtitle-server via the route chosen this run."""
    path = str(path or "")
    if path and not path.startswith("/"):
        path = "/" + path
    return f"{active_server_url()}{path}"

# ============ IPC Configuration (realtime-subtitle <-> Yakutan) ============

# Whether to enable IPC functionality
IPC_ENABLED = _env_bool("IPC_ENABLED", True)

# IPC server host
IPC_HOST = _env_str("IPC_HOST", "127.0.0.1")

# IPC port range
IPC_PORT_RANGE = range(17353, 17364)

# IPC discovery file path
from realtime_subtitle.shared.vrchat_bridge import get_discovery_path
IPC_DISCOVERY_FILE = _env_str(
    "IPC_DISCOVERY_FILE",
    get_discovery_path()
)


def get_app_data_dir() -> str:
    """Per-user persistent directory for settings shared across local instances.

    Unlike the IPC discovery file (which lives in TEMP), this must survive
    reboots, so it goes under the platform's per-user application-data dir.
    """
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
            os.path.expanduser("~"), ".config"
        )
    return os.path.join(base, "RealtimeSubtitle")


# Shared browser-settings store. All local instances read/write this single
# file so that settings + login (normally kept in per-origin localStorage)
# survive the dynamic-port origin change when a second instance launches on a
# new port. See local_store.py and static/local-store-sync.js.
LOCAL_SETTINGS_FILE = _env_str(
    "LOCAL_SETTINGS_FILE",
    os.path.join(get_app_data_dir(), "local_settings.json"),
)

# Nonessential recurring notifications. Required updates and errors bypass this.
LOCAL_MODEL_STAR_REMINDER = _env_str("LOCAL_MODEL_STAR_REMINDER", "auto").strip().lower()
if LOCAL_MODEL_STAR_REMINDER not in ("auto", "always", "never"):
    LOCAL_MODEL_STAR_REMINDER = "auto"
try:
    TIMED_NOTIFICATION_COOLDOWN_SECONDS = max(0, int(_env_str("TIMED_NOTIFICATION_COOLDOWN_SECONDS", "14400")))
except ValueError:
    TIMED_NOTIFICATION_COOLDOWN_SECONDS = 14400
