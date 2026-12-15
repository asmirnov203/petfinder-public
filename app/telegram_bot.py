"""Telegram bot for notifications: a second channel next to e-mail, for people who left only a phone number.

The private page shows a t.me/<bot>?start=<tg_code> button. When the author presses Start, the bot stores the
chat id on the report; from then on notify.tell() sends every notification there too. The code is separate from
the management token, and the bot only answers people who write to it. Long polling: no webhook, no public URL.
"""
import re
import secrets
import threading
import time

import requests

import config
import db
import group_login
import i18n

username = ""  # filled from getMe at startup; the page shows the button only when it is known
API = "https://api.telegram.org/bot{}/{}"


def _call(method, **params):
    r = requests.post(API.format(config.TELEGRAM_BOT_TOKEN, method), json=params, timeout=params.get("timeout", 0) + 15)
    return r.json()


def lang_of(user: dict) -> str:
    code = (user or {}).get("language_code", "")[:2]
    if code in ("ru", "uk", "be"):
        return "ru"
    if code in ("sr", "hr", "bs", "sh", "mk", "sl", "me"):
        return "sr"
    return "en"


def code_for(report_id: int) -> str:
    """The report's start code, created on first use (old reports have none)."""
    with db.tx() as c:
        row = c.execute("SELECT tg_code FROM reports WHERE id=?", (report_id,)).fetchone()
        if row and row["tg_code"]:
            return row["tg_code"]
        code = secrets.token_urlsafe(12)  # [A-Za-z0-9_-], allowed in a start parameter
        c.execute("UPDATE reports SET tg_code=? WHERE id=?", (code, report_id))
        return code


def link_for(report_id: int) -> str:
    return f"https://t.me/{username}?start={code_for(report_id)}" if username else ""


# Switches of the site: from the chats in ADMIN_TG_CHAT_IDS (a private chat's id is the user's own Telegram id, so
# nobody else can send from it) and from the groups' coordinators (group_login.is_coordinator, Andrey 15.12.2026);
# everyone else gets the usual help. /status shows the state; English aliases too.
ADMIN_CMDS = {"/status": None, "/pauza": True, "/pause": True, "/otvori": False, "/open": False}
SITE_CMDS = {"/zatvori_sajt": True, "/close_site": True, "/otvori_sajt": False, "/open_site": False}


def may_switch(chat_id: int, user: dict) -> bool:
    return chat_id in config.ADMIN_TG_CHAT_IDS or group_login.is_coordinator(user or {})


def _switch_chats() -> dict[int, str]:
    """Who learns about a switch: the admins and the coordinators who have written to the bot (chat -> language)."""
    chats = dict(group_login.coordinator_chats())
    chats.update({c: config.ADMIN_LANG for c in config.ADMIN_TG_CHAT_IDS})
    return chats


def admin_command(chat_id: int, cmd: str, user: dict | None = None, lang: str | None = None) -> str:
    """/status, /pauza, /otvori, /zatvori_sajt, /otvori_sajt: switches if needed, then the state of the site. The
    others (admins, coordinators) get a message who switched what."""
    import notify  # notify and service import this module
    import service
    lang = config.ADMIN_LANG if chat_id in config.ADMIN_TG_CHAT_IDS else (lang or i18n.DEFAULT)
    done = None
    if ADMIN_CMDS.get(cmd) is not None and ADMIN_CMDS[cmd] != config.intake_paused():
        config.set_intake_paused(ADMIN_CMDS[cmd])
        done = "pause" if ADMIN_CMDS[cmd] else "open"
    elif cmd in SITE_CMDS and SITE_CMDS[cmd] != config.site_closed():
        config.set_site_closed(SITE_CMDS[cmd])
        done = "site_close" if SITE_CMDS[cmd] else "site_open"
    if done:
        db.log_admin(f"tg:{chat_id}", done)
        print(f"[telegram] {done} by tg:{chat_id}", flush=True)
        who = group_login.name_of(user) if user else f"tg:{chat_id}"
        for other, olang in _switch_chats().items():  # the sender gets the answer below
            if other != chat_id:
                notify.send_telegram(other, i18n.t(olang, "tg_switched", who=who, what=i18n.t(olang, "sw_" + done)))
    n = service.counts(db.now() - 3600)
    state = (i18n.t(lang, "tg_site_closed" if config.site_closed() else "tg_site_open") + "\n\n"
             + i18n.t(lang, "tg_admin_paused" if config.intake_paused() else "tg_admin_open"))
    import posts
    return (state + "\n\n" + i18n.t(lang, "tg_admin_counts", **n) + service.public_line(n)
            + "\n" + i18n.t(lang, "adm_public_open", total=n["public_open"])
            + "\n" + i18n.t(lang, "adm_posts", **posts.counts(db.now() - 3600)))


