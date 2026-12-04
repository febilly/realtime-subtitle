"""Shared protocol and translation prompt helpers for the remote inference service.

Used by both the Linux server (server.py) and Windows server (server_windows.py)
so prompt rendering, chat wrapping, stop tokens, output cleaning, and final-pass
anti-jitter stay identical to Realtime Subtitle's local inference engine.
"""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

PROTOCOL_VERSION = 2
STREAM_SERVICE = "subtitle_stream"
REQUIRED_AUDIO_ENCODING = "opus"
DEFAULT_TRANSLATION_MODEL = "hymt3-7b"

HYMT3_7B_EOS_TOKEN_ID = 127960
HYMT3_1_8B_EOS_TOKEN_ID = 120020
HYMT2_EOS_TOKEN_ID = 120020

HYMT2_CHAT_PREFIX = "<｜hy_begin▁of▁sentence｜><｜hy_User｜>"
HYMT2_CHAT_SUFFIX = "<｜hy_Assistant｜>"

DEFAULT_MODEL_LABELS: dict[str, str] = {
    "hymt3-7b": "Hy-MT3-7B-StreamRevise-Q4_K_M",
    "hymt3-1.8b": "Hy-MT3-1.8B-StreamRevise-Q4_K_M",
    "index-translate": "Index-Translate-2B-StreamRevise",
    "hymt2": "Hy-MT2-1.8B-StreamRevise-v4-Q4_K_M",
}

MODEL_STOP_SEQUENCES: dict[str, list[str]] = {
    "hymt3-7b": ["<|eos|>", "<|extra_4|>", "<|extra_0|>", "<|extra_5|>", "<|startoftext|>"],
    "hymt3-1.8b": [
        "<｜hy_place▁holder▁no▁2｜>",
        "<｜hy_end▁of▁sentence｜>",
        "<｜hy_User｜>",
        "<｜hy_Assistant｜>",
    ],
    "index-translate": ["<|im_end|>", "<|endoftext|>", "<|im_start|>"],
    "hymt2": [
        "<｜hy_place▁holder▁no▁2｜>",
        "<｜hy_end▁of▁sentence｜>",
        "<｜hy_User｜>",
        "<｜hy_Assistant｜>",
    ],
}


def normalize_model_kind(value: str | None) -> str:
    from realtime_subtitle.local_inference.model_manager import normalize_translation_model

    normalized = normalize_translation_model(value)
    return normalized or DEFAULT_TRANSLATION_MODEL


def language_name(code: str) -> str:
    from realtime_subtitle.shared.hymt_languages import hymt_language_name

    return hymt_language_name(code) or str(code or "").strip().lower()


def extract_history_pairs(items: Any, limit: int) -> list[list[str]]:
    from realtime_subtitle.streaming_translation.api.hymt2 import TRAINED_HISTORY_PAIRS

    cap = max(0, min(int(limit), TRAINED_HISTORY_PAIRS))
    if not cap or not isinstance(items, (list, tuple)):
        return []
    pairs: list[list[str]] = []
    for item in items:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            src, tgt = item[:2]
        elif isinstance(item, dict):
            src = item.get("source")
            tgt = item.get("target") or item.get("translation")
        else:
            continue
        src_clean = str(src or "").strip()
        tgt_clean = str(tgt or "").strip()
        if src_clean and tgt_clean:
            pairs.append([src_clean, tgt_clean])
    return pairs[-cap:]


def extract_source_history(items: Any, limit: int) -> list[str]:
    from realtime_subtitle.streaming_translation.api.hymt2 import TRAINED_HISTORY_PAIRS

    cap = max(0, min(int(limit), TRAINED_HISTORY_PAIRS))
    if not cap or not isinstance(items, (list, tuple)):
        return []
    lines: list[str] = []
    for item in items:
        if isinstance(item, str):
            src = item
        elif isinstance(item, (list, tuple)) and item:
            src = item[0]
        elif isinstance(item, dict):
            src = item.get("source")
        else:
            continue
        src_clean = str(src or "").strip()
        if src_clean:
            lines.append(src_clean)
    return lines[-cap:]


def history_signature(items: Any, limit: int, *, model_kind: str) -> tuple:
    if model_kind in ("hymt3-7b", "hymt3-1.8b", "index-translate"):
        return tuple(extract_source_history(items, limit))
    return tuple((src, tgt) for src, tgt in extract_history_pairs(items, limit))


