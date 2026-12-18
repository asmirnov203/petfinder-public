"""Photo matching for volunteer groups that keep their own database: /api/v1 (Andrey, 14.12.2026).

The group's data (animals, places, owners, who was told what) lives in its own database; this site makes
embeddings of the photos and says which of the group's animals look alike. A group sends an animal under its own id
(lost or found, species, photos as ImageKit links or files, optionally a description, an area and a link); we keep
the embeddings and, since 14.12.2026 (for a web interface for the group), cleaned copies of the photos (no EXIF,
re-encoded, at most 1600 px) and those optional fields. The description is kept as sent (Andrey, 14.12.2026: it may
hold the owner's contacts for the volunteers); it is shown to the group only and goes away with the animal.
The photos go away with the animal (DELETE, a new PUT, GROUP_DAYS). Results name the group's own ids only; site
reports are not part of the results (yet). Since 15.12.2026 the group's main records are here too (group_records.py):
a PUT may carry the animal's status and, for a lost one, its owner (a "seeker", found again by phone); GET shows the
status, the seekers and the showings; GET /seekers/{id} one seeker. Since 16.12.2026 an optional sex (male, female,
unknown): a soft factor, never a filter (see _results). Since 18.12.2026 a PUT with "post": true is a post from
elsewhere (Instagram, Facebook...): compared like any animal, but only its link and embeddings are kept, no photo, no
text, no contacts, and for POST_DAYS only (the rule for other people's posts, docs/features/posts.md).

Access: one key per group in GROUP_API_KEYS ("Authorization: Bearer <key>"); a group sees only its own animals.
Docs for the group's developers: docs/features/group-api.md.
"""
from __future__ import annotations

import hmac
import io
import os
import re
import shutil
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import numpy as np
import requests
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

import config
import db
import group_records as records
import imaging
import posts
import service
from embedders import get_embedder

KINDS = ("lost", "found")
SPECIES = ("dog", "cat", "other")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
MAX_LIMIT = 50
# Optional text fields of an animal: (max length, error code when longer). Absent in a PUT: kept as it was;
# empty (or null): cleared.
TEXTS = {"description": (500, "description_too_long"), "area": (80, "area_too_long")}
MAX_LINK = 300
SEXES = ("male", "female", "unknown")  # stored: male | female | NULL (unknown)
# Cleaned photos of the groups' animals: PHOTO_ROOT/<row id>/<n>.jpg. Not under PHOTO_DIR (served at /p/) and named
# by our row id, never by the group's id (".." is a valid group id).
PHOTO_ROOT = os.path.join(config.DATA_DIR, "group_photos")

router = APIRouter(prefix="/api/v1")
_indexes: dict[str, dict] = {}   # group -> index in the shape of service.search_in
_lock = threading.Lock()
_hits: dict[str, deque] = defaultdict(deque)
_hits_lock = threading.Lock()
_heavy = None                    # main.heavy: at most HEAVY_JOBS photo jobs at a time, shared with the site


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code


def install(app: FastAPI, heavy):
    global _heavy
    _heavy = heavy
    app.include_router(router)

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, e: ApiError):
        request.scope["api_error"] = e.code
        return JSONResponse({"error": e.code}, status_code=e.status)

    @app.exception_handler(records.RecordError)
    async def _record_error(request: Request, e: records.RecordError):
        if not request.url.path.startswith("/api/"):  # group_web catches its own; an escaped one is a bug
            raise e
        request.scope["api_error"] = e.code
        return JSONResponse({"error": e.code}, status_code=e.status)

    @app.middleware("http")
    async def _api_log(request: Request, call_next):
        """One line per API request in the server log (Andrey, 14.12.2026): group, method, path, status, error code
        (for 401 also why: no header, not Bearer, unknown key and its length), time taken. Never the key, the body or
        the IP."""
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        t = time.monotonic()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            err = " ".join(x for x in (request.scope.get("api_error"), request.scope.get("api_why")) if x)
            print(f"[group_api] {request.scope.get('api_group', '-')} {request.method} {request.url.path} {status}"
                  f"{' ' + err if err else ''} {int((time.monotonic() - t) * 1000)}ms", flush=True)