DELETE_CMDS = ("/obrisi", "/delete")
CONFIRM_CMDS = ("/da", "/yes")
MAX_DELETE = 200
_pending: dict[int, tuple[list[int], float]] = {}  # chat -> (report ids waiting for /da, when asked)


def parse_ids(arg: str) -> list[int]:
    """"45 46, #47 50-53" -> [45, 46, 47, 50, 51, 52, 53]."""
    ids = set()
    for a, b in re.findall(r"(\d+)(?:\s*[-–]\s*(\d+))?", arg):
        lo, hi = int(a), int(b or a)
        if lo > hi:
            lo, hi = hi, lo
        ids.update(range(lo, min(hi, lo + MAX_DELETE - 1) + 1))
    return sorted(ids)[:MAX_DELETE]


def delete_command(chat_id: int, cmd: str, arg: str) -> str:
    """/obrisi 45 46 50-60 shows what would go; /da within 10 minutes deletes it. Two steps, because a deletion
    cannot be undone and a typo in a number would remove someone else's report."""
    import notify
    import service
    lang = config.ADMIN_LANG
    if cmd in CONFIRM_CMDS:
        ids, asked = _pending.pop(chat_id, ([], 0))
        if not ids or time.time() - asked > 600:
            return i18n.t(lang, "tg_del_nothing")
        done = service.delete_reports(ids)
        print(f"[telegram] admin deleted {len(done)} reports", flush=True)
        if not done:
            return i18n.t(lang, "tg_del_none")
        db.log_admin(f"tg:{chat_id}", "delete_reports", done)
        for other in config.ADMIN_TG_CHAT_IDS:
            if other != chat_id:
                notify.send_telegram(other, i18n.t(lang, "adm_deleted", n=len(done), ids=service.id_list(done)))
        return i18n.t(lang, "tg_del_done", n=len(done), ids=service.id_list(done))
    ids = parse_ids(arg)
    if not ids:
        return i18n.t(lang, "tg_del_usage")
    with db.tx() as c:
        rows = c.execute(f"SELECT id, kind, species, created_at, note FROM reports WHERE id IN ({','.join('?' * len(ids))}) "
                         "ORDER BY id", ids).fetchall()
    if not rows:
        return i18n.t(lang, "tg_del_none")
    _pending[chat_id] = ([r["id"] for r in rows], time.time())
    # no contacts, place or description here: only what the public page shows anyway, and a link to look at it
    lines = [f"#{r['id']} {i18n.t(lang, 'kind_' + r['kind'])} · {i18n.t(lang, 'sp_' + r['species'])} · "
             f"{time.strftime('%d.%m. %H:%M', time.localtime(r['created_at']))}"
             f"{' · ' + i18n.t(lang, 'admin_f_no_animal') if r['note'] == 'no_animal' else ''}"
             f" — {config.BASE_URL}/a/{r['id']}" for r in rows[:20]]
    if len(rows) > 20:
        lines.append(f"… (+{len(rows) - 20})")
    missing = len(ids) - len(rows)
    return (i18n.t(lang, "tg_del_ask", n=len(rows)) + "\n" + "\n".join(lines)
            + ("\n" + i18n.t(lang, "tg_del_missing", n=missing) if missing else "") + "\n\n" + i18n.t(lang, "tg_del_confirm"))


