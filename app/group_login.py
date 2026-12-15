"""Login to /grupa with Telegram instead of one shared password (Andrey, 15.12.2026). Docs: docs/features/group-api.md.

Who: config.GROUP_COORDINATORS names each group's coordinators (Telegram username or user id); their row in
group_members is made at their first login. A coordinator invites the others on /grupa/tim with a one-time link
t.me/<bot>?start=gi<code> (INVITE_HOURS); pressing Start in the bot makes that Telegram account a member, and the
coordinator gets a message. A coordinator removes members on /grupa/tim; Andrey removes a coordinator by taking them
out of the config: their access ends with the next request.

Login: /grupa without a session makes a login: a code for the link t.me/<bot>?start=gl<code>, and a secret in a cookie
of this browser (only its hash is stored). The bot asks the member "log in on <device>?"; "yes" marks the login, and the
page (app.js polls /grupa/prijava/stanje) goes on to /grupa/prijava/dalje, which trades the secret for a session of
config.GROUP_SESSION_DAYS. The link alone, forwarded or copied, logs nobody in: the secret stays in the browser that
asked for it.

Session: a random token in an HttpOnly cookie, its hash in group_sessions; on every request checked against the member
(still there, a coordinator still in the config). The group's password (GROUP_WEB_PASSWORDS, while it is still set)
gives a session without a member, valid while that password stays in the config.
"""
from __future__ import annotations

import hashlib
import secrets
import time

import config
import db
import i18n
from group_records import WHO_MAX

LOGIN, INVITE = "gl", "gi"  # start parameters: prefix + 32 hex characters (a report's start code is 16 long)
LOGIN_MINUTES = 10
INVITE_HOURS = 48
OPEN_INVITES = 20           # per coordinator at a time
PASSWORD_HOURS = 24         # a password session (its cookie also ends when the browser closes)
NAME_MAX = 60
SEEN_EVERY = 300            # last_seen is written at most this often


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _code() -> str:
    return secrets.token_hex(16)


def device(ua: str | None) -> str:
    """"Chrome, Android" from a User-Agent: shown in the bot before "yes, it is me", and on /grupa/tim."""
    ua = ua or ""
    browser = next((n for k, n in (("SamsungBrowser", "Samsung Internet"), ("Edg", "Edge"), ("OPR/", "Opera"),
                                   ("Firefox/", "Firefox"), ("FxiOS", "Firefox"), ("CriOS", "Chrome"),
                                   ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), "")
    system = next((n for k, n in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                  ("Windows", "Windows"), ("Mac OS X", "Mac"), ("Linux", "Linux")) if k in ua), "")
    return ", ".join(x for x in (browser, system) if x) or "?"


def _person(user: dict) -> tuple[str, str]:
    name = " ".join(f"{user.get('first_name') or ''} {user.get('last_name') or ''}".split())[:NAME_MAX]
    return name or "?", (user.get("username") or "").lower()


def who(m) -> str:
    """A member as the history names them: "Ana Petrović @ana" (at most WHO_MAX)."""
    name, uname = m["name"], m["username"]
    if uname and len(uname) + 5 <= WHO_MAX:
        return f"{name[:WHO_MAX - len(uname) - 2].strip()} @{uname}"
    return name[:WHO_MAX]


def coordinator_of(tg_id, username) -> str | None:
    """The group whose coordinator this Telegram account is, by user id or username."""
    for grp, people in config.GROUP_COORDINATORS.items():
        if str(tg_id) in people or (username and username.lower() in people):
            return grp
    return None


def _valid(m) -> bool:
    """Still allowed in: the group still has coordinators in the config, and a coordinator is still one of them."""
    if m is None or m["grp"] not in config.GROUP_COORDINATORS:
        return False
    return m["role"] != "coord" or coordinator_of(m["tg_id"], m["username"]) == m["grp"]


