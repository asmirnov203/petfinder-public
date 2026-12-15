# Screenshots for /grupa/pomoc (the volunteers' guide) in sr/en/ru: app/static/grupa/{lang}-{name}.jpg. Phone-sized.
# Made-up data only. See README.md in this folder for how to run it.
import re
import sys

import requests
from playwright.sync_api import sync_playwright

B = "http://127.0.0.1:8770"
W = sys.argv[1].rstrip("/") + "/"          # folder with the dog photos (README.md)
OUT = "app/static/grupa/"
KEY = "local-group-key-for-tests-only-0000"  # pragma: allowlist secret (serve_local.py's test key)
WEB = ("volonteri", "local-group-test")      # pragma: allowlist secret (serve_local.py's test password)
LANGS = ("sr", "en", "ru")


def put(ext, kind, photos, **fields):
    files = [("photo", (p, open(W + p, "rb").read(), "image/jpeg" if p.endswith(".jpg") else "image/png"))
             for p in photos]
    r = requests.put(f"{B}/api/v1/animals/{ext}", headers={"Authorization": f"Bearer {KEY}"},
                     data={"kind": kind, "species": "dog", **fields}, files=files)
    assert r.ok, r.text
    return r.json()


def web_post(path, data):
    r = requests.post(B + path, data={**data, "who": "Ana"}, auth=WEB, allow_redirects=False)
    assert r.status_code == 303, (path, r.status_code, r.text[:300])
    return r.headers["location"]


# ---------------------------------------------------------------- made-up data
lost = put("101", "lost", ["mutt3.jpg"], area="Barič, Prvog maja", description="Žuta kuca, crvena ogrlica.",
           owner_name="Marko Petrović", owner_phone="+381 64 123 4567", owner_telegram="@marko_p")
marko = lost["seekers"][0]["id"]
put("102", "lost", ["dog-side.png"], area="Obrenovac")
put("201", "found", ["mutt1c.jpg", "mutt4.jpg"], area="Barič, kod škole", description="Druželjubiva, bez čipa.")
put("202", "found", ["dog-head.png"], area="Zabrežje")
web_post("/grupa/zivotinja/status", {"id": "201", "status": "foster", "place": "Privremeni smeštaj kod Ane, Barič",
                                      "keeper": "Ana 064 555 0000"})
web_post("/grupa/osoba/nova", {"name": "Jelena Jovanović", "phone": "065 555 1234", "telegram": "@jelena_j"})


def shoot(pg, lang, name, top=None, bottom=None, pad=8):
    """The viewport, or the page from the top of `top` to the bottom of `bottom` (CSS selectors)."""
    kw = dict(path=f"{OUT}{lang}-{name}.jpg", type="jpeg", quality=78)
    if not top:
        return pg.screenshot(**kw)
    y0 = pg.evaluate("s => document.querySelector(s).getBoundingClientRect().top + scrollY", top)
    y1 = pg.evaluate("s => document.querySelector(s).getBoundingClientRect().bottom + scrollY", bottom or top)
    pg.screenshot(full_page=True, clip={"x": 0, "y": max(0, y0 - pad), "width": 390, "height": y1 - y0 + 2 * pad},
                  **kw)


with sync_playwright() as p:
    br = p.chromium.launch(channel="chrome")

    def page(lang, name=None):
        ctx = br.new_context(viewport={"width": 390, "height": 760}, device_scale_factor=2, is_mobile=True,
                             has_touch=True, http_credentials={"username": WEB[0], "password": WEB[1]})
        ctx.add_cookies([{"name": "lang", "value": lang, "url": B}]
                        + ([{"name": "grupa_ime", "value": name, "url": B + "/grupa"}] if name else []))
        return ctx.new_page()

    for lang in LANGS:
        pg = page(lang)                       # first visit: no name yet
        pg.goto(B + "/grupa")
        shoot(pg, lang, "list", ".gtabs", "ul.glist")  # from the tabs: the heading names the group
        pg.goto(B + "/grupa/zivotinja?id=101")
        shoot(pg, lang, "status", "h1", "#status")
        pg.context.close()

        pg = page(lang, "Ana")
        pg.goto(B + "/grupa/zivotinja?id=101")
        pg.locator("#new summary").click()
        shoot(pg, lang, "seekers", "#trazi", "#new")
        pg.locator("#show-201 summary").click()
        pg.locator("#show-201 input[name=result][value=yes]").check()
        shoot(pg, lang, "showed", "#slicni", "#show-201")
        pg.goto(B + "/grupa/parovi")
        shoot(pg, lang, "pairs", "#novi", "li.gpair")
        pg.context.close()

    # "it is the one", recorded once for all languages
    web_post("/grupa/pokaz", {"seeker": marko, "found": "201", "lost": "101", "result": "yes",
                              "note": "Vlasnik je prepoznao ogrlicu.", "nazad": "/grupa/zivotinja?id=201"})

    for lang in LANGS:
        pg = page(lang, "Ana")
        pg.goto(B + "/grupa/zivotinja?id=201")
        shoot(pg, lang, "yes", "#pokazano", "li.gshow")
        pg.goto(B + "/grupa/ljudi")
        shoot(pg, lang, "people", ".gtabs", "ul.glist")
        pg.goto(f"{B}/grupa/osoba?id={marko}")
        shoot(pg, lang, "person")
        pg.goto(B + "/grupa/zivotinja?id=101")
        pg.locator(".ghist summary").click()
        shoot(pg, lang, "history", ".ghist")
        pg.goto(B + "/grupa/osoba/nova")
        pg.fill("input[name=name]", "Marko")
        pg.fill("input[name=phone]", "064 123 4567")
        pg.locator("#new button.btn").click()
        pg.wait_for_load_state()
        assert re.search(r'name="dupl"', pg.content()), "no duplicate warning"
        shoot(pg, lang, "dup", "#new")
        pg.context.close()
    br.close()
print("ok")
