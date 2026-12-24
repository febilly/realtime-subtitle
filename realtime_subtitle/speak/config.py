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

VALID_ASR_PROVIDERS = ("qwen", "gemini", "local", "remote")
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
        return "" if allow_empty else "en"
    low = raw.lower().replace("_", "-")
    if low == "auto":
        return "auto" if allow_auto else "en"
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


_DASHSCOPE_RUNTIME_OVERRIDES: Dict[str, str] = {
    "api_key": "",
    "ws_url": "",
    "model": "",
}


def set_dashscope_runtime_config(
    *,
    api_key: Optional[str] = None,
    ws_url: Optional[str] = None,
    model: Optional[str] = None,
) -> Dict[str, str]:
    """Apply runtime UI overrides for DashScope / Qwen ASR credentials.

    Empty strings fall back to environment variables (.env).
    """
    if api_key is not None:
        _DASHSCOPE_RUNTIME_OVERRIDES["api_key"] = str(api_key).strip()
    if ws_url is not None:
        _DASHSCOPE_RUNTIME_OVERRIDES["ws_url"] = str(ws_url).strip()
    if model is not None:
        _DASHSCOPE_RUNTIME_OVERRIDES["model"] = str(model).strip()
    return dict(_DASHSCOPE_RUNTIME_OVERRIDES)


def get_dashscope_runtime_overrides() -> Dict[str, str]:
    return dict(_DASHSCOPE_RUNTIME_OVERRIDES)


def get_dashscope_env_status() -> Dict[str, Any]:
    env_key = (
        os.environ.get("DASHSCOPE_API_KEY", "").strip()
        or os.environ.get("QWEN_API_KEY", "").strip()
    )
    env_ws_url = (
        os.environ.get("SPEAK_DASHSCOPE_WS_URL", "").strip()
        or os.environ.get("DASHSCOPE_RECOGNITION_URL", "").strip()
    )
    env_model = (
        os.environ.get("SPEAK_QWEN_ASR_MODEL", "").strip()
        or os.environ.get("QWEN_AUDIO3_ASR_MODEL", "").strip()
    )
    return {
        "api_key_present": bool(env_key),
        "ws_url": env_ws_url,
        "model": env_model,
    }


def resolve_dashscope_api_key() -> str:
    return (
        _DASHSCOPE_RUNTIME_OVERRIDES["api_key"]
        or os.environ.get("DASHSCOPE_API_KEY", "").strip()
        or os.environ.get("QWEN_API_KEY", "").strip()
    )


def resolve_dashscope_ws_url(use_international: bool = False) -> str:
    custom = (
        _DASHSCOPE_RUNTIME_OVERRIDES["ws_url"]
        or os.environ.get("SPEAK_DASHSCOPE_WS_URL", "").strip()
        or os.environ.get("DASHSCOPE_RECOGNITION_URL", "").strip()
    )
    if custom:
        return custom
    region = os.environ.get("DASHSCOPE_REGION", "").strip().lower()
    env_intl = (
        region in ("intl", "international", "sg", "singapore")
        or os.environ.get("DASHSCOPE_USE_INTERNATIONAL", "").strip().lower() in ("1", "true", "yes", "on")
    )
    return DASHSCOPE_RECOGNITION_URL_INTL if (use_international or env_intl) else DASHSCOPE_RECOGNITION_URL_CN


def resolve_dashscope_model() -> str:
    return (
        _DASHSCOPE_RUNTIME_OVERRIDES["model"]
        or os.environ.get("SPEAK_QWEN_ASR_MODEL", "").strip()
        or os.environ.get("QWEN_AUDIO3_ASR_MODEL", "").strip()
        or QWEN_AUDIO3_MODEL
    )


def _parse_json_dict_env(name: str) -> Optional[Dict[str, Any]]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        import json

        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def resolve_speak_cloud_llm_config() -> Dict[str, Any]:
    """Resolve cloud translation config from UI overrides or LLM_* env vars."""
    import realtime_subtitle.core.config as core_config

    overrides = core_config.get_llm_runtime_overrides()
    raw_keys = overrides["api_key"] or os.environ.get("LLM_API_KEY", "")
    keys = [
        p.strip()
        for p in raw_keys.split(",")
        if p.strip() and p.strip() != "LLM_API_KEY"
    ]
    api_key = keys[0] if keys else ""
    base_url = overrides["base_url"] or os.environ.get("LLM_BASE_URL", "").strip()
    model = overrides["model"] or os.environ.get("LLM_MODEL", "").strip()
    extra_headers = (
        overrides["extra_headers"]
        if overrides["extra_headers"] is not None
        else _parse_json_dict_env("LLM_REQUEST_HEADERS")
    )
    extra_json = (
        overrides["extra_json"]
        if overrides["extra_json"] is not None
        else _parse_json_dict_env("LLM_REQUEST_JSON")
    )
    ready = bool(api_key and base_url and model)
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "extra_headers": extra_headers,
        "extra_json": extra_json,
        "ready": ready,
        "source": "ui" if overrides["api_key"] else ("LLM_API_KEY" if api_key else ""),
    }