def _member(c, user: dict, lang: str):
    """The member row of a Telegram user who writes to the bot, refreshed (name, username, language); a coordinator's
    row is made here at their first visit. None: no access."""
    tg_id = user["id"]
    name, uname = _person(user)
    m = c.execute("SELECT * FROM group_members WHERE tg_id=?", (tg_id,)).fetchone()
    grp = coordinator_of(tg_id, uname)
    if m is None and grp:
        # A username can change hands: one already bound to another coordinator's account is not taken over.
        if uname and c.execute("SELECT 1 FROM group_members WHERE username=? AND role='coord' AND tg_id<>?",
                               (uname, tg_id)).fetchone():
            return None
        c.execute("INSERT INTO group_members (tg_id, grp, name, username, role, lang, created_at) "
                  "VALUES (?, ?, ?, ?, 'coord', ?, ?)", (tg_id, grp, name, uname or None, lang, time.time()))
    elif m is not None:
        role = "coord" if grp == m["grp"] else m["role"]
        c.execute("UPDATE group_members SET name=?, username=?, lang=?, role=? WHERE tg_id=?",
                  (name, uname or None, lang, role, tg_id))
    m = c.execute("SELECT * FROM group_members WHERE tg_id=?", (tg_id,)).fetchone()
    return m if _valid(m) else None


def name_of(user: dict) -> str:
    """"Ana Petrović @ana": who switched something, in the others' notices."""
    name, uname = _person(user)
    return f"{name} @{uname}" if uname else name


def is_coordinator(user: dict) -> bool:
    """A Telegram user who writes to the bot is one of the coordinators in the config (by id or username; a username
    bound to another coordinator's account does not count). They may open and close the site in the bot."""
    tg_id, uname = user.get("id"), (user.get("username") or "").lower()
    if not tg_id or coordinator_of(tg_id, uname) is None:
        return False
    with db.tx() as c:
        return not (uname and c.execute("SELECT 1 FROM group_members WHERE username=? AND role='coord' AND tg_id<>?",
                                        (uname, tg_id)).fetchone())


def coordinator_chats() -> list[tuple[int, str]]:
    """(chat id, language) of every coordinator who has written to the bot."""
    with db.tx() as c:
        rows = c.execute("SELECT * FROM group_members WHERE role='coord'").fetchall()
    return [(m["tg_id"], m["lang"] or i18n.DEFAULT) for m in rows if _valid(m)]


def member_of(tg_id: int):
    with db.tx() as c:
        m = c.execute("SELECT * FROM group_members WHERE tg_id=?", (tg_id,)).fetchone()
    return m if _valid(m) else None


# ---------------------------------------------------------------- the browser's side