# ---------------------------------------------------------------- index

def _empty():
    return {"vecs": np.zeros((0, 1), np.float32), "report": np.zeros(0, int), "kind": [], "species": []}


def rebuild_index(grp: str | None = None):
    """All groups at start, one group after a change: a few thousand rows, milliseconds."""
    with db.tx() as c:
        q = ("SELECT v.embedding, a.id, a.kind, a.species, a.grp FROM group_vectors v "
             "JOIN group_animals a ON a.id=v.animal_id WHERE v.embedder=?")
        args = [get_embedder().name]
        if grp is not None:
            q += " AND a.grp=?"
            args.append(grp)
        rows = c.execute(q, args).fetchall()
    by_grp: dict[str, list] = defaultdict(list)
    for r in rows:
        by_grp[r["grp"]].append(r)
    with _lock:
        if grp is None:
            _indexes.clear()
        for g in ([grp] if grp is not None else []) + list(by_grp):
            rs = by_grp.get(g, [])
            ix = _empty()
            if rs:
                ix["vecs"] = np.stack([np.frombuffer(r["embedding"], np.float32) for r in rs])
                ix["report"] = np.array([r["id"] for r in rs], int)
                ix["kind"] = [r["kind"] for r in rs]
                ix["species"] = [r["species"] for r in rs]
            _indexes[g] = ix


def _search(grp, vecs, want_kind, species, exclude=None, k=10):
    ix = _indexes.get(grp)
    if ix is None or not len(vecs):
        return []
    return service.search_in(ix, _lock, vecs, want_kind, species, exclude=exclude, k=k)


def _results(c, grp, hits, species, other_kind=True, sex=None):
    """hits best first. rank: the place among them (1 = nearest). Among the other kind, the nearest
    config.LOOK_TOP dogs or cats are at least "medium" from config.LOOK_FLOOR on (Andrey, 16.12.2026).
    sex (male | female | None): the searched animal's. Both known and different: sex_mismatch, kept in the list with
    its score and threshold level, but not raised to "medium" and not counted among the nearest few, whose place goes
    to the next one (Andrey and the group, 16.12.2026: a soft factor, a wrong sex must not hide the real pair)."""
    hi, mid = config.thresholds(species)
    out = []
    near = 0  # the place among the hits whose sex does not differ
    for rank, (aid, score) in enumerate(hits, 1):
        a = c.execute("SELECT * FROM group_animals WHERE id=? AND grp=?", (aid, grp)).fetchone()
        if a:
            mismatch = bool(sex and a["sex"] and sex != a["sex"])
            near += not mismatch
            level = "high" if score >= hi else "medium" if score >= mid else "low"
            if (level == "low" and other_kind and not mismatch and a["species"] in ("dog", "cat")
                    and near <= config.LOOK_TOP and score >= config.LOOK_FLOOR):
                level = "medium"
            out.append({"id": a["ext_id"], "kind": a["kind"], "species": a["species"],
                        "score": round(float(score), 3), "level": level, "rank": rank, "sex_mismatch": mismatch,
                        **_extra(a)})
    return out


# ---------------------------------------------------------------- photo files

def _photo_dir(aid: int) -> str:
    return os.path.join(PHOTO_ROOT, str(int(aid)))


def _drop_photos(aid: int):
    shutil.rmtree(_photo_dir(aid), ignore_errors=True)


def _write_photos(aid: int, jpegs: list[bytes]):
    d = _photo_dir(aid)
    shutil.rmtree(d, ignore_errors=True)  # a row id can be reused by SQLite after the last row is deleted
    os.makedirs(d)
    for i, data in enumerate(jpegs, 1):
        with open(os.path.join(d, f"{i}.jpg"), "wb") as f:
            f.write(data)