def get_speak_env_status() -> Dict[str, Any]:
    """Return non-secret readiness info for BYOK environment variables and local models."""
    from urllib.parse import urlsplit
    import realtime_subtitle.core.config as core_config

    try:
        remote = urlsplit(str(core_config.LOCAL_INFERENCE_SERVER_URL))
        remote_host = remote.hostname or ""
        if remote.port:
            remote_host += f":{remote.port}"
    except ValueError:
        remote_host = ""
    dashscope_key = resolve_dashscope_api_key()
    llm_cfg = resolve_speak_cloud_llm_config()
    local_asr_ready = False
    local_mt_ready = False
    try:
        from realtime_subtitle.local_inference.model_manager import get_all_local_models_status

        status = get_all_local_models_status()
        selected_asr = status.get("asr_selected") or (status.get("asr") or {}).get("qwen3-asr") or {}
        local_asr_ready = bool(selected_asr.get("ready"))
        selected_mt = status.get("translation_selected") or (status.get("translation") or {}).get("hymt2") or {}
        local_mt_ready = bool(selected_mt.get("ready"))
    except Exception:
        pass
    return {
        "dashscope_env_present": bool(dashscope_key),
        "llm_env_present": bool(llm_cfg["ready"]),
        "llm_api_key_present": bool(llm_cfg["api_key"]),
        "llm_base_url_present": bool(llm_cfg["base_url"]),
        "llm_model": llm_cfg["model"],
        "remote_asr_host": remote_host,
        "local_asr_ready": local_asr_ready,
        "local_mt_ready": local_mt_ready,
    }


@dataclass
class SpeakConfig:
    enabled: bool = False
    asr_provider: str = "qwen"              # "qwen" | "gemini" | "local" | "remote"
    mode: str = "translate"                 # "translate" | "asr_only"
    microphone_device_id: str = ""
    source_language: str = "auto"
    target_language: str = "en"
    secondary_target_language: str = ""
    fallback_language: str = ""             # "" = do not translate when speaking target language
    smart_target_primary: bool = False
    smart_target_secondary: bool = False
    show_original_in_chatbox: bool = True
    show_self_in_main: bool = True
    show_self_in_overlay: bool = True
    show_self_in_obs: bool = False
    send_partial_to_chatbox: bool = True
    follow_vrchat_mute: bool = False
    vad_enabled: bool = True
    vad_threshold: float = 0.50
    vad_silence_duration: float = 0.8
    tail_protection_ms: int = 200
    formality: str = "medium"
    hotwords_enabled: bool = True
    hotwords: str = ""
    remove_trailing_period: bool = False
    use_international_endpoint: bool = False
    local_translation_mode: str = "hybrid"  # "fast" | "hybrid" | "accurate" | "off"
    gemini_translation_mode: str = "fast"   # "fast" | "hybrid" | "accurate"
    gemini_model: str = ""                  # "" = default GEMINI_MODEL
    sleep_idle_seconds: int = 120           # 0 = off, 5..600 = auto-sleep idle seconds

    def effective_translation_backend(self) -> str:
        if self.mode == "asr_only":
            return "none"
        return "cloud" if self.asr_provider == "qwen" else self.asr_provider

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["effective_translation_backend"] = self.effective_translation_backend()
        return data

    def apply_patch(self, patch: Dict[str, Any]) -> bool:
        """Apply partial updates. Returns True if restart-requiring fields changed."""
        if not isinstance(patch, dict):
            return False

        old_route = (self.mode, self.target_language, self.secondary_target_language,
                     self.fallback_language, self.smart_target_primary, self.smart_target_secondary)
        restart_keys = {
            "asr_provider",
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
            self.secondary_target_language = val

        if "fallback_language" in patch:
            self.fallback_language = normalize_speak_lang(patch["fallback_language"], allow_empty=True)

        for bool_field in (
            "smart_target_primary",
            "smart_target_secondary",
            "show_original_in_chatbox",
            "show_self_in_main",
            "show_self_in_overlay",
            "show_self_in_obs",
            "follow_vrchat_mute",
            "vad_enabled",
            "hotwords_enabled",
            "remove_trailing_period",
            "use_international_endpoint",
        ):
            if bool_field in patch and isinstance(patch[bool_field], bool):
                old = getattr(self, bool_field)
                setattr(self, bool_field, patch[bool_field])
                if bool_field in restart_keys and old != patch[bool_field]:
                    needs_restart = True
        # Always stream partial results to VRChat chatbox (in translate mode,
        # untranslated source is still withheld until translation arrives).
        self.send_partial_to_chatbox = True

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

        if "local_translation_mode" in patch:
            val = str(patch["local_translation_mode"] or "").strip().lower()
            if val in ("fast", "hybrid", "accurate", "off") and val != self.local_translation_mode:
                self.local_translation_mode = val

        if "gemini_translation_mode" in patch:
            val = str(patch["gemini_translation_mode"] or "").strip().lower()
            if val in ("fast", "hybrid", "accurate") and val != self.gemini_translation_mode:
                self.gemini_translation_mode = val

        if "gemini_model" in patch:
            val = str(patch["gemini_model"] or "").strip()
            if val != self.gemini_model:
                self.gemini_model = val
                if self.asr_provider == "gemini":
                    needs_restart = True

        if "sleep_idle_seconds" in patch:
            raw_sleep = patch["sleep_idle_seconds"]
            if not isinstance(raw_sleep, bool):
                try:
                    num = int(round(float(raw_sleep)))
                    self.sleep_idle_seconds = 0 if num <= 0 else max(5, min(600, num))
                except (TypeError, ValueError):
                    pass

        if self.secondary_target_language == self.target_language and not self.smart_target_primary:
            self.secondary_target_language = ""
        route = (self.mode, self.target_language, self.secondary_target_language,
                 self.fallback_language, self.smart_target_primary, self.smart_target_secondary)
        return needs_restart or (self.asr_provider == "gemini" and route != old_route)
