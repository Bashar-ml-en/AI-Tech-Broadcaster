"""
Public pages the platforms and the audience need:

  /privacy        privacy policy  (Meta app, TikTok audit, Google OAuth verification)
  /terms          terms of service
  /data-deletion  how to have data deleted (Meta app requirement)
  /links          link-in-bio: newsletter signup, every connected channel, sponsor contact
  / (brand host)  home page: the link-in-bio plus the latest published stories (title + source link)

Plain HTML, no database reads, no environment values other than the public settings
below. Pages never include tokens, ids or anything from config/.env except:
  BRAND_NAME, BRAND_HANDLE, PUBLIC_SITE_URL, CONTACT_EMAIL, NEWSLETTER_URL,
  NEWSLETTER_EMBED_URL, and the public channel URLs in PUBLIC_<PLATFORM>_URL.
"""

from __future__ import annotations

import html
import os
from typing import List, Tuple

from src.brand_kit import brand_handle, brand_name, site_url

LAST_UPDATED = "2 December 2026"
CHANNELS = [  # (env var, label)
    ("PUBLIC_TIKTOK_URL", "TikTok"),
    ("PUBLIC_INSTAGRAM_URL", "Instagram"),
    ("PUBLIC_YOUTUBE_URL", "YouTube Shorts"),
    ("PUBLIC_THREADS_URL", "Threads"),
    ("PUBLIC_FACEBOOK_URL", "Facebook"),
    ("PUBLIC_X_URL", "X"),
    ("PUBLIC_TELEGRAM_URL", "Telegram"),
]


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def _safe_url(value: str) -> str:
    """Only https links are rendered; anything else is dropped."""
    v = (value or "").strip()
    return v if v.startswith("https://") and " " not in v and '"' not in v else ""


def contact_email() -> str:
    return os.getenv("CONTACT_EMAIL", "").strip()


def channels() -> List[Tuple[str, str]]:
    out = []
    for env, label in CHANNELS:
        url = _safe_url(os.getenv(env, ""))
        if url:
            out.append((label, url))
    return out


