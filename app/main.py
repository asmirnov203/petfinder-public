from __future__ import annotations

import hashlib
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque

import numpy as np

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi import Depends
from starlette.concurrency import run_in_threadpool

import config
import db
import group_api
import group_web
import i18n
import imaging
import notify
import posts
import service
import survey
import telegram_bot
import translit
from jinja2 import pass_context

HERE = os.path.dirname(__file__)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
tpl = Jinja2Templates(directory=os.path.join(HERE, "templates"))
tpl.env.globals.update(site=config.SITE_NAME, cfg=config, intake_paused=config.intake_paused,
                       places_cyr=[translit.to_cyrillic(p) for p in config.PLACES])


def _asset(name: str) -> str:
    """/static/<name>?v=<content hash>: after an update browsers fetch the new file instead of a cached old one
    (an old app.js with new pages would leave the report form without its checks and photo shrinking)."""
    with open(os.path.join(HERE, "static", name), "rb") as f:
        return f"/static/{name}?v={hashlib.sha256(f.read()).hexdigest()[:10]}"


tpl.env.globals["asset"] = {n: _asset(n) for n in ("app.js", "style.css", "survey.js", "survey.css")}

SPECIES = ("dog", "cat", "other")


def lang_of(request: Request) -> str:
    return getattr(request.state, "lang", i18n.DEFAULT)


def T(request: Request, key: str, **kw) -> str:
    return i18n.t(lang_of(request), key, **kw)


def _ctx_lang(ctx):
    req = ctx.get("request")
    return lang_of(req) if req is not None else i18n.DEFAULT


@pass_context
def _t(ctx, key, **kw):
    return i18n.t(_ctx_lang(ctx), key, **kw)


@pass_context
def _sim(ctx, score, species="other"):
    hi, mid = config.thresholds(species)
    if score >= config.CHIP_SCORE:
        key = "sim_chip"
    else:
        key = "sim_high" if score >= hi else ("sim_mid" if score >= mid else "sim_low")
    return i18n.t(_ctx_lang(ctx), key)


@pass_context
def _where(ctx, value):
    return i18n.where_label(_ctx_lang(ctx), value)


@pass_context
def _speaks(ctx, value):
    return i18n.speaks_label(_ctx_lang(ctx), value)


@pass_context
def _ai_note(ctx, note):
    """AI reasons are stored as {"sr": ..., "en": ..., "ru": ...}; older ones as plain text."""
    import json
    try:
        d = json.loads(note)
        return d.get(_ctx_lang(ctx)) or d.get("sr") or ""
    except (TypeError, ValueError):
        return note or ""


@pass_context
def _lang(ctx):
    return _ctx_lang(ctx)


@pass_context
def _lang_url(ctx, code):
    """Same page in another language (POST result pages fall back to their GET address)."""
    req = ctx.get("request")
    if req is None:
        return f"/?lang={code}"
    params = dict(req.query_params) if req.method == "GET" else {}
    params["lang"] = code
    from urllib.parse import urlencode
    return req.url.path + "?" + urlencode(params)


# 9+ digits, maybe split by spaces, dashes, slashes, brackets or single dots / underscores: a phone or microchip
# number typed into free text ("941.000.012.345.678", "064.123.4567"). On public pages (and for a match before both
# sides confirm) it is hidden: a chip number copied from a public report into a fake one would give a chip match.
# Dates (12.12.2026, 8 digits; "12.12.2026. 13.12.2026." stays too: ". " is no separator) and house numbers stay.
LONG_NUMBER = re.compile(r"[+(]{0,2}\d(?:(?:[ \-/()]{0,2}|[._])\d){8,}")


def hide_numbers(text):
    return LONG_NUMBER.sub("•••", text or "")


