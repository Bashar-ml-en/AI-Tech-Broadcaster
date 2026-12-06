"""
Alt text for carousel slides, built only from the text drawn on each slide.

Nothing is added that the slide does not show: no numbers, names or claims of
its own. `generate_carousel_deck` stores the result on the directive as
`alt_texts` (one string per slide, in slide order) so it travels in the post
payload and a publisher can send it with each image later.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

ALT_TEXT_MAX_CHARS = 250


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _sentence(text: str) -> str:
    text = _clean(text)
    if not text:
        return ""
    return text if text[-1] in ".!?…" else text + "."


def _label(kicker: str) -> str:
    k = _clean(kicker)
    return k[:1].upper() + k[1:].lower() if k.isupper() else k


def _metric_text(m: Any) -> str:
    value = getattr(m, "value", None) if not isinstance(m, dict) else m.get("value")
    label = getattr(m, "label", None) if not isinstance(m, dict) else m.get("label")
    return _clean(f"{value or ''} {label or ''}")


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    words = text.split(" ")
    while words and len(" ".join(words) + "…") > limit:
        words.pop()
    return " ".join(words).rstrip(" ,;:-") + "…"


def slide_text(slide: Dict[str, Any], handle: str = "", note: str = "") -> str:
    """Everything a slide shows as text (what alt text may draw on)."""
    parts = [slide.get("kicker"), slide.get("text"), slide.get("send"), slide.get("extra_label"),
             slide.get("extra"), slide.get("source")]
    parts += [_metric_text(m) for m in slide.get("metrics") or []]
    if slide.get("kind") == "cta":
        parts += [handle, note]
    return " ".join(_clean(p) for p in parts if _clean(p))


def alt_text_for_slide(slide: Dict[str, Any], *, brand: str = "Era of AI", handle: str = "",
                       note: str = "", max_chars: int = ALT_TEXT_MAX_CHARS) -> str:
    kind = slide.get("kind")
    text = _clean(slide.get("text"))
    kicker = _label(slide.get("kicker") or "")
    if kind == "cover":
        lead = f"{brand} carousel cover"
        out = f"{lead}, {kicker.lower()}: {_sentence(text)}" if kicker else f"{lead}: {_sentence(text)}"
    elif kind == "stat":
        rows = "; ".join(t for t in (_metric_text(m) for m in slide.get("metrics") or []) if t)
        out = f"{kicker or 'By the numbers'}: {_sentence(rows)}"
    elif kind == "cta":
        out = " ".join(p for p in (_sentence(text), _sentence(f"Follow {handle}") if handle else "",
                                    _sentence(note)) if p)
    else:  # hook / point / custom text slides
        out = f"{kicker}: {_sentence(text)}" if kicker else _sentence(text)
        if slide.get("send"):
            out += f" What it means for you: {_sentence(slide['send'])}"
        if slide.get("extra"):
            lab = _label(slide.get("extra_label") or "")
            out += f" {lab}: {_sentence(slide['extra'])}" if lab else f" {_sentence(slide['extra'])}"
        if slide.get("source"):
            out += f" Source: {_sentence(slide['source'])}"
    return _truncate(re.sub(r"\s+", " ", out).strip(), max_chars)


def alt_texts(slides: Iterable[Dict[str, Any]], **kw: Any) -> List[str]:
    """One alt text per slide, in order."""
    return [alt_text_for_slide(s, **kw) for s in slides]