def _sweep(c):
    """Photo folders whose animal is gone (a crash between the row and the files)."""
    if not os.path.isdir(PHOTO_ROOT):
        return
    have = {str(r["id"]) for r in c.execute("SELECT id FROM group_animals")}
    for name in os.listdir(PHOTO_ROOT):
        if name not in have:
            shutil.rmtree(os.path.join(PHOTO_ROOT, name), ignore_errors=True)


def cleanup():
    """Animals not updated for GROUP_DAYS (the group forgot to delete them; posts from elsewhere: POST_DAYS), with
    their photos, links to seekers, showings and history (foreign keys); then seekers left with no animal for
    GROUP_DAYS (group_records.cleanup)."""
    t = time.time()
    with db.tx() as c:
        old = [r["id"] for r in c.execute(
            "SELECT id FROM group_animals WHERE updated_at < CASE WHEN post=1 THEN ? ELSE ? END",
            (t - config.POST_DAYS * 86400, t - config.GROUP_DAYS * 86400))]
        for aid in old:
            c.execute("DELETE FROM group_animals WHERE id=?", (aid,))
            _drop_photos(aid)
        _sweep(c)
    n = len(old)
    if n:
        rebuild_index()
        print(f"[group_api] deleted {n} expired animals", flush=True)
    records.cleanup()


# ---------------------------------------------------------------- requests

def _group(request: Request) -> str:
    """The group of the key in Authorization: Bearer; counts the request against the group's hourly limit."""
    auth = request.headers.get("authorization", "")
    key = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    grp = None
    for name, k in config.GROUP_API_KEYS.items():
        if key and hmac.compare_digest(key.encode(), k.encode()):
            grp = name
    if grp is None:
        # why, for the log line only (the answer stays "unauthorized"): never the key itself, only its length
        request.scope["api_why"] = ("no_header" if not auth else "not_bearer" if auth[:7].lower() != "bearer "
                                    else "empty_key" if not key else f"unknown_key len={len(key)}"
                                    + (" quoted" if key[0] in "\"'<" or key[-1] in "\"'>" else ""))
        raise ApiError(401, "unauthorized")
    request.scope["api_group"] = grp   # for the log line in install()
    t = time.time()
    with _hits_lock:
        q = _hits[grp]
        while q and q[0] < t - 3600:
            q.popleft()
        if len(q) >= config.GROUP_REQUESTS_PER_HOUR:
            raise ApiError(429, "rate_limited")
        q.append(t)
    return grp


def _ext_id(ext_id: str) -> str:
    if not ID_RE.fullmatch(ext_id):
        raise ApiError(400, "bad_id")
    return ext_id


def _choice(value, allowed, code):
    value = (value or "").strip().lower() if isinstance(value, str) else value
    if value not in allowed:
        raise ApiError(400, code)
    return value


def _limit(request: Request) -> int:
    try:
        n = int(request.query_params.get("limit", "10"))
    except ValueError:
        raise ApiError(400, "bad_limit")
    return max(1, min(n, MAX_LIMIT))


def _fetch(url: str) -> bytes:
    """One photo from an allowed host only (GROUP_PHOTO_HOSTS): https, no redirects, at most GROUP_MAX_MB."""
    try:
        u = urlparse(url)
        ok = (u.scheme == "https" and u.hostname in config.GROUP_PHOTO_HOSTS and u.port in (None, 443)
              and not u.username and not u.password and len(url) <= 2000)
    except ValueError:
        ok = False
    if not ok:
        raise ApiError(422, "photo_host_not_allowed")
    cap = config.GROUP_MAX_MB * 1024 * 1024
    try:
        r = requests.get(url, timeout=(5, 20), stream=True, allow_redirects=False)
        try:
            if r.status_code != 200:
                raise ApiError(422, "photo_unavailable")
            body = r.raw.read(cap + 1, decode_content=True)
        finally:
            r.close()
    except requests.RequestException:
        raise ApiError(422, "photo_unavailable")
    if len(body) > cap:
        raise ApiError(422, "too_large")
    if not body:
        raise ApiError(422, "photo_unavailable")
    return body


