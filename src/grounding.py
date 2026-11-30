"""
Number grounding helpers shared by the hook engine and caption writer.

Rule: any number that appears in generated copy must also appear in the
grounded material (the source text and the scriptwriter's grounded fields).
"""

import re
from typing import Iterable, List, Set

# 71.2 | 1,000 | 2x | 128k | 3.5 ; excludes things glued to letters like "GPT-5"? -> we keep
# model-version numbers too, they must be grounded like any other figure.
_NUM_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\s?(%|x|k|m|b|ms|s)\b)?", re.I)


def _norm(num: str) -> str:
    n = num.replace(",", "")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n


def numbers_in(text: str) -> Set[str]:
    return {_norm(m.group(1)) for m in _NUM_RE.finditer(text or "")}


def ungrounded_numbers(candidate: str, grounded: Iterable[str]) -> List[str]:
    """Numbers in `candidate` that do not appear anywhere in `grounded` texts."""
    allowed: Set[str] = set()
    for g in grounded:
        allowed |= numbers_in(g)
    # Small counting words like "1" in "1 thing" are still checked; nothing is exempt.
    return sorted(n for n in numbers_in(candidate) if n not in allowed)
