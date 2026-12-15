"""Login to /grupa with Telegram (app/group_login.py), end to end in one process on fresh data: the bot is not called,
its messages are handed to telegram_bot.handle / login_answer directly and its answers are recorded.

DATA_DIR=/tmp/x .venv/bin/python tests/group_login_test.py
Starts its own server on port 8794. Coordinators by username and by id, the login (a forwarded link logs nobody in),
invites, removal, the bot's /odjava, logout, the password still working; the coordinators' switches of the site in
the bot (closed for viewing, intake paused); the per-IP limit on new logins (last).
"""
import os
import re
import sys
import threading
import time

assert os.environ.get("DATA_DIR"), "set DATA_DIR to an empty scratch folder"
P1 = "volonteri-pass-0001"  # pragma: allowlist secret  (fake password for the test)
os.environ.update(GROUP_API_KEYS=f"volonteri:{'k' * 40}", TELEGRAM_BOT_TOKEN="", ADMIN_PASSWORD="login-test",  # pragma: allowlist secret
                  GROUP_WEB_PASSWORDS=f"volonteri:{P1}", GROUP_COORDINATORS="volonteri:@coord_ana/Coord_Bob/777",
                  ADMIN_TG_CHAT_IDS="999", ADMIN_LANG="ru",
                  BASE_URL="http://127.0.0.1:8794")
os.makedirs(os.path.join(os.environ["DATA_DIR"], "photos"), exist_ok=True)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))

import requests
import uvicorn

import config
import db
import group_login
import i18n
import main  # noqa: F401  (the app)
import notify
import telegram_bot