def _fields(fields: dict) -> dict:
    """The optional fields present in a PUT, checked and cleaned: {column: value or None (cleared)}."""
    out = {}
    for name, (most, code) in TEXTS.items():
        if name in fields:
            v = fields[name]
            if v is not None and not isinstance(v, str):
                raise ApiError(400, f"bad_{name}")
            v = "".join(ch for ch in (v or "") if ch == "\n" or ord(ch) >= 32).strip()  # no control characters
            if name == "area":
                v = " ".join(v.split())
            if len(v) > most:
                raise ApiError(400, code)
            out[name] = v or None  # as sent, contacts included: for the group's volunteers only
    if "link" in fields:
        v = fields["link"]
        if v is not None and not isinstance(v, str):
            raise ApiError(400, "bad_link")
        v = (v or "").strip()
        if v:
            try:
                u = urlparse(v)
                ok = (u.scheme == "https" and bool(u.hostname) and not u.username and not u.password
                      and len(v) <= MAX_LINK and not any(ch.isspace() or ord(ch) < 32 for ch in v))
            except ValueError:
                ok = False
            if not ok:
                raise ApiError(400, "bad_link")
        out["link"] = v or None
    if "sex" in fields:
        out["sex"] = _sex(fields["sex"])
    return out


def _sex(v):
    """male | female | None (unknown; also empty or null)."""
    if v in (None, ""):
        return None
    v = _choice(v, SEXES, "bad_sex")
    return None if v == "unknown" else v


def _post_flag(fields: dict) -> bool | None:
    """"post" of a PUT, JSON or multipart: True, False, or None when it was not sent (or is empty)."""
    v = fields.get("post")
    v = v.strip().lower() if isinstance(v, str) else v
    if v is None or v == "":
        return None
    if v is True or v in ("true", "1"):
        return True
    if v is False or v in ("false", "0"):
        return False
    raise ApiError(400, "bad_post")


def _is_post(old, flag: bool | None, extra: dict, owner: dict) -> bool:
    """Whether the animal being PUT is a post from elsewhere, and the rules for one: it has a link, and no text or
    contacts of the post. Fixed when the id is first saved: left out later it stays, so that a repeated PUT cannot
    start to keep the photo of a post; to change it, DELETE the id first."""
    post = bool(old["post"]) if old else bool(flag)
    if flag is not None and flag != post:
        raise ApiError(400, "post_fixed")
    if post:
        if extra.get("description") or owner:
            raise ApiError(400, "text_for_post")
        if not extra.get("link", old["link"] if old else None):
            raise ApiError(400, "link_required")
    return post


async def _body(request: Request) -> tuple[dict, list[bytes]]:
    """Fields and photo bytes from JSON ({"photos": [urls]}) or multipart (fields + files "photo")."""
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/form-data"):
        form = await request.form()
        fields = {k: v for k, v in form.items() if isinstance(v, str)}
        files = [f for k, f in form.multi_items() if k in ("photo", "photos") and not isinstance(f, str)]
        if len(files) > config.GROUP_MAX_PHOTOS:
            raise ApiError(400, "too_many_photos")
        raws = []
        for f in files:
            raw = await f.read()
            if len(raw) > config.GROUP_MAX_MB * 1024 * 1024:
                raise ApiError(422, "too_large")
            if raw:
                raws.append(raw)
    else:
        try:
            fields = await request.json()
        except ValueError:
            raise ApiError(400, "bad_json")
        if not isinstance(fields, dict):
            raise ApiError(400, "bad_json")
        urls = fields.get("photos")
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list) or not all(isinstance(x, str) for x in urls):
            raise ApiError(400, "bad_photos")
        if len(urls) > config.GROUP_MAX_PHOTOS:
            raise ApiError(400, "too_many_photos")
        raws = [await run_in_threadpool(_fetch, u.strip()) for u in urls]
    if not raws:
        raise ApiError(400, "no_photos")
    return fields, raws