# ---------------------------------------------------------------- posts from elsewhere (posts.py)
# A volunteer (config.may_add_posts) sends a link to a post and a screenshot, in either order or together (a photo
# with the link as its caption, or a post forwarded from a Telegram channel, whose link the bot makes itself). The bot
# then asks with one row of buttons what the post is about; the next plain message within half an hour is the place.
DRAFT_TTL = 1800
_drafts: dict[int, dict] = {}            # chat -> {"url", "photos": [file ids], "t", "asked", "nagged"}
_last_post: dict[int, tuple[int, float]] = {}  # chat -> (post id, when): the next plain text is its place


def url_of(msg: dict) -> str:
    import posts
    origin = msg.get("forward_origin") or {}
    chat = origin.get("chat") or msg.get("forward_from_chat") or {}
    mid = origin.get("message_id") or msg.get("forward_from_message_id")
    if chat.get("username") and mid:  # forwarded from a public channel
        return f"https://t.me/{chat['username']}/{mid}"
    for key in ("entities", "caption_entities"):
        for e in msg.get(key) or []:
            if e.get("type") == "text_link" and e.get("url"):
                return posts.clean_url(e["url"]) or ""
    m = posts.URL.search(msg.get("text") or msg.get("caption") or "")
    return (posts.clean_url(m.group(0)) or "") if m else ""


def photo_ids(msg: dict) -> list[str]:
    if msg.get("photo"):
        return [msg["photo"][-1]["file_id"]]  # the largest size
    doc = msg.get("document") or {}
    if (doc.get("mime_type") or "").startswith("image/"):
        return [doc["file_id"]]
    return []


