"""Windowed monotonic DP alignment for Gemini Live Translate streams.

Gemini emits source transcription (``inputTranscription``) and translated text
(``outputTranscription``) as two independent streams without sentence-level IDs.
Most sentences arrive in 1-to-1 order, but Gemini occasionally:
- translates two source sentences as one translated sentence (2-to-1),
- translates one source sentence as two translated sentences (1-to-2),
- omits a short source sentence entirely (1-to-0), or
- runs ahead of / lags behind the source by 1-2.5 s.

This module scores candidate monotonic alignments across a small active window
of unfinalized source rows and translation sentence units using:
1. Script-normalized semantic length (Han / kana / Hangul / digits / alphabetic)
   so the expected translation/source weight ratio stays near 1.0 across all
   language pairs without language-switch pollution.
2. Arrival-sequence causality and temporal overlap / lag.
3. Zero-cost cross-lingual surface anchors (numbers, shared Latin tokens in
   CJK pairs, shared Han characters, matching question punctuation).
4. Structural transition priors (1-to-1 preferred over merges, splits, skips).
5. Hysteresis so already-displayed translations stay stable unless a new
   alignment is clearly better.
"""

from __future__ import annotations

import math
import re
from typing import Sequence

REALIGN_HYSTERESIS = 1.2
STICKINESS_BONUS = 0.15
MAX_ALIGNMENT_WINDOW = 12

_INF = 1e18
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_LATIN_RE = re.compile(r"[A-Za-z]{2,}")

# Structural transition penalties: (source_count, unit_count, penalty)
_DP_TRANSITIONS = (
    (1, 1, 0.0),
    (1, 2, 0.95),
    (1, 3, 2.10),
    (2, 1, 1.05),
    (3, 1, 2.25),
)


def semantic_weight(text: str) -> float:
    """Script-normalized content weight so expected T/S ratio stays ~1.0."""
    total = 0.0
    for ch in text:
        if not ch.isalnum():
            continue
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF:
            total += 1.0
        elif 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF or 0xFF66 <= code <= 0xFF9D:
            total += 0.55
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
            total += 0.85
        elif ch.isdigit():
            total += 0.80
        else:
            total += 0.35
    return total


def extract_features(text: str) -> tuple[frozenset[str], frozenset[str], frozenset[str], bool, str]:
    """Return (numbers, latin_words, han_chars, has_cjk, ending_punct)."""
    nums = frozenset(_NUMBER_RE.findall(text))
    lat = frozenset(m.lower() for m in _LATIN_RE.findall(text))
    han = frozenset(
        ch for ch in text
        if 0x4E00 <= ord(ch) <= 0x9FFF or 0x3400 <= ord(ch) <= 0x4DBF
    )
    has_cjk = bool(han) or any(
        0x3040 <= ord(ch) <= 0x30FF or 0xAC00 <= ord(ch) <= 0xD7AF for ch in text
    )
    stripped = text.rstrip()
    punct = ""
    if stripped:
        last = stripped[-1]
        if last in "?？":
            punct = "?"
        elif last in "!！":
            punct = "!"
        elif last in ".。":
            punct = "."
    return nums, lat, han, has_cjk, punct


def _item_text(item: dict) -> str:
    tokens = item.get("tokens")
    if tokens is None:
        tokens = item.get("source")
    if tokens is not None:
        return "".join(str(t.get("text") or "") for t in tokens)
    return str(item.get("text") or "")


def _ensure_cached_features(item: dict):
    text = _item_text(item)
    if item.get("_align_cached_text") != text:
        item["_align_cached_text"] = text
        item["_align_weight"] = semantic_weight(text)
        item["_align_feat"] = extract_features(text)
    return item["_align_weight"], item["_align_feat"]


def _combine_features(items: Sequence[dict]):
    weight = 0.0
    nums: set[str] = set()
    lat: set[str] = set()
    han: set[str] = set()
    has_cjk = False
    punct = ""
    for item in items:
        item_weight, (inums, ilat, ihan, icjk, ipunct) = _ensure_cached_features(item)
        weight += item_weight
        nums |= inums
        lat |= ilat
        han |= ihan
        has_cjk = has_cjk or icjk
        if ipunct:
            punct = ipunct
    return weight, nums, lat, han, has_cjk, punct