def _page(title: str, body: str) -> str:
    name = _e(brand_name())
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(title)} | {name}</title>
<meta name="description" content="{name}: AI updates for builders, from official sources only.">
<style>
:root{{color-scheme:light dark}}
body{{font:16px/1.6 system-ui,-apple-system,sans-serif;margin:0;background:#0b0d12;color:#e9ebef}}
main{{max-width:680px;margin:0 auto;padding:40px 20px 64px}}
h1{{font-size:28px;line-height:1.2;margin:0 0 8px}} h2{{font-size:19px;margin:32px 0 8px}}
a{{color:#5eead4}} .muted{{color:#9aa1ad}} .btn{{display:block;text-align:center;padding:14px 16px;margin:10px 0;
border:1px solid #2a2f3a;border-radius:10px;text-decoration:none;color:#e9ebef;background:#141821;font-weight:600}}
.btn:hover{{border-color:#5eead4}} .primary{{background:#5eead4;color:#0b0d12;border-color:#5eead4}}
iframe{{width:100%;border:0;border-radius:10px;background:#fff}} footer{{margin-top:48px;font-size:14px}}
</style></head><body><main>{body}
<footer class="muted"><a href="/links">Links</a> · <a href="/privacy">Privacy</a> · <a href="/terms">Terms</a> ·
<a href="/data-deletion">Data deletion</a></footer></main></body></html>"""


def _contact_line() -> str:
    email = contact_email()
    return (f'Email <a href="mailto:{_e(email)}">{_e(email)}</a>.' if email
            else "Message us on any of our channels listed on the links page.")


def privacy_page() -> str:
    name = _e(brand_name())
    body = f"""<h1>Privacy policy</h1><p class="muted">Last updated {LAST_UPDATED}</p>
<p>{name} publishes short explanations of AI news on social media. This policy explains what data our
publishing software handles and why.</p>
<h2>What we collect</h2>
<ul>
<li><b>Our own accounts.</b> We connect only accounts we own, using each platform's official API, to publish our posts
and read their statistics (views, likes, comments).</li>
<li><b>Public comments on our posts.</b> We read comments so we can answer them. We store the comment text, its id and
the commenter's public username for up to 90 days, only to manage replies.</li>
<li><b>Newsletter.</b> If you subscribe, your email address is held by our newsletter provider (Beehiiv) under its own
privacy policy. You can unsubscribe from any email.</li>
<li>This website does not use advertising cookies or trackers.</li>
</ul>
<h2>What we do not do</h2>
<ul><li>We do not sell or share personal data.</li><li>We do not message people who have not contacted us.</li>
<li>We do not use your data to train AI models.</li></ul>
<h2>Platform data</h2>
<p>Data obtained through TikTok, Meta (Facebook, Instagram, Threads), Google (YouTube) and X APIs is used only to
publish and measure our own content and to reply to comments, as each platform's developer terms require.</p>
<h2>Your choices</h2>
<p>To have data about you removed, see <a href="/data-deletion">data deletion</a>. {_contact_line()}</p>"""
    return _page("Privacy policy", body)


def terms_page() -> str:
    name = _e(brand_name())
    body = f"""<h1>Terms of service</h1><p class="muted">Last updated {LAST_UPDATED}</p>
<p>By using this website or following {name}, you agree to these terms.</p>
<h2>What we publish</h2>
<p>{name} summarises announcements from official AI lab and company sources and links to each source. Content is
produced with the help of AI tools. It is for information only and is not professional, financial or legal advice.
Always check the linked source before relying on a claim.</p>
<h2>Trademarks</h2><p>Product and company names belong to their owners. {name} is independent and not affiliated
with or endorsed by the companies we cover, unless a post says it is sponsored.</p>
<h2>Sponsored content and affiliate links</h2><p>Any sponsored post or affiliate link is labelled as such.</p>
<h2>Corrections</h2><p>If we get something wrong, tell us and we will correct or remove it. {_contact_line()}</p>
<h2>Changes</h2><p>We may update these terms; the date above shows the latest version.</p>"""
    return _page("Terms of service", body)


def data_deletion_page() -> str:
    body = f"""<h1>Data deletion</h1><p class="muted">Last updated {LAST_UPDATED}</p>
<p>Our software stores only the public comments left on our own posts (text, id and public username) so that we can
reply to them. To have any of your data deleted:</p>
<ol><li>{_contact_line()}</li><li>Include your username and the platform.</li>
<li>We delete matching records within 30 days and confirm when it is done.</li></ol>
<p>Deleting a comment on the platform itself also removes it from our records the next time comments are refreshed.
Newsletter subscribers can unsubscribe from any email, which deletes the address from the list.</p>"""
    return _page("Data deletion", body)


def home_page(latest: List[Tuple[str, str]]) -> str:
    """The brand domain's home: link-in-bio plus the latest published stories (headline, source link)."""
    body = links_page(body_only=True)
    items = [(t, _safe_url(u)) for t, u in latest if t]
    if items:
        lis = "".join(f'<li><a href="{_e(u)}" rel="noopener">{_e(t)}</a></li>' if u else f"<li>{_e(t)}</li>"
                      for t, u in items[:8])
        body = body.replace("<h2>", f'<h2>Latest fact-checked stories</h2><ul>{lis}</ul><h2>', 1) \
            if "<h2>" in body else body + f"<h2>Latest fact-checked stories</h2><ul>{lis}</ul>"
    return _page(brand_name(), body)


def links_page(body_only: bool = False) -> str:
    name, handle = _e(brand_name()), _e(brand_handle())
    parts = [f"<h1>{name}</h1>",
             f'<p class="muted">AI updates for builders, from official sources only. {handle} everywhere.</p>']
    embed = _safe_url(os.getenv("NEWSLETTER_EMBED_URL", ""))
    signup = _safe_url(os.getenv("NEWSLETTER_URL", ""))
    if embed:
        parts.append('<h2>Get the weekly AI brief by email</h2>'
                     f'<iframe src="{_e(embed)}" height="320" title="Newsletter signup" loading="lazy"></iframe>')
    elif signup:
        parts.append(f'<a class="btn primary" href="{_e(signup)}">Get the weekly AI brief by email</a>')
    links = channels()
    if links:
        parts.append("<h2>Follow</h2>" + "".join(f'<a class="btn" href="{_e(u)}" rel="noopener">{_e(l)}</a>'
                                                 for l, u in links))
    email = contact_email()
    if email:
        parts.append(f'<h2>Work with us</h2><p>Sponsorships and corrections: <a href="mailto:{_e(email)}">{_e(email)}</a>. '
                     "Sponsored posts are always labelled.</p>")
    parts.append(f'<p class="muted">Made with AI tools; every post links to its source. <a href="{_e(site_url())}/links">'
                 f"{_e(site_url().replace('https://', ''))}/links</a></p>")
    return "".join(parts) if body_only else _page("Links", "".join(parts))
