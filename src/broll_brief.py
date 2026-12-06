"""
One reusable brief for AI-generated b-roll clips (Wan on Hugging Face today; Veo, Kling or
Runway later). Video models do best with ONE subject, ONE physical motion and ONE camera move,
described plainly; the same text can go to any of them, so switching tools is a one-line change.

Rules from the ai-video / veo-3 skills: abstract shots only (real announcements use the lab's own
images first), vertical 9:16, about 5-6 seconds, and never text, logos, people or real products.
"""

from __future__ import annotations

import hashlib
from typing import List, Optional

_SUBJECTS = [
    ("a translucent glass chip on dark slate", "thin cyan light pulses travel slowly across its circuits"),
    ("a field of fine glowing fibres", "the fibres sway and brighten one by one, like a wave"),
    ("a dim server aisle", "status lights flicker on in sequence down the rows"),
    ("a floating lattice of small glass cubes", "the cubes rotate gently and catch the light"),
    ("ink-dark water with a faint grid reflected on its surface", "slow ripples spread from the centre"),
]
_CAMERA = ["slow push-in", "slow lateral dolly from left to right", "gentle orbit around the subject",
           "slow crane down"]


def _pick(seq: list, key: str) -> object:
    return seq[int(hashlib.sha1(key.encode("utf-8", "ignore")).hexdigest()[:8], 16) % len(seq)]


def build_broll_brief(keywords: Optional[List[str]], style: str = "keynote", seconds: int = 6) -> str:
    """A model-neutral b-roll prompt. Deterministic per keyword set, so re-renders match."""
    topic = ", ".join(k for k in (keywords or [])[:3] if k) or "artificial intelligence"
    subject, motion = _pick(_SUBJECTS, topic)
    camera = _pick(_CAMERA, topic + style)
    return (
        f"Subject: {subject}, an abstract visual metaphor for {topic}. "
        f"Motion: {motion}. "
        f"Camera: {camera}, steady, no cuts. "
        f"Setting and light: dark studio, deep navy and charcoal tones, soft {style} key light with a cool rim light. "
        f"Format: vertical 9:16, about {seconds} seconds, photoreal, shallow depth of field. "
        "Avoid: text, letters, logos, watermarks, people, faces, hands, real brand products."
    )