def row_accepts_translation(row: dict) -> bool:
    if not bool(row.get("expects_translation", True)):
        return False
    if bool(row.get("untranslated_closed", False)):
        return False
    # Backwards compatibility for callers/tests that only set translation_closed
    # on untranslated rows (rows with already-assigned units must stay valid).
    if bool(row.get("translation_closed", False)) and not row.get("translation"):
        return False
    return True


def skip_source_cost(row: dict) -> float:
    """Cost of leaving a closed source row untranslated (1-to-0).

    Uses logarithmic growth so short utterances are cheap to skip while even a
    medium skipped/absorbed sentence can still yield to overwhelming timing
    and length evidence instead of causing multi-sentence drift.
    """
    if not row_accepts_translation(row):
        return 0.0
    weight, _ = _ensure_cached_features(row)
    return 0.55 + 1.15 * math.log1p(weight)


def _length_deviation_cost(
    ws: float,
    wu: float,
    s_closed: bool,
    u_closed: bool,
    ratio: float = 1.0,
) -> float:
    expected = ratio * ws
    diff = math.log((wu + 2.5) / (expected + 2.5))
    if s_closed and u_closed:
        return 1.8 * (abs(diff) ** 1.5)
    if s_closed and not u_closed:
        # While streaming, being shorter than expected is normal; already
        # exceeding a closed short source is strong evidence of misalignment.
        return 1.8 * (diff ** 1.5) if diff > 0 else 0.0
    if not s_closed and u_closed:
        return 0.9 * (diff ** 1.5) if diff > 0 else 0.0
    return 0.0


def length_cost(s_rows: Sequence[dict], u_units: Sequence[dict], ratio: float = 1.0) -> float:
    """Script-normalized length deviation cost for pairing ``s_rows`` with ``u_units``."""
    ws = sum(_ensure_cached_features(r)[0] for r in s_rows)
    wu = sum(_ensure_cached_features(u)[0] for u in u_units)
    s_closed = bool(s_rows[-1].get("source_closed", False))
    u_closed = bool(u_units[-1].get("closed", False))
    return _length_deviation_cost(ws, wu, s_closed, u_closed, ratio=ratio)


