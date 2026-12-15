# Screenshots for /o-sajtu in sr/en/ru: home, the form, a match, contacts after both say yes. Phone-sized.
import json, requests
from playwright.sync_api import sync_playwright
B = "http://localhost:8769"; OUT = "app/static/about/"
tok = json.load(open("/private/tmp/claude-501/s/283537286882/scratchpad/wm/tokens.json"))
LANGS = ("sr", "en", "ru")
def shoot(pg, name, lang, el=None):
    kw = dict(path=f"{OUT}{lang}-{name}.jpg", type="jpeg", quality=78)
    (pg.locator(el).first.screenshot(**kw) if el else pg.screenshot(**kw))
with sync_playwright() as p:
    br = p.chromium.launch(channel="chrome")
    def page(lang):
        ctx = br.new_context(viewport={"width": 390, "height": 760}, device_scale_factor=2, is_mobile=True, has_touch=True)
        ctx.add_cookies([{"name": "lang", "value": lang, "url": B}])
        return ctx.new_page()
    for lang in LANGS:
        pg = page(lang)
        pg.goto(B + "/"); shoot(pg, "home", lang)
        pg.goto(B + "/nova?kind=lost"); shoot(pg, "form", lang)
        pg.goto(f"{B}/r/{tok['lost']}"); shoot(pg, "match", lang, f"#m{tok['mid']}")
        pg.context.close()
    # both sides say yes: the numbers appear
    for t in (tok["lost"], tok["found"]):
        requests.post(f"{B}/r/{t}/odgovor", data={"match_id": tok["mid"], "value": "yes"})
    for lang in LANGS:
        pg = page(lang)
        pg.goto(f"{B}/r/{tok['lost']}"); shoot(pg, "contact", lang, f"#m{tok['mid']}")
        pg.context.close()
    br.close()
print("ok")
