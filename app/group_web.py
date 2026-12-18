"""Web pages for a volunteer group's own animals: /grupa (Andrey, 14.12.2026).

Until the group has a front end of its own, its volunteers work with what the group uploaded through /api/v1
(group_api.py) here: the lists "searched for" and "found", an animal's card (photos, description, area, link, its
status, the people looking for it, the animals of the other kind that look alike and who was shown which), the people
looking for animals ("seekers": owners) with their cards, and the history of every change. The data goes through
group_records.py only. Forms are plain POSTs (no JS): saved -> 303 back to the page, at the form, with "saved"; an
error -> the same page again with the error at the form and what was typed kept.

The volunteer's name for the history: typed into the first form they save, then kept in a cookie (a year, Path=/grupa,
SameSite=Strict, HttpOnly); "change" next to it on every page.

Access (15.12.2026): a session cookie from the login with Telegram (group_login.py; the group's coordinators in
GROUP_COORDINATORS invite the others), or HTTP Basic with the group's name and its one password in GROUP_WEB_PASSWORDS
(separate from the API key, which never reaches a browser) while that is still set. With coordinators set, a browser
without a session gets the login page, and the password is taken only at /grupa/lozinka (turned into a session);
without coordinators, Basic on every page as before. Neither set: /grupa answers 404. A group sees
only its own animals and photos. Wrong passwords are counted per IP like /admin's (ADMIN_MAX_FAILS within
ADMIN_FAIL_WINDOW, then 429), in a counter of their own. No links to /grupa on the site; noindex.
Docs: docs/features/group-api.md.
"""
from __future__ import annotations

import os
import hashlib
import json
import re
import secrets
import threading
import time
from collections import deque
from urllib.parse import parse_qs, quote, unquote, urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import config
import db
import group_api
import group_login as gl
import group_records as gr
import i18n
import telegram_bot
from group_records import RecordError

PER_PAGE = 60
SIMILAR = 10
FOUND_SEEKERS = 20
PAIRS_PER_LOST = 5  # the "Pairs" tab: the best found ones of each lost animal still searched for
PAIRS_SHOWN = 100   # ... and at most this many pairs already shown to someone
CLOSED_FOUND = ("returned", "dead")  # found animals that are no longer anybody's pair  # results of "link an existing person" on an animal's card
WHO_COOKIE = "grupa_ime"
SESSION_COOKIE = "grupa_s"   # group_login session token
LOGIN_COOKIE = "grupa_p"     # the secret of this browser's login waiting for "yes" in the bot
LOGINS_PER_IP = 20           # new logins per IP within LOGIN_WINDOW (each one is a row)
LOGIN_WINDOW = 600
# Where a form goes back to: one of our own /grupa pages (never another site: "//x", "\\x").
BACK_RE = re.compile(r"/grupa(?:/[a-z/-]+)?(?:\?[A-Za-z0-9_.:%&=+-]*)?")
KEY_RE = re.compile(r"[A-Za-z0-9_.:-]{1,80}")  # a form's key: its anchor on the page and where its message goes
TG_RE = re.compile(r"@?[A-Za-z0-9_]{5,32}")
# RecordError codes -> the message at the form
ERRORS = {"no_who": "grp_err_who", "who_too_long": "grp_err_long", "empty_seeker": "grp_err_empty",
          "name_too_long": "grp_err_long", "phone_too_long": "grp_err_long", "telegram_too_long": "grp_err_long",
          "note_too_long": "grp_err_long", "not_found": "grp_err_not_found", "no_animal": "grp_err_no_animal",
          "need_lost": "grp_err_need_lost", "need_found": "grp_err_need_found", "bad_result": "grp_err_result",
          "no_seeker": "grp_err_pick_seeker", "dup_phone": "grp_err_dup_phone",
          "place_too_long": "grp_err_long", "keeper_too_long": "grp_err_long"}
# Every answer under /grupa, errors too: descriptions may hold the owners' contacts.
HEADERS = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"}

router = APIRouter(prefix="/grupa")
_basic = HTTPBasic(auto_error=False)
_fails: dict[str, deque] = {}  # IP -> times of its wrong /grupa passwords
_fails_lock = threading.Lock()
_logins: dict[str, deque] = {}  # IP -> times of its new logins
_tpl = None  # main.tpl


class LoginNeeded(Exception):
    """No session and no password: the login page instead of the page asked for."""


def install(app: FastAPI, tpl):
    global _tpl
    _tpl = tpl
    app.include_router(router)
    app.add_exception_handler(LoginNeeded, lambda request, e: _login_page(request))


def _error(status: int, **headers):
    return HTTPException(status, headers={**HEADERS, **headers})


def _cookie(request: Request, resp: Response, name: str, value: str, max_age: int | None):
    resp.set_cookie(name, value, max_age=max_age, path="/grupa", samesite="lax", httponly=True,
                    secure=request.url.scheme == "https")


def group_only(request: Request, cred: HTTPBasicCredentials | None = Depends(_basic)) -> str:
    """The group of the request's session (request.state.member: the member, None with the password), else the group
    whose name and password came with it."""
    if not config.group_web_on():
        raise _error(404)
    s = gl.session(request.cookies.get(SESSION_COOKIE))
    request.state.member = s["member"] if s else None
    if s:
        grp = s["grp"]
    elif config.GROUP_COORDINATORS:
        # Login with Telegram is on: a password the browser remembered and sends by itself is not taken here, or
        # "Log out" could never log out (Andrey, 15.12.2026). The password works only through /grupa/lozinka.
        raise LoginNeeded()
    else:
        grp = _password_group(request, cred, login_page=False)
    # The browser re-sends its cookie and Basic credentials on its own, so a foreign page could make a logged-in
    # volunteer's browser POST here (CSRF): refused by Sec-Fetch-Site, as in main.admin_only (Origin is "null" under
    # no-referrer). The session cookie is SameSite=Lax as well.
    if request.method != "GET" and request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise _error(403)
    return grp


