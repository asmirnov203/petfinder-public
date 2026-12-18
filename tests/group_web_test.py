"""Web pages for volunteer groups (/grupa, app/group_web.py), end to end in one process on fresh data.

DATA_DIR=/tmp/x .venv/bin/python tests/group_web_test.py DOG_DIR
DOG_DIR holds sub-folders per individual dog (e.g. eval/data/mpdd). Starts its own server on port 8793. The animals are
uploaded through /api/v1 with files, as the group does. Then the forms (status, people searching, showings, the
"it is the one" button, the volunteer's name, history). Last: 5 wrong passwords lock /grupa for this IP.
"""
import os
import re
import sys
import threading
import time

ROOT = os.path.abspath(sys.argv[1])
assert os.environ.get("DATA_DIR"), "set DATA_DIR to an empty scratch folder"
K1, K2 = "k" * 40, "z" * 40
P1, P2 = "volonteri-pass-0001", "drugi-password-0002"  # pragma: allowlist secret  (fake passwords for the test)
os.environ.update(GROUP_API_KEYS=f"volonteri:{K1},drugi:{K2}", TELEGRAM_BOT_TOKEN="", ADMIN_PASSWORD="group-test",  # pragma: allowlist secret
                  GROUP_WEB_PASSWORDS=f"volonteri:{P1},drugi:{P2},kratka:short-pass", BASE_URL="http://127.0.0.1:8793")
os.makedirs(os.path.join(os.environ["DATA_DIR"], "photos"), exist_ok=True)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import requests
import uvicorn

import config
import db
import group_web
import main  # noqa: F401  (the app)
import notify
from pages import HTML_LANG, serbian_left

