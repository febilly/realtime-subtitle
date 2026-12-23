"""Keyword-triggered translation terminology memory for LLM prompts.

Ported from Yakutan's ``terminology_manager.py``. Public CSV files live in
``resources/terminology/<target-language>.csv`` (bundled with the app); optional
private overrides live in ``<app-data>/terminology_private/<target-language>.csv``.
Each CSV row has two columns: semicolon-separated keywords and an English
instruction injected into the prompt when a keyword appears in the source text.
"""

from __future__ import annotations

import csv
import logging
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from realtime_subtitle.paths import bundle_path

logger = logging.getLogger(__name__)

_TERMINOLOGY_DIR = "terminology"
_TERMINOLOGY_PRIVATE_DIR = "terminology_private"

_LANGUAGE_ALIASES = {
    "zh": "zh-cn",
    "zh-hans": "zh-cn",
    "zh-hans-cn": "zh-cn",
    "zh-cn": "zh-cn",
    "zh-sg": "zh-cn",
    "zh-hant": "zh-tw",
    "zh-hant-tw": "zh-tw",
    "zh-tw": "zh-tw",
    "zh-hk": "zh-tw",
    "zh-mo": "zh-tw",
}


@dataclass(frozen=True)
class TerminologyEntry:
    keywords: Tuple[str, ...]
    instruction: str


def _candidate_language_codes(target_language: str) -> List[str]:
    raw = str(target_language or "").strip().lower().replace("_", "-")
    if not raw:
        return []
    base = raw.split("-", 1)[0]
    candidates: List[str] = []
    for code in (_LANGUAGE_ALIASES.get(raw), raw, base):
        if code and code not in candidates:
            candidates.append(code)
    return candidates


def default_public_terminology_dir() -> str:
    return bundle_path("resources", _TERMINOLOGY_DIR)


def default_private_terminology_dir() -> str:
    from realtime_subtitle.core.config import get_app_data_dir

    return os.path.join(get_app_data_dir(), _TERMINOLOGY_PRIVATE_DIR)


class TerminologyManager:
    def __init__(
        self,
        public_dir: Optional[str] = None,
        private_dir: Optional[str] = None,
    ) -> None:
        self._public_dir = public_dir
        self._private_dir = private_dir
        self._entries: Dict[str, List[TerminologyEntry]] = {}
        self._loaded: set[str] = set()

    @property
    def public_dir(self) -> str:
        return self._public_dir or default_public_terminology_dir()

    @property
    def private_dir(self) -> str:
        return self._private_dir or default_private_terminology_dir()

    def _load_csv(self, file_path: str) -> List[TerminologyEntry]:
        entries: List[TerminologyEntry] = []
        try:
            with open(file_path, "r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                next(reader, None)
                for row in reader:
                    if not row or len(row) < 2:
                        continue
                    if row[0].strip().startswith("#"):
                        continue
                    keywords_raw = row[0].strip()
                    instruction = row[1].strip()
                    if not keywords_raw or not instruction:
                        continue
                    keywords = tuple(
                        keyword.strip()
                        for keyword in keywords_raw.split(";")
                        if keyword.strip()
                    )
                    if keywords:
                        entries.append(TerminologyEntry(keywords, instruction))
        except FileNotFoundError:
            logger.debug("Terminology file not found: %s", file_path)
        except Exception as error:
            logger.warning("Failed to load terminology file %s: %s", file_path, error)
        return entries

    def load_for_language(self, target_language: str) -> List[TerminologyEntry]:
        cache_key = str(target_language or "").strip().lower()
        if cache_key in self._loaded:
            return self._entries.get(cache_key, [])

        public_dir = self.public_dir
        private_dir = self.private_dir
        all_entries: List[TerminologyEntry] = []
        for code in _candidate_language_codes(target_language):
            all_entries = self._load_csv(os.path.join(public_dir, f"{code}.csv"))
            all_entries.extend(self._load_csv(os.path.join(private_dir, f"{code}.csv")))
            if all_entries:
                break

        self._entries[cache_key] = all_entries
        self._loaded.add(cache_key)
        if all_entries:
            logger.info(
                "Loaded %s terminology entries for target language '%s'",
                len(all_entries),
                cache_key,
            )
        return all_entries

    def find_matches(self, text: str, target_language: str) -> List[Tuple[str, str]]:
        if not text or not text.strip():
            return []
        entries = self.load_for_language(target_language)
        if not entries:
            return []

        matched: List[Tuple[str, str]] = []
        seen: set[str] = set()
        text_lower = text.lower()
        for entry in entries:
            for keyword in entry.keywords:
                if keyword.lower() in text_lower:
                    if entry.instruction not in seen:
                        matched.append((keyword, entry.instruction))
                        seen.add(entry.instruction)
                    break
        return matched

    def get_terminology_hints(self, text: str, target_language: str) -> Optional[str]:
        matched = self.find_matches(text, target_language)
        if not matched:
            return None
        lines = [
            "Terminology hints (only apply these when the original text clearly matches "
            "the term's intended meaning — do not force-fit if the context differs):"
        ]
        for keyword, instruction in matched:
            lines.append(f"  '{keyword}': {instruction}")
        return "\n".join(lines)

    def reload(self) -> None:
        self._entries.clear()
        self._loaded.clear()


_terminology_manager: Optional[TerminologyManager] = None


def get_terminology_manager() -> TerminologyManager:
    global _terminology_manager
    if _terminology_manager is None:
        _terminology_manager = TerminologyManager()
    return _terminology_manager


def set_terminology_manager(manager: Optional[TerminologyManager]) -> None:
    global _terminology_manager
    _terminology_manager = manager