def _password_group(request: Request, cred: HTTPBasicCredentials | None, login_page: bool) -> str:
    """The group whose name and password came with the request. Only wrong passwords count against the IP (a request
    without any is the browser's first visit: the login page, or the Basic prompt)."""
    if cred is None and login_page:
        raise LoginNeeded()
    ip = request.client.host if request.client else "?"
    t = time.time()
    with _fails_lock:
        for old in [k for k, v in _fails.items() if not v or v[-1] < t - config.ADMIN_FAIL_WINDOW]:
            del _fails[old]
        fails = _fails.get(ip)
        while fails and fails[0] < t - config.ADMIN_FAIL_WINDOW:
            fails.popleft()
        if fails and len(fails) >= config.ADMIN_MAX_FAILS:
            raise _error(429, **{"Retry-After": str(int(fails[0] + config.ADMIN_FAIL_WINDOW - t) + 1)})
        if cred is None:
            raise _error(401, **{"WWW-Authenticate": 'Basic realm="grupa", charset="UTF-8"'})
        grp = None
        for name, password in config.GROUP_WEB_PASSWORDS.items():
            same_name = secrets.compare_digest(cred.username.encode(), name.encode())
            if secrets.compare_digest(cred.password.encode(), password.encode()) and same_name:
                grp = name
        if grp is None:
            _fails.setdefault(ip, deque()).append(t)
            raise _error(401, **{"WWW-Authenticate": 'Basic realm="grupa", charset="UTF-8"'})
        _fails.pop(ip, None)
    return grp


def _day(t: float) -> str:
    return time.strftime("%d.%m.%Y", time.localtime(t))


def _card_url(ext_id: str) -> str:
    return f"/grupa/zivotinja?id={quote(ext_id, safe='')}"


def _photo_url(ext_id: str, n: int) -> str:
    return f"/grupa/foto?id={quote(ext_id, safe='')}&n={n}"


def _seeker_url(sid) -> str:
    return f"/grupa/osoba?id={int(sid)}"


def _own(grp: str, ext_id: str):
    """The group's animal by its own id; another group's animal is as missing as one that is not there."""
    if not group_api.ID_RE.fullmatch(ext_id or ""):
        raise _error(404)
    with db.tx() as c:
        a = c.execute("SELECT * FROM group_animals WHERE grp=? AND ext_id=?", (grp, ext_id)).fetchone()
    if a is None:
        raise _error(404)
    return a


def _thumb(grp: str, ext_id: str) -> str | None:
    try:
        return _photo_url(ext_id, 1) if _own(grp, ext_id)["stored"] else None
    except HTTPException:
        return None


def _lang(request: Request) -> str:
    return getattr(request.state, "lang", i18n.DEFAULT)


def _member(request: Request) -> dict | None:
    return getattr(request.state, "member", None)


def _me(request: Request) -> str:
    """Who the history names: the member logged in with Telegram, else the name typed and kept in the cookie, "" if
    none (or not a usable name)."""
    if _member(request):
        return gl.who(_member(request))
    raw = request.cookies.get(WHO_COOKIE)
    try:
        return gr.who_of(unquote(raw)) if raw else ""
    except RecordError:
        return ""


def _tel(phone) -> str | None:
    """tel: link of a phone as typed: its digits only, with the leading + kept."""
    p = (phone or "").strip()
    d = re.sub(r"\D", "", p)
    return ("tel:+" if p.startswith("+") else "tel:") + d if d else None


def _tg(nick) -> str | None:
    """t.me link of a Telegram nick, only if it looks like one; anything else stays text."""
    return f"https://t.me/{nick.lstrip('@')}" if nick and TG_RE.fullmatch(nick) else None


def _tel_in(text) -> str | None:
    """tel: link of the first phone number in a free text ("Ana 064 123 4567"), if there is one (6+ digits)."""
    for m in re.finditer(r"\+?\d[\d ()/.-]{4,}\d", text or ""):
        if len(re.sub(r"\D", "", m.group())) >= 6:
            return _tel(m.group())
    return None


def _label(s: dict) -> str:
    return s.get("name") or s.get("phone") or s.get("telegram") or f"#{s['id']}"


def _status_key(kind: str, status: str) -> str:
    return f"grp_st_{kind}_{status}"


def _counts(grp: str) -> dict:
    with db.tx() as c:
        counts = {r["kind"]: r["n"] for r in c.execute(
            "SELECT kind, COUNT(*) n FROM group_animals WHERE grp=? GROUP BY kind", (grp,))}
    counts["seekers"] = gr.list_seekers(grp, limit=1)[1]
    return counts


def _page(request: Request, name: str, ctx: dict, bad: dict | None = None):
    """A /grupa page. bad: {"form": key, "error": text, "v": what was typed} after a form that was not saved."""
    def fv(key, field, default=""):
        return bad["v"].get(field, "") if bad and bad["form"] == key else ("" if default is None else default)

    def ferr(key):
        return bad["error"] if bad and bad["form"] == key else ""

    m = _member(request)
    base = {"grp": ctx.get("grp"), "me": _me(request), "member": m, "coord": bool(m and m["role"] == "coord"),
            "bad": bad, "fv": fv, "ferr": ferr, "tel": _tel, "tg": _tg,
            "label": _label, "saved": request.query_params.get("sacuvano", "") if request.method == "GET" else ""}
    return _tpl.TemplateResponse(request, name, {**base, **ctx}, status_code=400 if bad else 200, headers=HEADERS)