def new_login(ua: str | None) -> tuple[str, str]:
    """(code for the t.me link, secret for this browser's cookie)."""
    t = time.time()
    code, secret = _code(), secrets.token_urlsafe(32)
    with db.tx() as c:
        c.execute("DELETE FROM group_logins WHERE expires_at < ?", (t,))
        c.execute("INSERT INTO group_logins (code, secret_hash, device, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                  (code, _hash(secret), device(ua), t, t + LOGIN_MINUTES * 60))
    return code, secret


def pending(secret: str | None):
    """This browser's login that has not expired, or None."""
    if not secret:
        return None
    with db.tx() as c:
        return c.execute("SELECT * FROM group_logins WHERE secret_hash=? AND expires_at >= ?",
                         (_hash(secret), time.time())).fetchone()


def finish(secret: str | None, ua: str | None) -> str | None:
    """The session token for a login the member confirmed in the bot (the login is used up), else None."""
    if not secret:
        return None
    t = time.time()
    with db.tx() as c:
        row = c.execute("SELECT * FROM group_logins WHERE secret_hash=? AND expires_at >= ? AND tg_id IS NOT NULL",
                        (_hash(secret), t)).fetchone()
        if row is None:
            return None
        c.execute("DELETE FROM group_logins WHERE code=?", (row["code"],))
        m = c.execute("SELECT * FROM group_members WHERE tg_id=?", (row["tg_id"],)).fetchone()
        if not _valid(m):
            return None
        c.execute("UPDATE group_members SET last_seen=? WHERE tg_id=?", (t, m["tg_id"]))
        return _new_session(c, m["grp"], m["tg_id"], ua, config.GROUP_SESSION_DAYS * 86400)


def password_session(grp: str, ua: str | None) -> str:
    with db.tx() as c:
        return _new_session(c, grp, None, ua, PASSWORD_HOURS * 3600)


def _new_session(c, grp, tg_id, ua, seconds) -> str:
    t = time.time()
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM group_sessions WHERE expires_at < ?", (t,))
    c.execute("INSERT INTO group_sessions (token_hash, grp, tg_id, device, created_at, expires_at, last_seen) "
              "VALUES (?, ?, ?, ?, ?, ?, ?)", (_hash(token), grp, tg_id, device(ua), t, t + seconds, t))
    return token


def session(token: str | None) -> dict | None:
    """{"grp", "member"} of a session cookie that is still good; member is None for a password session."""
    if not token:
        return None
    t = time.time()
    with db.tx() as c:
        s = c.execute("SELECT * FROM group_sessions WHERE token_hash=? AND expires_at >= ?", (_hash(token), t)).fetchone()
        if s is None:
            return None
        if s["tg_id"] is None:
            return {"grp": s["grp"], "member": None} if s["grp"] in config.GROUP_WEB_PASSWORDS else None
        m = c.execute("SELECT * FROM group_members WHERE tg_id=?", (s["tg_id"],)).fetchone()
        if not _valid(m):
            return None
        if (s["last_seen"] or 0) < t - SEEN_EVERY:
            c.execute("UPDATE group_sessions SET last_seen=? WHERE id=?", (t, s["id"]))
            c.execute("UPDATE group_members SET last_seen=? WHERE tg_id=?", (t, m["tg_id"]))
        return {"grp": m["grp"], "member": dict(m)}


def end_session(token: str | None):
    if token:
        with db.tx() as c:
            c.execute("DELETE FROM group_sessions WHERE token_hash=?", (_hash(token),))


def end_all(tg_id: int) -> int:
    """Logs a member out in every browser (/odjava in the bot). How many sessions there were."""
    with db.tx() as c:
        return c.execute("DELETE FROM group_sessions WHERE tg_id=?", (tg_id,)).rowcount


# ---------------------------------------------------------------- coordinators: /grupa/tim

def create_invite(grp: str, by: int) -> str | None:
    """A one-time invite code; None when this coordinator already has OPEN_INVITES unused ones."""
    t = time.time()
    with db.tx() as c:
        c.execute("DELETE FROM group_invites WHERE expires_at < ?", (t,))
        if c.execute("SELECT COUNT(*) FROM group_invites WHERE created_by=?", (by,)).fetchone()[0] >= OPEN_INVITES:
            return None
        code = _code()
        c.execute("INSERT INTO group_invites (code, grp, created_by, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                  (code, grp, by, t, t + INVITE_HOURS * 3600))
    return code


def invites(grp: str) -> list[dict]:
    with db.tx() as c:
        return [dict(r) for r in c.execute(
            "SELECT i.code, i.created_at, i.expires_at, m.name AS by_name FROM group_invites i "
            "JOIN group_members m ON m.tg_id = i.created_by WHERE i.grp=? AND i.expires_at >= ? "
            "ORDER BY i.created_at DESC", (grp, time.time()))]


def cancel_invite(grp: str, code: str) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM group_invites WHERE grp=? AND code=?", (grp, code)).rowcount > 0


def members(grp: str) -> list[dict]:
    """The group's members, coordinators first; each with who invited them and how many browsers are logged in."""
    with db.tx() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT m.*, i.name AS invited_by_name, (SELECT COUNT(*) FROM group_sessions s WHERE s.tg_id = m.tg_id "
            "AND s.expires_at >= ?) AS sessions FROM group_members m LEFT JOIN group_members i ON i.tg_id = m.invited_by "
            "WHERE m.grp=? ORDER BY m.role='coord' DESC, m.name COLLATE NOCASE", (time.time(), grp))]
    return [m for m in rows if _valid(m)]


def remove_member(grp: str, tg_id) -> bool:
    """A volunteer (not a coordinator) out of the group: their sessions end at once (foreign key)."""
    try:
        tg_id = int(tg_id)
    except (TypeError, ValueError):
        return False
    with db.tx() as c:
        return c.execute("DELETE FROM group_members WHERE grp=? AND tg_id=? AND role='member'", (grp, tg_id)).rowcount > 0


def cleanup():
    t = time.time()
    with db.tx() as c:
        c.execute("DELETE FROM group_logins WHERE expires_at < ?", (t,))
        c.execute("DELETE FROM group_sessions WHERE expires_at < ?", (t,))
        c.execute("DELETE FROM group_invites WHERE expires_at < ?", (t,))


# ---------------------------------------------------------------- the bot's side (telegram_bot.py)

def bot_start(user: dict, arg: str, lang: str) -> dict | None:
    """/start with a login or an invite code. None: not ours (a report's code). Otherwise
    {"text", "buttons" (inline keyboard or None), "tell": [(chat id, text), ...]}."""
    if len(arg) != 34 or arg[:2] not in (LOGIN, INVITE) or not all(ch in "0123456789abcdef" for ch in arg[2:]):
        return None
    kind, code = arg[:2], arg[2:]
    t = time.time()
    out = {"text": "", "buttons": None, "tell": []}
    with db.tx() as c:
        if kind == LOGIN:
            row = c.execute("SELECT * FROM group_logins WHERE code=? AND expires_at >= ? AND tg_id IS NULL",
                            (code, t)).fetchone()
            if row is None:
                out["text"] = i18n.t(lang, "grp_tg_login_old")
            elif _member(c, user, lang) is None:
                out["text"] = i18n.t(lang, "grp_tg_no_access")
            else:
                out["text"] = i18n.t(lang, "grp_tg_login_ask", device=row["device"], url=f"{config.BASE_URL}/grupa")
                out["buttons"] = {"inline_keyboard": [[
                    {"text": i18n.t(lang, "grp_tg_yes"), "callback_data": f"{LOGIN}:{code}:y"},
                    {"text": i18n.t(lang, "grp_tg_no"), "callback_data": f"{LOGIN}:{code}:n"}]]}
            return out
        inv = c.execute("SELECT * FROM group_invites WHERE code=? AND expires_at >= ?", (code, t)).fetchone()
        inviter = inv and c.execute("SELECT * FROM group_members WHERE tg_id=?", (inv["created_by"],)).fetchone()
        if inv is None or not _valid(inviter) or inviter["role"] != "coord":
            out["text"] = i18n.t(lang, "grp_tg_invite_old")
            return out
        now_member = _member(c, user, lang)
        if now_member is not None:
            out["text"] = i18n.t(lang, "grp_tg_invite_already", url=f"{config.BASE_URL}/grupa")
            return out
        name, uname = _person(user)
        c.execute("DELETE FROM group_members WHERE tg_id=?", (user["id"],))  # a former coordinator or another group
        c.execute("INSERT INTO group_members (tg_id, grp, name, username, role, lang, invited_by, created_at) "
                  "VALUES (?, ?, ?, ?, 'member', ?, ?, ?)",
                  (user["id"], inv["grp"], name, uname or None, lang, inviter["tg_id"], t))
        c.execute("DELETE FROM group_invites WHERE code=?", (code,))
    out["text"] = i18n.t(lang, "grp_tg_welcome", url=f"{config.BASE_URL}/grupa")
    out["tell"].append((inviter["tg_id"], i18n.t(inviter["lang"] or i18n.DEFAULT, "grp_tg_joined",
                                                 name=f"{name} @{uname}" if uname else name)))
    return out


def bot_answer(user: dict, data: str, lang: str) -> str | None:
    """A press on "yes, it is me" / "no" under a login question ("gl:<code>:y|n"): the new text of that message."""
    _, code, yes = (data.split(":") + ["", ""])[:3]
    with db.tx() as c:
        row = c.execute("SELECT * FROM group_logins WHERE code=? AND expires_at >= ? AND tg_id IS NULL",
                        (code, time.time())).fetchone()
        if row is None:
            return i18n.t(lang, "grp_tg_login_old")
        if yes != "y":
            c.execute("DELETE FROM group_logins WHERE code=?", (code,))
            return i18n.t(lang, "grp_tg_login_no")
        m = _member(c, user, lang)
        if m is None:
            return i18n.t(lang, "grp_tg_no_access")
        c.execute("UPDATE group_logins SET tg_id=? WHERE code=?", (m["tg_id"], code))
    return i18n.t(lang, "grp_tg_login_ok")
