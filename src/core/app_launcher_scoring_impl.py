"""Public app launcher with calibrated Chinese phonetic scoring."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from core.app_launcher_complete_impl import *  # noqa: F401,F403
from core.app_launcher_complete_impl import AppCatalog
from core.app_launcher_complete_impl import AppLauncher as _AppLauncher
from core.app_launcher_impl import normalize_app_name

try:
    from pypinyin import lazy_pinyin
except ImportError:  # pragma: no cover
    lazy_pinyin = None


_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9]+")


def _romanized(value: str) -> str:
    """Keep Latin fragments while converting Chinese to pinyin.

    ASR often returns mixed strings such as ``帮个 cat`` for ``BongoCat``.
    ``errors='ignore'`` used by the old implementation discarded that useful
    Latin tail, so compare a lossless romanized form instead.
    """
    normalized = normalize_app_name(value)
    if (not normalized or lazy_pinyin is None or
            not re.search(r"[\u3400-\u9fff]", normalized)):
        return normalized
    try:
        parts = lazy_pinyin(
            normalized, errors=lambda fragment: list(str(fragment)))
    except (TypeError, ValueError):
        return normalized
    return "".join(parts).casefold()


def _acronyms(value: str) -> tuple[str, ...]:
    source = _CAMEL_BOUNDARY_RE.sub(" ", str(value or ""))
    words = _LATIN_WORD_RE.findall(source)
    if len(words) < 2:
        return ()
    initials = "".join(word[0] for word in words if word).casefold()
    compact = "".join(words).casefold()
    return tuple(dict.fromkeys(
        item for item in (initials, compact) if len(item) >= 2))


def _pair_score(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left in right or right in left:
        ratio = min(len(left), len(right)) / max(len(left), len(right))
        return 0.73 + 0.22 * ratio
    return SequenceMatcher(None, left, right).ratio() * 0.94


class AppLauncher(_AppLauncher):
    @staticmethod
    def _score(query: str, candidate: str) -> float:
        left, right = normalize_app_name(query), normalize_app_name(candidate)
        if not left or not right:
            return 0.0
        best = _pair_score(left, right)

        left_roman, right_roman = _romanized(query), _romanized(candidate)
        if left_roman and right_roman:
            roman_score = _pair_score(left_roman, right_roman)
            # Literal equality remains the strongest signal.  Exact pinyin is
            # deliberately just below it, but still safe for a unique match.
            best = max(best, min(0.98, roman_score * 0.98))

        left_acronyms = _acronyms(query)
        right_acronyms = _acronyms(candidate)
        if left in right_acronyms:
            best = max(best, 0.96 if len(left) >= 3 else 0.90)
        if right in left_acronyms:
            best = max(best, 0.96 if len(right) >= 3 else 0.90)
        for left_short in left_acronyms:
            for right_short in right_acronyms:
                best = max(best, _pair_score(left_short, right_short) * 0.90)
        return min(1.0, best)