def _embed(raws: list[bytes], species: str):
    """Sanitize (re-encode, metadata gone, at most 1600 px), cut out the animal, embed. Returns also the cleaned
    photos as JPEG bytes (written to disk by put_animal only)."""
    images = []
    for raw in raws:
        try:
            images.append(imaging.sanitize(raw))
        except imaging.TooLarge:
            raise ApiError(422, "too_large")
        except Exception:
            raise ApiError(422, "not_an_image")
    vecs, _, detected = service.embed_raw_images(images, species)
    jpegs = []
    for im in images:
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)  # pixels only: imaging.sanitize copied them into a fresh image
        jpegs.append(buf.getvalue())
    return vecs, detected, jpegs


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _extra(a) -> dict:
    """Stored photos (their addresses, for the group's key only) and the optional fields."""
    base = f"{config.BASE_URL}/api/v1/animals/{quote(a['ext_id'], safe='')}/photos/"
    return {"photo_urls": [f"{base}{i}" for i in range(1, (a["stored"] or 0) + 1)],
            "description": a["description"] or "", "area": a["area"] or "", "link": a["link"] or "",
            "status": records.animal_status(a), "place": a["place"] or "", "keeper": a["keeper"] or "",
            "sex": a["sex"] or "unknown", "post": bool(a["post"])}


def _times(d: dict) -> dict:
    """group_records' dicts for JSON: times as ISO strings, the API's "created_by" as is."""
    return {k: _iso(v) if k.endswith("_at") and v is not None else v for k, v in d.items()}


def _seeker_out(s: dict) -> dict:
    out = _times({k: v for k, v in s.items() if k not in ("animals", "showings")})
    for k in ("name", "phone", "telegram", "note"):
        out[k] = out[k] or ""
    return out


def _showing_out(w: dict) -> dict:
    out = _times({k: v for k, v in w.items() if k not in ("seeker_name", "seeker_phone", "species")})
    out["note"] = out["note"] or ""
    return out


def _out(c, a) -> dict:
    r = records.records_of(c, a["grp"], a)
    return {"id": a["ext_id"], "kind": a["kind"], "species": a["species"], "photos": a["photos"],
            "animal_on_photo": bool(a["detected"]), "updated_at": _iso(a["updated_at"]), **_extra(a),
            "seekers": [_seeker_out(s) for s in r["seekers"]], "showings": [_showing_out(w) for w in r["showings"]]}


def _animal(c, grp, ext_id):
    a = c.execute("SELECT * FROM group_animals WHERE grp=? AND ext_id=?", (grp, ext_id)).fetchone()
    if a is None:
        raise ApiError(404, "not_found")
    return a


@router.get("/me")
def me(request: Request):
    grp = _group(request)
    with db.tx() as c:
        n = {r["kind"]: r["n"] for r in c.execute(
            "SELECT kind, COUNT(*) n FROM group_animals WHERE grp=? GROUP BY kind", (grp,))}
    return {"group": grp, "lost": n.get("lost", 0), "found": n.get("found", 0),
            "requests_per_hour": config.GROUP_REQUESTS_PER_HOUR}


