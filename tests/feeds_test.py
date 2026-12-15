"""Sites read automatically (feeds.py), end to end in one process, with a fake site; optionally the real one.

DATA_DIR=/tmp/x .venv/bin/python tests/feeds_test.py DOG_DIR [--live N]
DOG_DIR holds sub-folders per individual dog (as for e2e_test.py, e.g. eval/data/mpdd). Starts its own server on
port 8791 with a fresh data folder; nothing is sent to Telegram. --live N then reads the first N items of the real
Nestale šape (network) and checks that they arrive with no picture kept.
"""
import io
import os
import sys
import threading
import time

ROOT = os.path.abspath(sys.argv[1])
LIVE = int(sys.argv[sys.argv.index("--live") + 1]) if "--live" in sys.argv else 0
assert os.environ.get("DATA_DIR"), "set DATA_DIR to an empty scratch folder"
os.environ.update(ADMIN_PASSWORD="feeds-test", ADMIN_TG_CHAT_IDS="111", TELEGRAM_BOT_TOKEN="", FEEDS="",
                  BASE_URL="http://127.0.0.1:8791", MID_SCORE="0")
os.makedirs(os.path.join(os.environ["DATA_DIR"], "photos"), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import requests
import uvicorn
from PIL import Image

import config
import db
import feeds
import imaging
import main  # noqa: F401  (the app)
import notify
import posts

def _die(t, v, tb):  # a failed check ends the test: the model and server threads would keep it alive
    import traceback
    traceback.print_exception(t, v, tb)
    os._exit(1)


sys.excepthook = _die
sent, admin = [], []
notify.send_telegram = lambda chat, text: sent.append((chat, text))
notify.admin = lambda key, **kw: admin.append(key)

server = uvicorn.Server(uvicorn.Config(main.app, port=8791, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
BASE = "http://127.0.0.1:8791"
for _ in range(300):
    try:
        if requests.get(BASE + "/health").ok:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)
s = requests.Session()

pic = lambda d, i: os.path.join(ROOT, d, sorted(os.listdir(os.path.join(ROOT, d)))[i])
seen = lambda d: all(imaging.find_animal(Image.open(pic(d, i)).convert("RGB"), "dog")[1] for i in range(2))
dogs = [d for d in sorted(os.listdir(ROOT)) if len(os.listdir(os.path.join(ROOT, d))) >= 3]
A, B, C, D = [d for d in dogs if seen(d)][:4]
blank = io.BytesIO()
Image.new("RGB", (600, 400), (120, 130, 140)).save(blank, "JPEG")


class Fake:
    label = "Fake site"

    def __init__(self):
        self.list, self.pics, self.fetched = [], {}, []

    def items(self):
        return list(self.list)

    def url(self, ext_id):
        return f"https://fake.example/#{ext_id}"

    def photo(self, ext_id):
        self.fetched.append(ext_id)
        return self.pics[ext_id]


fake = feeds.FEEDS["fake"] = Fake()
now = time.time()


def item(ext_id, kind, path=None, place="", name="", age=0.0):
    fake.pics[ext_id] = open(path, "rb").read() if path else blank.getvalue()
    return feeds.Item(ext_id, kind, now - age, place, name)


def post_of(ext_id):
    with db.tx() as c:
        return c.execute("SELECT * FROM posts WHERE url=?", (fake.url(ext_id),)).fetchone()


def state(ext_id):
    with db.tx() as c:
        r = c.execute("SELECT state FROM feed_items WHERE source='fake' AND ext_id=?", (ext_id,)).fetchone()
        return r["state"] if r else None


# 1) an owner reports dog A lost on the site, with Telegram on
up = [("photos", ("a.jpg", open(pic(A, 0), "rb").read(), "image/jpeg"))]
r = s.post(f"{BASE}/nova", data={"kind": "lost", "species": "dog", "area": "Barič", "contact_phone": "+381621234567",
                                 "consent": "1"}, files=up, allow_redirects=False)
assert r.status_code == 303, r.text[:300]
token = r.headers["location"].split("/r/")[1].split("?")[0]
for _ in range(240):
    if 'class="wait"' not in s.get(f"{BASE}/r/{token}").text:
        break
    time.sleep(0.5)
with db.tx() as c:
    rid = c.execute("SELECT id FROM reports WHERE token=?", (token,)).fetchone()["id"]
    c.execute("UPDATE reports SET tg_chat_id=333 WHERE id=?", (rid,))

# 2) the site lists: A found (street and name given), B lost, one back home, a picture with no dog, an old one
fake.list = [item("a1", "found", pic(A, 1), "Mislođin/Barič, Dragomira 30", "Rex"),
             item("b1", "lost", pic(B, 0), "negde u polju"),
             item("h1", None, pic(C, 0)),
             item("n1", "lost"),
             item("o1", "lost", pic(C, 1), age=(config.POST_DAYS + 1) * 86400)]
n = feeds.poll("fake")
assert n == {"new": 3, "removed": 0, "changed": 0}, n
assert sorted(fake.fetched) == ["a1", "b1", "n1"], fake.fetched
pa, pb = post_of("a1"), post_of("b1")
assert pa and pa["kind"] == "found" and pa["species"] == "dog" and pa["source"] == "Fake site", pa and dict(pa)
assert pa["area"] == "Mislođin" and pa["hint"] == "Rex", dict(pa)   # the settlement only, never the street
assert pb["area"] is None and post_of("n1") is None
assert [state(x) for x in ("a1", "b1", "h1", "n1", "o1")] == ["open", "open", "home", "no_animal", "old"]
assert not os.listdir(config.POST_DIR) if os.path.isdir(config.POST_DIR) else True, "a picture was kept"
assert any(c == 333 for c, _ in sent), "the owner of the look-alike report was not told"

# 3) the owner's page shows it: the link out and the name to search for, no picture
page = s.get(f"{BASE}/r/{token}?lang=en").text
assert "https://fake.example/#a1" in page and "search for: Rex" in page and "/x/" not in page, page[-3000:]
adm = requests.get(f"{BASE}/admin", auth=("a", "feeds-test")).text
assert f'id="p{pa["id"]}"' in adm and "/admin/x/" not in adm

# 4) the next poll fetches nothing again
fake.fetched.clear()
assert feeds.poll("fake") == {"new": 0, "removed": 0, "changed": 0} and not fake.fetched

# 5) on the site: A becomes lost, B is back home, the item with no dog is deleted
fake.list = [item("a1", "lost", pic(A, 1)), item("b1", None, pic(B, 0)), item("h1", None, pic(C, 0)),
             item("o1", "lost", pic(C, 1), age=(config.POST_DAYS + 1) * 86400)]
n = feeds.poll("fake")
assert n == {"new": 0, "removed": 2, "changed": 1}, n
assert post_of("a1")["kind"] == "lost" and post_of("b1") is None and state("b1") == "home" and state("n1") is None

# 6) an admin deletes A's post: the next poll does not bring it back
assert requests.post(f"{BASE}/admin/post/{pa['id']}/obrisi", auth=("a", "feeds-test"),
                     headers={"Origin": BASE}, allow_redirects=False).status_code == 303
fake.fetched.clear()
feeds.poll("fake")
assert post_of("a1") is None and not fake.fetched

# 7) a new item is shown as a link only: no cut-out, no picture on disk
fake.list.append(item("d1", "found", pic(D, 0)))
feeds.poll("fake")
pd = post_of("d1")["id"]  # db.tx() does not nest
with db.tx() as c:
    ph = c.execute("SELECT id FROM post_photos WHERE post_id=?", (pd,)).fetchone()["id"]
post_dir = os.path.join(os.environ["DATA_DIR"], "posts")
assert not (os.path.isdir(post_dir) and os.listdir(post_dir)), "a picture of a post was saved"
assert s.get(f"{BASE}/x/{ph}.jpg").status_code == 404

# 8) the item is deleted on the site: its post goes
fake.list = [item("h1", None)]
n = feeds.poll("fake")
assert post_of("d1") is None and n["removed"] >= 1, n
print("feeds: all checks passed")

# 9) the real Nestale šape: the first N items arrive, no picture is kept
if LIVE:
    real = feeds.FEEDS["nestale"]
    got = real.items()
    print(f"live: {len(got)} items, kinds {sorted({str(i.kind) for i in got})}")
    real.items = lambda: got[:LIVE]
    t = time.time()
    n = feeds.poll("nestale")
    with db.tx() as c:
        st = dict(c.execute("SELECT state, COUNT(*) FROM feed_items WHERE source='nestale' GROUP BY state").fetchall())
        rows = c.execute("SELECT species, kind, area, hint FROM posts WHERE source='Nestale šape'").fetchall()
    print(f"live: {n} in {time.time() - t:.0f} s, states {st}")
    print("live: species", sorted({r["species"] for r in rows}), "areas", sorted({str(r["area"]) for r in rows}))
    assert rows and not (os.listdir(config.POST_DIR) if os.path.isdir(config.POST_DIR) else [])
    print("live: ok")

if os.environ.get("KEEP"):
    print(f"{BASE}/r/{token}", flush=True)
    time.sleep(int(os.environ["KEEP"]))
server.should_exit = True
os._exit(0)
