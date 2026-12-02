"""Public pages: load, carry what app reviews need, and never leak configuration."""

import pytest
from fastapi.testclient import TestClient

from src import public_pages, webhook_server


@pytest.fixture
def client():
    return TestClient(webhook_server.app)


@pytest.mark.parametrize("path,needle", [("/privacy", "Privacy policy"), ("/terms", "Terms of service"),
                                         ("/data-deletion", "Data deletion"), ("/links", "official sources")])
def test_pages_are_public(client, monkeypatch, path, needle):
    monkeypatch.delenv("ADMIN_API_KEY", raising=False)
    r = client.get(path)
    assert r.status_code == 200 and needle in r.text and "text/html" in r.headers["content-type"]


def test_links_page_shows_only_configured_https_channels(monkeypatch):
    monkeypatch.setenv("PUBLIC_TIKTOK_URL", "https://www.tiktok.com/@brand")
    monkeypatch.setenv("PUBLIC_X_URL", "javascript:alert(1)")
    monkeypatch.setenv("NEWSLETTER_URL", "https://brand.beehiiv.com/subscribe")
    monkeypatch.setenv("CONTACT_EMAIL", "hello@example.com")
    page = public_pages.links_page()
    assert "tiktok.com/@brand" in page and "javascript:" not in page and ">X<" not in page
    assert "beehiiv.com/subscribe" in page and "hello@example.com" in page


def test_pages_never_contain_secret_values(monkeypatch):
    secret = "TOPSECRET-value-1234567890"
    for key in ("TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "META_PAGE_ACCESS_TOKEN", "ADMIN_API_KEY"):
        monkeypatch.setenv(key, secret)
    for fn in (public_pages.privacy_page, public_pages.terms_page, public_pages.data_deletion_page, public_pages.links_page):
        assert secret not in fn()


def test_brand_name_is_escaped(monkeypatch):
    monkeypatch.setenv("BRAND_NAME", "<script>x</script>")
    assert "<script>x</script>" not in public_pages.links_page()


def test_posts_listing_is_paginated_and_stripped(client):
    r = client.get("/api/posts?limit=5")
    assert r.status_code == 200 and len(r.json()) <= 5
    for row in r.json():
        assert not set(row) & webhook_server.PRIVATE_POST_FIELDS
    assert client.get("/api/posts?limit=5000").status_code == 422