tpl.env.filters["hide_numbers"] = hide_numbers
# "2026-12-12" (the date field) -> "12.12.2026."; anything else as it is
tpl.env.filters["ymd"] = lambda s: (lambda m: f"{m[3]}.{m[2]}.{m[1]}." if m else s)(re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", s or ""))
tpl.env.filters["hm"] = lambda t: time.strftime("%d.%m. %H:%M", time.localtime(t)) if t else ""
tpl.env.filters["date"] = lambda t: time.strftime("%d.%m.%Y.", time.localtime(t)) if t else ""
tpl.env.filters["datetime"] = lambda t: time.strftime("%d.%m.%Y. %H:%M", time.localtime(t)) if t else ""
tpl.env.globals.update(t=_t, sim=_sim, where=_where, speaks=_speaks, ai_note=_ai_note, lang=_lang, lang_url=_lang_url,
                       LANGS=i18n.LANGS, HTML_LANG=i18n.HTML_LANG, tr=i18n.t, js_strings=i18n.js_strings, WHERE_CODES=i18n.WHERE_CODES)

_uploads: dict[str, deque] = defaultdict(deque)
_mails: dict[str, deque] = defaultdict(deque)
_messages: dict[str, deque] = defaultdict(deque)
_lookups: dict[str, deque] = defaultdict(deque)  # search by photo and "lost your link": not counted with the reports
PHONE_LIMIT = {"lost": lambda: config.LOST_PER_PHONE_PER_HOUR, "found": lambda: config.FOUND_PER_PHONE_PER_HOUR}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Decoding photos and running the models is CPU-heavy: it runs in worker threads (so the server keeps answering
# other people meanwhile) and at most HEAVY_JOBS of them at a time (so a burst of uploads cannot exhaust RAM).
_heavy = threading.BoundedSemaphore(config.HEAVY_JOBS)


def heavy(fn, *args):
    def run():
        with _heavy:
            return fn(*args)
    return run_in_threadpool(run)


group_api.install(app, heavy)  # /api/v1: photo matching for volunteer groups with their own database
group_web.install(app, tpl)  # /grupa: web pages for those groups' volunteers, password per group

MAPS_HOSTS = {"maps.app.goo.gl", "goo.gl", "maps.google.com", "www.google.com", "google.com", "www.google.rs", "google.rs"}


def clean_maps_url(url: str):
    """Accept only Google Maps links. Returns (url or None, error or None)."""
    from urllib.parse import urlparse
    url = (url or "").strip()
    if not url:
        return None, None
    try:
        u = urlparse(url)
    except ValueError:
        u = None
    ok = (u is not None and u.scheme == "https" and u.hostname in MAPS_HOSTS and len(url) <= 500
          and (u.hostname in ("maps.app.goo.gl", "maps.google.com") or u.path.startswith("/maps")))
    if not ok:
        return None, "err_maps"
    return url, None



def _over(store: dict, key: str, limit: int, window: float) -> bool:
    """Sliding-window counter; counts this attempt unless over the limit. Empty keys are dropped (no memory leak)."""
    t = time.time()
    for k in [k for k, q in store.items() if not q or q[-1] < t - window]:
        del store[k]
    q = store[key]
    while q and q[0] < t - window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(t)
    return False


def rate_limited(ip: str) -> bool:
    """New reports from one address (IP) per hour."""
    return _over(_uploads, ip, config.UPLOADS_PER_IP_PER_HOUR, 3600)


def lookup_limited(ip: str) -> bool:
    """Searches by photo and link requests from one address per hour."""
    return _over(_lookups, ip, config.SEARCHES_PER_IP_PER_HOUR, 3600)


def mail_allowed(address: str) -> bool:
    """Mails the site sends to a typed-in address (not match alerts): anyone can type someone else's address,
    so at most MAILS_PER_ADDRESS_PER_DAY of them, or the site could be used to flood a stranger's inbox."""
    return not _over(_mails, address.strip().lower(), config.MAILS_PER_ADDRESS_PER_DAY, 86400)


@app.on_event("startup")
def startup():
    os.makedirs(config.PHOTO_DIR, exist_ok=True)
    service.start()


@app.middleware("http")
async def security_headers(request: Request, call_next):
    asked = request.query_params.get("lang")
    request.state.lang = i18n.norm(asked if asked in i18n.LANGS else request.cookies.get("lang"))
    if config.site_closed() and not request.url.path.startswith(config.OPEN_WHEN_CLOSED):
        resp = tpl.TemplateResponse(request, "closed.html", {}, status_code=503,
                                    headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Retry-After": "3600"})
    else:
        resp = await call_next(request)
    if asked in i18n.LANGS:
        resp.set_cookie("lang", asked, max_age=365 * 86400, samesite="lax")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"  # private links must not leak via Referer
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = CSP_EXT if request.url.path == "/grupa/sajtovi" else CSP
    if request.url.path.startswith(("/r/", "/admin", "/anketa", "/api/")):  # contacts: not kept in the browser cache or by proxies
        resp.headers["Cache-Control"] = "no-store"
    return resp


# Only our own scripts and styles (no inline ones: injected markup could not run code), photos also as blob: for
# the previews in the form, forms only to this site, no framing.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
# The group's tab "From other sites" only: also photos from those sites' own servers (Andrey, 16.12.2026).
CSP_EXT = CSP.replace("img-src 'self' blob:", "img-src 'self' blob: " + " ".join(config.EXT_SITES))


def report_by_token(c, token):
    r = c.execute("SELECT * FROM reports WHERE token=?", (token,)).fetchone()
    if not r:
        raise HTTPException(404)
    return r


def photos_of(c, rid):
    return [p["id"] for p in c.execute("SELECT id FROM photos WHERE report_id=? ORDER BY detected DESC", (rid,))]


# ---------------------------------------------------------------- public pages

# Reports shown in the public lists (home page, /browse). Anyone can post any picture, and a vandal's picture would
# land on the home page of the site: a dog or cat report whose photos show no dog or cat is left out of the lists.
# It still takes part in matching, and its own page and private page work as before.
LISTED = "(note IS NULL OR note!='no_animal')"

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db.tx() as c:
        recent = c.execute(f"SELECT * FROM reports WHERE status='open' AND kind='found' AND {LISTED} "
                           "ORDER BY created_at DESC LIMIT 12").fetchall()
        cards = [(r, photos_of(c, r["id"])) for r in recent]
        counts = c.execute("SELECT kind, COUNT(*) n FROM reports WHERE status='open' GROUP BY kind").fetchall()
    return tpl.TemplateResponse(request, "home.html", {"cards": cards, "counts": {r["kind"]: r["n"] for r in counts}})


@app.get("/browse", response_class=HTMLResponse)
def browse(request: Request, kind: str = "found", species: str = ""):
    kind = kind if kind in ("lost", "found") else "found"
    q = f"SELECT * FROM reports WHERE status='open' AND kind=? AND {LISTED}"
    args = [kind]
    if species in SPECIES:
        q += " AND species=?"
        args.append(species)
    with db.tx() as c:
        rows = c.execute(q + " ORDER BY created_at DESC LIMIT 200", args).fetchall()
        cards = [(r, photos_of(c, r["id"])) for r in rows]
    return tpl.TemplateResponse(request, "browse.html", {"cards": cards, "kind": kind, "species": species})


@app.get("/a/{rid}", response_class=HTMLResponse)
def public_report(request: Request, rid: int):
    with db.tx() as c:
        r = c.execute("SELECT * FROM reports WHERE id=? AND status='open'", (rid,)).fetchone()
        if not r:
            raise HTTPException(404)
        photos = photos_of(c, rid)
        # a public number is not shown on a report flagged for a photo copied from another report (scam risk)
        copied = c.execute("SELECT 1 FROM matches WHERE (lost_id=? OR found_id=?) AND same_photo=1 LIMIT 1",
                           (rid, rid)).fetchone() is not None
    return tpl.TemplateResponse(request, "public_report.html", {"r": r, "photos": photos, "copied": copied})


@app.get("/p/{pid}.jpg")
def photo(pid: str, crop: int = 0):
    """The photo, or with ?crop=1 the animal cut out of it (shown side by side in a match, to compare markings)."""
    if not pid.isalnum():
        raise HTTPException(404)
    with db.tx() as c:
        ok = c.execute("SELECT 1 FROM photos p JOIN reports r ON r.id=p.report_id WHERE p.id=?", (pid,)).fetchone()
    path = imaging.photo_path(pid, crop=bool(crop))
    if not ok or not os.path.exists(path):
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/privatnost", response_class=HTMLResponse)
def privacy(request: Request):
    return tpl.TemplateResponse(request, "privacy.html", {})


@app.get("/o-sajtu", response_class=HTMLResponse)
def about(request: Request):
    """How the site works, in plain words: a link to send to people and groups (?lang=en / ?lang=ru)."""
    return tpl.TemplateResponse(request, "about.html", {})


@app.get("/pravila", response_class=HTMLResponse)
def rules(request: Request):
    return tpl.TemplateResponse(request, "rules.html", {})


@app.get("/health")
def health():
    return {"ok": True}


# ---------------------------------------------------------------- new report

@app.get("/nova", response_class=HTMLResponse)
def new_form(request: Request, kind: str = "lost"):
    if config.intake_paused():
        return tpl.TemplateResponse(request, "paused.html", {})
    return tpl.TemplateResponse(request, "new.html", {"kind": kind if kind in ("lost", "found") else "lost", "error": None, "v": {}})


def sanitize_all(raws: list[bytes]):
    images = []
    for raw in raws:
        try:
            images.append(imaging.sanitize(raw))
        except imaging.TooLarge:
            raise ValueError("err_too_big")
        except Exception:
            raise ValueError("err_not_photo")
    return images


async def read_images(files: list[UploadFile]):
    raws = []
    for f in files[: config.MAX_PHOTOS]:
        raw = await f.read()
        if not raw:
            continue
        if len(raw) > config.MAX_UPLOAD_MB * 1024 * 1024:
            raise ValueError("err_too_big")
        raws.append(raw)
    if not raws:
        raise ValueError("err_photo")
    return await heavy(sanitize_all, raws)


def queue_full() -> bool:
    """Photos waiting for processing are held in RAM: past this many reports, ask people to retry shortly."""
    return service.jobs.qsize() >= config.MAX_QUEUE


@app.post("/nova")
async def new_submit(
    request: Request,
    kind: str = Form(...), species: str = Form(...),
    photos: list[UploadFile] = File(...),
    event_date: str = Form(""), area: str = Form(""), where_now: str = Form(""),
    description: str = Form(""), name: str = Form(""), chip: str = Form(""),
    contact_name: str = Form(""), contact_phone: str = Form(""), contact_email: str = Form(""),
    contact_public: str = Form(""), consent: str = Form(""), website: str = Form(""), maps_url: str = Form(""),
    speaks: list[str] = Form([]),
):
    speaks = [code for code in config.SPOKEN if code in speaks]
    v = {"speaks": speaks, "maps_url": maps_url, "species": species, "event_date": event_date, "area": area, "where_now": where_now, "description": description,
         "name": name, "chip": chip, "contact_name": contact_name, "contact_phone": contact_phone,
         "contact_email": contact_email, "contact_public": contact_public}
    ctx = {"kind": kind, "error": None, "v": v}
    if website:  # honeypot field, bots fill it
        raise HTTPException(400)
    if kind not in ("lost", "found") or species not in SPECIES:
        raise HTTPException(400)
    if config.intake_paused():  # the form was opened before the pause: show the notice, keep what was typed
        ctx["error"] = T(request, "intake_paused_title") + ". " + T(request, "intake_paused")
        return tpl.TemplateResponse(request, "new.html", ctx, status_code=503)
    if where_now not in i18n.WHERE_CODES:
        where_now = ""
    if not area.strip():
        ctx["error"] = T(request, "err_area")
    elif not (contact_phone.strip() or contact_email.strip()):
        ctx["error"] = T(request, "err_phone")
    elif contact_email.strip() and not EMAIL.fullmatch(contact_email.strip()):
        ctx["error"] = T(request, "err_email")
    elif not consent:
        ctx["error"] = T(request, "err_consent")
    elif clean_maps_url(maps_url)[1]:
        ctx["error"] = T(request, clean_maps_url(maps_url)[1])
    elif service.from_phone_last_hour(contact_phone, kind) >= PHONE_LIMIT[kind]():
        ctx["error"] = T(request, f"err_phone_limit_{kind}", n=PHONE_LIMIT[kind]()) + " " + T(request, "err_keep")
    elif queue_full():  # before rate_limited, so a refused attempt does not count against the person
        ctx["error"] = T(request, "err_busy") + " " + T(request, "err_keep")
    elif rate_limited(request.client.host if request.client else "?"):
        ctx["error"] = T(request, "err_rate")
    if ctx["error"]:
        return tpl.TemplateResponse(request, "new.html", ctx, status_code=400)
    try:
        images = await read_images(photos)
    except ValueError as e:
        ctx["error"] = T(request, str(e)) + " " + T(request, "err_keep")
        return tpl.TemplateResponse(request, "new.html", ctx, status_code=400)

    token = secrets.token_urlsafe(18)
    cut = lambda s, n: (s or "").strip()[:n]
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO reports (kind, species, created_at, event_date, area, where_now, description, name, chip, "
            "contact_name, contact_phone, contact_email, contact_public, consent_at, token, maps_url, lang, speaks) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            # place and pet name typed in Serbian Cyrillic are stored in Latin, like the rest of the site
            (kind, species, db.now(), cut(event_date, 20), cut(translit.to_latin(area), 120), cut(where_now, 120),
             cut(description, 1000), cut(translit.to_latin(name), 60), cut(chip, 30), cut(contact_name, 80), cut(contact_phone, 40), cut(contact_email, 120),
             int(bool(contact_public) and kind == "found"), db.now(), token, clean_maps_url(maps_url)[0], lang_of(request),
             ",".join(speaks) or None),
        )
        rid = cur.lastrowid
    service.jobs.put((rid, images))
    if contact_email.strip() and mail_allowed(contact_email):
        notify.send_email(
            contact_email.strip(), T(request, "mail_received_subj", site=config.SITE_NAME),
            T(request, "mail_received_body", url=f"{config.BASE_URL}/r/{token}"),
        )
    return RedirectResponse(f"/r/{token}?nova=1", status_code=303)


# ---------------------------------------------------------------- private management page

def counterpart_view(c, me, m):
    other_id = m["found_id"] if me["kind"] == "lost" else m["lost_id"]
    o = c.execute("SELECT * FROM reports WHERE id=?", (other_id,)).fetchone()
    if not o or o["status"] == "processing":
        return None
    both_yes = m["owner_answer"] == "yes" and m["finder_answer"] == "yes"
    # Never for a copied photo: a scammer who posts an owner's photo as "found" with a public number would
    # otherwise get a "Call" button next to the owner's own picture. Such pairs go to the admins instead.
    show_contact = (bool(o["contact_public"]) or both_yes) and not m["same_photo"]
    mine, theirs = most_alike(c, me["id"], other_id)
    photos = photos_of(c, other_id)
    if theirs in photos:  # the photo most like one of mine goes first, next to it
        photos.remove(theirs)
        photos.insert(0, theirs)
    # the chip number and the map link are shown only after both sides confirmed (a contact_public finder
    # reveals neither): anyone can get onto a match list by posting a look-alike photo
    return {"m": m, "o": o, "photos": photos, "mine": mine, "show_contact": show_contact,
            "show_chip": both_yes, "show_map": both_yes}


def most_alike(c, a_id, b_id):
    """(photo of a, photo of b) that the model finds most alike: shown side by side so people compare the same
    view of the animal (side with side, head with head). (None, None) without embeddings."""
    def vecs(rid):
        rows = c.execute("SELECT id, embedding FROM photos WHERE report_id=? AND embedder=? AND embedding IS NOT NULL",
                         (rid, service.get_embedder().name)).fetchall()
        return [r["id"] for r in rows], [np.frombuffer(r["embedding"], np.float32) for r in rows]
    (ia, va), (ib, vb) = vecs(a_id), vecs(b_id)
    if not (va and vb):
        return None, None
    i, j = np.unravel_index(int(np.argmax(np.stack(va) @ np.stack(vb).T)), (len(va), len(vb)))
    return ia[i], ib[j]


# ?greska= on the private page after a failed "add photos": which message to show
PAGE_ERRORS = {"too_big": "err_too_big", "not_photo": "err_not_photo", "photo": "err_photo", "busy": "err_busy"}


def looks_small(c, me) -> bool:
    """The dog or cat was found in the photos but is small in every one of them: worth a "take it closer" hint."""
    if me["species"] not in ("dog", "cat"):
        return False
    fracs = [r["box_frac"] for r in c.execute("SELECT box_frac FROM photos WHERE report_id=? AND detected=1",
                                               (me["id"],))]
    return bool(fracs) and all(f is not None and f < config.SMALL_ANIMAL_FRAC for f in fracs)


@app.get("/r/{token}", response_class=HTMLResponse)
def manage(request: Request, token: str, nova: int = 0, greska: str = ""):
    with db.tx() as c:
        me = report_by_token(c, token)
        col = "lost_id" if me["kind"] == "lost" else "found_id"
        # same microchip first, then the AI verdict (if enabled), then picture similarity; copied photos last
        ms = c.execute(f"SELECT * FROM matches WHERE {col}=? ORDER BY same_photo IS 1, score >= ? DESC, "
                       "CASE ai_verdict WHEN 'same' THEN 0 WHEN 'unsure' THEN 1 WHEN 'different' THEN 3 ELSE 2 END, score DESC",
                       (me["id"], config.CHIP_SCORE)).fetchall()
        views = [v for v in (counterpart_view(c, me, m) for m in ms) if v]
        photos = photos_of(c, me["id"])
        closer = looks_small(c, me)
        my_vecs = service.vecs_of(c, me["id"])
    elsewhere = []
    if me["status"] == "open" and my_vecs.size:
        hits = posts.search(my_vecs, "found" if me["kind"] == "lost" else "lost", me["species"])
        with db.tx() as c:
            elsewhere = posts.cards(c, hits)
    tg_link = telegram_bot.link_for(me["id"]) if me["status"] != "resolved" and not me["tg_chat_id"] else ""
    return tpl.TemplateResponse(request, "manage.html", {"me": me, "views": views, "photos": photos, "nova": nova,
                                                         "token": token, "max_photos": config.MAX_PHOTOS,
                                                         "tg_link": tg_link, "closer": closer, "elsewhere": elsewhere,
                                                         "error": T(request, PAGE_ERRORS[greska]) if greska in PAGE_ERRORS else ""})


@app.post("/r/{token}/odgovor")
def answer(token: str, match_id: int = Form(...), value: str = Form(...)):
    if value not in ("yes", "no"):
        raise HTTPException(400)
    with db.tx() as c:
        me = report_by_token(c, token)
        m = c.execute("SELECT * FROM matches WHERE id=? AND (lost_id=? OR found_id=?)", (match_id, me["id"], me["id"])).fetchone()
        if not m:
            raise HTTPException(404)
        if me["status"] != "open":  # the page offers no buttons then
            return RedirectResponse(f"/r/{token}#m{match_id}", status_code=303)
        col, their_col = ("owner_answer", "finder_answer") if me["kind"] == "lost" else ("finder_answer", "owner_answer")
        # A "yes" is final (contacts may already be open, the page offers no way back), and only a change
        # notifies the other side: repeating the POST must not flood them with e-mails and Telegram messages.
        changed = c.execute(f"UPDATE matches SET {col}=? WHERE id=? AND ({col} IS NULL OR {col}='no') AND {col} IS NOT ?",
                            (value, match_id, value)).rowcount
        other_id = m["found_id"] if me["kind"] == "lost" else m["lost_id"]
        other = c.execute("SELECT * FROM reports WHERE id=?", (other_id,)).fetchone()
    if value == "yes" and changed and other:
        ol = other["lang"] or i18n.DEFAULT  # write in the language the other person used
        url = f"{config.BASE_URL}/r/{other['token']}"
        if m["same_photo"]:  # "they say it's yours" is exactly what a scammer with a copied photo wants sent,
            subj = key = None  # and contacts of such a pair never open
        elif m[their_col] == "yes":  # they had already said yes: contacts are open now
            subj, key = "mail_contacts_subj", "mail_contacts_open"
        else:
            subj, key = "mail_confirm_subj", "mail_owner_says" if me["kind"] == "lost" else "mail_finder_says"
        if key:
            notify.tell(other, i18n.t(ol, subj, site=config.SITE_NAME), i18n.t(ol, key, url=url) + i18n.t(ol, "mail_tip"))
    return RedirectResponse(f"/r/{token}#m{match_id}", status_code=303)


@app.post("/r/{token}/fotografije")
async def add_photos(request: Request, token: str, photos: list[UploadFile] = File(...)):
    with db.tx() as c:
        me = report_by_token(c, token)
        have = len(photos_of(c, me["id"]))
    room = config.MAX_PHOTOS - have
    if room <= 0 or me["status"] != "open":
        return RedirectResponse(f"/r/{token}", status_code=303)
    if queue_full():
        return RedirectResponse(f"/r/{token}?greska=busy", status_code=303)
    try:
        images = await read_images(photos[:room])
    except ValueError as e:  # e: err_too_big | err_not_photo | err_photo
        return RedirectResponse(f"/r/{token}?greska={str(e).removeprefix('err_')}", status_code=303)
    with db.tx() as c:
        c.execute("UPDATE reports SET status='processing' WHERE id=?", (me["id"],))
    service.jobs.put((me["id"], images))
    return RedirectResponse(f"/r/{token}", status_code=303)


@app.post("/r/{token}/reseno")
def resolve(token: str):
    with db.tx() as c:
        me = report_by_token(c, token)
        c.execute("UPDATE reports SET status='resolved', resolved_at=? WHERE id=?", (db.now(), me["id"]))
    service.rebuild_index()
    return RedirectResponse(f"/r/{token}", status_code=303)


@app.post("/r/{token}/obrisi")
def delete(token: str):
    with db.tx() as c:
        me = report_by_token(c, token)
    service.delete_report(me["id"])
    return RedirectResponse("/?obrisano=1", status_code=303)


# ---------------------------------------------------------------- printable A4 flyer

def qr_svg(url: str):
    """QR code as inline SVG (no image request, no script: allowed by the Content-Security-Policy)."""
    import segno
    from markupsafe import Markup
    return Markup(segno.make(url, error="m").svg_inline(omitsize=True, border=2, dark="#000"))


def flyer(request: Request, jezik: str, ctx: dict):
    """The flyer is printed in its own language (?jezik=), by default Serbian:
    it hangs in Serbian streets even when its author reads the site in Russian. The buttons stay in the page's language."""
    if not config.FLYERS:
        raise HTTPException(404)
    pl = jezik if jezik in i18n.LANGS else i18n.DEFAULT
    url = ctx.pop("url")
    return tpl.TemplateResponse(request, "flyer.html", {**ctx, "pl": pl, "qr": qr_svg(url),
                                                        "qr_text": url.split("://", 1)[-1].rstrip("/")})


@app.get("/letak", response_class=HTMLResponse)
def flyer_site(request: Request, jezik: str = ""):
    """A flyer about the site, for volunteers to print and hang."""
    return flyer(request, jezik, {"r": None, "url": config.BASE_URL + "/", "back": "/"})


@app.get("/r/{token}/letak", response_class=HTMLResponse)
def flyer_report(request: Request, token: str, jezik: str = "", tel: int = 1):
    """A "lost dog" / "found cat" flyer of a report. Its QR code leads to the public page of the report (no phone
    there); the phone is printed only if the author leaves it on (?tel=0 removes it)."""
    if not config.FLYERS:
        raise HTTPException(404)
    with db.tx() as c:
        me = report_by_token(c, token)
        photos = photos_of(c, me["id"])
    if me["status"] != "open":  # the public page (the QR code target) exists only for open reports
        return RedirectResponse(f"/r/{token}", status_code=303)
    return flyer(request, jezik, {"r": me, "photos": photos[:3], "tel": bool(tel) and bool(me["contact_phone"]),
                                  "url": f"{config.BASE_URL}/a/{me['id']}", "back": f"/r/{token}"})


# ---------------------------------------------------------------- lost private link

@app.get("/link", response_class=HTMLResponse)
def link_form(request: Request):
    return tpl.TemplateResponse(request, "link.html", {"sent": False})


@app.post("/link", response_class=HTMLResponse)
def link_send(request: Request, email: str = Form(...)):
    email = email.strip().lower()
    if EMAIL.fullmatch(email) and not lookup_limited(request.client.host if request.client else "?") and mail_allowed(email):
        with db.tx() as c:
            rows = c.execute("SELECT token, kind, species, created_at FROM reports WHERE lower(contact_email)=? "
                             "AND status!='processing'", (email,)).fetchall()
        if rows:
            # No text typed by the author (not even the place): anyone can post a report with a stranger's
            # address, and "call 06x… for a reward" must not reach them from the project's mailbox.
            lines = "\n".join(f"- {T(request, 'kind_' + r['kind'])}, {T(request, 'sp_' + r['species'])}, "
                              f"{time.strftime('%d.%m.%Y.', time.localtime(r['created_at']))}: "
                              f"{config.BASE_URL}/r/{r['token']}" for r in rows)
            notify.send_email(email, T(request, "mail_links_subj", site=config.SITE_NAME),
                              f"{T(request, 'mail_links_head')}\n{lines}\n")
    # same answer whether or not the address exists, so nobody can probe who posted
    return tpl.TemplateResponse(request, "link.html", {"sent": True, "smtp": bool(config.SMTP_HOST)})


# ---------------------------------------------------------------- search by photo without posting

@app.get("/pretraga", response_class=HTMLResponse)
def search_form(request: Request):
    return tpl.TemplateResponse(request, "search.html", {"results": None, "elsewhere": [], "error": None})


@app.post("/pretraga", response_class=HTMLResponse)
async def search_submit(request: Request, species: str = Form("dog"), kind: str = Form("found"),
                        photos: list[UploadFile] = File(...)):
    if lookup_limited(request.client.host if request.client else "?"):
        return tpl.TemplateResponse(request, "search.html", {"results": None, "elsewhere": [], "error": T(request, "err_rate_search")})
    try:
        images = await read_images(photos)
    except ValueError as e:
        return tpl.TemplateResponse(request, "search.html", {"results": None, "elsewhere": [], "error": T(request, str(e))})
    species = species if species in SPECIES else "other"
    vecs, _, _ = await heavy(service.embed_raw_images, images, species)  # nothing is stored
    kind = "found" if kind != "lost" else "lost"
    hits = service.search(vecs, kind, species)
    with db.tx() as c:
        results = []
        for rid, s in hits:
            r = c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            if r:
                results.append((r, photos_of(c, rid), s))
        elsewhere = posts.cards(c, posts.search(vecs, kind, species, k=config.TOP_K))
    return tpl.TemplateResponse(request, "search.html", {"results": results, "elsewhere": elsewhere, "error": None})


# ---------------------------------------------------------------- "contact us"

def complaint_target(rid: int):
    """The report a complaint is about (?o= on /kontakt), if it exists."""
    if not rid:
        return None
    with db.tx() as c:
        return c.execute("SELECT id, kind, species FROM reports WHERE id=?", (rid,)).fetchone()


def post_target(pid: int):
    """The post from elsewhere a complaint is about (?p= on /kontakt), if it exists."""
    if not pid:
        return None
    with db.tx() as c:
        return c.execute("SELECT id, kind, species, source, url FROM posts WHERE id=?", (pid,)).fetchone()


@app.get("/kontakt", response_class=HTMLResponse)
def contact_form(request: Request, poslato: int = 0, o: int = 0, p: int = 0):
    """?o=<report id>: "Report a problem" with that report (a complaint); ?p=<post id>: with a post from elsewhere."""
    return tpl.TemplateResponse(request, "contact.html", {"sent": poslato, "error": None, "v": {},
                                                          "about": complaint_target(o), "post": post_target(p)})


@app.post("/kontakt", response_class=HTMLResponse)
def contact_send(request: Request, body: str = Form(""), reply_to: str = Form(""), website: str = Form(""),
                 report_id: int = Form(0), post_id: int = Form(0)):
    """Stored for the admins (/admin), nothing is mailed: works without SMTP, and the form cannot be used to send
    mail to anyone. The admins get a Telegram alert without the text."""
    v = {"body": body, "reply_to": reply_to}
    about = complaint_target(report_id)
    post = None if about else post_target(post_id)
    if website:  # honeypot
        raise HTTPException(400)
    error = None
    if len(body.strip()) < 3:
        error = "err_message"
    elif _over(_messages, request.client.host if request.client else "?", config.MESSAGES_PER_IP_PER_HOUR, 3600):
        error = "err_rate_message"
    if error:
        return tpl.TemplateResponse(request, "contact.html", {"sent": 0, "error": T(request, error), "v": v,
                                                              "about": about, "post": post}, status_code=400)
    with db.tx() as c:
        c.execute("INSERT INTO messages (created_at, lang, body, reply_to, report_id, post_id) VALUES (?,?,?,?,?,?)",
                  (db.now(), lang_of(request), body.strip()[:2000], reply_to.strip()[:120], about["id"] if about else None,
                   post["id"] if post else None))
    if about:
        notify.admin("adm_complaint", id=about["id"])
    elif post:
        notify.admin("adm_complaint_post", id=post["id"])
    else:
        notify.admin("adm_message")
    return RedirectResponse("/kontakt?poslato=1", status_code=303)


# ---------------------------------------------------------------- questionnaire for volunteer coordinators

_survey_saves: dict[str, deque] = defaultdict(deque)


def _survey_page(request: Request, key: str, ok: bool = False):
    answers, row = survey.load(key)
    template, head, ask = survey.SURVEYS[survey.variant(key)]
    qs = survey.questions(survey.variant(key))
    return tpl.TemplateResponse(request, template, {
        "a": answers, "row": row, "ok": ok, "n": survey.answered(answers, qs), "total": len(qs),
        "opinion": head[0], "head": {q[0]: q for q in head}, "ask": ask})


@app.get("/anketa/{key}", response_class=HTMLResponse)
def survey_page(request: Request, key: str, ok: int = 0):
    """Not linked anywhere; the key (SURVEY_KEYS in .env) is the secret part of the link Andrey sends."""
    if not survey.key_ok(key):
        raise HTTPException(404)
    return _survey_page(request, key, bool(ok))


@app.post("/anketa/{key}")
async def survey_save(request: Request, key: str):
    """The page sends the whole form after each change (auto=1, answered with JSON) and with its buttons.
    The admins hear of the first save and of "send" (no answers in the alert)."""
    if not survey.key_ok(key):
        raise HTTPException(404)
    if _over(_survey_saves, key, 600, 3600):
        raise HTTPException(429)
    form = await request.form()
    done = bool(form.get("done"))
    answers, first = survey.save(key, form, done=done)
    qs = survey.questions(survey.variant(key))
    n, total = survey.answered(answers, qs), len(qs)
    if first:
        notify.admin("adm_survey_started")
    if done:
        notify.admin("adm_survey_done", n=n, total=total)
    if form.get("auto"):
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": True, "n": n, "total": total, "at": time.strftime("%H:%M")})
    return RedirectResponse(f"/anketa/{key}" + ("?ok=1#end" if done else "#end"), status_code=303)


# ---------------------------------------------------------------- moderation

security = HTTPBasic()


_admin_fails: dict[str, deque] = {}  # IP -> times of its wrong /admin passwords (config.ADMIN_FAIL_WINDOW)
_admin_fails_lock = threading.Lock()


def admin_only(request: Request, cred: HTTPBasicCredentials = Depends(security)):
    # Only wrong passwords count: the browser re-sends the right one with every request, and a request without any
    # (the first visit) is answered 401 by HTTPBasic before we get here.
    ip = request.client.host if request.client else "?"
    t = time.time()
    with _admin_fails_lock:
        fails = _admin_fails.get(ip)
        while fails and fails[0] < t - config.ADMIN_FAIL_WINDOW:
            fails.popleft()
        if fails and len(fails) >= config.ADMIN_MAX_FAILS:
            raise HTTPException(429, headers={"Retry-After": str(int(fails[0] + config.ADMIN_FAIL_WINDOW - t) + 1)})
        if not config.ADMIN_PASSWORD or not secrets.compare_digest(cred.password.encode(), config.ADMIN_PASSWORD.encode()):
            fails = _admin_fails.setdefault(ip, deque())
            fails.append(t)
            locked = len(fails) >= config.ADMIN_MAX_FAILS
        else:
            _admin_fails.pop(ip, None)
            locked = None
        for old in [k for k, v in _admin_fails.items() if not v or v[-1] < t - config.ADMIN_FAIL_WINDOW]:
            del _admin_fails[old]
    if locked is not None:
        if locked:  # no IP in the alert: the admins only need to know that someone is guessing
            notify.admin_once("adm_admin_locked", n=config.ADMIN_MAX_FAILS, min=config.ADMIN_FAIL_WINDOW // 60)
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})
    # The browser re-sends Basic credentials on its own, so a foreign page could make a logged-in moderator's
    # browser POST /admin/obrisi/N (CSRF). Browsers mark such requests with Sec-Fetch-Site; the Origin header
    # cannot be used here, because Referrer-Policy: no-referrer makes even our own forms send "Origin: null".
    if request.method != "GET" and request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403)


# Filters of the report list: (SQL condition, its parameter as a function of now). "complaint": a "report a problem"
# message points to it; "no_animal": the detector found no dog or cat in any photo (often junk).
ADMIN_FILTERS = {
    "all": ("1", None),
    "hour": ("created_at > ?", lambda t: t - 3600),
    "day": ("created_at > ?", lambda t: t - 86400),
    "no_animal": ("note = 'no_animal'", None),
    "complaint": ("id IN (SELECT report_id FROM messages WHERE report_id IS NOT NULL)", None),
    "public": (service.PUBLIC_PHONE + " AND status='open'", None),
}


@app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(admin_only)])
def admin(request: Request, f: str = "all"):
    f = f if f in ADMIN_FILTERS else "all"
    cond, arg = ADMIN_FILTERS[f]
    with db.tx() as c:
        rows = c.execute(f"SELECT * FROM reports WHERE {cond} ORDER BY created_at DESC LIMIT 500",
                         (arg(db.now()),) if arg else ()).fetchall()
        cards = [(r, photos_of(c, r["id"])) for r in rows]
        same = c.execute("SELECT * FROM matches WHERE same_photo=1 ORDER BY created_at DESC LIMIT 100").fetchall()
        suspicious = [(m, photos_of(c, m["lost_id"]), photos_of(c, m["found_id"])) for m in same]
        messages = c.execute("SELECT * FROM messages ORDER BY created_at DESC LIMIT 200").fetchall()
        public_new = c.execute(f"SELECT COUNT(*) FROM reports WHERE {service.PUBLIC_PHONE} AND status='open' "
                               "AND created_at>?", (db.now() - 2 * 86400,)).fetchone()[0]
        post_cards = c.execute("SELECT * FROM posts ORDER BY created_at DESC LIMIT 300").fetchall()
        pairs = [(m, {**lost, "photos": photos_of(c, lost["report"]["id"]) if "report" in lost else []},
                  {**found, "photos": photos_of(c, found["report"]["id"]) if "report" in found else []})
                 for m, lost, found in posts.pairs_for_admin(c)]
        log = c.execute("SELECT * FROM admin_log ORDER BY at DESC, id DESC LIMIT 100").fetchall()
    return tpl.TemplateResponse(request, "admin.html", {"cards": cards, "suspicious": suspicious, "messages": messages,
                                                         "f": f, "filters": list(ADMIN_FILTERS), "public_new": public_new,
                                                         "post_cards": post_cards, "pairs": pairs, "log": log})


