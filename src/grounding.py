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


# --------------------------------------------------------------------------- fidelity
# Words that state something more strongly than a careful source usually does. A script may only
# use one when the source itself uses the same stem ("eliminates" is fine if CONTENT says "eliminate").
_ABSOLUTE_TERMS = {
    "eliminat": r"\beliminat\w*",
    "zero": r"\bzero\b",
    "without the": r"\bwithout (?:the|any)\b",
    "no more": r"\bno more\b",
    "never": r"\bnever\b",
    "prove": r"\bprov(?:e|es|ed|en|ing)\b",
    "guarantee": r"\bguarantee\w*",
    "solve": r"\bsolv(?:e|es|ed|ing)\b",
    "perfect": r"\bperfect\w*",
    "completely": r"\bcompletely\b",
    "entirely": r"\bentirely\b",
    "unlimited": r"\bunlimited\b",
    "final fix": r"\bfinal fix\b",
}

# Companies and labs a script might add on its own (parent companies, rivals). Each needs to be
# named by the source, the headline or the verified publisher before a script may name it.
KNOWN_ORGS = [
    "Alibaba", "Google", "DeepMind", "Meta", "Microsoft", "Amazon", "AWS", "OpenAI", "Anthropic",
    "NVIDIA", "Apple", "DeepSeek", "Mistral", "xAI", "Baidu", "Tencent", "ByteDance", "IBM", "Intel",
    "AMD", "Samsung", "Hugging Face", "Moonshot", "Zhipu", "Cohere", "Perplexity", "Stability AI",
]


def overstated_terms(candidate: str, source: str) -> List[str]:
    """Absolute words in `candidate` whose stem never appears in `source`."""
    src = (source or "").lower()
    out = []
    for stem, pattern in _ABSOLUTE_TERMS.items():
        if re.search(pattern, candidate or "", re.I) and not re.search(pattern, src, re.I):
            out.append(stem)
    return out


def unsupported_orgs(candidate: str, allowed_text: str) -> List[str]:
    """Known company names in `candidate` that `allowed_text` (source + headline + publisher) lacks."""
    allowed = (allowed_text or "").lower()
    out = []
    for org in KNOWN_ORGS:
        pat = r"(?<![\w-])" + re.escape(org) + r"(?![\w-])"
        if re.search(pat, candidate or "", re.I) and not re.search(pat, allowed, re.I):
            out.append(org)
    return out


def fidelity_issues(fields: dict, source: str, allowed_names_text: str = "") -> List[str]:
    """Plain-language problems for a rewrite request: stronger-than-source wording and added names."""
    issues = []
    allowed = f"{source}\n{allowed_names_text}"
    for key, value in fields.items():
        text = str(value or "")
        if not text:
            continue
        for term in overstated_terms(text, source):
            issues.append(f"{key}: uses '{term}', which states more than the source does")
        for org in unsupported_orgs(text, allowed):
            issues.append(f"{key}: names {org}, which the source does not mention")
    return issues