def _plan_text(lang: str, w: dict, plan: list[dict]) -> str:
    parts = []
    for p in plan:
        if p["record"] == "animal":
            kind = "found" if p["status"] == "returned" else "lost"
            parts.append(f"#{p['id']} — {i18n.t(lang, _status_key(kind, p['status']))}")
        else:
            parts.append(f"{w['seeker_name'] or w['seeker_phone'] or '#' + str(w['seeker'])} — "
                         f"{i18n.t(lang, 'grp_ss_' + p['status'])}")
    return ", ".join(parts)


def _with_plans(request: Request, grp: str, showings: list[dict]) -> list[dict]:
    """Showings with "plan": what the "it is the one" button would still change (only for the result "yes")."""
    for w in showings:
        plan = gr.return_plan(grp, w["id"]) if w["result"] == "yes" else []
        w["plan"] = _plan_text(_lang(request), w, plan) if plan else ""
    return showings


def _history(lang: str, rows: list[dict], *, names: dict | None = None, kind: str | None = None) -> list[dict]:
    """History lines in words. names (an animal's page): seeker id -> name, for the showings and links of its seekers;
    without it (a seeker's page) a showing names the animal."""
    def word(what, x, on_seeker):
        if x is None:
            return ""
        key = None
        if what == "status":
            keys = ["grp_ss_" + x] if on_seeker else [_status_key(k, x) for k in (kind, "lost", "found") if k]
            key = next((k for k in keys if k in i18n.T), None)
        elif what in ("showing", "result"):
            key = "grp_res_" + x
        elif what in ("kind", "uploaded"):
            key = "kind_" + x
        elif what == "species":
            key = "sp_" + x
        elif what == "sex":
            key = "grp_sex_" + x
        elif what in ("link", "unlink"):
            return "" if names is not None else f"#{x}"
        return i18n.t(lang, key) if key in i18n.T else x

    out = []
    for h in rows:
        what = h["what"]
        if what == "link" and h["seeker"] is None:
            what = "url"  # the animal's source link changed (from the API), not a seeker linked
        elif what == "created" and h["seeker"] is None:
            what = "uploaded"  # an animal (from the API), not a seeker
        on_seeker = h["seeker"] is not None and h["animal"] is None and h["showing"] is None
        about = ""
        if names is not None and h["seeker"] is not None:
            about = names.get(h["seeker"]) or f"#{h['seeker']}"
        elif names is None and h["showing"] is not None and h["animal"]:
            about = f"#{h['animal']}"
        out.append({"what": i18n.t(lang, "grp_h_" + what) if "grp_h_" + what in i18n.T else what, "about": about,
                    "old": word(what, h["old"], on_seeker), "new": word(what, h["new"], on_seeker),
                    "who": h["who"], "at": h["at"]})
    return out


# ---------------------------------------------------------------- pages (GET, and again after a form that failed)

