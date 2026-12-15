"""Posts from elsewhere, end to end in one process: the bot (Telegram faked), the worker, the pages.

DATA_DIR=/tmp/x .venv/bin/python tests/posts_test.py DOG_DIR
DOG_DIR holds sub-folders per individual dog (as for e2e_test.py, e.g. eval/data/mpdd). Starts its own server on
port 8790 with a fresh data folder; nothing is sent to Telegram.
"""
import io
import os
import sys
import threading
import time

ROOT = os.path.abspath(sys.argv[1])
assert os.environ.get("DATA_DIR"), "set DATA_DIR to an empty scratch folder"
os.environ.update(ADMIN_PASSWORD="posts-test", ADMIN_TG_CHAT_IDS="111", VOLUNTEER_TG_CHAT_IDS="222",
                  TELEGRAM_BOT_TOKEN="", BASE_URL="http://127.0.0.1:8790",
                  MID_SCORE="0")  # every look-alike counts: the test is about the plumbing, not the model
os.makedirs(os.path.join(os.environ["DATA_DIR"], "photos"), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import requests
import uvicorn
from PIL import Image

import db
import main  # noqa: F401  (the app)
import notify
import telegram_bot

sent, calls, admin = [], [], []
notify.send_telegram = lambda chat, text: sent.append((chat, text))
notify.admin = lambda key, **kw: admin.append(key)


def fake_call(method, **params):
    calls.append((method, params))
    return {"ok": True, "result": {"file_path": params.get("file_id", "")}}


telegram_bot._call = fake_call
telegram_bot._download = lambda file_id: open(file_id, "rb").read()  # the "file id" is a local path here

server = uvicorn.Server(uvicorn.Config(main.app, port=8790, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
BASE = "http://127.0.0.1:8790"
for _ in range(300):
    try:
        if requests.get(BASE + "/health").ok:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)
s = requests.Session()

pic = lambda d, i: os.path.join(ROOT, d, sorted(os.listdir(os.path.join(ROOT, d)))[i])


def seen(d):  # the detector finds the dog on its first three photos (a photo without one is refused, see step 8)
    import imaging
    return all(imaging.find_animal(Image.open(pic(d, i)).convert("RGB"), "dog")[1] for i in range(3))


dogs = [d for d in sorted(os.listdir(ROOT)) if len(os.listdir(os.path.join(ROOT, d))) >= 3]
A = next(d for d in dogs if seen(d))
B = next(d for d in dogs if d != A and seen(d))


def wait(cond, what, secs=120):
    for _ in range(secs * 2):
        if cond():
            return
        time.sleep(0.5)
    raise AssertionError(f"timed out: {what}")


def last_reply(chat):
    for method, p in reversed(calls):
        if p.get("chat_id") == chat and method in ("sendMessage", "editMessageText"):
            return method, p
    return None, {}


def msg(chat, text="", photo=None, **extra):
    m = {"chat": {"id": chat, "type": "private"}, "from": {"language_code": "ru"}, "text": text, **extra}
    if photo:
        m["photo"] = [{"file_id": photo}]
    telegram_bot.handle(m)


def press(chat, data):
    telegram_bot.post_choice({"id": "cb", "data": data, "from": {"language_code": "ru"},
                              "message": {"chat": {"id": chat}, "message_id": 7}})


def add_post(chat, url, photo, choice):
    n = len(sent)
    msg(chat, url)
    msg(chat, photo=photo)
    assert "inline_keyboard" in str(last_reply(chat)[1].get("reply_markup")), last_reply(chat)
    press(chat, choice)
    wait(lambda: any(c == chat for c, _ in sent[n:]), "post processed")
    return [t for c, t in sent[n:] if c == chat][-1]


# 1) an owner reports dog A lost on the site, with Telegram on
up = [("photos", ("a.jpg", open(pic(A, 0), "rb").read(), "image/jpeg"))]
r = s.post(f"{BASE}/nova", data={"kind": "lost", "species": "dog", "area": "Barič", "contact_phone": "+381621234567",
                                 "consent": "1"}, files=up, allow_redirects=False)
assert r.status_code == 303, r.text[:300]
token = r.headers["location"].split("/r/")[1].split("?")[0]
wait(lambda: 'class="wait"' not in s.get(f"{BASE}/r/{token}").text, "report processed")
with db.tx() as c:
    rid = c.execute("SELECT id FROM reports WHERE token=?", (token,)).fetchone()["id"]
    c.execute("UPDATE reports SET tg_chat_id=333 WHERE id=?", (rid,))

# 2) someone who is neither admin nor volunteer gets the usual help, no post
msg(444, "https://www.instagram.com/p/NOPE/")
assert "Пост из" not in last_reply(444)[1]["text"]

# 3) a volunteer sends an Instagram post with another photo of dog A as found: the owner hears of it
out = add_post(222, "https://www.instagram.com/p/ABC123/?igsh=c2VjcmV0", pic(A, 1), "post:found:dog")
assert "Пост #1 добавлен" in out and f"/a/{rid}" in out, out
assert any(c == 333 and "slična vašoj" in t for c, t in sent), sent  # in the report's language
with db.tx() as c:
    post = c.execute("SELECT * FROM posts WHERE id=1").fetchone()
    pp = c.execute("SELECT id FROM post_photos WHERE post_id=1").fetchone()["id"]
assert post["url"] == "https://www.instagram.com/p/ABC123/" and post["source"] == "Instagram", dict(post)

# 4) the next plain message is the place (Serbian Cyrillic is stored in Latin)
msg(222, "Барич, код школе")
with db.tx() as c:
    assert c.execute("SELECT area FROM posts WHERE id=1").fetchone()["area"] == "Barič, kod škole"

# 5) the owner's private page and the search by photo show it as a link only: no picture of the post is kept
page = s.get(f"{BASE}/r/{token}?lang=en").text
assert "Similar posts elsewhere" in page and "https://www.instagram.com/p/ABC123/" in page and "/x/" not in page
assert "igsh" not in page
post_dir = os.path.join(os.environ["DATA_DIR"], "posts")
assert not (os.path.isdir(post_dir) and os.listdir(post_dir)), os.listdir(post_dir)
buf = io.BytesIO()
Image.open(pic(A, 2)).convert("RGB").save(buf, "JPEG")
res = s.post(f"{BASE}/pretraga", data={"species": "dog", "kind": "found"},
             files=[("photos", ("q.jpg", buf.getvalue(), "image/jpeg"))]).text
assert "/p/ABC123/" in res, "post missing from the search by photo"
assert s.get(f"{BASE}/x/{pp}.jpg").status_code == 404
assert s.get(f"{BASE}/p/{pp}.jpg").status_code == 404
assert requests.get(f"{BASE}/admin/x/{pp}.jpg", auth=("a", "posts-test")).status_code == 404
# the owner's lost report and the found post make a pair for the admins
with db.tx() as c:
    pair = c.execute("SELECT * FROM post_pairs WHERE lost_report=? AND found_post=1", (rid,)).fetchone()
assert pair and pair["key"] == f"r{rid}-p1", pair
adm = requests.get(f"{BASE}/admin", auth=("a", "posts-test")).text
assert 'id="p1"' in adm and f'id="pair{pair["id"]}"' in adm and "/admin/x/" not in adm

# 6) the same link again, and the same picture under another link: not added twice
msg(222, "https://www.instagram.com/p/ABC123/?igsh=other")
assert "уже добавлен: #1" in last_reply(222)[1]["text"]
out = add_post(222, "https://www.facebook.com/groups/x/posts/9", pic(A, 1), "post:found:dog")
assert "уже добавлен: #1" in out, out

# 7) a repost of the site's own lost report is not added; the same picture as "found" alerts the admins
out = add_post(222, "https://www.facebook.com/share/p/REPOST/", pic(A, 0), "post:lost:dog")
assert f"/a/{rid}" in out and "Повторно не добавлено" in out, out
out = add_post(111, "https://t.me/nadjeni/5", pic(A, 0), "post:found:dog")
assert "adm_post_copy" in admin, admin

# 8) a picture with no dog is refused: its "cut-out" would be the whole screenshot
Image.new("RGB", (600, 400), (120, 130, 140)).save(os.path.join(os.environ["DATA_DIR"], "blank.jpg"))
out = add_post(222, "https://example.org/oglas/1", os.path.join(os.environ["DATA_DIR"], "blank.jpg"), "post:lost:dog")
assert "не добавлен" in out.lower(), out

# 9) a post forwarded from a public channel needs no link; photo first, then the link also works
n = len(calls)
msg(222, photo=pic(B, 0), forward_origin={"type": "channel", "chat": {"username": "izgubljeni_ljubimci"}, "message_id": 42})
assert "Telegram @izgubljeni_ljubimci" in last_reply(222)[1]["text"]
press(222, "post:lost:dog")
wait(lambda: any(c == 222 and "добавлен" in t for c, t in sent[-2:]), "forwarded post")

# 9b) a lost post of the same dog in a Facebook group: a post - post pair; the card warns that groups may be closed
out = add_post(222, "https://www.facebook.com/groups/izgubljeni/posts/77", pic(A, 2), "post:lost:dog")
assert "добавлен" in out, out
with db.tx() as c:
    lp = c.execute("SELECT id FROM posts WHERE url LIKE '%/groups/izgubljeni/%'").fetchone()["id"]
    pair2 = c.execute("SELECT * FROM post_pairs WHERE lost_post=? AND found_post=1", (lp,)).fetchone()
assert pair2, "no post - post pair"
buf = io.BytesIO()
Image.open(pic(A, 0)).convert("RGB").save(buf, "JPEG")
res = s.post(f"{BASE}/pretraga?lang=en", data={"species": "dog", "kind": "lost"},
             files=[("photos", ("q.jpg", buf.getvalue(), "image/jpeg"))]).text
assert "/groups/izgubljeni/posts/77" in res and "if the group is closed" in res, "Facebook group note missing"
# an admin says "not the same": the pair leaves the list; "undo" brings it back
adm = lambda: requests.get(f"{BASE}/admin", auth=("a", "posts-test")).text
assert requests.post(f"{BASE}/admin/para/{pair2['id']}", data={"v": "no"}, auth=("a", "posts-test"),
                     allow_redirects=False).status_code == 303
assert f'id="pair{pair2["id"]}"' not in adm()
requests.post(f"{BASE}/admin/para/{pair2['id']}", data={"v": ""}, auth=("a", "posts-test"), allow_redirects=False)
assert f'id="pair{pair2["id"]}"' in adm()

# 10) a complaint about a post reaches /admin; /ukloni: someone else's post stays, one's own goes
assert s.get(f"{BASE}/kontakt?p=1").status_code == 200
assert s.post(f"{BASE}/kontakt", data={"body": "Ovo je moja objava, uklonite je", "post_id": "1"},
              allow_redirects=False).status_code == 303
assert "adm_complaint_post" in admin
assert 'href="#p1"' in requests.get(f"{BASE}/admin", auth=("a", "posts-test")).text
with db.tx() as c:
    tg_post = c.execute("SELECT id FROM posts WHERE source='Telegram @nadjeni'").fetchone()["id"]
msg(222, f"/ukloni {tg_post}")  # added by the admin, not by this volunteer
assert "Таких постов нет" in last_reply(222)[1]["text"]
msg(222, "/ukloni 1")
assert "Убрано: #1" in last_reply(222)[1]["text"]
assert s.get(f"{BASE}/x/{pp}.jpg").status_code == 404
assert "ABC123" not in s.get(f"{BASE}/r/{token}").text
with db.tx() as c:  # its pairs went with it
    assert not c.execute("SELECT 1 FROM post_pairs WHERE found_post=1 OR lost_post=1").fetchone()

print("posts: all checks passed")
if os.environ.get("KEEP"):  # leave the server up to look at the pages
    print(f"{BASE}/r/{token}", flush=True)
    time.sleep(int(os.environ["KEEP"]))
server.should_exit = True
