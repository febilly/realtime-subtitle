"""Configuration and environment-variable resolution for the Speak pipeline.

During client BYOK development, Speak reads DashScope and DeepSeek (or existing
LLM_*) credentials directly from environment variables without requiring extra
GUI key fields. Hosted relay mode can later plug into the endpoint resolver and
translator factory without changing SpeakConfig.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

DASHSCOPE_RECOGNITION_URL_CN = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
DASHSCOPE_RECOGNITION_URL_INTL = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference"
QWEN_AUDIO3_MODEL = "qwen-audio-3.1-asr-flash-streaming"

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"

VALID_ASR_PROVIDERS = ("qwen", "local")
VALID_LOCAL_TRANSLATION_MODELS = ("local", "cloud")
VALID_MODES = ("translate", "asr_only")
VALID_FORMALITIES = ("low", "medium", "high")

VAD_SILENCE_MIN_S = 0.2
VAD_SILENCE_MAX_S = 6.0

SPEAK_LANGUAGE_CODES = (
    "ja",
    "en",
    "zh",
    "zh-Hant",
    "ko",
    "fr",
    "de",
    "es",
    "ru",
    "pt",
    "it",
    "th",
    "vi",
    "id",
    "ar",
    "tr",
    "nl",
    "pl",
    "uk",
)

# Languages supported by DashScope qwen-audio-3.1 language_hints
DASHSCOPE_LANGUAGE_HINTS = {
    "zh": "zh",
    "zh-cn": "zh",
    "zh-hans": "zh",
    "zh-hant": "zh",
    "zh-tw": "zh",
    "en": "en",
    "ja": "ja",
    "ko": "ko",
    "yue": "yue",
    "de": "de",
    "fr": "fr",
    "es": "es",
    "ru": "ru",
    "it": "it",
    "pt": "pt",
    "ar": "ar",
    "th": "th",
    "vi": "vi",
    "id": "id",
}


def normalize_speak_lang(code: Optional[str], *, allow_empty: bool = False, allow_auto: bool = False) -> str:
    raw = str(code or "").strip()
    if not raw:
        return "" if allow_empty else "ja"
    low = raw.lower().replace("_", "-")
    if low == "auto":
        return "auto" if allow_auto else "ja"
    if low in ("zh-cn", "zh-hans", "zh-sg"):
        return "zh"
    if low in ("zh-tw", "zh-hk", "zh-mo", "zh-hant"):
        return "zh-Hant"
    if low in ("en-us", "en-gb"):
        return "en"
    if low in ("ja-jp",):
        return "ja"
    if low in ("ko-kr",):
        return "ko"
    for canonical in SPEAK_LANGUAGE_CODES:
        if canonical.lower() == low:
            return canonical
    return raw


def normalize_hotwords_text(raw: Any) -> str:
    if isinstance(raw, list):
        lines = [str(item or "").strip() for item in raw]
        return "\n".join(line for line in lines if line)
    return "\n".join(
        line.strip()
        for line in str(raw or "").splitlines()
        if line.strip()
    )


def parse_hotwords_entries(hotwords_text: str) -> List[Dict[str, Any]]:
    """Parse newline-separated hotwords (supports optional `word:weight`)."""
    entries: List[Dict[str, Any]] = []
    for raw_line in str(hotwords_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        weight = 4
        text = line
        if ":" in line:
            head, tail = line.rsplit(":", 1)
            if head.strip() and tail.strip().isdigit():
                text = head.strip()
                weight = int(tail.strip())
        entries.append({"text": text, "weight": weight})
    return entries


def resolve_dashscope_api_key() -> str:
    return (
        os.environ.get("DASHSCOPE_API_KEY", "").strip()
        or os.environ.get("QWEN_API_KEY", "").strip()
    )


def resolve_dashscope_ws_url(use_international: bool = False) -> str:
    custom = os.environ.get("DASHSCOPE_RECOGNITION_URL", "").strip()
    if custom:
        return custom
    env_intl = os.environ.get("DASHSCOPE_USE_INTERNATIONAL", "").strip().lower() in ("1", "true", "yes", "on")
    return DASHSCOPE_RECOGNITION_URL_INTL if (use_international or env_intl) else DASHSCOPE_RECOGNITION_URL_CN


def resolve_dashscope_model() -> str:
    return os.environ.get("QWEN_AUDIO3_ASR_MODEL", "").strip() or QWEN_AUDIO3_MODEL


def resolve_speak_cloud_llm_config() -> Dict[str, str]:
    """Resolve cloud translation config for Speak (DeepSeek first, then LLM_*)."""
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if deepseek_key:
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "").strip() or DEFAULT_DEEPSEEK_BASE_URL
        model = os.environ.get("DEEPSEEK_MODEL", "").strip() or DEFAULT_DEEPSEEK_MODEL
        return {
            "api_key": deepseek_key,
            "base_url": base_url,
            "model": model,
            "source": "DEEPSEEK_API_KEY",
        }

    llm_key = os.environ.get("LLM_API_KEY", "").strip()
    if llm_key:
        base_url = os.environ.get("LLM_BASE_URL", "").strip() or DEFAULT_DEEPSEEK_BASE_URL
        model = os.environ.get("LLM_MODEL", "").strip() or DEFAULT_DEEPSEEK_MODEL
        return {
            "api_key": llm_key,
            "base_url": base_url,
            "model": model,
            "source": "LLM_API_KEY",
        }

    return {
        "api_key": "",
        "base_url": os.environ.get("DEEPSEEK_BASE_URL", "").strip() or DEFAULT_DEEPSEEK_BASE_URL,
        "model": os.environ.get("DEEPSEEK_MODEL", "").strip() or DEFAULT_DEEPSEEK_MODEL,
        "source": "",
    }


def get_speak_env_status() -> Dict[str, Any]:
    """Return non-secret readiness info for BYOK environment variables and local models."""
    dashscope_key = resolve_dashscope_api_key()
    llm_cfg = resolve_speak_cloud_llm_config()
    local_asr_ready = False
    local_mt_ready = False
    try:
        from realtime_subtitle.local_inference.model_manager import get_all_local_models_status

        status = get_all_local_models_status()
        local_asr_ready = bool(((status.get("asr") or {}).get("qwen3-asr") or {}).get("ready"))
        selected_mt = status.get("translation_selected") or (status.get("translation") or {}).get("hymt2") or {}
        local_mt_ready = bool(selected_mt.get("ready"))
    except Exception:
        pass
    return {
        "dashscope_env_present": bool(dashscope_key),
        "deepseek_env_present": bool(llm_cfg["api_key"]),
        "deepseek_env_source": llm_cfg["source"],
        "deepseek_model": llm_cfg["model"],
        "local_asr_ready": local_asr_ready,
        "local_mt_ready": local_mt_ready,
    }


@dataclass
class SpeakConfig:
    enabled: bool = False
    asr_provider: str = "qwen"              # "qwen" | "local"
    local_translation_model: str = "local"  # "local" | "cloud" (only when asr_provider == "local")
    mode: str = "translate"                 # "translate" | "asr_only"
    microphone_device_id: str = ""
    source_language: str = "auto"
    target_language: str = "ja"
    secondary_target_language: str = ""
    fallback_language: str = "en"
    smart_target_primary: bool = False
    smart_target_secondary: bool = False
    show_original_in_chatbox: bool = False
    send_partial_to_chatbox: bool = True
    follow_vrchat_mute: bool = True
    vad_enabled: bool = True
    vad_threshold: float = 0.50
    vad_silence_duration: float = 0.8
    tail_protection_ms: int = 200
    formality: str = "medium"
    hotwords: str = ""
    use_international_endpoint: bool = False
    quick_languages: List[str] = field(default_factory=lambda: ["ja", "en", "ko", "zh"])

    def effective_translation_backend(self) -> str:
        """Return effective translation backend: 'none' | 'cloud' | 'local'.

        Qwen ASR + Local MT is intentionally not offered: Qwen ASR always pairs
        with cloud DeepSeek streaming translation.
        """
        if self.mode == "asr_only":
            return "none"
        if self.asr_provider == "qwen":
            return "cloud"
        return "cloud" if self.local_translation_model == "cloud" else "local"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["effective_translation_backend"] = self.effective_translation_backend()
        return data

    def apply_patch(self, patch: Dict[str, Any]) -> bool:
        """Apply partial updates. Returns True if restart-requiring fields changed."""
        if not isinstance(patch, dict):
            return False

        restart_keys = {
            "asr_provider",
            "local_translation_model",
            "microphone_device_id",
            "use_international_endpoint",
            "source_language",
            "vad_silence_duration",
        }
        needs_restart = False

        if "enabled" in patch and isinstance(patch["enabled"], bool):
            self.enabled = patch["enabled"]

        if "asr_provider" in patch:
            val = str(patch["asr_provider"] or "").strip().lower()
            if val in VALID_ASR_PROVIDERS and val != self.asr_provider:
                self.asr_provider = val
                needs_restart = True

        if "local_translation_model" in patch:
            val = str(patch["local_translation_model"] or "").strip().lower()
            if val in VALID_LOCAL_TRANSLATION_MODELS and val != self.local_translation_model:
                self.local_translation_model = val
                needs_restart = True

        if "mode" in patch:
            val = str(patch["mode"] or "").strip().lower()
            if val in VALID_MODES:
                self.mode = val

        if "microphone_device_id" in patch:
            val = str(patch["microphone_device_id"] or "").strip()
            if val != self.microphone_device_id:
                self.microphone_device_id = val
                needs_restart = True

        if "source_language" in patch:
            val = normalize_speak_lang(patch["source_language"], allow_auto=True)
            if val != self.source_language:
                self.source_language = val
                needs_restart = True

        if "target_language" in patch:
            self.target_language = normalize_speak_lang(patch["target_language"])

        if "secondary_target_language" in patch:
            val = normalize_speak_lang(patch["secondary_target_language"], allow_empty=True)
            self.secondary_target_language = "" if val == self.target_language else val

        if "fallback_language" in patch:
            self.fallback_language = normalize_speak_lang(patch["fallback_language"], allow_empty=True)

        for bool_field in (
            "smart_target_primary",
            "smart_target_secondary",
            "show_original_in_chatbox",
            "send_partial_to_chatbox",
            "follow_vrchat_mute",
            "vad_enabled",
            "use_international_endpoint",
        ):
            if bool_field in patch and isinstance(patch[bool_field], bool):
                old = getattr(self, bool_field)
                setattr(self, bool_field, patch[bool_field])
                if bool_field in restart_keys and old != patch[bool_field]:
                    needs_restart = True

        if "vad_threshold" in patch:
            try:
                val = max(0.1, min(0.95, float(patch["vad_threshold"])))
                self.vad_threshold = round(val, 2)
            except (TypeError, ValueError):
                pass

        if "vad_silence_duration" in patch:
            try:
                val = round(max(VAD_SILENCE_MIN_S, min(VAD_SILENCE_MAX_S, float(patch["vad_silence_duration"]))), 2)
                if val != self.vad_silence_duration:
                    self.vad_silence_duration = val
                    needs_restart = True
            except (TypeError, ValueError):
                pass

        if "tail_protection_ms" in patch:
            try:
                self.tail_protection_ms = max(0, min(1000, int(patch["tail_protection_ms"])))
            except (TypeError, ValueError):
                pass

        if "formality" in patch:
            val = str(patch["formality"] or "").strip().lower()
            if val in VALID_FORMALITIES:
                self.formality = val

        if "hotwords" in patch:
            self.hotwords = normalize_hotwords_text(patch["hotwords"])

        if "quick_languages" in patch and isinstance(patch["quick_languages"], list):
            cleaned: List[str] = []
            for item in patch["quick_languages"]:
                norm = normalize_speak_lang(item, allow_empty=True)
                if norm and norm not in cleaned:
                    cleaned.append(norm)
            if cleaned:
                self.quick_languages = cleaned[:6]

        return needs_restart