notify.admin = lambda key, **kw: None
server = uvicorn.Server(uvicorn.Config(main.app, port=8793, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
SITE = "http://127.0.0.1:8793"
API = f"{SITE}/api/v1"
for _ in range(300):
    try:
        if requests.get(f"{SITE}/health").ok:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)

dogs = sorted(d for d in os.listdir(ROOT) if os.path.isdir(os.path.join(ROOT, d)))
dogs = [d for d in dogs if len(os.listdir(os.path.join(ROOT, d))) >= 4][:2]
pic = lambda d, i: os.path.join(ROOT, d, sorted(os.listdir(os.path.join(ROOT, d)))[i])
A1, A2 = ("volonteri", P1), ("drugi", P2)
fails, n = [], 0


def check(name, ok, extra=""):
    global n
    n += 1
    if not ok:
        fails.append(f"{name} {extra}")
        print("FAIL", name, extra[:300])


def put(ext, kind, paths, key=K1, **fields):
    files = [("photo", (os.path.basename(p), open(p, "rb"), "image/jpeg")) for p in paths]
    r = requests.put(f"{API}/animals/{ext}", headers={"Authorization": f"Bearer {key}"},
                     data={"kind": kind, "species": "dog", **fields}, files=files)
    check(f"put {ext}", r.ok, r.text)


def get(path, auth=A1, **kw):
    return requests.get(f"{SITE}{path}", auth=auth, **kw)


def private(r):
    return (r.headers.get("cache-control") == "private, no-store"
            and r.headers.get("x-robots-tag") == "noindex, nofollow")


# 0. no passwords set: /grupa does not exist
was = config.GROUP_WEB_PASSWORDS
config.GROUP_WEB_PASSWORDS = {}
for path in ("/grupa", "/grupa/zivotinja?id=A", "/grupa/foto?id=A&n=1", "/grupa/pomoc"):
    check(f"off: {path} -> 404", get(path).status_code == 404 and get(path, auth=None).status_code == 404)
config.GROUP_WEB_PASSWORDS = was
check("short password: group off", set(config.GROUP_WEB_PASSWORDS) == {"volonteri", "drugi"},
      str(sorted(config.GROUP_WEB_PASSWORDS)))

# 1. data: L1, L2 lost and F1, F2 found (dogs 0 and 1) for volonteri; X1 for drugi; OLD: a record without photos
d0, d1 = dogs
put("L1", "lost", [pic(d0, 0), pic(d0, 1)], description="Crni pas <b>x</b>\nzvati 064 123 4567",
    area="Barič, centar", link="https://t.me/volonteri/15")
put("L2", "lost", [pic(d1, 0)])
put("F1", "found", [pic(d0, 2)], area="Obrenovac")
put("F2", "found", [pic(d1, 2)])
put("X1", "lost", [pic(d0, 3)], key=K2, area="Tuđi kraj")
with db.tx() as c:
    c.execute("INSERT INTO group_animals (grp, ext_id, kind, species, photos, detected, created_at, updated_at, stored)"
              " VALUES ('volonteri', 'OLD', 'lost', 'cat', 1, 1, ?, ?, 0)", (time.time() - 86400 * 3,) * 2)

# 2. login
r = get("/grupa", auth=None)
check("no password -> 401", r.status_code == 401 and r.headers.get("www-authenticate", "").startswith("Basic"),
      f"{r.status_code} {r.headers}")
check("401: private, noindex", private(r), str(r.headers))
check("wrong password -> 401", get("/grupa", auth=("volonteri", "x" * 20)).status_code == 401)
check("other group's password -> 401", get("/grupa", auth=("volonteri", P2)).status_code == 401)
check("short password -> 401", get("/grupa", auth=("kratka", "short-pass")).status_code == 401)
check("API key as password -> 401", get("/grupa", auth=("volonteri", K1)).status_code == 401)

# 3. list: own animals only, newest first, kinds apart
r = get("/grupa")
page = r.text
check("list", r.ok and "#L1" in page and "#L2" in page and "#OLD" in page, f"{r.status_code} {page[:200]}")
check("list: private, noindex", private(r) and 'name="robots" content="noindex,nofollow"' in page, str(r.headers))
check("list: lost only", "#F1" not in page and "#F2" not in page)
check("list: own group only", "#X1" not in page and "Tuđi" not in page)
check("list: newest first", 0 < page.find("#L2") < page.find("#L1") < page.find("#OLD"))
check("list: counts", "(3)" in page and "(2)" in page)
check("list: thumbnail", 'src="/grupa/foto?id=L1&amp;n=1"' in page)
check("list: area", "Barič, centar" in page)
check("list: date", time.strftime("%d.%m.%Y") in page)
check("list: link to card", 'href="/grupa/zivotinja?id=L1"' in page)
page = get("/grupa?kind=found").text
check("list found", "#F1" in page and "#F2" in page and "#L1" not in page)
page = get("/grupa?kind=nonsense&strana=x").text
check("bad params -> lost list", "#L1" in page)
group_web.PER_PAGE = 2
page = get("/grupa?strana=2").text
check("page 2", "#OLD" in page and "#L1" not in page and "?kind=lost&strana=1" in page)
group_web.PER_PAGE = 60

# 4. card: photos, description as sent (escaped), area, link, similar of the other kind
r = get("/grupa/zivotinja?id=L1")
page = r.text
check("card", r.ok and "<h1>#L1</h1>" in page, f"{r.status_code} {page[:200]}")
check("card: private, noindex", private(r) and "noindex" in page)
check("card: 2 photos", page.count('src="/grupa/foto?id=L1&amp;n=') == 2)
check("card: description with new line", "Crni pas &lt;b&gt;x&lt;/b&gt;\nzvati 064 123 4567" in page)
check("card: no markup from data", "<b>x</b>" not in page)
check("card: link", 'href="https://t.me/volonteri/15" rel="noopener noreferrer"' in page)
sim = page.split('<h2 id="slicni">', 1)[-1]
check("card: similar found", "#F1" in sim and "#F2" in sim and "#L2" not in sim, sim[:400])
check("card: same dog first", 0 < sim.find("#F1") < sim.find("#F2"))
check("card: similarity level", re.search(r"(Velika|Srednja|Mala) sličnost · 0\.\d\d", sim) is not None)
check("card: similar thumb + link", 'src="/grupa/foto?id=F1&amp;n=1"' in sim and 'href="/grupa/zivotinja?id=F1"' in sim)
sim = get("/grupa/zivotinja?id=F2").text.split('<h2 id="slicni">', 1)[-1]
check("card found: similar lost", "#L2" in sim and "#L1" in sim and "#F1" not in sim)
page = get("/grupa/zivotinja?id=OLD").text
check("old record: no photo", "Nema slike" in page and "/grupa/foto" not in page.split('<h2 id=', 1)[0])
check("missing -> 404", get("/grupa/zivotinja?id=nope").status_code == 404)
check("bad id -> 404", get("/grupa/zivotinja?id=a%20b").status_code == 404 and get("/grupa/zivotinja").status_code == 404)

# 5. photos
r = get("/grupa/foto?id=L1&n=2")
check("photo", r.ok and r.headers.get("content-type") == "image/jpeg" and r.content[:2] == b"\xff\xd8",
      f"{r.status_code} {r.headers}")
check("photo: private, noindex", private(r), str(r.headers))
same = requests.get(f"{API}/animals/L1/photos/2", headers={"Authorization": f"Bearer {K1}"}).content
check("photo: the stored file", r.content == same)
for bad in ("0", "3", "x", ""):
    check(f"photo n={bad!r} -> 404", get(f"/grupa/foto?id=L1&n={bad}").status_code == 404)
check("photo of old record -> 404", get("/grupa/foto?id=OLD&n=1").status_code == 404)
check("photo without password -> 401", get("/grupa/foto?id=L1&n=1", auth=None).status_code == 401)

# 6. another group sees nothing of ours, and we nothing of theirs
page = get("/grupa", auth=A2).text
check("drugi: own list", "#X1" in page and "#L1" not in page and "#L2" not in page and "#OLD" not in page)
check("drugi: found empty", "#F1" not in get("/grupa?kind=found", auth=A2).text)
check("drugi: our card -> 404", get("/grupa/zivotinja?id=L1", auth=A2).status_code == 404)
check("drugi: our photo -> 404", get("/grupa/foto?id=L1&n=1", auth=A2).status_code == 404)
check("we: their card -> 404", get("/grupa/zivotinja?id=X1").status_code == 404)
check("we: their photo -> 404", get("/grupa/foto?id=X1&n=1").status_code == 404)
sim = get("/grupa/zivotinja?id=X1", auth=A2).text.split('<h2 id="slicni">', 1)[-1]
check("drugi: no similar from us", "#F1" not in sim and "#F2" not in sim)

# 7. three languages
WORDS = {"sr": ("Traže se", "Slični među nađenima"), "en": ("Missing", "Similar among the found"),
         "ru": ("Ищут", "Похожие среди найденных")}
for lang, (tab, similar) in WORDS.items():
    for path, word in ((f"/grupa?lang={lang}", tab), (f"/grupa/zivotinja?id=L1&lang={lang}", similar)):
        page = get(path).text
        check(f"{lang} {path}", f'<html lang="{HTML_LANG[lang]}">' in page and word in page, page[:200])
        if lang != "sr":
            left = serbian_left(page.replace("Crni pas", ""))
            check(f"{lang} {path}: no Serbian", not left, str(left))
check("language link keeps the animal", "/grupa/zivotinja?id=L1&amp;lang=en" in get("/grupa/zivotinja?id=L1").text)
check("no link to /grupa on the site", "/grupa" not in requests.get(f"{SITE}/").text)

# 7a. a non-GET request from another site is refused (CSRF), from our own pages it passes
from fastapi import HTTPException
from fastapi.security import HTTPBasicCredentials
from starlette.requests import Request


def via(method, site):
    hs = [(b"sec-fetch-site", site.encode())] if site else []
    req = Request({"type": "http", "method": method, "path": "/grupa", "headers": hs, "client": ("10.0.0.9", 1)})
    try:
        return group_web.group_only(req, HTTPBasicCredentials(username="volonteri", password=P1))
    except HTTPException as e:
        return e.status_code


check("POST cross-site -> 403", via("POST", "cross-site") == 403)
check("POST same-origin -> group", via("POST", "same-origin") == "volonteri")
check("POST without the header -> group", via("POST", None) == "volonteri")
check("GET cross-site -> group (a link)", via("GET", "cross-site") == "volonteri")

# 7a. the Pairs tab: each lost animal still searched for with its similar found ones; nobody to show to yet
r = get("/grupa/parovi")
page = r.text
fresh = page.split('id="novi"', 1)[-1].split('id="pokazani"', 1)[0]
check("pairs: page, private", r.ok and private(r) and "noindex" in page, f"{r.status_code}")
check("pairs: tab on the lists", 'href="/grupa/parovi"' in get("/grupa").text)
check("pairs: L1 with F1", re.search(r'id=L1".*?id=F1"', fresh, re.S) is not None, fresh[:600])
check("pairs: L2 with F2", re.search(r'id=L2".*?id=F2"', fresh, re.S) is not None)
check("pairs: nobody searching yet -> the lost card", 'href="/grupa/zivotinja?id=L1#trazi"' in fresh)
check("pairs: no 'already shown' yet", 'id="pokazani"' not in page)
check("pairs: own group only", "X1" not in page and "Tuđi" not in page)
check("pairs: other group's view", "L1" not in get("/grupa/parovi", auth=A2).text)
for lang, word in (("en", "Not shown to anyone yet"), ("ru", "Ещё никому не показывали")):
    check(f"pairs {lang}", word in get(f"/grupa/parovi?lang={lang}").text)

# 7a2. "From other sites": no file -> a note; the file's pairs by level; links and photos only on the allowed sites;
# their photos allowed by the CSP of this page only
import config
import json

r = get("/grupa/sajtovi")
check("sites: page, private, no file", r.ok and private(r) and "No pairs from other sites yet" in get("/grupa/sajtovi?lang=en").text)
check("sites: tab on the lists", 'href="/grupa/sajtovi"' in get("/grupa").text)
check("sites: login needed", get("/grupa/sajtovi", auth=None).status_code in (401, 303))
VM, NS = config.EXT_SITES
side = lambda url, photo, n: {"posts": [{"source": "nestale", "url": url, "number": n, "kind": "lost", "date": "2026-12-13",
                                         "name": "<b>Koko</b>", "place": "Barič"}],
                              "photos": [{"src": photo, "focus": [30, 40, 2]}]}
with open(os.path.join(os.environ["DATA_DIR"], config.EXT_PAIRS_FILE), "w", encoding="utf-8") as f:
    json.dump({"made": "2026-12-16", "pairs": [
        {"level": "strong", "note": "white, brown ear", "score": 0.6,
         "lost": side(f"{NS}/#a1", f"{NS}/photo/a1", 233), "found": side(f"{VM}/ru/zivotinje/248", f"{VM}/ru/zivotinje/foto/248/x.webp", None),
         "text": {"lost": {"coat": ["black", "<script>"], "marks": ["white"], "breed": []},
                  "found": {"coat": ["warm"], "marks": [], "breed": ["nope"]}, "colour": "contra", "breed": "maybe"}},
        {"level": "strong", "note": "second strong", "score": 0.55,
         "lost": side(f"{NS}/#e1", f"{NS}/photo/e1", 5), "found": side(f"{NS}/#e2", f"{NS}/photo/e2", 6),
         "text": {"lost": {"coat": [], "marks": [], "breed": ["puli"]}, "found": {"coat": [], "marks": [], "breed": ["puli"]},
                  "colour": None, "breed": "agree"}},
        {"level": "maybe", "note": "evil", "score": 0.5,
         "lost": side("https://evil.example/#x", "https://evil.example/p.jpg", 1), "found": side(f"{NS}/#b", f"{NS}/photo/b", 2)},
        {"level": "unsure", "note": "blurry video", "score": None,
         "lost": side(f"{NS}/#c", "https://evil.example/c.jpg", 3), "found": side(f"{NS}/#d", f"{NS}/photo/d", 4)}]}, f)
r = get("/grupa/sajtovi?lang=en")
page = r.text
csp = r.headers.get("Content-Security-Policy", "")
check("sites: strong pair with both photos", f'src="{NS}/photo/a1"' in page and f'src="{VM}/ru/zivotinje/foto/248/x.webp"' in page
      and 'data-focus="30 40 2"' in page and "white, brown ear" in page and 'data-copy="233"' in page)
check("sites: a post on another site is dropped (and its pair)", "evil" not in page and "Possible candidates" not in page)
check("sites: undecided pair, photo elsewhere dropped", "Cannot tell from the photos (1)" in page and f'src="{NS}/photo/d"' in page)
check("sites: names escaped", "<b>Koko</b>" not in page and "&lt;b&gt;Koko" in page)
check("sites: their photos allowed on this page", all(s in csp for s in config.EXT_SITES) and "script-src 'self';" in csp, csp)
check("sites: not on the other pages", not any(s in get("/grupa").headers.get("Content-Security-Policy", "")
                                               for s in config.EXT_SITES))
for lang, word in (("sr", "Jaki kandidati"), ("ru", "Сильные кандидаты")):
    check(f"sites {lang}", word in get(f"/grupa/sajtovi?lang={lang}").text)
# the description: signs shown, unknown classes and values dropped; off -> by similarity, on -> by the sum (Andrey, 16.12.2026)
check("sites: signs shown", "Coat: black; markings: white" in page and "Breed: Puli" in page and "⚠ coat differs" in page
      and "✓ same breed" in page and "script&gt;" not in page and "nope" not in page and "sig-maybe" not in page,
      page[-3000:])
check("sites: off -> by similarity, no weight", page.index("white, brown ear") < page.index("second strong")
      and "with the description 0." not in page and 'href="/grupa/sajtovi?opis=1"' in page)
on = get("/grupa/sajtovi?lang=en&opis=1").text
check("sites: on -> by the sum, weight shown", on.index("second strong") < on.index("white, brown ear")
      and "with the description 0.50" in on and "with the description 0.60" in on and "-0.10" in on
      and 'href="/grupa/sajtovi?opis=0"' in on, on[-3000:])
check("sites: on in sr, ru", "sa opisom" in get("/grupa/sajtovi?lang=sr&opis=1").text
      and "с описанием" in get("/grupa/sajtovi?lang=ru&opis=1").text)

# 7b. forms: every one saves and writes the history with the volunteer's name; without a name the error is at the
# form and what was typed stays; another group's records are 404; cross-site POST 403; text is escaped
import group_records as gr

CARD = "/grupa/zivotinja?id=L1"


def post(path, data, auth=A1, session=None, **kw):
    return (session or requests).post(f"{SITE}{path}", data=data, auth=auth, allow_redirects=False, **kw)


def saved_to(r, where):
    loc = r.headers.get("location", "")
    return r.status_code == 303 and loc.startswith(where) and "sacuvano=" in loc and private(r)


def last(**which):
    h = gr.history("volonteri", **which)
    return h[0] if h else {}


# no name: error at the form, the choice kept, nothing saved
r = post("/grupa/zivotinja/status", {"id": "L1", "status": "closed", "nazad": CARD})
check("status without name -> 400 at the form", r.status_code == 400 and "Upišite svoje ime." in r.text
      and '<option value="closed" selected>' in r.text, f"{r.status_code} {r.text[:200]}")
check("status without name: not saved", gr.animal_records("volonteri", "L1")["status"] == "searching"
      and all(h["what"] != "status" for h in gr.history("volonteri", animal="L1")))

# with a name: saved, the name kept in a cookie for /grupa only
ses = requests.Session()
ses.auth = A1
r = post("/grupa/zivotinja/status", {"id": "L1", "status": "closed", "who": "Ana", "nazad": CARD}, session=ses)
cookie = r.headers.get("set-cookie", "")
check("status saved -> 303 to the card", saved_to(r, CARD + "&sacuvano=status#status"), f"{r.status_code} {r.headers}")
check("name cookie: a year, /grupa, Strict, HttpOnly", "grupa_ime=Ana" in cookie and "Path=/grupa" in cookie
      and "Max-Age=31536000" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")
      and "HttpOnly" in cookie, cookie)
check("status: history with the name", gr.animal_records("volonteri", "L1")["status"] == "closed"
      and last(animal="L1") | {"at": 0} == {"what": "status", "old": "searching", "new": "closed", "who": "Ana",
                                              "at": 0, "animal": "L1", "seeker": None, "showing": None},
      str(last(animal="L1")))
page = ses.get(f"{SITE}{CARD}&sacuvano=status").text
check("card: saved, status, you are Ana", "✓ Sačuvano" in page and "Zatvoreno" in page and "Vi: Ana" in page
      and 'name="who"' not in page)
hist = page.split('id="istorija"', 1)[-1]
check("card: history shown", "Traži se → Zatvoreno" in hist and "Ana" in hist and "Učitano</b>: Izgubljen" in hist,
      hist[:800])
r = post("/grupa/zivotinja/status", {"id": "L1", "status": "closed", "nazad": "https://evil.example/x"}, session=ses)
check("nazad to another site ignored", r.headers.get("location", "").startswith(CARD + "&"), r.headers.get("location"))
r = post("/grupa/zivotinja/status", {"id": "L1", "status": "nonsense", "nazad": CARD}, session=ses)
check("bad status -> 400", r.status_code == 400 and "Nije sačuvano" in r.text)

# a person searching, added on the lost animal's card: linked at once; contacts as links; text escaped
EVIL = "<script>alert(1)</script>"
r = post("/grupa/osoba/nova", {"animal": "L1", "name": "Marko " + EVIL, "phone": "+381 64 123-4567",
                               "telegram": "@marko_pas", "note": "zvao <b>2x</b>", "kljuc": "new", "nazad": CARD},
         session=ses)
check("new seeker from the card -> 303 back", saved_to(r, CARD + "&sacuvano=new#new"), f"{r.status_code} {r.text[:300]}")
rec = gr.animal_records("volonteri", "L1")
marko = rec["seekers"][0]["id"] if rec["seekers"] else 0
check("new seeker linked", len(rec["seekers"]) == 1 and rec["seekers"][0]["created_by"] == "Ana")
page = ses.get(f"{SITE}{CARD}").text
check("card: seeker escaped", "Marko &lt;script&gt;alert(1)&lt;/script&gt;" in page and EVIL not in page)
check("card: tel link digits only", 'href="tel:+381641234567"' in page)
check("card: telegram link", 'href="https://t.me/marko_pas"' in page)
page = ses.get(f"{SITE}/grupa/osoba?id={marko}").text
check("seeker card: note escaped", "zvao &lt;b&gt;2x&lt;/b&gt;" in page and "<b>2x</b>" not in page)
check("seeker card: looks for L1", 'href="/grupa/zivotinja?id=L1"' in page.split('id="zivotinje"', 1)[-1])
check("seeker: history created + link by Ana",
      [(h["what"], h["who"]) for h in gr.history("volonteri", seeker=marko)] == [("link", "Ana"), ("created", "Ana")])

# empty person: error at the form, the note kept
r = post("/grupa/osoba/nova", {"note": "samo beleška", "nazad": "/grupa/osoba/nova"}, session=ses)
check("empty seeker -> 400, note kept", r.status_code == 400 and "Upišite ime, telefon ili Telegram." in r.text
      and ">samo beleška</textarea>" in r.text, r.text[:300])
# a person without a name in the cookie: the error at the form, what was typed kept
r = post("/grupa/osoba/nova", {"name": "Jelena", "phone": "065 555 1234", "nazad": "/grupa/osoba/nova"})
check("new seeker without name -> 400, typed kept", r.status_code == 400 and "Upišite svoje ime." in r.text
      and 'value="065 555 1234"' in r.text and 'value="Jelena"' in r.text)
r = post("/grupa/osoba/nova", {"name": "Jelena", "phone": "065 555 1234", "telegram": "ne nik!",
                               "nazad": "/grupa/osoba/nova"}, session=ses)
loc = r.headers.get("location", "")
jelena = int(re.search(r"id=(\d+)", loc).group(1)) if re.search(r"id=(\d+)", loc) else 0
check("new seeker on its page -> its card", r.status_code == 303 and loc.startswith(f"/grupa/osoba?id={jelena}&"), loc)
page = ses.get(f"{SITE}/grupa/osoba?id={jelena}").text
check("telegram that is no nick: text, no link", "nenik!" in page and "t.me/nenik" not in page)

# search: by phone and by name; status filter
page = ses.get(f"{SITE}/grupa/ljudi", params={"q": "+381 65 555"}).text
check("search by phone", "Jelena" in page and "Marko" not in page, page[-800:])
page = ses.get(f"{SITE}/grupa/ljudi", params={"q": "marko"}).text
check("search by name", "Marko" in page and "Jelena" not in page)
page = ses.get(f"{SITE}/grupa/ljudi").text
check("seekers list", "Marko" in page and "Jelena" in page and "Ko traži (2)" in page)
page = ses.get(f"{SITE}{CARD}", params={"trazi": "065555"}).text
check("card: find a person to link", "Jelena" in page.split('id="link"', 1)[-1] and 'action="/grupa/veza#link"' in page)

# link from the card, edit, unlink on the seeker's card
r = post("/grupa/veza", {"seeker": jelena, "animal": "L1", "nazad": CARD}, session=ses)
check("link -> 303", saved_to(r, CARD) and len(gr.animal_records("volonteri", "L1")["seekers"]) == 2)
r = post("/grupa/osoba", {"id": jelena, "name": "J" * 81, "phone": "065 555 1234", "telegram": "", "note": "x",
                          "status": "searching", "nazad": f"/grupa/osoba?id={jelena}"}, session=ses)
check("too long -> 400, typed kept", r.status_code == 400 and "Predugačko" in r.text and "J" * 81 in r.text)
r = post("/grupa/osoba", {"id": jelena, "name": "Jelena P.", "phone": "065 555 1234", "telegram": "", "note": "",
                          "status": "stopped", "nazad": f"/grupa/osoba?id={jelena}"}, session=ses)
check("seeker edit -> 303", saved_to(r, f"/grupa/osoba?id={jelena}&sacuvano=seeker"))
got = [(h["what"], h["old"], h["new"], h["who"]) for h in gr.history("volonteri", seeker=jelena)[:3]]
check("seeker edit: history per field", sorted(got) == [("name", "Jelena", "Jelena P.", "Ana"),
                                                       ("status", "searching", "stopped", "Ana"),
                                                       ("telegram", "nenik!", None, "Ana")], str(got))
check("status filter", "Jelena" in ses.get(f"{SITE}/grupa/ljudi?status=stopped").text
      and "Jelena" not in ses.get(f"{SITE}/grupa/ljudi?status=searching").text)
r = post("/grupa/veza", {"seeker": jelena, "animal": "#F1", "nazad": f"/grupa/osoba?id={jelena}"}, session=ses)
check("link a found one -> 400 at the form", r.status_code == 400 and "Traže se" in r.text.split('id="link"')[-1])
r = post("/grupa/veza/ukloni", {"seeker": jelena, "animal": "L1", "kljuc": "unlink-L1",
                                "nazad": f"/grupa/osoba?id={jelena}"}, session=ses)
check("unlink -> 303", saved_to(r, f"/grupa/osoba?id={jelena}") and
      [s["id"] for s in gr.animal_records("volonteri", "L1")["seekers"]] == [marko])

# shown: from a similar one on the lost animal's card
show = {"found": "F1", "lost": "L1", "seeker": marko, "result": "maybe", "note": "rekao " + EVIL, "kljuc": "show-F1",
        "nazad": CARD}
r = post("/grupa/pokaz", {k: v for k, v in show.items() if k != "result"}, session=ses)
check("showing without result -> 400, note kept", r.status_code == 400 and "Izaberite: nije on" in r.text
      and "rekao &lt;script&gt;" in r.text)
r = post("/grupa/pokaz", show, session=ses)
check("showing -> 303 to the similar one", saved_to(r, CARD + "&sacuvano=show-F1#show-F1"))
w = gr.animal_records("volonteri", "F1")["showings"]
wid = w[0]["id"] if w else 0
check("showing saved", len(w) == 1 and w[0]["result"] == "maybe" and w[0]["who"] == "Ana" and w[0]["lost"] == "L1")
page = ses.get(f"{SITE}{CARD}").text
check("lost card: shown under the similar one", "Pokazano: Marko" in page.split('id="show-F1"')[-1][:600])
check("lost card: note escaped", "rekao &lt;script&gt;" in page and EVIL not in page)
page = ses.get(f"{SITE}/grupa/zivotinja?id=F1").text
check("found card: to whom", "Marko" in page.split('id="pokazano"')[-1] and "Možda" in page.split('id="pokazano"')[-1])
check("no button before 'yes'", 'action="/grupa/pokaz/vracen#' not in page)

# "it is the one": the button appears; one POST marks the lost, the found and the person
r = post("/grupa/pokaz/izmena", {"id": wid, "result": "yes", "note": "to je on", "kljuc": f"w-{wid}",
                                 "nazad": "/grupa/zivotinja?id=F1"}, session=ses)
check("showing edit -> 303", saved_to(r, f"/grupa/zivotinja?id=F1&sacuvano=w-{wid}#w-{wid}"))
check("showing edit: history", sorted((h["what"], h["new"], h["who"]) for h in gr.history("volonteri", showing=wid)[:2])
      == [("note", "to je on", "Ana"), ("result", "yes", "Ana")])
page = ses.get(f"{SITE}/grupa/zivotinja?id=F1").text
check("button after 'yes'", 'action="/grupa/pokaz/vracen#' in page
      and "#L1 — Pronađen, #F1 — Vraćen vlasniku, Marko" in page, page.split('id="pokazano"')[-1][:1500])
r = post("/grupa/pokaz/vracen", {"id": wid, "kljuc": f"r-{wid}", "nazad": "/grupa/zivotinja?id=F1"})
check("button without name -> 400", r.status_code == 400 and "Upišite svoje ime." in r.text)
r = post("/grupa/pokaz/vracen", {"id": wid, "kljuc": f"r-{wid}", "nazad": "/grupa/zivotinja?id=F1"}, session=ses)
check("button -> 303", saved_to(r, "/grupa/zivotinja?id=F1"))
check("button: all three", gr.animal_records("volonteri", "L1")["status"] == "found"
      and gr.animal_records("volonteri", "F1")["status"] == "returned"
      and gr.get_seeker("volonteri", marko)["status"] == "found")
check("button: history by Ana", last(animal="F1").get("new") == "returned" and last(animal="F1").get("who") == "Ana"
      and last(seeker=marko).get("new") == "found")
check("button gone", 'action="/grupa/pokaz/vracen#' not in ses.get(f"{SITE}/grupa/zivotinja?id=F1").text)

# shown by id on the seeker's card
J = f"/grupa/osoba?id={jelena}"
r = post("/grupa/pokaz", {"seeker": jelena, "found": "L2", "result": "no", "nazad": J}, session=ses)
check("show a lost one -> 400", r.status_code == 400 and "Nađeni" in r.text.split('id="show"')[-1])
r = post("/grupa/pokaz", {"seeker": jelena, "found": "nope", "result": "no", "nazad": J}, session=ses)
check("show a missing one -> 400", r.status_code == 400 and "Toga nema u vašoj grupi." in r.text)
r = post("/grupa/pokaz", {"seeker": jelena, "found": " #F2 ", "result": "no", "nazad": J}, session=ses)
check("show by id -> 303", saved_to(r, J + "&sacuvano=show") and
      gr.get_seeker("volonteri", jelena)["showings"][0]["animal"] == "F2")
page = ses.get(f"{SITE}{J}").text
check("seeker card: the showing", "#F2" in page.split('id="pokazano"')[-1] and "Nije on" in page)
check("seeker card: history", "Prestao/la da traži" in page.split('id="istorija"')[-1])

# the name page; the cookie's name is used when the field is not there
r = post("/grupa/ime", {"who": " ", "dalje": "/grupa/ljudi"}, session=ses)
check("name empty -> 400", r.status_code == 400 and "Upišite svoje ime." in r.text)
r = post("/grupa/ime", {"who": "Ivana", "dalje": "/grupa/ljudi"}, session=ses)
check("name -> back", saved_to(r, "/grupa/ljudi?sacuvano=who") and "grupa_ime=Ivana" in r.headers.get("set-cookie", ""))
r = post("/grupa/ime", {"who": "Ivana", "dalje": "//evil.example"}, session=ses)
check("name: no way out", r.headers.get("location", "").startswith("/grupa?"), r.headers.get("location"))
post("/grupa/zivotinja/status", {"id": "L2", "status": "dead", "nazad": "/grupa/zivotinja?id=L2"}, session=ses)
check("cookie name in the history", last(animal="L2").get("who") == "Ivana")
page = ses.get(f"{SITE}/grupa/ime", params={"nazad": "/grupa/ljudi"}).text
check("name page: name kept", 'value="Ivana"' in page)

# shown from the found animal's card: to a person searching for a similar lost one; a lost one nobody searches for
# yet points to its card
F2 = "/grupa/zivotinja?id=F2"
page = ses.get(f"{SITE}{F2}").text
sec = page.split('id="show-L1"', 1)[-1][:3000]
check("found card: 'we showed it' at a similar lost one", 'action="/grupa/pokaz#show-L1"' in sec
      and 'name="found" value="F2"' in sec and 'name="lost" value="L1"' in sec and f'value="{marko}"' in sec, sec[:600])
check("found card: lost one without people -> its card",
      'href="/grupa/zivotinja?id=L2#trazi"' in page.split('id="show-L2"', 1)[-1][:1500])
r = post("/grupa/pokaz", {"found": "F2", "lost": "L1", "seeker": marko, "result": "no", "kljuc": "show-L1",
                          "nazad": F2}, session=ses)
check("showing from the found card -> 303 back", saved_to(r, F2 + "&sacuvano=show-L1#show-L1"), r.headers.get("location"))
w = [x for x in gr.get_seeker("volonteri", marko)["showings"] if x["animal"] == "F2"]
check("showing from the found card saved", len(w) == 1 and w[0]["lost"] == "L1" and w[0]["result"] == "no"
      and w[0]["who"] == "Ivana", str(w))
check("found card: shown under the lost one",
      "Pokazano: Marko" in ses.get(f"{SITE}{F2}").text.split('id="show-L1"', 1)[-1][:600])

# a new person whose phone is already recorded: a warning with that person (open, link here), nothing saved,
# what was typed kept; "add anyway" saves a second one
L2C = "/grupa/zivotinja?id=L2"
before = gr.list_seekers("volonteri", limit=1)[1]
r = post("/grupa/osoba/nova", {"animal": "L2", "name": "Jeca", "phone": "+381 65 555-1234", "kljuc": "new",
                               "nazad": L2C}, session=ses)
part = r.text.split('id="new"', 1)[-1]
check("same phone -> 400, warning with the person", r.status_code == 400 and "Ovaj broj telefona je već upisan" in part
      and f'href="/grupa/osoba?id={jelena}"' in part, r.text[:300])
check("same phone: link that person here", f'name="seeker" value="{jelena}"' in part
      and 'name="animal" value="L2"' in part)
check("same phone: typed kept, add anyway", 'value="Jeca"' in part and 'name="dupl" value="1"' in part
      and "Ipak dodaj novu osobu" in part)
check("same phone: nothing saved", gr.list_seekers("volonteri", limit=1)[1] == before)
r = post("/grupa/osoba/nova", {"animal": "L2", "name": "Jeca", "phone": "+381 65 555-1234", "dupl": "1",
                               "kljuc": "new", "nazad": L2C}, session=ses)
check("add anyway -> 303, a second person", saved_to(r, L2C) and gr.list_seekers("volonteri", limit=1)[1] == before + 1)
r = post("/grupa/osoba/nova", {"name": "Neko", "phone": "063 1", "nazad": "/grupa/osoba/nova"}, session=ses)
check("short phone: no warning", r.status_code == 303)
check("same_phone: digits only, another group not", gr.same_phone("drugi", "065 555 1234") == []
      and len(gr.same_phone("volonteri", "0655551234")) == 2)

# the Pairs tab again: L2 searched for again (Jeca looks for it), "we showed it" from the tab moves the pair down;
# a found animal returned to its owner (F1) is nobody's pair any more
post("/grupa/zivotinja/status", {"id": "L2", "status": "searching", "nazad": L2C}, session=ses)
page = ses.get(f"{SITE}/grupa/parovi").text
key = group_web._pair_key("L2", "F2")
part = page.split(f'id="{key}"', 1)[-1][:4000]
check("pairs: L2-F2 with its person", f'id="{key}"' in page and "Jeca" in part and 'name="lost" value="L2"' in part
      and 'name="found" value="F2"' in part, page[-1500:])
check("pairs: returned F1 left out", not re.search(r'id=F1"', page.split('id="novi"', 1)[-1]))
jeca = [x for x in gr.animal_records("volonteri", "L2")["seekers"] if x["name"] == "Jeca"][0]["id"]
r = post("/grupa/pokaz", {"found": "F2", "lost": "L2", "seeker": jeca, "result": "maybe", "kljuc": key,
                          "nazad": "/grupa/parovi"}, session=ses)
check("pairs: showed -> 303 back to the tab", saved_to(r, f"/grupa/parovi?sacuvano={key}#{key}"), r.headers.get("location"))
page = ses.get(f"{SITE}/grupa/parovi?sacuvano={key}").text
done = page.split('id="pokazani"', 1)[-1]
check("pairs: now under 'already shown'", 'id="pokazani"' in page and f'id="{key}"' in done and "Možda" in done
      and "✓ Sačuvano" in done)
r = post("/grupa/pokaz", {"found": "F2", "lost": "L2", "seeker": jeca, "kljuc": key, "nazad": "/grupa/parovi"},
         session=ses)
check("pairs: error at the pair on the tab", r.status_code == 400 and "Izaberite: nije on" in r.text.split(f'id="{key}"')[-1])

# a found animal: where it is now and the volunteer's contact, both optional, in the status form; not for a lost one
r = post("/grupa/zivotinja/status", {"id": "F2", "status": "foster", "place": "Kod Ane, Barič",
                                     "keeper": "Ana 064 555 0000", "nazad": F2}, session=ses)
check("place: saved -> 303", saved_to(r, F2 + "&sacuvano=status"), f"{r.status_code} {r.text[:200]}")
page = ses.get(f"{SITE}{F2}").text
check("place: shown, contact callable", "🏠 Gde je sada: Kod Ane, Barič" in page and "Ana 064 555 0000" in page
      and 'href="tel:0645550000"' in page)
got = {h["what"]: (h["new"], h["who"]) for h in gr.history("volonteri", animal="F2")[:3]}
check("place: history", got.get("place") == ("Kod Ane, Barič", "Ivana") and got.get("keeper", ("",))[0] == "Ana 064 555 0000"
      and got.get("status", ("",))[0] == "foster", str(got))
r = post("/grupa/zivotinja/status", {"id": "F2", "status": "shelter", "nazad": F2}, session=ses)
check("place: status alone keeps it", saved_to(r, F2) and "Kod Ane, Barič" in ses.get(f"{SITE}{F2}").text)
r = post("/grupa/zivotinja/status", {"id": "F2", "status": "shelter", "place": "x" * 201, "keeper": "", "nazad": F2},
         session=ses)
check("place: too long -> 400, typed kept", r.status_code == 400 and "Predugačko" in r.text and "x" * 201 in r.text)
check("place: nothing saved on error", "Kod Ane, Barič" in ses.get(f"{SITE}{F2}").text)
check("place: not on a lost card", 'name="place"' not in ses.get(f"{SITE}{L2C}").text)
r = post("/grupa/zivotinja/status", {"id": "L2", "status": "searching", "place": "negde", "nazad": L2C}, session=ses)
check("place on a lost one -> 400", r.status_code == 400)
check("pairs: where the found one is", "🏠 Kod Ane, Barič" in ses.get(f"{SITE}/grupa/parovi").text)
r = post("/grupa/zivotinja/status", {"id": "F2", "status": "shelter", "place": "", "keeper": "", "nazad": F2},
         session=ses)
check("place: cleared", saved_to(r, F2) and "🏠" not in ses.get(f"{SITE}{F2}").text.split("<h2", 1)[0])

# another group: our records are 404 to it; a POST from another site is refused
was = (gr.animal_records("volonteri", "L1")["status"], gr.get_seeker("volonteri", marko)["name"])
for path, data in (("/grupa/zivotinja/status", {"id": "L1", "status": "closed", "who": "X"}),
                   ("/grupa/osoba", {"id": marko, "name": "X", "status": "stopped", "who": "X"}),
                   ("/grupa/osoba/nova", {"animal": "L1", "name": "X", "who": "X"}),
                   ("/grupa/veza/ukloni", {"seeker": marko, "animal": "L1", "who": "X"}),
                   ("/grupa/pokaz/izmena", {"id": wid, "result": "no", "who": "X"}),
                   ("/grupa/pokaz/vracen", {"id": wid, "who": "X"})):
    check(f"drugi: POST {path} -> 404", post(path, data, auth=A2).status_code == 404)
r = post("/grupa/veza", {"seeker": marko, "animal": "X1", "who": "X", "nazad": "/grupa"}, auth=A2)
check("drugi: link our seeker -> refused", r.status_code in (400, 404) and "X1" not in
      str(gr.get_seeker("volonteri", marko)["animals"]))
check("drugi: our seeker card -> 404", get(f"/grupa/osoba?id={marko}", auth=A2).status_code == 404)
check("drugi: our people not listed", "Marko" not in get("/grupa/ljudi", auth=A2).text)
r = post("/grupa/zivotinja/status", {"id": "L1", "status": "closed", "who": "X"}, headers={"Sec-Fetch-Site": "cross-site"})
check("cross-site POST -> 403", r.status_code == 403)
check("nothing changed by them", was == (gr.animal_records("volonteri", "L1")["status"],
                                         gr.get_seeker("volonteri", marko)["name"]))

# three languages on the new pages
for lang, word in (("en", "Who is searching for it"), ("ru", "Кто его ищет")):
    for path in (f"{CARD}&lang={lang}", f"/grupa/osoba?id={marko}&lang={lang}", f"/grupa/ljudi?lang={lang}",
                 f"/grupa/osoba/nova?lang={lang}", f"/grupa/ime?lang={lang}"):
        page = ses.get(f"{SITE}{path}").text
        if path.startswith(CARD):
            check(f"{lang} card: forms", word in page)
        left = serbian_left(re.sub(r"Crni pas|Barič, centar|rekao|to je on|zvao|Jelena|Marko|Jeca|Neko", "", page))
        check(f"{lang} {path}: no Serbian", not left, str(left))

# the guide: open without the password, three languages, its screenshots there, no group name or password in it
for lang in ("sr", "en", "ru"):
    r = get(f"/grupa/pomoc?lang={lang}", auth=None)
    page = r.text
    imgs = re.findall(r'src="/static/(grupa/[a-z-]+\.jpg)"', page)
    check(f"guide {lang}: open, private, noindex", r.ok and private(r) and "noindex" in page, f"{r.status_code}")
    check(f"guide {lang}: its own screenshots", len(imgs) >= 8 and all(i.startswith(f"grupa/{lang}-") for i in imgs)
          and all(os.path.exists(os.path.join(os.path.dirname(__file__), "..", "app", "static", i)) for i in imgs),
          str(imgs))
    check(f"guide {lang}: no group, no password", "volonteri" not in page and A1[1] not in page)
check("guide linked from /grupa", 'href="/grupa/pomoc"' in ses.get(f"{SITE}/grupa").text)

# a post from elsewhere (PUT with "post"): its card has the link and says why there is no photo
put("P1", "found", [pic(d0, 3)], post="true", link="https://www.instagram.com/p/AbC123/")
page = get("/grupa/zivotinja?id=P1&lang=sr").text
check("post: link, no photo, why", 'href="https://www.instagram.com/p/AbC123/"' in page and "/grupa/foto?id=P1" not in page
      and "objava sa drugog mesta" in page and "pre nego što je sajt" not in page, page[:300])
check("post: photo -> 404", get("/grupa/foto?id=P1&n=1").status_code == 404)
check("card of an old record: the old text", "pre nego što je sajt" in get("/grupa/zivotinja?id=OLD&lang=sr").text)
check("list with a post", "#P1" in get("/grupa?kind=found").text)
check("pairs with a post", "#P1" in get("/grupa/parovi").text)

# 8. wrong passwords: a request without one does not count, the 6th try gets 429 even with the right password;
# /admin has a counter of its own
for _ in range(3):
    get("/grupa", auth=None)
for i in range(config.ADMIN_MAX_FAILS):
    check(f"wrong {i + 1} -> 401", get("/grupa", auth=("volonteri", f"wrong-{i}" * 3)).status_code == 401)
r = get("/grupa")
check("locked -> 429", r.status_code == 429 and r.headers.get("retry-after"), f"{r.status_code} {r.headers}")
check("locked: photo too", get("/grupa/foto?id=L1&n=1").status_code == 429)
check("/admin not locked", requests.get(f"{SITE}/admin", auth=("admin", "group-test")).ok)

print(f"{n - len(fails)} of {n} checks passed")
server.should_exit = True
sys.exit(1 if fails else 0)