sent, told = [], []
telegram_bot.username = "pf_test_bot"
telegram_bot._call = lambda method, **kw: sent.append((method, kw)) or {}
notify.send_telegram = lambda chat, text: told.append((chat, text))
notify.admin = lambda key, **kw: None
server = uvicorn.Server(uvicorn.Config(main.app, port=8794, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
SITE = "http://127.0.0.1:8794"
for _ in range(300):
    try:
        if requests.get(f"{SITE}/health").ok:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)

fails, n = [], 0


def check(name, ok, extra=""):
    global n
    n += 1
    if not ok:
        fails.append(f"{name} {extra}")
        print("FAIL", name, str(extra)[:300])


def user(uid, first, uname=None, last=None, lang="sr"):
    u = {"id": uid, "first_name": first, "language_code": lang}
    if uname:
        u["username"] = uname
    if last:
        u["last_name"] = last
    return u


def bot(u, text):
    """A private message to the bot; its answer (text, buttons)."""
    sent.clear()
    telegram_bot.handle({"chat": {"id": u["id"], "type": "private"}, "from": u, "text": text})
    msgs = [kw for m, kw in sent if m == "sendMessage"]
    return (msgs[-1]["text"], msgs[-1].get("reply_markup")) if msgs else ("", None)


def press(u, data):
    """A press on an inline button: the new text of the message."""
    sent.clear()
    telegram_bot.login_answer({"id": "cb", "from": u, "data": data,
                               "message": {"chat": {"id": u["id"], "type": "private"}, "message_id": 1}})
    edits = [kw for m, kw in sent if m == "editMessageText"]
    return edits[-1]["text"] if edits else ""


def login_code(s, path="/grupa"):
    r = s.get(f"{SITE}{path}")
    m = re.search(r"t\.me/pf_test_bot\?start=(gl[0-9a-f]{32})", r.text)
    return r, (m.group(1) if m else "")


def log_in(s, u, path="/grupa"):
    """The whole login of browser s as Telegram user u: True when the session works."""
    _, code = login_code(s, path)
    _, buttons = bot(u, f"/start {code}")
    if not buttons:
        return False
    press(u, buttons["inline_keyboard"][0][0]["callback_data"])
    s.get(f"{SITE}/grupa/prijava/dalje?nazad=/grupa")
    return s.get(f"{SITE}/grupa").text.count('action="/grupa/odjava"') == 1


def is_login(r):
    return i18n.t("sr", "grp_login_title") in r.text


def private(r):
    return r.headers.get("cache-control") == "private, no-store" and r.headers.get("x-robots-tag") == "noindex, nofollow"


ANA = user(101, "Ana", "coord_ana", "Petrović")
BOB = user(303, "Bob", "Coord_Bob", lang="en")
NUM = user(777, "Nikola")
VERA = user(202, "Vera", "vera", lang="ru")
MIRA = user(203, "Mira", "mira")
STRANGER = user(5, "X", "stranger")

# 1. the login page
s1 = requests.Session()
r, code = login_code(s1)
check("no session: login page", r.status_code == 200 and is_login(r) and code, r.status_code)
check("login page private, noindex", private(r), str(r.headers))
ck = r.headers.get("set-cookie", "")
check("login cookie: HttpOnly, Lax, /grupa", "grupa_p=" in ck and "HttpOnly" in ck and "SameSite=lax" in ck
      and "Path=/grupa" in ck, ck)
check("login page: no group name", "volonteri" not in r.text)
check("login page: password link while a password is set", 'href="/grupa/lozinka"' in r.text)
check("same browser, same login", login_code(s1)[1] == code)
st = s1.get(f"{SITE}/grupa/prijava/stanje").json()
check("state: waiting", st == {"ok": False, "gone": False}, st)
check("other pages: login page too", is_login(s1.get(f"{SITE}/grupa/zivotinja?id=L1")))
check("photo without session: no photo", s1.get(f"{SITE}/grupa/foto?id=L1&n=1").headers.get("content-type", "").startswith("text/html"))
r = requests.post(f"{SITE}/grupa/osoba/nova", data={"name": "x", "who": "x"})
check("POST without session: 401", r.status_code == 401, r.status_code)

# 2. someone without access presses Start
text, buttons = bot(STRANGER, f"/start {code}")
check("stranger: no access", text == i18n.t("sr", "grp_tg_no_access") and not buttons, text)
check("stranger: not confirmed", not s1.get(f"{SITE}/grupa/prijava/stanje").json()["ok"])

# 3. a coordinator by username: "yes" in the bot, then the page goes on
text, buttons = bot(ANA, f"/start {code}")
check("coordinator: asked yes/no with the device", buttons and "?" in text and "python-requests" not in text, text)
yes = buttons["inline_keyboard"][0][0]["callback_data"] if buttons else ""
check("button data short enough", len(yes.encode()) <= 64, yes)
s2 = requests.Session()  # the forwarded link in another browser
r = s2.get(f"{SITE}/grupa/prijava/dalje?nazad=/grupa", allow_redirects=False)
check("before yes: no session", "grupa_s=" not in r.headers.get("set-cookie", ""))
text = press(ANA, yes)
check("yes: logged in", text == i18n.t("sr", "grp_tg_login_ok"), text)
check("state: ok", s1.get(f"{SITE}/grupa/prijava/stanje").json()["ok"])
r = s2.get(f"{SITE}/grupa/prijava/dalje?nazad=/grupa", allow_redirects=False)
check("forwarded link, other browser: no session", "grupa_s=" not in r.headers.get("set-cookie", ""))
check("other browser: still the login page", is_login(s2.get(f"{SITE}/grupa")))
r = s1.get(f"{SITE}/grupa/prijava/dalje?nazad=/grupa/ljudi", allow_redirects=False)
ck = r.headers.get("set-cookie", "")
check("dalje: session cookie, back to the page", r.status_code == 303 and r.headers.get("location") == "/grupa/ljudi"
      and "grupa_s=" in ck and "HttpOnly" in ck and "SameSite=lax" in ck and "Max-Age=" in ck, f"{r.headers}")
r = s1.get(f"{SITE}/grupa")
check("logged in: the list", r.status_code == 200 and not is_login(r) and "Ana Petrović @coord_ana" in r.text, r.status_code)
check("coordinator: team link", 'href="/grupa/tim"' in r.text)
check("member: no name field", 'name="who"' not in r.text)
r = s1.get(f"{SITE}/grupa/prijava/dalje?nazad=//evil.example", allow_redirects=False)
check("dalje: no foreign redirect", r.headers.get("location", "").startswith("/grupa"), r.headers.get("location"))
text, _ = bot(ANA, f"/start {code}")
check("used login code: old", text == i18n.t("sr", "grp_tg_login_old"), text)
check("name page: back to the list", s1.get(f"{SITE}/grupa/ime", allow_redirects=False).status_code == 303)

# 4. the history names the Telegram account, whatever is typed
r = s1.post(f"{SITE}/grupa/osoba/nova", data={"name": "Marko", "phone": "064 555 1111", "who": "Neko drugi"},
            allow_redirects=False)
check("member saves: 303", r.status_code == 303, r.status_code)
with db.tx() as c:
    who = [x["who"] for x in c.execute("SELECT who FROM group_history")]
check("history: the Telegram name", who and set(who) == {"Ana Petrović @coord_ana"}, who)
check("no name cookie for a member", "grupa_ime" not in r.headers.get("set-cookie", ""))

# 5. invites
r = s1.get(f"{SITE}/grupa/tim")
check("team page", r.status_code == 200 and "Ana Petrović" in r.text and private(r), r.status_code)
r = s1.post(f"{SITE}/grupa/tim/pozivnica")
m = re.search(r"t\.me/pf_test_bot\?start=(gi[0-9a-f]{32})", r.text)
check("invite made", r.status_code == 200 and m, r.status_code)
inv = m.group(1) if m else ""
r = s1.post(f"{SITE}/grupa/tim/pozivnica", headers={"Sec-Fetch-Site": "cross-site"})
check("invite from another site: 403", r.status_code == 403, r.status_code)
told.clear()
text, _ = bot(VERA, f"/start {inv}")
check("invite used: welcome", text == i18n.t("ru", "grp_tg_welcome", url=f"{config.BASE_URL}/grupa"), text)
check("coordinator told", told and told[0][0] == 101 and "Vera @vera" in told[0][1], told)
text, _ = bot(MIRA, f"/start {inv}")
check("invite once only", text == i18n.t("sr", "grp_tg_invite_old"), text)
text, _ = bot(VERA, "/help")
check("member: bot help names /odjava", "/odjava" in text, text)
s3 = requests.Session()
check("invited volunteer logs in", log_in(s3, VERA))
r = s3.get(f"{SITE}/grupa")
check("volunteer: no team link", 'href="/grupa/tim"' not in r.text and "Vera @vera" in r.text)
check("volunteer: team page 404", s3.get(f"{SITE}/grupa/tim").status_code == 404)
check("volunteer: no invites", s3.post(f"{SITE}/grupa/tim/pozivnica").status_code == 404)
r = s1.post(f"{SITE}/grupa/tim/pozivnica")
inv2 = re.search(r"start=(gi[0-9a-f]{32})", r.text).group(1)
r = s1.post(f"{SITE}/grupa/tim/ponisti", data={"code": inv2[2:]})
check("invite cancelled", r.status_code in (200, 303) and inv2 not in s1.get(f"{SITE}/grupa/tim").text)
check("cancelled invite: old", bot(MIRA, f"/start {inv2}")[0] == i18n.t("sr", "grp_tg_invite_old"))

# 6. removal: the volunteer is out at once; a coordinator cannot be removed on the page
s1.post(f"{SITE}/grupa/tim/ukloni", data={"tg_id": "202"})
check("removed volunteer: login page", is_login(s3.get(f"{SITE}/grupa")))
_, code = login_code(requests.Session())
check("removed volunteer: no access in the bot", bot(VERA, f"/start {code}")[0] == i18n.t("ru", "grp_tg_no_access"))
s1.post(f"{SITE}/grupa/tim/ukloni", data={"tg_id": "101"})
check("coordinator not removable", not is_login(s1.get(f"{SITE}/grupa")))

# 7. coordinators by username in another case, by id; a username taken over by another account
sb = requests.Session()
check("coordinator, username case-insensitive", log_in(sb, BOB))
check("coordinator by id, no username", log_in(requests.Session(), NUM))
_, code = login_code(requests.Session())
check("someone else with that username: no access", bot(user(304, "Z", "coord_bob"), f"/start {code}")[0]
      == i18n.t("sr", "grp_tg_no_access"))
config.GROUP_COORDINATORS["volonteri"].discard("coord_bob")
check("coordinator taken out of the config: out", is_login(sb.get(f"{SITE}/grupa")))
config.GROUP_COORDINATORS["volonteri"].add("coord_bob")
check("... and back", not is_login(sb.get(f"{SITE}/grupa")))

# 8. "no" in the bot; an expired login
s4 = requests.Session()
_, code = login_code(s4)
_, buttons = bot(ANA, f"/start {code}")
check("no: cancelled", press(ANA, buttons["inline_keyboard"][0][1]["callback_data"]) == i18n.t("sr", "grp_tg_login_no"))
check("no: the page starts over", s4.get(f"{SITE}/grupa/prijava/stanje").json()["gone"])
_, code = login_code(requests.Session())
with db.tx() as c:
    c.execute("UPDATE group_logins SET expires_at=? WHERE code=?", (time.time() - 1, code[2:]))
check("expired login: old", bot(ANA, f"/start {code}")[0] == i18n.t("sr", "grp_tg_login_old"))
check("a report's start code is not ours", group_login.bot_start(ANA, "abcdefghijklmnop", "sr") is None)

# 9. logout: on the page, and everywhere from the bot
r = s1.post(f"{SITE}/grupa/odjava", allow_redirects=False)
check("logout: 303, cookie gone", r.status_code == 303 and "grupa_s=" in r.headers.get("set-cookie", ""), r.status_code)
check("logged out: login page", is_login(s1.get(f"{SITE}/grupa")))
sa, sa2 = requests.Session(), requests.Session()
check("log in twice", log_in(sa, ANA) and log_in(sa2, ANA))
text, _ = bot(ANA, "/odjava")
check("/odjava: both", text == i18n.t("sr", "grp_tg_logged_out", n=2), text)
check("after /odjava: login page", is_login(sa.get(f"{SITE}/grupa")) and is_login(sa2.get(f"{SITE}/grupa")))

# 10. the group's password still works while it is set
r = requests.get(f"{SITE}/grupa/lozinka")
check("password page: Basic prompt", r.status_code == 401 and r.headers.get("www-authenticate", "").startswith("Basic"))
sp = requests.Session()
r = sp.get(f"{SITE}/grupa/lozinka", auth=("volonteri", P1), allow_redirects=False)
ck = r.headers.get("set-cookie", "")
sess = next((x for x in ck.split(", grupa_") if x.startswith("grupa_s=")), "")
check("password: session until the browser closes", r.status_code == 303 and sess and "Max-Age" not in sess, ck)
r = sp.get(f"{SITE}/grupa")
check("password session: the list, name asked", r.status_code == 200 and not is_login(r) and 'href="/grupa/tim"' not in r.text)
check("password sent by the browser on a page: login page", is_login(requests.get(f"{SITE}/grupa", auth=("volonteri", P1))))
r = sp.post(f"{SITE}/grupa/odjava", auth=("volonteri", P1), allow_redirects=False)
check("password session: logout works with the password remembered",
      r.status_code == 303 and is_login(sp.get(f"{SITE}/grupa", auth=("volonteri", P1))))
sp.get(f"{SITE}/grupa/lozinka", auth=("volonteri", P1))
check("wrong password: 401", requests.get(f"{SITE}/grupa/lozinka", auth=("volonteri", "x" * 20)).status_code == 401)
was = config.GROUP_WEB_PASSWORDS
config.GROUP_WEB_PASSWORDS = {}
check("password taken out: its session ends", is_login(sp.get(f"{SITE}/grupa")))
check("password taken out: no password link", 'href="/grupa/lozinka"' not in requests.get(f"{SITE}/grupa").text)
check("password taken out: /lozinka 404", requests.get(f"{SITE}/grupa/lozinka").status_code == 404)
check("guide open", requests.get(f"{SITE}/grupa/pomoc").status_code == 200)
coords = config.GROUP_COORDINATORS
config.GROUP_COORDINATORS = {}
check("nothing set: 404", requests.get(f"{SITE}/grupa").status_code == 404
      and requests.get(f"{SITE}/grupa/prijava/stanje").status_code == 404)
config.GROUP_WEB_PASSWORDS = was
r = requests.get(f"{SITE}/grupa")
check("no coordinators: Basic prompt as before", r.status_code == 401 and r.headers.get("www-authenticate", "").startswith("Basic"))
config.GROUP_COORDINATORS = coords

# 11. the site's switches in the bot: coordinators and admins only; the others are told who did what
ADMIN = user(999, "Andrej", "admin_a")
check("site open at start", not config.site_closed() and not config.intake_paused())
for who_, name in ((VERA, "volunteer"), (STRANGER, "stranger"), (user(304, "Z", "coord_bob"), "taken username")):
    bot(who_, "/zatvori_sajt")
    check(f"{name}: cannot close the site", not config.site_closed())
told.clear()
text, _ = bot(ANA, "/zatvori_sajt")
check("coordinator closes the site", config.site_closed() and text.startswith("🔒"), text)
check("others told who", {c for c, _ in told} == {999, 303, 777} and all("Ana Petrović @coord_ana" in t for _, t in told)
      and any("закрыл" in t for c, t in told if c == 999), told)
with db.tx() as c:
    last = c.execute("SELECT actor, action FROM admin_log ORDER BY id DESC LIMIT 1").fetchone()
check("admin log", last and tuple(last) == ("tg:101", "site_close"), last and tuple(last))
for lang in ("sr", "en", "ru"):
    r = requests.get(f"{SITE}/browse?lang={lang}")
    check(f"closed page {lang}: 503, its language, CSP, noindex", r.status_code == 503 and "data-closed" in r.text
          and i18n.t(lang, "closed_title") in r.text and "script-src 'self'" in r.headers.get("content-security-policy", "")
          and "noindex" in r.headers.get("x-robots-tag", ""), r.status_code)
for path in ("/", "/nova?kind=lost", "/r/abc", "/p/1.jpg", "/privatnost"):
    check(f"closed: {path} -> 503", requests.get(f"{SITE}{path}", allow_redirects=False).status_code == 503)
check("closed: POST too", requests.post(f"{SITE}/nova", data={}).status_code == 503)
check("closed: /health works", requests.get(f"{SITE}/health").json().get("ok"))
check("closed: /grupa login page works", is_login(requests.get(f"{SITE}/grupa")))
check("closed: the guide works", requests.get(f"{SITE}/grupa/pomoc").status_code == 200)
check("closed: static works", requests.get(f"{SITE}/static/style.css").status_code == 200)
check("closed: the group's API works", requests.get(f"{SITE}/api/v1/me", headers={"Authorization": f"Bearer {'k' * 40}"}).ok)
check("closed: /admin asks its password", requests.get(f"{SITE}/admin").status_code == 401)
text, _ = bot(BOB, "/zatvori_sajt")
check("closing again: no change, the state", config.site_closed() and text.startswith("🔒"))
told.clear()
text, _ = bot(ADMIN, "/pauza")
check("admin pauses new reports", config.intake_paused() and "⏸" in text, text)
check("coordinators told", {c for c, _ in told} == {101, 303, 777}, told)
bot(NUM, "/otvori")
check("coordinator by id reopens new reports", not config.intake_paused())
text, _ = bot(BOB, "/otvori_sajt")
check("coordinator opens the site", not config.site_closed() and text.startswith("🌐"), text)
check("open: home page 200", requests.get(f"{SITE}/").status_code == 200)
text, _ = bot(BOB, "/status")
check("coordinator /status", text.startswith("🌐") and "▶️" in text, text)
text, _ = bot(BOB, "/help")
check("coordinator help lists the switches", "/zatvori_sajt" in text and "/obrisi" not in text, text)
check("volunteer help: no switches", "/zatvori_sajt" not in bot(user(205, "V", "v2"), "/help")[0])
bot(BOB, "/obrisi 1")
check("coordinator cannot delete reports", not any("/da" in kw.get("text", "") for m, kw in sent))
sent.clear()
telegram_bot._menus.discard(777)
bot(NUM, "/status")
menus = [kw for m, kw in sent if m == "setMyCommands"]
check("coordinator menu set once", len(menus) == 1 and any(c["command"] == "zatvori_sajt" for c in menus[0]["commands"])
      and not any(c["command"] == "obrisi" for c in menus[0]["commands"]), menus)
sent.clear()
bot(NUM, "/status")
check("menu not set again", not any(m == "setMyCommands" for m, _ in sent))

# 12. cleanup; then the per-IP limit on new logins (last: it stays for 10 minutes)
with db.tx() as c:
    c.execute("UPDATE group_sessions SET expires_at=?", (time.time() - 1,))
group_login.cleanup()
with db.tx() as c:
    left = c.execute("SELECT COUNT(*) FROM group_sessions").fetchone()[0]
check("cleanup: expired sessions gone", left == 0, left)
busy = [login_code(requests.Session())[1] for _ in range(25)]
check("new logins per IP limited", busy[-1] == "" and i18n.t("sr", "grp_login_busy") in requests.get(f"{SITE}/grupa").text)

print(f"group_login: {n - len(fails)} of {n} passed")
server.should_exit = True
sys.exit(1 if fails else 0)