def pair_cost(s_rows: Sequence[dict], u_units: Sequence[dict], ratio: float = 1.0) -> float:
    """Cost of pairing source block ``s_rows`` with translation block ``u_units``."""
    ws, s_nums, s_lat, s_han, s_cjk, s_p = _combine_features(s_rows)
    wu, u_nums, u_lat, u_han, u_cjk, u_p = _combine_features(u_units)
    s_closed = bool(s_rows[-1].get("source_closed", False))
    u_closed = bool(u_units[-1].get("closed", False))

    # 1. Script-normalized length deviation (smoothed for short phrases).
    len_c = _length_deviation_cost(ws, wu, s_closed, u_closed, ratio=ratio)

    # 2. Arrival-sequence causality & streaming lag.
    # Gemini 4 routinely lags 1-5 chunks behind continuous speech; keep a
    # generous free band so normal lag never distorts 1-to-1 sentence pairing.
    s_start = s_rows[0].get("start_seq")
    s_end = s_rows[-1].get("end_seq")
    u_start = u_units[0].get("start_seq")
    u_end = u_units[-1].get("end_seq")
    time_c = 0.0
    if s_start is not None and s_end is not None and u_start is not None and u_end is not None:
        if u_end < s_start:
            gap = s_start - u_end
            time_c += 0.6 if gap == 1 else (2.5 + 0.6 * gap)
        elif u_start < s_start - 1:
            time_c += 0.8 * (s_start - u_start - 1)

        start_lag = u_start - s_start
        if start_lag > 5:
            time_c += 0.25 * (start_lag - 5)
        if s_closed and (u_closed or u_end > s_end + 5):
            end_lag = u_end - s_end
            if end_lag > 5:
                time_c += 0.25 * (end_lag - 5)
            elif end_lag < -1:
                time_c += 0.20 * (-1 - end_lag)

    # 2b. Wall-clock lag expectation (seconds). Gemini typically lags source by
    # ~0.3-3.5 s; a generous free band avoids false positives on normal jitter
    # or paused test clocks, while translations starting/continuing far past a
    # closed source sentence accumulate a clear penalty.
    s_start_at = s_rows[0].get("start_at")
    s_end_at = s_rows[-1].get("end_at")
    u_start_at = u_units[0].get("start_at")
    u_end_at = u_units[-1].get("end_at")
    if (
        s_start_at is not None
        and s_end_at is not None
        and u_start_at is not None
        and u_end_at is not None
    ):
        dt_start = u_start_at - s_start_at
        if dt_start < -0.8:
            time_c += 0.6 * (-dt_start - 0.8)
        if s_closed and u_start_at > s_end_at + 3.5:
            time_c += 0.50 * (u_start_at - (s_end_at + 3.5))
        if s_closed and (u_closed or u_end_at > s_end_at + 3.5):
            dt_end = u_end_at - s_end_at
            if dt_end > 3.5:
                time_c += 0.45 * (dt_end - 3.5)

    # 3. Cross-lingual surface anchors.
    bonus = 0.0
    shared_nums = s_nums & u_nums
    if shared_nums:
        bonus -= 1.8 * min(2, len(shared_nums))
    shared_lat = s_lat & u_lat
    if shared_lat and (s_cjk or u_cjk):
        bonus -= 1.5 * min(2, len(shared_lat))
    if s_han and u_han:
        overlap = len(s_han & u_han)
        if overlap:
            dice = (2.0 * overlap) / (len(s_han) + len(u_han))
            bonus -= 2.4 * dice * min(1.0, overlap / 2.0)
    if s_closed and u_closed and s_p and u_p:
        if s_p == "?" and u_p == "?":
            bonus -= 0.35
        elif (s_p == "?") != (u_p == "?"):
            bonus += 0.25

    return len_c + time_c + bonus


def is_draft_mismatched(
    source_text: str,
    translation_text: str,
    *,
    pair_score: float | None = None,
) -> bool:
    """Whether a finalized Gemini draft looks severely mismatched against its
    source (e.g. a 2-to-1 absorbed translation or a residual alignment slip).

    Used by Hybrid LLM mode to route clearly mismatched pairs directly to
    ``_perform_translate`` instead of biasing ``_perform_refine`` with an
    unrelated draft.
    """
    src = (source_text or "").strip()
    trn = (translation_text or "").strip()
    if not src or not trn:
        return False
    ws = semantic_weight(src)
    wu = semantic_weight(trn)
    if max(ws, wu) >= 8.0:
        len_diff = abs(math.log((wu + 2.5) / (ws + 2.5)))
        if len_diff >= 1.1:
            return True
    if pair_score is not None and pair_score >= 2.2:
        return True
    return False


def _is_valid_source_merge(s_slice: Sequence[dict], u_slice: Sequence[dict]) -> bool:
    """A multi-source merge (ds > 1, displayed on s_slice[0]) is only valid
    when:
    1. All merged source rows are closed.
    2. s_slice[0] genuinely helps explain u_slice rather than u_slice belonging
       solely to s_slice[1:] (in which case s_slice[0] should be skipped).
    3. Adding s_slice[-1] genuinely reduces length mismatch over s_slice[:-1]
       alone (so normal translation lag on s_slice[0] never falsely steals an
       adjacent untranslated sentence s_slice[1]).
    """
    if len(s_slice) <= 1:
        return True
    if not all(r.get("source_closed") for r in s_slice):
        return False
    if not (pair_cost(s_slice, u_slice) + 0.4 < pair_cost(s_slice[1:], u_slice)):
        return False
    return length_cost(s_slice, u_slice) + 0.25 < length_cost(s_slice[:-1], u_slice)