@app.get("/admin/anketa", response_class=HTMLResponse, dependencies=[Depends(admin_only)])
def admin_survey(request: Request):
    return tpl.TemplateResponse(request, "survey_admin.html", {
        "rows": survey.all_rows(), "answered": survey.answered})


@app.post("/admin/anketa/{key}/obrisi", dependencies=[Depends(admin_only)])
def admin_survey_delete(key: str):
    if survey.delete(key):
        db.log_admin("web", "delete_survey")  # not the key: it is the secret part of the coordinator's link
    return RedirectResponse("/admin/anketa", status_code=303)


@app.post("/admin/para/{pair_id}", dependencies=[Depends(admin_only)])
def admin_pair(pair_id: int, v: str = Form("")):
    """An admin looked at a lookalike pair: the same animal, not the same (hidden from then on), or back to unseen."""
    v = v if v in ("same", "no") else None
    if posts.set_verdict(pair_id, v):
        db.log_admin("web", f"pair_{v or 'reset'}", [pair_id])
    return RedirectResponse("/admin#pairs", status_code=303)


@app.post("/admin/post/{pid}/obrisi", dependencies=[Depends(admin_only)])
def admin_delete_post(pid: int):
    if posts.delete([pid]):
        db.log_admin("web", "delete_post", [pid])
        notify.admin("adm_post_deleted", id=pid)
    return RedirectResponse("/admin#posts", status_code=303)