@router.put("/animals/{ext_id}")
async def put_animal(ext_id: str, request: Request):
    grp = _group(request)
    ext_id = _ext_id(ext_id)
    fields, raws = await _body(request)
    kind = _choice(fields.get("kind"), KINDS, "bad_kind")
    species = _choice(fields.get("species"), SPECIES, "bad_species")
    extra = _fields(fields)
    # status and owner checked before the photos are worked on; absent: unchanged
    status = records.check_status(kind, fields["status"]) if fields.get("status") not in (None, "") else None
    owner = records.owner_fields(fields)
    if owner and kind != "lost":
        raise ApiError(400, "owner_for_found")
    flag = _post_flag(fields)
    with db.tx() as c:  # before the photos are worked on; checked again below, with the row that is then there
        _is_post(c.execute("SELECT post, link FROM group_animals WHERE grp=? AND ext_id=?", (grp, ext_id)).fetchone(),
                 flag, extra, owner)
    vecs, detected, jpegs = await _heavy(_embed, raws, species)
    t = time.time()
    with db.tx() as c:  # files written under the database lock: two PUTs of one animal cannot mix their photos
        old = c.execute("SELECT * FROM group_animals WHERE grp=? AND ext_id=?", (grp, ext_id)).fetchone()
        post = _is_post(old, flag, extra, owner)
        if post:
            jpegs = []  # only the link and the embeddings of a post are kept
            if extra.get("link"):
                extra["link"] = posts.clean_url(extra["link"]) or extra["link"]  # igsh names the one who shared it
        keep = {k: old[k] if old else None for k in ("description", "area", "link", "sex")}
        keep.update(extra)  # a field the PUT left out stays as it was
        row = {"kind": kind, "species": species, "photos": len(vecs), "detected": int(any(detected)),
               "updated_at": t, "stored": len(jpegs), "post": int(post), **keep}
        if old:  # updated in place: the row id keeps the animal's seekers, showings and history
            aid = old["id"]
            c.execute(f"UPDATE group_animals SET {', '.join(f'{k}=?' for k in row)} WHERE id=?",  # nosec B608
                      (*row.values(), aid))  # column names from the dict above, never from the request
            c.execute("DELETE FROM group_vectors WHERE animal_id=?", (aid,))
            for k in ("kind", "species", "description", "area", "link"):
                if (old[k] or None) != (row[k] or None):
                    records.animal_event(c, grp, aid, k, old[k], row[k])
            if old["sex"] != row["sex"]:
                records.animal_event(c, grp, aid, "sex", old["sex"] or "unknown", row["sex"] or "unknown")
            if not post:
                records.animal_event(c, grp, aid, "photos", old["stored"] or None, len(jpegs))
            cur_status = old["status"] if old["status"] in records.STATUSES[kind] else None
        else:
            aid = c.execute(
                f"INSERT INTO group_animals (grp, ext_id, created_at, {', '.join(row)}) "  # nosec B608
                f"VALUES (?, ?, ?{', ?' * len(row)})", (grp, ext_id, t, *row.values())).lastrowid
            records.animal_event(c, grp, aid, "created", None, kind)
            cur_status = None
        a = c.execute("SELECT * FROM group_animals WHERE id=?", (aid,)).fetchone()
        if status or cur_status is None:  # new, kind changed, or a status sent
            records.set_status_in(c, grp, a, status or records.STATUSES[kind][0], records.API)
        name = get_embedder().name
        c.executemany("INSERT INTO group_vectors (animal_id, embedding, embedder) VALUES (?, ?, ?)",
                      [(aid, v.astype(np.float32).tobytes(), name) for v in vecs])
        a = c.execute("SELECT * FROM group_animals WHERE id=?", (aid,)).fetchone()
        records.api_owner(c, grp, a, owner)
        try:
            if post:
                _drop_photos(aid)  # none of its own; a row id can be reused by SQLite
            else:
                _write_photos(aid, jpegs)
        except OSError:
            _drop_photos(aid)
            raise
        out = _out(c, a)
    rebuild_index(grp)
    return out


@router.get("/animals/{ext_id}")
def get_animal(ext_id: str, request: Request):
    grp = _group(request)
    with db.tx() as c:
        return _out(c, _animal(c, grp, _ext_id(ext_id)))


