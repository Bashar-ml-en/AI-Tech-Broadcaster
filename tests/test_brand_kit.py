"""Brand kit: bios fit every platform limit, are honest, and images have the right sizes."""

from PIL import Image

from src import brand_kit


def test_bios_fit_limits_with_long_settings(monkeypatch):
    monkeypatch.setenv("BRAND_NAME", "Era of AI")
    monkeypatch.setenv("PUBLIC_SITE_URL", "https://ai-tech-broadcaster.vercel.app")
    assert brand_kit.limit_problems(brand_kit.profiles()) == {}


def test_bios_link_to_links_page_and_disclose_ai():
    p = brand_kit.profiles()
    assert brand_kit.links_url().endswith("/links")
    for platform in ("telegram", "instagram", "threads", "facebook", "youtube", "x"):
        text = " ".join(p[platform].values()).lower()
        assert "ai tools" in text, platform
    banned = ("followers", "#1", "best ", "leading", "sota", "executive")
    assert not any(b in str(p).lower() for b in banned)
    assert "eraof_ai20" not in str(p) and "eraofai8" not in str(p)


def test_handle_is_normalised(monkeypatch):
    monkeypatch.setenv("BRAND_HANDLE", "NewBrand")
    assert brand_kit.brand_handle() == "@NewBrand"


def test_build_writes_every_image_at_its_size(tmp_path):
    logo = tmp_path / "logo.jpg"
    Image.new("RGB", (64, 64), (200, 0, 0)).save(logo)
    out = brand_kit.build(tmp_path / "kit", logo)
    for kind, size in brand_kit.IMAGE_SIZES.items():
        assert Image.open(out[kind]).size == size
    assert "Bio link everywhere" in (tmp_path / "kit" / "profiles.md").read_text()
