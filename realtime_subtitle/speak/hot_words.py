"""Bundled VRChat hotword lists for Qwen streaming ASR.

Ported from Yakutan's ``hot_words_manager.py``. Public word lists live in
``resources/hot_words/<language>.txt`` (one term per line, ``#`` comments
ignored); optional private lists live in ``<app-data>/hot_words_private``.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Iterable, List, Optional

from realtime_subtitle.paths import bundle_path

logger = logging.getLogger(__name__)

ENABLED_LANGUAGES = ("zh-cn", "en", "ja")
DEFAULT_HOT_WORD_WEIGHT = 4
_HOT_WORDS_DIR = "hot_words"
_HOT_WORDS_PRIVATE_DIR = "hot_words_private"


def default_public_hot_words_dir() -> str:
    return bundle_path("resources", _HOT_WORDS_DIR)


def default_private_hot_words_dir() -> str:
    from realtime_subtitle.core.config import get_app_data_dir

    return os.path.join(get_app_data_dir(), _HOT_WORDS_PRIVATE_DIR)


def _load_word_file(file_path: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    try:
        with open(file_path, "r", encoding="utf-8-sig") as handle:
            for raw_line in handle:
                word = raw_line.strip()
                if not word or word.startswith("#"):
                    continue
                entries.append({"text": word, "weight": DEFAULT_HOT_WORD_WEIGHT})
    except FileNotFoundError:
        return entries
    except Exception as error:
        logger.warning("Failed to load hotword file %s: %s", file_path, error)
    return entries


def load_hotword_entries(
    public_dir: Optional[str] = None,
    private_dir: Optional[str] = None,
    *,
    languages: Iterable[str] = ENABLED_LANGUAGES,
) -> List[Dict[str, Any]]:
    """Load bundled + private hotword entries across enabled language files."""
    public_root = public_dir or default_public_hot_words_dir()
    private_root = private_dir or default_private_hot_words_dir()
    entries: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for lang_file in languages:
        for root in (public_root, private_root):
            for entry in _load_word_file(os.path.join(root, f"{lang_file}.txt")):
                text = entry["text"]
                if text in seen:
                    continue
                seen.add(text)
                entries.append(entry)
    return entries