def _send(chat_id, text, **kw):
    return _call("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=True, **kw)


def post_message(chat_id: int, msg: dict, lang: str) -> bool:
    """A volunteer's message about a post; False if it is none (the usual help follows)."""
    import posts
    now = time.time()
    for k in [k for k, d in _drafts.items() if now - d["t"] > DRAFT_TTL]:
        del _drafts[k]
    text = (msg.get("text") or "").strip()
    url, photos = url_of(msg), photo_ids(msg)
    if not url and not photos:
        last = _last_post.get(chat_id)
        if text and not text.startswith("/") and last and now - last[1] < DRAFT_TTL and "http" not in text:
            posts.set_area(last[0], text)
            del _last_post[chat_id]
            _send(chat_id, i18n.t(lang, "tg_post_place_ok", id=last[0]))
            return True
        if "http" in text:
            _send(chat_id, i18n.t(lang, "tg_post_bad_link"))
            return True
        return False
    if url and (ex := posts.existing(url)):
        _drafts.pop(chat_id, None)
        _send(chat_id, i18n.t(lang, "tg_post_dup", id=ex["id"]))
        return True
    d = _drafts.get(chat_id)
    if d is None or (url and d["url"] and url != d["url"]):  # a new post
        d = _drafts[chat_id] = {"url": "", "photos": [], "t": now, "asked": False, "nagged": False}
    d["t"] = now
    if url:
        d["url"] = url
    d["photos"] = (d["photos"] + photos)[:config.POST_PHOTOS]
    if d["url"] and d["photos"]:
        if not d["asked"]:
            d["asked"] = True
            buttons = [[{"text": f"{i18n.t(lang, 'kind_' + k)} · {i18n.t(lang, 'sp_' + sp + ('_short' if sp == 'other' else ''))}",
                         "callback_data": f"post:{k}:{sp}"} for sp in ("dog", "cat", "other")] for k in ("lost", "found")]
            _send(chat_id, i18n.t(lang, "tg_post_ask", source=posts.source_of(d["url"])),
                  reply_markup={"inline_keyboard": buttons})
    elif not d["nagged"]:  # an album comes as several messages: ask once
        d["nagged"] = True
        _send(chat_id, i18n.t(lang, "tg_post_need_photo" if d["url"] else "tg_post_need_link"))
    return True


def _download(file_id: str) -> bytes:
    f = _call("getFile", file_id=file_id)["result"]
    if f.get("file_size", 0) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError("too big")
    r = requests.get(f"https://api.telegram.org/file/bot{config.TELEGRAM_BOT_TOKEN}/{f['file_path']}", timeout=30)
    r.raise_for_status()
    return r.content


def post_choice(cb: dict):
    """The volunteer pressed "Lost · Dog" (or another) under the question: the post is created and queued."""
    import sqlite3

    import imaging
    import posts
    import service
    chat_id = cb["message"]["chat"]["id"]
    lang = lang_of(cb.get("from"))
    _call("answerCallbackQuery", callback_query_id=cb["id"])
    _, kind, species = (cb.get("data") or "::").split(":", 2)
    d = _drafts.get(chat_id)
    if not config.may_add_posts(chat_id) or kind not in ("lost", "found") or species not in ("dog", "cat", "other"):
        return
    if not (d and d["url"] and d["photos"]):
        _send(chat_id, i18n.t(lang, "tg_post_expired"))
        return
    if service.jobs.qsize() >= config.MAX_QUEUE:
        _send(chat_id, i18n.t(lang, "tg_post_busy"))
        return
    try:
        images = [imaging.sanitize(_download(f)) for f in d["photos"]]
    except Exception as e:
        print(f"[telegram] post photo not read: {type(e).__name__}", flush=True)
        _drafts.pop(chat_id, None)
        _send(chat_id, i18n.t(lang, "tg_post_photo_fail"))
        return
    try:
        pid = posts.create(kind, species, d["url"], chat_id)
    except sqlite3.IntegrityError:  # the same link, sent twice
        _drafts.pop(chat_id, None)
        _send(chat_id, i18n.t(lang, "tg_post_dup", id=posts.existing(d["url"])["id"]))
        return
    _drafts.pop(chat_id, None)
    _last_post[chat_id] = (pid, time.time())
    service.jobs.put(("post", pid, images, lang))
    _call("editMessageText", chat_id=chat_id, message_id=cb["message"]["message_id"], disable_web_page_preview=True,
          text=i18n.t(lang, "tg_post_processing", id=pid, what=f"{i18n.t(lang, 'kind_' + kind)} · {i18n.t(lang, 'sp_' + species)}"))


def remove_posts(chat_id: int, arg: str, lang: str) -> str:
    """/ukloni 12 13: an admin removes any post, a volunteer the ones they sent."""
    import posts
    ids = parse_ids(arg)
    if not ids:
        return i18n.t(lang, "tg_post_remove_usage")
    if chat_id not in config.ADMIN_TG_CHAT_IDS:
        with db.tx() as c:
            ids = [r["id"] for r in c.execute(f"SELECT id FROM posts WHERE added_by=? AND id IN ({','.join('?' * len(ids))})",
                                              [chat_id, *ids])]
    done = posts.delete(ids)
    if done:
        db.log_admin(f"tg:{chat_id}", "delete_post", done)
    return i18n.t(lang, "tg_post_removed", ids=", ".join(f"#{i}" for i in done)) if done else i18n.t(lang, "tg_post_remove_none")


SWITCH_MENU = (
    ("status", ("stanje sajta", "state of the site", "состояние сайта")),
    ("pauza", ("⏸ zaustavi prijem novih oglasa", "⏸ pause new reports", "⏸ приостановить приём объявлений")),
    ("otvori", ("▶️ ponovo otvori prijem", "▶️ reopen new reports", "▶️ снова открыть приём")),
    ("zatvori_sajt", ("🔒 zatvori sajt za pregled", "🔒 close the site for viewing", "🔒 закрыть сайт для просмотра")),
    ("otvori_sajt", ("🌐 otvori sajt za pregled", "🌐 open the site for viewing", "🌐 открыть сайт для просмотра")))
ADMIN_MENU = SWITCH_MENU + (
    ("obrisi", ("🗑 obriši prijave: /obrisi 45 46 50-60", "🗑 delete reports: /obrisi 45 46 50-60",
                "🗑 удалить объявления: /obrisi 45 46 50-60")),
    ("ukloni", ("🔗 ukloni post iz drugih izvora: /ukloni 12", "🔗 remove a post from elsewhere: /ukloni 12",
                "🔗 убрать пост из других мест: /ukloni 12")))
COORD_MENU = SWITCH_MENU + (
    ("odjava", ("odjava sa stranica grupe na svim uređajima", "log out of the group's pages on all devices",
                "выйти со страниц группы на всех устройствах")),)
_menus: set[int] = set()  # chats whose menu is set since the start


def set_menu(chat_id: int, lang: str, items) -> None:
    i = i18n.LANGS.index(i18n.norm(lang))
    try:
        _call("setMyCommands", commands=[{"command": c, "description": d[i]} for c, d in items],
              scope={"type": "chat", "chat_id": chat_id})
        _menus.add(chat_id)
    except Exception as e:
        print(f"[telegram] menu not set: {type(e).__name__}", flush=True)


def set_admin_menu():
    """The command menu (the "/" button): the admin commands in the admins' chats, the switches of the site in the
    coordinators' (others: their own menu is set when they first write to the bot)."""
    for chat_id in config.ADMIN_TG_CHAT_IDS:
        set_menu(chat_id, config.ADMIN_LANG, ADMIN_MENU)
    for chat_id, lang in group_login.coordinator_chats():
        if chat_id not in config.ADMIN_TG_CHAT_IDS:
            set_menu(chat_id, lang, COORD_MENU)


def handle(msg: dict):
    chat = msg.get("chat", {})
    if chat.get("type") != "private":
        return
    chat_id, text = chat["id"], (msg.get("text") or "").strip()
    lang = lang_of(msg.get("from"))
    if chat_id not in _menus and chat_id not in config.ADMIN_TG_CHAT_IDS and group_login.is_coordinator(msg.get("from") or {}):
        set_menu(chat_id, lang, COORD_MENU)
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()

    group = group_login.bot_start(msg.get("from") or {}, arg.strip(), lang) if cmd == "/start" and arg else None
    if group is not None:  # login to /grupa or a coordinator's invite (group_login.py)
        import notify  # notify imports this module
        for other, text in group["tell"]:
            notify.send_telegram(other, text)
        params = {"reply_markup": group["buttons"]} if group["buttons"] else {}
        _call("sendMessage", chat_id=chat_id, text=group["text"], disable_web_page_preview=True, **params)
        return
    if cmd == "/start" and arg:
        with db.tx() as c:
            r = c.execute("SELECT * FROM reports WHERE tg_code=?", (arg.strip(),)).fetchone()
            if r:
                c.execute("UPDATE reports SET tg_chat_id=? WHERE id=?", (chat_id, r["id"]))
        if r:
            lang = r["lang"] or i18n.DEFAULT
            what = f"{i18n.t(lang, 'kind_' + r['kind'])}, {r['area']}"
            reply = i18n.t(lang, "tg_linked", what=what, url=f"{config.BASE_URL}/r/{r['token']}")
        else:
            reply = i18n.t(lang, "tg_help", site=config.SITE_NAME, url=config.BASE_URL)
    elif (cmd in ADMIN_CMDS or cmd in SITE_CMDS) and may_switch(chat_id, msg.get("from")):
        reply = admin_command(chat_id, cmd, msg.get("from"), lang)
    elif chat_id in config.ADMIN_TG_CHAT_IDS and cmd in DELETE_CMDS + CONFIRM_CMDS:
        reply = delete_command(chat_id, cmd, arg)
    elif config.may_add_posts(chat_id) and cmd in ("/ukloni", "/remove"):
        reply = remove_posts(chat_id, arg, lang)
    elif config.may_add_posts(chat_id) and not cmd.startswith("/") and post_message(chat_id, msg, lang):
        return
    elif cmd == "/id":  # for ADMIN_TG_CHAT_IDS: a chat ID alone gives no access to anything
        reply = i18n.t(lang, "tg_your_id", id=chat_id)
    elif cmd in ("/odjava", "/logout") and group_login.member_of(chat_id) is not None:
        reply = i18n.t(lang, "grp_tg_logged_out", n=group_login.end_all(chat_id))
    elif cmd == "/stop":
        with db.tx() as c:
            c.execute("UPDATE reports SET tg_chat_id=NULL WHERE tg_chat_id=?", (chat_id,))
        reply = i18n.t(lang, "tg_stopped")
    elif cmd == "/links":
        with db.tx() as c:
            rows = c.execute("SELECT token, kind, area, lang FROM reports WHERE tg_chat_id=?", (chat_id,)).fetchall()
        if rows:
            lang = rows[0]["lang"] or lang
            reply = i18n.t(lang, "mail_links_head") + "\n" + "\n".join(
                f"- {i18n.t(lang, 'kind_' + r['kind'])}, {r['area']}: {config.BASE_URL}/r/{r['token']}" for r in rows)
        else:
            reply = i18n.t(lang, "tg_no_links") + "\n\n" + i18n.t(lang, "tg_help", site=config.SITE_NAME, url=config.BASE_URL)
    else:
        reply = i18n.t(lang, "tg_help", site=config.SITE_NAME, url=config.BASE_URL)
        if config.may_add_posts(chat_id):
            reply += "\n\n" + i18n.t(lang, "tg_post_help")
        if chat_id in config.ADMIN_TG_CHAT_IDS:
            reply += "\n\n" + i18n.t(config.ADMIN_LANG, "tg_admin_help")
        elif group_login.is_coordinator(msg.get("from") or {}):
            reply += "\n\n" + i18n.t(lang, "tg_coord_help")
        if group_login.member_of(chat_id) is not None:
            reply += "\n\n" + i18n.t(lang, "grp_tg_help", url=f"{config.BASE_URL}/grupa")
    _call("sendMessage", chat_id=chat_id, text=reply, disable_web_page_preview=True)


def login_answer(cb: dict):
    """"Yes, it is me" / "No" under a /grupa login question: the question becomes the answer (no buttons left)."""
    _call("answerCallbackQuery", callback_query_id=cb["id"])
    msg = cb.get("message") or {}
    if (msg.get("chat") or {}).get("type") != "private":
        return
    text = group_login.bot_answer(cb.get("from") or {}, cb.get("data") or "", lang_of(cb.get("from")))
    _call("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"], text=text,
          disable_web_page_preview=True)


