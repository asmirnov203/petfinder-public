"""The log of admin actions (db.admin_log): /admin and the bot write it, /admin shows it, cleanup keeps 180 days.

python tests/local_env.py .venv/bin/python tests/admin_log_test.py URL DB DOG_DIR    (tests/run_all.sh does this)
URL: a local server from tests/serve_local.py (password local-test-only), DB: its petfinder.db. Writes into that
server's data: never point it at the live site. The bot part runs in this process on the same data folder.
"""
import os
import sqlite3
import sys
import time

import requests

BASE, DB, ROOT = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
AUTH = ("admin", "local-test-only")  # pragma: allowlist secret
PHONE = "0609876543"
dog = sorted(d for d in os.listdir(ROOT) if not d.startswith("."))[0]
photo = os.path.join(ROOT, dog, sorted(os.listdir(os.path.join(ROOT, dog)))[0])
db = sqlite3.connect(DB)


def new_report():
    r = requests.post(BASE + "/nova", allow_redirects=False,
                      data={"kind": "lost", "species": "dog", "area": "Barič, centar", "contact_phone": PHONE, "consent": "1"},
                      files=[("photos", ("a.jpg", open(photo, "rb"), "image/jpeg"))])
    assert r.status_code == 303, r.status_code
    token = r.headers["location"].split("/r/")[1].split("?")[0]
    return db.execute("SELECT id FROM reports WHERE token=?", (token,)).fetchone()[0]


def log():
    return db.execute("SELECT actor, action, target FROM admin_log ORDER BY id").fetchall()


def admin(path, **data):
    r = requests.post(BASE + path, data=data, auth=AUTH, allow_redirects=False)
    assert r.status_code == 303, (path, r.status_code)


start = len(log())
rid = new_report()
assert requests.post(BASE + "/kontakt", data={"body": "probna poruka"}, allow_redirects=False).status_code == 303
mid = db.execute("SELECT MAX(id) FROM messages").fetchone()[0]

# /admin: only real changes are logged
admin("/admin/pauza", on="1"); admin("/admin/pauza", on="1"); admin("/admin/pauza", on="0")
admin(f"/admin/poruka/{mid}/obrisi"); admin(f"/admin/poruka/{mid}/obrisi")
admin("/admin/para/999999", v="same")
admin("/admin/obrisi", ids=str(rid))
want = [("web", "pause", None), ("web", "open", None), ("web", "delete_message", f"#{mid}"), ("web", "delete_reports", f"#{rid}")]
assert log()[start:] == want, log()[start:]
print("/admin actions logged, repeats and missing targets not: ok")

page = requests.get(BASE + "/admin", auth=AUTH).text
assert 'id="log"' in page and f"#{rid}" in page and "obrisane prijave" in page and "sajt" in page, "log not shown in /admin"
print("log shown in /admin: ok")

# The bot, in this process, on the same data
os.environ.update(DATA_DIR=os.path.dirname(os.path.abspath(DB)), ADMIN_TG_CHAT_IDS="111")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import service  # noqa: E402
import telegram_bot  # noqa: E402

telegram_bot.admin_command(111, "/pauza"); telegram_bot.admin_command(111, "/otvori")
rid2 = new_report()
telegram_bot.delete_command(111, "/obrisi", str(rid2)); telegram_bot.delete_command(111, "/da", "")
want += [("tg:111", "pause", None), ("tg:111", "open", None), ("tg:111", "delete_reports", f"#{rid2}")]
assert log()[start:] == want, log()[start:]
print("bot actions logged: ok")

everything = " ".join(str(x) for row in db.execute("SELECT * FROM admin_log") for x in row)
assert PHONE not in everything and "Barič" not in everything, "personal data in the log"
print("no phone or place in the log: ok")

# Kept ADMIN_LOG_DAYS (180), then removed by the hourly cleanup
now = time.time()
db.execute("INSERT INTO admin_log (at, actor, action) VALUES (?, 'web', 'pause'), (?, 'web', 'open')",
           (now - 181 * 86400, now - 179 * 86400))
db.commit()
service.cleanup()
old = [r[0] for r in db.execute("SELECT at FROM admin_log WHERE at < ?", (now - 100 * 86400,))]
assert old == [now - 179 * 86400], old
print("older than 180 days removed by cleanup: ok")
print("ALL ADMIN LOG CHECKS PASSED")
