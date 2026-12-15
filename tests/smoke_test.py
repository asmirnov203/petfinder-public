"""Read-only check of a running site, e.g. the live one after a deploy: /health, every public page in sr/en/ru,
no Serbian left on EN/RU pages, security headers. GET only: creates nothing, works while intake is paused; while
the site is closed for viewing, only what stays open.

python tests/smoke_test.py https://pronadji-ljubimca.rs
"""
import sys

import requests

from headers_test import check as check_headers
from pages import HTML_LANG, PAGES, serbian_left

BASE = sys.argv[1].rstrip("/")
assert requests.get(BASE + "/health", timeout=30).json().get("ok"), "/health"

# Closed for viewing (/zatvori_sajt in the bot): every public page is the "closed" page; check that one in three
# languages and the pages that stay open, then stop.
r = requests.get(BASE + "/", timeout=30)
if r.status_code == 503 and "data-closed" in r.text:
    for lang in ("sr", "en", "ru"):
        r = requests.get(f"{BASE}/browse?lang={lang}", timeout=30)
        assert r.status_code == 503 and f'<html lang="{HTML_LANG[lang]}">' in r.text, ("closed page", lang)
        assert "script-src 'self'" in r.headers.get("content-security-policy", ""), "closed page: CSP"
        r = requests.get(f"{BASE}/grupa/pomoc?lang={lang}", timeout=30)
        assert r.status_code == 200 and f'<html lang="{HTML_LANG[lang]}">' in r.text, ("/grupa/pomoc", lang)
    assert requests.get(BASE + "/static/style.css", timeout=30).status_code == 200, "/static"
    print("smoke: the site is CLOSED for viewing (/otvori_sajt in the bot opens it): /health, the closed page and "
          "/grupa/pomoc x 3 languages: ok; public pages not checked")
    sys.exit(0)
pages = [p for p in PAGES if "letak" not in p or requests.get(BASE + "/letak", timeout=30).status_code == 200]

for lang in ("sr", "en", "ru"):
    s = requests.Session()
    r = s.get(f"{BASE}/?lang={lang}", timeout=30)
    assert r.status_code == 200 and s.cookies.get("lang") == lang, f"language {lang} not remembered"
    for p in pages:
        if "letak" in p:  # the flyer is printed in its own language (Serbian by default): ask for this one
            p += ("&" if "?" in p else "?") + f"jezik={lang}"
        r = s.get(BASE + p, timeout=30)  # cookie only, no ?lang
        assert r.status_code == 200, (lang, p, r.status_code)
        assert f'<html lang="{HTML_LANG[lang]}">' in r.text, (lang, p)
        if lang != "sr":
            left = serbian_left(r.text)
            assert not left, f"Serbian left on {p} [{lang}]: {left}"

n = check_headers(BASE)
print(f"smoke: /health, {len(pages)} pages x 3 languages, {n} kinds of response with security headers: ok")
