"""The form in a real browser at phone width (Playwright): hints, previews, submit, the link kept on the phone.

python tests/ui_test.py URL [CAT_DIR]     CAT_DIR: sub-folders per cat (default eval/data/cats)
Creates one report on that server: run it against a local server (tests/serve_local.sh), not the live site.
Browser: Google Chrome (channel "chrome"), or CHROME=/path/to/browser; screenshots go to the temp folder.
"""
import os
import re
import sys
import tempfile

import requests
from playwright.sync_api import sync_playwright

B = sys.argv[1].rstrip("/")
ROOT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(__file__), "..", "eval", "data", "cats")
SHOTS = tempfile.gettempdir()
cat = sorted(d for d in os.listdir(ROOT) if not d.startswith("."))[0]
f = [os.path.join(ROOT, cat, x) for x in sorted(os.listdir(os.path.join(ROOT, cat)))[:2]]

# The server keeps the entered values on error (here: no consent)
r = requests.post(B + "/nova", data={"kind": "lost", "species": "cat", "area": "Barič, centar", "contact_phone": "0601234567",
                                     "description": "siva mačka"}, files=[("photos", ("a.jpg", open(f[0], "rb"), "image/jpeg"))])
assert r.status_code == 400 and "Barič, centar" in r.text and "siva mačka" in r.text and "saglasnost" in r.text, "values not kept"
print("server keeps entered values on error: ok")

with sync_playwright() as p:
    chrome = os.environ.get("CHROME")
    b = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"]) if chrome else p.chromium.launch(channel="chrome")
    pg = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    pg.on("dialog", lambda d: d.dismiss())
    pg.goto(B + "/nova?kind=lost"); pg.wait_for_timeout(400)
    pg.screenshot(path=os.path.join(SHOTS, "ui_form_top.png"))
    pg.click("#submit"); pg.wait_for_timeout(300)
    msg = pg.inner_text("#client-err")
    assert msg.strip(), "no message on empty submit"
    print("empty submit message:", msg)
    pg.check("input[name=species][value=cat]", force=True)
    pg.set_input_files("#photos", f); pg.wait_for_timeout(300)
    n = pg.locator("#previews img").count()
    assert n == len(f), f"previews: {n}"
    print("previews:", n)
    pg.fill("#area", "Barič, kod škole"); pg.fill("#phone", "0601234567")
    pg.click("#submit"); pg.wait_for_timeout(300)
    msg = pg.inner_text("#client-err")
    assert msg.strip(), "no message without consent"
    print("no consent message:", msg)
    pg.check("#consent"); pg.click("#submit")
    pg.wait_for_url(re.compile(r".*/r/.*"), timeout=60000)
    for _ in range(60):
        if pg.locator(".wait").count() == 0:
            break
        pg.wait_for_timeout(2000); pg.reload()
    pg.goto(pg.url.split("#")[0] + ("" if "nova=1" in pg.url else "?nova=1"))
    pg.wait_for_timeout(500); pg.screenshot(path=os.path.join(SHOTS, "ui_success.png"), full_page=True)
    stored = pg.evaluate("localStorage.getItem('pf_reports')")
    assert stored, "link not saved on the phone"
    print("saved on phone: ok")
    pg.goto(B + "/"); pg.wait_for_timeout(500)
    assert pg.locator("#mine").is_visible(), 'home does not show "Vaše prijave"'
    print('home shows "Vaše prijave": ok')
    pg.screenshot(path=os.path.join(SHOTS, "ui_home.png"))
    b.close()
print("ALL UI CHECKS PASSED")
