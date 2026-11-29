"""Tests for the faceless brand-anchor presenter."""

from PIL import Image

from src.persona_manager import detect_persona
from src.presenter_engine import BrandAnchorPresenter, FullBodyKeynotePresenter


def _presenter():
    return FullBodyKeynotePresenter(detect_persona("Gemini 4", "https://blog.google"), width=544, height=960)


def test_alias_and_no_likeness_attributes():
    pres = _presenter()
    assert isinstance(pres, BrandAnchorPresenter)
    for attr in ("_head_cutout", "_raw_portrait", "animate_head", "_stage_center_plate"):
        assert not hasattr(pres, attr), f"presenter must not carry likeness data: {attr}"
    assert pres.accent_color == (66, 133, 244)


def test_stage_plates_and_pointer():
    pres = _presenter()
    img, xy = pres.get_stage_plate("GREETING", t=1.0, amp=0.4)
    assert img.size == (544, 960) and img.mode == "RGB" and len(xy) == 2
    img2, xy2 = pres.get_stage_plate("POINT", t=2.5, amp=0.7)
    assert img2.size == (544, 960) and xy2 == (491, 276)
    pres.draw_interactive_optical_beacon(img2, xy2, (380, 158), t=2.5)


def test_anchor_reacts_to_audio():
    pres = _presenter()
    quiet = Image.new("RGBA", (544, 960), (10, 15, 25, 255))
    loud = quiet.copy()
    pres.draw_presenter(quiet, 272, 400, "GREETING", t=1.0, amp=0.0)
    pres.draw_presenter(loud, 272, 400, "GREETING", t=1.0, amp=1.0)
    assert quiet.tobytes() != loud.tobytes()
    fx, fy = pres.draw_presenter(quiet, 120, 400, "POINT", t=2.0, amp=0.5, target_xy=(420, 260))
    assert fx > 120 and fy < 400