def _list_page(request: Request, grp: str, kind: str, strana: str, bad=None):
    kind = kind if kind in group_api.KINDS else "lost"
    counts = _counts(grp)
    pages = max(1, -(-counts.get(kind, 0) // PER_PAGE))
    page = min(max(int(strana) if strana.isdigit() else 1, 1), pages)
    with db.tx() as c:
        rows = c.execute("SELECT * FROM group_animals WHERE grp=? AND kind=? ORDER BY created_at DESC, id DESC "
                         "LIMIT ? OFFSET ?", (grp, kind, PER_PAGE, (page - 1) * PER_PAGE)).fetchall()
    items = [{"id": a["ext_id"], "species": a["species"], "area": a["area"] or "", "day": _day(a["created_at"]),
              "sex": a["sex"] or "", "url": _card_url(a["ext_id"]), "thumb": _photo_url(a["ext_id"], 1) if a["stored"] else None,
              "st": _status_key(kind, gr.animal_status(a))} for a in rows]
    return _page(request, "group_list.html", {"grp": grp, "kind": kind, "counts": counts, "items": items,
                                              "page": page, "pages": pages,
                                              "here": f"/grupa?kind={kind}" + (f"&strana={page}" if page > 1 else "")},
                 bad)


def _animal_page(request: Request, grp: str, ext_id: str, bad=None):
    a = _own(grp, ext_id)
    kind = a["kind"]
    rec = gr.animal_records(grp, ext_id)
    other = "found" if kind == "lost" else "lost"
    similar = [{"id": s["id"], "species": s["species"], "area": s["area"], "level": s["level"],
                "score": s["score"], "url": _card_url(s["id"]), "sex": s["sex"], "sex_mismatch": s["sex_mismatch"],
                "thumb": _photo_url(s["id"], 1) if s["photo_urls"] else None,
                "st": _status_key(other, s["status"]) if s.get("status") else None}
               for s in group_api.similar_to(grp, a, "other", SIMILAR)]
    showings = _with_plans(request, grp, rec["showings"])
    shown: dict[str, list] = {}
    for w in showings:
        shown.setdefault(w["animal"], []).append(w)
    if kind == "found":  # "we showed it" from here too: to a seeker of a similar lost animal
        for it in similar:
            it["seekers"] = gr.animal_records(grp, it["id"])["seekers"]
            mine = {s["id"] for s in it["seekers"]}
            shown[it["id"]] = [w for w in showings if w["lost"] == it["id"] or w["seeker"] in mine]
    names = {s["id"]: _label(s) for s in rec["seekers"]}
    for w in showings:
        names.setdefault(w["seeker"], w["seeker_name"] or w["seeker_phone"] or f"#{w['seeker']}")
    q = request.query_params.get("trazi", "").strip()[:80] if request.method == "GET" else ""
    candidates = None
    if q and kind == "lost":
        linked = set(names)
        candidates = [s for s in gr.find_seekers(grp, q) if s["id"] not in linked][:FOUND_SEEKERS]
    return _page(request, "group_animal.html", {
        "grp": grp, "a": a, "added": _day(a["created_at"]), "updated": _day(a["updated_at"]),
        "keeper_tel": _tel_in(a["keeper"]),
        "photos": [_photo_url(a["ext_id"], n) for n in range(1, (a["stored"] or 0) + 1)], "similar": similar,
        "status": rec["status"], "statuses": gr.STATUSES[kind], "seekers": rec["seekers"], "showings": showings,
        "shown": shown, "q": q, "candidates": candidates, "here": _card_url(ext_id),
        "hist": _history(_lang(request), gr.history(grp, animal=ext_id), names=names, kind=kind)}, bad)


def _pair_key(lost: str, found: str) -> str:
    """A pair's form key and anchor (ids may be long; KEY_RE allows 80 characters)."""
    return "p" + hashlib.sha1(f"{lost}\0{found}".encode()).hexdigest()[:12]  # nosec B324: a name, not security


def _pairs_page(request: Request, grp: str, strana: str, bad=None):
    """Possible pairs of the group: each lost animal still searched for with its best found ones of high or medium
    level (medium includes the nearest few, group_api._results; not returned, not dead). Not shown to anybody yet first (high, then by score), then those shown."""
    with db.tx() as c:
        lost = c.execute("SELECT * FROM group_animals WHERE grp=? AND kind='lost' ORDER BY created_at DESC, id DESC",
                         (grp,)).fetchall()
    new, done = [], []
    for a in lost:
        if gr.animal_status(a) != "searching":
            continue
        cand = [s for s in group_api.similar_to(grp, a, "other", PAIRS_PER_LOST)
                if s["level"] != "low" and s["status"] not in CLOSED_FOUND]
        if not cand:
            continue
        rec = gr.animal_records(grp, a["ext_id"])
        side = {"id": a["ext_id"], "area": a["area"] or "", "url": _card_url(a["ext_id"]),
                "thumb": _photo_url(a["ext_id"], 1) if a["stored"] else None}
        for s in cand:
            shown = [w for w in rec["showings"] if w["animal"] == s["id"]]
            (done if shown else new).append({
                "key": _pair_key(a["ext_id"], s["id"]), "lost": side, "level": s["level"], "score": s["score"],
                "found": {"id": s["id"], "area": s["area"], "url": _card_url(s["id"]),
                          "thumb": _photo_url(s["id"], 1) if s["photo_urls"] else None,
                          "st": _status_key("found", s["status"]), "place": s["place"], "keeper": s["keeper"],
                          "keeper_tel": _tel_in(s["keeper"])},
                "seekers": rec["seekers"], "shown": shown})
    new.sort(key=lambda p: (p["level"] != "high", -p["score"]))
    done.sort(key=lambda p: -max(w["updated_at"] for w in p["shown"]))
    pages = max(1, -(-len(new) // PER_PAGE))
    page = min(max(int(strana) if strana.isdigit() else 1, 1), pages)
    return _page(request, "group_pairs.html", {
        "grp": grp, "counts": _counts(grp), "new": new[(page - 1) * PER_PAGE:page * PER_PAGE], "total": len(new),
        "done": done[:PAIRS_SHOWN], "page": page, "pages": pages,
        "here": "/grupa/parovi" + (f"?strana={page}" if page > 1 else "")}, bad)


def _seekers_page(request: Request, grp: str, status: str, q: str, strana: str, bad=None):
    status = status if status in gr.SEEKER_STATUSES else ""
    q = (q or "").strip()[:80]
    page = pages = 1
    if q:
        items = [s for s in gr.find_seekers(grp, q) if not status or s["status"] == status]
    else:
        total = gr.list_seekers(grp, status or None, limit=1)[1]
        pages = max(1, -(-total // PER_PAGE))
        page = min(max(int(strana) if strana.isdigit() else 1, 1), pages)
        items = gr.list_seekers(grp, status or None, (page - 1) * PER_PAGE, PER_PAGE)[0]
    here = "/grupa/ljudi" + ("?status=" + status if status else "")
    return _page(request, "group_seekers.html", {
        "grp": grp, "counts": _counts(grp), "items": items, "status": status, "statuses": gr.SEEKER_STATUSES,
        "q": q, "page": page, "pages": pages, "here": here}, bad)


def _seeker_page(request: Request, grp: str, sid: str, bad=None):
    try:
        s = gr.get_seeker(grp, sid)
    except RecordError:
        raise _error(404)
    for a in s["animals"]:
        a.update(url=_card_url(a["id"]), thumb=_thumb(grp, a["id"]), st=_status_key(a["kind"], a["status"]))
    showings = _with_plans(request, grp, s["showings"])
    for w in showings:
        w["thumb"] = _thumb(grp, w["animal"])
    return _page(request, "group_seeker.html", {
        "grp": grp, "s": s, "showings": showings, "statuses": gr.SEEKER_STATUSES, "here": _seeker_url(s["id"]),
        "hist": _history(_lang(request), gr.history(grp, seeker=s["id"]))}, bad)


def _new_page(request: Request, grp: str, bad=None):
    return _page(request, "group_seeker_new.html", {"grp": grp, "here": "/grupa/osoba/nova"}, bad)


def _name_page(request: Request, grp: str, back: str, bad=None):
    return _page(request, "group_name.html", {"grp": grp, "here": "/grupa/ime",
                                              "back": back if BACK_RE.fullmatch(back or "") else "/grupa"}, bad)


def _again(request: Request, grp: str, back: str, bad: dict):
    """The page a form came from (its "nazad"), again, with the form's error and what was typed."""
    u = urlsplit(back)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if u.path == "/grupa/zivotinja":
        return _animal_page(request, grp, q.get("id", ""), bad)
    if u.path == "/grupa/osoba":
        return _seeker_page(request, grp, q.get("id", ""), bad)
    if u.path == "/grupa/osoba/nova":
        return _new_page(request, grp, bad)
    if u.path == "/grupa/parovi":
        return _pairs_page(request, grp, q.get("strana", "1"), bad)
    if u.path == "/grupa/ljudi":
        return _seekers_page(request, grp, q.get("status", ""), "", "1", bad)
    if u.path == "/grupa/ime":
        return _name_page(request, grp, bad["v"].get("dalje", ""), bad)
    return _list_page(request, grp, q.get("kind", "lost"), q.get("strana", "1"), bad)


@router.get("", response_class=HTMLResponse)
def animals(request: Request, kind: str = "lost", strana: str = "1", grp: str = Depends(group_only)):
    return _list_page(request, grp, kind, strana)


@router.get("/zivotinja", response_class=HTMLResponse)
def animal(request: Request, id: str = "", grp: str = Depends(group_only)):
    return _animal_page(request, grp, id)


@router.get("/ljudi", response_class=HTMLResponse)
def seekers(request: Request, status: str = "", q: str = "", strana: str = "1", grp: str = Depends(group_only)):
    return _seekers_page(request, grp, status, q, strana)


@router.get("/parovi", response_class=HTMLResponse)
def pairs(request: Request, strana: str = "1", grp: str = Depends(group_only)):
    return _pairs_page(request, grp, strana)


def _ext_url(u) -> str | None:
    """A link or photo on one of config.EXT_SITES, else None."""
    return u if isinstance(u, str) and any(u.startswith(s + "/") for s in config.EXT_SITES) and '"' not in u else None


def _ext_side(s: dict) -> dict:
    posts = [{"url": _ext_url(p.get("url")), "source": "vmtech" if p.get("source") == "vmtech" else "nestale",
              "number": p["number"] if isinstance(p.get("number"), int) else None,
              "kind": p.get("kind") if p.get("kind") in ("lost", "found") else None,
              **{k: str(p.get(k) or "")[:80] for k in ("date", "name", "place")}} for p in s.get("posts", [])]
    photos = []
    for f in s.get("photos", []):
        src, fo = _ext_url(f.get("src")), f.get("focus")
        if src and isinstance(fo, list) and len(fo) == 3 and all(isinstance(v, (int, float)) for v in fo):
            photos.append({"src": src, "focus": f"{min(max(fo[0], 0), 100):g} {min(max(fo[1], 0), 100):g} "
                                                f"{min(max(fo[2], 1), 3):g}"})
    return {"posts": [p for p in posts if p["url"]], "photos": photos[:3]}


def _ext_text(t) -> dict:
    """The signs read from the two posts' texts (eval/text_signs.py via the export): class names known to i18n only,
    "agree" / "contra" / None per sign, and what they add to the similarity (config.TEXT_WEIGHTS)."""
    t = t if isinstance(t, dict) else {}

    def names(v, prefix):
        return [x for x in v if isinstance(x, str) and prefix + x in i18n.T][:6] if isinstance(v, list) else []

    def side(s):
        s = s if isinstance(s, dict) else {}
        return {"coat": names(s.get("coat"), "grp_col_"), "marks": names(s.get("marks"), "grp_col_"),
                "breed": names(s.get("breed"), "grp_breed_")}

    out = {"lost": side(t.get("lost")), "found": side(t.get("found"))}
    for k in ("colour", "breed"):
        out[k] = t.get(k) if t.get(k) in ("agree", "contra") else None
    w = config.TEXT_WEIGHTS
    out["bonus"] = round((w["colour_contra"] if out["colour"] == "contra" else 0)
                         + (w["breed_contra"] if out["breed"] == "contra" else 0)
                         + (w["breed_agree"] if out["breed"] == "agree" else 0), 2)
    return out


def ext_pairs(opis: bool = False) -> dict:
    """The pairs from other sites checked by eye (config.EXT_PAIRS_FILE, eval/ext_pairs_export.py): only our notes,
    links to the posts and to their photos on those sites, the signs from their texts. {} if there is no file.
    opis: the description counts (Andrey, 16.12.2026): "weight" = similarity + the signs' bonus, each level ordered
    by it; otherwise the file's order (by similarity)."""
    path = os.path.join(config.DATA_DIR, config.EXT_PAIRS_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {"made": str(d.get("made") or "")[:10], "strong": [], "maybe": [], "unsure": []}
    for p in d.get("pairs", []):
        if p.get("level") in out and isinstance(p.get("lost"), dict) and isinstance(p.get("found"), dict):
            lost, found = _ext_side(p["lost"]), _ext_side(p["found"])
            if lost["posts"] and found["posts"]:
                score = p.get("score")
                score = float(score) if isinstance(score, (int, float)) else None
                text = _ext_text(p.get("text"))
                out[p["level"]].append({"note": str(p.get("note") or "")[:400], "lost": lost, "found": found,
                                        "score": score, "text": text,
                                        "weight": round(score + text["bonus"], 2) if score is not None else None})
    if opis:
        for level in ("strong", "maybe", "unsure"):
            out[level].sort(key=lambda p: (p["weight"] is None, -(p["weight"] or 0)))
    return out


@router.get("/sajtovi", response_class=HTMLResponse)
def ext_sites(request: Request, opis: str = "", grp: str = Depends(group_only)):
    """Pairs from pomoc.vmtech.rs and Nestale sape checked by eye; photos load from those sites (CSP_EXT in main).
    ?opis=1: the description counts in the order (ext_pairs)."""
    on = opis == "1"
    return _page(request, "group_sites.html", {"grp": grp, "counts": _counts(grp), "ext": ext_pairs(on), "opis": on,
                                                "weights": config.TEXT_WEIGHTS})


@router.get("/osoba", response_class=HTMLResponse)
def seeker(request: Request, id: str = "", grp: str = Depends(group_only)):
    return _seeker_page(request, grp, id)


@router.get("/osoba/nova", response_class=HTMLResponse)
def seeker_new_page(request: Request, grp: str = Depends(group_only)):
    return _new_page(request, grp)


@router.get("/pomoc", response_class=HTMLResponse)
def guide(request: Request):
    """The volunteers' guide (sr/en/ru, screenshots of made-up data from deploy/grupa-shots). Open without logging in,
    so it can be sent before the first login: it names no group, no password and no coordinator. noindex; 404 while
    /grupa is off."""
    if not config.group_web_on():
        raise _error(404)
    return _tpl.TemplateResponse(request, "group_help.html", {}, headers=HEADERS)


@router.get("/ime", response_class=HTMLResponse)
def name_page(request: Request, nazad: str = "", grp: str = Depends(group_only)):
    if _member(request):  # the name is the Telegram one
        return RedirectResponse("/grupa", status_code=303, headers=HEADERS)
    return _name_page(request, grp, nazad)


@router.get("/foto")
def photo(id: str = "", n: str = "", grp: str = Depends(group_only)):
    """A stored photo of the group's own animal (the same files as GET /api/v1/animals/{id}/photos/{n})."""
    a = _own(grp, id)
    if not n.isdigit() or not 1 <= int(n) <= (a["stored"] or 0):
        raise _error(404)
    try:
        with open(os.path.join(group_api._photo_dir(a["id"]), f"{int(n)}.jpg"), "rb") as f:
            data = f.read()
    except FileNotFoundError:
        raise _error(404)
    return Response(data, media_type="image/jpeg", headers=HEADERS)


# ---------------------------------------------------------------- forms (POST)

async def _form(request: Request) -> dict:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


class _Duplicate(RecordError):
    """A new seeker's phone is already the group's: the page again with those people, and "add anyway"."""

    def __init__(self, dups: list[dict]):
        super().__init__(400, "dup_phone")
        self.dups = dups


def _save(request: Request, grp: str, f: dict, key: str, back: str, change, *, primary: bool = True):
    """Runs change(who) for a form. Saved: 303 to the page it came from (or where change says), at the form, with
    "saved"; the name typed is kept in the cookie. RecordError: the page again with the message at the form; "not
    found" of the record the form is about (primary) is a 404, as on its page."""
    key = f["kljuc"] if KEY_RE.fullmatch(f.get("kljuc") or "") else key
    back = f["nazad"] if BACK_RE.fullmatch(f.get("nazad") or "") else back
    typed = "" if _member(request) else " ".join(f.get("who", "").split())  # a member's name is their Telegram one
    try:
        go = change(typed or _me(request))
    except RecordError as e:
        if e.status == 404 and primary:
            raise _error(404)
        msg = i18n.t(_lang(request), ERRORS.get(e.code, "grp_err_bad"))
        return _again(request, grp, back, {"form": key, "error": msg, "v": f, "dups": getattr(e, "dups", None)})
    url = go or back
    resp = RedirectResponse(f"{url}{'&' if '?' in url else '?'}sacuvano={quote(key, safe='')}#{quote(key, safe=':')}",
                            status_code=303, headers=HEADERS)
    if typed:
        resp.set_cookie(WHO_COOKIE, quote(gr.who_of(typed), safe=""), max_age=365 * 86400, path="/grupa",
                        samesite="strict", httponly=True, secure=request.url.scheme == "https")
    return resp


def _ext(value) -> str:
    """An animal's id as typed: "#L1" and " L1 " are L1."""
    return (value or "").strip().lstrip("#").strip()


@router.post("/zivotinja/status")
async def animal_status(request: Request, grp: str = Depends(group_only)):
    f = await _form(request)
    ext = f.get("id", "")
    return _save(request, grp, f, "status", _card_url(ext),
                 lambda who: gr.set_animal_info(grp, ext, who, status=f.get("status", ""), place=f.get("place"),
                                                keeper=f.get("keeper")))


SEEKER_FORM = ("name", "phone", "telegram", "note")


@router.post("/osoba/nova")
async def seeker_create(request: Request, grp: str = Depends(group_only)):
    """A new seeker; with "animal" (from a lost animal's card) linked to it at once and back to that card, else to
    the new seeker's card."""
    f = await _form(request)
    animal = f.get("animal") or None

    def change(who):
        gr.who_of(who)  # no name: that error first
        if not f.get("dupl"):  # "add anyway" after the warning sends dupl
            dups = gr.same_phone(grp, f.get("phone"))
            if dups:
                raise _Duplicate(dups)
        sid = gr.create_seeker(grp, who, animal=animal, **{k: f.get(k, "") for k in SEEKER_FORM})
        return None if animal else _seeker_url(sid)
    return _save(request, grp, f, "new", _card_url(animal) if animal else "/grupa/osoba/nova", change,
                 primary=bool(animal))


@router.post("/osoba")
async def seeker_edit(request: Request, grp: str = Depends(group_only)):
    f = await _form(request)
    sid = f.get("id", "")
    return _save(request, grp, f, "seeker", _seeker_url(sid) if sid.isdigit() else "/grupa/ljudi",
                 lambda who: gr.update_seeker(grp, sid, who, **{k: f.get(k, "") for k in (*SEEKER_FORM, "status")})
                 and None)


def _need(value, code: str):
    if not value:
        raise RecordError(400, code)
    return value


@router.post("/veza")
async def link(request: Request, grp: str = Depends(group_only)):
    """The seeker looks for a lost animal (from the animal's card: a found person; from the seeker's card: an id)."""
    f = await _form(request)
    sid = f.get("seeker", "")
    return _save(request, grp, f, "link", _seeker_url(sid) if sid.isdigit() else "/grupa/ljudi",
                 lambda who: gr.link_animal(grp, sid, _need(_ext(f.get("animal")), "no_animal"), who) and None,
                 primary=False)


@router.post("/veza/ukloni")
async def unlink(request: Request, grp: str = Depends(group_only)):
    f = await _form(request)
    sid = f.get("seeker", "")
    return _save(request, grp, f, "unlink", _seeker_url(sid) if sid.isdigit() else "/grupa/ljudi",
                 lambda who: gr.unlink_animal(grp, sid, _ext(f.get("animal")), who) and None)


@router.post("/pokaz")
async def show(request: Request, grp: str = Depends(group_only)):
    """A found animal was shown to a seeker: from a similar one on a lost animal's card, or by id on a seeker's."""
    f = await _form(request)
    sid = f.get("seeker", "")
    back = _card_url(f["lost"]) if f.get("lost") else _seeker_url(sid) if sid.isdigit() else "/grupa"

    def change(who):
        gr.add_showing(grp, _need(sid, "no_seeker"), _need(_ext(f.get("found")), "no_animal"), f.get("result", ""),
                       who, f.get("note", ""), lost=f.get("lost") or None)
    return _save(request, grp, f, "show", back, change, primary=False)


@router.post("/pokaz/izmena")
async def show_edit(request: Request, grp: str = Depends(group_only)):
    f = await _form(request)
    return _save(request, grp, f, "show", "/grupa",
                 lambda who: gr.update_showing(grp, f.get("id", ""), who, result=f.get("result") or None,
                                               note=f.get("note", "")) and None)


@router.post("/pokaz/vracen")
async def show_returned(request: Request, grp: str = Depends(group_only)):
    """"It is the one" confirmed: the lost animal found, the found one returned, the seeker found it (one POST)."""
    f = await _form(request)
    return _save(request, grp, f, "show", "/grupa", lambda who: gr.confirm_return(grp, f.get("id", ""), who) and None)


@router.post("/ime")
async def name(request: Request, grp: str = Depends(group_only)):
    """The volunteer's name (the cookie), typed on its own page."""
    if _member(request):
        return RedirectResponse("/grupa", status_code=303, headers=HEADERS)
    f = await _form(request)
    f.pop("nazad", None)  # an error shows this page again; saved: on to "dalje", the page the volunteer came from
    then = f.get("dalje") if BACK_RE.fullmatch(f.get("dalje") or "") else "/grupa"
    return _save(request, grp, f, "who", "/grupa/ime", lambda who: gr.who_of(f.get("who", "")) and then,
                 primary=False)



# ---------------------------------------------------------------- login with Telegram (group_login.py)

def _qr(url: str):
    """QR code of the t.me link (bot name and a hex code, no user text) as inline SVG, for a computer: scanned with
    the phone that has Telegram. The flyer's QR function: main imports this module, so imported here, not on top."""
    from main import qr_svg
    return qr_svg(url)


def _here(request: Request) -> str:
    """The page asked for, to come back to after the login (only our own /grupa pages)."""
    url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return url if request.method == "GET" and BACK_RE.fullmatch(url) else "/grupa"


def _session_redirect(request: Request, token: str | None, back: str, password: bool = False):
    resp = RedirectResponse(back, status_code=303, headers=HEADERS)
    if token:  # a password session's cookie ends with the browser, as Basic did
        _cookie(request, resp, SESSION_COOKIE, token, None if password else config.GROUP_SESSION_DAYS * 86400)
        resp.delete_cookie(LOGIN_COOKIE, path="/grupa")
    return resp


def _new_login_allowed(request: Request) -> bool:
    """At most LOGINS_PER_IP new logins per IP within LOGIN_WINDOW: each one is a row in the database."""
    ip = request.client.host if request.client else "?"
    t = time.time()
    with _fails_lock:
        for old in [k for k, v in _logins.items() if not v or v[-1] < t - LOGIN_WINDOW]:
            del _logins[old]
        seen = _logins.setdefault(ip, deque())
        while seen and seen[0] < t - LOGIN_WINDOW:
            seen.popleft()
        if len(seen) >= LOGINS_PER_IP:
            return False
        seen.append(t)
    return True


def _login_page(request: Request):
    """The login page (any /grupa page without a session): the button to the bot and its QR code; this browser's
    login waits in a cookie. app.js checks every few seconds whether "yes" was pressed in the bot; without JS, the
    page reloaded after "yes" logs in too."""
    if not config.group_web_on():
        return Response(status_code=404, headers=HEADERS)
    secret = request.cookies.get(LOGIN_COOKIE)
    row = gl.pending(secret)
    if row is not None and row["tg_id"] and request.method == "GET":
        return _session_redirect(request, gl.finish(secret, request.headers.get("user-agent")), _here(request))
    bot, new, busy = telegram_bot.username, None, False
    if row is None and bot:
        if _new_login_allowed(request):
            code, new = gl.new_login(request.headers.get("user-agent"))
            row = {"code": code}
        else:
            busy = True
    link = f"https://t.me/{bot}?start={gl.LOGIN}{row['code']}" if bot and row else ""
    ctx = {"link": link, "qr": _qr(link) if link else "", "busy": busy, "password": bool(config.GROUP_WEB_PASSWORDS),
           "here": _here(request), "minutes": gl.LOGIN_MINUTES}
    resp = _tpl.TemplateResponse(request, "group_login.html", ctx, headers=HEADERS,
                                 status_code=200 if request.method == "GET" else 401)
    if new:
        _cookie(request, resp, LOGIN_COOKIE, new, gl.LOGIN_MINUTES * 60)
    return resp


@router.get("/prijava/stanje")
def login_state(request: Request):
    """For app.js on the login page: {"ok": "yes" was pressed in the bot, "gone": the login expired or was refused}."""
    if not config.group_web_on():
        raise _error(404)
    row = gl.pending(request.cookies.get(LOGIN_COOKIE))
    return JSONResponse({"ok": bool(row and row["tg_id"]), "gone": row is None}, headers=HEADERS)


@router.get("/prijava/dalje")
def login_done(request: Request, nazad: str = ""):
    """After "yes" in the bot: the session, and back to the page that asked (not confirmed: that page, the login
    page again)."""
    if not config.group_web_on():
        raise _error(404)
    back = nazad if BACK_RE.fullmatch(nazad) else "/grupa"
    return _session_redirect(request, gl.finish(request.cookies.get(LOGIN_COOKIE), request.headers.get("user-agent")),
                             back)


@router.get("/lozinka")
def password_login(request: Request, cred: HTTPBasicCredentials | None = Depends(_basic)):
    """The group's password (GROUP_WEB_PASSWORDS, while it is set): the Basic prompt, then a session until the browser
    closes. A link on the login page."""
    if not config.GROUP_WEB_PASSWORDS:
        raise _error(404)
    grp = _password_group(request, cred, login_page=False)
    return _session_redirect(request, gl.password_session(grp, request.headers.get("user-agent")), "/grupa",
                             password=True)


@router.post("/odjava")
async def logout(request: Request, grp: str = Depends(group_only)):
    gl.end_session(request.cookies.get(SESSION_COOKIE))
    resp = RedirectResponse("/grupa", status_code=303, headers=HEADERS)
    resp.delete_cookie(SESSION_COOKIE, path="/grupa")
    return resp


# ---------------------------------------------------------------- coordinators: the team

def _coord(request: Request) -> dict:
    m = _member(request)
    if not (m and m["role"] == "coord"):
        raise _error(404)
    return m


def _team_page(request: Request, grp: str, invite: str = "", bad=None):
    m = _coord(request)
    bot = telegram_bot.username
    link = lambda code: f"https://t.me/{bot}?start={gl.INVITE}{code}" if bot else ""
    return _page(request, "group_team.html", {
        "grp": grp, "here": "/grupa/tim", "me_id": m["tg_id"], "members": gl.members(grp),
        "invites": [{**i, "link": link(i["code"])} for i in gl.invites(grp)], "new_link": link(invite) if invite else "",
        "hours": gl.INVITE_HOURS, "bot": bot}, bad)


@router.get("/tim", response_class=HTMLResponse)
def team(request: Request, grp: str = Depends(group_only)):
    return _team_page(request, grp)


@router.post("/tim/pozivnica", response_class=HTMLResponse)
async def team_invite(request: Request, grp: str = Depends(group_only)):
    """A new one-time invite: the team page with its link to copy and send to one person."""
    m = _coord(request)
    code = gl.create_invite(grp, m["tg_id"])
    if code is None:
        return _team_page(request, grp, bad={"form": "invite", "error": i18n.t(_lang(request), "grp_err_invites",
                                                                                 n=gl.OPEN_INVITES), "v": {}})
    return _team_page(request, grp, invite=code)


@router.post("/tim/ponisti")
async def team_cancel(request: Request, grp: str = Depends(group_only)):
    _coord(request)
    gl.cancel_invite(grp, (await _form(request)).get("code", ""))
    return RedirectResponse("/grupa/tim?sacuvano=invites#invites", status_code=303, headers=HEADERS)


@router.post("/tim/ukloni")
async def team_remove(request: Request, grp: str = Depends(group_only)):
    """A volunteer out of the group (coordinators: only by Andrey, in the config)."""
    _coord(request)
    gl.remove_member(grp, (await _form(request)).get("tg_id"))
    return RedirectResponse("/grupa/tim?sacuvano=members#members", status_code=303, headers=HEADERS)