def poll():
    offset = 0
    while True:
        try:
            res = _call("getUpdates", offset=offset, timeout=50, allowed_updates=["message", "callback_query"])
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                try:
                    if "message" in upd:
                        handle(upd["message"])
                    elif "callback_query" in upd and (upd["callback_query"].get("data") or "").startswith("post:"):
                        post_choice(upd["callback_query"])
                    elif "callback_query" in upd and (upd["callback_query"].get("data") or "").startswith("gl:"):
                        login_answer(upd["callback_query"])
                except Exception as e:
                    print(f"[telegram] message failed: {type(e).__name__}", flush=True)
        except Exception as e:
            print(f"[telegram] polling failed: {type(e).__name__}", flush=True)  # the error text holds the bot token
            time.sleep(10)


def start():
    global username
    if not config.TELEGRAM_BOT_TOKEN:
        return
    try:
        me = _call("getMe")
        username = me["result"]["username"]
        _call("deleteWebhook")  # getUpdates does not work while a webhook is set
    except Exception as e:
        print(f"[telegram] bot not started: {type(e).__name__}", flush=True)
        return
    threading.Thread(target=poll, daemon=True).start()
    threading.Thread(target=set_admin_menu, daemon=True).start()
    print(f"[telegram] bot @{username} is polling", flush=True)