@router.get("/animals/{ext_id}/photos/{n}")
def get_photo(ext_id: str, n: str, request: Request):
    """A stored photo (1..len(photo_urls)), to the animal's own group only; another group gets 404."""
    grp = _group(request)
    with db.tx() as c:
        a = _animal(c, grp, _ext_id(ext_id))
    if not n.isdigit() or not 1 <= int(n) <= (a["stored"] or 0):
        raise ApiError(404, "not_found")
    try:
        with open(os.path.join(_photo_dir(a["id"]), f"{int(n)}.jpg"), "rb") as f:
            data = f.read()
    except FileNotFoundError:
        raise ApiError(404, "not_found")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.delete("/animals/{ext_id}")
def delete_animal(ext_id: str, request: Request):
    grp = _group(request)
    with db.tx() as c:
        a = c.execute("SELECT id FROM group_animals WHERE grp=? AND ext_id=?", (grp, _ext_id(ext_id))).fetchone()
        n = c.execute("DELETE FROM group_animals WHERE id=?", (a["id"],)).rowcount if a else 0
        if a:
            _drop_photos(a["id"])
    if n:
        rebuild_index(grp)
    return Response(status_code=204)


@router.get("/seekers/{seeker_id}")
def get_seeker(seeker_id: str, request: Request):
    """One of the group's seekers (our id, from "seekers" of GET /animals/{id}) with the lost animals they look for
    and the found animals they were shown; another group's: 404."""
    grp = _group(request)
    if not (seeker_id.isascii() and seeker_id.isdigit()) or len(seeker_id) > 18:
        raise ApiError(400, "bad_id")
    s = records.get_seeker(grp, int(seeker_id))
    out = _seeker_out(s)
    out["animals"] = s["animals"]
    out["showings"] = [_showing_out(w) for w in s["showings"]]
    return out


@router.get("/animals/{ext_id}/similar")
def similar(ext_id: str, request: Request):
    grp = _group(request)
    among = _choice(request.query_params.get("among", "other"), ("other", "same"), "bad_among")
    k = _limit(request)
    with db.tx() as c:
        a = _animal(c, grp, _ext_id(ext_id))
    return {"id": a["ext_id"], "results": similar_to(grp, a, among, k)}


def similar_to(grp: str, a, among: str = "other", k: int = 10) -> list[dict]:
    """The group's animals that look like its animal a (a group_animals row), best first: of the other kind
    (among="other") or of the same one ("same"). Also used by the group's web pages (group_web.py)."""
    with db.tx() as c:
        vecs = [np.frombuffer(r["embedding"], np.float32) for r in c.execute(
            "SELECT embedding FROM group_vectors WHERE animal_id=? AND embedder=?", (a["id"], get_embedder().name))]
    want = a["kind"] if among == "same" else ("found" if a["kind"] == "lost" else "lost")
    hits = _search(grp, np.stack(vecs) if vecs else np.zeros((0, 1), np.float32), want, a["species"],
                   exclude=a["id"], k=k)
    with db.tx() as c:
        return _results(c, grp, hits, a["species"], other_kind=among == "other", sex=a["sex"])


@router.post("/search")
async def search(request: Request):
    """Search by photo without saving anything: e.g. a photo from the field before the record exists."""
    grp = _group(request)
    k = _limit(request)
    fields, raws = await _body(request)
    species = _choice(fields.get("species"), SPECIES, "bad_species")
    among = _choice(fields.get("among"), KINDS, "bad_among")
    sex = _sex(fields.get("sex"))
    vecs, detected, _ = await _heavy(_embed, raws, species)  # the photos are not kept
    hits = _search(grp, vecs, among, species, k=k)
    with db.tx() as c:
        return {"animal_on_photo": bool(any(detected)), "results": _results(c, grp, hits, species, sex=sex)}