def _is_valid_translation_split(
    rows: Sequence[dict],
    row_index: int,
    u_slice: Sequence[dict],
) -> bool:
    """Whether multiple sentence-ended translation units (du > 1) may attach to
    one source row ``rows[row_index]``.

    Sentence-ending punctuation in the translation is a strong alignment cue:
    once a next source row exists, a second translated sentence only stays on
    ``rows[row_index]`` if that row is still open, the extra unit arrived before
    the next source row even started, or ``rows[row_index]`` is clearly
    under-translated by ``u_slice[:-1]`` alone.
    """
    if len(u_slice) <= 1:
        return True
    row = rows[row_index]
    if not row.get("source_closed"):
        return True
    next_row = next(
        (r for r in rows[row_index + 1:] if row_accepts_translation(r)),
        None,
    )
    if next_row is None:
        return True
    u_end = u_slice[-1].get("end_seq")
    next_start = next_row.get("start_seq")
    if u_end is not None and next_start is not None and u_end < next_start:
        return True
    ws, _ = _ensure_cached_features(row)
    if ws < 10.0:
        return False
    prev_wu = sum(_ensure_cached_features(u)[0] for u in u_slice[:-1])
    if u_slice[-1].get("closed"):
        return prev_wu < 0.75 * ws and (
            length_cost([row], u_slice) + 0.25 < length_cost([row], u_slice[:-1])
        )
    return prev_wu < 0.65 * ws


def solve_alignment_dp(
    rows: Sequence[dict],
    units: Sequence[dict],
    current_owners: Sequence[int | None],
    *,
    stickiness: float = STICKINESS_BONUS,
) -> tuple[float, dict[int, int]]:
    """Find the minimum-cost monotonic alignment of ``rows`` and ``units``.

    Trailing source rows after the last assigned unit stay untranslated at zero
    cost because their translations may not have arrived yet.
    """
    m = len(rows)
    n = len(units)
    if n == 0:
        return 0.0, {}
    if m == 0:
        return _INF, {}

    dp = [[_INF] * (n + 1) for _ in range(m + 1)]
    parent: list[list[tuple[int, int, str] | None]] = [[None] * (n + 1) for _ in range(m + 1)]
    dp[0][0] = 0.0

    for i in range(m + 1):
        for j in range(n + 1):
            base = dp[i][j]
            if base >= _INF:
                continue

            if i < m and (rows[i].get("source_closed") or not row_accepts_translation(rows[i])):
                c = base + skip_source_cost(rows[i])
                if c < dp[i + 1][j]:
                    dp[i + 1][j] = c
                    parent[i + 1][j] = (i, j, "skip")

            if i < m and j < n:
                for ds, du, struct_pen in _DP_TRANSITIONS:
                    if i + ds > m or j + du > n:
                        continue
                    s_slice = rows[i : i + ds]
                    if not all(row_accepts_translation(r) for r in s_slice):
                        continue
                    u_slice = units[j : j + du]
                    if ds > 1 and not _is_valid_source_merge(s_slice, u_slice):
                        continue
                    if du > 1 and not _is_valid_translation_split(rows, i, u_slice):
                        continue
                    sticky = 0.0
                    for uj in range(j, j + du):
                        if current_owners[uj] == i:
                            sticky -= stickiness
                    c = base + struct_pen + pair_cost(s_slice, u_slice) + sticky
                    if c < dp[i + ds][j + du]:
                        dp[i + ds][j + du] = c
                        parent[i + ds][j + du] = (i, j, "pair")

                # If the single remaining row must absorb >3 translation units
                # (e.g. translation running far ahead of a still-open source),
                # keep a valid fallback transition onto that row.
                if i == m - 1 and n - j > 3 and row_accepts_translation(rows[i]):
                    du = n - j
                    struct_pen = 2.10 + 1.15 * (du - 3)
                    u_slice = units[j:n]
                    sticky = sum(-stickiness for uj in range(j, n) if current_owners[uj] == i)
                    c = base + struct_pen + pair_cost(rows[i : i + 1], u_slice) + sticky
                    if c < dp[m][n]:
                        dp[m][n] = c
                        parent[m][n] = (i, j, "pair")

    best_i = None
    best_cost = _INF
    for i in range(m + 1):
        if dp[i][n] < best_cost:
            best_cost = dp[i][n]
            best_i = i

    if best_i is None or best_cost >= _INF:
        return _INF, {}

    assignments: dict[int, int] = {}
    ci, cj = best_i, n
    while ci > 0 or cj > 0:
        step = parent[ci][cj]
        if step is None:
            return _INF, {}
        pi, pj, kind = step
        if kind == "pair":
            for uj in range(pj, cj):
                assignments[uj] = pi
        ci, cj = pi, pj
    return best_cost, assignments


