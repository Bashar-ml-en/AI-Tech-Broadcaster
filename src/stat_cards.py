"""
Stat cards built ONLY from grounded numbers.

`extract_metrics(proof_text)` finds number+unit+label phrases such as
"71.2% on SWE-bench Verified" or "2x faster". Every value and label it returns
is a verbatim substring of `proof_text`, so whatever a renderer draws from it
is already in the grounded brief. Years, dates and bare / version numbers
("GPT-5", "3.5", "2025") have no unit and are ignored.

`draw_stat_card(...)` renders 1 metric as a big-number card and 2-4 metrics as
a clean list. Bars are drawn only when every metric is a percentage, and each
bar is scaled to its own percent value (0-100) - never to the other metrics,
so no comparison is implied that the source did not state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Tuple

RGB = Tuple[int, int, int]

# Number + unit. Units are required: a bare number is never treated as a metric.
_NUM = r"(?<![\w.\-/])(?:\$\s?)?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.\-/])(?:\$\s?)?\d+(?:\.\d+)?"
_UNIT = (
    r"\s?%|\s?(?:percent|percentage points|pp)\b|"
    r"\s?[x×](?![a-zA-Z0-9])|"
    r"\s?(?:ms|milliseconds)\b|"
    r"\s?(?:tokens/s|tok/s|tokens per second)|"
    r"\s?[KMBT](?=[\s-](?:tokens?|token|parameters?|params|context|users|downloads)\b)|"
    r"\s?(?:billion|million|thousand|trillion)\b"
)
_METRIC_RE = re.compile(rf"(?P<val>(?:{_NUM})(?:{_UNIT}))", re.IGNORECASE)

_STOP_AFTER = re.compile(
    r"\s*(?:,|;|:|\.(?:\s|$)|\(|\)|\band\b|\bwhile\b|\bwith\b|\bversus\b|\bvs\.?\b|\bcompared\b|"
    r"\bup from\b|\bdown from\b|\bwhich\b|\bthat\b|\bwhere\b|\bbut\b|\bon\b|\bin\b|\bfor\b|\bacross\b|$)",
    re.IGNORECASE,
)
_LEAD_PREP = re.compile(r"^\s*(?:accuracy|pass@1|success rate|score|scores)?\s*(?:on|in|for|across)\s+", re.I)
_TRAILING_JUNK = re.compile(r"[\s,;:.\-]+$")
_BEFORE_FILLER = re.compile(
    r"(?i)\b(?:of|is|was|at|to|reaches|reached|scores|scored|hits|hit|reports|reported|achieves|achieved|"
    r"gets|got|with|by|a|an|the|score|scoring)\s*$"
)


@dataclass(frozen=True)
class Metric:
    value: str          # verbatim, e.g. "71.2%"
    label: str          # verbatim substring, e.g. "SWE-bench Verified" ("" if none)
    unit: str           # normalised: "%", "x", "ms", "tok/s", "count"
    number: float

    @property
    def is_percent(self) -> bool:
        return self.unit == "%"


def _normalise_unit(val: str) -> str:
    v = val.lower()
    if "%" in v or "percent" in v:
        return "%"
    if v.rstrip().endswith(("x", "×")):
        return "x"
    if "ms" in v or "millisecond" in v:
        return "ms"
    if "tok" in v:
        return "tok/s"
    if v.endswith("pp") or "points" in v:
        return "pp"
    return "count"


def _to_float(val: str) -> float:
    m = re.search(r"\d[\d,]*(?:\.\d+)?", val)
    try:
        return float(m.group(0).replace(",", "")) if m else 0.0
    except ValueError:
        return 0.0


def _label_after(text: str, end: int) -> str:
    rest = text[end:]
    m = _LEAD_PREP.match(rest)
    if m:
        rest2 = rest[m.end():]
        stop = _STOP_AFTER.search(rest2[1:]) if rest2 else None
        cut = (stop.start() + 1) if stop else len(rest2)
        lab = rest2[:cut]
    else:
        stop = _STOP_AFTER.search(rest)
        lab = rest[: stop.start()] if stop else rest
    lab = _TRAILING_JUNK.sub("", lab.strip().lstrip("-– "))
    lab = re.sub(r"(?i)^(?:a|an|the)\s+", "", lab)
    if _METRIC_RE.search(lab) or re.match(r"(?i)(?:at|to|from|of|by|per)\b", lab):
        return ""
    words = lab.split()
    if len(words) > 5:
        lab = " ".join(words[:5])
    return lab


def _label_before(text: str, start: int) -> str:
    head = text[:start]
    cut = max(head.rfind(c) for c in ",;:.(")
    head = head[cut + 1:] if cut >= 0 else head
    head = re.sub(r"(?i)^.*\b(?:and|while|with|but)\b", "", head)
    for _ in range(4):
        new = _BEFORE_FILLER.sub("", head).rstrip()
        if new == head.rstrip():
            break
        head = new
    words = head.split()
    lab = " ".join(words[-4:]).strip(" ,;:-")
    return "" if _METRIC_RE.search(lab) else lab


def extract_metrics(proof_text: str, max_metrics: int = 4) -> List[Metric]:
    """Number+unit+label phrases from `proof_text` only (all verbatim substrings)."""
    text = (proof_text or "").strip()
    if not text:
        return []
    out: List[Metric] = []
    seen = set()
    for m in _METRIC_RE.finditer(text):
        val = m.group("val").strip()
        start = m.start()
        qual = re.search(r"(?i)\b(up to|over|more than|nearly|about|around|roughly)\s+$", text[:start])
        if qual:  # keep hedges the source used ("up to 10x") so nothing is overstated
            start = qual.start()
            val = text[start:m.end()].strip()
        label = _label_after(text, m.end())
        if not label or len(label) < 3:
            before = _label_before(text, start)
            if before and len(before) >= 3:
                label = before
        if label and label not in text:
            label = ""
        # A label that is only a stopword is noise.
        if label.lower() in {"the", "a", "an", "of", "on", "in"}:
            label = ""
        key = (val, label)
        if key in seen:
            continue
        seen.add(key)
        out.append(Metric(value=val, label=label, unit=_normalise_unit(val), number=_to_float(val)))
        if len(out) >= max_metrics:
            break
    return out


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _fit_font(draw, text: str, font_fn: Callable[[int, bool], object], start: int, min_size: int,
              max_w: int, bold: bool = True):
    size = start
    while size > min_size:
        f = font_fn(size, bold)
        bb = draw.textbbox((0, 0), text, font=f)
        if bb[2] - bb[0] <= max_w:
            return f
        size -= 2
    return font_fn(min_size, bold)


def _wrap(draw, text: str, font, max_w: int, max_lines: int) -> List[str]:
    words = text.split()
    lines: List[str] = []
    cur: List[str] = []
    for w in words:
        trial = " ".join(cur + [w])
        bb = draw.textbbox((0, 0), trial, font=font)
        if bb[2] - bb[0] > max_w and cur:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines[:max_lines]


def draw_stat_card(
    draw,
    box: Tuple[int, int, int, int],
    metrics: Sequence[Metric],
    *,
    font_fn: Callable[[int, bool], object],
    value_rgb: RGB,
    label_rgb: RGB,
    track_rgb: RGB,
    bar_rgb: RGB,
    bar_alt_rgb: Optional[RGB] = None,
    big_size: int = 168,
    row_value_size: int = 64,
    label_size: int = 38,
) -> bool:
    """
    Draw metrics inside `box` (x0, y0, x1, y1). Returns False when there is
    nothing to draw (caller keeps its text fallback). Only metric values and
    labels are drawn - no axes, ticks or derived numbers.
    """
    metrics = list(metrics)[:4]
    if not metrics:
        return False
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0

    if len(metrics) == 1:
        m = metrics[0]
        f_big = _fit_font(draw, m.value, font_fn, big_size, 40, bw)
        vb = draw.textbbox((0, 0), m.value, font=f_big)
        vh = vb[3] - vb[1]
        f_lab = font_fn(label_size, True)
        lab_lines = _wrap(draw, m.label, f_lab, bw, 2) if m.label else []
        lh = int(label_size * 1.25)
        total = vh + (24 + lh * len(lab_lines) if lab_lines else 0) + (40 if m.is_percent else 0)
        y = y0 + max(0, (bh - total) // 2)
        draw.text((x0 + (bw - (vb[2] - vb[0])) // 2 - vb[0], y - vb[1]), m.value, fill=value_rgb, font=f_big)
        y += vh + 24
        for ln in lab_lines:
            lb = draw.textbbox((0, 0), ln, font=f_lab)
            draw.text((x0 + (bw - (lb[2] - lb[0])) // 2, y), ln, fill=label_rgb, font=f_lab)
            y += lh
        if m.is_percent and 0 < m.number <= 100:
            y += 12
            bar_h = max(10, label_size // 3)
            draw.rounded_rectangle([(x0, y), (x1, y + bar_h)], radius=bar_h // 2, fill=track_rgb)
            fill_w = int(bw * (m.number / 100.0))
            if fill_w > bar_h:
                draw.rounded_rectangle([(x0, y), (x0 + fill_w, y + bar_h)], radius=bar_h // 2, fill=bar_rgb)
        return True

    # 2-4 metrics: one row per metric (value, label, optional own-scale bar).
    all_pct = all(m.is_percent and 0 < m.number <= 100 for m in metrics)
    n = len(metrics)
    f_val = font_fn(row_value_size, True)
    f_lab = font_fn(label_size, False)
    bar_h = max(10, row_value_size // 6) if all_pct else 0
    row_gap = max(18, row_value_size // 3)
    row_h_nat = row_value_size + (int(label_size * 1.3) if any(m.label for m in metrics) else 0) + (bar_h + 18 if bar_h else 0)
    total = n * row_h_nat + (n - 1) * row_gap
    if total > bh:
        shrink = bh / float(total)
        row_value_size = max(28, int(row_value_size * shrink))
        label_size = max(20, int(label_size * shrink))
        f_val = font_fn(row_value_size, True)
        f_lab = font_fn(label_size, False)
        bar_h = max(8, row_value_size // 6) if all_pct else 0
        row_gap = max(10, row_value_size // 3)
        row_h_nat = row_value_size + (int(label_size * 1.3) if any(m.label for m in metrics) else 0) + (bar_h + 14 if bar_h else 0)
        total = n * row_h_nat + (n - 1) * row_gap
    y = y0 + max(0, (bh - total) // 2)
    for i, m in enumerate(metrics):
        vb = draw.textbbox((0, 0), m.value, font=f_val)
        draw.text((x0 - vb[0], y - vb[1]), m.value, fill=value_rgb, font=f_val)
        val_w = vb[2] - vb[0]
        yy = y + row_value_size + 6
        if m.label:
            lab = _wrap(draw, m.label, f_lab, bw, 1)
            if lab:
                draw.text((x0, yy), lab[0], fill=label_rgb, font=f_lab)
            yy += int(label_size * 1.3)
        if bar_h:
            yy += 6
            draw.rounded_rectangle([(x0, yy), (x1, yy + bar_h)], radius=bar_h // 2, fill=track_rgb)
            fill_w = int(bw * (m.number / 100.0))
            clr = bar_rgb if (i % 2 == 0 or bar_alt_rgb is None) else bar_alt_rgb
            if fill_w > bar_h:
                draw.rounded_rectangle([(x0, yy), (x0 + fill_w, yy + bar_h)], radius=bar_h // 2, fill=clr)
        _ = val_w
        y += row_h_nat + row_gap
    return True


def stat_card_height(metrics: Sequence[Metric], big_size: int = 168, row_value_size: int = 64,
                     label_size: int = 38, label_lines: int = 1) -> int:
    """Natural height `draw_stat_card` needs for `metrics` (for content-fit cards)."""
    metrics = list(metrics)[:4]
    if not metrics:
        return 0
    if len(metrics) == 1:
        m = metrics[0]
        h = int(big_size * 0.75)  # cap height of the digits
        if m.label:
            h += 24 + int(label_size * 1.25) * max(1, label_lines)
        if m.is_percent and 0 < m.number <= 100:
            h += 12 + max(10, label_size // 3) + 28
        return h
    all_pct = all(m.is_percent and 0 < m.number <= 100 for m in metrics)
    bar_h = max(10, row_value_size // 6) if all_pct else 0
    row_gap = max(18, row_value_size // 3)
    row_h = row_value_size + (int(label_size * 1.3) if any(m.label for m in metrics) else 0) + (bar_h + 18 if bar_h else 0)
    n = len(metrics)
    return n * row_h + (n - 1) * row_gap