def build_translation_prompt(
    payload: dict[str, Any],
    source: str,
    *,
    model_kind: str = DEFAULT_TRANSLATION_MODEL,
    history_limit: int = 10,
) -> str:
    """Build the exact chat-wrapped prompt for ``model_kind``."""
    from realtime_subtitle.streaming_translation.api.hymt2 import (
        lang_name_zh,
        render_hymt3_streaming_user,
        render_index_streamrevise_user,
        render_trained_prompt,
        source_was_cut,
        wrap_hymt3_chat,
        wrap_index_chat,
    )

    kind = normalize_model_kind(model_kind)
    source_lang = str(payload.get("source_lang") or "en").lower()
    target_lang = str(payload.get("target_lang") or "zh").lower()
    previous_source = str(payload.get("previous_source") or "")
    previous_translation = str(payload.get("previous_translation") or "")
    if source_was_cut(previous_source, source):
        previous_source = ""
        previous_translation = ""

    if kind in ("hymt3-7b", "hymt3-1.8b"):
        is_partial = not bool(payload.get("is_final"))
        target_name_zh = lang_name_zh(target_lang, fallback=language_name(target_lang))
        user_content = render_hymt3_streaming_user(
            target_name=target_name_zh,
            current_source=source,
            is_partial=is_partial,
            history=extract_source_history(payload.get("history"), history_limit),
            previous_translation=previous_translation,
        )
        return wrap_hymt3_chat(user_content, model_kind=kind)

    if kind == "index-translate":
        is_partial = not bool(payload.get("is_final"))
        target_name_zh = lang_name_zh(target_lang, fallback=language_name(target_lang))
        user_content = render_index_streamrevise_user(
            target_name=target_name_zh,
            current_source=source,
            is_partial=is_partial,
            history=extract_source_history(payload.get("history"), history_limit),
            previous_translation=previous_translation,
        )
        return wrap_index_chat(user_content)

    user_content = render_trained_prompt(
        source_name=language_name(source_lang),
        target_name=language_name(target_lang),
        history=extract_history_pairs(payload.get("history"), history_limit),
        previous_source=previous_source,
        previous_translation=previous_translation,
        current_source=source,
    )
    return HYMT2_CHAT_PREFIX + user_content + HYMT2_CHAT_SUFFIX


def clean_translation_output(raw: str, *, model_kind: str = DEFAULT_TRANSLATION_MODEL) -> str:
    from realtime_subtitle.streaming_translation.api.hymt2 import (
        clean_hymt3_output,
        clean_index_output,
        clean_output,
    )

    kind = normalize_model_kind(model_kind)
    if kind in ("hymt3-7b", "hymt3-1.8b"):
        text = clean_hymt3_output(raw)
    elif kind == "index-translate":
        text = clean_index_output(raw)
    else:
        text = clean_output(raw)
    return "" if text in {"<WAIT>", "<EMPTY>", "WAIT"} else text


def finalize_translation(
    payload: dict[str, Any],
    source: str,
    translation: str,
    *,
    model_kind: str = DEFAULT_TRANSLATION_MODEL,
    context_unchanged: bool = True,
) -> tuple[str, str]:
    """Apply source-cut fallback protection and StreamRevise final anti-jitter."""
    from realtime_subtitle.streaming_translation.api.hymt2 import (
        source_was_cut,
        stabilize_index_final,
    )

    kind = normalize_model_kind(model_kind)
    previous_source = str(payload.get("previous_source") or "")
    previous_translation = str(payload.get("previous_translation") or "")
    if source_was_cut(previous_source, source):
        previous_source = ""
        previous_translation = ""

    is_final = bool(payload.get("is_final"))
    if (
        is_final
        and kind in ("hymt3-7b", "hymt3-1.8b", "index-translate")
        and previous_source
        and previous_translation
        and translation
    ):
        translation = stabilize_index_final(
            previous_source=previous_source,
            previous_translation=previous_translation,
            current_source=source,
            candidate_translation=translation,
            context_unchanged=context_unchanged,
        )

    committed = translation or previous_translation
    stop_reason = "final" if is_final else ("revision" if translation else "wait")
    return committed, stop_reason


def stop_sequences_for(model_kind: str) -> list[str]:
    return list(MODEL_STOP_SEQUENCES.get(normalize_model_kind(model_kind), ()))


def prompt_mode_for(model_kind: str) -> str:
    kind = normalize_model_kind(model_kind)
    return "streamrevise" if kind in ("hymt3-7b", "hymt3-1.8b", "index-translate") else "standard"


def find_translation_gguf(models_root: Path, model_kind: str = DEFAULT_TRANSLATION_MODEL) -> Path | None:
    from realtime_subtitle.local_inference.model_manager import TRANSLATION_MODEL_SPECS

    kind = normalize_model_kind(model_kind)
    spec = TRANSLATION_MODEL_SPECS.get(kind)
    if spec is None:
        return None
    model_dir = Path(models_root).resolve() / spec["dir_name"]
    if not model_dir.is_dir():
        return None
    ggufs = sorted(path for path in model_dir.glob("*.gguf") if ".imatrix." not in path.name)
    for predicate in spec["preferred"]:
        matches = [path for path in ggufs if predicate(path)]
        if matches:
            return matches[0]
    return None


def model_label(models_root: Path, model_kind: str = DEFAULT_TRANSLATION_MODEL) -> str:
    kind = normalize_model_kind(model_kind)
    path = find_translation_gguf(models_root, kind)
    if path is not None:
        return path.stem
    return DEFAULT_MODEL_LABELS.get(kind, kind)


def warmup_prompt(model_kind: str = DEFAULT_TRANSLATION_MODEL) -> str:
    return build_translation_prompt(
        {"source_lang": "zh", "target_lang": "ja", "is_final": True},
        "你好",
        model_kind=model_kind,
        history_limit=0,
    )


def validate_auth_path(request_path: str, expected_token: str) -> bool:
    """Validate an optional per-session bearer token in ``/s/<token>`` or ``?token=<token>``."""
    secret = str(expected_token or "").strip()
    if not secret:
        return True
    parsed = urlsplit(str(request_path or ""))
    path = parsed.path.rstrip("/")
    if path.startswith("/s/"):
        candidate = path[3:]
        if "/" not in candidate and hmac.compare_digest(candidate, secret):
            return True
    query_tokens = parse_qs(parsed.query).get("token") or []
    for candidate in query_tokens:
        if hmac.compare_digest(str(candidate), secret):
            return True
    return False