def eval_assignment_cost(
    rows: Sequence[dict],
    units: Sequence[dict],
    owners: Sequence[int | None],
) -> float:
    """Compute DP-comparable (unstickied) cost of an existing owner mapping."""
    m = len(rows)
    n = len(units)
    if n == 0:
        return 0.0

    by_row: dict[int, list[int]] = {}
    last_r = -1
    for uj, r_idx in enumerate(owners):
        if r_idx is None or r_idx < 0 or r_idx >= m or r_idx < last_r:
            return _INF
        if not row_accepts_translation(rows[r_idx]):
            return _INF
        last_r = r_idx
        by_row.setdefault(r_idx, []).append(uj)

    total = 0.0
    max_r = max(by_row.keys())
    r = 0
    while r <= max_r:
        if r not in by_row:
            total += skip_source_cost(rows[r])
            r += 1
            continue
        ujs = by_row[r]
        du = len(ujs)
        struct_u = 0.0 if du == 1 else (0.95 if du == 2 else 2.10 + 1.15 * (du - 3))
        u_slice = [units[u] for u in ujs]
        best_step = struct_u + pair_cost(rows[r : r + 1], u_slice)
        best_ds = 1
        if du == 1:
            for ds in (2, 3):
                if r + ds > m:
                    break
                if any((r + k) in by_row for k in range(1, ds)):
                    break
                if not all(row_accepts_translation(rows[r + k]) for k in range(ds)):
                    break
                if not _is_valid_source_merge(rows[r : r + ds], u_slice):
                    break
                struct_s = 1.05 if ds == 2 else 2.25
                step_c = struct_s + pair_cost(rows[r : r + ds], u_slice)
                skip_rest = sum(skip_source_cost(rows[r + k]) for k in range(1, ds))
                if step_c < best_step + skip_rest:
                    best_step = step_c
                    best_ds = ds
        total += best_step
        r += best_ds
    return total


def choose_initial_owner(
    rows: Sequence[dict],
    units: Sequence[dict],
    current_owners: Sequence[int | None],
) -> int | None:
    """Pick the best monotonic row for the newly started tail unit ``units[-1]``
    while keeping all earlier units' owners fixed."""
    if not rows or not units:
        return None
    prev_idx = 0
    if len(units) >= 2 and current_owners[-2] is not None:
        prev_idx = int(current_owners[-2])

    later_accepting = [
        idx for idx in range(prev_idx + 1, len(rows))
        if row_accepts_translation(rows[idx])
    ]

    best_row = None
    best_cost = _INF
    for cand in range(prev_idx, len(rows)):
        if not row_accepts_translation(rows[cand]):
            continue
        if cand == prev_idx and later_accepting:
            cand_units = [
                units[uj]
                for uj, owner in enumerate(current_owners[:-1])
                if owner == cand
            ] + [units[-1]]
            if len(cand_units) > 1 and not _is_valid_translation_split(rows, cand, cand_units):
                continue
        trial = list(current_owners)
        trial[-1] = cand
        cost = eval_assignment_cost(rows, units, trial)
        if cost < best_cost:
            best_cost = cost
            best_row = cand
    return best_row
