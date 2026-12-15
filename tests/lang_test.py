"""Every page renders in all three languages, the choice is remembered, and no Serbian is left on EN/RU pages.

python lang_test.py http://localhost:8000
"""
import sqlite3
import sys

import requests

from pages import HTML_LANG, PAGES, serbian_left

BASE = sys.argv[1]
DB = sys.argv[2] if len(sys.argv) > 2 else None

CHECK = {"sr": "Izgubio/la sam ljubimca", "en": "I lost my pet", "ru": "Я потерял(а) питомца"}

pages = list(PAGES)
if DB:
    c = sqlite3.connect(DB)
    tok = c.execute("SELECT token FROM reports WHERE status='open' LIMIT 1").fetchone()
    rid = c.execute("SELECT id FROM reports WHERE status='open' LIMIT 1").fetchone()
    if tok:
        pages += [f"/r/{tok[0]}", f"/r/{tok[0]}?nova=1", f"/a/{rid[0]}", f"/r/{tok[0]}/letak"]
    # a page with the "same photo" warning (left by e2e_test.py)
    same = c.execute("SELECT r.token FROM matches m JOIN reports r ON r.id=m.lost_id WHERE m.same_photo=1 LIMIT 1").fetchone()
    if same:
        pages.append(f"/r/{same[0]}")

if requests.get(BASE + "/letak").status_code == 404:  # flyers are off (FLYERS=0)
    pages = [p for p in pages if "letak" not in p]

for lang in ("sr", "en", "ru"):
    s = requests.Session()
    r = s.get(f"{BASE}/?lang={lang}")
    assert r.status_code == 200 and CHECK[lang] in r.text, f"home in {lang}"
    assert s.cookies.get("lang") == lang, "language not remembered"
    for p in pages:
        if "letak" in p:  # the flyer is printed in its own language (Serbian by default): ask for this one
            p += ("&" if "?" in p else "?") + f"jezik={lang}"
        r = s.get(BASE + p)  # cookie only, no ?lang
        assert r.status_code == 200, (lang, p, r.status_code)
        assert f'<html lang="{HTML_LANG[lang]}">' in r.text, (lang, p)
        if lang != "sr":
            left = serbian_left(r.text)
            assert not left, f"Serbian left on {p} [{lang}]: {left}"
    # server-side error message in the chosen language
    r = s.post(f"{BASE}/nova", data={"kind": "lost", "species": "dog", "area": "", "contact_phone": "1", "consent": "1"},
               files=[("photos", ("a.jpg", b"x", "image/jpeg"))])
    want = {"sr": "Upišite gde", "en": "Please enter where", "ru": "Укажите, где"}[lang]
    assert r.status_code == 400 and want in r.text, (lang, "error message")
    print(f"{lang}: {len(pages)} pages ok, error messages ok")
print("ALL LANGUAGE CHECKS PASSED")