@app.post("/admin/pauza", dependencies=[Depends(admin_only)])
def admin_pause(on: int = Form(...)):
    if bool(on) != config.intake_paused():
        config.set_intake_paused(bool(on))
        db.log_admin("web", "pause" if on else "open")
        notify.admin("adm_intake_paused" if on else "adm_intake_open")  # the other admins learn it in Telegram
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/poruka/{mid}/obrisi", dependencies=[Depends(admin_only)])
def admin_delete_message(mid: int):
    with db.tx() as c:
        gone = c.execute("DELETE FROM messages WHERE id=?", (mid,)).rowcount
    if gone:
        db.log_admin("web", "delete_message", [mid])
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/obrisi/{rid}", dependencies=[Depends(admin_only)])
def admin_delete(rid: int, f: str = Form("all")):
    return admin_delete_many(ids=[rid], f=f)


@app.post("/admin/obrisi", dependencies=[Depends(admin_only)])
def admin_delete_many(ids: list[int] = Form([]), f: str = Form("all")):
    """Several reports at once (the check boxes), e.g. a flood of junk. The other admins learn it in Telegram."""
    done = service.delete_reports(ids[:500])
    if done:
        db.log_admin("web", "delete_reports", done)
        notify.admin("adm_deleted", n=len(done), ids=service.id_list(done))
    return RedirectResponse(f"/admin?f={f if f in ADMIN_FILTERS else 'all'}", status_code=303)
